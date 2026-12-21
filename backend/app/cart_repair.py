"""Exact minimum-change basket repair over the eligible catalogue."""

from dataclasses import dataclass

from ortools.sat.python import cp_model

from .catalogue import catalogue, eta_minutes, matches_category
from .constraints import ConstraintPatch, dish_violations, effective_profile, merge_turn
from .contracts import OrderAvailability, OrderOption, Replan, ReplaceItem, SetQuantity
from .errors import CommerceError


@dataclass(frozen=True)
class Candidate:
    dish_id: str
    price: int
    preference_penalty: int


def minimum_change_basket(
    candidates, current, quantity, budget, *, fixed=None, replacements=None, minimize_changes=True,
):
    """Minimize per-dish unit changes, then preference penalty, then total price."""
    fixed = fixed or {}
    already_fixed = all(current.get(dish_id, 0) == units for dish_id, units in fixed.items())
    if minimize_changes and quantity == sum(current.values()) and already_fixed and replacements is None:
        prices = {item.dish_id: item.price for item in candidates}
        if current.keys() <= prices.keys() and sum(prices[dish_id] * units for dish_id, units in current.items()) <= budget:
            return current.copy()

    model = cp_model.CpModel()
    quantities = {}
    price_terms = []
    preference_terms = []
    distance_terms = []
    candidate_penalty = max((item.preference_penalty for item in candidates), default=0)

    for candidate in candidates:
        dish_id = candidate.dish_id
        maximum = min(100, quantity, budget // candidate.price)
        units = model.new_int_var(0, maximum, dish_id)
        quantities[dish_id] = units
        price_terms.append(candidate.price * units)
        preference_terms.append(candidate.preference_penalty * units)
        if minimize_changes:
            before = current.get(dish_id, 0)
            if before:
                delta = model.new_int_var(0, max(before, maximum), f"delta_{dish_id}")
                model.add_abs_equality(delta, units - before)
                distance_terms.append(delta)
            else:
                distance_terms.append(units)

    model.add(sum(quantities.values()) == quantity)
    model.add(sum(price_terms) <= budget)
    for dish_id, units in fixed.items():
        model.add(quantities.get(dish_id, 0) == units)
    if replacements is not None:
        replacement_choices = []
        for dish_id, minimum in sorted(replacements.items()):
            chosen = model.new_bool_var(f"replace_with_{dish_id}")
            model.add(quantities[dish_id] >= minimum).only_enforce_if(chosen)
            replacement_choices.append(chosen)
        model.add_exactly_one(replacement_choices)

    price_weight = budget + 1
    distance_weight = (quantity * candidate_penalty + 1) * price_weight
    model.minimize(
        distance_weight * sum(distance_terms)
        + price_weight * sum(preference_terms)
        + sum(price_terms)
    )
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 3
    solver.parameters.num_search_workers = 1
    status = solver.solve(model)
    if status == cp_model.INFEASIBLE:
        raise CommerceError("REPAIR_INFEASIBLE", "No basket satisfies this edit and the active constraints", 409)
    if status == cp_model.MODEL_INVALID:
        raise RuntimeError(f"Cart repair model is invalid: {model.validate()}")
    if status != cp_model.OPTIMAL:
        raise CommerceError("REPAIR_TIMEOUT", "Could not prove a minimum-change basket in time. The cart is unchanged", 503)
    return {dish_id: solver.value(units) for dish_id, units in quantities.items() if solver.value(units)}


def resolve_target(current, dish_id):
    if dish_id is None:
        if len(current) != 1:
            raise CommerceError("AMBIGUOUS_CART_ITEM", "Specify which cart item to change", 409)
        return next(iter(current))
    if dish_id not in current:
        raise CommerceError("CART_ITEM_NOT_FOUND", "The selected dish is not in this cart", 404)
    return dish_id


def candidates_for(profile, constraints, restaurants, dishes):
    preferred_cuisine = (constraints.preferred_cuisine or "").casefold()
    preferred_spice = constraints.preferred_spice_level
    return [
        Candidate(
            dish["id"],
            dish["price"],
            int(bool(preferred_cuisine and preferred_cuisine not in restaurants[dish["restaurant_id"]]["cuisine"].casefold()))
            + (abs(dish["spice_level"] - preferred_spice) if preferred_spice is not None else 0),
        )
        for dish in sorted(dishes.values(), key=lambda dish: dish["id"])
        if dish["price"] <= profile.budget
        and not dish_violations(profile, constraints, dish, restaurants[dish["restaurant_id"]])
    ]


def matches_replan_dish(edit, dish):
    return (
        (not edit.dish_id or dish["id"] == edit.dish_id)
        and (not edit.dish_name or edit.dish_name.casefold() in dish["name"].casefold())
    )


def plan_repair(profile, ledger, current, request, *, minimize_changes=True):
    edit = request.edit
    patch = request.patch
    target = None
    item_quantities = dict(ledger.requested.item_quantities)
    replacements = None
    if isinstance(edit, (SetQuantity, ReplaceItem)):
        target = resolve_target(current, edit.dish_id)
        item_quantities.pop(target, None)
    if isinstance(edit, SetQuantity):
        quantity = sum(current.values()) - current[target] + edit.quantity
        if "total_quantity" in patch.model_fields_set and patch.total_quantity != quantity:
            raise CommerceError("QUANTITY_CONFLICT", "The line edit conflicts with the requested basket quantity", 409)
        patch = ConstraintPatch.model_validate({**patch.model_dump(exclude_unset=True), "total_quantity": quantity})
        if edit.quantity:
            item_quantities[target] = edit.quantity

    next_ledger = merge_turn(ledger, profile, patch, request.source_turn, item_quantities)
    constraints = next_ledger.requested
    effective = effective_profile(profile, constraints)
    restaurants, dishes = catalogue()
    if constraints.restaurant_id and constraints.restaurant_id not in restaurants:
        raise CommerceError("RESTAURANT_NOT_FOUND", "Unknown restaurant", 404)
    quantity = constraints.total_quantity if constraints.total_quantity is not None else sum(current.values())
    if quantity == 0 and not current and not isinstance(edit, ReplaceItem):
        return next_ledger, {}

    candidates = candidates_for(effective, constraints, restaurants, dishes)
    if isinstance(edit, Replan):
        candidates = [candidate for candidate in candidates if matches_replan_dish(edit, dishes[candidate.dish_id])]
    fixed = dict(constraints.item_quantities)
    if isinstance(edit, SetQuantity):
        fixed[target] = edit.quantity
    if isinstance(edit, ReplaceItem):
        original = dishes[target]
        if edit.replacement_dish_id and edit.replacement_dish_id not in dishes:
            raise CommerceError("DISH_NOT_FOUND", "Unknown replacement dish", 404)
        candidates = [candidate for candidate in candidates if candidate.dish_id != target]
        replacement_name = (edit.replacement_dish_name or "").casefold()
        replacements = {
            candidate.dish_id: current.get(candidate.dish_id, 0) + current[target]
            for candidate in candidates
            if candidate.dish_id not in fixed
            and (not edit.replacement_dish_id or candidate.dish_id == edit.replacement_dish_id)
            and (not replacement_name or replacement_name in dishes[candidate.dish_id]["name"].casefold())
            and (not edit.cheaper or candidate.price < original["price"])
            and (not edit.less_spicy or dishes[candidate.dish_id]["spice_level"] < original["spice_level"])
        }
        if not replacements:
            raise CommerceError("REPAIR_INFEASIBLE", "No replacement fits the active constraints", 409)

    basket = minimum_change_basket(
        candidates, current, quantity, effective.budget, fixed=fixed, replacements=replacements,
        minimize_changes=minimize_changes,
    )
    return next_ledger, basket


def order_availability(profile, ledger, request):
    """Explain a failed initial basket without relaxing limits or changing the cart."""
    constraints = merge_turn(ledger, profile, request.patch, request.source_turn).requested
    effective = effective_profile(profile, constraints)
    restaurants, dishes = catalogue()
    edit = request.edit
    name = edit.dish_name if isinstance(edit, Replan) else None
    dish_id = edit.dish_id if isinstance(edit, Replan) else None
    exact_dish = dishes.get(dish_id)
    requested = name or (exact_dish["name"] if exact_dish else dish_id) or constraints.dish_category or "this meal"
    quantity = constraints.total_quantity or 1
    city_menu = [
        dish for dish in dishes.values()
        if restaurants[dish["restaurant_id"]]["city"] == effective.city
        and (not constraints.restaurant_id or dish["restaurant_id"] == constraints.restaurant_id)
        and matches_category(dish, constraints.dish_category)
    ]
    named = [dish for dish in city_menu if not isinstance(edit, Replan) or matches_replan_dish(edit, dish)]
    eligible = [
        dish for dish in city_menu
        if not dish_violations(effective, constraints, dish, restaurants[dish["restaurant_id"]])
    ]
    matches = {dish["id"] for dish in named}
    minimum_total = min((quantity * dish["price"] for dish in eligible if dish["id"] in matches), default=None)
    if not named:
        reason = "not_listed"
    elif not any(restaurants[dish["restaurant_id"]]["is_open"] for dish in named):
        reason = "closed"
    elif minimum_total is None:
        reason = "restrictions"
    elif minimum_total > effective.budget:
        reason = "over_budget"
    else:
        reason = "unavailable"

    # When a named dish fails, only suggest the same dish family, never a silent substitute.
    alternatives = []
    if name:
        family = name.casefold().split()[-1]
        choices = [
            dish for dish in eligible if dish["id"] not in matches and family in dish["name"].casefold().split()
            and quantity * dish["price"] <= effective.budget
        ]
        seen = set()
        for dish in sorted(choices, key=lambda item: (item["price"], item["id"])):
            base_name = dish["name"].rsplit(" (", 1)[0]
            if base_name in seen:
                continue
            seen.add(base_name)
            alternatives.append(OrderOption(
                dish_id=dish["id"], name=dish["name"], quantity=quantity, total=quantity * dish["price"],
                eta_minutes=eta_minutes(effective, dish, restaurants[dish["restaurant_id"]]),
            ))
            if len(alternatives) == 2:
                break
    return OrderAvailability(
        requested=requested, city=effective.city, quantity=quantity, budget=effective.budget,
        minimum_total=minimum_total, reason=reason, alternatives=alternatives,
    )
