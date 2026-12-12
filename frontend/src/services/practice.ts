import api, { API_URL } from './http';
import type { ServedQuestion } from './assessment';

// Shape returned by /courses/{id}/gamification/* and /gamification/badges -
// matches backend/app/gamification/schemas.py
export interface BadgeItem {
  id: number;
  code: string;
  name: string;
  description: string;
  icon: string;
  points_reward: number;
}

// One row of the course leaderboard.
export interface LeaderboardEntry {
  student_id: number;
  student_name: string;
  total_points: number;
  current_streak_days: number;
  rank: number;
}

// The student's points, streaks and badges in a course.
export interface MyGamificationSummary {
  course_id: number;
  total_points: number;
  current_streak_days: number;
  longest_streak_days: number;
  badges: BadgeItem[];
}

// ── Practice: mock tests + analytics - matches backend/app/practice ──
export interface MockTest {
  attempt_token: string;
  question_count: number;
  total_points: number;
  questions: ServedQuestion[];
}

// Scored result of a mock test.
export interface MockResult {
  score: number;
  points_earned: number;
  points_possible: number;
  per_question: Array<{
    id: number; prompt: string; question_type: string; concept_name: string | null;
    difficulty: string; points: number; points_earned: number; correct: boolean;
    answered: boolean; explanation: string;
  }>;
  by_concept: Array<{ name: string; accuracy: number; points_possible: number }>;
  by_difficulty: Array<{ name: string; accuracy: number; points_possible: number }>;
}

// Practice analytics: mastery, trends and streaks.
export interface PracticeAnalytics {
  window_days: number;
  concepts: Array<{ concept_node_id: string; concept_name: string; mastery: number; evidence_count: number }>;
  weakest: Array<{ concept_node_id: string; concept_name: string; mastery: number; evidence_count: number }>;
  strongest: Array<{ concept_node_id: string; concept_name: string; mastery: number; evidence_count: number }>;
  mode_breakdown: Array<{ mode: string; sessions: number; average_score: number }>;
  practice_trend: Array<{ date: string | null; mode: string; score: number }>;
  assessment_trend: Array<{ date: string | null; source: string; score: number; concept_name: string | null }>;
  total_sessions: number;
  active_days: number;
  current_streak_days: number;
  longest_streak_days: number;
  total_points: number;
}

// Practice: mock tests built from the question bank, and practice analytics.
export const practiceService = {
  // How many questions are available for a mock test.
  bankSize: async (courseId: number): Promise<{ available: number; max_size: number }> => {
    const res = await api.get(`/courses/${courseId}/practice/bank-size`);
    return res.data;
  },
  // Starts a mock test.
  startMock: async (courseId: number, size = 20): Promise<MockTest> => {
    const res = await api.post(`/courses/${courseId}/practice/mock-test`, { size });
    return res.data;
  },
  // Submits mock test answers for scoring.
  submitMock: async (
    courseId: number, attemptToken: string, responses: Record<string, any>, durationSeconds?: number
  ): Promise<MockResult> => {
    const res = await api.post(`/courses/${courseId}/practice/mock-test/submit`, {
      attempt_token: attemptToken, responses, duration_seconds: durationSeconds,
    });
    return res.data;
  },
  // Gets practice analytics over a day window.
  analytics: async (courseId: number, days = 30): Promise<PracticeAnalytics> => {
    const res = await api.get(`/courses/${courseId}/practice/analytics`, { params: { days } });
    return res.data;
  },
};

// Shape returned by /games/* - matches backend GeneratedGame. html_source is
// deliberately NOT included: the page is fetched separately and only as text.
export interface ConceptGame {
  id: number;
  course_id: number;
  concept_node_id: string;
  concept_name: string;
  title: string;
  game_kind: string | null;
  difficulty: 'Easy' | 'Medium' | 'Hard';
  created_by_student_id: number;
  created_at: string;
}

// Concept games - a student picks a concept and the model authors a complete,
// self-contained HTML page they can play.
export const gameService = {
  // AI-authors a game for a concept (very long timeout).
  generate: async (
    courseId: number,
    data: { concept_node_id: string; difficulty?: 'Easy' | 'Medium' | 'Hard' }
  ): Promise<ConceptGame> => {
    // Authoring a whole HTML page is the largest generation call in the app and can
    // take a couple of minutes, including a repair retry if the first page is malformed.
    const res = await api.post(`/games/course/${courseId}/generate`, data, { timeout: 240000 });
    return res.data;
  },
  // Queues the game on the server and returns at once; it appears in the course's list and a
  // notification arrives when done, even if the page is closed.
  generateAsync: async (courseId: number, data: { concept_node_id: string; difficulty?: 'Easy' | 'Medium' | 'Hard' }): Promise<{ status: string; concept_name: string }> => {
    const res = await api.post(`/games/course/${courseId}/generate-async`, data);
    return res.data;
  },
  // Lists games for a course. Not cached: callers poll this to see a queued game appear.
  list: async (courseId: number): Promise<ConceptGame[]> => {
    const res = await api.get(`/games/course/${courseId}`, { cache: false } as any);
    return res.data;
  },
  // Records a play score.
  recordPlay: async (gameId: number, score: number): Promise<void> => {
    await api.post(`/games/${gameId}/play`, { score });
  },
  /**
   * Fetches the game page as raw markup, for mounting in a sandboxed iframe.
   *
   * The play endpoint requires the Authorization header, so the page cannot simply be
   * pointed at with an <iframe src> - it would arrive unauthenticated and 401. Fetching
   * it here and handing the markup to srcDoc also lets the frame carry its own
   * sandbox attribute, which is what actually isolates this untrusted LLM-authored
   * HTML (the server's CSP response header does not survive into a srcDoc frame).
   */
  fetchHtml: async (gameId: number): Promise<string> => {
    const token = localStorage.getItem('token') || sessionStorage.getItem('token');
    const res = await fetch(`${API_URL}/games/${gameId}/play`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error(`Could not load the game (${res.status})`);
    return res.text();
  },
  /**
   * Opens the game full-screen in a new tab.
   *
   * The new tab loads OUR OWN /game/:id route, which then mounts the untrusted markup
   * in a sandboxed iframe - it does NOT navigate straight to the generated HTML.
   *
   * The obvious shortcut, fetching the page and opening it as a `blob:` URL, is
   * unsafe and was removed: a blob: URL created by this document INHERITS this
   * document's origin. The generated page would then be same-origin with the app and
   * could read the auth token straight out of localStorage. `noopener` does not help,
   * because the problem is the origin, not the window reference. Routing through a
   * page we control keeps the LLM output inside `sandbox="allow-scripts"`, which is
   * the only thing here that actually gives it an opaque origin.
   */
  openInNewTab: (gameId: number): Window | null =>
    window.open(`/game/${gameId}`, '_blank', 'noopener,noreferrer'),
};

// Gamification Service - points, streaks, badges, leaderboard
export const gamificationService = {
  // Gets the course leaderboard.
  getLeaderboard: async (courseId: number): Promise<LeaderboardEntry[]> => {
    const res = await api.get(`/courses/${courseId}/gamification/leaderboard`);
    return res.data;
  },
  // Gets the student's points/streak/badges.
  getMySummary: async (courseId: number): Promise<MyGamificationSummary> => {
    const res = await api.get(`/courses/${courseId}/gamification/my-summary`);
    return res.data;
  },
  // Lists every badge.
  listAllBadges: async (): Promise<BadgeItem[]> => {
    const res = await api.get('/gamification/badges');
    return res.data;
  },
};
