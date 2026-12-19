import api from './http';

// ── Study modes (Learn / Test / Match) - matches backend/app/study/schemas.py ──
// These run entirely on already-approved generated material and make no AI calls,
// which is why they are instant and free to repeat.
export interface StudyOverviewItem {
  content_id: number;
  title: string;
  content_type: 'flashcard' | 'mcq' | 'quiz';
  concept_name: string;
  difficulty: 'Easy' | 'Medium' | 'Hard';
  total_items: number;
  mastered: number;
  due: number;
  supports_match: boolean;
  /** A student's own private set. */
  is_mine?: boolean;
}

// One card/question in the Learn queue.
export interface LearnQueueItem {
  kind: 'card' | 'question';
  index: number;
  prompt: string;
  answer?: string | null;
  options?: string[] | null;
  correct_index?: number | null;
  explanation?: string | null;
  box: number;
  times_seen: number;
}

// Counts of items by learning stage.
export interface LearnProgress {
  total: number; new: number; due: number; mastered: number; resting: number;
}

// The spaced-repetition queue for a set.
export interface LearnQueue {
  content_id: number;
  title: string;
  content_type: string;
  queue: LearnQueueItem[];
  progress: LearnProgress;
}

// A Test-mode quiz (no answer key).
export interface StudyTest {
  content_id: number;
  title: string;
  attempt_token: string;
  // No correct_index: the answer key stays on the server and scoring happens there.
  questions: Array<{ source_index: number; question: string; options: string[]; explanation: string }>;
}

// Scored Test-mode result.
export interface StudyTestResult {
  score: number;
  correct_count: number;
  total_count: number;
  per_question: Array<{
    question: string; options: string[]; your_answer: number;
    correct_index: number; correct: boolean; explanation: string;
  }>;
}

// Term/definition pairs for Match mode.
export interface MatchSet {
  content_id: number;
  title: string;
  pairs: Array<{ index: number; term: string; definition: string }>;
}

// A past study session.
export interface StudySessionItem {
  id: number;
  mode: 'learn' | 'test' | 'match';
  score: number;
  items_total: number;
  items_correct: number;
  duration_seconds: number | null;
  concept_name: string | null;
  created_at: string;
}

// Study modes: Learn (spaced repetition), Test and Match over approved material; no AI calls.
export const studyService = {
  // Study overview for all sets in a course.
  overview: async (courseId: number): Promise<StudyOverviewItem[]> => {
    const res = await api.get(`/courses/${courseId}/study/overview`);
    return res.data;
  },
  // Gets the Learn queue.
  getLearnQueue: async (courseId: number, contentId: number, limit = 20): Promise<LearnQueue> => {
    const res = await api.get(`/courses/${courseId}/study/${contentId}/learn`, { params: { limit } });
    return res.data;
  },
  // Submits Learn answers and updates progress.
  submitLearn: async (
    courseId: number, contentId: number,
    answers: Array<{ item_index: number; correct: boolean }>, durationSeconds?: number
  ): Promise<{ score: number; items_total: number; items_correct: number; progress: LearnProgress }> => {
    const res = await api.post(`/courses/${courseId}/study/${contentId}/learn`, {
      answers, duration_seconds: durationSeconds,
    });
    return res.data;
  },
  // Starts a Test.
  startTest: async (courseId: number, contentId: number, count?: number): Promise<StudyTest> => {
    const res = await api.get(`/courses/${courseId}/study/${contentId}/test`, {
      params: count ? { count } : undefined,
    });
    return res.data;
  },
  // Scores a Test.
  submitTest: async (
    courseId: number, contentId: number, attemptToken: string, answers: number[]
  ): Promise<StudyTestResult> => {
    const res = await api.post(`/courses/${courseId}/study/${contentId}/test`, {
      attempt_token: attemptToken, answers,
    });
    return res.data;
  },
  // Gets pairs for Match.
  startMatch: async (courseId: number, contentId: number, pairs = 6): Promise<MatchSet> => {
    const res = await api.get(`/courses/${courseId}/study/${contentId}/match`, { params: { pairs } });
    return res.data;
  },
  // Records a Match result.
  submitMatch: async (
    courseId: number, contentId: number,
    data: { pairs_total: number; pairs_matched: number; duration_seconds: number }
  ): Promise<void> => {
    await api.post(`/courses/${courseId}/study/${contentId}/match`, data);
  },
  // Lists past study sessions.
  sessions: async (courseId: number, limit = 20): Promise<StudySessionItem[]> => {
    const res = await api.get(`/courses/${courseId}/study/sessions`, { params: { limit } });
    return res.data;
  },
};
