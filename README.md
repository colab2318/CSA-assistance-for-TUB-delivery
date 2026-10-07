# CSA TUB Assistant

Local web app and CLI that augment the monthly **Azure Technical Update Briefing** (TUB) PowerPoint deck with AI-generated Speaker Notes in the CSA's voice. Original deck and slide visuals are never modified — output is always a new PPTX.

See [.github/copilot-instructions.md](.github/copilot-instructions.md) for the binding build rules.

## Setup

Requirements: Windows PowerShell and Python 3.11 or later.

```powershell
git clone https://github.com/colab2318/CSA-assistance-for-TUB-delivery.git
Set-Location ".\CSA-assistance-for-TUB-delivery"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
copy .env.example .env   # then fill in values
```

At minimum, configure `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, and
`AZURE_OPENAI_EMBEDDING_DEPLOYMENT` in `.env`. The chat and embedding values must be the exact
deployment names from the same Foundry resource. Any compatible models can be used; no model
deployment name is built into the application.

> **Embedding model requirement:** A text-generation deployment such as `gpt-5.4` cannot be used
> as `AZURE_OPENAI_EMBEDDING_DEPLOYMENT` because it does not support the embeddings operation.
> Configure a separate embedding-capable deployment, such as one backed by
> `text-embedding-3-small` or `text-embedding-3-large`.

Foundry v1 endpoints ending in `/openai/v1` use the Responses API. Legacy
`https://<resource>.openai.azure.com/` endpoints also require `AZURE_OPENAI_API_VERSION`.
Set `AZURE_OPENAI_TENANT_ID` or `AZURE_OPENAI_SUBSCRIPTION_ID` when the AI resource is in a
different tenant from your default Azure CLI account. Without Azure OpenAI configuration, the
app can still run in deterministic offline mode, but it will not generate AI-authored scripts.

To route generation and embedding calls through an Azure API Management AI Gateway, configure
both `AI_GATEWAY_ENDPOINT` and `AI_GATEWAY_SUBSCRIPTION_KEY`. The gateway endpoint replaces the
direct Foundry endpoint for model calls, and the subscription key is sent in the
`Ocp-Apim-Subscription-Key` header. Leave both values blank to use the direct Foundry connection.

### Troubleshooting Azure OpenAI authentication

If authentication fails because Azure CLI is signed in to a different tenant, sign in to the
tenant that owns the Azure OpenAI resource, then retry:

```powershell
az login --tenant "Tenant ID"
```

## Web app usage

Start the app from the repository directory:

```powershell
.\start-tub.ps1
```

Alternatively, with the virtual environment activated:

```powershell
tub-assistant serve
```

Open <http://127.0.0.1:8765> and follow this workflow:

1. Upload the monthly TUB `.pptx` deck.
2. Optionally upload the matching TUB export `.xlsx`. Exports with columns such as `Title`,
   `Service`, and `Category` are supported; titles are matched to slides automatically.
3. On **Review keep / remove**, optionally add customer context using either tenant access or
   an offline Azure inventory CSV.
4. Review the HIGH, MEDIUM, and LOW relevance ratings and choose which updates to keep.
5. Click **Run**, wait for processing to finish, and click **Download PPTX**.

### Optional demo slides

On **Review keep / remove**, enable **Include Demo** for any kept TUB update. The app proposes
editable, source-grounded demo content for that topic. For each proposal you can:

- generate both a clean customer-facing **Demo + topic title** slide and a presenter-only setup slide;
- generate only the visible demo slide or only the setup instructions;
- edit the scenario, flow, talking points, setup walkthrough, sources, and validation date;
- regenerate one topic without changing other demo proposals;
- exclude the proposal from the final export; and
- keep the presenter setup slide hidden (the default) or explicitly unhide it.

Presenter-only setup slides are labeled **CSA Demo Environment Setup – Presenter Only** and include
access, environment preparation, sample data, validation, cost/cleanup, reset, troubleshooting,
fallback, source, and “last validated” sections. Offline proposals deliberately flag product-specific
commands, roles, SKUs, regions, and licensing for CSA validation instead of inventing them.
In AOAI mode, the proposal service searches current Microsoft Learn content, identifies the Azure
service from the update and source slides, and prioritizes official how-to, quickstart, playground,
resource-creation, validation, troubleshooting, and cleanup pages for that service. The model receives
those page excerpts as grounding and may use only URLs and commands present in that evidence. Every
**Build and configure** action must explain how to perform the task with exact portal controls,
fields and safe placeholder values, or with the complete source-backed command inline. High-level
actions such as “open the documentation,” “provision the required resources,” or “create it using
the supplied command” do not pass the buildable-lab quality gate. The walkthrough must cover both
resource creation and configuration and contain at least ten executable actions. It must not
stop after building dependencies or reference sample workloads/resources that were never created:
multiple executable steps must configure the capability named by the selected TUB update, and one
of the final steps must actually run, submit, open, or invoke the synthetic test against that
capability. If a verified end-to-end walkthrough cannot be produced, the proposal fails visibly
and no generic setup slide is exported. Retrieval and generation run from current source material
for every topic; there are no topic-specific setup recipes.

Grounding also includes official URLs embedded in the selected PPTX slides, presenter notes, and
matching TOC row (including cell hyperlinks). The live Azure Updates catalog is refreshed hourly;
the matching Azure Update and [Azure Updates](https://azure.microsoft.com/en-us/updates/) catalog are
included with the input sources and dynamically discovered Microsoft Learn pages. Non-Microsoft URLs
from the input files are not treated as authoritative setup evidence.
The hidden slide shows a concise, high-contrast preparation checklist. Its **Demo Environment Setup
Walkthrough** presenter notes retain the complete step-by-step instructions, commands, troubleshooting,
sources, cleanup guidance, and validation items so detail is not lost or forced into unreadable text.
The generator removes the template's unused body placeholder, applies one consistent numbering sequence,
and prioritizes verified click-by-click portal actions in the on-slide **Key lab build steps** section.
The selected topic's objective, scenario, prerequisites, demo flow, talking points, expected result,
and fallback are written to the visible demo slide's **Demo Presenter Script** notes so they remain
available to the CSA without covering the customer-facing slide artwork.
When the source deck contains the standard **Demo Topic Slide** layout, the generator uses it
directly. Each demo and its setup slide are inserted immediately after the selected update's final
source slide rather than being appended to the end of the presentation.

#### Learning from example demos

Demo proposals learn how a TUB demo is shaped from example demos instead of hard-coded,
topic-specific rules:

- every slide that uses a layout whose name contains **Demo** in the reference decks on the
  **Style** tab (for example a demo topic slide plus its *What's needed / Pre-create / Demo*
  content slide and presenter hints); and
- transcripts of recorded demo videos uploaded under **Style → Demo examples** (`.vtt`, `.srt`,
  `.docx`, `.txt`, `.md`; download them from the video's **Transcript** pane), stored in
  `assets/demo_examples` or the folder named by `TUB_DEMO_EXAMPLES_DIR`.

For each topic, the most similar examples (by word overlap with the update and its slides) are
given to the model as structure, granularity, pacing, and tone references. They are never
evidence: product facts, commands, and URLs must still come from the update's source slides and
current official documentation, and customer-facing text that copies more than eight
consecutive words from an example is rejected and regenerated. The demo editor shows which
examples were used.

### Offline customer inventory CSV

Use this when the customer cannot provide access to their Azure tenant:

1. Ask the customer for an Azure resources CSV export. A standard Azure Portal export with
   `NAME`, `TYPE`, `RESOURCE GROUP`, `LOCATION`, and `SUBSCRIPTION` columns is supported.
2. On the Review page, choose the file under **Offline Azure inventory CSV**.
3. Confirm that the aggregate subscription, resource, and resource-type counts appear.
4. Review the recalculated relevance ratings, then continue with **Run**.

The CSV must be UTF-8, have a `.csv` extension, and be no larger than 10 MB. Raw ARM resource
types and common Azure Portal friendly type names are supported. The app uses aggregate type,
region, and subscription counts; it does not send resource names, IDs, resource groups, links,
or subscription identifiers to the model. Use **Clear** to remove the imported inventory or
select another CSV to replace it.

### Consumption trends from an MSXi ACR export

Add the customer's Azure Consumed Revenue (ACR) trend to relevance ratings and speaker notes:

1. Export the customer's ACR by service and month from MSXi as `.csv` or `.xlsx` (up to 20 MB).
2. On the Review page, choose the file under **MSXi ACR export (optional)**.
3. Expand the **ACR consumption** summary to check the period, service trends, and any
   excluded rows or warnings.
4. Review the **Consumption** column, then continue with **Run**.

The export layout is detected automatically:

- **Service column:** the most specific named level available, preferring `Service Level 2`,
  then `Service Name`, `Meter Category`, `Service Level 1`, and similar headers.
- **Months:** either a month column (`Month`, `Fiscal Month`, `Date`) plus an ACR column
  (`ACR`, `ACR ($)`, `$ ACR`, `Azure Consumed Revenue`), or one column per month. Labels
  such as `FY26-Mar`, `FY26-M09`, `March 2026`, `Mar-26`, `2026-03`, and `202603` are
  understood; fiscal years start in July.
- Title rows above the header, currency symbols, thousands separators, and `(negative)`
  values are handled. Total/subtotal rows are ignored.

Trend method (per service):

- Only complete months are used. The current and any future month are excluded, as are
  months before a gap. A month is covered when the export contains any row for it; a
  service with no row in a covered month counts as zero for that month.
- The day-normalized average (ACR ÷ days) of the latest three complete months is compared
  with the three months before. With fewer than six months, the windows shrink and a
  warning is shown.
- **Increasing / Dropping:** more than ±10% *and* a change of at least 100 per normalized
  month. **New:** no prior usage. **Stable:** otherwise. **In use:** too little history
  for a trend.

An update matches a service when every significant word of the service name (ignoring
"Azure"/"Microsoft") appears in the update title, or when the service's acronym does (for
example, *Azure Kubernetes Service* → *AKS*). Matched updates are rated **HIGH** because
consumption proves the customer uses the service. A remembered keep/remove decision still
wins.

Speaker notes speak directly to the customer, using only the trend direction and the rounded
percentage. Growth is tied to the update's value, declines are stated neutrally without
guessing the cause, and generated scripts that mention currency amounts are rejected and
regenerated. The export is analyzed in memory and is never stored or logged on the server.
Amounts are shown only in the Review page's summary in your browser.

## Auth modes

Selectable via `AUTH_MODE` env var or `--auth` flag:

- `interactive` (default) — MSAL PKCE / device code; CSA signs in.
- `managed_identity` — for hosted runs (v2).
- `service_principal` — only when explicitly enabled; secret from Key Vault or env.

## CLI usage

```powershell
# Generate scripts for the latest deck in the configured SharePoint folder
tub-assistant run

# Scope to selected TOC update titles
tub-assistant run --updates "Azure OpenAI on Your Data,AKS Automatic"

# Connect to a customer tenant (read-only inventory)
tub-assistant run --customer-tenant <tenant-guid>

# Use a local deck instead of SharePoint
tub-assistant run --deck ".\samples\sample.pptx" --toc ".\samples\sample-toc.xlsx"

# Add extra topics from a YAML file
tub-assistant run --extra-topics ".\samples\customer_topics.yaml"
```

## Hosted web app — customer-tenant inventory

The hosted Container App has two ways to read inventory from a customer's Azure tenant. Pick whichever the customer's admin allows.

### Required: sign-in and host settings for hosted deployments

Customer inventory, uploaded decks, generated decks, and settings are only served to signed-in
users. On Azure Container Apps (`CONTAINER_APP_NAME`) and App Service (`WEBSITE_INSTANCE_ID`),
every `/api/*` route except `/api/health` returns **401** unless the platform's built-in
authentication (Entra ID) is enabled and has set `X-MS-CLIENT-PRINCIPAL-ID` for the request.
Enable it with **Authentication → Add identity provider → Microsoft** and require
authentication for unauthenticated requests.

| Setting | Purpose |
| --- | --- |
| `TUB_ALLOWED_HOSTS` | Comma-separated extra Host names (custom domains, Docker hosts). The platform hostname and `localhost`/`127.0.0.1` are allowed automatically; other Host headers are rejected to block DNS rebinding. |
| `TUB_REQUIRE_SIGN_IN=1` | Enforce the sign-in check on other hosts (for example plain Docker behind an authenticating proxy that sets `X-MS-CLIENT-PRINCIPAL-ID`). |
| `TUB_ALLOW_ANONYMOUS_HOSTED=1` | Disable the hosted sign-in check. Not recommended; only for isolated test environments. |
| `TUB_ALLOWED_AI_HOST_SUFFIXES` | Extra approved host suffixes for the Foundry/Azure OpenAI or AI Gateway endpoint (for example a custom APIM domain). By default only `https://` hosts under `openai.azure.com`, `services.ai.azure.com`, `cognitiveservices.azure.com`, and `azure-api.net` can be saved in Settings. |

Cross-site write requests (a different `Origin`, or `Sec-Fetch-Site: cross-site`) are refused,
uploaded file names are reduced to a safe base name inside the app's working folders, and ARM
error details are returned and logged with subscription/object IDs and UPNs hashed. Customer
sign-in sessions expire on the server after 8 hours, or after 1 hour without use.

#### Per-user data in hosted deployments

Each signed-in CSA (identified by the Entra object ID in `X-MS-CLIENT-PRINCIPAL-ID`) has a
private workspace. Another user's run returns **404**, so its existence is not disclosed.

| Private per user | Shared by the deployment |
| --- | --- |
| Run history, live progress, downloads, and SharePoint upload of outputs | Reference decks and demo examples on the **Style** tab (prior TUB material, not customer data) |
| Uploaded decks/TOCs (`uploads/users/<key>/`) and generated decks (`runs/users/<key>/`) | Settings (AI endpoint and deployment configuration) |
| Remembered keep/remove decisions per customer | |
| Customer-tenant sign-in sessions and pasted ARM tokens | |

`<key>` is a one-way hash of the user's identity. The identity header is trusted only when the
platform sign-in check is enforced (see above). The local desktop app is a single `local` user
whose existing history, uploads, and outputs stay where they were. Runs recorded before this
change belong to that local user and are not visible to signed-in users of a hosted deployment.

### Option A — BYOT (paste-in ARM token, no admin consent)

Use this when the customer tenant blocks third-party app consent.

1. On your machine, sign in to the customer tenant and mint an ARM token using the Azure CLI's first-party app (pre-consented in every tenant):
   ```powershell
   az login --tenant <customer-tenant-id>
   az account get-access-token --tenant <customer-tenant-id> --resource https://management.azure.com --query accessToken -o tsv | Set-Clipboard
   ```
2. Open the hosted web app and go to the **Review** page (upload a deck first so decisions load).
3. Under **Customer tenant ID**, enter the tenant GUID.
4. Below the **Sign in to customer tenant** button you'll see an underlined link **"Paste an ARM token instead (no admin consent needed)"**. Click it.
   - The link only renders when you are *not* already signed in. If you previously signed in via OAuth and see **"Signed in: ..."** with a **Sign out** button, click **Sign out** first.
5. Paste the token into the textarea, click **Use this token**, then click **Reload with this tenant**.

The token is held only in server memory, never logged or persisted, and expires in ~60 minutes. When it expires, repeat steps 1 and 5.

### Option B — OAuth sign-in (requires admin consent in the customer tenant)

Click **Sign in to customer tenant** and complete the AAD prompt. This requires a tenant admin to grant consent to app `122fd3bf-29fc-4545-bfc7-0cf46ca9b632` for the ARM `user_impersonation` delegated scope. If you hit "Need admin approval", use Option A instead.

## Speaker Notes contract

Every processed slide gets a notes block with exactly these three sections, appended *after* any existing notes:

```
--- Speaker Script ---
Customer-Facing Explanation:
<2 to 4 sentences>

Key Benefits:
- <bullet>
(3 to 6 bullets)

Practical Customer Example:
<1 to 3 sentences>
```

## Tests

```powershell
pytest                 # unit tests, ≥ 85% coverage on app/
$env:RUN_INTEGRATION=1; pytest tests\integration
```

## Project layout

```
app/
  cli.py            # Typer entry point
  pipeline.py       # orchestration
  sharepoint.py     # Microsoft Graph client (Sites.Selected)
  pptx_io.py        # python-pptx read/write, notes preservation
  toc.py            # .xlsx + in-deck TOC reconciliation
  style_index.py    # local SQLite+vec style corpus
  generator.py      # AOAI prompt + schema validation + retries
  inventory.py      # Resource Graph (read-only)
  topics.py         # topic ↔ service map
  decisions.py      # keep/remove review + per-customer memory
  logging_utils.py  # safe_log()
  errors.py         # typed exception hierarchy
assets/style/       # local TUB decks (gitignored)
samples/            # sample TOC, topic_map, customer_topics
tests/              # pytest suite
```
