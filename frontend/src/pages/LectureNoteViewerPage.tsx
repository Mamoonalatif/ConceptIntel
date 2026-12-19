// LectureNoteViewerPage: full-page view of one lecture note at /lecture-notes/:courseId/:noteId, so it can be opened in its own tab.
import React, { useEffect, useState } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { ArrowLeft, Download, Printer } from 'lucide-react';
import api from '../services/api';
import { apiErrorMessage } from '../lib/apiError';

interface NoteContent {
  key_points: string[]; clo_codes: string[]; questions: string[];
  activity: { title: string; description: string; duration_minutes: number };
}
interface Note { id: number; topic_name: string; week_label?: string | null; title: string; status: string; content: NoteContent }

const LectureNoteViewerPage: React.FC = () => {
  const { courseId, noteId } = useParams<{ courseId: string; noteId: string }>();
  const navigate = useNavigate();
  const [note, setNote] = useState<Note | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    api.get<Note>(`/automation/course/${courseId}/lecture-notes/${noteId}`)
      .then((r) => setNote(r.data))
      .catch((e) => setError(apiErrorMessage(e, 'Could not load these lecture notes.')));
  }, [courseId, noteId]);

  const word = async () => {
    try {
      const r = await api.get(`/automation/course/${courseId}/lecture-notes/${noteId}/docx`, { responseType: 'blob' });
      const url = URL.createObjectURL(r.data);
      const a = document.createElement('a');
      a.href = url; a.download = `${note?.title || 'Lecture notes'}.docx`; a.click();
      URL.revokeObjectURL(url);
    } catch (e) { setError(apiErrorMessage(e, 'Download failed.')); }
  };

  if (error) return <div className="p-8 text-sm text-rose-600">{error}</div>;
  if (!note) return <div className="p-8 text-sm text-text-secondary">Loading…</div>;
  const c = note.content;
  return (
    <div className="max-w-3xl mx-auto p-6 space-y-5">
      <div className="flex items-center gap-2 print:hidden">
        <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => (window.history.length > 1 ? navigate(-1) : window.close())}><ArrowLeft className="w-3.5 h-3.5" /> Back</button>
        <span className="flex-1" />
        <button className="btn-ghost text-xs px-3 py-1.5" onClick={word}><Download className="w-3.5 h-3.5" /> Word</button>
        <button className="btn-ghost text-xs px-3 py-1.5" onClick={() => window.print()}><Printer className="w-3.5 h-3.5" /> Print / PDF</button>
      </div>
      <header>
        <h1 className="text-2xl font-bold text-text-primary">{note.title}</h1>
        <p className="text-sm text-text-secondary">{note.week_label ? `${note.week_label} · ` : ''}{note.status === 'PendingReview' ? 'Pending review' : note.status}</p>
      </header>
      <section><h2 className="font-semibold mb-1">Key points</h2><ul className="list-disc pl-5 space-y-1 text-sm">{c.key_points.map((p, i) => <li key={i}>{p}</li>)}</ul></section>
      <section><h2 className="font-semibold mb-1">Course learning outcomes covered</h2><p className="text-sm">{c.clo_codes.length ? c.clo_codes.join(', ') : 'None specified'}</p></section>
      <section>
        <h2 className="font-semibold mb-1">In-class activity ({c.activity.duration_minutes} min)</h2>
        <p className="text-sm font-medium">{c.activity.title}</p>
        <p className="text-sm whitespace-pre-line">{c.activity.description}</p>
      </section>
      <section><h2 className="font-semibold mb-1">Questions to ask students</h2><ol className="list-decimal pl-5 space-y-1 text-sm">{c.questions.map((q, i) => <li key={i}>{q}</li>)}</ol></section>
    </div>
  );
};

export default LectureNoteViewerPage;
