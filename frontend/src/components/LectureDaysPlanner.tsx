// LectureDaysPlanner: a teacher's dialog on the course page to choose how many lectures there are per week and then
// merge, or export as one PowerPoint, only the days they tick. Everything here is plain grouping and joining: no AI calls.
import React, { useEffect, useState } from 'react';
import { Download, GitMerge, X } from 'lucide-react';
import api, { contentGenerationService } from '../services/api';
import { apiErrorMessage } from '../lib/apiError';

interface Day { key: string; heading: string; week_label: string; day: number; topics: string[] }

export const LectureDaysPlanner: React.FC<{ courseId: number; onClose: () => void }> = ({ courseId, onClose }) => {
  const base = `/automation/course/${courseId}`;
  const [perWeek, setPerWeek] = useState(2);
  const [days, setDays] = useState<Day[]>([]);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [kinds, setKinds] = useState<Set<string>>(new Set(['slides', 'notes', 'guides', 'flashcards']));
  const [busy, setBusy] = useState('');
  const [msg, setMsg] = useState('');
  const [error, setError] = useState('');

  const loadDays = () => api.get<Day[]>(`${base}/days`).then((r) => setDays(r.data)).catch((e) => setError(apiErrorMessage(e, 'Could not load the days.')));
  useEffect(() => {
    api.get<{ lectures_per_week?: number }>(`${base}/settings`).then((r) => setPerWeek(r.data.lectures_per_week || 2)).catch(() => {});
    loadDays();
  }, [base]);

  const changePerWeek = async (n: number) => {
    const v = Math.max(1, Math.min(7, n));
    setPerWeek(v); setPicked(new Set()); setError('');
    try { await api.put(`${base}/settings`, { lectures_per_week: v }); await loadDays(); }
    catch (e) { setError(apiErrorMessage(e, 'Could not save this.')); }
  };

  const chosen = days.filter((d) => picked.has(d.key));
  const toggle = (k: string) => setPicked((p) => { const n = new Set(p); n.has(k) ? n.delete(k) : n.add(k); return n; });
  const selectWeek = (week: string) => setPicked((p) => { const n = new Set(p); days.filter((d) => d.week_label === week).forEach((d) => n.add(d.key)); return n; });

  const merge = async () => {
    setBusy('merge'); setError(''); setMsg('');
    let done = 0; const skipped: string[] = [];
    for (const d of chosen) {
      try { await api.post(`${base}/merge-day`, { heading: d.heading, week_label: d.week_label, topics: d.topics, decks: 1, max_minutes: 60, kinds: Array.from(kinds) }); done++; }
      catch { skipped.push(d.heading); }
    }
    setBusy('');
    setMsg(`Merged ${done} day(s). They wait for your approval in Content Studio → Lecture notes.${skipped.length ? ` Nothing to merge yet for: ${skipped.join(', ')}.` : ''}`);
  };

  const exportPptx = async () => {
    setBusy('export'); setError(''); setMsg('');
    try {
      const items = await contentGenerationService.list(courseId, 'slides');
      const ids: number[] = [];
      for (const d of chosen) {
        const wanted = new Set(d.topics.map((t) => t.toLowerCase()));
        const merged = items.filter((i) => i.payload?.merged_from && i.title.startsWith(`Slides: ${d.heading}`));
        const decks = merged.length ? merged : d.topics.flatMap((t) => items.filter((i) => !i.payload?.merged_from && i.concept_name.trim().toLowerCase() === t.toLowerCase() && wanted.has(i.concept_name.trim().toLowerCase())));
        decks.forEach((i) => ids.push(i.id));
      }
      if (!ids.length) { setError('There are no slides for the days you ticked yet.'); return; }
      const blob = await contentGenerationService.slidesBundle(courseId, ids, chosen.map((d) => d.heading).join(', '));
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = 'Lecture slides.pptx'; a.click();
      URL.revokeObjectURL(url);
    } catch (e) { setError(apiErrorMessage(e, 'Could not export the slides.')); } finally { setBusy(''); }
  };

  const weeks = Array.from(new Set(days.map((d) => d.week_label)));
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 px-4" onClick={onClose}>
      <div className="w-full max-w-lg max-h-[85vh] overflow-y-auto bg-surface border border-border rounded-2xl p-6 shadow-xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start justify-between mb-1">
          <h3 className="text-lg font-bold text-text-primary">Lecture days</h3>
          <button onClick={onClose} className="p-1 text-text-muted hover:text-text-primary" aria-label="Close"><X className="w-4 h-4" /></button>
        </div>
        <p className="text-xs text-text-muted mb-4">Choose how many lectures you teach each week, then tick the days to merge or export. No AI is used.</p>

        <label className="flex items-center gap-2 text-sm mb-4">Lectures per week
          <input type="number" min={1} max={7} className="input py-1 w-16" value={perWeek} onChange={(e) => changePerWeek(Number(e.target.value) || 1)} />
        </label>

        <div className="space-y-3">
          {weeks.map((w) => (
            <div key={w}>
              <div className="flex items-center justify-between mb-1">
                <span className="text-xs font-semibold text-text-secondary">{w}</span>
                <button className="text-xs text-primary hover:underline" onClick={() => selectWeek(w)}>Select the whole week</button>
              </div>
              {days.filter((d) => d.week_label === w).map((d) => (
                <label key={d.key} className="flex items-start gap-2 text-sm py-1">
                  <input type="checkbox" className="mt-1" checked={picked.has(d.key)} onChange={() => toggle(d.key)} />
                  <span><b>Day {d.day}</b> <span className="text-text-muted text-xs">· {d.topics.length} topics</span></span>
                </label>
              ))}
            </div>
          ))}
          {!days.length && <p className="text-sm text-text-muted">No schedule yet. Add one on the Schedule page first.</p>}
        </div>

        <div className="mt-4 flex flex-wrap gap-x-4 gap-y-1 text-sm">
          <span className="text-xs text-text-muted w-full">Merge these kinds:</span>
          {([['slides', 'Slides'], ['notes', 'Lecture notes'], ['guides', 'Study guides'], ['flashcards', 'Flashcards']] as const).map(([k, label]) => (
            <label key={k} className="flex items-center gap-1.5">
              <input type="checkbox" checked={kinds.has(k)} onChange={() => setKinds((p) => { const n = new Set(p); n.has(k) ? n.delete(k) : n.add(k); return n; })} />
              {label}
            </label>
          ))}
        </div>
        {error && <p className="text-xs text-rose-500 mt-3">{error}</p>}
        {msg && <p className="text-xs text-emerald-600 mt-3">{msg}</p>}
        <div className="flex flex-wrap gap-2 mt-4">
          <button className="btn-primary text-xs px-3 py-1.5" disabled={!chosen.length || !kinds.size || !!busy} onClick={merge}><GitMerge className="w-3.5 h-3.5" /> {busy === 'merge' ? 'Merging…' : `Merge ${chosen.length || ''} selected`}</button>
          <button className="btn-ghost text-xs px-3 py-1.5" disabled={!chosen.length || !!busy} onClick={exportPptx}><Download className="w-3.5 h-3.5" /> {busy === 'export' ? 'Preparing…' : 'Export slides (.pptx)'}</button>
        </div>
      </div>
    </div>
  );
};
