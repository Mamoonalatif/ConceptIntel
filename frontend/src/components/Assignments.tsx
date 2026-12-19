// Assignments: per-course assignment list. Teachers create/edit/delete assignments, manage an AI-drafted rubric, and review/grade submissions;
// students see due-date badges and submit (or resubmit) their work and read feedback.
import React, { useEffect, useState } from 'react';
import { VivaPanel } from './VivaPanel';
import {
  ClipboardList, Send, Pencil, Trash2, X, Check, RefreshCw, Paperclip,
  Upload, Download, ChevronDown, ChevronUp, Clock, CheckCircle2, Sparkles, MessageSquare,
  ListChecks, Plus, Target, ShieldAlert, FileText, Lightbulb, Type, CalendarClock, Users, Link2,
} from 'lucide-react';
import { assignmentService, outcomesService, contentGenerationService, graphService } from '../services/api';
import type {
  AssignmentItem, SubmissionItem, Rubric, RubricCriterion, CLO, GeneratedContentItem, MisconceptionGroup,
  SimilarityReport, Misconception, SubmissionSummary, RosterEntry, RosterStatus,
} from '../services/api';
import { useNavigate } from 'react-router-dom';
import { useAutoRefresh } from '../hooks/useAutoRefresh';
import { useLiveData } from '../lib/liveSync';
import { parseUtc } from '../lib/time';
import { EmptyStateIllustration } from './illustrations';

// <input type="datetime-local"> always represents local wall-clock time with no
// timezone info - converting a UTC Date to it must subtract the local offset first,
// not just re-serialize to an ISO (UTC) string, or the displayed time silently
// shifts by the viewer's UTC offset (caught when editing an assignment moved its
// due time by 5 hours for a Pakistan-based user).
function toDatetimeLocalValue(iso: string): string {
  const date = parseUtc(iso);
  const offsetMs = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offsetMs).toISOString().slice(0, 16);
}
import { downloadAuthenticated } from '../lib/download';
import { apiErrorMessage } from '../lib/apiError';
import { LectureSources } from './LectureSources';

interface AssignmentsProps {
  courseId: number;
  isTeacher: boolean;
  /** The course's catalog subject - drives which CLOs the rubric editor's "Link to
   *  CLO" dropdown offers (CLOs are shared per catalog subject, same scoping as the
   *  concept graph). Null/undefined for a course with no catalog entry yet. */
  catalogId?: number | null;
}

// Builds the coloured "due" badge (label + Tailwind classes): neutral if already submitted, red if overdue, amber if due within 48h, blue otherwise.
function dueBadge(dueDate: string | null, submitted: boolean) {
  if (!dueDate) return null;
  const due = parseUtc(dueDate);
  const now = new Date();
  const hoursLeft = (due.getTime() - now.getTime()) / (1000 * 60 * 60);
  const label = due.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

  if (submitted) return { label: `Due ${label}`, className: 'bg-background text-text-secondary border-border' };
  if (hoursLeft < 0) return { label: `Overdue — was due ${label}`, className: 'bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-500/10 dark:text-rose-400 dark:border-rose-500/20' };
  if (hoursLeft < 48) return { label: `Due soon — ${label}`, className: 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-500/10 dark:text-amber-400 dark:border-amber-500/20' };
  return { label: `Due ${label}`, className: 'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-500/10 dark:text-blue-400 dark:border-blue-500/20' };
}

// Colour + label for a student's standing on an assignment (Google-Classroom-style status chip).
const STATUS_STYLES: Record<RosterStatus, string> = {
  Assigned: 'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-500/10 dark:text-blue-400 dark:border-blue-500/20',
  Missing: 'bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-500/10 dark:text-rose-400 dark:border-rose-500/20',
  Submitted: 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-500/10 dark:text-emerald-400 dark:border-emerald-500/20',
  Late: 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-500/10 dark:text-amber-400 dark:border-amber-500/20',
  Graded: 'bg-violet-50 text-violet-700 border-violet-200 dark:bg-violet-500/10 dark:text-violet-400 dark:border-violet-500/20',
};

const StatusChip: React.FC<{ status: RosterStatus }> = ({ status }) => (
  <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-bold border ${STATUS_STYLES[status]}`}>{status}</span>
);

// The student's own status from their submission and the due date.
function studentStatus(item: AssignmentItem): RosterStatus {
  const sub = item.my_submission;
  if (!sub) return item.due_date && parseUtc(item.due_date).getTime() < Date.now() ? 'Missing' : 'Assigned';
  if (sub.grade_status === 'Approved') return 'Graded';
  return sub.is_late ? 'Late' : 'Submitted';
}

// Main component: holds all UI state (composer, edit form, submissions, grading, rubric draft) and renders the list for both teacher and student roles.
// Teacher-only badge for the similar-assignment result: level, strongest overlap and who it matches.
const SimilarityBadge: React.FC<{ report?: SimilarityReport | null }> = ({ report }) => {
  if (!report) return <p className="text-[11px] text-text-muted mt-0.5">Similarity check pending…</p>;
  const extras = (
    <>
      {report.material && report.material.matches.length > 0 && (
        <p className="text-[11px] mt-0.5 text-amber-600 dark:text-amber-400">
          {Math.round(report.material.max_score * 100)}% word-for-word from course material ({report.material.matches.map((m) => m.file_name).join(', ')})
        </p>
      )}
      {report.ai_style && report.ai_style.signals.length > 0 && (
        <p className="text-[11px] mt-0.5 text-text-muted" title="A free style check, not proof. Careful human writing can trigger it.">
          Possible AI-style writing (indicator only): {report.ai_style.signals.join('; ')}
        </p>
      )}
    </>
  );
  if (report.level === 'none' || report.matches.length === 0) {
    return <div><p className="text-[11px] text-emerald-600 dark:text-emerald-400 mt-0.5">No similar submissions found</p>{extras}</div>;
  }
  const tone = report.level === 'high'
    ? 'text-rose-600 dark:text-rose-400'
    : report.level === 'medium' ? 'text-amber-600 dark:text-amber-400' : 'text-text-muted';
  return (
    <div className={`text-[11px] mt-0.5 ${tone}`}>
      <p className="flex items-center gap-1 font-bold">
        <ShieldAlert className="w-3 h-3" /> {report.level.toUpperCase()} similarity · {Math.round(report.max_score * 100)}% wording in common
      </p>
      {report.matches.map((m) => (
        <p key={m.submission_id} className="pl-4">
          {Math.round(m.score * 100)}% with {m.student_name || (m.other_course ? 'a student in another section or term' : 'another student')}{m.same_assignment ? '' : ' (another assignment)'}
        </p>
      ))}
      {extras}
    </div>
  );
};

// The graded feedback as a skimmable card: the overall summary first, then one short line per criterion/concept with
// its marks, so a teacher can judge a submission in seconds instead of reading a wall of text. Same text the student gets.
const FeedbackCard: React.FC<{ text: string; grade?: number | null }> = ({ text, grade }) => {
  const lines = text.split('\n').map((l) => l.trim()).filter(Boolean);
  const summary = lines.filter((l) => !l.startsWith('- ')).join(' ');
  const items = lines.filter((l) => l.startsWith('- ')).map((l) => l.slice(2));
  return (
    <div className="bg-surface border border-border rounded-lg p-2.5 space-y-2">
      {summary && (
        <p className="text-[12px] text-text-primary leading-snug">
          {grade != null && <span className="font-bold text-secondary mr-1.5">{Math.round(grade)}/100</span>}{summary}
        </p>
      )}
      {items.length > 0 && (
        <ul className="space-y-1">
          {items.map((it, i) => {
            const m = it.match(/^(.*?\(([\d.]+)\/([\d.]+)\)(?:\s*\[[^\]]*\])?):\s*(.*)$/);
            if (!m) return <li key={i} className="text-[12px] text-text-secondary">{it}</li>;
            const ratio = Number(m[3]) ? Number(m[2]) / Number(m[3]) : 0;
            const tone = ratio >= 0.75 ? 'text-emerald-600' : ratio >= 0.5 ? 'text-amber-600' : 'text-rose-600';
            return (
              <li key={i} className="text-[12px] text-text-secondary leading-snug">
                <span className={`font-semibold ${tone}`}>{m[1]}</span> — {m[4]}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
};

// AI-detected misconceptions for one submission (what was wrong and the correct idea); hidden when there are none.
const MisconceptionList: React.FC<{ items?: Misconception[] | null; audience: 'teacher' | 'student' }> = ({ items, audience }) => {
  if (!items || items.length === 0) return null;
  return (
    <div className="bg-amber-50 border border-amber-200 dark:bg-amber-500/10 dark:border-amber-500/20 rounded-lg p-2.5 space-y-1.5">
      <p className="flex items-center gap-1 text-[11px] font-bold text-amber-700 dark:text-amber-400 uppercase tracking-wider">
        <Lightbulb className="w-3.5 h-3.5" /> {audience === 'student' ? 'Ideas to review' : 'Misconceptions detected'}
      </p>
      {items.map((m, i) => (
        <div key={i} className="text-[12px] text-text-secondary">
          {m.concept_name && <span className="font-semibold text-text-primary">{m.concept_name}: </span>}
          {m.misconception}
          <p className="text-emerald-700 dark:text-emerald-400">Correct idea: {m.correction}</p>
        </div>
      ))}
    </div>
  );
};

// The student's graded-feedback panel: overall comment, per-criterion bars, then the concepts to
// work on (weak ones highlighted, each with the approved material to revise and a game shortcut).
const StudentFeedbackPanel: React.FC<{ sub: SubmissionSummary; courseId: number }> = ({ sub, courseId }) => {
  const navigate = useNavigate();
  const criteria = sub.rubric_scores ?? [];
  const concepts = sub.concept_feedback ?? [];
  const weak = concepts.filter((c) => c.weak);
  // The overall comment is stored with the criterion/concept breakdown appended as bullet
  // lines; the panel renders those structurally below, so only the opening paragraph is kept.
  const summary = criteria.length || concepts.length
    ? (sub.feedback ?? '').split(/\n\s*\n|\n\s*-\s/)[0].trim()
    : (sub.feedback ?? '');
  const hint = (s: number) => (s >= 65 ? 'bg-emerald-500' : s >= 40 ? 'bg-amber-500' : 'bg-rose-500');
  const [showDetails, setShowDetails] = useState(false);
  // Short version: first two sentences only, so the feedback is readable at a glance.
  const brief = (summary.match(/[^.!?]+[.!?]+/g) ?? [summary]).slice(0, 2).join(' ').trim();
  return (
    <div className="mt-1.5 space-y-2">
      <div className="bg-background border border-border rounded-lg p-3 text-xs text-text-secondary">
        {brief}
        {weak.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 mt-2">
            <span className="font-bold text-rose-600">Work on:</span>
            {weak.map((c) => (
              <span
                key={c.concept_node_id}
                className="px-2 py-0.5 rounded-full bg-rose-50 border border-rose-200 text-[11px] font-semibold text-rose-700 dark:bg-rose-500/10 dark:border-rose-500/20 dark:text-rose-400"
              >
                {c.concept_name} {c.score}/100
              </span>
            ))}
          </div>
        )}
        <button onClick={() => setShowDetails(!showDetails)} className="mt-2 block text-[12px] font-bold text-primary hover:underline">
          {showDetails ? 'Hide details' : 'Details'}
        </button>
      </div>
      {!showDetails ? null : (<>
      <div className="bg-background border border-border rounded-lg p-3 text-xs text-text-secondary whitespace-pre-wrap">
        {summary}
      </div>

      {weak.length > 0 && (
        <div className="bg-rose-50 border border-rose-200 dark:bg-rose-500/10 dark:border-rose-500/20 rounded-lg p-2.5 space-y-2">
          <p className="flex items-center gap-1 text-[11px] font-bold text-rose-700 dark:text-rose-400 uppercase tracking-wider">
            <Target className="w-3.5 h-3.5" /> Concepts to work on
          </p>
          {weak.map((c) => (
            <div key={c.concept_node_id} className="text-[12px] text-text-secondary">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-text-primary">{c.concept_name}</span>
                <span className="font-bold text-rose-600">{c.score}/100</span>
              </div>
              <div className="flex flex-wrap gap-1.5 mt-1">
                {c.materials.length === 0 && (
                  <span className="text-text-muted">
                    {c.taught_in ? `Taught in ${c.taught_in}; the slides are not published yet - ask your teacher.` : 'No approved study material for this yet - ask your teacher.'}
                  </span>
                )}
                {c.materials.map((m) => (
                  <button
                    key={m.content_id}
                    onClick={() => navigate(`/content/${courseId}/${m.content_id}${m.slide ? `?slide=${m.slide}` : ''}`)}
                    className="px-2 py-0.5 rounded-md bg-white/60 dark:bg-white/5 border border-border text-[11px] font-semibold text-primary hover:underline"
                  >
                    {m.title}{m.slide ? ` · slide ${m.slide}` : ''}
                  </button>
                ))}
                <LectureSources sources={c.sources} />
                {/* Each button opens the right page with this concept already chosen; nothing is generated by clicking. */}
                {([['flashcard', 'Flashcards'], ['mcq', 'Practice questions'], ['quiz', 'Test']] as const).map(([type, label]) => (
                  <button
                    key={type}
                    onClick={() => navigate(`/content-studio?course=${courseId}&tab=study&type=${type}&concept=${encodeURIComponent(c.concept_name)}`)}
                    className="px-2 py-0.5 rounded-md border border-border text-[11px] font-semibold text-secondary hover:underline"
                  >
                    {label}
                  </button>
                ))}
                <button
                  onClick={() => navigate(`/content-studio?course=${courseId}&tab=games&concept=${encodeURIComponent(c.concept_node_id)}`)}
                  className="px-2 py-0.5 rounded-md border border-border text-[11px] font-semibold text-secondary hover:underline"
                >
                  Play a game
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {criteria.length > 0 && (
        <div className="bg-background border border-border rounded-lg p-2.5 space-y-1.5">
          <p className="text-[11px] font-bold text-text-muted uppercase tracking-wider">Rubric breakdown</p>
          {criteria.map((c) => {
            const pct = c.max_points ? Math.round((c.points_earned / c.max_points) * 100) : 0;
            return (
              <div key={c.criterion_id} className="text-[12px]">
                <div className="flex justify-between gap-2">
                  <span className="text-text-primary">{c.title}</span>
                  <span className="font-semibold text-text-secondary">{c.points_earned}/{c.max_points}</span>
                </div>
                <div className="h-1.5 rounded-full bg-border overflow-hidden"><div className={`h-full ${hint(pct)}`} style={{ width: `${pct}%` }} /></div>
                {c.feedback && <p className="text-text-muted mt-0.5">{c.feedback}</p>}
              </div>
            );
          })}
        </div>
      )}

      {concepts.some((c) => !c.weak) && (
        <p className="text-[11px] text-emerald-700 dark:text-emerald-400">
          Solid on: {concepts.filter((c) => !c.weak).map((c) => `${c.concept_name} (${c.score})`).join(', ')}
        </p>
      )}
      </>)}
    </div>
  );
};

export const Assignments: React.FC<AssignmentsProps> = ({ courseId, isTeacher, catalogId }) => {
  // --- Assignment list and composer (new-assignment form) state ---
  const [items, setItems] = useState<AssignmentItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const [showComposer, setShowComposer] = useState(false);
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [dueDate, setDueDate] = useState('');
  const [points, setPoints] = useState('');
  const [posting, setPosting] = useState(false);
  // Generated (Content Studio) assignment drafts not yet posted - the composer picks one of these.
  const [drafts, setDrafts] = useState<GeneratedContentItem[]>([]);
  const [draftsLoading, setDraftsLoading] = useState(false);
  const [selectedDraftId, setSelectedDraftId] = useState<number | null>(null);
  // Composer mode: write a fresh assignment, or post one generated in Content Studio.
  const [composerMode, setComposerMode] = useState<'new' | 'draft'>('new');
  const [newFile, setNewFile] = useState<File | null>(null);
  const [newConceptId, setNewConceptId] = useState('');
  const [newRubricAfter, setNewRubricAfter] = useState(true);
  const [concepts, setConcepts] = useState<{ id: string; name: string }[]>([]);
  // Teacher-only review tools: class-wide misconceptions per assignment and the similarity re-check flag.
  const [classMisconceptions, setClassMisconceptions] = useState<Record<number, MisconceptionGroup[]>>({});
  const [checkingSimilarityId, setCheckingSimilarityId] = useState<number | null>(null);

  // --- Inline edit form state ---
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editTitle, setEditTitle] = useState('');
  const [editDescription, setEditDescription] = useState('');
  const [editDueDate, setEditDueDate] = useState('');
  const [editPoints, setEditPoints] = useState('');
  const [editConceptId, setEditConceptId] = useState('');
  const [saving, setSaving] = useState(false);

  // --- Teacher status board + reassign ---
  const [rosters, setRosters] = useState<Record<number, RosterEntry[]>>({});
  const [reassignId, setReassignId] = useState<number | null>(null);
  const [reassignDate, setReassignDate] = useState('');
  const [reopenIds, setReopenIds] = useState<number[]>([]);
  const [reassigning, setReassigning] = useState(false);
  const [answerOpenId, setAnswerOpenId] = useState<number | null>(null);

  // --- Student submit box: per-assignment mode (file vs typed) and draft text ---
  const [submitMode, setSubmitMode] = useState<Record<number, 'file' | 'text'>>({});
  const [textDrafts, setTextDrafts] = useState<Record<number, string>>({});
  const [resubmitOpenId, setResubmitOpenId] = useState<number | null>(null);

  // --- Submissions panel and grading state ---
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [submissions, setSubmissions] = useState<Record<number, SubmissionItem[]>>({});
  const [submittingId, setSubmittingId] = useState<number | null>(null);

  const [gradingSubmissionId, setGradingSubmissionId] = useState<number | null>(null);
  const [feedbackOpenId, setFeedbackOpenId] = useState<number | null>(null);
  const [editingGradeId, setEditingGradeId] = useState<number | null>(null);
  const [editGradeValue, setEditGradeValue] = useState('');
  const [editFeedbackValue, setEditFeedbackValue] = useState('');
  const [savingGrade, setSavingGrade] = useState(false);
  const [approvingId, setApprovingId] = useState<number | null>(null);
  const [rejectingId, setRejectingId] = useState<number | null>(null);
  // submissionId -> criterionId -> level_id - a teacher's in-progress level
  // overrides for a PendingReview grade, applied only once Approve is clicked.
  const [levelOverrides, setLevelOverrides] = useState<Record<number, Record<number, number>>>({});

  // ── Rubric (per assignment, shared across every student's submission) ──
  const [clos, setClos] = useState<CLO[]>([]);
  const [rubricOpenId, setRubricOpenId] = useState<number | null>(null);
  const [rubrics, setRubrics] = useState<Record<number, Rubric | null>>({});
  const [rubricDraft, setRubricDraft] = useState<RubricCriterion[]>([]);
  const [rubricLoading, setRubricLoading] = useState(false);
  const [rubricGenerating, setRubricGenerating] = useState(false);
  const [rubricSaving, setRubricSaving] = useState(false);

  // Load the CLOs (course learning outcomes) for this course's catalog subject so the rubric editor can link criteria to them.
  useEffect(() => {
    if (!catalogId) { setClos([]); return; }
    outcomesService.listCLOs(catalogId).then(setClos).catch(() => setClos([]));
  }, [catalogId]);

  // Expand/collapse the rubric panel for an assignment; lazily fetches the rubric the first time it is opened and loads it into the editable draft.
  const toggleRubric = async (assignmentId: number) => {
    if (rubricOpenId === assignmentId) { setRubricOpenId(null); return; }
    setRubricOpenId(assignmentId);
    if (rubrics[assignmentId] === undefined) {
      setRubricLoading(true);
      try {
        const rubric = await assignmentService.getRubric(courseId, assignmentId);
        setRubrics((prev) => ({ ...prev, [assignmentId]: rubric }));
        setRubricDraft(rubric?.criteria || []);
      } catch (err) {
        setError(apiErrorMessage(err, 'Could not load the rubric.'));
      } finally {
        setRubricLoading(false);
      }
    } else {
      setRubricDraft(rubrics[assignmentId]?.criteria || []);
    }
  };

  // Ask the backend (AI) to draft a rubric for the assignment and load it into the draft editor.
  const handleGenerateRubric = async (assignmentId: number) => {
    setRubricGenerating(true);
    setError('');
    try {
      const rubric = await assignmentService.generateRubric(courseId, assignmentId);
      setRubrics((prev) => ({ ...prev, [assignmentId]: rubric }));
      setRubricDraft(rubric.criteria);
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not generate a rubric. Is the AI grading service configured?'));
    } finally {
      setRubricGenerating(false);
    }
  };

  // Draft-rubric editing helpers: immutable updates to the rubricDraft array (criteria and their performance levels) before it is saved.
  const updateDraftCriterion = (index: number, patch: Partial<RubricCriterion>) => {
    setRubricDraft((prev) => prev.map((c, i) => (i === index ? { ...c, ...patch } : c)));
  };

  const addDraftCriterion = () => {
    setRubricDraft((prev) => [...prev, { title: '', description: '', max_points: 10, clo_id: null, levels: [] }]);
  };

  const removeDraftCriterion = (index: number) => {
    setRubricDraft((prev) => prev.filter((_, i) => i !== index));
  };

  const updateDraftLevel = (criterionIndex: number, levelIndex: number, patch: Partial<RubricCriterion['levels'][number]>) => {
    setRubricDraft((prev) => prev.map((c, i) => (
      i === criterionIndex ? { ...c, levels: c.levels.map((lv, j) => (j === levelIndex ? { ...lv, ...patch } : lv)) } : c
    )));
  };

  const addDraftLevel = (criterionIndex: number) => {
    setRubricDraft((prev) => prev.map((c, i) => (
      i === criterionIndex ? { ...c, levels: [...c.levels, { label: '', points: 0, description: null }] } : c
    )));
  };

  const removeDraftLevel = (criterionIndex: number, levelIndex: number) => {
    setRubricDraft((prev) => prev.map((c, i) => (
      i === criterionIndex ? { ...c, levels: c.levels.filter((_, j) => j !== levelIndex) } : c
    )));
  };

  // Validate (at least one titled criterion) and publish the rubric draft to the backend, then refresh the local copy.
  const saveDraftRubric = async (assignmentId: number) => {
    const cleaned = rubricDraft.filter((c) => c.title.trim());
    if (cleaned.length === 0) {
      setError('A rubric needs at least one criterion with a title.');
      return;
    }
    setRubricSaving(true);
    setError('');
    try {
      const rubric = await assignmentService.saveRubric(courseId, assignmentId, cleaned, 'Published');
      setRubrics((prev) => ({ ...prev, [assignmentId]: rubric }));
      setRubricDraft(rubric.criteria);
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not save the rubric.'));
    } finally {
      setRubricSaving(false);
    }
  };

  // Running total of criterion max points, shown next to the assignment's own points so the teacher can spot a mismatch.
  const rubricTotal = rubricDraft.reduce((sum, c) => sum + (Number(c.max_points) || 0), 0);

  // Fetch the course's assignments; "silent" mode (used by auto-refresh) skips the spinner and error message.
  const fetchItems = async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const data = await assignmentService.list(courseId);
      setItems(data);
    } catch (err) {
      if (!silent) setError(apiErrorMessage(err, 'Could not load the assignments.'));
    } finally {
      if (!silent) setLoading(false);
    }
  };

  // Initial load, and reload when the course changes.
  useEffect(() => {
    fetchItems();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseId]);

  // Poll periodically so new assignments/submissions appear without a manual refresh.
  useAutoRefresh(() => fetchItems(true));
  // Anything saved anywhere (a viva mark, a grade, an approval) refreshes the list, and the open submissions panel, within seconds -
  // so a student's grade and the teacher's grade never disagree.
  useLiveData(() => {
    fetchItems(true);
    if (isTeacher && expandedId && editingGradeId === null) refreshTeacherView(expandedId).catch(() => {});
  });

  // Clear and close the new-assignment form.
  const resetComposer = () => {
    setTitle(''); setDescription(''); setDueDate(''); setPoints('');
    setSelectedDraftId(null); setShowComposer(false);
    setNewFile(null); setNewConceptId(''); setComposerMode('new');
  };

  // Open the composer and load the generated assignments that have not been posted yet.
  const openComposer = async () => {
    setShowComposer(true);
    // Concepts for the topic/concept link (best-effort - the link is optional).
    graphService.getGraph(courseId)
      .then((g: any) => setConcepts((g?.nodes || []).map((n: any) => ({ id: n.id, name: n.name }))))
      .catch(() => setConcepts([]));
    setDraftsLoading(true);
    try {
      const all = await contentGenerationService.list(courseId, 'assignment');
      setDrafts(all.filter((d) => d.assignment_id == null));
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not load the generated assignments.'));
    } finally {
      setDraftsLoading(false);
    }
  };

  // Create a fresh assignment (title, instructions, points, due date, attachment, concept link); optionally drafts a rubric right after.
  const handleCreateNew = async () => {
    if (!title.trim()) return;
    setPosting(true);
    setError('');
    try {
      const concept = concepts.find((c) => c.id === newConceptId);
      const created = await assignmentService.create(courseId, {
        title: title.trim(),
        description: description.trim() || undefined,
        due_date: dueDate ? new Date(dueDate).toISOString() : undefined,
        points: points ? parseInt(points) : undefined,
        file: newFile || undefined,
        concept_node_id: concept?.id, concept_name: concept?.name,
      });
      const wantRubric = newRubricAfter;
      resetComposer();
      await fetchItems(true);
      if (wantRubric) {
        // Best-effort: a failed AI draft must not make a successful post look failed.
        try { await toggleRubric(created.id); await handleGenerateRubric(created.id); } catch { /* shown via error state */ }
      }
    } catch (err: any) {
      setError(apiErrorMessage(err, 'Failed to create assignment.'));
    } finally {
      setPosting(false);
    }
  };

  // Pick a generated assignment: prefill title, description and points (all still editable before posting).
  const selectDraft = (d: GeneratedContentItem) => {
    setSelectedDraftId(d.id);
    setTitle(d.payload?.title || d.title || '');
    setDescription(d.payload?.instructions || '');
    setPoints(d.payload?.points != null ? String(Math.round(d.payload.points)) : '');
  };

  // Post the selected generated assignment to students: the backend creates the assignment, its rubric and the Word handout attachment.
  const handlePost = async () => {
    if (selectedDraftId === null || !title.trim()) return;
    setPosting(true);
    setError('');
    try {
      await contentGenerationService.createAssignmentFromContent(courseId, selectedDraftId, {
        title: title.trim(),
        description: description.trim() || undefined,
        due_date: dueDate ? new Date(dueDate).toISOString() : undefined,
        points: points ? parseInt(points) : undefined,
      });
      resetComposer();
      await fetchItems(true);
    } catch (err: any) {
      setError(apiErrorMessage(err, 'Failed to post assignment.'));
    } finally {
      setPosting(false);
    }
  };

  // Edit flow: startEdit copies an assignment into the edit fields, cancelEdit closes the form, saveEdit sends the update and merges the result into the list.
  const startEdit = (item: AssignmentItem) => {
    setEditingId(item.id);
    setEditTitle(item.title);
    setEditDescription(item.description || '');
    setEditDueDate(item.due_date ? toDatetimeLocalValue(item.due_date) : '');
    setEditPoints(item.points !== null ? String(item.points) : '');
    setEditConceptId(item.concept_node_id || '');
    if (concepts.length === 0) {
      graphService.getGraph(courseId)
        .then((g: any) => setConcepts((g?.nodes || []).map((n: any) => ({ id: n.id, name: n.name }))))
        .catch(() => undefined);
    }
  };

  const cancelEdit = () => setEditingId(null);

  const saveEdit = async (id: number) => {
    if (!editTitle.trim()) return;
    setSaving(true);
    try {
      const concept = concepts.find((c) => c.id === editConceptId);
      const updated = await assignmentService.update(courseId, id, {
        title: editTitle.trim(),
        description: editDescription.trim(),
        due_date: editDueDate ? new Date(editDueDate).toISOString() : undefined,
        clear_due_date: !editDueDate,
        points: editPoints ? parseInt(editPoints) : undefined,
        concept_node_id: editConceptId, concept_name: concept?.name,
      });
      setItems((prev) => prev.map((n) => (n.id === id ? { ...n, ...updated } : n)));
      setEditingId(null);
    } catch (err: any) {
      setError(apiErrorMessage(err, 'Failed to update assignment.'));
    } finally {
      setSaving(false);
    }
  };

  // Teacher: swap the reference attachment from the edit form.
  const handleReplaceAttachment = async (id: number, file: File) => {
    setError('');
    try {
      const updated = await assignmentService.replaceAttachment(courseId, id, file);
      setItems((prev) => prev.map((n) => (n.id === id ? { ...n, ...updated } : n)));
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not attach that file.'));
    }
  };

  // Teacher: reload the status board and the submissions list for an assignment.
  const refreshTeacherView = async (assignmentId: number) => {
    const [roster, subs] = await Promise.all([
      assignmentService.roster(courseId, assignmentId),
      assignmentService.listSubmissions(courseId, assignmentId),
    ]);
    setRosters((prev) => ({ ...prev, [assignmentId]: roster }));
    setSubmissions((prev) => ({ ...prev, [assignmentId]: subs }));
  };

  // Teacher: set a new deadline for the class and reopen returned work for the ticked students.
  const handleReassign = async (assignmentId: number) => {
    if (!reassignDate) return;
    setReassigning(true);
    setError('');
    try {
      const updated = await assignmentService.reassign(courseId, assignmentId, {
        due_date: new Date(reassignDate).toISOString(), reopen_student_ids: reopenIds,
      });
      setItems((prev) => prev.map((n) => (n.id === assignmentId ? { ...n, ...updated } : n)));
      setReassignId(null); setReopenIds([]); setReassignDate('');
      await refreshTeacherView(assignmentId);
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not reassign this assignment.'));
    } finally {
      setReassigning(false);
    }
  };

  // Delete an assignment after confirmation (its submissions are removed too by the backend).
  const handleDelete = async (id: number) => {
    if (!window.confirm('Delete this assignment? All student submissions will also be removed.')) return;
    try {
      await assignmentService.remove(courseId, id);
      setItems((prev) => prev.filter((n) => n.id !== id));
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not delete this assignment.'));
    }
  };

  // Teacher: expand/collapse an assignment's submissions, fetching them the first time.
  const toggleSubmissions = async (assignmentId: number) => {
    if (expandedId === assignmentId) {
      setExpandedId(null);
      return;
    }
    setExpandedId(assignmentId);
    try {
      await refreshTeacherView(assignmentId);
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not load the submissions.'));
    }
    // Class-wide misconceptions are best-effort extra context - never block the submissions list.
    assignmentService.listMisconceptions(courseId, assignmentId)
      .then((groups) => setClassMisconceptions((prev) => ({ ...prev, [assignmentId]: groups })))
      .catch(() => undefined);
  };

  // Teacher: approve every pending AI grade of an assignment as drafted.
  const [approvingAllId, setApprovingAllId] = useState<number | null>(null);
  const handleApproveAll = async (assignmentId: number, n: number) => {
    if (!window.confirm(`Approve and return all ${n} AI-graded submission${n === 1 ? '' : 's'} as drafted? Students will see their grade and feedback.`)) return;
    setApprovingAllId(assignmentId);
    try {
      const updated = await assignmentService.approveAllGrades(courseId, assignmentId);
      setSubmissions((prev) => ({ ...prev, [assignmentId]: updated }));
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not approve the grades.'));
    } finally {
      setApprovingAllId(null);
    }
  };

  // Teacher: re-run the similar-assignment check across all submissions of an assignment and refresh the list.
  const handleCheckSimilarity = async (assignmentId: number) => {
    setCheckingSimilarityId(assignmentId);
    setError('');
    try {
      const updated = await assignmentService.checkSimilarity(courseId, assignmentId);
      setSubmissions((prev) => ({ ...prev, [assignmentId]: updated }));
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not run the similarity check.'));
    } finally {
      setCheckingSimilarityId(null);
    }
  };

  // Teacher: trigger AI grading of one submission and replace it in the cached list with the graded version.
  const handleGrade = async (assignmentId: number, submissionId: number) => {
    setGradingSubmissionId(submissionId);
    setError('');
    try {
      const updated = await assignmentService.gradeSubmission(courseId, assignmentId, submissionId);
      setSubmissions((prev) => ({
        ...prev,
        [assignmentId]: (prev[assignmentId] || []).map((s) => (s.id === submissionId ? updated : s)),
      }));
    } catch (err: any) {
      setError(apiErrorMessage(err, 'Failed to grade submission.'));
    } finally {
      setGradingSubmissionId(null);
    }
  };

  // Manual grading: startEditGrade opens the override form prefilled; saveGradeOverride saves the teacher's own grade + feedback.
  const startEditGrade = (sub: SubmissionItem) => {
    setEditingGradeId(sub.id);
    setEditGradeValue(sub.grade !== null ? String(sub.grade) : '');
    setEditFeedbackValue(sub.feedback || '');
  };

  const saveGradeOverride = async (assignmentId: number, submissionId: number) => {
    const grade = parseFloat(editGradeValue);
    if (isNaN(grade)) return;
    setSavingGrade(true);
    try {
      const updated = await assignmentService.overrideGrade(courseId, assignmentId, submissionId, {
        grade, feedback: editFeedbackValue,
      });
      setSubmissions((prev) => ({
        ...prev,
        [assignmentId]: (prev[assignmentId] || []).map((s) => (s.id === submissionId ? updated : s)),
      }));
      setEditingGradeId(null);
      assignmentService.roster(courseId, assignmentId).then((r) => setRosters((prev) => ({ ...prev, [assignmentId]: r }))).catch(() => undefined);
      fetchItems(true);
    } catch (err: any) {
      setError(apiErrorMessage(err, 'Failed to save grade.'));
    } finally {
      setSavingGrade(false);
    }
  };

  // Teacher: approve an AI grade that is PendingReview, optionally sending rubric-level overrides chosen in the dropdowns.
  const handleApprove = async (assignmentId: number, submissionId: number) => {
    setApprovingId(submissionId);
    setError('');
    try {
      const overrides = levelOverrides[submissionId];
      const criterion_levels = overrides && Object.keys(overrides).length > 0
        ? Object.entries(overrides).map(([criterionId, levelId]) => ({ criterion_id: Number(criterionId), level_id: levelId }))
        : undefined;
      const updated = await assignmentService.approveGrade(
        courseId, assignmentId, submissionId, criterion_levels ? { criterion_levels } : undefined
      );
      setSubmissions((prev) => ({
        ...prev,
        [assignmentId]: (prev[assignmentId] || []).map((s) => (s.id === submissionId ? updated : s)),
      }));
      setLevelOverrides((prev) => {
        const next = { ...prev };
        delete next[submissionId];
        return next;
      });
      assignmentService.roster(courseId, assignmentId).then((r) => setRosters((prev) => ({ ...prev, [assignmentId]: r }))).catch(() => undefined);
      fetchItems(true);
    } catch (err: any) {
      setError(apiErrorMessage(err, 'Failed to approve grade.'));
    } finally {
      setApprovingId(null);
    }
  };

  // Teacher: reject an AI grade awaiting review.
  const handleReject = async (assignmentId: number, submissionId: number) => {
    setRejectingId(submissionId);
    setError('');
    try {
      const updated = await assignmentService.rejectGrade(courseId, assignmentId, submissionId);
      setSubmissions((prev) => ({
        ...prev,
        [assignmentId]: (prev[assignmentId] || []).map((s) => (s.id === submissionId ? updated : s)),
      }));
    } catch (err: any) {
      setError(apiErrorMessage(err, 'Failed to reject grade.'));
    } finally {
      setRejectingId(null);
    }
  };

  // Student: upload (or replace) their submission file and store the returned summary on the assignment.
  const handleSubmit = async (assignmentId: number, work: File | { text: string }) => {
    setSubmittingId(assignmentId);
    setError('');
    try {
      const summary = await assignmentService.submit(courseId, assignmentId, work);
      setItems((prev) => prev.map((n) => (n.id === assignmentId ? { ...n, my_submission: summary } : n)));
      setResubmitOpenId(null);
      setTextDrafts((prev) => ({ ...prev, [assignmentId]: '' }));
    } catch (err: any) {
      setError(apiErrorMessage(err, 'Failed to submit assignment.'));
    } finally {
      setSubmittingId(null);
    }
  };

  // Render: header + create button, error banner, teacher composer, then the list (loading / empty / items).
  return (
    <div className="bg-surface rounded-2xl p-6 border border-border animate-fade-up">
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-base font-bold text-text-primary flex items-center gap-2">
          <ClipboardList className="w-4.5 h-4.5 text-secondary" />
          Assignments
        </h3>
        {isTeacher && !showComposer && (
          <button onClick={openComposer} className="btn-primary text-xs px-3 py-1.5">
            + Create
          </button>
        )}
      </div>

      {error && (
        <div className="bg-red-50 border border-red-200 text-red-600 dark:bg-red-500/10 dark:border-red-500/20 dark:text-red-400 rounded-xl p-3 mb-4 text-xs">{error}</div>
      )}

      {isTeacher && showComposer && (
        <div className="border border-border rounded-xl p-4 mb-5 bg-background space-y-3">
          <div className="flex items-center gap-2">
            {([['new', 'New assignment'], ['draft', 'From Content Studio']] as const).map(([mode, label]) => (
              <button
                key={mode}
                onClick={() => setComposerMode(mode)}
                className={`text-xs font-semibold px-3 py-1.5 rounded-lg border transition-all ${
                  composerMode === mode ? 'border-primary/40 bg-primary-muted text-primary' : 'border-border bg-surface text-text-secondary hover:text-text-primary'
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          {composerMode === 'draft' && (
            <>
              {/* Choose one of the assignments generated in Content Studio. */}
              <p className="text-xs font-bold text-text-secondary uppercase tracking-wider">Select a generated assignment</p>
              {draftsLoading ? (
                <p className="text-xs text-text-muted">Loading generated assignments...</p>
              ) : drafts.length === 0 ? (
                <div className="text-xs text-text-muted border border-dashed border-border rounded-lg p-3">
                  No unposted generated assignments yet. Generate one in Content Studio (choose <strong>Assignment</strong>), then post it from there or come back here.
                </div>
              ) : (
                <div className="space-y-1.5 max-h-56 overflow-y-auto">
                  {drafts.map((d) => (
                    <button
                      key={d.id}
                      onClick={() => selectDraft(d)}
                      className={`w-full text-left flex items-center gap-2 rounded-lg border px-3 py-2 transition-all ${
                        selectedDraftId === d.id ? 'border-primary bg-primary-muted/40' : 'border-border bg-surface hover:border-primary/40'
                      }`}
                    >
                      <FileText className="w-4 h-4 text-secondary shrink-0" />
                      <div className="min-w-0">
                        <p className="text-sm font-semibold text-text-primary truncate">{d.payload?.title || d.title}</p>
                        <p className="text-[11px] text-text-muted truncate">{d.concept_name} · {d.payload?.points ?? '-'} pts · {d.payload?.criteria?.length ?? 0} rubric criteria</p>
                      </div>
                      {selectedDraftId === d.id && <Check className="w-4 h-4 text-primary ml-auto shrink-0" />}
                    </button>
                  ))}
                </div>
              )}
            </>
          )}

          {/* Details students see; for a Studio draft the Word handout + rubric are attached automatically. */}
          {(composerMode === 'new' || selectedDraftId !== null) && (
            <>
              <input
                className="input-light w-full"
                placeholder="Title"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
              />
              <textarea
                className="input-light w-full resize-none"
                rows={4}
                placeholder="Instructions shown to students"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-semibold text-text-secondary mb-1">Due date (optional)</label>
                  <input
                    type="datetime-local"
                    className="input-light w-full text-sm"
                    value={dueDate}
                    onChange={(e) => setDueDate(e.target.value)}
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-text-secondary mb-1">Points</label>
                  <input
                    type="number" min="0"
                    className="input-light w-full text-sm"
                    value={points}
                    onChange={(e) => setPoints(e.target.value)}
                  />
                </div>
              </div>
              {composerMode === 'new' && (
                <>
                  <div>
                    <label className="block text-xs font-semibold text-text-secondary mb-1">Topic / concept (optional)</label>
                    <select className="input-light w-full text-sm" value={newConceptId} onChange={(e) => setNewConceptId(e.target.value)}>
                      <option value="">No concept link</option>
                      {concepts.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                    </select>
                  </div>
                  <label className="flex items-center gap-2 text-xs font-semibold text-text-secondary cursor-pointer w-fit">
                    <Paperclip className="w-3.5 h-3.5" />
                    <span className="text-primary hover:underline">{newFile ? newFile.name : 'Attach a file (brief, template…)'}</span>
                    <input type="file" className="hidden" onChange={(e) => setNewFile(e.target.files?.[0] || null)} />
                  </label>
                  <label className="flex items-center gap-2 text-xs text-text-secondary cursor-pointer w-fit">
                    <input type="checkbox" checked={newRubricAfter} onChange={(e) => setNewRubricAfter(e.target.checked)} />
                    Draft a grading rubric with AI after posting (you can edit it)
                  </label>
                </>
              )}
              {composerMode === 'draft' && (
                <p className="flex items-center gap-1.5 text-xs text-text-muted">
                  <Paperclip className="w-3.5 h-3.5" />
                  The assignment handout and detailed rubric will be attached as a Word document for students.
                </p>
              )}
            </>
          )}
          <div className="flex justify-end gap-2">
            <button onClick={resetComposer} className="btn-ghost text-xs px-3 py-1.5">Cancel</button>
            <button
              onClick={composerMode === 'new' ? handleCreateNew : handlePost}
              disabled={posting || !title.trim() || (composerMode === 'draft' && selectedDraftId === null)}
              className="btn-primary text-xs px-3.5 py-1.5 disabled:opacity-50"
            >
              {posting ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
              Post Assignment
            </button>
          </div>
        </div>
      )}

      {loading ? (
        <div className="text-center py-8 text-sm text-text-muted">Loading...</div>
      ) : items.length === 0 ? (
        <div className="text-center py-8 text-text-muted text-sm border-2 border-dashed border-border rounded-xl">
          <EmptyStateIllustration className="w-28 h-28 mx-auto mb-2" />
          No assignments posted yet.
        </div>
      ) : (
        <div className="space-y-3">
          {items.map((item) => {
            const isEditing = editingId === item.id;
            const badge = dueBadge(item.due_date, !!item.my_submission);
            const isExpanded = expandedId === item.id;

            return (
              <div key={item.id} className="border border-border rounded-xl p-4">
                {isEditing ? (
                  <div className="space-y-2">
                    <input className="input-light w-full text-sm" value={editTitle} onChange={(e) => setEditTitle(e.target.value)} />
                    <textarea className="input-light w-full resize-none text-sm" rows={2} value={editDescription} onChange={(e) => setEditDescription(e.target.value)} />
                    <div className="grid grid-cols-2 gap-2">
                      <input type="datetime-local" className="input-light w-full text-sm" value={editDueDate} onChange={(e) => setEditDueDate(e.target.value)} />
                      <input type="number" min="0" className="input-light w-full text-sm" value={editPoints} onChange={(e) => setEditPoints(e.target.value)} />
                    </div>
                    <select className="input-light w-full text-sm" value={editConceptId} onChange={(e) => setEditConceptId(e.target.value)}>
                      <option value="">No concept link</option>
                      {editConceptId && !concepts.some((c) => c.id === editConceptId) && (
                        <option value={editConceptId}>{item.concept_name || editConceptId}</option>
                      )}
                      {concepts.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                    </select>
                    <label className="flex items-center gap-2 text-xs font-semibold text-text-secondary cursor-pointer w-fit">
                      <Paperclip className="w-3.5 h-3.5" />
                      <span className="text-primary hover:underline">{item.attachment_filename ? `Replace attachment (${item.attachment_filename})` : 'Add attachment'}</span>
                      <input type="file" className="hidden" onChange={(e) => e.target.files?.[0] && handleReplaceAttachment(item.id, e.target.files[0])} />
                    </label>
                    <div className="flex justify-end gap-2">
                      <button onClick={cancelEdit} className="btn-ghost text-xs px-3 py-1.5"><X className="w-3.5 h-3.5" /> Cancel</button>
                      <button onClick={() => saveEdit(item.id)} disabled={saving} className="btn-primary text-xs px-3 py-1.5 disabled:opacity-50">
                        <Check className="w-3.5 h-3.5" /> Save
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <p className="text-sm font-bold text-text-primary">{item.title}</p>
                        {item.description && <p className="text-xs text-text-secondary mt-1 whitespace-pre-wrap">{item.description}</p>}
                        <div className="flex flex-wrap items-center gap-2 mt-2">
                          {badge && (
                            <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[12px] font-bold border ${badge.className}`}>
                              <Clock className="w-3 h-3" /> {badge.label}
                            </span>
                          )}
                          {item.points !== null && (
                            <span className="text-[12px] font-bold text-text-muted">{item.points} pts</span>
                          )}
                          {item.concept_name && (
                            <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-secondary">
                              <Link2 className="w-3 h-3" /> {item.concept_name}
                            </span>
                          )}
                          {!isTeacher && <StatusChip status={studentStatus(item)} />}
                          {item.attachment_filename && (
                            <button
                              onClick={() => downloadAuthenticated(assignmentService.downloadAttachmentUrl(courseId, item.id), item.attachment_filename!)}
                              className="inline-flex items-center gap-1 text-[12px] font-semibold text-primary hover:underline"
                            >
                              <Paperclip className="w-3 h-3" /> {item.attachment_filename}
                            </button>
                          )}
                        </div>
                      </div>
                      {isTeacher && (
                        <div className="flex items-center gap-1 shrink-0">
                          <button onClick={() => startEdit(item)} className="p-1 text-text-muted hover:text-primary rounded transition-all" title="Edit">
                            <Pencil className="w-3.5 h-3.5" />
                          </button>
                          <button onClick={() => handleDelete(item.id)} className="p-1 text-text-muted hover:text-rose-500 rounded transition-all" title="Delete">
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      )}
                    </div>

                    {/* Teacher sees submission/rubric toggles; student sees their submission status, feedback and upload control. */}
                    {isTeacher ? (
                      <div className="flex items-center gap-4 mt-3">
                        <button
                          onClick={() => toggleSubmissions(item.id)}
                          className="flex items-center gap-1 text-xs font-semibold text-secondary hover:underline"
                        >
                          {isExpanded ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
                          {item.submission_count ?? 0} of {item.enrolled_count ?? item.submission_count ?? 0} turned in
                        </button>
                        {(item.missing_count ?? 0) > 0 && <StatusChip status="Missing" />}
                        {(item.late_count ?? 0) > 0 && <span className="text-[11px] font-bold text-amber-600 dark:text-amber-400">{item.late_count} late</span>}
                        {(item.to_review_count ?? 0) > 0 && <span className="text-[11px] font-bold text-text-muted">{item.to_review_count} to review</span>}
                        {(item.graded_count ?? 0) > 0 && <span className="text-[11px] font-bold text-violet-600 dark:text-violet-400">{item.graded_count} graded</span>}
                        <button
                          onClick={() => toggleRubric(item.id)}
                          className="flex items-center gap-1 text-xs font-semibold text-primary hover:underline"
                        >
                          <ListChecks className="w-3.5 h-3.5" />
                          {rubricOpenId === item.id ? 'Hide rubric' : 'Rubric'}
                          {rubrics[item.id] && <CheckCircle2 className="w-3 h-3 text-emerald-500" />}
                        </button>
                      </div>
                    ) : (
                      <div className="mt-3">
                        {(() => {
                          const mine = item.my_submission;
                          const pastDue = !!item.due_date && parseUtc(item.due_date).getTime() < Date.now();
                          // Work can be changed until the deadline, and never after it has been graded and returned.
                          const canChange = mine ? (mine.grade_status !== 'Approved' && !pastDue) : true;
                          const showBox = !mine || resubmitOpenId === item.id;
                          const mode = submitMode[item.id] || 'file';
                          const draftText = textDrafts[item.id] || '';
                          return (
                            <div className="space-y-2">
                              {mine && (
                                <div className="bg-emerald-50 border border-emerald-200 dark:bg-emerald-500/10 dark:border-emerald-500/20 rounded-lg px-3 py-2 space-y-1.5">
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="flex items-center gap-1.5 text-xs font-semibold text-emerald-700 dark:text-emerald-400">
                                      <CheckCircle2 className="w-3.5 h-3.5" />
                                      {mine.grade_status === 'Approved' ? 'Graded' : mine.is_late ? 'Turned in late' : 'Turned in'}
                                      {mine.file_filename ? ` — ${mine.file_filename}` : ' — typed answer'}
                                      {mine.grade !== null && ` · Grade: ${Math.round(mine.grade)}/100`}
                                      {mine.grade_status === 'PendingReview' && ' · Grading in review'}
                                    </span>
                                    {canChange && resubmitOpenId !== item.id && (
                                      <button onClick={() => setResubmitOpenId(item.id)} className="text-xs font-semibold text-primary hover:underline">
                                        Resubmit
                                      </button>
                                    )}
                                  </div>
                                  {mine.text_body && (
                                    <p className="text-[12px] text-text-secondary whitespace-pre-wrap border-t border-emerald-200/60 dark:border-emerald-500/20 pt-1.5 max-h-40 overflow-y-auto">{mine.text_body}</p>
                                  )}
                                  {!canChange && mine.grade_status !== 'Approved' && (
                                    <p className="text-[11px] text-text-muted">The deadline has passed, so this submission is locked.</p>
                                  )}
                                </div>
                              )}
                              {showBox && (
                                <div className="border border-border rounded-lg p-3 space-y-2">
                                  <div className="flex items-center gap-2">
                                    {([['file', 'Upload file', Upload], ['text', 'Type answer', Type]] as const).map(([m, label, Icon]) => (
                                      <button
                                        key={m}
                                        onClick={() => setSubmitMode((prev) => ({ ...prev, [item.id]: m }))}
                                        className={`flex items-center gap-1.5 text-xs font-semibold px-3 py-1.5 rounded-lg border transition-all ${
                                          mode === m ? 'border-primary/40 bg-primary-muted text-primary' : 'border-border text-text-secondary hover:text-text-primary'
                                        }`}
                                      >
                                        <Icon className="w-3.5 h-3.5" /> {label}
                                      </button>
                                    ))}
                                    {mine && (
                                      <button onClick={() => setResubmitOpenId(null)} className="ml-auto text-xs font-semibold text-text-muted hover:text-text-primary">Cancel</button>
                                    )}
                                  </div>
                                  {mode === 'file' ? (
                                    <label className="flex items-center justify-center gap-2 border-2 border-dashed border-border rounded-lg py-2.5 text-xs font-semibold text-text-secondary hover:border-primary/40 hover:bg-primary-muted/30 cursor-pointer transition-all">
                                      {submittingId === item.id ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
                                      {mine ? 'Choose a replacement file (pdf, docx, …)' : 'Choose a file to submit (pdf, docx, …)'}
                                      <input
                                        type="file" className="hidden"
                                        disabled={submittingId === item.id}
                                        onChange={(e) => e.target.files?.[0] && handleSubmit(item.id, e.target.files[0])}
                                      />
                                    </label>
                                  ) : (
                                    <>
                                      <textarea
                                        className="input-light w-full resize-y text-sm"
                                        rows={6}
                                        placeholder="Type your answer here…"
                                        value={draftText}
                                        onChange={(e) => setTextDrafts((prev) => ({ ...prev, [item.id]: e.target.value }))}
                                      />
                                      <div className="flex items-center justify-between">
                                        <span className="text-[11px] text-text-muted">{draftText.trim() ? draftText.trim().split(/\s+/).length : 0} words</span>
                                        <button
                                          onClick={() => handleSubmit(item.id, { text: draftText })}
                                          disabled={submittingId === item.id || !draftText.trim()}
                                          className="btn-primary text-xs px-3 py-1.5 disabled:opacity-50"
                                        >
                                          {submittingId === item.id ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
                                          {mine ? 'Resubmit' : 'Turn in'}
                                        </button>
                                      </div>
                                    </>
                                  )}
                                </div>
                              )}
                              {mine?.feedback && (
                                <div>
                                  <button
                                    onClick={() => setFeedbackOpenId(feedbackOpenId === mine.id ? null : mine.id)}
                                    className="flex items-center gap-1 text-[12px] font-semibold text-secondary hover:underline"
                                  >
                                    <MessageSquare className="w-3 h-3" />
                                    {feedbackOpenId === mine.id ? 'Hide feedback' : 'View feedback'}
                                  </button>
                                  {feedbackOpenId === mine.id && <StudentFeedbackPanel sub={mine} courseId={courseId} />}
                                  {feedbackOpenId === mine.id && <MisconceptionList items={mine.misconceptions} audience="student" />}
                                </div>
                              )}
                            </div>
                          );
                        })()}
                      </div>
                    )}

                    {isTeacher && rubricOpenId === item.id && (
                      <div className="mt-3 border-t border-border pt-3 space-y-3">
                        <p className="text-[11px] text-text-muted">
                          One shared rubric grades every student's submission to this assignment - editing it here
                          changes how the whole class is graded, not just one student.
                        </p>
                        {rubricLoading ? (
                          <p className="text-xs text-text-muted">Loading rubric...</p>
                        ) : (
                          <>
                            {rubricDraft.length === 0 ? (
                              <button
                                onClick={() => handleGenerateRubric(item.id)}
                                disabled={rubricGenerating}
                                className="btn-primary text-xs px-3 py-1.5 disabled:opacity-50"
                              >
                                {rubricGenerating
                                  ? <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                                  : <Sparkles className="w-3.5 h-3.5" />}
                                Generate rubric with AI
                              </button>
                            ) : (
                              <div className="space-y-2">
                                {rubricDraft.map((c, i) => (
                                  <div key={c.id ?? `new-${i}`} className="bg-background border border-border rounded-lg p-2.5 space-y-1.5">
                                    <div className="flex items-center gap-2">
                                      <input
                                        className="input-light flex-1 text-xs py-1"
                                        placeholder="Criterion title"
                                        value={c.title}
                                        onChange={(e) => updateDraftCriterion(i, { title: e.target.value })}
                                      />
                                      <input
                                        type="number" min="0"
                                        className="input-light w-16 text-xs py-1"
                                        value={c.max_points}
                                        onChange={(e) => updateDraftCriterion(i, { max_points: parseFloat(e.target.value) || 0 })}
                                      />
                                      <button onClick={() => removeDraftCriterion(i)} className="p-1 text-text-muted hover:text-rose-500" title="Remove criterion">
                                        <X className="w-3.5 h-3.5" />
                                      </button>
                                    </div>
                                    <textarea
                                      className="input-light w-full resize-none text-xs"
                                      rows={1}
                                      placeholder="What earns full marks (optional)"
                                      value={c.description || ''}
                                      onChange={(e) => updateDraftCriterion(i, { description: e.target.value })}
                                    />
                                    {clos.length > 0 && (
                                      <div className="flex items-center gap-1.5">
                                        <Target className="w-3 h-3 text-text-muted shrink-0" />
                                        <select
                                          className="input-light text-xs py-1"
                                          value={c.clo_id ?? ''}
                                          onChange={(e) => updateDraftCriterion(i, { clo_id: e.target.value ? Number(e.target.value) : null })}
                                        >
                                          <option value="">No CLO link</option>
                                          {clos.map((clo) => (
                                            <option key={clo.id} value={clo.id}>{clo.code} — {clo.title}</option>
                                          ))}
                                        </select>
                                      </div>
                                    )}
                                    <div className="pl-2 border-l-2 border-border space-y-1">
                                      {c.levels.map((lv, li) => (
                                        <div key={li} className="flex items-center gap-1.5">
                                          <input
                                            className="input-light flex-1 text-[11px] py-0.5"
                                            placeholder="Level label (e.g. Excellent)"
                                            value={lv.label}
                                            onChange={(e) => updateDraftLevel(i, li, { label: e.target.value })}
                                          />
                                          <input
                                            type="number" min="0" max={c.max_points}
                                            className="input-light w-14 text-[11px] py-0.5"
                                            value={lv.points}
                                            onChange={(e) => updateDraftLevel(i, li, { points: parseFloat(e.target.value) || 0 })}
                                          />
                                          <button onClick={() => removeDraftLevel(i, li)} className="p-0.5 text-text-muted hover:text-rose-500" title="Remove level">
                                            <X className="w-3 h-3" />
                                          </button>
                                        </div>
                                      ))}
                                      <button onClick={() => addDraftLevel(i)} className="flex items-center gap-1 text-[11px] font-semibold text-secondary hover:underline">
                                        <Plus className="w-3 h-3" /> Add performance level
                                      </button>
                                    </div>
                                  </div>
                                ))}
                                <div className="flex items-center justify-between">
                                  <button onClick={addDraftCriterion} className="flex items-center gap-1 text-[12px] font-semibold text-secondary hover:underline">
                                    <Plus className="w-3.5 h-3.5" /> Add criterion
                                  </button>
                                  <span className={`text-[12px] font-bold ${rubricTotal === (item.points || rubricTotal) ? 'text-text-muted' : 'text-amber-600 dark:text-amber-400'}`}>
                                    Total: {rubricTotal} pts{item.points ? ` (assignment worth ${item.points})` : ''}
                                  </span>
                                </div>
                                <div className="flex justify-end gap-2">
                                  <button
                                    onClick={() => handleGenerateRubric(item.id)}
                                    disabled={rubricGenerating}
                                    className="btn-ghost text-[12px] px-2.5 py-1 disabled:opacity-50"
                                  >
                                    {rubricGenerating ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                                    Regenerate
                                  </button>
                                  <button
                                    onClick={() => saveDraftRubric(item.id)}
                                    disabled={rubricSaving}
                                    className="btn-primary text-[12px] px-2.5 py-1 disabled:opacity-50"
                                  >
                                    {rubricSaving ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Check className="w-3.5 h-3.5" />}
                                    Save rubric
                                  </button>
                                </div>
                              </div>
                            )}
                          </>
                        )}
                      </div>
                    )}

                    {isTeacher && isExpanded && (
                      <div className="mt-3 border-t border-border pt-3 space-y-2">
                        {/* Status board: who turned it in, who is missing or late, who is graded. */}
                        {rosters[item.id] && (
                          <div className="bg-background border border-border rounded-lg p-2.5 space-y-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <Users className="w-3.5 h-3.5 text-text-muted" />
                              {(['Submitted', 'Late', 'Missing', 'Assigned', 'Graded'] as RosterStatus[]).map((st) => {
                                const n = rosters[item.id].filter((r) => r.status === st).length;
                                return n > 0 ? <span key={st} className="inline-flex items-center gap-1"><StatusChip status={st} /><span className="text-[11px] font-bold text-text-muted">{n}</span></span> : null;
                              })}
                              <button
                                onClick={() => { setReassignId(reassignId === item.id ? null : item.id); setReassignDate(item.due_date ? toDatetimeLocalValue(item.due_date) : ''); setReopenIds([]); }}
                                className="ml-auto flex items-center gap-1 text-[12px] font-semibold text-primary hover:underline"
                              >
                                <CalendarClock className="w-3.5 h-3.5" /> Reassign
                              </button>
                            </div>
                            {rosters[item.id].filter((r) => r.status === 'Missing' || r.status === 'Assigned').length > 0 && (
                              <p className="text-[12px] text-text-secondary">
                                <span className="font-semibold text-text-primary">Not turned in:</span>{' '}
                                {rosters[item.id].filter((r) => r.status === 'Missing' || r.status === 'Assigned').map((r) => r.student_name).join(', ')}
                              </p>
                            )}
                            {reassignId === item.id && (
                              <div className="border-t border-border pt-2 space-y-2">
                                <p className="text-[11px] text-text-muted">Set a new deadline for the class. Tick students whose returned work should be reopened so they can revise and resubmit.</p>
                                <input type="datetime-local" className="input-light text-sm" value={reassignDate} onChange={(e) => setReassignDate(e.target.value)} />
                                {rosters[item.id].filter((r) => r.status === 'Graded').map((r) => (
                                  <label key={r.student_id} className="flex items-center gap-2 text-xs text-text-secondary cursor-pointer">
                                    <input
                                      type="checkbox" checked={reopenIds.includes(r.student_id)}
                                      onChange={(e) => setReopenIds((prev) => e.target.checked ? [...prev, r.student_id] : prev.filter((x) => x !== r.student_id))}
                                    />
                                    Reopen {r.student_name}'s returned work
                                  </label>
                                ))}
                                <div className="flex justify-end gap-2">
                                  <button onClick={() => setReassignId(null)} className="btn-ghost text-[12px] px-2.5 py-1">Cancel</button>
                                  <button onClick={() => handleReassign(item.id)} disabled={reassigning || !reassignDate} className="btn-primary text-[12px] px-2.5 py-1 disabled:opacity-50">
                                    {reassigning ? 'Saving…' : 'Reassign'}
                                  </button>
                                </div>
                              </div>
                            )}
                          </div>
                        )}
                        {!submissions[item.id] ? (
                          <p className="text-xs text-text-muted">Loading submissions...</p>
                        ) : submissions[item.id].length === 0 ? (
                          <div className="text-xs text-text-muted text-center py-2">
                            <EmptyStateIllustration className="w-14 h-14 mx-auto mb-1" />
                            No submissions yet.
                          </div>
                        ) : (
                          <>
                          {/* Class-wide misconceptions (AI) and the similar-assignment re-check control. */}
                          <div className="flex items-center justify-between gap-2">
                            <p className="text-[11px] font-bold text-text-secondary uppercase tracking-wider">{submissions[item.id].length} submission(s)</p>
                            {submissions[item.id].filter((s) => s.grade_status === 'PendingReview').length > 0 && (
                              <button
                                onClick={() => handleApproveAll(item.id, submissions[item.id].filter((s) => s.grade_status === 'PendingReview').length)}
                                disabled={approvingAllId === item.id}
                                className="btn-primary text-[12px] px-2.5 py-1 disabled:opacity-50"
                                title="Approve every AI-graded submission as drafted"
                              >
                                {approvingAllId === item.id ? 'Approving…' : `Approve all AI grades (${submissions[item.id].filter((s) => s.grade_status === 'PendingReview').length})`}
                              </button>
                            )}
                            <button
                              onClick={() => handleCheckSimilarity(item.id)}
                              disabled={checkingSimilarityId === item.id}
                              className="flex items-center gap-1 text-[12px] font-semibold text-primary hover:underline disabled:opacity-50"
                              title="Compare all submissions for copied wording"
                            >
                              {checkingSimilarityId === item.id ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <ShieldAlert className="w-3.5 h-3.5" />}
                              Check similarity
                            </button>
                          </div>
                          {(classMisconceptions[item.id] || []).length > 0 && (
                            <div className="bg-amber-50 border border-amber-200 dark:bg-amber-500/10 dark:border-amber-500/20 rounded-lg p-2.5 space-y-1">
                              <p className="flex items-center gap-1 text-[11px] font-bold text-amber-700 dark:text-amber-400 uppercase tracking-wider">
                                <Lightbulb className="w-3.5 h-3.5" /> Common misconceptions in this class
                              </p>
                              {classMisconceptions[item.id].map((g) => (
                                <p key={g.concept_name} className="text-[12px] text-text-secondary">
                                  <span className="font-semibold text-text-primary">{g.concept_name}</span> — {g.count} student{g.count === 1 ? '' : 's'}: {g.examples[0]?.misconception}
                                </p>
                              ))}
                            </div>
                          )}
                          {submissions[item.id].map((sub) => (
                            <div key={sub.id} className="bg-background rounded-lg px-3 py-2 space-y-2">
                              <div className="flex items-center justify-between gap-2">
                                <div className="min-w-0">
                                  <p className="text-xs font-semibold text-text-primary truncate">
                                    {sub.student_name}{' '}
                                    <StatusChip status={sub.grade_status === 'Approved' ? 'Graded' : sub.is_late ? 'Late' : 'Submitted'} />
                                  </p>
                                  <p className="text-[11px] text-text-muted truncate">
                                    {sub.file_filename || 'Typed answer'} {sub.is_late && <span className="text-rose-500 dark:text-rose-400 font-bold">· LATE</span>}
                                    {sub.grade !== null && <span className="ml-1.5 font-bold text-secondary">· {Math.round(sub.grade)}/100</span>}
                                    {sub.grade_status === 'PendingReview' && (
                                      <span className="ml-1.5 font-bold text-amber-600 dark:text-amber-400">· Pending review</span>
                                    )}
                                  </p>
                                  <SimilarityBadge report={sub.similarity} />
                                </div>
                                <div className="flex items-center gap-1 shrink-0">
                                  <button
                                    onClick={() => handleGrade(item.id, sub.id)}
                                    disabled={gradingSubmissionId === sub.id}
                                    className="flex items-center gap-1 text-[12px] font-semibold text-primary hover:underline disabled:opacity-50"
                                    title="Grade with AI"
                                  >
                                    {gradingSubmissionId === sub.id
                                      ? <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                                      : <Sparkles className="w-3.5 h-3.5" />}
                                    {sub.grade !== null ? 'Re-grade' : 'Grade'}
                                  </button>
                                  <button
                                    onClick={() => downloadAuthenticated(assignmentService.downloadSubmissionUrl(courseId, item.id, sub.id), sub.file_filename || 'typed-answer.txt')}
                                    className="p-1.5 text-text-muted hover:text-primary hover:bg-primary-muted rounded-lg transition-all"
                                    title="Download submission"
                                  >
                                    <Download className="w-3.5 h-3.5" />
                                  </button>
                                </div>
                              </div>

                              {sub.text_body && (
                                <div>
                                  <button onClick={() => setAnswerOpenId(answerOpenId === sub.id ? null : sub.id)} className="flex items-center gap-1 text-[12px] font-semibold text-secondary hover:underline">
                                    <Type className="w-3 h-3" /> {answerOpenId === sub.id ? 'Hide answer' : 'Read typed answer'}
                                  </button>
                                  {answerOpenId === sub.id && (
                                    <div className="mt-1 bg-surface border border-border rounded-lg p-2.5 text-[12px] text-text-secondary whitespace-pre-wrap max-h-64 overflow-y-auto">{sub.text_body}</div>
                                  )}
                                </div>
                              )}
                              {sub.feedback && editingGradeId !== sub.id && <FeedbackCard text={sub.feedback} grade={sub.grade} />}
                                              {editingGradeId !== sub.id && <MisconceptionList items={sub.misconceptions} audience="teacher" />}
                              <VivaPanel courseId={courseId} assignmentId={item.id} sub={sub}
                                onUpdated={(u) => setSubmissions((prev) => ({ ...prev, [item.id]: (prev[item.id] || []).map((x) => (x.id === u.id ? u : x)) }))} />

                              {sub.grade_status === 'PendingReview' && editingGradeId !== sub.id && (
                                <div className="space-y-1.5">
                                  {sub.rubric_scores?.map((cs) => {
                                    const criterion = rubrics[item.id]?.criteria.find((c) => c.id === cs.criterion_id);
                                    if (!criterion || criterion.levels.length === 0) return null;
                                    const currentLevelId = levelOverrides[sub.id]?.[cs.criterion_id] ?? cs.level_id ?? '';
                                    return (
                                      <div key={cs.criterion_id} className="flex items-center justify-between gap-2 text-[11px]">
                                        <span className="text-text-muted truncate">{cs.title}</span>
                                        <select
                                          className="input-light text-[11px] py-0.5 shrink-0"
                                          value={currentLevelId}
                                          onChange={(e) => {
                                            const levelId = Number(e.target.value);
                                            setLevelOverrides((prev) => ({
                                              ...prev,
                                              [sub.id]: { ...(prev[sub.id] || {}), [cs.criterion_id]: levelId },
                                            }));
                                          }}
                                        >
                                          {criterion.levels.map((lv) => (
                                            <option key={lv.id} value={lv.id}>{lv.label} ({lv.points}pts)</option>
                                          ))}
                                        </select>
                                      </div>
                                    );
                                  })}
                                  <div className="flex justify-end gap-2">
                                    <button
                                      onClick={() => handleReject(item.id, sub.id)}
                                      disabled={rejectingId === sub.id || approvingId === sub.id}
                                      className="btn-ghost text-[12px] px-2.5 py-1 disabled:opacity-50"
                                    >
                                      Reject
                                    </button>
                                    <button
                                      onClick={() => handleApprove(item.id, sub.id)}
                                      disabled={approvingId === sub.id || rejectingId === sub.id}
                                      className="btn-primary text-[12px] px-2.5 py-1 disabled:opacity-50"
                                    >
                                      {approvingId === sub.id ? 'Returning...' : 'Approve & return'}
                                    </button>
                                  </div>
                                </div>
                              )}

                              {editingGradeId === sub.id ? (
                                <div className="space-y-1.5">
                                  <div className="flex items-center gap-2">
                                    <label className="text-[11px] font-semibold text-text-muted">Grade (0-100)</label>
                                    <input
                                      type="number" min="0" max="100"
                                      className="input-light w-20 text-xs py-1"
                                      value={editGradeValue}
                                      onChange={(e) => setEditGradeValue(e.target.value)}
                                    />
                                  </div>
                                  <textarea
                                    className="input-light w-full resize-none text-xs"
                                    rows={3}
                                    placeholder="Feedback"
                                    value={editFeedbackValue}
                                    onChange={(e) => setEditFeedbackValue(e.target.value)}
                                  />
                                  <div className="flex justify-end gap-2">
                                    <button onClick={() => setEditingGradeId(null)} className="btn-ghost text-[12px] px-2.5 py-1">Cancel</button>
                                    <button
                                      onClick={() => saveGradeOverride(item.id, sub.id)}
                                      disabled={savingGrade}
                                      className="btn-primary text-[12px] px-2.5 py-1 disabled:opacity-50"
                                    >
                                      Save
                                    </button>
                                  </div>
                                </div>
                              ) : (
                                <button
                                  onClick={() => startEditGrade(sub)}
                                  className="flex items-center gap-1 text-[12px] font-semibold text-text-muted hover:text-secondary"
                                >
                                  <Pencil className="w-3 h-3" /> {sub.grade_status === 'Approved' ? 'Edit grade & feedback' : 'Grade & return with feedback'}
                                </button>
                              )}
                            </div>
                          ))}
                          </>
                        )}
                      </div>
                    )}
                  </>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
