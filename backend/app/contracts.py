"""Concrete wire contracts for the commerce tools."""

from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints

from .constraints import CatalogueId, ConstraintLedger, ConstraintPatch, Constraints, SourceTurn


class Restaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    price_band: int


class Dish(BaseModel):
    id: str
    name: str
    restaurant_id: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int


class RestaurantMatch(Restaurant):
    matching_dishes: list[Dish]
    match_count: int


class Menu(BaseModel):
    restaurant: Restaurant
    dishes: list[Dish]


class CartItem(BaseModel):
    dish_id: str
    name: str
    restaurant_id: str
    quantity: int
    unit_price: int
    subtotal: int
    eta_minutes: int


class Cart(BaseModel):
    version: int
    ledger_version: int = 0
    items: list[CartItem]
    total: int
    currency: Literal["INR"]
    eta_minutes: int
    address: str
    budget: int
    budget_exceeded: bool
    budget_override: bool


class Replan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["replan"] = "replan"
    dish_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None
    dish_id: CatalogueId | None = None


class SetQuantity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["set_quantity"]
    dish_id: CatalogueId | None = None
    quantity: Annotated[StrictInt, Field(ge=0, le=100)]


class ReplaceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["replace"]
    dish_id: CatalogueId | None = None
    replacement_dish_id: CatalogueId | None = None
    replacement_dish_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None
    cheaper: bool = False
    less_spicy: bool = False


class RepairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_turn: SourceTurn
    expected_cart_version: Annotated[StrictInt, Field(ge=0)]
    expected_ledger_version: Annotated[StrictInt, Field(ge=0)]
    patch: ConstraintPatch = Field(default_factory=ConstraintPatch)
    edit: Annotated[Replan | SetQuantity | ReplaceItem, Field(discriminator="action")] = Field(default_factory=Replan)


class CartConstraints(BaseModel):
    cart: Cart
    ledger: ConstraintLedger
    effective: Constraints


class ItemChange(BaseModel):
    dish_id: str
    before: int
    after: int


class CartRepair(CartConstraints):
    changes: list[ItemChange]
    units_changed: int


class OrderOption(BaseModel):
    dish_id: str
    name: str
    quantity: int
    total: int
    eta_minutes: int


class OrderAvailability(BaseModel):
    requested: str
    city: str
    quantity: int
    budget: int
    reason: Literal["not_listed", "closed", "over_budget", "restrictions", "unavailable"]
    minimum_total: int | None = None
    alternatives: list[OrderOption] = Field(default_factory=list)


class OrderPreview(Cart):
    confirmation_id: str
    expires_in_seconds: int
    requires_user_confirmation: bool
    requires_additional_confirmation: bool
    requires_browser_approval: bool
    approval_path: str | None


class BrowserCheckout(Cart):
    approved: bool
    requires_additional_confirmation: bool
    additional_approved: bool
    ready_to_place: bool


class PlacedOrder(BaseModel):
    order_id: str
    status: Literal["PLACED"]
    total: int
    items: list[CartItem]


class TrackedOrder(BaseModel):
    order_id: str
    status: Literal["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"]
    total: int


class CancelledOrder(BaseModel):
    order_id: str
    status: Literal["CANCELLED"]


class ToolError(BaseModel):
    code: str
    message: str


T = TypeVar("T")


class Result(BaseModel, Generic[T]):
    success: bool
    data: T | None = None
    error: ToolError | None = None
