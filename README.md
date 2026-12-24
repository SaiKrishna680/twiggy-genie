# Twiggy Genie — foundation checkpoint

Competition: India AI Open, AI Engineer Build, Round 2. This checkpoint was created on 21 December 2026. It is **not** a submission-ready implementation.

## Run on Windows
Extract the archive into D:\TwiggyGenie. Open a PowerShell terminal in that directory.
Run `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1` (process-only execution policy), then:
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```
Open http://127.0.0.1:8000/docs for REST API documentation. In another terminal:
```powershell
.\.venv\Scripts\python.exe scripts/smoke_mcp.py
```

## Test MCP bearer token
POST /api/eval/token with `{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}`. Use the returned token as Authorization: Bearer TOKEN for /mcp. The smoke script exercises the official Python MCP SDK with Streamable HTTP. For a Windows PowerShell manual call:
```powershell
$profile = @{diet="veg";allergens=@("peanut");city="Bengaluru";budget=500} | ConvertTo-Json
$token = (Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/eval/token" -Method Post -ContentType "application/json" -Body $profile).token
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/cart" -Headers @{Authorization="Bearer $token"}
```

## Implemented
- Official original catalogue files, reproducible downloader and data audit.
- Typed profile, safe structured catalogue projection, city/food/diet/allergen/price/rating/ETA filters.
- Local transactional SQLite Commerce API with signup, login, per-user opaque bearer tokens, cart updates, order preview, order placement, cancellation and simulated status progression.
- All eight named MCP tools and update_cart_item, using the same local commerce functions.
- Confirmation IDs expire after five minutes, bind to cart version and snapshot, are consumed transactionally, and cannot be reused or used by another user.
- Ten local API tests and a real MCP SDK smoke test passed.

## Limitations / next steps
- SQLite is local-only, not the finalized Neon PostgreSQL deployment. No Gemini/Neon credentials have been configured. The database schema and migrations must be ported.
- MCP generic clients supply approval assertions; the server cannot independently establish that an external client obtained actual human consent. Genie must capture approval on an authenticated human-facing surface, and high-value checkout needs trusted approval capture, not merely the current client boolean.
- Default budget override is a client assertion pending trusted approval UI. A user-specific request ledger and per-request ETA/budget constraints are not implemented yet.
- Restaurant open/closed uses dataset is_open flag, not dynamic open-hours scheduling. ETA uses simulated city centre or supplied coordinates and 24 km/h straight-line travel assumption. Order status advances every ten seconds for local demonstration.
- No real payments, no real food orders, no live deployment, no security guarantee about actual ingredients or cross-contamination.
- No LLM agent, UI, OR-Tools optimizer or official intent eval results yet. The tools use a typed result envelope with dictionary data; concrete per-tool output models remain to be completed.
- Rate limiting, protected account editing, OAuth compatibility, broader testing and deployment host allowlisting remain.
- GitHub remote not configured; create a new public repository after review and push. Do not commit .env or raw data unless redistribution terms are confirmed.

## Dataset findings
See docs/DATASET_AUDIT.json and docs/FOUNDATION.md. Official IDs preserved. No synthetic substitution. Dataset descriptions are omitted from tool responses, not trusted as instructions.
