"""FastAPI and authenticated Streamable HTTP MCP on one service."""

from contextlib import asynccontextmanager
from contextvars import ContextVar
import os
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field, StrictInt
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import commerce as c, genie_agent
from .catalogue import Profile, catalogue
from .contracts import (
    BrowserCheckout, CancelledOrder, Cart, CartConstraints, CartRepair, Menu, OrderAvailability, OrderPreview,
    PlacedOrder, RepairRequest, RestaurantMatch, Result, ToolError, TrackedOrder,
)
from .genie_models import ChatRequest

PUBLIC_ORIGIN = (
    os.getenv("TWIGGY_PUBLIC_ORIGIN", "").strip()
    or os.getenv("RENDER_EXTERNAL_URL", "").strip()
).rstrip("/")
PUBLIC_URL = urlsplit(PUBLIC_ORIGIN)
LOCAL_HOSTS = ("localhost", "127.0.0.1", "testserver")
EXTRA_MCP_ORIGINS = [
    origin.strip() for origin in os.getenv("TWIGGY_MCP_ORIGINS", "").split(",") if origin.strip()
]
BROWSER_COOKIE = "__Host-twiggy-checkout" if PUBLIC_ORIGIN else "twiggy-checkout"
CHECKOUT_FILES = Path(__file__).with_name("checkout")
GENIE_FILES = Path(__file__).with_name("genie_web")
PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}

principal: ContextVar[str | None] = ContextVar("principal", default=None)
mcp = FastMCP(
    "Twiggy Genie",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            PUBLIC_URL.netloc, *(f"{host}:*" for host in LOCAL_HOSTS), *LOCAL_HOSTS,
        ] if PUBLIC_ORIGIN else [*(f"{host}:*" for host in LOCAL_HOSTS), *LOCAL_HOSTS],
        allowed_origins=[
            *([PUBLIC_ORIGIN] if PUBLIC_ORIGIN else [
                "http://localhost", "http://localhost:*",
                "http://127.0.0.1", "http://127.0.0.1:*", "http://testserver",
            ]),
            *EXTRA_MCP_ORIGINS,
        ],
    ),
)

AddQuantity = Annotated[StrictInt, Field(ge=1, le=100)]
EditQuantity = Annotated[StrictInt, Field(ge=0, le=100)]
ConfirmationId = Annotated[str, Field(min_length=1, max_length=200)]


def bearer(value: str | None):
    scheme, _, token = (value or "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 200:
        raise c.CommerceError("UNAUTHORIZED", "Bearer token required", 401)
    return c.authenticate(token)


def uid(authorization: Annotated[str | None, Header()] = None):
    return bearer(authorization)


def actor():
    value = principal.get()
    if value is None:
        raise c.CommerceError("UNAUTHORIZED", "Bearer token required", 401)
    return value


class Signup(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=10, max_length=128)
    profile: Profile


class Login(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class Add(BaseModel):
    dish_id: str
    quantity: AddQuantity = 1
    # Kept for existing clients. The commerce service enforces the budget for every caller.
    allow_budget_override: bool = False


class Edit(Add):
    quantity: EditQuantity


class Preview(BaseModel):
    high_value_approved: bool = False
    require_browser_approval: bool = False


class Place(BaseModel):
    confirmation_id: ConfirmationId


class Approval(Place):
    step: Literal["approve_cart", "approve_high_value"]


def wrap(result_type, operation, *args):
    try:
        return result_type(success=True, data=operation(*args))
    except c.CommerceError as error:
        return result_type(success=False, error=ToolError(code=error.code, message=error.message))


@mcp.tool()
def search_restaurants(
    cuisine: str | None = None,
    dish_name: str | None = None,
    max_price: Annotated[int, Field(ge=0)] | None = None,
    min_rating: Annotated[float, Field(ge=0, le=5)] | None = None,
    max_eta: Annotated[int, Field(ge=0)] | None = None,
    restaurant_name: str | None = None,
    spice_level: Annotated[int, Field(ge=0, le=5)] | None = None,
    limit: Annotated[int, Field(ge=1, le=40)] = 15,
) -> Result[list[RestaurantMatch]]:
    """Search restaurants and eligible dishes in the authenticated user's city."""
    return wrap(
        Result[list[RestaurantMatch]], c.search_for, actor(), cuisine,
        dish_name, max_price, min_rating, max_eta, restaurant_name, spice_level, limit,
    )


@mcp.tool()
def get_menu(restaurant_id: str) -> Result[Menu]:
    """List dishes eligible for the authenticated user's restrictions."""
    return wrap(Result[Menu], c.menu, actor(), restaurant_id)


@mcp.tool()
def add_to_cart(dish_id: str, quantity: AddQuantity = 1, allow_budget_override: bool = False) -> Result[Cart]:
    """Add an item within the user's budget. The legacy override flag has no effect."""
    return wrap(Result[Cart], c.update_item, actor(), dish_id, quantity)


@mcp.tool()
def view_cart() -> Result[Cart]:
    """View the authenticated user's cart."""
    return wrap(Result[Cart], c.view_cart, actor())


@mcp.tool()
def update_cart_item(dish_id: str, quantity: EditQuantity, allow_budget_override: bool = False) -> Result[Cart]:
    """Set item quantity. Zero removes the dish. The budget applies to edits."""
    return wrap(Result[Cart], c.update_item, actor(), dish_id, quantity, False)


@mcp.tool()
async def get_constraint_ledger() -> Result[CartConstraints]:
    """Read the cart and the active order constraints with their versions and source turns."""
    return await run_in_threadpool(wrap, Result[CartConstraints], c.view_constraints, actor())


@mcp.tool()
async def repair_cart(request: RepairRequest) -> Result[CartRepair]:
    """Apply an explicit cart edit with the fewest item changes under the active constraints.

    Pass the versions from get_constraint_ledger and include only fields the user changed.
    For a quantity change or replacement, omit dish_id only when the cart has one line.
    """
    return await run_in_threadpool(wrap, Result[CartRepair], c.repair_cart, actor(), request)


@mcp.tool()
async def explain_order_availability(request: RepairRequest) -> Result[OrderAvailability]:
    """Explain why an initial basket is unavailable and suggest safe options without editing the cart."""
    return await run_in_threadpool(wrap, Result[OrderAvailability], c.explain_order_availability, actor(), request)


@mcp.tool()
def preview_order(high_value_approved: bool = False, require_browser_approval: bool = False) -> Result[OrderPreview]:
    """Preview the exact cart. Ask the user to approve it before calling place_order.

    If approval_path is present, send the user there to approve. Orders above ₹2,000
    require two browser actions. The legacy high_value_approved flag has no effect.
    """
    return wrap(Result[OrderPreview], c.preview, actor(), require_browser_approval)


@mcp.tool()
def place_order(confirmation_id: ConfirmationId) -> Result[PlacedOrder]:
    """After the user approves, place the exact previewed cart with its confirmation ID."""
    return wrap(Result[PlacedOrder], c.place, actor(), confirmation_id)


@mcp.tool()
def track_order(order_id: str) -> Result[TrackedOrder]:
    """Track the authenticated user's order."""
    return wrap(Result[TrackedOrder], c.track, actor(), order_id)


@mcp.tool()
def cancel_order(order_id: str) -> Result[CancelledOrder]:
    """Cancel the authenticated user's order while it is eligible for cancellation."""
    return wrap(Result[CancelledOrder], c.cancel, actor(), order_id)


def validate_deployment():
    if PUBLIC_ORIGIN:
        if (
            PUBLIC_URL.scheme != "https" or not PUBLIC_URL.hostname or PUBLIC_URL.username
            or PUBLIC_URL.path or PUBLIC_URL.query or PUBLIC_URL.fragment
        ):
            raise RuntimeError("TWIGGY_PUBLIC_ORIGIN must be the service's HTTPS origin")
        if not os.getenv("DATABASE_URL", "").strip():
            raise RuntimeError("DATABASE_URL is required for a public deployment")
    if any("*" in origin for origin in EXTRA_MCP_ORIGINS):
        raise RuntimeError("TWIGGY_MCP_ORIGINS accepts exact origins")


@asynccontextmanager
async def lifespan(app):
    validate_deployment()
    await run_in_threadpool(catalogue)
    await run_in_threadpool(c.init)
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Twiggy Genie Commerce", lifespan=lifespan)


@app.middleware("http")
async def mcp_auth(request: Request, call_next):
    if request.url.path.rstrip("/") != "/mcp":
        return await call_next(request)
    try:
        who = await run_in_threadpool(bearer, request.headers.get("authorization"))
    except c.CommerceError as error:
        return JSONResponse(
            {"error": error.code, "message": error.message}, status_code=error.status,
            headers={**PRIVATE_HEADERS, "WWW-Authenticate": "Bearer"},
        )
    marker = principal.set(who)
    try:
        response = await call_next(request)
        response.headers.update(PRIVATE_HEADERS)
        return response
    finally:
        principal.reset(marker)


@app.exception_handler(c.CommerceError)
async def handle_error(request, error):
    return JSONResponse(
        {"error": error.code, "message": error.message}, status_code=error.status, headers=PRIVATE_HEADERS,
    )


@app.get("/health")
def health():
    return {"status": "ok", "stage": "commerce-mcp"}


def check_browser_origin(request: Request):
    allowed_origin = PUBLIC_ORIGIN or str(request.base_url).rstrip("/")
    if request.headers.get("origin") != allowed_origin:
        raise c.CommerceError("INVALID_ORIGIN", "Open checkout on the Twiggy Genie site", 403)


def browser_user(request: Request):
    check_browser_origin(request)
    return c.authenticate_browser(request.cookies.get(BROWSER_COOKIE))


def login_response(request: Request, response: Response, token: str):
    if request.headers.get("origin"):
        session = c.create_browser_session(c.authenticate(token))
        response.set_cookie(
            BROWSER_COOKIE, session, max_age=c.BROWSER_SESSION_TTL, path="/",
            secure=bool(PUBLIC_ORIGIN), httponly=True, samesite="strict",
        )
    response.headers.update(PRIVATE_HEADERS)
    return {"token": token}


def limit(request: Request, scope, maximum, window=60):
    if PUBLIC_ORIGIN:
        c.enforce_rate_limit(scope, request.client.host if request.client else "unknown", maximum, window)


@app.post("/api/eval/token")
def eval_token(profile: Profile, request: Request, response: Response):
    limit(request, "eval", 90)
    response.headers.update(PRIVATE_HEADERS)
    return {"token": c.create_user(profile)}


@app.post("/api/auth/signup")
def signup(body: Signup, request: Request, response: Response):
    if request.headers.get("origin"):
        check_browser_origin(request)
    limit(request, "signup", 15)
    token = c.create_user(body.profile, body.email.strip().lower(), body.password)
    return login_response(request, response, token)


@app.post("/api/auth/login")
def login(body: Login, request: Request, response: Response):
    if request.headers.get("origin"):
        check_browser_origin(request)
    limit(request, "login", 30)
    token = c.login(body.email.strip().lower(), body.password)
    return login_response(request, response, token)


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    check_browser_origin(request)
    c.revoke_browser_session(request.cookies.get(BROWSER_COOKIE))
    response.delete_cookie(BROWSER_COOKIE, path="/", secure=bool(PUBLIC_ORIGIN), httponly=True, samesite="strict")
    response.headers.update(PRIVATE_HEADERS)
    return {"signed_in": False}


@app.get("/api/profile")
def profile(user=Depends(uid)):
    return c.profile(user)


@app.get("/api/restaurants")
def restaurants(
    cuisine: str | None = None, dish_name: str | None = None, max_price: int | None = None,
    min_rating: float | None = None, max_eta: int | None = None, user=Depends(uid),
):
    return c.search_for(user, cuisine, dish_name, max_price, min_rating, max_eta)


@app.get("/api/restaurants/{restaurant_id}/menu")
def restaurant_menu(restaurant_id: str, user=Depends(uid)):
    return c.menu(user, restaurant_id)


@app.get("/api/cart")
def cart(user=Depends(uid)):
    return c.view_cart(user)


@app.post("/api/cart/items")
def add(body: Add, user=Depends(uid)):
    return c.update_item(user, body.dish_id, body.quantity)


@app.put("/api/cart/items")
def edit(body: Edit, user=Depends(uid)):
    return c.update_item(user, body.dish_id, body.quantity, False)


@app.get("/api/cart/constraints", response_model=CartConstraints)
def cart_constraints(user=Depends(uid)):
    return c.view_constraints(user)


@app.post("/api/cart/repair", response_model=CartRepair)
def repair(body: RepairRequest, user=Depends(uid)):
    return c.repair_cart(user, body)


@app.post("/api/orders/preview")
def preview(body: Preview, response: Response, user=Depends(uid)):
    response.headers.update(PRIVATE_HEADERS)
    return c.preview(user, body.require_browser_approval)


@app.post("/api/orders")
def place(body: Place, user=Depends(uid)):
    return c.place(user, body.confirmation_id)


@app.get("/api/orders/{order_id}")
def track(order_id: str, user=Depends(uid)):
    return c.track(user, order_id)


@app.post("/api/orders/{order_id}/cancel")
def cancel(order_id: str, user=Depends(uid)):
    return c.cancel(user, order_id)


@app.post("/api/checkout/review", response_model=BrowserCheckout)
def review_checkout(body: Place, response: Response, user=Depends(browser_user)):
    response.headers.update(PRIVATE_HEADERS)
    return c.browser_checkout(user, body.confirmation_id)


@app.post("/api/checkout/approve", response_model=BrowserCheckout)
def approve_checkout(body: Approval, response: Response, user=Depends(browser_user)):
    response.headers.update(PRIVATE_HEADERS)
    return c.browser_checkout(user, body.confirmation_id, body.step)


@app.post("/api/genie/state")
def genie_state(user=Depends(browser_user)):
    return JSONResponse(genie_agent.read_view(user).model_dump(mode="json"), headers=PRIVATE_HEADERS)


@app.post("/api/genie/orders/{order_id}/events")
async def genie_order_events(order_id: str, request: Request, user=Depends(browser_user)):
    order = TrackedOrder.model_validate(await run_in_threadpool(c.track, user, order_id))
    return StreamingResponse(
        genie_agent.stream_order_status(user, request.cookies.get(BROWSER_COOKIE), order),
        media_type="text/event-stream",
        headers={**PRIVATE_HEADERS, "X-Accel-Buffering": "no"},
    )


@app.post("/api/genie/chat")
async def genie_chat(body: ChatRequest, request: Request, user=Depends(browser_user)):
    if PUBLIC_ORIGIN:
        await run_in_threadpool(c.enforce_rate_limit, "genie-turn", user, 30, 60)
    if "text/event-stream" in request.headers.get("accept", ""):
        return StreamingResponse(
            genie_agent.stream_chat(request.app, user, body.message),
            media_type="text/event-stream",
            headers={**PRIVATE_HEADERS, "X-Accel-Buffering": "no"},
        )
    reply = await genie_agent.chat(request.app, user, body.message)
    return JSONResponse(reply.model_dump(mode="json"), headers=PRIVATE_HEADERS)


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/genie")


@app.get("/genie", include_in_schema=False)
def genie_page():
    return FileResponse(
        GENIE_FILES / "index.html",
        headers={
            **PRIVATE_HEADERS,
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )


@app.get("/genie/chat.js", include_in_schema=False)
def genie_script():
    return FileResponse(GENIE_FILES / "chat.js", media_type="text/javascript")


@app.get("/genie/chat.css", include_in_schema=False)
def genie_styles():
    return FileResponse(GENIE_FILES / "chat.css", media_type="text/css")


@app.get("/checkout", include_in_schema=False)
def checkout_page():
    return FileResponse(
        CHECKOUT_FILES / "index.html",
        headers={
            **PRIVATE_HEADERS,
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )


@app.get("/checkout/checkout.js", include_in_schema=False)
def checkout_script():
    return FileResponse(CHECKOUT_FILES / "checkout.js", media_type="text/javascript")


@app.get("/checkout/checkout.css", include_in_schema=False)
def checkout_styles():
    return FileResponse(CHECKOUT_FILES / "checkout.css", media_type="text/css")


app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=[*LOCAL_HOSTS, *([PUBLIC_URL.hostname] if PUBLIC_URL.hostname else [])],
)
app.mount("/", mcp.streamable_http_app())
