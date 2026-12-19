// RubricTemplatesPage: a teacher builds reusable detailed rubrics (criteria with Excellent/Good/Fair/Poor wording)
// that are applied automatically to every assignment and quiz they generate.
import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ClipboardCheck, Copy, Plus, Trash2, Star } from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { useAuth } from '../context/AuthContext';
import { getPrimaryNavItems } from '../lib/roleNav';
import { apiErrorMessage } from '../lib/apiError';
import { rubricTemplateService } from '../services/api';
import type { RubricTemplate, TemplateCriterion } from '../services/api';

const LEVELS = ['Excellent', 'Good', 'Fair', 'Poor'];
const SHARE = [1, 0.75, 0.5, 0.25];

const blankCriterion = (): TemplateCriterion => ({
  title: '', description: '', max_points: 10,
  levels: LEVELS.map((label, i) => ({ label, points: 10 * SHARE[i], description: '' })),
});

// Keeps the four level marks in step when the criterion's maximum changes.
const rescale = (c: TemplateCriterion, max: number): TemplateCriterion => ({
  ...c, max_points: max, levels: c.levels.map((l, i) => ({ ...l, points: Math.round(max * (SHARE[i] ?? 0.25) * 100) / 100 })),
});

const RubricTemplatesPage: React.FC = () => {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [templates, setTemplates] = useState<RubricTemplate[]>([]);
  const [draft, setDraft] = useState<RubricTemplate | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const load = () => rubricTemplateService.list().then(setTemplates).catch((e) => setError(apiErrorMessage(e, 'Could not load rubric templates.')));
  useEffect(() => { load(); }, []);

  const total = (d: RubricTemplate) => d.criteria.reduce((a, c) => a + (Number(c.max_points) || 0), 0);
  const startNew = () => setDraft({ id: 0, name: '', applies_to: 'both', criteria: [blankCriterion()], default_for_assignment: false, default_for_quiz: false });
  // Copying a standard rubric is the quickest way to make your own: it arrives fully written and you edit what you want.
  const copy = (t: RubricTemplate) => setDraft({ ...JSON.parse(JSON.stringify(t)), id: 0, builtin: false, name: `${t.name} (my copy)`, default_for_assignment: false, default_for_quiz: false });

  const patchCriterion = (i: number, fn: (c: TemplateCriterion) => TemplateCriterion) =>
    setDraft((d) => d && ({ ...d, criteria: d.criteria.map((c, k) => (k === i ? fn(c) : c)) }));

  const save = async () => {
    if (!draft) return;
    if (!draft.name.trim()) { setError('Give the template a name.'); return; }
    if (!draft.criteria.length || draft.criteria.some((c) => !c.title.trim())) { setError('Every criterion needs a title.'); return; }
    setSaving(true); setError('');
    try {
      const { id, builtin, ...body } = draft;
      if (id) await rubricTemplateService.update(id, body); else await rubricTemplateService.create(body);
      setDraft(null);
      await load();
    } catch (e) { setError(apiErrorMessage(e, 'Could not save the template.')); } finally { setSaving(false); }
  };

  const remove = async (t: RubricTemplate) => {
    if (!window.confirm(`Delete "${t.name}"? Items already generated keep their rubric.`)) return;
    try { await rubricTemplateService.remove(t.id); await load(); } catch (e) { setError(apiErrorMessage(e, 'Could not delete the template.')); }
  };

  return (
    <AppShell roleLabel="Rubric Templates" logoIcon={ClipboardCheck} navItems={getPrimaryNavItems(user, navigate)}>
      <div className="max-w-5xl mx-auto space-y-5 animate-fade-in">
        <div className="flex items-start justify-between gap-3 flex-wrap">
          <div>
            <h1 className="text-2xl font-bold text-text-primary">Rubric templates</h1>
            <p className="text-sm text-text-secondary mt-1">
              A template is a detailed marking rubric. The one you mark as default is applied to every assignment and quiz you generate. You can still pick another template for a single item.
            </p>
          </div>
          {!draft && <button className="btn-primary text-sm inline-flex items-center gap-1.5" onClick={startNew}><Plus size={14} />New template</button>}
        </div>
        {error && <div className="bg-red-50 border border-red-200 text-red-600 rounded-xl p-3 text-xs">{error}</div>}

        {draft ? (
          <div className="bg-white dark:bg-slate-900 border border-border rounded-2xl p-5 space-y-4">
            <div className="grid sm:grid-cols-3 gap-3">
              <div className="sm:col-span-2">
                <label className="block text-xs font-semibold text-text-secondary mb-1">Template name</label>
                <input className="input-light w-full text-sm" value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
              </div>
              <div>
                <label className="block text-xs font-semibold text-text-secondary mb-1">Use for</label>
                <select className="input-light w-full text-sm" value={draft.applies_to} onChange={(e) => setDraft({ ...draft, applies_to: e.target.value as RubricTemplate['applies_to'] })}>
                  <option value="both">Assignments and quizzes</option>
                  <option value="assignment">Assignments only</option>
                  <option value="quiz">Quizzes only</option>
                </select>
              </div>
            </div>
            <div className="flex flex-wrap gap-4 text-xs text-text-secondary">
              {draft.applies_to !== 'quiz' && <label className="inline-flex items-center gap-1.5"><input type="checkbox" checked={!!draft.default_for_assignment} onChange={(e) => setDraft({ ...draft, default_for_assignment: e.target.checked })} />Default for assignments</label>}
              {draft.applies_to !== 'assignment' && <label className="inline-flex items-center gap-1.5"><input type="checkbox" checked={!!draft.default_for_quiz} onChange={(e) => setDraft({ ...draft, default_for_quiz: e.target.checked })} />Default for quizzes</label>}
              <span className="ml-auto font-semibold text-text-primary">Total: {total(draft)} points</span>
            </div>
            <p className="text-[11px] text-text-muted">Tip: write <code>{'{concept}'}</code> in a description and it is replaced by the concept each item is about.</p>

            {draft.criteria.map((c, i) => (
              <div key={i} className="border border-border rounded-xl p-3 space-y-2">
                <div className="flex gap-2">
                  <input className="input-light flex-1 text-sm font-semibold" placeholder="Criterion title" value={c.title} onChange={(e) => patchCriterion(i, (x) => ({ ...x, title: e.target.value }))} />
                  <input type="number" min={0} className="input-light w-24 text-sm" value={c.max_points} onChange={(e) => patchCriterion(i, (x) => rescale(x, Number(e.target.value) || 0))} title="Points" />
                  <button className="text-red-500 p-2" title="Remove criterion" onClick={() => setDraft({ ...draft, criteria: draft.criteria.filter((_, k) => k !== i) })}><Trash2 size={15} /></button>
                </div>
                <input className="input-light w-full text-xs" placeholder="What this criterion looks at" value={c.description || ''} onChange={(e) => patchCriterion(i, (x) => ({ ...x, description: e.target.value }))} />
                <div className="grid sm:grid-cols-4 gap-2">
                  {c.levels.map((l, k) => (
                    <div key={l.label}>
                      <label className="block text-[11px] font-semibold text-text-secondary mb-0.5">{l.label} ({l.points} pts)</label>
                      <textarea rows={3} className="input-light w-full text-xs" value={l.description || ''}
                        onChange={(e) => patchCriterion(i, (x) => ({ ...x, levels: x.levels.map((y, m) => (m === k ? { ...y, description: e.target.value } : y)) }))} />
                    </div>
                  ))}
                </div>
              </div>
            ))}
            <button className="btn-secondary text-xs inline-flex items-center gap-1.5" onClick={() => setDraft({ ...draft, criteria: [...draft.criteria, blankCriterion()] })}><Plus size={13} />Add criterion</button>
            <div className="flex gap-2 justify-end">
              <button className="btn-secondary text-sm" onClick={() => { setDraft(null); setError(''); }}>Cancel</button>
              <button className="btn-primary text-sm" disabled={saving} onClick={save}>{saving ? 'Saving…' : 'Save template'}</button>
            </div>
          </div>
        ) : (
          <div className="space-y-3">
            {templates.map((t) => (
              <div key={t.id} className="bg-white dark:bg-slate-900 border border-border rounded-2xl p-4">
                <div className="flex items-start justify-between gap-3 flex-wrap">
                  <div>
                    <p className="font-semibold text-text-primary text-sm">{t.name}
                      {t.builtin && <span className="ml-2 text-[10px] font-semibold rounded-full px-2 py-0.5 bg-secondary-muted text-secondary">Standard</span>}
                      {t.default_for_assignment && <span className="ml-2 text-[10px] font-semibold text-amber-600 inline-flex items-center gap-0.5"><Star size={10} />Default for assignments</span>}
                      {t.default_for_quiz && <span className="ml-2 text-[10px] font-semibold text-amber-600 inline-flex items-center gap-0.5"><Star size={10} />Default for quizzes</span>}
                    </p>
                    <p className="text-xs text-text-muted mt-0.5">{t.criteria.length} criteria · {total(t)} points · {t.applies_to === 'both' ? 'assignments and quizzes' : `${t.applies_to}s`}</p>
                    <p className="text-xs text-text-secondary mt-1">{t.criteria.map((c) => c.title).join(' · ')}</p>
                  </div>
                  <div className="flex gap-2">
                    <button className="btn-secondary text-xs inline-flex items-center gap-1" onClick={() => copy(t)}><Copy size={12} />{t.builtin ? 'Customise a copy' : 'Duplicate'}</button>
                    {!t.builtin && <button className="btn-secondary text-xs" onClick={() => setDraft(JSON.parse(JSON.stringify(t)))}>Edit</button>}
                    {!t.builtin && <button className="text-red-500 p-1.5" title="Delete" onClick={() => remove(t)}><Trash2 size={15} /></button>}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </AppShell>
  );
};

export default RubricTemplatesPage;
