// CourseSchedule: week-by-week course outline page. Students see the published schedule;
// teachers can also generate one from the course outline, edit sessions and save/publish.
import React, { useEffect, useState } from 'react';
import { useParams, useNavigate } from 'react-router-dom';

import { useAuth } from '../context/AuthContext';
import { scheduleService, courseService, type ScheduleSessionItem, type CourseSchedule as CourseScheduleData } from '../services/api';
import { FoxSpinner } from '../components/FoxSpinner';
import { apiErrorMessage } from '../lib/apiError';
import {
  ArrowLeft, Sparkles, RefreshCw, Save, Plus, Trash2, CheckCircle2, AlertCircle, Pencil, X, CalendarDays, ListChecks, ChevronDown, ChevronUp,
} from 'lucide-react';

// Course schedule/outline preview - a lightweight, teacher-editable week-by-week
// breakdown of topics, shown to students and teachers ahead of the full concept
// graph. No coordinator-approval gate: a teacher's generate/edit action applies
// straight to the live schedule, visible to students immediately.
const emptySession = (): ScheduleSessionItem => ({ week_label: '', title: '', topics: [] });

/** Page component (route param :courseId): viewer for everyone, editor for teachers. */
const CourseSchedule: React.FC = () => {
  const { courseId } = useParams<{ courseId: string }>();
  const idNum = Number(courseId);
  const navigate = useNavigate();
  const { user } = useAuth();

  const isTeacher = user?.role === 'teacher';

  const [courseName, setCourseName] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const [schedule, setSchedule] = useState<CourseScheduleData | null>(null);

  // Teacher's editor, seeded from the current live sessions.
  const [draft, setDraft] = useState<ScheduleSessionItem[]>([]);
  // The editor stays closed until the teacher asks for it; the schedule itself is always shown.
  const [editing, setEditing] = useState(false);
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const [generating, setGenerating] = useState(false);
  const [saving, setSaving] = useState(false);

  // Loads the course name and its published schedule (none yet is a normal case);
  // seeds the teacher's editable draft from the live sessions.
  const load = async () => {
    setLoading(true);
    setError('');
    try {
      const courseData = await courseService.getDetails(idNum);
      setCourseName(courseData.name);

      try {
        const data = await scheduleService.getApproved(idNum);
        setSchedule(data);
        if (isTeacher) setDraft(data.sessions ?? []);
      } catch {
        setSchedule(null);
      }
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not load this course.'));
    } finally {
      setLoading(false);
    }
  };

  // Reload whenever the course id in the URL changes.
  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idNum]);

  // Auto-dismiss the success banner after 4 seconds.
  useEffect(() => {
    if (success) { const t = setTimeout(() => setSuccess(''), 4000); return () => clearTimeout(t); }
  }, [success]);

  // Asks the backend (AI) to build a schedule from the course outline; it is published immediately.
  const handleGenerate = async () => {
    if (schedule?.sessions?.length && !window.confirm('This replaces the current schedule with a new one built from the course outline. Continue?')) return;
    setGenerating(true);
    setError('');
    try {
      const data = await scheduleService.generate(idNum);
      setSchedule(data);
      setDraft(data.sessions ?? []);
      setSuccess('Schedule generated from your course outline and published.');
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not generate a schedule from the course outline.'));
    } finally {
      setGenerating(false);
    }
  };

  // Saves the teacher's edited draft as the live schedule.
  const handleSave = async () => {
    setSaving(true);
    setError('');
    try {
      const data = await scheduleService.update(idNum, draft);
      setSchedule(data);
      setSuccess('Schedule saved and published.');
      setEditing(false);
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not save this schedule.'));
    } finally {
      setSaving(false);
    }
  };

  // Draft editing helpers: patch one session's fields.
  const updateDraftSession = (index: number, patch: Partial<ScheduleSessionItem>) => {
    setDraft((prev) => prev.map((s, i) => (i === index ? { ...s, ...patch } : s)));
  };

  // Converts the comma-separated topics text box into a clean string array.
  const updateDraftTopics = (index: number, topicsText: string) => {
    updateDraftSession(index, { topics: topicsText.split(',').map((t) => t.trim()).filter(Boolean) });
  };

  // Append a blank session / delete a session by index.
  const addSession = () => setDraft((prev) => [...prev, emptySession()]);
  const removeSession = (index: number) => setDraft((prev) => prev.filter((_, i) => i !== index));
  // Swap a session with its neighbour (dir -1 = up, 1 = down); no-op at the ends.
  const moveSession = (index: number, dir: -1 | 1) => {
    setDraft((prev) => {
      const next = [...prev];
      const swap = index + dir;
      if (swap < 0 || swap >= next.length) return prev;
      [next[index], next[swap]] = [next[swap], next[index]];
      return next;
    });
  };

  if (loading) {
    return (
      <div className="h-screen flex items-center justify-center bg-background">
        <FoxSpinner />
      </div>
    );
  }

  const sessions = schedule?.sessions ?? [];
  const topicCount = sessions.reduce((n, s) => n + s.topics.length, 0);
  const TOPICS_SHOWN = 10;
  const toggleExpanded = (i: number) => setExpanded((p) => { const n = new Set(p); n.has(i) ? n.delete(i) : n.add(i); return n; });
  const startEditing = () => { setDraft(sessions.map((s) => ({ ...s, topics: [...s.topics] }))); setEditing(true); };

  const scheduleCards = (
    sessions.length === 0 ? (
      <div className="bg-surface border border-dashed border-border rounded-2xl p-10 text-center">
        <CalendarDays className="w-8 h-8 text-text-muted mx-auto mb-2" />
        <p className="text-sm text-text-secondary">No schedule yet.</p>
        {isTeacher && <p className="text-xs text-text-muted mt-1">Use “Generate from outline” or “Edit schedule” to add one.</p>}
      </div>
    ) : (
      <div className={`grid gap-3 ${editing ? 'grid-cols-1' : 'md:grid-cols-2 xl:grid-cols-3'}`}>
        {sessions.map((s, i) => {
          const open = expanded.has(i);
          const shown = open ? s.topics : s.topics.slice(0, TOPICS_SHOWN);
          return (
            <div key={i} className="bg-surface border border-border rounded-2xl p-4 shadow-soft flex flex-col">
              <div className="flex items-start gap-3">
                <span className="w-9 h-9 rounded-xl bg-primary-muted text-primary font-bold text-sm flex items-center justify-center shrink-0">{i + 1}</span>
                <div className="min-w-0 flex-1">
                  <p className="font-bold text-text-primary text-sm">{s.week_label}</p>
                  {s.title ? <p className="text-xs text-text-secondary leading-snug">{s.title}</p> : null}
                </div>
                <span className="text-[11px] font-semibold text-text-muted bg-background border border-border rounded-full px-2 py-0.5 shrink-0">
                  {s.topics.length} topic{s.topics.length === 1 ? '' : 's'}
                </span>
              </div>
              <div className="mt-3 flex flex-wrap gap-1.5">
                {shown.map((t, j) => (
                  <span key={j} className="text-[11px] font-semibold bg-primary-muted text-primary px-2 py-0.5 rounded-full border border-primary/20">{t}</span>
                ))}
              </div>
              {s.topics.length > TOPICS_SHOWN && (
                <button onClick={() => toggleExpanded(i)} className="mt-2 self-start text-xs font-semibold text-primary hover:underline inline-flex items-center gap-1">
                  {open ? <><ChevronUp className="w-3.5 h-3.5" /> Show fewer</> : <><ChevronDown className="w-3.5 h-3.5" /> Show all {s.topics.length}</>}
                </button>
              )}
            </div>
          );
        })}
      </div>
    )
  );

  return (
    <div className="min-h-screen bg-background">
      <header className="glass-panel border-b border-border py-3 px-5 flex items-center gap-3 shadow-soft">
        <button
          onClick={() => navigate(`/course/${courseId}`)}
          className="p-2 border border-border text-text-secondary hover:text-primary hover:bg-primary-muted rounded-xl transition-all"
        >
          <ArrowLeft className="w-4 h-4" />
        </button>
        <h2 className="text-base font-bold text-text-primary flex items-center gap-1.5">
          <span className="gradient-text">Course Schedule</span>
          {courseName && <span className="text-text-muted font-normal">— {courseName}</span>}
        </h2>
      </header>

      <div className="max-w-7xl mx-auto p-5 space-y-5">
        {error && (
          <div className="flex items-center gap-2 bg-rose-50 border border-rose-200 text-rose-700 text-sm px-4 py-3 rounded-xl">
            <AlertCircle className="w-4 h-4 shrink-0" /> {error}
          </div>
        )}
        {success && (
          <div className="flex items-center gap-2 bg-emerald-50 border border-emerald-200 text-emerald-700 text-sm px-4 py-3 rounded-xl">
            <CheckCircle2 className="w-4 h-4 shrink-0" /> {success}
          </div>
        )}

        <div className="rounded-2xl border border-border bg-gradient-to-r from-primary-muted via-surface to-surface p-5 flex flex-wrap items-center justify-between gap-4">
          <div>
            <h3 className="text-lg font-bold text-text-primary">
              {isTeacher ? 'Plan your course, week by week' : "What you'll learn, and when"}
            </h3>
            <div className="mt-2 flex flex-wrap gap-2 text-xs font-semibold">
              <span className="inline-flex items-center gap-1.5 bg-surface border border-border rounded-full px-3 py-1"><CalendarDays className="w-3.5 h-3.5 text-primary" /> {sessions.length} weeks</span>
              <span className="inline-flex items-center gap-1.5 bg-surface border border-border rounded-full px-3 py-1"><ListChecks className="w-3.5 h-3.5 text-primary" /> {topicCount} topics</span>
              {isTeacher && <span className="text-text-muted self-center">Students see the published schedule below.</span>}
            </div>
          </div>
          {isTeacher && (
            <div className="flex flex-wrap items-center gap-2">
              <button onClick={handleGenerate} disabled={generating || editing} className="btn-secondary text-xs disabled:opacity-60">
                {generating ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                {generating ? 'Generating…' : 'Generate from outline'}
              </button>
              {editing ? (
                <button onClick={() => setEditing(false)} className="btn-secondary text-xs"><X className="w-3.5 h-3.5" /> Close editor</button>
              ) : (
                <button onClick={startEditing} className="btn-primary text-xs"><Pencil className="w-3.5 h-3.5" /> Edit schedule</button>
              )}
            </div>
          )}
        </div>

        {isTeacher && editing ? (
          <div className="grid lg:grid-cols-2 gap-5 items-start">
            <div className="bg-surface border border-border rounded-2xl p-5 space-y-4 lg:sticky lg:top-4">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-bold text-text-primary">Edit schedule</h3>
                <span className="text-[11px] text-text-muted">Topics are separated by commas</span>
              </div>
              <div className="space-y-3 max-h-[65vh] overflow-y-auto pr-1">
                {draft.map((s, i) => (
                  <div key={i} className="border border-border rounded-xl p-3 space-y-2 bg-background">
                    <div className="flex gap-2">
                      <input className="input-light text-xs flex-1" placeholder="Week 1" value={s.week_label}
                        onChange={(e) => updateDraftSession(i, { week_label: e.target.value })} />
                      <input className="input-light text-xs flex-1" placeholder="Optional title" value={s.title ?? ''}
                        onChange={(e) => updateDraftSession(i, { title: e.target.value })} />
                      <button type="button" onClick={() => moveSession(i, -1)} className="px-2 text-text-muted hover:text-primary" title="Move up">↑</button>
                      <button type="button" onClick={() => moveSession(i, 1)} className="px-2 text-text-muted hover:text-primary" title="Move down">↓</button>
                      <button type="button" onClick={() => removeSession(i)} className="px-2 text-rose-400 hover:text-rose-600" title="Delete this week">
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                    <textarea className="input-light text-xs w-full" rows={3} placeholder="Topics, comma-separated"
                      value={s.topics.join(', ')} onChange={(e) => updateDraftTopics(i, e.target.value)} />
                  </div>
                ))}
              </div>
              <button type="button" onClick={addSession} className="btn-secondary text-xs w-full justify-center">
                <Plus className="w-3.5 h-3.5" /> Add session
              </button>
              <div className="flex gap-2">
                <button onClick={handleSave} disabled={saving || draft.length === 0} className="flex-1 py-2 btn-primary justify-center text-xs disabled:opacity-60">
                  {saving ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                  {saving ? 'Saving…' : 'Save & publish'}
                </button>
                <button onClick={() => setEditing(false)} className="btn-secondary text-xs px-4">Cancel</button>
              </div>
            </div>
            <div className="space-y-3">
              <h3 className="text-sm font-bold text-text-primary">Current schedule (what students see)</h3>
              {scheduleCards}
            </div>
          </div>
        ) : (
          scheduleCards
        )}
      </div>
    </div>
  );
};

export default CourseSchedule;
