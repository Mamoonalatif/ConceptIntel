import api, { API_URL } from './http';

// Shape returned by /courses/{id}/content/* - matches backend/app/content_generation/schemas.py
export interface GeneratedContentItem {
  id: number;
  course_id: number;
  concept_node_id: string;
  concept_name: string;
  content_type: 'flashcard' | 'mcq' | 'quiz' | 'study_guide' | 'assignment' | 'slides';
  title: string;
  payload: any; // shape depends on content_type - see backend GeneratedContent docstring
  difficulty: 'Easy' | 'Medium' | 'Hard';
  // How many course-material excerpts this item was generated from. 0 means it was
  // written from the concept description alone, which the review UI surfaces so a
  // teacher knows how much to scrutinise it.
  grounded_excerpts: number;
  /** Language the learner-facing text is written in. Drives the read-aloud voice. */
  language: string;
  /** Course Learning Outcome this item was generated to support, if the teacher
   *  picked one from the "Link to CLO" dropdown at generation time. */
  clo_id: number | null;
  clo_code: string | null;
  /** content_type === 'assignment' only: the real Assignment row this draft was
   *  turned into, if any (see backend Assignment.source_content_id). This is the
   *  only reliable "has this already become a real assignment?" signal - status
   *  alone is ambiguous (it's also set to 'Approved' by the same action that
   *  creates the Assignment, so a draft whose creation never actually happened
   *  can look identical to one that has it). */
  assignment_id: number | null;
  status: 'PendingReview' | 'Approved' | 'Rejected';
  created_by_teacher_id: number;
  reviewed_by_id: number | null;
  reviewed_at: string | null;
  review_notes: string | null;
  created_at: string;
}

/** One student's attempt at a generated quiz set - teacher-facing results view. */

export interface ContentAttemptSummary {
  id: number;
  student_id: number;
  student_name: string | null;
  score: number;
  correct_count: number;
  total_count: number;
  completed_at: string;
}

// Result of submitting a generated quiz.
export interface QuizResult {
  score: number;
  correct_count: number;
  total_count: number;
  per_question: Array<{
    question: string; your_answer: number; correct_index: number; correct: boolean; explanation: string;
  }>;
}

// Shape returned by GET /courses/{id}/content-concepts - concepts shaped for a picker,
// with each concept's direct prerequisites already resolved so the UI can offer
// "generate for the parent concept instead" without another round-trip.
export interface GeneratableConcept {
  id: string;
  name: string;
  description: string;
  difficulty: 'Easy' | 'Medium' | 'Hard';
  importance_score: number;
  parents: Array<{ id: string; name: string }>;
  has_parent: boolean;
}

/** A background generation job - what the progress modal polls. */

export interface GenerationJob {
  id: number;
  course_id: number;
  status: 'Queued' | 'Running' | 'Completed' | 'Failed';
  stage: string | null;
  concept_name: string | null;
  content_type: string;
  difficulty: string;
  result_content_id: number | null;
  error_message: string | null;
  created_at: string;
  completed_at: string | null;
}

/** The shapes of question a teacher can ask for. Must match QUESTION_STYLES in
 *  backend/app/content_generation/schemas.py - the API rejects anything else. */

export type QuestionStyle = 'recall' | 'application' | 'true_false' | 'fill_blank' | 'analysis';

/** One generation request. Shared by the synchronous and queued endpoints, which take
 *  the same body - keeping one type stops the two drifting apart, which is how the
 *  synchronous path ended up silently ignoring language and source_text. */

export interface GenerateContentPayload {
  concept_node_id: string;
  /** More concepts covered by the same item (e.g. one assignment across several topics). */
  extra_concept_ids?: string[];
  concept_name: string;
  content_type: string;
  question_count?: number;
  card_count?: number;
  difficulty?: 'Easy' | 'Medium' | 'Hard';
  // Which concept(s) the material covers. The client always sends the concept the
  // teacher is looking at; the backend resolves the parent from Neo4j, so no
  // parent node id is needed here.
  //   'concept'  - the concept alone
  //   'parent'   - its prerequisite instead
  //   'combined' - both, integrated into one set
  target?: 'concept' | 'parent' | 'combined';
  use_course_material?: boolean;
  /** Language the learner-facing material is written in. */
  language?: string;
  /** Text from a document the teacher supplied for this generation only. */
  source_text?: string;
  /** Question shapes to mix. Empty/omitted lets the model choose. Questions only. */
  question_styles?: QuestionStyle[];
  /** The supplied document already holds questions: transcribe rather than write. */
  import_existing?: boolean;
  /** Course Learning Outcome this generated item is meant to support, chosen from
   *  the course catalog's CLO list via the "Link to CLO" dropdown. */
  clo_id?: number | null;
  /** Assignment only: more outcomes the assignment must cover. */
  extra_clo_ids?: number[];
  /** Assignment only: how many rubric criteria to draft. Omitted lets the model decide. */
  criteria_count?: number | null;
  /** Slides only: how many slides. */
  slide_count?: number;
  /** Assignment and quiz: which rubric template to apply. Omitted uses the teacher's default. */
  rubric_template_id?: number | null;
}

// Content Generation (flashcards/MCQs/quizzes/study guides from concept-graph concepts)
export const contentGenerationService = {
  // Generates content synchronously (long timeout).
  generate: async (
    courseId: number,
    data: GenerateContentPayload
  ): Promise<GeneratedContentItem> => {
    // Generation is a multi-step AI call (retrieval + generation + up to 3 validation
    // retries), so it needs far longer than the 20s default.
    const res = await api.post(`/courses/${courseId}/content/generate`, data, { timeout: 120000 });
    return res.data;
  },
  /**
   * Queues generation and returns immediately with a job to poll.
   *
   * Preferred over generate(): a 30-90 second request makes the teacher watch a
   * spinner, loses the work on refresh, and can be killed by a gateway timeout after
   * the model has already been paid for.
   */
  generateAsync: async (
    courseId: number,
    data: GenerateContentPayload
  ): Promise<GenerationJob> => {
    const res = await api.post(`/courses/${courseId}/content/generate-async`, data);
    return res.data;
  },
  /** Student: one AI call that writes a private flashcard / practice / test set on any course topic. */
  generateMyPractice: async (courseId: number, data: GenerateContentPayload): Promise<GenerationJob> => {
    const res = await api.post(`/courses/${courseId}/content/my-practice`, data);
    return res.data;
  },
  deleteMyPractice: async (courseId: number, contentId: number): Promise<void> => {
    await api.delete(`/courses/${courseId}/content/my-practice/${contentId}`);
  },
  getJob: async (courseId: number, jobId: number): Promise<GenerationJob> => {
    // Opted out of the GET cache: a poll that returns a 45s-old status would report
    // "Running" long after the job finished.
    const res = await api.get(`/courses/${courseId}/content/jobs/${jobId}`, { cache: false } as any);
    return res.data;
  },
  // Turns an "assignment"-type draft into a real Assignment + Published Rubric -
  // the approve step for this content type (see backend create_assignment_from_content).
  createAssignmentFromContent: async (
    courseId: number, contentId: number,
    overrides?: { title?: string; description?: string; due_date?: string; points?: number }
  ): Promise<{ assignment_id: number; course_id: number; rubric_id: number }> => {
    const res = await api.post(`/courses/${courseId}/content/${contentId}/create-assignment`, overrides ?? {});
    return res.data;
  },
  // URL of the formal Word (.docx) handout + rubric for an assignment draft.
  // One .pptx from several slide decks, placed one after the other in the order given (no AI).
  slidesBundle: async (courseId: number, ids: number[], title: string): Promise<Blob> =>
    (await api.post(`/courses/${courseId}/content/slides-pptx`, { ids, title }, { responseType: 'blob' })).data,
  // URL of the .pptx download for a slide deck.
  slidesPptxUrl: (courseId: number, contentId: number) =>
    `${API_URL}/courses/${courseId}/content/${contentId}/export-pptx`,
  assignmentDocxUrl: (courseId: number, contentId: number) =>
    `${API_URL}/courses/${courseId}/content/${contentId}/assignment-docx`,
  listJobs: async (courseId: number, activeOnly = false): Promise<GenerationJob[]> => {
    const res = await api.get(`/courses/${courseId}/content/jobs`, {
      params: { active_only: activeOnly }, cache: false,
    } as any);
    return res.data;
  },
  /**
   * Reads the text out of a document to generate from. The file is NOT uploaded to
   * the course - it is a one-off source for a single generation, so it never enters
   * the RAG index, the files list or concept extraction.
   */
  extractSource: async (
    courseId: number, file: File
  ): Promise<{ filename: string; characters: number; truncated: boolean; used_ocr: boolean; source_text: string }> => {
    const form = new FormData();
    form.append('file', file);
    const res = await api.post(`/courses/${courseId}/content/extract-source`, form, {
      headers: { 'Content-Type': 'multipart/form-data' }, timeout: 120000,
    });
    return res.data;
  },
  // Concepts available for generation.
  listConcepts: async (courseId: number): Promise<GeneratableConcept[]> => {
    const res = await api.get(`/courses/${courseId}/content-concepts`);
    return res.data;
  },
  // Lists generated content, optionally by type.
  list: async (courseId: number, contentType?: string): Promise<GeneratedContentItem[]> => {
    const res = await api.get(`/courses/${courseId}/content`, { params: contentType ? { content_type: contentType } : undefined });
    return res.data;
  },
  // Gets one content item.
  get: async (courseId: number, contentId: number): Promise<GeneratedContentItem> => {
    const res = await api.get(`/courses/${courseId}/content/${contentId}`);
    return res.data;
  },
  // Edits a content item's title/payload.
  edit: async (courseId: number, contentId: number, data: { title?: string; payload?: any }): Promise<GeneratedContentItem> => {
    const res = await api.patch(`/courses/${courseId}/content/${contentId}`, data);
    return res.data;
  },
  // AI-refine a still-pending draft with a targeted instruction (assignment drafts
  // only, for now - see backend refine_content).
  refine: async (courseId: number, contentId: number, instruction: string): Promise<GeneratedContentItem> => {
    const res = await api.post(`/courses/${courseId}/content/${contentId}/refine`, { instruction }, { timeout: 60000 });
    return res.data;
  },
  // Teacher approves or rejects a draft.
  review: async (courseId: number, contentId: number, approve: boolean, notes?: string): Promise<GeneratedContentItem> => {
    const res = await api.post(`/courses/${courseId}/content/${contentId}/review`, { approve, notes });
    return res.data;
  },
  // Deletes a content item.
  remove: async (courseId: number, contentId: number): Promise<void> => {
    await api.delete(`/courses/${courseId}/content/${contentId}`);
  },
  // Student submits quiz answers for scoring.
  submitAttempt: async (courseId: number, contentId: number, answers: number[]): Promise<QuizResult> => {
    const res = await api.post(`/courses/${courseId}/content/${contentId}/attempt`, { answers });
    return res.data;
  },
  /** Teacher-only: every student attempt at one generated quiz set. */
  attempts: async (courseId: number, contentId: number): Promise<ContentAttemptSummary[]> => {
    const res = await api.get(`/courses/${courseId}/content/${contentId}/attempts`);
    return res.data;
  },
};
