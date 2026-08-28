import { useEffect, useMemo, useRef, useState } from 'react';
import { Decision, Inventory, CustomerAuthStatus, api } from '../api';
import { Source } from '../App';

type ChatMsg = { role: 'user' | 'assistant'; content: string };

function AssistantPanel({
  decisions, inventory, customerContext,
}: {
  decisions: Decision[];
  inventory: Inventory | null;
  customerContext: string;
}) {
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState<ChatMsg[]>([]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const scroller = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (scroller.current) scroller.current.scrollTop = scroller.current.scrollHeight;
  }, [messages, busy]);

  const send = async (text: string) => {
    const t = text.trim();
    if (!t || busy) return;
    const next: ChatMsg[] = [...messages, { role: 'user', content: t }];
    setMessages(next);
    setInput('');
    setBusy(true); setErr(null);
    try {
      const ctxDecisions = decisions.map(d => ({
        update_title: d.update_title,
        keep: d.keep,
        relevance: d.relevance,
        matched_types: d.matched_types,
        slide_count: d.slide_indices.length,
        section: d.section,
      }));
      const r = await api.chat({
        messages: next,
        decisions: ctxDecisions,
        inventory,
        customer_context: customerContext,
      });
      setMessages(m => [...m, { role: 'assistant', content: r.reply }]);
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const suggestions = [
    'Which HIGH-relevance updates should I definitely cover?',
    'Summarize what I am dropping and why it is safe.',
    'Any updates I am keeping that probably do not apply to this customer?',
    'Give me 3 talking points for the AKS-related updates.',
  ];

  // Category-aware quick-ask --------------------------------------------------
  const NO_CAT = '(uncategorized)';
  const categoryStats = useMemo(() => {
    const map = new Map<string, { total: number; kept: number }>();
    for (const d of decisions) {
      const k = (d.section && d.section.trim()) || NO_CAT;
      const cur = map.get(k) ?? { total: 0, kept: 0 };
      cur.total += 1;
      if (d.keep) cur.kept += 1;
      map.set(k, cur);
    }
    return Array.from(map.entries())
      .map(([name, c]) => ({ name, ...c }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [decisions]);

  const [askCategory, setAskCategory] = useState<string>('');
  const categoryQuestions: { label: string; build: (cat: string) => string }[] = [
    {
      label: 'Should I keep this whole category?',
      build: c => `For the category "${c}", should I keep or drop the whole category for this customer? Give a brief recommendation and the trade-off.`,
    },
    {
      label: 'Summarize updates in this category',
      build: c => `Summarize the updates in the "${c}" category in 3-5 short bullets, calling out which ones are most relevant to this customer.`,
    },
    {
      label: 'Top talking points for this category',
      build: c => `Give me 3 customer-friendly talking points covering the "${c}" category for this customer.`,
    },
    {
      label: 'What can I safely drop here?',
      build: c => `Within the "${c}" category, which updates can I most safely drop for this customer, and why?`,
    },
  ];

  if (!open) {
    return (
      <button
        onClick={() => setOpen(true)}
        className="fixed bottom-6 right-6 z-40 px-4 py-3 rounded-full bg-azure-600 text-white shadow-lg hover:bg-azure-700"
        title="Ask the review assistant"
      >
        💬 Ask assistant
      </button>
    );
  }

  return (
    <div className="fixed bottom-6 right-6 z-40 w-[380px] max-w-[95vw] h-[520px] max-h-[80vh] bg-white border border-slate-300 rounded-lg shadow-2xl flex flex-col">
      <div className="flex items-center justify-between px-3 py-2 border-b bg-slate-100 rounded-t-lg">
        <div className="font-semibold text-sm">Review assistant</div>
        <div className="flex items-center gap-2">
          {messages.length > 0 && (
            <button
              onClick={() => { setMessages([]); setErr(null); }}
              className="text-xs text-slate-500 hover:underline"
              disabled={busy}
            >
              Clear
            </button>
          )}
          <button onClick={() => setOpen(false)} className="text-slate-500 hover:text-slate-800" title="Close">✕</button>
        </div>
      </div>

      <div ref={scroller} className="flex-1 overflow-y-auto p-3 space-y-2 text-sm">
        {messages.length === 0 && (
          <div className="text-slate-500 space-y-2">
            <p>Ask about the kept/dropped updates, customer fit, or what to highlight.</p>
            <div className="flex flex-col gap-1">
              {suggestions.map(s => (
                <button
                  key={s}
                  onClick={() => send(s)}
                  className="text-left text-xs px-2 py-1 border border-slate-200 rounded hover:bg-slate-50"
                >
                  {s}
                </button>
              ))}
            </div>

            {categoryStats.length > 1 && (
              <div className="pt-2 mt-2 border-t border-slate-200 space-y-1">
                <div className="text-xs font-medium text-slate-700">Ask about a category</div>
                <select
                  value={askCategory}
                  onChange={e => setAskCategory(e.target.value)}
                  className="w-full border rounded px-2 py-1 text-xs"
                >
                  <option value="">— select category —</option>
                  {categoryStats.map(c => (
                    <option key={c.name} value={c.name}>
                      {c.name} ({c.kept}/{c.total} kept)
                    </option>
                  ))}
                </select>
                <div className="flex flex-col gap-1">
                  {categoryQuestions.map(q => (
                    <button
                      key={q.label}
                      onClick={() => askCategory && send(q.build(askCategory))}
                      disabled={!askCategory}
                      className="text-left text-xs px-2 py-1 border border-slate-200 rounded hover:bg-slate-50 disabled:text-slate-400 disabled:hover:bg-transparent"
                    >
                      {q.label}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
        {messages.map((m, i) => (
          <div
            key={i}
            className={`whitespace-pre-wrap p-2 rounded ${
              m.role === 'user'
                ? 'bg-azure-50 border border-azure-200 ml-6'
                : 'bg-slate-50 border border-slate-200 mr-6'
            }`}
          >
            {m.content}
          </div>
        ))}
        {busy && <div className="text-xs text-slate-500 italic">Thinking…</div>}
        {err && <div className="text-xs text-red-700 bg-red-50 border border-red-200 rounded p-2">{err}</div>}
      </div>

      <form
        onSubmit={(e) => { e.preventDefault(); send(input); }}
        className="border-t p-2 flex gap-2"
      >
        <input
          value={input}
          onChange={e => setInput(e.target.value)}
          placeholder={decisions.length === 0 ? 'Load decisions first…' : 'Ask about these updates…'}
          disabled={busy || decisions.length === 0}
          className="flex-1 border rounded px-2 py-1 text-sm disabled:bg-slate-100"
        />
        <button
          type="submit"
          disabled={busy || !input.trim() || decisions.length === 0}
          className="px-3 py-1 bg-azure-600 text-white rounded text-sm hover:bg-azure-700 disabled:bg-slate-300"
        >
          Send
        </button>
      </form>
    </div>
  );
}

export function ReviewPage({
  source, customerTenant, setCustomerTenant,
  customerContext, setCustomerContext, inventoryEnabled, customerAuthEnabled, customerByotEnabled, onRun, onBack,
}: {
  source: Source;
  customerTenant: string;
  setCustomerTenant: (s: string) => void;
  customerContext: string;
  setCustomerContext: (s: string) => void;
  inventoryEnabled: boolean;
  customerAuthEnabled: boolean;
  customerByotEnabled: boolean;
  onRun: (decisions: Decision[], ctx: string, resourceCounts: Record<string, number>) => void;
  onBack: () => void;
}) {
  const [decisions, setDecisions] = useState<Decision[]>([]);
  const [inventory, setInventory] = useState<Inventory | null>(null);
  const [inventoryWarning, setInventoryWarning] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [authStatus, setAuthStatus] = useState<CustomerAuthStatus | null>(null);
  const [byotOpen, setByotOpen] = useState(false);
  const [byotToken, setByotToken] = useState('');
  const [byotBusy, setByotBusy] = useState(false);
  const [byotErr, setByotErr] = useState<string | null>(null);
  const [offlineInventoryName, setOfflineInventoryName] = useState<string | null>(null);
  const [offlineInventoryBusy, setOfflineInventoryBusy] = useState(false);

  const refreshAuthStatus = async () => {
    if (!customerAuthEnabled && !customerByotEnabled) return;
    try { setAuthStatus(await api.customerAuthStatus()); } catch { /* ignore */ }
  };

  const submitByot = async () => {
    setByotBusy(true); setByotErr(null);
    try {
      await api.customerAuthBYOT(byotToken, customerTenant.trim() || undefined);
      setByotToken('');
      setByotOpen(false);
      await refreshAuthStatus();
    } catch (e) {
      setByotErr(String(e));
    } finally {
      setByotBusy(false);
    }
  };

  const load = async (uploadedInventory: Inventory | null = null) => {
    setLoading(true); setErr(null);
    try {
      const tenant = customerTenant.trim();
      const r = await api.decisions(source.deck, source.toc, uploadedInventory ? null : (tenant || null), uploadedInventory);
      setDecisions(r.decisions);
      setInventory(r.inventory);
      setInventoryWarning(r.inventory_warning);
      if (r.inventory) {
        const top = Object.entries(r.inventory.resource_types)
          .sort((a, b) => b[1] - a[1]).slice(0, 25)
          .map(([k, v]) => `${k} (${v})`).join(', ');
        setCustomerContext(`Customer uses: ${top}. Subscriptions: ${r.inventory.subscription_count}.`);
      }
    } catch (e) { setErr(String(e)); } finally { setLoading(false); }
  };

  const importOfflineInventory = async (file: File) => {
    setOfflineInventoryBusy(true); setErr(null);
    try {
      const imported = await api.uploadInventory(file);
      setOfflineInventoryName(file.name);
      await load(imported);
    } catch (e) {
      setErr(String(e));
    } finally {
      setOfflineInventoryBusy(false);
    }
  };

  const clearOfflineInventory = async () => {
    setOfflineInventoryName(null);
    setInventory(null);
    await load(null);
  };

  useEffect(() => { load(); refreshAuthStatus(); /* on mount + when tenant cleared via Reload */ }, []);

  const toggle = (i: number) =>
    setDecisions(ds => ds.map((d, idx) => idx === i ? { ...d, keep: !d.keep } : d));

  const allKept = decisions.every(d => d.keep);
  const setAll = (v: boolean) => setDecisions(ds => ds.map(d => ({ ...d, keep: v })));

  const NO_CATEGORY = '(uncategorized)';
  const sectionOf = (d: Decision) => (d.section && d.section.trim()) || NO_CATEGORY;

  // Distinct categories with kept-count summary, sorted by name.
  const categories = useMemo(() => {
    const map = new Map<string, { total: number; kept: number }>();
    for (const d of decisions) {
      const k = sectionOf(d);
      const cur = map.get(k) ?? { total: 0, kept: 0 };
      cur.total += 1;
      if (d.keep) cur.kept += 1;
      map.set(k, cur);
    }
    return Array.from(map.entries())
      .map(([name, c]) => ({ name, ...c }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [decisions]);

  const [bulkCategory, setBulkCategory] = useState<string>('');
  const [categoryFilter, setCategoryFilter] = useState<string>('');

  const setCategoryKeep = (category: string, v: boolean) => {
    if (!category) return;
    setDecisions(ds => ds.map(d => sectionOf(d) === category ? { ...d, keep: v } : d));
  };

  const totalSlides = useMemo(
    () => decisions.filter(d => d.keep).reduce((n, d) => n + d.slide_indices.length, 0),
    [decisions]
  );

  // Sortable + searchable view ---------------------------------------------
  type SortKey = 'keep' | 'relevance' | 'matched' | 'category' | null;
  const [sortKey, setSortKey] = useState<SortKey>(null);
  const [sortDesc, setSortDesc] = useState(false);
  const [search, setSearch] = useState('');
  const onSort = (k: Exclude<SortKey, null>) => {
    if (sortKey === k) { setSortDesc(!sortDesc); } else { setSortKey(k); setSortDesc(k !== 'matched' && k !== 'category'); }
  };
  const arrow = (k: Exclude<SortKey, null>) => sortKey !== k ? '' : (sortDesc ? ' ↓' : ' ↑');
  const RELEVANCE_RANK: Record<string, number> = { HIGH: 3, MEDIUM: 2, LOW: 1 };
  const sortedView = useMemo(() => {
    const q = search.trim().toLowerCase();
    let rows = decisions.map((d, i) => ({ d, i }));
    if (q) rows = rows.filter(({ d }) => d.update_title.toLowerCase().includes(q));
    if (categoryFilter) rows = rows.filter(({ d }) => sectionOf(d) === categoryFilter);
    if (sortKey === null) return rows;
    const cmp = (a: { d: Decision }, b: { d: Decision }): number => {
      if (sortKey === 'keep') return Number(a.d.keep) - Number(b.d.keep);
      if (sortKey === 'relevance') return (RELEVANCE_RANK[a.d.relevance] ?? 0) - (RELEVANCE_RANK[b.d.relevance] ?? 0);
      if (sortKey === 'category') return sectionOf(a.d).localeCompare(sectionOf(b.d));
      // matched: by count, then alpha
      const ac = a.d.matched_types.length, bc = b.d.matched_types.length;
      if (ac !== bc) return ac - bc;
      return a.d.matched_types.join(',').localeCompare(b.d.matched_types.join(','));
    };
    rows.sort((a, b) => sortDesc ? -cmp(a, b) : cmp(a, b));
    return rows;
  }, [decisions, sortKey, sortDesc, search, categoryFilter]);

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-semibold">2. Review keep / remove</h2>
        <button onClick={onBack} className="text-sm underline">← Back</button>
      </div>

      <div className="bg-white border rounded p-4 grid grid-cols-2 gap-4">
        <label className="block">
          <span className="text-sm font-medium">Customer tenant ID (optional)</span>
          <input value={customerTenant} onChange={e => setCustomerTenant(e.target.value)}
            placeholder={(inventoryEnabled || customerAuthEnabled || customerByotEnabled) ? 'GUID or contoso.onmicrosoft.com' : 'Disabled on hosted deployment'}
            disabled={!inventoryEnabled && !customerAuthEnabled && !customerByotEnabled}
            className="mt-1 w-full border rounded px-2 py-1 disabled:bg-slate-100 disabled:text-slate-500" />
          <p className="mt-1 text-xs text-slate-500">
            {(inventoryEnabled || customerAuthEnabled) ? (<>
              Tenant <strong>directory</strong> ID (GUID) or verified domain &mdash; not a subscription ID.
              {customerAuthEnabled
                ? <> Click <em>Sign in to customer tenant</em>, complete the AAD prompt, then click <em>Reload</em>.</>
                : <> Triggers an interactive sign-in to that tenant; you must be a guest there.</>}
            </>) : (<>
              Customer Azure inventory requires interactive sign-in to the customer&apos;s tenant
              and is unavailable on this hosted deployment. Use the desktop app to enumerate.
            </>)}
          </p>
          {customerAuthEnabled && (
            <div className="mt-2 text-xs flex flex-wrap items-center gap-2">
              {authStatus?.signed_in ? (
                <>
                  <span className="px-2 py-0.5 rounded bg-green-100 text-green-800">
                    Signed in: {authStatus.user_display || authStatus.user_email || 'user'}
                    {authStatus.tenant_id ? ` · tenant ${authStatus.tenant_id.slice(0, 8)}\u2026` : ''}
                    {authStatus.expires_in_s ? ` · ${Math.floor(authStatus.expires_in_s / 60)}m left` : ''}
                  </span>
                  <button type="button" onClick={async () => {
                    await api.customerAuthLogout(); await refreshAuthStatus();
                  }} className="text-azure-700 underline">Sign out</button>
                </>
              ) : (
                <a href={api.customerAuthLoginUrl(customerTenant.trim(), window.location.pathname + window.location.search)}
                  className={`px-2 py-0.5 rounded bg-azure-600 text-white ${customerTenant.trim() ? '' : 'opacity-50 pointer-events-none'}`}>
                  Sign in to customer tenant
                </a>
              )}
            </div>
          )}
          {customerByotEnabled && !customerAuthEnabled && authStatus?.signed_in && (
            <div className="mt-2 text-xs flex flex-wrap items-center gap-2">
              <span className="px-2 py-0.5 rounded bg-green-100 text-green-800">
                Token accepted: {authStatus.user_display || authStatus.user_email || 'user'}
                {authStatus.tenant_id ? ` · tenant ${authStatus.tenant_id.slice(0, 8)}\u2026` : ''}
                {authStatus.expires_in_s ? ` · ${Math.floor(authStatus.expires_in_s / 60)}m left` : ''}
              </span>
              <button type="button" onClick={async () => {
                await api.customerAuthLogout(); await refreshAuthStatus();
              }} className="text-azure-700 underline">Clear token</button>
            </div>
          )}
          {customerByotEnabled && !authStatus?.signed_in && (
            <div className="mt-2 text-xs">
              <button type="button" onClick={() => setByotOpen(o => !o)}
                className="text-azure-700 underline">
                {byotOpen ? 'Hide' : 'Paste an ARM token instead (no admin consent needed)'}
              </button>
              {byotOpen && (
                <div className="mt-2 border rounded p-2 bg-slate-50 space-y-2">
                  <p className="text-slate-700">
                    On your own machine (signed in to the customer tenant), run:
                  </p>
                  <pre className="bg-white border rounded p-2 overflow-x-auto text-[11px]">{`az account get-access-token --tenant <customer-tenant> --resource https://management.azure.com --query accessToken -o tsv`}</pre>
                  <p className="text-slate-500">
                    Paste the resulting token below. It is held in server memory only, never logged, and expires in ~1 hour.
                  </p>
                  <textarea value={byotToken} onChange={e => setByotToken(e.target.value)}
                    rows={4} placeholder="eyJ0eXAiOiJKV1Qi..."
                    className="w-full border rounded px-2 py-1 font-mono text-[11px]" />
                  {byotErr && <div className="text-red-700">{byotErr}</div>}
                  <div className="flex gap-2">
                    <button type="button" onClick={submitByot}
                      disabled={byotBusy || !byotToken.trim()}
                      className="px-2 py-0.5 rounded bg-azure-600 text-white disabled:opacity-50">
                      {byotBusy ? 'Submitting...' : 'Use this token'}
                    </button>
                    <button type="button" onClick={() => { setByotToken(''); setByotErr(null); }}
                      className="text-slate-600 underline">Clear</button>
                  </div>
                </div>
              )}
            </div>
          )}
          <button onClick={() => { setOfflineInventoryName(null); void load(null); }} disabled={!inventoryEnabled && !((customerAuthEnabled || customerByotEnabled) && authStatus?.signed_in)}
            className="mt-2 text-sm text-azure-700 underline disabled:text-slate-400 disabled:no-underline disabled:cursor-not-allowed">
            Reload with this tenant
          </button>
          <div className="mt-4 pt-3 border-t">
            <div className="text-sm font-medium">Offline Azure inventory CSV</div>
            <p className="mt-1 text-xs text-slate-500">
              Use an Azure resources export when customer tenant access is unavailable.
            </p>
            <input
              type="file"
              accept=".csv,text/csv"
              disabled={offlineInventoryBusy || loading}
              onChange={e => {
                const file = e.target.files?.[0];
                if (file) void importOfflineInventory(file);
                e.currentTarget.value = '';
              }}
              className="mt-2 block w-full text-xs file:mr-3 file:border file:border-slate-300 file:rounded file:bg-white file:px-2 file:py-1"
            />
            {offlineInventoryBusy && <div className="mt-1 text-xs text-slate-500">Importing inventory...</div>}
            {offlineInventoryName && (
              <div className="mt-2 flex items-center gap-2 text-xs">
                <span className="text-green-700">Using {offlineInventoryName}</span>
                <button type="button" onClick={() => void clearOfflineInventory()} className="text-azure-700 underline">
                  Clear
                </button>
              </div>
            )}
          </div>
        </label>
        <label className="block">
          <span className="text-sm font-medium">Customer context (sent to model)</span>
          <textarea value={customerContext} onChange={e => setCustomerContext(e.target.value)}
            rows={3} className="mt-1 w-full border rounded px-2 py-1 font-mono text-xs" />
        </label>
      </div>

      {inventory && (
        <div className="text-xs text-slate-600">
          Inventory: {inventory.subscription_count} sub(s), {Object.values(inventory.resource_types).reduce((a, b) => a + b, 0)} resource(s), {Object.keys(inventory.resource_types).length} resource type(s).
          {offlineInventoryName ? ' Source: offline CSV.' : <> Tenant hash <code>{inventory.tenant_id_hash}</code>.</>}
        </div>
      )}
      {inventoryWarning && (
        <div className="bg-amber-100 border border-amber-300 text-amber-900 p-3 rounded text-sm">
          <strong>Customer inventory is empty.</strong> {inventoryWarning}
        </div>
      )}

      {loading && <div>Loading decisions…</div>}
      {err && <div className="bg-red-100 text-red-800 p-3 rounded">{err}</div>}

      {!loading && decisions.length > 0 && (
        <>
          <div className="flex items-center justify-between gap-4">
            <div className="text-sm text-slate-600 whitespace-nowrap">
              {decisions.filter(d => d.keep).length}/{decisions.length} updates kept · {totalSlides} slides
              {search && <span className="ml-2 text-slate-500">({sortedView.length} match{sortedView.length === 1 ? '' : 'es'})</span>}
            </div>
            <div className="flex items-center gap-2 flex-1 max-w-md">
              <input
                type="search"
                value={search}
                onChange={e => setSearch(e.target.value)}
                placeholder="Search update title…"
                className="flex-1 border rounded px-2 py-1 text-sm"
              />
              {search && (
                <button onClick={() => setSearch('')} className="text-xs text-slate-500 underline">
                  Clear
                </button>
              )}
            </div>
            <button onClick={() => setAll(!allKept)} className="text-sm underline whitespace-nowrap">
              {allKept ? 'Deselect all' : 'Select all'}
            </button>
          </div>

          {categories.length > 1 && (
            <div className="flex flex-wrap items-center gap-2 bg-slate-50 border rounded p-2 text-sm">
              <span className="font-medium text-slate-700">Bulk by category:</span>
              <select
                value={bulkCategory}
                onChange={e => setBulkCategory(e.target.value)}
                className="border rounded px-2 py-1 text-sm"
              >
                <option value="">— select category —</option>
                {categories.map(c => (
                  <option key={c.name} value={c.name}>
                    {c.name} ({c.kept}/{c.total} kept)
                  </option>
                ))}
              </select>
              <button
                onClick={() => setCategoryKeep(bulkCategory, true)}
                disabled={!bulkCategory}
                className="text-xs px-2 py-1 border border-slate-300 rounded hover:bg-white disabled:text-slate-400 disabled:hover:bg-transparent"
              >
                Keep all
              </button>
              <button
                onClick={() => setCategoryKeep(bulkCategory, false)}
                disabled={!bulkCategory}
                className="text-xs px-2 py-1 border border-slate-300 rounded hover:bg-white disabled:text-slate-400 disabled:hover:bg-transparent"
              >
                Remove all
              </button>
              <span className="mx-2 text-slate-300">|</span>
              <span className="text-slate-700">Filter:</span>
              <select
                value={categoryFilter}
                onChange={e => setCategoryFilter(e.target.value)}
                className="border rounded px-2 py-1 text-sm"
              >
                <option value="">all categories</option>
                {categories.map(c => (
                  <option key={c.name} value={c.name}>{c.name}</option>
                ))}
              </select>
              {categoryFilter && (
                <button onClick={() => setCategoryFilter('')} className="text-xs text-slate-500 underline">
                  Clear filter
                </button>
              )}
            </div>
          )}

          <table className="w-full bg-white border rounded text-sm">
            <thead>
              <tr className="bg-slate-100 text-left">
                <th className="p-2 w-16">
                  <button onClick={() => onSort('keep')} className="font-semibold hover:underline">
                    Keep{arrow('keep')}
                  </button>
                </th>
                <th className="p-2">Update</th>
                <th className="p-2 w-40">
                  <button onClick={() => onSort('category')} className="font-semibold hover:underline">
                    Category{arrow('category')}
                  </button>
                </th>
                <th className="p-2 w-20">Slides</th>
                <th className="p-2 w-28">
                  <button onClick={() => onSort('relevance')} className="font-semibold hover:underline">
                    Relevance{arrow('relevance')}
                  </button>
                </th>
                <th className="p-2">
                  <button onClick={() => onSort('matched')} className="font-semibold hover:underline">
                    Matched{arrow('matched')}
                  </button>
                </th>
                <th className="p-2 w-20">Source</th>
              </tr>
            </thead>
            <tbody>
              {sortedView.map(({ d, i }) => (
                <tr key={d.update_title + ':' + i} className="border-t">
                  <td className="p-2 text-center">
                    <input type="checkbox" checked={d.keep} onChange={() => toggle(i)} />
                  </td>
                  <td className="p-2">{d.update_title}</td>
                  <td className="p-2 text-xs text-slate-600">
                    <button
                      onClick={() => setCategoryFilter(sectionOf(d))}
                      className="hover:underline text-left"
                      title="Filter by this category"
                    >
                      {sectionOf(d)}
                    </button>
                  </td>
                  <td className="p-2">{d.slide_indices.length}</td>
                  <td className={`p-2 font-medium ${d.relevance === 'HIGH' ? 'text-green-700' :
                    d.relevance === 'MEDIUM' ? 'text-amber-700' : 'text-slate-500'}`}>
                    {d.relevance}
                  </td>
                  <td className="p-2 text-xs">{d.matched_types.join(', ') || '—'}</td>
                  <td className="p-2 text-xs">{d.carried_over ? 'carried' : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <div className="flex justify-end">
            <button onClick={() => onRun(decisions, customerContext, inventory?.resource_types || {})}
              className="px-4 py-2 bg-azure-600 text-white rounded hover:bg-azure-700">
              Run →
            </button>
          </div>
        </>
      )}

      <AssistantPanel
        decisions={decisions}
        inventory={inventory}
        customerContext={customerContext}
      />
    </div>
  );
}
