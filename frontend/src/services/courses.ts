import api from './http';

// Minimal, read-only course preview shape returned by GET /courses/lookup/{code}
export interface CourseLookup {
  name: string;
  code: string | null;
}

// Course Services
export const courseService = {
  // Downloads the HEC-style course outline template (.docx) pre-filled for this course.
  downloadOutlineTemplate: async (courseId: number): Promise<Blob> => {
    const res = await api.get(`/courses/${courseId}/outline-template`, { responseType: 'blob', cache: false } as any);
    return res.data;
  },
  // Creates a course.
  create: async (courseData: any) => {
    const res = await api.post('/courses', courseData);
    return res.data;
  },
  // Lists all courses.
  getAll: async () => {
    const res = await api.get('/courses/all');
    return res.data;
  },
  // Lists the current teacher's courses.
  getTeacherCourses: async () => {
    const res = await api.get('/courses/teacher/my-courses');
    return res.data;
  },
  // Lists the subject catalog.
  getCatalog: async () => {
    const res = await api.get('/courses/catalog');
    return res.data;
  },
  // Previews a course from its enrollment code.
  lookupByCode: async (enrollmentCode: string): Promise<CourseLookup> => {
    const res = await api.get(`/courses/lookup/${enrollmentCode}`);
    return res.data;
  },
  // Gets one course.
  getDetails: async (id: number) => {
    const res = await api.get(`/courses/${id}`);
    return res.data;
  },
  // Edits a course.
  update: async (id: number, updateData: any) => {
    const res = await api.put(`/courses/${id}`, updateData);
    return res.data;
  },
  // Deletes a course.
  delete: async (id: number) => {
    const res = await api.delete(`/courses/${id}`);
    return res.data;
  },
  // Issues a new enrollment code.
  regenerateCode: async (id: number) => {
    const res = await api.post(`/courses/${id}/generate-code`);
    return res.data;
  },
};
