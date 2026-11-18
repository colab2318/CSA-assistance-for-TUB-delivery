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
    monkeypatch.setenv("TUB_ALLOWED_HOSTS", "testserver")
    for key in ("WEBSITE_INSTANCE_ID", "CONTAINER_APP_NAME", "TUB_REQUIRE_SIGN_IN"):
        monkeypatch.delenv(key, raising=False)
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


@pytest.mark.parametrize(("keep_topic", "include_headers"), [
    (True, True), (True, False), (False, True),
])
def test_run_enforces_structural_retention_after_user_selections(
    client: TestClient, keep_topic: bool, include_headers: bool,
) -> None:
    titles = [
        "Technical Update Briefing - Azure", "Compute", "Removed compute topic",
        "Selected compute topic", "Security", "Removed security topic", "Thank You!",
    ]
    original = Presentation()
    for title in titles:
        original.slides.add_slide(original.slide_layouts[5]).shapes.title.text = title
    data = io.BytesIO()
    original.save(data)
    uploaded = client.post(
        "/api/sources/upload",
        files={"deck": ("sections.pptx", data.getvalue(),
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    )
    assert uploaded.status_code == 200, uploaded.text
    deck = uploaded.json()["deck"]
    response = client.post("/api/decisions", json={"deck": deck})
    assert response.status_code == 200, response.text
    decisions = response.json()["decisions"]
    for decision in decisions:
        decision["keep"] = keep_topic and decision["update_title"] in (
            "Selected compute topic", "Security",
        )
    if not include_headers:
        decisions = [
            decision for decision in decisions
            if decision["update_title"] in (
                "Removed compute topic", "Selected compute topic", "Removed security topic",
            )
        ]
    submitted = client.post(
        "/api/runs", json={"deck": deck, "decisions": decisions, "offline": True},
    )
    assert submitted.status_code == 200, submitted.text
    job_id = submitted.json()["job_id"]
    for _ in range(50):
        status = client.get(f"/api/runs/{job_id}").json()
        if status.get("status") in ("done", "error"):
            break
        time.sleep(0.1)
    assert status["status"] == "done", status
    downloaded = client.get(f"/api/runs/{job_id}/download")
    assert downloaded.status_code == 200
    generated = Presentation(io.BytesIO(downloaded.content))
    assert [slide.shapes.title.text for slide in generated.slides] == titles
    assert [
        slide.shapes.title.text
        for slide in generated.slides if slide.element.get("show") != "0"
    ] == (
        [titles[0], titles[1], titles[3], titles[6]]
        if keep_topic else [titles[0], titles[6]]
    )


def test_offline_demo_proposal_requires_current_official_docs(
    client: TestClient, deck_bytes: bytes
) -> None:
    uploaded = client.post(
        "/api/sources/upload",
        files={"deck": ("demo.pptx", deck_bytes,
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    ).json()
    decisions = client.post("/api/decisions", json={"deck": uploaded["deck"]}).json()["decisions"]

    proposed = client.post(
        "/api/demos/propose",
        json={
            "deck": uploaded["deck"],
            "update_title": decisions[0]["update_title"],
            "slide_indices": decisions[0]["slide_indices"],
            "offline": True,
        },
    )

    assert proposed.status_code == 409, proposed.text
    assert "current official documentation" in proposed.json()["detail"]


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
    assert [decision["section"] for decision in decisions] == ["Testing", "Testing"]


def test_deck_sections_are_used_as_categories_without_toc(
    client: TestClient,
    deck_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploaded = client.post(
        "/api/sources/upload",
        files={
            "deck": (
                "sectioned.pptx",
                deck_bytes,
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            )
        },
    ).json()
    monkeypatch.setattr(
        "app.pptx_io.read_slide_sections",
        lambda _presentation: {
            1: "AI + machine learning",
            2: "Networking",
            3: "Security",
        },
    )

    response = client.post("/api/decisions", json={"deck": uploaded["deck"]})

    assert response.status_code == 200, response.text
    assert [decision["section"] for decision in response.json()["decisions"]] == [
        "AI + machine learning",
        "Networking",
        "Security",
    ]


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


@pytest.mark.parametrize("online_enabled", [True, False])
@pytest.mark.parametrize(
    ("upload_path", "csv_content"),
    [
        ("/api/inventory/upload", b"Type\nmicrosoft.containerservice/managedclusters\n"),
        ("/api/inventory/resource-graph/upload",
         b"ResourceType,Quantity\nmicrosoft.containerservice/managedclusters,1\n"),
    ],
)
def test_inventory_sources_share_customer_choices_without_offline_azure_access(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
    online_enabled: bool, upload_path: str, csv_content: bytes,
) -> None:
    from app.decisions import Decision, memory_path, save_decisions
    from app.inventory import CustomerInventory

    tenant = "11111111-1111-1111-1111-111111111111"
    monkeypatch.setenv("TUB_INVENTORY_ENABLED", "1" if online_enabled else "0")
    monkeypatch.setattr(
        "app.inventory.fetch_inventory",
        lambda **kwargs: pytest.fail("Offline inventory must not access Azure"),
    )
    path = memory_path(tenant)
    assert path is not None
    save_decisions(path, [
        Decision("AKS Automatic", False, "HIGH", (), (1,)),
        Decision("Unrelated release announcement", True, "LOW", (), (3,)),
    ])

    presentation = Presentation()
    for title in ("AKS Automatic", "Storage lifecycle management", "Unrelated release announcement"):
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = title
    deck = io.BytesIO()
    presentation.save(deck)
    uploaded_deck = client.post(
        "/api/sources/upload",
        files={"deck": ("choices.pptx", deck.getvalue(), "application/octet-stream")},
    ).json()
    uploaded_inventory = client.post(
        upload_path, files={"file": ("inventory.csv", csv_content, "text/csv")},
    )
    assert uploaded_inventory.status_code == 200, uploaded_inventory.text
    inventory = uploaded_inventory.json()
    if "resource_count" in inventory:
        inventory = {
            "tenant_id_hash": "offline-resource-graph",
            "subscription_count": 0,
            "regions": {},
            "resource_types": inventory["resource_types"],
        }

    response = client.post(
        "/api/decisions",
        json={**uploaded_deck, "customer_tenant": tenant, "inventory": inventory},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["inventory_warning"] is None
    assert [(d["relevance"], d["keep"], d["carried_over"]) for d in data["decisions"]] == [
        ("HIGH", False, True), ("MEDIUM", True, False), ("LOW", True, True),
    ]

    for customer_tenant in (None, "22222222-2222-2222-2222-222222222222"):
        without_memory = client.post(
            "/api/decisions",
            json={**uploaded_deck, "customer_tenant": customer_tenant, "inventory": inventory},
        )
        assert without_memory.status_code == 200, without_memory.text
        assert [(d["relevance"], d["keep"], d["carried_over"]) for d in without_memory.json()["decisions"]] == [
            ("HIGH", True, False), ("MEDIUM", True, False), ("LOW", False, False),
        ]

    if online_enabled:
        monkeypatch.setattr(
            "app.inventory.fetch_inventory",
            lambda **kwargs: CustomerInventory(
                tenant_id_hash="online-audit", resource_types=inventory["resource_types"],
            ),
        )
    online = client.post("/api/decisions", json={**uploaded_deck, "customer_tenant": tenant})
    assert online.status_code == 200, online.text
    if online_enabled:
        assert online.json()["decisions"] == data["decisions"]
    else:
        assert "disabled" in online.json()["inventory_warning"]
        assert online.json()["inventory"] is None


@pytest.mark.parametrize("owner", ["local", "entra:first-user"])
def test_forget_customer_choices_is_scoped_and_repeatable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, owner: str,
) -> None:
    from app.decisions import Decision, load_last_decisions, memory_path, save_decisions
    from webapp.paths import owner_key
    import webapp.main as wm

    monkeypatch.setitem(wm.app.dependency_overrides, wm.current_owner, lambda: owner)
    tenant = "11111111-1111-1111-1111-111111111111"
    target = memory_path(tenant, owner_key(owner))
    other_customer = memory_path("22222222-2222-2222-2222-222222222222", owner_key(owner))
    other_user = memory_path(tenant, owner_key("entra:other-user"))
    for path in (target, other_customer, other_user):
        assert path is not None
        save_decisions(path, [Decision("Saved update", True, "LOW", (), (1,))])

    response = client.request(
        "DELETE", "/api/customer/decisions", json={"customer_tenant": tenant},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"cleared": True}
    assert load_last_decisions(target) == {}
    assert load_last_decisions(other_customer) == {"Saved update": True}
    assert load_last_decisions(other_user) == {"Saved update": True}

    repeated = client.request(
        "DELETE", "/api/customer/decisions", json={"customer_tenant": tenant},
    )
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == {"cleared": False}


def test_forget_customer_choices_requires_a_customer(client: TestClient) -> None:
    response = client.request(
        "DELETE", "/api/customer/decisions", json={"customer_tenant": ""},
    )
    assert response.status_code == 400
    assert "tenant" in response.json()["detail"].lower()


def test_forget_customer_choices_surfaces_storage_errors(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def deny_removal(path: Path | None) -> bool:
        raise PermissionError("synthetic storage failure")

    monkeypatch.setattr("webapp.main.clear_last_decisions", deny_removal)
    response = client.request(
        "DELETE", "/api/customer/decisions",
        json={"customer_tenant": "11111111-1111-1111-1111-111111111111"},
    )
    assert response.status_code == 500
    assert "saved choices" in response.json()["detail"].lower()


def test_resource_graph_inventory_upload_is_supplemental_and_not_stored(
    client: TestClient, deck_bytes: bytes, env_localappdata: Path
) -> None:
    uploaded_deck = client.post(
        "/api/sources/upload",
        files={"deck": ("test.pptx", deck_bytes, "application/octet-stream")},
    ).json()
    before_decisions = client.post("/api/decisions", json=uploaded_deck).json()
    before_files = set(env_localappdata.rglob("*"))

    response = client.post(
        "/api/inventory/resource-graph/upload",
        files={
            "file": (
                "inventory.csv",
                b"ResourceType,Quantity\nmicrosoft.compute/virtualmachines,125\n"
                b"microsoft.storage/storageaccounts,47\n",
                "text/csv",
            )
        },
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "resource_count": 172,
        "resource_type_count": 2,
        "resource_types": {
            "microsoft.compute/virtualmachines": 125,
            "microsoft.storage/storageaccounts": 47,
        },
    }
    assert set(env_localappdata.rglob("*")) == before_files
    assert client.post("/api/decisions", json=uploaded_deck).json() == before_decisions


@pytest.mark.parametrize(
    ("filename", "content", "message"),
    [
        ("inventory.csv", b"ResourceType\nmicrosoft.compute/virtualmachines\n", "Quantity"),
        ("inventory.csv", b"ResourceType,Quantity\nmicrosoft.compute/virtualmachines,0\n",
         "positive integer"),
        ("inventory.txt", b"ResourceType,Quantity\nmicrosoft.compute/virtualmachines,1\n",
         ".csv"),
    ],
)
def test_resource_graph_inventory_upload_reports_validation_errors(
    client: TestClient, filename: str, content: bytes, message: str
) -> None:
    response = client.post(
        "/api/inventory/resource-graph/upload",
        files={"file": (filename, content, "text/csv")},
    )

    assert response.status_code == 400
    assert message in response.json()["detail"]


def test_resource_graph_inventory_upload_limits_file_size(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("webapp.resource_graph_inventory.MAX_CSV_BYTES", 10)

    response = client.post(
        "/api/inventory/resource-graph/upload",
        files={"file": ("inventory.csv", b"ResourceType,Quantity\n", "text/csv")},
    )

    assert response.status_code == 413
    assert "10 MB" in response.json()["detail"]


def test_resource_graph_inventory_upload_uses_existing_request_guard(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUB_REQUIRE_SIGN_IN", "1")
    files = {"file": ("inventory.csv", b"ResourceType,Quantity\nexample/type,2\n", "text/csv")}
    url = "/api/inventory/resource-graph/upload"

    assert client.post(url, files=files).status_code == 401
    signed_in = {"x-ms-client-principal-id": "inventory-test-user"}
    assert client.post(url, files=files, headers=signed_in).status_code == 200
    assert client.post(
        url, files=files, headers={**signed_in, "origin": "https://untrusted.example"}
    ).status_code == 403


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


def test_demo_examples_library_upload_status_and_delete(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TUB_DEMO_EXAMPLES_DIR", str(tmp_path / "examples"))
    transcript = (
        "WEBVTT\n\n00:00:01.000 --> 00:00:05.000\nOpen the portal, search for the service, "
        "select Create, enter a name, then run the sample request to show the result.\n"
    )

    uploaded = client.post(
        "/api/demo-examples/upload",
        files={"file": ("Recorded demo.vtt", transcript.encode(), "text/vtt")},
    )
    assert uploaded.status_code == 200, uploaded.text
    body = uploaded.json()
    assert body["files"] == ["Recorded demo.vtt"]
    assert body["transcript_examples"] == 1

    rejected = client.post(
        "/api/demo-examples/upload",
        files={"file": ("payload.exe", b"MZ", "application/octet-stream")},
    )
    assert rejected.status_code == 400

    deleted = client.delete("/api/demo-examples/files/Recorded%20demo.vtt")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["files"] == []
    assert client.delete("/api/demo-examples/files/..%5Csecret.vtt").status_code == 400


def test_online_demo_proposal_learns_from_selected_examples(
    client: TestClient, deck_bytes: bytes, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import webapp.main as wm
    from app.demo import fallback_demo

    monkeypatch.chdir(tmp_path)
    examples_dir = tmp_path / "examples"
    examples_dir.mkdir()
    monkeypatch.setenv("TUB_DEMO_EXAMPLES_DIR", str(examples_dir))
    (examples_dir / "Update One walkthrough.txt").write_text(
        "Update One demo: open the portal, select Create, enter a name, and run the sample.",
        encoding="utf-8",
    )
    uploaded = client.post(
        "/api/sources/upload",
        files={"deck": ("demo.pptx", deck_bytes,
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    ).json()

    def no_updates() -> list:
        raise RuntimeError("offline test")

    captured: dict[str, object] = {}

    def fake_generate(client_: object, **kwargs: object) -> tuple:
        captured.update(kwargs)
        return fallback_demo(str(kwargs["update_title"])), False

    monkeypatch.setattr(wm, "fetch_azure_updates", no_updates)
    monkeypatch.setattr(wm, "fetch_official_source_documentation", lambda urls: ("", []))
    monkeypatch.setattr(wm, "fetch_demo_documentation", lambda title, **_: ("", []))
    monkeypatch.setattr("app.aoai_client.AzureOpenAIChatClient", lambda: object())
    monkeypatch.setattr(wm, "generate_demo_with_fallback", fake_generate)

    proposed = client.post(
        "/api/demos/propose",
        json={"deck": uploaded["deck"], "update_title": "Update One", "slide_indices": [1]},
    )

    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["examples_used"] == ["Update One walkthrough.txt"]
    examples = captured["demo_examples"]
    assert isinstance(examples, list) and len(examples) == 1
    assert "transcript of a recorded demo video" in examples[0]


def _upload(client: TestClient, deck_bytes: bytes) -> str:
    return client.post(
        "/api/sources/upload",
        files={"deck": ("demo.pptx", deck_bytes,
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    ).json()["deck"]


def _fake_analyzer(calls: list[str], status: str = "recommended"):
    from app.demo_recommend import DemoRecommendation

    def analyze(title: str, **kwargs: object) -> DemoRecommendation:
        calls.append(title)
        return DemoRecommendation(
            update_title=title,
            demo_recommendation_status=status,  # type: ignore[arg-type]
            demo_confidence="High",
            last_validated="2026-11-18",
        )

    return analyze


def test_demo_recommendations_are_cached_and_refreshable(
    client: TestClient, deck_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    import webapp.main as wm

    calls: list[str] = []
    monkeypatch.setattr(wm, "fetch_azure_updates", lambda: [])
    monkeypatch.setattr("app.demo_recommend.analyze_update", _fake_analyzer(calls))
    deck = _upload(client, deck_bytes)
    body = {"deck": deck, "updates": [{"update_title": "Update One", "slide_indices": [1]}]}

    first = client.post("/api/demos/recommendations", json=body)
    second = client.post("/api/demos/recommendations", json=body)
    refreshed = client.post("/api/demos/recommendations", json={**body, "refresh": True})

    assert first.status_code == 200, first.text
    item = first.json()["items"][0]
    assert item["recommendation"]["demo_recommendation_status"] == "recommended"
    assert item["cached"] is False
    assert second.json()["items"][0]["cached"] is True
    assert refreshed.json()["items"][0]["cached"] is False
    assert len(calls) == 2


def test_demo_recommendations_report_changes_found_on_revalidation(
    client: TestClient, deck_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    import webapp.main as wm

    monkeypatch.setattr(wm, "fetch_azure_updates", lambda: [])
    deck = _upload(client, deck_bytes)
    body = {"deck": deck, "updates": [{"update_title": "Update One", "slide_indices": [1]}]}
    monkeypatch.setattr("app.demo_recommend.analyze_update", _fake_analyzer([], "recommended"))
    client.post("/api/demos/recommendations", json=body)

    monkeypatch.setattr("app.demo_recommend.analyze_update", _fake_analyzer([], "not_recommended"))
    item = client.post(
        "/api/demos/recommendations", json={**body, "refresh": True}
    ).json()["items"][0]

    assert item["changed"] is True
    assert item["previous_status"] == "recommended"
    assert "Recommendation updated" in item["notice"]


def test_demo_recommendations_offline_serves_cache_only(
    client: TestClient, deck_bytes: bytes
) -> None:
    deck = _upload(client, deck_bytes)

    offline = client.post(
        "/api/demos/recommendations",
        json={"deck": deck, "offline": True,
              "updates": [{"update_title": "Update One", "slide_indices": [1]}]},
    ).json()["items"][0]["recommendation"]

    assert offline["analysis_state"] == "unavailable"
    assert offline["demo_recommendation_status"] == "not_recommended"


def test_demo_recommendation_failure_for_one_update_does_not_fail_the_batch(
    client: TestClient, deck_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    import webapp.main as wm

    def flaky(title: str, **kwargs: object):
        if title == "Update One":
            raise RuntimeError("boom")
        return _fake_analyzer([])(title)

    monkeypatch.setattr(wm, "fetch_azure_updates", lambda: [])
    monkeypatch.setattr("app.demo_recommend.analyze_update", flaky)
    deck = _upload(client, deck_bytes)

    response = client.post(
        "/api/demos/recommendations",
        json={"deck": deck, "updates": [{"update_title": "Update One"},
                                        {"update_title": "Update Two"}]},
    )

    assert response.status_code == 200, response.text
    first, second = response.json()["items"]
    assert first["recommendation"]["analysis_state"] == "unavailable"
    assert second["recommendation"]["demo_recommendation_status"] == "recommended"


def test_demo_recommendations_reject_paths_outside_workdir(client: TestClient) -> None:
    response = client.post(
        "/api/demos/recommendations",
        json={"deck": "C:/Windows/win.ini", "updates": [{"update_title": "x"}]},
    )
    assert response.status_code == 400


def _acr_csv_for_last_six_months() -> bytes:
    from datetime import date

    today = date.today()
    months = []
    year, month = today.year, today.month
    for _ in range(6):
        month -= 1
        if month == 0:
            year, month = year - 1, 12
        months.insert(0, f"{year}-{month:02d}")
    lines = ["Service Name,Month,ACR"]
    for index, label in enumerate(months):
        lines.append(f"Azure App Service,{label},{1000 if index < 3 else 2500}")
        lines.append(f"Storage,{label},800")
    return "\n".join(lines).encode()


def test_acr_export_drives_relevance_and_speaker_script_context(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import webapp.main as wm

    prs = Presentation()
    for title in ("Generally Available: Azure App Service Premium v4", "Unrelated update"):
        prs.slides.add_slide(prs.slide_layouts[5]).shapes.title.text = title
    buf = io.BytesIO()
    prs.save(buf)
    deck = client.post(
        "/api/sources/upload",
        files={"deck": ("acr.pptx", buf.getvalue(),
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    ).json()["deck"]

    summary = client.post(
        "/api/acr/upload", files={"file": ("acr.csv", _acr_csv_for_last_six_months(), "text/csv")}
    )
    assert summary.status_code == 200, summary.text
    acr = summary.json()
    trends = {s["service"]: s for s in acr["services"]}
    assert trends["Azure App Service"]["status"] == "increasing"
    assert trends["Storage"]["status"] == "stable"
    assert " vs " in acr["period"]

    decisions = client.post("/api/decisions", json={"deck": deck, "acr": acr}).json()["decisions"]
    app_service = next(d for d in decisions if "App Service" in d["update_title"])
    unrelated = next(d for d in decisions if d["update_title"] == "Unrelated update")
    assert app_service["relevance"] == "HIGH" and app_service["keep"] is True
    assert app_service["acr_trends"][0]["service"] == "Azure App Service"
    assert "recent_monthly" not in app_service["acr_trends"][0]
    assert unrelated["acr_trends"] == []

    captured: dict[str, object] = {}

    def fake_submit_run(**kwargs: object) -> str:
        captured.update(kwargs)
        return "job"

    monkeypatch.setattr(wm.jobs, "submit_run", fake_submit_run)
    run = client.post(
        "/api/runs",
        json={"deck": deck, "decisions": decisions, "offline": True,
              "acr_period": acr["period"]},
    )
    assert run.status_code == 200, run.text
    consumption = captured["consumption_by_slide"]
    assert isinstance(consumption, dict)
    text = consumption[app_service["slide_indices"][0]]
    assert "Azure App Service consumption is increasing" in text
    assert acr["period"] in text
    assert "2500" not in text and "$" not in text


def test_acr_upload_rejects_bad_files(client: TestClient) -> None:
    wrong_type = client.post(
        "/api/acr/upload", files={"file": ("acr.pdf", b"x", "application/pdf")}
    )
    unreadable = client.post(
        "/api/acr/upload", files={"file": ("acr.csv", b"a,b\n1,2", "text/csv")}
    )

    assert wrong_type.status_code == 400
    assert unreadable.status_code == 400
    assert "could not find the ACR columns" in unreadable.json()["detail"]