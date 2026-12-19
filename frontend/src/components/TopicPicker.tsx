// TopicPicker: tick as many topics as one generated item should cover (an assignment, slides, a study guide, anything).
// Topics are grouped Week > Day exactly as the course schedule lays them out; ticking a week or a day ticks everything in it.
// The first ticked topic is the item's main concept and the rest are "also covering" (the generate request's extra_concept_ids).
import React, { useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, Search } from 'lucide-react';

interface Concept { id: string; name: string }
interface ScheduleDay { key: string; heading: string; topics: string[] }
interface Props {
  concepts: Concept[];
  scheduleDays: ScheduleDay[];
  mainId: string;
  extraIds: string[];
  onChange: (mainId: string, extraIds: string[]) => void;
}

const weekOf = (heading: string) => heading.split(' · ')[0];

export const TopicPicker: React.FC<Props> = ({ concepts, scheduleDays, mainId, extraIds, onChange }) => {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());

  const chosen = useMemo(() => [mainId, ...extraIds].filter(Boolean), [mainId, extraIds]);
  const chosenSet = useMemo(() => new Set(chosen), [chosen]);
  const byName = useMemo(() => new Map(concepts.map((c) => [c.name.trim().toLowerCase(), c])), [concepts]);

  // Week > Day > topics that are concepts in the graph (a schedule topic with no graph concept cannot be generated from).
  const weeks = useMemo(() => {
    const out: { label: string; days: { key: string; heading: string; items: Concept[] }[] }[] = [];
    const used = new Set<string>();
    scheduleDays.forEach((d) => {
      const items = d.topics.map((t) => byName.get(t.trim().toLowerCase())).filter((c): c is Concept => !!c && !used.has(c.id));
      items.forEach((c) => used.add(c.id));
      const label = weekOf(d.heading);
      let w = out.find((x) => x.label === label);
      if (!w) { w = { label, days: [] }; out.push(w); }
      w.days.push({ key: d.key, heading: d.heading, items });
    });
    const rest = concepts.filter((c) => !used.has(c.id));
    if (rest.length) out.push({ label: 'Other concepts', days: [{ key: 'other', heading: 'Not in the schedule', items: rest }] });
    return out;
  }, [scheduleDays, concepts, byName]);

  const apply = (ids: string[]) => {
    const unique = Array.from(new Set(ids));
    onChange(unique[0] || '', unique.slice(1));
  };
  const setMany = (items: Concept[], on: boolean) => {
    const ids = items.map((c) => c.id);
    apply(on ? [...chosen, ...ids] : chosen.filter((i) => !ids.includes(i)));
  };
  const q = query.trim().toLowerCase();
  const show = (c: Concept) => !q || c.name.toLowerCase().includes(q);
  const toggleFold = (k: string) => setCollapsed((p) => { const n = new Set(p); n.has(k) ? n.delete(k) : n.add(k); return n; });

  return (
    <div className="space-y-2">
      <button type="button" onClick={() => setOpen(!open)} className="btn-secondary text-xs">
        {open ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
        Pick topics by week and day{chosen.length > 0 ? ` (${chosen.length} chosen)` : ''}
      </button>
      {open && (
        <div className="rounded-xl border border-border bg-background p-3 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative flex-1 min-w-[10rem]">
              <Search className="w-3.5 h-3.5 text-text-muted absolute left-3 top-1/2 -translate-y-1/2" />
              <input className="input-light w-full text-sm pl-9" placeholder="Search topics…" value={query} onChange={(e) => setQuery(e.target.value)} />
            </div>
            <button type="button" className="text-xs text-primary font-semibold hover:underline"
              onClick={() => setMany(weeks.flatMap((w) => w.days.flatMap((d) => d.items.filter(show))), true)}>Tick all shown</button>
            <button type="button" className="text-xs text-text-secondary hover:underline" onClick={() => apply([])}>Clear</button>
          </div>
          <div className="max-h-80 overflow-y-auto space-y-1 pr-1">
            {weeks.map((w) => {
              const all = w.days.flatMap((d) => d.items).filter(show);
              if (!all.length) return null;
              const ticked = all.filter((c) => chosenSet.has(c.id)).length;
              const fold = collapsed.has(w.label);
              return (
                <div key={w.label} className="rounded-lg border border-border bg-surface">
                  <div className="flex items-center gap-2 px-3 py-2">
                    <button type="button" onClick={() => toggleFold(w.label)} className="text-text-muted">{fold ? <ChevronRight className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}</button>
                    <label className="flex items-center gap-2 flex-1 text-sm font-semibold text-text-primary cursor-pointer">
                      <input type="checkbox" checked={ticked === all.length} ref={(el) => { if (el) el.indeterminate = ticked > 0 && ticked < all.length; }}
                        onChange={(e) => setMany(all, e.target.checked)} />
                      {w.label}
                    </label>
                    <span className="text-[11px] text-text-muted">{ticked}/{all.length}</span>
                  </div>
                  {!fold && w.days.map((d) => {
                    const items = d.items.filter(show);
                    if (!items.length) return null;
                    const dt = items.filter((c) => chosenSet.has(c.id)).length;
                    return (
                      <div key={d.key} className="border-t border-border px-3 py-2">
                        <label className="flex items-center gap-2 text-xs font-semibold text-text-secondary cursor-pointer">
                          <input type="checkbox" checked={dt === items.length} ref={(el) => { if (el) el.indeterminate = dt > 0 && dt < items.length; }}
                            onChange={(e) => setMany(items, e.target.checked)} />
                          {d.heading.includes(' · ') ? d.heading.split(' · ')[1] : d.heading}
                        </label>
                        <div className="mt-1 grid sm:grid-cols-2 gap-x-3 gap-y-0.5 pl-6">
                          {items.map((c) => (
                            <label key={c.id} className="flex items-center gap-2 text-[13px] text-text-primary cursor-pointer">
                              <input type="checkbox" checked={chosenSet.has(c.id)} onChange={(e) => setMany([c], e.target.checked)} />
                              <span className="truncate" title={c.name}>{c.name}</span>
                            </label>
                          ))}
                        </div>
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>
          <p className="text-[11px] text-text-muted">One item will cover every ticked topic, from as many weeks as you like. The first one ticked is the main topic.</p>
        </div>
      )}
    </div>
  );
};
