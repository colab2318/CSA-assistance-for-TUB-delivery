"""Per-user isolation of run history, uploads, outputs, sessions, and remembered decisions."""

from __future__ import annotations

import importlib
import io
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pptx import Presentation

PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
HOST = "https://tub.example.eastus.azurecontainerapps.io"
ALICE = {"x-ms-client-principal-id": "aaaaaaaa-0000-0000-0000-000000000001"}
BOB = {"x-ms-client-principal-id": "bbbbbbbb-0000-0000-0000-000000000002"}


def _deck_bytes() -> bytes:
    prs = Presentation()
    for title in ("Update One", "Update Two"):
        prs.slides.add_slide(prs.slide_layouts[5]).shapes.title.text = title
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


@pytest.fixture
def hosted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    for key in ("WEBSITE_INSTANCE_ID", "WEBSITE_HOSTNAME", "TUB_ALLOWED_HOSTS",
                "TUB_ALLOW_ANONYMOUS_HOSTED", "TUB_REQUIRE_SIGN_IN", "AZURE_OPENAI_ENDPOINT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CONTAINER_APP_NAME", "tub")
    monkeypatch.setenv("CONTAINER_APP_HOSTNAME", HOST.removeprefix("https://"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("TUB_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False, raising=True)
    import webapp.main as module

    return importlib.reload(module)


def _upload(client: TestClient, headers: dict[str, str]) -> str:
    response = client.post(
        "/api/sources/upload",
        files={"deck": ("deck.pptx", _deck_bytes(), PPTX_MIME)},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()["deck"]


def _run(client: TestClient, deck: str, headers: dict[str, str]) -> str:
    response = client.post("/api/runs", json={"deck": deck, "offline": True}, headers=headers)
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    for _ in range(100):
        status = client.get(f"/api/runs/{job_id}", headers=headers).json()
        if status.get("status") in ("done", "error"):
            break
        time.sleep(0.05)
    assert status["status"] == "done", status
    return job_id


def test_each_signed_in_user_sees_only_their_own_runs_and_files(hosted) -> None:  # type: ignore[no-untyped-def]
    client = TestClient(hosted.app, base_url=HOST)
    alice_deck = _upload(client, ALICE)
    bob_deck = _upload(client, BOB)
    assert Path(alice_deck).parent != Path(bob_deck).parent

    alice_job = _run(client, alice_deck, ALICE)

    alice_history = client.get("/api/history", headers=ALICE).json()
    assert [item["id"] for item in alice_history] == [alice_job]
    assert "owner" not in alice_history[0]
    assert client.get("/api/history", headers=BOB).json() == []

    assert client.get(f"/api/runs/{alice_job}/download", headers=ALICE).status_code == 200
    for method, path in (
        ("get", f"/api/runs/{alice_job}"),
        ("get", f"/api/runs/{alice_job}/download"),
        ("get", f"/api/runs/{alice_job}/events"),
        ("post", f"/api/runs/{alice_job}/upload"),
        ("delete", f"/api/history/{alice_job}"),
    ):
        response = getattr(client, method)(path, headers=BOB)
        assert response.status_code == 404, (method, path, response.status_code)

    # Bob cannot point any endpoint at Alice's uploaded deck.
    stolen = client.post("/api/decisions", json={"deck": alice_deck}, headers=BOB)
    assert stolen.status_code == 400
    stolen_run = client.post("/api/runs", json={"deck": alice_deck, "offline": True},
                             headers=BOB)
    assert stolen_run.status_code == 400

    # Alice's run survived Bob's delete attempt; Alice can delete it herself.
    assert client.delete(f"/api/history/{alice_job}", headers=ALICE).status_code == 204
    assert client.get("/api/history", headers=ALICE).json() == []


def test_principal_header_is_ignored_when_platform_sign_in_is_not_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("WEBSITE_INSTANCE_ID", "CONTAINER_APP_NAME", "TUB_REQUIRE_SIGN_IN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("TUB_ALLOWED_HOSTS", "testserver")
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False, raising=True)
    import webapp.main as module

    local = importlib.reload(module)
    client = TestClient(local.app)
    deck = _upload(client, ALICE)  # spoofed header on the single-user local app

    assert Path(deck).parent == local.user_uploads_dir(local.LOCAL_OWNER).resolve()


def test_local_user_cannot_reach_signed_in_users_folders(hosted) -> None:  # type: ignore[no-untyped-def]
    alice = "entra:" + ALICE["x-ms-client-principal-id"]
    target = hosted.user_uploads_dir(alice) / "deck.pptx"
    target.write_bytes(_deck_bytes())

    with pytest.raises(hosted.HTTPException) as exc:
        hosted._safe_local_path(str(target), hosted.LOCAL_OWNER)
    assert exc.value.status_code == 400
    assert hosted._safe_local_path(str(target), alice) == target.resolve()


def test_existing_history_rows_migrate_to_the_local_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUB_DATA_DIR", str(tmp_path))
    db = tmp_path / "history.sqlite"
    with sqlite3.connect(db) as c:
        c.execute(
            "CREATE TABLE runs (id TEXT PRIMARY KEY, started_at REAL NOT NULL, finished_at REAL, "
            "deck_name TEXT NOT NULL, deck_path TEXT NOT NULL, output_path TEXT, "
            "customer_tenant_hash TEXT, slides_total INTEGER DEFAULT 0, "
            "slides_processed INTEGER DEFAULT 0, slides_degraded INTEGER DEFAULT 0, "
            "slides_skipped INTEGER DEFAULT 0, status TEXT NOT NULL, errors_json TEXT)"
        )
        c.execute(
            "INSERT INTO runs VALUES ('old', 1, 2, 'd.pptx', 'd', NULL, NULL, 0, 0, 0, 0, "
            "'done', '[]')"
        )
    from webapp import history

    assert [r["id"] for r in history.list_recent("local")] == ["old"]
    assert history.list_recent("entra:someone") == []
    assert history.get("old", "entra:someone") is None
    assert history.delete("old", "entra:someone") is False


def test_customer_sessions_are_bound_to_the_csa_who_created_them() -> None:
    from webapp import customer_auth

    sess = customer_auth._Session("tid", "at", None, time.time() + 3000, None, None,
                                  owner="entra:alice")
    customer_auth._SESSIONS["sid-owner-test"] = sess
    try:
        assert customer_auth.get_session("sid-owner-test", "entra:bob") is None
        customer_auth.logout("sid-owner-test", "entra:bob")
        assert "sid-owner-test" in customer_auth._SESSIONS
        assert customer_auth.get_session("sid-owner-test", "entra:alice") is sess
    finally:
        customer_auth._SESSIONS.pop("sid-owner-test", None)


def test_remembered_decisions_are_per_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.decisions import memory_path
    from webapp.paths import owner_key

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    tenant = "11111111-1111-1111-1111-111111111111"

    local = memory_path(tenant)
    alice = memory_path(tenant, owner_key("entra:alice"))
    bob = memory_path(tenant, owner_key("entra:bob"))

    assert len({local, alice, bob}) == 3
    assert alice is not None and "users" in alice.parts
    assert owner_key("local") is None
