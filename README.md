# Atelier Verve Live Agent

**Track:** Concierge Agents  
**Stack:** Google ADK (`google-adk` 2.17.1) • Gemini 3.8 Live Avatar (public `v1`) • Gemini 4 (Hydrogen & Neon) • Gemini 3.5 Flash-Lite • FastAPI • Firestore Native Vector Search • Vertex AI Agent Engine (Sessions & Memory Bank) • Model Armor • Cloud DLP • Secret Manager • OpenTelemetry • Terraform • Google Agents CLI

> **Synthetic Data & Security Notice:** Atelier Verve is a **strictly synthetic, fictional demonstration project**. Every brand name, textile mill (Valdora Mill, Lanificio Orso, Tessitura Bellini, Kestrel Looms), garment SKU, price, stock count, portrait asset, and demo client profile (`client-alex`, `client-maya`) is invented for demonstration and evaluation. No real customer data, real payment processing, proprietary/internal code, internal URLs, or hardcoded credentials/API keys exist in this repository.

---

## Problem & Solution

**Problem:** Online apparel shopping forces people to sift through static filters, guess how garments pair across occasions, seasons, and budgets, and repeatedly re-enter their sizes and preferences—while naive AI shopping chatbots hallucinate out-of-stock items, miscalculate totals, forget past sessions, leak sensitive data, or execute high-stakes checkout and discount actions without consent.

**Solution:** **Atelier Verve Live Agent** is a production-hardened, multi-agent personal stylist concierge (**Julian**) built on the Google Agent Development Kit (ADK). Clients interact either face-to-face over a real-time 24 FPS **Gemini 3.8 Live Avatar** WebSocket stream (voice, optional webcam garment grounding, and live-synced showroom UI) or through a resumable **REST text chat** (and `adk web`). Behind Julian, a coordinator delegates to specialized ADK agents—including a `SequentialAgent` + `LoopAgent` wardrobe planner and self-evaluation critic—backed by 768-dimensional vector search, persistent sessions, non-blocking PII-scrubbed long-term memory, layered guardrails, explicit Human-in-the-Loop (HITL) approvals, structured JSON observability, OpenTelemetry tracing, automated golden-dataset evaluations, and Terraform IaC.

---

## Architecture

```mermaid
flowchart TD
    Client["Browser Showroom UI (Live Avatar fMP4 + Text Chat + HITL Modal)"]
    API["FastAPI Server (app/fast_api_app.py) — Auth Gate, OTel, /ws/live, /api/chat"]
    SM["Google Cloud Secret Manager (APP_PASSWORD, SESSION_SIGNING_KEY)"]

    subgraph ADK["Google ADK Runtime (App + Ordered Plugins)"]
        Plugins["Plugins: IntentOutcomeAudit -> PolicyGuardrail -> ModelArmor -> ReflectAndRetry"]
        Coord["stylist_coordinator (Julian) — Live: gemini-3.8-live (v1) | Text: gemini-4-hydrogen"]
        Cat["AgentTool: catalog_discovery_agent (gemini-4-hydrogen)"]
        Conc["AgentTool: client_concierge_agent (gemini-4-hydrogen)"]
        subgraph Pipe["AgentTool: outfit_curation_pipeline (SequentialAgent)"]
            subgraph Loop["curation_refinement_loop (LoopAgent, max_iterations=2)"]
                Plan["wardrobe_planner_agent (gemini-4-neon)"]
                Crit["look_critic_agent (gemini-4-hydrogen, self-eval)"]
                Plan --> Crit
                Crit -- "REVISE (max 1 retry)" --> Plan
            end
            Fmt["lookbook_formatter_agent (gemini-4-hydrogen, CuratedLookbookOutput)"]
            Loop -- "approve_curated_outfit_and_exit" --> Fmt
        end
        HITL["HITL-Gated Root Tools (checkout, clear bag, discount > 15%)"]
    end

    subgraph Data["Persistence, Memory & Observability"]
        Store["Firestore Native (768-d Vector Index) / Local SQLite"]
        Sess["VertexAiSessionService / DatabaseSessionService"]
        Worker["Async MemoryConsolidationWorker (Cloud DLP + gemini-3.5-flash-lite)"]
        Mem["Vertex AI Memory Bank / PersistentStoreMemoryService"]
        Obs["Cloud Logging (structlog JSON) + Cloud Trace (OpenTelemetry)"]
    end

    Client <--> API
    SM --> API
    API --> Plugins --> Coord
    Coord --> Cat
    Coord --> Conc
    Coord --> Pipe
    Coord --> HITL
    Cat --> Store
    Conc --> Store
    Conc --> Mem
    Plan --> Store
    HITL --> Store
    API --> Sess
    API -. "non-blocking enqueue" .-> Worker
    Worker --> Store
    Worker --> Mem
    Plugins --> Obs
```

See [docs/architecture.md](docs/architecture.md) for detailed design trade-offs, including why non-live specialists are wrapped in `AgentTool` (not `sub_agents`), dual-mode HITL, binary fMP4 streaming, live-safe Model Armor configuration, and transcription-aware compaction.

---

## Strategic Model Routing

All models are public GA, pinned to their compatible endpoint region and API version, and configurable via environment variables in [app/models/router.py](app/models/router.py):

| Tier | Default Model ID | Location | API | Workload & Rationale |
| :--- | :--- | :--- | :--- | :--- |
| `LIVE_AVATAR` | `gemini-3.8-live` | `us-central1` | `v1` | Sub-second bidirectional voice, webcam grounding, and 24 FPS Live Avatar video (`global` is unsupported for Live). |
| `FAST` | `gemini-4-hydrogen` | `global` | `v1` | Low-latency text coordination, catalog discovery, concierge lookups, self-eval critic, structured formatting, and eval judge. |
| `PLANNING` | `gemini-4-neon` | `global` | `v1` | Deep multi-constraint reasoning for occasion, season, palette, sizing, and budget wardrobe planning. |
| `LIGHTWEIGHT` | `gemini-3.5-flash-lite` | `global` | `v1` | Cost-efficient event-history compaction summaries and background async preference extraction. |
| `EMBEDDING` | `gemini-embedding-001` | `us-central1` | `v1` | Dense 768-dimensional semantic vectors for Firestore Native `find_nearest` cosine retrieval. |

---

## AgentOps Code Review Matrix Traceability (19 / 19 — 95 pts)

| Category | Criterion | Pts | Implementation Evidence |
| :--- | :--- | :---: | :--- |
| **1. Tool & Interface Design** | Comprehensive Tool Docstrings | 5 | All 14 tool functions in `app/tools/{catalog,bag,concierge,critic}_tools.py` carry Google-style docstrings covering purpose, every parameter (`Args:`), and `Returns:`; enforced in `tests/test_tools_and_schemas.py`. |
| | Descriptive Naming | 5 | Single-purpose, specific names (e.g., `search_apparel_catalog_by_style`, `inspect_garment_specifications`, `check_garment_size_inventory`, `add_garment_to_shopping_bag`, `clear_entire_shopping_bag`, `apply_vip_loyalty_discount`, `submit_checkout_order`, `approve_curated_outfit_and_exit`). |
| | Explicit JSON Schemas | 5 | Strict Pydantic v2 models (`extra="forbid"`, `additionalProperties: false`) in `app/models/schemas.py`, ADK `output_schema=CuratedLookbookOutput`, `GET /api/schemas`, and `scripts/export_schemas.py --check`. |
| | Guided Error Handling | 5 | `ToolErrorResponse` via `app/tools/errors.py` returns `error_code`, `retryable`, `recovery_instruction`, and `valid_options` instead of crashing or falling back to a default SKU; paired with `ReflectAndRetryToolPlugin(max_retries=1)`. |
| **2. Context & Memory** | Robust System Instructions | 5 | Structured agent constitutions in `app/prompts/constitutions.py` defining persona, scope, delegation contract, hard policy invariants, retry caps, privacy, and escalation for every agent. |
| | History Compaction | 5 | `app/memory/compaction.py`: ADK `EventsCompactionConfig` with `TranscriptionAwareEventSummarizer` (captures spoken live transcriptions + scrubs PII), Live API `ContextWindowCompressionConfig` sliding window + `SessionResumptionConfig`, and conditional `ContextCacheConfig` for Gemini 3.x non-live models. |
| | Persistent Session State | 5 | GCP: `VertexAiSessionService` + dedicated Firestore Native DB (`atelier-verve`) with 768-d `find_nearest` vector index (`app/storage/firestore_store.py`). Local: ADK `DatabaseSessionService` (SQLite/`aiosqlite`) + `SqliteAtelierStore` (`app/storage/sqlite_store.py`). |
| | Async Memory Operations | 5 | `MemoryConsolidationWorker` (`app/memory/worker.py`) uses a bounded `asyncio.Queue` and dedicated background task (`put_nowait`) so Cloud DLP scrubbing, Flash-Lite extraction, and Memory Bank sync never block HTTP or WebSocket turns. |
| **3. Orchestration & Logic** | Multi-Agent Patterns | 5 | ADK Coordinator (`stylist_coordinator`) + 3 `AgentTool` specialists (`catalog_discovery_agent`, `client_concierge_agent`, and `outfit_curation_pipeline` combining `SequentialAgent` + `LoopAgent(max_iterations=2)`). |
| | Strategic Model Routing | 5 | Five-tier router (`app/models/router.py`) assigning `gemini-3.8-live`, `gemini-4-hydrogen`, `gemini-4-neon`, `gemini-3.5-flash-lite`, and `gemini-embedding-001` across compatible regions. |
| | Guardrails & Policy Plugins | 5 | Ordered ADK plugin stack (`app/plugins/registry.py`): `AtelierPolicyGuardrailPlugin` (prompt injection, 30% discount cap, price-tampering rejection, quantity cap, tool budget), GCP `ModelArmorPlugin`, `ReflectAndRetryToolPlugin`, and `look_critic_agent` self-evaluation loop. |
| | Human-in-the-Loop Hooks | 5 | Gates `submit_checkout_order`, `clear_entire_shopping_bag`, and `apply_vip_loyalty_discount` (`>15%`; `>30%` hard-rejected). Native ADK `require_confirmation` + `ResumabilityConfig` + `ToolConfirmation` in text mode (`/api/chat/confirm`); persisted `PendingApprovalRecord` + UI modal (`POST /api/approvals/{id}/decide`) in live mode. |
| **4. Observability & Tracing** | Structured JSON Logging | 5 | `structlog` JSON renderer (`app/observability/logging.py`) with Cloud Logging `severity`, ISO-8601 timestamps, `trace_id`/`span_id`, and `logging.googleapis.com/trace`. Zero `print()` calls in `app/` (AST-checked by `scripts/check_public_hygiene.py`). |
| | Intent vs. Outcome Capture | 5 | `IntentOutcomeAuditPlugin` (`app/plugins/audit.py`) emits paired `agent.tool.intent` (before) and `agent.tool.outcome` (after, blocked, or exception) records sharing a `correlation_id` and `duration_ms`. |
| | Distributed Tracing | 5 | OpenTelemetry (`app/observability/tracing.py`) with `CloudTraceSpanExporter`, OTLP, console, and FastAPI instrumentation linking ingress, tool, embedding, Firestore, HITL, DLP, and memory spans (`ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS=false`). |
| | PII Redaction | 5 | Two-tier `PiiRedactor` (`app/observability/pii.py`): synchronous regex + sensitive-key/binary masking on logs, spans, and live paths; async Google Cloud DLP (`DlpServiceAsyncClient.deidentify_content`) + regex fallback before persisting memories or syncing to Memory Bank. |
| **5. Infrastructure & CI/CD** | Automated Evaluation Suites | 5 | 14-case ADK golden dataset (`evals/atelier_verve.evalset.json`, `evals/test_config.json`, `evals/run_eval.py`), 8-case `agents-cli` dataset (`tests/eval/`), offline `pytest` suite (`tests/`), and GitHub Actions (`.github/workflows/ci.yaml`, `eval-and-deploy.yaml`). |
| | Infrastructure as Code | 5 | Terraform (`deployment/terraform/`) provisioning APIs, least-privilege SA, Artifact Registry, Secret Manager, Firestore + 768-d vector index, Model Armor template, Agent Engine, Cloud Run v2, and optional GitHub WIF; plus `agents-cli-manifest.yaml` and Google Agents CLI workflow below. |
| | Secure Secret Management | 5 | Fail-closed `app/secrets.py` (no defaults, rejects placeholders, supports Secret Manager API and Cloud Run `secret_key_ref`), secret-scoped IAM (`roles/secretmanager.secretAccessor`), auto-generated `random_password` in Terraform, and CI secret scanning. |

---

## Repository Layout

```text
atelier-verve-live-agent/
├── app/
│   ├── agent.py                 # ADK App & root_agent entrypoints (text + live)
│   ├── config.py                # Validated Settings & strict region/avatar/voice allowlists
│   ├── secrets.py               # Fail-closed Secret Manager / env secret resolver
│   ├── fast_api_app.py          # FastAPI server: auth, /ws/live (fMP4), /api/chat, HITL
│   ├── agents/                  # Coordinator, catalog, concierge, curation Sequential/Loop
│   ├── data/catalog.py          # 10 strictly synthetic SKUs + demo loyalty profiles
│   ├── memory/                  # Transcription-aware compaction + async memory worker
│   ├── models/                  # Strict Pydantic v2 schemas + 5-tier model router
│   ├── observability/           # Two-tier PII/DLP redactor, structlog JSON, OpenTelemetry
│   ├── plugins/                 # Intent/outcome audit, policy guardrail, Model Armor, registry
│   ├── prompts/constitutions.py # Agent constitutions, extraction & compaction prompts
│   ├── storage/                 # Embeddings, SQLite store, Firestore vector store, factories
│   ├── tools/                   # 14 typed tools, guided errors, HITL approvals, UI event bus
│   └── utils/                   # HMAC session auth + ephemeral in-memory media normalization
├── frontend/                    # Login page, responsive showroom UI, AudioWorklets, assets
├── deployment/terraform/        # Terraform IaC (main, variables, outputs, versions, wif)
├── evals/                       # ADK golden EvalSet (14 cases), test_config.json, run_eval.py
├── tests/                       # Offline pytest suite + tests/eval/ for agents-cli
├── scripts/                     # seed_catalog.py, export_schemas.py, check_public_hygiene.py
├── docs/                        # architecture.md, demo_video_script.md
├── .github/workflows/           # ci.yaml (PR/push) & eval-and-deploy.yaml (workflow_dispatch)
├── agents-cli-manifest.yaml     # Google Agents CLI project manifest
├── Dockerfile                   # Python 3.12-slim + ffmpeg + uv, non-root appuser
└── Makefile                     # Developer shortcuts
```

---

## Quickstart (Local Development)

### Prerequisites

- Python 3.12 and [`uv`](https://docs.astral.sh/uv/) (`>= 0.12`)
- `gcloud` CLI with Application Default Credentials (for live Gemini / Vertex AI calls)
- Optional: `ffmpeg` (for custom voice clip normalization) and Docker (for containerized Terraform / image builds)

### 1. Clone and install

```bash
git clone https://github.com/<your-org>/atelier-verve-live-agent.git
cd atelier-verve-live-agent
make install
```

### 2. Configure local environment (no hardcoded secrets)

```bash
cp .env.example .env
# Generate strong local-only secrets and paste them into .env:
python3 -c 'import secrets; print("APP_PASSWORD=" + secrets.token_urlsafe(24)); print("SESSION_SIGNING_KEY=" + secrets.token_urlsafe(32))'
```

Set `GOOGLE_CLOUD_PROJECT` in `.env` and authenticate with ADC:

```bash
gcloud auth application-default login
```

### 3. Run the server (Live Avatar + Showroom UI + REST API)

```bash
make dev
# Open http://localhost:8080 and sign in with the APP_PASSWORD from .env
```

The server automatically initializes and seeds the local SQLite catalog (`.data/atelier_verve.db`) and ADK session database (`.data/adk_sessions.db`) on first boot. To re-seed explicitly:

```bash
make seed
```

---

## Google Agents CLI (`agents-cli`) & ADK CLI

This repository follows the [`google-agents-cli`](https://pypi.org/project/google-agents-cli/) (`agents-cli` `1.19.0`, successor to Agent Starter Pack) layout via [agents-cli-manifest.yaml](agents-cli-manifest.yaml), `app/agent.py`, `app/fast_api_app.py`, and `tests/eval/`.

### Google Agents CLI commands

```bash
# One-time setup / check project metadata
uvx google-agents-cli setup
uvx google-agents-cli info

# Install dependencies, run local playground, invoke the agent, and lint
uvx google-agents-cli install
uvx google-agents-cli playground
uvx google-agents-cli run "What is the price and fabric of blazer-01?"
uvx google-agents-cli lint

# Run the Agents CLI evaluation dataset (tests/eval/eval_config.yaml)
uvx google-agents-cli eval run

# Optional scaffolding, deployment, and infra helpers
uvx google-agents-cli scaffold enhance .
uvx google-agents-cli deploy
uvx google-agents-cli infra single-project
uvx google-agents-cli infra cicd
```

### Native ADK CLI commands

```bash
# Interactive ADK Web UI (supports native HITL ToolConfirmation)
uv run adk web .

# Terminal single-session runner
uv run adk run app

# Native ADK golden-dataset evaluation
PYTHONPATH=. uv run adk eval app evals/atelier_verve.evalset.json \
  --config_file_path=evals/test_config.json \
  --print_detailed_results
```

---

## Testing, Hygiene & Automated Evaluations

### Offline checks (no GCP credentials required)

```bash
make lint                                       # ruff check/format, ty, codespell
make test                                       # pytest -m "not live" -v
make hygiene                                    # secret, internal-URL, and AST print() scan
uv run python scripts/export_schemas.py --check # verify additionalProperties=false
make tf-fmt && make tf-validate                 # Terraform fmt + validate (via Docker)
```

### Live golden-dataset evaluation

Runs all 14 golden cases in [evals/atelier_verve.evalset.json](evals/atelier_verve.evalset.json) against an isolated temporary SQLite database using `gemini-4-hydrogen` as the LLM-as-a-judge (`tool_trajectory_avg_score`, `rubric_based_final_response_quality_v1`, `rubric_based_tool_use_quality_v1`) and saves JSON reports to the gitignored `eval_results/` folder:

```bash
GOOGLE_CLOUD_PROJECT="your-gcp-project-id" \
GOOGLE_CLOUD_LOCATION="global" \
GOOGLE_GENAI_USE_ENTERPRISE="true" \
uv run python evals/run_eval.py --num-runs 1
```

### CI/CD Workflows

- **`.github/workflows/ci.yaml`** (every PR and push to `main`): runs `ruff`, `ty`, `codespell`, `check_public_hygiene.py`, `export_schemas.py --check`, offline `pytest`, `terraform fmt`/`validate`, and `docker build`.
- **`.github/workflows/eval-and-deploy.yaml`** (`workflow_dispatch`): authenticates keylessly via GitHub Actions Workload Identity Federation (WIF), runs the live ADK golden-dataset evaluation gate, uploads the report artifact, and optionally builds/deploys to Cloud Run and re-seeds Firestore.

---

## Terraform & Cloud Run Deployment

The Terraform configuration in [deployment/terraform/](deployment/terraform/) provisions all required GCP resources (APIs including `dlp.googleapis.com`, dedicated `atelier-verve-runner` service account, Artifact Registry repo, Secret Manager secrets with auto-generated `random_password` initial versions, dedicated Firestore Native DB `atelier-verve` with a 768-d flat vector index, Model Armor template, Vertex AI Agent Engine, and Cloud Run v2 service with `session_affinity = true`, `timeout = "3600s"`, `cpu_idle = false`, and `min_instances = 0`).

### 1. Create `terraform.tfvars` (gitignored)

```bash
export PROJECT_ID="your-gcp-project-id"
export REGION="us-central1"
export IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/atelier-verve/atelier-verve-live-agent:latest"

cp deployment/terraform/terraform.tfvars.example deployment/terraform/terraform.tfvars
# Edit deployment/terraform/terraform.tfvars with your PROJECT_ID and IMAGE_URI.
```

### 2. Provision foundational resources (before building the image)

```bash
cd deployment/terraform
terraform init
terraform apply \
  -target=google_project_service.apis \
  -target=google_artifact_registry_repository.images \
  -target=google_service_account.runner \
  -target=google_project_iam_member.runner_roles \
  -target=google_secret_manager_secret_version.app_password_initial \
  -target=google_secret_manager_secret_version.session_signing_key_initial \
  -target=google_secret_manager_secret_iam_member.runner_app_password \
  -target=google_secret_manager_secret_iam_member.runner_session_signing_key \
  -target=google_firestore_index.catalog_embedding \
  -target=google_model_armor_template.guardrail \
  -target=google_vertex_ai_reasoning_engine.sessions_and_memory
cd ../..
```

*(If Terraform is not installed locally, run the same commands inside `hashicorp/terraform:1.10` or use `make tf-plan` / `make tf-apply`.)*

### 3. Build and push the container image

```bash
gcloud builds submit \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --tag="${IMAGE_URI}" \
  .
```

### 4. Deploy Cloud Run and seed Firestore vectors

```bash
terraform -chdir=deployment/terraform apply

STORAGE_BACKEND=firestore \
FIRESTORE_DATABASE=atelier-verve \
EMBEDDING_MODE=vertex \
GOOGLE_CLOUD_PROJECT="${PROJECT_ID}" \
uv run python scripts/seed_catalog.py --force --verify-query "black tie wedding"
```

### 5. Retrieve the generated login password (Secret Manager)

```bash
gcloud secrets versions access latest \
  --secret=atelier-verve-app-password \
  --project="${PROJECT_ID}"
```

To rotate the password later, add a new secret version and deploy a new Cloud Run revision:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(24), end="")' | \
  gcloud secrets versions add atelier-verve-app-password \
    --data-file=- --project="${PROJECT_ID}"
```

### Optional: Keyless GitHub Actions WIF

Set `enable_github_wif = true`, `github_repository_owner`, and `github_repository_name` in `terraform.tfvars`, run `terraform apply`, and store `GCP_PROJECT_ID`, `GCP_WIF_PROVIDER` (`wif_provider_name` output), and `GCP_CICD_SERVICE_ACCOUNT` (`cicd_service_account_email` output) as GitHub repository secrets.

---

## Key Environment Variables

See [.env.example](.env.example) for the complete list.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `GOOGLE_CLOUD_PROJECT` | `""` | Google Cloud project ID (required for live Vertex AI / GCP backends). |
| `GOOGLE_CLOUD_LOCATION` | `global` | Endpoint region for non-live Gemini models (`global`, `us`, `eu`). |
| `LIVE_MODEL_LOCATION` | `us-central1` | Allowlisted region for `gemini-3.8-live` (`us-central1`, `us`, `eu`, `asia-south1`). |
| `GOOGLE_GENAI_USE_ENTERPRISE` | `true` | Routes `google-genai` through Vertex AI / Gemini Enterprise APIs. |
| `AUTH_REQUIRED` | `true` | Fail-closed login gate; requires `APP_PASSWORD` and `SESSION_SIGNING_KEY`. |
| `APP_PASSWORD_SECRET_ID` / `SESSION_SIGNING_KEY_SECRET_ID` | `""` | Optional Secret Manager IDs fetched directly at startup (alternative to `secret_key_ref` env injection). |
| `STORAGE_BACKEND` | `sqlite` | `sqlite` (local) or `firestore` (GCP Firestore Native). |
| `SESSION_BACKEND` | `database` | `database` (ADK `DatabaseSessionService`) or `agent_engine` (`VertexAiSessionService`). |
| `MEMORY_BACKEND` | `sqlite` | `sqlite` (`PersistentStoreMemoryService`) or `memory_bank` (`VertexAiMemoryBankService`). |
| `EMBEDDING_MODE` | `auto` | `auto`, `vertex` (`gemini-embedding-001`), or `local` (deterministic offline hashing). |
| `MODEL_ARMOR_TEMPLATE_NAME` | `""` | Full Model Armor template resource name enabling `ModelArmorPlugin`. |
| `DLP_ENABLED` | `false` | Enables Google Cloud DLP async de-identification before memory persistence. |
| `TRACE_EXPORTER` | `none` | `none`, `console`, `otlp`, or `cloud_trace`. |
| `MAX_DISCOUNT_PERCENT` / `HITL_DISCOUNT_THRESHOLD_PERCENT` | `30` / `15` | Hard discount cap and HITL approval threshold. |
| `ENABLE_CUSTOM_MEDIA_UPLOAD` | `true` | Allows ephemeral, in-memory custom avatar/voice uploads (never saved to disk). |
| `ALLOWED_ORIGINS` | `""` | Comma-separated explicit CORS origins (wildcard `*` is always stripped). |

---

## Demo Video Script & License

- A 4-minute English walkthrough script for recording an optional demo video is in [docs/demo_video_script.md](docs/demo_video_script.md).
- Licensed under the [Apache License 2.0](LICENSE).
