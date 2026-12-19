import api from './http';

export interface TemplateLevel { label: string; points: number; description?: string | null }
export interface TemplateCriterion { title: string; description?: string | null; max_points: number; levels: TemplateLevel[] }
export interface RubricTemplate {
  id: number;
  name: string;
  applies_to: 'assignment' | 'quiz' | 'both';
  criteria: TemplateCriterion[];
  builtin?: boolean;
  default_for_assignment?: boolean;
  default_for_quiz?: boolean;
}
export type RubricTemplateInput = Omit<RubricTemplate, 'id' | 'builtin'>;

// A teacher's reusable rubrics; negative ids are the platform's standard detailed ones.
export const rubricTemplateService = {
  list: async (): Promise<RubricTemplate[]> => (await api.get('/rubric-templates')).data,
  create: async (body: RubricTemplateInput): Promise<RubricTemplate> => (await api.post('/rubric-templates', body)).data,
  update: async (id: number, body: RubricTemplateInput): Promise<RubricTemplate> => (await api.put(`/rubric-templates/${id}`, body)).data,
  remove: async (id: number): Promise<void> => { await api.delete(`/rubric-templates/${id}`); },
};
