// StudentConceptMap: the student's read-only skill tree. Every concept in the course graph is
// coloured by THEIR mastery: gold = mastered (65+), amber = developing (40-64), red = not mastered (< 40),
// teal = ready to learn (not assessed yet, every prerequisite mastered), dim = locked (a prerequisite is not
// mastered yet). Prerequisites are drawn as arrows, clicking a concept highlights everything to learn before
// it, and a "why you're stuck" list explains weak concepts whose real cause is a weak prerequisite.
// Data comes from /courses/{id}/adaptive/my-map (own scores only); "ready" and "locked" are worked out here.
import React, { useEffect, useMemo, useState } from 'react';
import ReactFlow, { Background, Controls, Handle, Position, getStraightPath } from 'reactflow';
import type { EdgeProps } from 'reactflow';
import type { Edge, Node } from 'reactflow';
import 'reactflow/dist/style.css';
import { useNavigate } from 'react-router-dom';
import { ArrowLeft, Lightbulb } from 'lucide-react';
import { adaptiveEngineService } from '../services/api';
import type { StudentMap, MapNode } from '../services/api';
import { apiErrorMessage } from '../lib/apiError';

type Shown = MapNode['status'] | 'available' | 'locked';

const COLORS: Record<Shown, { fill: string; ring: string; glow: string; label: string }> = {
  untested: { fill: '#1e293b', ring: '#64748b', glow: 'none', label: 'Not assessed yet' },
  struggling: { fill: '#450a0a', ring: '#ef4444', glow: '0 0 14px #ef4444aa', label: 'Not mastered (< 40)' },
  developing: { fill: '#451a03', ring: '#f59e0b', glow: '0 0 14px #f59e0baa', label: 'Developing (40-64)' },
  solid: { fill: '#422006', ring: '#fde047', glow: '0 0 18px #facc15cc', label: 'Mastered (65+)' },
  available: { fill: '#042f2e', ring: '#2dd4bf', glow: '0 0 16px #2dd4bfbb', label: 'Ready to learn' },
  locked: { fill: '#0f172a', ring: '#475569', glow: 'none', label: 'Locked (prerequisite not mastered)' },
};
const LEGEND: Shown[] = ['solid', 'developing', 'struggling', 'available', 'locked'];
const DIM_TEXT: Shown[] = ['untested', 'locked'];

interface NodeData { label: string; status: Shown; rootCause: boolean; selected: boolean; inChain: boolean; faded: boolean; hub?: boolean }

// Skill-tree node: a glowing ring with the concept name underneath. Drawn on our own div because the app
// stylesheet overrides react-flow nodes.
const MapNodeView: React.FC<{ data: NodeData }> = ({ data }) => {
  if (data.hub) {
    return (
      <div style={{ width: 64, height: 64, borderRadius: '50%', background: 'radial-gradient(#6d28d9,#1e1b4b)', border: '3px solid #a78bfa', boxShadow: '0 0 28px #8b5cf6aa', display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#ede9fe', fontSize: 22 }}>
        ✦<Handle type="source" position={Position.Bottom} style={{ opacity: 0 }} />
      </div>
    );
  }
  const c = COLORS[data.status];
  const ring = data.selected || data.inChain ? '#38bdf8' : data.rootCause ? '#c084fc' : c.ring;
  return (
    <div style={{ width: 22, height: 22, position: 'relative', opacity: data.faded ? 0.28 : 1 }}>
      <div style={{
        width: 22, height: 22, borderRadius: '50%', background: c.fill, border: `3px solid ${ring}`,
        boxShadow: data.selected ? '0 0 0 4px rgba(255,255,255,.55)' : data.inChain ? '0 0 14px #38bdf8cc' : c.glow,
      }} />
      <div style={{ position: 'absolute', top: 26, left: '50%', transform: 'translateX(-50%)', width: 150, textAlign: 'center', fontSize: 14, fontWeight: 700, lineHeight: 1.2, color: DIM_TEXT.includes(data.status) ? '#94a3b8' : '#f8fafc' }}>
        {data.label}
      </div>
      <Handle type="target" position={Position.Top} style={{ opacity: 0, top: 11, left: 11 }} />
      <Handle type="source" position={Position.Bottom} style={{ opacity: 0, top: 11, left: 11, bottom: 'auto' }} />
    </div>
  );
};
const nodeTypes = { mastery: MapNodeView };

// Own <path>, not react-flow's BaseEdge: the app stylesheet forces every .react-flow__edge-path to the
// theme colour with !important, which would turn all skill-tree links orange.
const SkillEdge: React.FC<EdgeProps> = ({ sourceX, sourceY, targetX, targetY, data }) => {
  const [d] = getStraightPath({ sourceX, sourceY, targetX, targetY });
  return <path d={d} fill="none" stroke={data.stroke} strokeWidth={data.width} strokeOpacity={data.opacity} strokeDasharray={data.dashed ? '4 5' : undefined} />;
};
const edgeTypes = { skill: SkillEdge };

// Radial skill-tree layout: concepts with no prerequisite are the branches around the centre hub; every
// concept sits on a ring one step further out than its (first) prerequisite, inside that branch's wedge.
function layout(nodes: MapNode[], edges: { source: string; target: string }[]): { pos: Record<string, { x: number; y: number }>; roots: string[]; primary: Record<string, string> } {
  const ids = new Set(nodes.map((n) => n.id));
  const parents: Record<string, string[]> = {};
  edges.forEach((e) => { if (ids.has(e.source) && ids.has(e.target) && e.source !== e.target) (parents[e.target] ||= []).push(e.source); });
  // Depth guard against cycles: a parent only counts if it is strictly shallower.
  const depth: Record<string, number> = {};
  const calc = (id: string, seen: Set<string>): number => {
    if (depth[id] !== undefined) return depth[id];
    if (seen.has(id)) return 0;
    seen.add(id);
    const ps = parents[id] ?? [];
    depth[id] = ps.length ? 1 + Math.max(...ps.map((p) => calc(p, seen))) : 0;
    return depth[id];
  };
  nodes.forEach((n) => calc(n.id, new Set()));
  const primary: Record<string, string> = {};
  const children: Record<string, string[]> = {};
  const roots: string[] = [];
  nodes.forEach((n) => {
    const ps = (parents[n.id] ?? []).filter((p) => depth[p] < depth[n.id]);
    if (ps.length) { primary[n.id] = ps[0]; (children[ps[0]] ||= []).push(n.id); } else roots.push(n.id);
  });
  const leaves: Record<string, number> = {};
  const count = (id: string): number => (leaves[id] ??= (children[id] ?? []).reduce((t, c) => t + count(c), 0) || 1);
  roots.forEach(count);
  const pos: Record<string, { x: number; y: number }> = {};
  const STEP = 230, R0 = 200;
  const place = (id: string, a0: number, a1: number, level: number) => {
    const ang = (a0 + a1) / 2;
    const r = R0 + level * STEP;
    pos[id] = { x: Math.cos(ang) * r, y: Math.sin(ang) * r };
    let cur = a0;
    const total = (children[id] ?? []).reduce((t, c) => t + leaves[c], 0);
    (children[id] ?? []).forEach((c) => { const span = ((a1 - a0) * leaves[c]) / total; place(c, cur, cur + span, level + 1); cur += span; });
  };
  const totalLeaves = roots.reduce((t, r) => t + leaves[r], 0) || 1;
  let cur = -Math.PI / 2;
  roots.forEach((r) => { const span = (2 * Math.PI * leaves[r]) / totalLeaves; place(r, cur, cur + span, 0); cur += span; });
  return { pos, roots, primary };
}

interface Branch { root: string; name: string; total: number; solid: number }

// Everything derived from the map that the view needs besides positions: each concept's shown state
// (ready / locked work out of the prerequisites), the learn-first chain of any concept, and per-branch progress.
function analyse(data: StudentMap, primary: Record<string, string>) {
  const ids = new Set(data.nodes.map((n) => n.id));
  const byId: Record<string, MapNode> = Object.fromEntries(data.nodes.map((n) => [n.id, n]));
  const parents: Record<string, string[]> = {};
  data.edges.forEach((e) => { if (ids.has(e.source) && ids.has(e.target) && e.source !== e.target) (parents[e.target] ||= []).push(e.source); });

  const shown: Record<string, Shown> = {};
  data.nodes.forEach((n) => {
    if (n.status !== 'untested') { shown[n.id] = n.status; return; }
    shown[n.id] = (parents[n.id] ?? []).every((p) => byId[p]?.status === 'solid') ? 'available' : 'locked';
  });

  const ancestorCache: Record<string, string[]> = {};
  // All concepts that must be learned before `id`, earliest first (a prerequisite always has fewer ancestors
  // than whatever depends on it, so sorting by that count gives a valid learning order).
  const learnFirst = (id: string): string[] => {
    if (ancestorCache[id]) return ancestorCache[id];
    const seen = new Set<string>();
    const stack = [...(parents[id] ?? [])];
    while (stack.length) {
      const p = stack.pop()!;
      if (p === id || seen.has(p)) continue;
      seen.add(p);
      stack.push(...(parents[p] ?? []));
    }
    const counts: Record<string, number> = {};
    seen.forEach((p) => { counts[p] = (parents[p] ?? []).length; });
    return (ancestorCache[id] = [...seen].sort((a, b) => (counts[a] - counts[b]) || a.localeCompare(b)));
  };

  const rootOf = (id: string): string => { let cur = id; const guard = new Set<string>(); while (primary[cur] && !guard.has(cur)) { guard.add(cur); cur = primary[cur]; } return cur; };
  const branchMap: Record<string, Branch> = {};
  data.nodes.forEach((n) => {
    const r = rootOf(n.id);
    const b = (branchMap[r] ||= { root: r, name: byId[r]?.name ?? '', total: 0, solid: 0 });
    b.total += 1;
    if (n.status === 'solid') b.solid += 1;
  });
  const branches = Object.values(branchMap).filter((b) => b.total >= 3).sort((a, b) => b.total - a.total).slice(0, 12);

  return { byId, shown, learnFirst, branches };
}

export const StudentConceptMap: React.FC<{ courseId: number }> = ({ courseId }) => {
  const navigate = useNavigate();
  const [data, setData] = useState<StudentMap | null>(null);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<MapNode | null>(null);

  useEffect(() => {
    adaptiveEngineService.getMyMap(courseId).then(setData).catch((e) => setError(apiErrorMessage(e, 'Could not load your concept map.')));
  }, [courseId]);

  const lay = useMemo(() => (data ? layout(data.nodes, data.edges) : null), [data]);
  const info = useMemo(() => (data && lay ? analyse(data, lay.primary) : null), [data, lay]);

  const chain = useMemo(() => (selected && info ? info.learnFirst(selected.id) : []), [selected, info]);

  const { rfNodes, rfEdges } = useMemo(() => {
    if (!data || !lay || !info) return { rfNodes: [] as Node[], rfEdges: [] as Edge[] };
    const { pos, roots, primary } = lay;
    const inChain = new Set(selected ? [...chain, selected.id] : []);
    const rfNodes: Node[] = data.nodes.map((n) => ({
      id: n.id, type: 'mastery', position: pos[n.id] ?? { x: 0, y: 0 }, draggable: false,
      data: {
        label: n.name ?? '', status: info.shown[n.id], rootCause: !!n.is_root_cause, selected: selected?.id === n.id,
        inChain: inChain.has(n.id) && selected?.id !== n.id, faded: !!selected && !inChain.has(n.id),
      } as NodeData,
    }));
    rfNodes.push({ id: '__hub__', type: 'mastery', position: { x: -21, y: -21 }, draggable: false, selectable: false, data: { hub: true, label: '', status: 'untested', rootCause: false, selected: false, inChain: false, faded: false } as NodeData });
    const lit = (id: string) => info.byId[id]?.status === 'solid';
    const edgeData = (from: string, to: string, primaryEdge: boolean) => {
      if (selected && inChain.has(to) && (inChain.has(from) || from === '__hub__')) return { stroke: '#38bdf8', width: 2.8, opacity: 1, dashed: false };
      const both = (from === '__hub__' || lit(from)) && lit(to);
      const fade = selected ? 0.3 : 1;
      return { stroke: both ? '#facc15' : '#64748b', width: both ? 2.5 : primaryEdge ? 1.4 : 0.8, opacity: (both ? 0.95 : primaryEdge ? 0.7 : 0.25) * fade, dashed: !primaryEdge && !both };
    };
    const rfEdges: Edge[] = data.edges.map((e) => ({ id: `${e.source}->${e.target}`, source: e.source, target: e.target, type: 'skill', data: edgeData(e.source, e.target, primary[e.target] === e.source) }));
    roots.forEach((r) => rfEdges.push({ id: `hub->${r}`, source: '__hub__', target: r, type: 'skill', data: edgeData('__hub__', r, true) }));
    return { rfNodes, rfEdges };
  }, [data, lay, info, selected, chain]);

  const back = () => navigate(`/course/${courseId}`);
  if (error) return <div className="p-6 text-sm text-rose-600">{error}</div>;
  if (!data || !info) return <div className="p-6 text-sm text-text-muted">Loading your concept map…</div>;

  const hasEvidence = data.summary.assessed > 0;
  const total = data.nodes.length;
  const percent = total ? Math.round((data.summary.solid / total) * 100) : 0;
  const ready = Object.values(info.shown).filter((s) => s === 'available').length;
  const select = (id: string) => setSelected(data.nodes.find((x) => x.id === id) ?? null);

  return (
    <div className="h-screen flex flex-col">
      <div className="flex items-center gap-3 px-4 py-3 border-b border-border bg-surface">
        <button onClick={back} className="p-1.5 border border-border rounded-lg text-text-muted hover:text-primary" title="Back to course">
          <ArrowLeft className="w-4 h-4" />
        </button>
        <div>
          <p className="text-sm font-bold text-text-primary">My skill tree</p>
          <p className="text-xs text-text-muted">
            {data.summary.solid} mastered · {data.summary.weak} to work on · {ready} ready to learn · {total} concepts
          </p>
        </div>
        <div className="hidden md:flex items-center gap-2 ml-4" title={`${data.summary.solid} of ${total} concepts mastered`}>
          <div className="w-40 h-2 rounded-full bg-border overflow-hidden">
            <div className="h-full rounded-full bg-amber-400" style={{ width: `${percent}%` }} />
          </div>
          <span className="text-xs font-bold text-text-primary tabular-nums">{percent}% covered</span>
        </div>
        <div className="ml-auto hidden lg:flex items-center gap-3 text-[11px] text-text-secondary">
          {LEGEND.map((k) => (
            <span key={k} className="inline-flex items-center gap-1">
              <span className="w-3 h-3 rounded" style={{ background: COLORS[k].fill, border: `2px solid ${COLORS[k].ring}` }} /> {COLORS[k].label}
            </span>
          ))}
          <span className="inline-flex items-center gap-1">
            <span className="w-3 h-3 rounded" style={{ border: '3px solid #7c3aed' }} /> Root cause (purple ring)
          </span>
        </div>
      </div>
      <div className="flex flex-1 min-h-0">
        <div className="flex-1 skill-tree" style={{ background: 'radial-gradient(circle at center,#0f172a,#020617)' }}>
          <ReactFlow
            nodes={rfNodes}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            edges={rfEdges}
            fitView
            fitViewOptions={{ padding: 0.15, maxZoom: 1.2 }}
            minZoom={0.1}
            nodesConnectable={false}
            onNodeClick={(_, n) => { if (n.id !== '__hub__') select(n.id); }}
            onPaneClick={() => setSelected(null)}
          >
            <Background color="#1e293b" gap={28} />
            <Controls showInteractive={false} />
          </ReactFlow>
        </div>
        <aside className="w-80 border-l border-border bg-surface overflow-y-auto p-4 space-y-4">
          {selected && (
            <div className="rounded-xl border border-border p-3">
              <p className="text-sm font-bold text-text-primary">{selected.name}</p>
              <p className="text-xs text-text-muted mt-0.5">
                {selected.mastery === null ? COLORS[info.shown[selected.id]].label : `Your mastery: ${Math.round(selected.mastery)}/100`}
                {selected.difficulty ? ` · ${selected.difficulty}` : ''}
              </p>
              {selected.description && <p className="text-xs text-text-secondary mt-2">{selected.description}</p>}
              <p className="text-[11px] font-bold text-text-muted uppercase tracking-wider mt-3 mb-1">Learn first, in order</p>
              {chain.length === 0 && <p className="text-xs text-text-muted">Nothing: this is a starting concept.</p>}
              <ol className="space-y-1">
                {chain.map((id, i) => {
                  const c = COLORS[info.shown[id]];
                  return (
                    <li key={id}>
                      <button onClick={() => select(id)} className="w-full flex items-center gap-2 text-left text-xs text-text-primary hover:text-primary">
                        <span className="text-text-muted tabular-nums w-4 text-right">{i + 1}.</span>
                        <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ background: c.fill, border: `2px solid ${c.ring}` }} />
                        <span className="flex-1">{info.byId[id]?.name}</span>
                        <span className="text-[10px] text-text-muted">{info.byId[id]?.mastery === null ? '' : Math.round(info.byId[id].mastery as number)}</span>
                      </button>
                    </li>
                  );
                })}
              </ol>
              <button onClick={() => setSelected(null)} className="mt-3 text-[11px] font-semibold text-primary hover:underline">Clear selection</button>
            </div>
          )}
          {info.branches.length > 0 && (
            <div>
              <p className="text-xs font-bold text-text-muted uppercase tracking-wider mb-2">Branch progress</p>
              <div className="space-y-2">
                {info.branches.map((b) => (
                  <button key={b.root} onClick={() => select(b.root)} className="w-full text-left">
                    <span className="flex justify-between text-xs text-text-primary">
                      <span className="font-semibold">{b.name}</span>
                      <span className="text-text-muted tabular-nums">{b.solid}/{b.total}</span>
                    </span>
                    <span className="block h-1.5 mt-1 rounded-full bg-border overflow-hidden">
                      <span className="block h-full bg-amber-400" style={{ width: `${(b.solid / b.total) * 100}%` }} />
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}
          <div>
            <p className="flex items-center gap-1 text-xs font-bold text-text-muted uppercase tracking-wider mb-2">
              <Lightbulb className="w-3.5 h-3.5" /> Why you may be stuck
            </p>
            {!hasEvidence && <p className="text-xs text-text-muted">Complete a graded assignment or quiz and your concepts will colour in here.</p>}
            {hasEvidence && data.diagnoses.length === 0 && <p className="text-xs text-text-muted">No weak concepts right now. Nice work.</p>}
            <div className="space-y-2">
              {data.diagnoses.map((d) => (
                <button
                  key={d.concept_node_id}
                  onClick={() => select(d.concept_node_id)}
                  className="w-full text-left rounded-lg border border-border p-2.5 hover:border-primary/40"
                >
                  <span className="block text-xs font-bold text-text-primary">{d.concept_name} · {Math.round(d.score)}</span>
                  <span className="block text-[12px] text-text-secondary mt-0.5">{d.message}</span>
                </button>
              ))}
            </div>
          </div>
        </aside>
      </div>
    </div>
  );
};
