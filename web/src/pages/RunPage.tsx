import { useEffect, useRef, useState } from 'react';
import { Decision, api } from '../api';
import { Source } from '../App';

interface SlidePreview { index: number; title: string; degraded: boolean; script: string; }

export function RunPage({
  source, decisions, customerTenant, customerContext, customerResourceCounts, offline, sharepointEnabled, jobId, setJobId, onReset,
}: {
  source: Source;
  decisions: Decision[];
  customerTenant: string;
  customerContext: string;
  customerResourceCounts: Record<string, number>;
  offline: boolean;
  sharepointEnabled: boolean;
  jobId: string | null;
  setJobId: (id: string) => void;
  onReset: () => void;
}) {
  const [logs, setLogs] = useState<string[]>([]);
  const [progress, setProgress] = useState<{ total: number; processed: number; degraded?: number }>({ total: 0, processed: 0 });
  const [slides, setSlides] = useState<SlidePreview[]>([]);
  const [done, setDone] = useState<{ output_path: string; errors: string[] } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [uploadInfo, setUploadInfo] = useState<string | null>(null);
  const startedRef = useRef(false);
  const useOffline = offline;

  // Submit + open SSE on first mount.
  useEffect(() => {
    if (startedRef.current) return;
    startedRef.current = true;

    (async () => {
      try {
        const r = await api.runs({
          deck: source.deck, decisions,
          customer_tenant: customerTenant || null,
          customer_context: customerContext,
          customer_resource_counts: customerResourceCounts,
          offline: useOffline,
        });
        setJobId(r.job_id);

        const es = new EventSource(`/api/runs/${r.job_id}/events`);
        es.addEventListener('log', (e) =>
          setLogs(l => [...l, JSON.parse((e as MessageEvent).data).message]));
        es.addEventListener('progress', (e) => setProgress(JSON.parse((e as MessageEvent).data)));
        es.addEventListener('slide', (e) => {
          const d = JSON.parse((e as MessageEvent).data);
          setSlides(s => [...s, d]);
        });
        es.addEventListener('done', (e) => {
          setDone(JSON.parse((e as MessageEvent).data));
          es.close();
        });
        es.addEventListener('error', (e) => {
          // Browser fires generic 'error' on close as well; only set message when payload exists.
          const data = (e as MessageEvent).data;
          if (data) { try { setErr(JSON.parse(data).message || 'error'); } catch { setErr('stream error'); } }
        });
      } catch (e) { setErr(String(e)); }
    })();
  }, []);

  const pct = progress.total ? Math.round((progress.processed / progress.total) * 100) : 0;

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-semibold">3. Generating</h2>
        <button onClick={onReset} className="text-sm underline">New run</button>
      </div>

      <div className="bg-white border rounded p-4">
        <div className="flex items-center justify-between mb-2 text-sm">
          <span>{useOffline ? 'Offline mode (deterministic fallback)' : 'AOAI mode'}</span>
          <span>{progress.processed}/{progress.total} slides{progress.degraded ? ` · ${progress.degraded} degraded` : ''}</span>
        </div>
        <div className="bg-slate-200 rounded h-2 overflow-hidden">
          <div className="bg-azure-600 h-2 transition-all" style={{ width: `${pct}%` }} />
        </div>
      </div>

      {err && <div className="bg-red-100 text-red-800 p-3 rounded">{err}</div>}

      {logs.length > 0 && (
        <details className="bg-slate-100 rounded p-3 text-xs font-mono">
          <summary className="cursor-pointer">Log ({logs.length})</summary>
          <pre className="mt-2 whitespace-pre-wrap">{logs.join('\n')}</pre>
        </details>
      )}

      {slides.length > 0 && (
        <div className="space-y-2">
          <h3 className="font-semibold">Per-slide previews</h3>
          {slides.map(s => (
            <details key={s.index} className="bg-white border rounded">
              <summary className="cursor-pointer p-3 flex justify-between items-center">
                <span>
                  <span className="font-mono text-xs text-slate-500 mr-2">#{s.index + 1}</span>
                  {s.title}
                </span>
                {s.degraded && <span className="text-xs px-2 py-0.5 bg-amber-100 text-amber-800 rounded">degraded</span>}
              </summary>
              <pre className="p-3 text-xs whitespace-pre-wrap border-t">{s.script}</pre>
            </details>
          ))}
        </div>
      )}

      {done && jobId && (
        <div className="bg-green-50 border border-green-200 rounded p-4 space-y-2">
          <div className="font-semibold text-green-800">Run complete.</div>
          <div className="text-sm">Output: <code>{done.output_path}</code></div>
          <div className="flex gap-2">
            <a href={api.downloadUrl(jobId)}
              className="px-4 py-2 bg-azure-600 text-white rounded hover:bg-azure-700">
              Download PPTX
            </a>
            <button
              onClick={async () => {
                try {
                  const r = await api.uploadToSharePoint(jobId);
                  setUploadInfo(r.webUrl);
                } catch (e) { setErr(String(e)); }
              }}
              disabled={!sharepointEnabled}
              title={sharepointEnabled ? '' : 'SharePoint upload is disabled on this deployment'}
              className="px-4 py-2 border rounded hover:bg-slate-100 disabled:opacity-50 disabled:cursor-not-allowed">
              Upload to SharePoint
            </button>
          </div>
          {uploadInfo && (
            <div className="text-sm">
              Uploaded: <a href={uploadInfo} target="_blank" rel="noreferrer" className="text-azure-700 underline">{uploadInfo}</a>
            </div>
          )}
          {done.errors.length > 0 && (
            <details>
              <summary className="text-sm text-amber-800 cursor-pointer">{done.errors.length} per-slide errors</summary>
              <ul className="text-xs mt-2 list-disc pl-5">
                {done.errors.map((e, i) => <li key={i}>{e}</li>)}
              </ul>
            </details>
          )}
        </div>
      )}
    </div>
  );
}
