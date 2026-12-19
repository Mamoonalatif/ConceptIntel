// Requests to change a CLO, PLO or GA that wait for this person to decide, with Approve / Reject. Shown on the admin,
// program coordinator and course coordinator pages (what each one sees is decided by the server: admin sees GA and PLO
// requests, a program coordinator PLO requests for their programs, a course coordinator CLO requests for their subjects).
import React, { useCallback, useEffect, useState } from 'react';
import { outcomesService } from '../services/api';
import type { OutcomeChange } from '../services/api';
import { apiErrorMessage } from '../lib/apiError';
import { useLiveData } from '../lib/liveSync';

export const OutcomeChangeInbox: React.FC<{ alwaysShow?: boolean }> = ({ alwaysShow = false }) => {
  const [items, setItems] = useState<OutcomeChange[]>([]);
  const [err, setErr] = useState('');

  const load = useCallback(() => { outcomesService.listChanges().then(setItems).catch(() => setItems([])); }, []);
  useEffect(() => { load(); }, [load]);
  useLiveData(load); // a new request, or someone else's decision, shows up within seconds

  const decide = async (id: number, approve: boolean) => {
    setErr('');
    // The card moves out of the waiting list at once; the server call finishes in the background.
    setItems((all) => all.map((c) => (c.id === id ? { ...c, status: approve ? 'approved' : 'rejected', can_decide: false } : c)));
    try { await outcomesService.decideChange(id, approve); }
    catch (e) { setErr(apiErrorMessage(e, 'Could not record the decision.')); load(); }
  };

  const todo = items.filter((c) => c.status === 'pending' && c.can_decide);
  const done = items.filter((c) => c.status !== 'pending').slice(0, 5);
  if (!alwaysShow && todo.length === 0) return null;

  return (
    <div className="glass-panel rounded-2xl p-5 border border-border shadow-card">
      <h3 className="text-base font-bold text-text-primary mb-1">Outcome change requests {todo.length > 0 && `(${todo.length})`}</h3>
      <p className="text-xs text-text-secondary mb-3">Teachers and coordinators propose changes to CLOs, PLOs and graduate attributes. Nothing changes until you approve it.</p>
      {err && <p className="text-xs text-rose-500 mb-2">{err}</p>}
      {todo.length === 0 && <p className="text-sm text-text-muted">No requests waiting for you.</p>}
      <ul className="space-y-2">
        {todo.map((c) => (
          <li key={c.id} className="rounded-xl border border-amber-400/50 bg-amber-500/5 p-3 text-sm">
            <p className="font-semibold text-text-primary">{c.summary} <span className="font-normal text-text-secondary">· by {c.requested_by_name}</span></p>
            {c.payload.code && <p className="text-xs text-text-secondary mt-1">Code: {String(c.payload.code)}</p>}
            {c.payload.title && <p className="text-xs text-text-secondary mt-1">Title: {String(c.payload.title)}</p>}
            {c.payload.description && <p className="text-xs text-text-secondary mt-1">Description: {String(c.payload.description)}</p>}
            {Array.isArray(c.payload.plo_ids) && <p className="text-xs text-text-secondary mt-1">PLO links: {c.payload.plo_ids.length}</p>}
            <div className="flex gap-2 mt-2">
              <button onClick={() => decide(c.id, true)} className="px-3 py-1 rounded-lg bg-emerald-500 text-white text-xs font-semibold disabled:opacity-50">Approve</button>
              <button onClick={() => decide(c.id, false)} className="px-3 py-1 rounded-lg border border-border text-text-secondary text-xs font-semibold disabled:opacity-50">Reject</button>
            </div>
          </li>
        ))}
      </ul>
      {done.length > 0 && (
        <ul className="mt-3 space-y-1 text-xs text-text-secondary">
          {done.map((c) => (
            <li key={c.id}>{c.summary} · <span className={c.status === 'approved' ? 'text-emerald-600' : 'text-rose-500'}>{c.status}</span></li>
          ))}
        </ul>
      )}
    </div>
  );
};
