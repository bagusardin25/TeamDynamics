"use client";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { Handshake, Swords, Hammer, Ruler } from "lucide-react";
import {
  percent,
  planStatusLabel,
  scoreTone,
  type RealismScorecard,
  type TeamDynamics,
} from "@/lib/team-dynamics";

const SCORE_CLASS = {
  high: "text-emerald-400",
  mid: "text-amber-400",
  low: "text-rose-400",
  na: "text-muted-foreground",
} as const;

export function TeamDynamicsSummary({ dynamics }: { dynamics: TeamDynamics }) {
  const cohesion = dynamics.relationships?.cohesion;
  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
      <Card className="bg-card/40 border-border/50">
        <CardContent className="pt-6 space-y-4">
          <div className="flex items-baseline justify-between">
            <span className="text-sm text-muted-foreground">Relational cohesion</span>
            <span className="text-2xl font-bold">
              {cohesion?.index ?? "—"}
              <span className="text-sm text-muted-foreground font-normal">/100</span>
            </span>
          </div>
          {cohesion && cohesion.alliances.length > 0 && (
            <div className="space-y-1.5">
              <p className="text-xs uppercase tracking-wider text-muted-foreground flex items-center gap-1.5">
                <Handshake className="w-3.5 h-3.5 text-emerald-400" aria-hidden="true" /> Alliances formed
              </p>
              {cohesion.alliances.map((pair) => (
                <p key={`${pair.a}-${pair.b}`} className="text-sm">
                  {pair.a} &amp; {pair.b} <span className="text-muted-foreground">· alignment {pair.score}</span>
                </p>
              ))}
            </div>
          )}
          {cohesion && cohesion.rivalries.length > 0 && (
            <div className="space-y-1.5">
              <p className="text-xs uppercase tracking-wider text-muted-foreground flex items-center gap-1.5">
                <Swords className="w-3.5 h-3.5 text-rose-400" aria-hidden="true" /> Fault lines
              </p>
              {cohesion.rivalries.map((pair) => (
                <p key={`${pair.a}-${pair.b}`} className="text-sm">
                  {pair.a} vs {pair.b} <span className="text-muted-foreground">· tension {pair.tension}</span>
                </p>
              ))}
            </div>
          )}
          {cohesion && !cohesion.alliances.length && !cohesion.rivalries.length && (
            <p className="text-sm text-muted-foreground">No strong alliances or rivalries emerged.</p>
          )}
        </CardContent>
      </Card>

      <Card className="bg-card/40 border-border/50">
        <CardContent className="pt-6 space-y-4">
          <p className="text-xs uppercase tracking-wider text-muted-foreground flex items-center gap-1.5">
            <Hammer className="w-3.5 h-3.5" aria-hidden="true" /> Decisions and what they did
          </p>
          {dynamics.plans.length === 0 && (
            <p className="text-sm text-muted-foreground">
              No proposal earned enough genuine backing to become a plan.
            </p>
          )}
          {dynamics.plans.map((plan, index) => {
            const isLatest = index === dynamics.plans.length - 1 && dynamics.initiative;
            return (
              <div key={`${plan.round_decided}-${index}`} className="space-y-1.5">
                <div className="flex items-start justify-between gap-3">
                  <p className="text-sm leading-relaxed">{plan.summary}</p>
                  <Badge variant="outline" className="shrink-0 text-[10px] capitalize">{plan.status}</Badge>
                </div>
                <div className="flex items-center gap-2">
                  <Progress value={percent(plan.progress)} className="h-1.5 flex-1" />
                  <span className="text-xs font-mono">{percent(plan.progress)}%</span>
                </div>
                {isLatest && dynamics.initiative && (
                  <p className="text-xs text-muted-foreground">
                    Decided week {plan.round_decided} · {planStatusLabel(dynamics.initiative)} · buy-in{" "}
                    {percent(dynamics.initiative.commitment)}% · feasibility {percent(dynamics.initiative.feasibility)}%
                  </p>
                )}
              </div>
            );
          })}
        </CardContent>
      </Card>
    </div>
  );
}

export function RealismScorecardView({ scorecard }: { scorecard: RealismScorecard }) {
  const tone = scoreTone(scorecard.overall);
  return (
    <Card className="bg-card/40 border-border/50">
      <CardContent className="pt-6 space-y-5">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs uppercase tracking-wider text-muted-foreground flex items-center gap-1.5">
              <Ruler className="w-3.5 h-3.5" aria-hidden="true" /> Realism index
            </p>
            <p className={`text-4xl font-bold ${SCORE_CLASS[tone]}`}>
              {scorecard.overall ?? "—"}
              <span className="text-base text-muted-foreground font-normal"> / 100 · grade {scorecard.grade}</span>
            </p>
          </div>
          <p className="text-xs text-muted-foreground max-w-sm">
            Measured from what actually happened, not how much was said:{" "}
            {scorecard.length_controls.public_messages} messages averaging{" "}
            {scorecard.length_controls.avg_words_per_message} words. {scorecard.length_controls.note}
          </p>
        </div>
        <ul className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {scorecard.dimensions.map((dimension) => {
            const dimensionTone = scoreTone(dimension.score);
            return (
              <li key={dimension.key} className="rounded-lg border border-border/40 p-3 space-y-1.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-medium">{dimension.label}</span>
                  <span className={`text-sm font-mono ${SCORE_CLASS[dimensionTone]}`}>
                    {dimension.sufficient ? dimension.score : "n/a"}
                  </span>
                </div>
                {dimension.sufficient && dimension.score !== null && (
                  <Progress value={dimension.score} className="h-1" />
                )}
                <p className="text-xs text-muted-foreground leading-relaxed">{dimension.detail}</p>
              </li>
            );
          })}
        </ul>
      </CardContent>
    </Card>
  );
}
