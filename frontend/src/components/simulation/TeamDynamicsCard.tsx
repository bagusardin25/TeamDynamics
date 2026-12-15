"use client";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";
import { GitBranch, Handshake, Swords, Hammer, History } from "lucide-react";
import type { Agent } from "@/app/simulation/types";
import {
  formatDeltas,
  percent,
  planStatusLabel,
  stanceTone,
  strongestTies,
  type TeamDynamics,
} from "@/lib/team-dynamics";

const TONE_CLASS = {
  positive: "text-emerald-400 border-emerald-500/20 bg-emerald-500/10",
  negative: "text-rose-400 border-rose-500/20 bg-rose-500/10",
  neutral: "text-muted-foreground border-border/40 bg-secondary/30",
} as const;

function shortName(fullName: string | undefined): string {
  if (!fullName) return "Someone";
  return fullName.replace(/\s*\(.*\)$/, "").split(" ")[0];
}

export function TeamDynamicsCard({ dynamics, agents }: { dynamics: TeamDynamics | null; agents: Agent[] }) {
  if (!dynamics) return null;
  const names = new Map(agents.map((agent) => [agent.id, agent.name]));
  const relationships = dynamics.relationships;
  const ties = relationships ? strongestTies(relationships.edges, 4) : [];
  const initiative = dynamics.initiative;
  const causes = dynamics.recentCauses.slice(-3).reverse();

  return (
    <Card className="bg-background/40 border-border/50 shadow-sm" aria-label="Team dynamics">
      <CardHeader className="py-3 px-4 border-b border-border/20 bg-secondary/20">
        <CardTitle className="text-xs font-bold text-muted-foreground uppercase tracking-widest flex items-center gap-1.5">
          <GitBranch className="h-3.5 w-3.5" aria-hidden="true" /> Team Dynamics
        </CardTitle>
      </CardHeader>
      <CardContent className="p-4 space-y-4 text-xs">
        {initiative && (
          <section className="space-y-1.5" aria-label="Plan in execution">
            <div className="flex items-center justify-between gap-2">
              <span className="text-muted-foreground flex items-center gap-1">
                <Hammer className="w-3 h-3" aria-hidden="true" /> Plan
              </span>
              <Badge
                variant="outline"
                className={`text-[10px] ${
                  initiative.status === "delivered"
                    ? TONE_CLASS.positive
                    : initiative.status === "failed" || initiative.late
                      ? TONE_CLASS.negative
                      : TONE_CLASS.neutral
                }`}
              >
                {planStatusLabel(initiative)}
              </Badge>
            </div>
            <p className="leading-relaxed line-clamp-3" title={initiative.summary}>{initiative.summary}</p>
            <div className="flex items-center gap-2">
              <Progress value={percent(initiative.progress)} className="h-1.5 flex-1" />
              <span className="font-mono text-[10px]">{percent(initiative.progress)}%</span>
            </div>
            <p className="text-[10px] text-muted-foreground">
              Buy-in {percent(initiative.commitment)}% · Feasibility {percent(initiative.feasibility)}%
              {initiative.last_progress_delta ? ` · +${Math.round(initiative.last_progress_delta)}% last week` : ""}
            </p>
            {initiative.feasibility_notes && initiative.feasibility_notes.length > 0 && (
              <p className="text-[10px] text-amber-400">{initiative.feasibility_notes[0]}</p>
            )}
          </section>
        )}

        {relationships && (
          <section className="space-y-2" aria-label="Relationships">
            <div className="flex items-center justify-between">
              <span className="text-muted-foreground">Relational cohesion</span>
              <span className="font-semibold">
                {relationships.cohesion.index ?? "—"}
                <span className="text-muted-foreground font-normal">/100</span>
              </span>
            </div>
            <ul className="space-y-1.5">
              {ties.map((tie) => {
                const tone = stanceTone(tie.stance);
                const Icon = tone === "negative" ? Swords : Handshake;
                return (
                  <li key={`${tie.from}-${tie.to}`} className="space-y-0.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="flex items-center gap-1 min-w-0">
                        <Icon className={`w-3 h-3 shrink-0 ${tone === "negative" ? "text-rose-400" : "text-emerald-400"}`} aria-hidden="true" />
                        <span className="truncate">
                          {shortName(names.get(tie.from))} → {shortName(names.get(tie.to))}
                        </span>
                      </span>
                      <Badge variant="outline" className={`text-[10px] capitalize ${TONE_CLASS[tone]}`}>
                        {tie.stance}
                      </Badge>
                    </div>
                    <p className="text-[10px] text-muted-foreground">
                      Trust {tie.trust} · Respect {tie.respect} · Tension {tie.tension}
                    </p>
                    {tie.last && <p className="text-[10px] text-muted-foreground/80 italic line-clamp-2">{tie.last}</p>}
                  </li>
                );
              })}
            </ul>
          </section>
        )}

        {causes.length > 0 && (
          <section className="space-y-1.5 border-t border-border/20 pt-3" aria-label="Why things changed">
            <span className="text-muted-foreground flex items-center gap-1">
              <History className="w-3 h-3" aria-hidden="true" /> Why it changed
            </span>
            <ul className="space-y-1">
              {causes.map((cause, index) => (
                <li key={`${cause.round}-${cause.type}-${index}`} className="text-[10px] leading-snug">
                  <span className="font-medium">{cause.target}</span>{" "}
                  <span className="text-muted-foreground">{formatDeltas(cause.deltas)}</span>
                  <span className="block text-muted-foreground/80">{cause.label}: {cause.cause}</span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </CardContent>
    </Card>
  );
}
