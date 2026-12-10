import api from './http';

// Shape returned by GET /notifications/* - matches backend/app/notifications/schemas.py
export interface NotificationItem {
  id: number;
  type: string;
  title: string;
  message: string;
  link: string | null;
  priority: 'info' | 'success' | 'warning' | 'error';
  is_read: boolean;
  created_at: string;
  read_at: string | null;
}

export interface NotificationListResult {
  items: NotificationItem[];
  unread_count: number;
  total: number;
}

// Notification Services
export const notificationService = {
  // Lists notifications with unread count.
  list: async (params?: { unread_only?: boolean; limit?: number; offset?: number }): Promise<NotificationListResult> => {
    const res = await api.get('/notifications', { params });
    return res.data;
  },
  // Gets only the unread count (for the bell badge).
  unreadCount: async (): Promise<{ unread_count: number }> => {
    const res = await api.get('/notifications/unread-count');
    return res.data;
  },
  // Marks one notification read.
  markRead: async (id: number): Promise<NotificationItem> => {
    const res = await api.patch(`/notifications/${id}/read`);
    return res.data;
  },
  // Marks all notifications read.
  markAllRead: async (): Promise<{ updated: number }> => {
    const res = await api.post('/notifications/read-all');
    return res.data;
  },
  // Deletes one notification.
  remove: async (id: number): Promise<void> => {
    await api.delete(`/notifications/${id}`);
  },
  // Deletes all read notifications.
  clearRead: async (): Promise<{ deleted: number }> => {
    const res = await api.delete('/notifications/read');
    return res.data;
  },
};

// Shape returned by GET/PATCH /notification-preferences/me - matches
// backend/app/notification_preferences/schemas.py. Every field is a boolean
// opt-out toggle (all default true - "everything on" until the user disables one).
export interface NotificationPreferences {
  course_posts: boolean;
  assignment_updates: boolean;
  grading_updates: boolean;
  enrollment_updates: boolean;
  content_processing_updates: boolean;
  system_updates: boolean;
}

// Notification Preferences Service (Settings > Notifications page)
export const notificationPreferencesService = {
  // Gets the notification opt-out settings.
  get: async (): Promise<NotificationPreferences> => {
    const res = await api.get('/notification-preferences/me');
    return res.data;
  },
  // Updates notification settings.
  update: async (data: Partial<NotificationPreferences>): Promise<NotificationPreferences> => {
    const res = await api.patch('/notification-preferences/me', data);
    return res.data;
  },
};
