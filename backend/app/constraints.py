"""Versioned ordering constraints and their merge rules."""

import json
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, field_validator

from .catalogue import DishCategory, Diet, Profile, eta_minutes, matches_category, normalize_allergens, violations
from .errors import CommerceError


Budget = Annotated[StrictInt, Field(ge=1, le=100000)]
DeliveryMinutes = Annotated[StrictInt, Field(ge=1, le=1440)]
BasketQuantity = Annotated[StrictInt, Field(ge=0, le=100000)]
SpiceLevel = Annotated[StrictInt, Field(ge=0, le=5)]
SourceTurn = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
CatalogueId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]

DIET_RANK = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}


class ConstraintPatch(BaseModel):
    """Only fields present in the request can change earlier constraints."""

    model_config = ConfigDict(extra="forbid")
    diet: Diet | None = None
    excluded_allergens: list[str] = Field(default_factory=list, max_length=30)
    max_total_price: Budget | None = None
    max_eta_minutes: DeliveryMinutes | None = None
    total_quantity: BasketQuantity | None = None
    restaurant_id: CatalogueId | None = None
    dish_category: DishCategory | None = None
    preferred_cuisine: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None = None
    preferred_spice_level: SpiceLevel | None = None

    @field_validator("excluded_allergens")
    @classmethod
    def known_allergens(cls, values):
        return normalize_allergens(values)


class Constraints(ConstraintPatch):
    item_quantities: dict[CatalogueId, Annotated[StrictInt, Field(ge=1, le=100)]] = Field(default_factory=dict)


class ConstraintLedger(BaseModel):
    version: int = 0
    requested: Constraints = Field(default_factory=Constraints)
    sources: dict[str, str] = Field(default_factory=dict)
    source_turn: str | None = None


def read_ledger(connection, user_id):
    row = connection.execute(
        """
        SELECT version, constraints, sources, source_turn FROM cart_constraint_revisions
        WHERE user_id=? ORDER BY version DESC LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    if row is None:
        return ConstraintLedger()
    return ConstraintLedger(
        version=row["version"],
        requested=Constraints.model_validate_json(row["constraints"]),
        sources=json.loads(row["sources"]),
        source_turn=row["source_turn"],
    )


def write_ledger(connection, user_id, ledger):
    connection.execute(
        "INSERT INTO cart_constraint_revisions(user_id, version, constraints, sources, source_turn) VALUES (?, ?, ?, ?, ?)",
        (user_id, ledger.version, ledger.requested.model_dump_json(), json.dumps(ledger.sources), ledger.source_turn),
    )


def effective_profile(profile: Profile, request: Constraints) -> Profile:
    return profile.model_copy(update={
        "diet": max((profile.diet, request.diet or profile.diet), key=DIET_RANK.get),
        "allergens": sorted(set(profile.allergens) | set(request.excluded_allergens)),
        "budget": min(profile.budget, request.max_total_price or profile.budget),
    })


def merge_turn(ledger, profile, patch, source_turn, item_quantities=None):
    """Merge explicit fields. Order-specific safety additions stay active until checkout."""
    changes = patch.model_dump(exclude_unset=True)
    if "diet" in changes:
        previous_diet = ledger.requested.diet
        proposed_diet = changes["diet"]
        if (previous_diet and proposed_diet is None) or (
            proposed_diet and DIET_RANK[proposed_diet] < DIET_RANK[effective_profile(profile, ledger.requested).diet]
        ):
            raise CommerceError("DIET_CANNOT_RELAX", "A cart edit cannot relax the active diet", 409)
    if "excluded_allergens" in changes:
        changes["excluded_allergens"] = sorted(
            set(ledger.requested.excluded_allergens) | set(changes["excluded_allergens"]),
        )
    if item_quantities is not None:
        changes["item_quantities"] = item_quantities
    changes = {key: value for key, value in changes.items() if getattr(ledger.requested, key) != value}
    if not changes:
        return ledger

    sources = dict(ledger.sources)
    for key, value in changes.items():
        if key == "excluded_allergens":
            for allergen in set(value) - set(ledger.requested.excluded_allergens):
                sources[f"excluded_allergens.{allergen}"] = source_turn
        elif key == "item_quantities":
            previous = ledger.requested.item_quantities
            for dish_id in previous.keys() - value.keys():
                sources.pop(f"item_quantities.{dish_id}", None)
            for dish_id, quantity in value.items():
                if previous.get(dish_id) != quantity:
                    sources[f"item_quantities.{dish_id}"] = source_turn
        elif value is None:
            sources.pop(key, None)
        else:
            sources[key] = source_turn
    return ConstraintLedger(
        version=ledger.version + 1,
        requested=ledger.requested.model_copy(update=changes),
        sources=sources,
        source_turn=source_turn,
    )


def dish_violations(profile, request, dish, restaurant, eta=None):
    errors = violations(profile, dish, restaurant)
    if request.restaurant_id and restaurant["id"] != request.restaurant_id:
        errors.append("RESTAURANT_CONSTRAINT")
    if not matches_category(dish, request.dish_category):
        errors.append("DISH_CATEGORY_CONSTRAINT")
    if request.max_eta_minutes is not None:
        eta = eta_minutes(profile, dish, restaurant) if eta is None else eta
        if eta > request.max_eta_minutes:
            errors.append("ETA_EXCEEDED")
    return errors
