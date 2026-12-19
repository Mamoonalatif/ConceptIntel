// VivaPanel: the teacher's oral-check tools for one submission, shown under the grade. It can draft questions to ask the
// student about their own work (one AI call, only on click), search the web for copied sentences (free, few queries),
// and records the viva marks, notes and whether it has been held. Saved marks are blended into the grade by the weight you choose.
import React, { useEffect, useState } from 'react';
import { Globe, MessageCircleQuestion, RefreshCw, Save, CheckCircle2 } from 'lucide-react';
import { assignmentService, type SubmissionItem } from '../services/assignments';
import { apiErrorMessage } from '../lib/apiError';

export const VivaPanel: React.FC<{ courseId: number; assignmentId: number; sub: SubmissionItem; onUpdated: (s: SubmissionItem) => void }> = ({ courseId, assignmentId, sub, onUpdated }) => {
  const viva = sub.viva || {};
  const web = sub.similarity?.web;
  const [busy, setBusy] = useState<'web' | 'questions' | 'save' | ''>('');
  const [error, setError] = useState('');
  const [open, setOpen] = useState(false);
  const [marks, setMarks] = useState('');
  const [max, setMax] = useState('10');
  const [notes, setNotes] = useState('');
  const [weight, setWeight] = useState('20');

  useEffect(() => {
    setMarks(viva.marks != null ? String(viva.marks) : '');
    setMax(viva.max_marks != null ? String(viva.max_marks) : '10');
    setNotes(viva.notes || '');
    setWeight(viva.weight != null ? String(viva.weight) : '20');
  }, [sub.id, viva.marks, viva.max_marks, viva.notes, viva.weight]);

  const run = async (kind: 'web' | 'questions' | 'save', fn: () => Promise<SubmissionItem>) => {
    setBusy(kind); setError('');
    try { onUpdated(await fn()); } catch (e) { setError(apiErrorMessage(e, 'That did not work.')); } finally { setBusy(''); }
  };

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-3">
        <button onClick={() => setOpen(!open)} className="flex items-center gap-1 text-[12px] font-semibold text-secondary hover:underline">
          <MessageCircleQuestion className="w-3.5 h-3.5" /> Viva
          {viva.marks != null && <span className="ml-1 font-bold text-text-primary">· {viva.marks}/{viva.max_marks ?? 10}</span>}
          {viva.held && viva.marks == null && <span className="ml-1 text-emerald-600">· held</span>}
        </button>
        <button onClick={() => run('web', () => assignmentService.webCheck(courseId, assignmentId, sub.id))} disabled={busy !== ''}
          className="flex items-center gap-1 text-[12px] font-semibold text-secondary hover:underline disabled:opacity-50" title="Free web search for a few sentences of this answer">
          {busy === 'web' ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Globe className="w-3.5 h-3.5" />} Check the web
        </button>
      </div>
      {error && <p className="text-[11px] text-rose-500">{error}</p>}
      {web && (
        <div className="text-[11px]">
          {web.matches.length === 0 ? (
            <p className="text-emerald-600 dark:text-emerald-400">Web check: nothing found online ({web.searched} sentence{web.searched === 1 ? '' : 's'} searched){web.note ? ` · ${web.note}` : ''}</p>
          ) : (
            <div className={web.level === 'high' ? 'text-rose-600 dark:text-rose-400' : 'text-amber-600 dark:text-amber-400'}>
              <p className="font-bold">Web check: {web.matches.length} of {web.searched} sentences found online</p>
              {web.matches.map((m, i) => (
                <p key={i} className="pl-3 truncate" title={m.sentence}>“{m.sentence.slice(0, 70)}…” — <a href={m.url} target="_blank" rel="noreferrer" className="underline">{m.title || m.url}</a></p>
              ))}
            </div>
          )}
        </div>
      )}
      {open && (
        <div className="bg-surface border border-border rounded-lg p-3 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <p className="text-[12px] font-bold text-text-primary">Questions to ask {sub.student_name || 'the student'}</p>
            <button onClick={() => run('questions', () => assignmentService.vivaQuestions(courseId, assignmentId, sub.id))} disabled={busy !== ''}
              className="btn-secondary text-[11px] disabled:opacity-60" title="One AI call">
              {busy === 'questions' ? <RefreshCw className="w-3 h-3 animate-spin" /> : <MessageCircleQuestion className="w-3 h-3" />}
              {viva.questions?.length ? 'Write new questions' : 'Write viva questions'}
            </button>
          </div>
          {viva.questions?.length ? (
            <ol className="list-decimal pl-5 space-y-1.5 text-[12px] text-text-secondary">
              {viva.questions.map((q, i) => (
                <li key={i}><span className="font-semibold text-text-primary">{q.question}</span>
                  {q.listen_for ? <span className="block text-[11px] text-text-muted">Listen for: {q.listen_for}</span> : null}</li>
              ))}
            </ol>
          ) : <p className="text-[11px] text-text-muted">No questions yet. They are written from this student's own answer, so only the author can answer them well.</p>}
          <div className="grid grid-cols-[auto_auto_1fr] gap-2 items-end">
            <label className="text-[11px] text-text-muted">Marks
              <input className="input-light text-xs w-20 block" type="number" min={0} value={marks} onChange={(e) => setMarks(e.target.value)} />
            </label>
            <label className="text-[11px] text-text-muted">Out of
              <input className="input-light text-xs w-20 block" type="number" min={1} value={max} onChange={(e) => setMax(e.target.value)} />
            </label>
            <label className="text-[11px] text-text-muted">Notes
              <input className="input-light text-xs w-full block" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="How did the student explain their work?" />
            </label>
          </div>
          <div className="flex flex-wrap items-end gap-3">
            <label className="text-[11px] text-text-muted">Counts for % of final grade
              <input className="input-light text-xs w-20 block" type="number" min={0} max={100} value={weight} onChange={(e) => setWeight(e.target.value)} />
            </label>
            <p className="text-[11px] text-text-muted flex-1 min-w-[200px]">
              {viva.counted && viva.written_grade != null
                ? `Final grade ${Math.round((sub.grade ?? 0) * 10) / 10} (shown to the student and in reports). Written work alone was ${Math.round(viva.written_grade * 10) / 10}. `
                : 'Not in the grade yet. '}
              Saving blends it in; 0 keeps the grade as it is (needs the grade approved first).
            </p>
          </div>
          <div className="flex items-center justify-between gap-2">
            <label className="flex items-center gap-1.5 text-[12px] text-text-secondary">
              <input type="checkbox" checked={!!viva.held} disabled={busy !== ''}
                onChange={(e) => run('save', () => assignmentService.saveViva(courseId, assignmentId, sub.id, { held: e.target.checked }))} /> Viva held
            </label>
            <button disabled={busy !== '' || marks === ''} className="btn-primary text-[11px] disabled:opacity-60"
              onClick={() => run('save', () => assignmentService.saveViva(courseId, assignmentId, sub.id,
                { marks: Number(marks), max_marks: Number(max) || 10, notes, held: true, weight: Number(weight) || 0 }))}>
              {busy === 'save' ? <RefreshCw className="w-3 h-3 animate-spin" /> : <Save className="w-3 h-3" />} Save marks
            </button>
          </div>
          {viva.held_at && <p className="text-[11px] text-emerald-600 flex items-center gap-1"><CheckCircle2 className="w-3 h-3" /> Held {new Date(viva.held_at.endsWith('Z') ? viva.held_at : viva.held_at + 'Z').toLocaleString()}</p>}
        </div>
      )}
    </div>
  );
};
