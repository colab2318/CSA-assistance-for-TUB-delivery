from __future__ import annotations

import json
from typing import Any

import pytest

from app.demo import (
    fallback_demo,
    generate_demo,
    generate_demo_with_fallback,
    sanitize_customer_text,
)
from app.errors import GenerationError


class DemoClient:
    def __init__(self, payloads: list[dict[str, Any] | str | Exception]) -> None:
        self.payloads = payloads
        self.calls = 0
        self.users: list[str] = []

    def complete_json(self, system: str, user: str, *, temperature: float = 0.3) -> str:
        self.users.append(user)
        payload = self.payloads[min(self.calls, len(self.payloads) - 1)]
        self.calls += 1
        if isinstance(payload, Exception):
            raise payload
        return payload if isinstance(payload, str) else json.dumps(payload)


def _generation_args() -> dict[str, object]:
    return {
        "update_title": "Azure Example Update",
        "slide_title": "Example",
        "slide_body": "Documented body.",
        "existing_notes": "Documented notes.",
        "official_context": "Official description.",
        "customer_context": "",
        "source_references": ["https://learn.microsoft.com/example"],
        "documentation_context": (
            "Open https://portal.azure.com. Search for Virtual machines. "
            "Select + Create, then Azure virtual machine."
        ),
    }


def _buildable_payload() -> dict[str, Any]:
    payload = fallback_demo("Wrong model title").model_dump()
    payload["setup"]["environment_steps"] = [
        "Open https://portal.azure.com, sign in with <demo-admin>, then select the "
        "<lab-directory> directory.",
        "Search for Resource groups, select Resource groups under Services, then click + Create.",
        "On the Basics tab, select <lab-subscription>, enter <demo-rg> in Resource group, "
        "select <region>, then click Review + create > Create.",
        "Search for Virtual machines, select Virtual machines under Services, then click "
        "+ Create > Azure virtual machine.",
        "On the Basics tab, select <lab-subscription> and <demo-rg>, then enter <demo-vm> "
        "in Virtual machine name.",
        "On the Basics tab, select <region>, choose the documented image and <demo-size>, "
        "then select SSH public key for Authentication type.",
        "Enter <demo-user> in Username, select Generate new key pair, then open the "
        "Networking tab.",
        "On the Networking tab, select <demo-vnet> and <demo-subnet>, choose None for "
        "Public inbound ports, then click Review + create.",
        "Click Create, enter <demo-key> in Key pair name, then click Download private key "
        "and create resource.",
        "Open the deployed <demo-vm>, select Connect > Connect via Azure Bastion, enter "
        "<demo-user>, then click Connect.",
        "Open Cloud Shell from https://portal.azure.com, select Bash, then run "
        "`az group show --name <demo-rg> --output table`.",
        "Upload <sample-request.json> in Cloud Shell using Manage files > Upload, then run "
        "`cat sample-request.json` to prepare the synthetic demo input.",
    ]
    payload["setup"]["commands_and_navigation"] = [
        "Azure portal > search for the documented service > Create."
    ]
    return payload


def test_fallback_demo_is_validation_first_and_complete() -> None:
    content = fallback_demo(
        "Azure Example Update",
        source_references=["Current TUB deck: slide 2", "https://learn.microsoft.com/example"],
    )

    assert content.demo_title == "Demo: Azure Example Update"
    assert len(content.demo_flow) >= 2
    assert len(content.setup.environment_steps) >= 3
    assert any(
        item.startswith("CSA VALIDATION REQUIRED:")
        for item in content.setup.required_access
    )
    assert content.setup.validation_required == []
    assert content.setup.sources[-1] == "https://learn.microsoft.com/example"
    assert content.setup.last_validated


def test_customer_text_redacts_identifiers_and_secret_values() -> None:
    text = (
        "Use subscription id=11111111-1111-1111-1111-111111111111 "
        "with api_key=do-not-show."
    )

    sanitized = sanitize_customer_text(text)

    assert "11111111-1111-1111-1111-111111111111" not in sanitized
    assert "do-not-show" not in sanitized
    assert sanitized.count("[REDACTED]") == 2


def test_generate_demo_retries_invalid_json_and_controls_sources() -> None:
    payload = _buildable_payload()
    payload["customer_value"] = ["First customer outcome.", "Second customer outcome."]
    payload["setup"]["environment_steps"][5] = (
        "On the Basics tab, select <region>, choose the documented image and <demo-size>, "
        "then select SSH public key for Authentication type. "
        "CSA VALIDATION REQUIRED: Confirm the approved lab region."
    )
    payload["setup"]["sources"] = ["https://untrusted.example"]
    payload["setup"]["last_validated"] = "2000-01-01"
    client = DemoClient(["not json", payload])

    content = generate_demo(client, **_generation_args())  # type: ignore[arg-type]

    assert client.calls == 2
    assert "PREVIOUS_ATTEMPT_JSON" in client.users[1]
    assert "not json" in client.users[1]
    assert content.update_title == "Azure Example Update"
    assert content.customer_value == "First customer outcome. Second customer outcome."
    assert content.setup.environment_steps[5].startswith(
        "On the Basics tab, select <region>"
    )
    assert "CSA VALIDATION REQUIRED: Confirm the approved lab region." in (
        content.setup.required_access
    )
    assert content.setup.validation_required == []
    assert content.setup.validation_steps == []
    assert content.setup.sources == ["https://learn.microsoft.com/example"]
    assert content.setup.last_validated != "2000-01-01"


def test_all_topics_move_checks_and_confirmations_to_prerequisites() -> None:
    payload = _buildable_payload()
    payload["setup"]["required_access"] = ["Use an isolated CSA lab subscription."]
    payload["setup"]["required_access"].extend(["3.", "4"])
    payload["setup"]["environment_steps"].extend(
        [
            "Check that the feature is available in the selected region.",
            "Confirm that the deployment completed.",
            "Verify that the sample result appears.",
        ]
    )
    payload["setup"]["validation_steps"] = [
        "Validate the full flow before presenting.",
        "Review the expected result with the demo identity.",
    ]
    payload["setup"]["validation_required"] = [
        "Confirm tenant eligibility against current Microsoft documentation."
    ]

    content = generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]

    prerequisite_text = "\n".join(content.setup.required_access)
    assert "Check that the feature is available" in prerequisite_text
    assert "Confirm that the deployment completed" in prerequisite_text
    assert "Verify that the sample result appears" in prerequisite_text
    assert "Validate the full flow before presenting" in prerequisite_text
    assert "Review the expected result" in prerequisite_text
    assert "CSA VALIDATION REQUIRED: Confirm tenant eligibility" in prerequisite_text
    assert all(
        not step.casefold().startswith(
            ("check ", "confirm ", "review ", "validate ", "verify ")
        )
        for step in content.setup.environment_steps
    )
    assert content.setup.validation_steps == []
    assert content.setup.validation_required == []
    assert "3." not in content.setup.required_access
    assert "4" not in content.setup.required_access


def test_generate_demo_raises_after_three_failures() -> None:
    client = DemoClient([GenerationError("unavailable")])

    with pytest.raises(GenerationError, match="exhausted"):
        generate_demo(client, **_generation_args())  # type: ignore[arg-type]

    assert client.calls == 3


def test_generate_demo_rejects_tasks_that_do_not_explain_how() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][3] = (
        "Create the required virtual machine using the supplied command."
    )
    client = DemoClient([payload])

    with pytest.raises(GenerationError, match="exhausted"):
        generate_demo(client, **_generation_args())  # type: ignore[arg-type]

    assert client.calls == 3


def test_generate_demo_accepts_full_command_after_supplied_command_label() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][3] = (
        "Create <demo-vm> using the supplied command: az vm create "
        "--resource-group <demo-rg> --name <demo-vm> --image <image> "
        "--admin-username <demo-user>."
    )

    content = generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]

    assert "az vm create" in content.setup.environment_steps[3]


def test_generate_demo_accepts_explicit_configuration_file_instructions() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][6] = (
        "In a local text editor, create <manifest-file>.yaml and enter "
        "apiVersion: example.io/v1, kind: Demo, metadata.name: <demo-name>, "
        "and spec.mode: test."
    )

    content = generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]

    assert "apiVersion: example.io/v1" in content.setup.environment_steps[6]


def test_generate_demo_accepts_explicit_multiline_yaml_block() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][6] = (
        "Configure the demo listener by adding this block under spec:\n"
        "listeners:\n"
        "  - name: http\n"
        "    port: 80\n"
        "    protocol: HTTP"
    )

    content = generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]

    assert "protocol: HTTP" in content.setup.environment_steps[6]


def test_generate_demo_accepts_explicit_dotted_config_assignment() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][6] = (
        "Configure <manifest-file>.yaml spec.gatewayClassName as <gateway-class> "
        "to select the documented test implementation."
    )

    content = generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]

    assert "spec.gatewayClassName" in content.setup.environment_steps[6]


def test_generate_demo_accepts_named_ui_context_with_exact_actions() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][3:9] = [
        "On the Select additional features screen, select Continue to create your "
        "resource to open Create language.",
        "In Create language, set Subscription to <subscription-id>.",
        "In Name, enter <language-resource-name>.",
        "Select the Responsible AI Notice checkbox.",
        "Select Review + Create.",
        "In the Azure-Language-Document-PII redaction entry, select Open in Playground.",
    ]

    content = generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]

    assert content.setup.environment_steps[3].startswith(
        "On the Select additional features screen"
    )
    assert content.setup.environment_steps[8].endswith("Open in Playground.")


def test_generate_demo_rejects_unnamed_ui_target() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][3] = "Select the appropriate option."

    with pytest.raises(GenerationError, match="exhausted"):
        generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]


def test_generate_demo_counts_apply_and_save_as_build_actions() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][6] = (
        "Save <manifest-file>.yaml with apiVersion: example.io/v1, kind: Demo, "
        "metadata.name: <demo-name>, and spec.mode: test."
    )
    payload["setup"]["environment_steps"][7] = (
        "Apply <manifest-file>.yaml by running "
        "`kubectl apply --filename <manifest-file>.yaml --namespace <demo-namespace>`."
    )

    content = generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]

    assert content.setup.environment_steps[6].startswith("Save ")
    assert content.setup.environment_steps[7].startswith("Apply ")


def test_generate_demo_rejects_dependency_only_walkthrough() -> None:
    payload = _buildable_payload()
    payload["update_title"] = "Application Routing with Gateway API"
    client = DemoClient([payload])
    args = _generation_args()
    args["update_title"] = "Application Routing with Gateway API"

    with pytest.raises(GenerationError, match="exhausted"):
        generate_demo(client, **args)  # type: ignore[arg-type]

    assert client.calls == 3


def test_generate_demo_rejects_setup_without_final_demo_execution() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][-1] = (
        "Configure <sample-request.json> in Cloud Shell by entering the synthetic "
        "request fields and safe test values."
    )
    client = DemoClient([payload])

    with pytest.raises(GenerationError, match="exhausted"):
        generate_demo(client, **_generation_args())  # type: ignore[arg-type]

    assert client.calls == 3


def test_online_generation_failure_does_not_return_generic_lab() -> None:
    client = DemoClient([GenerationError("unavailable")])

    with pytest.raises(GenerationError, match="exhausted"):
        generate_demo_with_fallback(client, **_generation_args())

    assert client.calls == 3


def test_offline_generation_uses_validation_first_fallback() -> None:
    content, degraded = generate_demo_with_fallback(None, **_generation_args())

    assert degraded is True
    assert content.update_title == "Azure Example Update"
    assert any(
        item.startswith("CSA VALIDATION REQUIRED:")
        for item in content.setup.required_access
    )
    assert content.setup.validation_required == []


def test_topic_generation_failure_never_uses_a_hardcoded_recipe() -> None:
    client = DemoClient([GenerationError("unavailable")])
    args = _generation_args()
    args["update_title"] = "Public Preview: Future Widget mode on Azure Example Service"
    args["source_references"] = [
        "https://learn.microsoft.com/en-us/azure/example-service/how-to/configure-widget"
    ]

    with pytest.raises(GenerationError, match="exhausted"):
        generate_demo_with_fallback(client, **args)

def test_generate_demo_supplies_examples_as_style_references_only() -> None:
    client = DemoClient([_buildable_payload()])
    args = _generation_args()
    args["demo_examples"] = [
        "SOURCE: prior.pptx, slides 3-4\nTITLE: Prior demo\nSLIDE CONTENT:\nPre-create\nDemo"
    ]

    generate_demo(client, **args)  # type: ignore[arg-type]

    prompt = client.users[0]
    assert "DEMO_EXAMPLES (structure and style references only" in prompt
    assert "EXAMPLE 1:\nSOURCE: prior.pptx, slides 3-4" in prompt


def test_generate_demo_without_examples_marks_block_empty() -> None:
    client = DemoClient([_buildable_payload()])

    generate_demo(client, **_generation_args())  # type: ignore[arg-type]

    assert "DEMO_EXAMPLES (structure and style references only; not evidence for this " \
        "update):\n<<<(none)>>>" in client.users[0]


def test_generate_demo_rejects_customer_text_copied_from_example() -> None:
    copied = "Show how the resource can be moved between regions without any downtime at all"
    payload = _buildable_payload()
    payload["scenario"] = f"{copied}."
    rewritten = _buildable_payload()
    rewritten["scenario"] = "Walk through the documented outcome for this update."
    client = DemoClient([payload, rewritten])
    args = _generation_args()
    args["demo_examples"] = [f"TITLE: Unrelated prior demo\nDemo\n{copied}"]

    content = generate_demo(client, **args)  # type: ignore[arg-type]

    assert client.calls == 2
    assert "copies a DEMO_EXAMPLE verbatim" in client.users[1]
    assert content.scenario.startswith("Walk through")


def test_generate_demo_allows_example_phrases_backed_by_update_evidence() -> None:
    shared = "Show how the resource can be moved between regions without any downtime at all"
    payload = _buildable_payload()
    payload["scenario"] = f"{shared}."
    client = DemoClient([payload])
    args = _generation_args()
    args["slide_body"] = f"Documented body. {shared}."
    args["demo_examples"] = [f"TITLE: Earlier demo of this update\n{shared}"]

    content = generate_demo(client, **args)  # type: ignore[arg-type]

    assert client.calls == 1
    assert content.scenario.startswith("Show how the resource")


def test_generate_demo_accepts_terse_steps_with_concrete_identifiers_and_fields() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][7] = "Select demo-vm-1 from the Virtual machines list."
    payload["setup"]["environment_steps"][8] = "In Username, enter azureuser."

    content = generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]

    assert content.setup.environment_steps[7] == "Select demo-vm-1 from the Virtual machines list."
    assert content.setup.environment_steps[8] == "In Username, enter azureuser."


def test_generate_demo_matches_title_terms_by_simple_stem() -> None:
    payload = _buildable_payload()
    title = "Redundancy for public IPs"
    payload["setup"]["environment_steps"][-2] = (
        "Select Create to deploy <demo-address> as zone-redundant, then run "
        "`az network show --name <demo-address>`."
    )
    payload["setup"]["environment_steps"][-1] = (
        "In the VM Bash prompt, run `curl ifconfig.me` to submit the synthetic test request and "
        "compare the returned IP with the expected address."
    )
    args = _generation_args()
    args["update_title"] = title

    content = generate_demo(DemoClient([payload]), **args)  # type: ignore[arg-type]

    assert content.setup.environment_steps[-1].startswith("In the VM Bash prompt")


def test_generate_demo_still_rejects_vague_lowercase_selection() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][3] = "Select something suitable."

    with pytest.raises(GenerationError, match="exhausted"):
        generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]


def test_generate_demo_counts_under_navigate_and_from_as_build_actions() -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][3:6] = [
        "Under Monitoring, select Advanced platform metrics.",
        "Navigate to Resource groups > <demo-rg> in the Azure portal.",
        "From the Overview page, select Virtual machines under Services.",
    ]

    content = generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]

    assert content.setup.environment_steps[3].startswith("Under Monitoring")
    assert content.setup.environment_steps[4].startswith("Navigate to")


@pytest.mark.parametrize(
    "step",
    [
        "Select the authorized lab subscription in the creation form.",
        "Go to Entra ID > Authentication methods > Policies.",
        "Enter myVNet in Name and select (US) East US in Region.",
        "Under Monitoring, select Advanced platform metrics.",
        "Create the disposable resource group <resource-group> for this scale set.",
        "Save the agent.",
        "In the Hosted Agent creation flow, pick the Foundry project created earlier.",
        "Copy the URI field value from the lab account's Keys page into the temporary store.",
        "On Create key vault, set Region to <approved-vault-region>, resolved during preparation.",
        "In the Amazon Redshift service details, populate the server property with "
        "<redshift-hostname>.",
        "Ask the agent to load <sample-file-name> into the empty lakehouse.",
        "Use the Environments drop-down to select <environment-name>.",
        "Expand Operations.",
        "In the terminal, run claude plugin install fabric-skills@fabric-collection.",
        "On Review + submit, select Create after completing the gate in required_access.",
    ],
)
def test_generate_demo_accepts_concise_self_contained_portal_steps(step: str) -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][3] = step

    content = generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]

    assert content.setup.environment_steps[3] == step


@pytest.mark.parametrize(
    "step",
    [
        "Configure the approved outbound connectivity for myVM using the complete procedure "
        "established in required_access.",
        "Create a dedicated lab environment through the administrator-approved procedure, "
        "using <environment-name>.",
        "Create <storage-account-name> in <resource-group-name>; the supplied sources do not "
        "provide the account-creation controls.",
        "Create the lab environment resources.",
        "Create the Windows lab host using the approved host-provisioning procedure; use "
        "<lab-host-name>.",
        "Create AmazonRedshiftLinkedService using the creation control established during "
        "preparation.",
        "In the terminal, run the supplied command.",
        "Use the documented command to create the resources.",
        "Use the portal.",
    ],
)
def test_generate_demo_rejects_steps_that_defer_or_omit_their_detail(step: str) -> None:
    payload = _buildable_payload()
    payload["setup"]["environment_steps"][3] = step

    with pytest.raises(GenerationError, match="exhausted"):
        generate_demo(DemoClient([payload]), **_generation_args())  # type: ignore[arg-type]