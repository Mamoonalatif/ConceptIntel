import api from './http';

// Shape returned by GET/POST /assistant/messages - matches backend/app/assistant/schemas.py
export interface ChatMessageItem {
  id: number;
  role: string;
  content: string;
  created_at: string;
  conversation_id?: number | null;
  // Course material the reply was grounded on (RAG); only present on a freshly received reply.
  sources?: { citation: string; score: number }[];
}

// AI Assistant Services - a single ongoing per-user chat thread backed by OpenAI
// (with a graceful "not configured" fallback reply if the key is missing/invalid).
export interface ConversationItem { id: number; title: string; updated_at: string | null }

export const assistantService = {
  // Saved chats, most recent first.
  getConversations: async (): Promise<ConversationItem[]> => {
    const res = await api.get('/assistant/conversations');
    return res.data;
  },
  deleteConversation: async (id: number): Promise<void> => {
    await api.delete(`/assistant/conversations/${id}`);
  },
  // Loads the chat history.
  getMessages: async (limit?: number, conversationId?: number | null): Promise<ChatMessageItem[]> => {
    const res = await api.get('/assistant/messages', { params: { ...(limit ? { limit } : {}), ...(conversationId ? { conversation_id: conversationId } : {}) } });
    return res.data;
  },
  // Sends a message and returns the assistant reply.
  sendMessage: async (content: string, courseId?: number | null, conversationId?: number | null): Promise<ChatMessageItem> => {
    // Longer than the shared 20s default: a reply can include a course-material search
    // (first call loads the embedding model) plus the AI call, and a provider
    // fallback on top of that.
    const res = await api.post('/assistant/messages', { content, course_id: courseId ?? null, conversation_id: conversationId ?? null }, { timeout: 90000 });
    return res.data;
  },
  // Clears the chat history.
  clearMessages: async (): Promise<void> => {
    await api.delete('/assistant/messages');
  },
};
