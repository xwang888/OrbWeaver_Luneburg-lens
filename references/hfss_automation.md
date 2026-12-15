# Verified HFSS Automation Notes

These patterns support Ansys Electronics Desktop (AEDT) on Windows (tested on
AEDT 2023 R1 and 2025 R2). Check the installed version and license status before
relying on version-sensitive methods.

## Primary Workflow: Python-VBS (Default) vs External CAD (Single-Solid Fuse)

Use `scripts/build_luneburg_hfss.py` for headless HFSS lens generation. It
auto-detects `ansysedt.exe` via standard `ANSYSEM_ROOT*` environment variables
or default installation paths, and supports two backends verified on AEDT 2025 R2
(13-layer, 1,166-cell, 1,571-box benchmark):

1. **Direct Python-VBS (`--method vbs`, Default)**
   - Directly writes the merged-bar + core `CreateBox` VBScript from Python
     without external CAD dependencies and runs `ansysedt.exe -ng -RunScriptAndExit`.
   - Fastest for non-unioned modeling (~27.5 s total for 13-layer 1/8 lens) and
     produces the smallest `.aedt` (~3.55 MB) with clean object names (`Core_*`,
     `BarX/Y/Z_*`).
   - Supports complete spherical lenses (`--geometry full`, default) with three VBS modes:
     - `--full-mode mirror` (default): builds the 1/8 octant first, then applies
       `DuplicateMirror` x3 across YZ, XZ, XY planes (fastest full-sphere build;
       ~10.9 s for 6-layer 912-cell full sphere).
     - `--full-mode hybrid`: mirrors 1/8 `Core_*` x3 and emits continuous
       full-span `BarX/Y/Z_*` directly (zero coplanar bar seams on symmetry planes).
     - `--full-mode direct`: emits every full-sphere bar and core directly.
2. **External CAD Import (`--method cad`, Optional for Boolean Union / 3D Print)**
   - Uses open-source OpenCASCADE (`build123d` / `cadquery-ocp` — no AutoCAD or
     commercial CAD license needed) in Python to generate a millimeter `.step`
     file and import it into HFSS via `oEditor.Import` + `oEditor.AssignMaterial`.
   - `--cad-mode fuse` (default for `--method cad`): parallel multi-argument
     OpenCASCADE Boolean union (`BRepAlgoAPI_Fuse` with `SetRunParallel(True)` +
     `SetUseOBB(True)`) produces 1 clean watertight solid in ~94 s total for 13
     layers (vs >600 s timeout for HFSS internal `oEditor.Unite`), and supports
     `--export-stl` for direct 3D printing.
   - `--cad-mode compound`: fast non-unioned STEP (~31.4 s total for 13 layers).

## Launching and Waiting

`ansysedt.exe` is a GUI-subsystem executable. Always invoke it synchronously
(e.g., Python `subprocess.run([ansysedt, "-ng", "-RunScriptAndExit", vbs])`, or
PowerShell `Start-Process ... -Wait`):

```powershell
Start-Process -FilePath $ansysedt `
  -ArgumentList @('-ng', '-RunScriptAndExit', $vbsPath) `
  -Wait -PassThru -WindowStyle Hidden
```

Do not treat the process exit code alone as success. Verify that the expected
`.aedt` file exists, inspect the `.aedt` text for design/material/parts, and
check both the wrapper `_hfss.log` and AEDT's same-named `.log` for license or
script errors.

## Project, Material, and STEP Import VBS Patterns

Known-good VBS pattern for project setup and material creation:

```vbscript
Set oAnsoftApp = CreateObject("Ansoft.ElectronicsDesktop")
Set oDesktop = oAnsoftApp.GetAppDesktop()
Set oProject = oDesktop.NewProject()
oProject.InsertDesign "HFSS", "F28_Luneburg_1of8_L13", "DrivenModal", ""
Set oDesign = oProject.SetActiveDesign("F28_Luneburg_1of8_L13")
Set oDefinitionManager = oProject.GetDefinitionManager()
If Not oDefinitionManager.DoesMaterialExist("Resin_J55") Then
  oDefinitionManager.AddMaterial Array( _
    "NAME:Resin_J55", "CoordinateSystemType:=", "Cartesian", _
    Array("NAME:AttachedData"), Array("NAME:ModifierData"), _
    "permittivity:=", "2.79", "conductivity:=", "0", _
    "dielectric_loss_tangent:=", "0.02")
End If
Set oEditor = oDesign.SetActiveEditor("3D Modeler")
```

For External CAD STEP import, call `oEditor.Import` and assign the material to
all imported solids via `GetObjectsInGroup("Solids")`:

```vbscript
oEditor.Import Array( _
  "NAME:NativeBodyParameters", _
  "HealOption:=", 0, "CheckModel:=", false, "Options:=", "-1", _
  "FileType:=", "UnRecognized", "MaxStitchTol:=", -1, _
  "ImportFreeSurfaces:=", false, "GroupByAssembly:=", false, _
  "CreateGroup:=", false, "STLFileUnit:=", "Auto", _
  "MergeFacesAngle:=", 0.02, "HealSTL:=", false, _
  "ReduceSTL:=", false, "ReduceMaxError:=", 0, "ReducePercentage:=", 100, _
  "PointCoincidenceTol:=", 1E-06, "CreateSubsheet:=", false, _
  "UseNative:=", false, "SourceFile:=", "<absolute_path_to_step>")

Dim numObj, idx, allSolids()
numObj = oEditor.GetNumObjects()
If numObj > 0 Then
  ReDim allSolids(numObj - 1)
  For idx = 0 To numObj - 1
    allSolids(idx) = oEditor.GetObjectName(idx)
  Next
  oEditor.AssignMaterial Array( _
    "NAME:Selections", _
    "AllowRegionDependentPartSelectionForPMLCreation:=", true, _
    "AllowRegionDependentPartSelectionForBahCreation:=", true, _
    "Selections:=", Join(allSolids, ",")), _
  Array( _
    "NAME:Attributes", _
    "MaterialValue:=", Chr(34) & "Resin_J55" & Chr(34), _
    "SolveInside:=", true, "IsMaterialEditable:=", true, _
    "UseMaterialAppearance:=", false, "IsLightweight:=", false)
End If
```

In AEDT VBScript, `oProject.SetUnits "mm"` is invalid; always include `" mm"`
in `CreateBox` coordinates (for `--method vbs`) and set
`Interface_Static.SetCVal_s("write.step.unit", "MM")` in OpenCASCADE (for
`--method cad`).

## Verification

After execution completes, `build_luneburg_hfss.py` verifies:

- `.aedt` file existence and size.
- Presence of `DesignName`, `$begin '<material name>'`, and `$begin 'GeometryPart'` entries.
- Absence of `Script Error`, `[error]`, or `Fatal` in `.log` and `_hfss.log`.
- Clean deliverable directory containing only `README.md`, `F<f0>_Unitcell_a<a>.aedt`,
  `F<f0>_Luneburg_L<N>.aedt`, and `F<f0>_Unitcell_a<a>_permittivity_vs_b.{png,svg}`
  (intermediate VBS/logs are placed in `--work-dir` or a temporary directory).
