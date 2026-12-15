# Unit-Cell and Lens Design Protocol

## Geometry Under Test

The assumed cell is a three-axis resin cross with arm width `c`, cell pitch
`A`, and a central cube of side `b`. The cross consists of:

- X bar: `A x c x c`
- Y bar: `c x A x c`
- Z bar: `c x c x A`
- Central cube: `b x b x b`

Use master/secondary boundaries on the lateral faces and Floquet ports on the
propagation faces. The default incidence is normal. If the user requests an
oblique scan, resolve scan-angle handling before interpreting the curve.

## Initial Dimensions and Arm Width `c`

At center frequency `f0_GHz`:

```text
lambda0_mm = 299.792458 / f0_GHz
A_min_raw  = lambda0_mm / 10
A_max_raw  = lambda0_mm / 3
```

### Physics and Manufacturing Pre-Pruning

Before launching coarse sweeps, prune infeasible ends of `[A_min_raw, A_max_raw]`:

1. **Upper bound (Bragg / dispersion limit)**:
   ```text
   A_max_mm = min(ceil_0.1(lambda0_mm / 3), floor_0.1(0.52 * lambda0_mm / sqrt(epsilon_r)))
   ```
2. **Lower bound (outer-shell permittivity reachability)**:
   Given layer count `N`, the outermost shell target is
   `eps_outer = 2 - ((N - 0.5) / N)^2`. With minimum manufacturable arm width
   `c_min`, the pure-skeleton volume fill at `b = c_min` is
   `f_bar = 3*(c_min/A)^2 - 2*(c_min/A)^3`, giving estimated minimum permittivity
   `eps_min_est = 1 + f_bar * (epsilon_r - 1)`. Raise `A_min_mm` when
   `eps_min_est > eps_outer + 0.05`.

### Arm Width `c` Rule

Unless the user explicitly supplies an arm width `c`, use:

```text
c_mm = clamp(round(A_mm / 6, 0.1), c_min_mm, min(A_mm, c_max_mm))
```

where the default cap is `c_max_mm = 1.5 mm` (configurable via `--c-max-mm`).
Capping `c` at `1.5 mm` prevents unnecessarily thick struts at low frequencies
(e.g., 5.8 GHz where `A > 9 mm`), keeping weight, loss, and minimum outer-layer
permittivity low while maintaining ample 3D-printing stiffness.

Record that `c` is a derived assumption. If the minimum achievable permittivity
from this `c` cannot reach the outer Luneburg target, perform a bounded `c`
sweep instead of silently clipping the lens.

## Hierarchical A and b Search (Coarse-to-Fine)

Instead of a fixed 7-point uniform `A` grid with a fixed `0.1 mm` `b` step
(which is too coarse in `A` and excessively dense in `b` at low frequencies like
5.8 GHz, yet redundant at 28 GHz), use a three-stage search via
`scripts/plan_unitcell_sweep.py`:

1. **Stage 1 — Coarse Screening (`--stage coarse`)**:
   - Adaptive `A` spacing across the pruned `[A_min, A_max]` using
     `delta_A_coarse = max(0.5 mm, 0.05 * lambda0_mm)`, yielding **4 to 6** `A`
     candidates.
   - Sparse `b` sweep: ~11 points from `c` to `A`, always including `b = c` and
     `b = A`.
   - Center frequency `f0` only (fast trend screening).
   - Select the best `A*` and its immediate neighbor window `[A* - delta_A, A* + delta_A]`
     (include any pass/fail boundary transition or secondary peak if present).
2. **Stage 2 — Focused Refinement (`--stage refine`)**:
   - Search inside the winning `A` window using step
     `delta_A_refine = max(0.2 mm, round(0.01 * lambda0_mm, 0.1))`, skipping
     already-simulated `A` values via `--exclude-a`.
   - Target convergence precision: `delta_A_target = max(c_min_mm, round(0.01 * lambda0_mm, 0.1))`
     (e.g. `~0.5 mm` at 5.8 GHz, `~0.1–0.2 mm` at 28 GHz).
   - Medium `b` sweep (~17 points) and 3 band frequencies `[f_min, f0, f_max]`.
3. **Stage 3 — Final Lock-In (`--stage final`)**:
   - Run the top 1–2 `A` candidates with a dense `b` sweep (~31 points, giving
     `0.1 mm` increments at 28 GHz and `~0.2–0.3 mm` at 5.8 GHz, explicitly
     including `b = c` and `b = A`) across 5 band samples
     `[f_min, 0.25, 0.5, 0.75, f_max]` (duplicate frequencies collapsed).
4. Keep raw, unsmoothed curves for pass/fail decisions. Smoothing is allowed
   only for presentation and must be disclosed.

Before launching any large batch, show the estimated run count and obtain any
required execution approval.

## S-Parameter Inversion

Use complex S11 and S21 from the same mode and normalize impedance
consistently. A standard NRW extraction is:

```text
z = sqrt(((1+s11)^2 - s21^2) / ((1-s11)^2 - s21^2))
z = z with Re(z) >= 0
kd = 2*pi*f*d
n = acos((1-s11^2+s21^2)/(2*s21)) / kd
n = n with Im(n) >= 0
epsilon_eff = n / z
```

Document units for frequency and slab thickness (`d = A` unless modeled
otherwise). Resolve phase wrapping and the `acos` branch before accepting a
curve; do not concatenate branches until the curve is continuous.

## Acceptance Gates

Defaults are configurable but must be reported:

| Gate | Default |
|---|---:|
| Layer count vs `b` variations | `N <= count(stepped b points)` (hard gate) |
| Material mismatch at `b = A` | at most 10% relative |
| Monotonic tolerance | no step below `-0.005` epsilon |
| Maximum normalized adjacent epsilon jump | `0.12` per reference step (`A/30`, = `0.1 mm` at `A = 3 mm`) |
| Maximum normalized second difference | `0.04` epsilon |
| Minimum passing band fraction | `0.80` |
| Center-frequency curve | must pass |

Normalizing jumps by the relative period step `ref_step = A / 30` keeps the
continuity gate physically scale-invariant across 5.8 GHz, 28 GHz, and higher
bands while preserving exact compatibility with `0.1 mm` at `A = 3 mm`.

An `A` candidate is ineligible if any hard gate fails. If no candidate is
eligible, return the best diagnostic curve and explain the failure; do not
build a final lens from it.

For a cross-plus-cube cell, the curve can become steep or saturate near `b = A`.
Material matching must still be checked at `b = A`, and the full curve must
remain monotonic. Continuity may instead be evaluated over the permittivity
interval actually used by the lens (`[eps_outer, eps_inner]`), plus one neighbor
on each side. Record the interval, reference step, and reason. Do not silently
omit a failing high-permittivity tail.

## Ranking and Selected-A Curve Export

After hard filters, rank candidates by:

1. Band-pass fraction.
2. Mean score across sampled frequencies:
   `score = 0.40*material + 0.20*monotonicity + 0.15*jump + 0.15*smoothness + 0.10*span`.
3. Worst-frequency score.
4. Lower fabrication risk and fewer cells only when technical scores tie.

`scripts/evaluate_unitcell_curve.py` automatically exports the selected `A`'s
permittivity curve deliverables:
- `selected_unitcell_curve.txt` (center-frequency `b_mm eps_eff` lookup table)
- `selected_unitcell_curve.csv` (all band frequencies for selected `A`)
- `selected_A_<A>mm_curve.svg` (visual curve with tolerance and `[1.0, 2.0]` band)

## Lens Mapping and Final Geometry

For `N` layers:

```text
R_mm = N * A_mm
radius_i = (i - 0.5) * A_mm, i = 1..N
epsilon_target_i = 2 - (radius_i / R_mm)^2
```

Quantize each layer's `b_i` to an exact discrete candidate in the selected
center-frequency stepped `b` list by choosing `(b_k, eps_eff(b_k))` that
minimizes `|eps_eff(b_k) - epsilon_target_i|` (breaking exact ties by proximity
to the linear-interpolation estimate, then smaller `b_k`), and assign its exact
simulated `eps_eff(b_k)` as the realized layer permittivity. Adjacent layers
may share the same quantized `b_k` when their target permittivity difference is
smaller than the discrete step. Record the quantization error
`Delta eps = eps_eff(b_k) - epsilon_target_i` for every layer (continuous
interpolation is used only if explicitly requested via
`--b-selection interpolated`). Require the target range to lie within the
accepted simulated range, allowing only explicit numerical tolerance. Clipping
must be reported and requires user acceptance.

### Reusing a Validated Unit Cell When Only Layer Count `N` Changes

Because the unit-cell effective permittivity curve `eps_eff(b)` depends only on
frequency, material (`eps_r`, `tan_delta`), pitch `a`, and arm width `c` — not
on `N` — changing **only `N`** does NOT require re-running `a`/`b` sweeps or
HFSS unit-cell simulations:

1. Reuse the validated stepped `(b, eps_eff)` curve (e.g., via
   `--from-readme <prior_README.md> --layer-count <new_N>`) and the existing
   `F<f0>_Unitcell_a<a>.aedt`.
2. Re-check both layer-dependent gates for the new `N`:
   - `N <= count(stepped b variations)` (hard gate).
   - `eps_min <= 2 - ((N - 0.5)/N)^2` and `eps_max >= 2 - (0.5/N)^2` (outermost
     shell reachability; only fails if `N` increases past what `c/a` can reach).
3. Quantize the new `N` layer values of `b` to the discrete stepped `b` list in
   the reused curve and directly rebuild `F<f0>_Luneburg_L<N>.aedt`, updated
   `README.md`, and updated curve plots.

Place cells in the positive octant. A cell center is inside the lens when:

```text
sqrt((x + 0.5)^2 + (y + 0.5)^2 + (z + 0.5)^2) * A <= R
```

Merge contiguous equal-width arms along X, Y, and Z into long bars and keep
shell-specific central cubes (`b_i x b_i x b_i`). By default, build the
complete spherical lens via Python-generated VBScript (`--method vbs --geometry full --full-mode mirror`):
construct the 1/8 positive octant first, then apply `DuplicateMirror` three
times across the YZ (`x=0`), XZ (`y=0`), and XY (`z=0`) planes. Always verify
`N <= count(stepped b variations)`, output an English `README.md` (with material
name, `eps_r`, `tan_delta`, and the per-layer selected `b` and permittivity
table), keep ONLY the final selected-`a` unit-cell `.aedt` named
`F<f0>_Unitcell_a<a_val>.aedt`, name the full lens `F<f0>_Luneburg_L<N>.aedt`,
and include the stepped `b` permittivity curve plot (`.png` / `.svg`). Do not
deliver shell manifest CSVs or JSON reports in the final deliverable directory.

## Final Checks

- Confirm the material name, permittivity, and loss tangent in the AEDT file.
- Confirm the selected `A`, `c`, all `b` values, and `N`, and verify that every
  layer `b_i` is an exact member of the stepped `b` candidate list (with
  quantization error `Delta eps` reported).
- Verify the selected-A permittivity curve files (TXT/CSV/SVG) are saved in the
  output directory alongside the model.
- Verify the cell count against an independent calculation.
- Verify each shell count and that no cells lie outside radius `R`.
- Check the HFSS log for script errors and report warnings.
- State clearly whether the saved lens is geometry-only or solved.
