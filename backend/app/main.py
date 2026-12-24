"""FastAPI and authenticated MCP server on a single local service."""
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Annotated
import os
from fastapi import FastAPI, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from . import commerce as c
from .catalogue import Profile, search

principal: ContextVar[str | None] = ContextVar("principal", default=None)
mcp = FastMCP("Twiggy Genie", stateless_http=True, json_response=True,
              transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
              allowed_hosts=["localhost:*","127.0.0.1:*","testserver"]))

def bearer(value: str | None):
    if not value or not value.startswith("Bearer "):
        raise c.CommerceError("UNAUTHORIZED","Bearer token required",401)
    return c.authenticate(value[7:])

def uid(authorization: Annotated[str | None, Header()]=None):
    return bearer(authorization)

def actor():
    value=principal.get()
    if value is None:
        raise c.CommerceError("UNAUTHORIZED","Bearer token required",401)
    return value

class Signup(BaseModel):
    email: str=Field(min_length=3,max_length=254)
    password: str=Field(min_length=10,max_length=128)
    profile: Profile

class Login(BaseModel):
    email: str=Field(min_length=3,max_length=254)
    password: str=Field(min_length=1,max_length=128)

class Add(BaseModel):
    dish_id: str
    quantity: int=Field(default=1,ge=1,le=100)
    allow_budget_override: bool=False

class Edit(Add):
    quantity: int=Field(ge=0,le=100)

class Preview(BaseModel):
    high_value_approved: bool=False

class Place(BaseModel):
    confirmation_id: str=Field(min_length=1,max_length=200)

# Structured outputs follow the typed envelope; catalogue IDs are unchanged.
class Result(BaseModel):
    success: bool
    data: dict|list|None=None
    error: dict|None=None

def wrap(fn,*args,**kwargs):
    try:
        return Result(success=True,data=fn(*args,**kwargs))
    except c.CommerceError as e:
        return Result(success=False,error={"code":e.code,"message":e.message})

@mcp.tool()
def search_restaurants(cuisine:str|None=None, dish_name:str|None=None, max_price:int|None=None,
                       min_rating:float|None=None,max_eta:int|None=None,restaurant_name:str|None=None,
                       spice_level:int|None=None,limit:int=15)->Result:
    """Search restaurants and safe matching dishes in the authenticated user's city."""
    return wrap(search,c.profile(actor()),cuisine,dish_name,max_price,min_rating,max_eta,restaurant_name,spice_level,limit)

@mcp.tool()
def get_menu(restaurant_id:str)->Result:
    """List dishes eligible for the authenticated user's restrictions."""
    return wrap(c.menu,actor(),restaurant_id)

@mcp.tool()
def add_to_cart(dish_id:str,quantity:int=1,allow_budget_override:bool=False)->Result:
    """Add a validated item; budget override only after explicit user authorization."""
    return wrap(c.update_item,actor(),dish_id,quantity,True,allow_budget_override)

@mcp.tool()
def view_cart()->Result:
    return wrap(c.view_cart,actor())

@mcp.tool()
def update_cart_item(dish_id:str,quantity:int,allow_budget_override:bool=False)->Result:
    """Set quantity; zero removes the dish."""
    return wrap(c.update_item,actor(),dish_id,quantity,False,allow_budget_override)

@mcp.tool()
def preview_order(high_value_approved:bool=False)->Result:
    """Return short-lived confirmation. If over ₹2,000 obtain distinct approval and preview again."""
    return wrap(c.preview,actor(),high_value_approved)

@mcp.tool()
def place_order(confirmation_id:str)->Result:
    """Place the exact previewed cart only after explicit user approval."""
    return wrap(c.place,actor(),confirmation_id)

@mcp.tool()
def track_order(order_id:str)->Result:
    return wrap(c.track,actor(),order_id)

@mcp.tool()
def cancel_order(order_id:str)->Result:
    return wrap(c.cancel,actor(),order_id)

@asynccontextmanager
async def lifespan(app):
    c.init()
    async with mcp.session_manager.run():
        yield

app=FastAPI(title="Twiggy Genie — local commerce checkpoint",lifespan=lifespan)

@app.middleware("http")
async def mcp_auth(request:Request,call_next):
    if request.url.path.rstrip("/") == "/mcp":
        try:
            who=bearer(request.headers.get("authorization"))
        except c.CommerceError as e:
            return JSONResponse({"error":e.code,"message":e.message},status_code=e.status,headers={"WWW-Authenticate":"Bearer"})
        marker=principal.set(who)
        try:
            return await call_next(request)
        finally:
            principal.reset(marker)
    return await call_next(request)

@app.exception_handler(c.CommerceError)
async def handle_error(request,exc):
    return JSONResponse({"error":exc.code,"message":exc.message},status_code=exc.status)

@app.get("/health")
def health():
    return {"status":"ok","stage":"local-commerce-checkpoint"}

@app.post("/api/eval/token")
def eval_token(profile:Profile):
    # Competition sandbox only. Public deployment should isolate/rate-limit eval identities.
    return {"token":c.create_user(profile)}

@app.post("/api/auth/signup")
def signup(body:Signup):
    return {"token":c.create_user(body.profile,body.email.strip().lower(),body.password)}

@app.post("/api/auth/login")
def login(body:Login):
    return {"token":c.login(body.email.strip().lower(),body.password)}

@app.get("/api/profile")
def profile(user=Depends(uid)):
    return c.profile(user)

@app.get("/api/restaurants")
def restaurants(cuisine:str|None=None,dish_name:str|None=None,max_price:int|None=None,
                min_rating:float|None=None,max_eta:int|None=None,user=Depends(uid)):
    return search(c.profile(user),cuisine,dish_name,max_price,min_rating,max_eta)

@app.get("/api/restaurants/{restaurant_id}/menu")
def restaurant_menu(restaurant_id:str,user=Depends(uid)):
    return c.menu(user,restaurant_id)

@app.get("/api/cart")
def cart(user=Depends(uid)):
    return c.view_cart(user)

@app.post("/api/cart/items")
def add(body:Add,user=Depends(uid)):
    return c.update_item(user,body.dish_id,body.quantity,True,body.allow_budget_override)

@app.put("/api/cart/items")
def edit(body:Edit,user=Depends(uid)):
    return c.update_item(user,body.dish_id,body.quantity,False,body.allow_budget_override)

@app.post("/api/orders/preview")
def preview(body:Preview,user=Depends(uid)):
    return c.preview(user,body.high_value_approved)

@app.post("/api/orders")
def place(body:Place,user=Depends(uid)):
    return c.place(user,body.confirmation_id)

@app.get("/api/orders/{order_id}")
def track(order_id:str,user=Depends(uid)):
    return c.track(user,order_id)

@app.post("/api/orders/{order_id}/cancel")
def cancel(order_id:str,user=Depends(uid)):
    return c.cancel(user,order_id)

app.mount("/",mcp.streamable_http_app())
