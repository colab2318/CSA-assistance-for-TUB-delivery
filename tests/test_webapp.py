from __future__ import annotations

import io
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
