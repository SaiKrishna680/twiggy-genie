"""Paired planner ablation on 24 populated carts derived from the competition catalogue."""

import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import random
from statistics import median
from time import perf_counter

from backend.app.cart_repair import plan_repair
from backend.app.catalogue import DATA, ROOT, Profile, catalogue, eta_minutes
from backend.app.constraints import ConstraintLedger, Constraints, dish_violations, effective_profile
from backend.app.contracts import RepairRequest
from backend.app.errors import CommerceError


SEED = 20261221
REPEATS = 3
VARIANTS = ("repair", "rebuild")


@dataclass
class Case:
    city: str
    edit: str
    profile: Profile
    ledger: ConstraintLedger
    before: dict
    request: RepairRequest


def fixtures():
    rng = random.Random(SEED)
    restaurants, dishes = catalogue()
    profiles = [
        Profile(city="Bengaluru", diet="veg", allergens=["peanut"], budget=1000),
        Profile(city="Chennai", diet="nonveg", allergens=["egg"], budget=1000),
        Profile(city="Delhi", diet="jain", allergens=["gluten"], budget=1000),
        Profile(city="Hyderabad", diet="veg", allergens=["soy"], budget=1000),
        Profile(city="Mumbai", diet="eggetarian", allergens=["dairy"], budget=1000),
        Profile(city="Pune", diet="veg", allergens=["tree_nut"], budget=1000),
    ]
    initial = Constraints(max_total_price=900, max_eta_minutes=55, total_quantity=2, preferred_spice_level=3)
    ledger = ConstraintLedger(version=1, requested=initial, source_turn="fixture-initial")
    for profile in profiles:
        effective = effective_profile(profile, initial)
        eligible = [
            dish for dish in sorted(dishes.values(), key=lambda item: item["id"])
            if dish["price"] <= 450
            and not dish_violations(effective, initial, dish, restaurants[dish["restaurant_id"]])
        ]
        for scenario in ("double_quantity", "less_spicy", "cheaper", "tighten_eta"):
            dish, companion = rng.sample(eligible, 2)
            before = {dish["id"]: 1, companion["id"]: 1}
            update = {}
            if scenario == "double_quantity":
                edit = {"action": "set_quantity", "dish_id": dish["id"], "quantity": 2}
            elif scenario in {"less_spicy", "cheaper"}:
                edit = {"action": "replace", "dish_id": dish["id"], scenario: True}
            else:
                edit = {"action": "replan"}
                before_eta = max(eta_minutes(effective, item, restaurants[item["restaurant_id"]]) for item in (dish, companion))
                update["max_eta_minutes"] = before_eta - 5
            yield Case(
                profile.city, scenario, profile, ledger, before,
                RepairRequest(
                    source_turn=scenario, expected_cart_version=1, expected_ledger_version=1,
                    patch=update, edit=edit,
                ),
            )


def validate_and_measure(case, ledger, basket, milliseconds):
    restaurants, dishes = catalogue()
    current = ledger.requested
    effective = effective_profile(case.profile, current)
    violations = set()
    price = 0
    preference_penalty = 0
    for dish_id, units in basket.items():
        dish = dishes[dish_id]
        violations.update(dish_violations(effective, current, dish, restaurants[dish["restaurant_id"]]))
        if not 1 <= units <= 100:
            violations.add("ITEM_QUANTITY")
        price += units * dish["price"]
        preference_penalty += units * abs(dish["spice_level"] - current.preferred_spice_level)
    if price > effective.budget:
        violations.add("BUDGET")
    if sum(basket.values()) != current.total_quantity:
        violations.add("TOTAL_QUANTITY")
    if any(basket.get(item) != quantity for item, quantity in current.item_quantities.items()):
        violations.add("FIXED_QUANTITY")
    edit = case.request.edit
    if edit.action == "set_quantity" and basket.get(edit.dish_id, 0) != edit.quantity:
        violations.add("QUANTITY_EDIT")
    if edit.action == "replace":
        original = dishes[edit.dish_id]
        viable_replacements = [
            dish_id for dish_id, units in basket.items()
            if dish_id != edit.dish_id
            and units >= case.before.get(dish_id, 0) + case.before[edit.dish_id]
            and (not edit.cheaper or dishes[dish_id]["price"] < original["price"])
            and (not edit.less_spicy or dishes[dish_id]["spice_level"] < original["spice_level"])
        ]
        if edit.dish_id in basket or not viable_replacements:
            violations.add("REPLACEMENT_EDIT")
    if case.edit == "tighten_eta" and current.max_eta_minutes != case.request.patch.max_eta_minutes:
        violations.add("ETA_CHANGE")
    return {
        "basket": basket,
        "ledger": current.model_dump(exclude_none=True),
        "status": "feasible",
        "violations": sorted(violations),
        "units_changed": sum(abs(basket.get(dish, 0) - case.before.get(dish, 0)) for dish in basket.keys() | case.before.keys()),
        "units_retained": sum(min(quantity, basket.get(dish, 0)) for dish, quantity in case.before.items()),
        "price": price,
        "preference_penalty": preference_penalty,
        "planner_ms": round(median(milliseconds), 3),
    }


def compare():
    records = []
    for index, case in enumerate(fixtures()):
        timings = {variant: [] for variant in VARIANTS}
        results = {variant: [] for variant in VARIANTS}
        for repeat in range(REPEATS):
            order = VARIANTS if (index + repeat) % 2 == 0 else VARIANTS[::-1]
            for variant in order:
                start = perf_counter()
                try:
                    ledger, basket = plan_repair(
                        case.profile, case.ledger, case.before, case.request, minimize_changes=variant == "repair",
                    )
                    results[variant].append((ledger, basket))
                except CommerceError as error:
                    results[variant].append(error.code)
                timings[variant].append((perf_counter() - start) * 1000)
        row = {
            "id": index + 1, "city": case.city, "edit": case.edit, "before": case.before,
            "request": case.request.model_dump(exclude_unset=True),
        }
        for variant in VARIANTS:
            first, *others = results[variant]
            assert all(repeated == first for repeated in others), (row, variant, results[variant])
            if isinstance(first, str):
                row[variant] = {"status": first, "planner_ms": round(median(timings[variant]), 3)}
            else:
                row[variant] = validate_and_measure(case, *first, timings[variant])
        records.append(row)
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "evals/repair-vs-rebuild.json")
    args = parser.parse_args()
    rows = compare()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({
        "seed": SEED,
        "timed_runs_per_variant": REPEATS,
        "dishes_sha256": sha256((DATA / "dishes.json").read_bytes()).hexdigest(),
        "restaurants_sha256": sha256((DATA / "restaurants.json").read_bytes()).hexdigest(),
        "cases": rows,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    feasible = [row for row in rows if all(row[variant]["status"] == "feasible" for variant in VARIANTS)]
    for variant in VARIANTS:
        print(f"{variant}: {len(feasible)}/{len(rows)} shared feasible; "
              f"{sum(row[variant]['units_changed'] for row in feasible)} units changed")


if __name__ == "__main__":
    main()
