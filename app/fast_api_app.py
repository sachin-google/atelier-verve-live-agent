"""FastAPI server for Atelier Verve (Live Avatar WebSocket + ADK text/REST + HITL).

Security & AgentOps highlights:
- Fail-closed authentication backed by Google Cloud Secret Manager (no defaults).
- Explicit CORS origin allowlist (never ``*`` with credentials).
- Strict allowlist on ``live_model_location`` and no client-supplied endpoint
  URL (eliminates SSRF / Bearer-token exfiltration).
- Native ADK ``Runner.run_live()`` streaming ``gemini-3.8-live`` (public ``v1``)
  ``video/mp4`` fMP4 chunks directly as binary WebSocket frames.
- Native ADK ``Runner.run_async()`` with ``ResumabilityConfig`` and
  ``ToolConfirmation`` (``/api/chat`` + ``/api/chat/confirm``), paired with
  persisted server-enforced HITL approvals (``/api/approvals/{id}/decide``) for
  live avatar sessions.
- OpenTelemetry distributed tracing, ``structlog`` JSON logging, and
  non-blocking background memory consolidation.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import structlog
from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from google.adk.agents import LiveRequestQueue, RunConfig
from google.adk.agents.run_config import StreamingMode
from google.adk.artifacts import InMemoryArtifactService
from google.adk.flows.llm_flows.request_confirmation import (
    REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
)
from google.adk.runners import Runner
from google.adk.sessions import BaseSessionService
from google.adk.tools.tool_confirmation import ToolConfirmation
from google.genai import types
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field

from app.agent import build_live_app, build_text_app
from app.config import (
    ALLOWED_LIVE_LOCATIONS,
    APP_NAME,
    ASSETS_DIR,
    AUTH_COOKIE_NAME,
    BUILTIN_AVATARS,
    BUILTIN_VOICES,
    FRONTEND_DIR,
    PRESET_AVATAR_FILES,
    Settings,
    get_settings,
)
from app.data.catalog import DEMO_CLIENT_PROFILES, get_seed_loyalty_profile
from app.memory.compaction import build_live_compression_config
from app.memory.worker import MemoryConsolidationJob, MemoryConsolidationWorker
from app.models.router import get_routing_table
from app.models.schemas import export_all_json_schemas
from app.observability.logging import configure_logging, get_logger
from app.observability.pii import PiiRedactor, redact_object, redact_text
from app.observability.tracing import (
    configure_tracing,
    get_tracer,
    set_redacted_attributes,
    shutdown_tracing,
)
from app.plugins.guardrails import detect_prompt_injection
from app.secrets import AuthSecrets, resolve_auth_secrets
from app.storage.base import seed_store_if_empty
from app.storage.embeddings import EmbeddingProvider
from app.storage.factory import (
    build_memory_service,
    build_session_service,
    build_store,
    resolve_agent_engine_id,
)
from app.tools.approvals import decide_pending_approval
from app.tools.bag_tools import (
    add_garment_to_shopping_bag,
    remove_garment_from_shopping_bag,
)
from app.tools.context import RuntimeContainer, bind_request_context, set_runtime
from app.utils.auth import (
    issue_session_token,
    sanitize_client_id,
    verify_password,
    verify_session_token,
)
from app.utils.media import (
    EphemeralMediaCache,
    normalize_avatar_png_bytes,
    normalize_voice_wav_bytes,
)

logger = get_logger("atelier_verve.api")

_PUBLIC_PATHS: frozenset[str] = frozenset(
    {"/health", "/healthz", "/login", "/api/auth/login", "/api/auth/logout"}
)


# ---------------------------------------------------------------------------
# Request Payloads (strict)
# ---------------------------------------------------------------------------


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class LoginRequest(_StrictBody):
    password: str = Field(min_length=1, max_length=256)


class CreateSessionRequest(_StrictBody):
    client_id: str = Field(default="guest-default", max_length=64)


class ChatRequest(_StrictBody):
    client_id: str = Field(default="guest-default", max_length=64)
    session_id: str | None = Field(default=None, max_length=128)
    message: str = Field(min_length=1, max_length=4000)


class ChatConfirmRequest(_StrictBody):
    client_id: str = Field(max_length=64)
    session_id: str = Field(min_length=1, max_length=128)
    invocation_id: str = Field(min_length=1, max_length=128)
    function_call_id: str = Field(min_length=1, max_length=128)
    approved: bool
    note: str = Field(default="", max_length=240)


class ApprovalDecisionRequest(_StrictBody):
    client_id: str = Field(max_length=64)
    approved: bool
    note: str = Field(default="", max_length=240)


class BagAddRequest(_StrictBody):
    client_id: str = Field(max_length=64)
    session_id: str = Field(default="ui-direct", max_length=128)
    product_id: str = Field(min_length=3, max_length=32)
    size: str = Field(min_length=1, max_length=20)
    quantity: int = Field(default=1, ge=1, le=5)


class BagRemoveRequest(_StrictBody):
    client_id: str = Field(max_length=64)
    session_id: str = Field(default="ui-direct", max_length=128)
    product_id: str = Field(min_length=3, max_length=32)
    size: str | None = Field(default=None, max_length=20)


class AvatarUploadRequest(_StrictBody):
    image_base64: str = Field(min_length=16)
    landscape: bool = False


class VoiceUploadRequest(_StrictBody):
    audio_base64: str = Field(min_length=16)
    filename: str = Field(default="custom_voice.wav", max_length=120)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _current_trace_id() -> str:
    ctx = trace.get_current_span().get_span_context()
    return f"{ctx.trace_id:032x}" if ctx.is_valid else ""


def _decode_b64_payload(raw: str) -> bytes:
    data = raw.split(",", 1)[1] if "," in raw else raw
    return base64.b64decode(data, validate=False)


def _is_cookie_authenticated(
    cookie_value: str | None,
    settings: Settings,
    auth_secrets: AuthSecrets | None,
) -> bool:
    if not settings.auth_required:
        return True
    if auth_secrets is None or not cookie_value:
        return False
    return verify_session_token(cookie_value, auth_secrets)


def _is_https_request(request: Request) -> bool:
    return (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )


async def _ensure_session(
    session_service: BaseSessionService,
    *,
    client_id: str,
    requested_session_id: str | None,
) -> str:
    """Fetches an existing ADK session or creates a new server-assigned one."""
    if requested_session_id:
        with contextlib.suppress(Exception):
            existing = await session_service.get_session(
                app_name=APP_NAME,
                user_id=client_id,
                session_id=requested_session_id,
            )
            if existing is not None:
                return existing.id

    # Omit session_id so VertexAiSessionService can assign its own numeric ID.
    created = await session_service.create_session(
        app_name=APP_NAME,
        user_id=client_id,
        state={"client_id": client_id},
    )
    return created.id


def _format_confirmation_summary(tool_name: str, tool_args: Any) -> str:
    """Builds a human-friendly HITL modal summary for native ADK confirmations."""
    args = tool_args if isinstance(tool_args, dict) else {}
    if tool_name == "apply_vip_loyalty_discount":
        code = str(args.get("promo_code", "VIP")).upper()
        pct = args.get("discount_percent", "")
        reason = str(args.get("reason", "")).strip()
        suffix = f" ({reason})" if reason else ""
        return f"Apply high-value VIP discount {code} for {pct}% off{suffix}."
    if tool_name == "submit_checkout_order":
        method = str(args.get("delivery_method", "standard_courier")).replace("_", " ")
        return (
            f"Submit your synthetic checkout order via {method} "
            "(no real payment will be charged)."
        )
    if tool_name == "clear_entire_shopping_bag":
        return "Clear all items and any active promo code from your shopping bag."
    return f"Please confirm execution of '{tool_name}' before Atelier Verve proceeds."


def _extract_confirmation_requests(event: Any) -> list[dict[str, Any]]:
    """Extracts native ADK ``adk_request_confirmation`` calls from an event."""
    found: list[dict[str, Any]] = []
    content = getattr(event, "content", None)
    if not content or not getattr(content, "parts", None):
        return found
    for part in content.parts:
        fc = getattr(part, "function_call", None)
        if fc is None or fc.name != REQUEST_CONFIRMATION_FUNCTION_CALL_NAME:
            continue
        args = dict(fc.args or {})
        orig = (
            args.get("originalFunctionCall") or args.get("original_function_call") or {}
        )
        tc = args.get("toolConfirmation") or args.get("tool_confirmation") or {}
        tool_name = str(orig.get("name", "high_stakes_action"))
        tool_args = redact_object(orig.get("args") or {})
        raw_hint = str(tc.get("hint") or "").strip()
        if not raw_hint or "FunctionResponse" in raw_hint:
            hint = _format_confirmation_summary(tool_name, tool_args)
        else:
            hint = raw_hint
        found.append(
            {
                "kind": "adk_confirmation",
                "invocation_id": str(getattr(event, "invocation_id", "") or ""),
                "function_call_id": str(fc.id or ""),
                "action_type": tool_name,
                "payload": tool_args,
                "summary": redact_text(hint),
            }
        )
    return found


def _build_avatar_config(
    *,
    avatar_mode: str,
    fallback_avatar: str,
    media_cache: EphemeralMediaCache,
    preset_bytes: dict[str, bytes],
) -> tuple[types.AvatarConfig, bool, str]:
    """Resolves ``(AvatarConfig, is_custom, label)`` from a validated mode string."""
    safe_fallback = fallback_avatar if fallback_avatar in BUILTIN_AVATARS else "Ben"

    if avatar_mode.startswith("builtin:"):
        name = avatar_mode.split(":", 1)[1]
        chosen = name if name in BUILTIN_AVATARS else safe_fallback
        return types.AvatarConfig(avatar_name=chosen), False, f"builtin:{chosen}"

    if avatar_mode.startswith("preset:"):
        preset_id = avatar_mode.split(":", 1)[1]
        raw = preset_bytes.get(preset_id)
        if raw is not None:
            return (
                types.AvatarConfig(
                    customized_avatar=types.CustomizedAvatar(
                        image_mime_type="image/png",
                        image_data=raw,
                    )
                ),
                True,
                f"preset:{preset_id}",
            )

    if avatar_mode.startswith("upload:"):
        media_id = avatar_mode.split(":", 1)[1]
        cached = media_cache.get(media_id, expected_kind="avatar")
        if cached is not None:
            return (
                types.AvatarConfig(
                    customized_avatar=types.CustomizedAvatar(
                        image_mime_type=cached.mime_type,
                        image_data=cached.data,
                    )
                ),
                True,
                "upload:custom_avatar",
            )

    return (
        types.AvatarConfig(avatar_name=safe_fallback),
        False,
        f"builtin:{safe_fallback}",
    )


def _build_speech_config(
    *,
    voice_mode: str,
    settings: Settings,
    media_cache: EphemeralMediaCache,
) -> tuple[types.SpeechConfig, str]:
    """Resolves ``(SpeechConfig, label)`` for prebuilt or session-scoped custom voice."""
    if voice_mode.startswith("upload:"):
        media_id = voice_mode.split(":", 1)[1]
        cached = media_cache.get(media_id, expected_kind="voice")
        if cached is not None:
            return (
                types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        replicated_voice_config=types.ReplicatedVoiceConfig(
                            mime_type="audio/wav",
                            voice_sample_audio=cached.data,
                        )
                    ),
                    language_code=settings.default_language_code,
                ),
                "upload:custom_voice",
            )

    name = (
        voice_mode.split(":", 1)[1] if voice_mode.startswith("builtin:") else voice_mode
    )
    chosen = name if name in BUILTIN_VOICES else settings.default_voice_name
    return (
        types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=chosen)
            ),
            language_code=settings.default_language_code,
        ),
        f"builtin:{chosen}",
    )


def _build_live_run_config(
    *,
    settings: Settings,
    avatar_config: types.AvatarConfig,
    speech_config: types.SpeechConfig,
) -> RunConfig:
    return RunConfig(
        streaming_mode=StreamingMode.BIDI,
        response_modalities=[types.Modality.VIDEO],
        avatar_config=avatar_config,
        speech_config=speech_config,
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        context_window_compression=build_live_compression_config(settings),
        session_resumption=types.SessionResumptionConfig(transparent=True),
    )


def _is_custom_avatar_rejection(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    if "wav" in text or "voice" in text:
        return False
    return any(
        token in text
        for token in (
            "invalid_argument",
            "1007",
            "1008",
            "avatar",
            "allowlist",
            "not enabled",
            "permission",
            "unsupported",
        )
    )


async def _collect_text_turn(
    runner: Runner,
    *,
    client_id: str,
    session_id: str,
    new_message: types.Content,
    invocation_id: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Drains a ``Runner.run_async()`` invocation into reply text and HITL prompts."""
    reply_chunks: list[str] = []
    confirmations: list[dict[str, Any]] = []

    async for event in runner.run_async(
        user_id=client_id,
        session_id=session_id,
        invocation_id=invocation_id,
        new_message=new_message,
    ):
        confirmations.extend(_extract_confirmation_requests(event))
        if getattr(event, "partial", False):
            continue
        content = getattr(event, "content", None)
        if not content or not getattr(content, "parts", None):
            continue
        if getattr(event, "author", "") == "user":
            continue
        for part in content.parts:
            if getattr(part, "thought", False):
                continue
            text = getattr(part, "text", None)
            if text and text.strip():
                reply_chunks.append(text.strip())

    reply = "\n\n".join(reply_chunks).strip()
    if not reply and confirmations:
        names = ", ".join(c["action_type"] for c in confirmations)
        reply = (
            f"Before I proceed with {names}, please review and click Approve or "
            "Reject in the confirmation dialog."
        )
    return reply, confirmations


# ---------------------------------------------------------------------------
# Application Factory
# ---------------------------------------------------------------------------


def create_app(
    settings: Settings | None = None,
    *,
    auth_secrets: AuthSecrets | None = None,
    text_runner_override: Any | None = None,
) -> FastAPI:
    """Creates the configured FastAPI application for Atelier Verve."""
    cfg = settings or get_settings()
    cfg.apply_privacy_env_defaults()
    configure_logging(
        level=cfg.log_level,
        project_id=cfg.resolved_project_id,
        service_name=cfg.otel_service_name,
    )

    @contextlib.asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        # Fail closed at startup if required auth secrets are missing/invalid.
        resolved_secrets = auth_secrets or resolve_auth_secrets(cfg)
        fastapi_app.state.auth_secrets = resolved_secrets
        logger.info(
            "auth.configured",
            auth_required=cfg.auth_required,
            secret_source=resolved_secrets.source,
        )

        # Pre-load bundled synthetic preset avatar bytes in RAM.
        preset_bytes: dict[str, bytes] = {}
        for preset_id, meta in PRESET_AVATAR_FILES.items():
            fpath = ASSETS_DIR / meta["filename"]
            if fpath.exists():
                preset_bytes[preset_id] = fpath.read_bytes()
        fastapi_app.state.preset_bytes = preset_bytes
        fastapi_app.state.media_cache = EphemeralMediaCache(
            ttl_seconds=cfg.custom_media_ttl_seconds
        )

        # Resolve Agent Engine ID once if either sessions or memory bank uses it.
        agent_engine_id: str | None = None
        if cfg.session_backend == "agent_engine" or cfg.memory_backend == "memory_bank":
            agent_engine_id = await asyncio.to_thread(resolve_agent_engine_id, cfg)

        embedder = EmbeddingProvider(cfg)
        store = build_store(cfg, embedder)
        await store.initialize()
        seeded = await seed_store_if_empty(store, embedder)
        if seeded:
            logger.info(
                "catalog.seeded",
                backend=store.backend_name,
                item_count=seeded,
            )

        session_service = build_session_service(cfg, agent_engine_id=agent_engine_id)
        memory_service, memory_backend = build_memory_service(
            cfg, store, agent_engine_id=agent_engine_id
        )
        pii_redactor = PiiRedactor(
            dlp_enabled=cfg.dlp_enabled,
            project_id=cfg.resolved_project_id,
        )
        memory_worker = MemoryConsolidationWorker(
            settings=cfg,
            store=store,
            pii_redactor=pii_redactor,
            memory_service=memory_service,
            memory_backend=memory_backend,
        )
        memory_worker.start()

        runtime = RuntimeContainer(
            settings=cfg,
            store=store,
            embedder=embedder,
            pii_redactor=pii_redactor,
            memory_service=memory_service,
            memory_backend=memory_backend,
            memory_worker=memory_worker,
            agent_engine_id=agent_engine_id,
        )
        set_runtime(runtime)

        artifact_service = InMemoryArtifactService()
        text_runner = text_runner_override or Runner(
            app=build_text_app(cfg),
            session_service=session_service,
            memory_service=memory_service,
            artifact_service=artifact_service,
        )

        fastapi_app.state.runtime = runtime
        fastapi_app.state.session_service = session_service
        fastapi_app.state.artifact_service = artifact_service
        fastapi_app.state.text_runner = text_runner
        live_runners: dict[str, Runner] = {}
        fastapi_app.state.live_runners = live_runners

        logger.info(
            "server.ready",
            storage_backend=store.backend_name,
            session_backend=cfg.session_backend,
            memory_backend=memory_backend,
            live_model=cfg.live_model_id,
            fast_model=cfg.fast_model_id,
            planning_model=cfg.planning_model_id,
            lightweight_model=cfg.lightweight_model_id,
            model_armor_enabled=bool(cfg.model_armor_template_name.strip()),
            dlp_enabled=pii_redactor.dlp_enabled,
        )
        try:
            yield
        finally:
            await memory_worker.stop(timeout_seconds=5.0)
            await store.close()
            set_runtime(None)
            shutdown_tracing()

    fastapi_app = FastAPI(
        title="Atelier Verve Live Agent",
        description="ADK multi-agent luxury personal stylist with Gemini 3.8 Live Avatar.",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    fastapi_app.state.settings = cfg
    fastapi_app.state.auth_secrets = auth_secrets

    if cfg.trace_exporter != "none":
        configure_tracing(cfg, fastapi_app=fastapi_app)

    # Explicit CORS allowlist only; never allow "*" with credentials.
    if cfg.cors_origins:
        fastapi_app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Content-Type", "X-Requested-With"],
        )

    @fastapi_app.middleware("http")
    async def auth_and_security_middleware(
        request: Request, call_next: Any
    ) -> Response:
        path = request.url.path
        if request.method == "OPTIONS" or path in _PUBLIC_PATHS:
            response = await call_next(request)
        else:
            secrets_obj: AuthSecrets | None = getattr(
                request.app.state, "auth_secrets", None
            )
            if cfg.auth_required and secrets_obj is None:
                return JSONResponse(
                    {"error": "Server authentication is not configured."},
                    status_code=503,
                )
            cookie = request.cookies.get(AUTH_COOKIE_NAME)
            if not _is_cookie_authenticated(cookie, cfg, secrets_obj):
                if path == "/" or path.endswith(".html"):
                    return FileResponse(
                        FRONTEND_DIR / "login.html",
                        headers={"Cache-Control": "no-store"},
                    )
                return JSONResponse(
                    {"error": "Authentication required", "authenticated": False},
                    status_code=401,
                )
            response = await call_next(request)

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        return response

    def _get_live_runner(location: str) -> Runner:
        runners: dict[str, Runner] = fastapi_app.state.live_runners
        if location not in runners:
            runtime: RuntimeContainer = fastapi_app.state.runtime
            runners[location] = Runner(
                app=build_live_app(cfg, live_location_override=location),
                session_service=fastapi_app.state.session_service,
                memory_service=runtime.memory_service,
                artifact_service=fastapi_app.state.artifact_service,
            )
        return runners[location]

    # --- Health & Auth Routes ---

    # Expose both /health (reachable through Cloud Run's Google Front End, which
    # reserves /*z paths externally) and /healthz (local/container probes).
    @fastapi_app.get("/health")
    @fastapi_app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": cfg.otel_service_name}

    @fastapi_app.get("/login")
    async def serve_login(request: Request) -> Response:
        secrets_obj = getattr(request.app.state, "auth_secrets", None)
        if _is_cookie_authenticated(
            request.cookies.get(AUTH_COOKIE_NAME), cfg, secrets_obj
        ):
            return RedirectResponse(url="/", status_code=302)
        return FileResponse(
            FRONTEND_DIR / "login.html",
            headers={"Cache-Control": "no-store"},
        )

    @fastapi_app.post("/api/auth/login")
    async def auth_login(body: LoginRequest, request: Request) -> JSONResponse:
        if not cfg.auth_required:
            return JSONResponse({"ok": True, "auth_required": False})
        secrets_obj: AuthSecrets | None = getattr(
            request.app.state, "auth_secrets", None
        )
        if secrets_obj is None:
            return JSONResponse(
                {"ok": False, "error": "Authentication is not configured."},
                status_code=503,
            )
        if not verify_password(body.password, secrets_obj):
            logger.warning("auth.login_failed")
            return JSONResponse(
                {"ok": False, "error": "Invalid password. Please try again."},
                status_code=401,
            )
        token = issue_session_token(
            secrets_obj, ttl_seconds=cfg.session_cookie_ttl_seconds
        )
        resp = JSONResponse({"ok": True})
        resp.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=token,
            max_age=cfg.session_cookie_ttl_seconds,
            path="/",
            httponly=True,
            samesite="lax",
            secure=_is_https_request(request),
        )
        logger.info("auth.login_succeeded")
        return resp

    @fastapi_app.post("/api/auth/logout")
    async def auth_logout() -> JSONResponse:
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
        return resp

    @fastapi_app.get("/")
    async def serve_index() -> FileResponse:
        return FileResponse(
            FRONTEND_DIR / "index.html",
            headers={"Cache-Control": "no-store"},
        )

    # --- Config, Catalog, State & Schemas ---

    @fastapi_app.get("/api/config")
    async def get_config() -> dict[str, Any]:
        runtime: RuntimeContainer = fastapi_app.state.runtime
        presets = []
        for preset_id, meta in PRESET_AVATAR_FILES.items():
            fpath = ASSETS_DIR / meta["filename"]
            if fpath.exists():
                presets.append(
                    {
                        "id": preset_id,
                        "label": meta["label"],
                        "subtitle": meta["subtitle"],
                        "url": f"/frontend/assets/{meta['filename']}",
                        "resolution": "704x1280",
                        "size_kb": round(fpath.stat().st_size / 1024, 1),
                    }
                )
        routing = {
            tier.value: {
                "model_id": spec.model_id,
                "location": spec.location,
                "api_version": spec.api_version,
                "rationale": spec.rationale,
            }
            for tier, spec in get_routing_table(cfg).items()
        }
        return {
            "brand": "Atelier Verve",
            "stylist": "Julian",
            "auth_required": cfg.auth_required,
            "live_locations": sorted(ALLOWED_LIVE_LOCATIONS),
            "default_live_location": cfg.live_model_location,
            "live_api_endpoint_template": (
                f"wss://{{location}}-aiplatform.googleapis.com/ws/"
                f"google.cloud.aiplatform.{cfg.live_api_version}.LlmBidiService/BidiGenerateContent"
            ),
            "builtin_avatars": list(BUILTIN_AVATARS),
            "default_avatar": cfg.default_avatar_name,
            "builtin_voices": list(BUILTIN_VOICES),
            "default_voice": cfg.default_voice_name,
            "presets": presets,
            "enable_custom_media_upload": cfg.enable_custom_media_upload,
            "demo_profiles": [
                {
                    "client_id": p["client_id"],
                    "display_label": p["display_label"],
                    "loyalty_tier": p["loyalty_tier"],
                }
                for p in DEMO_CLIENT_PROFILES.values()
            ],
            "model_routing": routing,
            "backends": {
                "storage": runtime.store.backend_name,
                "session": cfg.session_backend,
                "memory": runtime.memory_backend,
                "embedding_mode": cfg.embedding_mode,
                "model_armor_enabled": bool(cfg.model_armor_template_name.strip()),
                "dlp_enabled": runtime.pii_redactor.dlp_enabled,
                "trace_exporter": cfg.trace_exporter,
            },
            "hitl_policy": {
                "discount_approval_threshold_percent": cfg.hitl_discount_threshold_percent,
                "max_discount_percent": cfg.max_discount_percent,
                "gated_actions": [
                    "submit_checkout_order",
                    "clear_entire_shopping_bag",
                    f"apply_vip_loyalty_discount (>{cfg.hitl_discount_threshold_percent}%)",
                ],
            },
        }

    @fastapi_app.get("/api/schemas")
    async def get_schemas() -> dict[str, Any]:
        return {"schemas": export_all_json_schemas()}

    @fastapi_app.get("/api/catalog")
    async def get_catalog(
        q: str = Query(default="", max_length=300),
        category: str = Query(default="all", max_length=40),
        max_price_usd: int | None = Query(default=None, ge=100, le=50000),
    ) -> dict[str, Any]:
        runtime: RuntimeContainer = fastapi_app.state.runtime
        if q.strip() or category != "all" or max_price_usd is not None:
            summaries, backend = await runtime.store.search_garments(
                q, category=category, max_price_usd=max_price_usd, limit=10
            )
            return {
                "retrieval_backend": backend,
                "items": [s.model_dump(mode="json") for s in summaries],
            }
        garments = await runtime.store.list_garments()
        return {
            "retrieval_backend": runtime.store.backend_name,
            "items": [g.model_dump(mode="json") for g in garments],
        }

    @fastapi_app.get("/api/state")
    async def get_client_state(
        client_id: str = Query(default="guest-default", max_length=64),
    ) -> dict[str, Any]:
        runtime: RuntimeContainer = fastapi_app.state.runtime
        cid = sanitize_client_id(client_id)
        bag, orders, memories, pending = await asyncio.gather(
            runtime.store.get_bag(cid),
            runtime.store.list_orders(cid, limit=10),
            runtime.store.list_memories(cid, limit=15),
            runtime.store.list_pending_approvals(cid),
        )
        profile = get_seed_loyalty_profile(cid)
        return {
            "client_id": cid,
            "bag": bag.model_dump(mode="json"),
            "orders": [o.model_dump(mode="json") for o in orders],
            "memories": [m.model_dump(mode="json") for m in memories],
            "seed_preferences": profile["seed_preferences"],
            "loyalty_profile": profile,
            "pending_approvals": [p.model_dump(mode="json") for p in pending],
            "memory_backend": runtime.memory_backend,
        }

    @fastapi_app.post("/api/bag/add")
    async def api_bag_add(body: BagAddRequest) -> JSONResponse:
        cid = sanitize_client_id(body.client_id)
        with bind_request_context(
            client_id=cid, session_id=body.session_id, mode="text"
        ):
            result = await add_garment_to_shopping_bag(
                product_id=body.product_id,
                size=body.size,
                quantity=body.quantity,
            )
        status_code = 200 if result.get("status") == "success" else 400
        return JSONResponse(result, status_code=status_code)

    @fastapi_app.post("/api/bag/remove")
    async def api_bag_remove(body: BagRemoveRequest) -> JSONResponse:
        cid = sanitize_client_id(body.client_id)
        with bind_request_context(
            client_id=cid, session_id=body.session_id, mode="text"
        ):
            result = await remove_garment_from_shopping_bag(
                product_id=body.product_id,
                size=body.size,
            )
        status_code = 200 if result.get("status") == "success" else 400
        return JSONResponse(result, status_code=status_code)

    # --- Session-Scoped Custom Media Uploads (never written to disk) ---

    @fastapi_app.post("/api/media/avatar")
    async def upload_custom_avatar(body: AvatarUploadRequest) -> dict[str, Any]:
        if not cfg.enable_custom_media_upload:
            raise HTTPException(
                status_code=403,
                detail="Custom media uploads are disabled (ENABLE_CUSTOM_MEDIA_UPLOAD=false).",
            )
        try:
            raw = _decode_b64_payload(body.image_base64)
            png_bytes, (width, height) = await asyncio.to_thread(
                normalize_avatar_png_bytes, raw, landscape=body.landscape
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        cache: EphemeralMediaCache = fastapi_app.state.media_cache
        media_id = cache.put(kind="avatar", mime_type="image/png", data=png_bytes)
        preview_b64 = base64.b64encode(png_bytes).decode("ascii")
        logger.info(
            "media.avatar_cached",
            media_id=media_id,
            width=width,
            height=height,
            size_kb=round(len(png_bytes) / 1024, 1),
        )
        return {
            "media_id": media_id,
            "width": width,
            "height": height,
            "size_kb": round(len(png_bytes) / 1024, 1),
            "preview_data_url": f"data:image/png;base64,{preview_b64}",
            "ephemeral": True,
        }

    @fastapi_app.post("/api/media/voice")
    async def upload_custom_voice(body: VoiceUploadRequest) -> dict[str, Any]:
        if not cfg.enable_custom_media_upload:
            raise HTTPException(
                status_code=403,
                detail="Custom media uploads are disabled (ENABLE_CUSTOM_MEDIA_UPLOAD=false).",
            )
        try:
            raw = _decode_b64_payload(body.audio_base64)
            wav_bytes, duration_sec = await asyncio.to_thread(
                normalize_voice_wav_bytes, raw
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        cache: EphemeralMediaCache = fastapi_app.state.media_cache
        media_id = cache.put(kind="voice", mime_type="audio/wav", data=wav_bytes)
        preview_b64 = base64.b64encode(wav_bytes).decode("ascii")
        logger.info(
            "media.voice_cached",
            media_id=media_id,
            duration_sec=duration_sec,
            size_kb=round(len(wav_bytes) / 1024, 1),
        )
        return {
            "media_id": media_id,
            "filename": redact_text(body.filename)[:80],
            "duration_sec": duration_sec,
            "size_kb": round(len(wav_bytes) / 1024, 1),
            "preview_data_url": f"data:audio/wav;base64,{preview_b64}",
            "ephemeral": True,
        }

    # --- ADK Sessions, Text Chat & Native HITL Confirmation ---

    @fastapi_app.post("/api/sessions")
    async def create_session(body: CreateSessionRequest) -> dict[str, str]:
        cid = sanitize_client_id(body.client_id)
        sid = await _ensure_session(
            fastapi_app.state.session_service,
            client_id=cid,
            requested_session_id=None,
        )
        logger.info("session.created", client_id=cid, session_id=sid)
        return {"client_id": cid, "session_id": sid}

    @fastapi_app.post("/api/chat")
    async def chat_turn(body: ChatRequest) -> dict[str, Any]:
        runtime: RuntimeContainer = fastapi_app.state.runtime
        cid = sanitize_client_id(body.client_id)
        started = time.perf_counter()
        tracer = get_tracer("atelier_verve.api")

        with tracer.start_as_current_span("http.chat.turn") as span:
            sid = await _ensure_session(
                fastapi_app.state.session_service,
                client_id=cid,
                requested_session_id=body.session_id,
            )
            trace_id = _current_trace_id()
            set_redacted_attributes(
                span,
                {
                    "atelier.client_id": cid,
                    "atelier.session_id": sid,
                    "atelier.mode": "text",
                },
            )
            ui_events: list[dict[str, Any]] = []
            structlog.contextvars.bind_contextvars(
                client_id=cid, session_id=sid, mode="text"
            )
            try:
                with bind_request_context(
                    client_id=cid,
                    session_id=sid,
                    mode="text",
                    ui_collector=ui_events,
                ):
                    msg = types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=body.message)],
                    )
                    reply, confirmations = await _collect_text_turn(
                        fastapi_app.state.text_runner,
                        client_id=cid,
                        session_id=sid,
                        new_message=msg,
                    )
            finally:
                structlog.contextvars.clear_contextvars()

            # Non-blocking async memory consolidation (never delays HTTP response).
            if runtime.memory_worker is not None:
                runtime.memory_worker.enqueue(
                    MemoryConsolidationJob(
                        client_id=cid,
                        session_id=sid,
                        user_text=body.message,
                        assistant_text=reply,
                        source="text",
                    )
                )

            bag = await runtime.store.get_bag(cid)
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            span.set_attribute("atelier.duration_ms", duration_ms)
            span.set_attribute("atelier.pending_confirmations", len(confirmations))
            logger.info(
                "chat.turn_completed",
                client_id=cid,
                session_id=sid,
                duration_ms=duration_ms,
                ui_event_count=len(ui_events),
                pending_confirmations=len(confirmations),
            )
            return {
                "client_id": cid,
                "session_id": sid,
                "reply": reply,
                "ui_events": ui_events,
                "pending_confirmations": confirmations,
                "bag": bag.model_dump(mode="json"),
                "trace_id": trace_id,
                "duration_ms": duration_ms,
            }

    @fastapi_app.post("/api/chat/confirm")
    async def chat_confirm(body: ChatConfirmRequest) -> dict[str, Any]:
        """Resumes a paused ADK ``run_async`` turn with a native ``ToolConfirmation``."""
        runtime: RuntimeContainer = fastapi_app.state.runtime
        cid = sanitize_client_id(body.client_id)
        clean_note = redact_text(body.note).strip()[:240]
        tracer = get_tracer("atelier_verve.api")

        with tracer.start_as_current_span("http.chat.confirm") as span:
            set_redacted_attributes(
                span,
                {
                    "atelier.client_id": cid,
                    "atelier.session_id": body.session_id,
                    "hitl.approved": body.approved,
                    "hitl.function_call_id": body.function_call_id,
                },
            )
            confirmation = ToolConfirmation(
                confirmed=body.approved,
                payload={"note": clean_note} if clean_note else None,
            )
            resume_msg = types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=body.function_call_id,
                            name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
                            response=confirmation.model_dump(exclude_none=True),
                        )
                    )
                ],
            )
            ui_events: list[dict[str, Any]] = []
            with bind_request_context(
                client_id=cid,
                session_id=body.session_id,
                mode="text",
                ui_collector=ui_events,
            ):
                reply, confirmations = await _collect_text_turn(
                    fastapi_app.state.text_runner,
                    client_id=cid,
                    session_id=body.session_id,
                    invocation_id=body.invocation_id,
                    new_message=resume_msg,
                )

            bag = await runtime.store.get_bag(cid)
            orders = await runtime.store.list_orders(cid, limit=10)
            logger.info(
                "hitl.adk_confirmation_resumed",
                client_id=cid,
                session_id=body.session_id,
                approved=body.approved,
                function_call_id=body.function_call_id,
            )
            return {
                "client_id": cid,
                "session_id": body.session_id,
                "reply": reply,
                "ui_events": ui_events,
                "pending_confirmations": confirmations,
                "bag": bag.model_dump(mode="json"),
                "orders": [o.model_dump(mode="json") for o in orders],
                "trace_id": _current_trace_id(),
            }

    @fastapi_app.post("/api/approvals/{approval_id}/decide")
    async def decide_approval(
        approval_id: str, body: ApprovalDecisionRequest
    ) -> dict[str, Any]:
        """Executes or rejects a persisted HITL approval (used in Live Avatar mode)."""
        runtime: RuntimeContainer = fastapi_app.state.runtime
        cid = sanitize_client_id(body.client_id)
        try:
            record = await decide_pending_approval(
                runtime.store,
                cfg,
                approval_id=approval_id,
                client_id=cid,
                approved=body.approved,
                decision_note=body.note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        # Notify the active Live Avatar stream so Julian acknowledges aloud.
        live_queue = runtime.ui_bus.get_live_queue(record.session_id)
        if live_queue is not None:
            outcome_msg = (record.result or {}).get("message", record.status)
            verdict_word = "APPROVED" if body.approved else "REJECTED"
            with contextlib.suppress(Exception):
                live_queue.send_content(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_text(
                                text=(
                                    f"[Client UI confirmation] I {verdict_word} "
                                    f"approval {record.approval_id} ({record.action_type}). "
                                    f"Server outcome: {outcome_msg} "
                                    "Please acknowledge briefly in one sentence without "
                                    "calling that tool again."
                                )
                            )
                        ],
                    )
                )

        bag = await runtime.store.get_bag(cid)
        orders = await runtime.store.list_orders(cid, limit=10)
        return {
            "approval": record.model_dump(mode="json"),
            "bag": bag.model_dump(mode="json"),
            "orders": [o.model_dump(mode="json") for o in orders],
        }

    # --- Live Avatar Bidirectional WebSocket (ADK Runner.run_live) ---

    @fastapi_app.websocket("/ws/live")
    async def websocket_live(ws: WebSocket) -> None:
        secrets_obj: AuthSecrets | None = getattr(ws.app.state, "auth_secrets", None)
        if not _is_cookie_authenticated(
            ws.cookies.get(AUTH_COOKIE_NAME), cfg, secrets_obj
        ):
            await ws.close(code=1008, reason="Authentication required")
            return

        requested_loc = (
            ws.query_params.get("location", cfg.live_model_location).strip().lower()
        )
        if requested_loc not in ALLOWED_LIVE_LOCATIONS:
            await ws.close(code=1008, reason="Unsupported live model region")
            return

        # Reject any unexpected legacy endpoint override parameter explicitly.
        if "endpoint" in ws.query_params:
            await ws.close(code=1008, reason="Custom endpoints are not permitted")
            return

        await ws.accept()
        runtime: RuntimeContainer = ws.app.state.runtime
        media_cache: EphemeralMediaCache = ws.app.state.media_cache
        preset_bytes: dict[str, bytes] = ws.app.state.preset_bytes

        cid = sanitize_client_id(ws.query_params.get("client_id"))
        req_sid = ws.query_params.get("session_id") or None
        avatar_mode = ws.query_params.get(
            "avatar_mode", f"builtin:{cfg.default_avatar_name}"
        )
        fallback_avatar = ws.query_params.get(
            "fallback_avatar", cfg.default_avatar_name
        )
        if fallback_avatar not in BUILTIN_AVATARS:
            fallback_avatar = cfg.default_avatar_name
        voice_mode = ws.query_params.get(
            "voice_mode", f"builtin:{cfg.default_voice_name}"
        )

        sid = await _ensure_session(
            ws.app.state.session_service,
            client_id=cid,
            requested_session_id=req_sid,
        )

        avatar_cfg, is_custom_avatar, avatar_label = _build_avatar_config(
            avatar_mode=avatar_mode,
            fallback_avatar=fallback_avatar,
            media_cache=media_cache,
            preset_bytes=preset_bytes,
        )
        speech_cfg, voice_label = _build_speech_config(
            voice_mode=voice_mode,
            settings=cfg,
            media_cache=media_cache,
        )

        send_lock = asyncio.Lock()
        closed = False

        async def _send_json(payload: dict[str, Any]) -> None:
            if closed:
                return
            async with send_lock:
                with contextlib.suppress(Exception):
                    await ws.send_text(json.dumps(payload))

        async def _send_bytes(data: bytes) -> None:
            if closed:
                return
            async with send_lock:
                with contextlib.suppress(Exception):
                    await ws.send_bytes(data)

        live_queue = LiveRequestQueue()
        ui_queue = runtime.ui_bus.subscribe(sid)
        runtime.ui_bus.register_live_queue(sid, live_queue)
        runner = _get_live_runner(requested_loc)
        tracer = get_tracer("atelier_verve.live")

        pending_user_utterances: list[str] = []
        pending_model_utterances: list[str] = []

        def _flush_memory_job() -> None:
            if not pending_user_utterances or runtime.memory_worker is None:
                pending_model_utterances.clear()
                return
            user_text = " ".join(pending_user_utterances).strip()
            model_text = " ".join(pending_model_utterances).strip()
            pending_user_utterances.clear()
            pending_model_utterances.clear()
            if user_text and not user_text.startswith("[Client UI confirmation]"):
                runtime.memory_worker.enqueue(
                    MemoryConsolidationJob(
                        client_id=cid,
                        session_id=sid,
                        user_text=user_text,
                        assistant_text=model_text,
                        source="live",
                    )
                )

        async def _forward_ui_events() -> None:
            while not closed:
                ev = await ui_queue.get()
                await _send_json(ev)

        async def _run_downstream_once(
            run_cfg: RunConfig, queue: LiveRequestQueue
        ) -> int:
            video_frames = 0
            with bind_request_context(client_id=cid, session_id=sid, mode="live"):
                async for event in runner.run_live(
                    user_id=cid,
                    session_id=sid,
                    live_request_queue=queue,
                    run_config=run_cfg,
                ):
                    if getattr(event, "interrupted", False):
                        await _send_json({"type": "interrupted"})

                    in_tr = getattr(event, "input_transcription", None)
                    if in_tr is not None and getattr(in_tr, "text", None):
                        finished = bool(getattr(in_tr, "finished", False))
                        await _send_json(
                            {
                                "type": "input_transcription",
                                "text": in_tr.text,
                                "finished": finished,
                            }
                        )
                        if finished:
                            pending_user_utterances.append(in_tr.text.strip())

                    out_tr = getattr(event, "output_transcription", None)
                    if out_tr is not None and getattr(out_tr, "text", None):
                        finished = bool(getattr(out_tr, "finished", False))
                        await _send_json(
                            {
                                "type": "output_transcription",
                                "text": out_tr.text,
                                "finished": finished,
                            }
                        )
                        if finished:
                            pending_model_utterances.append(out_tr.text.strip())

                    content = getattr(event, "content", None)
                    if content and getattr(content, "parts", None):
                        for part in content.parts:
                            inline = getattr(part, "inline_data", None)
                            if inline is None or not getattr(inline, "data", None):
                                continue
                            mime = getattr(inline, "mime_type", "") or "video/mp4"
                            raw_bytes = inline.data
                            if mime.startswith("video/"):
                                video_frames += 1
                                await _send_bytes(raw_bytes)
                            elif mime.startswith("audio/"):
                                await _send_json(
                                    {
                                        "type": "audio",
                                        "mime_type": mime,
                                        "data": base64.b64encode(raw_bytes).decode(
                                            "ascii"
                                        ),
                                    }
                                )
                            elif mime.startswith("image/"):
                                await _send_json(
                                    {
                                        "type": "image",
                                        "mime_type": mime,
                                        "data": base64.b64encode(raw_bytes).decode(
                                            "ascii"
                                        ),
                                    }
                                )

                    if getattr(event, "turn_complete", False):
                        _flush_memory_job()
                        await _send_json({"type": "turn_complete"})
            return video_frames

        async def _downstream() -> None:
            nonlocal live_queue
            run_cfg = _build_live_run_config(
                settings=cfg, avatar_config=avatar_cfg, speech_config=speech_cfg
            )
            try:
                await _run_downstream_once(run_cfg, live_queue)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if is_custom_avatar and _is_custom_avatar_rejection(exc):
                    logger.warning(
                        "live.custom_avatar_fallback",
                        client_id=cid,
                        session_id=sid,
                        fallback_avatar=fallback_avatar,
                        error_type=type(exc).__name__,
                    )
                    await _send_json(
                        {
                            "type": "notice",
                            "message": (
                                "Custom avatar is not enabled for this project "
                                f"(allowlist-gated). Switched automatically to "
                                f"built-in avatar '{fallback_avatar}'."
                            ),
                        }
                    )
                    await _send_json({"type": "stream_reset"})
                    fallback_queue = LiveRequestQueue()
                    live_queue = fallback_queue
                    runtime.ui_bus.register_live_queue(sid, fallback_queue)
                    fallback_queue.send_content(
                        types.Content(
                            role="user",
                            parts=[
                                types.Part.from_text(
                                    text=(
                                        "Greet me warmly in one short sentence as "
                                        "Julian, welcoming me to Atelier Verve. "
                                        "Do not call any tools on this greeting."
                                    )
                                )
                            ],
                        )
                    )
                    fallback_cfg = _build_live_run_config(
                        settings=cfg,
                        avatar_config=types.AvatarConfig(avatar_name=fallback_avatar),
                        speech_config=speech_cfg,
                    )
                    try:
                        await _run_downstream_once(fallback_cfg, fallback_queue)
                        return
                    except asyncio.CancelledError:
                        raise
                    except Exception as fb_exc:
                        exc = fb_exc

                logger.error(
                    "live.stream_error",
                    client_id=cid,
                    session_id=sid,
                    error_type=type(exc).__name__,
                    detail=redact_text(str(exc))[:300],
                )
                await _send_json(
                    {
                        "type": "error",
                        "message": f"Live Avatar stream ended ({type(exc).__name__}).",
                    }
                )

        async def _upstream() -> None:
            while not closed:
                try:
                    raw = await ws.receive_text()
                except WebSocketDisconnect:
                    break
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                msg_type = msg.get("type")
                if msg_type == "stop":
                    break
                if msg_type == "text":
                    text = str(msg.get("text", "")).strip()[:4000]
                    if not text:
                        continue
                    rule = detect_prompt_injection(text)
                    if rule is not None:
                        logger.warning(
                            "guardrail.live_prompt_injection_blocked",
                            client_id=cid,
                            session_id=sid,
                            rule=rule,
                        )
                        await _send_json(
                            {
                                "type": "notice",
                                "message": (
                                    "Request blocked by Atelier Verve's policy "
                                    "guardrail. Ask a styling or wardrobe question instead."
                                ),
                            }
                        )
                        continue
                    if not msg.get("is_greeting"):
                        pending_user_utterances.append(text)
                    live_queue.send_content(
                        types.Content(
                            role="user",
                            parts=[types.Part.from_text(text=text)],
                        )
                    )
                elif msg_type == "audio":
                    b64 = msg.get("data", "")
                    if b64:
                        pcm = base64.b64decode(b64)
                        live_queue.send_realtime(
                            types.Blob(data=pcm, mime_type="audio/pcm;rate=16000")
                        )
                elif msg_type == "audio_end":
                    live_queue.send_audio_stream_end()
                elif msg_type == "image":
                    b64 = msg.get("data", "")
                    if b64:
                        img = base64.b64decode(b64)
                        live_queue.send_realtime(
                            types.Blob(data=img, mime_type="image/jpeg")
                        )

        with tracer.start_as_current_span("ws.live.session") as span:
            trace_id = _current_trace_id()
            set_redacted_attributes(
                span,
                {
                    "atelier.client_id": cid,
                    "atelier.session_id": sid,
                    "atelier.live_location": requested_loc,
                    "atelier.avatar": avatar_label,
                    "atelier.voice": voice_label,
                },
            )
            logger.info(
                "live.session_started",
                client_id=cid,
                session_id=sid,
                location=requested_loc,
                avatar=avatar_label,
                voice=voice_label,
            )
            await _send_json(
                {
                    "type": "ready",
                    "session_id": sid,
                    "client_id": cid,
                    "model": cfg.live_model_id,
                    "location": requested_loc,
                    "api_version": cfg.live_api_version,
                    "avatar": avatar_label,
                    "voice": voice_label,
                    "trace_id": trace_id,
                }
            )

            # Seed an immediate, concise greeting (no tool call) for fast first frame.
            live_queue.send_content(
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_text(
                            text=(
                                "Greet me warmly in one short sentence as Julian, "
                                "welcoming me to Atelier Verve. Do not call any tools "
                                "on this initial greeting."
                            )
                        )
                    ],
                )
            )

            up_task = asyncio.create_task(_upstream(), name=f"live-up-{sid}")
            down_task = asyncio.create_task(_downstream(), name=f"live-down-{sid}")
            ui_task = asyncio.create_task(_forward_ui_events(), name=f"live-ui-{sid}")
            try:
                await asyncio.wait(
                    {up_task, down_task}, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                closed = True
                _flush_memory_job()
                with contextlib.suppress(Exception):
                    live_queue.close()
                for task in (up_task, down_task, ui_task):
                    if not task.done():
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await task
                runtime.ui_bus.unregister_live_queue(sid)
                runtime.ui_bus.unsubscribe(sid, ui_queue)
                with contextlib.suppress(Exception):
                    await ws.close()
                logger.info(
                    "live.session_ended",
                    client_id=cid,
                    session_id=sid,
                )

    fastapi_app.mount(
        "/frontend",
        StaticFiles(directory=str(FRONTEND_DIR)),
        name="frontend",
    )
    return fastapi_app


# Default ASGI application entrypoint for `uvicorn app.fast_api_app:app`.
app: FastAPI = create_app()
