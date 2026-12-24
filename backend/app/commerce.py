"""Local transactional commerce prototype. SQLite is a development-only persistence adapter."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import uuid

from .catalogue import ROOT, Profile, catalogue, violations, eta_minutes, safe_dish, safe_restaurant

class CommerceError(Exception):
    def __init__(self, code, message, status=400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)

def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()

def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()

@contextmanager
def db(write=False):
    path = Path(os.getenv("TWIGGY_DB", str(ROOT/"data/processed/twiggy.db")))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    if write:
        conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT UNIQUE, salt TEXT, password TEXT, profile TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tokens(token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS carts(user_id TEXT PRIMARY KEY REFERENCES users(id), version INTEGER NOT NULL DEFAULT 0, budget_override INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS items(user_id TEXT REFERENCES users(id), dish_id TEXT, quantity INTEGER CHECK(quantity BETWEEN 1 AND 100), PRIMARY KEY(user_id,dish_id));
        CREATE TABLE IF NOT EXISTS confirmations(id_hash TEXT PRIMARY KEY, user_id TEXT REFERENCES users(id), version INTEGER, snapshot TEXT, expires REAL, high_value_approved INTEGER, consumed INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user_id TEXT REFERENCES users(id), snapshot TEXT, created REAL, cancelled INTEGER DEFAULT 0);
        """)

def issue_token(c, uid):
    token = secrets.token_urlsafe(32)
    c.execute("INSERT INTO tokens VALUES(?,?,?)", (digest(token),uid,time.time()+604800))
    return token

def create_user(profile: Profile, email=None, password=None):
    uid = uuid.uuid4().hex
    salt = secrets.token_hex(16) if password is not None else None
    hashed = password_hash(password,salt) if salt else None
    try:
        with db(True) as c:
            c.execute("INSERT INTO users VALUES(?,?,?,?,?)",(uid,email,salt,hashed,profile.model_dump_json()))
            c.execute("INSERT INTO carts(user_id,version) VALUES(?,0)",(uid,))
            return issue_token(c,uid)
    except sqlite3.IntegrityError as e:
        raise CommerceError("EMAIL_EXISTS","Email already registered",409) from e

def login(email, password):
    with db(True) as c:
        row = c.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
        if not row or not row["salt"] or not hmac.compare_digest(password_hash(password,row["salt"]),row["password"]):
            raise CommerceError("INVALID_CREDENTIALS","Invalid credentials",401)
        return issue_token(c,row["id"])

def authenticate(token):
    with db() as c:
        row = c.execute("SELECT user_id FROM tokens WHERE token_hash=? AND expires>?",(digest(token),time.time())).fetchone()
        if not row:
            raise CommerceError("UNAUTHORIZED","Invalid or expired bearer token",401)
        return row["user_id"]

def profile_for(c, uid):
    return Profile.model_validate_json(c.execute("SELECT profile FROM users WHERE id=?",(uid,)).fetchone()[0])

def profile(uid):
    with db() as c:
        return profile_for(c,uid)

def cart_snapshot(c, uid):
    p = profile_for(c,uid)
    cart = c.execute("SELECT * FROM carts WHERE user_id=?",(uid,)).fetchone()
    restaurants,dishes = catalogue()
    items = []
    for row in c.execute("SELECT * FROM items WHERE user_id=? ORDER BY dish_id",(uid,)):
        d = dishes[row["dish_id"]]
        r = restaurants[d["restaurant_id"]]
        errors = violations(p,d,r)
        if errors:
            raise CommerceError(errors[0],"Cart no longer satisfies safety or availability constraints")
        items.append({"dish_id":d["id"],"name":d["name"],"restaurant_id":r["id"],"quantity":row["quantity"],
                      "unit_price":d["price"],"subtotal":d["price"]*row["quantity"],"eta_minutes":eta_minutes(p,d,r)})
    total = sum(x["subtotal"] for x in items)
    return {"version":cart["version"],"items":items,"total":total,"currency":"INR",
            "eta_minutes":max((x["eta_minutes"] for x in items),default=0),
            "address":p.address or (p.city+" (simulated city-centre delivery)"),
            "budget":p.budget,"budget_exceeded":total>p.budget,"budget_override":bool(cart["budget_override"])}

def view_cart(uid):
    with db() as c:
        return cart_snapshot(c,uid)

def update_item(uid,dish_id,quantity, additive=True, allow_budget_override=False):
    if not isinstance(quantity,int) or quantity < 0 or quantity > 100:
        raise CommerceError("INVALID_QUANTITY","Quantity must be between 0 and 100")
    rmap,dmap=catalogue()
    if dish_id not in dmap:
        raise CommerceError("DISH_NOT_FOUND","Unknown dish",404)
    d=dmap[dish_id]
    with db(True) as c:
        p=profile_for(c,uid)
        existing=c.execute("SELECT quantity FROM items WHERE user_id=? AND dish_id=?",(uid,dish_id)).fetchone()
        new=quantity+(existing["quantity"] if additive and existing else 0)
        if new>100:
            raise CommerceError("INVALID_QUANTITY","Maximum quantity is 100")
        if new:
            errors=violations(p,d,rmap[d["restaurant_id"]])
            if errors:
                raise CommerceError(errors[0],"Dish does not meet the user's restrictions")
            c.execute("INSERT INTO items VALUES(?,?,?) ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=excluded.quantity",(uid,dish_id,new))
        else:
            c.execute("DELETE FROM items WHERE user_id=? AND dish_id=?",(uid,dish_id))
        c.execute("UPDATE carts SET version=version+1,budget_override=? WHERE user_id=?",(int(allow_budget_override),uid))
        snap=cart_snapshot(c,uid)
        if snap["budget_exceeded"] and not allow_budget_override:
            raise CommerceError("BUDGET_EXCEEDED","Cart exceeds default budget; obtain approval before overriding")
        return snap

def menu(uid,restaurant_id):
    p=profile(uid)
    restaurants,dishes=catalogue()
    if restaurant_id not in restaurants:
        raise CommerceError("RESTAURANT_NOT_FOUND","Unknown restaurant",404)
    r=restaurants[restaurant_id]
    return {"restaurant":safe_restaurant(r),"dishes":[safe_dish(p,d,r) for d in dishes.values() if d["restaurant_id"]==restaurant_id and not violations(p,d,r)]}

def preview(uid, high_value_approved=False):
    with db(True) as c:
        snap=cart_snapshot(c,uid)
        if not snap["items"]:
            raise CommerceError("EMPTY_CART","Add an item before previewing")
        if snap["budget_exceeded"] and not snap["budget_override"]:
            raise CommerceError("BUDGET_EXCEEDED","Budget authorization required")
        token=secrets.token_urlsafe(32)
        expires=time.time()+300
        c.execute("INSERT INTO confirmations(id_hash,user_id,version,snapshot,expires,high_value_approved) VALUES(?,?,?,?,?,?)",
                  (digest(token),uid,snap["version"],json.dumps(snap,sort_keys=True),expires,int(high_value_approved)))
        return {**snap,"confirmation_id":token,"expires_in_seconds":300,
                "requires_additional_confirmation":snap["total"]>2000 and not high_value_approved,
                "requires_user_confirmation":True}

def place(uid,confirmation_id):
    with db(True) as c:
        row=c.execute("SELECT * FROM confirmations WHERE id_hash=? AND user_id=?",(digest(confirmation_id),uid)).fetchone()
        if not row or row["consumed"] or row["expires"]<=time.time():
            raise CommerceError("INVALID_CONFIRMATION","Confirmation missing, expired or already used",409)
        snap=cart_snapshot(c,uid)
        if row["version"]!=snap["version"] or row["snapshot"]!=json.dumps(snap,sort_keys=True):
            raise CommerceError("STALE_CONFIRMATION","Cart changed; preview again",409)
        if snap["total"]>2000 and not row["high_value_approved"]:
            raise CommerceError("ADDITIONAL_CONFIRMATION_REQUIRED","Orders over ₹2,000 require another approval",409)
        oid=uuid.uuid4().hex
        c.execute("UPDATE confirmations SET consumed=1 WHERE id_hash=?",(digest(confirmation_id),))
        c.execute("INSERT INTO orders(id,user_id,snapshot,created) VALUES(?,?,?,?)",(oid,uid,json.dumps(snap),time.time()))
        c.execute("DELETE FROM items WHERE user_id=?",(uid,))
        c.execute("UPDATE carts SET version=version+1,budget_override=0 WHERE user_id=?",(uid,))
        return {"order_id":oid,"status":"PLACED","total":snap["total"],"items":snap["items"]}

def order_status(row):
    if row["cancelled"]:
        return "CANCELLED"
    states=["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED"]
    return states[min(4,int(max(0,time.time()-row["created"])//10))]

def track(uid,oid):
    with db() as c:
        row=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(oid,uid)).fetchone()
        if not row:
            raise CommerceError("ORDER_NOT_FOUND","Order not found",404)
        return {"order_id":oid,"status":order_status(row),"total":json.loads(row["snapshot"])["total"]}

def cancel(uid,oid):
    with db(True) as c:
        row=c.execute("SELECT * FROM orders WHERE id=? AND user_id=?",(oid,uid)).fetchone()
        if not row:
            raise CommerceError("ORDER_NOT_FOUND","Order not found",404)
        if order_status(row) not in {"PLACED","ACCEPTED","CANCELLED"}:
            raise CommerceError("CANNOT_CANCEL","Order has progressed beyond cancellation",409)
        c.execute("UPDATE orders SET cancelled=1 WHERE id=? AND user_id=?",(oid,uid))
        return {"order_id":oid,"status":"CANCELLED"}
