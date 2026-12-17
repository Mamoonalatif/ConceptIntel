// Search + semester + status filters for any list of courses, plus the pure function that applies them.
import React from 'react';
import { Search } from 'lucide-react';

export interface CourseFilters { q: string; semester: string; status: string }
export const NO_COURSE_FILTERS: CourseFilters = { q: '', semester: '', status: '' };

interface Filterable { name: string; code?: string | null; semester?: string | null; status?: string | null }

export function filterCourses<T extends Filterable>(items: T[], f: CourseFilters): T[] {
  const q = f.q.trim().toLowerCase();
  return items.filter((c) =>
    (!q || c.name.toLowerCase().includes(q) || (c.code || '').toLowerCase().includes(q)) &&
    (!f.semester || c.semester === f.semester) &&
    (!f.status || c.status === f.status));
}

const unique = (values: Array<string | null | undefined>) =>
  [...new Set(values.filter((v): v is string => !!v))].sort();

export const CourseFilterBar: React.FC<{
  items: Filterable[];
  value: CourseFilters;
  onChange: (f: CourseFilters) => void;
  shown: number;
}> = ({ items, value, onChange, shown }) => {
  const semesters = unique(items.map((c) => c.semester));
  const statuses = unique(items.map((c) => c.status));
  const active = !!(value.q || value.semester || value.status);
  const field = 'px-2.5 py-1.5 rounded-lg border border-border bg-background text-text-primary text-[13px]';
  return (
    <div className="flex items-center gap-2 flex-wrap mb-4">
      <div className="relative">
        <Search className="w-3.5 h-3.5 absolute left-2.5 top-1/2 -translate-y-1/2 text-text-muted" />
        <input value={value.q} onChange={(e) => onChange({ ...value, q: e.target.value })}
          placeholder="Search by name or code…" aria-label="Search courses" className={`${field} pl-8 w-56`} />
      </div>
      {semesters.length > 1 && (
        <select value={value.semester} onChange={(e) => onChange({ ...value, semester: e.target.value })}
          aria-label="Filter by semester" className={field}>
          <option value="">All semesters</option>
          {semesters.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
      )}
      {statuses.length > 1 && (
        <select value={value.status} onChange={(e) => onChange({ ...value, status: e.target.value })}
          aria-label="Filter by status" className={field}>
          <option value="">All statuses</option>
          {statuses.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
      )}
      <span className="text-[12px] text-text-muted">Showing {shown} of {items.length}</span>
      {active && (
        <button type="button" onClick={() => onChange(NO_COURSE_FILTERS)}
          className="text-[12px] font-semibold text-text-muted hover:text-text-primary underline">Clear filters</button>
      )}
    </div>
  );
};
