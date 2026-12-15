#!/usr/bin/env python3
"""Automate HFSS unit-cell modeling, Floquet-port simulation, and S-CSV export.

Builds the three-axis cross + central cube unit cell with design variables
(a, b, c, air_pad), Primary/Secondary periodic boundaries, Floquet ports with
de-embedding back to the unit-cell faces, a DrivenModal adaptive setup with
mesh convergence, and a parametric sweep over central cube side b.
Exports the 4 standard real/imaginary S-parameter CSVs consumed by
extract_nrw_from_hfss.py.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path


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


def parse_b_values(raw: str) -> list[float]:
    vals = []
    for tok in raw.split(","):
        s = tok.strip()
        if s:
            vals.append(float(s))
    if not vals:
        raise ValueError("Empty --b-values list.")
    return sorted(set(round(v, 6) for v in vals))


def write_unitcell_vbs(
    vbs_path: Path,
    project_path: Path,
    s_dir: Path,
    design_name: str,
    f0_ghz: float,
    f_min_ghz: float,
    f_max_ghz: float,
    a_mm: float,
    c_mm: float,
    b_values_mm: list[float],
    air_pad_mm: float,
    material_name: str,
    material_eps: float,
    material_tan_delta: float,
    max_delta_s: float,
    max_passes: int,
    solve: bool,
) -> None:
    b_init = b_values_mm[0]
    b_list_expr = " ".join(f"{v:g}mm" for v in b_values_mm)
    single_freq = abs(f_max_ghz - f_min_ghz) < 1e-9

    # Ensure s_dir exists before HFSS writes CSVs
    s_dir.mkdir(parents=True, exist_ok=True)

    if single_freq:
        sweep_block = [
            'oAnalysis.InsertFrequencySweep "Setup1", Array( _',
            '  "NAME:Sweep", _',
            '  "IsEnabled:=", true, _',
            '  "RangeType:=", "SinglePoints", _',
            f'  "RangeStart:=", "{f0_ghz:g}GHz", _',
            f'  "RangeEnd:=", "{f0_ghz:g}GHz", _',
            '  "SaveSingleField:=", false, _',
            '  "Type:=", "Discrete", _',
            '  "SaveFields:=", false, _',
            '  "SaveRadFields:=", false)',
        ]
    else:
        sweep_block = [
            'oAnalysis.InsertFrequencySweep "Setup1", Array( _',
            '  "NAME:Sweep", _',
            '  "IsEnabled:=", true, _',
            '  "RangeType:=", "LinearCount", _',
            f'  "RangeStart:=", "{f_min_ghz:g}GHz", _',
            f'  "RangeEnd:=", "{f_max_ghz:g}GHz", _',
            '  "RangeCount:=", 11, _',
            '  "Type:=", "Interpolating", _',
            '  "SaveFields:=", false, _',
            '  "SaveRadFields:=", false, _',
            '  "InterpTolerance:=", 0.5, _',
            '  "InterpMaxSolns:=", 50, _',
            '  "InterpMinSolns:=", 0, _',
            '  "InterpMinSubranges:=", 1, _',
            '  "ExtrapToDC:=", false)',
        ]

    lines = [
        "Option Explicit",
        "Dim oAnsoftApp, oDesktop, oProject, oDesign, oEditor",
        "Dim oDefMgr, oBoundary, oAnalysis, oOpti, oReport",
        "Dim fXneg, fXpos, fYneg, fYpos, fZpos, fZneg",
        "",
        'Set oAnsoftApp = CreateObject("Ansoft.ElectronicsDesktop")',
        "Set oDesktop = oAnsoftApp.GetAppDesktop()",
        "oDesktop.RestoreWindow",
        "Set oProject = oDesktop.NewProject()",
        f'oProject.InsertDesign "HFSS", "{design_name}", "DrivenModal", ""',
        f'Set oDesign = oProject.SetActiveDesign("{design_name}")',
        "Set oDefMgr = oProject.GetDefinitionManager()",
        f'If Not oDefMgr.DoesMaterialExist("{material_name}") Then',
        (
            f'  oDefMgr.AddMaterial Array("NAME:{material_name}", '
            '"CoordinateSystemType:=", "Cartesian", '
            'Array("NAME:AttachedData"), Array("NAME:ModifierData"), '
            f'"permittivity:=", "{material_eps:.12g}", '
            '"conductivity:=", "0", '
            f'"dielectric_loss_tangent:=", "{material_tan_delta:.12g}")'
        ),
        "End If",
        "",
        "' Design variables (a=pitch, c=arm width, b=central cube side, air_pad=port offset)",
        'oDesign.ChangeProperty Array("NAME:AllTabs", Array("NAME:LocalVariableTab", _',
        '  Array("NAME:PropServers", "LocalVariables"), _',
        '  Array("NAME:NewProps", _',
        f'    Array("NAME:a", "PropType:=", "VariableProp", "UserDef:=", true, "Value:=", "{a_mm:g}mm"), _',
        f'    Array("NAME:c", "PropType:=", "VariableProp", "UserDef:=", true, "Value:=", "{c_mm:g}mm"), _',
        f'    Array("NAME:b", "PropType:=", "VariableProp", "UserDef:=", true, "Value:=", "{b_init:g}mm"), _',
        f'    Array("NAME:air_pad", "PropType:=", "VariableProp", "UserDef:=", true, "Value:=", "{air_pad_mm:g}mm"))))',
        "",
        'Set oEditor = oDesign.SetActiveEditor("3D Modeler")',
        "",
        "' Three-axis cross + central cube",
        'oEditor.CreateBox Array("NAME:BoxParameters", "XPosition:=", "-a/2", "YPosition:=", "-c/2", "ZPosition:=", "-c/2", "XSize:=", "a", "YSize:=", "c", "ZSize:=", "c"), _',
        f'  Array("NAME:Attributes", "Name:=", "BarX", "Flags:=", "", "Color:=", "(143 175 143)", "Transparency:=", 0, "PartCoordinateSystem:=", "Global", "UDMId:=", "", "MaterialValue:=", Chr(34) & "{material_name}" & Chr(34), "SolveInside:=", true)',
        'oEditor.CreateBox Array("NAME:BoxParameters", "XPosition:=", "-c/2", "YPosition:=", "-a/2", "ZPosition:=", "-c/2", "XSize:=", "c", "YSize:=", "a", "ZSize:=", "c"), _',
        f'  Array("NAME:Attributes", "Name:=", "BarY", "Flags:=", "", "Color:=", "(143 175 143)", "Transparency:=", 0, "PartCoordinateSystem:=", "Global", "UDMId:=", "", "MaterialValue:=", Chr(34) & "{material_name}" & Chr(34), "SolveInside:=", true)',
        'oEditor.CreateBox Array("NAME:BoxParameters", "XPosition:=", "-c/2", "YPosition:=", "-c/2", "ZPosition:=", "-a/2", "XSize:=", "c", "YSize:=", "c", "ZSize:=", "a"), _',
        f'  Array("NAME:Attributes", "Name:=", "BarZ", "Flags:=", "", "Color:=", "(143 175 143)", "Transparency:=", 0, "PartCoordinateSystem:=", "Global", "UDMId:=", "", "MaterialValue:=", Chr(34) & "{material_name}" & Chr(34), "SolveInside:=", true)',
        'oEditor.CreateBox Array("NAME:BoxParameters", "XPosition:=", "-b/2", "YPosition:=", "-b/2", "ZPosition:=", "-b/2", "XSize:=", "b", "YSize:=", "b", "ZSize:=", "b"), _',
        f'  Array("NAME:Attributes", "Name:=", "Core", "Flags:=", "", "Color:=", "(143 175 143)", "Transparency:=", 0, "PartCoordinateSystem:=", "Global", "UDMId:=", "", "MaterialValue:=", Chr(34) & "{material_name}" & Chr(34), "SolveInside:=", true)',
        'oEditor.Unite Array("NAME:Selections", "Selections:=", "BarX,BarY,BarZ,Core"), Array("NAME:UniteParameters", "KeepOriginals:=", false)',
        'oEditor.ChangeProperty Array("NAME:AllTabs", Array("NAME:Geometry3DAttributeTab", Array("NAME:PropServers", "BarX"), Array("NAME:ChangedProps", Array("NAME:Name", "Value:=", "UnitCell"))))',
        "",
        "' Periodic vacuum airbox extending air_pad beyond +/-a/2 in Z",
        'oEditor.CreateBox Array("NAME:BoxParameters", "XPosition:=", "-a/2", "YPosition:=", "-a/2", "ZPosition:=", "-(a/2 + air_pad)", "XSize:=", "a", "YSize:=", "a", "ZSize:=", "a + 2*air_pad"), _',
        '  Array("NAME:Attributes", "Name:=", "AirBox", "Flags:=", "", "Color:=", "(132 132 193)", "Transparency:=", 0.85, "PartCoordinateSystem:=", "Global", "UDMId:=", "", "MaterialValue:=", Chr(34) & "vacuum" & Chr(34), "SolveInside:=", true)',
        "",
        "' Locate faces on AirBox using numeric coordinates",
        f'fXneg = oEditor.GetFaceByPosition(Array("NAME:FaceParameters", "BodyName:=", "AirBox", "XPosition:=", "{-a_mm/2:g}mm", "YPosition:=", "0mm", "ZPosition:=", "0mm"))',
        f'fXpos = oEditor.GetFaceByPosition(Array("NAME:FaceParameters", "BodyName:=", "AirBox", "XPosition:=", "{a_mm/2:g}mm", "YPosition:=", "0mm", "ZPosition:=", "0mm"))',
        f'fYneg = oEditor.GetFaceByPosition(Array("NAME:FaceParameters", "BodyName:=", "AirBox", "XPosition:=", "0mm", "YPosition:=", "{-a_mm/2:g}mm", "ZPosition:=", "0mm"))',
        f'fYpos = oEditor.GetFaceByPosition(Array("NAME:FaceParameters", "BodyName:=", "AirBox", "XPosition:=", "0mm", "YPosition:=", "{a_mm/2:g}mm", "ZPosition:=", "0mm"))',
        f'fZpos = oEditor.GetFaceByPosition(Array("NAME:FaceParameters", "BodyName:=", "AirBox", "XPosition:=", "0mm", "YPosition:=", "0mm", "ZPosition:=", "{a_mm/2 + air_pad_mm:g}mm"))',
        f'fZneg = oEditor.GetFaceByPosition(Array("NAME:FaceParameters", "BodyName:=", "AirBox", "XPosition:=", "0mm", "YPosition:=", "0mm", "ZPosition:=", "{-(a_mm/2 + air_pad_mm):g}mm"))',
        "",
        'Set oBoundary = oDesign.GetModule("BoundarySetup")',
        f'oBoundary.AssignPrimary Array("NAME:Primary1", "Faces:=", Array(fXneg), _',
        f'  Array("NAME:CoordSysVector", "Origin:=", Array("{-a_mm/2:g}mm", "{-a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm"), "UPos:=", Array("{-a_mm/2:g}mm", "{a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm")), _',
        '  "ReverseV:=", false)',
        f'oBoundary.AssignSecondary Array("NAME:Secondary1", "Faces:=", Array(fXpos), _',
        f'  Array("NAME:CoordSysVector", "Origin:=", Array("{a_mm/2:g}mm", "{-a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm"), "UPos:=", Array("{a_mm/2:g}mm", "{a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm")), _',
        '  "ReverseV:=", true, "Primary:=", "Primary1", "UseScanAngles:=", true, "Phi:=", "0deg", "Theta:=", "0deg")',
        f'oBoundary.AssignPrimary Array("NAME:Primary2", "Faces:=", Array(fYneg), _',
        f'  Array("NAME:CoordSysVector", "Origin:=", Array("{-a_mm/2:g}mm", "{-a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm"), "UPos:=", Array("{a_mm/2:g}mm", "{-a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm")), _',
        '  "ReverseV:=", false)',
        f'oBoundary.AssignSecondary Array("NAME:Secondary2", "Faces:=", Array(fYpos), _',
        f'  Array("NAME:CoordSysVector", "Origin:=", Array("{-a_mm/2:g}mm", "{a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm"), "UPos:=", Array("{a_mm/2:g}mm", "{a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm")), _',
        '  "ReverseV:=", true, "Primary:=", "Primary2", "UseScanAngles:=", true, "Phi:=", "0deg", "Theta:=", "0deg")',
        "",
        "' Floquet ports with de-embedding back to z = +/-a/2",
        'oBoundary.AssignFloquetPort Array("NAME:FloquetPort1", "Faces:=", Array(fZpos), "NumModes:=", 2, _',
        '  "RenormalizeAllTerminals:=", true, "DoDeembed:=", true, "DeembedDist:=", "air_pad", _',
        '  Array("NAME:Modes", _',
        '    Array("NAME:Mode1", "ModeNum:=", 1, "UseIntLine:=", false, "CharImp:=", "Zpi"), _',
        '    Array("NAME:Mode2", "ModeNum:=", 2, "UseIntLine:=", false, "CharImp:=", "Zpi")), _',
        '  "ShowReporterFilter:=", false, "UseScanAngles:=", true, "Phi:=", "0deg", "Theta:=", "0deg", _',
        f'  Array("NAME:LatticeAVector", "Start:=", Array("{-a_mm/2:g}mm", "{-a_mm/2:g}mm", "{a_mm/2 + air_pad_mm:g}mm"), "End:=", Array("{a_mm/2:g}mm", "{-a_mm/2:g}mm", "{a_mm/2 + air_pad_mm:g}mm")), _',
        f'  Array("NAME:LatticeBVector", "Start:=", Array("{-a_mm/2:g}mm", "{-a_mm/2:g}mm", "{a_mm/2 + air_pad_mm:g}mm"), "End:=", Array("{-a_mm/2:g}mm", "{a_mm/2:g}mm", "{a_mm/2 + air_pad_mm:g}mm")), _',
        '  Array("NAME:ModesList", _',
        '    Array("NAME:Mode", "ModeNumber:=", 1, "IndexM:=", 0, "IndexN:=", 0, "KC2:=", 0, "PropagationState:=", "Propagating", "Attenuation:=", 0, "PolarizationState:=", "TE", "AffectsRefinement:=", true), _',
        '    Array("NAME:Mode", "ModeNumber:=", 2, "IndexM:=", 0, "IndexN:=", 0, "KC2:=", 0, "PropagationState:=", "Propagating", "Attenuation:=", 0, "PolarizationState:=", "TM", "AffectsRefinement:=", true)))',
        "",
        'oBoundary.AssignFloquetPort Array("NAME:FloquetPort2", "Faces:=", Array(fZneg), "NumModes:=", 2, _',
        '  "RenormalizeAllTerminals:=", true, "DoDeembed:=", true, "DeembedDist:=", "air_pad", _',
        '  Array("NAME:Modes", _',
        '    Array("NAME:Mode1", "ModeNum:=", 1, "UseIntLine:=", false, "CharImp:=", "Zpi"), _',
        '    Array("NAME:Mode2", "ModeNum:=", 2, "UseIntLine:=", false, "CharImp:=", "Zpi")), _',
        '  "ShowReporterFilter:=", false, "UseScanAngles:=", true, "Phi:=", "0deg", "Theta:=", "0deg", _',
        f'  Array("NAME:LatticeAVector", "Start:=", Array("{-a_mm/2:g}mm", "{-a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm"), "End:=", Array("{a_mm/2:g}mm", "{-a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm")), _',
        f'  Array("NAME:LatticeBVector", "Start:=", Array("{-a_mm/2:g}mm", "{-a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm"), "End:=", Array("{-a_mm/2:g}mm", "{a_mm/2:g}mm", "{-(a_mm/2 + air_pad_mm):g}mm")), _',
        '  Array("NAME:ModesList", _',
        '    Array("NAME:Mode", "ModeNumber:=", 1, "IndexM:=", 0, "IndexN:=", 0, "KC2:=", 0, "PropagationState:=", "Propagating", "Attenuation:=", 0, "PolarizationState:=", "TE", "AffectsRefinement:=", true), _',
        '    Array("NAME:Mode", "ModeNumber:=", 2, "IndexM:=", 0, "IndexN:=", 0, "KC2:=", 0, "PropagationState:=", "Propagating", "Attenuation:=", 0, "PolarizationState:=", "TM", "AffectsRefinement:=", true)))',
        "",
        'Set oAnalysis = oDesign.GetModule("AnalysisSetup")',
        'oAnalysis.InsertSetup "HfssDriven", Array("NAME:Setup1", _',
        '  "SolveType:=", "Single", _',
        f'  "Frequency:=", "{f0_ghz:g}GHz", _',
        f'  "MaxDeltaS:=", {max_delta_s:g}, _',
        '  "UseMatrixConv:=", false, _',
        f'  "MaximumPasses:=", {max_passes}, _',
        '  "MinimumPasses:=", 2, _',
        '  "MinimumConvergedPasses:=", 1, _',
        '  "PercentRefinement:=", 30, _',
        '  "IsEnabled:=", true, _',
        '  "BasisOrder:=", 1)',
        *sweep_block,
        "",
        'Set oOpti = oDesign.GetModule("Optimetrics")',
        'oOpti.InsertSetup "OptiParametric", Array("NAME:ParametricSetup1", _',
        '  "IsEnabled:=", true, _',
        '  Array("NAME:ProdOptiSetupDataV2", "SaveFields:=", false, "CopyMesh:=", false, "SolveWithCopiedMeshOnly:=", true), _',
        '  Array("NAME:StartingPoint"), _',
        '  "Sim. Setups:=", Array("Setup1"), _',
        '  Array("NAME:Sweeps", Array("NAME:SweepDefinition", "Variable:=", "b", "Data:=", "' + b_list_expr + '", "OffsetF1:=", false, "Synchronize:=", 0)), _',
        '  Array("NAME:Sweep Operations"), _',
        '  Array("NAME:Goals"))',
        "",
        "oEditor.FitAll",
        f'oProject.SaveAs "{project_path}", True',
    ]

    if solve:
        re_s11 = s_dir / "S Parameter Plot reS11.csv"
        im_s11 = s_dir / "S Parameter Plot imS11.csv"
        re_s21 = s_dir / "S Parameter Plot reS21.csv"
        im_s21 = s_dir / "S Parameter Plot imS21.csv"
        lines.extend(
            [
                "",
                'oOpti.SolveSetup "ParametricSetup1"',
                'Set oReport = oDesign.GetModule("ReportSetup")',
                'oReport.CreateReport "S Parameter Plot reS11", "Modal Solution Data", "Rectangular Plot", "Setup1 : Sweep", Array("Domain:=", "Sweep"), Array("Freq:=", Array("All"), "b:=", Array("All")), Array("X Component:=", "Freq", "Y Component:=", Array("re(S(FloquetPort1:1,FloquetPort1:1))"))',
                'oReport.CreateReport "S Parameter Plot imS11", "Modal Solution Data", "Rectangular Plot", "Setup1 : Sweep", Array("Domain:=", "Sweep"), Array("Freq:=", Array("All"), "b:=", Array("All")), Array("X Component:=", "Freq", "Y Component:=", Array("im(S(FloquetPort1:1,FloquetPort1:1))"))',
                'oReport.CreateReport "S Parameter Plot reS21", "Modal Solution Data", "Rectangular Plot", "Setup1 : Sweep", Array("Domain:=", "Sweep"), Array("Freq:=", Array("All"), "b:=", Array("All")), Array("X Component:=", "Freq", "Y Component:=", Array("re(S(FloquetPort2:1,FloquetPort1:1))"))',
                'oReport.CreateReport "S Parameter Plot imS21", "Modal Solution Data", "Rectangular Plot", "Setup1 : Sweep", Array("Domain:=", "Sweep"), Array("Freq:=", Array("All"), "b:=", Array("All")), Array("X Component:=", "Freq", "Y Component:=", Array("im(S(FloquetPort2:1,FloquetPort1:1))"))',
                f'oReport.ExportToFile "S Parameter Plot reS11", "{re_s11}", false',
                f'oReport.ExportToFile "S Parameter Plot imS11", "{im_s11}", false',
                f'oReport.ExportToFile "S Parameter Plot reS21", "{re_s21}", false',
                f'oReport.ExportToFile "S Parameter Plot imS21", "{im_s21}", false',
                "oProject.Save",
            ]
        )

    vbs_path.parent.mkdir(parents=True, exist_ok=True)
    vbs_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--f0-GHz", required=True, type=float)
    parser.add_argument("--f-min-GHz", type=float)
    parser.add_argument("--f-max-GHz", type=float)
    parser.add_argument("--A-mm", required=True, type=float)
    parser.add_argument("--c-mm", required=True, type=float)
    parser.add_argument("--b-values", required=True, type=str, help="Comma-separated b sweep values in mm.")
    parser.add_argument("--air-pad-mm", type=float, help="De-embedded air padding in Z (default: round(lambda0/4, 1)).")
    parser.add_argument("--material-name", required=True, type=str)
    parser.add_argument("--material-eps", required=True, type=float)
    parser.add_argument("--material-tan-delta", required=True, type=float)
    parser.add_argument("--max-delta-s", type=float, default=0.02)
    parser.add_argument("--max-passes", type=int, default=8)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--no-solve", action="store_true")
    parser.add_argument("--ansysedt", type=Path)
    args = parser.parse_args()

    f_min = args.f_min_GHz if args.f_min_GHz is not None else args.f0_GHz
    f_max = args.f_max_GHz if args.f_max_GHz is not None else args.f0_GHz
    lambda0_mm = 299.792458 / args.f0_GHz
    air_pad = args.air_pad_mm if args.air_pad_mm is not None else round(lambda0_mm / 4.0, 1)
    b_values = parse_b_values(args.b_values)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    freq_str = f"{args.f0_GHz:g}"
    a_str = f"{args.A_mm:g}"
    project_name = f"F{freq_str}_Unitcell_a{a_str}"
    design_name = f"F{freq_str}_Unitcell_a{a_str}".replace(".", "p")
    project_path = (args.output_dir / f"{project_name}.aedt").resolve()
    vbs_path = (args.output_dir / f"{project_name}.vbs").resolve()
    s_dir = (args.output_dir / "s_params").resolve()
    log_path = (args.output_dir / f"{project_name}_hfss.log").resolve()

    write_unitcell_vbs(
        vbs_path=vbs_path,
        project_path=project_path,
        s_dir=s_dir,
        design_name=design_name,
        f0_ghz=args.f0_GHz,
        f_min_ghz=f_min,
        f_max_ghz=f_max,
        a_mm=args.A_mm,
        c_mm=args.c_mm,
        b_values_mm=b_values,
        air_pad_mm=air_pad,
        material_name=args.material_name,
        material_eps=args.material_eps,
        material_tan_delta=args.material_tan_delta,
        max_delta_s=args.max_delta_s,
        max_passes=args.max_passes,
        solve=not args.no_solve,
    )

    ansysedt = args.ansysedt or detect_ansysedt()
    if ansysedt is None or not ansysedt.is_file():
        raise FileNotFoundError("ansysedt.exe not found.")

    t0 = time.perf_counter()
    completed = subprocess.run(
        [str(ansysedt), "-ng", "-RunScriptAndExit", str(vbs_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    elapsed = time.perf_counter() - t0
    log_path.write_text(
        (completed.stdout or "") + ("\n" + completed.stderr if completed.stderr else ""),
        encoding="utf-8",
    )

    aedt_log = vbs_path.with_suffix(".log")
    merged = log_path.read_text(encoding="utf-8", errors="ignore")
    if aedt_log.is_file():
        merged += "\n" + aedt_log.read_text(encoding="utf-8", errors="ignore")
    has_err = bool(re.search(r"Script Error|\[error\]|Fatal", merged, re.IGNORECASE))

    print(f"Unitcell A={args.A_mm:g} mm, c={args.c_mm:g} mm, {len(b_values)} b points | elapsed={elapsed:.2f}s | rc={completed.returncode} | err={has_err}")
    print(f"Project: {project_path}")
    print(f"S-params dir: {s_dir}")
    if completed.returncode != 0 or has_err or not project_path.is_file():
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
