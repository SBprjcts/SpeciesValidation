"""
build_final_table.py

Produces the final per-species results table from the corrected result
sheet plus the online-lookup cache. One row per unique BOTDESC, sorted
alphabetically. Shows what species name resolves to, the family, the
matched allometric taxon (post-fix), the equation, and the validation
status (OK / OK paper fallback / family-mismatch / lookup-failed).

Reads:
  '_Equation Matching.xlsx - Result sheet (fixed).csv'
  species_lookup_cache.json
Writes:
  final_results_table.csv
"""

from __future__ import annotations

import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from validate_species_families import (TAXON_RULES, normalise_family,
                                       validate_one)

SRC = ROOT / "_Equation Matching.xlsx - Result sheet (fixed).csv"
CACHE = ROOT / "species_lookup_cache.json"
OUT = ROOT / "final_results_table.csv"


def main() -> None:
    cache = json.loads(CACHE.read_text(encoding="utf-8"))
    agg: dict[str, dict] = defaultdict(
        lambda: {"count": 0, "taxa": Counter(), "equations": Counter(), "methods": Counter()}
    )
    with open(SRC, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            b = (row.get("BOTDESC") or "").strip()
            if not b:
                continue
            agg[b]["count"] += 1
            agg[b]["taxa"][(row.get("Matched allometric taxon") or "").strip()] += 1
            agg[b]["equations"][(row.get("Allometric equation formula-only") or "").strip()] += 1
            agg[b]["methods"][(row.get("Match method") or "").strip()] += 1

    rows_out = []
    status_count: Counter = Counter()
    total = 0
    correct = 0
    for bot in sorted(agg.keys()):
        d = agg[bot]
        n = d["count"]
        total += n
        taxon, _ = d["taxa"].most_common(1)[0]
        equation, _ = d["equations"].most_common(1)[0]
        method, _ = d["methods"].most_common(1)[0]
        info = cache.get(bot, {})
        sci = info.get("sci_name") or ""
        genus = info.get("genus") or ""
        family = info.get("family") or ""
        norm_family = normalise_family(genus, family) if family else ""
        status, notes = validate_one(taxon, genus, family)
        status_count[status] += 1
        if status in ("OK", "OK_PAPER_FALLBACK"):
            correct += n
        rows_out.append({
            "BOTDESC": bot,
            "row_count": n,
            "scientific_name": sci,
            "genus": genus,
            "family_resolved": family,
            "family_chojnacky": norm_family,
            "matched_allometric_taxon": taxon,
            "equation": equation,
            "match_method": method,
            "validation_status": status,
            "validation_notes": notes,
        })

    fieldnames = list(rows_out[0].keys())
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows_out)

    print(f"Wrote: {OUT}")
    print(f"Unique BOTDESC values: {len(rows_out)}")
    print(f"Total rows in dataset: {total:,}")
    print(f"Correctly aligned:     {correct:,}  ({correct/total*100:.3f}%)")
    print()
    print("Per-status counts (unique BOTDESC):")
    for s, c in status_count.most_common():
        print(f"  {s:22s} {c}")


if __name__ == "__main__":
    main()
