"""Pydantic request/response models for the web API."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.demo import DemoPlan
from app.demo_recommend import DemoRecommendation


class SourceListItem(BaseModel):
    name: str
    last_modified: str
    size: int


class SourceList(BaseModel):
    decks: list[SourceListItem]
    toc: SourceListItem | None = None


class FetchRequest(BaseModel):
    name: str  # exact deck filename in the SharePoint folder


class UploadResponse(BaseModel):
    deck: str  # local path
    toc: str | None = None


class TocEntryDTO(BaseModel):
    update_title: str
    section: str
    slide_indices: list[int]


class InventoryDTO(BaseModel):
    tenant_id_hash: str
    subscription_count: int
    resource_types: dict[str, int]
    regions: dict[str, int]


class ACRServiceTrendDTO(BaseModel):
    service: str
    status: str  # increasing | new | stable | dropping | current
    change_pct: float | None = None
    recent_monthly: float = 0.0
    prior_monthly: float | None = None
    latest_month_acr: float = 0.0


class ACRSummaryDTO(BaseModel):
    """Day-normalized ACR trends from an MSXi export. Held by the browser, never stored."""

    service_column: str
    period: str
    recent_months: list[str]
    prior_months: list[str]
    services: list[ACRServiceTrendDTO]
    excluded: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ACRTrendDTO(BaseModel):
    """ACR trend of a service matched to one TUB update (no amounts)."""

    service: str
    status: str
    change_pct: float | None = None


class DecisionDTO(BaseModel):
    update_title: str
    keep: bool
    relevance: str
    matched_types: list[str]
    slide_indices: list[int]
    carried_over: bool
    section: str | None = None
    acr_trends: list[ACRTrendDTO] = Field(default_factory=list)


class CustomerMemoryRequest(BaseModel):
    customer_tenant: str


class DecisionsRequest(BaseModel):
    deck: str  # local path returned from /sources/upload or /sources/fetch
    toc: str | None = None
    customer_tenant: str | None = None
    inventory: InventoryDTO | None = None
    acr: ACRSummaryDTO | None = None


class DecisionsResponse(BaseModel):
    decisions: list[DecisionDTO]
    inventory: InventoryDTO | None = None
    inventory_warning: str | None = None


class RunRequest(BaseModel):
    deck: str
    output_name: str | None = None
    decisions: list[DecisionDTO] = Field(default_factory=list)
    customer_tenant: str | None = None
    customer_context: str = ""
    customer_resource_counts: dict[str, int] = Field(default_factory=dict)
    offline: bool = False
    demos: list[DemoPlan] = Field(default_factory=list)
    acr_period: str = ""  # e.g. "Jul-Sep 2026 vs Apr-Jun 2026"


class DemoProposalRequest(BaseModel):
    deck: str
    toc: str | None = None
    update_title: str
    slide_indices: list[int] = Field(min_length=1)
    customer_context: str = ""
    offline: bool = False


class DemoProposalResponse(BaseModel):
    plan: DemoPlan
    degraded: bool
    warning: str | None = None
    examples_used: list[str] = Field(default_factory=list)


class DemoRecommendationUpdate(BaseModel):
    update_title: str
    slide_indices: list[int] = Field(default_factory=list)


class DemoRecommendationsRequest(BaseModel):
    deck: str
    toc: str | None = None
    updates: list[DemoRecommendationUpdate] = Field(min_length=1, max_length=25)
    refresh: bool = False
    offline: bool = False


class DemoRecommendationItem(BaseModel):
    update_title: str
    slide_indices: list[int] = Field(default_factory=list)
    recommendation: DemoRecommendation
    cached: bool = False
    changed: bool = False
    previous_status: str | None = None
    notice: str | None = None


class DemoRecommendationsResponse(BaseModel):
    items: list[DemoRecommendationItem]


class DemoExamplesStatus(BaseModel):
    examples_dir: str
    files: list[str]
    deck_examples: int
    transcript_examples: int


class RunSubmitted(BaseModel):
    job_id: str


class StyleStatus(BaseModel):
    style_dir: str
    decks: list[str]
    indexed_slides: int
    cache_path: str


class StyleRebuildResponse(BaseModel):
    indexed_slides: int


class HistoryItem(BaseModel):
    id: str
    started_at: float
    finished_at: float | None
    deck_name: str
    status: str
    slides_processed: int
    slides_degraded: int
    slides_skipped: int
    output_path: str | None
    customer_tenant_hash: str | None
    errors: list[str]


class SharePointSettings(BaseModel):
    site_id: str = ""
    library: str = ""
    folder_path: str = ""
    tenant_id: str = ""
    subscription_id: str = ""


class AOAISettings(BaseModel):
    endpoint: str = ""
    deployment: str = ""
    embedding_deployment: str = ""
    api_version: str = ""
    tenant_id: str = ""
    subscription_id: str = ""
    api_key: str = ""
    gateway_endpoint: str = ""
    gateway_subscription_key: str = ""


class AuthSettings(BaseModel):
    mode: str = "interactive"  # interactive | azure_cli | managed_identity | service_principal
    home_tenant_id: str = ""
    client_id: str = ""


class Settings(BaseModel):
    sharepoint: SharePointSettings = Field(default_factory=SharePointSettings)
    aoai: AOAISettings = Field(default_factory=AOAISettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)


class SettingsResponse(BaseModel):
    settings: Settings
    env_path: str
    env_exists: bool


class ChatMessage(BaseModel):
    role: str  # "user" | "assistant"
    content: str


class ChatContextDecision(BaseModel):
    update_title: str
    keep: bool
    relevance: str
    matched_types: list[str] = Field(default_factory=list)
    slide_count: int = 0
    section: str | None = None
    consumption: str = ""  # trend direction/percentage summary, never amounts


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(default_factory=list)
    decisions: list[ChatContextDecision] = Field(default_factory=list)
    inventory: InventoryDTO | None = None
    customer_context: str = ""


class ChatResponse(BaseModel):
    reply: str
