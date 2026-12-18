import api from './http';

// Reviewed content-processing pipeline: OCR'd text -> AI cleaning/structuring ->
// diff against the shared catalog graph -> teacher review -> coordinator approval.
export interface ConceptDiffItem {
  name: string;
  description: string;
  difficulty: string;
  importance_score: number;
  learning_outcomes: string;
  prerequisites: string[];
  is_new: boolean;
  /** How much of this concept the course teaches: Intro (awareness), Core (normal) or Detailed (in depth). */
  depth?: 'Intro' | 'Core' | 'Detailed' | '';
}

// Why one prerequisite link exists. Empty reason/confidence/source mean no support was found (never invented).
export interface PrerequisiteNote {
  concept: string;
  prerequisite: string;
  reason: string;
  confidence: number | null;
  source: string;
  review: boolean;
}

// The proposed change to the graph: concepts plus counts of new/matched items.
export interface GraphDiff {
  concepts: ConceptDiffItem[];
  new_concept_count: number;
  matched_existing_count: number;
  new_relationship_count: number;
  // Chapter-aware runs only: the outline's topics (plus any topic the book has that the outline lacks).
  chapters?: DiffChapter[];
  topic_links?: DiffTopicLink[];
  relations?: Array<{ source: string; target: string; type: string }>;
  chapter_contexts?: DiffChapterContext[];
  prerequisite_notes?: PrerequisiteNote[];
}

// What one chapter says about one concept, with the verbatim book passage it came from (may be empty).
export interface DiffChapterContext {
  concept_name: string;
  chapter_number: number;
  evidence?: string;
  evidence_section?: string;
}

export type ConceptRelationType = 'PART_OF' | 'EXAMPLE_OF' | 'CONTRASTS_WITH' | 'RELATED_TO' | 'APPLIED_IN';

export interface ConceptRelation {
  source: string;
  target: string;
  type: ConceptRelationType;
}

export interface DiffChapter {
  number: number;
  title: string;
  topics: Array<{ name: string; /** True for a topic found in the book but missing from the approved outline. */ extra?: boolean }>;
}

export interface DiffTopicLink {
  chapter_number: number;
  topic_name: string;
  concept_name: string;
}

// A background job that builds a graph from course material.
export interface GraphBuildJob {
  id: number;
  catalog_id: number;
  course_id: number;
  triggered_by_teacher_id: number;
  status: string;
  teacher_notes: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

// A single manual node/relationship edit awaiting coordinator approval.
export interface GraphEditProposal {
  id: number;
  catalog_id: number;
  course_id: number;
  teacher_id: number;
  operation: 'create_node' | 'update_node' | 'delete_node' | 'create_relationship' | 'delete_relationship';
  payload: Record<string, any>;
  status: string;
  coordinator_id: number | null;
  coordinator_decision_at: string | null;
  coordinator_notes: string | null;
  created_at: string;
  // present only on the pending-queue listing (list_pending_edit_proposals)
  course_name?: string;
  course_code?: string | null;
  teacher_name?: string;
  // present only on the teacher's own-submissions listing (list_my_graph_submissions)
  subject_name?: string;
  subject_code?: string | null;
  coordinator_name?: string | null;
}

// A full graph revision going through teacher review and coordinator approval.
export interface GraphRevision {
  id: number;
  job_id: number;
  catalog_id: number;
  is_initial: boolean;
  diff: GraphDiff;
  submitted_by_teacher_id: number;
  status: string;
  teacher_reviewed_by_id: number | null;
  teacher_reviewed_at: string | null;
  teacher_edit_notes: string | null;
  coordinator_id: number | null;
  coordinator_decision_at: string | null;
  coordinator_notes: string | null;
  created_at: string;
  // present only on the pending-queue listing (list_pending_revisions)
  course_name?: string;
  course_code?: string | null;
  course_id?: number | null;
  submitted_by_name?: string;
  // present only on the teacher's own-submissions listing (list_my_graph_submissions)
  subject_name?: string;
  subject_code?: string | null;
  coordinator_name?: string | null;
}

// The teacher's side of the approval workflow: everything they've submitted, with
// the coordinator's decision and notes attached.
export interface MyGraphSubmissions {
  revisions: GraphRevision[];
  edit_proposals: GraphEditProposal[];
}

// Content-processing pipeline: start a graph build job, poll it, fetch its revision and submit the teacher review.
export const contentProcessingService = {
  // Starts the build job for a course.
  triggerPipeline: async (courseId: number, teacherNotes?: string): Promise<GraphBuildJob> => {
    const res = await api.post(`/content-processing/trigger/${courseId}`, { teacher_notes: teacherNotes ?? null });
    return res.data;
  },
  getJob: async (jobId: number): Promise<GraphBuildJob> => {
    // Never memoized: this is polled every few seconds precisely to watch the
    // job status change, so a cached response would freeze the progress UI.
    const res = await api.get(`/content-processing/jobs/${jobId}`, { cache: false } as any);
    return res.data;
  },
  // Lists build jobs for a course.
  listJobsForCourse: async (courseId: number): Promise<GraphBuildJob[]> => {
    const res = await api.get(`/content-processing/jobs/course/${courseId}`);
    return res.data;
  },
  // Gets the revision produced by a job.
  getJobRevision: async (jobId: number): Promise<GraphRevision> => {
    const res = await api.get(`/content-processing/jobs/${jobId}/revision`);
    return res.data;
  },
  // Teacher confirms or rejects (optionally editing) the diff.
  teacherReview: async (
    revisionId: number,
    action: 'confirm' | 'reject',
    editedDiff?: GraphDiff,
    notes?: string
  ): Promise<GraphRevision> => {
    const res = await api.post(`/content-processing/revisions/${revisionId}/teacher-review`, {
      action,
      edited_diff: editedDiff ?? null,
      notes: notes ?? null,
    });
    return res.data;
  },
};

// Concept Graph Services
export const graphService = {
  // Gets the course graph (nodes and edges).
  getGraph: async (courseId: number) => {
    const res = await api.get(`/graph/course/${courseId}`);
    return res.data;
  },
  // Typed relations between concepts (PART_OF / EXAMPLE_OF / CONTRASTS_WITH / RELATED_TO), concept ids.
  getRelations: async (courseId: number): Promise<ConceptRelation[]> => {
    const res = await api.get(`/graph/relations/${courseId}`);
    return res.data.relations;
  },
  // buildGraph() removed along with the backend POST /graph/build/{id} route: it
  // wrote extracted concepts straight into the shared catalog graph with no
  // coordinator approval. Use contentProcessingService.trigger() instead.
  getMySubmissions: async (courseId?: number): Promise<MyGraphSubmissions> => {
    const res = await api.get('/graph/my-submissions', {
      params: courseId ? { course_id: courseId } : undefined,
    });
    return res.data;
  },
  // Proposes a new concept node.
  createNode: async (courseId: number, nodeData: { name: string; description: string; difficulty: string }) => {
    const res = await api.post(`/graph/node/${courseId}`, nodeData);
    return res.data;
  },
  // Proposes an edit to a concept node.
  updateNode: async (courseId: number, nodeId: string, nodeData: any) => {
    const res = await api.put(`/graph/node/${courseId}/${nodeId}`, nodeData);
    return res.data;
  },
  // Proposes deleting a concept node.
  deleteNode: async (courseId: number, nodeId: string) => {
    const res = await api.delete(`/graph/node/${courseId}/${nodeId}`);
    return res.data;
  },
  // Proposes a prerequisite link between two concepts.
  createPrerequisite: async (sourceName: string, targetName: string, courseId: number) => {
    const res = await api.post('/graph/relationship', {
      course_id: courseId,
      source_name: sourceName,
      target_name: targetName,
    });
    return res.data;
  },
  // Proposes deleting a prerequisite link.
  deleteRelationship: async (courseId: number, sourceId: string, targetId: string) => {
    const res = await api.delete(`/graph/relationship/${courseId}/${sourceId}/${targetId}`);
    return res.data;
  },
  // AI-generate/refine a concept's detailed material - both submit a
  // GraphEditProposal ("update_material") awaiting course coordinator approval,
  // same flow as any other node edit.
  generateNodeMaterial: async (courseId: number, nodeId: string, instruction?: string) => {
    const res = await api.post(
      `/graph/node/${courseId}/${nodeId}/material/generate`,
      { instruction: instruction ?? null },
      { timeout: 90000 },
    );
    return res.data;
  },
  editNodeMaterial: async (courseId: number, nodeId: string, instruction: string) => {
    const res = await api.post(
      `/graph/node/${courseId}/${nodeId}/material/edit`,
      { instruction },
      { timeout: 90000 },
    );
    return res.data;
  },
  // Graph statistics (counts by difficulty etc).
  getGraphStats: async (courseId: number) => {
    const res = await api.get(`/graph/stats/${courseId}`);
    return res.data;
  },
  // Searches concepts by text.
  searchConcepts: async (courseId: number, query: string) => {
    const res = await api.get(`/graph/search/${courseId}`, { params: { q: query } });
    return res.data;
  },
  // Revision review workflow (produced by the reviewed content-processing pipeline)
  getRevision: async (revisionId: number): Promise<GraphRevision> => {
    const res = await api.get(`/graph/revisions/${revisionId}`);
    return res.data;
  },
  listPendingRevisions: async (): Promise<GraphRevision[]> => {
    const res = await api.get('/graph/revisions/pending');
    return res.data;
  },
  // Approving is the one request that writes the whole revision into Neo4j, so
  // it is legitimately slower than a normal call and gets a longer ceiling than
  // the 20s instance default. Batched writes brought a 79-concept merge down to
  // ~1s, but the timeout must stay comfortably above the worst case regardless:
  // aborting mid-merge doesn't stop the server, it just reports a failure for
  // work that then succeeds - which is exactly the bug this margin prevents.
  approveRevision: async (revisionId: number, notes?: string): Promise<GraphRevision> => {
    const res = await api.post(
      `/graph/revisions/${revisionId}/approve`,
      { action: 'approve', notes: notes ?? null },
      { timeout: 120000 },
    );
    return res.data;
  },
  rejectRevision: async (revisionId: number, notes?: string): Promise<GraphRevision> => {
    const res = await api.post(`/graph/revisions/${revisionId}/reject`, { action: 'reject', notes: notes ?? null });
    return res.data;
  },
  // Manual edit approval workflow (single node/relationship edits made directly in
  // the Concept Graph UI - every one needs coordinator sign-off, same as above)
  listPendingEditProposals: async (): Promise<GraphEditProposal[]> => {
    const res = await api.get('/graph/edit-proposals/pending');
    return res.data;
  },
  approveEditProposal: async (proposalId: number, notes?: string): Promise<GraphEditProposal> => {
    const res = await api.post(`/graph/edit-proposals/${proposalId}/approve`, { action: 'approve', notes: notes ?? null });
    return res.data;
  },
  rejectEditProposal: async (proposalId: number, notes?: string): Promise<GraphEditProposal> => {
    const res = await api.post(`/graph/edit-proposals/${proposalId}/reject`, { action: 'reject', notes: notes ?? null });
    return res.data;
  },
};
