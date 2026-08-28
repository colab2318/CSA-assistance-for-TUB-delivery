import { useEffect, useState } from 'react';
import { StyleStatus, api } from '../api';

export function StylePage() {
  const [status, setStatus] = useState<StyleStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const load = () => api.styleStatus().then(setStatus).catch(e => setErr(String(e)));
  useEffect(() => { load(); }, []);

  const onUpload = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    const file = fd.get('file') as File | null;
    if (!file) return;
    setBusy(true); setErr(null);
    try { await api.styleUpload(file); await load(); }
    catch (e) { setErr(String(e)); } finally { setBusy(false); }
    e.currentTarget.reset();
  };

  const rebuild = async () => {
    setBusy(true); setErr(null);
    try { const r = await api.styleRebuild(); await load(); alert(`Indexed ${r.indexed_slides} slides.`); }
    catch (e) { setErr(String(e)); } finally { setBusy(false); }
  };

  const onDeleteDeck = async (filename: string) => {
    if (!window.confirm(
      `Delete reference deck "${filename}"?\n\n` +
      `The file will be removed from the style folder and its rows purged from the index cache. ` +
      `Click "Rebuild index" afterwards to refresh.`
    )) return;
    setBusy(true); setErr(null);
    try { const s = await api.styleDeleteDeck(filename); setStatus(s); }
    catch (e) { setErr(String(e)); } finally { setBusy(false); }
  };

  return (
    <div className="space-y-4">
      <h2 className="text-2xl font-semibold">Style index</h2>
      <p className="text-sm text-slate-600">
        Upload prior TUB decks here. The generator retrieves the most similar speaker-notes
        excerpts as few-shot examples and enforces a no-verbatim-copy guard.
      </p>

      {err && <div className="bg-red-100 text-red-800 p-3 rounded">{err}</div>}

      {status && (
        <div className="bg-white border rounded p-4 space-y-2">
          <div className="text-sm">
            Folder: <code>{status.style_dir}</code>
          </div>
          <div className="text-sm">
            Indexed slides: <strong>{status.indexed_slides}</strong>
          </div>
          <ul className="text-sm pl-1">
            {status.decks.map(d => (
              <li key={d} className="flex items-center justify-between py-1 border-b last:border-b-0">
                <span className="truncate pr-3">{d}</span>
                <button
                  onClick={() => onDeleteDeck(d)}
                  disabled={busy}
                  className="text-red-700 underline text-xs disabled:opacity-50"
                  title="Delete this reference deck and purge its cached embeddings"
                >
                  delete
                </button>
              </li>
            ))}
            {status.decks.length === 0 && <li className="text-slate-500 list-none">No reference decks yet.</li>}
          </ul>
          <div className="flex gap-2 pt-2">
            <button onClick={rebuild} disabled={busy}
              className="px-4 py-2 bg-azure-600 text-white rounded disabled:opacity-50">
              {busy ? 'Working…' : 'Rebuild index'}
            </button>
          </div>
        </div>
      )}

      <form onSubmit={onUpload} className="bg-white border rounded p-4 space-y-3">
        <label className="block">
          <span className="text-sm font-medium">Add reference deck (.pptx)</span>
          <input name="file" type="file" accept=".pptx" required className="block mt-1" />
        </label>
        <button type="submit" disabled={busy}
          className="px-4 py-2 bg-azure-600 text-white rounded disabled:opacity-50">Upload</button>
      </form>
    </div>
  );
}
