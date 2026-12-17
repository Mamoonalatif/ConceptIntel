// Approved Chapter -> Topic -> Concept tree for a course. Chapters/topics with no concepts
// yet are shown empty (they come from the outline); a concept re-used by a later chapter
// is marked when that chapter adds nothing new to it.
import React, { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight, BookOpen } from 'lucide-react';
import { curriculumService, type HierarchyChapter } from '../services/api';
import { apiErrorMessage } from '../lib/apiError';

export const ChapterHierarchyTree: React.FC<{ courseId: number; refreshKey?: number }> = ({ courseId, refreshKey }) => {
  const [chapters, setChapters] = useState<HierarchyChapter[] | null>(null);
  const [error, setError] = useState('');
  const [open, setOpen] = useState<Record<number, boolean>>({});

  useEffect(() => {
    let alive = true;
    curriculumService.getHierarchy(courseId)
      .then((r) => { if (alive) { setChapters(r.chapters); setError(''); } })
      .catch((err) => { if (alive) setError(apiErrorMessage(err, 'Could not load the chapter structure.')); });
    return () => { alive = false; };
  }, [courseId, refreshKey]);

  if (error) return <div className="text-sm text-text-muted">{error}</div>;
  if (!chapters || chapters.length === 0) return null;

  return (
    <div className="glass-panel rounded-2xl p-6 border border-border shadow-card">
      <h3 className="text-base font-bold text-text-primary flex items-center gap-2 mb-3">
        <BookOpen className="w-4.5 h-4.5 text-secondary" /> Approved structure
      </h3>
      <ul className="space-y-1">
        {chapters.map((ch) => {
          const isOpen = open[ch.number] ?? false;
          const count = ch.topics.reduce((n, t) => n + t.concepts.length, 0);
          return (
            <li key={ch.number}>
              <button type="button" className="w-full flex items-center gap-2 text-left py-1.5"
                onClick={() => setOpen({ ...open, [ch.number]: !isOpen })}>
                {isOpen ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                <span className="text-sm font-bold text-text-primary">Chapter {ch.number}: {ch.title}</span>
                <span className="text-[11px] text-text-muted">{count === 0 ? 'no concepts yet' : `${count} concept link(s)`}</span>
              </button>
              {isOpen && (
                <ul className="ml-6 space-y-2 pb-2">
                  {ch.topics.map((t) => (
                    <li key={t.name}>
                      <div className="text-[13px] font-semibold text-text-secondary">
                        {t.name}
                        {t.extra && (
                          <span className="ml-2 text-[10px] font-semibold uppercase tracking-wide text-amber-600 bg-amber-50 border border-amber-200 rounded px-1.5 py-0.5" title="Found in the course material but not in the approved outline">
                            not in outline
                          </span>
                        )}
                      </div>
                      {t.concepts.length === 0 ? (
                        <div className="text-[12px] text-text-muted ml-3">No concepts yet</div>
                      ) : (
                        <ul className="ml-3 space-y-0.5">
                          {t.concepts.map((c) => (
                            <li key={c.id} className="text-[13px] text-text-primary" title={c.chapter_summary || undefined}>
                              • {c.name}
                              {c.adds_nothing && (
                                <span className="ml-2 text-[11px] text-text-muted">(reused, nothing new in this chapter)</span>
                              )}
                              {c.evidence && (
                                <details className="ml-3">
                                  <summary className="text-[11px] text-text-muted cursor-pointer hover:text-text-primary">From the book</summary>
                                  <blockquote className="text-[12px] text-text-secondary border-l-2 border-border pl-2.5 mt-1">
                                    {c.evidence_section && <span className="block text-[11px] text-text-muted">{c.evidence_section}</span>}
                                    “{c.evidence}”
                                  </blockquote>
                                </details>
                              )}
                            </li>
                          ))}
                        </ul>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
};
