"""Tests for FastAPI auth, security hardening, REST routes, HITL, and WebSocket gate."""

from __future__ import annotations

import base64
import io
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from google.adk.flows.llm_flows.request_confirmation import (
    REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
)
from google.genai import types
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from app.config import ASSETS_DIR, AUTH_COOKIE_NAME, Settings
from app.fast_api_app import create_app
from app.secrets import SecretConfigurationError
from app.tools.approvals import create_pending_approval
from tests.conftest import TEST_APP_PASSWORD, make_test_settings


class _FakeTextRunner:
    """Minimal async stub mimicking ADK ``Runner.run_async`` for HTTP tests."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run_async(
        self,
        *,
        user_id: str,
        session_id: str,
        new_message: types.Content,
        invocation_id: str | None = None,
    ) -> AsyncIterator[Any]:
        self.calls.append(
            {
                "user_id": user_id,
                "session_id": session_id,
                "invocation_id": invocation_id,
                "new_message": new_message,
            }
        )
        if invocation_id is not None:
            yield SimpleNamespace(
                author="stylist_coordinator",
                partial=False,
                invocation_id=invocation_id,
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_text(
                            text="Confirmed — your synthetic order is now complete."
                        )
                    ],
                ),
            )
            return

        yield SimpleNamespace(
            author="stylist_coordinator",
            partial=False,
            invocation_id="inv-hitl-1",
            content=types.Content(
                role="model",
                parts=[
                    types.Part(
                        function_call=types.FunctionCall(
                            id="fc-confirm-1",
                            name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
                            args={
                                "originalFunctionCall": {
                                    "name": "submit_checkout_order",
                                    "args": {"delivery_method": "atelier_pickup"},
                                },
                                "toolConfirmation": {
                                    "hint": "Confirm synthetic checkout for $1,280 USD."
                                },
                            },
                        )
                    )
                ],
            ),
        )


def _tiny_png_b64() -> str:
    img = Image.new("RGB", (64, 96), color=(40, 48, 64))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_lifespan_fails_closed_without_secrets(tmp_path: Path) -> None:
    cfg = make_test_settings(tmp_path, app_password="", session_signing_key="")
    app = create_app(cfg)
    with pytest.raises(SecretConfigurationError):
        with TestClient(app):
            pass


def test_cors_rejects_wildcard(test_settings: Settings) -> None:
    cfg = test_settings.model_copy(
        update={"allowed_origins": "*, https://example.com/"}
    )
    assert cfg.cors_origins == ["https://example.com"]
    assert "*" not in cfg.cors_origins


def test_auth_endpoints_catalog_bag_chat_and_ws_guards(
    test_settings: Settings,
) -> None:
    fake_runner = _FakeTextRunner()
    app = create_app(test_settings, text_runner_override=fake_runner)
    assets_before = {p.name for p in ASSETS_DIR.iterdir()}

    with TestClient(app) as client:
        # Public health checks (/health for Cloud Run GFE, /healthz for local probes)
        for health_path in ("/health", "/healthz"):
            health = client.get(health_path)
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

        # Unauthenticated requests
        home = client.get("/")
        assert home.status_code == 200
        assert "password" in home.text.lower()
        assert TEST_APP_PASSWORD not in home.text
        assert client.get("/api/config").status_code == 401
        assert client.get("/frontend/app.js").status_code == 401

        with pytest.raises(WebSocketDisconnect) as ws_unauth:
            with client.websocket_connect("/ws/live"):
                pass
        assert ws_unauth.value.code == 1008

        # Wrong password rejected
        bad_login = client.post("/api/auth/login", json={"password": "wrong-value"})
        assert bad_login.status_code == 401

        # Valid login sets HttpOnly cookie (and Secure when forwarded over HTTPS)
        login = client.post(
            "/api/auth/login",
            json={"password": TEST_APP_PASSWORD},
            headers={"X-Forwarded-Proto": "https"},
        )
        assert login.status_code == 200
        set_cookie = login.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie
        assert "Secure" in set_cookie
        # Re-login over plain HTTP so TestClient sends cookie on http://testserver.
        assert (
            client.post(
                "/api/auth/login", json={"password": TEST_APP_PASSWORD}
            ).status_code
            == 200
        )
        assert AUTH_COOKIE_NAME in client.cookies

        # WebSocket rejects unsupported region and legacy SSRF endpoint param.
        with pytest.raises(WebSocketDisconnect) as ws_region:
            with client.websocket_connect("/ws/live?location=global"):
                pass
        assert ws_region.value.code == 1008

        with pytest.raises(WebSocketDisconnect) as ws_ssrf:
            with client.websocket_connect(
                "/ws/live?location=us-central1&endpoint=wss://evil.example.com"
            ):
                pass
        assert ws_ssrf.value.code == 1008

        # Config, schemas, catalog
        cfg_resp = client.get("/api/config")
        assert cfg_resp.status_code == 200
        cfg_json = cfg_resp.json()
        assert cfg_json["brand"] == "Atelier Verve"
        assert cfg_json["backends"]["storage"] == "sqlite"

        schemas_resp = client.get("/api/schemas")
        assert schemas_resp.status_code == 200
        assert "CuratedLookbookOutput" in schemas_resp.json()["schemas"]

        cat_all = client.get("/api/catalog")
        assert cat_all.status_code == 200
        assert len(cat_all.json()["items"]) == 10

        cat_search = client.get("/api/catalog?q=black+tie+tuxedo")
        assert cat_search.status_code == 200
        assert cat_search.json()["items"][0]["id"] == "tuxedo-08"

        # Bag add / state / remove
        add_resp = client.post(
            "/api/bag/add",
            json={"client_id": "client-api", "product_id": "blazer-01", "size": "M"},
        )
        assert add_resp.status_code == 200
        assert add_resp.json()["bag"]["total_usd"] == 1280

        state_resp = client.get("/api/state?client_id=client-api")
        assert state_resp.status_code == 200
        assert state_resp.json()["bag"]["item_count"] == 1

        # Persisted HITL approval decision endpoint
        runtime = app.state.runtime
        pending = client.portal.call(
            lambda: create_pending_approval(
                runtime.store,
                client_id="client-api",
                session_id="live-api-1",
                action_type="apply_vip_loyalty_discount",
                payload={
                    "promo_code": "VERVE-VIP20",
                    "discount_percent": 20,
                    "reason": "VIP",
                },
                summary="Apply 20% off",
            )
        )
        apr_id = pending["approval_id"]
        assert (
            client.post(
                f"/api/approvals/{apr_id}/decide",
                json={"client_id": "other-client", "approved": True},
            ).status_code
            == 403
        )
        dec = client.post(
            f"/api/approvals/{apr_id}/decide",
            json={"client_id": "client-api", "approved": True},
        )
        assert dec.status_code == 200
        assert dec.json()["bag"]["total_usd"] == 1024
        assert (
            client.post(
                f"/api/approvals/{apr_id}/decide",
                json={"client_id": "client-api", "approved": True},
            ).status_code
            == 409
        )

        rem_resp = client.post(
            "/api/bag/remove",
            json={"client_id": "client-api", "product_id": "blazer-01"},
        )
        assert rem_resp.status_code == 200
        assert rem_resp.json()["bag"]["item_count"] == 0

        # Ephemeral avatar upload never writes to frontend/assets
        up_resp = client.post(
            "/api/media/avatar",
            json={"image_base64": _tiny_png_b64(), "landscape": False},
        )
        assert up_resp.status_code == 200
        assert up_resp.json()["ephemeral"] is True
        assert {p.name for p in ASSETS_DIR.iterdir()} == assets_before

        # /api/chat + /api/chat/confirm (native ADK ToolConfirmation)
        chat_resp = client.post(
            "/api/chat",
            json={"client_id": "client-api", "message": "Please check out my bag."},
        )
        assert chat_resp.status_code == 200
        chat_data = chat_resp.json()
        assert len(chat_data["pending_confirmations"]) == 1
        conf = chat_data["pending_confirmations"][0]
        assert conf["action_type"] == "submit_checkout_order"

        confirm_resp = client.post(
            "/api/chat/confirm",
            json={
                "client_id": "client-api",
                "session_id": chat_data["session_id"],
                "invocation_id": conf["invocation_id"],
                "function_call_id": conf["function_call_id"],
                "approved": True,
                "note": "Looks great",
            },
        )
        assert confirm_resp.status_code == 200
        assert "Confirmed" in confirm_resp.json()["reply"]
        assert fake_runner.calls[-1]["invocation_id"] == "inv-hitl-1"

        # Logout clears access
        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/config").status_code == 401


def test_custom_media_upload_disabled_returns_403(tmp_path: Path) -> None:
    cfg = make_test_settings(tmp_path, enable_custom_media_upload=False)
    app = create_app(cfg)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"password": TEST_APP_PASSWORD})
        resp = client.post(
            "/api/media/avatar",
            json={"image_base64": _tiny_png_b64(), "landscape": False},
        )
        assert resp.status_code == 403
