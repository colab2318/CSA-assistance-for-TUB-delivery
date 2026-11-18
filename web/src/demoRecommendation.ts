import type { Decision, DemoRecommendation, DemoRecommendationItem } from './api';
import { slideRetentionKind } from './slideRetention';

export const RECOMMENDED_LABEL = 'Recommended for Demo';
export const NOT_RECOMMENDED_LABEL = 'Not Recommended for Demo Yet';

// The CSA only sees two outcomes: enough Microsoft guidance exists, or it does not yet.
export function isRecommended(rec: DemoRecommendation): boolean {
  return rec.demo_recommendation_status === 'recommended';
}

// Section and title slides are not updates, so they are not researched.
export function needsRecommendation(decision: Decision): boolean {
  return slideRetentionKind(decision.update_title) === null;
}

const CONFIDENCE_ORDER = { High: 0, Medium: 1, Low: 2 } as const;
const COMPLEXITY_ORDER = { Low: 0, Medium: 1, High: 2 } as const;

// Best candidates first: higher confidence, then simpler setup, then fewer gaps and more sources.
export function rankRecommendations(items: DemoRecommendationItem[]): DemoRecommendationItem[] {
  return items
    .filter(item => isRecommended(item.recommendation))
    .sort((a, b) => {
      const x = a.recommendation;
      const y = b.recommendation;
      return (
        CONFIDENCE_ORDER[x.demo_confidence] - CONFIDENCE_ORDER[y.demo_confidence]
        || (x.demo_complexity ? COMPLEXITY_ORDER[x.demo_complexity] : 3)
          - (y.demo_complexity ? COMPLEXITY_ORDER[y.demo_complexity] : 3)
        || x.missing_information.length - y.missing_information.length
        || y.supporting_resources.length - x.supporting_resources.length
        || a.update_title.localeCompare(b.update_title)
      );
    });
}

export function notRecommended(items: DemoRecommendationItem[]): DemoRecommendationItem[] {
  return items
    .filter(item => !isRecommended(item.recommendation))
    .sort((a, b) => a.update_title.localeCompare(b.update_title));
}

export function chunk<T>(items: T[], size: number): T[][] {
  const out: T[][] = [];
  for (let i = 0; i < items.length; i += size) out.push(items.slice(i, i + size));
  return out;
}
