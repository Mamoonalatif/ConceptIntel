// ClassHeatmap: teacher view of which concepts the class is weak on (weakest first), so the next
// lecture can revisit them. Data: /courses/{id}/adaptive/heatmap.
import React, { useEffect, useState } from 'react';
import { Flame } from 'lucide-react';
import { adaptiveEngineService } from '../services/api';
import type { HeatmapResponse } from '../services/api';
import { apiErrorMessage } from '../lib/apiError';

const tone = (pct: number | null) =>
  pct === null ? 'bg-background text-text-muted'
    : pct >= 50 ? 'bg-rose-100 text-rose-700 dark:bg-rose-500/20 dark:text-rose-300'
    : pct >= 25 ? 'bg-amber-100 text-amber-700 dark:bg-amber-500/20 dark:text-amber-300'
    : 'bg-emerald-100 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300';

export const ClassHeatmap: React.FC<{ courseId: number }> = ({ courseId }) => {
  const [data, setData] = useState<HeatmapResponse | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    adaptiveEngineService.getHeatmap(courseId).then(setData).catch((e) => setError(apiErrorMessage(e, 'Could not load the class heatmap.')));
  }, [courseId]);

  if (error) return <div className="card p-5 text-sm text-rose-600">{error}</div>;
  if (!data) return <div className="card p-5 text-sm text-text-muted">Loading class heatmap…</div>;
  const rows = data.concepts.filter((c) => c.students_assessed > 0);
  return (
    <div className="card p-5">
      <h3 className="flex items-center gap-2 text-base font-bold text-text-primary"><Flame className="w-4 h-4 text-primary" /> Class heatmap</h3>
      <p className="text-xs text-text-muted mb-3">Concepts the class is weakest on, from graded work. Revisit the top ones next lecture.</p>
      {rows.length === 0 ? (
        <p className="text-sm text-text-muted">No graded evidence yet ({data.enrolled} enrolled). The heatmap fills in as assignments are graded.</p>
      ) : (
        <ul className="space-y-1.5">
          {rows.map((c) => (
            <li key={c.concept_node_id} className="flex items-center gap-3 text-sm">
              <span className="flex-1 truncate text-text-primary">{c.concept_name}</span>
              <span className="text-xs text-text-muted">avg {c.average}</span>
              <span className={`px-2 py-0.5 rounded-full text-[11px] font-bold ${tone(c.weak_percent)}`}>
                {c.weak_students}/{c.students_assessed} weak
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};
