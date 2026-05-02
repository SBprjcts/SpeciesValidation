"""
validate_species_families.py

Validates that each BOTDESC in
"_Equation Matching.xlsx - Result sheet.csv" was tied to an allometric
equation whose botanical FAMILY matches the species' actual family.

How it works
------------
1. Read the result sheet, dedupe BOTDESC values (~245 unique).
2. For each unique name, look up the scientific name + family online:
   - iNaturalist first (best at common names, including cultivars).
   - GBIF as a fallback.
   - Modern (APG IV) families are translated back to the "old" families
     used by Chojnacky 2014 (e.g. Sapindaceae + Acer -> Aceraceae).
3. Compare the looked-up family/genus to the rule the equation requires
   (e.g. "Picea < 0.35 spg" requires genus Picea in family Pinaceae).
4. Write validation_report.csv with one row per unique BOTDESC.

Note: this checks FAMILY alignment only, not the wood-density (sg) bin
within a family. That is by design (per request).

Outputs
-------
  species_lookup_cache.json   incremental cache; safe to delete to redo
  validation_report.csv       one row per unique BOTDESC
"""

from __future__ import annotations

import csv
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RESULT_CSV = ROOT / "_Equation Matching.xlsx - Result sheet.csv"
CACHE_FILE = ROOT / "species_lookup_cache.json"
REPORT_CSV = ROOT / "validation_report.csv"

USER_AGENT = "SpeciesValidation/1.0 (saif.buheis@gmail.com)"
HTTP_TIMEOUT = 25
INAT_DELAY = 1.0   # iNat asks for <=60 req/min; 1s/call is safe
GBIF_DELAY = 0.2

# ----- Chojnacky 2014 Table 5 rules ------------------------------------------
# Each taxon string maps to what the resolved species must be:
#   genus            : exact genus required (Pinaceae genera, Carya)
#   family           : exact family required
#   family_set       : any of these families is OK (multi-family groups)
#   also_accept_families : paper-specified fallbacks (e.g. Taxaceae -> Pseudotsuga)
TAXON_RULES = {
    "Abies < 0.35 spg":         {"genus": "Abies",       "family": "Pinaceae"},
    "Abies >= 0.35 spg":        {"genus": "Abies",       "family": "Pinaceae"},
    "Cupressaceae < 0.30 spg":  {"family": "Cupressaceae"},
    "Cupressaceae 0.30-0.39 spg": {"family": "Cupressaceae"},
    "Cupressaceae >= 0.40 spg": {"family": "Cupressaceae"},
    "Larix":                    {"genus": "Larix",       "family": "Pinaceae"},
    "Picea < 0.35 spg":         {"genus": "Picea",       "family": "Pinaceae"},
    "Picea >= 0.35 spg":        {"genus": "Picea",       "family": "Pinaceae"},
    "Pinus < 0.45 spg":         {"genus": "Pinus",       "family": "Pinaceae"},
    "Pinus >= 0.45 spg":        {"genus": "Pinus",       "family": "Pinaceae"},
    "Pseudotsuga": {
        "genus": "Pseudotsuga", "family": "Pinaceae",
        # Paper specifies Pseudotsuga as the fallback for Taxaceae (yews).
        # We extend the same gymnosperm-fallback pattern to Ginkgoaceae,
        # which is also unrepresented in Table 5.
        "also_accept_families": {"Taxaceae", "Ginkgoaceae"},
    },
    "Tsuga < 0.40 spg":         {"genus": "Tsuga",       "family": "Pinaceae"},
    "Tsuga >= 0.40 spg":        {"genus": "Tsuga",       "family": "Pinaceae"},
    "Aceraceae < 0.50 spg":     {"family": "Aceraceae"},
    "Aceraceae >= 0.50 spg":    {"family": "Aceraceae"},
    "Betulaceae < 0.40 spg":    {"family": "Betulaceae"},
    "Betulaceae 0.40-0.49 spg": {"family": "Betulaceae"},
    "Betulaceae 0.50-0.59 spg": {"family": "Betulaceae"},
    "Betulaceae >= 0.60 spg":   {"family": "Betulaceae"},
    "Cornaceae/Ericaceae/Lauraceae/Platanaceae/Rosaceae/Ulmaceae": {
        "family_set": {"Cornaceae", "Ericaceae", "Lauraceae",
                       "Platanaceae", "Rosaceae", "Ulmaceae"}
    },
    "Fabaceae/Juglandaceae, Carya":  {"genus": "Carya", "family": "Juglandaceae"},
    "Fabaceae/Juglandaceae, other":  {"family_set": {"Fabaceae", "Juglandaceae"}},
    "Fagaceae, deciduous":           {"family": "Fagaceae"},
    "Fagaceae, evergreen":           {"family": "Fagaceae"},
    "Hamamelidaceae":                {"family": "Hamamelidaceae"},
    "Hippocastanaceae/Tiliaceae":    {"family_set": {"Hippocastanaceae", "Tiliaceae"}},
    "Magnoliaceae":                  {"family": "Magnoliaceae"},
    "Oleaceae < 0.55 spg":           {"family": "Oleaceae"},
    "Oleaceae >= 0.55 spg":          {"family": "Oleaceae"},
    "Salicaceae < 0.35 spg":         {"family": "Salicaceae"},
    "Salicaceae >= 0.35 spg":        {"family": "Salicaceae"},
}


def normalise_family(genus: str, family: str) -> str:
    """Translate APG IV families back to the older names used in Chojnacky 2014.

    Modern taxonomy lumps several families that the paper kept separate; this
    decision depends on the genus. Without this step, e.g. NORWAY MAPLE
    (Sapindaceae in GBIF) would look like a mismatch against 'Aceraceae'.
    """
    if not family:
        return ""
    if family == "Sapindaceae":
        if genus == "Acer":
            return "Aceraceae"
        if genus == "Aesculus":
            return "Hippocastanaceae"
        return family
    if family == "Malvaceae" and genus == "Tilia":
        return "Tiliaceae"
    if family == "Cannabaceae" and genus == "Celtis":
        return "Ulmaceae"  # Celtis was Ulmaceae in older treatments
    return family


# ----- HTTP helpers ----------------------------------------------------------

def http_get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


# Common tree-name words that anchor a BOTDESC string. We never truncate
# below the leftmost anchor (so 'ENGLISH OAK COLUMNAR' won't be reduced to
# 'COLUMNAR' and matched against a dandelion). Each maps to the families
# we'd accept as the species' real family — used to reject obviously wrong
# fuzzy matches (e.g. an aphid for 'GREEN SPRUCE').
TREE_ANCHORS: dict[str, set[str]] = {
    "MAPLE":      {"Aceraceae", "Sapindaceae"},
    "OAK":        {"Fagaceae"},
    "ASH":        {"Oleaceae", "Sapindaceae", "Rosaceae"},
    "PINE":       {"Pinaceae"},
    "FIR":        {"Pinaceae"},
    "SPRUCE":     {"Pinaceae"},
    "ELM":        {"Ulmaceae"},
    "BIRCH":      {"Betulaceae"},
    "BEECH":      {"Fagaceae", "Betulaceae"},
    "CHESTNUT":   {"Fagaceae", "Hippocastanaceae", "Sapindaceae", "Juglandaceae"},
    "WALNUT":     {"Juglandaceae"},
    "LOCUST":     {"Fabaceae"},
    "LINDEN":     {"Tiliaceae", "Malvaceae"},
    "BASSWOOD":   {"Tiliaceae", "Malvaceae"},
    "MAGNOLIA":   {"Magnoliaceae"},
    "MULBERRY":   {"Moraceae"},
    "PLANE":      {"Platanaceae"},
    "SYCAMORE":   {"Platanaceae", "Aceraceae", "Sapindaceae"},
    "WILLOW":     {"Salicaceae"},
    "POPLAR":     {"Salicaceae"},
    "ASPEN":      {"Salicaceae"},
    "COTTONWOOD": {"Salicaceae"},
    "CEDAR":      {"Cupressaceae", "Pinaceae"},
    "JUNIPER":    {"Cupressaceae"},
    "CYPRESS":    {"Cupressaceae"},
    "REDWOOD":    {"Cupressaceae"},
    "HEMLOCK":    {"Pinaceae"},
    "LARCH":      {"Pinaceae"},
    "TAMARACK":   {"Pinaceae"},
    "YEW":        {"Taxaceae"},
    "GINKGO":     {"Ginkgoaceae"},
    "HAWTHORN":   {"Rosaceae"},
    "CHERRY":     {"Rosaceae"},
    "PLUM":       {"Rosaceae"},
    "PEAR":       {"Rosaceae"},
    "APPLE":      {"Rosaceae"},
    "ALMOND":     {"Rosaceae"},
    "DOGWOOD":    {"Cornaceae"},
    "HAZEL":      {"Betulaceae", "Hamamelidaceae"},
    "HORNBEAM":   {"Betulaceae"},
    "IRONWOOD":   {"Betulaceae"},
    "ALDER":      {"Betulaceae"},
    "HACKBERRY":  {"Cannabaceae", "Ulmaceae"},
    "ZELKOVA":    {"Ulmaceae"},
    "CATALPA":    {"Bignoniaceae"},
    "BUCKEYE":    {"Hippocastanaceae", "Sapindaceae"},
    "TULIP":      {"Magnoliaceae"},
    "SUMAC":      {"Anacardiaceae"},
    "LILAC":      {"Oleaceae"},
    "REDBUD":     {"Fabaceae"},
    "SERVICEBERRY": {"Rosaceae"},
    "LABURNUM":   {"Fabaceae"},
    "OLIVE":      {"Oleaceae", "Elaeagnaceae"},
    "GUM":        {"Hamamelidaceae", "Myrtaceae"},
    "SASSAFRAS":  {"Lauraceae"},
    "KATSURA":    {"Cercidiphyllaceae"},
    "PAGODA":     {"Fabaceae"},
    "BUCKTHORN":  {"Rhamnaceae"},
    "BUCKHORN":   {"Rhamnaceae"},
}


def is_real_match(info: dict | None) -> bool:
    """Reject lookups that resolved only to a high taxonomic rank."""
    if not info:
        return False
    if not info.get("family"):
        return False
    rank = (info.get("rank") or "").lower()
    if rank in ("kingdom", "phylum", "class", "order"):
        return False
    return True


def is_compatible_with_anchors(info: dict, anchors_in_name: set[str]) -> bool:
    """If the input contains tree-anchor words, require the resolved family to
    be in at least one anchor's plausible-family set. This blocks fuzzy fallout
    like 'GREEN SPRUCE' -> Adelgidae (an aphid family) or 'MARMO' -> Pentatomidae.
    """
    if not anchors_in_name:
        return True
    fam = info.get("family")
    if not fam:
        return False
    plausible = set()
    for a in anchors_in_name:
        plausible |= TREE_ANCHORS.get(a, set())
    if not plausible:
        return True
    return fam in plausible


def normalise_botdesc(raw: str) -> str:
    s = (raw or "").strip().upper()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"\bSPP?\.?\b", " ", s)
    s = re.sub(r"^MISC\s+", " ", s)
    s = re.sub(r"^NATIVE\s+", " ", s)
    s = s.replace("CYPRUS", "CYPRESS")
    s = s.replace("ZERKOVA", "ZELKOVA")
    s = s.replace("BILBOA", "BILOBA")
    s = s.replace("METASEGOIO", "METASEQUOIA")
    s = s.replace("SPRIREA", "SPIRAEA")
    s = s.replace("SPIRIREA", "SPIRAEA")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def common_name_variants(raw: str):
    """Yield progressively simpler variants of a tree's common name.

    Variants are progressively shorter trailing suffixes, but we never
    truncate past the leftmost tree-anchor word — so 'ENGLISH OAK COLUMNAR'
    yields 'ENGLISH OAK COLUMNAR', 'OAK COLUMNAR', 'OAK', but never
    'COLUMNAR' alone. If the name has no anchor, only the full string is
    tried.
    """
    s = normalise_botdesc(raw)
    if not s:
        return
    parts = s.split()
    anchors_at = [i for i, p in enumerate(parts) if p in TREE_ANCHORS]
    seen: set[str] = set()
    for i in range(len(parts)):
        suffix = parts[i:]
        has_anchor_in_suffix = any(p in TREE_ANCHORS for p in suffix)
        if anchors_at and not has_anchor_in_suffix:
            continue
        v = " ".join(suffix)
        if v and v not in seen:
            seen.add(v)
            yield v
    # Fall back to each anchor word in isolation (e.g. 'ELM' for 'ELM COMMENDATION').
    for ai in anchors_at:
        v = parts[ai]
        if v not in seen:
            seen.add(v)
            yield v


def anchors_in(raw: str) -> set[str]:
    s = normalise_botdesc(raw)
    return {p for p in s.split() if p in TREE_ANCHORS}


def lookup_inat(name: str) -> dict | None:
    """Common name -> dict(sci_name, genus, family) via iNaturalist.

    Only Plantae results are considered. Animal/fungal hits (e.g. an aphid
    matching 'GREEN SPRUCE') are dropped so we never mis-identify a tree
    as something biologically unrelated.
    """
    q = urllib.parse.quote_plus(name)
    url = (f"https://api.inaturalist.org/v1/taxa"
           f"?q={q}&rank=species,genus,subspecies&locale=en"
           f"&per_page=5&is_active=true")
    try:
        data = http_get_json(url)
    except Exception as e:
        return {"error": f"iNat HTTP error: {e}"}
    results = data.get("results") or []
    plant_results = [r for r in results if r.get("iconic_taxon_name") == "Plantae"]
    if not plant_results:
        return None
    pick = plant_results[0]
    sci_name = pick.get("name") or ""
    rank = pick.get("rank")
    family = None
    genus = None
    tid = pick.get("id")
    try:
        full = http_get_json(f"https://api.inaturalist.org/v1/taxa/{tid}")
        results2 = full.get("results") or []
        if results2:
            for a in results2[0].get("ancestors") or []:
                ar = a.get("rank")
                if ar == "family":
                    family = a.get("name")
                elif ar == "genus":
                    genus = a.get("name")
    except Exception:
        pass
    # Genus fallback: first token of the scientific name (handles genus-rank
    # taxa whose ancestor list has no genus, and 'Ginkgo L.' author suffixes).
    if not genus and sci_name:
        first = sci_name.split()[0]
        if first and first[:1].isupper():
            genus = first
    return {
        "source": "inat",
        "sci_name": sci_name,
        "genus": genus,
        "family": family,
        "rank": rank,
        "preferred_common_name": pick.get("preferred_common_name"),
    }


def lookup_gbif(name: str) -> dict | None:
    """GBIF species match. Tolerant of fuzzy/scientific input."""
    q = urllib.parse.quote_plus(name)
    url = f"https://api.gbif.org/v1/species/match?name={q}&verbose=true&kingdom=Plantae"
    try:
        data = http_get_json(url)
    except Exception as e:
        return {"error": f"GBIF HTTP error: {e}"}
    if not data:
        return None
    match_type = (data.get("matchType") or "NONE").upper()
    if match_type in ("NONE", "HIGHERRANK"):
        return None
    if not data.get("family"):
        return None
    return {
        "source": "gbif",
        "sci_name": (data.get("species") or data.get("canonicalName")
                     or data.get("scientificName")),
        "genus": data.get("genus"),
        "family": data.get("family"),
        "rank": (data.get("rank") or "").lower(),
    }


def lookup_gbif_search(name: str) -> dict | None:
    """GBIF /species/search — searches both scientific names and vernaculars."""
    q = urllib.parse.quote_plus(name)
    url = (f"https://api.gbif.org/v1/species/search?q={q}"
           f"&rank=SPECIES&rank=GENUS&kingdom=Plantae&limit=5&status=ACCEPTED")
    try:
        data = http_get_json(url)
    except Exception as e:
        return {"error": f"GBIF search HTTP error: {e}"}
    for hit in data.get("results") or []:
        if hit.get("family"):
            return {
                "source": "gbif_search",
                "sci_name": hit.get("species") or hit.get("canonicalName"),
                "genus": hit.get("genus"),
                "family": hit.get("family"),
                "rank": (hit.get("rank") or "").lower(),
            }
    return None


# Manual overrides for common names where online lookups reliably return the
# wrong species due to vernacular ambiguity, or where the name is too generic
# for iNat to disambiguate (e.g. 'APPLE'). Add to this map as needed.
COMMON_NAME_OVERRIDES: dict[str, dict] = {
    "EUROPEAN ASH":   {"sci_name": "Fraxinus excelsior",     "genus": "Fraxinus",
                       "family": "Oleaceae",   "source": "manual"},
    "AMERICAN HAZEL": {"sci_name": "Corylus americana",      "genus": "Corylus",
                       "family": "Betulaceae", "source": "manual"},
    "BLUE ASH":       {"sci_name": "Fraxinus quadrangulata", "genus": "Fraxinus",
                       "family": "Oleaceae",   "source": "manual"},
    "BUCKHORN":       {"sci_name": "Rhamnus cathartica",     "genus": "Rhamnus",
                       "family": "Rhamnaceae", "source": "manual"},
    "APPLE":            {"sci_name": "Malus domestica",      "genus": "Malus",
                         "family": "Rosaceae", "source": "manual"},
    "COMMON APPLE":     {"sci_name": "Malus domestica",      "genus": "Malus",
                         "family": "Rosaceae", "source": "manual"},
    "PEAR":             {"sci_name": "Pyrus communis",       "genus": "Pyrus",
                         "family": "Rosaceae", "source": "manual"},
    "ORNAMENTAL PEAR":  {"sci_name": "Pyrus calleryana",     "genus": "Pyrus",
                         "family": "Rosaceae", "source": "manual"},
    "CHANTICLEER PEAR": {"sci_name": "Pyrus calleryana",     "genus": "Pyrus",
                         "family": "Rosaceae", "source": "manual"},
    "BRADFORD PEAR":    {"sci_name": "Pyrus calleryana",     "genus": "Pyrus",
                         "family": "Rosaceae", "source": "manual"},
    "RED BUD":          {"sci_name": "Cercis canadensis",    "genus": "Cercis",
                         "family": "Fabaceae", "source": "manual"},
    "PEA SHRUB":        {"sci_name": "Caragana arborescens", "genus": "Caragana",
                         "family": "Fabaceae", "source": "manual"},
    "HACKBERRY":        {"sci_name": "Celtis occidentalis",  "genus": "Celtis",
                         "family": "Cannabaceae", "source": "manual"},
    "TAMARACK":         {"sci_name": "Larix laricina",      "genus": "Larix",
                         "family": "Pinaceae",  "source": "manual"},
    "SWEET GUM":        {"sci_name": "Liquidambar styraciflua", "genus": "Liquidambar",
                         "family": "Hamamelidaceae", "source": "manual"},
    "PARK ROYAL":       {"sci_name": "Ulmus pumila 'Park Royal'", "genus": "Ulmus",
                         "family": "Ulmaceae",  "source": "manual"},
    "FREEMANII MARMO":  {"sci_name": "Acer x freemanii 'Marmo'",  "genus": "Acer",
                         "family": "Sapindaceae", "source": "manual"},
}


def lookup_one(raw_name: str) -> dict:
    """Try variants of the common name through iNat, then GBIF, then GBIF search.

    Results whose family is implausible for any anchor word in the input
    (e.g. an Adelgidae aphid match for 'GREEN SPRUCE') are rejected so that
    we move on to the next variant rather than reporting nonsense.
    """
    norm = normalise_botdesc(raw_name)
    if norm in COMMON_NAME_OVERRIDES:
        return {**COMMON_NAME_OVERRIDES[norm], "lookup_query": norm}
    anchors = anchors_in(raw_name)
    tried = []
    rejected = []  # results we saw but couldn't accept (kept as fallback diagnosis)
    for variant in common_name_variants(raw_name):
        tried.append(variant)
        for fn in (lookup_inat, lookup_gbif, lookup_gbif_search):
            info = fn(variant)
            time.sleep(INAT_DELAY if fn is lookup_inat else GBIF_DELAY)
            if not is_real_match(info):
                continue
            if not is_compatible_with_anchors(info, anchors):
                rejected.append({**info, "lookup_query": variant})
                continue
            info["lookup_query"] = variant
            return info
    out: dict = {"error": "no usable match", "tried": tried}
    if rejected:
        # Surface the best-effort guess so the user can see why we rejected it.
        out["rejected_candidates"] = rejected[:3]
    return out


# ----- Validation ------------------------------------------------------------

def validate_one(taxon: str, genus: str | None, family: str | None) -> tuple[str, str]:
    rule = TAXON_RULES.get(taxon)
    if rule is None:
        return "UNKNOWN_TAXON", f"Taxon '{taxon}' is not in the Chojnacky 2014 ruleset."
    if not family:
        return "LOOKUP_FAILED", "No family resolved from the database."
    norm_family = normalise_family(genus or "", family)
    expected_genus = rule.get("genus")
    expected_family = rule.get("family")
    family_set = rule.get("family_set")
    also_accept = rule.get("also_accept_families", set())

    if expected_genus:
        if genus == expected_genus:
            return "OK", ""
        if norm_family in also_accept:
            return "OK_PAPER_FALLBACK", (
                f"Family {norm_family} has no equation in the paper; the paper "
                f"specifies using {expected_genus} ({expected_family}) as fallback."
            )
        return "GENUS_MISMATCH", (
            f"Equation expects genus {expected_genus} ({expected_family}); "
            f"resolved as genus {genus} (family {norm_family})."
        )

    if expected_family:
        if norm_family == expected_family:
            return "OK", ""
        return "FAMILY_MISMATCH", (
            f"Equation expects family {expected_family}; resolved family is {norm_family}."
        )

    if family_set:
        if norm_family in family_set:
            return "OK", ""
        return "FAMILY_MISMATCH", (
            f"Equation expects family in {sorted(family_set)}; "
            f"resolved family is {norm_family}. (Likely used as a generic "
            f"hardwood fallback — verify manually.)"
        )

    return "UNKNOWN_RULE", "Internal: rule has no genus, family, or family_set."


# ----- Driver ----------------------------------------------------------------

def main() -> None:
    if not RESULT_CSV.exists():
        sys.exit(f"Result CSV not found: {RESULT_CSV}")

    cache: dict = {}
    if CACHE_FILE.exists():
        try:
            cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    # Drop cached entries that look bogus, so they get re-tried with the new logic.
    bogus_keys = []
    for k, v in cache.items():
        if not isinstance(v, dict):
            bogus_keys.append(k); continue
        sci = (v.get("sci_name") or "").strip()
        fam = v.get("family")
        if not fam or sci.lower() in ("plantae", "tracheophyta"):
            bogus_keys.append(k); continue
        if not is_compatible_with_anchors(v, anchors_in(k)):
            bogus_keys.append(k); continue
        # Re-lookup entries that came back without a genus (older code didn't
        # populate genus for genus-rank or single-word sci_name results).
        if sci and not v.get("genus"):
            bogus_keys.append(k); continue
        # Drop entries whose family isn't a plant family. Botanical convention
        # is the '-aceae' suffix; non-plant families (insects 'Pentatomidae',
        # rove beetles 'Staphylinidae', aphids 'Adelgidae') don't match.
        if fam and not fam.endswith("aceae"):
            bogus_keys.append(k); continue
        # Always honour manual overrides even if a stale cached entry exists.
        if normalise_botdesc(k) in COMMON_NAME_OVERRIDES:
            bogus_keys.append(k); continue
    for k in bogus_keys:
        cache.pop(k, None)
    if bogus_keys:
        print(f"Cleared {len(bogus_keys)} stale/incorrect cache entries to re-lookup.")

    # Aggregate the result sheet.
    agg: dict[str, dict] = defaultdict(
        lambda: {"count": 0, "taxa": Counter(), "methods": Counter()}
    )
    with open(RESULT_CSV, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            bot = (row.get("BOTDESC") or "").strip()
            if not bot:
                continue
            agg[bot]["count"] += 1
            agg[bot]["taxa"][(row.get("Matched allometric taxon") or "").strip()] += 1
            agg[bot]["methods"][(row.get("Match method") or "").strip()] += 1

    unique_names = sorted(agg.keys())
    total_rows = sum(d["count"] for d in agg.values())
    print(f"Loaded {total_rows:,} rows; {len(unique_names)} unique BOTDESC values.")

    # Resolve each unique name via online lookup (cached).
    for i, name in enumerate(unique_names, 1):
        cached = cache.get(name) or {}
        if cached.get("family"):
            continue
        print(f"  [{i}/{len(unique_names)}] looking up: {name}")
        try:
            cache[name] = lookup_one(name)
        except Exception as e:
            cache[name] = {"error": str(e)}
        if i % 10 == 0 or i == len(unique_names):
            CACHE_FILE.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    CACHE_FILE.write_text(json.dumps(cache, indent=2), encoding="utf-8")

    # Build the report.
    rows_out = []
    status_counter: Counter = Counter()
    for bot in unique_names:
        d = agg[bot]
        taxon, _ = d["taxa"].most_common(1)[0]
        method, _ = d["methods"].most_common(1)[0]
        info = cache.get(bot) or {}
        sci = info.get("sci_name")
        genus = info.get("genus")
        family = info.get("family")
        norm_family = normalise_family(genus or "", family or "")
        status, notes = validate_one(taxon, genus, family)
        status_counter[status] += 1
        rows_out.append({
            "BOTDESC": bot,
            "row_count": d["count"],
            "current_taxon": taxon,
            "current_match_method": method,
            "resolved_sci_name": sci or "",
            "resolved_genus": genus or "",
            "resolved_family": family or "",
            "resolved_family_chojnacky": norm_family or "",
            "lookup_source": info.get("source") or "",
            "lookup_query": info.get("lookup_query") or "",
            "status": status,
            "notes": notes or info.get("error") or "",
        })

    fieldnames = list(rows_out[0].keys())
    with open(REPORT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows_out)

    # Console summary.
    print()
    print("=== Validation summary (per unique BOTDESC) ===")
    for status, count in status_counter.most_common():
        print(f"  {status:22s} {count}")

    bad = {"FAMILY_MISMATCH", "GENUS_MISMATCH", "UNKNOWN_TAXON", "LOOKUP_FAILED"}
    bad_rows = [r for r in rows_out if r["status"] in bad]
    if bad_rows:
        affected_rows = sum(r["row_count"] for r in bad_rows)
        print()
        print(f"{len(bad_rows)} unique BOTDESC values look wrong, "
              f"affecting {affected_rows:,} rows in the result sheet:")
        for r in bad_rows[:25]:
            print(f"  - {r['BOTDESC'][:32]:32s} -> {r['current_taxon'][:30]:30s} "
                  f"[{r['status']}]")
        if len(bad_rows) > 25:
            print(f"  ... and {len(bad_rows) - 25} more (see {REPORT_CSV.name})")

    print()
    print(f"Wrote: {REPORT_CSV}")
    print(f"Cache: {CACHE_FILE}")


if __name__ == "__main__":
    main()
