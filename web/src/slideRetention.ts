import type { Decision } from './api';

const sectionTitles = new Set([
  'azure retirements', 'ai + machine learning', 'analytics', 'compute',
  'containers', 'databases', 'developer tools', 'devops', 'identity',
  'integration', 'iot', 'management and governance', 'networking',
  'security', 'storage', 'web', 'q&a',
]);
const mandatoryTitles = new Set(['technical update briefing - azure', 'thank you!']);

export function slideRetentionKind(title: string): 'mandatory' | 'section' | null {
  const normalized = title.trim().replace(/\s+/g, ' ').toLowerCase();
  if (mandatoryTitles.has(normalized)) return 'mandatory';
  if (sectionTitles.has(normalized)) return 'section';
  return null;
}

export function withSlideRetention(decisions: Decision[]): Decision[] {
  const required = new Map<Decision, boolean>();
  for (const decision of decisions) {
    const kind = slideRetentionKind(decision.update_title);
    if (kind !== null) required.set(decision, kind === 'mandatory');
  }
  const ordered = decisions.flatMap(decision =>
    decision.slide_indices.map(index => ({ decision, index })))
    .sort((a, b) => a.index - b.index);
  let sectionTitle: Decision | null = null;
  for (const { decision } of ordered) {
    const kind = slideRetentionKind(decision.update_title);
    if (kind === 'mandatory') {
      sectionTitle = null;
    } else if (kind === 'section') {
      sectionTitle = decision;
    } else if (sectionTitle !== null) {
      if (
        sectionTitle.section !== null && decision.section !== null
        && decision.section !== sectionTitle.section
      ) {
        sectionTitle = null;
      } else if (decision.keep) {
        required.set(sectionTitle, true);
      }
    }
  }
  return decisions.map(decision => {
    const keep = required.get(decision);
    return keep === undefined || keep === decision.keep ? decision : { ...decision, keep };
  });
}
