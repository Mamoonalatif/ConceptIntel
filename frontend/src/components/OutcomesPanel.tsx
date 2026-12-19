// Side panel of the Outcomes view: what GA / PLO / CLO mean, the full text of each one in use, and a way to change
// them. A course coordinator's change is applied at once. Anyone else on staff sends it as a request that waits for
// the owner (course coordinator for a CLO, program coordinator or admin for a PLO, admin for a GA) to approve.
import React, { useCallback, useEffect, useState } from 'react';
import { outcomesService } from '../services/api';
import type { CLO, PLO, GA, OutcomeChange } from '../services/api';
import { apiErrorMessage } from '../lib/apiError';
import { useLiveData } from '../lib/liveSync';

type Kind = 'clo' | 'plo' | 'ga';
interface Item { id: number; code: string; title: string; description: string | null; plo_ids?: number[] }
interface Editing { kind: Kind; item: Item | null }  // item null = adding a new CLO

const SECTIONS: Array<{ kind: Kind; name: string; what: string; colour: string }> = [
  { kind: 'ga', name: 'Graduate Attributes (GA)', colour: '#f59e0b', what: 'University-wide qualities every graduate should have, whatever the degree. Each program outcome supports one or more of them.' },
  { kind: 'plo', name: 'Program Learning Outcomes (PLO)', colour: '#38bdf8', what: 'What a graduate of the whole program (for example Computer Science) can do. Several courses contribute to each one.' },
  { kind: 'clo', name: 'Course Learning Outcomes (CLO)', colour: '#ea7a2f', what: 'What a student can do after this one course. Each CLO supports a PLO, and the concepts under it are what you teach to reach it.' },
];

interface Props {
  catalogId: number | null;
  gas: GA[];
  plos: PLO[];   // PLOs shown in the tree
  allPlos: PLO[]; // every PLO, for the link picker
  clos: CLO[];
  onChanged: () => void;  // reload outcomes after a change was applied
}

export const OutcomesPanel: React.FC<Props> = ({ catalogId, gas, plos, allPlos, clos, onChanged }) => {
  const [changes, setChanges] = useState<OutcomeChange[]>([]);
  const [showChanges, setShowChanges] = useState(false);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [form, setForm] = useState({ code: '', title: '', description: '', plo_ids: [] as number[] });
  const busy = false; // saves no longer block the panel: they show "Saving…" on the card instead
  // What the lists show right now, ahead of the server: edits that were applied, items being saved and deletions.
  const [overrides, setOverrides] = useState<Record<string, Partial<Item>>>({});
  const [saving, setSaving] = useState<Record<string, boolean>>({});
  const [removed, setRemoved] = useState<Record<string, boolean>>({});
  const [added, setAdded] = useState<Item[]>([]);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');

  const loadChanges = useCallback(() => {
    outcomesService.listChanges(catalogId).then(setChanges).catch(() => setChanges([]));
  }, [catalogId]);
  useEffect(() => { loadChanges(); }, [loadChanges]);
  // Someone else (an admin approving a GA change, say) saved something: reload the requests and the outcome lists.
  useLiveData(() => { loadChanges(); onChanged(); });
  // Fresh lists from the server replace the on-screen guesses made while a save was in flight.
  const listsSignature = JSON.stringify([gas, plos, clos]);
  useEffect(() => { setOverrides({}); setRemoved({}); setAdded([]); }, [listsSignature]);

  const open = (kind: Kind, item: Item | null) => {
    setEditing({ kind, item });
    setForm({ code: item?.code ?? '', title: item?.title ?? '', description: item?.description ?? '', plo_ids: item?.plo_ids ?? [] });
    setErr('');
  };

  const send = async (body: Parameters<typeof outcomesService.submitChange>[0]) => {
    const r = await outcomesService.submitChange(body);
    setChanges((c) => [r, ...c.filter((x) => x.id !== r.id)]); // the request box updates at once
    if (r.status === 'approved') onChanged();                    // refresh the tree in the background
    return r;
  };

  // Fold an applied change into what is on screen right away.
  const showApplied = (r: OutcomeChange) => {
    const key = `${r.kind}:${r.target_id}`;
    if (r.action === 'update') setOverrides((o) => ({ ...o, [key]: { ...o[key], ...r.payload } }));
    if (r.action === 'set_plos') setOverrides((o) => ({ ...o, [key]: { ...o[key], plo_ids: r.payload.plo_ids } }));
    if (r.action === 'delete') setRemoved((x) => ({ ...x, [key]: true }));
    if (r.action === 'create' && r.target_id) {
      setAdded((a) => [...a, { id: r.target_id!, code: r.payload.code, title: r.payload.title, description: r.payload.description ?? null, plo_ids: r.payload.plo_ids ?? [] }]);
    }
  };

  const save = async () => {
    if (!editing) return;
    const { kind, item } = editing;
    const key = `${kind}:${item?.id ?? 'new'}`;
    const snapshot = { ...form };
    setErr(''); setEditing(null);                // close straight away; the card shows "Saving…" until the server answers
    setSaving((x) => ({ ...x, [key]: true }));
    try {
      const results: OutcomeChange[] = [];
      if (kind === 'clo' && !item) {
        results.push(await send({ kind, action: 'create', catalog_id: catalogId, payload: { code: snapshot.code.trim(), title: snapshot.title.trim(), description: snapshot.description.trim(), plo_ids: snapshot.plo_ids } }));
      } else if (item) {
        const payload: Record<string, any> = { title: snapshot.title.trim(), description: snapshot.description.trim() };
        if (kind !== 'ga' && snapshot.code.trim() !== item.code) payload.code = snapshot.code.trim();
        if (payload.title !== item.title || payload.description !== (item.description ?? '') || payload.code) {
          results.push(await send({ kind, action: 'update', target_id: item.id, catalog_id: catalogId, payload }));
        }
        const before = [...(item.plo_ids ?? [])].sort().join(',');
        if (kind === 'clo' && [...snapshot.plo_ids].sort().join(',') !== before) {
          results.push(await send({ kind, action: 'set_plos', target_id: item.id, catalog_id: catalogId, payload: { plo_ids: snapshot.plo_ids } }));
        }
      }
      results.filter((r) => r.status === 'approved').forEach(showApplied);
      if (results.length) setMsg(results.every((r) => r.status === 'approved') ? 'Saved.' : 'Sent for approval. It changes once the owner approves it.');
    } catch (e) {
      setErr(apiErrorMessage(e, 'Could not save the change.'));
      setEditing({ kind, item }); setForm(snapshot);   // reopen with what they typed so nothing is lost
    } finally {
      setSaving((x) => { const n = { ...x }; delete n[key]; return n; });
    }
  };

  const remove = async () => {
    if (!editing?.item || !window.confirm(`Delete ${editing.item.code}? Its concept links are removed too.`)) return;
    const item = editing.item; const key = `clo:${item.id}`;
    setEditing(null); setSaving((x) => ({ ...x, [key]: true }));
    try {
      const r = await send({ kind: 'clo', action: 'delete', target_id: item.id, catalog_id: catalogId, payload: {} });
      if (r.status === 'approved') showApplied(r);
      setMsg(r.status === 'approved' ? 'Deleted.' : 'Delete request sent for approval.');
    } catch (e) { setErr(apiErrorMessage(e, 'Could not delete.')); }
    finally { setSaving((x) => { const n = { ...x }; delete n[key]; return n; }); }
  };

  const decide = async (id: number, approve: boolean) => {
    const req = changes.find((c) => c.id === id);
    if (!req) return;
    setChanges((c) => c.map((x) => (x.id === id ? { ...x, status: approve ? 'approved' : 'rejected', can_decide: false } : x))); // instant
    if (approve) showApplied(req);
    try {
      await outcomesService.decideChange(id, approve);
      setMsg(approve ? 'Approved and applied.' : 'Rejected.');
      if (approve) onChanged();
    } catch (e) {
      setErr(apiErrorMessage(e, 'Could not record the decision.'));
      loadChanges();
    }
  };

  const itemsOf = (kind: Kind): Item[] => {
    const base: Item[] = kind === 'ga' ? gas.map((g) => ({ ...g })) : kind === 'plo' ? plos.map((p) => ({ ...p })) : clos.map((c) => ({ ...c }));
    const extra = kind === 'clo' ? added.filter((a) => !base.some((b) => b.id === a.id)) : [];
    return [...base, ...extra]
      .filter((i) => !removed[`${kind}:${i.id}`])
      .map((i) => ({ ...i, ...overrides[`${kind}:${i.id}`] }));
  };

  const pending = changes.filter((c) => c.status === 'pending');
  const FIELD_LABELS: Array<[string, string]> = [['code', 'Code'], ['title', 'Title'], ['description', 'Description']];
  const input = 'w-full rounded-lg border border-border bg-surface px-2 py-1.5 text-xs text-text-primary';

  return (
    <aside className="w-80 shrink-0 h-full overflow-y-auto border-l border-border bg-surface p-4 space-y-5 text-xs">
      {msg && <p className="rounded-lg bg-emerald-500/10 text-emerald-600 px-2 py-1.5">{msg}</p>}
      {err && !editing && <p className="rounded-lg bg-rose-500/10 text-rose-500 px-2 py-1.5">{err}</p>}

      {changes.length > 0 && (
        <section>
          <button
            onClick={() => setShowChanges((v) => !v)}
            className={`w-full flex items-center justify-between rounded-lg border px-3 py-2 font-semibold ${
              pending.length ? 'border-amber-400/60 bg-amber-500/5 text-amber-700' : 'border-border text-text-secondary'
            }`}
          >
            <span>Change requests{pending.length ? ` (${pending.length} waiting)` : ''}</span>
            <span>{showChanges ? 'Hide' : 'Show'}</span>
          </button>
          {showChanges && (
            <ul className="mt-2 space-y-2">
              {changes.slice(0, 20).map((c) => {
                const fields = FIELD_LABELS.filter(([k]) => c.payload[k] !== undefined);
                return (
                  <li key={c.id} className={`rounded-lg border p-2 ${c.status === 'pending' ? 'border-amber-400/50 bg-amber-500/5' : 'border-border'}`}>
                    <p className="font-semibold text-text-primary">
                      {c.summary} ·{' '}
                      <span className={c.status === 'approved' ? 'text-emerald-600' : c.status === 'rejected' ? 'text-rose-500' : 'text-amber-600'}>{c.status}</span>
                    </p>
                    <p className="text-text-muted mt-0.5">
                      Requested by {c.requested_by_name}
                      {c.status !== 'pending' && c.decided_by_name ? ` · ${c.status} by ${c.decided_by_name}` : ''}
                      {c.status !== 'pending' && c.decided_at ? ` on ${new Date(c.decided_at.endsWith('Z') ? c.decided_at : c.decided_at + 'Z').toLocaleDateString()}` : ''}
                    </p>
                    {fields.map(([k, label]) => (
                      <div key={k} className="mt-1.5 space-y-0.5">
                        <p className="font-semibold text-text-secondary">{label}</p>
                        <p className="rounded bg-rose-500/5 text-text-secondary px-1.5 py-1"><span className="font-semibold text-rose-500">Before: </span>{c.before && k in c.before ? (c.before[k] || 'empty') : 'not recorded (approved before this was saved)'}</p>
                        <p className="rounded bg-emerald-500/5 text-text-secondary px-1.5 py-1"><span className="font-semibold text-emerald-600">After: </span>{String(c.payload[k]) || 'empty'}</p>
                      </div>
                    ))}
                    {c.status === 'pending' && (c.can_decide ? (
                      <div className="flex gap-2 mt-2">
                        <button disabled={busy} onClick={() => decide(c.id, true)} className="px-2 py-1 rounded-md bg-emerald-500 text-white font-semibold disabled:opacity-50">Approve</button>
                        <button disabled={busy} onClick={() => decide(c.id, false)} className="px-2 py-1 rounded-md border border-border text-text-secondary font-semibold disabled:opacity-50">Reject</button>
                      </div>
                    ) : <p className="text-amber-600 mt-1">Waiting for the owner to approve.</p>)}
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      )}

      {SECTIONS.map((s) => (
        <section key={s.kind}>
          <h4 className="font-bold text-text-primary flex items-center gap-2">
            <span className="inline-block w-2.5 h-2.5 rounded-full" style={{ background: s.colour }} />{s.name}
            {s.kind === 'clo' && catalogId && (
              saving['clo:new'] ? <span className="ml-auto text-text-muted font-normal">Saving…</span>
                : <button onClick={() => open('clo', null)} className="ml-auto text-primary font-semibold hover:underline">+ Add</button>
            )}
          </h4>
          <p className="text-text-secondary leading-relaxed mt-1">{s.what}</p>
          <ul className="mt-2 space-y-2">
            {itemsOf(s.kind).map((i) => (
              <li key={i.id} className="rounded-lg border border-border p-2">
                <p className="font-semibold text-text-primary flex gap-2">
                  <span className="flex-1">{i.code} · {i.title}</span>
                  {saving[`${s.kind}:${i.id}`] ? <span className="text-text-muted shrink-0">Saving…</span>
                    : <button onClick={() => open(s.kind, i)} className="text-primary hover:underline shrink-0">Edit</button>}
                </p>
                <p className="text-text-secondary leading-relaxed mt-0.5">{i.description || 'No description added yet.'}</p>
              </li>
            ))}
          </ul>
        </section>
      ))}

      {editing && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={() => !busy && setEditing(null)}>
          <div className="w-full max-w-md rounded-2xl bg-surface border border-border p-5 space-y-3" onClick={(e) => e.stopPropagation()}>
            <h3 className="text-sm font-bold text-text-primary">
              {editing.item ? `Edit ${editing.kind.toUpperCase()} ${editing.item.code}` : 'Add a CLO'}
            </h3>
            {editing.kind !== 'ga' && (
              <label className="block"><span className="text-text-secondary">Code</span>
                <input className={input} value={form.code} onChange={(e) => setForm({ ...form, code: e.target.value })} /></label>
            )}
            <label className="block"><span className="text-text-secondary">Title</span>
              <input className={input} value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} /></label>
            <label className="block"><span className="text-text-secondary">Full description</span>
              <textarea rows={5} className={input} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></label>
            {editing.kind === 'clo' && (
              <div>
                <span className="text-text-secondary">Supports these PLOs</span>
                <div className="mt-1 space-y-1 max-h-32 overflow-y-auto">
                  {allPlos.map((p) => (
                    <label key={p.id} className="flex items-start gap-2 text-text-primary">
                      <input type="checkbox" checked={form.plo_ids.includes(p.id)}
                        onChange={(e) => setForm({ ...form, plo_ids: e.target.checked ? [...form.plo_ids, p.id] : form.plo_ids.filter((x) => x !== p.id) })} />
                      <span>{p.code} · {p.title}</span>
                    </label>
                  ))}
                </div>
              </div>
            )}
            <p className="text-text-muted">
              {editing.kind === 'clo' ? 'A course coordinator saves at once; others send it to the course coordinator.'
                : editing.kind === 'plo' ? 'PLOs belong to the whole program, so this goes to the program coordinator or admin to approve.'
                : 'Graduate attributes belong to the whole university, so this goes to the admin to approve.'}
            </p>
            {err && <p className="text-rose-500">{err}</p>}
            <div className="flex gap-2 pt-1">
              {editing.kind === 'clo' && editing.item && (
                <button disabled={busy} onClick={remove} className="px-3 py-1.5 rounded-lg border border-rose-400 text-rose-500 font-semibold disabled:opacity-50">Delete</button>
              )}
              <span className="flex-1" />
              <button disabled={busy} onClick={() => setEditing(null)} className="px-3 py-1.5 rounded-lg border border-border text-text-secondary font-semibold">Cancel</button>
              <button disabled={busy || !form.title.trim() || (editing.kind !== 'ga' && !form.code.trim())} onClick={save}
                className="px-3 py-1.5 rounded-lg bg-primary text-white font-semibold disabled:opacity-50">{busy ? 'Saving…' : 'Save'}</button>
            </div>
          </div>
        </div>
      )}
    </aside>
  );
};
