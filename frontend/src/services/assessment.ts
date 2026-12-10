import api, { API_URL } from './http';
import type { ConceptFeedback } from './assignments';

// ── Live multiplayer quiz - matches backend/app/live ──
export interface LiveSession {
  id: number;
  code: string;
  title: string;
  status: 'waiting' | 'question' | 'reveal' | 'ended';
  question_count: number;
  seconds_per_question: number;
  speed_bonus_max: number;
  participants: number;
}

// Live game state pushed over the WebSocket.
export interface LiveState {
  type: 'state';
  code: string;
  title: string;
  status: 'waiting' | 'question' | 'reveal' | 'ended';
  current_index: number;
  total_questions: number;
  participants: number;
  seconds_per_question: number;
  remaining_seconds?: number;
  leaderboard: Array<{ participant_id: number; nickname: string; score: number; correct_count: number; rank: number }>;
  question?: ServedQuestion & { index: number; total: number };
  reveal?: {
    answered: number; correct: number;
    distribution: Record<string, number>; answer_key: string;
  };
}

// Live multiplayer quiz: create/list sessions, join by code and open the play WebSocket.
export const liveQuizService = {
  // Teacher creates a live session from chosen questions.
  createSession: async (
    courseId: number,
    data: { title: string; question_ids: number[]; seconds_per_question?: number; speed_bonus_max?: number }
  ): Promise<LiveSession> => {
    const res = await api.post(`/courses/${courseId}/live/sessions`, data);
    return res.data;
  },
  // Lists live sessions for a course.
  listSessions: async (courseId: number): Promise<LiveSession[]> => {
    const res = await api.get(`/courses/${courseId}/live/sessions`);
    return res.data;
  },
  // Student joins a live session with a code and nickname.
  join: async (code: string, nickname: string): Promise<{
    session_id: number; participant_id: number; code: string; title: string; nickname: string; status: string;
  }> => {
    const res = await api.post('/live/join', { code, nickname });
    return res.data;
  },
  /**
   * Opens the play socket.
   *
   * A browser WebSocket cannot send an Authorization header, so the JWT goes in the
   * query string and the server decodes it with the same helper the HTTP dependency
   * uses. Same-origin and never logged by this app; the alternative - an
   * unauthenticated socket trusting a client-sent user id - would be far worse.
   */
  connect: (code: string): WebSocket => {
    const token = localStorage.getItem('token') || sessionStorage.getItem('token') || '';
    const wsBase = API_URL.replace(/^http/, 'ws');
    return new WebSocket(`${wsBase}/live/ws/${encodeURIComponent(code)}?token=${encodeURIComponent(token)}`);
  },
};

// ── Question bank + exams - matches backend/app/question_bank and app/exams ──
export type QuestionType = 'single_choice' | 'multi_select' | 'true_false' | 'fill_blank' | 'matching';

/** Answer-key shape per type. Teacher-facing only; never sent to a sitting student. */

export interface QuestionPayload {
  options?: string[];
  correct_index?: number;
  correct_indices?: number[];
  correct?: boolean;
  accepted?: string[];
  case_sensitive?: boolean;
  pairs?: Array<{ left: string; right: string }>;
}

// A question in the course question bank.
export interface BankQuestion {
  id: number;
  course_id: number;
  question_type: QuestionType;
  question_type_label: string;
  prompt: string;
  payload: QuestionPayload;
  explanation: string | null;
  difficulty: 'Easy' | 'Medium' | 'Hard';
  points: number;
  time_limit_seconds: number | null;
  concept_node_id: string | null;
  concept_name: string | null;
  /** Course Learning Outcome this question assesses, if tagged. */
  clo_id: number | null;
  clo_code: string | null;
  source: 'generated' | 'imported' | 'manual';
  status: string;
  created_at: string;
}

// An exam configuration.
export interface ExamItem {
  id: number;
  course_id: number;
  title: string;
  description: string | null;
  question_ids: number[];
  question_count: number;
  missing_question_count: number;
  total_points: number;
  time_limit_seconds: number | null;
  shuffle_questions: boolean;
  shuffle_options: boolean;
  max_attempts: number;
  pass_mark: number;
  show_answers_after: boolean;
  opens_at?: string | null; // availability window, shown on both calendars
  closes_at?: string | null;
  status: 'Draft' | 'Published' | 'Closed';
  created_at: string;
}

/** A question as a sitting student receives it - deliberately has no answer key. */

export interface ServedQuestion {
  id: number;
  question_type: QuestionType;
  prompt: string;
  points: number;
  difficulty: string;
  concept_name: string | null;
  time_limit_seconds: number | null;
  options?: string[];
  left_items?: string[];
  right_items?: string[];
}

// An exam attempt as started by a student.
export interface ExamAttempt {
  attempt_id: number;
  exam_id: number;
  title: string;
  description: string | null;
  attempt_number: number;
  questions: ServedQuestion[];
  remaining_seconds: number | null;
  time_limit_seconds: number | null;
  started_at: string;
}

// Scored result of an exam attempt.
export interface ExamResult {
  attempt_id: number;
  score: number;
  points_earned: number;
  points_possible: number;
  passed: boolean;
  pass_mark: number;
  late: boolean;
  per_question: Array<{
    id: number; prompt: string; question_type: string; points: number;
    points_earned: number; correct: boolean; answered: boolean;
    explanation?: string; answer_key?: string;
  }>;
  concept_feedback?: ConceptFeedback[]; // per concept; weak ones carry lecture `sources`
}

// One student attempt, for the teacher's results table.
export interface ExamAttemptSummary {
  id: number;
  student_id: number;
  student_name: string | null;
  attempt_number: number;
  score: number | null;
  passed: boolean | null;
  submitted_at: string | null;
}

// Question bank: list/create/edit/delete questions, import from content and AI generation.
export const questionBankService = {
  // Supported question types.
  types: async (courseId: number): Promise<Array<{ key: QuestionType; label: string }>> => {
    const res = await api.get(`/courses/${courseId}/question-bank/types`);
    return res.data;
  },
  // Lists questions with filters.
  list: async (
    courseId: number,
    filters?: { question_type?: string; difficulty?: string; concept_node_id?: string; search?: string }
  ): Promise<BankQuestion[]> => {
    const res = await api.get(`/courses/${courseId}/question-bank`, { params: filters });
    return res.data;
  },
  // Creates a question.
  create: async (courseId: number, data: any): Promise<BankQuestion> => {
    const res = await api.post(`/courses/${courseId}/question-bank`, data);
    return res.data;
  },
  // Edits a question.
  update: async (courseId: number, questionId: number, data: any): Promise<BankQuestion> => {
    const res = await api.patch(`/courses/${courseId}/question-bank/${questionId}`, data);
    return res.data;
  },
  // Deletes a question.
  remove: async (courseId: number, questionId: number): Promise<void> => {
    await api.delete(`/courses/${courseId}/question-bank/${questionId}`);
  },
  // Imports questions from a generated quiz.
  importFromContent: async (
    courseId: number, contentId: number
  ): Promise<{ imported: number; skipped: number; message: string }> => {
    const res = await api.post(`/courses/${courseId}/question-bank/import`, { content_id: contentId });
    return res.data;
  },
  // AI-generates validated questions for a concept.
  generate: async (
    courseId: number,
    data: {
      concept_node_id: string; question_type: QuestionType; count?: number; difficulty?: string;
      /** Only use what these outline chapters teach about the concept; omit for the whole course. */
      chapter_numbers?: number[];
    }
  ): Promise<BankQuestion[]> => {
    // Writing several questions with validated answer keys, with up to 3 retries.
    const res = await api.post(`/courses/${courseId}/question-bank/generate`, data, { timeout: 120000 });
    return res.data;
  },
};

// Exams: configure, run and review timed exams.
export const examService = {
  // Lists exams.
  list: async (courseId: number): Promise<ExamItem[]> => {
    const res = await api.get(`/courses/${courseId}/exams`);
    return res.data;
  },
  // Creates an exam.
  create: async (courseId: number, data: any): Promise<ExamItem> => {
    const res = await api.post(`/courses/${courseId}/exams`, data);
    return res.data;
  },
  // Edits an exam.
  update: async (courseId: number, examId: number, data: any): Promise<ExamItem> => {
    const res = await api.patch(`/courses/${courseId}/exams/${examId}`, data);
    return res.data;
  },
  // Deletes an exam.
  remove: async (courseId: number, examId: number): Promise<void> => {
    await api.delete(`/courses/${courseId}/exams/${examId}`);
  },
  // Teacher: lists attempts on an exam.
  attempts: async (courseId: number, examId: number): Promise<ExamAttemptSummary[]> => {
    const res = await api.get(`/courses/${courseId}/exams/${examId}/attempts`);
    return res.data;
  },
  // Student starts an attempt.
  startAttempt: async (courseId: number, examId: number): Promise<ExamAttempt> => {
    const res = await api.post(`/courses/${courseId}/exams/${examId}/attempt`);
    return res.data;
  },
  // Student submits answers for scoring.
  submitAttempt: async (
    courseId: number, examId: number, attemptId: number, responses: Record<string, any>
  ): Promise<ExamResult> => {
    const res = await api.post(
      `/courses/${courseId}/exams/${examId}/attempt/${attemptId}/submit`, { responses }
    );
    return res.data;
  },
};
