// MergeOptions: which kinds of material a merge joins, and how many to keep from each topic. Blank means "keep all".
import React from 'react';

export type MergeLimits = { slides?: number; flashcards?: number; key_points?: number; questions?: number };
export const ALL_KINDS = ['slides', 'notes', 'guides', 'flashcards'];

const ROWS: { kind: string; label: string; limits: { key: keyof MergeLimits; label: string }[] }[] = [
  { kind: 'slides', label: 'Slides', limits: [{ key: 'slides', label: 'slides' }] },
  { kind: 'notes', label: 'Lecture notes', limits: [{ key: 'key_points', label: 'key points' }, { key: 'questions', label: 'questions' }] },
  { kind: 'guides', label: 'Study guides', limits: [{ key: 'key_points', label: 'key points' }] },
  { kind: 'flashcards', label: 'Flashcards', limits: [{ key: 'flashcards', label: 'cards' }] },
];

export const MergeOptions: React.FC<{
  kinds: Set<string>; onKinds: (k: Set<string>) => void;
  limits: MergeLimits; onLimits: (l: MergeLimits) => void;
}> = ({ kinds, onKinds, limits, onLimits }) => (
  <div className="space-y-1.5 text-xs text-text-secondary">
    <p className="text-text-muted">Tick what to merge, and how many to keep in total for the day (blank = all). They are shared equally between the day's topics.</p>
    {ROWS.map((r) => (
      <div key={r.kind} className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <label className="flex items-center gap-1.5 w-32">
          <input type="checkbox" checked={kinds.has(r.kind)}
            onChange={() => { const n = new Set(kinds); n.has(r.kind) ? n.delete(r.kind) : n.add(r.kind); onKinds(n); }} />
          {r.label}
        </label>
        {r.limits.map((l) => (
          <label key={l.key} className="flex items-center gap-1">
            keep
            <input type="number" min={1} max={200} placeholder="all" className="input py-0.5 w-16" disabled={!kinds.has(r.kind)}
              value={limits[l.key] ?? ''}
              onChange={(e) => onLimits({ ...limits, [l.key]: e.target.value ? Math.max(1, Number(e.target.value)) : undefined })} />
            {l.label} for the day
          </label>
        ))}
      </div>
    ))}
  </div>
);
