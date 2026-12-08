// LectureSources: "Review in lecture: PF_CH01.pdf, Chapter 2" links for a weak concept.
// Each link downloads the course file through the authenticated /files/{id} route (the same one
// the Files tab uses); the excerpt is shown as a tooltip so the student knows what they will find.
import React, { useState } from 'react';
import { BookMarked, Download } from 'lucide-react';
import { API_URL } from '../services/api';
import type { LectureSource } from '../services/api';
import { downloadAuthenticated, openAuthenticated } from '../lib/download';

export const LectureSources: React.FC<{ sources?: LectureSource[]; audience?: 'student' | 'teacher' }> = ({
  sources, audience = 'student',
}) => {
  const [error, setError] = useState('');
  if (!sources || sources.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-1.5 mt-1" data-testid="lecture-sources">
      <span className="flex items-center gap-1 text-[11px] font-bold text-text-muted">
        <BookMarked className="w-3 h-3" />
        {audience === 'teacher' ? 'Revisit in lecture:' : 'Review in lecture:'}
      </span>
      {sources.map((s) => (
        <span key={`${s.file_id}-${s.chapter_number ?? 'x'}`} className="inline-flex items-center rounded-md border border-border overflow-hidden">
          <button
            type="button"
            title={s.excerpt || s.chapter_title || s.filename}
            onClick={async () => {
              try {
                setError('');
                await openAuthenticated(`${API_URL}${s.url}`, s.page_number);
              } catch {
                setError('Could not open this file.');
              }
            }}
            className="px-2 py-0.5 text-[11px] font-semibold text-primary hover:underline"
          >
            Open {s.label}
          </button>
          <button
            type="button"
            title="Download"
            onClick={async () => {
              try {
                setError('');
                await downloadAuthenticated(`${API_URL}${s.url}`, s.filename);
              } catch {
                setError('Could not download this file.');
              }
            }}
            className="px-1.5 py-0.5 border-l border-border text-text-muted hover:text-primary"
          >
            <Download className="w-3 h-3" />
          </button>
        </span>
      ))}
      {error && <span className="text-[11px] text-rose-500">{error}</span>}
    </div>
  );
};
