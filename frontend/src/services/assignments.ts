import api, { API_URL } from './http';

// Shape returned by /courses/{id}/assignments - matches backend/app/assignments/schemas.py
export interface SubmissionSummary {
  id: number;
  // Exactly one of these is set: an uploaded file, or the student's typed answer.
  file_filename: string | null;
  text_body?: string | null;
  submitted_at: string;
  is_late: boolean;
  grade: number | null;
  feedback: string | null;
  // "Ungraded" | "PendingReview" | "Approved" - grade/feedback above are only
  // ever populated here once this is "Approved" (see backend _student_facing_submission).
  grade_status: 'Ungraded' | 'PendingReview' | 'Approved';
  // AI-detected misconceptions; only present once the teacher approved the grade.
  misconceptions?: Misconception[] | null;
  // Approved grades only: per-criterion breakdown and per-concept results with the
  // approved study material to revise (see backend _concept_feedback).
  rubric_scores?: RubricCriterionScore[] | null;
  concept_feedback?: ConceptFeedback[] | null;
}

// A course file (and chapter/page) that covers a concept - "Review in lecture: PF_CH01.pdf, Chapter 2".
export interface LectureSource {
  file_id: number;
  filename: string;
  chapter_number: number | null;
  chapter_title: string | null;
  page_number: number | null;
  excerpt: string;
  label: string;
  url: string; // API path of the authenticated file download, e.g. /files/12
}

export interface ConceptFeedback {
  concept_node_id: string;
  concept_name: string;
  score: number;
  weak: boolean;
  materials: { content_id: number; content_type: string; title: string; slide?: number }[];
  /** Week the concept is taught in, when the schedule says so. */
  taught_in?: string | null;
  sources?: LectureSource[];
}

// A genuine conceptual error the AI found in a submission, with the correct idea.
export interface Misconception {
  concept_name: string;
  misconception: string;
  correction: string;
}

// One close match found by the similar-assignment check (teacher-only).
export interface SimilarityMatch {
  submission_id: number;
  student_id: number;
  student_name: string | null;
  assignment_id: number;
  same_assignment: boolean;
  other_course?: boolean; // matched a student in another section or earlier term (name hidden)
  score: number; // 0-1 share of wording in common
}

// Similar-assignment report stored on a submission (teacher-only).
export interface SimilarityReport {
  level: 'none' | 'low' | 'medium' | 'high';
  max_score: number;
  matches: SimilarityMatch[];
  /** How much of the wording appears word-for-word in the course's own files. */
  material?: { level: 'none' | 'low' | 'medium' | 'high'; max_score: number; matches: { file_name: string; score: number }[] };
  /** Free local style check for AI-like writing: indicators only, never proof. */
  ai_style?: { level: 'none' | 'low' | 'medium'; signals: string[] };
  /** Result of the optional web search for copied sentences. */
  web?: { checked_at: string; searched: number; level: 'none' | 'medium' | 'high'; matches: { sentence: string; url: string; title: string }[]; note?: string | null } | null;
  checked_at?: string;
  note?: string;
}

export interface VivaRecord {
  questions?: { question: string; listen_for?: string }[];
  marks?: number | null;
  max_marks?: number | null;
  notes?: string;
  held?: boolean;
  held_at?: string | null;
  /** % of the final grade the viva counts for. */
  weight?: number | null;
  written_grade?: number | null;
  counted?: boolean;
}

// Class-wide misconceptions for one concept.
export interface MisconceptionGroup {
  concept_name: string;
  count: number;
  examples: { student_name: string | null; misconception: string; correction: string }[];
}

// An assignment, including the student's own submission or the teacher's submission count.
export interface AssignmentItem {
  id: number;
  course_id: number;
  teacher_id: number;
  teacher_name: string | null;
  title: string;
  description: string | null;
  due_date: string | null;
  points: number | null;
  attachment_filename: string | null;
  concept_node_id?: string | null;
  concept_name?: string | null;
  created_at: string;
  updated_at: string | null;
  my_submission: SubmissionSummary | null;
  submission_count: number | null;
  // Teacher-only roll-up for the status chips.
  enrolled_count?: number | null;
  missing_count?: number | null;
  late_count?: number | null;
  to_review_count?: number | null;
  graded_count?: number | null;
}

// Where one enrolled student stands on an assignment (teacher's status board).
export type RosterStatus = 'Assigned' | 'Missing' | 'Submitted' | 'Late' | 'Graded';

export interface RosterEntry {
  student_id: number;
  student_name: string | null;
  student_email: string | null;
  status: RosterStatus;
  submission: SubmissionItem | null;
}

// Points awarded for one rubric criterion in a graded submission.
export interface RubricCriterionScore {
  criterion_id: number;
  title: string;
  points_earned: number;
  max_points: number;
  clo_id: number | null;
  feedback: string;
  // Set only when the criterion has performance levels and one was picked (by
  // the AI, or by a teacher's override at approval) - see grading_service.py.
  level_id?: number | null;
  level_label?: string | null;
}

// A student submission as seen by the teacher, with grade and rubric breakdown.
export interface SubmissionItem {
  id: number;
  assignment_id: number;
  student_id: number;
  student_name: string | null;
  student_email: string | null;
  file_filename: string | null;
  text_body?: string | null;
  submitted_at: string;
  is_late: boolean;
  grade: number | null;
  feedback: string | null;
  // Per-criterion breakdown from the assignment's rubric, if one exists and was
  // used for this grading pass. Null when the assignment has no rubric.
  rubric_scores: RubricCriterionScore[] | null;
  // "Ungraded" | "PendingReview" | "Approved" - teacher-facing, so unlike the
  // student's SubmissionSummary, grade/feedback here are always the real values
  // regardless of status (the teacher IS the reviewer the gate exists for).
  grade_status: 'Ungraded' | 'PendingReview' | 'Approved';
  // Similar-assignment report; null until the background check has run.
  similarity?: SimilarityReport | null;
  // Teacher's viva record: questions to ask, marks and notes.
  viva?: VivaRecord | null;
  // AI-detected misconceptions (approved list, or the pending AI draft's).
  misconceptions?: Misconception[] | null;
}

// One performance level of an analytic-rubric criterion (e.g. "Excellent" =
// 30pts) - matches backend/app/assignments/schemas.py RubricLevelIn/Out.
export interface RubricLevel {
  id?: number;
  label: string;
  points: number;
  description: string | null;
}

// One row of a Rubric, as the teacher edits/saves it - matches
// backend/app/assignments/schemas.py RubricCriterionIn/Out.
export interface RubricCriterion {
  id?: number;
  title: string;
  description: string | null;
  max_points: number;
  clo_id: number | null;
  clo_code?: string | null;
  order_index?: number;
  levels: RubricLevel[];
}

// A grading rubric attached to an assignment.
export interface Rubric {
  id: number;
  assignment_id: number;
  status: 'Draft' | 'Published';
  criteria: RubricCriterion[];
  total_points: number;
  created_at: string;
  updated_at: string | null;
}

// Assignments (Classwork) Services
export const assignmentService = {
  // Lists assignments for a course.
  list: async (courseId: number): Promise<AssignmentItem[]> => {
    const res = await api.get(`/courses/${courseId}/assignments`);
    return res.data;
  },
  // Creates an assignment (optional attachment).
  create: async (
    courseId: number,
    data: {
      title: string; description?: string; due_date?: string; points?: number; file?: File;
      concept_node_id?: string; concept_name?: string;
    }
  ): Promise<AssignmentItem> => {
    const formData = new FormData();
    formData.append('title', data.title);
    if (data.concept_node_id) formData.append('concept_node_id', data.concept_node_id);
    if (data.concept_name) formData.append('concept_name', data.concept_name);
    if (data.description) formData.append('description', data.description);
    if (data.due_date) formData.append('due_date', data.due_date);
    if (data.points !== undefined) formData.append('points', String(data.points));
    if (data.file) formData.append('file', data.file);
    const res = await api.post(`/courses/${courseId}/assignments`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 60000,
    });
    return res.data;
  },
  // Edits an assignment.
  update: async (
    courseId: number,
    assignmentId: number,
    data: {
      title?: string; description?: string; due_date?: string; points?: number; clear_due_date?: boolean;
      concept_node_id?: string; concept_name?: string;
    }
  ): Promise<AssignmentItem> => {
    const res = await api.patch(`/courses/${courseId}/assignments/${assignmentId}`, data);
    return res.data;
  },
  // Teacher: attach or swap the reference file after posting.
  replaceAttachment: async (courseId: number, assignmentId: number, file: File): Promise<AssignmentItem> => {
    const formData = new FormData();
    formData.append('file', file);
    const res = await api.post(`/courses/${courseId}/assignments/${assignmentId}/attachment`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' }, timeout: 60000,
    });
    return res.data;
  },
  // Teacher: new deadline for the class; optionally reopen returned work for some students.
  reassign: async (
    courseId: number, assignmentId: number, data: { due_date: string; reopen_student_ids?: number[] }
  ): Promise<AssignmentItem> => {
    const res = await api.post(`/courses/${courseId}/assignments/${assignmentId}/reassign`, data);
    return res.data;
  },
  // Teacher: every enrolled student with their status (Assigned/Missing/Submitted/Late/Graded).
  roster: async (courseId: number, assignmentId: number): Promise<RosterEntry[]> => {
    const res = await api.get(`/courses/${courseId}/assignments/${assignmentId}/roster`, { cache: false } as any);
    return res.data;
  },
  // Deletes an assignment.
  remove: async (courseId: number, assignmentId: number): Promise<void> => {
    await api.delete(`/courses/${courseId}/assignments/${assignmentId}`);
  },
  // Builds the attachment download URL.
  downloadAttachmentUrl: (courseId: number, assignmentId: number) =>
    `${API_URL}/courses/${courseId}/assignments/${assignmentId}/download`,
  // Student hands in work: an uploaded file OR typed text (exactly one).
  submit: async (courseId: number, assignmentId: number, work: File | { text: string }): Promise<SubmissionSummary> => {
    const formData = new FormData();
    if (work instanceof File) formData.append('file', work);
    else formData.append('text', work.text);
    const res = await api.post(`/courses/${courseId}/assignments/${assignmentId}/submit`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 60000,
    });
    return res.data;
  },
  // Teacher: lists submissions for an assignment.
  listSubmissions: async (courseId: number, assignmentId: number): Promise<SubmissionItem[]> => {
    const res = await api.get(`/courses/${courseId}/assignments/${assignmentId}/submissions`);
    return res.data;
  },
  // Teacher: re-runs the similar-assignment check for all submissions of an assignment.
  checkSimilarity: async (courseId: number, assignmentId: number): Promise<SubmissionItem[]> => {
    const res = await api.post(`/courses/${courseId}/assignments/${assignmentId}/similarity/check`, null, { timeout: 120000 });
    return res.data;
  },
  // Teacher: approves every pending AI grade of an assignment as drafted.
  approveAllGrades: async (courseId: number, assignmentId: number): Promise<SubmissionItem[]> => {
    const res = await api.post(`/courses/${courseId}/assignments/${assignmentId}/grades/approve-all`, null, { timeout: 120000 });
    return res.data;
  },
  // Teacher: searches the web for a few sentences of one submission (free Google search, a few queries).
  webCheck: async (courseId: number, assignmentId: number, submissionId: number): Promise<SubmissionItem> => {
    const res = await api.post(`/courses/${courseId}/assignments/${assignmentId}/submissions/${submissionId}/web-check`, null, { timeout: 60000 });
    return res.data;
  },
  // Teacher: drafts viva questions about one student's own submission (one AI call).
  vivaQuestions: async (courseId: number, assignmentId: number, submissionId: number): Promise<SubmissionItem> => {
    const res = await api.post(`/courses/${courseId}/assignments/${assignmentId}/submissions/${submissionId}/viva/questions`, null, { timeout: 120000 });
    return res.data;
  },
  // Teacher: saves viva marks, notes and the held flag.
  saveViva: async (courseId: number, assignmentId: number, submissionId: number, body: Partial<VivaRecord>): Promise<SubmissionItem> => {
    const res = await api.put(`/courses/${courseId}/assignments/${assignmentId}/submissions/${submissionId}/viva`, body);
    return res.data;
  },
  // Teacher: class-wide misconceptions grouped by concept.
  listMisconceptions: async (courseId: number, assignmentId: number): Promise<MisconceptionGroup[]> => {
    const res = await api.get(`/courses/${courseId}/assignments/${assignmentId}/misconceptions`, { cache: false } as any);
    return res.data;
  },
  // Builds the submission download URL.
  downloadSubmissionUrl: (courseId: number, assignmentId: number, submissionId: number) =>
    `${API_URL}/courses/${courseId}/assignments/${assignmentId}/submissions/${submissionId}/download`,
  // AI concept-level grading - extracts the submission's text, compares it against
  // the course's knowledge-graph concepts, and returns a grade + explainable
  // per-concept feedback (see backend/app/assignments/grading_service.py). Safe to
  // call again on the same submission (e.g. after a resubmission).
  gradeSubmission: async (courseId: number, assignmentId: number, submissionId: number): Promise<SubmissionItem> => {
    const res = await api.post(
      `/courses/${courseId}/assignments/${assignmentId}/submissions/${submissionId}/grade`,
      undefined,
      { timeout: 60000 } // AI grading call can take longer than the default timeout
    );
    return res.data;
  },
  // Teacher review/approval step - replaces the AI-suggested grade/feedback with
  // the teacher's own final call. Immediately Approved, no further gate.
  overrideGrade: async (
    courseId: number, assignmentId: number, submissionId: number, data: { grade: number; feedback: string }
  ): Promise<SubmissionItem> => {
    const res = await api.patch(
      `/courses/${courseId}/assignments/${assignmentId}/submissions/${submissionId}/grade`, data
    );
    return res.data;
  },
  // Approves a PendingReview AI grade, making it visible to the student and
  // running its downstream side effects (CLO/PLO attainment, ConceptMastery,
  // gamification points, notification). criterion_levels lets the teacher
  // override which level the AI picked for one or more criteria before approving.
  approveGrade: async (
    courseId: number, assignmentId: number, submissionId: number,
    data?: { criterion_levels?: { criterion_id: number; level_id: number }[]; overall_feedback?: string }
  ): Promise<SubmissionItem> => {
    const res = await api.post(
      `/courses/${courseId}/assignments/${assignmentId}/submissions/${submissionId}/grade/approve`, data
    );
    return res.data;
  },
  // Discards a PendingReview AI grade entirely, resetting the submission back to Ungraded.
  rejectGrade: async (
    courseId: number, assignmentId: number, submissionId: number
  ): Promise<SubmissionItem> => {
    const res = await api.post(
      `/courses/${courseId}/assignments/${assignmentId}/submissions/${submissionId}/grade/reject`
    );
    return res.data;
  },
  // AI-drafts a rubric from the assignment brief + course concepts/CLOs + retrieved
  // course material, and saves it immediately as "Draft" so the teacher can edit
  // real rows (see saveRubric) rather than a throwaway preview with no ids.
  generateRubric: async (courseId: number, assignmentId: number): Promise<Rubric> => {
    const res = await api.post(
      `/courses/${courseId}/assignments/${assignmentId}/rubric/generate`, undefined, { timeout: 60000 }
    );
    return res.data;
  },
  // Gets the rubric, or null if none exists (404).
  getRubric: async (courseId: number, assignmentId: number): Promise<Rubric | null> => {
    try {
      const res = await api.get(`/courses/${courseId}/assignments/${assignmentId}/rubric`);
      return res.data;
    } catch (e: any) {
      if (e?.response?.status === 404) return null;
      throw e;
    }
  },
  // Full replace of the rubric's criteria - the teacher's edited/approved version.
  // status='Published' (the default) is what grading actually reads; 'Draft' keeps
  // it as a work-in-progress that grading ignores.
  saveRubric: async (
    courseId: number, assignmentId: number, criteria: RubricCriterion[], status: 'Draft' | 'Published' = 'Published'
  ): Promise<Rubric> => {
    const res = await api.put(`/courses/${courseId}/assignments/${assignmentId}/rubric`, { criteria, status });
    return res.data;
  },
  // Deletes the rubric.
  deleteRubric: async (courseId: number, assignmentId: number): Promise<void> => {
    await api.delete(`/courses/${courseId}/assignments/${assignmentId}/rubric`);
  },
};
