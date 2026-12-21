# Twiggy Genie architecture

```mermaid
flowchart LR
    Client[External MCP client] -->|Bearer token / Streamable HTTP| MCP[FastMCP tools]
    Chat[Genie web chat] --> Genie[Genie controller]
    Genie -->|Structured intent| Gemini[Gemini API]
    Genie -->|Same MCP tools| MCP
    Browser[Signed-in checkout page] -->|Same-origin session| Approval[Checkout review and approval API]
    MCP --> Commerce[Commerce service]
    Approval --> Commerce
    Commerce --> Repair[CP-SAT cart repair]
    Commerce --> Catalogue[Official catalogue]
    Commerce --> DB[(PostgreSQL or local SQLite)]
```

## Data and transactions

- Each user owns one versioned cart, cart items, confirmations and simulated orders. Bearer tokens and browser sessions have separate stores and expiries.
- The catalogue retains the official IDs. Restaurant descriptions stay outside the MCP and REST restaurant responses. Delivery ETA combines the dataset preparation time and simulated travel time.
- A preview stores the exact cart snapshot, its version, the active ledger revision and expiry. A related row records the first browser approval and, for orders above ₹2,000, the second approval. A cart or ledger edit makes prior previews stale.
- PostgreSQL uses a per-user cart row lock for preview, edits, approvals and placement. SQLite uses a write transaction. Order creation and single-use confirmation consumption commit together. A concurrent placement for the same cart cannot create a second order.

## Checkout trust

The external MCP contract uses bearer authentication so judge automation can create a fresh profile and call the required tools. For an ordinary external-client order, the client is responsible for obtaining user approval. The confirmation ID establishes which cart was previewed. The server can independently require and verify browser approval on higher-value checkouts and on previews that request browser approval.

The browser reviews and approves through a separate session issued by account sign-in. The approval endpoint checks the origin, current cart version and required step. Provider secrets belong in deployment configuration. FastAPI and MCP share the same commerce operations and budget, diet, allergy and closure checks.

## Genie Order Compiler

The constraint ledger keeps an append-only record per user's active cart. Each revision stores the explicitly supplied limits and their source turns. Search, menu, cart mutations and checkout use the effective constraints. An order records its ledger version and clears the active order-specific constraints for the next cart.

Repair minimizes `sum(abs(new_quantity[dish] - old_quantity[dish]))` across dish IDs. The integer model enforces the effective budget, arrival limit, availability, diet, allergens, the exact basket size, and previously set quantities on untouched items. Ties favor lower cuisine and spice preference penalties, then lower total price. The service uses a three-second solver budget and commits a new basket only when it establishes optimality. [OR-Tools CP-SAT documentation](https://developers.google.com/optimization/cp/cp_solver)

The service reads the current versions under a cart lock, solves outside the write transaction, then checks both versions again while holding the write lock. The item changes and ledger revision commit together. Checkout revalidates the resulting basket and binds confirmation to its ledger revision.

## Genie conversation

Gemini interprets the latest message using recent conversation turns, the current dish lines and effective constraints. It returns validated JSON. The request excludes delivery addresses from the cart projection, bearer tokens, and confirmation IDs. The model has no placement action or tool credentials. [Gemini structured output](https://ai.google.dev/gemini-api/docs/structured-output)

The controller acquires a bounded per-user turn lease, issues a short-lived MCP bearer for that account, and connects to the same Streamable HTTP endpoint used by external assistants. It applies structured turns through `repair_cart` and requires an explicit response before relaxing a prior price or ETA limit. The conversation stores recent messages, pending approvals and the most recent order ID.

The controller always requests a browser-approved preview. A separate, exact confirmation message can attempt placement only for the current preview, and commerce still checks that browser approval was recorded. The chat streams tool completion events and a final response. The live cart reflects the server's versioned basket.
