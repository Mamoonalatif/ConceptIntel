// Purpose: lecture notes + auto-prep settings for a course (teacher automation pipeline).
// Teachers: toggle/configure the daily auto-generation, run it now, then review/edit/approve notes and export
// them as Word or print/PDF. Students: approved notes only, read-only, with the same exports.
import React, { useCallback, useEffect, useState } from 'react';
import { Check, Download, Pencil, Play, Printer, Save, Trash2, X } from 'lucide-react';
import api, { contentGenerationService } from '../../services/api';
import type { GeneratedContentItem } from '../../services/api';
import { apiErrorMessage } from '../../lib/apiError';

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
interface PlanDay { key: string; heading: string; weekLabel: string; order: number; topics: string[]; rows: PlanRow[] }
interface ApiDay { key: string; heading: string; week_label: string; day: number; topics: string[] }
const KIND_ORDER = ['note', 'slides', 'study_guide', 'flashcard', 'mcq', 'quiz', 'assignment'];

const TYPE_LABELS: Record<string, string> = { study_guide: 'Study guide', quiz: 'Quiz', lecture_notes: 'Lecture notes', slides: 'Slides', flashcard: 'Flashcards' };
const STATUS_TINT: Record<string, string> = {
  Approved: 'text-emerald-600 bg-emerald-50 border-emerald-200',
  PendingReview: 'text-amber-600 bg-amber-50 border-amber-200',
  Rejected: 'text-rose-600 bg-rose-50 border-rose-200',
};

const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

// Opens a clean print view (Save as PDF from the browser's print dialog).
const printNote = (n: Note) => {
  const w = window.open('', '_blank');
  if (!w) return;
  const c = n.content;
  w.document.write(`<html><head><title>${esc(n.title)}</title><style>
    body{font-family:Calibri,Arial,sans-serif;max-width:760px;margin:32px auto;line-height:1.5;color:#111}
    h1{font-size:24px}h2{font-size:16px;margin-top:22px;border-bottom:1px solid #ccc;padding-bottom:3px}
  </style></head><body><h1>${esc(n.title)}</h1><p>${esc(n.week_label || '')}</p>
  <h2>Key points</h2><ul>${c.key_points.map((p) => `<li>${esc(p)}</li>`).join('')}</ul>
  <h2>Course learning outcomes covered</h2><p>${c.clo_codes.length ? esc(c.clo_codes.join(', ')) : 'None specified.'}</p>
  <h2>Suggested in-class activity</h2><p><b>${esc(c.activity.title)}</b> (${c.activity.duration_minutes} min)</p><p>${esc(c.activity.description)}</p>
  <h2>Questions to ask students</h2><ol>${c.questions.map((q) => `<li>${esc(q)}</li>`).join('')}</ol>
  </body></html>`);
  w.document.close();
  w.focus();
  w.print();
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
  // Slide decks ticked for export (by item id); a day with none ticked exports all of its decks.
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const togglePick = (id: number) => setPicked((p) => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const [editing, setEditing] = useState<number | null>(null);
  const [draft, setDraft] = useState<{ title: string; content: NoteContent } | null>(null);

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

  const review = async (id: number, approve: boolean) => {
    try { await api.post(`${base}/lecture-notes/${id}/review`, { approve }); await load(); }
    catch (e) { setError(apiErrorMessage(e, 'Could not update the notes.')); }
  };

  const remove = async (id: number) => {
    if (!window.confirm('Delete these lecture notes?')) return;
    try { await api.delete(`${base}/lecture-notes/${id}`); await load(); }
    catch (e) { setError(apiErrorMessage(e, 'Could not delete.')); }
  };

  const downloadDocx = async (n: Note) => {
    try {
      const r = await api.get(`${base}/lecture-notes/${n.id}/docx`, { responseType: 'blob' });
      const url = URL.createObjectURL(r.data);
      const a = document.createElement('a');
      a.href = url; a.download = `${n.title}.docx`; a.click();
      URL.revokeObjectURL(url);
    } catch (e) { setError(apiErrorMessage(e, 'Download failed.')); }
  };

  const startEdit = (n: Note) => { setEditing(n.id); setDraft({ title: n.title, content: structuredClone(n.content) }); };
  const saveEdit = async () => {
    if (!draft || editing == null) return;
    const lines = (xs: string[]) => xs.map((x) => x.trim()).filter(Boolean);
    const content = { ...draft.content, key_points: lines(draft.content.key_points), questions: lines(draft.content.questions) };
    try {
      await api.patch(`${base}/lecture-notes/${editing}`, { title: draft.title, content });
      setEditing(null); setDraft(null); await load();
    } catch (e) { setError(apiErrorMessage(e, 'Could not save your edits (need at least one key point and question).')); }
  };

  // ── Day-by-day plan: everything prepared for one topic in one box, approved in one click ──
  // The days come from the schedule (computed on the server, in teaching order); every generated item is dropped into the day
  // its topic belongs to, and listed in that day's topic order.
  const days: PlanDay[] = (() => {
    const out: PlanDay[] = apiDays.map((d, i) => ({ key: d.key, heading: d.heading, weekLabel: d.week_label, order: i, topics: d.topics, rows: [] }));
    const byTopic = new Map<string, PlanDay>();
    const byHeading = new Map<string, PlanDay>();
    out.forEach((d) => { byHeading.set(d.heading.toLowerCase(), d); d.topics.forEach((t) => byTopic.set(t.toLowerCase(), d)); });
    let other: PlanDay | null = null;
    const place = (topic: string) => {
      const hit = byHeading.get(topic.trim().toLowerCase()) || byTopic.get(topic.trim().toLowerCase());
      if (hit) return hit;
      if (!other) { other = { key: 'other', heading: 'Not in the schedule', weekLabel: '', order: 9999, topics: [], rows: [] }; out.push(other); }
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
    out.forEach((d) => d.rows.sort((x, y) => x.sort - y.sort));
    return out.filter((d) => d.rows.length > 0).sort((x, y) => x.order - y.order);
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
      await api.post(`${base}/merge-day`, { heading: d.heading, week_label: d.weekLabel, topics: d.topics, decks: decks[d.key] || 1, max_minutes: 60 });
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
  const approveDay = (d: PlanDay) => d.rows.filter((r) => r.status !== 'Approved').forEach((r) => decideRow(r, true));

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
                Last run {new Date(settings.last_run_at).toLocaleString()}
                {settings.last_run_summary?.errors?.length ? ` · ${settings.last_run_summary.errors.length} failed` : ''}
              </span>
            )}
          </div>
        </div>
      )}

      {canManage && days.length > 0 && (
        <div className="space-y-3">
          <div>
            <h3 className="font-semibold text-text-primary">Day by day</h3>
            <p className="text-xs text-text-secondary">
              The schedule's topics are split into your lectures per week (Day 1, Day 2, and so on, in order). Approve a whole day at once, or item by item. This only manages what is already made.
            </p>
          </div>
          {days.map((d) => {
            const waiting = d.rows.filter((r) => r.status !== 'Approved').length;
            return (
              <div key={d.key} className="card p-4">
                <div className="flex items-start justify-between gap-3 flex-wrap">
                  <div>
                    <p className="font-semibold text-text-primary">{d.heading}</p>
                    <p className="text-xs text-text-secondary">
                      {d.topics.length} topic{d.topics.length === 1 ? '' : 's'} · {d.rows.length} item{d.rows.length === 1 ? '' : 's'}
                    </p>
                  </div>
                  {waiting > 0
                    ? <button className="btn-primary text-xs px-3 py-1.5" onClick={() => approveDay(d)}><Check className="w-3.5 h-3.5" /> Approve all ({waiting})</button>
                    : <span className="text-xs font-semibold text-emerald-600">All approved</span>}
                </div>
                {d.key !== 'other' && (
                  <div className="mt-2 flex flex-wrap items-center gap-3 text-xs text-text-secondary">
                    <label className="flex items-center gap-1.5">Merge slides into
                      <input type="number" min={1} max={10} className="input py-0.5 w-14" value={decks[d.key] || 1}
                        onChange={(e) => setDecks({ ...decks, [d.key]: Math.max(1, Math.min(10, Number(e.target.value) || 1)) })} />
                      deck(s)
                    </label>
                    <button className="btn-ghost text-xs px-3 py-1" disabled={merging === d.key} onClick={() => mergeDay(d)}>
                      {merging === d.key ? 'Merging…' : 'Merge this day'}
                    </button>
                    {d.rows.some((r) => r.kind === 'slides') && (
                      <button className="btn-ghost text-xs px-3 py-1" onClick={() => exportDay(d)}>
                        <Download className="w-3.5 h-3.5" /> Export slides (.pptx)
                      </button>
                    )}
                    <span className="text-text-muted">Slides are joined unchanged in topic order; notes are joined into one lecture that fits 60 minutes.</span>
                  </div>
                )}
                <ul className="mt-3 divide-y divide-border">
                  {d.rows.map((r) => (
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

      {notes.map((n) => {
        const isEditing = editing === n.id && draft;
        const c = isEditing ? draft!.content : n.content;
        return (
          <div key={n.id} className="card p-4 space-y-3">
            <div className="flex items-start justify-between gap-3 flex-wrap">
              <div className="min-w-0">
                {isEditing
                  ? <input className="input font-semibold" value={draft!.title} onChange={(e) => setDraft({ ...draft!, title: e.target.value })} />
                  : <h3 className="font-semibold text-text-primary">{n.title}</h3>}
                <p className="text-xs text-text-secondary">
                  {n.week_label ? `${n.week_label} · ` : ''}{n.grounded_excerpts > 0 ? `grounded in ${n.grounded_excerpts} excerpts` : 'ungrounded'}
                  {n.generated_by_ai ? ' · AI draft' : ' · edited'}
                </p>
              </div>
              <span className={`text-xs font-semibold px-2 py-0.5 rounded-full border ${STATUS_TINT[n.status] || ''}`}>
                {n.status === 'PendingReview' ? 'Pending review' : n.status}
              </span>
            </div>

            <div className="grid md:grid-cols-2 gap-4 text-sm">
              <div>
                <h4 className="font-semibold mb-1">Key points</h4>
                {isEditing
                  ? <textarea className="input w-full" rows={6} value={c.key_points.join('\n')}
                      onChange={(e) => setDraft({ ...draft!, content: { ...c, key_points: e.target.value.split('\n') } })} />
                  : <ul className="list-disc pl-5 space-y-0.5">{c.key_points.map((p, i) => <li key={i}>{p}</li>)}</ul>}
                <h4 className="font-semibold mt-3 mb-1">CLOs covered</h4>
                <p>{c.clo_codes.length ? c.clo_codes.join(', ') : 'None specified'}</p>
              </div>
              <div>
                <h4 className="font-semibold mb-1">In-class activity</h4>
                {isEditing ? (
                  <div className="space-y-1">
                    <input className="input w-full" value={c.activity.title}
                      onChange={(e) => setDraft({ ...draft!, content: { ...c, activity: { ...c.activity, title: e.target.value } } })} />
                    <textarea className="input w-full" rows={3} value={c.activity.description}
                      onChange={(e) => setDraft({ ...draft!, content: { ...c, activity: { ...c.activity, description: e.target.value } } })} />
                  </div>
                ) : (
                  <p><b>{c.activity.title}</b> ({c.activity.duration_minutes} min) – {c.activity.description}</p>
                )}
                <h4 className="font-semibold mt-3 mb-1">Questions to ask students</h4>
                {isEditing
                  ? <textarea className="input w-full" rows={7} value={c.questions.join('\n')}
                      onChange={(e) => setDraft({ ...draft!, content: { ...c, questions: e.target.value.split('\n') } })} />
                  : <ol className="list-decimal pl-5 space-y-0.5">{c.questions.map((q, i) => <li key={i}>{q}</li>)}</ol>}
              </div>
            </div>

            <div className="flex flex-wrap gap-2 pt-1">
              {isEditing ? (
                <>
                  <button className="btn-primary text-xs px-3 py-1.5" onClick={saveEdit}><Save className="w-3.5 h-3.5" /> Save</button>
                  <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => { setEditing(null); setDraft(null); }}>Cancel</button>
                </>
              ) : (
                <>
                  {canManage && n.status !== 'Approved' && (
                    <button className="btn-primary text-xs px-3 py-1.5" onClick={() => review(n.id, true)}><Check className="w-3.5 h-3.5" /> Approve</button>
                  )}
                  {canManage && n.status === 'PendingReview' && (
                    <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => review(n.id, false)}><X className="w-3.5 h-3.5" /> Reject</button>
                  )}
                  {canManage && <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => startEdit(n)}><Pencil className="w-3.5 h-3.5" /> Edit</button>}
                  <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => downloadDocx(n)}><Download className="w-3.5 h-3.5" /> Word</button>
                  <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => printNote(n)}><Printer className="w-3.5 h-3.5" /> Print / PDF</button>
                  {canManage && <button className="btn-ghost text-xs px-3 py-1.5 text-rose-600" onClick={() => remove(n.id)}><Trash2 className="w-3.5 h-3.5" /> Delete</button>}
                </>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
};

export default LectureNotes;
