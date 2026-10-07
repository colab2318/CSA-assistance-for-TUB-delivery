from __future__ import annotations

import httpx

from app.demo_docs import fetch_demo_documentation, fetch_official_source_documentation


def test_fetch_demo_documentation_returns_official_page_content() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/search":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Create a virtual machine",
                            "url": (
                                "https://learn.microsoft.com/en-us/azure/"
                                "virtual-machines/windows/quick-create-portal"
                            ),
                            "description": "Create a VM.",
                        },
                        {
                            "title": "Untrusted",
                            "url": "https://example.com/not-allowed",
                            "description": "Ignore this.",
                        },
                    ]
                },
            )
        return httpx.Response(
            200,
            text=(
                "<html><nav>Skip navigation</nav><main>"
                "<h1>Create a virtual machine</h1>"
                "<ol><li>Search for Virtual machines.</li>"
                "<li>Select + Create, then Azure virtual machine.</li></ol>"
                "</main></html>"
            ),
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        context, sources = fetch_demo_documentation("Azure VM update", client=client)

    assert "Search for Virtual machines" in context
    assert "Select + Create" in context
    assert "Skip navigation" not in context
    assert sources == [
        "https://learn.microsoft.com/en-us/azure/"
        "virtual-machines/windows/quick-create-portal"
    ]


def test_fetch_demo_documentation_handles_search_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        context, sources = fetch_demo_documentation("Unavailable", client=client)

    assert context == ""
    assert sources == []


def test_fetch_official_source_documentation_uses_input_links() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=(
                "<html><main><h1>Configure the feature</h1>"
                "<p>Select Create and verify the deployment succeeds.</p></main></html>"
            ),
            request=request,
        )

    source = "https://learn.microsoft.com/en-us/azure/example-service/configure"
    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        context, sources = fetch_official_source_documentation(
            [source, "https://example.com/untrusted"],
            client=client,
        )

    assert "OFFICIAL SOURCE FROM INPUT PPTX/TOC" in context
    assert "Select Create" in context
    assert sources == [source]


def test_service_specific_queries_use_dynamic_official_results() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/search":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Configure Widget mode",
                            "url": (
                                "https://learn.microsoft.com/en-us/azure/"
                                "example-service/how-to/configure-widget"
                            ),
                            "description": "Configure and validate Widget mode.",
                        }
                    ]
                },
            )
        title = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(
            200,
            text=(
                "<html><main>"
                f"<h1>{title}</h1>"
                "<h2>Requirements</h2>"
                "<p>Use an Azure Databricks workspace in a supported region.</p>"
                "<ol><li>Open the documented product experience.</li>"
                "<li>Select the documented model.</li>"
                "<li>Verify the expected result.</li></ol>"
                "</main></html>"
            ),
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        context, sources = fetch_demo_documentation(
            "Generally available: Widget mode on Azure Example Service",
            source_context="Widget mode provides a customer-facing playground.",
            client=client,
        )

    assert "configure-widget" in context
    assert sources == [
        "https://learn.microsoft.com/en-us/azure/"
        "example-service/how-to/configure-widget"
    ]


def test_duplicate_search_result_keeps_higher_toc_priority() -> None:
    capability_url = (
        "https://learn.microsoft.com/en-us/azure/aks/app-routing-gateway-api"
    )
    generic_url = (
        "https://learn.microsoft.com/en-us/azure/virtual-wan/how-to-routing"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/search":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Application Routing with Gateway API",
                            "url": capability_url,
                            "description": "Configure the selected AKS capability.",
                        },
                        {
                            "title": "Application gateway routing",
                            "url": generic_url,
                            "description": "Generic routing procedure.",
                        },
                    ]
                },
            )
        if request.url.path.endswith("/azure/aks/toc.json"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "toc_title": "Application Routing with Gateway API",
                            "href": capability_url,
                        }
                    ]
                },
            )
        if request.url.path.endswith("/toc.json"):
            return httpx.Response(200, json={"items": []})
        title = (
            "Application Routing with Gateway API"
            if str(request.url) == capability_url
            else "Generic routing"
        )
        return httpx.Response(
            200,
            text=(
                "<html><main>"
                f"<h1>{title}</h1>"
                "<p>Create the resource. Configure the capability. Run the sample.</p>"
                "</main></html>"
            ),
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        _, sources = fetch_demo_documentation(
            "Generally Available: Application Routing with Gateway API",
            client=client,
        )

    assert sources[0] == capability_url


def test_queries_and_ranking_are_topic_agnostic() -> None:
    from app.demo_docs import _build_queries, _link_score

    first = _build_queries(
        "Generally Available: Alpha widgets in Azure Example", "Alpha widgets", ""
    )
    second = _build_queries(
        "Generally Available: Beta gadgets in Azure Sample", "Beta gadgets", ""
    )

    def template(queries: list[str], subject: str, platform: str) -> list[str]:
        slug = f"{subject} {platform}".casefold().replace(" ", "-")
        return [
            query.replace(slug, "<slug>").replace(subject, "<capability>")
            .replace(platform, "<platform>")
            for query in queries
        ]

    assert template(first, "Alpha widgets", "Azure Example") == template(
        second, "Beta gadgets", "Azure Sample"
    )
    for keyword in ("playground", "agent", "guardrail", "foundry", "workspace"):
        url = f"https://learn.microsoft.com/en-us/azure/example/{keyword}-quickstart"
        neutral = "https://learn.microsoft.com/en-us/azure/example/neutral-quickstart"
        assert _link_score("Alpha widgets in Azure Example", url, "Quickstart") == _link_score(
            "Alpha widgets in Azure Example", neutral, "Quickstart"
        ), keyword
