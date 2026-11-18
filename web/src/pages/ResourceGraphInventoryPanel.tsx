import { useState } from 'react';
import {
  RESOURCE_GRAPH_EXPLORER_URL,
  RESOURCE_GRAPH_QUERY,
  ResourceGraphInventorySummary,
  resourceGraphInventoryContext,
  uploadResourceGraphInventory,
} from '../resourceGraphInventory';

export function ResourceGraphInventoryPanel({
  onContextChange, disabled = false,
}: {
  onContextChange: (context: string, summary: ResourceGraphInventorySummary | null) => Promise<void>;
  disabled?: boolean;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [summary, setSummary] = useState<ResourceGraphInventorySummary | null>(null);
  const [busy, setBusy] = useState(false);
  const [applying, setApplying] = useState(false);
  const [added, setAdded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copyMessage, setCopyMessage] = useState<string | null>(null);

  const copyQuery = async () => {
    try {
      await navigator.clipboard.writeText(RESOURCE_GRAPH_QUERY);
      setCopyMessage('Query copied.');
    } catch (err) {
      setCopyMessage(`Could not copy the query: ${String(err)}. Select and copy the query below.`);
    }
  };

  const validate = async () => {
    if (!file) {
      setError('Choose a Resource Graph inventory CSV first.');
      return;
    }
    setBusy(true);
    setError(null);
    setSummary(null);
    try {
      setSummary(await uploadResourceGraphInventory(file));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const applyInventory = async (inventory: ResourceGraphInventorySummary | null) => {
    setApplying(true);
    setError(null);
    try {
      await onContextChange(inventory ? resourceGraphInventoryContext(inventory) : '', inventory);
      setAdded(inventory !== null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplying(false);
    }
  };

  return (
    <details className="col-span-2 border-t pt-3">
      <summary className="cursor-pointer text-sm font-medium">Azure Inventory &ndash; Resource Type Only (Recommended)</summary>
      <div className="mt-4 space-y-4">
        <h3 className="font-semibold">Resource Graph Explorer</h3>
        <p className="text-sm text-slate-600">
          Create a lightweight offline inventory with only ResourceType and Quantity.
          This is separate from the existing Azure resources CSV import and tenant inventory.
        </p>
        <ol className="list-decimal pl-5 space-y-1 text-sm">
          <li>Copy the query and open Resource Graph Explorer.</li>
          <li>Select the Azure scope you want represented, then run the query.</li>
          <li>Choose <strong>Download as CSV</strong> in Resource Graph Explorer.</li>
          <li>Upload the CSV below, validate it, then choose <strong>Add Inventory Context</strong>.</li>
        </ol>
        <div className="flex flex-wrap gap-3 items-center text-sm">
          <button type="button" onClick={() => void copyQuery()}
            className="px-3 py-1 border rounded hover:bg-slate-50">
            Copy Resource Graph query
          </button>
          <a href={RESOURCE_GRAPH_EXPLORER_URL} target="_blank" rel="noopener noreferrer"
            className="text-azure-700 underline">
            Open Resource Graph Explorer
          </a>
          {copyMessage && <span role="status" className="text-xs">{copyMessage}</span>}
        </div>
        <pre className="overflow-x-auto bg-slate-50 border rounded p-3 text-xs">
          <code>{RESOURCE_GRAPH_QUERY}</code>
        </pre>
        <form onSubmit={event => { event.preventDefault(); void validate(); }} className="space-y-2">
          <label className="block text-sm">
            <span className="font-medium">Offline Azure Inventory CSV (Resource Graph)</span>
            <input
              type="file"
              accept=".csv,text/csv"
              disabled={busy || applying || disabled || added}
              onChange={event => {
                setFile(event.currentTarget.files?.[0] ?? null);
                setSummary(null);
                setError(null);
              }}
              className="mt-2 block w-full text-xs file:mr-3 file:border file:border-slate-300 file:rounded file:bg-white file:px-2 file:py-1"
            />
          </label>
          <p className="text-xs text-slate-500">
            UTF-8 CSV, up to 10 MB, with only ResourceType and Quantity columns.
            Quantities must be positive integers. Blank rows are ignored.
            No resource-level details are requested or stored.
          </p>
          <button type="submit" disabled={!file || busy || applying || disabled || added}
            className="px-3 py-1 border rounded text-sm disabled:opacity-50">
            {busy ? 'Validating CSV...' : 'Validate CSV'}
          </button>
        </form>
        {error && <div role="alert" className="bg-red-100 text-red-800 p-3 rounded text-sm">{error}</div>}
        {summary && (
          <div className="space-y-3 border-t pt-3">
            <p role="status" className="text-sm text-green-800">
              Validated: {summary.resource_count.toLocaleString()} Azure resources represented
              {' across '}{summary.resource_type_count.toLocaleString()} unique resource types.
            </p>
            <div className="text-sm">
              <h4 className="font-medium">Top resource types by quantity</h4>
              <ul className="mt-1 space-y-1">
                {Object.entries(summary.resource_types).slice(0, 5).map(([type, quantity]) => (
                  <li key={type} className="flex gap-3 justify-between">
                    <code className="break-all text-xs">{type}</code>
                    <span>{quantity.toLocaleString()}</span>
                  </li>
                ))}
              </ul>
            </div>
            <details className="text-sm">
              <summary className="cursor-pointer text-azure-700">All resource counts by type</summary>
              <table className="mt-2 w-full text-xs">
                <thead>
                  <tr className="text-left"><th>ResourceType</th><th className="text-right">Quantity</th></tr>
                </thead>
                <tbody>
                  {Object.entries(summary.resource_types).map(([type, quantity]) => (
                    <tr key={type} className="border-t">
                      <td className="py-1 break-all">{type}</td>
                      <td className="text-right">{quantity.toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
            <p className="text-xs text-slate-500">
              This footprint represents only the selected Azure scope. Validating does not change
              your analysis. Adding it refreshes relevance and default keep/remove selections
              using the same rules as Offline Azure inventory CSV: HIGH/MEDIUM are kept and
              LOW is not selected by default. Saved Keep/Remove selections from earlier runs for
              the optional Customer tenant ID take precedence, just as with online inventory.
              You can adjust selections afterwards.
            </p>
            {added ? (
              <div className="flex flex-wrap items-center gap-3 text-sm">
                <span role="status" className="text-green-800">Inventory context added to analysis. Relevance updated.</span>
                <button type="button" className="text-azure-700 underline"
                  disabled={applying || disabled}
                  onClick={() => void applyInventory(null)}>
                  {applying ? 'Updating relevance...' : 'Remove inventory context'}
                </button>
              </div>
            ) : (
              <button type="button"
                disabled={applying || disabled}
                onClick={() => void applyInventory(summary)}
                className="px-3 py-2 bg-azure-600 text-white rounded text-sm hover:bg-azure-700">
                {applying ? 'Updating relevance...' : 'Add Inventory Context'}
              </button>
            )}
          </div>
        )}
      </div>
    </details>
  );
}
