import api from './http';

// Shape returned by GET/POST /api/programs, PUT /api/programs/{id}
export interface ProgramItem {
  id: number;
  name: string;
  code: string | null;
  description: string | null;
}

// Shape returned by GET /auth/admin/staff/{user_id}/scope
export interface StaffScope {
  program_ids: number[];
  course_ids: number[];
}

// Program Services: admin-only CRUD over the Program catalog grouping
// (GET is available to any authenticated user - used by pickers elsewhere).
export const programService = {
  // Lists all programs.
  list: async (): Promise<ProgramItem[]> => {
    const res = await api.get('/programs');
    return res.data;
  },
  // Creates a program (admin).
  create: async (data: { name: string; code?: string; description?: string }): Promise<ProgramItem> => {
    const res = await api.post('/programs', data);
    return res.data;
  },
  // Edits a program (admin).
  update: async (id: number, data: { name?: string; code?: string; description?: string }): Promise<ProgramItem> => {
    const res = await api.put(`/programs/${id}`, data);
    return res.data;
  },
  // Deletes a program (admin).
  delete: async (id: number): Promise<void> => {
    await api.delete(`/programs/${id}`);
  },
  // Program Coordinator scope - which program(s) a coordinator actually oversees.
  // Additive (a coordinator can cover more than one program), admin-only.
  listCoordinators: async (programId: number): Promise<ProgramCoordinatorEntry[]> => {
    const res = await api.get(`/programs/${programId}/coordinators`);
    return res.data;
  },
  // Makes a user coordinator of the program.
  assignCoordinator: async (programId: number, userId: number) => {
    const res = await api.post(`/programs/${programId}/coordinators`, { user_id: userId });
    return res.data;
  },
  // Removes a coordinator from the program.
  removeCoordinator: async (programId: number, userId: number) => {
    const res = await api.delete(`/programs/${programId}/coordinators/${userId}`);
    return res.data;
  },
};

// A user assigned as coordinator of a program.
export interface ProgramCoordinatorEntry {
  id: number;
  full_name: string;
  email: string;
}

// Admin Services
export const adminService = {
  // Creates a teacher account.
  createTeacher: async (data: { email: string; full_name: string }) => {
    const res = await api.post('/auth/admin/teachers', data);
    return res.data;
  },
  // Lists teacher-access requests, optionally by status.
  listTeacherRequests: async (statusFilter?: string) => {
    const res = await api.get('/auth/admin/teacher-requests', {
      params: statusFilter ? { status_filter: statusFilter } : undefined,
    });
    return res.data;
  },
  // Approves a teacher-access request.
  approveTeacherRequest: async (id: number) => {
    const res = await api.post(`/auth/admin/teacher-requests/${id}/approve`);
    return res.data;
  },
  // Rejects a teacher-access request.
  rejectTeacherRequest: async (id: number) => {
    const res = await api.post(`/auth/admin/teacher-requests/${id}/reject`);
    return res.data;
  },
  // Program/Course Coordinators are never created fresh - they're always an existing
  // teacher whose role is changed here, so they keep their existing login credentials.
  listStaff: async (role?: 'teacher' | 'program_coordinator' | 'course_coordinator') => {
    const res = await api.get('/auth/admin/staff', { params: role ? { role } : undefined });
    return res.data;
  },
  changeStaffRole: async (
    userId: number,
    role: 'teacher' | 'program_coordinator' | 'course_coordinator',
    scope?: { program_ids?: number[]; course_ids?: number[] }
  ) => {
    const res = await api.patch(`/auth/admin/staff/${userId}/role`, { role, ...scope });
    return res.data;
  },
  // Programs/courses a staff member is scoped to.
  listStaffScope: async (userId: number): Promise<StaffScope> => {
    const res = await api.get(`/auth/admin/staff/${userId}/scope`);
    return res.data;
  },
  // Scoped to program coordinators (not admin-only) - used by their course-coordinator
  // assignment picker, since /auth/admin/staff is admin-gated.
  listCoordinatorEligibleUsers: async () => {
    const res = await api.get('/auth/coordinator/eligible-users');
    return res.data;
  },
  // Searchable list of all users.
  listAllUsers: async (params?: { role?: string; search?: string; is_active?: boolean }) => {
    const res = await api.get('/auth/admin/all-users', { params });
    return res.data;
  },
  // Edits a user (name, email, role, active flag).
  updateUser: async (userId: number, data: { full_name?: string; email?: string; role?: string; is_active?: boolean }) => {
    const res = await api.put(`/auth/admin/users/${userId}`, data);
    return res.data;
  },
  // Deletes a user.
  deleteUser: async (userId: number) => {
    const res = await api.delete(`/auth/admin/users/${userId}`);
    return res.data;
  },
  // Downloads the users list as a CSV blob.
  exportUsersCsv: async (params?: { role?: string; search?: string; is_active?: boolean }) => {
    const res = await api.get('/auth/admin/users/export-csv', {
      params,
      responseType: 'blob',
    });
    return res.data;
  },
  // Lists activity/audit log entries.
  listAdminLogs: async (event_type?: string) => {
    const res = await api.get('/auth/admin/logs', { params: event_type ? { event_type } : undefined });
    return res.data;
  },
  // Program/Course Coordinator as ADDITIONAL authority flags on an existing teacher
  // account (older, alternate model to the role-based listStaff/changeStaffRole above -
  // kept for callers still using it; see StaffAuthoritiesUpdate on the backend).
  listStaffByAuthority: async (authority?: 'program_coordinator' | 'course_coordinator') => {
    const res = await api.get('/auth/admin/staff', { params: authority ? { authority } : undefined });
    return res.data;
  },
  // Sets coordinator authority flags on a teacher.
  updateStaffAuthorities: async (userId: number, authorities: { is_program_coordinator?: boolean; is_course_coordinator?: boolean }) => {
    const res = await api.patch(`/auth/admin/staff/${userId}/authorities`, authorities);
    return res.data;
  },
};

// Program Coordinator Services: predefined-course catalog CRUD, prerequisite mapping,
// course deletion. Admin can hit the same endpoints too (see backend/app/auth/routes.py).
export const programCoordinatorService = {
  // Lists the predefined course catalog.
  listCatalog: async () => {
    const res = await api.get('/courses/admin/catalog');
    return res.data;
  },
  // Adds a catalog subject (with optional prerequisite).
  createCatalogEntry: async (data: { name: string; code: string; prerequisite_catalog_id?: number | null }) => {
    const res = await api.post('/courses/admin/catalog', data);
    return res.data;
  },
  // Edits a catalog subject.
  updateCatalogEntry: async (id: number, data: { name?: string; code?: string; prerequisite_catalog_id?: number | null }) => {
    const res = await api.put(`/courses/admin/catalog/${id}`, data);
    return res.data;
  },
  // Deletes a catalog subject.
  deleteCatalogEntry: async (id: number) => {
    const res = await api.delete(`/courses/admin/catalog/${id}`);
    return res.data;
  },
  // Edits a course as coordinator/admin.
  updateCourse: async (id: number, data: any) => {
    const res = await api.put(`/courses/admin/${id}`, data);
    return res.data;
  },
  // Deletes a course as coordinator/admin.
  deleteCourse: async (id: number) => {
    const res = await api.delete(`/courses/admin/${id}`);
    return res.data;
  },
  // Course Coordinator assignment - a Program Coordinator (or admin) designates a
  // Course Coordinator for a catalog SUBJECT (not a specific running section)
  // under their own program(s), without going through admin. Scoped this way so
  // a coordinator can be assigned before any course section exists yet - see
  // backend/app/database/models.py CourseCoordinatorAssignment for why.
  listCourseCoordinators: async (catalogId: number): Promise<CourseCoordinatorEntry[]> => {
    const res = await api.get(`/courses/admin/catalog/${catalogId}/coordinators`);
    return res.data;
  },
  assignCourseCoordinator: async (catalogId: number, userId: number) => {
    const res = await api.post(`/courses/admin/catalog/${catalogId}/coordinator`, { user_id: userId });
    return res.data;
  },
  removeCourseCoordinator: async (catalogId: number, userId: number) => {
    const res = await api.delete(`/courses/admin/catalog/${catalogId}/coordinator/${userId}`);
    return res.data;
  },
};

// Shape returned by GET /courses/{course_id}/coordinators
export interface CourseCoordinatorEntry {
  id: number;
  full_name: string;
  email: string;
}

// Course Coordinator Services: course-info updates (status/dates/description/
// capacity - not catalog or prerequisite, see backend), plus the course-level
// knowledge-graph approve/reject toggle. Newer content also flows through
// graphService's revision approve/reject (content-visible, per-submission) - see
// CourseCoordinatorDashboard.tsx - but the blind course-level toggle below is still
// a live backend endpoint and kept here for any caller still using it.
export const courseCoordinatorService = {
  // Edits course info (status, dates, description, capacity).
  updateCourse: async (id: number, data: any) => {
    const res = await api.put(`/courses/admin/${id}`, data);
    return res.data;
  },
  // Approves the course-level knowledge graph.
  approveGraph: async (courseId: number) => {
    const res = await api.post(`/graph/course/${courseId}/approve`);
    return res.data;
  },
  // Rejects the course-level knowledge graph.
  rejectGraph: async (courseId: number) => {
    const res = await api.post(`/graph/course/${courseId}/reject`);
    return res.data;
  },
};
