---
name: luneburg-hfss-design
description: Design and validate Luneburg-lens unit cells and build a 1/8 or full spherical lens geometry in Ansys HFSS. Use for requests that specify a frequency band, layer count, material permittivity, loss tangent, hierarchical A/b parameter optimization, effective-permittivity curve validation, or Python-VBS / External CAD (STEP) HFSS lens generation.
metadata:
  short-description: Design and validate 1/8 or full Luneburg lenses in HFSS
---

# Luneburg HFSS Design

Use this workflow to turn a lens request into a validated unit-cell design and a
complete spherical (or optional 1/8) HFSS geometry. The unit cell is a three-axis
cross with arm width `c`, cell pitch `A`, and a central cube of side `b`; the
lens is assembled from radial layers of that cell.

## Required Inputs

Collect before simulation:

- Frequency band `f_min` and `f_max`, or an explicitly single operating frequency.
- Lens layer count `N` (positive integer).
- Material name.
- Material relative permittivity `epsilon_r`.
- Material loss tangent `tan_delta`.
- Optional: arm width `c` (default `clamp(round(A/6, 0.1), c_min, min(A, 1.5))`),
  minimum manufacturable width `c_min`, maximum default arm width `c_max`
  maximum default arm width `c_max` (default `1.5 mm`), A candidates,
  convergence targets, geometry scope (`octant` 1/8 or `full` sphere), build
  method (`vbs` default or `cad`), output directory.

If frequency, layer count, material name, permittivity, or loss tangent is
missing or ambiguous, ask one concise question that lists only the missing
items. If the user provides only a material name, ask for confirmed numeric
permittivity and loss tangent. Do not infer material values from a trade name.
Do not begin the sweep until all required values are confirmed.

If `epsilon_r < 2`, stop and explain that the center of an ideal Luneburg lens
requires relative permittivity 2. Ask for a different material or an explicit
nonstandard design decision.

## Fast Path: Layer-Count-Only Update (No Re-Simulation)

When the user keeps frequency, material (`name`, `epsilon_r`, `tan_delta`), and
unit-cell dimensions (`a`, `c`) unchanged and **only changes layer count `N`**:

1. **Do NOT re-run unit-cell `a`/`b` sweeps, HFSS unit-cell simulation, or NRW
   extraction.**
2. Reuse the previously validated stepped `(b, eps_eff)` curve (embedded in the
   prior deliverable's `README.md` or saved curve file) and retain the existing
   `F<f0>_Unitcell_a<a>.aedt`.
3. Re-verify the two layer-dependent gates for the new `N`:
   - `N <= count(stepped b variations)` in the reused curve.
   - The reused curve covers the new Luneburg target range
     `[2 - ((N - 0.5)/N)^2, 2 - (0.5/N)^2]` (if `N` increases and the outermost
     target drops below `eps_min`, stop and ask whether to reduce `c` and
     re-simulate or approve approximation).
4. Directly quantize the new `N` layer values of `b` to the discrete stepped `b`
   candidates in the reused curve (minimizing `|eps_eff(b) - eps_target|`) and
   rebuild the complete spherical lens in one command:
   `python scripts/build_luneburg_hfss.py --from-readme <prior_README.md> --layer-count <new_N> --output-dir <out_dir>`.

## Workflow

1. Normalize the specification and calculate the center frequency
   `f0 = (f_min + f_max) / 2` and free-space wavelength
   `lambda0_mm = 299.792458 / f0_GHz`.
2. Read [references/design_protocol.md](references/design_protocol.md) before
   choosing `A`, arm width `c`, frequency samples, or `b` points.
3. Simulate individual unit cells, not the full lens, using
   [scripts/simulate_unitcell_hfss.py](scripts/simulate_unitcell_hfss.py). Use
   Floquet ports, periodic boundaries (Master/Secondary), de-embedding, and a
   mesh-convergence check.
4. Use [scripts/plan_unitcell_sweep.py](scripts/plan_unitcell_sweep.py) to
   execute **hierarchical (coarse-to-fine) A/b search**:
   - **Pre-pruning**: Cap upper `A` at `min(lambda0/3, 0.52*lambda0/sqrt(epsilon_r))`
     and raise lower `A` when `c_min/A` cannot cover the outermost shell target.
   - **Arm width `c`**: Unless explicitly specified, use
     `c = clamp(round(A/6, 0.1), c_min, min(A, 1.5))` (configurable `--c-max-mm`).
   - **Stage 1 (`--stage coarse`)**: 4–6 adaptive coarse `A` points, sparse `b`
     grid (~11 points including `b=c` and `b=A`), center frequency `f0` screening.
   - **Stage 2 (`--stage refine`)**: Focus on the best coarse `A` window with
     finer `A` step (down to `max(c_min, 0.01*lambda0)`), skipping already-run
     `A` values (`--exclude-a`), medium `b` grid (~17 points), 3 band frequencies.
   - **Stage 3 (`--stage final`)**: Winning 1–2 `A` candidates with dense `b`
     grid (~31 points, 0.1 mm step for small `A`) and 5 band frequencies.
   Show the run count before launching any large HFSS batch.
5. Extract effective relative permittivity from S11/S21 with a documented NRW
   inversion and branch-selection rule. For HFSS CSVs using the standard four
   real/imaginary report exports, use
   [scripts/extract_nrw_from_hfss.py](scripts/extract_nrw_from_hfss.py). Run
   [scripts/evaluate_unitcell_curve.py](scripts/evaluate_unitcell_curve.py) on
   the resulting CSV (`A_mm, f_GHz, b_mm, eps_eff`).
   Continuity jumps are normalized by relative period step (`A/30`, matching
   `0.1 mm` at `A = 3 mm`) so thresholds remain consistent across frequency bands.
   For a topology that becomes nearly fully filled at `b = A`, material match
   must still be checked at `b = A`, while continuity may be evaluated over the
   actual lens permittivity window plus one neighboring point on each side.
   Record the window and any revised threshold explicitly.
6. Reject candidates that fail the material-match, monotonicity, or continuity
   gates. Read the generated JSON and SVG files, verify the exported
   **selected-A permittivity curve** (`selected_unitcell_curve.txt`,
   `selected_unitcell_curve.csv`, and `selected_A_<A>mm_curve.svg`), and select
   the best remaining `A` using the scoring and tie-break rules in the design
   protocol.
7. Verify that the chosen curve covers the Luneburg target range. Do not clamp
   or extrapolate silently. If coverage is insufficient, reduce arm width `c`,
   run a bounded `c` sweep, or ask whether an approximation is acceptable.
8. Build the complete spherical lens (`--geometry full --full-mode mirror`,
   default) from the selected `a` and center-frequency curve using
   [scripts/build_luneburg_hfss.py](scripts/build_luneburg_hfss.py).
   Use `R = N * a`, `r_i = (i - 0.5) * a`, and
   `epsilon_target(r_i) = 2 - (r_i / R)^2`.
   - **Discrete layer `b` quantization (default `--b-selection quantized`)**:
     Each layer's `b_i` MUST be quantized to an exact value in the available
     stepped `b` candidate list from the unit-cell curve (choosing the discrete
     `(b_k, eps_eff(b_k))` that minimizes `|eps_eff(b_k) - epsilon_target(r_i)|`,
     and using its exact simulated `eps_eff(b_k)`). Adjacent layers may share
     the same quantized `b_k` when their target permittivity spacing is finer
     than one discrete step. Do not leave arbitrary unquantized interpolated
     floats unless the user explicitly requests `--b-selection interpolated`.
   - **Default method (`--method vbs --geometry full --full-mode mirror`)**:
     Build the 1/8 positive-octant lens via merged-bar + central-cube
     `CreateBox` VBScript in Python, then apply `DuplicateMirror` three times
     (YZ, XZ, XY planes) to form the complete spherical lens headlessly in HFSS.
     Pass `--unitcell-aedt` to copy only the final selected-`a` unit-cell
     `.aedt` into the output folder.
   - **Optional modes**: `--geometry octant` (1/8 only), `--full-mode hybrid|direct`,
     or `--method cad --cad-mode fuse --export-stl` (single Boolean-unioned
     watertight solid / 3D-printing STL via OpenCASCADE).
9. Generate a new AEDT project containing geometry only unless the user also
   requests ports, boundaries, and a full-wave solve.
10. Verify the saved project, shell counts, `b` range, material, object/part
    counts, and HFSS logs, then keep only the clean deliverables in the final
    output directory (`README.md`, selected unit-cell `.aedt`, complete lens
    `.aedt`, and permittivity-vs-stepped-`b` curve plots).

## Non-Negotiable Gates

- **Layer-count vs `b`-variation constraint**: The lens layer count `N` MUST
  NOT exceed the number of available stepped `b` variations in the unit-cell
  sweep (`N <= count(b)`). Reject any candidate `a` or sweep step that violates
  this constraint.
- **Discrete layer `b` quantization**: Every layer's final `b_i` built into the
  lens MUST be quantized to a discrete value present in the validated stepped
  `b` list (minimizing `|eps_eff(b_k) - epsilon_target(r_i)|`), unless the user
  explicitly requests continuous interpolation (`--b-selection interpolated`).
- `b = A` effective permittivity must be within 10 percent of the confirmed
  intrinsic permittivity; otherwise reject that `A`.
- Effective permittivity must be monotonic versus `b`. Reject any curve with a
  sustained local reversal, not only a change in the overall endpoint.
- Adjacent normalized jumps and second differences must stay within the
  configured continuity limits. Use [references/design_protocol.md](references/design_protocol.md)
  for defaults and record any override.
- A center-frequency curve must pass. At least 80 percent of sampled band
  frequencies must also pass by default.
- Never choose a full-lens geometry from missing, synthetic, or fallback
  unit-cell data. `--lookup-mode preview_fallback` may generate a geometry-only
  preview/benchmark when explicitly requested, but final design selection
  requires simulated or user-supplied validated data.

## HFSS Automation

- Read [references/hfss_automation.md](references/hfss_automation.md) before
  writing or running VBS or CAD import workflows.
- Use [scripts/simulate_unitcell_hfss.py](scripts/simulate_unitcell_hfss.py)
  for automated Floquet-port unit-cell sweeps and
  [scripts/build_luneburg_hfss.py](scripts/build_luneburg_hfss.py)
  (`--method vbs --geometry full --full-mode mirror` default;
  `--method cad --cad-mode fuse` when a single Boolean-unioned solid or
  3D-print STL is required).
- Create a new project or a safe copy. Do not overwrite a project that is
  currently open in AEDT.
- Run HFSS synchronously and verify both the `.aedt` file and `.log`.
- Place intermediate sweep files, VBS scripts, and logs in a temporary or
  working directory so the final deliverable folder contains only the clean
  deliverables listed below.

## Deliverables

Keep the final deliverable directory clean (**do NOT deliver shell manifest CSVs,
JSON reports, intermediate VBS/log files, or rejected candidate `.aedt` files**).
Deliver ONLY:

1. **`README.md` (in English)**:
   - Center frequency `f0` (and band), layer count `N`, unit-cell dimensions
     (`a`, `c`), lens radius `R`, **material name, relative permittivity
     (`eps_r`), and loss tangent (`tan_delta`)**, modeling method (`Python + VBS`,
     complete sphere via 1/8 `mirror` x3), and `N <= available b variations` check.
   - **Per-layer permittivity table**: explicitly lists the `N` quantized `b`
     values (each belonging to the stepped `b` list), their exact simulated
     effective permittivity `eps_eff`, and the per-layer quantization error
     `Delta eps = eps_eff - eps_target`.
   - **Validated stepped `b` curve table**: embeds the full stepped `(b, eps_eff)`
     data directly inside `README.md` so future layer-count-only changes can
     reuse it without re-simulating the unit cell (`--from-readme`).
2. **Selected unit-cell HFSS project (`F<f0>_Unitcell_a<a_val>.aedt`)**:
   - The three-axis cross + central cube HFSS simulation project for **ONLY the
     final selected pitch `a`** (with `c`, material, periodic boundaries, Floquet
     ports + de-embedding, and `b` sweep setup).
3. **Complete spherical lens HFSS project (`F<f0>_Luneburg_L<N>.aedt`)**:
   - Complete sphere assembled from 1/8 octant + `DuplicateMirror` x3.
4. **Effective permittivity vs stepped `b` curve plot (`F<f0>_Unitcell_a<a_val>_permittivity_vs_b.png` / `.svg`)**:
   - Plots permittivity increasing with stepped `b` from the unit-cell sweep
     and marks the `N` selected layer points.
