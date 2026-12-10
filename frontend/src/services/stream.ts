import api, { API_URL } from './http';

// Shape returned by /courses/{id}/announcements - matches backend/app/announcements/schemas.py
export interface AnnouncementItem {
  id: number;
  course_id: number;
  teacher_id: number;
  teacher_name: string | null;
  content: string;
  created_at: string;
  updated_at: string | null;
}

// Class Stream (announcements) Services
export const announcementService = {
  // Lists announcements for a course.
  list: async (courseId: number): Promise<AnnouncementItem[]> => {
    const res = await api.get(`/courses/${courseId}/announcements`);
    return res.data;
  },
  // Posts an announcement.
  create: async (courseId: number, content: string): Promise<AnnouncementItem> => {
    const res = await api.post(`/courses/${courseId}/announcements`, { content });
    return res.data;
  },
  // Edits an announcement.
  update: async (courseId: number, announcementId: number, content: string): Promise<AnnouncementItem> => {
    const res = await api.patch(`/courses/${courseId}/announcements/${announcementId}`, { content });
    return res.data;
  },
  // Deletes an announcement.
  remove: async (courseId: number, announcementId: number): Promise<void> => {
    await api.delete(`/courses/${courseId}/announcements/${announcementId}`);
  },
};

// Shape returned by /courses/{id}/materials - matches backend/app/materials/schemas.py
export interface MaterialItem {
  id: number;
  course_id: number;
  teacher_id: number;
  teacher_name: string | null;
  title: string;
  description: string | null;
  attachment_filename: string | null;
  external_link: string | null;
  created_at: string;
  updated_at: string | null;
}

// Materials (Classroom-style resource posts) Services
export const materialService = {
  // Lists materials for a course.
  list: async (courseId: number): Promise<MaterialItem[]> => {
    const res = await api.get(`/courses/${courseId}/materials`);
    return res.data;
  },
  // Posts a material (optional file/link).
  create: async (
    courseId: number,
    data: { title: string; description?: string; external_link?: string; file?: File }
  ): Promise<MaterialItem> => {
    const formData = new FormData();
    formData.append('title', data.title);
    if (data.description) formData.append('description', data.description);
    if (data.external_link) formData.append('external_link', data.external_link);
    if (data.file) formData.append('file', data.file);
    const res = await api.post(`/courses/${courseId}/materials`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 60000,
    });
    return res.data;
  },
  // Edits a material.
  update: async (
    courseId: number,
    materialId: number,
    data: { title?: string; description?: string; external_link?: string }
  ): Promise<MaterialItem> => {
    const res = await api.patch(`/courses/${courseId}/materials/${materialId}`, data);
    return res.data;
  },
  // Deletes a material.
  remove: async (courseId: number, materialId: number): Promise<void> => {
    await api.delete(`/courses/${courseId}/materials/${materialId}`);
  },
  // Builds the download URL for the attachment (needs auth header).
  downloadAttachmentUrl: (courseId: number, materialId: number) =>
    `${API_URL}/courses/${courseId}/materials/${materialId}/download`,
};

// Shape returned by /courses/{id}/meetings - matches backend/app/meetings/schemas.py
export interface MeetingItem {
  id: number;
  course_id: number;
  teacher_id: number;
  teacher_name: string | null;
  title: string;
  description: string | null;
  meeting_link: string;
  scheduled_at: string;
  duration_minutes: number | null;
  created_at: string;
  updated_at: string | null;
}

// Meetings (lecture/live-session posts) Services
export const meetingService = {
  // Lists meetings for a course.
  list: async (courseId: number): Promise<MeetingItem[]> => {
    const res = await api.get(`/courses/${courseId}/meetings`);
    return res.data;
  },
  // Schedules a meeting.
  create: async (
    courseId: number,
    data: { title: string; description?: string; meeting_link: string; scheduled_at: string; duration_minutes?: number }
  ): Promise<MeetingItem> => {
    const res = await api.post(`/courses/${courseId}/meetings`, data);
    return res.data;
  },
  // Edits a meeting.
  update: async (
    courseId: number,
    meetingId: number,
    data: { title?: string; description?: string; meeting_link?: string; scheduled_at?: string; duration_minutes?: number }
  ): Promise<MeetingItem> => {
    const res = await api.patch(`/courses/${courseId}/meetings/${meetingId}`, data);
    return res.data;
  },
  // Deletes a meeting.
  remove: async (courseId: number, meetingId: number): Promise<void> => {
    await api.delete(`/courses/${courseId}/meetings/${meetingId}`);
  },
};

// Shape returned by GET /courses/{id}/stream - matches backend/app/stream/schemas.py.
// A flattened union of Announcement/Assignment/Material/Meeting fields tagged by
// `post_type`; fields that don't apply to a given post_type are null.
export interface StreamItem {
  id: number;
  post_type: 'announcement' | 'assignment' | 'material' | 'meeting' | 'file';
  file_id?: number | null;
  visible_to_students?: boolean | null;
  course_id: number;
  teacher_id: number;
  teacher_name: string | null;
  title: string | null;
  content: string | null;
  created_at: string;
  updated_at: string | null;
  due_date: string | null;
  points: number | null;
  attachment_filename: string | null;
  external_link: string | null;
  meeting_link: string | null;
  scheduled_at: string | null;
  duration_minutes: number | null;
}

// Unified Class Stream Service - merges announcements/assignments/materials/meetings
export const streamService = {
  // Gets the combined class stream.
  list: async (courseId: number): Promise<StreamItem[]> => {
    const res = await api.get(`/courses/${courseId}/stream`);
    return res.data;
  },
};

// Shape returned by GET /students/me/todo - matches backend/app/students/schemas.py
export interface TodoItem {
  assignment_id: number;
  course_id: number;
  course_name: string;
  title: string;
  due_date: string | null;
  points: number | null;
  status: 'missing' | 'submitted' | 'late';
  submitted_at: string | null;
  grade: number | null;
}

// Student To-Do Service
export const studentService = {
  // Gets the student's to-do list with optional sort/filter.
  getTodo: async (sort?: 'due_date' | 'course', filter?: 'upcoming' | 'missing' | 'done'): Promise<TodoItem[]> => {
    const res = await api.get('/students/me/todo', { params: { sort, filter } });
    return res.data;
  },
};

// Shape returned by GET /calendar/me - matches backend/app/calendar/schemas.py.
// A flattened Assignment-due-date / Meeting-time entry, Google-Classroom-Calendar
// style, across every course the current user has a stake in.
export interface CalendarEventItem {
  id: number;
  type: 'assignment' | 'meeting' | 'exam' | 'live_quiz' | 'schedule_topic';
  title: string;
  course_id: number;
  course_name: string;
  date: string;
  points: number | null;
  meeting_link: string | null;
  end_date?: string | null; // exam close time / meeting end
  status?: string | null;
  visible_to_students?: boolean; // false = teacher-only (e.g. a Draft exam)
  topics?: string[] | null; // schedule topics planned for that week
  link?: string | null;
}

// Calendar Service - aggregated assignment due dates + meeting times
export const calendarService = {
  // Gets calendar events across the user's courses.
  getMyCalendar: async (): Promise<CalendarEventItem[]> => {
    const res = await api.get('/calendar/me');
    return res.data;
  },
};

// Contact Service - public (no-auth) landing-page contact form, forwards to the
// platform's configured SMTP_EMAIL via backend/app/contact/routes.py.
export const contactService = {
  // Sends a message from the landing-page contact form.
  send: async (data: { name: string; email: string; message: string }): Promise<{ success: boolean; detail: string }> => {
    const res = await api.post('/contact', data);
    return res.data;
  },
};
