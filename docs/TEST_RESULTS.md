# Checkpoint test results
Executed 21 December 2026 in Python 3.12.16 on Linux.
- Local API unit/integration suite: 10 tests passed (authentication, catalogue, allergy/diet, closed restaurant, budget rollback, confirmation required, replay/isolation, stale cart and high-value threshold).
- Real MCP Python SDK Streamable HTTP smoke test passed: initialize, list tools, authenticated search, add, preview, place, replay rejection, track.
- Not executed: 40 official natural-language intents, model latency/cost, optimizer comparison, Windows setup script, cloud deployment, external desktop client.
- First API test run exposed a one-shot MCP lifespan manager issue in the test harness. Fixed by starting TestClient lifecycle once and using a fresh database per test.
- Initial SDK smoke test hit the execution environment's SOCKS proxy dependency limitation; reran locally with proxy env variables removed for loopback only and passed.
