import api from './http';
import type { LectureSource } from './assignments';

// Shape returned by /courses/{id}/adaptive/* - matches backend/app/adaptive_engine/schemas.py
export interface RevisionPlanItem {
  concept_node_id: string;
  concept_name: string;
  mastery_score: number;
  is_foundational: boolean;
  dependents_count: number;
  reason: string;
  recommended_materials: Array<{ content_id: number; content_type: string; title: string }>;
  sources?: LectureSource[];
}

// A personalised revision plan.
export interface RevisionPlan {
  course_id: number;
  overall_progress: number | null;
  plan: RevisionPlanItem[];
}

export interface MapNode {
  id: string; name: string | null; description: string | null; difficulty: string | null;
  mastery: number | null; status: 'untested' | 'struggling' | 'developing' | 'solid';
  evidence_count: number; is_root_cause: boolean;
}

export interface GapDiagnosis {
  concept_node_id: string; concept_name: string; score: number; message: string; prerequisite_related: boolean;
  root_causes: { concept_node_id: string; concept_name: string; score: number | null; untested: boolean }[];
}

export interface StudentMap {
  nodes: MapNode[]; edges: { source: string; target: string }[]; diagnoses: GapDiagnosis[];
  summary: { total: number; assessed: number; solid: number; weak: number; untested: number };
}

export interface HeatmapResponse {
  course_id: number; enrolled: number;
  concepts: { concept_node_id: string; concept_name: string | null; students_assessed: number; enrolled: number;
    average: number | null; weak_students: number; weak_percent: number | null }[];
}

// Adaptive Engine Service - personalized revision plans (Observe/Analyze/Plan/Act)
export const adaptiveEngineService = {
  // Student's own revision plan.
  getMyPlan: async (courseId: number): Promise<RevisionPlan> => {
    const res = await api.get(`/courses/${courseId}/adaptive/my-plan`);
    return res.data;
  },
  // Student's own mastery-coloured concept map + prerequisite-gap diagnoses.
  getMyMap: async (courseId: number): Promise<StudentMap> => {
    const res = await api.get(`/courses/${courseId}/adaptive/my-map`, { timeout: 60000 });
    return res.data;
  },
  // Teacher: class-wide weakest concepts.
  getHeatmap: async (courseId: number): Promise<HeatmapResponse> => {
    const res = await api.get(`/courses/${courseId}/adaptive/heatmap`, { timeout: 60000 });
    return res.data;
  },
  // Teacher views one student's plan.
  getStudentPlan: async (courseId: number, studentId: number): Promise<RevisionPlan> => {
    const res = await api.get(`/courses/${courseId}/adaptive/student/${studentId}`);
    return res.data;
  },
};
