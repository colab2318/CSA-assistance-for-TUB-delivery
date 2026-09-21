from __future__ import annotations

import io
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pptx import Presentation


@pytest.fixture
def env_localappdata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("AUTH_MODE", "interactive")
    # Block dotenv from auto-loading the developer's real .env during tests.
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False, raising=True)
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.delenv("SHAREPOINT_SITE_ID", raising=False)
    monkeypatch.delenv("SHAREPOINT_FOLDER_PATH", raising=False)
    return tmp_path


@pytest.fixture
def client(env_localappdata: Path) -> TestClient:
    # Re-import to pick up patched env each time.
    import importlib

    import webapp.main as wm
    importlib.reload(wm)
    return TestClient(wm.app)


@pytest.fixture
def deck_bytes() -> bytes:
    prs = Presentation()
    layout = prs.slide_layouts[5]
    for t in ("Update One", "Update Two", "Update Three"):
        s = prs.slides.add_slide(layout)
        s.shapes.title.text = t
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def test_health_and_config(client: TestClient) -> None:
    assert client.get("/api/health").json() == {"status": "ok"}
    cfg = client.get("/api/config").json()
    assert cfg["sharepoint_configured"] is False
    assert cfg["aoai_configured"] is False


def test_upload_then_decisions_then_offline_run(
    client: TestClient, deck_bytes: bytes
) -> None:
    # 1) upload deck
    r = client.post(
        "/api/sources/upload",
        files={"deck": ("test.pptx", deck_bytes,
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    )
    assert r.status_code == 200, r.text
    deck_path = r.json()["deck"]

    # 2) compute decisions (no TOC -> synthesized one entry per slide)
    r = client.post("/api/decisions", json={"deck": deck_path})
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["decisions"]) == 3
    assert body["inventory"] is None
    decisions = body["decisions"]
    # default: LOW relevance with no inventory ... keep MEDIUM by topics fallback.
    assert all("relevance" in d for d in decisions)

    # 3) submit offline run with one slide removed
    decisions[1]["keep"] = False
    r = client.post(
        "/api/runs",
        json={"deck": deck_path, "decisions": decisions, "offline": True},
    )
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]

    # 4) poll until done (simple loop; jobs run on a background thread)
    for _ in range(50):
        s = client.get(f"/api/runs/{job_id}").json()
        if s.get("status") in ("done", "error"):
            break
        time.sleep(0.1)
    assert s["status"] == "done", s
    assert s["result"]["slides_processed"] == 2
    assert s["result"]["slides_skipped"] == 1
    assert s["result"]["slides_degraded"] == 2  # offline -> always fallback

    # 5) download
    r = client.get(f"/api/runs/{job_id}/download")
    assert r.status_code == 200
    assert r.content[:2] == b"PK"  # zip magic

    # 6) history records the run
    h = client.get("/api/history").json()
    assert any(item["id"] == job_id for item in h)


def test_title_only_tub_export_maps_updates_to_deck_slides(
    client: TestClient, deck_bytes: bytes
) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Update Type", "Service", "Category", "Title", "Published Date", "Link"])
    sheet.append(["Other changes", "Test", "Testing", "Update One", "Aug 27, 2026", ""])
    sheet.append(["Other changes", "Test", "Testing", "Update Three", "Aug 27, 2026", ""])
    toc = io.BytesIO()
    workbook.save(toc)

    uploaded = client.post(
        "/api/sources/upload",
        files={
            "deck": ("test.pptx", deck_bytes,
                     "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
            "toc": ("updates.xlsx", toc.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        },
    )
    assert uploaded.status_code == 200, uploaded.text

    response = client.post("/api/decisions", json=uploaded.json())

    assert response.status_code == 200, response.text
    decisions = response.json()["decisions"]
    assert [decision["update_title"] for decision in decisions] == ["Update One", "Update Three"]
    assert [decision["slide_indices"] for decision in decisions] == [[1], [3]]


def test_offline_inventory_upload_drives_decision_relevance(client: TestClient) -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "AKS update"
    deck = io.BytesIO()
    presentation.save(deck)
    uploaded_deck = client.post(
        "/api/sources/upload",
        files={"deck": ("aks.pptx", deck.getvalue(), "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    ).json()

    csv_content = (
        "NAME,TYPE,RESOURCE GROUP,LOCATION,SUBSCRIPTION\n"
        "aks-one,Kubernetes service,rg-one,East US,Customer Production\n"
    ).encode()
    uploaded_inventory = client.post(
        "/api/inventory/upload",
        files={"file": ("Azureresources_Tub.csv", csv_content, "text/csv")},
    )

    assert uploaded_inventory.status_code == 200, uploaded_inventory.text
    inventory = uploaded_inventory.json()
    assert inventory["resource_types"] == {"microsoft.containerservice/managedclusters": 1}
    response = client.post(
        "/api/decisions",
        json={**uploaded_deck, "inventory": inventory},
    )
    assert response.status_code == 200, response.text
    assert response.json()["decisions"][0]["relevance"] == "HIGH"
    assert response.json()["inventory"] == inventory


def test_decisions_rejects_path_outside_workdir(client: TestClient) -> None:
    r = client.post("/api/decisions", json={"deck": "C:/Windows/win.ini"})
    assert r.status_code == 400


def test_decisions_rejects_malformed_tenant(client: TestClient, deck_bytes: bytes) -> None:
    up = client.post(
        "/api/sources/upload",
        files={
            "deck": (
                "d.pptx",
                deck_bytes,
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            )
        },
    )
    deck = up.json()["deck"]
    r = client.post("/api/decisions", json={"deck": deck, "customer_tenant": "not-a-tenant"})
    assert r.status_code == 400
    assert "tenant" in r.json()["detail"].lower()


def test_run_unknown_job_returns_404(client: TestClient) -> None:
    r = client.get("/api/runs/does-not-exist")
    assert r.status_code == 404


def test_style_status_when_no_decks(client: TestClient, monkeypatch: pytest.MonkeyPatch,
                                    tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # so assets/style is empty
    r = client.get("/api/style/status")
    assert r.status_code == 200
    body = r.json()
    assert body["decks"] == []
    assert body["indexed_slides"] == 0


def test_settings_round_trips_aoai_deployments_tenant_and_subscription(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TUB_ENV_FILE", str(tmp_path / ".env"))
    settings = client.get("/api/settings").json()["settings"]
    settings["aoai"]["endpoint"] = "https://example.services.ai.azure.com/openai/v1"
    settings["aoai"]["deployment"] = "gpt-test"
    settings["aoai"]["embedding_deployment"] = "embedding-test"
    settings["aoai"]["tenant_id"] = "11111111-1111-1111-1111-111111111111"
    settings["aoai"]["subscription_id"] = "22222222-2222-2222-2222-222222222222"

    r = client.put("/api/settings", json=settings)
    assert r.status_code == 200, r.text
    saved = r.json()["settings"]["aoai"]
    assert saved["embedding_deployment"] == "embedding-test"
    assert saved["tenant_id"] == "11111111-1111-1111-1111-111111111111"
    assert saved["subscription_id"] == "22222222-2222-2222-2222-222222222222"

    reloaded = client.get("/api/settings").json()["settings"]["aoai"]
    assert reloaded["embedding_deployment"] == "embedding-test"
    assert reloaded["tenant_id"] == "11111111-1111-1111-1111-111111111111"
    assert reloaded["subscription_id"] == "22222222-2222-2222-2222-222222222222"


def test_settings_masks_api_key_and_preserves_it_on_unrelated_save(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TUB_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)

    settings = client.get("/api/settings").json()["settings"]
    assert settings["aoai"]["api_key"] == ""

    settings["aoai"]["endpoint"] = "https://example.openai.azure.com/"
    settings["aoai"]["deployment"] = "gpt-test"
    settings["aoai"]["api_key"] = "super-secret-value"  # noqa: S105
    r = client.put("/api/settings", json=settings)
    assert r.status_code == 200, r.text
    masked = r.json()["settings"]["aoai"]["api_key"]
    assert masked not in ("", "super-secret-value")
    assert "super-secret-value" not in r.text

    # Saving again with the masked placeholder unchanged must not erase the real key.
    settings2 = client.get("/api/settings").json()["settings"]
    assert settings2["aoai"]["api_key"] == masked
    settings2["aoai"]["deployment"] = "gpt-test-2"
    r2 = client.put("/api/settings", json=settings2)
    assert r2.status_code == 200, r2.text
    assert os.environ.get("AZURE_OPENAI_API_KEY") == "super-secret-value"

    # Clearing the field removes the stored key.
    settings3 = client.get("/api/settings").json()["settings"]
    settings3["aoai"]["api_key"] = ""
    r3 = client.put("/api/settings", json=settings3)
    assert r3.status_code == 200, r3.text
    assert "AZURE_OPENAI_API_KEY" not in os.environ


def test_settings_masks_and_preserves_gateway_subscription_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TUB_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.delenv("AI_GATEWAY_ENDPOINT", raising=False)
    monkeypatch.delenv("AI_GATEWAY_SUBSCRIPTION_KEY", raising=False)

    settings = client.get("/api/settings").json()["settings"]
    settings["aoai"]["gateway_endpoint"] = "https://example.azure-api.net/openai/v1"
    settings["aoai"]["gateway_subscription_key"] = "gateway-secret"
    response = client.put("/api/settings", json=settings)

    assert response.status_code == 200, response.text
    masked = response.json()["settings"]["aoai"]["gateway_subscription_key"]
    assert masked not in ("", "gateway-secret")
    assert "gateway-secret" not in response.text

    settings2 = client.get("/api/settings").json()["settings"]
    settings2["aoai"]["deployment"] = "gpt-updated"
    response2 = client.put("/api/settings", json=settings2)
    assert response2.status_code == 200, response2.text
    assert os.environ["AI_GATEWAY_SUBSCRIPTION_KEY"] == "gateway-secret"

    settings3 = client.get("/api/settings").json()["settings"]
    settings3["aoai"]["gateway_endpoint"] = ""
    settings3["aoai"]["gateway_subscription_key"] = ""
    response3 = client.put("/api/settings", json=settings3)
    assert response3.status_code == 200, response3.text
    assert "AI_GATEWAY_ENDPOINT" not in os.environ
    assert "AI_GATEWAY_SUBSCRIPTION_KEY" not in os.environ


def test_settings_rejects_incomplete_gateway_configuration(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TUB_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.delenv("AI_GATEWAY_ENDPOINT", raising=False)
    monkeypatch.delenv("AI_GATEWAY_SUBSCRIPTION_KEY", raising=False)
    settings = client.get("/api/settings").json()["settings"]
    settings["aoai"]["gateway_endpoint"] = "https://example.azure-api.net/openai/v1"

    response = client.put("/api/settings", json=settings)

    assert response.status_code == 400
    assert "configured together" in response.json()["detail"]


def test_settings_save_clears_memoized_aoai_client(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.aoai_client import _client as aoai_client_cache

    monkeypatch.setenv("TUB_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-old")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "FAKE-KEY-DO-NOT-LOG")  # noqa: S105
    aoai_client_cache.cache_clear()
    _, deployment_before, _, _ = aoai_client_cache()
    assert deployment_before == "gpt-old"

    settings = client.get("/api/settings").json()["settings"]
    settings["aoai"]["deployment"] = "gpt-new"
    r = client.put("/api/settings", json=settings)
    assert r.status_code == 200, r.text

    _, deployment_after, _, _ = aoai_client_cache()
    assert deployment_after == "gpt-new"
    aoai_client_cache.cache_clear()
