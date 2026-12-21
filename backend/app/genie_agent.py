"""The deterministic Genie controller. Gemini proposes intent; MCP performs commerce."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
import logging
from time import perf_counter, time
from typing import Literal
from uuid import uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from . import commerce, gemini
from .constraints import ConstraintPatch
from .contracts import CartConstraints, CartRepair, OrderAvailability, OrderPreview, PlacedOrder, RepairRequest, Replan, TrackedOrder
from .errors import CommerceError
from .genie_models import ChatMessage, ChatReply, ChatView, ModelUsage, PendingAlternatives, PendingCheckout, ToolTrace
from .genie_sessions import claim_conversation, read_conversation, release_conversation, save_conversation
from .meal_intent import normalize_meal


CONFIRM_ORDER = {"yes", "yes please", "place the order", "place order", "confirm order", "confirm my order"}
CONFIRM_CHANGE = {"confirm change", "confirm the change"}
DECLINE = {"no", "no thanks", "cancel checkout", "skip checkout", "don't order", "do not order"}
ALTERNATIVE_CHOICES = {
    "first": 0, "first one": 0, "the first one": 0,
    "second": 1, "second one": 1, "the second one": 1,
}
ORDER_STATUS_INTERVAL = 2
ORDER_STATUS_STREAM_LIMIT = 50
LOGGER = logging.getLogger(__name__)


@asynccontextmanager
async def connect_tools(app, user_id):
    token = await run_in_threadpool(commerce.issue_genie_token, user_id)
    try:
        # Use the same Streamable HTTP MCP endpoint as external clients, inside this ASGI app.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"},
            trust_env=False, timeout=12,
        ) as http:
            async with streamable_http_client(
                "http://testserver/mcp", http_client=http, terminate_on_close=False,
            ) as (reader, writer, _):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    yield session
    finally:
        await run_in_threadpool(commerce.revoke_token, token)


class Tools:
    def __init__(self, session, emit):
        self.session = session
        self.emit = emit
        self.trace = []

    async def call(self, name, arguments=None):
        start = perf_counter()
        status = "error"
        try:
            result = await self.session.call_tool(name, arguments or {})
            payload = result.structuredContent or {}
            if result.isError:
                raise CommerceError("MCP_TOOL_FAILED", "The ordering service could not complete that step.", 502)
            if not payload.get("success"):
                error = payload["error"]
                raise CommerceError(error["code"], error["message"], 409)
            status = "success"
            return payload["data"]
        finally:
            trace = ToolTrace(name=name, status=status, elapsed_ms=round((perf_counter() - start) * 1000))
            self.trace.append(trace)
            if self.emit:
                self.emit(trace)

    async def read_cart(self):
        return CartConstraints.model_validate(await self.call("get_constraint_ledger"))


@dataclass
class Outcome:
    message: str
    kind: Literal["info", "clarify", "preview", "confirm_change", "ordered", "tracking"] = "info"
    order: PlacedOrder | TrackedOrder | None = None
    usage: ModelUsage | None = None
    availability: OrderAvailability | None = None


def active_checkout(conversation, state):
    checkout = conversation.checkout
    if (
        checkout and checkout.expires_at > time()
        and checkout.cart_version == state.cart.version and checkout.ledger_version == state.ledger.version
    ):
        return checkout
    return None


def view(conversation, state):
    checkout = active_checkout(conversation, state)
    pending_edit = conversation.pending_edit
    return ChatView(
        state=state,
        approval_path=checkout.approval_path if checkout else None,
        change_pending=bool(
            pending_edit and pending_edit.expected_cart_version == state.cart.version
            and pending_edit.expected_ledger_version == state.ledger.version
        ),
        history=conversation.history,
        latest_order_id=conversation.latest_order_id,
    )


def read_view(user_id):
    return view(read_conversation(user_id), commerce.view_constraints(user_id))


async def stream_order_status(user_id, browser_session, order):
    previous_status = None
    deadline = perf_counter() + ORDER_STATUS_STREAM_LIMIT
    while True:
        if order.status != previous_status:
            yield f"event: order_status\ndata: {order.model_dump_json()}\n\n"
            previous_status = order.status
        if order.status in {"DELIVERED", "CANCELLED"} or perf_counter() >= deadline:
            return
        await asyncio.sleep(ORDER_STATUS_INTERVAL)
        try:
            if await run_in_threadpool(commerce.authenticate_browser, browser_session) != user_id:
                return
            order = TrackedOrder.model_validate(await run_in_threadpool(commerce.track, user_id, order.order_id))
        except CommerceError as error:
            if error.code in {"BROWSER_SIGN_IN_REQUIRED", "ORDER_NOT_FOUND"}:
                return
            raise


def clarification(question):
    if not question:
        return Outcome("What food would you like, or which cart item should I change?", "clarify")
    return Outcome(question.split("?", 1)[0].strip().rstrip(".!") + "?", "clarify")


def item_id(intent, state):
    if not intent.target_item and len(state.cart.items) == 1:
        return state.cart.items[0].dish_id
    name = (intent.target_item or "").casefold()
    if name:
        matches = [
            item.dish_id for item in state.cart.items
            if name == item.dish_id.casefold() or name in item.name.casefold()
        ]
        if len(matches) == 1:
            return matches[0]
    raise CommerceError("AMBIGUOUS_CART_ITEM", "Which item in the cart should I change?", 409)


async def make_repair(intent, state, tools):
    fields = (
        "diet", "excluded_allergens", "max_total_price", "max_eta_minutes",
        "preferred_cuisine", "preferred_spice_level", "dish_category",
    )
    patch = {field: getattr(intent, field) for field in fields if getattr(intent, field) is not None}
    edit = {"action": "replan"}
    if intent.action == "plan":
        if intent.dish_name and state.cart.items:
            raise CommerceError("AMBIGUOUS_CART_ITEM", "Which current dish should I replace?", 409)
        if intent.dish_name:
            edit["dish_name"] = intent.dish_name
        if intent.quantity is not None or not state.cart.items:
            patch["total_quantity"] = intent.quantity if intent.quantity is not None else 1
    elif intent.action == "set_quantity":
        if intent.quantity is None:
            raise CommerceError("AMBIGUOUS_CART_ITEM", "What quantity would you like?", 409)
        edit = {"action": "set_quantity", "dish_id": item_id(intent, state), "quantity": intent.quantity}
    elif intent.action == "replace":
        edit = {
            "action": "replace", "dish_id": item_id(intent, state),
            "replacement_dish_name": intent.dish_name, "cheaper": intent.cheaper, "less_spicy": intent.less_spicy,
        }

    if intent.restaurant_name:
        restaurants = await tools.call("search_restaurants", {"restaurant_name": intent.restaurant_name, "limit": 20})
        if len(restaurants) != 1:
            raise CommerceError("AMBIGUOUS_RESTAURANT", "Which available restaurant did you mean?", 409)
        patch["restaurant_id"] = restaurants[0]["id"]

    try:
        return RepairRequest(
            source_turn=uuid4().hex, expected_cart_version=state.cart.version,
            expected_ledger_version=state.ledger.version, patch=ConstraintPatch.model_validate(patch), edit=edit,
        )
    except ValidationError:
        raise CommerceError(
            "UNVERIFIED_CONSTRAINT", "I couldn't verify a requested restriction in the catalogue. Which restriction should I use?",
            409,
        ) from None


def proposed_relaxation(request, state):
    updates = []
    old_budget = state.ledger.requested.max_total_price
    new_budget = request.patch.max_total_price
    if new_budget is not None and old_budget is not None and new_budget > old_budget:
        updates.append(f"raise the budget from ₹{old_budget:,} to ₹{new_budget:,}")
    old_eta = state.effective.max_eta_minutes
    new_eta = request.patch.max_eta_minutes
    if new_eta is not None and old_eta is not None and new_eta > old_eta:
        updates.append(f"extend the ETA limit from {old_eta} to {new_eta} minutes")
    return " and ".join(updates)


async def preview_cart(conversation, state, tools):
    if not state.cart.items:
        conversation.checkout = None
        return Outcome("The cart is empty.")
    checkout = active_checkout(conversation, state)
    if checkout is None:
        preview = OrderPreview.model_validate(await tools.call("preview_order", {"require_browser_approval": True}))
        if preview.version != state.cart.version or preview.ledger_version != state.ledger.version:
            raise CommerceError("STALE_CART", "The cart changed while I was preparing the preview. Ask to review it again.", 409)
        if not preview.approval_path or not preview.requires_browser_approval:
            raise CommerceError("GENIE_APPROVAL_UNAVAILABLE", "Browser approval is unavailable for this cart.", 503)
        conversation.checkout = PendingCheckout(
            confirmation_id=preview.confirmation_id, approval_path=preview.approval_path,
            cart_version=preview.version, ledger_version=preview.ledger_version,
            expires_at=time() + preview.expires_in_seconds,
        )
    return Outcome(
        f"Your cart is ₹{state.cart.total:,} with an estimated delivery of {state.cart.eta_minutes} minutes. "
        "Review and approve it in the browser, then say “yes” to place the simulated order.",
        "preview",
    )


def explain_availability(availability):
    label = availability.requested[:1].upper() + availability.requested[1:]
    if availability.reason == "not_listed":
        message = f"{label} isn't listed on the relevant menus in {availability.city}."
    elif availability.reason == "closed":
        message = f"The restaurants serving {availability.requested} in {availability.city} are closed."
    elif availability.reason == "over_budget":
        message = (
            f"The lowest eligible total for {availability.quantity} × {availability.requested} in "
            f"{availability.city} is ₹{availability.minimum_total:,}, above your ₹{availability.budget:,} limit."
        )
    elif availability.reason == "restrictions":
        message = f"I found {availability.requested} in {availability.city}, but no open option meets your active restrictions."
    else:
        message = f"No available basket for {availability.requested} in {availability.city} meets the requested quantity and limits."
    if availability.alternatives:
        options = "\n".join(
            f"{number}. {option.quantity} × {option.name} at ₹{option.total:,} ({option.eta_minutes} min)"
            for number, option in enumerate(availability.alternatives, start=1)
        )
        message += f"\n\nOptions within your limits:\n{options}\n\nReply with the option number or say “the first one”."
    return Outcome(message, availability=availability)


async def apply_repair(conversation, request, tools, state):
    arguments = {"request": request.model_dump(mode="json", exclude_unset=True)}
    try:
        repair = CartRepair.model_validate(await tools.call("repair_cart", arguments))
    except CommerceError as error:
        if (
            error.code != "REPAIR_INFEASIBLE" or not isinstance(request.edit, Replan)
            or request.edit.dish_id or state.cart.items
        ):
            raise
        availability = OrderAvailability.model_validate(await tools.call("explain_order_availability", arguments))
        if availability.alternatives:
            conversation.pending_alternatives = PendingAlternatives(request=request, options=availability.alternatives)
        return explain_availability(availability), state
    state = CartConstraints(cart=repair.cart, ledger=repair.ledger, effective=repair.effective)
    return await preview_cart(conversation, state, tools), state


async def select_alternative(index, conversation, state, tools):
    pending = conversation.pending_alternatives
    if pending is None:
        return Outcome("I don't have any current alternatives. Ask for a dish to see fresh options."), state
    request = pending.request
    if request.expected_cart_version != state.cart.version or request.expected_ledger_version != state.ledger.version:
        conversation.pending_alternatives = None
        return Outcome("Your cart or limits changed after I offered those options. Ask for fresh options."), state
    if not 0 <= index < len(pending.options):
        return clarification("Which of the numbered options I listed would you like?"), state

    conversation.pending_alternatives = None
    option = pending.options[index]
    request = request.model_copy(update={"edit": Replan(action="replan", dish_id=option.dish_id)})
    return await apply_repair(conversation, request, tools, state)


async def place_confirmed(conversation, state, tools):
    checkout = active_checkout(conversation, state)
    if checkout is None:
        conversation.checkout = None
        return Outcome("There is no current checkout to place. Ask me to review your cart first."), state
    try:
        order = PlacedOrder.model_validate(await tools.call("place_order", {"confirmation_id": checkout.confirmation_id}))
    except CommerceError as error:
        if error.code in {"BROWSER_APPROVAL_REQUIRED", "ADDITIONAL_CONFIRMATION_REQUIRED"}:
            return Outcome("Open the checkout preview and complete the browser approval, then say “yes” again.", "preview"), state
        if error.code in {"STALE_CONFIRMATION", "INVALID_CONFIRMATION"}:
            conversation.checkout = None
            return Outcome("That preview expired or changed. Ask me to review your cart again."), await tools.read_cart()
        raise
    conversation.checkout = None
    conversation.pending_edit = None
    conversation.latest_order_id = order.order_id
    return Outcome(f"Your simulated order was placed for ₹{order.total:,}.", "ordered", order), await tools.read_cart()


async def decide(message, conversation, state, tools):
    command = message.casefold().rstrip(".!?")
    choice = ALTERNATIVE_CHOICES.get(command)
    option_number = command.removeprefix("option ")
    if option_number.isascii() and option_number.isdecimal() and (
        conversation.pending_alternatives or command.startswith("option ")
    ):
        choice = int(option_number) - 1
    if choice is not None:
        return await select_alternative(choice, conversation, state, tools)
    if command in CONFIRM_ORDER:
        if conversation.pending_alternatives:
            return clarification("Which option should I add to the cart?"), state
        if conversation.pending_edit:
            return Outcome("There's a proposed limit change. Say “confirm change” to apply it or “no” to decline."), state
        return await place_confirmed(conversation, state, tools)
    conversation.pending_alternatives = None
    if command in CONFIRM_CHANGE:
        request, conversation.pending_edit = conversation.pending_edit, None
        if not request:
            return Outcome("There is no pending change to apply."), state
        return await apply_repair(conversation, request, tools, state)
    if command in DECLINE:
        conversation.checkout = None
        conversation.pending_edit = None
        return Outcome("Checkout paused. Your cart is still here."), state

    conversation.pending_edit = None
    if command in {"show cart", "review cart", "review checkout"}:
        return await preview_cart(conversation, state, tools), state
    interpreted = await gemini.interpret(message, conversation.history, state)
    intent = normalize_meal(interpreted.intent, message)
    if intent.action == "clarify":
        outcome = clarification(intent.question)
    elif intent.action == "show_cart":
        outcome = await preview_cart(conversation, state, tools)
    elif intent.action == "track":
        if conversation.latest_order_id:
            order = TrackedOrder.model_validate(await tools.call("track_order", {"order_id": conversation.latest_order_id}))
            outcome = Outcome(f"Your simulated order is {order.status.lower().replace('_', ' ')}.", "tracking", order)
        else:
            outcome = Outcome("You haven't placed an order through Genie yet.")
    else:
        request = await make_repair(intent, state, tools)
        relaxation = proposed_relaxation(request, state)
        if relaxation:
            conversation.pending_edit = request
            outcome = Outcome(f"To make that edit, {relaxation}. Say “confirm change” to proceed.", "confirm_change")
        else:
            outcome, state = await apply_repair(conversation, request, tools, state)
    outcome.usage = interpreted.usage
    return outcome, state


async def chat(app, user_id, message, emit=None):
    lease, conversation = await run_in_threadpool(claim_conversation, user_id)
    saved = False
    failure = None
    try:
        async with asyncio.timeout(50):
            async with connect_tools(app, user_id) as session:
                tools = Tools(session, emit)
                state = await tools.read_cart()
                try:
                    outcome, state = await decide(message, conversation, state, tools)
                except CommerceError as error:
                    if error.status >= 500 and error.code != "REPAIR_TIMEOUT":
                        failure = error
                    else:
                        outcome = Outcome(error.message, "clarify" if "?" in error.message else "info")
                        state = await tools.read_cart()
                if failure is None:
                    conversation.history = [
                        *conversation.history, ChatMessage(role="user", text=message),
                        ChatMessage(role="assistant", text=outcome.message),
                    ][-20:]
                    await run_in_threadpool(save_conversation, user_id, lease, conversation)
                    saved = True
                    current_view = view(conversation, state)
                    return ChatReply(
                        **current_view.model_dump(), message=outcome.message, kind=outcome.kind,
                        order=outcome.order, usage=outcome.usage, trace=tools.trace, availability=outcome.availability,
                    )
            raise failure
    except TimeoutError:
        raise CommerceError("GENIE_TIMEOUT", "Genie took too long. Refresh the cart before retrying.", 503) from None
    finally:
        if not saved:
            await run_in_threadpool(release_conversation, user_id, lease)


async def stream_chat(app, user_id, message):
    events = asyncio.Queue()

    def emit(trace):
        events.put_nowait(("tool", trace.model_dump()))

    async def run():
        try:
            result = await chat(app, user_id, message, emit)
            events.put_nowait(("reply", result.model_dump(mode="json")))
        except CommerceError as error:
            events.put_nowait(("error", {"error": error.code, "message": error.message}))
        except Exception as error:
            LOGGER.error("Genie stream failed (%s)", type(error).__name__)
            events.put_nowait(("error", {"error": "GENIE_FAILED", "message": "Genie couldn't complete that turn. Refresh the cart and try again."}))
        finally:
            events.put_nowait(None)

    task = asyncio.create_task(run())
    try:
        while (event := await events.get()) is not None:
            kind, payload = event
            yield f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
    finally:
        # Let an authorized placement settle and persist if the caller closes the stream.
        await asyncio.shield(task)
