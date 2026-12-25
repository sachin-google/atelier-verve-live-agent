# Architecture & Engineering Trade-Offs

This document explains the core architectural decisions behind **Atelier Verve Live Agent**, particularly the constraints of combining a real-time 24 FPS **Gemini 3.8 Live Avatar** stream with **Google ADK 2.17.1** multi-agent orchestration, guardrails, Human-in-the-Loop (HITL) approvals, and AgentOps observability.

---

## 1. Multi-Agent Topology & `Runner.run_live()` Constraints

### Why `AgentTool` instead of `sub_agents`

In ADK `2.17.1`, registering a specialist in `root_agent.sub_agents` exposes `transfer_to_agent`. During `Runner.run_live()`, executing a transfer **closes the active Live Avatar WebSocket** and attempts to invoke `run_live()` on the child agent—which fails for non-live models (`gemini-4-hydrogen`, `gemini-4-neon`) and breaks the video stream.

Instead, `stylist_coordinator` ([app/agents/coordinator.py](../app/agents/coordinator.py)) keeps `sub_agents == []` and wraps all three specialists in `AgentTool`:

- `catalog_discovery_agent` (`gemini-4-hydrogen`) — semantic vector search, specifications, and stock checks.
- `outfit_curation_pipeline` (`SequentialAgent`) — runs a `LoopAgent(max_iterations=2)` containing `wardrobe_planner_agent` (`gemini-4-neon`) and `look_critic_agent` (`gemini-4-hydrogen`), followed by `lookbook_formatter_agent` (`gemini-4-hydrogen`, `output_schema=CuratedLookbookOutput`).
- `client_concierge_agent` (`gemini-4-hydrogen`) — read-only loyalty tier, order history, and cross-session memory recall.

In `live` mode, each `AgentTool` sets `tool.behavior = types.Behavior.NON_BLOCKING` on the instance so Julian stays conversational while the nested unary `run_async()` specialist runs.

### Self-Evaluation Loop (`look_critic_agent`)

`look_critic_agent` audits five invariants before approving a look: SKU/price grounding, exact arithmetic and budget, in-stock sizing, occasion/season/palette harmony, and policy/privacy. When all five pass, it invokes `approve_curated_outfit_and_exit`, setting `tool_context.actions.escalate = True` to exit the `LoopAgent` immediately on iteration 1; otherwise it returns `REVISE:` for at most one planner revision pass.

To avoid flickering the client's showroom UI during internal auditing, `inspect_garment_specifications` suppresses `product_spotlight` UI events when `tool_context.agent_name == "look_critic_agent"`.

### Region Split & Public `v1` Live API

- `gemini-3.8-live` is served on regional/multi-regional endpoints (`us-central1`, `us`, `eu`, `asia-south1`) and does **not** support `global`. `build_gemini_model` pins `HttpOptions(api_version="v1")` and leaves `Gemini.speech_config = None` so per-session `RunConfig.speech_config` (prebuilt or session-scoped replicated voice) is never overwritten.
- `gemini-4-hydrogen`, `gemini-4-neon`, and `gemini-3.5-flash-lite` are routed to `global` (`v1`).
- `gemini-embedding-001` runs in `us-central1` (`v1`) with `output_dimensionality=768`.

---

## 2. Dual-Mode Human-in-the-Loop (HITL)

Three high-stakes mutations are gated, and all three live directly on `stylist_coordinator` (never inside an `AgentTool`, because `AgentTool` cannot resume `adk_request_confirmation`):

1. `submit_checkout_order` (always gated)
2. `clear_entire_shopping_bag` (always gated)
3. `apply_vip_loyalty_discount` when `15 < discount_percent <= 30` (`>30%` returns `False` from `needs_discount_confirmation` so the policy guardrail rejects it immediately rather than offering an invalid discount for approval)

```mermaid
sequenceDiagram
    participant U as Client UI
    participant S as FastAPI Server
    participant R as ADK Runner
    participant DB as Firestore / SQLite

    Note over U,DB: Text Mode (run_async + ResumabilityConfig)
    U->>S: POST /api/chat ("Apply 20% VERVE-VIP20")
    S->>R: run_async()
    R-->>S: adk_request_confirmation (invocation_id, function_call_id)
    S-->>U: pending_confirmations (bag unchanged)
    U->>S: POST /api/chat/confirm (approved=true)
    S->>R: run_async(invocation_id, ToolConfirmation)
    R->>DB: execute_apply_discount()
    S-->>U: Updated bag + reply

    Note over U,DB: Live Avatar Mode (run_live + Persisted Gate)
    U->>S: WSS /ws/live (spoken/text "Submit checkout")
    S->>R: run_live()
    R->>DB: create_pending_approval (status=pending, no mutation)
    S-->>U: ui_event: approval_required (modal)
    U->>S: POST /api/approvals/{id}/decide (approved=true)
    S->>DB: Verify client_id & status==pending, execute_submit_checkout()
    S->>R: live_queue.send_content("[Client UI confirmation] ...")
    S-->>U: ui_event: order_confirmed + bag_updated
```

Why two mechanisms? In ADK `2.17.1`, `require_confirmation` is not wired to pause and resume mid-session inside `Runner.run_live()`. Both paths share the exact same authoritative execution functions in [app/tools/approvals.py](../app/tools/approvals.py), enforcing client-ownership checks (`403` on mismatch), single-use replay protection (`409` if already decided), and server-side inventory re-verification before creating a synthetic order.

---

## 3. Binary fMP4 Streaming & Media Handling

- `/ws/live` is **WebSocket-only** (no HTTP long-poll fallback). `RunConfig` requests `response_modalities=[types.Modality.VIDEO]` with `StreamingMode.BIDI`, `AvatarConfig`, `SpeechConfig`, and input/output `AudioTranscriptionConfig`.
- `video/mp4` fMP4 chunks from `event.content.parts[].inline_data` are forwarded straight to the browser as **raw binary WebSocket frames** (no base64 overhead) and played via Media Source Extensions (MSE) with mobile-responsive framing and fullscreen toggle.
- Custom avatar uploads (and the bundled synthetic `julian_stylist.png` 704×1280 preset) use `customized_avatar` (allowlist-gated on Vertex AI). If the project is not allowlisted, `/ws/live` detects the rejection, emits `stream_reset`, and automatically falls back to the built-in avatar (`Ben` by default).
- Optional custom avatar/voice uploads (`POST /api/media/avatar`, `POST /api/media/voice`) are gated by `ENABLE_CUSTOM_MEDIA_UPLOAD`, normalized in memory (PNG via Pillow; 24 kHz mono PCM WAV via `ffmpeg`), and kept strictly in a TTL-bounded `EphemeralMediaCache`—never written to disk or the repository.

---

## 4. Non-Blocking Guardrails, Model Armor & Two-Tier PII Redaction

### Ordered Plugin Stack ([app/plugins/registry.py](../app/plugins/registry.py))

1. `IntentOutcomeAuditPlugin` — logs `agent.tool.intent` and opens `tool.execute.<name>` OTel span before execution; closes with `agent.tool.outcome` on success, error, exception, or policy block.
2. `AtelierPolicyGuardrailPlugin` — zero-latency deterministic rules (prompt-injection regexes, 30% discount cap, forbidden price/approval-override keys, per-item quantity cap, per-invocation tool-call budget). Calls `audit_plugin.record_blocked_outcome()` so blocked calls still produce paired intent/outcome records.
3. `ModelArmorPlugin` (when `MODEL_ARMOR_TEMPLATE_NAME` is set) — screens prompts, tool outputs, and responses in `text` mode. In `live` mode, `response_template_name` is intentionally `None` because ADK's inline `after_model_callback` would await `sanitize_model_response` on every `output_transcription` chunk and any non-`None` return triggers `ReconnectMode.RESTART`, stalling or dropping 24 FPS video.
4. `ReflectAndRetryToolPlugin` — bounded recovery (`max_retries=1`, `throw_exception_if_retry_exceeded=False`) on unexpected tool exceptions.

### Two-Tier PII Redaction ([app/observability/pii.py](../app/observability/pii.py))

- **Tier 1 (sync, hot path):** Deterministic regex scrubbing (emails, phones, SSNs, Luhn/formatted payment cards, street addresses, Bearer/JWT/API tokens) plus sensitive-key masking and binary-blob truncation on every `structlog` event, OTel span attribute, and UI event.
- **Tier 2 (async, persistence path):** `MemoryConsolidationWorker` ([app/memory/worker.py](../app/memory/worker.py)) receives turns via `queue.put_nowait()`, calls Google Cloud DLP `DlpServiceAsyncClient.deidentify_content` (9 info types, `ReplaceWithInfoTypeConfig`), runs Tier 1 again, extracts durable preferences with `gemini-3.5-flash-lite` (dropping any item containing a redaction marker), writes to Firestore/SQLite, and mirrors **only** the redacted, distilled preferences into `VertexAiMemoryBankService`. If Cloud DLP is unreachable, it logs only the exception class name (never raw text) and falls back to `regex_fallback`.

---

## 5. History Compaction & Context Caching

- **Text & post-invocation compaction:** `EventsCompactionConfig` uses `TranscriptionAwareEventSummarizer` ([app/memory/compaction.py](../app/memory/compaction.py)), subclassing ADK's `LlmEventSummarizer` to include finished `input_transcription` and `output_transcription` events (which have no `event.content` and are skipped by the default summarizer) and scrub PII before calling `gemini-3.5-flash-lite`.
- **Live session compression:** Because `EventsCompactionConfig` does not run mid-stream during `run_live()`, `RunConfig` configures `ContextWindowCompressionConfig` (sliding window: trigger 32,000 tokens, target 16,000 tokens) alongside `SessionResumptionConfig(transparent=True)`.
- **Conditional context caching:** `build_context_cache_config` enables ADK `ContextCacheConfig` (`min_tokens=4096`) only for Gemini 3.x non-live models; Gemini 4 and Live models return `None`.

---

## 6. Security Hardening & Cloud Run Runtime

- **Fail-closed auth & secrets:** `resolve_auth_secrets` ([app/secrets.py](../app/secrets.py)) raises `SecretConfigurationError` on startup if `APP_PASSWORD` or `SESSION_SIGNING_KEY` is missing, weak, or a placeholder. Cookies are HMAC-signed, `HttpOnly`, `SameSite=Lax`, and `Secure` over HTTPS. No password is ever rendered on `login.html`.
- **SSRF & region guard:** `/ws/live` validates `location` against `ALLOWED_LIVE_LOCATIONS` and rejects any `endpoint` query parameter with WebSocket close code `1008`.
- **CORS & headers:** Wildcard `*` is stripped from `ALLOWED_ORIGINS`. Responses set `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: strict-origin-when-cross-origin`.
- **Telemetry privacy & log hygiene:** `ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS=false` and `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=NO_CONTENT` are enforced by default. `google_adk`, `google.genai`, and `websockets` loggers stay at `INFO+` so raw video/avatar/voice bytes are never logged.
- **Cloud Run tuning:** `cpu = 2`, `memory = 2Gi`, `cpu_idle = false` (keeps background `MemoryConsolidationWorker` and live streaming smooth), `startup_cpu_boost = true`, `timeout = 3600s`, `session_affinity = true` (keeps ephemeral media cache and live UI event bus aligned with the client's instance), `min_instances = 0`, `max_instances = 3`, and `invoker_iam_disabled = true` (compatible with org policies blocking `allUsers` IAM bindings while relying on the app's login gate).
