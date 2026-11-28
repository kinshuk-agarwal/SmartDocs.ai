/**
 * Mermaid-style flowchart of one pipeline, drawn as plain SVG (no diagram library).
 *
 * Node statuses and edges come from GET /system/topology; only the positions are fixed here.
 * - An edge is drawn only when the server reports that connection.
 * - Connections turned off by configuration are dashed and faint.
 * - Connections that carried traffic in the window animate (unless the viewer prefers reduced motion).
 * - Edges touching a failed component turn red.
 */
import { AlertTriangle, Ban, CheckCircle2, CircleDashed, MinusCircle, type LucideIcon } from "lucide-react";
import * as React from "react";

import type { HealthStatus, TopologyEdge, TopologyNode } from "@/lib/api/types";
import type { Tone } from "@/lib/status";
import { cn } from "@/lib/utils";

export const HEALTH: Record<HealthStatus, { label: string; tone: Tone; icon: LucideIcon; description: string }> = {
  ok: { label: "Healthy", tone: "good", icon: CheckCircle2, description: "Probes pass and recent use succeeded" },
  degraded: { label: "Degraded", tone: "warn", icon: AlertTriangle, description: "Working, but with recent failures or a warning" },
  down: { label: "Failed", tone: "bad", icon: Ban, description: "A live probe failed or the most recent use failed" },
  idle: { label: "Idle", tone: "neutral", icon: MinusCircle, description: "Required, but nothing recent to judge it by" },
  inactive: { label: "Inactive (optional)", tone: "neutral", icon: CircleDashed, description: "Optional and turned off or not in use: not a failure" },
};

type Pipeline = "ingestion" | "query";

/** Grid position (column, row) of each component in each pipeline's flowchart. */
const LAYOUT: Record<Pipeline, Record<string, [number, number]>> = {
  ingestion: {
    frontend: [0, 1], api: [1, 1], auth: [1, 2], worker: [2, 0], extraction: [3, 1],
    embedding: [4, 1], chroma: [5, 1], database: [3, 2], graph: [4, 2],
  },
  query: {
    frontend: [0, 1], api: [1, 1], auth: [2, 1], orchestration: [3, 1],
    embedding: [3, 0], dense: [4, 0], chroma: [5, 0],
    bm25: [4, 1], rrf: [5, 1], answer: [6, 1], llm: [7, 1],
    graph: [4, 2], database: [5, 2],
  },
};

const W = 120;
const H = 60;
const COL = 152;
const ROW = 96;
const PAD = 14;

const FILL: Record<Tone, string> = {
  good: "fill-good-soft stroke-good", warn: "fill-warn-soft stroke-warn", bad: "fill-bad-soft stroke-bad",
  neutral: "fill-surface stroke-border-strong", info: "fill-info-soft stroke-info",
};
const DOT: Record<Tone, string> = { good: "fill-good", warn: "fill-warn", bad: "fill-bad", neutral: "fill-neutral", info: "fill-info" };

interface Box { x: number; y: number; col: number; row: number }

function anchor(b: Box, side: "l" | "r" | "t" | "b"): [number, number] {
  return side === "l" ? [b.x, b.y + H / 2] : side === "r" ? [b.x + W, b.y + H / 2]
    : side === "t" ? [b.x + W / 2, b.y] : [b.x + W / 2, b.y + H];
}

/** A path between two boxes, leaving and entering on the facing sides. Edges between neighbouring
 *  columns are smooth curves; edges that skip columns use elbow routing along the gap between rows
 *  (as Mermaid does), so they never cross the boxes in between. */
function route(a: Box, b: Box): { d: string; mid: [number, number] } {
  const dc = b.col - a.col;
  const dr = b.row - a.row;
  if (dc === 0) {
    const [x1, y1] = anchor(a, dr > 0 ? "b" : "t");
    const [x2, y2] = anchor(b, dr > 0 ? "t" : "b");
    return { d: `M${x1},${y1} L${x2},${y2}`, mid: [(x1 + x2) / 2, (y1 + y2) / 2] };
  }
  const [x1, y1] = anchor(a, dc > 0 ? "r" : "l");
  const [x2, y2] = anchor(b, dc > 0 ? "l" : "r");
  if (Math.abs(dc) > 1) {
    const gap = (ROW - H) / 2;
    // The horizontal run sits in the row gap: below the source row (same row or going down), else
    // above it; offset by direction so two runs in the same gap do not coincide.
    const gy = dr < 0 ? a.y - gap - 5 : a.y + H + gap + (dr === 0 ? 5 : -5);
    const s = Math.sign(dc);
    const g1 = x1 + s * (COL - W) / 2;
    const g2 = x2 - s * (COL - W) / 2;
    const r = 6;
    const v1 = Math.sign(gy - y1);
    const v2 = Math.sign(y2 - gy);
    const d = `M${x1},${y1} H${g1 - s * r} Q${g1},${y1} ${g1},${y1 + v1 * r} V${gy - v1 * r} Q${g1},${gy} ${g1 + s * r},${gy}` +
      ` H${g2 - s * r} Q${g2},${gy} ${g2},${gy + v2 * r} V${y2 - v2 * r} Q${g2},${y2} ${g2 + s * r},${y2} H${x2}`;
    return { d, mid: [(g1 + g2) / 2, gy] };
  }
  const k = Math.max(36, Math.abs(x2 - x1) / 2);
  const c1 = x1 + Math.sign(dc) * k;
  const c2 = x2 - Math.sign(dc) * k;
  return { d: `M${x1},${y1} C${c1},${y1} ${c2},${y2} ${x2},${y2}`, mid: [(x1 + x2) / 2, (y1 + y2) / 2] };
}

export function TopologyDiagram({
  pipeline, nodes, edges, selected, onSelect, windowHours,
}: {
  pipeline: Pipeline;
  nodes: TopologyNode[];
  edges: TopologyEdge[];
  selected: string | null;
  onSelect: (id: string) => void;
  windowHours: number;
}) {
  const layout = LAYOUT[pipeline];
  const byId = React.useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes]);
  const shown = nodes.filter((n) => n.pipelines.includes(pipeline) && layout[n.id]);
  const boxes = new Map<string, Box>(shown.map((n) => {
    const [col, row] = layout[n.id];
    return [n.id, { x: PAD + col * COL, y: PAD + row * ROW, col, row }];
  }));
  const cols = Math.max(...shown.map((n) => layout[n.id][0])) + 1;
  const rows = Math.max(...shown.map((n) => layout[n.id][1])) + 1;
  const width = PAD * 2 + (cols - 1) * COL + W;
  const height = PAD * 2 + (rows - 1) * ROW + H + 24;
  const mine = edges.filter((e) => e.pipeline === pipeline && boxes.has(e.source) && boxes.has(e.target));
  const markerId = `arrow-${pipeline}`;

  return (
    <div className="-mx-1 overflow-x-auto px-1 pb-1 scrollbar-thin">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        style={{ minWidth: Math.min(width, 720), width: "100%", maxWidth: width }}
        className="block h-auto select-none"
        role="group"
        aria-label={`${pipeline === "ingestion" ? "Ingestion" : "Query"} pipeline topology`}
      >
        <defs>
          {(["muted", "bad", "faint"] as const).map((v) => (
            <marker key={v} id={`${markerId}-${v}`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M0,0 L10,5 L0,10 z" className={v === "bad" ? "fill-bad" : v === "faint" ? "fill-border-strong" : "fill-ink-muted"} />
            </marker>
          ))}
        </defs>

        {mine.map((e) => {
          const a = boxes.get(e.source)!;
          const b = boxes.get(e.target)!;
          const { d, mid } = route(a, b);
          const failed = byId.get(e.source)?.status === "down" || byId.get(e.target)?.status === "down";
          const focus = selected !== null && (e.source === selected || e.target === selected);
          const dim = selected !== null && !focus;
          const variant = !e.enabled ? "faint" : failed ? "bad" : "muted";
          const title = `${byId.get(e.source)?.label} → ${byId.get(e.target)?.label}: ${e.label}` +
            (e.enabled ? ` · ${e.traffic} in ${windowHours} h` : ` · not in use${e.note ? ` (${e.note})` : ""}`);
          return (
            <g key={e.id} data-edge={e.id} data-enabled={e.enabled} className={cn("transition-opacity", dim && "opacity-30")}>
              <title>{title}</title>
              <path
                d={d}
                fill="none"
                markerEnd={`url(#${markerId}-${variant})`}
                strokeWidth={focus ? 2 : 1.4}
                strokeDasharray={!e.enabled ? "4 4" : e.traffic > 0 ? "6 4" : undefined}
                className={cn(
                  !e.enabled ? "stroke-border-strong" : failed ? "stroke-bad" : focus ? "stroke-ink-secondary" : "stroke-ink-muted",
                  e.enabled && e.traffic > 0 && "topology-flow",
                )}
              />
              {e.enabled && e.traffic > 0 && (
                <g aria-hidden>
                  <rect x={mid[0] - pill(e.traffic) / 2} y={mid[1] - 7} width={pill(e.traffic)} height={14} rx={7}
                    className={cn("stroke-[1px]", failed ? "fill-bad-soft stroke-bad/40" : "fill-surface stroke-border-strong")} />
                  <text x={mid[0]} y={mid[1] + 3.5} textAnchor="middle" className={cn("text-[9.5px] font-medium tabular", failed ? "fill-bad-ink" : "fill-ink-secondary")}>
                    {compact(e.traffic)}
                  </text>
                </g>
              )}
            </g>
          );
        })}

        {shown.map((n) => {
          const b = boxes.get(n.id)!;
          const meta = HEALTH[n.status];
          const isSel = selected === n.id;
          return (
            <g
              key={n.id}
              data-node={n.id}
              data-status={n.status}
              role="button"
              tabIndex={0}
              aria-pressed={isSel}
              aria-label={`${n.label}: ${meta.label}. ${n.summary}`}
              onClick={() => onSelect(n.id)}
              onKeyDown={(ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelect(n.id); } }}
              className="cursor-pointer outline-none [&:focus-visible>rect.node]:stroke-brand [&:focus-visible>rect.node]:stroke-[2.5px]"
            >
              <title>{`${n.label} · ${meta.label}\n${n.summary}`}</title>
              {n.status === "down" && (
                <rect x={b.x - 4} y={b.y - 4} width={W + 8} height={H + 8} rx={13} className="topology-alarm fill-none stroke-bad" strokeWidth={2} />
              )}
              {isSel && <rect x={b.x - 5} y={b.y - 5} width={W + 10} height={H + 10} rx={14} className="fill-none stroke-brand" strokeWidth={2} />}
              <rect
                className={cn("node", FILL[meta.tone])}
                x={b.x} y={b.y} width={W} height={H} rx={10}
                strokeWidth={n.status === "down" ? 2 : 1.25}
                strokeDasharray={n.status === "inactive" ? "5 4" : undefined}
              />
              <circle cx={b.x + 12} cy={b.y + 15} r={4} className={DOT[meta.tone]} />
              <text className="fill-ink text-[11.5px] font-semibold">
                {wrap(n.label, 14).map((line, i) => <tspan key={i} x={b.x + 22} y={b.y + 19 + i * 13.5}>{line}</tspan>)}
              </text>
              <text x={b.x + 10} y={b.y + H - 8} className={cn("text-[10px]", n.status === "down" ? "fill-bad-ink font-semibold" : "fill-ink-muted")}>
                {meta.label === "Inactive (optional)" ? "Inactive · optional" : meta.label}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

/** Up to two lines of at most ``n`` characters, breaking between words. */
function wrap(label: string, n: number): string[] {
  const lines: string[] = [];
  for (const word of label.split(" ")) {
    const last = lines[lines.length - 1];
    if (last !== undefined && (last + " " + word).length <= n) lines[lines.length - 1] = `${last} ${word}`;
    else lines.push(word);
  }
  if (lines.length <= 2) return lines;
  const second = lines.slice(1).join(" ");
  return [lines[0], second.length > n ? `${second.slice(0, n - 1)}…` : second];
}

function compact(n: number) {
  return n >= 1000 ? `${Math.round(n / 100) / 10}k` : String(n);
}

function pill(n: number) {
  return 10 + compact(n).length * 6;
}
