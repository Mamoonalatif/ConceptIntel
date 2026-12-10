import api from './http';
import type { LectureSource } from './assignments';

// Per-assignment submission and grade stats.
export interface AssignmentStat {
  id: number;
  title: string;
  due_date: string | null;
  total_students: number;
  submitted_count: number;
  late_count: number;
  graded_count: number;
  avg_grade: number | null;
}

// Per-student completion and grade stats.
export interface StudentStat {
  student_id: number;
  full_name: string;
  email: string;
  submitted_count: number;
  total_assignments: number;
  completion_rate: number;
  graded_count: number;
  avg_grade: number | null;
  /** One entry per CourseAnalytics.assignments, same order: 'submitted' | 'late' | 'missing'. */
  assignment_status: ('submitted' | 'late' | 'missing')[];
}

// Class mastery of one concept.
export interface ConceptMasteryStat {
  concept_node_id: string;
  concept_name: string;
  avg_mastery: number;
  students_with_evidence: number;
  at_risk_count: number;
  sources?: LectureSource[]; // lectures to revisit (weakest concepts only)
}

// Full analytics payload for a course.
export interface CourseAnalytics {
  course_id: number;
  course_name: string;
  total_students: number;
  total_assignments: number;
  concept_count: number;
  edge_count: number;
  easy_count: number;
  medium_count: number;
  hard_count: number;
  avg_completion_rate: number;
  at_risk_count: number;
  assignments: AssignmentStat[];
  students: StudentStat[];
  concept_mastery: ConceptMasteryStat[];
}

// A student's progress in one course.
export interface MyCourseProgress {
  course_id: number;
  course_name: string;
  submitted_count: number;
  total_assignments: number;
  completion_rate: number;
  graded_count: number;
  avg_grade: number | null;
}

// User counts by role.
export interface RoleCounts {
  students: number;
  teachers: number;
  program_coordinators: number;
  course_coordinators: number;
  admins: number;
}

// Summary row for one course.
export interface CourseSummary {
  course_id: number;
  course_name: string;
  student_count: number;
  avg_completion_rate: number;
  avg_mastery: number | null;
}

// Platform-wide overview for admins.
export interface PlatformOverview {
  total_courses: number;
  total_programs: number;
  roles: RoleCounts;
  avg_completion_rate: number;
  courses: CourseSummary[];
  concept_mastery: ConceptMasteryStat[];
}

// Analytics: platform overview (admin), course analytics (teacher) and own progress (student).
export const analyticsService = {
  // Platform-wide figures.
  getPlatformOverview: async (): Promise<PlatformOverview> => {
    const res = await api.get('/analytics/platform-overview');
    return res.data;
  },
  // Analytics for one course.
  getCourseAnalytics: async (courseId: number): Promise<CourseAnalytics> => {
    const res = await api.get(`/analytics/course/${courseId}`);
    return res.data;
  },
  // Student's progress across courses.
  getMyProgress: async (): Promise<MyCourseProgress[]> => {
    const res = await api.get('/analytics/my-progress');
    return res.data;
  },
};
