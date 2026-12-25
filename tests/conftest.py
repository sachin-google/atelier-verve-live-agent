"""Shared pytest fixtures providing isolated SQLite storage and test settings."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.config import Settings, reset_settings_cache
from app.observability.pii import PiiRedactor
from app.observability.tracing import shutdown_tracing
from app.storage.base import seed_store_if_empty
from app.storage.embeddings import EmbeddingProvider
from app.storage.factory import PersistentStoreMemoryService
from app.storage.sqlite_store import SqliteAtelierStore
from app.tools.context import RuntimeContainer, set_runtime

TEST_APP_PASSWORD = "unit-test-only-passphrase-9482"
TEST_SIGNING_KEY = "unit-test-only-hmac-signing-key-32bytes!"


def make_test_settings(tmp_path: Path, **overrides: object) -> Settings:
    """Constructs an isolated offline :class:`Settings` pointing at ``tmp_path``."""
    defaults: dict[str, object] = {
        "google_cloud_project": "",
        "google_cloud_location": "global",
        "google_genai_use_enterprise": True,
        "live_model_location": "us-central1",
        "embedding_location": "us-central1",
        "auth_required": True,
        "app_password": TEST_APP_PASSWORD,
        "session_signing_key": TEST_SIGNING_KEY,
        "app_password_secret_id": "",
        "session_signing_key_secret_id": "",
        "storage_backend": "sqlite",
        "sqlite_db_path": str(tmp_path / "atelier_test.db"),
        "session_backend": "database",
        "database_url": f"sqlite+aiosqlite:///{tmp_path / 'adk_sessions_test.db'}",
        "memory_backend": "sqlite",
        "embedding_mode": "local",
        "memory_worker_enabled": True,
        "model_armor_template_name": "",
        "dlp_enabled": False,
        "trace_exporter": "none",
        "allowed_origins": "http://localhost:8080",
        "enable_custom_media_upload": True,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)  # type: ignore[call-arg]


@pytest.fixture
def test_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Provides isolated offline settings with no inherited GCP project env vars."""
    for env_key in (
        "GOOGLE_CLOUD_PROJECT",
        "GCP_PROJECT_ID",
        "GCLOUD_PROJECT",
        "APP_PASSWORD",
        "SESSION_SIGNING_KEY",
        "APP_PASSWORD_SECRET_ID",
        "SESSION_SIGNING_KEY_SECRET_ID",
    ):
        monkeypatch.delenv(env_key, raising=False)
    reset_settings_cache()
    return make_test_settings(tmp_path)


@pytest.fixture
async def runtime(test_settings: Settings) -> AsyncIterator[RuntimeContainer]:
    """Initializes and installs a seeded, isolated SQLite :class:`RuntimeContainer`."""
    embedder = EmbeddingProvider(test_settings)
    store = SqliteAtelierStore(db_path=test_settings.sqlite_db_path, embedder=embedder)
    await store.initialize()
    await seed_store_if_empty(store, embedder)
    memory_service = PersistentStoreMemoryService(store)
    container = RuntimeContainer(
        settings=test_settings,
        store=store,
        embedder=embedder,
        pii_redactor=PiiRedactor(dlp_enabled=False, project_id=""),
        memory_service=memory_service,
        memory_backend="persistent_sqlite",
    )
    set_runtime(container)
    try:
        yield container
    finally:
        set_runtime(None)
        await store.close()
        shutdown_tracing()
