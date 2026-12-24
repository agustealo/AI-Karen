# KUX-07 — authenticated browser acceptance receipt

Date: 2026-12-23 (local stack). Revision under test: `d83f8695c` (current main;
KUX-03 history fix and CAL-07A provider authorization included). PRODUCTION_HOLD
unchanged. Method: the operator's vault login at `http://127.0.0.1:8010` (host
relay to the web container), signed in as the ordinary workspace owner; real
Chromium session, viewport 1440x900 desktop and 390x844 mobile. Screenshots
reviewed inline during the session; the session's final capture is saved at
`~/.hermes/cache/browser-use/workspace/<session>/evidence/final_state.png`.

## Runtime prerequisite

Hermes was restored and verified before the journey: `karen-hermes-api` healthy,
`Provider registry startup sync: hermes_proxy`, and an ordinary (non-admin)
principal received `fallback_level=0`, `degraded=false` from `hermes_proxy` /
`deepseek/deepseek-v4.1-flash`. Web->API connectivity restored (container DNS
alias `api` resolves; earlier `ENOTFOUND` entries were from before the API was
back).

## Results

| Case | Result | Evidence |
|---|---|---|
| Vault sign-in, workspace loads | PASS | `/login` -> `/dashboard`, signed-in shell |
| Chat reply through Hermes | PASS | sent "Reply with exactly: BROWSER_ACCEPT_OK"; reply `BROWSER_ACCEPT_OK`; right panel: REPORTED EXECUTOR `hermes_proxy` / `deepseek/deepseek-v4.1-flash-1214:tee`, REQUESTED ROUTING `hermes_proxy`, "degradation not reported", chip `remote_api` |
| KUX-01 panel opens/closes | PASS | "Hide" collapses to a "Context" edge handle; the handle re-opens the panel |
| KUX-01 visibility persists reload | FAIL | hidden panel re-opens after reload; no visibility key in `localStorage` (keys: active_session_id, tokens, user_data only) |
| KUX-02 rename | PASS | "Rename conversation" -> "Conversation title" -> `KUX-07 browser acceptance`; header and finder updated; survives reload |
| KUX-02 delete | PASS | "Delete conversation" -> confirmation "Delete this conversation and its saved messages? This cannot be undone." -> "Confirm delete"; conversation removed from the finder |
| KUX-03 restore after reload | PASS | full page reload restored messages, reply and the response-context panel |
| KUX-04 cross-model continuation | PASS | same conversation continued on `qwen2.5-coder:1.5b` (reply `LOCAL_CONTINUATION_OK`); panel reports executor `ollama-local` / `qwen2.5-coder:1.5b`; earlier turn's Hermes provenance retained |
| KUX-05 generated titles | FAIL | conversations persist as "New Conversation"; finder shows raw first-message prefixes ("Whats the latest new in Cuba", "Execute the following saved task definit..."); no generated title for a new conversation |
| Mobile 390px layout | PARTIAL | sidebar collapses to icons; context panel collapses to an in-flow bar (not an off-canvas drawer); composer usable |
| Calendar workspace (CAL-07) | PASS | loads with truthful timezone note; "New event" dialog ("Times are entered in America/Los_Angeles") created an event shown on Dec 23; "Cancel event" -> "Confirm cancel" removed it |
| Intelligent Search workspace | PARTIAL | "Karen Search" loads with mode selector (Automatic + General/News/Docs/Deep Research/Structured Extract/Weather/Stock Market); a query failed at the UI |
| Draft blocked by recorded execution | FAIL (reproducible) | banner "This saved draft already has a recorded execution. Check its run status and saved history before sending." -> "Check run status and saved history" -> "Prepare failed draft for retry" -> "Draft prepared and verified." -> Send -> blocked again with the same banner; deletion was the only escape observed |
| Degraded-attestation restoration (support ref) | NOT_RUN | the support conversation does not exist locally; the degraded path is covered by the KUX-03 suites in #1661 |
| Attachments, voice, memory, approvals | NOT_RUN | out of this pass |
| Restart continuity of rename | NOT_RUN | reload verified; server restart not exercised |

## Defect details (browser-verified)

1. **KUX-01 preference not durable.** Panel visibility resets to open on reload.
2. **KUX-05 titles absent.** Default "New Conversation"; list falls back to raw
   message prefixes; rename works and persists, but nothing generates a title.
3. **Draft/execution reconciliation loop.** A saved draft bound to a recorded
   execution cannot be sent from the UI; the recovery affordances do not clear
   the block. (Matches KUX-03's requirement: block the dependent action only,
   and let the user proceed from verified state.)
4. **Authenticated search dead-ends at the proxy deadline.** The UI showed
   "Search execution failed: The backend service is starting up...". Server-side
   the plugin audit records `plugin_id=intelligent-search capability=execute
   status=success latency_ms=22798`, while the BFF aborted
   `POST /api/chat` (`AbortError`, `abort_origin=proxy_deadline`,
   `timeout_ms=30000`, 502 in 30.4 s). The API also logged
   `search_synthesis_skipped reason=model_call_budget_denied`. Net effect: a
   working backend search is presented to the consumer as a failure, with a
   misleading message.
5. Minor: the dev overlay showed a "1 Issue" badge after a client-side exception
   during an earlier mid-compile navigation (development mode only); the
   composer retains the sent text while streaming and clears when the response
   completes (observed, not classified).

## Cleanup

The canary conversation and the calendar test event were deleted through the UI
(confirmations observed). The ephemeral API principal used for the runtime
pre-probe was deleted. No code or configuration changed in this pass.
