// Purpose: lecture notes + auto-prep settings for a course (teacher automation pipeline).
// Teachers: toggle/configure the daily auto-generation, run it now, then review/edit/approve notes and export
// them as Word or print/PDF. Students: approved notes only, read-only, with the same exports.
import React, { useCallback, useEffect, useState } from 'react';
import { Check, Download, Play } from 'lucide-react';
import api, { contentGenerationService } from '../../services/api';
import type { GeneratedContentItem } from '../../services/api';
import { apiErrorMessage } from '../../lib/apiError';
import { MergeOptions, ALL_KINDS } from './MergeOptions';
import type { MergeLimits } from './MergeOptions';

interface Activity { title: string; description: string; duration_minutes: number }
interface NoteContent { key_points: string[]; clo_codes: string[]; activity: Activity; questions: string[] }
interface Note {
  id: number; course_id: number; topic_name: string; week_label?: string | null; title: string;
  content: NoteContent; status: string; grounded_excerpts: number; generated_by_ai: boolean;
}
interface Settings {
  auto_generate: boolean; content_types: string[]; days_ahead: number; lectures_per_week?: number; auto_merge?: boolean;
  last_run_at?: string | null; last_run_summary?: { created?: unknown[]; errors?: string[]; quota_exhausted?: boolean } | null;
}

const KIND_LABEL: Record<string, string> = {
  note: 'Lecture notes', slides: 'Slides', study_guide: 'Study guide', quiz: 'Quiz', mcq: 'Practice MCQs',
  flashcard: 'Flashcards', assignment: 'Assignment',
};

// One row of a day's box: either a lecture note or a generated item, with the same few fields.
interface PlanRow { key: string; kind: string; title: string; topic: string; status: string; id: number; isNote: boolean; merged: boolean; sort: number }
interface PlanDay { key: string; heading: string; weekLabel: string; order: number; topics: string[]; rows: PlanRow[]; visible: PlanRow[]; separate: number }
interface ApiDay { key: string; heading: string; week_label: string; day: number; topics: string[] }
const KIND_ORDER = ['note', 'slides', 'study_guide', 'flashcard', 'mcq', 'quiz', 'assignment'];

const TYPE_LABELS: Record<string, string> = { study_guide: 'Study guide', quiz: 'Quiz', lecture_notes: 'Lecture notes', slides: 'Slides', flashcard: 'Flashcards' };
const STATUS_TINT: Record<string, string> = {
  Approved: 'text-emerald-600 bg-emerald-50 border-emerald-200',
  PendingReview: 'text-amber-600 bg-amber-50 border-amber-200',
  Rejected: 'text-rose-600 bg-rose-50 border-rose-200',
};

interface Props { courseId: number; canManage: boolean }

export const LectureNotes: React.FC<Props> = ({ courseId, canManage }) => {
  const base = `/automation/course/${courseId}`;
  const [notes, setNotes] = useState<Note[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const [items, setItems] = useState<GeneratedContentItem[]>([]);
  const [apiDays, setApiDays] = useState<ApiDay[]>([]);
  const [decks, setDecks] = useState<Record<string, number>>({});
  const [merging, setMerging] = useState('');
  // What "Merge this day" joins; each kind can be left out.
  const [mergeKinds, setMergeKinds] = useState<Set<string>>(new Set(ALL_KINDS));
  const [mergeLimits, setMergeLimits] = useState<MergeLimits>({});
  // Filters for the day-by-day list: which kind, merged or not, and approval state ('' = everything).
  const [fKind, setFKind] = useState('');
  const [fMerge, setFMerge] = useState<'' | 'merged' | 'separate'>('');
  const [fStatus, setFStatus] = useState('');
  const filtering = !!(fKind || fMerge || fStatus);
  // Days whose separate (pre-merge) items are shown again.
  const [showSeparate, setShowSeparate] = useState<Set<string>>(new Set());
  // Slide decks ticked for export (by item id); a day with none ticked exports all of its decks.
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const togglePick = (id: number) => setPicked((p) => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });

  const load = useCallback(async () => {
    try {
      const [n, s] = await Promise.all([
        api.get<Note[]>(`${base}/lecture-notes`),
        canManage ? api.get<Settings>(`${base}/settings`) : Promise.resolve(null),
      ]);
      setNotes(n.data);
      if (s) setSettings(s.data);
      if (canManage) {
        contentGenerationService.list(courseId).then(setItems).catch(() => {});
        api.get<ApiDay[]>(`${base}/days`).then((r) => setApiDays(r.data)).catch(() => setApiDays([]));
      }
    } catch (e) {
      setError(apiErrorMessage(e, 'Could not load lecture notes.'));
    } finally {
      setLoading(false);
    }
  }, [base, canManage, courseId]);

  useEffect(() => { load(); }, [load]);

  // Shows the change at once, tells the server in the background, and puts it back (with an error) only if the server refuses.
  const saveSettings = async (patch: Partial<Settings>) => {
    setError('');
    const before = settings;
    setSettings((cur) => (cur ? { ...cur, ...patch } : cur));
    try {
      await api.put<Settings>(`${base}/settings`, patch);
      if (patch.lectures_per_week !== undefined) api.get<ApiDay[]>(`${base}/days`).then((r) => setApiDays(r.data)).catch(() => {});
    } catch (e) {
      setSettings(before);
      setError(apiErrorMessage(e, 'Could not save settings.'));
    }
  };

  const runNow = async () => {
    setRunning(true); setError(''); setInfo('');
    try {
      const r = await api.post(`${base}/run`, undefined, { timeout: 300000 });
      const created = r.data.created?.length ?? 0;
      setInfo(r.data.disabled ? 'Auto-generation is switched off for this course.'
        : `Prepared ${created} new item(s) for ${r.data.topics?.length ?? 0} topic(s)`
          + `${r.data.errors?.length ? `; ${r.data.errors.length} failed` : ''}`
          + `${r.data.quota_exhausted ? '; daily generation limit reached' : ''}.`);
      await load();
    } catch (e) {
      setError(apiErrorMessage(e, 'The run failed.'));
    } finally {
      setRunning(false);
    }
  };

  // ── Day-by-day plan: everything prepared for one topic in one box, approved in one click ──
  // The days come from the schedule (computed on the server, in teaching order); every generated item is dropped into the day
  // its topic belongs to, and listed in that day's topic order.
  const days: PlanDay[] = (() => {
    const out: PlanDay[] = apiDays.map((d, i) => ({ key: d.key, heading: d.heading, weekLabel: d.week_label, order: i, topics: d.topics, rows: [], visible: [], separate: 0 }));
    const byTopic = new Map<string, PlanDay>();
    const byHeading = new Map<string, PlanDay>();
    out.forEach((d) => { byHeading.set(d.heading.toLowerCase(), d); d.topics.forEach((t) => byTopic.set(t.toLowerCase(), d)); });
    let other: PlanDay | null = null;
    const place = (topic: string) => {
      const hit = byHeading.get(topic.trim().toLowerCase()) || byTopic.get(topic.trim().toLowerCase());
      if (hit) return hit;
      if (!other) { other = { key: 'other', heading: 'Not in the schedule', weekLabel: '', order: 9999, topics: [], rows: [], visible: [], separate: 0 }; out.push(other); }
      if (!other.topics.includes(topic)) other.topics.push(topic);
      return other;
    };
    const rank = (d: PlanDay, topic: string, kind: string, merged: boolean) => {
      const ti = d.topics.findIndex((t) => t.toLowerCase() === topic.trim().toLowerCase());
      const ki = KIND_ORDER.indexOf(kind);
      return (merged ? -1 : (ti < 0 ? 999 : ti)) * 100 + (ki < 0 ? 99 : ki);
    };
    notes.forEach((n) => {
      const d = place(n.topic_name);
      const merged = d.heading.toLowerCase() === n.topic_name.trim().toLowerCase();
      d.rows.push({ key: `n${n.id}`, kind: 'note', title: n.title, topic: n.topic_name, status: n.status, id: n.id, isNote: true, merged, sort: rank(d, n.topic_name, 'note', merged) });
    });
    items.forEach((i) => {
      const d = place(i.concept_name);
      const merged = !!(i.payload && i.payload.merged_from);
      d.rows.push({ key: `c${i.id}`, kind: i.content_type, title: i.title, topic: i.concept_name, status: i.status, id: i.id, isNote: false, merged, sort: rank(d, i.concept_name, i.content_type, merged) });
    });
    // Once a day is merged, the box shows only the merged items; the separate ones it was built from are tucked away
    // (still there, and one click on "Show the separate items" brings them back).
    const mergedFrom = new Set<number>();
    items.forEach((i) => { ((i.payload && i.payload.merged_from) || []).forEach((id: number) => mergedFrom.add(id)); });
    out.forEach((d) => {
      const noteMerged = d.rows.some((r) => r.isNote && r.merged);
      const isSeparate = (r: PlanRow) => (r.isNote ? noteMerged && !r.merged : !r.merged && mergedFrom.has(r.id));
      d.separate = d.rows.filter(isSeparate).length;
      d.rows = d.rows.filter((r) => showSeparate.has(d.key) || fMerge === 'separate' || !isSeparate(r));
      d.rows.sort((x, y) => x.sort - y.sort);
      d.visible = d.rows.filter((r) =>
        (!fKind || r.kind === fKind) && (!fMerge || (fMerge === 'merged' ? r.merged : !r.merged)) && (!fStatus || r.status === fStatus));
    });
    return out.filter((d) => d.rows.length > 0 && (!filtering || d.visible.length > 0)).sort((x, y) => x.order - y.order);
  })();

  // Joins a day's slides and notes into one item each (no AI; content copied unchanged, one topic after the other).
  // Downloads the ticked decks of a day (or all of them) as ONE PowerPoint, in schedule order. No AI is involved.
  const exportDay = async (d: PlanDay) => {
    const decksOfDay = d.rows.filter((r) => !r.isNote && r.kind === 'slides');
    const chosen = decksOfDay.filter((r) => picked.has(r.id));
    const use = (chosen.length ? chosen : decksOfDay).filter((r) => !r.merged || chosen.length || decksOfDay.every((x) => x.merged));
    setError('');
    try {
      const blob = await contentGenerationService.slidesBundle(courseId, use.map((r) => r.id), d.heading);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = `${d.heading.replace(/[^\w \-]/g, '_')}.pptx`; a.click();
      URL.revokeObjectURL(url);
    } catch (e) { setError(apiErrorMessage(e, 'Could not export the slides.')); }
  };

  const mergeDay = async (d: PlanDay) => {
    setMerging(d.key); setError(''); setInfo('');
    try {
      await api.post(`${base}/merge-day`, { heading: d.heading, week_label: d.weekLabel, topics: d.topics, decks: decks[d.key] || 1, max_minutes: 60, kinds: Array.from(mergeKinds), limits: Object.fromEntries(Object.entries(mergeLimits).filter(([, v]) => v)) });
      setInfo(`Merged ${d.heading}. The merged items are waiting for your approval in the same box.`);
      await load();
    } catch (e) { setError(apiErrorMessage(e, 'Could not merge this day.')); } finally { setMerging(''); }
  };

  const setRowStatus = (row: PlanRow, status: string) => {
    if (row.isNote) setNotes((p) => p.map((n) => (n.id === row.id ? { ...n, status } : n)));
    else setItems((p) => p.map((i) => (i.id === row.id ? { ...i, status: status as GeneratedContentItem['status'] } : i)));
  };
  // Shows the new status at once and tells the server in the background; undoes it if the server refuses.
  const decideRow = async (row: PlanRow, approve: boolean) => {
    const prev = row.status;
    setRowStatus(row, approve ? 'Approved' : 'Rejected');
    try {
      if (row.isNote) await api.post(`${base}/lecture-notes/${row.id}/review`, { approve });
      else await contentGenerationService.review(courseId, row.id, approve);
    } catch (e) {
      setRowStatus(row, prev);
      setError(apiErrorMessage(e, 'Could not update this item.'));
    }
  };
  const approveDay = (d: PlanDay) => d.visible.filter((r) => r.status !== 'Approved').forEach((r) => decideRow(r, true));

  if (loading) return <p className="text-sm text-text-secondary">Loading…</p>;

  const toggleType = (t: string) => {
    if (!settings) return;
    const next = settings.content_types.includes(t) ? settings.content_types.filter((x) => x !== t) : [...settings.content_types, t];
    saveSettings({ content_types: next });
  };

  return (
    <div className="space-y-5">
      {error && <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">{error}</div>}
      {info && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-700">{info}</div>}

      {canManage && settings && (
        <div className="card p-4 space-y-3">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <div>
              <h3 className="font-semibold text-text-primary">Auto-prep for this course</h3>
              <p className="text-xs text-text-secondary">
                Each day the platform prepares pending material for the topics your schedule says are being taught. Nothing reaches students until you approve it.
              </p>
            </div>
            <label className="flex items-center gap-2 text-sm font-medium cursor-pointer">
              <input type="checkbox" checked={settings.auto_generate}
                onChange={(e) => saveSettings({ auto_generate: e.target.checked })} />
              Auto-generate
            </label>
          </div>
          <div className={`flex flex-wrap items-center gap-4 text-sm ${settings.auto_generate ? '' : 'opacity-50 pointer-events-none'}`}>
            {Object.entries(TYPE_LABELS).map(([t, label]) => (
              <label key={t} className="flex items-center gap-1.5 cursor-pointer">
                <input type="checkbox" checked={settings.content_types.includes(t)} onChange={() => toggleType(t)} />
                {label}
              </label>
            ))}
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={!!settings.auto_merge} onChange={(e) => saveSettings({ auto_merge: e.target.checked })} />
              Merge each finished day automatically
            </label>
            <label className="flex items-center gap-1.5">
              Lectures per week
              <select className="input py-1" value={settings.lectures_per_week ?? 2}
                onChange={(e) => saveSettings({ lectures_per_week: Number(e.target.value) })}>
                {[1, 2, 3, 4, 5, 6, 7].map((d) => <option key={d} value={d}>{d}</option>)}
              </select>
            </label>
            <label className="flex items-center gap-1.5">
              Days ahead
              <select className="input py-1" value={settings.days_ahead}
                onChange={(e) => saveSettings({ days_ahead: Number(e.target.value) })}>
                {[0, 1, 2, 3, 5, 7, 14].map((d) => <option key={d} value={d}>{d}</option>)}
              </select>
            </label>
          </div>
          <div className="flex items-center gap-3">
            <button className="btn-primary text-sm" onClick={runNow} disabled={running}>
              <Play className="w-4 h-4" /> {running ? 'Preparing… (this can take a minute)' : 'Run now'}
            </button>
            {settings.last_run_at && (
              <span className="text-xs text-text-secondary">
                Last run {new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(settings.last_run_at) ? settings.last_run_at : `${settings.last_run_at}Z`).toLocaleString()}
                {settings.last_run_summary?.errors?.length ? ` · ${settings.last_run_summary.errors.length} failed` : ''}
              </span>
            )}
          </div>
        </div>
      )}

      {canManage && (days.length > 0 || filtering) && (
        <div className="space-y-3">
          <div>
            <h3 className="font-semibold text-text-primary">Day by day</h3>
            <p className="text-xs text-text-secondary">
              The schedule's topics are split into your lectures per week (Day 1, Day 2, and so on, in order). Approve a whole day at once, or item by item. This only manages what is already made.
            </p>
          </div>
          <div className="card p-3 flex flex-wrap items-center gap-3 text-xs">
            <span className="font-semibold text-text-secondary">Filter</span>
            <label className="flex items-center gap-1.5">Type
              <select className="input py-1" value={fKind} onChange={(e) => setFKind(e.target.value)}>
                <option value="">All types</option>
                {['note', 'slides', 'study_guide', 'flashcard', 'mcq', 'quiz', 'assignment'].map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
              </select>
            </label>
            <label className="flex items-center gap-1.5">Merging
              <select className="input py-1" value={fMerge} onChange={(e) => setFMerge(e.target.value as '' | 'merged' | 'separate')}>
                <option value="">Merged and not merged</option>
                <option value="merged">Merged only</option>
                <option value="separate">Not merged only</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5">Status
              <select className="input py-1" value={fStatus} onChange={(e) => setFStatus(e.target.value)}>
                <option value="">Any status</option>
                <option value="PendingReview">Pending</option>
                <option value="Approved">Approved</option>
                <option value="Rejected">Rejected</option>
              </select>
            </label>
            {filtering && <button className="text-primary font-semibold hover:underline" onClick={() => { setFKind(''); setFMerge(''); setFStatus(''); }}>Clear filters</button>}
          </div>
          {filtering && days.length === 0 && <p className="text-xs text-text-muted">Nothing matches these filters.</p>}
          {days.map((d) => {
            const waiting = d.visible.filter((r) => r.status !== 'Approved').length;
            return (
              <div key={d.key} className="card p-4">
                <div className="flex items-start justify-between gap-3 flex-wrap">
                  <div>
                    <p className="font-semibold text-text-primary">{d.heading}</p>
                    <p className="text-xs text-text-secondary">
                      {d.topics.length} topic{d.topics.length === 1 ? '' : 's'} · {filtering ? `${d.visible.length} of ${d.rows.length}` : d.rows.length} item{d.rows.length === 1 ? '' : 's'}
                    </p>
                  </div>
                  {waiting > 0
                    ? <button className="btn-primary text-xs px-3 py-1.5" onClick={() => approveDay(d)}><Check className="w-3.5 h-3.5" /> Approve all ({waiting})</button>
                    : <span className="text-xs font-semibold text-emerald-600">All approved</span>}
                </div>
                {d.key !== 'other' && (
                  <div className="mt-2 space-y-2">
                  <MergeOptions kinds={mergeKinds} onKinds={setMergeKinds} limits={mergeLimits} onLimits={setMergeLimits} />
                  <div className="mt-2 flex flex-wrap items-center gap-3 text-xs text-text-secondary">
                    <label className="flex items-center gap-1.5">Merge slides into
                      <input type="number" min={1} max={10} className="input py-0.5 w-14" value={decks[d.key] || 1}
                        onChange={(e) => setDecks({ ...decks, [d.key]: Math.max(1, Math.min(10, Number(e.target.value) || 1)) })} />
                      deck(s)
                    </label>
                    <button className="btn-ghost text-xs px-3 py-1" disabled={merging === d.key || mergeKinds.size === 0} onClick={() => mergeDay(d)}>
                      {merging === d.key ? 'Merging…' : 'Merge this day'}
                    </button>
                    {d.rows.some((r) => r.kind === 'slides') && (
                      <button className="btn-ghost text-xs px-3 py-1" onClick={() => exportDay(d)}>
                        <Download className="w-3.5 h-3.5" /> Export slides (.pptx)
                      </button>
                    )}
                    {d.separate > 0 && (
                      <button className="text-primary hover:underline" onClick={() => setShowSeparate((p) => { const n = new Set(p); n.has(d.key) ? n.delete(d.key) : n.add(d.key); return n; })}>
                        {showSeparate.has(d.key) ? 'Hide the separate items' : `Show the ${d.separate} separate items`}
                      </button>
                    )}
                    <span className="text-text-muted">Tick what to merge, then Merge this day: each ticked kind becomes one item (topic order, nothing rewritten, no AI). Notes are fitted to 60 minutes.</span>
                  </div>
                  </div>
                )}
                <ul className="mt-3 divide-y divide-border">
                  {d.visible.map((r) => (
                    <li key={r.key} className="flex items-center gap-3 py-2 text-sm">
                      <span className="w-28 shrink-0 text-xs font-semibold text-text-secondary">{r.merged ? 'Merged ' : ''}{KIND_LABEL[r.kind] || r.kind}</span>
                      <span className="flex-1 min-w-0 truncate" title={r.title}>{r.title}{r.merged ? '' : ` — ${r.topic}`}</span>
                      <span className={`text-[11px] font-semibold px-2 py-0.5 rounded-full border ${STATUS_TINT[r.status] || ''}`}>
                        {r.status === 'PendingReview' ? 'Pending' : r.status}
                      </span>
                      {r.kind === 'slides' && !r.isNote && (
                        <input type="checkbox" title="Include in the exported .pptx" checked={picked.has(r.id)} onChange={() => togglePick(r.id)} />
                      )}
                      <a href={r.isNote ? `/lecture-notes/${courseId}/${r.id}` : `/content/${courseId}/${r.id}`} target="_blank" rel="noreferrer" className="text-xs text-primary hover:underline">View</a>
                      {r.status !== 'Approved' && <button className="text-xs font-semibold text-emerald-600 hover:underline" onClick={() => decideRow(r, true)}>Approve</button>}
                      {r.status === 'PendingReview' && <button className="text-xs font-semibold text-rose-500 hover:underline" onClick={() => decideRow(r, false)}>Reject</button>}
                    </li>
                  ))}
                </ul>
              </div>
            );
          })}
        </div>
      )}

      {notes.length === 0 && (
        <p className="text-sm text-text-secondary">
          {canManage ? 'No lecture notes yet. They appear here after the daily run (or "Run now").' : 'No lecture notes have been published yet.'}
        </p>
      )}

    </div>
  );
};

export default LectureNotes;
