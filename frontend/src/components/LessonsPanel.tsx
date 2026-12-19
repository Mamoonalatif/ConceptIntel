// LessonsPanel: the course laid out the way Google Classroom lays out topics: one section per week, then the days of that
// week, with the approved material of each day and a plain summary. Students (and a teacher previewing) see only approved items.
import React, { useEffect, useState } from 'react';
import { BookOpen, ChevronDown, ChevronUp, FileText, Layers, Presentation, ListChecks, NotebookText } from 'lucide-react';
import api from '../services/api';
import { apiErrorMessage } from '../lib/apiError';
import { FoxSpinner } from './FoxSpinner';
import { useLiveData } from '../lib/liveSync';

interface Item { kind: string; id: number; title: string; topic: string; merged: boolean }
interface Day { key: string; heading: string; day: number; topics: string[]; items: Item[]; summary: string }
interface Week { week_label: string; title: string; topic_count: number; item_count: number; days: Day[] }

const KIND: Record<string, { label: string; icon: React.ElementType }> = {
  note: { label: 'Lecture notes', icon: NotebookText },
  slides: { label: 'Slides', icon: Presentation },
  study_guide: { label: 'Study guide', icon: BookOpen },
  flashcard: { label: 'Flashcards', icon: Layers },
  quiz: { label: 'Quiz', icon: ListChecks },
  mcq: { label: 'Practice questions', icon: ListChecks },
};

export const LessonsPanel: React.FC<{ courseId: number }> = ({ courseId }) => {
  const [weeks, setWeeks] = useState<Week[] | null>(null);
  const [error, setError] = useState('');
  const [open, setOpen] = useState<Set<number>>(new Set());

  const load = (first: boolean) =>
    api.get<Week[]>(`/automation/course/${courseId}/lessons`).then((r) => {
      setWeeks(r.data);
      if (first) {
        const f = r.data.findIndex((w) => w.item_count > 0);  // open the first week that has something to read
        setOpen(new Set(f >= 0 ? [f] : []));
      }
    }).catch((e) => setError(apiErrorMessage(e, 'Could not load the lessons.')));

  useEffect(() => { load(true); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [courseId]);
  // Whatever a teacher approves appears here within seconds, and the weeks you opened stay open.
  useLiveData(() => { load(false); });

  if (error) return <p className="text-sm text-rose-500">{error}</p>;
  if (!weeks) return <div className="flex justify-center py-10"><FoxSpinner /></div>;
  if (!weeks.length) return <p className="text-sm text-text-muted">No schedule has been published for this course yet.</p>;

  const href = (it: Item) => (it.kind === 'note' ? `/lecture-notes/${courseId}/${it.id}` : `/content/${courseId}/${it.id}`);
  const toggle = (i: number) => setOpen((p) => { const n = new Set(p); n.has(i) ? n.delete(i) : n.add(i); return n; });

  return (
    <div className="space-y-3">
      {weeks.map((w, i) => {
        const isOpen = open.has(i);
        return (
          <section key={i} className="bg-surface border border-border rounded-2xl overflow-hidden shadow-soft">
            <button onClick={() => toggle(i)} className="w-full flex items-center gap-3 px-5 py-4 text-left hover:bg-primary-muted/40 transition-colors">
              <span className="w-9 h-9 rounded-xl bg-primary-muted text-primary font-bold text-sm flex items-center justify-center shrink-0">{i + 1}</span>
              <span className="min-w-0 flex-1">
                <span className="block font-bold text-text-primary">{w.week_label}{w.title ? <span className="font-normal text-text-secondary"> — {w.title}</span> : null}</span>
                <span className="block text-xs text-text-muted">{w.topic_count} topics · {w.item_count ? `${w.item_count} items published` : 'nothing published yet'}</span>
              </span>
              {isOpen ? <ChevronUp className="w-4 h-4 text-text-muted" /> : <ChevronDown className="w-4 h-4 text-text-muted" />}
            </button>
            {isOpen && (
              <div className="border-t border-border divide-y divide-border">
                {w.days.map((d) => (
                  <div key={d.key} className="px-5 py-4">
                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                      <h4 className="font-semibold text-text-primary text-sm">Day {d.day}</h4>
                      <span className="text-xs text-text-muted">{d.summary}</span>
                    </div>
                    <p className="text-xs text-text-secondary mt-1">
                      <span className="font-semibold">Topics:</span> {d.topics.join(' · ')}
                    </p>
                    {d.items.length > 0 && (
                      <ul className="mt-3 grid md:grid-cols-2 gap-2">
                        {d.items.map((it) => {
                          const k = KIND[it.kind] || { label: it.kind, icon: FileText };
                          const Icon = k.icon;
                          return (
                            <li key={`${it.kind}${it.id}`}>
                              <a href={href(it)} target="_blank" rel="noreferrer"
                                 className="flex items-center gap-3 border border-border rounded-xl px-3 py-2.5 hover:border-primary/40 hover:bg-primary-muted/40 transition-all">
                                <span className="w-8 h-8 rounded-lg bg-primary-muted text-primary flex items-center justify-center shrink-0"><Icon className="w-4 h-4" /></span>
                                <span className="min-w-0">
                                  <span className="block text-sm font-semibold text-text-primary truncate">{k.label}{it.merged ? ' · whole day' : ''}</span>
                                  <span className="block text-xs text-text-muted truncate">{it.merged ? d.heading : it.topic}</span>
                                </span>
                              </a>
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>
        );
      })}
    </div>
  );
};
