import { useEffect, useState } from 'react';
import { api, AppConfig, DemoPlan } from './api';
import { SourcePicker } from './pages/SourcePicker';
import { ReviewPage } from './pages/ReviewPage';
import { RunPage } from './pages/RunPage';
import { HistoryPage } from './pages/HistoryPage';
import { StylePage } from './pages/StylePage';
import { SettingsPage } from './pages/SettingsPage';

type Tab = 'run' | 'history' | 'style' | 'settings';
type Stage = 'pick' | 'review' | 'run';

export interface Source { deck: string; toc: string | null; deckName: string; }

export function App() {
  const [tab, setTab] = useState<Tab>('run');
  const [stage, setStage] = useState<Stage>('pick');
  const [source, setSource] = useState<Source | null>(null);
  const [customerTenant, setCustomerTenant] = useState<string>('');
  const [decisions, setDecisions] = useState<any[]>([]);
  const [customerContext, setCustomerContext] = useState<string>('');
  const [resourceCounts, setResourceCounts] = useState<Record<string, number>>({});
  const [demos, setDemos] = useState<DemoPlan[]>([]);
  const [acrPeriod, setAcrPeriod] = useState<string>('');
  const [jobId, setJobId] = useState<string | null>(null);
  const [config, setConfig] = useState<AppConfig | null>(null);

  useEffect(() => { api.config().then(setConfig).catch(console.error); }, []);

  const reset = () => {
    setStage('pick'); setSource(null); setDecisions([]);
    setCustomerContext(''); setResourceCounts({}); setDemos([]); setAcrPeriod(''); setJobId(null);
  };

  return (
    <div className="min-h-screen flex flex-col">
      <header className="bg-azure-700 text-white px-6 py-3 shadow flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold">CSA TUB Assistant</h1>
          <div className="text-xs opacity-80">
            {config && (
              <>
                AOAI: {config.aoai_configured ? '✓' : '—'} ·
                auth: {config.auth_mode}
              </>
            )}
          </div>
        </div>
        <nav className="flex gap-2">
          {(['run', 'history', 'style', 'settings'] as Tab[]).map(t => (
            <button
              key={t}
              onClick={() => { setTab(t); if (t === 'run') reset(); }}
              className={`px-3 py-1 rounded ${tab === t ? 'bg-white text-azure-700' : 'hover:bg-azure-600'}`}
            >{t}</button>
          ))}
        </nav>
      </header>

      <main className="flex-1 p-6 max-w-6xl mx-auto w-full">
        {tab === 'run' && stage === 'pick' && (
          <SourcePicker
            onPicked={(s) => { setSource(s); setStage('review'); }}
          />
        )}
        {tab === 'run' && stage === 'review' && source && (
          <ReviewPage
            source={source}
            customerTenant={customerTenant}
            setCustomerTenant={setCustomerTenant}
            customerContext={customerContext}
            setCustomerContext={setCustomerContext}
            inventoryEnabled={!!config?.inventory_enabled}
            customerAuthEnabled={!!config?.customer_auth_enabled}
            customerByotEnabled={!!config?.customer_byot_enabled}
            offline={!config?.aoai_configured}
            onRun={(d, ctx, counts, demoPlans, period) => {
              setDecisions(d); setCustomerContext(ctx);
              setResourceCounts(counts || {}); setDemos(demoPlans); setAcrPeriod(period); setStage('run');
            }}
            onBack={() => setStage('pick')}
          />
        )}
        {tab === 'run' && stage === 'run' && source && (
          <RunPage
            source={source}
            decisions={decisions}
            customerTenant={customerTenant}
            customerContext={customerContext}
            customerResourceCounts={resourceCounts}
            demos={demos}
            acrPeriod={acrPeriod}
            offline={!config?.aoai_configured}
            jobId={jobId}
            setJobId={setJobId}
            onReset={reset}
          />
        )}
        {tab === 'history' && <HistoryPage />}
        {tab === 'style' && <StylePage />}
        {tab === 'settings' && (
          <SettingsPage onSaved={() => api.config().then(setConfig).catch(console.error)} />
        )}
      </main>
    </div>
  );
}
