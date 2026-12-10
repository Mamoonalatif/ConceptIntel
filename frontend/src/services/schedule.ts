import api from './http';

// One week of a course schedule: label, title and topics.
export interface ScheduleSessionItem {
  week_label: string;
  title?: string | null;
  topics: string[];
  linked_concept_ids?: string[] | null;
}

// A course's week-by-week schedule.
export interface CourseSchedule {
  id: number;
  course_id: number;
  status: string;
  generated_by_ai: boolean;
  sessions: ScheduleSessionItem[];
  updated_at: string;
}

// What the schedule says a course teaches THIS week, derived from
// Course.start_date - null fields mean "not started yet" or "schedule doesn't
// reach this far", not an error.
export interface TodayTopics {
  course_id: number;
  week_index: number | null;
  total_weeks: number | null;
  week_label: string | null;
  title: string | null;
  topics: string[];
}

// Course schedule/outline preview - a lightweight, teacher-editable week-by-week
// breakdown of topics, shown ahead of the full concept graph. No coordinator-
// approval gate: generate/update apply straight to the live, student-visible
// schedule.
export const scheduleService = {
  // AI-generates the schedule from course material.
  generate: async (courseId: number): Promise<CourseSchedule> => {
    const res = await api.post(`/schedule/course/${courseId}/generate`, {}, { timeout: 60000 });
    return res.data;
  },
  // Saves the teacher-edited sessions.
  update: async (courseId: number, sessions: ScheduleSessionItem[]): Promise<CourseSchedule> => {
    const res = await api.put(`/schedule/course/${courseId}`, { sessions });
    return res.data;
  },
  // Gets the current schedule.
  getApproved: async (courseId: number): Promise<CourseSchedule> => {
    const res = await api.get(`/schedule/course/${courseId}`);
    return res.data;
  },
  // Gets the topics for the current week.
  getToday: async (courseId: number): Promise<TodayTopics> => {
    const res = await api.get(`/schedule/course/${courseId}/today`);
    return res.data;
  },
};
