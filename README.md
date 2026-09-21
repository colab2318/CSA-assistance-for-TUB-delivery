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
