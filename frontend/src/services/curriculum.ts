import api from './http';

// ── Curriculum: outline (chapters/topics) -> chapter content -> hierarchy ─────
export interface OutlineChapter {
  id: number;
  number: number;
  title: string;
  status: 'Draft' | 'Approved';
  topics: string[];
}

export interface OutlineState {
  status: 'None' | 'Draft' | 'Approved';
  chapters: OutlineChapter[];
}

export interface ChapterCoverageFile {
  file_id: number;
  filename: string;
  /** "pending" | "heading" | "whole_file" | "mapped" | "unresolved" */
  method: string;
  complete: boolean;
  file_status: string;
}

export interface ChapterCoverage {
  chapter_id: number;
  number: number;
  title: string;
  /** True only when the chapter's text was located in a complete, processed upload. */
  ready: boolean;
  files: ChapterCoverageFile[];
}

export interface HierarchyConcept {
  id: string;
  name: string;
  chapter_summary: string;
  /** True when the chapter re-uses the concept without adding anything new. */
  adds_nothing: boolean;
  /** Verbatim book passage this chapter's context came from ('' when none was found). */
  evidence?: string;
  evidence_section?: string;
}

export interface ConceptCoverageChapter {
  number: number;
  title: string;
  topic_count: number;
  concept_count: number;
  empty_topics: string[];
  without_evidence: number;
  has_text: boolean;
  state: 'no_text' | 'not_generated' | 'gaps' | 'complete';
}

export interface ConceptCoverage {
  chapters: ConceptCoverageChapter[];
  totals: { chapters: number; complete: number; concepts: number; empty_topics: number; without_evidence: number };
}

export interface HierarchyChapter {
  number: number;
  title: string;
  topics: Array<{ name: string; extra?: boolean; concepts: HierarchyConcept[] }>;
}

export interface MapJob { status: 'running' | 'done' | 'error'; result: BookMapProposal | null; error: string | null }

export interface BookMapProposal {
  book_chapters: { number: number; title: string; start_char: number; chars: number }[];
  mapping: { chapter_id: number; number: number; title: string; book_chapters: number[] }[];
}

export interface GuideCoverage {
  checked: number;
  covered: Array<{ topic: string; concept: string }>;
  missing: string[];
}

export const curriculumService = {
  getOutline: async (courseId: number): Promise<OutlineState> => {
    const res = await api.get(`/curriculum/${courseId}/outline`);
    return res.data;
  },
  // Proposes chapters + topics (a DRAFT) from the uploaded course outline.
  generateOutline: async (courseId: number): Promise<OutlineState> => {
    const res = await api.post(`/curriculum/${courseId}/outline/generate`, {}, { timeout: 90000 });
    return res.data;
  },
  saveOutline: async (courseId: number, chapters: Array<{ title: string; topics: string[] }>): Promise<OutlineState> => {
    const res = await api.put(`/curriculum/${courseId}/outline`, { chapters });
    return res.data;
  },
  approveOutline: async (courseId: number): Promise<OutlineState> => {
    const res = await api.post(`/curriculum/${courseId}/outline/approve`);
    return res.data;
  },
  // Assigns an already-uploaded file to the chapters it covers.
  declareChapters: async (fileId: number, chapterIds: number[], complete = true) => {
    const res = await api.post(`/curriculum/files/${fileId}/chapters`, { chapter_ids: chapterIds, complete });
    return res.data;
  },
  // Whole-book PDFs: starts the AI mapping as a background job on the server (it keeps running if the page is left).
  startBookMapping: async (fileId: number): Promise<{ file_id: number; status: string }> => {
    const res = await api.post(`/curriculum/files/${fileId}/chapter-map`, {});
    return res.data;
  },
  // Every mapping job of the course: running / done (with the proposal) / error. Read on page load and while polling.
  getMapJobs: async (courseId: number): Promise<Record<string, MapJob>> => {
    const res = await api.get(`/curriculum/${courseId}/chapter-maps`);
    return res.data.jobs;
  },
  dismissMapJob: async (fileId: number) => {
    await api.delete(`/curriculum/files/${fileId}/chapter-map`);
  },
  // Saves the teacher's confirmed mapping: one entry per outline chapter, book_chapters [] = "not in this book".
  confirmBookMapping: async (fileId: number, mapping: { chapter_id: number; book_chapters: number[] }[]) => {
    const res = await api.post(`/curriculum/files/${fileId}/chapter-map/confirm`, { mapping }, { timeout: 60000 });
    return res.data;
  },
  getCoverage: async (courseId: number): Promise<{ chapters: ChapterCoverage[] }> => {
    const res = await api.get(`/curriculum/${courseId}/coverage`);
    return res.data;
  },
  // Starts concept generation for the chosen chapters only.
  generate: async (courseId: number, chapterIds: number[], teacherNotes?: string) => {
    const res = await api.post(`/curriculum/${courseId}/generate`, { chapter_ids: chapterIds, teacher_notes: teacherNotes });
    return res.data as { job_id: number; status: string; chapters: number[] };
  },
  getHierarchy: async (courseId: number): Promise<{ chapters: HierarchyChapter[] }> => {
    const res = await api.get(`/curriculum/${courseId}/hierarchy`);
    return res.data;
  },
  // What the approved graph still lacks, per chapter (read-only, no AI).
  getConceptCoverage: async (courseId: number): Promise<ConceptCoverage> => {
    const res = await api.get(`/curriculum/${courseId}/concept-coverage`);
    return res.data;
  },
  // CSV of every approved concept with blank rating columns; saved through the browser.
  downloadRatingSheet: async (courseId: number): Promise<void> => {
    const res = await api.get(`/curriculum/${courseId}/rating-sheet.csv`, { responseType: 'blob', cache: false } as any);
    const url = URL.createObjectURL(res.data);
    const a = document.createElement('a');
    a.href = url;
    a.download = `concept-rating-sheet-course-${courseId}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  },
  // Deletes this course's failed runs (they produced nothing). Returns how many were removed.
  // One AI call: which topics of the uploaded course guide have no approved concept.
  checkGuideCoverage: async (courseId: number): Promise<GuideCoverage> => {
    const res = await api.post(`/curriculum/${courseId}/guide-coverage`, undefined, { timeout: 90000 });
    return res.data;
  },
  clearFailedRuns: async (courseId: number): Promise<{ removed: number }> => {
    const res = await api.delete(`/curriculum/${courseId}/failed-runs`);
    return res.data;
  },
};
