"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { getOperations, human, minuteLabel, timeIST, utcAt, valueText,
  type Allocation, type Cost, type Envelope, type Methods, type Recovery, type Unit } from "./operations-api";
import { Constraints, CoreState, Limits, Loading, Notice, Provenance, Section, Status } from "./shared";

/** Experimental network recovery (holds and swaps) and the helpers shared with Plan cuts. */
export function RecoveryView({ day, station, minute, methods }: { day: string; station: string; minute: number; methods?: Methods }) {
  const [start, setStart] = useState(minute);
  const [end, setEnd] = useState(1440);
  const run = useMutation({ mutationFn: () => getOperations<Recovery>("recovery", undefined, {
    day, as_of_utc: utcAt(day, minute), station, start_minute: start, end_minute: end }) });
  const valid = Boolean(station) && start >= minute && end > start && end <= 1440;
  return <Section title="Recovery options (experimental)" hint="Evaluates a bounded set of holds and swaps against doing nothing. Options are kept only if they beat doing nothing on fresh simulations, including with heavier and lighter delay tails.">
    {!methods?.recommend_recovery && <Notice title="Experimental recovery unavailable">The engine has not exposed this calculation in the current session.</Notice>}
    {!station && <p className="ops-muted">Choose a station in the context bar first.</p>}
    <div className="ops-form-grid">
      <label>Window start (IST)<input type="time" value={minuteLabel(start)} onChange={(e) => { run.reset(); setStart(fromTime(e.target.value)); }}/></label>
      <label>Window end (IST)<input type="time" value={minuteLabel(end === 1440 ? 1439 : end)} onChange={(e) => { run.reset(); const m = fromTime(e.target.value); setEnd(m >= 1439 ? 1440 : m); }}/></label>
    </div>
    {!valid && station && <Notice title="Check the window" tone="danger">The window must start at or after the decision time and end by 24:00.</Notice>}
    <div className="ops-actions"><button type="button" className="ops-button ops-button-primary" disabled={!methods?.recommend_recovery || !valid || run.isPending}
      onClick={() => run.mutate()}>Evaluate recovery options</button>{run.isPending && <Loading>Searching and stress-testing options</Loading>}</div>
    {run.error && <Notice title="Recovery evaluation unavailable" tone="danger">{run.error.message}</Notice>}
    {run.data && <RecoveryResults response={run.data}/>}
  </Section>;
}

const fromTime = (time: string) => {
  const [hours, minutes] = time.split(":").map(Number);
  return hours * 60 + minutes;
};

export function flightLabel(id: string, context: Envelope<Allocation>["context"]) {
  const flight = context?.flights?.[id];
  return flight ? `${flight.flight_number} · ${flight.origin} → ${flight.destination} · ${timeIST(flight.std_utc)} IST` : id;
}

const objectiveUnits = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 6 });

export function unitBasis(unit: Unit) {
  if (!unit.pairing) return human(unit.direction);
  if (unit.pairing.endsWith("same_tail=true")) return "Schedule pair · same aircraft in snapshot";
  if (unit.pairing.endsWith("same_tail=false")) return "Schedule pair · different aircraft in snapshot";
  return "Scheduled out-and-back pair · aircraft match unknown";
}

export function Objective({ cost, missingBookingData = false }: { cost: Cost; missingBookingData?: boolean }) {
  const cancellation = cost.interpretation_id === "o1_cancel_family_v1";
  return <div><dl className="ops-facts">
    <dt>Objective</dt><dd className="ops-mono">{objectiveUnits.format(cost.value)} solver units</dd>
    <dt>Interpretation</dt><dd>{cancellation ? "Configured cancellation costs" : human(cost.interpretation_id)}</dd>
    {cost.recomputed_value != null && <><dt>Independently recomputed</dt><dd className="ops-mono">{objectiveUnits.format(cost.recomputed_value)}</dd></>}
  </dl>
  {cancellation ? <p>Route frequency and the cancellations already visible at cutoff determine the route adjustment.</p>
    : cost.explanation && <p>{cost.explanation}</p>}
  {cost.components.length > 0 && <table className="ops-table"><thead><tr><th scope="col">Term</th><th scope="col">Value</th><th scope="col">Basis</th></tr></thead>
    <tbody>{cost.components.map((item, i) => {
      const loadAdjustment = item.label === "fully-booked cancellation x load factor";
      const unavailable = missingBookingData && loadAdjustment;
      return <tr key={`${item.term_id}-${i}`}><td>{loadAdjustment ? "Passenger load adjustment" : item.label}</td><td className="ops-mono">{unavailable ? "—" : valueText(item.value)}</td><td>{unavailable ? "No booking data at cutoff. Term omitted." : human(item.semantic_status)}</td></tr>;
    })}</tbody></table>}</div>;
}

function RecoveryResults({ response }: { response: Envelope<Recovery> }) {
  const search = response.data.search;
  const rejected = search?.candidates_rejected ?? {};
  const diagnostics = response.data.abstention?.details?.finalists_not_beyond_noise ?? [];
  return <div className="ops-result" aria-live="polite"><CoreState core={response.data}/>
    <p className="ops-muted">Kept experimental plans must beat the comparison on fresh hold-out draws with both an inflated and a deflated severe-delay tail.</p>
    {search && <details className="ops-details" open={response.data.status === "ABSTAIN"}>
      <summary>Search and verification evidence</summary>
      <p>{valueText(search.evaluations_completed)} evaluations · {valueText(search.wall_ms / 1000)} s{search.timed_out ? " · time budget reached" : ""}</p>
      <Limits items={Object.entries(rejected).map(([reason, count]) => `${human(reason.replace(/^PLAN:/, ""))} · ${valueText(count)}`)}/>
      <Limits items={diagnostics.flatMap((entry, index) => entry.tail_stress_failed ? [
        `Finalist ${index + 1} failed the ${human(entry.tail_stress_failed)} tail test. Inflated objective improvement ${valueText(entry.tail_inflated_improvement)}. Deflated objective improvement ${valueText(entry.tail_deflated_improvement)} solver units.`,
      ] : [])}/>
    </details>}
    <Limits items={(response.data.abstention?.missing_capabilities ?? []).map((cap) => `Missing capability · ${human(cap)}`)}/>
    {response.data.plans.slice(0, 3).map((plan, index) => <details className="ops-details" open={index === 0} key={plan.rank}>
      <summary>{`Experimental option ${index + 1} · ${valueText(plan.objective.value)} solver units`}</summary>
      <p>{plan.explanation}</p><p>Do-nothing hold-out objective {valueText(plan.baseline_objective.value)} solver units.</p>
      <Objective cost={plan.objective}/>
      <ul className="ops-action-list">{plan.actions.map((action, i) => <li key={i}>
        <strong>{human(action.action_type)} {action.hold_minutes != null && `· ${action.hold_minutes} min`}</strong>
        {action.leg_ids.map((leg) => <small key={leg}>{flightLabel(leg, response.context)}</small>)}<small>{action.rationale}</small>
      </li>)}</ul>
      <Status tone="positive">Verified within supported constraints</Status>
      <p className="ops-muted">Operational certification and dispatch authority are unavailable.</p>
      <ul className="ops-limits">{plan.verification.checks.map((check) =>
        <li key={check.check_id}>{human(check.check_id)} · {check.passed ? "passed" : "failed"} {check.detail}</li>)}</ul>
      <Limits items={plan.verification.unknown_constraints.map((constraint) => `Unknown constraint · ${human(constraint)}`)}/>
      <Constraints items={plan.constraints}/>
    </details>)}
    <Provenance response={response}/>
  </div>;
}
