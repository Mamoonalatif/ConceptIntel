// A dropdown you can type into: replaces a long plain <select> (for example a course catalog).
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ChevronDown } from 'lucide-react';

export interface SelectOption { value: string; label: string; hint?: string }

export const SearchableSelect: React.FC<{
  options: SelectOption[];
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  required?: boolean;
}> = ({ options, value, onChange, placeholder = 'Select…', required }) => {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState('');
  const box = useRef<HTMLDivElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const [rect, setRect] = useState<{ top: number; left: number; width: number } | null>(null);
  const selected = options.find((o) => o.value === value);

  useEffect(() => {
    const close = (e: MouseEvent) => {
      const t = e.target as Node;
      if (box.current && !box.current.contains(t) && !(menu.current && menu.current.contains(t))) setOpen(false);
    };
    const reposition = () => setOpen(false);
    document.addEventListener('mousedown', close);
    window.addEventListener('resize', reposition);
    return () => { document.removeEventListener('mousedown', close); window.removeEventListener('resize', reposition); };
  }, []);

  // The list is drawn in a portal at the page level so a card with overflow hidden / its own stacking
  // context (the glass panels used across the app) can never clip or cover it.
  const toggle = () => {
    if (!open && box.current) {
      const r = box.current.getBoundingClientRect();
      setRect({ top: r.bottom + 4, left: r.left, width: r.width });
    }
    setOpen((o) => !o);
  };

  const shown = useMemo(() => {
    const s = q.trim().toLowerCase();
    return s ? options.filter((o) => `${o.label} ${o.hint || ''}`.toLowerCase().includes(s)) : options;
  }, [options, q]);

  return (
    <div ref={box} className="relative">
      {/* keeps native "required" form validation working */}
      <input tabIndex={-1} required={required} value={value} onChange={() => {}} aria-hidden
        className="absolute inset-0 opacity-0 pointer-events-none" />
      <button type="button" onClick={toggle} aria-haspopup="listbox" aria-expanded={open}
        className="input-light w-full flex items-center justify-between text-left">
        <span className={selected ? '' : 'text-text-muted'}>{selected ? selected.label : placeholder}</span>
        <ChevronDown className="w-4 h-4 text-text-muted shrink-0" />
      </button>
      {open && rect && createPortal(
        <div ref={menu} style={{ position: 'fixed', top: rect.top, left: rect.left, width: rect.width, zIndex: 1000 }}
          className="rounded-xl border border-border bg-surface shadow-card p-2">
          <input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder="Type to search…"
            className="w-full mb-1.5 px-2.5 py-1.5 rounded-lg border border-border bg-background text-[13px]" />
          <ul role="listbox" className="max-h-56 overflow-y-auto">
            {shown.length === 0 && <li className="px-2 py-1.5 text-[12px] text-text-muted">No match</li>}
            {shown.map((o) => (
              <li key={o.value} role="option" aria-selected={o.value === value}
                onClick={() => { onChange(o.value); setOpen(false); setQ(''); }}
                className={`px-2.5 py-1.5 rounded-lg cursor-pointer text-[13px] hover:bg-background ${o.value === value ? 'font-semibold' : ''}`}>
                {o.label}{o.hint && <span className="ml-2 text-[11px] text-text-muted">{o.hint}</span>}
              </li>
            ))}
          </ul>
        </div>,
        document.body,
      )}
    </div>
  );
};
