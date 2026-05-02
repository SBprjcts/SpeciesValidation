"""
fix_hard_bugs.py

Rewrites the four 'hard bug' BOTDESC groups in
'_Equation Matching.xlsx - Result sheet.csv' to use the correct equation
for the species' actual family. The bugs are caused by rule-ordering
errors in the Matching script (broader substring rules firing before
more-specific ones).

Affected names and the corrected assignment:
  HORSE CHESTNUT, RUBY RED HORSECHESTNUT  -> Hippocastanaceae/Tiliaceae
  EUROPEAN BLUE BEECH, NATIVE BLUE BEECH  -> Betulaceae >= 0.60 spg
  OAKLEAF MOUNTAIN ASH                    -> mixed hardwood (Rosaceae)
  GINKGO, GINKGO BILBOA                   -> Pseudotsuga (gymnosperm fallback)

Reads:  '_Equation Matching.xlsx - Result sheet.csv'
Writes: '_Equation Matching.xlsx - Result sheet (fixed).csv'
"""

from __future__ import annotations

import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "_Equation Matching.xlsx - Result sheet.csv"
DST = ROOT / "_Equation Matching.xlsx - Result sheet (fixed).csv"

MIXED = "Cornaceae/Ericaceae/Lauraceae/Platanaceae/Rosaceae/Ulmaceae"

def eq(b0: float, b1: float) -> str:
    return f"=EXP({b0:.4f} + {b1:.4f}*LN(diameter_cm))"

# (taxon, equation, method) for each fix.
FIXES: dict[str, tuple[str, str, str]] = {
    # Aesculus (Hippocastanaceae) - was hitting OAK/BEECH/CHESTNUT rule.
    "HORSE CHESTNUT":          ("Hippocastanaceae/Tiliaceae",
                                eq(-2.4108, 2.4177), "Family fallback"),
    "RUBY RED HORSECHESTNUT":  ("Hippocastanaceae/Tiliaceae",
                                eq(-2.4108, 2.4177), "Family fallback"),
    # Carpinus caroliniana (Betulaceae) - was hitting OAK/BEECH/CHESTNUT rule.
    "EUROPEAN BLUE BEECH":     ("Betulaceae >= 0.60 spg",
                                eq(-2.2652, 2.5349), "Family fallback"),
    "NATIVE BLUE BEECH":       ("Betulaceae >= 0.60 spg",
                                eq(-2.2652, 2.5349), "Family fallback"),
    # Sorbus (Rosaceae) - was hitting OAK rule because 'OAKLEAF' contains 'OAK'.
    "OAKLEAF MOUNTAIN ASH":    (MIXED, eq(-2.2118, 2.4133), "Family fallback"),
    # Ginkgoaceae (gymnosperm) - was being routed to a hardwood equation.
    "GINKGO":                  ("Pseudotsuga",
                                eq(-2.4623, 2.4852), "Gymnosperm family fallback"),
    "GINKGO BILBOA":           ("Pseudotsuga",
                                eq(-2.4623, 2.4852), "Gymnosperm family fallback"),
}


def main() -> None:
    counts = {k: 0 for k in FIXES}
    total = 0
    with open(SRC, newline="", encoding="utf-8") as src, \
         open(DST, "w", newline="", encoding="utf-8") as dst:
        reader = csv.reader(src)
        writer = csv.writer(dst)
        header = next(reader)
        writer.writerow(header)
        col_taxon = header.index("Matched allometric taxon")
        col_eq    = header.index("Allometric equation formula-only")
        col_meth  = header.index("Match method")
        for row in reader:
            total += 1
            bot = row[0].strip()
            fix = FIXES.get(bot)
            if fix:
                taxon, equation, method = fix
                row[col_taxon] = taxon
                row[col_eq]    = equation
                row[col_meth]  = method
                counts[bot] += 1
            writer.writerow(row)

    changed = sum(counts.values())
    print(f"Total rows:    {total:,}")
    print(f"Rows patched:  {changed:,}  ({changed/total*100:.2f}%)")
    print()
    for k in sorted(counts):
        print(f"  {k:30s}  {counts[k]:>5,}")
    print()
    print(f"Wrote: {DST}")


if __name__ == "__main__":
    main()
