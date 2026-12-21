"""Transactional catalogue, cart and order operations shared by REST and MCP."""
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
import uuid

from psycopg import errors

from .cart_repair import order_availability, plan_repair
from .catalogue import Profile, catalogue, eta_minutes, safe_dish, safe_restaurant, search
from .constraints import ConstraintLedger, dish_violations, effective_profile, read_ledger, write_ledger
from .contracts import CartConstraints, CartRepair, ItemChange, RepairRequest
from .database import db, init
from .errors import CommerceError

CONFIRMATION_TTL = 300
HIGH_VALUE_THRESHOLD = 2000
BROWSER_SESSION_TTL = 8 * 60 * 60

def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()

def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()

def issue_token(c, uid, lifetime=604800):
    token = secrets.token_urlsafe(32)
    c.execute("INSERT INTO tokens VALUES(?,?,?)", (digest(token),uid,time.time()+lifetime))
    return token


def issue_genie_token(user_id):
    with db(write=True) as connection:
        return issue_token(connection, user_id, lifetime=120)


def revoke_token(token):
    with db(write=True) as connection:
        connection.execute("DELETE FROM tokens WHERE token_hash=?", (digest(token),))

def create_user(profile: Profile, email=None, password=None):
    uid = uuid.uuid4().hex
    salt = secrets.token_hex(16) if password is not None else None
    hashed = password_hash(password,salt) if salt else None
    try:
        with db(True) as c:
            c.execute("INSERT INTO users VALUES(?,?,?,?,?)",(uid,email,salt,hashed,profile.model_dump_json()))
            c.execute("INSERT INTO carts(user_id,version) VALUES(?,0)",(uid,))
            return issue_token(c,uid)
    except (sqlite3.IntegrityError, errors.UniqueViolation) as e:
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

def create_browser_session(user_id):
    token = secrets.token_urlsafe(32)
    with db(write=True) as connection:
        connection.execute(
            "INSERT INTO browser_sessions VALUES (?, ?, ?)",
            (digest(token), user_id, time.time() + BROWSER_SESSION_TTL),
        )
    return token


def authenticate_browser(token):
    if token:
        with db() as connection:
            session = connection.execute(
                "SELECT user_id FROM browser_sessions WHERE token_hash=? AND expires>?",
                (digest(token), time.time()),
            ).fetchone()
        if session:
            return session["user_id"]
    raise CommerceError("BROWSER_SIGN_IN_REQUIRED", "Sign in to approve checkout", 401)


def revoke_browser_session(token):
    if token:
        with db(write=True) as connection:
            connection.execute("DELETE FROM browser_sessions WHERE token_hash=?", (digest(token),))


def enforce_rate_limit(scope, client, limit, window):
    now = int(time.time())
    with db(write=True) as connection:
        limit_row = connection.execute(
            """
            INSERT INTO rate_limits(scope, client_key, expires, hits) VALUES (?, ?, ?, 1)
            ON CONFLICT(scope, client_key) DO UPDATE SET
                hits=CASE WHEN rate_limits.expires<=? THEN 1 ELSE rate_limits.hits + 1 END,
                expires=CASE WHEN rate_limits.expires<=? THEN excluded.expires ELSE rate_limits.expires END
            RETURNING hits, expires
            """,
            (scope, digest(client), now + window, now, now),
        ).fetchone()
    if limit_row["hits"] > limit:
        raise CommerceError("RATE_LIMITED", "Too many requests. Try again shortly.", 429)


def profile_for(c, uid):
    return Profile.model_validate_json(c.execute("SELECT profile FROM users WHERE id=?",(uid,)).fetchone()["profile"])

def profile(uid):
    with db() as c:
        return profile_for(c,uid)

def cart_snapshot(c, uid, ledger=None):
    ledger = ledger if ledger is not None else read_ledger(c, uid)
    constraints = ledger.requested
    p = effective_profile(profile_for(c, uid), constraints)
    cart = c.execute("SELECT * FROM carts WHERE user_id=?",(uid,)).fetchone()
    restaurants,dishes = catalogue()
    items = []
    for row in c.execute("SELECT * FROM items WHERE user_id=? ORDER BY dish_id",(uid,)):
        d = dishes[row["dish_id"]]
        r = restaurants[d["restaurant_id"]]
        eta = eta_minutes(p, d, r)
        errors = dish_violations(p, constraints, d, r, eta)
        if errors:
            raise CommerceError(errors[0],"Cart no longer satisfies safety or availability constraints")
        items.append({"dish_id":d["id"],"name":d["name"],"restaurant_id":r["id"],"quantity":row["quantity"],
                      "unit_price":d["price"],"subtotal":d["price"]*row["quantity"],"eta_minutes":eta})
    if constraints.total_quantity is not None and sum(item["quantity"] for item in items) != constraints.total_quantity:
        raise CommerceError("QUANTITY_CONFLICT", "Use cart repair to change the requested basket quantity", 409)
    if constraints.item_quantities:
        quantities = {item["dish_id"]: item["quantity"] for item in items}
        if any(quantities.get(dish_id) != quantity for dish_id, quantity in constraints.item_quantities.items()):
            raise CommerceError("QUANTITY_CONFLICT", "Use cart repair to change the requested item quantity", 409)
    total = sum(x["subtotal"] for x in items)
    snapshot = {"version":cart["version"],"items":items,"total":total,"currency":"INR",
                "eta_minutes":max((x["eta_minutes"] for x in items),default=0),
                "address":p.address or (p.city+" (simulated city-centre delivery)"),
                "budget":p.budget,"budget_exceeded":total>p.budget,"budget_override":False}
    # Preserve the exact representation of previews issued by the previous checkpoint.
    if ledger.version:
        snapshot["ledger_version"] = ledger.version
    return snapshot

def view_cart(uid):
    with db() as c:
        c.lock_cart(uid, write=False)
        return cart_snapshot(c,uid)


def constraint_view(profile, ledger, snapshot):
    effective = effective_profile(profile, ledger.requested)
    return CartConstraints(
        cart=snapshot,
        ledger=ledger,
        effective=ledger.requested.model_copy(update={
            "diet": effective.diet,
            "excluded_allergens": effective.allergens,
            "max_total_price": effective.budget,
        }),
    )


def view_constraints(user_id):
    with db() as connection:
        connection.lock_cart(user_id, write=False)
        ledger = read_ledger(connection, user_id)
        return constraint_view(
            profile_for(connection, user_id), ledger, cart_snapshot(connection, user_id, ledger),
        )


def check_repair_versions(request, cart_version, ledger_version):
    if ledger_version != request.expected_ledger_version:
        raise CommerceError("STALE_LEDGER", "Read the active constraints before retrying the edit", 409)
    if cart_version != request.expected_cart_version:
        raise CommerceError("STALE_CART", "Read the current cart before retrying the edit", 409)


def repair_cart(user_id, request: RepairRequest):
    with db() as connection:
        cart_version = connection.lock_cart(user_id, write=False)
        ledger = read_ledger(connection, user_id)
        check_repair_versions(request, cart_version, ledger.version)
        profile = profile_for(connection, user_id)
        before = {
            row["dish_id"]: row["quantity"]
            for row in connection.execute("SELECT dish_id, quantity FROM items WHERE user_id=?", (user_id,))
        }

    next_ledger, basket = plan_repair(profile, ledger, before, request)
    changes = [
        ItemChange(dish_id=dish_id, before=before.get(dish_id, 0), after=basket.get(dish_id, 0))
        for dish_id in sorted(before.keys() | basket.keys())
        if before.get(dish_id, 0) != basket.get(dish_id, 0)
    ]

    with db(write=True) as connection:
        cart_version = connection.lock_cart(user_id)
        stored_ledger = read_ledger(connection, user_id)
        check_repair_versions(request, cart_version, stored_ledger.version)
        if next_ledger.version != stored_ledger.version:
            write_ledger(connection, user_id, next_ledger)
        for change in changes:
            if change.after:
                connection.execute(
                    """
                    INSERT INTO items(user_id, dish_id, quantity) VALUES (?, ?, ?)
                    ON CONFLICT(user_id, dish_id) DO UPDATE SET quantity=excluded.quantity
                    """,
                    (user_id, change.dish_id, change.after),
                )
            else:
                connection.execute("DELETE FROM items WHERE user_id=? AND dish_id=?", (user_id, change.dish_id))
        if changes:
            connection.execute("UPDATE carts SET version=version+1,budget_override=0 WHERE user_id=?", (user_id,))
        snapshot = checkout_snapshot(connection, user_id, next_ledger)
        view = constraint_view(profile, next_ledger, snapshot)
        return CartRepair(
            cart=view.cart, ledger=view.ledger, effective=view.effective,
            changes=changes, units_changed=sum(abs(change.after - change.before) for change in changes),
        )


def explain_order_availability(user_id, request: RepairRequest):
    with db() as connection:
        version = connection.lock_cart(user_id, write=False)
        ledger = read_ledger(connection, user_id)
        check_repair_versions(request, version, ledger.version)
        profile = profile_for(connection, user_id)
    return order_availability(profile, ledger, request)


def update_item(uid,dish_id,quantity, additive=True):
    minimum = 1 if additive else 0
    if type(quantity) is not int or not minimum <= quantity <= 100:
        raise CommerceError("INVALID_QUANTITY", f"Quantity must be between {minimum} and 100")
    rmap,dmap=catalogue()
    if dish_id not in dmap:
        raise CommerceError("DISH_NOT_FOUND","Unknown dish",404)
    d=dmap[dish_id]
    with db(True) as c:
        c.lock_cart(uid)
        ledger = read_ledger(c, uid)
        p = effective_profile(profile_for(c, uid), ledger.requested)
        existing=c.execute("SELECT quantity FROM items WHERE user_id=? AND dish_id=?",(uid,dish_id)).fetchone()
        new=quantity+(existing["quantity"] if additive and existing else 0)
        if new>100:
            raise CommerceError("INVALID_QUANTITY","Maximum quantity is 100")
        if new:
            errors = dish_violations(p, ledger.requested, d, rmap[d["restaurant_id"]])
            if errors:
                raise CommerceError(errors[0],"Dish does not meet the user's restrictions")
            c.execute("INSERT INTO items VALUES(?,?,?) ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=excluded.quantity",(uid,dish_id,new))
        else:
            c.execute("DELETE FROM items WHERE user_id=? AND dish_id=?",(uid,dish_id))
        c.execute("UPDATE carts SET version=version+1,budget_override=0 WHERE user_id=?",(uid,))
        snap = cart_snapshot(c, uid, ledger)
        reducing_existing_item = not ledger.version and existing is not None and new < existing["quantity"]
        if snap["budget_exceeded"] and not reducing_existing_item:
            raise CommerceError("BUDGET_EXCEEDED", "Cart exceeds the user's budget")
        return snap

def search_for(
    user_id, cuisine=None, dish_name=None, max_price=None, min_rating=None,
    max_eta=None, restaurant_name=None, spice_level=None, limit=15,
):
    with db() as connection:
        connection.lock_cart(user_id, write=False)
        constraints = read_ledger(connection, user_id).requested
        profile = effective_profile(profile_for(connection, user_id), constraints)
    if constraints.max_total_price is not None:
        max_price = profile.budget if max_price is None else min(max_price, profile.budget)
    if constraints.max_eta_minutes is not None:
        max_eta = constraints.max_eta_minutes if max_eta is None else min(max_eta, constraints.max_eta_minutes)
    return search(
        profile, cuisine, dish_name, max_price, min_rating, max_eta, restaurant_name, spice_level, limit,
        restaurant_id=constraints.restaurant_id, dish_category=constraints.dish_category,
    )


def menu(uid,restaurant_id):
    with db() as connection:
        connection.lock_cart(uid, write=False)
        constraints = read_ledger(connection, uid).requested
        p = effective_profile(profile_for(connection, uid), constraints)
    restaurants,dishes=catalogue()
    if restaurant_id not in restaurants:
        raise CommerceError("RESTAURANT_NOT_FOUND","Unknown restaurant",404)
    r=restaurants[restaurant_id]
    return {
        "restaurant": safe_restaurant(r),
        "dishes": [
            safe_dish(p, dish, r) for dish in dishes.values()
            if dish["restaurant_id"] == restaurant_id
            and (constraints.max_total_price is None or dish["price"] <= p.budget)
            and not dish_violations(p, constraints, dish, r)
        ],
    }

def checkout_snapshot(connection, user_id, ledger=None):
    snapshot = cart_snapshot(connection, user_id, ledger)
    if snapshot["budget_exceeded"]:
        raise CommerceError("BUDGET_EXCEEDED", "Cart exceeds the user's budget")
    return snapshot


def preview(user_id, require_browser_approval=False):
    with db(write=True) as connection:
        connection.lock_cart(user_id)
        snapshot = checkout_snapshot(connection, user_id)
        if not snapshot["items"]:
            raise CommerceError("EMPTY_CART", "Add an item before previewing")
        token = secrets.token_urlsafe(32)
        key = digest(token)
        now = time.time()
        high_value = snapshot["total"] > HIGH_VALUE_THRESHOLD
        browser_required = high_value or require_browser_approval
        connection.execute("DELETE FROM confirmations WHERE user_id=? AND expires<=?", (user_id, now))
        connection.execute(
            """
            INSERT INTO confirmations(id_hash, user_id, version, snapshot, expires, high_value_approved)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (key, user_id, snapshot["version"], json.dumps(snapshot, sort_keys=True), now + CONFIRMATION_TTL),
        )
        connection.execute(
            "INSERT INTO checkout_approvals(confirmation_hash, browser_required) VALUES (?, ?)",
            (key, int(browser_required)),
        )
        return {
            **snapshot,
            "confirmation_id": token,
            "expires_in_seconds": CONFIRMATION_TTL,
            "requires_user_confirmation": True,
            "requires_additional_confirmation": high_value,
            "requires_browser_approval": browser_required,
            "approval_path": f"/checkout#{token}" if browser_required else None,
        }


def current_checkout(connection, user_id, confirmation_id):
    row = connection.execute(
        """
        SELECT confirmations.*, checkout_approvals.browser_required,
               checkout_approvals.approved_at, checkout_approvals.extra_approved_at
        FROM confirmations JOIN checkout_approvals ON confirmation_hash=id_hash
        WHERE id_hash=? AND user_id=?
        """,
        (digest(confirmation_id), user_id),
    ).fetchone()
    if not row or row["consumed"] or row["expires"] <= time.time():
        raise CommerceError("INVALID_CONFIRMATION", "Confirmation missing, expired or already used", 409)
    snapshot = checkout_snapshot(connection, user_id)
    if row["version"] != snapshot["version"] or row["snapshot"] != json.dumps(snapshot, sort_keys=True):
        raise CommerceError("STALE_CONFIRMATION", "Cart changed; preview again", 409)
    return row, snapshot


def browser_checkout(user_id, confirmation_id, step=None):
    with db(write=step is not None) as connection:
        connection.lock_cart(user_id, write=step is not None)
        row, snapshot = current_checkout(connection, user_id, confirmation_id)
        first_approved = row["approved_at"] is not None
        extra_approved = row["extra_approved_at"] is not None
        high_value = snapshot["total"] > HIGH_VALUE_THRESHOLD
        if step == "approve_cart" and not first_approved:
            connection.execute(
                "UPDATE checkout_approvals SET approved_at=? WHERE confirmation_hash=?",
                (time.time(), row["id_hash"]),
            )
            first_approved = True
        if step == "approve_high_value":
            if not high_value or not first_approved:
                raise CommerceError("INVALID_APPROVAL_STEP", "Approve the exact cart first", 409)
            if not extra_approved:
                connection.execute(
                    "UPDATE checkout_approvals SET extra_approved_at=? WHERE confirmation_hash=?",
                    (time.time(), row["id_hash"]),
                )
                extra_approved = True
        return {
            **snapshot,
            "approved": first_approved,
            "requires_additional_confirmation": high_value,
            "additional_approved": extra_approved,
            "ready_to_place": first_approved and (not high_value or extra_approved),
        }


def place(user_id, confirmation_id):
    with db(write=True) as connection:
        connection.lock_cart(user_id)
        row, snapshot = current_checkout(connection, user_id, confirmation_id)
        if snapshot["total"] > HIGH_VALUE_THRESHOLD and row["extra_approved_at"] is None:
            raise CommerceError(
                "ADDITIONAL_CONFIRMATION_REQUIRED",
                "Orders over ₹2,000 require a separate approval in the browser",
                409,
            )
        if row["browser_required"] and row["approved_at"] is None:
            raise CommerceError("BROWSER_APPROVAL_REQUIRED", "Approve this cart in the browser first", 409)
        order_id = uuid.uuid4().hex
        connection.execute("UPDATE confirmations SET consumed=1 WHERE id_hash=?", (row["id_hash"],))
        connection.execute(
            "INSERT INTO orders(id, user_id, snapshot, created) VALUES (?, ?, ?, ?)",
            (order_id, user_id, json.dumps(snapshot), time.time()),
        )
        connection.execute("DELETE FROM items WHERE user_id=?", (user_id,))
        connection.execute("UPDATE carts SET version=version+1,budget_override=0 WHERE user_id=?", (user_id,))
        ledger = read_ledger(connection, user_id)
        if ledger.sources:
            write_ledger(connection, user_id, ConstraintLedger(
                version=ledger.version + 1, source_turn=f"checkout:{order_id}",
            ))
        return {"order_id": order_id, "status": "PLACED", "total": snapshot["total"], "items": snapshot["items"]}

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
