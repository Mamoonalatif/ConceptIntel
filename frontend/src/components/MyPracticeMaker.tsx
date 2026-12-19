// MyPracticeMaker: lets a student write their OWN flashcards, practice questions or test on any topic of the course.
// Nothing is built until they click Make; it is one AI call, and the set is private to them (no teacher review).
import React, { useEffect, useMemo, useState } from 'react';
import { Sparkles, RefreshCw } from 'lucide-react';
import { contentGenerationService } from '../services/api';
import type { GeneratableConcept } from '../services/api';
import { apiErrorMessage } from '../lib/apiError';

type Kind = 'flashcard' | 'mcq' | 'quiz';
const KINDS: { key: Kind; label: string; unit: string }[] = [
  { key: 'flashcard', label: 'Flashcards', unit: 'cards' },
  { key: 'mcq', label: 'Practice questions', unit: 'questions' },
  { key: 'quiz', label: 'Test', unit: 'questions' },
];

interface Props {
  courseId: number;
  /** Concept name to start on (from assignment feedback). */
  initialConcept?: string;
  initialType?: string;
  onMade: () => void;
}

export const MyPracticeMaker: React.FC<Props> = ({ courseId, initialConcept, initialType, onMade }) => {
  const [concepts, setConcepts] = useState<GeneratableConcept[]>([]);
  const [query, setQuery] = useState(initialConcept || '');
  const [conceptId, setConceptId] = useState('');
  const [kind, setKind] = useState<Kind>((KINDS.find((k) => k.key === initialType)?.key) || 'flashcard');
  const [count, setCount] = useState(8);
  const [difficulty, setDifficulty] = useState<'Easy' | 'Medium' | 'Hard'>('Medium');
  const [busy, setBusy] = useState(false);
  const [stage, setStage] = useState('');
  const [error, setError] = useState('');
  const [open, setOpen] = useState(!!initialConcept);

  useEffect(() => {
    contentGenerationService.listConcepts(courseId).then((list) => {
      setConcepts(list);
      if (initialConcept) {
        const hit = list.find((c) => c.name.trim().toLowerCase() === initialConcept.trim().toLowerCase());
        if (hit) { setConceptId(hit.id); setQuery(hit.name); }
      }
    }).catch(() => setConcepts([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseId]);

  const matches = useMemo(() => {
    const q = query.trim().toLowerCase();
    return concepts.filter((c) => !q || c.name.toLowerCase().includes(q)).slice(0, 8);
  }, [concepts, query]);
  const chosen = concepts.find((c) => c.id === conceptId);

  const make = async () => {
    if (!chosen) return;
    setBusy(true); setError(''); setStage('Queued');
    try {
      const job = await contentGenerationService.generateMyPractice(courseId, {
        concept_node_id: chosen.id, concept_name: chosen.name, content_type: kind, difficulty,
        card_count: count, question_count: count,
      });
      // Poll until the job leaves Queued/Running (one AI call, usually under a minute).
      let cur = job;
      for (let i = 0; i < 90 && (cur.status === 'Queued' || cur.status === 'Running'); i++) {
        await new Promise((r) => setTimeout(r, 2000));
        cur = await contentGenerationService.getJob(courseId, job.id);
        setStage(cur.stage || cur.status);
      }
      if (cur.status === 'Failed') throw new Error(cur.error_message || 'Could not make this set.');
      if (cur.status !== 'Completed') throw new Error('This is taking longer than usual. It will appear here when it is ready.');
      onMade();
    } catch (e) {
      setError(apiErrorMessage(e, 'Could not make this set.'));
    } finally {
      setBusy(false); setStage('');
    }
  };

  return (
    <div className="glass-panel rounded-2xl p-5 border border-border shadow-card">
      <button className="flex items-center gap-2 text-sm font-bold text-text-primary w-full text-left" onClick={() => setOpen((o) => !o)}>
        <Sparkles className="w-4 h-4 text-secondary" /> Make my own set
        <span className="text-xs font-normal text-text-muted">- any topic you want; only you can see it</span>
      </button>
      {open && (
        <div className="mt-3 space-y-3">
          <div>
            <label className="text-[11px] font-semibold text-text-muted">Topic</label>
            <input className="input-light text-xs w-full" placeholder="Search the course topics…" value={query}
              onChange={(e) => { setQuery(e.target.value); setConceptId(''); }} />
            {!chosen && matches.length > 0 && (
              <div className="mt-1 flex flex-wrap gap-1.5">
                {matches.map((c) => (
                  <button key={c.id} onClick={() => { setConceptId(c.id); setQuery(c.name); }}
                    className="px-2 py-0.5 rounded-md border border-border text-[11px] font-semibold text-secondary hover:underline">{c.name}</button>
                ))}
              </div>
            )}
          </div>
          <div className="flex flex-wrap gap-3 items-end">
            <div>
              <label className="text-[11px] font-semibold text-text-muted block">I want</label>
              <div className="flex gap-1.5">
                {KINDS.map((k) => (
                  <button key={k.key} onClick={() => setKind(k.key)}
                    className={`px-2.5 py-1 rounded-lg border text-[11px] font-semibold ${kind === k.key ? 'bg-primary text-white border-primary' : 'border-border text-text-secondary'}`}>{k.label}</button>
                ))}
              </div>
            </div>
            <label className="text-[11px] font-semibold text-text-muted">How many {KINDS.find((k) => k.key === kind)?.unit}
              <input className="input-light text-xs w-20 block" type="number" min={3} max={kind === 'flashcard' ? 20 : 15} value={count}
                onChange={(e) => setCount(Number(e.target.value) || 8)} />
            </label>
            <label className="text-[11px] font-semibold text-text-muted">Level
              <select className="input-light text-xs block" value={difficulty} onChange={(e) => setDifficulty(e.target.value as any)}>
                <option>Easy</option><option>Medium</option><option>Hard</option>
              </select>
            </label>
            <button onClick={make} disabled={busy || !chosen} className="btn-primary text-xs disabled:opacity-60">
              {busy ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />} {busy ? (stage || 'Working…') : 'Make it'}
            </button>
          </div>
          <p className="text-[11px] text-text-muted">Written from your course material by AI when you click Make (one request, limited per day). Not reviewed by your teacher.</p>
          {error && <p className="text-xs text-red-500">{error}</p>}
        </div>
      )}
    </div>
  );
};
