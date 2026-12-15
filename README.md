# AutoLens: Luneburg Lens HFSS Design Skill

**AutoLens** (`luneburg-hfss-design`) is an AI agent skill and Python automation toolkit for designing, validating, and modeling 3D-printable **Luneburg lenses** in **Ansys HFSS**.

Given a target frequency band, layer count, and confirmed dielectric material properties, AutoLens automates:
1. Hierarchical coarse-to-fine unit-cell parameter search (`A`, `c`, `b`) for a three-axis cross + central-cube topology;
2. Headless HFSS Floquet-port unit-cell simulation and S-parameter export;
3. Nicolson–Ross–Weir (NRW) effective permittivity extraction and multi-gate curve validation;
4. Discrete quantization of per-layer cube sizes `b_i` onto the validated stepped `b` curve;
5. Headless generation of a complete spherical (or 1/8 octant) Luneburg lens `.aedt` project (and optional Boolean-fused STEP/STL for 3D printing).

> **Citation Requirement:** If you use this skill or its scripts to model and use a Luneburg lens in academic research, publications, or downstream projects, you **must** cite the following paper:
>
> ***OrbWeaver: A Geometric Optics-Based RIS for Omnidirectional 3D Beam Steering***

---

## Repository Structure

```text
AutoLens/
├── SKILL.md                          # Main AI agent skill workflow and hard acceptance gates
├── README.md                         # Project documentation (this file)
├── agents/
│   └── openai.yaml                   # Agent interface metadata
├── references/
│   ├── design_protocol.md            # Unit-cell geometry, hierarchical search, NRW, and grading rules
│   └── hfss_automation.md            # Verified Windows AEDT/HFSS VBS and CAD automation patterns
└── scripts/
    ├── plan_unitcell_sweep.py        # Stage 1/2/3 hierarchical A/b/frequency sweep planner
    ├── simulate_unitcell_hfss.py     # Automated HFSS Floquet-port unit-cell modeling & solver
    ├── extract_nrw_from_hfss.py      # Complex S11/S21 -> effective permittivity NRW inversion
    ├── evaluate_unitcell_curve.py    # Hard-gate filtering, scoring, ranking, and curve export
    └── build_luneburg_hfss.py        # Full-sphere or 1/8 lens builder (Python-VBS / OpenCASCADE CAD)
```

---

## Prerequisites

- **OS & EM Solver:** Windows with **Ansys Electronics Desktop (AEDT / HFSS)** installed (verified on AEDT 2023 R1 and 2025 R2). Scripts auto-detect `ansysedt.exe` via `ANSYSEM_ROOT*` environment variables or default installation paths, or you can pass `--ansysedt <path>`.
- **Python:** Python 3.10+.
  - Core unit-cell simulation, NRW extraction, curve evaluation, and Python-VBS lens generation use only the Python standard library.
  - **Optional:** `matplotlib` to also emit `.png` curve plots alongside `.svg`.
  - **Optional:** `cadquery-ocp` / `build123d` (OpenCASCADE) only if using `--method cad` to build a single watertight Boolean-fused `.step` solid or 3D-printing `.stl`.

---

## Quick Start: Using AutoLens as an AI Agent Skill

### 1. Install the Skill

Copy or clone the `AutoLens` directory into your AI coding agent's skills directory (for example, Codex, Antigravity, or Claude Code skill roots), ensuring `SKILL.md` sits directly inside the skill folder.

### 2. Prepare Required Inputs

Before starting a design, provide these confirmed parameters (the skill will ask for any missing value and will **not** infer dielectric properties from a trade name):

| Input | Description | Example |
|---|---|---|
| Frequency band / center frequency | `f_min` and `f_max` in GHz, or a single operating frequency | `26–30 GHz` (or `28 GHz`) |
| Layer count (`N`) | Positive integer number of radial shells | `8` or `13` |
| Material name | Identifier used in HFSS material definitions | `Resin_J55` |
| Relative permittivity (`epsilon_r`) | Confirmed numeric value; must satisfy `epsilon_r >= 2` for an ideal Luneburg lens | `2.79` |
| Loss tangent (`tan_delta`) | Confirmed numeric dielectric loss tangent | `0.02` |

**Optional overrides:** arm width `c` (default `clamp(round(A/6, 0.1), c_min, min(A, 1.5 mm))`), minimum manufacturable width `c_min`, maximum default arm width `c_max`, geometry scope (`full` sphere default, or `octant` 1/8), build method (`vbs` default, or `cad`), and output directory.

### 3. Prompt Your Agent

**Full design from scratch:**

```text
Use the luneburg-hfss-design skill to design a complete spherical Luneburg lens:
- Frequency band: 26–30 GHz
- Layer count: N = 8
- Material: Resin_J55 (epsilon_r = 2.79, tan_delta = 0.02)
- Output directory: ./outputs/F28_L8
```

**Fast path — changing only the layer count `N` (no HFSS re-simulation):**

When frequency, material, and unit-cell dimensions (`a`, `c`) remain unchanged, point the agent to the previous `README.md`:

```text
Using the validated unit-cell curve in ./outputs/F28_L8/README.md, rebuild the complete spherical Luneburg lens with layer count N = 10 into ./outputs/F28_L10 (do not re-simulate the unit cell).
```

---

## How the Workflow Works

The unit cell consists of a three-axis dielectric cross (arm width `c`, cell pitch `A`) plus a central cube of side `b` (`c <= b <= A`).

```text
Specs & Pre-Pruning
   │
   ▼
Stage 1 (coarse):  4–6 A, ~11 b, f0   ─▶ HFSS Unit Cell ─▶ NRW ─▶ Evaluate & narrow A window
   │
   ▼
Stage 2 (refine):  fine A, ~17 b, 3f  ─▶ HFSS Unit Cell ─▶ NRW ─▶ Evaluate & lock top 1–2 A
   │
   ▼
Stage 3 (final):   top A, ~31 b, 5f   ─▶ HFSS Unit Cell ─▶ NRW ─▶ Hard Gates & Best A Selection
   │
   ▼
Discrete Layer b Quantization  ──▶  Headless HFSS Full-Sphere Build  ──▶  Verification & Clean Deliverables
```

### Key Design & Acceptance Rules

- **Closed-Loop Hierarchical Search:** Each stage runs HFSS unit-cell simulation, NRW extraction, and evaluation before narrowing `A` for the next stage, avoiding exhaustive dense sweeps over poor candidates.
- **Hard Acceptance Gates** (detailed in [references/design_protocol.md](references/design_protocol.md)):
  - **Layer-to-`b` constraint:** `N <= count(stepped b points)`.
  - **Material match:** At `b = A` (fully filled cell), extracted `eps_eff` must be within `10%` of `epsilon_r`.
  - **Monotonicity:** No local reversal below `-0.005` in `eps_eff(b)`.
  - **Scale-invariant continuity:** Adjacent jumps normalized by `ref_step = A / 30` must stay `<= 0.12`, and normalized second differences `<= 0.04`.
  - **Band pass rate:** The center frequency must pass, and at least `80%` of sampled band frequencies must pass.
  - **Target coverage:** The validated curve must cover `[2 - ((N - 0.5)/N)^2, 2 - (0.5/N)^2]` without silent clamping or extrapolation.
- **Discrete Layer `b` Quantization (Default):** For each radial layer `i = 1..N` with target permittivity $\varepsilon_{\text{target}}(r_i) = 2 - (r_i / R)^2$ where $R = N \cdot a$ and $r_i = (i - 0.5)a$, each layer's `b_i` is **quantized to an exact discrete candidate in the validated stepped `b` list** minimizing $|\varepsilon_{\text{eff}}(b_k) - \varepsilon_{\text{target}}(r_i)|$, and uses its exact simulated permittivity. Adjacent layers may share the same `b_k` when their target spacing is finer than one discrete step. (Continuous interpolation is only used if explicitly requested via `--b-selection interpolated`.)
- **Lens Modeling Backends:**
  - `--method vbs --geometry full --full-mode mirror` (**default**): Generates merged X/Y/Z bars and shell-specific central cubes in the 1/8 positive octant, then applies `DuplicateMirror` across the YZ, XZ, and XY planes headlessly in HFSS.
  - `--geometry octant`, `--full-mode hybrid`, or `--full-mode direct`: Alternative VBS geometries.
  - `--method cad --cad-mode fuse --export-stl`: Uses OpenCASCADE parallel Boolean union to produce a single watertight solid `.step` (imported into HFSS) plus an optional `.stl` for 3D printing.

---

## Direct CLI Usage

You can also invoke the scripts directly without an AI agent:

### 1. Plan a Sweep Stage

```bash
python scripts/plan_unitcell_sweep.py \
  --stage coarse \
  --f-min 26 --f-max 30 \
  --material-eps 2.79 \
  --layer-count 8 \
  --output work/plan_coarse.csv
```

Use `--stage refine --a-min <min> --a-max <max> --exclude-a <already_run>` for Stage 2, and `--stage final --a-values <top_A>` for Stage 3.

### 2. Simulate a Unit-Cell Candidate in HFSS

```bash
python scripts/simulate_unitcell_hfss.py \
  --f0-GHz 28 --f-min-GHz 26 --f-max-GHz 30 \
  --A-mm 3.0 --c-mm 0.5 \
  --b-values 0.5,0.6,0.7,0.8,0.9,1.0,1.1,1.2,1.3,1.4,1.5,1.6,1.7,1.8,1.9,2.0,2.1,2.2,2.3,2.4,2.5,2.6,2.7,2.8,2.9,3.0 \
  --material-name Resin_J55 --material-eps 2.79 --material-tan-delta 0.02 \
  --output-dir work/uc_a3.0
```

### 3. Extract Effective Permittivity via NRW

```bash
python scripts/extract_nrw_from_hfss.py \
  --s-dir work/uc_a3.0/s_params \
  --A-mm 3.0 \
  --frequencies-GHz 26,27,28,29,30 \
  --output work/nrw_a3.0.csv
```

### 4. Evaluate Candidates & Export the Selected-`A` Curve

Merge the per-`A` NRW CSVs into one file (`A_mm,f_GHz,b_mm,eps_eff`) and evaluate:

```bash
python scripts/evaluate_unitcell_curve.py \
  --input work/nrw_final_merged.csv \
  --material-eps 2.79 \
  --center-frequency 28 \
  --layer-count 8 \
  --json-out work/eval/report.json \
  --svg-dir work/eval/svg \
  --selected-dir work/eval/selected
```

### 5. Build the Complete Spherical Lens in HFSS

```bash
python scripts/build_luneburg_hfss.py \
  --method vbs --geometry full --full-mode mirror \
  --b-selection quantized \
  --f0-GHz 28 --f-min-GHz 26 --f-max-GHz 30 \
  --A-mm 3.0 --c-mm 0.5 --layer-count 8 \
  --material-name Resin_J55 --material-eps 2.79 --material-tan-delta 0.02 \
  --lookup-file work/eval/selected/selected_unitcell_curve.txt \
  --unitcell-aedt work/uc_a3.0/F28_Unitcell_a3.aedt \
  --output-dir outputs/F28_L8
```

### 6. Fast Path: Rebuild for a Different Layer Count `N`

```bash
python scripts/build_luneburg_hfss.py \
  --from-readme outputs/F28_L8/README.md \
  --layer-count 10 \
  --output-dir outputs/F28_L10
```

---

## Deliverables

A clean lens output directory produced by `build_luneburg_hfss.py` contains only:

1. **`README.md`**: Full design summary, material parameters, layer-to-`b` constraint check, per-layer quantized `(b, eps_eff, Delta eps)` table, and the embedded stepped `(b, eps_eff)` lookup table for future `--from-readme` reuse.
2. **`F<f0>_Unitcell_a<a>.aedt`**: The HFSS unit-cell project for the final selected pitch `a`.
3. **`F<f0>_Luneburg_L<N>.aedt`**: The complete spherical (or 1/8) Luneburg lens HFSS project (geometry-only by default).
4. **`F<f0>_Unitcell_a<a>_permittivity_vs_b.png` / `.svg`**: Effective permittivity vs. stepped `b` curve with the quantized lens layer points marked.

---

## Citation

If you use **AutoLens** to model, design, or deploy a Luneburg lens in your research, paper, or project, please cite:

> **OrbWeaver: A Geometric Optics-Based RIS for Omnidirectional 3D Beam Steering**

```bibtex
@inproceedings{orbweaver_mobicom2026,
  title     = {OrbWeaver: A Geometric Optics-Based RIS for Omnidirectional 3D Beam Steering},
  booktitle = {Proceedings of the Annual International Conference on Mobile Computing and Networking (ACM MobiCom)},
  year      = {2026}
}
```

---

## License

This project is licensed under the [MIT License](LICENSE).
