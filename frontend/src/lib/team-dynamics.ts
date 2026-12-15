// Types and pure helpers for the realistic-dynamics payloads
// (WebSocket `dynamics`, report `dynamics` and `realism`).

export type Stance = "ally" | "cooperative" | "guarded" | "strained" | "rival";

export interface RelationshipEdgeView {
  from: string;
  to: string;
  trust: number;
  respect: number;
  tension: number;
  alignment: number;
  stance: Stance;
  interactions: number;
  last: string | null;
}

export interface CohesionView {
  index: number | null;
  polarization: number | null;
  alliances: { a: string; b: string; score: number }[];
  rivalries: { a: string; b: string; tension: number }[];
}

export interface InitiativeView {
  summary: string;
  proposer: string;
  round_decided: number;
  labels: string[] | null;
  status: "executing" | "delivered" | "failed";
  progress: number;
  commitment: number;
  feasibility: number;
  feasibility_notes: string[] | null;
  late: boolean;
  last_progress_delta: number;
  progress_history: { round: number; progress: number }[];
}

export interface CauseView {
  round: number;
  type: string;
  label: string;
  cause: string;
  target: string;
  deltas: Record<string, number>;
}

export interface TeamDynamics {
  mode: "realistic";
  relationships: { cohesion: CohesionView; edges: RelationshipEdgeView[] } | null;
  initiative: InitiativeView | null;
  plans: { summary: string; status: string; progress: number; round_decided: number }[];
  decisionHistory: Record<string, unknown>[];
  recentCauses: CauseView[];
}

export interface RealismDimension {
  key: string;
  label: string;
  score: number | null;
  value: unknown;
  detail: string;
  samples: number;
  sufficient: boolean;
}

export interface RealismScorecard {
  version: number;
  overall: number | null;
  grade: string;
  coverage: number;
  dimensions: RealismDimension[];
  length_controls: {
    public_messages: number;
    avg_words_per_message: number;
    note: string;
  };
}

const DELTA_LABELS: Record<string, string> = {
  morale: "Morale",
  stress: "Stress",
  loyalty: "Loyalty",
  productivity: "Output",
  budget_remaining: "Budget",
  customer_satisfaction: "Customers",
  company_reputation: "Reputation",
  team_capacity: "Capacity",
  technical_debt: "Tech debt",
  deadline_weeks_left: "Deadline",
};

const BAD_WHEN_UP = new Set(["stress", "technical_debt"]);

export function stanceTone(stance: Stance): "positive" | "negative" | "neutral" {
  if (stance === "ally" || stance === "cooperative") return "positive";
  if (stance === "strained" || stance === "rival") return "negative";
  return "neutral";
}

export function deltaTone(key: string, value: number): "positive" | "negative" | "neutral" {
  if (!value) return "neutral";
  const improving = BAD_WHEN_UP.has(key) ? value < 0 : value > 0;
  return improving ? "positive" : "negative";
}

export function formatDeltas(deltas: Record<string, number>, limit = 3): string {
  return Object.entries(deltas)
    .filter(([, value]) => value)
    .sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
    .slice(0, limit)
    .map(([key, value]) => `${DELTA_LABELS[key] ?? key} ${value > 0 ? "+" : ""}${value}`)
    .join(" · ");
}

/** Most emotionally charged relationships first (strong allies and rivals). */
export function strongestTies(
  edges: RelationshipEdgeView[],
  limit = 4,
  agentId?: string,
): RelationshipEdgeView[] {
  return edges
    .filter((edge) => !agentId || edge.from === agentId)
    .slice()
    .sort((a, b) => {
      const charge = (edge: RelationshipEdgeView) =>
        Math.abs(edge.alignment - 55) + edge.tension * 0.3 + Math.min(edge.interactions, 10) * 0.2;
      return charge(b) - charge(a) || a.from.localeCompare(b.from) || a.to.localeCompare(b.to);
    })
    .slice(0, limit);
}

export function scoreTone(score: number | null): "high" | "mid" | "low" | "na" {
  if (score === null || Number.isNaN(score)) return "na";
  if (score >= 70) return "high";
  if (score >= 45) return "mid";
  return "low";
}

export function planStatusLabel(initiative: InitiativeView): string {
  if (initiative.status === "delivered") return "Delivered";
  if (initiative.status === "failed") return "Failed — decision reopened";
  return initiative.late ? "Executing · late" : "Executing";
}

export function percent(value: number | null | undefined): number {
  if (value === null || value === undefined || Number.isNaN(value)) return 0;
  return Math.round(value <= 1 ? value * 100 : value);
}
