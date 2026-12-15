#!/usr/bin/env python3
"""Create a hierarchical A/b/frequency unit-cell simulation plan.

Supports three stages:
  - coarse : pre-pruned [A_min, A_max], adaptive coarse A step, sparse b grid, center frequency
  - refine : focused A window around coarse winner(s), finer A step, medium b grid, 3 band samples
  - final  : dense b grid + full band (5 samples) for the winning 1-2 A candidates
"""

from __future__ import annotations

import argparse
import csv
import math
from pathlib import Path


def round_step(value: float, step: float) -> float:
    return round(round(value / step) * step, 10)


def ceil_step(value: float, step: float) -> float:
    return round(math.ceil((value - 1e-12) / step) * step, 10)


def floor_step(value: float, step: float) -> float:
    return round(math.floor((value + 1e-12) / step) * step, 10)


def unique_sorted(values: list[float]) -> list[float]:
    result: list[float] = []
    for value in sorted(values):
        rounded = round(value, 10)
        if not result or abs(rounded - result[-1]) > 1e-9:
            result.append(rounded)
    return result


def parse_float_list(raw: str | None) -> list[float]:
    if not raw:
        return []
    values: list[float] = []
    for part in raw.split(","):
        token = part.strip()
        if token:
            values.append(float(token))
    return unique_sorted(values)


def frequency_samples(
    f_min: float, f_max: float, count: int
) -> list[float]:
    if abs(f_max - f_min) < 1e-12:
        return [round(f_min, 10)]
    if count <= 1:
        return [round((f_min + f_max) / 2.0, 10)]
    return unique_sorted(
        [
            f_min + index * (f_max - f_min) / (count - 1)
            for index in range(count)
        ]
    )


def choose_c_mm(
    a_mm: float,
    explicit_c_mm: float | None,
    c_min_mm: float,
    c_max_mm: float,
) -> float:
    if explicit_c_mm is not None:
        return round(explicit_c_mm, 10)
    upper = min(a_mm, c_max_mm)
    lower = min(c_min_mm, upper)
    raw = round_step(a_mm / 6.0, 0.1)
    return round(min(max(raw, lower), upper), 10)


def estimate_skeleton_eps(a_mm: float, c_mm: float, material_eps: float) -> float:
    ratio = min(max(c_mm / a_mm, 0.0), 1.0)
    fill = 3.0 * (ratio**2) - 2.0 * (ratio**3)
    return 1.0 + fill * (material_eps - 1.0)


def preprune_a_bounds(
    lambda0_mm: float,
    material_eps: float,
    c_min_mm: float,
    explicit_c_mm: float | None,
    layer_count: int | None,
    disable_pruning: bool,
) -> tuple[float, float, list[str]]:
    notes: list[str] = []
    a_min = floor_step(lambda0_mm / 10.0, 0.1)
    a_max_std = ceil_step(lambda0_mm / 3.0, 0.1)

    if disable_pruning:
        a_max = a_max_std
        notes.append("Pre-pruning disabled; using [lambda0/10, lambda0/3].")
    else:
        bragg_cap = floor_step(
            0.52 * lambda0_mm / math.sqrt(material_eps), 0.1
        )
        a_max = min(a_max_std, bragg_cap)
        if a_max < a_max_std:
            notes.append(
                f"Upper bound pruned by 0.52*lambda0/sqrt(eps_r): "
                f"{a_max_std:.1f} -> {a_max:.1f} mm"
            )
        if layer_count is not None and layer_count >= 1:
            outer_target = 2.0 - ((layer_count - 0.5) / layer_count) ** 2
            c_probe = explicit_c_mm if explicit_c_mm is not None else c_min_mm
            candidate = a_min
            while candidate < a_max - 0.1:
                est_eps = estimate_skeleton_eps(candidate, c_probe, material_eps)
                b_steps_avail = int(math.floor((candidate - c_probe) / 0.1 + 1e-9)) + 1
                if est_eps <= outer_target + 0.05 and b_steps_avail >= layer_count:
                    break
                candidate = round(candidate + 0.1, 10)
            if candidate > a_min:
                notes.append(
                    f"Lower bound pruned for N={layer_count} "
                    f"(outer eps={outer_target:.3f}, c_probe={c_probe:.2f} mm, "
                    f"require b-count >= N): {a_min:.1f} -> {candidate:.1f} mm"
                )
                a_min = candidate

    if a_max <= a_min:
        a_max = round(a_min + 0.1, 10)
    return a_min, a_max, notes


def generate_a_grid(
    a_min: float,
    a_max: float,
    a_step: float | None,
    a_count: int | None,
) -> list[float]:
    if a_count is not None:
        if a_count <= 1 or abs(a_max - a_min) < 1e-9:
            return [round(a_min, 10)]
        return unique_sorted(
            [
                round_step(
                    a_min + idx * (a_max - a_min) / (a_count - 1), 0.1
                )
                for idx in range(a_count)
            ]
        )
    assert a_step is not None and a_step > 0
    values: list[float] = []
    val = a_min
    while val < a_max - 1e-9:
        values.append(round_step(val, 0.1))
        val += a_step
    values.append(round_step(a_max, 0.1))
    return unique_sorted(values)


def b_samples(
    c_mm: float,
    a_mm: float,
    b_step_mm: float | None,
    b_count: int | None,
) -> list[float]:
    span = a_mm - c_mm
    if span <= 1e-9:
        return [round(a_mm, 10)]

    if b_step_mm is not None:
        step = b_step_mm
    else:
        target_count = max(2, b_count or 11)
        raw_step = span / (target_count - 1)
        step = max(0.1, round_step(raw_step, 0.1))

    values: list[float] = []
    value = c_mm
    while value < a_mm - 1e-9:
        values.append(round(value, 10))
        value += step
    values.append(round(a_mm, 10))
    return unique_sorted(values)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage",
        choices=("coarse", "refine", "final"),
        default="coarse",
        help="Hierarchical search stage (default: coarse).",
    )
    parser.add_argument("--f-min", required=True, type=float, help="GHz")
    parser.add_argument("--f-max", required=True, type=float, help="GHz")
    parser.add_argument("--material-eps", required=True, type=float)
    parser.add_argument(
        "--layer-count",
        type=int,
        help="Optional lens layer count N for lower-bound A pre-pruning.",
    )
    parser.add_argument(
        "--a-min", type=float, help="Explicit A search lower bound in mm."
    )
    parser.add_argument(
        "--a-max", type=float, help="Explicit A search upper bound in mm."
    )
    parser.add_argument(
        "--a-values",
        type=str,
        help="Comma-separated explicit A candidates in mm (useful for final stage).",
    )
    parser.add_argument(
        "--exclude-a",
        type=str,
        help="Comma-separated A values in mm already simulated in an earlier stage.",
    )
    parser.add_argument(
        "--a-step", type=float, help="Explicit A step in mm."
    )
    parser.add_argument(
        "--a-count", type=int, help="Explicit number of A candidates."
    )
    parser.add_argument(
        "--b-step",
        "--d-step",
        dest="b_step",
        type=float,
        help="Explicit central-cube b step in mm (overrides --b-count).",
    )
    parser.add_argument(
        "--b-count",
        type=int,
        help="Target number of b points per A (stage defaults: coarse=11, refine=17, final=31).",
    )
    parser.add_argument(
        "--c-mm",
        type=float,
        help="Explicit cross arm width c in mm (overrides clamp(round(A/6,0.1), c_min, min(A, c_max))).",
    )
    parser.add_argument(
        "--manufacturing-min-mm",
        "--c-min-mm",
        dest="c_min_mm",
        type=float,
        default=0.1,
        help="Minimum manufacturable arm width c_min in mm (default: 0.1).",
    )
    parser.add_argument(
        "--c-max-mm",
        type=float,
        default=1.5,
        help="Maximum default arm width c_max in mm (default: 1.5).",
    )
    parser.add_argument(
        "--frequency-count",
        type=int,
        help="Number of frequency samples (stage defaults: coarse=1, refine=3, final=5).",
    )
    parser.add_argument(
        "--no-prune",
        action="store_true",
        help="Disable physics/manufacturing pre-pruning of [A_min, A_max].",
    )
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    if args.f_min <= 0 or args.f_max < args.f_min:
        parser.error("Require 0 < f_min <= f_max.")
    if args.material_eps < 2:
        parser.error(
            "A standard Luneburg lens needs material epsilon_r >= 2 "
            "to realize the center permittivity."
        )
    if args.c_min_mm <= 0 or args.c_max_mm < args.c_min_mm:
        parser.error("Require 0 < c_min_mm <= c_max_mm.")
    if args.b_step is not None and args.b_step <= 0:
        parser.error("--b-step must be positive.")

    f0_ghz = (args.f_min + args.f_max) / 2.0
    lambda0_mm = 299.792458 / f0_ghz
    delta_a_target = max(args.c_min_mm, round_step(0.01 * lambda0_mm, 0.1))

    stage_defaults = {
        "coarse": {"b_count": 11, "freq_count": 1},
        "refine": {"b_count": 17, "freq_count": 3},
        "final": {"b_count": 31, "freq_count": 5},
    }
    b_count = (
        args.b_count
        if args.b_count is not None
        else stage_defaults[args.stage]["b_count"]
    )
    freq_count = (
        args.frequency_count
        if args.frequency_count is not None
        else stage_defaults[args.stage]["freq_count"]
    )

    pruned_min, pruned_max, prune_notes = preprune_a_bounds(
        lambda0_mm=lambda0_mm,
        material_eps=args.material_eps,
        c_min_mm=args.c_min_mm,
        explicit_c_mm=args.c_mm,
        layer_count=args.layer_count,
        disable_pruning=args.no_prune,
    )

    explicit_a = parse_float_list(args.a_values)
    excluded_a = parse_float_list(args.exclude_a)

    if explicit_a:
        a_values = explicit_a
    else:
        if args.stage == "refine" and (args.a_min is None or args.a_max is None):
            parser.error(
                "Stage 'refine' requires --a-min and --a-max (or --a-values)."
            )
        if args.stage == "final" and (args.a_min is None or args.a_max is None):
            parser.error(
                "Stage 'final' requires --a-values (or --a-min and --a-max)."
            )
        a_min = args.a_min if args.a_min is not None else pruned_min
        a_max = args.a_max if args.a_max is not None else pruned_max
        if a_max < a_min:
            parser.error("Require --a-max >= --a-min.")

        if args.a_count is not None:
            a_values = generate_a_grid(a_min, a_max, None, args.a_count)
        elif args.a_step is not None:
            a_values = generate_a_grid(a_min, a_max, args.a_step, None)
        elif args.stage == "coarse":
            width = a_max - a_min
            adaptive_step = max(0.5, 0.05 * lambda0_mm)
            target_count = int(round(width / adaptive_step)) + 1
            target_count = min(max(target_count, 4), 6)
            a_values = generate_a_grid(a_min, a_max, None, target_count)
        elif args.stage == "refine":
            refine_step = max(0.1, round_step(max(0.2, 0.01 * lambda0_mm), 0.1))
            a_values = generate_a_grid(a_min, a_max, refine_step, None)
        else:
            a_values = generate_a_grid(a_min, a_max, delta_a_target, None)

    if excluded_a:
        a_values = [
            a_val
            for a_val in a_values
            if all(abs(a_val - ex) > 1e-6 for ex in excluded_a)
        ]
    if not a_values:
        parser.error("No A candidates remain after applying --exclude-a.")

    f_values = frequency_samples(args.f_min, args.f_max, freq_count)

    rows: list[dict[str, object]] = []
    simulation_id = 0
    for a_index, a_mm in enumerate(a_values, start=1):
        c_mm = choose_c_mm(
            a_mm=a_mm,
            explicit_c_mm=args.c_mm,
            c_min_mm=args.c_min_mm,
            c_max_mm=args.c_max_mm,
        )
        if c_mm <= 0 or c_mm > a_mm:
            parser.error(f"Invalid c for A={a_mm}: {c_mm}")

        b_vals = b_samples(
            c_mm=c_mm,
            a_mm=a_mm,
            b_step_mm=args.b_step,
            b_count=b_count,
        )
        if args.layer_count is not None and args.stage == "final":
            if len(b_vals) < args.layer_count:
                parser.error(
                    f"Layer count N={args.layer_count} exceeds available b variations "
                    f"({len(b_vals)}) for A={a_mm:.3f} mm, c={c_mm:.3f} mm. "
                    "Increase A, reduce c, reduce b step, or reduce layer count N."
                )
        for f_ghz in f_values:
            for b_mm in b_vals:
                simulation_id += 1
                rows.append(
                    {
                        "simulation_id": f"{args.stage[0].upper()}A{a_index:02d}_{simulation_id:04d}",
                        "stage": args.stage,
                        "A_index": a_index,
                        "A_mm": f"{a_mm:.6f}",
                        "c_mm": f"{c_mm:.6f}",
                        "A_over_lambda0": f"{a_mm / lambda0_mm:.6f}",
                        "f_GHz": f"{f_ghz:.6f}",
                        "b_mm": f"{b_mm:.6f}",
                        "b_is_filled_state": int(abs(b_mm - a_mm) < 1e-9),
                    }
                )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    print(f"Stage: {args.stage}")
    print(f"Plan: {len(rows)} unit-cell simulations")
    print(f"f0: {f0_ghz:.6f} GHz, lambda0: {lambda0_mm:.6f} mm")
    print(f"Target A convergence precision: {delta_a_target:.3f} mm")
    for note in prune_notes:
        print(f"Note: {note}")
    print(f"A candidates ({len(a_values)}): {', '.join(f'{v:.3f}' for v in a_values)} mm")
    print(f"c_max cap: {args.c_max_mm:.3f} mm, c_min: {args.c_min_mm:.3f} mm")
    print(f"Frequency samples ({len(f_values)}): {', '.join(f'{v:.3f}' for v in f_values)} GHz")
    print(f"CSV: {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
