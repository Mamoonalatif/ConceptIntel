// "From the book": the verbatim passage(s) of the uploaded text a concept was drawn from, so a reviewer can
// check the concept against its source. The passages are found by text search, not written by the AI.
import React from 'react';
import { Quote } from 'lucide-react';
import type { DiffChapterContext } from '../services/graph';

export const ConceptEvidence: React.FC<{ conceptName: string; contexts?: DiffChapterContext[] }> = ({ conceptName, contexts }) => {
  const found = (contexts || []).filter((c) => c.concept_name === conceptName && c.evidence);
  if (found.length === 0) return null;
  return (
    <details className="mt-2">
      <summary className="text-[12px] font-semibold text-text-secondary cursor-pointer hover:text-text-primary inline-flex items-center gap-1">
        <Quote className="w-3 h-3" /> From the book ({found.length})
      </summary>
      <div className="mt-1.5 space-y-1.5">
        {found.map((c) => (
          <blockquote key={c.chapter_number} className="text-[12px] text-text-secondary border-l-2 border-border pl-2.5">
            <span className="block text-[11px] text-text-muted mb-0.5">
              Chapter {c.chapter_number}{c.evidence_section ? ` · ${c.evidence_section}` : ''}
            </span>
            “{c.evidence}”
          </blockquote>
        ))}
      </div>
    </details>
  );
};
