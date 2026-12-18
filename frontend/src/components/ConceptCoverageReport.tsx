// What the approved concept graph still lacks, plus two teacher shortcuts: a rating sheet to measure concept
// quality, and one-click removal of failed runs. Read-only except "Clear failed runs".
import React, { useEffect, useState } from 'react';
import { ClipboardCheck, Download, FileSearch, Trash2 } from 'lucide-react';
import { curriculumService, type ConceptCoverage, type ConceptCoverageChapter, type GuideCoverage } from '../services/curriculum';
import { apiErrorMessage } from '../lib/apiError';

const STATE: Record<ConceptCoverageChapter['state'], { label: string; cls: string }> = {
  complete: { label: 'Complete', cls: 'text-emerald-700 bg-emerald-50 border-emerald-200' },
  gaps: { label: 'Topics missing concepts', cls: 'text-amber-700 bg-amber-50 border-amber-200' },
  not_generated: { label: 'Ready to generate', cls: 'text-sky-700 bg-sky-50 border-sky-200' },
  no_text: { label: 'No book text yet', cls: 'text-text-muted bg-background border-border' },
};

export const ConceptCoverageReport: React.FC<{ courseId: number; refreshKey?: number; onCleared?: () => void }> = ({
  courseId, refreshKey, onCleared,
}) => {
  const [data, setData] = useState<ConceptCoverage | null>(null);
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [guide, setGuide] = useState<GuideCoverage | null>(null);

  useEffect(() => {
    let alive = true;
    curriculumService.getConceptCoverage(courseId)
      .then((r) => { if (alive) { setData(r); setError(''); } })
      .catch((err) => { if (alive) setError(apiErrorMessage(err, 'Could not load the coverage report.')); });
    return () => { alive = false; };
  }, [courseId, refreshKey]);

  const run = async (fn: () => Promise<string>) => {
    setBusy(true); setNote('');
    try { setNote(await fn()); } catch (err) { setNote(apiErrorMessage(err, 'That did not work. Try again.')); }
    finally { setBusy(false); }
  };

  const clearFailed = () => {
    if (!window.confirm('Remove all failed runs from this course? They produced nothing. Runs awaiting review or already merged are kept.')) return;
    void run(async () => {
      const { removed } = await curriculumService.clearFailedRuns(courseId);
      onCleared?.();
      return removed ? `Removed ${removed} failed run(s).` : 'There were no failed runs to remove.';
    });
  };

  if (error) return <div className="text-sm text-text-muted">{error}</div>;
  if (!data || data.chapters.length === 0) return null;
  const t = data.totals;

  return (
    <div className="glass-panel rounded-2xl p-6 border border-border shadow-card">
      <div className="flex items-start justify-between gap-3 flex-wrap mb-3">
        <div>
          <h3 className="text-base font-bold text-text-primary flex items-center gap-2">
            <ClipboardCheck className="w-4.5 h-4.5 text-secondary" /> Coverage check
          </h3>
          <p className="text-[12px] text-text-muted mt-0.5">
            {t.complete} of {t.chapters} chapters complete · {t.concepts} concepts · {t.empty_topics} topic(s) with no concept
            {t.concepts > 0 && ` · ${t.without_evidence} without a book passage`}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button type="button" disabled={busy || t.concepts === 0}
            onClick={() => run(async () => { await curriculumService.downloadRatingSheet(courseId); return 'Rating sheet downloaded.'; })}
            className="text-[12px] font-semibold px-3 py-1.5 rounded-lg border border-border hover:bg-background disabled:opacity-50 inline-flex items-center gap-1.5"
            title="A spreadsheet of every concept with blank columns to mark it correct, wrong or unclear">
            <Download className="w-3.5 h-3.5" /> Rating sheet
          </button>
          <button type="button" disabled={busy || t.concepts === 0}
            onClick={() => run(async () => { const g = await curriculumService.checkGuideCoverage(courseId); setGuide(g);
              return g.missing.length ? `${g.missing.length} of ${g.checked} guide topics have no concept.` : `All ${g.checked} guide topics are covered.`; })}
            className="text-[12px] font-semibold px-3 py-1.5 rounded-lg border border-border hover:bg-background disabled:opacity-50 inline-flex items-center gap-1.5"
            title="Compares your uploaded course guide with the approved concepts (one AI call)">
            <FileSearch className="w-3.5 h-3.5" /> Check against course guide
          </button>
          <button type="button" disabled={busy} onClick={clearFailed}
            className="text-[12px] font-semibold px-3 py-1.5 rounded-lg border border-border hover:bg-background disabled:opacity-50 inline-flex items-center gap-1.5">
            <Trash2 className="w-3.5 h-3.5" /> Clear failed runs
          </button>
        </div>
      </div>
      {note && <p className="text-[12px] text-text-secondary mb-2" role="status">{note}</p>}
      {guide && guide.missing.length > 0 && (
        <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 mb-3">
          <p className="text-[12px] font-semibold text-amber-800 mb-1">Course guide topics with no concept ({guide.missing.length})</p>
          <ul className="text-[12px] text-amber-800 list-disc pl-5 space-y-0.5">
            {guide.missing.map((m) => <li key={m}>{m}</li>)}
          </ul>
        </div>
      )}
      <ul className="space-y-1">
        {data.chapters.map((c) => (
          <li key={c.number} className="flex items-start justify-between gap-3 text-[13px] py-1 border-b border-border/60 last:border-0">
            <div className="min-w-0 flex-1">
              <span className="font-semibold text-text-primary">Chapter {c.number}: {c.title}</span>
              {c.empty_topics.length > 0 && (
                <p className="text-[12px] text-text-muted break-words">
                  No concepts yet for {c.empty_topics.length} topic(s): {c.empty_topics.slice(0, 4).join(', ')}
                  {c.empty_topics.length > 4 && ` and ${c.empty_topics.length - 4} more`}
                </p>
              )}
            </div>
            <span className={`shrink-0 text-[11px] font-semibold border rounded-full px-2 py-0.5 ${STATE[c.state].cls}`}>
              {STATE[c.state].label}{c.concept_count > 0 ? ` · ${c.concept_count}` : ''}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
};
