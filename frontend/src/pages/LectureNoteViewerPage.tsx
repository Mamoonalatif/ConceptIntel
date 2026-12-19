// LectureNoteViewerPage: full-page view of one lecture note at /lecture-notes/:courseId/:noteId, so it can be opened in its own tab.
// Teachers can approve, reject, edit, download as Word, print and delete it from here.
import React, { useEffect, useState } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { ArrowLeft, Download, Printer, Check, X, Pencil, Trash2, Save } from 'lucide-react';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';
import { apiErrorMessage } from '../lib/apiError';

interface NoteContent {
  key_points: string[]; clo_codes: string[]; questions: string[];
  activity: { title: string; description: string; duration_minutes: number };
}
interface Note { id: number; topic_name: string; week_label?: string | null; title: string; status: string; content: NoteContent }

const LectureNoteViewerPage: React.FC = () => {
  const { courseId, noteId } = useParams<{ courseId: string; noteId: string }>();
  const navigate = useNavigate();
  const { user } = useAuth();
  const canManage = user?.role === 'teacher' || user?.role === 'admin';
  const base = `/automation/course/${courseId}/lecture-notes/${noteId}`;
  const [note, setNote] = useState<Note | null>(null);
  const [error, setError] = useState('');
  const [draft, setDraft] = useState<{ title: string; content: NoteContent } | null>(null);

  useEffect(() => {
    api.get<Note>(base).then((r) => setNote(r.data)).catch((e) => setError(apiErrorMessage(e, 'Could not load these lecture notes.')));
  }, [base]);

  const act = async (fn: () => Promise<unknown>, fallback: string) => {
    setError('');
    try { await fn(); } catch (e) { setError(apiErrorMessage(e, fallback)); }
  };
  const review = (approve: boolean) => act(async () => {
    await api.post(`${base}/review`, { approve });
    setNote((await api.get<Note>(base)).data);
  }, 'Could not update the notes.');
  const remove = () => {
    if (!window.confirm('Delete these lecture notes? This cannot be undone.')) return;
    return act(async () => {
      await api.delete(base);
      if (window.history.length > 1) navigate(-1); else window.close();
    }, 'Could not delete.');
  };
  const word = () => act(async () => {
    const r = await api.get(`${base}/docx`, { responseType: 'blob' });
    const url = URL.createObjectURL(r.data);
    const a = document.createElement('a');
    a.href = url; a.download = `${note?.title || 'Lecture notes'}.docx`; a.click();
    URL.revokeObjectURL(url);
  }, 'Download failed.');
  const save = () => {
    if (!draft) return;
    const lines = (xs: string[]) => xs.map((x) => x.trim()).filter(Boolean);
    return act(async () => {
      await api.patch(base, { title: draft.title, content: { ...draft.content, key_points: lines(draft.content.key_points), questions: lines(draft.content.questions) } });
      setNote((await api.get<Note>(base)).data);
      setDraft(null);
    }, 'Could not save your edits (need at least one key point and question).');
  };

  if (!note) return <div className="p-8 text-sm text-text-secondary">{error ? <span className="text-rose-600">{error}</span> : 'Loading…'}</div>;
  const c = draft ? draft.content : note.content;
  const upd = (patch: Partial<NoteContent>) => draft && setDraft({ ...draft, content: { ...draft.content, ...patch } });

  return (
    <div className="max-w-3xl mx-auto p-6 space-y-5">
      <div className="flex flex-wrap items-center gap-2 print:hidden">
        <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => (window.history.length > 1 ? navigate(-1) : window.close())}><ArrowLeft className="w-3.5 h-3.5" /> Back</button>
        <span className="flex-1" />
        {draft ? (
          <>
            <button className="btn-primary text-xs px-3 py-1.5" onClick={save}><Save className="w-3.5 h-3.5" /> Save</button>
            <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => setDraft(null)}>Cancel</button>
          </>
        ) : (
          <>
            {canManage && note.status !== 'Approved' && <button className="btn-primary text-xs px-3 py-1.5" onClick={() => review(true)}><Check className="w-3.5 h-3.5" /> Approve</button>}
            {canManage && note.status === 'PendingReview' && <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => review(false)}><X className="w-3.5 h-3.5" /> Reject</button>}
            {canManage && <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => setDraft({ title: note.title, content: structuredClone(note.content) })}><Pencil className="w-3.5 h-3.5" /> Edit</button>}
            <button className="btn-ghost text-xs px-3 py-1.5" onClick={word}><Download className="w-3.5 h-3.5" /> Word</button>
            <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => window.print()}><Printer className="w-3.5 h-3.5" /> Print / PDF</button>
            {canManage && <button className="btn-ghost text-xs px-3 py-1.5 text-rose-600" onClick={remove}><Trash2 className="w-3.5 h-3.5" /> Delete</button>}
          </>
        )}
      </div>
      {error && <p className="text-xs text-rose-600">{error}</p>}
      <header>
        {draft
          ? <input className="input w-full text-lg font-semibold" value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} />
          : <h1 className="text-2xl font-bold text-text-primary">{note.title}</h1>}
        <p className="text-sm text-text-secondary">{note.week_label ? `${note.week_label} · ` : ''}{note.status === 'PendingReview' ? 'Pending review' : note.status}</p>
      </header>
      <section>
        <h2 className="font-semibold mb-1">Key points{draft ? ' (one per line)' : ''}</h2>
        {draft
          ? <textarea className="input w-full" rows={8} value={c.key_points.join('\n')} onChange={(e) => upd({ key_points: e.target.value.split('\n') })} />
          : <ul className="list-disc pl-5 space-y-1 text-sm">{c.key_points.map((p, i) => <li key={i}>{p}</li>)}</ul>}
      </section>
      <section><h2 className="font-semibold mb-1">Course learning outcomes covered</h2><p className="text-sm">{c.clo_codes.length ? c.clo_codes.join(', ') : 'None specified'}</p></section>
      <section>
        <h2 className="font-semibold mb-1">In-class activity ({c.activity.duration_minutes} min)</h2>
        {draft ? (
          <div className="space-y-1">
            <input className="input w-full" value={c.activity.title} onChange={(e) => upd({ activity: { ...c.activity, title: e.target.value } })} />
            <textarea className="input w-full" rows={4} value={c.activity.description} onChange={(e) => upd({ activity: { ...c.activity, description: e.target.value } })} />
          </div>
        ) : (
          <>
            <p className="text-sm font-medium">{c.activity.title}</p>
            <p className="text-sm whitespace-pre-line">{c.activity.description}</p>
          </>
        )}
      </section>
      <section>
        <h2 className="font-semibold mb-1">Questions to ask students{draft ? ' (one per line)' : ''}</h2>
        {draft
          ? <textarea className="input w-full" rows={9} value={c.questions.join('\n')} onChange={(e) => upd({ questions: e.target.value.split('\n') })} />
          : <ol className="list-decimal pl-5 space-y-1 text-sm">{c.questions.map((q, i) => <li key={i}>{q}</li>)}</ol>}
      </section>
    </div>
  );
};

export default LectureNoteViewerPage;
