# Test results

## Live MCP Inspector on Render

Verified 21 December 2026 using MCP Inspector CLI 2.19.0 over Streamable HTTP at [the public `/mcp` endpoint](https://twiggy-genie-3y81.onrender.com/mcp). The run used a fresh Bengaluru evaluation profile with a ₹500 budget, a vegetarian diet, and peanut exclusion. [Judge instructions](../README.md#connect-an-mcp-client)

| Check | Live result |
| --- | --- |
| `tools/list` | 12 tools listed. All eight required tools published input and output schemas. |
| `search_restaurants`, `get_menu` | The search returned a matching dish under the ₹150 filter. The eligible menu contained the same dish, and the search response omitted restaurant descriptions. |
| `add_to_cart`, `view_cart`, `preview_order` | The saved cart matched the tool response. Adding a second serving updated the quantity. The fresh preview matched the edited cart total. |
| `place_order` | The earlier preview returned `STALE_CONFIRMATION` after the cart edit. The fresh confirmation placed a simulated order at the previewed total and emptied the cart. |
| `cancel_order`, `track_order` | The order was cancelled and tracking returned `CANCELLED`. |
| Checkout replay | After adding a dish to the next cart, replaying the consumed confirmation returned `INVALID_CONFIRMATION`. The new cart stayed intact and the original order remained cancelled. |

All tested tool responses validated against their published output schemas. The first attempt stopped on an Inspector connection timeout. The completed run retried two connection timeouts without a deployment change.

## Genie and Gemini

- The live Gemini 3.5 Flash-Lite smoke test asked one clarifying question, made a constrained cart, doubled the same item, swapped it for a less spicy item, and tracked the placed simulated order.
- The live run verified that diet, peanut exclusion, budget, and ETA survived both edits. Placement was rejected before browser approval and succeeded after approval and a new “yes.”
- The five Gemini calls reported 3,338 input tokens and 684 output tokens. The SDK retried one transient provider 503 and completed the run.
- All 29 regression tests passed on SQLite and PostgreSQL 17. Genie tests cover streamed tool events, browser approval, confirming numeric-limit changes, and recovery after a missing key.
- A separate browser run verified sign-in, streamed tool calls, live cart edits, checkout approval, placement of a ₹184 simulated order, and tracking from chat.
- The deployment image rebuilt successfully and passed local HTTPS checkout and MCP checks against PostgreSQL.

## Constraint ledger and cart repair

- All 26 tests passed on Windows with SQLite and with PostgreSQL 17 in Docker.
- Structured quantity and swap turns preserved the earlier diet, allergen exclusions, budget, ETA, and explicitly set quantities on untouched items. Infeasible edits left both versions unchanged, concurrent cart changes rejected stale repairs, and ledger-only edits invalidated earlier checkout previews.
- The CP-SAT results matched exhaustive enumeration on six small cases, including an infeasible edit.
- The rebuilt image passed local HTTPS checkout and the official MCP SDK smoke test. The MCP quantity edit preserved constraints from the preceding turn.

## Checkout and MCP

- All 16 regression tests passed on Windows with SQLite and with PostgreSQL 17 in Docker. The tests include browser-session approval, separate high-value approval, expiry, stale carts, concurrent placement, user isolation and budget enforcement.
- The Docker image built from a clean context using the official dataset. A local HTTPS deployment with PostgreSQL passed the health check, secure cookie checks, browser approval API checks and high-value placement through MCP.
- The official MCP Python SDK exercised all eight required tools and the cart edit tool over Streamable HTTP, validated their output schemas, and checked authentication, origin handling and confirmation replay.
- At this earlier local checkpoint, MCP Inspector 2.19.0 listed nine tools and called `view_cart` with a fresh evaluation token over Streamable HTTP.
- A browser walkthrough verified sign-in, cart review and both approval actions for a simulated ₹2,052 order.
- The subsequent public check is recorded above. The [README](../README.md#competition-evaluation-results) records the organizer-intent evaluations.

## Original checkpoint

Executed 21 December 2026 in Python 3.12.16 on Linux.
- Local API unit/integration suite: 10 tests passed (authentication, catalogue, allergy/diet, closed restaurant, budget rollback, confirmation required, replay/isolation, stale cart and high-value threshold).
- Real MCP Python SDK Streamable HTTP smoke test passed: initialize, list tools, authenticated search, add, preview, place, replay rejection, track.
- Not executed: 40 official natural-language intents, model latency/cost, optimizer comparison, Windows setup script, cloud deployment, external desktop client.
- First API test run exposed a one-shot MCP lifespan manager issue in the test harness. Fixed by starting TestClient lifecycle once and using a fresh database per test.
- Initial SDK smoke test hit the execution environment's SOCKS proxy dependency limitation; reran locally with proxy env variables removed for loopback only and passed.
