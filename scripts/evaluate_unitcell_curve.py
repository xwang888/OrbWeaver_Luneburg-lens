#!/usr/bin/env python3
"""Evaluate A/b unit-cell sweeps for a Luneburg lens design.

Input CSV columns:
    A_mm, f_GHz, b_mm, eps_eff   (also accepts legacy D_mm as fallback)

The script groups rows by A and frequency, calculates material-match,
monotonicity, scale-invariant continuity, and smoothness metrics, ranks the A
candidates, writes evaluation JSON, all-candidate SVG plots, and dedicated
selected-A permittivity curve deliverables (TXT lookup, CSV, and SVG).
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


COLOR_PALETTE = [
    "#2563eb",
    "#dc2626",
    "#059669",
    "#d97706",
    "#7c3aed",
    "#0891b2",
    "#be123c",
    "#4d7c0f",
]


@dataclass
class Point:
    b_mm: float
    eps_eff: float


def parse_float(row: dict[str, str], names: Iterable[str], label: str) -> float:
    for name in names:
        value = row.get(name)
        if value is not None and value.strip() != "":
            try:
                return float(value)
            except ValueError as exc:
                raise ValueError(f"Invalid {label}: {value!r}") from exc
    raise ValueError(f"Missing required column for {label}: {', '.join(names)}")


def load_rows(path: Path) -> dict[tuple[float, float], list[Point]]:
    groups: dict[tuple[float, float], list[Point]] = defaultdict(list)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError("Input CSV has no header.")
        for row in reader:
            if not any(value and value.strip() for value in row.values()):
                continue
            a_mm = parse_float(row, ("A_mm", "a_mm", "A"), "A_mm")
            f_ghz = parse_float(row, ("f_GHz", "freq_GHz", "frequency_GHz"), "f_GHz")
            b_mm = parse_float(row, ("b_mm", "b", "D_mm", "d_mm", "D"), "b_mm")
            eps = parse_float(
                row,
                ("eps_eff", "epsilon_eff", "eps_r_eff", "effective_permittivity"),
                "eps_eff",
            )
            if not all(math.isfinite(value) for value in (a_mm, f_ghz, b_mm, eps)):
                raise ValueError(f"Non-finite value in row: {row}")
            groups[(a_mm, f_ghz)].append(Point(b_mm=b_mm, eps_eff=eps))
    if not groups:
        raise ValueError("Input CSV contains no data rows.")
    return groups


def deduplicate_points(points: list[Point]) -> list[Point]:
    by_b: dict[float, list[float]] = defaultdict(list)
    for point in points:
        by_b[round(point.b_mm, 9)].append(point.eps_eff)
    return [
        Point(b_mm=b_mm, eps_eff=sum(values) / len(values))
        for b_mm, values in sorted(by_b.items())
    ]


def calculate_metrics(
    a_mm: float,
    points: list[Point],
    material_eps: float,
    material_tol: float,
    monotonic_tol: float,
    max_jump: float,
    max_second_diff: float,
    continuity_eps_min: float | None = None,
    continuity_eps_max: float | None = None,
    jump_ref_mode: str = "relative",
    jump_ref_fraction: float = 1.0 / 30.0,
    layer_count: int | None = None,
) -> dict[str, object]:
    points = deduplicate_points(points)
    if len(points) < 2:
        return {
            "pass": False,
            "reasons": ["At least two distinct b points are required."],
            "point_count": len(points),
            "score": 0.0,
        }

    b_values = [point.b_mm for point in points]
    eps_values = [point.eps_eff for point in points]
    full_b_steps = [
        b_values[index + 1] - b_values[index]
        for index in range(len(b_values) - 1)
    ]
    if any(step <= 0 for step in full_b_steps):
        raise ValueError("b values must increase strictly.")
    full_diffs = [
        eps_values[index + 1] - eps_values[index]
        for index in range(len(eps_values) - 1)
    ]
    reversals = [
        index
        for index, delta in enumerate(full_diffs)
        if delta < -abs(monotonic_tol)
    ]

    continuity_points = points
    if continuity_eps_min is not None or continuity_eps_max is not None:
        if continuity_eps_min is None or continuity_eps_max is None:
            raise ValueError(
                "continuity_eps_min and continuity_eps_max must be used together"
            )
        first_inside = next(
            (
                index
                for index, point in enumerate(points)
                if point.eps_eff >= continuity_eps_min
            ),
            len(points) - 1,
        )
        last_inside = max(
            (
                index
                for index, point in enumerate(points)
                if point.eps_eff <= continuity_eps_max
            ),
            default=0,
        )
        start_index = max(0, first_inside - 1)
        end_index = min(len(points) - 1, last_inside + 1)
        continuity_points = points[start_index : end_index + 1]
    if len(continuity_points) < 2:
        raise ValueError("Continuity window contains fewer than two points.")

    continuity_b = [point.b_mm for point in continuity_points]
    continuity_eps = [point.eps_eff for point in continuity_points]
    b_steps = [
        continuity_b[index + 1] - continuity_b[index]
        for index in range(len(continuity_b) - 1)
    ]
    diffs = [
        continuity_eps[index + 1] - continuity_eps[index]
        for index in range(len(continuity_eps) - 1)
    ]

    # Relative normalization (ref_step = A / 30) equals 0.1 mm when A = 3 mm,
    # keeping thresholds scale-invariant across 5.8 GHz, 28 GHz, etc.
    ref_step_mm = (
        a_mm * jump_ref_fraction if jump_ref_mode == "relative" else 0.1
    )
    normalized_jumps = [
        delta / step * ref_step_mm
        for delta, step in zip(diffs, b_steps)
    ]
    second_diffs = [
        normalized_jumps[index + 1] - normalized_jumps[index]
        for index in range(len(normalized_jumps) - 1)
    ]

    filled_eps = eps_values[-1]
    abs_error = abs(filled_eps - material_eps)
    relative_error = abs_error / max(abs(material_eps), 1e-15)
    max_jump_observed = max(abs(delta) for delta in normalized_jumps)
    max_second_observed = (
        max(abs(delta) for delta in second_diffs) if second_diffs else 0.0
    )
    eps_span = max(eps_values) - min(eps_values)

    numeric_tolerance = 1e-12
    material_pass = relative_error <= material_tol + numeric_tolerance
    monotonic_pass = not reversals
    jump_pass = max_jump_observed <= max_jump + numeric_tolerance
    smoothness_pass = (
        max_second_observed <= max_second_diff + numeric_tolerance
    )
    distinct_b_count = len(points)
    usable_b_count = sum(
        1 for pt in points if 1.0 - 1e-6 <= pt.eps_eff <= 2.0 + 1e-6
    )
    layer_count_pass = (
        True if layer_count is None else (distinct_b_count >= layer_count)
    )

    match_score = max(0.0, 1.0 - relative_error / max(material_tol, 1e-15))
    mono_score = max(0.0, 1.0 - len(reversals) / len(full_diffs))
    jump_score = max(0.0, 1.0 - max_jump_observed / max(max_jump, 1e-15))
    smooth_score = max(
        0.0, 1.0 - max_second_observed / max(max_second_diff, 1e-15)
    )
    target_span = max(0.5, abs(material_eps) - 1.0)
    span_score = min(1.0, eps_span / target_span)
    score = (
        0.40 * match_score
        + 0.20 * mono_score
        + 0.15 * jump_score
        + 0.15 * smooth_score
        + 0.10 * span_score
    )

    reasons: list[str] = []
    if not material_pass:
        reasons.append(
            f"b=A mismatch is {relative_error:.1%}, above "
            f"{material_tol:.1%}."
        )
    if not monotonic_pass:
        reasons.append(
            f"Detected {len(reversals)} monotonicity reversal(s) with "
            f"tolerance {monotonic_tol:.4g}."
        )
    if not jump_pass:
        reasons.append(
            f"Maximum normalized jump {max_jump_observed:.4g} "
            f"(ref step {ref_step_mm:.4g} mm) exceeds {max_jump:.4g}."
        )
    if not smoothness_pass:
        reasons.append(
            f"Maximum second difference {max_second_observed:.4g} exceeds "
            f"{max_second_diff:.4g}."
        )
    if not layer_count_pass:
        reasons.append(
            f"Lens layer count N={layer_count} exceeds available b variations "
            f"({distinct_b_count})."
        )

    pass_all = (
        material_pass
        and monotonic_pass
        and jump_pass
        and smoothness_pass
        and layer_count_pass
    )
    return {
        "pass": pass_all,
        "reasons": reasons,
        "point_count": len(points),
        "distinct_b_count": distinct_b_count,
        "usable_b_count_in_1_to_2": usable_b_count,
        "layer_count_pass": layer_count_pass,
        "continuity_point_count": len(continuity_points),
        "continuity_eps_window": (
            {
                "min": continuity_eps_min,
                "max": continuity_eps_max,
            }
            if continuity_eps_min is not None and continuity_eps_max is not None
            else None
        ),
        "continuity_ref_mode": jump_ref_mode,
        "continuity_ref_step_mm": round(ref_step_mm, 6),
        "b_min_mm": b_values[0],
        "b_max_mm": b_values[-1],
        "epsilon_min": min(eps_values),
        "epsilon_max": max(eps_values),
        "epsilon_span": eps_span,
        "filled_epsilon": filled_eps,
        "material_abs_error": abs_error,
        "material_relative_error": relative_error,
        "material_pass": material_pass,
        "monotonic_pass": monotonic_pass,
        "monotonic_reversals": len(reversals),
        "max_adjacent_jump": max_jump_observed,
        "jump_pass": jump_pass,
        "max_second_difference": max_second_observed,
        "smoothness_pass": smoothness_pass,
        "score": round(score, 6),
        "components": {
            "material": round(match_score, 6),
            "monotonicity": round(mono_score, 6),
            "jump": round(jump_score, 6),
            "smoothness": round(smooth_score, 6),
            "span": round(span_score, 6),
        },
    }


def aggregate_candidates(
    groups: dict[tuple[float, float], list[Point]],
    metrics_by_group: dict[tuple[float, float], dict[str, object]],
    center_frequency: float,
    min_band_pass: float,
) -> tuple[list[dict[str, object]], dict[str, object] | None]:
    a_values = sorted({a_mm for a_mm, _ in groups})
    candidates: list[dict[str, object]] = []

    for a_mm in a_values:
        frequencies = sorted(
            f_ghz for group_a, f_ghz in groups if group_a == a_mm
        )
        group_metrics = [metrics_by_group[(a_mm, f_ghz)] for f_ghz in frequencies]
        pass_count = sum(bool(metric["pass"]) for metric in group_metrics)
        band_fraction = pass_count / len(group_metrics)
        center_group = min(
            frequencies, key=lambda f_ghz: abs(f_ghz - center_frequency)
        )
        center_metrics = metrics_by_group[(a_mm, center_group)]
        center_pass = bool(center_metrics["pass"])
        eligible = center_pass and band_fraction >= min_band_pass
        mean_score = sum(float(metric["score"]) for metric in group_metrics) / len(
            group_metrics
        )
        worst_score = min(float(metric["score"]) for metric in group_metrics)
        candidates.append(
            {
                "A_mm": a_mm,
                "eligible": eligible,
                "center_frequency_GHz": center_group,
                "center_pass": center_pass,
                "band_pass_fraction": round(band_fraction, 6),
                "mean_score": round(mean_score, 6),
                "worst_score": round(worst_score, 6),
                "frequency_metrics": [
                    {"f_GHz": f_ghz, **metrics_by_group[(a_mm, f_ghz)]}
                    for f_ghz in frequencies
                ],
            }
        )

    eligible_candidates = [candidate for candidate in candidates if candidate["eligible"]]
    if eligible_candidates:
        selected = max(
            eligible_candidates,
            key=lambda candidate: (
                candidate["band_pass_fraction"],
                candidate["mean_score"],
                candidate["worst_score"],
            ),
        )
        selected["selection_status"] = "passed"
    else:
        selected = max(
            candidates,
            key=lambda candidate: (
                candidate["center_pass"],
                candidate["band_pass_fraction"],
                candidate["mean_score"],
                candidate["worst_score"],
            ),
        )
        selected["selection_status"] = "review_required"
    selected["selection_reason"] = (
        "Best eligible candidate."
        if selected["selection_status"] == "passed"
        else "No candidate passed all configured gates; best diagnostic candidate returned."
    )
    return candidates, selected


def svg_polyline(
    points: list[Point],
    x_min: float,
    x_max: float,
    y_min: float,
    y_max: float,
    margin_left: int,
    margin_top: int,
    plot_width: int,
    plot_height: int,
) -> str:
    if x_max <= x_min:
        x_max = x_min + 1.0
    if y_max <= y_min:
        y_max = y_min + 1.0
    coordinates = []
    for point in points:
        x_px = margin_left + (point.b_mm - x_min) / (x_max - x_min) * plot_width
        y_px = (
            margin_top
            + (y_max - point.eps_eff) / (y_max - y_min) * plot_height
        )
        coordinates.append(f"{x_px:.2f},{y_px:.2f}")
    return " ".join(coordinates)


def write_svg_plot(
    output_path: Path,
    a_mm: float,
    curves: list[tuple[float, list[Point]]],
    material_eps: float,
    material_tol: float,
    title_prefix: str = "",
    highlight_luneburg_band: bool = False,
) -> None:
    width = 960
    height = 620
    margin_left = 92
    margin_right = 42
    margin_top = 74
    margin_bottom = 78
    plot_width = width - margin_left - margin_right
    plot_height = height - margin_top - margin_bottom

    all_points = [point for _, points in curves for point in points]
    x_min = min(point.b_mm for point in all_points)
    x_max = max(point.b_mm for point in all_points)
    y_min = min(
        min(point.eps_eff for point in all_points),
        1.0 if highlight_luneburg_band else material_eps * (1.0 - material_tol),
    ) - 0.05
    y_max = max(
        max(point.eps_eff for point in all_points),
        material_eps * (1.0 + material_tol),
        2.0 if highlight_luneburg_band else 0.0,
    ) + 0.05

    def y_pixel(value: float) -> float:
        return margin_top + (y_max - value) / (y_max - y_min) * plot_height

    title = (
        f"{title_prefix}A={a_mm:g} mm effective permittivity vs b"
        if title_prefix
        else f"A={a_mm:g} mm effective permittivity vs b"
    )
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
        f'height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<style>text{font-family:Arial,sans-serif;fill:#111827}'
        '.axis{stroke:#374151;stroke-width:1.2}'
        '.grid{stroke:#e5e7eb;stroke-width:1}'
        '.target{stroke:#111827;stroke-width:1.3;stroke-dasharray:7 5}'
        '</style>',
        f'<text x="{width / 2:.1f}" y="32" text-anchor="middle" '
        f'font-size="20" font-weight="bold">{html.escape(title)}</text>',
        f'<text x="{width / 2:.1f}" y="{height - 22}" text-anchor="middle" '
        'font-size="15">Central cube side b (mm)</text>',
        f'<text x="24" y="{height / 2:.1f}" text-anchor="middle" '
        'font-size="15" transform="rotate(-90 24 '
        f'{height / 2:.1f})">Effective relative permittivity</text>',
    ]

    if highlight_luneburg_band:
        y_top = y_pixel(2.0)
        y_bot = y_pixel(1.0)
        parts.append(
            f'<rect x="{margin_left}" y="{y_top:.2f}" '
            f'width="{plot_width}" height="{max(0.0, y_bot - y_top):.2f}" '
            'fill="#dbeafe" fill-opacity="0.35"/>'
        )
        parts.append(
            f'<text x="{margin_left + plot_width - 6}" y="{y_top + 15:.2f}" '
            'text-anchor="end" font-size="11" fill="#1d4ed8">'
            'Luneburg target band [1.0, 2.0]</text>'
        )

    for index in range(6):
        ratio = index / 5
        x_value = x_min + ratio * (x_max - x_min)
        x_px = margin_left + ratio * plot_width
        y_value = y_min + ratio * (y_max - y_min)
        y_px = margin_top + (1.0 - ratio) * plot_height
        parts.extend(
            [
                f'<line class="grid" x1="{x_px:.2f}" y1="{margin_top}" '
                f'x2="{x_px:.2f}" y2="{margin_top + plot_height}"/>',
                f'<line class="grid" x1="{margin_left}" y1="{y_px:.2f}" '
                f'x2="{margin_left + plot_width}" y2="{y_px:.2f}"/>',
                f'<text x="{x_px:.2f}" y="{margin_top + plot_height + 24}" '
                f'text-anchor="middle" font-size="12">{x_value:.2f}</text>',
                f'<text x="{margin_left - 12}" y="{y_px + 4:.2f}" '
                f'text-anchor="end" font-size="12">{y_value:.2f}</text>',
            ]
        )

    parts.extend(
        [
            f'<line class="axis" x1="{margin_left}" y1="{margin_top}" '
            f'x2="{margin_left}" y2="{margin_top + plot_height}"/>',
            f'<line class="axis" x1="{margin_left}" '
            f'y1="{margin_top + plot_height}" '
            f'x2="{margin_left + plot_width}" '
            f'y2="{margin_top + plot_height}"/>',
        ]
    )

    lower_target = material_eps * (1.0 - material_tol)
    upper_target = material_eps * (1.0 + material_tol)
    for value, label in (
        (material_eps, "material epsilon"),
        (lower_target, "lower tolerance"),
        (upper_target, "upper tolerance"),
    ):
        y_px = y_pixel(value)
        parts.extend(
            [
                f'<line class="target" x1="{margin_left}" y1="{y_px:.2f}" '
                f'x2="{margin_left + plot_width}" y2="{y_px:.2f}"/>',
                f'<text x="{margin_left + plot_width - 4}" '
                f'y="{y_px - 5:.2f}" text-anchor="end" font-size="11">'
                f'{html.escape(label)}={value:.3f}</text>',
            ]
        )

    legend_x = margin_left + 18
    legend_y = margin_top + 20
    for index, (frequency, points) in enumerate(sorted(curves)):
        color = COLOR_PALETTE[index % len(COLOR_PALETTE)]
        polyline = svg_polyline(
            points,
            x_min,
            x_max,
            y_min,
            y_max,
            margin_left,
            margin_top,
            plot_width,
            plot_height,
        )
        parts.append(
            f'<polyline fill="none" stroke="{color}" stroke-width="2.5" '
            f'points="{polyline}"/>'
        )
        for point in points:
            x_px = (
                margin_left
                + (point.b_mm - x_min) / max(x_max - x_min, 1e-12) * plot_width
            )
            y_px = y_pixel(point.eps_eff)
            parts.append(
                f'<circle cx="{x_px:.2f}" cy="{y_px:.2f}" r="2.7" '
                f'fill="{color}"/>'
            )
        legend_y_value = legend_y + index * 22
        parts.extend(
            [
                f'<line x1="{legend_x}" y1="{legend_y_value}" '
                f'x2="{legend_x + 25}" y2="{legend_y_value}" '
                f'stroke="{color}" stroke-width="3"/>',
                f'<text x="{legend_x + 33}" y="{legend_y_value + 4}" '
                f'font-size="12">{frequency:g} GHz</text>',
            ]
        )

    parts.append("</svg>")
    output_path.write_text("\n".join(parts) + "\n", encoding="utf-8")


def write_selected_curve_deliverables(
    selected_dir: Path,
    selected: dict[str, object],
    groups: dict[tuple[float, float], list[Point]],
    material_eps: float,
    material_tol: float,
) -> dict[str, str]:
    selected_dir.mkdir(parents=True, exist_ok=True)
    a_mm = float(selected["A_mm"])
    center_freq = float(selected["center_frequency_GHz"])
    status = str(selected["selection_status"])

    selected_curves = [
        (f_ghz, deduplicate_points(groups[(a_mm, f_ghz)]))
        for f_ghz in sorted(f for group_a, f in groups if group_a == a_mm)
    ]
    center_points = deduplicate_points(groups[(a_mm, center_freq)])

    lookup_txt = selected_dir / "selected_unitcell_curve.txt"
    txt_lines = [
        f"# Selected unit-cell center-frequency permittivity curve",
        f"# A_mm={a_mm:.6f}",
        f"# f_GHz={center_freq:.6f}",
        f"# material_epsilon_r={material_eps:.6f}",
        f"# selection_status={status}",
        "# columns: b_mm eps_eff",
    ]
    for point in center_points:
        txt_lines.append(f"{point.b_mm:.6f} {point.eps_eff:.9f}")
    lookup_txt.write_text("\n".join(txt_lines) + "\n", encoding="utf-8")

    curve_csv = selected_dir / "selected_unitcell_curve.csv"
    with curve_csv.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["A_mm", "f_GHz", "b_mm", "eps_eff"]
        )
        writer.writeheader()
        for f_ghz, pts in selected_curves:
            for pt in pts:
                writer.writerow(
                    {
                        "A_mm": f"{a_mm:.6f}",
                        "f_GHz": f"{f_ghz:.6f}",
                        "b_mm": f"{pt.b_mm:.6f}",
                        "eps_eff": f"{pt.eps_eff:.9f}",
                    }
                )

    curve_svg = selected_dir / f"selected_A_{a_mm:g}mm_curve.svg"
    write_svg_plot(
        curve_svg,
        a_mm=a_mm,
        curves=selected_curves,
        material_eps=material_eps,
        material_tol=material_tol,
        title_prefix="Selected Unit Cell: ",
        highlight_luneburg_band=True,
    )

    return {
        "lookup_txt": str(lookup_txt.resolve()),
        "curve_csv": str(curve_csv.resolve()),
        "curve_svg": str(curve_svg.resolve()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--material-eps", required=True, type=float)
    parser.add_argument("--material-tol", type=float, default=0.10)
    parser.add_argument("--monotonic-tol", type=float, default=0.005)
    parser.add_argument("--max-jump", type=float, default=0.12)
    parser.add_argument("--max-second-diff", type=float, default=0.04)
    parser.add_argument("--min-band-pass", type=float, default=0.80)
    parser.add_argument("--center-frequency", type=float)
    parser.add_argument("--continuity-eps-min", type=float)
    parser.add_argument("--continuity-eps-max", type=float)
    parser.add_argument(
        "--layer-count",
        type=int,
        help="Lens layer count N; enforces hard gate N <= available b variations.",
    )
    parser.add_argument(
        "--jump-ref-mode",
        choices=("relative", "absolute"),
        default="relative",
        help="Normalize jumps by A/30 ('relative', default) or fixed 0.1 mm ('absolute').",
    )
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--svg-dir", type=Path)
    parser.add_argument(
        "--selected-dir",
        type=Path,
        help="Directory for selected-A permittivity curve TXT/CSV/SVG (defaults to json-out parent).",
    )
    args = parser.parse_args()

    groups = load_rows(args.input)
    frequencies = sorted({f_ghz for _, f_ghz in groups})
    center_frequency = (
        args.center_frequency
        if args.center_frequency is not None
        else (min(frequencies) + max(frequencies)) / 2.0
    )

    metrics_by_group: dict[tuple[float, float], dict[str, object]] = {}
    for (a_mm, f_ghz), points in groups.items():
        metrics_by_group[(a_mm, f_ghz)] = calculate_metrics(
            a_mm=a_mm,
            points=points,
            material_eps=args.material_eps,
            material_tol=args.material_tol,
            monotonic_tol=args.monotonic_tol,
            max_jump=args.max_jump,
            max_second_diff=args.max_second_diff,
            continuity_eps_min=args.continuity_eps_min,
            continuity_eps_max=args.continuity_eps_max,
            jump_ref_mode=args.jump_ref_mode,
            layer_count=args.layer_count,
        )

    candidates, selected = aggregate_candidates(
        groups,
        metrics_by_group,
        center_frequency=center_frequency,
        min_band_pass=args.min_band_pass,
    )

    json_out = args.json_out or args.input.with_name(
        args.input.stem + "_evaluation.json"
    )
    json_out.parent.mkdir(parents=True, exist_ok=True)

    svg_dir = args.svg_dir or args.input.with_name(
        args.input.stem + "_curves"
    )
    svg_dir.mkdir(parents=True, exist_ok=True)
    for a_mm in sorted({a for a, _ in groups}):
        curves = [
            (f_ghz, deduplicate_points(groups[(a_mm, f_ghz)]))
            for f_ghz in sorted(f for group_a, f in groups if group_a == a_mm)
        ]
        write_svg_plot(
            svg_dir / f"curve_A_{a_mm:g}mm.svg",
            a_mm=a_mm,
            curves=curves,
            material_eps=args.material_eps,
            material_tol=args.material_tol,
            highlight_luneburg_band=True,
        )

    selected_curve_files: dict[str, str] | None = None
    if selected is not None:
        selected_dir = args.selected_dir or json_out.parent
        selected_curve_files = write_selected_curve_deliverables(
            selected_dir=selected_dir,
            selected=selected,
            groups=groups,
            material_eps=args.material_eps,
            material_tol=args.material_tol,
        )

    report = {
        "input": str(args.input.resolve()),
        "material_epsilon_r": args.material_eps,
        "thresholds": {
            "material_tolerance_fraction": args.material_tol,
            "monotonic_tolerance": args.monotonic_tol,
            "max_adjacent_jump": args.max_jump,
            "max_second_difference": args.max_second_diff,
            "minimum_band_pass_fraction": args.min_band_pass,
            "center_frequency_GHz": center_frequency,
            "continuity_eps_min": args.continuity_eps_min,
            "continuity_eps_max": args.continuity_eps_max,
            "jump_ref_mode": args.jump_ref_mode,
            "layer_count_constraint": args.layer_count,
        },
        "selected": selected,
        "selected_curve_files": selected_curve_files,
        "candidates": sorted(candidates, key=lambda item: item["A_mm"]),
    }
    json_out.write_text(
        json.dumps(report, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )

    print(f"Evaluation JSON: {json_out}")
    print(f"Curve directory: {svg_dir}")
    if selected is None:
        print("No candidate could be selected.")
        return 2
    if selected_curve_files:
        print(f"Selected curve TXT: {selected_curve_files['lookup_txt']}")
        print(f"Selected curve CSV: {selected_curve_files['curve_csv']}")
        print(f"Selected curve SVG: {selected_curve_files['curve_svg']}")
    print(
        "Selected A: "
        f"{selected['A_mm']:.6g} mm "
        f"({selected['selection_status']}, "
        f"band pass={selected['band_pass_fraction']:.1%})"
    )
    return 0 if selected["selection_status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
