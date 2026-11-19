import { DemoRecommendationItem } from '../api';
import {
  NOT_RECOMMENDED_LABEL, RECOMMENDED_LABEL, notRecommended, rankRecommendations,
} from '../demoRecommendation';

const SOURCE_LABELS: Record<string, string> = {
  quickstart: 'Quickstart', tutorial: 'Tutorial', howto: 'How-to', sample: 'Sample', lab: 'Lab',
  architecture: 'Architecture', documentation: 'Documentation', github: 'GitHub',
  azure_update: 'Azure Update', blog: 'Blog', community_hub: 'Community Hub', other: 'Microsoft',
};

export function DemoRecommendationResults({
  items, total, running, onRerun, onTryDemo, requestedTitles,
}: {
  items: DemoRecommendationItem[];
  total: number;
  running: boolean;
  onRerun: () => void;
  onTryDemo: (updateTitle: string) => void;
  requestedTitles: Set<string>;
}) {
  const recommended = rankRecommendations(items);
  const others = notRecommended(items);
  return (
    <section aria-label="Demo Recommendation results" className="space-y-3 text-sm">
      {running ? (
        <div role="status" aria-live="polite" className="border rounded bg-slate-50 p-3">
          <div className="font-medium">
            Researching Microsoft documentation, blogs, and samples…
          </div>
          <div className="text-xs text-slate-600">
            {items.length} of {total} updates analyzed. This can take several minutes; results
            appear as they are ready.
          </div>
          <progress value={items.length} max={Math.max(total, 1)} className="w-full mt-2" />
        </div>
      ) : (
        <div className="flex items-center justify-between" role="status">
          <div className="text-xs text-slate-600">
            {items.length} of {total} updates analyzed · {recommended.length} recommended
          </div>
          <button type="button" onClick={onRerun} className="text-xs underline">
            Re-run research
          </button>
        </div>
      )}

      {recommended.length > 0 && (
        <div className="space-y-2">
          <h3 className="text-base font-semibold">Best demo candidates</h3>
          {recommended.map(({ update_title, recommendation: rec }) => (
            <article key={update_title} className="border border-green-300 bg-green-50 rounded p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-xs font-semibold text-green-800">
                    ✔ {RECOMMENDED_LABEL}
                  </div>
                  <div className="font-medium">{update_title}</div>
                </div>
                <div className="text-xs text-slate-700">Confidence: {rec.demo_confidence}</div>
              </div>
              <p className="mt-1">{rec.demo_recommendation_reason}</p>
              {rec.demo_scenario && (
                <p className="mt-1"><strong>Suggested scenario:</strong> {rec.demo_scenario}</p>
              )}
              <div className="mt-1 text-xs">
                <strong>Microsoft resources:</strong>{' '}
                {rec.supporting_resources.slice(0, 5).map((r, i) => (
                  <span key={r.url}>
                    {i > 0 && ' · '}
                    <a href={r.url} target="_blank" rel="noopener noreferrer"
                      className="text-azure-600 underline">{r.title}</a>
                    {' '}({SOURCE_LABELS[r.source_type] ?? 'Microsoft'})
                  </span>
                ))}
              </div>
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => onTryDemo(update_title)}
                  disabled={requestedTitles.has(update_title)}
                  className="px-3 py-1 bg-azure-600 text-white rounded hover:bg-azure-700 disabled:bg-slate-300"
                >
                  {requestedTitles.has(update_title) ? 'Demo requested' : 'Try This Demo'}
                </button>
                {requestedTitles.has(update_title) && (
                  <span className="ml-2 text-xs text-slate-600">
                    See Demo slide proposals below the table.
                  </span>
                )}
              </div>
            </article>
          ))}
        </div>
      )}

      {!running && items.length > 0 && recommended.length === 0 && (
        <p className="text-slate-600">
          No update has enough Microsoft guidance for a reliable demo yet.
        </p>
      )}

      {others.length > 0 && (
        <details>
          <summary className="cursor-pointer font-medium">
            {NOT_RECOMMENDED_LABEL} ({others.length})
          </summary>
          <ul className="mt-2 space-y-1">
            {others.map(({ update_title, recommendation: rec }) => (
              <li key={update_title} className="border rounded p-2">
                <div className="font-medium">{update_title}</div>
                <div className="text-xs text-slate-600">
                  {NOT_RECOMMENDED_LABEL}: {rec.demo_recommendation_reason}
                </div>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
