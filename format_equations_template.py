"""
format_equations_template.py

Rewrites the 'Allometric equation formula-only' column in the fixed
result sheet and the 'equation' column in final_results_table.csv to
the template format used by '_Equation Matching.xlsx - Template.csv':

    =EXP(b0 + b1*LN(diameter_cm))

The equation is computed from the row's matched taxon, not copied from
the existing column (most cells previously held '#NAME?' from a broken
Excel formula). Files are overwritten in place.
"""

from __future__ import annotations

import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RESULT_SHEET = ROOT / "_Equation Matching.xlsx - Result sheet (fixed).csv"
FINAL_TABLE  = ROOT / "final_results_table.csv"

# Coefficients from Chojnacky/Heath/Jenkins 2014 Table 5 (matches the
# 'Template.csv' rows). All equations are dbh-based; the template uses
# the placeholder name 'diameter_cm'.
TAXON_TO_COEFFS: dict[str, tuple[float, float]] = {
    "Abies < 0.35 spg":           (-2.3123, 2.3482),
    "Abies >= 0.35 spg":          (-3.1774, 2.6426),
    "Cupressaceae < 0.30 spg":    (-1.9615, 2.1063),
    "Cupressaceae 0.30-0.39 spg": (-2.7765, 2.4195),
    "Cupressaceae >= 0.40 spg":   (-2.6327, 2.4757),
    "Larix":                      (-2.3012, 2.3853),
    "Picea < 0.35 spg":           (-3.0300, 2.5567),
    "Picea >= 0.35 spg":          (-2.1364, 2.3233),
    "Pinus < 0.45 spg":           (-2.6177, 2.4638),
    "Pinus >= 0.45 spg":          (-3.0506, 2.6465),
    "Pseudotsuga":                (-2.4623, 2.4852),
    "Tsuga < 0.40 spg":           (-2.3480, 2.3876),
    "Tsuga >= 0.40 spg":          (-2.9208, 2.5697),
    "Aceraceae < 0.50 spg":       (-2.0470, 2.3852),
    "Aceraceae >= 0.50 spg":      (-1.8011, 2.3852),
    "Betulaceae < 0.40 spg":      (-2.5932, 2.5349),
    "Betulaceae 0.40-0.49 spg":   (-2.2271, 2.4513),
    "Betulaceae 0.50-0.59 spg":   (-1.8096, 2.3480),
    "Betulaceae >= 0.60 spg":     (-2.2652, 2.5349),
    "Cornaceae/Ericaceae/Lauraceae/Platanaceae/Rosaceae/Ulmaceae":
                                   (-2.2118, 2.4133),
    "Fabaceae/Juglandaceae, Carya": (-2.5095, 2.6175),
    "Fabaceae/Juglandaceae, other": (-2.5095, 2.5437),
    "Fagaceae, deciduous":        (-2.0705, 2.4410),
    "Fagaceae, evergreen":        (-2.2198, 2.4410),
    "Hamamelidaceae":             (-2.6390, 2.5466),
    "Hippocastanaceae/Tiliaceae": (-2.4108, 2.4177),
    "Magnoliaceae":               (-2.5497, 2.5011),
    "Oleaceae < 0.55 spg":        (-2.0314, 2.3524),
    "Oleaceae >= 0.55 spg":       (-1.8384, 2.3524),
    "Salicaceae < 0.35 spg":      (-2.6863, 2.4561),
    "Salicaceae >= 0.35 spg":     (-2.4441, 2.4561),
}


def template_equation(taxon: str) -> str:
    coeffs = TAXON_TO_COEFFS.get((taxon or "").strip())
    if not coeffs:
        return ""
    b0, b1 = coeffs
    return f"=EXP({b0:.4f} + {b1:.4f}*LN(diameter_cm))"


def rewrite(path: Path, taxon_col: str, equation_col: str) -> None:
    rows = list(csv.DictReader(open(path, newline="", encoding="utf-8")))
    fields = rows[0].keys() if rows else []
    if taxon_col not in fields or equation_col not in fields:
        print(f"  skipped (missing columns): {path.name}")
        return
    changed = unmatched = 0
    for r in rows:
        eq = template_equation(r[taxon_col])
        if eq:
            if r[equation_col] != eq:
                r[equation_col] = eq
                changed += 1
        else:
            unmatched += 1
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(fields))
        w.writeheader()
        w.writerows(rows)
    print(f"  {path.name}: {changed:,} rows updated, {unmatched} taxon-not-found")


def main() -> None:
    print("Rewriting equation columns to template format:")
    rewrite(RESULT_SHEET, "Matched allometric taxon", "Allometric equation formula-only")
    rewrite(FINAL_TABLE,  "matched_allometric_taxon", "equation")


if __name__ == "__main__":
    main()
