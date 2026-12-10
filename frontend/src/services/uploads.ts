import api from './http';

// Shape returned by GET /files/course/{id}/search - a semantic search hit over the
// course's uploaded material (text chunks + image captions).
export interface ContentSearchResult {
  text: string;
  score: number;
  source_type: string;
  citation: string;
}

// Content Upload Services
export const uploadService = {
  // materialKind splits the two genuinely different things a teacher uploads:
  //   'material' - slides/notes/chapters. Chunked and embedded, then retrieved to
  //                ground content generation and assignment grading.
  //   'outline'  - the course outline/syllabus. Never embedded; passed to concept
  //                extraction as scope context instead. Uploading an outline AS
  //                material is what previously put "Credit Hours" and "Halliday"
  //                into the concept graph as if they were concepts.
  uploadFile: async (
    courseId: number,
    file: File,
    materialKind: 'material' | 'outline' = 'material',
    // Outline chapters this material covers (see curriculumService). `chaptersComplete`
    // is the teacher's confirmation that the file holds the WHOLE of each chapter.
    chapters?: { chapterIds: number[]; chaptersComplete?: boolean },
    // Teacher's choice: share this file with enrolled students (default: hidden).
    visibleToStudents = false,
  ) => {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('material_kind', materialKind);
    formData.append('visible_to_students', String(visibleToStudents));
    if (chapters && chapters.chapterIds.length > 0) {
      formData.append('chapter_ids', chapters.chapterIds.join(','));
      formData.append('chapters_complete', String(chapters.chaptersComplete ?? true));
    }
    const res = await api.post(`/files/upload/${courseId}`, formData, {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
      timeout: 60000,
    });
    return res.data;
  },
  // Lists files uploaded to a course.
  getCourseFiles: async (courseId: number) => {
    const res = await api.get(`/files/course/${courseId}`);
    return res.data;
  },
  // Semantic search over the course material.
  searchContent: async (courseId: number, query: string): Promise<ContentSearchResult[]> => {
    // 60s: the first search after a backend restart may have to load the embedding model.
    const res = await api.get(`/files/course/${courseId}/search`, { params: { q: query }, timeout: 60000 });
    return res.data;
  },
  // Shows or hides an uploaded file for students (owner teacher only).
  setFileVisibility: async (fileId: number, visible: boolean) => {
    const res = await api.patch(`/files/${fileId}/visibility`, { visible_to_students: visible });
    return res.data;
  },
  // Deletes an uploaded file.
  deleteFile: async (fileId: number) => {
    const res = await api.delete(`/files/${fileId}`);
    return res.data;
  },
  // Re-runs processing (OCR/embedding) on a file.
  reprocessFile: async (fileId: number) => {
    const res = await api.post(`/files/${fileId}/process`);
    return res.data;
  },
  // Replaces a file with a new upload.
  replaceFile: async (fileId: number, file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    const res = await api.put(`/files/${fileId}`, formData, {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
      timeout: 60000,
    });
    return res.data;
  },
};
