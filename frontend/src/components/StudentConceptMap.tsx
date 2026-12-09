// StudentConceptMap: the student's read-only concept map. Every concept in the course graph is
// coloured by THEIR mastery (grey = not assessed yet, red < 40, amber 40-64, green 65+), prerequisites
// are drawn as arrows, and a "why you're stuck" list explains weak concepts whose real cause is a
// weak prerequisite. Data comes from /courses/{id}/adaptive/my-map (own scores only).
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

const COLORS: Record<string, { fill: string; ring: string; glow: string; label: string }> = {
  untested: { fill: '#1e293b', ring: '#64748b', glow: 'none', label: 'Not assessed yet' },
  struggling: { fill: '#450a0a', ring: '#ef4444', glow: '0 0 14px #ef4444aa', label: 'Not mastered (< 40)' },
  developing: { fill: '#451a03', ring: '#f59e0b', glow: '0 0 14px #f59e0baa', label: 'Developing (40-64)' },
  solid: { fill: '#422006', ring: '#fde047', glow: '0 0 18px #facc15cc', label: 'Mastered (65+)' },
};

// Skill-tree node: a glowing ring (gold = mastered, amber = developing, red = not mastered, dim = unassessed)
// with the concept name underneath. Drawn on our own div because the app stylesheet overrides react-flow nodes.
const MapNodeView: React.FC<{ data: { label: string; status: string; rootCause: boolean; selected: boolean; hub?: boolean } }> = ({ data }) => {
  if (data.hub) {
    return (
      <div style={{ width: 64, height: 64, borderRadius: '50%', background: 'radial-gradient(#6d28d9,#1e1b4b)', border: '3px solid #a78bfa', boxShadow: '0 0 28px #8b5cf6aa', display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#ede9fe', fontSize: 22 }}>
        ✦<Handle type="source" position={Position.Bottom} style={{ opacity: 0 }} />
      </div>
    );
  }
  const c = COLORS[data.status];
  return (
    <div style={{ width: 22, height: 22, position: 'relative' }}>
      <div style={{
        width: 22, height: 22, borderRadius: '50%', background: c.fill, border: `3px solid ${data.rootCause ? '#c084fc' : c.ring}`,
        boxShadow: data.selected ? '0 0 0 4px rgba(255,255,255,.55)' : c.glow,
      }} />
      <div style={{ position: 'absolute', top: 26, left: '50%', transform: 'translateX(-50%)', width: 150, textAlign: 'center', fontSize: 14, fontWeight: 700, lineHeight: 1.2, color: data.status === 'untested' ? '#94a3b8' : '#f8fafc' }}>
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

export const StudentConceptMap: React.FC<{ courseId: number }> = ({ courseId }) => {
  const navigate = useNavigate();
  const [data, setData] = useState<StudentMap | null>(null);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<MapNode | null>(null);

  useEffect(() => {
    adaptiveEngineService.getMyMap(courseId).then(setData).catch((e) => setError(apiErrorMessage(e, 'Could not load your concept map.')));
  }, [courseId]);

  const { rfNodes, rfEdges } = useMemo(() => {
    if (!data) return { rfNodes: [] as Node[], rfEdges: [] as Edge[] };
    const { pos, roots, primary } = layout(data.nodes, data.edges);
    const byId = Object.fromEntries(data.nodes.map((n) => [n.id, n]));
    const rfNodes: Node[] = data.nodes.map((n) => ({
      id: n.id, type: 'mastery', position: pos[n.id] ?? { x: 0, y: 0 }, draggable: false,
      data: { label: n.name, status: n.status, rootCause: !!n.is_root_cause, selected: selected?.id === n.id },
    }));
    rfNodes.push({ id: '__hub__', type: 'mastery', position: { x: -21, y: -21 }, draggable: false, selectable: false, data: { hub: true, label: '', status: 'untested', rootCause: false, selected: false } });
    const lit = (id: string) => byId[id]?.status === 'solid';
    const edgeData = (from: string, to: string, primaryEdge: boolean) => {
      const both = (from === '__hub__' || lit(from)) && lit(to);
      return { stroke: both ? '#facc15' : '#64748b', width: both ? 2.5 : primaryEdge ? 1.4 : 0.8, opacity: both ? 0.95 : primaryEdge ? 0.7 : 0.25, dashed: !primaryEdge && !both };
    };
    const rfEdges: Edge[] = data.edges.map((e) => ({ id: `${e.source}->${e.target}`, source: e.source, target: e.target, type: 'skill', data: edgeData(e.source, e.target, primary[e.target] === e.source) }));
    roots.forEach((r) => rfEdges.push({ id: `hub->${r}`, source: '__hub__', target: r, type: 'skill', data: edgeData('__hub__', r, true) }));
    return { rfNodes, rfEdges };
  }, [data, selected]);

  const back = () => navigate(`/course/${courseId}`);
  if (error) return <div className="p-6 text-sm text-rose-600">{error}</div>;
  if (!data) return <div className="p-6 text-sm text-text-muted">Loading your concept map…</div>;

  const hasEvidence = data.summary.assessed > 0;
  return (
    <div className="h-screen flex flex-col">
      <div className="flex items-center gap-3 px-4 py-3 border-b border-border bg-surface">
        <button onClick={back} className="p-1.5 border border-border rounded-lg text-text-muted hover:text-primary" title="Back to course">
          <ArrowLeft className="w-4 h-4" />
        </button>
        <div>
          <p className="text-sm font-bold text-text-primary">My concept map</p>
          <p className="text-xs text-text-muted">
            {data.summary.solid} solid · {data.summary.weak} to work on · {data.summary.untested} not assessed yet
          </p>
        </div>
        <div className="ml-auto hidden md:flex items-center gap-3 text-[11px] text-text-secondary">
          {Object.values(COLORS).map((c) => (
            <span key={c.label} className="inline-flex items-center gap-1">
              <span className="w-3 h-3 rounded" style={{ background: c.fill, border: `2px solid ${c.ring}` }} /> {c.label}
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
            onNodeClick={(_, n) => setSelected(data.nodes.find((x) => x.id === n.id) ?? null)}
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
                {selected.mastery === null ? 'Not assessed yet' : `Your mastery: ${Math.round(selected.mastery)}/100`}
                {selected.difficulty ? ` · ${selected.difficulty}` : ''}
              </p>
              {selected.description && <p className="text-xs text-text-secondary mt-2">{selected.description}</p>}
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
                  onClick={() => setSelected(data.nodes.find((x) => x.id === d.concept_node_id) ?? null)}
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
