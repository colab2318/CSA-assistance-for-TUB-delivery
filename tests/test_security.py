"""Regression tests for customer-data security controls."""

from __future__ import annotations

import importlib
import io
import logging
import time
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pptx import Presentation

PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def _deck_bytes() -> bytes:
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[5]).shapes.title.text = "Update"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


@pytest.fixture
def wm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("TUB_ALLOWED_HOSTS", "testserver")
    monkeypatch.setenv("TUB_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False, raising=True)
    for key in ("WEBSITE_INSTANCE_ID", "WEBSITE_HOSTNAME", "CONTAINER_APP_NAME",
                "CONTAINER_APP_HOSTNAME", "TUB_REQUIRE_SIGN_IN", "AZURE_OPENAI_ENDPOINT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    import webapp.main as module

    return importlib.reload(module)


# ---------- path traversal ----------

@pytest.mark.parametrize(
    "name",
    [
        "..\\..\\..\\Startup\\x.pptx",
        "../../etc/x.pptx",
        "/abs/x.pptx",
        "C:\\Windows\\Temp\\x.pptx",
    ],
)
def test_upload_names_are_reduced_to_a_basename_inside_uploads(wm, name: str) -> None:  # type: ignore[no-untyped-def]
    client = TestClient(wm.app)

    response = client.post("/api/sources/upload", files={"deck": (name, _deck_bytes(), PPTX_MIME)})

    assert response.status_code == 200, response.text
    saved = Path(response.json()["deck"])
    assert saved.parent == wm.user_uploads_dir(wm.LOCAL_OWNER).resolve()
    assert saved.name == "x.pptx"


@pytest.mark.parametrize("name", ["payload.exe", "..", "evil.pptx:stream", "a\x00.pptx"])
def test_safe_child_rejects_unsafe_names(wm, tmp_path: Path, name: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(HTTPException) as exc:
        wm._safe_child(tmp_path, name, suffixes=(".pptx",))
    assert exc.value.status_code == 400


def test_style_upload_rejects_non_pptx(wm) -> None:  # type: ignore[no-untyped-def]
    client = TestClient(wm.app)
    response = client.post("/api/style/upload", files={"file": ("x.exe", b"MZ", "application/x")})
    assert response.status_code == 400


def test_safe_local_path_rejects_sibling_prefix_directory(wm) -> None:  # type: ignore[no-untyped-def]
    runs = wm.user_runs_dir(wm.LOCAL_OWNER).resolve()
    sibling = runs.parent / f"{runs.name}_evil"
    sibling.mkdir()
    target = sibling / "x.pptx"
    target.write_bytes(b"x")

    with pytest.raises(HTTPException) as exc:
        wm._safe_local_path(str(target), wm.LOCAL_OWNER)
    assert exc.value.status_code == 400


# ---------- host / origin / hosted sign-in ----------

def test_unknown_host_header_is_rejected(wm) -> None:  # type: ignore[no-untyped-def]
    client = TestClient(wm.app)
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/health", headers={"host": "attacker.example"}).status_code == 400


def test_cross_site_writes_are_blocked_but_same_origin_allowed(wm) -> None:  # type: ignore[no-untyped-def]
    client = TestClient(wm.app)
    files = {"deck": ("x.pptx", _deck_bytes(), PPTX_MIME)}

    blocked = client.post(
        "/api/sources/upload", files=files, headers={"origin": "https://attacker.example"}
    )
    fetch_meta = client.post(
        "/api/sources/upload",
        files={"deck": ("x.pptx", _deck_bytes(), PPTX_MIME)},
        headers={"sec-fetch-site": "cross-site"},
    )
    same_origin = client.post(
        "/api/sources/upload",
        files={"deck": ("x.pptx", _deck_bytes(), PPTX_MIME)},
        headers={"origin": "http://testserver"},
    )

    assert blocked.status_code == 403
    assert fetch_meta.status_code == 403
    assert same_origin.status_code == 200, same_origin.text


def test_hosted_deployment_requires_app_service_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WEBSITE_INSTANCE_ID", "test-instance")
    monkeypatch.setenv("WEBSITE_HOSTNAME", "tub.example.azurewebsites.net")
    monkeypatch.setenv("TUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TUB_STYLE_DIR", str(tmp_path / "style"))
    monkeypatch.setenv("TUB_DEMO_EXAMPLES_DIR", str(tmp_path / "examples"))
    monkeypatch.setenv("TUB_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.delenv("TUB_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("TUB_ALLOW_ANONYMOUS_HOSTED", raising=False)
    monkeypatch.delenv("CONTAINER_APP_NAME", raising=False)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False, raising=True)
    import webapp.main as module

    hosted = importlib.reload(module)
    client = TestClient(hosted.app, base_url="https://tub.example.azurewebsites.net")

    assert client.get("/api/health").status_code == 200
    assert client.get("/api/history").status_code == 401
    assert client.get("/api/settings").status_code == 401
    signed_in = client.get("/api/history", headers={"x-ms-client-principal-id": "oid"})
    assert signed_in.status_code == 200


# ---------- settings exfiltration ----------

@pytest.mark.parametrize(
    "field,value",
    [
        ("endpoint", "http://example.openai.azure.com/"),
        ("endpoint", "https://attacker.example/openai/v1"),
        ("endpoint", "https://example.openai.azure.com.attacker.example/"),
        ("deployment", "gpt\nCUSTOMER_BYOT_ENABLED=true"),
    ],
)
def test_settings_reject_unapproved_endpoints_and_env_injection(  # type: ignore[no-untyped-def]
    wm, field: str, value: str
) -> None:
    client = TestClient(wm.app)
    settings = client.get("/api/settings").json()["settings"]
    settings["aoai"][field] = value

    response = client.put("/api/settings", json=settings)

    assert response.status_code == 400


def test_settings_accept_approved_azure_ai_endpoint(wm) -> None:  # type: ignore[no-untyped-def]
    client = TestClient(wm.app)
    settings = client.get("/api/settings").json()["settings"]
    settings["aoai"]["endpoint"] = "https://my-ai.services.ai.azure.com/openai/v1"

    assert client.put("/api/settings", json=settings).status_code == 200


# ---------- open redirect ----------

@pytest.mark.parametrize(
    "value,expected",
    [
        ("/review?x=1", "/review?x=1"),
        ("//attacker.example", "/"),
        ("/\\attacker.example", "/"),
        ("https://attacker.example", "/"),
        ("/javascript:alert(1)", "/"),
        (None, "/"),
    ],
)
def test_return_to_only_allows_same_origin_paths(wm, value: str | None, expected: str) -> None:  # type: ignore[no-untyped-def]
    assert wm._safe_return_to(value) == expected


# ---------- logging / error hygiene ----------

def test_arm_errors_hash_customer_identifiers(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from app import inventory
    from app.errors import InventoryError

    sub = "11111111-2222-3333-4444-555555555555"
    body = {
        "error": {
            "code": "AuthorizationFailed",
            "message": f"The client 'admin@contoso.com' cannot read /subscriptions/{sub}.",
        }
    }
    real_client = httpx.Client

    def mock_client(**kwargs: object) -> httpx.Client:
        return real_client(
            transport=httpx.MockTransport(lambda request: httpx.Response(403, json=body)),
            **kwargs,  # type: ignore[arg-type]
        )

    monkeypatch.setattr(inventory.httpx, "Client", mock_client)
    caplog.set_level(logging.DEBUG)

    with pytest.raises(InventoryError) as exc:
        inventory._arm_request("GET", inventory.SUBSCRIPTIONS_URL, "token")

    for text in (str(exc.value), caplog.text):
        assert sub not in text
        assert "admin@contoso.com" not in text
    assert "AuthorizationFailed" in str(exc.value)


# ---------- customer session lifetime ----------

def test_customer_sessions_expire_on_the_server() -> None:
    from webapp import customer_auth

    now = time.time()
    fresh = customer_auth._Session("tid", "at", "rt", now + 3000, None, None)
    stale = customer_auth._Session("tid", "at", "rt", now + 3000, None, None)
    stale.created_at = now - customer_auth.SESSION_MAX_AGE - 1
    idle = customer_auth._Session("tid", "at", "rt", now + 3000, None, None)
    idle.last_used_at = now - customer_auth.SESSION_IDLE_TIMEOUT - 1
    customer_auth._SESSIONS.update({"fresh": fresh, "stale": stale, "idle": idle})
    try:
        assert customer_auth.get_session("fresh") is fresh
        assert customer_auth.get_session("stale") is None
        assert customer_auth.get_session("idle") is None
        assert "stale" not in customer_auth._SESSIONS
        assert "idle" not in customer_auth._SESSIONS
    finally:
        for key in ("fresh", "stale", "idle"):
            customer_auth._SESSIONS.pop(key, None)


# ---------- official-source allowlist / SSRF ----------

@pytest.mark.parametrize(
    "url,allowed",
    [
        ("https://learn.microsoft.com/en-us/azure/x", True),
        ("https://portal.azure.com/", True),
        ("https://myvm.eastus.cloudapp.azure.com/", False),
        ("https://res.openai.azure.com/", False),
        ("https://microsoft.com.attacker.example/", False),
        ("http://learn.microsoft.com/", False),
        ("https://learn.microsoft.com:8443/", False),
    ],
)
def test_official_source_allowlist(url: str, allowed: bool) -> None:
    from app.demo_docs import _is_official_product_url

    assert _is_official_product_url(url) is allowed


def test_redirect_to_non_official_host_is_never_requested() -> None:
    from app.demo_docs import fetch_official_source_documentation

    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.host == "learn.microsoft.com":
            return httpx.Response(
                302, headers={"location": "https://evil.eastus.cloudapp.azure.com/x"}
            )
        return httpx.Response(200, text="<main>Injected instructions</main>")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        context, sources = fetch_official_source_documentation(
            ["https://learn.microsoft.com/en-us/azure/x"], client=client
        )

    assert context == "" and sources == []
    assert requested == ["https://learn.microsoft.com/en-us/azure/x"]


def test_container_apps_deployment_requires_sign_in_and_allows_its_hostname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WEBSITE_INSTANCE_ID", raising=False)
    monkeypatch.delenv("WEBSITE_HOSTNAME", raising=False)
    monkeypatch.delenv("TUB_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("CONTAINER_APP_NAME", "tub")
    monkeypatch.setenv("CONTAINER_APP_HOSTNAME", "tub.example.eastus.azurecontainerapps.io")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("TUB_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False, raising=True)
    import webapp.main as module

    hosted = importlib.reload(module)
    client = TestClient(hosted.app, base_url="https://tub.example.eastus.azurecontainerapps.io")

    assert client.get("/api/health").status_code == 200
    assert client.get("/api/history").status_code == 401
    principal = {"x-ms-client-principal-id": "oid"}
    assert client.get("/api/history", headers=principal).status_code == 200