import api from './http';

// ── CLO / PLO / GA outcome chain (Concept -> CLO -> PLO -> GA) ─────────────
export interface GA {
  id: number;
  code: string;
  title: string;
  description: string | null;
  created_at: string;
}

// Program Learning Outcome, linked to GAs.
export interface PLO {
  id: number;
  program_id: number;
  code: string;
  title: string;
  description: string | null;
  ga_ids: number[];
  created_at: string;
}

// Course Learning Outcome, linked to PLOs.
export interface CLO {
  id: number;
  catalog_id: number;
  code: string;
  title: string;
  description: string | null;
  plo_ids: number[];
  created_by_id: number;
  created_at: string;
}

// A proposed (or already applied) edit to a CLO, PLO or GA. A teacher's edit waits as 'pending' for its owner.
export interface OutcomeChange {
  id: number;
  kind: 'clo' | 'plo' | 'ga';
  action: 'create' | 'update' | 'delete' | 'set_plos';
  target_id: number | null;
  catalog_id: number | null;
  payload: Record<string, any>;
  summary: string;
  status: 'pending' | 'approved' | 'rejected';
  requested_by_id: number;
  requested_by_name: string;
  decided_by_name: string | null;
  decision_note: string | null;
  created_at: string | null;
  decided_at: string | null;
  can_decide: boolean;
  /** What the changed fields said before the change. */
  before?: Record<string, string>;
}

// Outcomes: GA/PLO/CLO CRUD and mappings, concept-to-CLO tagging, outcomes graph and student attainment.
export const outcomesService = {
  submitChange: async (body: { kind: string; action: string; target_id?: number | null; catalog_id?: number | null; payload: Record<string, any> }): Promise<OutcomeChange> =>
    (await api.post('/outcomes/change-requests', body)).data,
  listChanges: async (catalogId?: number | null): Promise<OutcomeChange[]> =>
    (await api.get('/outcomes/change-requests', { params: catalogId ? { catalog_id: catalogId } : {} })).data,
  decideChange: async (id: number, approve: boolean, note?: string): Promise<OutcomeChange> =>
    (await api.post(`/outcomes/change-requests/${id}/decision`, { approve, note })).data,
  // Graduate attributes.
  listGAs: async (): Promise<GA[]> => (await api.get('/outcomes/gas')).data,
  createGA: async (data: { code: string; title: string; description?: string }): Promise<GA> =>
    (await api.post('/outcomes/gas', data)).data,
  deleteGA: async (gaId: number): Promise<void> => { await api.delete(`/outcomes/gas/${gaId}`); },

  // Program learning outcomes, optionally per program.
  listPLOs: async (programId?: number): Promise<PLO[]> =>
    (await api.get('/outcomes/plos', { params: programId ? { program_id: programId } : {} })).data,
  createPLO: async (data: { program_id: number; code: string; title: string; description?: string }): Promise<PLO> =>
    (await api.post('/outcomes/plos', data)).data,
  // Replaces a PLO's GA links.
  setPLOGAs: async (ploId: number, gaIds: number[]): Promise<PLO> =>
    (await api.put(`/outcomes/plos/${ploId}/gas`, { ga_ids: gaIds })).data,
  deletePLO: async (ploId: number): Promise<void> => { await api.delete(`/outcomes/plos/${ploId}`); },

  // Course learning outcomes for a catalog subject.
  listCLOs: async (catalogId: number): Promise<CLO[]> =>
    (await api.get('/outcomes/clos', { params: { catalog_id: catalogId } })).data,
  createCLO: async (data: { catalog_id: number; code: string; title: string; description?: string }): Promise<CLO> =>
    (await api.post('/outcomes/clos', data)).data,
  // AI-extracts CLOs from the course's uploaded outline, creates any that don't
  // already exist, then best-effort maps them to the program's existing PLOs and
  // tags any not-yet-tagged concept-graph nodes with the CLOs they address.
  autoExtractCLOs: async (courseId: number): Promise<{
    created_clos: CLO[]; skipped_existing_count: number; plo_links_created: number; concepts_tagged: number;
  }> => (await api.post('/outcomes/clos/auto-extract', {}, { params: { course_id: courseId }, timeout: 90000 })).data,
  // Replaces a CLO's PLO links.
  setCLOPLOs: async (cloId: number, ploIds: number[]): Promise<CLO> =>
    (await api.put(`/outcomes/clos/${cloId}/plos`, { plo_ids: ploIds })).data,
  deleteCLO: async (cloId: number): Promise<void> => { await api.delete(`/outcomes/clos/${cloId}`); },

  // Concept-to-CLO tags for a subject.
  listConceptCLOMap: async (catalogId: number): Promise<Array<{ concept_node_id: string; concept_name: string; clo_ids: number[] }>> =>
    (await api.get(`/outcomes/catalog/${catalogId}/concept-clo-map`)).data,
  // Sets the CLOs tagged on a concept.
  setConceptCLOs: async (
    catalogId: number, conceptNodeId: string, conceptName: string, cloIds: number[]
  ): Promise<{ concept_node_id: string; concept_name: string; clo_ids: number[] }> =>
    (await api.put(`/outcomes/catalog/${catalogId}/concept-clo-map`, {
      concept_node_id: conceptNodeId, concept_name: conceptName, clo_ids: cloIds,
    })).data,

  // Nodes and edges of the outcome chain for a subject.
  getOutcomesGraph: async (catalogId: number): Promise<{
    clos: Array<{ id: string; code: string; title: string }>;
    plos: Array<{ id: string; code: string; title: string }>;
    gas: Array<{ id: string; code: string; title: string }>;
    clo_plo_edges: Array<{ clo_id: string; plo_id: string }>;
    plo_ga_edges: Array<{ plo_id: string; ga_id: string }>;
    concept_clo_edges: Array<{ concept_node_id: string; concept_name: string; clo_id: string }>;
  }> => (await api.get(`/outcomes/catalog/${catalogId}/graph`)).data,
  // The student's own progress up the outcome chain - written whenever a
  // rubric criterion tagged with a CLO is graded (see backend grade_submission),
  // rolled up to PLO automatically.
  getMyCLOAttainment: async (courseId: number): Promise<CLOAttainment[]> =>
    (await api.get('/outcomes/my-clo-attainment', { params: { course_id: courseId } })).data,
  getMyPLOAttainment: async (): Promise<PLOAttainment[]> =>
    (await api.get('/outcomes/my-plo-attainment')).data,
};

// A student's attainment score for a CLO.
export interface CLOAttainment {
  clo_id: number;
  clo_code: string;
  clo_title: string;
  attainment_score: number;
  evidence_count: number;
}

// A student's attainment score for a PLO.
export interface PLOAttainment {
  plo_id: number;
  plo_code: string;
  plo_title: string;
  attainment_score: number;
  evidence_count: number;
}
