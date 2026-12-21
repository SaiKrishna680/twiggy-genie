from concurrent.futures import ThreadPoolExecutor
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from backend.app import commerce as commerce
from backend.app.main import app
from backend.app.catalogue import catalogue, eta_minutes, Profile, violations
from backend.app.database import db
from backend.app.contracts import RepairRequest
from backend.app.genie_models import GenieIntent, Interpretation

class CommerceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = cls.enterClassContext(tempfile.TemporaryDirectory())
        postgres_url = os.environ.get("TWIGGY_TEST_DATABASE_URL")
        database_url = ""
        if postgres_url:
            schema = f"twiggy_test_{uuid.uuid4().hex}"

            def execute(statement):
                with psycopg.connect(postgres_url) as connection:
                    connection.execute(sql.SQL(statement).format(sql.Identifier(schema)))

            execute("CREATE SCHEMA {}")
            cls.addClassCleanup(execute, "DROP SCHEMA {} CASCADE")
            database_url = make_conninfo(postgres_url, options=f"-c search_path={schema}")

        cls.enterClassContext(patch.dict(os.environ, {
            "DATABASE_URL": database_url, "TWIGGY_DB": str(Path(directory) / "startup.sqlite"),
        }))
        cls.client = cls.enterClassContext(TestClient(app))

    def setUp(self):
        self.client.cookies.clear()
        if not os.environ["DATABASE_URL"]:
            directory = self.enterContext(tempfile.TemporaryDirectory())
            self.enterContext(patch.dict(os.environ, {"TWIGGY_DB": str(Path(directory) / "test.sqlite")}))
            commerce.init()
        self.profile={"diet":"veg","allergens":["peanuts"],"city":"Bengaluru","budget":1000}
        self.headers=self.token()
        self.other=self.token()
        self.r,self.d=catalogue()
        self.safe=next(d for d in self.d.values() if not violations(Profile.model_validate(self.profile),d,self.r[d["restaurant_id"]]))
    def token(self, profile=None):
        response=self.client.post("/api/eval/token",json=profile or self.profile)
        self.assertEqual(response.status_code,200)
        return {"Authorization":"Bearer "+response.json()["token"]}
    def add(self,dish,quantity=1,headers=None,**options):
        return self.client.post("/api/cart/items",headers=headers or self.headers,json={"dish_id":dish["id"],"quantity":quantity,**options})
    def test_auth(self):
        self.assertEqual(self.client.get("/api/cart").status_code,401)
    def test_catalogue(self):
        self.assertEqual((len(self.r),len(self.d)),(120,3000))
        result=self.client.get("/api/restaurants",headers=self.headers).json()
        self.assertTrue(result)
        self.assertTrue(all("description" not in r for r in result))
    def test_allergen(self):
        bad=next(d for d in self.d.values() if d["veg_type"]=="veg" and "peanut" in d["allergens"] and self.r[d["restaurant_id"]]["city"]=="Bengaluru" and self.r[d["restaurant_id"]]["is_open"])
        self.assertEqual(self.add(bad).json()["error"],"ALLERGEN_VIOLATION")
        self.assertEqual(self.client.get("/api/cart",headers=self.headers).json()["items"],[])
    def test_diet(self):
        bad=next(d for d in self.d.values() if d["veg_type"]=="nonveg" and self.r[d["restaurant_id"]]["city"]=="Bengaluru" and self.r[d["restaurant_id"]]["is_open"])
        self.assertEqual(self.add(bad).json()["error"],"DIET_VIOLATION")
    def test_closed(self):
        bad=next(d for d in self.d.values() if self.r[d["restaurant_id"]]["city"]=="Bengaluru" and not self.r[d["restaurant_id"]]["is_open"])
        self.assertEqual(self.add(bad).json()["error"],"RESTAURANT_CLOSED")
    def test_budget_rollback(self):
        self.assertEqual(self.add(self.safe,100).json()["error"],"BUDGET_EXCEEDED")
        self.assertEqual(self.client.get("/api/cart",headers=self.headers).json()["total"],0)
    def test_confirmation_required(self):
        self.assertEqual(self.client.post("/api/orders",headers=self.headers,json={"confirmation_id":"fake"}).status_code,409)
    def test_checkout_replay_and_isolation(self):
        self.assertEqual(self.add(self.safe).status_code,200)
        self.assertEqual(self.client.get("/api/cart",headers=self.other).json()["total"],0)
        preview=self.client.post("/api/orders/preview",headers=self.headers,json={}).json()
        body={"confirmation_id":preview["confirmation_id"]}
        self.assertEqual(self.client.post("/api/orders",headers=self.other,json=body).status_code,409)
        placed=self.client.post("/api/orders",headers=self.headers,json=body)
        self.assertEqual(placed.status_code,200,placed.text)
        self.assertEqual(self.client.post("/api/orders",headers=self.headers,json=body).status_code,409)
        self.assertEqual(self.client.get("/api/orders/"+placed.json()["order_id"],headers=self.other).status_code,404)
    def test_stale_cart(self):
        self.add(self.safe)
        preview=self.client.post("/api/orders/preview",headers=self.headers,json={}).json()
        self.client.put("/api/cart/items",headers=self.headers,json={"dish_id":self.safe["id"],"quantity":0})
        result=self.client.post("/api/orders",headers=self.headers,json={"confirmation_id":preview["confirmation_id"]})
        self.assertEqual(result.json()["error"],"STALE_CONFIRMATION")
    def test_high_value(self):
        headers = self.token({**self.profile, "budget": 4000})
        self.assertEqual(self.add(self.safe, 2000 // self.safe["price"] + 1, headers=headers).status_code, 200)
        preview = self.client.post("/api/orders/preview", headers=headers, json={"high_value_approved": True}).json()
        self.assertTrue(preview["requires_additional_confirmation"])
        self.assertTrue(preview["requires_browser_approval"])
        order = self.client.post("/api/orders", headers=headers, json={"confirmation_id": preview["confirmation_id"]})
        self.assertEqual(order.json()["error"], "ADDITIONAL_CONFIRMATION_REQUIRED")

    def test_budget_remains_enforced_with_legacy_flag(self):
        response = self.add(self.safe, 100, allow_budget_override=True)
        self.assertEqual(response.json()["error"], "BUDGET_EXCEEDED")
        self.assertEqual(self.client.get("/api/cart", headers=self.headers).json()["items"], [])

    def signup(self, budget):
        credentials = {"email": f"{uuid.uuid4().hex}@example.test", "password": "local-checkout-test"}
        response = self.client.post("/api/auth/signup", json={
            **credentials, "profile": {**self.profile, "budget": budget},
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("set-cookie", response.headers)
        return credentials, {"Authorization": "Bearer " + response.json()["token"]}

    def checkout(self, endpoint, body, origin="http://testserver"):
        return self.client.post(f"/api/checkout/{endpoint}", headers={"Origin": origin}, json=body)

    def test_browser_high_value_approval_is_bound_to_review(self):
        credentials, headers = self.signup(budget=4000)
        self.assertEqual(self.add(self.safe, 2000 // self.safe["price"] + 1, headers=headers).status_code, 200)
        preview = self.client.post("/api/orders/preview", headers=headers, json={}).json()
        body = {"confirmation_id": preview["confirmation_id"]}
        self.assertEqual(preview["approval_path"], f"/checkout#{preview['confirmation_id']}")
        no_session = self.client.post("/api/checkout/approve", json={**body, "step": "approve_cart"}, headers={
            **headers, "Origin": "http://testserver",
        })
        self.assertEqual(no_session.status_code, 401)

        login = self.client.post("/api/auth/login", json=credentials, headers={"Origin": "http://testserver"})
        self.assertEqual(login.status_code, 200)
        self.assertIn("HttpOnly", login.headers["set-cookie"])
        self.assertIn("SameSite=strict", login.headers["set-cookie"])
        self.assertEqual(self.checkout("review", body, origin="https://other.example").status_code, 403)
        self.assertEqual(self.checkout("review", body).json()["total"], preview["total"])
        self.assertEqual(
            self.checkout("approve", {**body, "step": "approve_high_value"}).json()["error"],
            "INVALID_APPROVAL_STEP",
        )
        first = self.checkout("approve", {**body, "step": "approve_cart"}).json()
        self.assertTrue(first["approved"])
        self.assertFalse(first["ready_to_place"])
        self.assertEqual(
            self.client.post("/api/orders", headers=headers, json=body).json()["error"],
            "ADDITIONAL_CONFIRMATION_REQUIRED",
        )
        extra = self.checkout("approve", {**body, "step": "approve_high_value"}).json()
        self.assertTrue(extra["ready_to_place"])
        self.assertEqual(self.client.post("/api/orders", headers=headers, json=body).status_code, 200)
        self.assertEqual(self.checkout("review", body).json()["error"], "INVALID_CONFIRMATION")

    def test_browser_required_checkout_after_edit_needs_fresh_approval(self):
        credentials, headers = self.signup(budget=2000)
        _, other_headers = self.signup(budget=2000)
        self.add(self.safe, headers=headers)
        preview = self.client.post(
            "/api/orders/preview", headers=headers, json={"require_browser_approval": True},
        ).json()
        body = {"confirmation_id": preview["confirmation_id"]}
        denied = self.client.post("/api/orders", headers=headers, json=body)
        self.assertEqual(denied.json()["error"], "BROWSER_APPROVAL_REQUIRED")
        self.client.post("/api/auth/login", json=credentials, headers={"Origin": "http://testserver"})
        approved = self.checkout("approve", {**body, "step": "approve_cart"}).json()
        self.assertTrue(approved["ready_to_place"])
        self.assertEqual(self.client.post("/api/orders", headers=other_headers, json=body).status_code, 409)
        self.add(self.safe, headers=headers)
        self.assertEqual(self.checkout("review", body).json()["error"], "STALE_CONFIRMATION")
        self.assertEqual(self.client.post("/api/orders", headers=headers, json=body).status_code, 409)

    def test_expired_and_checkpoint_confirmations_cannot_place_order(self):
        self.add(self.safe)
        for operation in ("expire", "remove_approval_record"):
            with self.subTest(operation=operation):
                preview = self.client.post("/api/orders/preview", headers=self.headers, json={}).json()
                key = commerce.digest(preview["confirmation_id"])
                with db(write=True) as connection:
                    if operation == "expire":
                        connection.execute("UPDATE confirmations SET expires=0 WHERE id_hash=?", (key,))
                    else:
                        connection.execute("DELETE FROM checkout_approvals WHERE confirmation_hash=?", (key,))
                result = self.client.post("/api/orders", headers=self.headers, json={
                    "confirmation_id": preview["confirmation_id"],
                })
                self.assertEqual(result.json()["error"], "INVALID_CONFIRMATION")

    def test_only_one_concurrent_placement_can_commit(self):
        self.add(self.safe)
        user_id = commerce.authenticate(self.headers["Authorization"].split()[1])
        # Two distinct valid previews of the same cart must still yield one order.
        previews = [commerce.preview(user_id)["confirmation_id"] for _ in range(2)]
        start = Barrier(2, timeout=5)

        def place(confirmation):
            start.wait()
            try:
                return commerce.place(user_id, confirmation)["status"]
            except commerce.CommerceError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(place, previews), ["PLACED", "STALE_CONFIRMATION"])
        with db() as connection:
            count = connection.execute(
                "SELECT COUNT(*) AS total FROM orders WHERE user_id=?", (user_id,),
            ).fetchone()["total"]
        self.assertEqual(count, 1)

    def test_rate_limit_is_shared_by_requests(self):
        scope = uuid.uuid4().hex
        commerce.enforce_rate_limit(scope, "local-client", 1, 60)
        with self.assertRaises(commerce.CommerceError) as rejected:
            commerce.enforce_rate_limit(scope, "local-client", 1, 60)
        self.assertEqual(rejected.exception.code, "RATE_LIMITED")
        commerce.enforce_rate_limit(scope, "second-client", 1, 60)

    def constraint_state(self, headers=None):
        response = self.client.get("/api/cart/constraints", headers=headers or self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def repair(self, turn, *, state=None, headers=None, patch=None, edit=None):
        state = state if state is not None else self.constraint_state(headers)
        return self.client.post("/api/cart/repair", headers=headers or self.headers, json={
            "source_turn": turn,
            "expected_cart_version": state["cart"]["version"],
            "expected_ledger_version": state["ledger"]["version"],
            "patch": patch or {},
            "edit": edit or {"action": "replan"},
        })

    def test_initial_replan_builds_a_feasible_basket_from_the_catalogue(self):
        response = self.repair("initial", patch={
            "total_quantity": 2, "max_total_price": 300, "max_eta_minutes": 45,
            "excluded_allergens": ["dairy"], "preferred_spice_level": 4,
        })
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(sum(item["quantity"] for item in result["cart"]["items"]), 2)
        self.assertEqual(result["units_changed"], 2)
        self.assertLessEqual(result["cart"]["total"], 300)
        self.assertLessEqual(result["cart"]["eta_minutes"], 45)
        for item in result["cart"]["items"]:
            dish = self.d[item["dish_id"]]
            self.assertEqual(dish["veg_type"], "veg")
            self.assertFalse({"dairy", "peanut"}.intersection(dish["allergens"]))

    def test_quantity_follow_up_preserves_constraints_across_requests_and_tokens(self):
        credentials, headers = self.signup(budget=900)
        earlier = self.repair("turn-1", headers=headers, patch={
            "diet": "veg", "excluded_allergens": ["milk"], "max_total_price": 300,
            "max_eta_minutes": 45, "preferred_spice_level": 4,
        })
        self.assertEqual(earlier.status_code, 200, earlier.text)
        candidates = self.client.get("/api/restaurants?max_price=150", headers=headers).json()
        dish = candidates[0]["matching_dishes"][0]
        self.assertEqual(self.add(dish, headers=headers).status_code, 200)
        new_token = self.client.post("/api/auth/login", json=credentials).json()["token"]
        headers = {"Authorization": "Bearer " + new_token}

        response = self.repair("turn-2", headers=headers, edit={"action": "set_quantity", "quantity": 2})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["changes"], [{"dish_id": dish["id"], "before": 1, "after": 2}])
        self.assertEqual(result["units_changed"], 1)
        self.assertEqual(result["effective"]["excluded_allergens"], ["dairy", "peanut"])
        self.assertEqual(result["effective"]["diet"], "veg")
        self.assertEqual(result["effective"]["total_quantity"], 2)
        self.assertEqual(result["effective"]["preferred_spice_level"], 4)
        self.assertLessEqual(result["cart"]["total"], 300)
        self.assertLessEqual(result["cart"]["eta_minutes"], 45)
        self.assertEqual(result["ledger"]["sources"]["max_total_price"], "turn-1")
        self.assertEqual(result["ledger"]["sources"]["excluded_allergens.dairy"], "turn-1")
        self.assertEqual(result["ledger"]["sources"]["total_quantity"], "turn-2")
        self.assertEqual(result["effective"]["item_quantities"], {dish["id"]: 2})
        self.assertEqual(result["ledger"]["sources"][f"item_quantities.{dish['id']}"], "turn-2")
        self.assertEqual(result["ledger"], self.constraint_state(headers)["ledger"])
        self.assertEqual(self.constraint_state(self.other)["ledger"]["version"], 0)
        rejected = self.client.put("/api/cart/items", headers=headers, json={"dish_id": dish["id"], "quantity": 1})
        self.assertEqual(rejected.json()["error"], "QUANTITY_CONFLICT")
        self.assertEqual(self.constraint_state(headers)["cart"]["items"][0]["quantity"], 2)

    def test_less_spicy_replacement_keeps_the_other_line_and_earlier_limits(self):
        profile = Profile.model_validate(self.profile)
        safe = [
            dish for dish in self.d.values()
            if not violations(profile, dish, self.r[dish["restaurant_id"]])
            and "dairy" not in dish["allergens"]
            and eta_minutes(profile, dish, self.r[dish["restaurant_id"]]) <= 45
        ]
        spicy = [dish for dish in safe if dish["spice_level"] >= 4 and dish["price"] <= 330]
        original, companion = sorted(spicy, key=lambda dish: dish["spice_level"])[:2]
        self.assertEqual(self.add(original).status_code, 200)
        self.assertEqual(self.add(companion).status_code, 200)
        earlier = self.repair("original-request", patch={
            "max_total_price": original["price"] + companion["price"], "max_eta_minutes": 45,
            "excluded_allergens": ["dairy"], "total_quantity": 2,
        })
        self.assertEqual(earlier.status_code, 200, earlier.text)
        fixed = self.repair("keep-companion", edit={
            "action": "set_quantity", "dish_id": companion["id"], "quantity": 1,
        })
        self.assertEqual(fixed.status_code, 200, fixed.text)
        self.assertEqual(fixed.json()["effective"]["item_quantities"], {companion["id"]: 1})
        conflict = self.repair("conflicting-swap", edit={
            "action": "replace", "dish_id": original["id"], "replacement_dish_id": companion["id"],
        })
        self.assertEqual(conflict.json()["error"], "REPAIR_INFEASIBLE")

        response = self.repair("swap-request", edit={
            "action": "replace", "dish_id": original["id"], "less_spicy": True, "cheaper": True,
        })
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        basket = {item["dish_id"]: item["quantity"] for item in result["cart"]["items"]}
        self.assertEqual(basket[companion["id"]], 1)
        self.assertNotIn(original["id"], basket)
        self.assertEqual(result["units_changed"], 2)
        self.assertEqual(result["ledger"], fixed.json()["ledger"])
        new_id = (basket.keys() - {companion["id"]}).pop()
        replacement = self.d[new_id]
        self.assertLess(replacement["spice_level"], original["spice_level"])
        self.assertLess(replacement["price"], original["price"])
        self.assertEqual(result["effective"]["excluded_allergens"], ["dairy", "peanut"])
        self.assertLessEqual(result["cart"]["eta_minutes"], 45)

    def test_infeasible_or_ambiguous_edits_leave_the_cart_and_ledger_intact(self):
        empty = self.constraint_state()
        ambiguous = self.repair("ambiguous", state=empty, edit={"action": "set_quantity", "quantity": 2})
        self.assertEqual(ambiguous.json()["error"], "AMBIGUOUS_CART_ITEM")
        self.assertEqual(self.constraint_state(), empty)
        self.add(self.safe)
        before = self.constraint_state()
        response = self.repair("impossible", state=before, patch={"max_total_price": 1, "max_eta_minutes": 1})
        self.assertEqual(response.json()["error"], "REPAIR_INFEASIBLE")
        self.assertEqual(self.constraint_state(), before)

    def test_direct_cart_and_search_operations_obey_recorded_limits(self):
        profile = Profile.model_validate(self.profile)
        allowed = [
            dish for dish in self.d.values() if not violations(profile, dish, self.r[dish["restaurant_id"]])
        ]
        fastest = min(eta_minutes(profile, dish, self.r[dish["restaurant_id"]]) for dish in allowed)
        slow = next(dish for dish in allowed if eta_minutes(profile, dish, self.r[dish["restaurant_id"]]) > fastest)
        earlier = self.repair("deadline", patch={"max_eta_minutes": fastest})
        self.assertEqual(earlier.status_code, 200, earlier.text)
        self.assertEqual(self.add(slow).json()["error"], "ETA_EXCEEDED")
        result = self.client.get("/api/restaurants", headers=self.headers).json()
        self.assertTrue(result)
        self.assertTrue(all(dish["eta_minutes"] <= fastest for restaurant in result for dish in restaurant["matching_dishes"]))

    def test_ledger_only_edit_invalidates_preview_and_stale_updates(self):
        self.add(self.safe)
        before = self.constraint_state()
        preview = self.client.post("/api/orders/preview", headers=self.headers, json={}).json()
        response = self.repair("turn-new", state=before, patch={"preferred_cuisine": "South Indian"})
        self.assertEqual(response.status_code, 200, response.text)
        after = response.json()
        self.assertEqual(after["cart"]["version"], before["cart"]["version"])
        self.assertEqual(after["ledger"]["version"], before["ledger"]["version"] + 1)
        self.assertEqual(after["changes"], [])
        rejected = self.client.post("/api/orders", headers=self.headers, json={
            "confirmation_id": preview["confirmation_id"],
        })
        self.assertEqual(rejected.json()["error"], "STALE_CONFIRMATION")
        stale = self.repair("turn-delayed", state=before, patch={"max_eta_minutes": 90})
        self.assertEqual(stale.json()["error"], "STALE_LEDGER")

    def test_cart_change_during_solving_cannot_be_overwritten(self):
        self.add(self.safe)
        before = self.constraint_state()
        user_id = commerce.authenticate(self.headers["Authorization"].split()[1])
        request = RepairRequest(
            source_turn="in-flight", expected_ledger_version=before["ledger"]["version"],
            expected_cart_version=before["cart"]["version"],
            patch={"preferred_spice_level": 2},
        )
        started = Event()
        release = Event()
        plan = commerce.plan_repair

        def paused_plan(*args):
            planned = plan(*args)
            started.set()
            if not release.wait(5):
                raise TimeoutError("Test did not release the planning thread")
            return planned

        with patch.object(commerce, "plan_repair", paused_plan), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(commerce.repair_cart, user_id, request)
            try:
                self.assertTrue(started.wait(5))
                reduced = self.client.put("/api/cart/items", headers=self.headers, json={
                    "dish_id": self.safe["id"], "quantity": 0,
                })
                self.assertEqual(reduced.status_code, 200)
            finally:
                release.set()
            with self.assertRaises(commerce.CommerceError) as stale:
                future.result(timeout=5)
        self.assertEqual(stale.exception.code, "STALE_CART")
        after = self.constraint_state()
        self.assertEqual(after["cart"]["items"], [])
        self.assertEqual(after["ledger"], before["ledger"])

    def test_only_explicit_changes_can_relax_numeric_limits(self):
        earlier = self.repair("first", patch={"max_total_price": 300, "max_eta_minutes": 30, "diet": "jain"})
        self.assertEqual(earlier.status_code, 200, earlier.text)
        softened = self.repair("invalid", patch={"diet": "nonveg", "max_eta_minutes": 45})
        self.assertEqual(softened.json()["error"], "DIET_CANNOT_RELAX")
        self.assertEqual(self.constraint_state()["effective"]["max_eta_minutes"], 30)
        response = self.repair("approved-eta-change", patch={"max_eta_minutes": 45})
        self.assertEqual(response.status_code, 200, response.text)
        updated = response.json()
        self.assertEqual(updated["effective"]["max_eta_minutes"], 45)
        self.assertEqual(updated["effective"]["max_total_price"], 300)
        self.assertEqual(updated["effective"]["diet"], "jain")
        self.assertEqual(updated["ledger"]["sources"]["max_eta_minutes"], "approved-eta-change")

    def test_placed_order_starts_a_fresh_request_with_profile_safety(self):
        self.add(self.safe)
        earlier = self.repair("this-order", patch={"max_total_price": self.safe["price"]})
        self.assertEqual(earlier.status_code, 200, earlier.text)
        preview = self.client.post("/api/orders/preview", headers=self.headers, json={}).json()
        self.assertEqual(preview["ledger_version"], earlier.json()["ledger"]["version"])
        response = self.client.post("/api/orders", headers=self.headers, json={
            "confirmation_id": preview["confirmation_id"],
        })
        self.assertEqual(response.status_code, 200, response.text)
        following = self.constraint_state()
        self.assertEqual(following["cart"]["items"], [])
        self.assertEqual(following["effective"]["max_total_price"], self.profile["budget"])
        self.assertEqual(following["effective"]["excluded_allergens"], ["peanut"])
        self.assertEqual(following["ledger"]["version"], preview["ledger_version"] + 1)

    def genie_sign_in(self, budget=500):
        credentials, headers = self.signup(budget=budget)
        login = self.client.post("/api/auth/login", headers={"Origin": "http://testserver"}, json=credentials)
        self.assertEqual(login.status_code, 200)
        return headers

    def genie_turn(self, message):
        response = self.client.post("/api/genie/chat", headers={"Origin": "http://testserver"}, json={"message": message})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_genie_multi_turn_mcp_order_requires_real_browser_approval(self):
        headers = self.genie_sign_in()
        scripted = iter([
            GenieIntent(action="clarify", question="What would you like to eat?"),
            GenieIntent(
                action="plan", quantity=1, diet="veg", excluded_allergens=["peanuts"],
                max_total_price=300, max_eta_minutes=45, preferred_spice_level=4,
            ),
            GenieIntent(action="set_quantity", quantity=2),
            GenieIntent(action="replace", less_spicy=True),
            GenieIntent(action="track"),
        ])
        fake = AsyncMock(side_effect=lambda *args: Interpretation(intent=next(scripted)))
        with patch("backend.app.gemini.interpret", fake):
            with self.client.stream(
                "POST", "/api/genie/chat", headers={"Origin": "http://testserver", "Accept": "text/event-stream"},
                json={"message": "Something nice"},
            ) as streamed:
                self.assertEqual(streamed.status_code, 200)
                events = [line for line in streamed.iter_lines() if line.startswith("event:")]
                self.assertEqual(events, ["event: tool", "event: reply"])
            start = self.genie_turn("One spicy vegetarian dish under 300, within 45 minutes, no peanuts")
            self.assertEqual(start["kind"], "preview", start)
            item = start["state"]["cart"]["items"][0]
            original = self.d[item["dish_id"]]
            doubled = self.genie_turn("Make it two")
            self.assertEqual(doubled["state"]["cart"]["items"][0]["quantity"], 2)
            self.assertEqual(doubled["state"]["cart"]["items"][0]["dish_id"], original["id"])
            swapped = self.genie_turn("Swap it for something less spicy")
            replacement = self.d[swapped["state"]["cart"]["items"][0]["dish_id"]]
            self.assertLess(replacement["spice_level"], original["spice_level"])
            self.assertEqual(swapped["state"]["cart"]["items"][0]["quantity"], 2)
            self.assertLessEqual(swapped["state"]["cart"]["total"], 300)
            self.assertLessEqual(swapped["state"]["cart"]["eta_minutes"], 45)
            self.assertEqual(swapped["state"]["effective"]["diet"], "veg")
            self.assertEqual(swapped["state"]["effective"]["excluded_allergens"], ["peanut"])
            self.assertEqual(
                swapped["state"]["ledger"]["sources"]["max_total_price"],
                start["state"]["ledger"]["sources"]["max_total_price"],
            )
            guarded = self.genie_turn("yes")
            self.assertEqual(guarded["kind"], "preview")
            self.assertIsNone(guarded["order"])
            self.assertEqual(guarded["trace"][-1]["status"], "error")
            self.assertEqual(self.constraint_state(headers)["cart"]["items"][0]["quantity"], 2)
            confirmation = {"confirmation_id": swapped["approval_path"].split("#")[1]}
            approved = self.checkout("approve", {**confirmation, "step": "approve_cart"})
            self.assertTrue(approved.json()["ready_to_place"], approved.text)
            ordered = self.genie_turn("yes")
            self.assertEqual(ordered["kind"], "ordered")
            self.assertEqual(ordered["latest_order_id"], ordered["order"]["order_id"])
            refreshed = self.client.post("/api/genie/state", headers={"Origin": "http://testserver"})
            self.assertEqual(refreshed.json()["latest_order_id"], ordered["latest_order_id"])
            self.assertEqual(ordered["state"]["cart"]["items"], [])
            self.assertEqual(ordered["order"]["total"], swapped["state"]["cart"]["total"])
            self.assertEqual(self.genie_turn("yes")["kind"], "info")
            tracked = self.genie_turn("Where is my order?")
            self.assertEqual(tracked["order"]["order_id"], ordered["order"]["order_id"])
            self.assertEqual(fake.await_count, 5)

    def test_genie_order_stream_reports_changes_and_resumes_from_current_status(self):
        headers = self.genie_sign_in()
        self.assertEqual(self.add(self.safe, headers=headers).status_code, 200)
        preview = self.client.post("/api/orders/preview", headers=headers, json={}).json()
        placed = self.client.post("/api/orders", headers=headers, json={"confirmation_id": preview["confirmation_id"]})
        self.assertEqual(placed.status_code, 200, placed.text)
        order_id = placed.json()["order_id"]
        path = f"/api/genie/orders/{order_id}/events"
        origin = {"Origin": "http://testserver"}

        with patch("backend.app.genie_agent.ORDER_STATUS_INTERVAL", 0), patch.object(
            commerce, "order_status", side_effect=["PLACED", "PLACED", "ACCEPTED", "DELIVERED", "DELIVERED"],
        ):
            initial = self.client.post(path, headers=origin)
            resumed = self.client.post(path, headers=origin)
        for response, statuses in ((initial, ["PLACED", "ACCEPTED", "DELIVERED"]), (resumed, ["DELIVERED"])):
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
            self.assertEqual(response.headers["cache-control"], "no-store")
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
            self.assertEqual([event["status"] for event in events], statuses)
            self.assertTrue(all(event["order_id"] == order_id for event in events))

        self.client.cookies.clear()
        self.assertEqual(self.client.post(path, headers=origin).status_code, 401)
        self.genie_sign_in()
        self.assertEqual(self.client.post(path, headers=origin).status_code, 404)

    def test_genie_requires_an_explicit_reply_before_relaxing_active_limits(self):
        headers = self.genie_sign_in()
        limited = self.repair("original-budget", headers=headers, patch={"max_total_price": 200})
        self.assertEqual(limited.status_code, 200)
        intent = Interpretation(intent=GenieIntent(action="plan", quantity=1, max_total_price=350))
        with patch("backend.app.gemini.interpret", AsyncMock(return_value=intent)):
            proposed = self.genie_turn("My budget is now 350")
            self.assertEqual(proposed["kind"], "confirm_change")
            self.assertEqual(proposed["state"]["effective"]["max_total_price"], 200)
            replied = self.genie_turn("confirm change")
            self.assertEqual(replied["kind"], "preview", replied)
            self.assertEqual(replied["state"]["effective"]["max_total_price"], 350)

    def test_genie_server_reports_missing_key_and_releases_the_turn(self):
        self.genie_sign_in()
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            unavailable = self.client.post(
                "/api/genie/chat", headers={"Origin": "http://testserver"}, json={"message": "Get me lunch"},
            )
        self.assertEqual(unavailable.status_code, 503, unavailable.text)
        self.assertEqual(unavailable.json()["error"], "GEMINI_KEY_REQUIRED")
        self.assertEqual(self.genie_turn("show cart")["message"], "The cart is empty.")

    def test_jain_meals_are_actionable_without_a_named_dish(self):
        self.profile = {"diet": "jain", "allergens": ["gluten"], "city": "Delhi"}
        self.genie_sign_in()
        mistaken_clarification = Interpretation(intent=GenieIntent(action="clarify", question="Which dish?"))
        with patch("backend.app.gemini.interpret", AsyncMock(return_value=mistaken_clarification)):
            reply = self.genie_turn("Jain food, gluten free")
        self.assertEqual(reply["kind"], "preview", reply)
        items = reply["state"]["cart"]["items"]
        self.assertEqual(sum(item["quantity"] for item in items), 1)
        self.assertTrue(all(self.d[item["dish_id"]]["jain_friendly"] for item in items))
        self.assertTrue(all("gluten" not in self.d[item["dish_id"]]["allergens"] for item in items))

    def test_dessert_uses_catalogue_category_and_follows_the_active_budget(self):
        from backend.app.catalogue import matches_category

        self.profile = {"diet": "veg", "allergens": ["tree_nut"], "city": "Bengaluru"}
        self.genie_sign_in()
        generic_name = Interpretation(intent=GenieIntent(action="plan", dish_name="dessert", quantity=1))
        with patch("backend.app.gemini.interpret", AsyncMock(return_value=generic_name)):
            reply = self.genie_turn("A dessert under 150")
        self.assertEqual(reply["kind"], "preview", reply)
        self.assertEqual(reply["state"]["effective"]["dish_category"], "dessert")
        self.assertLess(reply["state"]["cart"]["total"], 150)
        for item in reply["state"]["cart"]["items"]:
            self.assertTrue(matches_category(self.d[item["dish_id"]], "dessert"))

    def test_unlisted_dish_explanation_does_not_replace_or_place_an_order(self):
        self.profile = {"diet": "nonveg", "allergens": [], "city": "Delhi"}
        self.genie_sign_in()
        intent = Interpretation(intent=GenieIntent(action="plan", dish_name="chicken biryani", quantity=2))
        with patch("backend.app.gemini.interpret", AsyncMock(return_value=intent)):
            reply = self.genie_turn("Chicken biryani for two")
        self.assertEqual(reply["availability"]["reason"], "not_listed")
        self.assertIn("Delhi", reply["message"])
        self.assertEqual(reply["state"]["cart"]["items"], [])
        self.assertIsNone(reply["approval_path"])
        self.assertIsNone(reply["order"])
        for alternative in reply["availability"]["alternatives"]:
            self.assertEqual(alternative["quantity"], 2)
            self.assertLessEqual(alternative["total"], 500)
            self.assertIn("biryani", alternative["name"].casefold())

    def test_unaffordable_dessert_explanation_preserves_the_price_cap(self):
        self.profile = {"diet": "veg", "allergens": ["tree_nut"], "city": "Bengaluru"}
        self.genie_sign_in()
        intent = Interpretation(intent=GenieIntent(action="plan", dish_name="dessert", quantity=1))
        with patch("backend.app.gemini.interpret", AsyncMock(return_value=intent)):
            reply = self.genie_turn("A dessert under 95")
        self.assertEqual(reply["availability"]["reason"], "over_budget")
        self.assertGreaterEqual(reply["availability"]["minimum_total"], 95)
        self.assertIn("above your", reply["message"])
        self.assertEqual(reply["state"]["ledger"]["version"], 0)
        self.assertEqual(reply["state"]["cart"]["items"], [])
        self.assertIsNone(reply["approval_path"])

    def test_selecting_first_alternative_preserves_limits_and_requires_approval(self):
        self.profile = {"diet": "nonveg", "allergens": ["tree_nut"], "city": "Bengaluru"}
        headers = self.genie_sign_in()
        earlier = self.repair("earlier-limits", headers=headers, patch={
            "diet": "veg", "max_total_price": 300, "max_eta_minutes": 45,
        })
        self.assertEqual(earlier.status_code, 200, earlier.text)
        intent = Interpretation(intent=GenieIntent(
            action="plan", dish_name="saffron puri", quantity=2, excluded_allergens=["peanut"],
        ))
        with patch("backend.app.gemini.interpret", AsyncMock(return_value=intent)) as interpret:
            offer = self.genie_turn("Two saffron puris, no peanuts")
            first = offer["availability"]["alternatives"][0]
            self.assertIn(f"1. 2 × {first['name']}", offer["message"])
            self.assertEqual(offer["state"]["cart"]["items"], [])
            self.assertIsNone(offer["approval_path"])
            self.assertEqual(self.genie_turn("option 99")["kind"], "clarify")
            self.assertEqual(self.genie_turn("yes")["kind"], "clarify")

            selected = self.genie_turn("The first one.")
            self.assertEqual(selected["kind"], "preview", selected)
            self.assertIsNone(selected["order"])
            state = selected["state"]
            self.assertEqual([(item["dish_id"], item["quantity"]) for item in state["cart"]["items"]], [
                (first["dish_id"], first["quantity"]),
            ])
            self.assertEqual(state["cart"]["total"], first["total"])
            self.assertLessEqual(state["cart"]["eta_minutes"], 45)
            self.assertEqual(state["effective"]["max_total_price"], 300)
            self.assertEqual(state["effective"]["max_eta_minutes"], 45)
            self.assertEqual(state["effective"]["diet"], "veg")
            self.assertEqual(state["effective"]["excluded_allergens"], ["peanut", "tree_nut"])
            for key in ("diet", "max_total_price", "max_eta_minutes"):
                self.assertEqual(state["ledger"]["sources"][key], "earlier-limits")

            blocked = self.genie_turn("yes")
            self.assertIsNone(blocked["order"])
            self.assertIn("browser approval", blocked["message"])
            self.assertEqual(blocked["state"], state)
            confirmation = selected["approval_path"].split("#")[1]
            approved = self.checkout("approve", {"confirmation_id": confirmation, "step": "approve_cart"})
            self.assertTrue(approved.json()["ready_to_place"], approved.text)
            order = self.genie_turn("yes")
            self.assertEqual(order["kind"], "ordered")
            self.assertEqual(order["order"]["items"], state["cart"]["items"])
            interpret.assert_awaited_once()

    def test_alternative_selection_rejects_changed_limits_and_unavailable_dish(self):
        intent = Interpretation(intent=GenieIntent(
            action="plan", dish_name="saffron puri", quantity=2, max_total_price=300, max_eta_minutes=45,
        ))
        for change in ("ledger", "restaurant"):
            with self.subTest(change=change), patch("backend.app.gemini.interpret", AsyncMock(return_value=intent)):
                headers = self.genie_sign_in()
                offer = self.genie_turn("Two saffron puris under 300 within 45 minutes")
                option = offer["availability"]["alternatives"][0]
                if change == "ledger":
                    updated = self.repair("new-limit", headers=headers, patch={"max_total_price": 200})
                    self.assertEqual(updated.status_code, 200, updated.text)
                    expected = self.constraint_state(headers)
                    reply = self.genie_turn("the first one")
                    self.assertIn("limits changed", reply["message"])
                else:
                    restaurant = self.r[self.d[option["dish_id"]]["restaurant_id"]]
                    expected = self.constraint_state(headers)
                    with patch.dict(restaurant, {"is_open": False}):
                        reply = self.genie_turn("the first one")
                    self.assertIn("No basket satisfies", reply["message"])
                self.assertEqual(reply["state"], expected)
                self.assertIsNone(reply["approval_path"])
                self.assertIsNone(reply["order"])

if __name__=="__main__":
    unittest.main()
