import { useEffect, useState } from 'react';
import { api, SourceItem } from '../api';
import { Source } from '../App';

export function SourcePicker({ onPicked, sharepointConfigured }: {
  onPicked: (s: Source) => void;
  sharepointConfigured: boolean;
}) {
  const [tab, setTab] = useState<'sp' | 'upload'>(sharepointConfigured ? 'sp' : 'upload');
  const [items, setItems] = useState<SourceItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (tab !== 'sp' || !sharepointConfigured) return;
    setLoading(true); setErr(null);
    api.listSharePoint()
      .then(r => setItems(r.decks.sort((a, b) => b.last_modified.localeCompare(a.last_modified))))
      .catch(e => setErr(String(e)))
      .finally(() => setLoading(false));
  }, [tab, sharepointConfigured]);

  const fetchOne = async (name: string) => {
    setLoading(true); setErr(null);
    try {
      const r = await api.fetchSharePoint(name);
      onPicked({ deck: r.deck, toc: r.toc, deckName: name });
    } catch (e) { setErr(String(e)); } finally { setLoading(false); }
  };

  const onUpload = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    const deck = fd.get('deck') as File | null;
    const toc = fd.get('toc') as File | null;
    if (!deck) return;
    setLoading(true); setErr(null);
    try {
      const r = await api.upload(deck, toc?.size ? toc : null);
      onPicked({ deck: r.deck, toc: r.toc, deckName: deck.name });
    } catch (e) { setErr(String(e)); } finally { setLoading(false); }
  };

  return (
    <div className="space-y-4">
      <h2 className="text-2xl font-semibold">1. Choose a deck</h2>
      <div className="flex gap-2 border-b">
        {sharepointConfigured && (
          <button onClick={() => setTab('sp')}
            className={`px-3 py-2 ${tab === 'sp' ? 'border-b-2 border-azure-600 text-azure-700' : ''}`}>
            From SharePoint
          </button>
        )}
        <button onClick={() => setTab('upload')}
          className={`px-3 py-2 ${tab === 'upload' ? 'border-b-2 border-azure-600 text-azure-700' : ''}`}>
          Upload
        </button>
      </div>

      {err && <div className="bg-red-100 text-red-800 p-3 rounded">{err}</div>}

      {tab === 'sp' && (
        loading ? <div>Loading…</div> :
        <ul className="divide-y border rounded bg-white">
          {items.map(it => (
            <li key={it.name} className="flex items-center justify-between p-3 hover:bg-slate-50">
              <div>
                <div className="font-medium">{it.name}</div>
                <div className="text-xs text-slate-500">{it.last_modified}</div>
              </div>
              <button onClick={() => fetchOne(it.name)}
                className="px-3 py-1 bg-azure-600 text-white rounded hover:bg-azure-700">
                Use
              </button>
            </li>
          ))}
          {items.length === 0 && !loading && <li className="p-3 text-slate-500">No decks found.</li>}
        </ul>
      )}

      {tab === 'upload' && (
        <form onSubmit={onUpload} className="space-y-3 bg-white p-4 rounded border">
          <label className="block">
            <span className="text-sm font-medium">PPTX deck</span>
            <input name="deck" type="file" accept=".pptx" required className="block mt-1" />
          </label>
          <label className="block">
            <span className="text-sm font-medium">TOC xlsx (optional)</span>
            <input name="toc" type="file" accept=".xlsx" className="block mt-1" />
          </label>
          <button type="submit" disabled={loading}
            className="px-4 py-2 bg-azure-600 text-white rounded disabled:opacity-50">
            {loading ? 'Uploading…' : 'Upload & continue'}
          </button>
        </form>
      )}
    </div>
  );
}
