"""Wire and session models for the Genie ordering conversation."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints

from .catalogue import DishCategory, Diet
from .constraints import Budget, DeliveryMinutes, SpiceLevel
from .contracts import CartConstraints, OrderAvailability, OrderOption, PlacedOrder, RepairRequest, TrackedOrder


TurnText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=700)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class GenieIntent(BaseModel):
    """Gemini can propose an intent. It has no checkout or approval action."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["plan", "set_quantity", "replace", "show_cart", "track", "clarify"]
    dish_name: Name | None = None
    dish_category: DishCategory | None = None
    restaurant_name: Name | None = None
    target_item: Name | None = None
    quantity: Annotated[StrictInt, Field(ge=0, le=100)] | None = None
    diet: Diet | None = None
    excluded_allergens: list[str] | None = Field(default=None, max_length=20)
    max_total_price: Budget | None = None
    max_eta_minutes: DeliveryMinutes | None = None
    preferred_cuisine: Name | None = None
    preferred_spice_level: SpiceLevel | None = None
    cheaper: bool = False
    less_spicy: bool = False
    question: Annotated[str, StringConstraints(strip_whitespace=True, max_length=240)] | None = None


class ModelUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    thought_tokens: int = 0


class Interpretation(BaseModel):
    intent: GenieIntent
    usage: ModelUsage | None = None


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: TurnText


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str


class ToolTrace(BaseModel):
    name: str
    status: Literal["success", "error"]
    elapsed_ms: int


class PendingCheckout(BaseModel):
    confirmation_id: str
    approval_path: str
    cart_version: int
    ledger_version: int
    expires_at: float


class PendingAlternatives(BaseModel):
    request: RepairRequest
    options: list[OrderOption]


class Conversation(BaseModel):
    history: list[ChatMessage] = Field(default_factory=list)
    checkout: PendingCheckout | None = None
    pending_edit: RepairRequest | None = None
    pending_alternatives: PendingAlternatives | None = None
    latest_order_id: str | None = None


class ChatView(BaseModel):
    state: CartConstraints
    approval_path: str | None = None
    change_pending: bool = False
    history: list[ChatMessage] = Field(default_factory=list)
    latest_order_id: str | None = None


class ChatReply(ChatView):
    message: str
    kind: Literal["info", "clarify", "preview", "confirm_change", "ordered", "tracking"]
    trace: list[ToolTrace] = Field(default_factory=list)
    usage: ModelUsage | None = None
    order: PlacedOrder | TrackedOrder | None = None
    availability: OrderAvailability | None = None
