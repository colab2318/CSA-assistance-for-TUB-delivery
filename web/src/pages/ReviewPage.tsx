import { useEffect, useMemo, useRef, useState } from 'react';
import { AcrSummary, AcrTrend, Decision, DemoPlan, DemoRecommendationItem, Inventory, CustomerAuthStatus, api } from '../api';
import { Source } from '../App';
import { slideRetentionKind, withSlideRetention } from '../slideRetention';
import { chunk, needsRecommendation } from '../demoRecommendation';
import { DemoRecommendationResults } from './DemoRecommendationPanel';
import {
  ResourceGraphInventorySummary,
  withResourceGraphContext,
  withResourceGraphInventory,
} from '../resourceGraphInventory';
import { ResourceGraphInventoryPanel } from './ResourceGraphInventoryPanel';

const ACR_STYLE: Record<AcrTrend['status'], { label: string; className: string }> = {
  increasing: { label: '↑', className: 'bg-green-100 text-green-800' },
  new: { label: 'new', className: 'bg-green-100 text-green-800' },
  stable: { label: '→', className: 'bg-sky-100 text-sky-800' },
  dropping: { label: '↓', className: 'bg-amber-100 text-amber-900' },
  current: { label: 'in use', className: 'bg-slate-100 text-slate-700' },
};

const formatPct = (pct: number | null) =>
  pct === null ? '' : ` ${pct > 0 ? '+' : ''}${Math.round(pct)}%`;

const acrText = (trends: AcrTrend[] = []) =>
  trends.map(t => `${t.service} ${t.status}${formatPct(t.change_pct)}`).join('; ');

function AcrBadges({ trends }: { trends?: AcrTrend[] }) {
  if (!trends || trends.length === 0) return <span className="text-slate-400">—</span>;
  return (
    <div className="flex flex-col gap-1">
      {trends.map(t => {
        const style = ACR_STYLE[t.status] ?? ACR_STYLE.current;
        return (
          <span key={t.service} title={`${t.service}: ${t.status}${formatPct(t.change_pct)}`}
            className={`inline-block rounded px-1.5 py-0.5 text-[11px] ${style.className}`}>
            {style.label}{formatPct(t.change_pct)} {t.service}
          </span>
        );
      })}
    </div>
  );
}

const money = (value: number) =>
  value.toLocaleString(undefined, { maximumFractionDigits: 0 });

function AcrSummaryPanel({ summary }: { summary: AcrSummary }) {
  const counts = summary.services.reduce<Record<string, number>>((acc, s) => {
    acc[s.status] = (acc[s.status] || 0) + 1;
    return acc;
  }, {});
  return (
    <details className="text-xs text-slate-700 border rounded p-2 bg-white">
      <summary className="cursor-pointer">
        ACR consumption: {summary.services.length} service(s) from <em>{summary.service_column}</em>
        {summary.period && <> · {summary.period}</>}
        {' · '}
        {(['increasing', 'new', 'stable', 'dropping', 'current'] as const)
          .filter(s => counts[s])
          .map(s => `${counts[s]} ${s}`)
          .join(', ')}
      </summary>
      <p className="mt-2 text-slate-500">
        Day-normalized average of the latest complete months versus the same number of months
        before; ±10% (and a material change) marks a trend. Amounts stay in this browser view —
        speaker notes only receive the trend direction and percentage.
      </p>
      {[...summary.warnings, ...summary.excluded.map(e => `Excluded: ${e}`)].map(note => (
        <div key={note} className="mt-1 text-amber-800">{note}</div>
      ))}
      <table className="mt-2 w-full">
        <thead>
          <tr className="text-left text-slate-500">
            <th className="py-1">Service</th><th>Trend</th>
            <th className="text-right">Recent avg / month</th>
            <th className="text-right">Prior avg / month</th>
            <th className="text-right">Latest month</th>
          </tr>
        </thead>
        <tbody>
          {summary.services.map(s => (
            <tr key={s.service} className="border-t">
              <td className="py-1">{s.service}</td>
              <td><AcrBadges trends={[s]} /></td>
              <td className="text-right">{money(s.recent_monthly)}</td>
              <td className="text-right">{s.prior_monthly === null ? '—' : money(s.prior_monthly)}</td>
              <td className="text-right">{money(s.latest_month_acr)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}

type ChatMsg = { role: 'user' | 'assistant'; content: string };

const demoKey = (decision: Decision) =>
  `${decision.update_title}::${decision.slide_indices.join(',')}`;

function ListEditor({
  label, value, onChange, rows = 3,
}: {
  label: string;
  value: string[];
  onChange: (items: string[]) => void;
  rows?: number;
}) {
  return (
    <label className="block">
      <span className="text-xs font-medium text-slate-700">{label}</span>
      <textarea
        value={value.join('\n')}
        onChange={e => onChange(e.target.value.split('\n').map(v => v.trim()).filter(Boolean))}
        rows={rows}
        className="mt-1 w-full border rounded px-2 py-1 text-xs"
      />
    </label>
  );
}

function DemoEditor({
  plan, warning, examplesUsed, busy, onChange, onRegenerate, onRemove,
}: {
  plan: DemoPlan;
  warning?: string;
  examplesUsed?: string[];
  busy: boolean;
  onChange: (plan: DemoPlan) => void;
  onRegenerate: () => void;
  onRemove: () => void;
}) {
  const content = plan.content;
  const setup = content.setup;
  const textField = (
    label: string,
    value: string,
    apply: (value: string) => void,
    rows = 2,
  ) => (
    <label className="block">
      <span className="text-xs font-medium text-slate-700">{label}</span>
      <textarea
        value={value}
        onChange={e => apply(e.target.value)}
        rows={rows}
        className="mt-1 w-full border rounded px-2 py-1 text-xs"
      />
    </label>
  );
  const updateContent = (patch: Partial<typeof content>) =>
    onChange({ ...plan, content: { ...content, ...patch } });
  const updateSetup = (patch: Partial<typeof setup>) =>
    updateContent({ setup: { ...setup, ...patch } });

  return (
    <details open className="bg-white border border-azure-200 rounded">
      <summary className="cursor-pointer p-3 bg-azure-50 flex items-center justify-between">
        <span className="font-semibold">{plan.update_title}</span>
        <span className="text-xs text-slate-500">Demo preview &amp; editor</span>
      </summary>
      <div className="p-4 space-y-4">
        {warning && (
          <div className="text-xs bg-amber-50 border border-amber-200 text-amber-900 rounded p-2">
            {warning}
          </div>
        )}
        {examplesUsed && examplesUsed.length > 0 && (
          <div className="text-xs text-slate-600">
            Structure and style learned from: {examplesUsed.join('; ')}
          </div>
        )}
        <div className="grid md:grid-cols-4 gap-3 text-sm">
          <label>
            <span className="text-xs font-medium">Generate</span>
            <select
              value={plan.mode}
              onChange={e => onChange({ ...plan, mode: e.target.value as DemoPlan['mode'] })}
              className="mt-1 w-full border rounded px-2 py-1"
            >
              <option value="both">Visible + setup</option>
              <option value="visible">Visible only</option>
              <option value="setup">Setup only</option>
            </select>
          </label>
          <label className="flex items-center gap-2 pt-5">
            <input
              type="checkbox"
              checked={plan.include_in_export}
              onChange={e => onChange({ ...plan, include_in_export: e.target.checked })}
            />
            Include in final export
          </label>
          <label className="flex items-center gap-2 pt-5">
            <input
              type="checkbox"
              checked={plan.setup_hidden}
              disabled={plan.mode === 'visible'}
              onChange={e => onChange({ ...plan, setup_hidden: e.target.checked })}
            />
            Hide setup slide
          </label>
          <div className="flex items-end justify-end gap-2">
            <button
              type="button"
              onClick={onRegenerate}
              disabled={busy}
              className="text-xs px-2 py-1 border rounded hover:bg-slate-50 disabled:opacity-50"
            >
              {busy ? 'Regenerating…' : 'Regenerate topic'}
            </button>
            <button type="button" onClick={onRemove} className="text-xs text-red-700 underline">
              Remove
            </button>
          </div>
        </div>

        <div className="border rounded p-3 space-y-3">
          <div>
            <div className="font-semibold text-sm">Demo presenter script (stored in notes)</div>
            <div className="text-xs text-slate-500">
              The visible slide contains only “Demo” and the TUB topic title. Keep these presenter
              notes outcome-oriented, and never enter credentials, secrets, tenant IDs, or
              subscription IDs.
            </div>
          </div>
          <div className="grid md:grid-cols-2 gap-3">
            {textField('Demo title', content.demo_title, value => updateContent({ demo_title: value }))}
            {textField('Objective', content.objective, value => updateContent({ objective: value }))}
            {textField('Customer value & expected outcome', content.customer_value,
              value => updateContent({ customer_value: value }))}
            {textField('Scenario / use case', content.scenario,
              value => updateContent({ scenario: value }))}
            <ListEditor label="Prerequisites (one per line)" value={content.prerequisites}
              onChange={value => updateContent({ prerequisites: value })} />
            <ListEditor label="Demo flow (one step per line)" value={content.demo_flow}
              onChange={value => updateContent({ demo_flow: value })} rows={4} />
            <ListEditor label="Recommended talking points" value={content.talking_points}
              onChange={value => updateContent({ talking_points: value })} />
            {textField('Expected result', content.expected_result,
              value => updateContent({ expected_result: value }))}
            {textField('Fallback approach', content.fallback_approach,
              value => updateContent({ fallback_approach: value }))}
          </div>
        </div>

        <details className="border rounded">
          <summary className="cursor-pointer p-3 bg-slate-50 font-semibold text-sm">
            CSA Demo Environment Setup – Presenter Only
          </summary>
          <div className="p-3 grid md:grid-cols-2 gap-3">
            <ListEditor label="Prerequisites, checks & confirmations"
              value={setup.required_access} onChange={value => updateSetup({ required_access: value })} />
            <ListEditor label="Build & configure (creation and configuration actions only)"
              value={setup.environment_steps} onChange={value => updateSetup({ environment_steps: value })} rows={6} />
            <ListEditor label="Sample data / test resources"
              value={setup.sample_data} onChange={value => updateSetup({ sample_data: value })} />
            <ListEditor label="Commands, portal navigation & configuration values"
              value={setup.commands_and_navigation}
              onChange={value => updateSetup({ commands_and_navigation: value })} rows={4} />
            <ListEditor label="Potential Azure cost & cleanup"
              value={setup.cost_and_cleanup} onChange={value => updateSetup({ cost_and_cleanup: value })} />
            <ListEditor label="Reset steps"
              value={setup.reset_steps} onChange={value => updateSetup({ reset_steps: value })} />
            <ListEditor label="Troubleshooting"
              value={setup.troubleshooting} onChange={value => updateSetup({ troubleshooting: value })} rows={4} />
            <ListEditor label="Screenshots / alternate demonstration path"
              value={setup.alternate_path} onChange={value => updateSetup({ alternate_path: value })} />
            <ListEditor label="Source references"
              value={setup.sources} onChange={value => updateSetup({ sources: value })} />
            {textField('Last validated', setup.last_validated,
              value => updateSetup({ last_validated: value }), 1)}
          </div>
        </details>
      </div>
    </details>
  );
}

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
        consumption: acrText(d.acr_trends),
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
  customerContext, setCustomerContext, inventoryEnabled, customerAuthEnabled, customerByotEnabled,
  offline, onRun, onBack,
}: {
  source: Source;
  customerTenant: string;
  setCustomerTenant: (s: string) => void;
  customerContext: string;
  setCustomerContext: (s: string) => void;
  inventoryEnabled: boolean;
  customerAuthEnabled: boolean;
  customerByotEnabled: boolean;
  offline: boolean;
  onRun: (
    decisions: Decision[],
    ctx: string,
    resourceCounts: Record<string, number>,
    demos: DemoPlan[],
    acrPeriod: string,
  ) => void;
  onBack: () => void;
}) {
  const [baseDecisions, setBaseDecisions] = useState<Decision[]>([]);
  const [inventory, setInventory] = useState<Inventory | null>(null);
  const [inventoryWarning, setInventoryWarning] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [authStatus, setAuthStatus] = useState<CustomerAuthStatus | null>(null);
  const [forgetting, setForgetting] = useState(false);
  const [memoryMessage, setMemoryMessage] = useState<string | null>(null);
  const [byotOpen, setByotOpen] = useState(false);
  const [byotToken, setByotToken] = useState('');
  const [byotBusy, setByotBusy] = useState(false);
  const [byotErr, setByotErr] = useState<string | null>(null);
  const [offlineInventoryName, setOfflineInventoryName] = useState<string | null>(null);
  const [offlineInventoryBusy, setOfflineInventoryBusy] = useState(false);
  const [acrSummary, setAcrSummary] = useState<AcrSummary | null>(null);
  const [acrFileName, setAcrFileName] = useState<string | null>(null);
  const [acrBusy, setAcrBusy] = useState(false);
  const [demoSelected, setDemoSelected] = useState<Record<string, boolean>>({});
  const [demoPlans, setDemoPlans] = useState<Record<string, DemoPlan>>({});
  const [demoBusy, setDemoBusy] = useState<Record<string, boolean>>({});
  const [demoWarnings, setDemoWarnings] = useState<Record<string, string>>({});
  const [demoExamplesUsed, setDemoExamplesUsed] = useState<Record<string, string[]>>({});
  const [demoErrors, setDemoErrors] = useState<Record<string, string>>({});
  // Demo Recommendation is opt-in: nothing is researched until the CSA selects it.
  const [assistMode, setAssistMode] = useState<'standard' | 'recommendation'>('standard');
  const [recItems, setRecItems] = useState<DemoRecommendationItem[]>([]);
  const [recTotal, setRecTotal] = useState(0);
  const [recRunning, setRecRunning] = useState(false);
  const [recError, setRecError] = useState<string | null>(null);
  const recRun = useRef(0);
  const [resourceGraphContext, setResourceGraphContext] = useState('');
  const [resourceGraphInventory, setResourceGraphInventory] = useState<ResourceGraphInventorySummary | null>(null);
  const [resourceGraphDecisions, setResourceGraphDecisions] = useState<Decision[] | null>(null);
  const relevanceRequest = useRef(0);
  const analysisContext = withResourceGraphContext(customerContext, resourceGraphContext);
  const analysisInventory = withResourceGraphInventory(inventory, resourceGraphInventory);
  const decisions = useMemo(
    () => withSlideRetention(resourceGraphDecisions ?? baseDecisions),
    [resourceGraphDecisions, baseDecisions],
  );
  const updateDecisions = (update: (current: Decision[]) => Decision[]) => {
    if (resourceGraphDecisions !== null) {
      setResourceGraphDecisions(current => current === null ? null : update(current));
    } else {
      setBaseDecisions(update);
    }
  };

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

  const load = async (
    uploadedInventory: Inventory | null = null,
    acr: AcrSummary | null = acrSummary,
  ) => {
    const request = ++relevanceRequest.current;
    setLoading(true); setErr(null);
    try {
      const tenant = customerTenant.trim();
      const r = await api.decisions(
        source.deck, source.toc, tenant || null, uploadedInventory, acr,
      );
      const graphDecisions = resourceGraphInventory
        ? (await api.decisions(
            source.deck, source.toc, tenant || null,
            withResourceGraphInventory(r.inventory, resourceGraphInventory), acr,
          )).decisions
        : null;
      if (resourceGraphInventory && request !== relevanceRequest.current) return;
      setBaseDecisions(r.decisions);
      setResourceGraphDecisions(graphDecisions);
      setInventory(r.inventory);
      setInventoryWarning(r.inventory_warning);
      if (r.inventory) {
        const top = Object.entries(r.inventory.resource_types)
          .sort((a, b) => b[1] - a[1]).slice(0, 25)
          .map(([k, v]) => `${k} (${v})`).join(', ');
        setCustomerContext(`Customer uses: ${top}. Subscriptions: ${r.inventory.subscription_count}.`);
      }
    } catch (e) { setErr(String(e)); } finally {
      if (!resourceGraphInventory || request === relevanceRequest.current) setLoading(false);
    }
  };

  const applyResourceGraphInventory = async (
    context: string, summary: ResourceGraphInventorySummary | null,
  ) => {
    const request = ++relevanceRequest.current;
    setLoading(true);
    try {
      const scored = summary
        ? (await api.decisions(
            source.deck, source.toc, customerTenant.trim() || null,
            withResourceGraphInventory(inventory, summary), acrSummary,
          )).decisions
        : null;
      if (request !== relevanceRequest.current) {
        throw new Error('Customer data changed while updating relevance. Please try again.');
      }
      setResourceGraphDecisions(scored);
      setResourceGraphInventory(summary);
      setResourceGraphContext(context);
    } finally {
      if (request === relevanceRequest.current) setLoading(false);
    }
  };

  const forgetCustomerChoices = async () => {
    const tenant = customerTenant.trim();
    if (!tenant) {
      setErr('Enter a Customer tenant ID to forget its saved choices.');
      return;
    }
    if (!window.confirm(
      'Forget saved Keep/Remove choices for this customer and reset this review to default recommendations?\n\n' +
      'Other customers are unaffected. Starting another run will save the current choices again.'
    )) return;
    const request = ++relevanceRequest.current;
    setForgetting(true); setLoading(true); setErr(null); setMemoryMessage(null);
    let memoryCleared = false;
    try {
      const result = await api.forgetCustomerChoices(tenant);
      memoryCleared = true;
      const baseline = await api.decisions(source.deck, source.toc, null, inventory, acrSummary);
      const graphDecisions = resourceGraphInventory
        ? (await api.decisions(source.deck, source.toc, null, analysisInventory, acrSummary)).decisions
        : null;
      if (request !== relevanceRequest.current) {
        throw new Error('Customer data changed while resetting selections. Reload the review to recalculate.');
      }
      setBaseDecisions(baseline.decisions);
      setResourceGraphDecisions(graphDecisions);
      setMemoryMessage(result.cleared
        ? 'Saved choices cleared. Default recommendations restored.'
        : 'No saved choices were found. Default recommendations restored.');
    } catch (e) {
      setErr(memoryCleared
        ? `Saved choices are cleared, but the review could not be refreshed: ${String(e)}`
        : `Could not clear saved choices: ${String(e)}`);
    } finally {
      setForgetting(false);
      if (request === relevanceRequest.current) setLoading(false);
    }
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

  const importAcr = async (file: File) => {
    setAcrBusy(true); setErr(null);
    try {
      const summary = await api.uploadAcr(file);
      setAcrSummary(summary);
      setAcrFileName(file.name);
      await load(offlineInventoryName ? inventory : null, summary);
    } catch (e) {
      setErr(String(e));
    } finally {
      setAcrBusy(false);
    }
  };

  const clearAcr = async () => {
    setAcrSummary(null);
    setAcrFileName(null);
    await load(offlineInventoryName ? inventory : null, null);
  };

  useEffect(() => { load(); refreshAuthStatus(); /* on mount + when tenant cleared via Reload */ }, []);

  const proposeDemo = async (decision: Decision, preserveControls = false) => {
    const key = demoKey(decision);
    setDemoBusy(current => ({ ...current, [key]: true }));
    setDemoErrors(current => ({ ...current, [key]: '' }));
    try {
      const response = await api.proposeDemo({
        deck: source.deck,
        toc: source.toc,
        update_title: decision.update_title,
        slide_indices: decision.slide_indices,
        customer_context: analysisContext,
        offline,
      });
      setDemoPlans(current => {
        const previous = current[key];
        return {
          ...current,
          [key]: preserveControls && previous
            ? {
                ...response.plan,
                mode: previous.mode,
                include_in_export: previous.include_in_export,
                setup_hidden: previous.setup_hidden,
              }
            : response.plan,
        };
      });
      setDemoWarnings(current => ({
        ...current,
        [key]: response.warning || '',
      }));
      setDemoExamplesUsed(current => ({
        ...current,
        [key]: response.examples_used || [],
      }));
    } catch (e) {
      setDemoErrors(current => ({ ...current, [key]: String(e) }));
    } finally {
      setDemoBusy(current => ({ ...current, [key]: false }));
    }
  };

  const setDemoIncluded = (decision: Decision, selected: boolean) => {
    const key = demoKey(decision);
    setDemoSelected(current => ({ ...current, [key]: selected }));
    if (selected && !demoPlans[key]) void proposeDemo(decision);
  };

  // Research every update in the deck/TOC (not only the kept ones), a few at a time.
  const runRecommendation = async (refresh = false) => {
    const run = ++recRun.current;
    const targets = decisions.filter(needsRecommendation);
    setRecItems([]); setRecError(null); setRecTotal(targets.length); setRecRunning(true);
    try {
      for (const batch of chunk(targets, 4)) {
        const response = await api.demoRecommendations({
          deck: source.deck,
          toc: source.toc,
          offline,
          refresh,
          updates: batch.map(d => ({ update_title: d.update_title, slide_indices: d.slide_indices })),
        });
        if (run !== recRun.current) return;
        setRecItems(current => [...current, ...response.items]);
      }
    } catch (e) {
      if (run === recRun.current) setRecError(String(e));
    } finally {
      if (run === recRun.current) setRecRunning(false);
    }
  };

  const chooseAssistMode = (mode: 'standard' | 'recommendation') => {
    setAssistMode(mode);
    if (mode === 'recommendation') {
      void runRecommendation();
    } else {
      recRun.current += 1; // abandon any research still running
      setRecRunning(false);
    }
  };

  useEffect(() => () => { recRun.current += 1; }, []);

  // Hand the update to the existing Demo workflow exactly as if its Include Demo box were ticked.
  const tryDemoFromRecommendation = (updateTitle: string) => {
    const decision = decisions.find(d => d.update_title === updateTitle);
    if (!decision) return;
    if (!decision.keep) {
      updateDecisions(ds => ds.map(d => d === decision || (
        d.update_title === decision.update_title && d.slide_indices.join() === decision.slide_indices.join()
      ) ? { ...d, keep: true } : d));
    }
    setDemoIncluded(decision, true);
  };

  const toggle = (i: number) => {
    const decision = decisions[i];
    if (!decision || slideRetentionKind(decision.update_title) !== null) return;
    if (decision?.keep) {
      setDemoIncluded(decision, false);
    }
    updateDecisions(ds => ds.map((d, idx) => idx === i ? { ...d, keep: !d.keep } : d));
  };

  const editableDecisions = decisions.filter(d => slideRetentionKind(d.update_title) === null);
  const allKept = editableDecisions.every(d => d.keep);
  const setAll = (v: boolean) => {
    updateDecisions(ds => ds.map(d => ({ ...d, keep: v })));
    if (!v) setDemoSelected({});
  };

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
    updateDecisions(ds => ds.map(d => sectionOf(d) === category ? { ...d, keep: v } : d));
    if (!v) {
      setDemoSelected(current => {
        const next = { ...current };
        decisions.filter(d => sectionOf(d) === category).forEach(d => {
          next[demoKey(d)] = false;
        });
        return next;
      });
    }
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
          <input value={customerTenant} onChange={e => {
            setCustomerTenant(e.target.value); setMemoryMessage(null);
          }}
            placeholder={(inventoryEnabled || customerAuthEnabled || customerByotEnabled) ? 'GUID or contoso.onmicrosoft.com' : 'Disabled on hosted deployment'}
            disabled={forgetting || (!inventoryEnabled && !customerAuthEnabled && !customerByotEnabled)}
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
          <button onClick={() => { setOfflineInventoryName(null); void load(null); }} disabled={forgetting || (!inventoryEnabled && !((customerAuthEnabled || customerByotEnabled) && authStatus?.signed_in))}
            className="mt-2 text-sm text-azure-700 underline disabled:text-slate-400 disabled:no-underline disabled:cursor-not-allowed">
            Reload with this tenant
          </button>
          <div className="mt-2 space-y-1 text-xs">
            <button type="button" onClick={() => void forgetCustomerChoices()}
              disabled={!customerTenant.trim() || forgetting || loading || offlineInventoryBusy || acrBusy}
              className="text-azure-700 underline disabled:text-slate-400 disabled:no-underline disabled:cursor-not-allowed">
              {forgetting ? 'Forgetting saved choices...' : 'Forget saved choices'}
            </button>
            <p className="text-slate-500">
              Clears only this tenant&apos;s saved selections; no Azure sign-in is needed.
              A new run saves choices again.
            </p>
            {memoryMessage && <div role="status" className="text-green-700">{memoryMessage}</div>}
          </div>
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
          <div className="mt-4 pt-3 border-t">
            <div className="text-sm font-medium">MSXi ACR export (optional)</div>
            <p className="mt-1 text-xs text-slate-500">
              Azure consumed revenue by service and month (.csv or .xlsx). Adds consumption trends
              to relevance and speaker notes. The file is analyzed in memory and never stored.
            </p>
            <input
              type="file"
              accept=".csv,.xlsx,.xlsm,text/csv"
              disabled={acrBusy || loading}
              onChange={e => {
                const file = e.target.files?.[0];
                if (file) void importAcr(file);
                e.currentTarget.value = '';
              }}
              className="mt-2 block w-full text-xs file:mr-3 file:border file:border-slate-300 file:rounded file:bg-white file:px-2 file:py-1"
            />
            {acrBusy && <div className="mt-1 text-xs text-slate-500">Analyzing ACR export...</div>}
            {acrFileName && (
              <div className="mt-2 flex items-center gap-2 text-xs">
                <span className="text-green-700">Using {acrFileName}</span>
                <button type="button" onClick={() => void clearAcr()} className="text-azure-700 underline">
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
        <ResourceGraphInventoryPanel
          onContextChange={applyResourceGraphInventory}
          disabled={loading || offlineInventoryBusy || acrBusy}
        />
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
      {acrSummary && <AcrSummaryPanel summary={acrSummary} />}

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
            <button onClick={() => setAll(!allKept)} disabled={editableDecisions.length === 0}
              className="text-sm underline whitespace-nowrap">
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

          <fieldset className="border rounded bg-white p-3 text-sm space-y-2">
            <legend className="px-1 font-medium">Demo assistance</legend>
            <label className="flex items-start gap-2">
              <input
                type="radio" name="demo-assist" value="standard"
                checked={assistMode === 'standard'}
                onChange={() => chooseAssistMode('standard')}
              />
              <span>Standard review <span className="text-xs text-slate-500">(default)</span></span>
            </label>
            <label className="flex items-start gap-2">
              <input
                type="radio" name="demo-assist" value="recommendation"
                checked={assistMode === 'recommendation'}
                disabled={offline}
                onChange={() => chooseAssistMode('recommendation')}
              />
              <span>
                Demo Recommendation
                <span className="block text-xs text-slate-500">
                  {offline
                    ? 'Requires online mode (Azure OpenAI configured), like the Demo option.'
                    : 'Researches Microsoft documentation, blogs, and samples for every update in ' +
                      'the deck/TOC to suggest the best demo candidates. Runs only when selected and ' +
                      'may take several minutes.'}
                </span>
              </span>
            </label>
          </fieldset>
          {assistMode === 'recommendation' && (
            <>
              {recError && (
                <div className="bg-red-100 text-red-800 p-3 rounded text-sm">
                  Demo Recommendation could not complete: {recError}{' '}
                  <button onClick={() => void runRecommendation()} className="underline">Retry</button>
                </div>
              )}
              <DemoRecommendationResults
                items={recItems}
                total={recTotal}
                running={recRunning}
                onRerun={() => void runRecommendation(true)}
                onTryDemo={tryDemoFromRecommendation}
                requestedTitles={new Set(
                  decisions.filter(d => demoSelected[demoKey(d)]).map(d => d.update_title))}
              />
            </>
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
                <th className="p-2 w-28">Include Demo</th>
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
                <th className="p-2 w-44">Consumption</th>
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
                    <input type="checkbox" checked={d.keep} onChange={() => toggle(i)}
                      disabled={slideRetentionKind(d.update_title) !== null}
                      title={slideRetentionKind(d.update_title) === 'mandatory'
                        ? 'Mandatory slide: always selected.'
                        : slideRetentionKind(d.update_title) === 'section'
                          ? 'Automatically selected when a topic in this section is selected.'
                          : undefined}
                    />
                  </td>
                  <td className="p-2">{d.update_title}</td>
                  <td className="p-2 text-center">
                    <input
                      type="checkbox"
                      aria-label={`Include Demo for ${d.update_title}`}
                      checked={!!demoSelected[demoKey(d)]}
                      disabled={!d.keep}
                      onChange={e => setDemoIncluded(d, e.target.checked)}
                    />
                    {demoBusy[demoKey(d)] && (
                      <div className="text-[10px] text-slate-500">proposing…</div>
                    )}
                  </td>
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
                  <td className="p-2"><AcrBadges trends={d.acr_trends} /></td>
                  <td className="p-2 text-xs">{d.matched_types.join(', ') || '—'}</td>
                  <td className="p-2 text-xs">{d.carried_over ? 'carried' : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>

          {decisions.some(d => d.keep && demoSelected[demoKey(d)]) && (
            <div className="space-y-3">
              <div>
                <h3 className="text-lg font-semibold">Demo slide proposals</h3>
                <p className="text-xs text-slate-500">
                  Review and edit every proposal. Setup slides are hidden by default and follow
                  their customer-facing slide in the exported deck.
                </p>
              </div>
              {decisions.filter(d => d.keep && demoSelected[demoKey(d)]).map(d => {
                const key = demoKey(d);
                const plan = demoPlans[key];
                if (!plan) {
                  return (
                    <div key={key} className="border rounded p-3 text-sm">
                      <div className="font-medium">{d.update_title}</div>
                      {demoErrors[key] ? (
                        <div className="mt-2 text-red-700">
                          {demoErrors[key]}{' '}
                          <button onClick={() => void proposeDemo(d)} className="underline">
                            Retry
                          </button>
                        </div>
                      ) : (
                        <div className="text-slate-500">Preparing proposal…</div>
                      )}
                    </div>
                  );
                }
                return (
                  <DemoEditor
                    key={key}
                    plan={plan}
                    warning={demoWarnings[key]}
                    examplesUsed={demoExamplesUsed[key]}
                    busy={!!demoBusy[key]}
                    onChange={updated =>
                      setDemoPlans(current => ({ ...current, [key]: updated }))}
                    onRegenerate={() => void proposeDemo(d, true)}
                    onRemove={() => setDemoIncluded(d, false)}
                  />
                );
              })}
            </div>
          )}

          <div className="flex justify-end">
            <button
              onClick={() => {
                const selectedPlans = decisions
                  .filter(d => d.keep && demoSelected[demoKey(d)])
                  .map(d => demoPlans[demoKey(d)])
                  .filter((plan): plan is DemoPlan => !!plan);
                onRun(
                  decisions,
                  analysisContext,
                  analysisInventory?.resource_types || {},
                  selectedPlans,
                  acrSummary?.period || '',
                );
              }}
              disabled={decisions.some(
                d => d.keep && demoSelected[demoKey(d)] && !demoPlans[demoKey(d)],
              )}
              className="px-4 py-2 bg-azure-600 text-white rounded hover:bg-azure-700 disabled:bg-slate-300">
              Run →
            </button>
          </div>
        </>
      )}

      <AssistantPanel
        decisions={decisions}
        inventory={analysisInventory}
        customerContext={analysisContext}
      />
    </div>
  );
}
