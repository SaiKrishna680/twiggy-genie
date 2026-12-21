"""Exercise real Gemini, Genie, MCP and browser-authorized checkout with a throwaway account."""

import argparse
import secrets
import uuid

import httpx


def run(base):
    origin = {"Origin": base}
    account = {"email": f"genie-smoke-{uuid.uuid4().hex}@example.test", "password": secrets.token_urlsafe(20)}
    profile = {"diet": "veg", "city": "Bengaluru", "budget": 500, "allergens": ["peanut"]}
    with httpx.Client(base_url=base, timeout=55) as client:
        signup = client.post("/api/auth/signup", json={**account, "profile": profile}, headers=origin)
        signup.raise_for_status()
        auth = {"Authorization": f"Bearer {signup.json()['token']}"}
        token_counts = []

        def say(message):
            response = client.post("/api/genie/chat", headers=origin, json={"message": message})
            if response.is_error:
                failure = response.json()
                raise SystemExit(f"Genie returned {failure.get('error')}: {failure.get('message')}")
            body = response.json()
            if body["usage"]:
                token_counts.append(body["usage"])
            return body

        def spice(item):
            response = client.get(f"/api/restaurants/{item['restaurant_id']}/menu", headers=auth)
            response.raise_for_status()
            return next(dish["spice_level"] for dish in response.json()["dishes"] if dish["id"] == item["dish_id"])

        clarification = say("Order something nice.")
        assert clarification["kind"] == "clarify" and clarification["message"].count("?") == 1, clarification
        original = say("One spicy vegetarian dish under 300 rupees, within 45 minutes, no peanuts.")
        assert original["kind"] == "preview", original["message"]
        first = original["state"]["cart"]["items"][0]
        first_spice = spice(first)
        doubled = say("Make it two.")
        assert doubled["kind"] == "preview", doubled["message"]
        assert doubled["state"]["cart"]["items"][0]["dish_id"] == first["dish_id"]
        assert doubled["state"]["cart"]["items"][0]["quantity"] == 2
        swapped = say("Swap it for something less spicy.")
        assert swapped["kind"] == "preview", swapped["message"]
        second = swapped["state"]["cart"]["items"][0]
        assert second["quantity"] == 2 and spice(second) < first_spice
        cart = swapped["state"]["cart"]
        constraints = swapped["state"]["effective"]
        assert cart["total"] <= 300 and cart["eta_minutes"] <= 45
        assert constraints["diet"] == "veg" and "peanut" in constraints["excluded_allergens"]
        assert swapped["state"]["ledger"]["sources"]["max_total_price"] == original["state"]["ledger"]["sources"]["max_total_price"]
        blocked = say("yes")
        assert blocked["kind"] == "preview" and blocked["order"] is None
        confirmation = swapped["approval_path"].split("#")[1]
        approval = client.post("/api/checkout/approve", headers=origin, json={
            "confirmation_id": confirmation, "step": "approve_cart",
        })
        approval.raise_for_status()
        assert approval.json()["ready_to_place"]
        placed = say("yes")
        assert placed["kind"] == "ordered" and placed["order"]["total"] == cart["total"]
        assert placed["state"]["cart"]["items"] == []
        tracking = say("Where is my order?")
        assert tracking["kind"] == "tracking" and tracking["order"]["order_id"] == placed["order"]["order_id"]
        assert len(token_counts) == 5 and sum(usage["input_tokens"] for usage in token_counts) > 0
        print("PASS - Live Gemini clarified, built a cart, doubled it, swapped for less spice, and tracked the simulated order.")
        print("PASS - Earlier constraints survived both edits. Checkout refused placement before browser approval.")
        print(f"Observed tokens: {sum(x['input_tokens'] for x in token_counts)} input, "
              f"{sum(x['output_tokens'] for x in token_counts)} output.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", nargs="?", default="http://127.0.0.1:8000")
    run(parser.parse_args().base.rstrip("/"))
