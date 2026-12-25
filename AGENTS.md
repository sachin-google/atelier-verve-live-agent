# AGENTS.md — Contributor & Agent Guide

This repository hosts **Atelier Verve Live Agent**, a strictly synthetic Google ADK (`google-adk`) multi-agent personal stylist with a real-time Gemini 3.8 Live Avatar interface and a resumable text/REST API.

## Key Invariants

- **Public-repo safety:** Keep all data strictly synthetic. Never commit real customer data, personal biometrics, third-party luxury brand names, GCP project IDs/numbers, internal URLs/shortlinks, `.env`, `*.tfvars`, `*.tfstate*`, or hardcoded secrets/passwords.
- **Structured logging only:** Never call `print()` inside `app/`. Use `app.observability.logging.get_logger()`.
- **Strict schemas & guided errors:** Every tool input/output model in `app/models/schemas.py` inherits `StrictSchema` (`extra="forbid"`). Tools return `ToolErrorResponse` via `app/tools/errors.py` instead of raising on invalid user/LLM arguments or silently falling back to another SKU.
- **Live-safe ADK topology:** Keep `stylist_coordinator.sub_agents == []` and wrap non-live specialists in `AgentTool` (`Behavior.NON_BLOCKING` in live mode). Keep HITL-gated tools on the root coordinator, and keep `ModelArmorConfig.response_template_name = None` in live mode.
- **PII & privacy:** Route logs/spans through `redact_text` / `redact_object` and async memory writes through `MemoryConsolidationWorker` (Cloud DLP + regex). Keep `ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS=false`.
- **Fail-closed secrets:** Resolve `APP_PASSWORD` and `SESSION_SIGNING_KEY` solely through `app/secrets.py` (Secret Manager or injected env vars); never add fallback defaults.

## Common Commands

```bash
make install                                    # uv sync --python 3.12 --all-extras --dev
make format                                     # ruff check --fix + ruff format
make lint                                       # ruff, ty, codespell
make test                                       # offline pytest suite
make hygiene                                    # scripts/check_public_hygiene.py
uv run python scripts/export_schemas.py --check # validate strict JSON schemas
make tf-fmt && make tf-validate                 # Terraform fmt + validate via Docker
uvx google-agents-cli info                      # inspect Agents CLI manifest
make eval                                       # live ADK golden-dataset eval (needs GCP ADC)
```
