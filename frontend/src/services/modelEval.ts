import api from './http';

// Admin "Model comparison" page: benchmark reports, the model in use now, and teacher-rating accuracy.
export interface ActiveModel { provider: string; text_model: string; game_model: string; paid: boolean }

export interface BenchmarkReport {
  name: string;
  run_at: string;
  runs_per_model: number | null;
  input: string;
  columns: string[];
  rows: Array<Record<string, string>>;
  errors: Record<string, string>;
}

export interface ModelRating {
  model: string; total: number; correct: number; wrong: number; unclear: number; unrated: number; invalid: number;
  accuracy: number | null;
}

export interface RatingResult { name: string; scored_at: string; models: ModelRating[] }

export interface ModelEvalOverview { active: ActiveModel; reports: BenchmarkReport[]; ratings: RatingResult[] }

export const modelEvalService = {
  overview: async (): Promise<ModelEvalOverview> => (await api.get('/model-eval/overview')).data,
  scoreRatings: async (sheet: File, key: File): Promise<RatingResult> => {
    const form = new FormData();
    form.append('sheet', sheet);
    form.append('key', key);
    return (await api.post('/model-eval/ratings', form)).data;
  },
};
