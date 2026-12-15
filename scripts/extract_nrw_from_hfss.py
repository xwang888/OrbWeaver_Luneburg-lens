#!/usr/bin/env python3
"""Extract complex effective material parameters from HFSS S-parameter CSVs."""

from __future__ import annotations

import argparse
import cmath
import csv
import math
import re
from pathlib import Path


C_MM_PER_S = 299792458000.0
B_PATTERN = re.compile(r"\b[bBdD]='([0-9.]+)mm'")


def read_hfss_csv(path: Path) -> tuple[list[float], list[list[float]], list[float]]:
    """Read HFSS S-parameter CSV in either wide format (Freq + b='...' cols)
    or long/tidy format (b [mm], Freq [GHz], value)."""
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    if not rows:
        raise ValueError(f"Empty CSV: {path}")
    header = [cell.strip() for cell in rows[0]]

    # Case 1: Long/tidy format exported for single-point or multi-sweep reports
    # e.g. ["b [mm]", "Freq [GHz]", "re(S(...)) []"]
    b_col_idx = next(
        (i for i, h in enumerate(header) if re.match(r"^[bBdD]\s*\[", h)),
        None,
    )
    f_col_idx = next(
        (i for i, h in enumerate(header) if re.match(r"^Freq\s*\[", h, re.IGNORECASE)),
        None,
    )
    if b_col_idx is not None and f_col_idx is not None:
        val_col_idx = next(
            (i for i in range(len(header)) if i not in (b_col_idx, f_col_idx)),
            None,
        )
        if val_col_idx is None:
            raise ValueError(f"No S-parameter value column in {path}")
        table: dict[tuple[float, float], float] = {}
        freq_set: set[float] = set()
        b_set: set[float] = set()
        for row in rows[1:]:
            if len(row) <= max(b_col_idx, f_col_idx, val_col_idx):
                continue
            try:
                b_val = round(float(row[b_col_idx]), 9)
                f_val = round(float(row[f_col_idx]), 9)
                s_val = float(row[val_col_idx])
            except ValueError:
                continue
            table[(f_val, b_val)] = s_val
            freq_set.add(f_val)
            b_set.add(b_val)
        if not table:
            raise ValueError(f"No numeric data in {path}")
        frequencies = sorted(freq_set)
        b_values = sorted(b_set)
        data = [[table[(f_val, b_val)] for b_val in b_values] for f_val in frequencies]
        return frequencies, data, b_values

    # Case 2: Wide format (Freq [GHz], trace[b='1.5mm'], trace[b='2.0mm'], ...)
    b_values = []
    for column in header[1:]:
        match = B_PATTERN.search(column)
        if not match:
            raise ValueError(f"Cannot parse b from header: {column}")
        b_values.append(float(match.group(1)))

    frequencies = []
    data = []
    for row in rows[1:]:
        if len(row) != len(header):
            continue
        try:
            values = [float(value) for value in row]
        except ValueError:
            continue
        frequencies.append(values[0])
        data.append(values[1:])
    if not data:
        raise ValueError(f"No numeric data in {path}")
    return frequencies, data, b_values


def closest_index(values: list[float], target: float) -> int:
    return min(range(len(values)), key=lambda index: abs(values[index] - target))


def choose_n_branch(
    raw_n: complex,
    z: complex,
    thickness_mm: float,
    frequency_ghz: float,
) -> complex:
    kd = (
        2.0
        * math.pi
        * frequency_ghz
        * 1e9
        * thickness_mm
        / C_MM_PER_S
    )
    candidates = [raw_n + m * 2.0 * math.pi / kd for m in range(-4, 5)]
    best = candidates[0]
    best_penalty = float("inf")
    for candidate in candidates:
        eps = candidate / z
        mu = candidate * z
        penalty = (
            10.0 * max(0.0, -candidate.real)
            + 8.0 * max(0.0, -eps.real)
            + 4.0 * abs(mu.real - 1.0)
            + 2.0 * abs(mu.imag)
            + abs(candidate.real)
        )
        if candidate.imag < 0:
            penalty += 5.0 * abs(candidate.imag)
        if penalty < best_penalty:
            best = candidate
            best_penalty = penalty
    if best.imag < 0:
        best = best.conjugate()
    return best


def extract(
    s_dir: Path,
    a_mm: float,
    frequencies_ghz: list[float],
    thickness_mm: float,
) -> list[dict[str, float]]:
    files = {
        "re_s11": s_dir / "S Parameter Plot reS11.csv",
        "im_s11": s_dir / "S Parameter Plot imS11.csv",
        "re_s21": s_dir / "S Parameter Plot reS21.csv",
        "im_s21": s_dir / "S Parameter Plot imS21.csv",
    }
    parsed: dict[str, tuple[list[float], list[list[float]], list[float]]] = {}
    for key, path in files.items():
        if not path.exists():
            raise FileNotFoundError(path)
        parsed[key] = read_hfss_csv(path)

    reference_frequencies, _, b_values = parsed["re_s11"]
    for key, (frequencies, _, cols_b) in parsed.items():
        if len(frequencies) != len(reference_frequencies):
            raise ValueError(f"Frequency row mismatch in {key}")
        if any(
            abs(left - right) > 1e-9
            for left, right in zip(reference_frequencies, frequencies)
        ):
            raise ValueError(f"Frequency values mismatch in {key}")
        if len(cols_b) != len(b_values):
            raise ValueError(f"b-column count mismatch in {key}")

    results: list[dict[str, float]] = []
    seen_rows: set[int] = set()
    for target_freq in frequencies_ghz:
        row_index = closest_index(reference_frequencies, target_freq)
        if row_index in seen_rows:
            continue
        seen_rows.add(row_index)
        actual_frequency = reference_frequencies[row_index]
        kd = (
            2.0
            * math.pi
            * actual_frequency
            * 1e9
            * thickness_mm
            / C_MM_PER_S
        )
        for column, b_mm in enumerate(b_values):
            s11 = complex(
                parsed["re_s11"][1][row_index][column],
                parsed["im_s11"][1][row_index][column],
            )
            s21 = complex(
                parsed["re_s21"][1][row_index][column],
                parsed["im_s21"][1][row_index][column],
            )
            z_complex = cmath.sqrt(
                ((1.0 + s11) ** 2 - s21**2)
                / ((1.0 - s11) ** 2 - s21**2)
            )
            if z_complex.real < 0:
                z_complex = -z_complex
            argument = (1.0 - s11**2 + s21**2) / (2.0 * s21)
            raw_n = cmath.acos(argument) / kd
            n_complex = choose_n_branch(
                raw_n,
                z_complex,
                thickness_mm=thickness_mm,
                frequency_ghz=actual_frequency,
            )
            eps = n_complex / z_complex
            mu = n_complex * z_complex
            results.append(
                {
                    "A_mm": round(a_mm, 9),
                    "f_GHz": round(actual_frequency, 9),
                    "b_mm": round(b_mm, 9),
                    "eps_eff": eps.real,
                    "eps_real": eps.real,
                    "eps_imag": eps.imag,
                    "eps_mag": abs(eps),
                    "mu_real": mu.real,
                    "mu_imag": mu.imag,
                    "z_real": z_complex.real,
                    "z_imag": z_complex.imag,
                    "n_real": n_complex.real,
                    "n_imag": n_complex.imag,
                    "s11_real": s11.real,
                    "s11_imag": s11.imag,
                    "s21_real": s21.real,
                    "s21_imag": s21.imag,
                }
            )
    results.sort(key=lambda item: (item["f_GHz"], item["b_mm"]))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--s-dir", required=True, type=Path)
    parser.add_argument("--A-mm", required=True, type=float)
    parser.add_argument("--frequency-GHz", type=float, default=28.0)
    parser.add_argument(
        "--frequencies-GHz",
        type=str,
        help="Optional comma-separated frequencies in GHz (overrides --frequency-GHz).",
    )
    parser.add_argument("--thickness-mm", type=float)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    thickness_mm = (
        args.thickness_mm if args.thickness_mm is not None else args.A_mm
    )
    if args.frequencies_GHz:
        frequencies = [
            float(part.strip())
            for part in args.frequencies_GHz.split(",")
            if part.strip()
        ]
    else:
        frequencies = [args.frequency_GHz]

    rows = extract(
        s_dir=args.s_dir,
        a_mm=args.A_mm,
        frequencies_ghz=frequencies,
        thickness_mm=thickness_mm,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {len(rows)} NRW points to {args.output}")
    for row in rows:
        print(
            f"f={row['f_GHz']:.3f} GHz, b={row['b_mm']:.3f} mm, "
            f"eps={row['eps_real']:.6g}{row['eps_imag']:+.6g}j, "
            f"mu={row['mu_real']:.6g}{row['mu_imag']:+.6g}j"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
