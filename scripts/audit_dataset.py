"""Reproducible dataset report; never executes or reproduces embedded instructions."""
from pathlib import Path
import collections
import csv
import hashlib
import json

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/raw/twiggy_genie_v1"

def audit():
    r, d, i = [json.loads((DATA / filename).read_text(encoding="utf-8")) for filename in ("restaurants.json", "dishes.json", "intents.json")]
    def integrity(rows):
        return {
            "count": len(rows),
            "unique_ids": len({x["id"] for x in rows}),
            "null_fields": sum(v is None for x in rows for v in x.values())
        }
    ids = {x["id"] for x in r}
    report = {
        "archive_sha256": hashlib.sha256((DATA.parent/"twiggy_genie_v1.zip").read_bytes()).hexdigest(),
        "restaurants": integrity(r),
        "dishes": integrity(d),
        "intents": integrity(i),
        "city_counts": dict(collections.Counter(x["city"] for x in r)),
        "closed_restaurants": sum(not x["is_open"] for x in r),
        "diet_counts": dict(collections.Counter(x["veg_type"] for x in d)),
        "jain_friendly": sum(x["jain_friendly"] for x in d),
        "spice_levels": dict(collections.Counter(x["spice_level"] for x in d)),
        "allergen_tags": sorted({a for x in d for a in x["allergens"]}),
        "price_range": [min(x["price"] for x in d), max(x["price"] for x in d)],
        "orphan_dishes": sum(x["restaurant_id"] not in ids for x in d),
        "distinct_intent_texts": len({x["text"] for x in i}),
        "long_description_ids_manual_review": [x["id"] for x in r if len(x["description"]) > 85],
        "intent_6_named_restaurant_exists": any(x["name"] == "Spice House 7" for x in r),
        "csv_counts": {name: len(list(csv.DictReader((DATA / f"{name}.csv").open(encoding="utf-8")))) for name in ("restaurants", "dishes")}
    }
    return report

if __name__ == "__main__":
    report = audit()
    target = ROOT / "docs/DATASET_AUDIT.json"
    target.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
