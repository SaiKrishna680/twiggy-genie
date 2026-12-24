"""Real MCP SDK integration smoke test against a running local server."""
import asyncio
import sys
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main(base):
    profile={"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":1000}
    async with httpx.AsyncClient() as http:
        response=await http.post(base+"/api/eval/token",json=profile)
        response.raise_for_status()
        token=response.json()["token"]
    async with streamablehttp_client(base+"/mcp",headers={"Authorization":"Bearer "+token}) as (read,write,_):
        async with ClientSession(read,write) as session:
            await session.initialize()
            listed=await session.list_tools()
            names={t.name for t in listed.tools}
            expected={"search_restaurants","get_menu","add_to_cart","view_cart","preview_order","place_order","track_order","cancel_order"}
            assert expected <= names, names
            async def call(name,args):
                outcome=await session.call_tool(name,args)
                assert not outcome.isError, outcome
                return outcome.structuredContent
            result=await call("search_restaurants",{"max_price":300})
            assert result["success"],result
            dish=result["data"][0]["matching_dishes"][0]["id"]
            assert (await call("add_to_cart",{"dish_id":dish}))["success"]
            assert not (await call("place_order",{"confirmation_id":"invalid"}))["success"]
            preview=await call("preview_order",{})
            assert preview["success"],preview
            confirmation=preview["data"]["confirmation_id"]
            ordered=await call("place_order",{"confirmation_id":confirmation})
            assert ordered["success"],ordered
            assert not (await call("place_order",{"confirmation_id":confirmation}))["success"]
            assert (await call("track_order",{"order_id":ordered["data"]["order_id"]}))["success"]
            print("PASS: MCP initialize, tools/list, authenticated search, add, preview, place, replay rejection, track.")
if __name__=="__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv)>1 else "http://127.0.0.1:8000"))
