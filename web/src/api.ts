// Tiny typed API client for the FastAPI backend.

export interface Decision {
  update_title: string;
  keep: boolean;
  relevance: 'HIGH' | 'MEDIUM' | 'LOW';
  matched_types: string[];
  slide_indices: number[];
  carried_over: boolean;
  section: string | null;
}
export interface Inventory {
  tenant_id_hash: string;
  subscription_count: number;
  resource_types: Record<string, number>;
  regions: Record<string, number>;
}
export interface DecisionsResponse { decisions: Decision[]; inventory: Inventory | null; inventory_warning: string | null; }
export interface UploadResponse { deck: string; toc: string | null; }
export interface RunSubmitted { job_id: string; }
export interface SourceItem { name: string; last_modified: string; size: number; }
export interface SourceList { decks: SourceItem[]; toc: SourceItem | null; }
export interface StyleStatus { style_dir: string; decks: string[]; indexed_slides: number; cache_path: string; }
export interface HistoryItem {
  id: string; started_at: number; finished_at: number | null;
  deck_name: string; status: string;
  slides_processed: number; slides_degraded: number; slides_skipped: number;
  output_path: string | null; customer_tenant_hash: string | null; errors: string[];
}
export interface AppConfig {
  sharepoint_enabled: boolean; sharepoint_configured: boolean; inventory_enabled: boolean;
  customer_auth_enabled: boolean; customer_byot_enabled: boolean;
  aoai_configured: boolean; auth_mode: string;
}

export interface CustomerAuthStatus {
  enabled: boolean;
  signed_in: boolean;
  tenant_id?: string;
  user_display?: string;
  user_email?: string;
  expires_in_s?: number;
}

export interface SharePointSettings {
  site_id: string; library: string; folder_path: string;
  tenant_id: string; subscription_id: string;
}
export interface AOAISettings {
  endpoint: string; deployment: string; embedding_deployment: string; api_version: string;
  tenant_id: string; subscription_id: string; api_key: string;
  gateway_endpoint: string; gateway_subscription_key: string;
}
export interface AuthSettings {
  mode: string; home_tenant_id: string; client_id: string;
}
export interface Settings {
  sharepoint: SharePointSettings;
  aoai: AOAISettings;
  auth: AuthSettings;
}
export interface SettingsResponse {
  settings: Settings; env_path: string; env_exists: boolean;
}

async function j<T>(r: Response): Promise<T> {
  if (!r.ok) {
    const text = await r.text();
    let detail = text;
    try { const obj = JSON.parse(text); if (obj?.detail) detail = obj.detail; } catch { /* not json */ }
    throw new Error(detail || `${r.status} ${r.statusText}`);
  }
  return r.json() as Promise<T>;
}

export const api = {
  config: () => fetch('/api/config').then(j<AppConfig>),
  customerAuthStatus: () => fetch('/api/customer/status', { credentials: 'same-origin' }).then(j<CustomerAuthStatus>),
  customerAuthLoginUrl: (tenant: string, returnTo: string) =>
    `/api/customer/login?tenant=${encodeURIComponent(tenant)}&return_to=${encodeURIComponent(returnTo)}`,
  customerAuthLogout: () =>
    fetch('/api/customer/logout', { method: 'POST', credentials: 'same-origin' }).then(j<{ ok: boolean }>),
  customerAuthBYOT: (token: string, tenantId?: string) =>
    fetch('/api/customer/arm-token', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin',
      body: JSON.stringify({ token, tenant_id: tenantId || null }),
    }).then(j<{ ok: boolean; tenant_id: string; user_display?: string; user_email?: string; expires_in_s: number }>),
  listSharePoint: () => fetch('/api/sources/sharepoint').then(j<SourceList>),
  fetchSharePoint: (name: string) =>
    fetch('/api/sources/sharepoint/fetch', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    }).then(j<UploadResponse>),
  upload: (deck: File, toc?: File | null) => {
    const fd = new FormData();
    fd.append('deck', deck);
    if (toc) fd.append('toc', toc);
    return fetch('/api/sources/upload', { method: 'POST', body: fd }).then(j<UploadResponse>);
  },
  uploadInventory: (file: File) => {
    const fd = new FormData(); fd.append('file', file);
    return fetch('/api/inventory/upload', { method: 'POST', body: fd }).then(j<Inventory>);
  },
  decisions: (deck: string, toc: string | null, customer_tenant: string | null, inventory?: Inventory | null) =>
    fetch('/api/decisions', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ deck, toc, customer_tenant, inventory: inventory || null }),
    }).then(j<DecisionsResponse>),
  runs: (body: { deck: string; decisions: Decision[]; customer_tenant: string | null;
                 customer_context: string; customer_resource_counts?: Record<string, number>;
                 offline: boolean; output_name?: string }) =>
    fetch('/api/runs', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(j<RunSubmitted>),
  history: () => fetch('/api/history').then(j<HistoryItem[]>),
  deleteHistory: async (jobId: string) => {
    const r = await fetch(`/api/history/${jobId}`, { method: 'DELETE' });
    if (!r.ok && r.status !== 204) {
      const text = await r.text();
      throw new Error(text || `${r.status} ${r.statusText}`);
    }
  },
  styleStatus: () => fetch('/api/style/status').then(j<StyleStatus>),
  styleUpload: (file: File) => {
    const fd = new FormData(); fd.append('file', file);
    return fetch('/api/style/upload', { method: 'POST', body: fd }).then(j<StyleStatus>);
  },
  styleDeleteDeck: (filename: string) =>
    fetch(`/api/style/decks/${encodeURIComponent(filename)}`, { method: 'DELETE' })
      .then(j<StyleStatus>),
  styleRebuild: () => fetch('/api/style/rebuild', { method: 'POST' }).then(j<{ indexed_slides: number }>),
  getSettings: () => fetch('/api/settings').then(j<SettingsResponse>),
  putSettings: (s: Settings) =>
    fetch('/api/settings', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(s),
    }).then(j<SettingsResponse>),
  downloadUrl: (jobId: string) => `/api/runs/${jobId}/download`,
  uploadToSharePoint: (jobId: string) =>
    fetch(`/api/runs/${jobId}/upload`, { method: 'POST' }).then(j<{ webUrl: string }>),
  chat: (body: {
    messages: { role: 'user' | 'assistant'; content: string }[];
    decisions: { update_title: string; keep: boolean; relevance: string;
                 matched_types: string[]; slide_count: number; section: string | null }[];
    inventory: Inventory | null;
    customer_context: string;
  }) =>
    fetch('/api/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(j<{ reply: string }>),
};
