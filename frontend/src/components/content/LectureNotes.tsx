// Purpose: lecture notes + auto-prep settings for a course (teacher automation pipeline).
// Teachers: toggle/configure the daily auto-generation, run it now, then review/edit/approve notes and export
// them as Word or print/PDF. Students: approved notes only, read-only, with the same exports.
import React, { useCallback, useEffect, useState } from 'react';
import { Check, Download, Pencil, Play, Printer, Save, Trash2, X } from 'lucide-react';
import api from '../../services/api';
import { apiErrorMessage } from '../../lib/apiError';

interface Activity { title: string; description: string; duration_minutes: number }
interface NoteContent { key_points: string[]; clo_codes: string[]; activity: Activity; questions: string[] }
interface Note {
  id: number; course_id: number; topic_name: string; week_label?: string | null; title: string;
  content: NoteContent; status: string; grounded_excerpts: number; generated_by_ai: boolean;
}
interface Settings {
  auto_generate: boolean; content_types: string[]; days_ahead: number;
  last_run_at?: string | null; last_run_summary?: { created?: unknown[]; errors?: string[]; quota_exhausted?: boolean } | null;
}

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
    } catch (e) {
      setError(apiErrorMessage(e, 'Could not load lecture notes.'));
    } finally {
      setLoading(false);
    }
  }, [base, canManage]);

  useEffect(() => { load(); }, [load]);

  // Shows the change at once, tells the server in the background, and puts it back (with an error) only if the server refuses.
  const saveSettings = async (patch: Partial<Settings>) => {
    setError('');
    const before = settings;
    setSettings((cur) => (cur ? { ...cur, ...patch } : cur));
    try {
      await api.put<Settings>(`${base}/settings`, patch);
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
