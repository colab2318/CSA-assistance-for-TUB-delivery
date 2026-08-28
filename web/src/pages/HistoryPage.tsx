import { useEffect, useState } from 'react';
import { HistoryItem, api } from '../api';

export function HistoryPage() {
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = () => {
    api.history().then(setItems).catch(e => setErr(String(e)));
  };

  useEffect(() => { load(); }, []);

  const onDelete = async (it: HistoryItem) => {
    const msg = it.output_path
      ? `Delete this run from history and remove the generated file "${it.deck_name}"?`
      : `Delete this run from history?`;
    if (!window.confirm(msg)) return;
    setBusy(it.id); setErr(null);
    try {
      await api.deleteHistory(it.id);
      setItems(prev => prev.filter(x => x.id !== it.id));
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-3">
      <h2 className="text-2xl font-semibold">Run history</h2>
      {err && <div className="bg-red-100 text-red-800 p-3 rounded">{err}</div>}
      <table className="w-full bg-white border rounded text-sm">
        <thead>
          <tr className="bg-slate-100 text-left">
            <th className="p-2">Started</th>
            <th className="p-2">Deck</th>
            <th className="p-2 w-20">Status</th>
            <th className="p-2 w-32">Slides (✓/⚠/⤬)</th>
            <th className="p-2">Tenant hash</th>
            <th className="p-2 w-28">Output</th>
            <th className="p-2 w-20">Actions</th>
          </tr>
        </thead>
        <tbody>
          {items.map(it => (
            <tr key={it.id} className="border-t">
              <td className="p-2 font-mono text-xs">{new Date(it.started_at * 1000).toLocaleString()}</td>
              <td className="p-2">{it.deck_name}</td>
              <td className={`p-2 ${it.status === 'done' ? 'text-green-700' :
                it.status === 'error' ? 'text-red-700' : 'text-amber-700'}`}>{it.status}</td>
              <td className="p-2 text-xs">{it.slides_processed}/{it.slides_degraded}/{it.slides_skipped}</td>
              <td className="p-2 text-xs">{it.customer_tenant_hash || '—'}</td>
              <td className="p-2">
                {it.output_path && <a href={api.downloadUrl(it.id)} className="text-azure-700 underline">download</a>}
              </td>
              <td className="p-2">
                <button
                  onClick={() => onDelete(it)}
                  disabled={busy === it.id}
                  className="text-red-700 underline disabled:opacity-50"
                  title="Delete this run from history (also removes the generated file)"
                >
                  {busy === it.id ? 'deleting…' : 'delete'}
                </button>
              </td>
            </tr>
          ))}
          {items.length === 0 && <tr><td colSpan={7} className="p-3 text-slate-500">No runs yet.</td></tr>}
        </tbody>
      </table>
    </div>
  );
}
