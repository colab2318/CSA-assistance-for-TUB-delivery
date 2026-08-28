import { useState } from 'react';
import { api } from '../api';
import { Source } from '../App';

export function SourcePicker({ onPicked }: { onPicked: (source: Source) => void }) {
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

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
      <h2 className="text-2xl font-semibold">1. Upload a deck</h2>

      {err && <div className="bg-red-100 text-red-800 p-3 rounded">{err}</div>}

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
    </div>
  );
}
