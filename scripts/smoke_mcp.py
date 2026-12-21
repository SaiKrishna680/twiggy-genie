"""Test the competition contract with the official MCP SDK over HTTP."""
import asyncio
import sys

import httpx
from jsonschema import validate
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main(base):
    profile={"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":1000}
    async with httpx.AsyncClient() as http:
        unauthenticated = await http.post(base + "/mcp", json={})
        assert unauthenticated.status_code == 401
        response=await http.post(base+"/api/eval/token",json=profile)
        response.raise_for_status()
        token=response.json()["token"]
        foreign_origin = await http.post(base + "/mcp", json={}, headers={
            "Authorization": "Bearer " + token,
            "Origin": "https://unconfigured.example.test",
        })
        assert foreign_origin.status_code == 403
    async with streamablehttp_client(base+"/mcp",headers={"Authorization":"Bearer "+token}) as (read,write,_):
        async with ClientSession(read,write) as session:
            await session.initialize()
            listed=await session.list_tools()
            tools = {tool.name: tool for tool in listed.tools}
            expected={"search_restaurants","get_menu","add_to_cart","view_cart","preview_order","place_order","track_order","cancel_order"}
            assert expected <= tools.keys(), tools.keys()
            assert all(tools[name].outputSchema for name in expected)
            assert {"get_constraint_ledger", "repair_cart"} <= tools.keys()

            async def call(name,args):
                outcome=await session.call_tool(name,args)
                assert not outcome.isError, outcome
                validate(outcome.structuredContent, tools[name].outputSchema)
                return outcome.structuredContent
            result=await call("search_restaurants",{"max_price":300})
            assert result["success"],result
            restaurant = result["data"][0]
            assert "description" not in restaurant
            dish=restaurant["matching_dishes"][0]["id"]
            menu = await call("get_menu", {"restaurant_id": restaurant["id"]})
            assert dish in {item["id"] for item in menu["data"]["dishes"]}
            assert (await call("add_to_cart",{"dish_id":dish}))["success"]
            assert (await call("update_cart_item", {"dish_id": dish, "quantity": 2}))["success"]
            assert (await call("view_cart", {}))["data"]["items"][0]["quantity"] == 2
            assert not (await call("place_order",{"confirmation_id":"invalid"}))["success"]
            preview=await call("preview_order",{})
            assert preview["success"],preview
            confirmation=preview["data"]["confirmation_id"]
            ordered=await call("place_order",{"confirmation_id":confirmation})
            assert ordered["success"],ordered
            assert not (await call("place_order",{"confirmation_id":confirmation}))["success"]
            order = {"order_id": ordered["data"]["order_id"]}
            assert (await call("track_order", order))["success"]
            assert (await call("cancel_order", order))["data"]["status"] == "CANCELLED"
            assert (await call("track_order", order))["data"]["status"] == "CANCELLED"
            print("PASS - MCP bearer and origin checks, eight required tools, cart edit, schemas and replay rejection.")

            affordable = (await call("search_restaurants", {"max_price": 150}))["data"][0]["matching_dishes"][0]
            assert (await call("add_to_cart", {"dish_id": affordable["id"]}))["success"]
            initial = (await call("get_constraint_ledger", {}))["data"]
            first_turn = await call("repair_cart", {"request": {
                "source_turn": "mcp-initial",
                "expected_cart_version": initial["cart"]["version"],
                "expected_ledger_version": initial["ledger"]["version"],
                "patch": {
                    "max_total_price": 300, "max_eta_minutes": affordable["eta_minutes"],
                    "diet": "veg", "excluded_allergens": ["peanuts"],
                },
            }})
            assert first_turn["success"], first_turn
            first = first_turn["data"]
            doubled = await call("repair_cart", {"request": {
                "source_turn": "mcp-make-it-two",
                "expected_cart_version": first["cart"]["version"],
                "expected_ledger_version": first["ledger"]["version"],
                "edit": {"action": "set_quantity", "quantity": 2},
            }})
            assert doubled["success"], doubled
            second = doubled["data"]
            assert second["changes"] == [{"dish_id": affordable["id"], "before": 1, "after": 2}]
            assert second["cart"]["total"] <= 300
            assert second["cart"]["eta_minutes"] <= affordable["eta_minutes"]
            assert second["effective"]["excluded_allergens"] == ["peanut"]
            assert second["ledger"]["sources"]["max_total_price"] == "mcp-initial"
            print("PASS - MCP cart repair increased quantity and retained the earlier price, ETA, diet and allergen constraints.")
if __name__=="__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv)>1 else "http://127.0.0.1:8000"))
