#!/usr/bin/env python3
"""Build a 1/8 or full spherical Luneburg lens HFSS project via Python-VBS or CAD.

Supported build methods:
  - vbs (default): Generate merged-bar + central-cube CreateBox VBScript
    directly in Python (no MATLAB required) and run HFSS headlessly.
  - cad (optional): Build geometry via OpenCASCADE (cadquery-ocp / build123d),
    export STEP (compound or parallel boolean-fused single solid + optional STL),
    then import into HFSS via minimal VBS.

Supported geometries:
  - full (default): Complete spherical lens via:
      * mirror (default): Build 1/8 octant then DuplicateMirror x3 across YZ, XZ, XY.
      * hybrid: 1/8 Core cubes mirrored x3 + full-span merged Bars.
      * direct: Directly emit all full-sphere merged Bars and Cores as CreateBox.
  - octant: 1/8 positive-octant lens.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BoxSpec:
    name: str
    x: float
    y: float
    z: float
    dx: float
    dy: float
    dz: float


def detect_ansysedt() -> Path | None:
    env_candidates: list[tuple[int, Path]] = []
    for key, value in os.environ.items():
        match = re.fullmatch(r"ANSYSEM_ROOT(\d+)", key, re.IGNORECASE)
        if match and value:
            version_num = int(match.group(1))
            root = Path(value)
            for rel in ("ansysedt.exe", "Win64/ansysedt.exe", "ansysedt"):
                exe = root / rel
                if exe.is_file():
                    env_candidates.append((version_num, exe))
    if env_candidates:
        env_candidates.sort(key=lambda item: item[0], reverse=True)
        return env_candidates[0][1]

    default_roots = [
        Path(r"C:\Program Files\AnsysEM"),
        Path(r"C:\Program Files\ANSYS Inc"),
        Path(r"D:\Program Files\AnsysEM"),
        Path(r"D:\Program Files\ANSYS Inc"),
    ]
    found: list[Path] = []
    for root in default_roots:
        if not root.is_dir():
            continue
        for pattern in ("v*/AnsysEM/ansysedt.exe", "v*/Win64/ansysedt.exe"):
            found.extend(p for p in root.glob(pattern) if p.is_file())
    if found:
        found.sort(reverse=True)
        return found[0]

    which = shutil.which("ansysedt.exe") or shutil.which("ansysedt")
    return Path(which) if which else None


def parse_readme_curve(text: str) -> tuple[list[float], list[float]]:
    """Extract stepped (b_mm, eps_eff) pairs from README.md."""
    b_vals: list[float] = []
    eps_vals: list[float] = []
    in_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            in_section = "Validated Unit-Cell Permittivity Curve" in stripped
            continue
        if not in_section or not stripped.startswith("|"):
            continue
        cells = [c.strip().strip("`") for c in stripped.strip("|").split("|")]
        if len(cells) < 2 or cells[0].startswith("-") or cells[0].lower().startswith("b"):
            continue
        try:
            b_vals.append(float(cells[0]))
            eps_vals.append(float(cells[1]))
        except ValueError:
            continue
    return b_vals, eps_vals


def parse_readme_metadata(readme_path: Path) -> dict[str, object]:
    """Parse design specs, stepped b curve, and unit-cell AEDT path from README.md."""
    text = readme_path.read_text(encoding="utf-8-sig")
    meta: dict[str, object] = {}

    def grab(pattern: str) -> str | None:
        m = re.search(pattern, text)
        return m.group(1).strip() if m else None

    if val := grab(r"\|\s*Center Frequency \(`f0`\)\s*\|\s*`([0-9.]+)\s*GHz`\s*\|"):
        meta["f0_GHz"] = float(val)
    if band := grab(r"\|\s*Operating Band\s*\|\s*`([0-9.]+)\s*-\s*([0-9.]+)\s*GHz`\s*\|"):
        m_band = re.search(
            r"\|\s*Operating Band\s*\|\s*`([0-9.]+)\s*-\s*([0-9.]+)\s*GHz`\s*\|",
            text,
        )
        if m_band:
            meta["f_min_GHz"] = float(m_band.group(1))
            meta["f_max_GHz"] = float(m_band.group(2))
    if val := grab(r"\|\s*Unit-Cell Pitch \(`a`\)\s*\|\s*`([0-9.]+)\s*mm`\s*\|"):
        meta["A_mm"] = float(val)
    if val := grab(r"\|\s*Cross Arm Width \(`c`\)\s*\|\s*`([0-9.]+)\s*mm`\s*\|"):
        meta["c_mm"] = float(val)
    if val := grab(r"\|\s*Material Name\s*\|\s*`([^`]+)`\s*\|"):
        meta["material_name"] = val
    if val := grab(r"\|\s*Material Relative Permittivity \(`eps_r`\)\s*\|\s*`([0-9.]+)`\s*\|"):
        meta["material_eps"] = float(val)
    if val := grab(r"\|\s*Material Loss Tangent \(`tan_delta`\)\s*\|\s*`([0-9.]+)`\s*\|"):
        meta["material_tan_delta"] = float(val)
    if uc_name := grab(r"Selected Unit-Cell HFSS Project[^`]*`([^`]+\.aedt)`"):
        uc_path = readme_path.parent / uc_name
        if uc_path.is_file():
            meta["unitcell_aedt"] = uc_path

    b_vals, eps_vals = parse_readme_curve(text)
    if b_vals:
        meta["b_lookup"] = b_vals
        meta["eps_lookup"] = eps_vals
    return meta


def load_lookup_curve(
    lookup_file: Path | None,
    lookup_mode: str,
    a_mm: float,
    c_mm: float,
    material_eps: float,
) -> tuple[list[float], list[float], str]:
    if lookup_mode == "file":
        if lookup_file is None or not lookup_file.is_file():
            raise FileNotFoundError(
                f"Required lookup curve file not found: {lookup_file}"
            )
        b_vals: list[float] = []
        eps_vals: list[float] = []
        text = lookup_file.read_text(encoding="utf-8-sig")
        if lookup_file.suffix.lower() == ".md":
            b_vals, eps_vals = parse_readme_curve(text)
        elif lookup_file.suffix.lower() == ".csv":
            reader = csv.DictReader(text.splitlines())
            for row in reader:
                b_raw = row.get("b_mm") or row.get("b") or row.get("D_mm")
                e_raw = row.get("eps_eff") or row.get("epsilon_eff")
                if b_raw and e_raw:
                    b_vals.append(float(b_raw))
                    eps_vals.append(float(e_raw))
        else:
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                parts = stripped.replace(",", " ").split()
                if len(parts) >= 2:
                    b_vals.append(float(parts[0]))
                    eps_vals.append(float(parts[1]))
        source = str(lookup_file.resolve())
    elif lookup_mode == "preview_fallback":
        steps = max(20, int(round((a_mm - c_mm) / 0.05)))
        b_vals = [
            c_mm + idx * (a_mm - c_mm) / steps for idx in range(steps + 1)
        ]
        bar_union = 3.0 * a_mm * (c_mm**2) - 2.0 * (c_mm**3)
        eps_vals = []
        for b_mm in b_vals:
            total_vol = (
                (b_mm**3)
                + bar_union
                - 3.0 * b_mm * (c_mm**2)
                + 2.0 * (c_mm**3)
            )
            fill = min(max(total_vol / (a_mm**3), 0.0), 1.0)
            eps_vals.append(1.0 + fill * (material_eps - 1.0))
        source = "effective_medium_preview_fallback"
    else:
        raise ValueError(f"Unknown lookup_mode: {lookup_mode}")

    pairs = sorted(
        (eps, b)
        for b, eps in zip(b_vals, eps_vals)
        if math.isfinite(b) and math.isfinite(eps)
    )
    dedup_eps: list[float] = []
    dedup_b: list[float] = []
    for eps, b in pairs:
        if not dedup_eps or eps > dedup_eps[-1] + 1e-12:
            dedup_eps.append(eps)
            dedup_b.append(b)
    if len(dedup_b) < 2:
        raise ValueError("Lookup curve does not contain enough unique points.")
    return dedup_b, dedup_eps, source


def interp_linear(xs: list[float], ys: list[float], x: float) -> float:
    if x <= xs[0]:
        slope = (ys[1] - ys[0]) / (xs[1] - xs[0])
        return ys[0] + slope * (x - xs[0])
    if x >= xs[-1]:
        slope = (ys[-1] - ys[-2]) / (xs[-1] - xs[-2])
        return ys[-1] + slope * (x - xs[-1])
    for idx in range(len(xs) - 1):
        if xs[idx] <= x <= xs[idx + 1]:
            t = (x - xs[idx]) / (xs[idx + 1] - xs[idx])
            return ys[idx] + t * (ys[idx + 1] - ys[idx])
    return ys[-1]


def map_luneburg_shells(
    a_mm: float,
    c_mm: float,
    layer_count: int,
    b_lookup: list[float],
    eps_lookup: list[float],
    allow_clip: bool,
    b_selection: str = "quantized",
) -> tuple[list[float], list[float], list[float], list[float], bool]:
    distinct_b_count = len(b_lookup)
    if layer_count > distinct_b_count:
        raise ValueError(
            f"Hard constraint violated: lens layer count N={layer_count} "
            f"exceeds available b variation count ({distinct_b_count}) in the "
            "unit-cell sweep curve. Reduce N or increase b sweep resolution."
        )

    radius_mm = layer_count * a_mm
    radii = [(i - 0.5) * a_mm for i in range(1, layer_count + 1)]
    target_eps = [2.0 - (r / radius_mm) ** 2 for r in radii]

    clipped = (
        min(target_eps) < min(eps_lookup) - 1e-6
        or max(target_eps) > max(eps_lookup) + 1e-6
    )
    if clipped and not allow_clip:
        raise ValueError(
            f"Target Luneburg epsilon [{min(target_eps):.4f}, {max(target_eps):.4f}] "
            f"exceeds curve range [{min(eps_lookup):.4f}, {max(eps_lookup):.4f}]. "
            "Reduce arm width c or pass --allow-clip if approximation is approved."
        )

    b_by_shell: list[float] = []
    mapped_eps: list[float] = []
    # Sort by b for forward interpolation and discrete candidate lookup
    by_b = sorted(zip(b_lookup, eps_lookup))
    b_sorted = [pair[0] for pair in by_b]
    eps_by_b = [pair[1] for pair in by_b]
    candidates = [
        (b_val, eps_val)
        for b_val, eps_val in by_b
        if c_mm - 1e-9 <= b_val <= a_mm + 1e-9
    ]
    if not candidates:
        candidates = by_b

    if b_selection == "quantized":
        for eps_t in target_eps:
            b_raw = min(max(interp_linear(eps_lookup, b_lookup, eps_t), c_mm), a_mm)
            b_q, eps_q = min(
                candidates,
                key=lambda pair: (abs(pair[1] - eps_t), abs(pair[0] - b_raw), pair[0]),
            )
            b_by_shell.append(b_q)
            mapped_eps.append(eps_q)
    elif b_selection == "interpolated":
        for eps_t in target_eps:
            b_raw = interp_linear(eps_lookup, b_lookup, eps_t)
            b_clamped = min(max(b_raw, c_mm), a_mm)
            b_by_shell.append(b_clamped)
            mapped_eps.append(interp_linear(b_sorted, eps_by_b, b_clamped))
    else:
        raise ValueError(f"Unknown b_selection mode: {b_selection}")

    return radii, target_eps, b_by_shell, mapped_eps, clipped


def generate_lens_boxes(
    a_mm: float,
    c_mm: float,
    layer_count: int,
    b_by_shell: list[float],
    full_sphere: bool = False,
    include_bars: bool = True,
    include_cores: bool = True,
) -> tuple[list[BoxSpec], int, list[int]]:
    radius_mm = layer_count * a_mm
    max_index = int(math.floor((radius_mm - a_mm / 2.0) / a_mm + 1e-12))
    min_index = -(max_index + 1) if full_sphere else 0
    grid_size = max_index - min_index + 1

    included = [
        [[False] * grid_size for _ in range(grid_size)]
        for _ in range(grid_size)
    ]
    shell_idx = [
        [[0] * grid_size for _ in range(grid_size)]
        for _ in range(grid_size)
    ]

    cell_count = 0
    shell_counts = [0] * layer_count
    for ix in range(grid_size):
        x = ix + min_index
        cx = (x + 0.5) * a_mm
        for iy in range(grid_size):
            y = iy + min_index
            cy = (y + 0.5) * a_mm
            for iz in range(grid_size):
                z = iz + min_index
                cz = (z + 0.5) * a_mm
                cr = math.sqrt(cx * cx + cy * cy + cz * cz)
                for shell in range(1, layer_count + 1):
                    if cr <= shell * a_mm + 1e-12:
                        included[ix][iy][iz] = True
                        shell_idx[ix][iy][iz] = shell
                        cell_count += 1
                        shell_counts[shell - 1] += 1
                        break

    if cell_count == 0:
        raise RuntimeError("No lens unit cells were generated.")

    def idx_tag(val: int) -> str:
        return f"m{-val}" if val < 0 else str(val)

    boxes: list[BoxSpec] = []
    half_gap = (a_mm - c_mm) / 2.0

    if include_bars:
        # Merged X bars
        for iy in range(grid_size):
            y = iy + min_index
            for iz in range(grid_size):
                z = iz + min_index
                ix = 0
                while ix < grid_size:
                    if not included[ix][iy][iz]:
                        ix += 1
                        continue
                    ix_start = ix
                    while ix + 1 < grid_size and included[ix + 1][iy][iz]:
                        ix += 1
                    ix_end = ix
                    x_start = ix_start + min_index
                    x_end = ix_end + min_index
                    boxes.append(
                        BoxSpec(
                            name=f"BarX_{idx_tag(x_start)}_{idx_tag(x_end)}_{idx_tag(y)}_{idx_tag(z)}",
                            x=x_start * a_mm,
                            y=y * a_mm + half_gap,
                            z=z * a_mm + half_gap,
                            dx=(x_end - x_start + 1) * a_mm,
                            dy=c_mm,
                            dz=c_mm,
                        )
                    )
                    ix = ix_end + 1

        # Merged Y bars
        for ix in range(grid_size):
            x = ix + min_index
            for iz in range(grid_size):
                z = iz + min_index
                iy = 0
                while iy < grid_size:
                    if not included[ix][iy][iz]:
                        iy += 1
                        continue
                    iy_start = iy
                    while iy + 1 < grid_size and included[ix][iy + 1][iz]:
                        iy += 1
                    iy_end = iy
                    y_start = iy_start + min_index
                    y_end = iy_end + min_index
                    boxes.append(
                        BoxSpec(
                            name=f"BarY_{idx_tag(x)}_{idx_tag(y_start)}_{idx_tag(y_end)}_{idx_tag(z)}",
                            x=x * a_mm + half_gap,
                            y=y_start * a_mm,
                            z=z * a_mm + half_gap,
                            dx=c_mm,
                            dy=(y_end - y_start + 1) * a_mm,
                            dz=c_mm,
                        )
                    )
                    iy = iy_end + 1

        # Merged Z bars
        for ix in range(grid_size):
            x = ix + min_index
            for iy in range(grid_size):
                y = iy + min_index
                iz = 0
                while iz < grid_size:
                    if not included[ix][iy][iz]:
                        iz += 1
                        continue
                    iz_start = iz
                    while iz + 1 < grid_size and included[ix][iy][iz + 1]:
                        iz += 1
                    iz_end = iz
                    z_start = iz_start + min_index
                    z_end = iz_end + min_index
                    boxes.append(
                        BoxSpec(
                            name=f"BarZ_{idx_tag(x)}_{idx_tag(y)}_{idx_tag(z_start)}_{idx_tag(z_end)}",
                            x=x * a_mm + half_gap,
                            y=y * a_mm + half_gap,
                            z=z_start * a_mm,
                            dx=c_mm,
                            dy=c_mm,
                            dz=(z_end - z_start + 1) * a_mm,
                        )
                    )
                    iz = iz_end + 1

    if include_cores:
        for ix in range(grid_size):
            x = ix + min_index
            for iy in range(grid_size):
                y = iy + min_index
                for iz in range(grid_size):
                    z = iz + min_index
                    if not included[ix][iy][iz]:
                        continue
                    shell = shell_idx[ix][iy][iz]
                    b_size = b_by_shell[shell - 1]
                    if b_size <= c_mm + 1e-9:
                        continue
                    offset = (a_mm - b_size) / 2.0
                    boxes.append(
                        BoxSpec(
                            name=f"Core_{idx_tag(x)}_{idx_tag(y)}_{idx_tag(z)}",
                            x=x * a_mm + offset,
                            y=y * a_mm + offset,
                            z=z * a_mm + offset,
                            dx=b_size,
                            dy=b_size,
                            dz=b_size,
                        )
                    )

    return boxes, cell_count, shell_counts


def export_step_with_ocp(
    boxes: list[BoxSpec],
    step_path: Path,
    cad_mode: str,
    stl_path: Path | None = None,
) -> dict[str, object]:
    from OCP.BRep import BRep_Builder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.StlAPI import StlAPI_Writer
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Compound

    try:
        from OCP.collections import List_TopoDS_Shape as ShapeList
    except ImportError:
        from OCP.TopTools import TopTools_ListOfShape as ShapeList

    t0 = time.perf_counter()
    solids = [
        BRepPrimAPI_MakeBox(
            gp_Pnt(box.x, box.y, box.z), box.dx, box.dy, box.dz
        ).Shape()
        for box in boxes
    ]
    t_prim = time.perf_counter()

    if cad_mode == "fuse":
        # Multi-argument parallel general fuse in OpenCASCADE
        args_list = ShapeList()
        tools_list = ShapeList()
        args_list.Append(solids[0])
        for shape in solids[1:]:
            tools_list.Append(shape)
        fuser = BRepAlgoAPI_Fuse()
        fuser.SetArguments(args_list)
        fuser.SetTools(tools_list)
        fuser.SetRunParallel(True)
        fuser.SetUseOBB(True)
        fuser.SetFuzzyValue(1e-5)
        fuser.Build()
        if not fuser.IsDone():
            raise RuntimeError("OpenCASCADE BRepAlgoAPI_Fuse failed.")
        final_shape = fuser.Shape()
    elif cad_mode == "compound":
        builder = BRep_Builder()
        compound = TopoDS_Compound()
        builder.MakeCompound(compound)
        for shape in solids:
            builder.Add(compound, shape)
        final_shape = compound
    else:
        raise ValueError(f"Unsupported cad_mode: {cad_mode}")

    t_assemble = time.perf_counter()

    explorer = TopExp_Explorer(final_shape, TopAbs_SOLID)
    solid_count = 0
    while explorer.More():
        solid_count += 1
        explorer.Next()

    Interface_Static.SetCVal_s("write.step.unit", "MM")
    writer = STEPControl_Writer()
    writer.Transfer(final_shape, STEPControl_AsIs)
    step_path.parent.mkdir(parents=True, exist_ok=True)
    status = writer.Write(str(step_path))
    if status != IFSelect_RetDone:
        raise RuntimeError(f"STEPControl_Writer failed with status {status}")
    t_step = time.perf_counter()

    stl_sec = 0.0
    if stl_path is not None:
        t_stl0 = time.perf_counter()
        BRepMesh_IncrementalMesh(final_shape, 0.05, False, 0.5, True)
        stl_writer = StlAPI_Writer()
        stl_writer.ASCIIMode = False
        stl_writer.Write(final_shape, str(stl_path))
        stl_sec = time.perf_counter() - t_stl0

    return {
        "cad_mode": cad_mode,
        "input_box_count": len(boxes),
        "exported_solid_count": solid_count,
        "step_file_bytes": step_path.stat().st_size,
        "primitive_build_sec": round(t_prim - t0, 4),
        "assemble_or_fuse_sec": round(t_assemble - t_prim, 4),
        "step_write_sec": round(t_step - t_assemble, 4),
        "stl_write_sec": round(stl_sec, 4),
        "cad_total_sec": round(time.perf_counter() - t0, 4),
    }


def vbs_header_lines(
    design_name: str,
    material_name: str,
    material_eps: float,
    material_tan_delta: float,
    material_conductivity: float = 0.0,
) -> list[str]:
    return [
        "Option Explicit",
        "Dim oAnsoftApp",
        "Dim oDesktop",
        "Dim oProject",
        "Dim oDesign",
        "Dim oEditor",
        "Dim oDefinitionManager",
        "",
        'Set oAnsoftApp = CreateObject("Ansoft.ElectronicsDesktop")',
        "Set oDesktop = oAnsoftApp.GetAppDesktop()",
        "oDesktop.RestoreWindow",
        "Set oProject = oDesktop.NewProject()",
        f'oProject.InsertDesign "HFSS", "{design_name}", "DrivenModal", ""',
        f'Set oDesign = oProject.SetActiveDesign("{design_name}")',
        "Set oDefinitionManager = oProject.GetDefinitionManager()",
        f'If Not oDefinitionManager.DoesMaterialExist("{material_name}") Then',
        (
            f'  oDefinitionManager.AddMaterial Array("NAME:{material_name}", '
            '"CoordinateSystemType:=", "Cartesian", '
            'Array("NAME:AttachedData"), Array("NAME:ModifierData"), '
            f'"permittivity:=", "{material_eps:.12g}", '
            f'"conductivity:=", "{material_conductivity:.12g}", '
            f'"dielectric_loss_tangent:=", "{material_tan_delta:.12g}")'
        ),
        "End If",
        'Set oEditor = oDesign.SetActiveEditor("3D Modeler")',
        "",
    ]


def write_vbs_for_step_import(
    vbs_path: Path,
    step_path: Path,
    project_path: Path,
    design_name: str,
    material_name: str,
    material_eps: float,
    material_tan_delta: float,
) -> None:
    lines = vbs_header_lines(
        design_name=design_name,
        material_name=material_name,
        material_eps=material_eps,
        material_tan_delta=material_tan_delta,
    )
    lines.extend(
        [
            'oEditor.Import Array( _',
            '  "NAME:NativeBodyParameters", _',
            '  "HealOption:=", 0, _',
            '  "CheckModel:=", false, _',
            '  "Options:=", "-1", _',
            '  "FileType:=", "UnRecognized", _',
            '  "MaxStitchTol:=", -1, _',
            '  "ImportFreeSurfaces:=", false, _',
            '  "GroupByAssembly:=", false, _',
            '  "CreateGroup:=", false, _',
            '  "STLFileUnit:=", "Auto", _',
            '  "MergeFacesAngle:=", 0.02, _',
            '  "HealSTL:=", false, _',
            '  "ReduceSTL:=", false, _',
            '  "ReduceMaxError:=", 0, _',
            '  "ReducePercentage:=", 100, _',
            '  "PointCoincidenceTol:=", 1E-06, _',
            '  "CreateSubsheet:=", false, _',
            '  "UseNative:=", false, _',
            f'  "SourceFile:=", "{step_path}")',
            "",
            "Dim numObj, idx, allSolids()",
            "numObj = oEditor.GetNumObjects()",
            "If numObj > 0 Then",
            "  ReDim allSolids(numObj - 1)",
            "  For idx = 0 To numObj - 1",
            "    allSolids(idx) = oEditor.GetObjectName(idx)",
            "  Next",
            '  oEditor.AssignMaterial Array( _',
            '    "NAME:Selections", _',
            '    "AllowRegionDependentPartSelectionForPMLCreation:=", true, _',
            '    "AllowRegionDependentPartSelectionForBahCreation:=", true, _',
            '    "Selections:=", Join(allSolids, ",")), _',
            '  Array( _',
            '    "NAME:Attributes", _',
            f'    "MaterialValue:=", Chr(34) & "{material_name}" & Chr(34), _',
            '    "SolveInside:=", true, _',
            '    "IsMaterialEditable:=", true, _',
            '    "UseMaterialAppearance:=", false, _',
            '    "IsLightweight:=", false)',
            "End If",
            "",
            "oEditor.FitAll",
            f'oProject.SaveAs "{project_path}", True',
        ]
    )
    vbs_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def vbs_create_box_line(box: BoxSpec, material_name: str) -> str:
    return (
        'oEditor.CreateBox Array("NAME:BoxParameters", '
        f'"XPosition:=", "{box.x:.6f} mm", '
        f'"YPosition:=", "{box.y:.6f} mm", '
        f'"ZPosition:=", "{box.z:.6f} mm", '
        f'"XSize:=", "{box.dx:.6f} mm", '
        f'"YSize:=", "{box.dy:.6f} mm", '
        f'"ZSize:=", "{box.dz:.6f} mm"), '
        f'Array("NAME:Attributes", "Name:=", "{box.name}", "Flags:=", "", '
        '"Color:=", "(143 175 143)", "Transparency:=", 0, '
        '"PartCoordinateSystem:=", "Global", "UDMId:=", "", '
        f'"MaterialValue:=", "" & Chr(34) & "{material_name}" & Chr(34) & "", '
        '"SurfaceMaterialValue:=", "" & Chr(34) & "" & Chr(34) & "", '
        '"SolveInside:=", true, "IsMaterialEditable:=", true, '
        '"UseMaterialAppearance:=", false, "IsLightweight:=", false)'
    )


def vbs_mirror_all_lines() -> list[str]:
    return [
        "Dim numMir, mIdx, mirList()",
        "Sub MirrorAll(nx, ny, nz)",
        "  numMir = oEditor.GetNumObjects()",
        "  If numMir > 0 Then",
        "    ReDim mirList(numMir - 1)",
        "    For mIdx = 0 To numMir - 1",
        "      mirList(mIdx) = oEditor.GetObjectName(mIdx)",
        "    Next",
        '    oEditor.DuplicateMirror Array("NAME:Selections", "Selections:=", Join(mirList, ","), _',
        '      "NewPartsModelFlag:=", "Model"), _',
        '    Array("NAME:DuplicateToMirrorParameters", _',
        '      "DuplicateMirrorBaseX:=", "0 mm", "DuplicateMirrorBaseY:=", "0 mm", "DuplicateMirrorBaseZ:=", "0 mm", _',
        '      "DuplicateMirrorNormalX:=", nx, "DuplicateMirrorNormalY:=", ny, "DuplicateMirrorNormalZ:=", nz), _',
        '    Array("NAME:Options", "DuplicateAssignments:=", true), _',
        '    Array("CreateGroupsForNewObjects:=", false)',
        "  End If",
        "End Sub",
        'MirrorAll "1 mm", "0 mm", "0 mm"',
        'MirrorAll "0 mm", "1 mm", "0 mm"',
        'MirrorAll "0 mm", "0 mm", "1 mm"',
    ]


def write_vbs_for_boxes(
    vbs_path: Path,
    boxes: list[BoxSpec],
    project_path: Path,
    design_name: str,
    material_name: str,
    material_eps: float,
    material_tan_delta: float,
    mirror_after_boxes: bool = False,
    post_mirror_boxes: list[BoxSpec] | None = None,
) -> None:
    lines = vbs_header_lines(
        design_name=design_name,
        material_name=material_name,
        material_eps=material_eps,
        material_tan_delta=material_tan_delta,
    )
    for box in boxes:
        lines.append(vbs_create_box_line(box, material_name))
    if mirror_after_boxes:
        lines.append("")
        lines.extend(vbs_mirror_all_lines())
    if post_mirror_boxes:
        lines.append("")
        for box in post_mirror_boxes:
            lines.append(vbs_create_box_line(box, material_name))
    lines.append("")
    lines.append("oEditor.FitAll")
    lines.append(f'oProject.SaveAs "{project_path}", True')
    vbs_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_selected_curve_artifacts(
    output_dir: Path,
    curve_base_name: str,
    f0_ghz: float,
    a_mm: float,
    c_mm: float,
    material_eps: float,
    b_lookup: list[float],
    eps_lookup: list[float],
    b_by_shell: list[float],
    mapped_eps: list[float],
    b_selection: str = "quantized",
) -> dict[str, str | None]:
    by_b = sorted(zip(b_lookup, eps_lookup))
    svg_path = output_dir / f"{curve_base_name}_permittivity_vs_b.svg"
    png_path = output_dir / f"{curve_base_name}_permittivity_vs_b.png"
    width, height = 960, 620
    ml, mr, mt, mb = 92, 42, 74, 78
    pw, ph = width - ml - mr, height - mt - mb
    xs = [pair[0] for pair in by_b]
    ys = [pair[1] for pair in by_b]
    b_steps = [xs[i + 1] - xs[i] for i in range(len(xs) - 1) if xs[i + 1] > xs[i]]
    nominal_step = min(b_steps) if b_steps else 0.0
    x_min, x_max = min(xs), max(xs)
    y_min = min(min(ys), 1.0) - 0.05
    y_max = max(max(ys), material_eps, 2.0) + 0.05

    def x_px(val: float) -> float:
        return ml + (val - x_min) / max(x_max - x_min, 1e-12) * pw

    def y_px(val: float) -> float:
        return mt + (y_max - val) / max(y_max - y_min, 1e-12) * ph

    poly = " ".join(f"{x_px(b):.2f},{y_px(e):.2f}" for b, e in by_b)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<style>text{font-family:Arial,sans-serif;fill:#111827}.axis{stroke:#374151;stroke-width:1.2}.grid{stroke:#e5e7eb;stroke-width:1}</style>',
        f'<text x="{width / 2:.1f}" y="32" text-anchor="middle" font-size="20" font-weight="bold">'
        f'{html.escape(f"Effective Permittivity vs b (a={a_mm:g} mm, c={c_mm:g} mm, f0={f0_ghz:g} GHz)")}</text>',
        f'<text x="{width / 2:.1f}" y="{height - 22}" text-anchor="middle" font-size="15">'
        f'{html.escape(f"Central cube side b (mm) — stepped sweep ({len(by_b)} points, step ~{nominal_step:.2g} mm)")}</text>',
        f'<text x="24" y="{height / 2:.1f}" text-anchor="middle" font-size="15" transform="rotate(-90 24 {height / 2:.1f})">Effective relative permittivity</text>',
        f'<rect x="{ml}" y="{y_px(2.0):.2f}" width="{pw}" height="{max(0.0, y_px(1.0) - y_px(2.0)):.2f}" fill="#dbeafe" fill-opacity="0.35"/>',
    ]
    for idx in range(6):
        r = idx / 5.0
        xv = x_min + r * (x_max - x_min)
        yv = y_min + r * (y_max - y_min)
        xp = ml + r * pw
        yp = mt + (1.0 - r) * ph
        parts.extend(
            [
                f'<line class="grid" x1="{xp:.2f}" y1="{mt}" x2="{xp:.2f}" y2="{mt + ph}"/>',
                f'<line class="grid" x1="{ml}" y1="{yp:.2f}" x2="{ml + pw}" y2="{yp:.2f}"/>',
                f'<text x="{xp:.2f}" y="{mt + ph + 24}" text-anchor="middle" font-size="12">{xv:.2f}</text>',
                f'<text x="{ml - 12}" y="{yp + 4:.2f}" text-anchor="end" font-size="12">{yv:.2f}</text>',
            ]
        )
    parts.extend(
        [
            f'<line class="axis" x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt + ph}"/>',
            f'<line class="axis" x1="{ml}" y1="{mt + ph}" x2="{ml + pw}" y2="{mt + ph}"/>',
            f'<line x1="{ml}" y1="{y_px(material_eps):.2f}" x2="{ml + pw}" y2="{y_px(material_eps):.2f}" stroke="#111827" stroke-width="1.3" stroke-dasharray="7 5"/>',
            f'<text x="{ml + pw - 4}" y="{y_px(material_eps) - 5:.2f}" text-anchor="end" font-size="11">material eps_r={material_eps:.3f}</text>',
            f'<polyline fill="none" stroke="#2563eb" stroke-width="2.2" points="{poly}"/>',
        ]
    )
    for b_p, e_p in by_b:
        parts.append(
            f'<circle cx="{x_px(b_p):.2f}" cy="{y_px(e_p):.2f}" r="2.6" fill="#2563eb"/>'
        )
    for b_s, e_s in zip(b_by_shell, mapped_eps):
        parts.append(
            f'<circle cx="{x_px(b_s):.2f}" cy="{y_px(e_s):.2f}" r="4.6" fill="#dc2626" stroke="#ffffff" stroke-width="1.1"/>'
        )
    unique_selected_b = len({round(v, 9) for v in b_by_shell})
    layer_legend = (
        f"Selected lens layers ({len(b_by_shell)} layers quantized to {unique_selected_b} stepped b values)"
        if b_selection == "quantized"
        else f"Selected lens layers ({len(b_by_shell)} layers interpolated from curve)"
    )
    parts.extend(
        [
            f'<line x1="{ml + 18}" y1="{mt + 20}" x2="{ml + 43}" y2="{mt + 20}" stroke="#2563eb" stroke-width="2.5"/>',
            f'<circle cx="{ml + 30}" cy="{mt + 20}" r="2.6" fill="#2563eb"/>',
            f'<text x="{ml + 51}" y="{mt + 24}" font-size="12">Unit-cell stepped curve eps_eff(b) ({len(by_b)} b steps)</text>',
            f'<circle cx="{ml + 30}" cy="{mt + 42}" r="4.6" fill="#dc2626"/>',
            f'<text x="{ml + 51}" y="{mt + 46}" font-size="12">{html.escape(layer_legend)}</text>',
            "</svg>",
        ]
    )
    svg_path.write_text("\n".join(parts) + "\n", encoding="utf-8")

    png_str: str | None = None
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(8.4, 5.4), dpi=180)
        ax.axhspan(1.0, 2.0, color="#dbeafe", alpha=0.45, label="Luneburg target band [1.0, 2.0]")
        ax.axhline(material_eps, color="#111827", linestyle="--", linewidth=1.2, label=f"Material eps_r = {material_eps:.3f}")
        ax.plot(xs, ys, "-o", color="#2563eb", linewidth=2.0, markersize=4.0, label=f"Stepped unit-cell curve ({len(by_b)} points, step ~{nominal_step:.2g} mm)")
        ax.scatter(b_by_shell, mapped_eps, color="#dc2626", edgecolor="#ffffff", s=46, zorder=5, label=layer_legend)
        ax.set_title(f"Effective Permittivity vs b (a={a_mm:g} mm, c={c_mm:g} mm, f0={f0_ghz:g} GHz)")
        ax.set_xlabel("Central cube side b (mm)")
        ax.set_ylabel("Effective relative permittivity")
        ax.grid(True, linestyle=":", alpha=0.6)
        ax.legend(loc="upper left", fontsize=8.5)
        fig.tight_layout()
        fig.savefig(png_path)
        plt.close(fig)
        png_str = str(png_path.resolve())
    except Exception:
        png_str = None

    return {
        "curve_svg": str(svg_path.resolve()),
        "curve_png": png_str,
    }


def write_english_readme(
    readme_path: Path,
    f0_ghz: float,
    f_min_ghz: float | None,
    f_max_ghz: float | None,
    a_mm: float,
    c_mm: float,
    layer_count: int,
    geometry: str,
    method: str,
    mode_detail: str,
    material_name: str,
    material_eps: float,
    material_tan_delta: float,
    b_variation_count: int,
    b_step_est: float,
    cell_count: int,
    b_lookup: list[float],
    eps_lookup: list[float],
    radii: list[float],
    target_eps: list[float],
    b_by_shell: list[float],
    mapped_eps: list[float],
    shell_counts: list[int],
    project_file_name: str,
    unitcell_file_name: str | None,
    curve_svg_name: str,
    curve_png_name: str | None,
    b_selection: str = "quantized",
) -> None:
    radius_mm = layer_count * a_mm
    band_str = (
        f"{f_min_ghz:g} - {f_max_ghz:g} GHz"
        if (f_min_ghz is not None and f_max_ghz is not None)
        else f"{f0_ghz:g} GHz (single operating frequency)"
    )
    geom_desc = (
        "Complete Spherical Lens (1/8 octant + DuplicateMirror x3)"
        if (geometry == "full" and mode_detail == "mirror")
        else (f"Complete Spherical Lens ({mode_detail})" if geometry == "full" else "1/8 Octant Lens")
    )
    unique_selected_b = len({round(v, 9) for v in b_by_shell})
    max_eps_err = max(
        (abs(m - t) for m, t in zip(mapped_eps, target_eps)),
        default=0.0,
    )
    selection_desc = (
        f"`quantized` (snapped to discrete stepped `b` list; `{unique_selected_b}` unique `b` values, max `|Delta eps| = {max_eps_err:.4f}`)"
        if b_selection == "quantized"
        else f"`interpolated` (continuous linear interpolation; max `|Delta eps| = {max_eps_err:.4f}`)"
    )
    per_layer_intro = (
        f"During unit-cell simulation, central cube side `b` increases in steps (`{b_variation_count}` discrete points, step `~{b_step_est:.2g} mm`). "
        f"For the `{layer_count}`-layer Luneburg lens, each layer's `b` is **quantized to the nearest available value in that stepped `b` list** (minimizing `|eps_eff - eps_target|`):"
        if b_selection == "quantized"
        else (
            f"During unit-cell simulation, central cube side `b` increases in steps (`{b_variation_count}` discrete points, step `~{b_step_est:.2g} mm`). "
            f"For the `{layer_count}`-layer Luneburg lens, `{layer_count}` values of `b` are linearly interpolated from that curve:"
        )
    )
    lines = [
        "# Luneburg Lens Design Summary",
        "",
        "## Design Specifications",
        "",
        "| Parameter | Value |",
        "|---|---|",
        f"| Center Frequency (`f0`) | `{f0_ghz:g} GHz` |",
        f"| Operating Band | `{band_str}` |",
        f"| Layer Count (`N`) | `{layer_count}` |",
        f"| Unit-Cell Pitch (`a`) | `{a_mm:g} mm` |",
        f"| Cross Arm Width (`c`) | `{c_mm:g} mm` |",
        f"| Lens Radius (`R = N * a`) | `{radius_mm:g} mm` (Diameter `{2 * radius_mm:g} mm`) |",
        f"| Material Name | `{material_name}` |",
        f"| Material Relative Permittivity (`eps_r`) | `{material_eps:g}` |",
        f"| Material Loss Tangent (`tan_delta`) | `{material_tan_delta:g}` |",
        f"| Geometry & Build Method | `{geom_desc}` via `{method.upper()}` |",
        f"| Total Unit Cells | `{cell_count}` |",
        f"| Layer `b` Selection | {selection_desc} |",
        f"| Layer-to-`b` Variation Constraint | `PASS` (`N = {layer_count} <= {b_variation_count}` stepped `b` points, step `~{b_step_est:.2g} mm`) |",
        "",
        "## Deliverable Files",
        "",
        "- **Design Summary & Per-Layer Table**: `README.md`",
        "- **Selected Unit-Cell HFSS Project (Three-Axis Cross + Cube)**: "
        + (f"`{unitcell_file_name}`" if unitcell_file_name else "_Not bundled in this run (pass `--unitcell-aedt`)._"),
        f"- **Complete Spherical Lens HFSS Project**: `{project_file_name}`",
        f"- **Effective Permittivity vs Stepped `b` Curve**: `{curve_png_name}` / `{curve_svg_name}`"
        if curve_png_name
        else f"- **Effective Permittivity vs Stepped `b` Curve**: `{curve_svg_name}`",
        "",
        "## Per-Layer Permittivity Table",
        "",
        per_layer_intro,
        "",
        "| Layer | Center Radius `r` (mm) | Target Permittivity `eps_target` | Selected `b` (mm) | Layer Permittivity `eps_eff` | Error `Delta eps` | Cell Count |",
        "|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for idx in range(layer_count):
        delta_eps = mapped_eps[idx] - target_eps[idx]
        lines.append(
            f"| {idx + 1} | {radii[idx]:.3f} | {target_eps[idx]:.4f} | "
            f"{b_by_shell[idx]:.4f} | {mapped_eps[idx]:.4f} | {delta_eps:+.4f} | {shell_counts[idx]} |"
        )
    lines.extend(
        [
            "",
            "## Validated Unit-Cell Permittivity Curve (Stepped `b`)",
            "",
            "Full stepped unit-cell simulation table for reuse when only layer count `N` changes (`--from-readme README.md --layer-count <N>`):",
            "",
            "| `b` (mm) | Effective Permittivity `eps_eff` |",
            "|---:|---:|",
        ]
    )
    for b_val, eps_val in sorted(zip(b_lookup, eps_lookup)):
        lines.append(f"| {b_val:.4f} | {eps_val:.6f} |")
    lines.append("")
    readme_path.write_text("\n".join(lines), encoding="utf-8")


def run_hfss_vbs(
    ansysedt: Path,
    vbs_path: Path,
    headless: bool,
    log_path: Path,
) -> tuple[int, float, str]:
    cmd = [str(ansysedt)]
    if headless:
        cmd.append("-ng")
    cmd.extend(["-RunScriptAndExit", str(vbs_path)])

    t0 = time.perf_counter()
    completed = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )
    elapsed = time.perf_counter() - t0
    combined = (completed.stdout or "") + ("\n" + completed.stderr if completed.stderr else "")
    log_path.write_text(combined, encoding="utf-8")
    return completed.returncode, elapsed, combined


def verify_aedt_and_log(
    project_path: Path,
    design_name: str,
    material_name: str,
    hfss_log_path: Path,
) -> dict[str, object]:
    exists = project_path.is_file()
    info: dict[str, object] = {
        "project_exists": exists,
        "project_bytes": project_path.stat().st_size if exists else 0,
    }
    if exists:
        text = project_path.read_text(encoding="latin-1", errors="ignore")
        info["has_design_name"] = f"DesignName='{design_name}'" in text or design_name in text
        info["has_material"] = f"$begin '{material_name}'" in text
        info["core_object_matches"] = len(re.findall(r"Name='Core_", text))
        info["barx_object_matches"] = len(re.findall(r"Name='BarX_", text))
        info["bary_object_matches"] = len(re.findall(r"Name='BarY_", text))
        info["barz_object_matches"] = len(re.findall(r"Name='BarZ_", text))
        info["part_entry_matches"] = len(re.findall(r"\$begin 'GeometryPart'", text))

    aedt_script_log = project_path.with_suffix(".log")
    log_texts = []
    for candidate in (hfss_log_path, aedt_script_log):
        if candidate.is_file():
            log_texts.append(candidate.read_text(encoding="utf-8", errors="ignore"))
    merged_log = "\n".join(log_texts)
    info["log_has_error"] = bool(
        re.search(r"Script Error|\[error\]|Fatal", merged_log, re.IGNORECASE)
    )
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--method",
        choices=("vbs", "cad"),
        default="vbs",
        help="Modeling backend: 'vbs' (Python->CreateBox VBS, default) or 'cad' (STEP import).",
    )
    parser.add_argument(
        "--geometry",
        choices=("full", "octant"),
        default="full",
        help="Lens geometry scope: 'full' (complete sphere, default) or 'octant' (1/8 lens).",
    )
    parser.add_argument(
        "--full-mode",
        choices=("mirror", "hybrid", "direct"),
        default="mirror",
        help="For --geometry full with --method vbs: 'mirror' (1/8 mirrored x3, default), 'hybrid', or 'direct'.",
    )
    parser.add_argument(
        "--cad-mode",
        choices=("fuse", "compound"),
        default="fuse",
        help="STEP assembly mode for --method cad: 'fuse' (single watertight solid, default) or 'compound'.",
    )
    parser.add_argument("--export-stl", action="store_true", help="Also export binary STL in CAD mode.")
    parser.add_argument(
        "--from-readme",
        type=Path,
        help="Reuse f0, a, c, material, stepped-b curve, and unit-cell AEDT from an existing README.md (for layer-count-only rebuilds without re-simulating the unit cell).",
    )
    parser.add_argument("--f0-GHz", type=float)
    parser.add_argument("--f-min-GHz", type=float, help="Optional band lower edge in GHz for README.")
    parser.add_argument("--f-max-GHz", type=float, help="Optional band upper edge in GHz for README.")
    parser.add_argument("--A-mm", type=float)
    parser.add_argument("--c-mm", type=float)
    parser.add_argument("--layer-count", required=True, type=int)
    parser.add_argument("--material-name", type=str)
    parser.add_argument("--material-eps", type=float)
    parser.add_argument("--material-tan-delta", type=float)
    parser.add_argument("--lookup-file", type=Path)
    parser.add_argument(
        "--unitcell-aedt",
        type=Path,
        help="Optional path to the selected-A unit-cell HFSS .aedt file to archive into output-dir.",
    )
    parser.add_argument(
        "--lookup-mode",
        choices=("file", "preview_fallback"),
        default="file",
        help="Use 'file' (required for final designs) or 'preview_fallback' (explicit preview/benchmark only).",
    )
    parser.add_argument(
        "--b-selection",
        choices=("quantized", "interpolated"),
        default="quantized",
        help="How to choose each layer's b: 'quantized' (default, snap to discrete stepped b list minimizing |eps_eff - eps_target|) or 'interpolated' (continuous linear interpolation).",
    )
    parser.add_argument("--allow-clip", action="store_true")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument(
        "--work-dir",
        type=Path,
        help="Optional working directory for intermediate VBS/logs (defaults to temp dir so output-dir stays clean).",
    )
    parser.add_argument("--run-label", type=str, default="")
    parser.add_argument("--ansysedt", type=Path)
    parser.add_argument("--no-run-hfss", action="store_true")
    parser.add_argument("--gui", action="store_true", help="Run HFSS with GUI instead of -ng.")
    args = parser.parse_args()

    if args.from_readme is not None:
        if not args.from_readme.is_file():
            parser.error(f"--from-readme file not found: {args.from_readme}")
        rm = parse_readme_metadata(args.from_readme)
        for field in (
            "f0_GHz",
            "f_min_GHz",
            "f_max_GHz",
            "A_mm",
            "c_mm",
            "material_name",
            "material_eps",
            "material_tan_delta",
            "unitcell_aedt",
        ):
            if getattr(args, field) is None and field in rm:
                setattr(args, field, rm[field])
        if args.lookup_file is None:
            args.lookup_file = args.from_readme

    missing = [
        flag
        for attr, flag in (
            ("f0_GHz", "--f0-GHz"),
            ("A_mm", "--A-mm"),
            ("c_mm", "--c-mm"),
            ("material_name", "--material-name"),
            ("material_eps", "--material-eps"),
            ("material_tan_delta", "--material-tan-delta"),
        )
        if getattr(args, attr) is None
    ]
    if missing:
        parser.error(f"Missing required arguments: {', '.join(missing)}")

    if args.A_mm <= 0 or args.c_mm <= 0 or args.c_mm > args.A_mm:
        parser.error("Require 0 < c_mm <= A_mm.")
    if args.layer_count < 1:
        parser.error("Require layer-count >= 1.")

    total_t0 = time.perf_counter()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    b_lookup, eps_lookup, lookup_source = load_lookup_curve(
        lookup_file=args.lookup_file,
        lookup_mode=args.lookup_mode,
        a_mm=args.A_mm,
        c_mm=args.c_mm,
        material_eps=args.material_eps,
    )
    radii, target_eps, b_by_shell, mapped_eps, clipped = map_luneburg_shells(
        a_mm=args.A_mm,
        c_mm=args.c_mm,
        layer_count=args.layer_count,
        b_lookup=b_lookup,
        eps_lookup=eps_lookup,
        allow_clip=args.allow_clip,
        b_selection=args.b_selection,
    )

    freq_str = f"{args.f0_GHz:g}"
    a_str = f"{args.A_mm:g}"
    freq_design_tag = f"F{freq_str}".replace(".", "p")
    lens_base_name = f"F{freq_str}_Luneburg_L{args.layer_count}"
    unitcell_base_name = f"F{freq_str}_Unitcell_a{a_str}"
    if args.run_label:
        lens_base_name = f"{lens_base_name}_{args.run_label}"
    design_name = f"{freq_design_tag}_Luneburg_L{args.layer_count}"

    temp_work_obj: tempfile.TemporaryDirectory[str] | None = None
    if args.work_dir is not None:
        work_dir = args.work_dir
        work_dir.mkdir(parents=True, exist_ok=True)
    else:
        temp_work_obj = tempfile.TemporaryDirectory(prefix="autolens_build_")
        work_dir = Path(temp_work_obj.name)

    t_grid0 = time.perf_counter()
    mirror_after_boxes = False
    post_mirror_boxes: list[BoxSpec] | None = None

    if args.geometry == "octant":
        boxes, cell_count, shell_counts = generate_lens_boxes(
            a_mm=args.A_mm,
            c_mm=args.c_mm,
            layer_count=args.layer_count,
            b_by_shell=b_by_shell,
            full_sphere=False,
        )
    elif args.method == "vbs" and args.full_mode == "mirror":
        boxes, oct_cells, oct_shells = generate_lens_boxes(
            a_mm=args.A_mm,
            c_mm=args.c_mm,
            layer_count=args.layer_count,
            b_by_shell=b_by_shell,
            full_sphere=False,
        )
        cell_count = oct_cells * 8
        shell_counts = [cnt * 8 for cnt in oct_shells]
        mirror_after_boxes = True
    elif args.method == "vbs" and args.full_mode == "hybrid":
        # Mirror only 1/8 cores (never touch symmetry planes), then add
        # continuous full-span merged X/Y/Z bars across [-R, +R].
        boxes, oct_cells, oct_shells = generate_lens_boxes(
            a_mm=args.A_mm,
            c_mm=args.c_mm,
            layer_count=args.layer_count,
            b_by_shell=b_by_shell,
            full_sphere=False,
            include_bars=False,
            include_cores=True,
        )
        post_mirror_boxes, cell_count, shell_counts = generate_lens_boxes(
            a_mm=args.A_mm,
            c_mm=args.c_mm,
            layer_count=args.layer_count,
            b_by_shell=b_by_shell,
            full_sphere=True,
            include_bars=True,
            include_cores=False,
        )
        mirror_after_boxes = True
    else:
        boxes, cell_count, shell_counts = generate_lens_boxes(
            a_mm=args.A_mm,
            c_mm=args.c_mm,
            layer_count=args.layer_count,
            b_by_shell=b_by_shell,
            full_sphere=True,
        )
    grid_sec = time.perf_counter() - t_grid0

    vbs_path = work_dir / f"{lens_base_name}.vbs"
    project_path = args.output_dir / f"{lens_base_name}.aedt"
    hfss_log_path = work_dir / f"{lens_base_name}_hfss.log"

    step_path: Path | None = None
    stl_path: Path | None = None
    cad_stats: dict[str, object] | None = None

    t_prep0 = time.perf_counter()
    if args.method == "cad":
        step_path = args.output_dir / f"{lens_base_name}.step"
        stl_path = (
            args.output_dir / f"{lens_base_name}.stl" if args.export_stl else None
        )
        cad_stats = export_step_with_ocp(
            boxes=boxes,
            step_path=step_path,
            cad_mode=args.cad_mode,
            stl_path=stl_path,
        )
        write_vbs_for_step_import(
            vbs_path=vbs_path,
            step_path=step_path.resolve(),
            project_path=project_path.resolve(),
            design_name=design_name,
            material_name=args.material_name,
            material_eps=args.material_eps,
            material_tan_delta=args.material_tan_delta,
        )
    else:
        write_vbs_for_boxes(
            vbs_path=vbs_path,
            boxes=boxes,
            project_path=project_path.resolve(),
            design_name=design_name,
            material_name=args.material_name,
            material_eps=args.material_eps,
            material_tan_delta=args.material_tan_delta,
            mirror_after_boxes=mirror_after_boxes,
            post_mirror_boxes=post_mirror_boxes,
        )
    geometry_prep_sec = time.perf_counter() - t_prep0

    curve_artifacts = write_selected_curve_artifacts(
        output_dir=args.output_dir,
        curve_base_name=unitcell_base_name,
        f0_ghz=args.f0_GHz,
        a_mm=args.A_mm,
        c_mm=args.c_mm,
        material_eps=args.material_eps,
        b_lookup=b_lookup,
        eps_lookup=eps_lookup,
        b_by_shell=b_by_shell,
        mapped_eps=mapped_eps,
        b_selection=args.b_selection,
    )

    archived_unitcell_aedt: Path | None = None
    if args.unitcell_aedt is not None:
        if not args.unitcell_aedt.is_file():
            raise FileNotFoundError(
                f"Specified --unitcell-aedt not found: {args.unitcell_aedt}"
            )
        archived_unitcell_aedt = args.output_dir / f"{unitcell_base_name}.aedt"
        if args.unitcell_aedt.resolve() != archived_unitcell_aedt.resolve():
            shutil.copy2(args.unitcell_aedt, archived_unitcell_aedt)

    mode_detail = (
        args.cad_mode
        if args.method == "cad"
        else (args.full_mode if args.geometry == "full" else "octant")
    )
    b_sorted = sorted(b_lookup)
    b_diffs = [b_sorted[i + 1] - b_sorted[i] for i in range(len(b_sorted) - 1) if b_sorted[i + 1] > b_sorted[i]]
    b_step_est = min(b_diffs) if b_diffs else 0.0
    readme_path = args.output_dir / "README.md"
    write_english_readme(
        readme_path=readme_path,
        f0_ghz=args.f0_GHz,
        f_min_ghz=args.f_min_GHz,
        f_max_ghz=args.f_max_GHz,
        a_mm=args.A_mm,
        c_mm=args.c_mm,
        layer_count=args.layer_count,
        geometry=args.geometry,
        method=args.method,
        mode_detail=mode_detail,
        material_name=args.material_name,
        material_eps=args.material_eps,
        material_tan_delta=args.material_tan_delta,
        b_variation_count=len(b_lookup),
        b_step_est=b_step_est,
        cell_count=cell_count,
        b_lookup=b_lookup,
        eps_lookup=eps_lookup,
        radii=radii,
        target_eps=target_eps,
        b_by_shell=b_by_shell,
        mapped_eps=mapped_eps,
        shell_counts=shell_counts,
        project_file_name=project_path.name,
        unitcell_file_name=archived_unitcell_aedt.name if archived_unitcell_aedt else None,
        curve_svg_name=Path(curve_artifacts["curve_svg"]).name,
        curve_png_name=Path(curve_artifacts["curve_png"]).name if curve_artifacts.get("curve_png") else None,
        b_selection=args.b_selection,
    )

    hfss_exit_code: int | None = None
    hfss_exec_sec = 0.0
    verification: dict[str, object] | None = None
    ansysedt_path = args.ansysedt or detect_ansysedt()

    if not args.no_run_hfss:
        if ansysedt_path is None or not ansysedt_path.is_file():
            raise FileNotFoundError(
                "ansysedt.exe not found. Pass --ansysedt <path> or --no-run-hfss."
            )
        hfss_exit_code, hfss_exec_sec, _ = run_hfss_vbs(
            ansysedt=ansysedt_path,
            vbs_path=vbs_path.resolve(),
            headless=not args.gui,
            log_path=hfss_log_path,
        )
        verification = verify_aedt_and_log(
            project_path=project_path,
            design_name=design_name,
            material_name=args.material_name,
            hfss_log_path=hfss_log_path,
        )
        # Clean empty .aedtresults folder and stray HFSS log inside output-dir if any
        results_dir = args.output_dir / f"{lens_base_name}.aedtresults"
        if results_dir.is_dir():
            shutil.rmtree(results_dir, ignore_errors=True)
        aedt_log = args.output_dir / f"{lens_base_name}.log"
        if aedt_log.is_file():
            aedt_log.unlink(missing_ok=True)

    total_sec = time.perf_counter() - total_t0
    emitted_box_count = len(boxes) + (len(post_mirror_boxes) if post_mirror_boxes else 0)
    unique_selected_b = len({round(v, 9) for v in b_by_shell})
    max_eps_err = max(
        (abs(m - t) for m, t in zip(mapped_eps, target_eps)),
        default=0.0,
    )
    print(f"Method: {args.method} | Geometry: {args.geometry} ({mode_detail})")
    print(
        f"Layer b selection: {args.b_selection} "
        f"({unique_selected_b} unique b values across {args.layer_count} layers, max |Delta eps|={max_eps_err:.4f})"
    )
    print(f"Cells: {cell_count}, Emitted CreateBox calls: {emitted_box_count}")
    print(f"Lens AEDT: {project_path.resolve()}")
    if archived_unitcell_aedt:
        print(f"Unitcell AEDT: {archived_unitcell_aedt.resolve()}")
    print(f"Curve PNG: {curve_artifacts.get('curve_png')}")
    print(f"Curve SVG: {curve_artifacts.get('curve_svg')}")
    print(f"README: {readme_path.resolve()}")
    print(
        f"Timing: prep={geometry_prep_sec:.2f}s, "
        f"hfss={hfss_exec_sec:.2f}s, total={total_sec:.2f}s"
    )
    if verification:
        print(f"Verification: {json.dumps(verification)}")
        if not verification["project_exists"] or verification["log_has_error"]:
            if temp_work_obj:
                temp_work_obj.cleanup()
            return 1
    if temp_work_obj:
        temp_work_obj.cleanup()
    return 0 if (hfss_exit_code in (None, 0)) else hfss_exit_code


if __name__ == "__main__":
    raise SystemExit(main())
