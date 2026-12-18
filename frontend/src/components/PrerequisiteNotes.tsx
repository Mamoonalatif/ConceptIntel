// A concept's prerequisites with the reviewer's reason, confidence and book section, and a marker on the links
// worth a second look. Pure display; empty fields mean "no support found" and are shown as such, never filled in.
import React from 'react';
import type { PrerequisiteNote } from '../services/graph';

export const PrerequisiteNotes: React.FC<{
  concept: string;
  prerequisites: string[];
  notes?: PrerequisiteNote[];
}> = ({ concept, prerequisites, notes }) => {
  if (prerequisites.length === 0) return null;
  const by = new Map((notes || []).filter((n) => n.concept === concept).map((n) => [n.prerequisite, n]));
  return (
    <ul className="mt-2 space-y-1 text-[12px]">
      {prerequisites.map((p) => {
        const n = by.get(p);
        const pct = n && n.confidence != null ? Math.round(n.confidence * 100) : null;
        return (
          <li key={p} className="flex flex-wrap items-baseline gap-x-2 text-text-muted">
            <span className="font-semibold text-text-secondary">needs {p}</span>
            {n?.review && (
              <span className="px-1.5 py-0.5 rounded-full bg-amber-50 border border-amber-200 text-amber-700 font-semibold text-[11px]"
                title="Low confidence or no answer from the reviewer: please check this link">
                check this link
              </span>
            )}
            {pct != null && <span>{pct}% sure</span>}
            {n && n.reason && <span className="italic">{n.reason}</span>}
            {n && !n.reason && <span className="italic">no reason recorded</span>}
            {n && n.source && <span>· {n.source}</span>}
          </li>
        );
      })}
    </ul>
  );
};

export default PrerequisiteNotes;
