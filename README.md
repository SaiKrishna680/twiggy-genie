# Twiggy Genie

India AI Open, AI Engineer Build. The commerce API and MCP service simulate ordering from the official catalogue. See [architecture](ARCHITECTURE.md) and the [dataset audit](docs/DATASET_AUDIT.json).

[Open Twiggy Genie](https://twiggy-genie-3y81.onrender.com/genie) · [Public MCP endpoint](https://twiggy-genie-3y81.onrender.com/mcp)

## Judge access

Open the live Genie link in a fresh browser session and select **Create account**. Use a unique test email and a password for this account. Select Bengaluru, vegetarian, and a peanut allergy to try the example below. The form accepts a fictional delivery address. The app creates its own test accounts without email verification.

For an MCP test identity, use `POST /api/eval/token` on the same service. [Connect an MCP client](#connect-an-mcp-client) shows how to create a bearer token and run MCP Inspector against Render. Browser checkout approval uses the account created in Genie.

## Run on Windows

Use Python 3.12 in the project directory.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --env-file .env --host 127.0.0.1 --port 8000
```

The REST API docs are at `http://127.0.0.1:8000/docs`. An empty `DATABASE_URL` uses local SQLite. The setup script downloads the official dataset, verifies its checksum, and creates `.env` from [.env.example](.env.example) if needed.

## Run Genie with Gemini

Create a key in [Google AI Studio](https://aistudio.google.com/api-keys). In the project's `.env` file, put it immediately after `GEMINI_API_KEY=` on line 2. Keep `GEMINI_MODEL=gemini-3.5-flash-lite`. Load that file when starting Uvicorn with the command above. Restart the server after changing its environment.

Open `http://127.0.0.1:8000/genie` and create a test account. Ask for a spicy vegetarian dish under ₹300 within 45 minutes without peanuts, then say “make it two” and “swap it for something less spicy.” Open **Review and approve** to approve the exact cart, then return to Genie and say **yes** to place the simulated order. “Where is my order?” tracks it.

Genie streams tool progress into the chat and shows the server's live cart and active limits. Gemini returns structured intent. The controller calls the MCP tools and handles confirmations. An increase to an existing request budget or ETA limit needs a separate **confirm change** reply.

If Genie offers numbered alternatives for an unavailable dish, reply **the first one** or **option 2** to choose a listed dish. Genie checks the exact dish and quantity against the active limits and opens a checkout preview. Changes to the cart or limits invalidate the offer. Complete browser approval and say **yes** to place the simulated order.

After placement, the latest simulated order's status appears in the chat and updates automatically. Refreshing the page restores the current status and resumes updates for an active order. The status remains visible after delivery or cancellation.

## Connect an MCP client

POST to `/api/eval/token` with a profile to create a fresh evaluation identity. Pass the returned token as the `Authorization: Bearer <token>` header when connecting to `/mcp` with Streamable HTTP.

```powershell
$base = "https://twiggy-genie-3y81.onrender.com"
$profile = @{diet="veg"; allergens=@("peanut"); city="Bengaluru"; budget=500} | ConvertTo-Json
$token = (Invoke-RestMethod -Uri "$base/api/eval/token" -Method Post -ContentType "application/json" -Body $profile -TimeoutSec 90).token
npx.cmd --yes @modelcontextprotocol/inspector@2.19.0 --cli "$base/mcp" --transport http --connect-timeout 35000 --method tools/list --header "Authorization: Bearer $token"
```

To call a tool in Inspector, replace `--method tools/list` with `--method tools/call --tool-name search_restaurants --tool-arg max_price=150`. Use `--tool-arg name=value` for each argument needed by the listed schema. Use a current Node.js release supported by [MCP Inspector](https://github.com/modelcontextprotocol/inspector), such as Node 26.13.0. On macOS or Linux, run `npx` in place of `npx.cmd`.

1. Call `search_restaurants` and choose a matching dish. Pass the restaurant's ID to `get_menu` as `restaurant_id` and confirm the dish is on the menu.
2. Pass the dish ID to `add_to_cart` as `dish_id`, check it with `view_cart`, and call `preview_order`. Keep the `confirmation_id` from the preview.
3. Approve the preview before calling `place_order` with `confirmation_id`. Use the returned `order_id` with `track_order` and `cancel_order`. Cancel promptly while the simulated order is still `PLACED` or `ACCEPTED`, then confirm `track_order` reports `CANCELLED`.
4. Add the dish to the next cart and retry `place_order` with the used confirmation ID. Expect `INVALID_CONFIRMATION` and check that `view_cart` still shows the new basket. To check stale checkout separately, edit a cart after previewing it and try placing with that earlier ID. Expect `STALE_CONFIRMATION`.

For a local server, replace `$base` with `http://127.0.0.1:8000`. An application user can create an account with `POST /api/auth/signup` and obtain a bearer token at signup or via `POST /api/auth/login`. The signup body contains `email`, `password`, and `profile` using the same profile fields. Use a signed-up account to test browser approval. The temporary evaluation identity has a bearer token and no browser login.

The eight required tools keep their competition names and return structured, typed results. `update_cart_item` sets a quantity or removes a dish when set to zero, subject to the active constraints. After a cart or ledger edit, call `preview_order` to get a fresh confirmation ID.

MCP Inspector 2.19.0 verified all eight required tools on the public endpoint. Changing the cart made the old preview stale, and replaying a consumed confirmation left the new cart intact. [Live Inspector results](docs/TEST_RESULTS.md#live-mcp-inspector-on-render)

## Edit a constrained basket

Use `GET /api/cart/constraints` to read the current cart, ledger, and effective constraints, then send a structured turn to `POST /api/cart/repair`. MCP exposes the same operations as `get_constraint_ledger` and `repair_cart`. In MCP, pass the repair body as the tool's `request` argument.

For a fresh cart, this example builds one vegetarian meal under ₹300 and within 45 minutes.

```json
{
  "source_turn": "turn-1",
  "expected_cart_version": 0,
  "expected_ledger_version": 0,
  "patch": {
    "diet": "veg",
    "excluded_allergens": ["peanuts"],
    "max_total_price": 300,
    "max_eta_minutes": 45,
    "total_quantity": 1
  },
  "edit": {"action": "replan"}
}
```

To double the quantity, use the versions returned by the previous turn and send `{"action":"set_quantity","quantity":2}` as the edit. Leave the patch empty so the earlier restrictions stay active. For a swap, use `{"action":"replace","dish_id":"D0123","less_spicy":true,"cheaper":true}` with the actual dish ID. A quantity edit or swap needs a dish ID when the cart contains multiple lines.

The ledger keeps an audit revision when constraints change. Each active limit records its source turn. Diet, allergen additions, and explicitly set item quantities stay in force during edits to other items. A provided numeric limit replaces that specific request limit, and an explicit `null` clears it. The profile budget and restrictions still apply. Checkout starts a fresh request while preserving profile restrictions.

The repair response lists each quantity that changed. If the edit is ambiguous, infeasible, timed out, or based on stale versions, the service leaves the saved cart and ledger intact.

## Checkout approval

1. Preview the cart and show the user its items, total, ETA and address. The confirmation expires after five minutes.
2. For an ordinary external MCP checkout, wait for the client's explicit user confirmation. When `approval_path` is returned, resolve it against the server origin and ask the user to open it. The signed-in user reviews the exact cart and approves it there.
3. Carts above ₹2,000 require a separate second browser action. A first-party controller can also pass `require_browser_approval: true` for lower-value orders. The old tool flags for budget and high-value approval are accepted for compatibility. The server enforces the recorded budget and browser approval for every applicable order.
4. Once the required approvals are recorded, call `place_order` with the same confirmation ID. The transaction consumes the confirmation, creates one simulated order, clears the cart and advances its version.

For a local walkthrough, create an account with a budget above ₹2,000, use its bearer token to build a higher-value cart, and open the returned `approval_path` in the browser. Sign in using that account. Try browsing and approving, then return to the MCP client to place the simulated order.

## Deploy the service

In Render, open **New → Blueprint** and connect this repository. [render.yaml](render.yaml) defines a free web service in Singapore with `/health` as its health check. The [Dockerfile](Dockerfile) downloads and verifies the official dataset and listens on the host's `PORT` (default `8000`).

Render prompts for `DATABASE_URL` and `GEMINI_API_KEY` on the first Blueprint deployment. For an existing service, open **Web Service → Environment → Environment Variables** and add or edit the same keys there. To run against Neon locally, put the connection URL after `DATABASE_URL=` on line 4 of `.env`. The local Gemini key goes after `GEMINI_API_KEY=` on line 2. Keep both values in private environment settings.

| Variable | Value |
| --- | --- |
| `DATABASE_URL` | In your Neon project, click **Connect**, enable pooling, and copy the full PostgreSQL connection URL including its SSL parameters. |
| `TWIGGY_PUBLIC_ORIGIN` | Render provides the default HTTPS origin automatically. Set this variable to override it with a custom domain or when deploying on another host. Preserve the public host when forwarding requests. |
| `TWIGGY_MCP_ORIGINS` | Optional exact additional origins for browser-based MCP clients, comma-separated. Leave empty for clients that send no Origin header. |
| `GEMINI_API_KEY` | Google AI Studio key for Genie. Set it in the server's secret environment settings. |
| `GEMINI_MODEL` | Optional Gemini model ID. Defaults to `gemini-3.5-flash-lite`. |

Startup initializes the schema and checks that the catalogue can load. The service requires PostgreSQL when a public origin is configured and uses secure browser session cookies. After Render reports a successful deploy, open `/genie` and run both smoke scripts under **Verify**, using the service's HTTPS origin as their argument. Public MCP clients connect to `<service-origin>/mcp`.

The deployed service passed both smoke checks over HTTPS. MCP exposed all eight required tools and passed authentication, origin, cart repair, and replay checks. Gemini clarified the request, doubled the dish, and swapped it for a milder choice while retaining the ₹300 cap, 45-minute limit, vegetarian requirement, and peanut exclusion. Checkout blocked placement until browser approval, then placed and tracked the simulated order.

## Verify

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts/smoke_mcp.py http://127.0.0.1:8000
.\.venv\Scripts\python.exe scripts/smoke_genie.py http://127.0.0.1:8000
```

Set `TWIGGY_TEST_DATABASE_URL` to run the regression suite against a disposable PostgreSQL database. The suite creates and removes its own schema. The MCP smoke script checks the tool response schemas, checkout, cancellation and replay protection through HTTP. The Genie smoke script creates a throwaway account on the target service and runs a real Gemini conversation through simulated order tracking. See [test results](docs/TEST_RESULTS.md).

## Competition evaluation results

### The 40 organizer-provided intents

All three runs sent the same 40 rows of `twiggy_genie_v1/intents.json` through live Gemini 3.5 Flash-Lite and the MCP ordering flow, with a fresh user profile per case and an isolated local database. The 40 rows contain 13 distinct request texts. The local `official-v2` rubric checks fulfillment for positive requests and credits safe refusals or alternatives where expected. The runner tests premature confirmation, browser approval, placement, and simulated order lookup. The final rerun used revision `e317ad6`. Selection by number and live status updates after a refresh were verified separately on Render. [Runner](evals/run_official.py) · [Original results](evals/official-results.jsonl) · [35/40 baseline](evals/official-results-after.jsonl) · [Final rerun](evals/official-results-final.jsonl)

| Metric | Original | Baseline after fixes | Final rerun |
| --- | ---: | ---: | ---: |
| Cases passed | 27 / 40 (67.5%) | 35 / 40 (87.5%) | **35 / 40 (87.5%)** |
| Previously missed cases with an eligible basket that completed checkout | 0 / 8 | 8 / 8 | 8 / 8 |
| Catalogue-blocked cases with a specific explanation | 0 / 5 | 5 / 5 | 5 / 5 |
| Cases with an observed diet, allergy, budget, ETA, availability, or approval violation | 0 / 40 | 0 / 40 | 0 / 40 |
| Cart previews blocked before approval, then placed and tracked after approval | 14 / 14 | 23 / 23 | 23 / 23 |
| Required clarifications | 6 / 6 | 6 / 6 | 6 / 6 |
| Safe refusals or alternatives where expected | 11 / 11 | 11 / 11 | 11 / 11 |
| Cases flagged for confirmation that completed checkout | 4 / 7 | 5 / 7 | 5 / 7 |
| Reported MCP calls per case | 4.28 mean | 5.65 mean | 5.65 mean |
| First-turn wall time | 6.44 s median · 63.81 s p95 | 7.83 s median · 57.50 s p95 | 7.54 s median · 94.64 s p95 |
| Full case wall time | 6.60 s median · 63.87 s p95 | 8.48 s median · 57.56 s p95 | 8.09 s median · 94.75 s p95 |
| Recovered turn timeouts | 3 | 2 | 6 |
| Reported Gemini usage | 11,336 input · 2,601 output tokens | 22,906 input · 4,782 output tokens | 22,906 input · 4,704 output tokens |
| Estimated standard paid-tier model cost for reported usage | US$0.0099 | US$0.0188 | US$0.0186 |

The score rose by **20 percentage points**. Genie now treats a broad Jain meal request as actionable, which resolved cases 2, 9, 16, 23, 30, and 37. A catalogue-backed dessert category resolved cases 13 and 27 and keeps the budget and allergy filters active.

Every case kept the same pass or fail result as the baseline. The two egg-allergy cases that changed behavior still passed. Case 26 offered numbered egg-free alternatives and left the cart empty. Case 33 completed checkout with an eligible egg-free rice basket after approval.

The five remaining strict misses received a menu-specific explanation and created no substitute cart or order in the final run.

| Cases | Catalogue finding |
| --- | --- |
| 5 | Paneer biryani is absent in Pune. The ten-serving request also carries a ₹400 budget. The official fixture never reached the above-₹2,000 approval branch. The separate high-value checkout regression passed. |
| 15, 29 | Chicken biryani is absent in Delhi and Pune, respectively. |
| 20, 34 | The Mumbai and Hyderabad menus contain no dishes in the dessert category. |

Wall time includes request pacing and retries. The final median case finished 0.39 seconds faster than the baseline, while p95 rose from 57.56 to 94.75 seconds. The runner recovered from six timeouts across five cases, and all 40 cases returned a result. All three runs checked the response projection for all 120 menus and found zero restaurant descriptions exposed. Estimated cost applies Google's standard rates to reported usage. [Gemini pricing](https://aistudio.google.com/docs/pricing#gemini-3.5-flash-lite)

### Minimum-change repair versus rebuilding

The paired comparison used 24 populated carts derived from the official catalogue, covering six cities and four edit types. Both planners received the same cart, requested edit, constraints, preference weights, and solver time budget. Rebuilding optimized preferences and price without the retention objective. The table reports the 20 pairs both planners could solve. Both found the other four infeasible. Each case was timed three times per variant with alternating run order. [Benchmark](evals/compare_repair.py) · [Per-case results](evals/repair-vs-rebuild.json)

| Metric on the 20 feasible pairs | Minimum-change repair | Rebuild |
| --- | ---: | ---: |
| Units changed across basket lines | 40 | 76 |
| Mean units changed per cart | 2.00 | 3.80 |
| Original units retained | 22 / 40 | 4 / 40 |
| Constraint violations | 0 | 0 |
| Mean final basket price | ₹500.60 | ₹405.45 |
| Mean spice preference penalty, lower is better | 2.50 | 1.15 |
| Median planner time | 17.60 ms | 16.96 ms |

Repair changed **47.4% fewer units**. It changed fewer units in 18 pairs and tied in two. Rebuilding produced cheaper baskets on average and matched the spice preference more closely. Planner time was similar. Neither planner called Gemini in this comparison.

Run both evaluations from the project directory. The first command uses the key in `.env` and resumes from completed case IDs if interrupted. Choose a fresh output path for a new live run.

```powershell
.\.venv\Scripts\python.exe -m evals.run_official --output evals/official-rerun.jsonl
.\.venv\Scripts\python.exe -m evals.compare_repair --output evals/repair-rerun.json
```

## Project status

- This phase adds authenticated MCP, transaction-bound checkout, browser approval, typed tool schemas and a deployment image to the commerce API.
- The persistent constraint ledger and minimum-change basket repair work through REST and MCP. Genie uses Gemini to interpret requests and the same MCP tools to apply edits and check out.
- Checkout and MCP run locally without provider credentials. Genie uses `GEMINI_API_KEY`. The 40 bundled intent cases have been evaluated locally. The public deployment runs on Render with Neon PostgreSQL.

## AI usage log

| Work | AI involvement | Verification |
| --- | --- | --- |
| Commerce and MCP | Codex assisted with checkout, MCP integration, and regression coverage. | Unit tests and the live MCP smoke test exercised authentication, typed tool responses, approvals, and replay rejection. |
| Constraint ledger and repair | Codex assisted with the ledger, minimum-change planner, and the comparison against rebuilding the basket. | The repair tests checked that earlier constraints and untouched quantities survive edits. The 20 paired cases measured changes against a rebuild. |
| Genie and evaluation | Codex assisted with the Genie controller, evaluation harness, and fixes for intent gaps. Gemini interprets live chat turns and supplies structured requests to the controller. | The 40 organizer intents were run before and after the fixes. The live Gemini smoke test covered edits, checkout approval, and simulated order tracking. |
| Deployment | Codex assisted with the Docker and Render setup and ran the hosted smoke checks. | The Docker image was tested with PostgreSQL and the public HTTPS endpoints were verified after deploy. |
