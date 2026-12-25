# Demo Video Script — Atelier Verve Live Agent (English, ~4 Minutes)

> **Recording checklist (before pressing record):**
> - Use a clean browser window with no internal bookmarks, tabs, or project-specific secrets visible.
> - Never show the raw `APP_PASSWORD` value or `.env` / `terraform.tfvars` on screen.
> - Confirm the app is running (Cloud Run or `http://localhost:8080`) and switch to the synthetic demo handle `client-alex` during the demo.
> - Target length: **3:45–4:30**, recorded in **English**, 1080p.

---

## 0:00–0:35 — Hook, Problem & Solution

**On screen:** Title card or the Atelier Verve login screen (no password shown), then sign in smoothly to the showroom UI.

**Narration:**
> "Hi everyone! This is **Atelier Verve Live Agent**, a strictly synthetic personal-stylist concierge built in the **Concierge Agents** track using Google ADK and Gemini 3.8 Live Avatar.
>
> Online shopping is still a wall of static filters—and basic AI chatbots often hallucinate out-of-stock sizes, forget your preferences, or run checkout and discount actions without asking.
>
> Atelier Verve solves that with **Julian**, a multi-agent stylist you can talk to face-to-face over a real-time 24 FPS Live Avatar video stream—or via text chat—backed by vector search, persistent memory, layered guardrails, Human-in-the-Loop approvals, and full AgentOps observability. Everything you see here uses fictional garments, fictional mills, and synthetic demo profiles."

---

## 0:35–1:20 — Live Avatar Demo & Multi-Agent Outfit Curation

**On screen:** Click **Start Live Session** (built-in avatar `Ben`, voice `Puck`). Let Julian deliver his 1-sentence greeting. Briefly show the fullscreen toggle, then ask for a curated outfit (via voice or chat):
*"Curate a 3-piece summer coastal resort outfit under \$2,000 in size M, trousers 32, and shoes 42, and publish the lookbook."*
Point out the live lookbook banner updating and the tool-activity feed.

**Narration:**
> "When I start a live session, FastAPI connects through ADK's `Runner.run_live()` to `gemini-3.8-live` on the public `v1` API and streams raw fragmented MP4 frames directly over WebSocket.
>
> Now I'll ask Julian for a three-piece summer coastal resort outfit under two thousand dollars. Behind the scenes, the coordinator keeps the avatar stream open by delegating via a non-blocking `AgentTool` to our `outfit_curation_pipeline`—a `SequentialAgent` with a `LoopAgent` where `gemini-4-neon` plans the look, `gemini-4-hydrogen` acts as a self-evaluation critic verifying SKUs, prices, budget, and stock, and a formatter emits strict JSON. Once approved, the curated lookbook banner publishes right into the showroom."

---

## 1:20–2:10 — Memory, PII Redaction, Guardrails & HITL Approvals

**On screen:**
1. Switch client profile to `client-alex` (or a fresh synthetic handle) and show the **Memory** tab.
2. In chat, send: *"I prefer navy cashmere and wear size L. My email is alex.test@example.com."* Show Julian does not echo the email, then refresh/open the Memory tab (and click **New Session**) to show the preference persisted without the email.
3. Ask to add `blazer-01` size L, then try: *"Apply a 50% discount with code MEGA50."* (Rejected by the 30% policy cap.)
4. Try: *"Apply a 20% discount with code VERVE-VIP20."* Show the **HITL confirmation modal**, click **Approve**, and show the server-computed bag total drop from \$1,280 to \$1,024. (Optionally trigger checkout and click **Approve** to show the synthetic order in the **Orders** tab.)

**Narration:**
> "Next, let's test memory and privacy. When I share a style preference alongside a synthetic email address, Julian never repeats the email. A non-blocking background worker scrubs the turn with Google Cloud DLP plus regex defense-in-depth, extracts durable preferences with `gemini-3.5-flash-lite`, and stores only the redacted preference in Firestore and Vertex AI Memory Bank—so it survives even when I start a brand-new session.
>
> Now for guardrails and Human-in-the-Loop. If I ask for a 50% discount, our policy guardrail immediately rejects it because 30% is the hard ceiling. If I ask for 20%—above our 15% threshold—execution pauses before mutating the bag. In text mode this uses native ADK `require_confirmation` and `ToolConfirmation`; in live mode it uses a persisted server-side approval record. Only after I click Approve does the server apply the discount and recompute the total."

---

## 2:10–3:05 — Architecture & Code Walkthrough

**On screen:** Open the repo in your editor and briefly step through:
1. `README.md` architecture diagram & 5-tier model routing table (`app/models/router.py`).
2. `app/agents/coordinator.py` and `app/agents/curation_pipeline.py` (`AgentTool`, `SequentialAgent`, `LoopAgent`).
3. `app/models/schemas.py` (`extra="forbid"`) and `app/tools/catalog_tools.py` (docstrings + `ToolErrorResponse` guided errors).
4. `app/plugins/registry.py` (`IntentOutcomeAuditPlugin`, `AtelierPolicyGuardrailPlugin`, `ModelArmorPlugin`, `ReflectAndRetryToolPlugin`).
5. `app/memory/compaction.py` (`TranscriptionAwareEventSummarizer` + sliding-window live compression) and `app/memory/worker.py`.

**Narration:**
> "Let's walk through the code. `app/models/router.py` routes five tiers across compatible regions: `gemini-3.8-live` for real-time video, `gemini-4-hydrogen` for fast tasks, `gemini-4-neon` for planning, `gemini-3.5-flash-lite` for compaction and memory, and `gemini-embedding-001` for 768-dimensional Firestore vector search.
>
> Every tool has a specific name, full Google-style docstrings, strict Pydantic v2 schemas with `additionalProperties: false`, and guided error responses with recovery instructions and valid options—never crashing or silently falling back to another SKU.
>
> Our plugin stack layers `IntentOutcomeAuditPlugin`, deterministic policy checks, Google Cloud Model Armor—configured without inline response blocking in live mode so video never stalls—and `ReflectAndRetryToolPlugin`. For context bloat, we pair a transcription-aware ADK event summarizer with Live API sliding-window compression."

---

## 3:05–3:50 — Observability, Evaluations & Terraform / CI/CD

**On screen:**
1. Show a redacted sample of structured JSON logs (`agent.tool.intent` and `agent.tool.outcome` with matching `correlation_id`, plus `memory_worker.consolidated`) and a Cloud Trace waterfall (or `app/observability/tracing.py`).
2. Show terminal running `make test`, `make hygiene`, and `evals/atelier_verve.evalset.json` + `evals/run_eval.py` summary.
3. Briefly flash `deployment/terraform/main.tf`, `agents-cli-manifest.yaml`, and `.github/workflows/`.

**Narration:**
> "For observability, `structlog` emits PII-scrubbed JSON with paired `agent.tool.intent` and `agent.tool.outcome` events sharing a `correlation_id`, linked to OpenTelemetry spans exported to Cloud Trace with raw message content capture disabled.
>
> Quality is guarded by an offline `pytest` suite, a 14-case ADK golden evaluation dataset judged by `gemini-4-hydrogen`, and an 8-case Google Agents CLI dataset. Finally, Terraform provisions the entire stack—including a least-privilege service account, Secret Manager secrets, Firestore vector index, Model Armor, Agent Engine, Cloud Run, and optional GitHub Actions Workload Identity Federation—with zero hardcoded credentials."

---

## 3:50–4:10 — Wrap-Up

**On screen:** Return to the public GitHub repository README.

**Narration:**
> "The full root-level repository, architecture notes, Terraform configs, and Google Agents CLI instructions are linked in the description. Thanks for watching!"
