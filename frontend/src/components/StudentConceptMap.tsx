// StudentConceptMap: the student's read-only concept map. Every concept in the course graph is
// coloured by THEIR mastery (grey = not assessed yet, red < 40, amber 40-64, green 65+), prerequisites
// are drawn as arrows, and a "why you're stuck" list explains weak concepts whose real cause is a
// weak prerequisite. Data comes from /courses/{id}/adaptive/my-map (own scores only).
import React, { useEffect, useMemo, useState } from 'react';
import ReactFlow, { Background, Controls, Handle, MarkerType, Position } from 'reactflow';
import type { Edge, Node } from 'reactflow';
import 'reactflow/dist/style.css';
import { useNavigate } from 'react-router-dom';
import { ArrowLeft, Lightbulb } from 'lucide-react';
import { adaptiveEngineService } from '../services/api';
import type { StudentMap, MapNode } from '../services/api';
import { apiErrorMessage } from '../lib/apiError';

const COLORS: Record<string, { bg: string; border: string; label: string }> = {
  untested: { bg: '#f1f5f9', border: '#94a3b8', label: 'Not assessed yet' },
  struggling: { bg: '#fee2e2', border: '#ef4444', label: 'Struggling (< 40)' },
  developing: { bg: '#fef3c7', border: '#f59e0b', label: 'Developing (40-64)' },
  solid: { bg: '#dcfce7', border: '#22c55e', label: 'Solid (65+)' },
};

// Custom node: the app's global stylesheet overrides the default react-flow node box, so the
// mastery colour is drawn on our own inner div instead.
const MapNodeView: React.FC<{ data: { label: string; bg: string; border: string; borderWidth: number; selected: boolean } }> = ({ data }) => (
  <div
    style={{
      background: data.bg, border: `${data.borderWidth}px solid ${data.border}`, borderRadius: 12, padding: '8px 10px',
      fontSize: 12, fontWeight: 600, width: 180, color: '#1f2937', textAlign: 'center',
      boxShadow: data.selected ? '0 0 0 3px rgba(249,115,22,.5)' : undefined,
    }}
  >
    <Handle type="target" position={Position.Top} style={{ opacity: 0 }} />
    {data.label}
    <Handle type="source" position={Position.Bottom} style={{ opacity: 0 }} />
  </div>
);
const nodeTypes = { mastery: MapNodeView };

// Layer = longest prerequisite chain above the concept, so prerequisites sit above what they unlock.
function layout(nodes: MapNode[], edges: { source: string; target: string }[]): Record<string, { x: number; y: number }> {
  const parents: Record<string, string[]> = {};
  edges.forEach((e) => { (parents[e.target] ||= []).push(e.source); });
  const level: Record<string, number> = {};
  const depth = (id: string, seen: Set<string>): number => {
    if (level[id] !== undefined) return level[id];
    if (seen.has(id)) return 0;
    seen.add(id);
    const ps = parents[id] ?? [];
    level[id] = ps.length ? 1 + Math.max(...ps.map((p) => depth(p, seen))) : 0;
    return level[id];
  };
  nodes.forEach((n) => depth(n.id, new Set()));
  // Wide layers wrap into rows of PER_ROW so the map stays readable instead of one 3000px line.
  const PER_ROW = 6;
  const byLevel: Record<number, MapNode[]> = {};
  nodes.forEach((n) => { (byLevel[level[n.id] ?? 0] ||= []).push(n); });
  const pos: Record<string, { x: number; y: number }> = {};
  let y = 0;
  Object.keys(byLevel).map(Number).sort((p, q) => p - q).forEach((l) => {
    byLevel[l].forEach((n, i) => { pos[n.id] = { x: (i % PER_ROW) * 230, y: y + Math.floor(i / PER_ROW) * 80 }; });
    y += Math.ceil(byLevel[l].length / PER_ROW) * 80 + 60;
  });
  return pos;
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
    const pos = layout(data.nodes, data.edges);
    const rfNodes: Node[] = data.nodes.map((n) => {
      const c = COLORS[n.status];
      return {
        id: n.id,
        type: 'mastery',
        position: pos[n.id],
        draggable: false,
        data: {
          label: `${n.name}${n.mastery !== null ? ` · ${Math.round(n.mastery)}` : ''}`,
          bg: c.bg, border: n.is_root_cause ? '#7c3aed' : c.border, borderWidth: n.is_root_cause ? 3 : 1.5,
          selected: selected?.id === n.id,
        },
      };
    });
    const rfEdges: Edge[] = data.edges.map((e) => ({
      id: `${e.source}->${e.target}`, source: e.source, target: e.target,
      type: 'smoothstep', markerStart: { type: MarkerType.ArrowClosed, color: '#94a3b8' }, style: { stroke: '#94a3b8', strokeWidth: 1.2, opacity: 0.35 },
    }));
    return { rfNodes, rfEdges };
  }, [data, selected]);

  const assessedIds = new Set((data?.nodes ?? []).filter((n) => n.mastery !== null).map((n) => n.id));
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
              <span className="w-3 h-3 rounded" style={{ background: c.bg, border: `1.5px solid ${c.border}` }} /> {c.label}
            </span>
          ))}
          <span className="inline-flex items-center gap-1">
            <span className="w-3 h-3 rounded" style={{ border: '3px solid #7c3aed' }} /> Root cause
          </span>
        </div>
      </div>
      <div className="flex flex-1 min-h-0">
        <div className="flex-1">
          <ReactFlow
            nodes={rfNodes}
            nodeTypes={nodeTypes}
            edges={rfEdges}
            fitView
            fitViewOptions={{ nodes: rfNodes.filter((n) => assessedIds.has(n.id)).length ? rfNodes.filter((n) => assessedIds.has(n.id)) : undefined, padding: 0.5, maxZoom: 1 }}
            minZoom={0.1}
            nodesConnectable={false}
            onNodeClick={(_, n) => setSelected(data.nodes.find((x) => x.id === n.id) ?? null)}
            onPaneClick={() => setSelected(null)}
          >
            <Background />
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
