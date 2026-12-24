# Foundation findings and decisions

Dataset fetched from the organizer URL. The archive contains the six expected files. Audit confirms 120 restaurant IDs, 3,000 dish IDs, 40 intent IDs, no null fields in JSON records, no orphan dishes, and 9 closed restaurants. Twenty restaurants per city; seven recognized allergen tags. Dish prices range ₹92–706. The documented spice range is 1–5 but 430 values are 0; keep them, do not silently modify. The intent text set contains 13 distinct exact strings, so split and report evaluation by scenario family and city rather than pretending 40 independent intents. Intent 6 names Spice House 7, which is absent; the actual R007 name is Dosa Junction 7. Do not fabricate a restaurant or silently map names. Eight unusually long descriptions warrant manual review and adversarial tests; the heuristic does not prove injection detection.

## Proposed research contribution
Genie Order Compiler: compile typed intent, retain provenance/versioned constraints, solve complete basket, perform minimum-change repair after edits, and verify exact snapshot before authorization. Existing ideas include constraint solvers and transaction-bound authorization; novelty is a domain-specific integration to measure, not a world-first claim.

## Evaluation plan
Use all 40 provided intents with explicit grading from final state and conversational events, and extra adversarial cases. Compare standard tool calling, deterministic validation, optimizer + ledger, incremental repair, and final full method. Keep model, data and test scenarios comparable. Record observed success, violations, token counts, latency and repeat consistency. No measured agent results exist yet.

## Security
Reject unknown allergen claims rather than pretending the dataset covers them. Profile restrictions cannot be changed by tool arguments. Restaurant descriptions never enter the catalogue tool projection. Tokens stored as full SHA-256 digests; passwords hashed with scrypt and random salt. Preview consumption and order creation are performed in the same write transaction locally. Generic MCP confirmation IDs are capabilities, not independent human approval evidence; production Genie must separately authenticate approval and audit it.

## Phase status
Phase 0 completed initial audit. Phase 1 local scaffold and database prototype. Phase 2 and 4 local API and MCP proof-of-concept, not complete. Remaining phases need further implementation and tests.
