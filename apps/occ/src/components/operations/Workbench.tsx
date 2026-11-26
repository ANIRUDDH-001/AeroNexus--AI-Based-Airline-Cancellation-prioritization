import { useMutation } from "@tanstack/react-query";
import { ArrowRight, Calculator, ShieldCheck } from "lucide-react";
import { useState, type FormEvent } from "react";
import { dayQuery, getOperations, human, minuteLabel, timeIST, useOperations, utcAt, valueText,
  type Allocation, type AllocationInput, type Cost, type Envelope, type EventRecord, type Impact,
  type Methods, type Overview, type Plan, type RankingMode, type Recovery, type Replay, type Unit } from "./operations-api";
import { Constraints, CoreState, Limits, Loading, Notice, Provenance, Section, Status } from "./shared";

type Props = {
  day: string; minute: number; station: string; setStation: (station: string) => void;
  events: EventRecord[]; eventId: string; chooseEvent: (event: EventRecord) => void;
  overview?: Overview; methods?: Methods; openReplay: () => void;
};

export function Workbench(props: Props) {
  const { day, minute, station, setStation, events, eventId, chooseEvent, overview, methods, openReplay } = props;
  const replay = useOperations<Replay>(day && station ? dayQuery("replay", day, { as_of_utc: utcAt(day, minute), station, limit: 5 }) : null);
  const status = replay.data?.data.counts;
  return <>
    <div className="ops-workspace">
      <Section title="Disruption scope" hint="Choose an event and the station where intervention is required.">
        <div className="ops-fields">
          <label>Historical disruption<select value={eventId} onChange={(e) => {
            const event = events.find((item) => item.id === e.target.value);
            if (event) chooseEvent(event);
          }}>
            <option value="" disabled={Boolean(eventId)}>Selected operating day</option>
            {events.map((event) => <option key={event.id} value={event.id}>{event.id} · {event.start} to {event.end}</option>)}
          </select></label>
          <label>Station<select value={station} onChange={(e) => setStation(e.target.value)}>
            <option value="">Select a station</option>
            {overview?.stations.map((code) => <option key={code}>{code}</option>)}
          </select></label>
        </div>
        <dl className="ops-facts ops-context"><dt>Current operating day</dt><dd>{day || "—"}</dd>
          <dt>Decision time</dt><dd className="ops-mono">{minuteLabel(minute)} IST</dd>
          <dt>State basis</dt><dd>Historical reconstruction</dd>
        </dl>
      </Section>
      <Section title="Operational state" hint="Flights at the selected station as of the decision time."
        actions={<button type="button" className="ops-button ops-button-quiet" onClick={openReplay}>Open replay <ArrowRight size={16}/></button>}>
        {replay.isFetching && <Loading>Reconstructing station state</Loading>}
        {replay.error && <Notice title="State unavailable" tone="danger">{replay.error.message}</Notice>}
        {!station && <p className="ops-muted">Select a station to inspect its decision-time state.</p>}
        {status && <>
          <div className="ops-inline-metrics">{["SCHEDULED", "DEPARTED", "ARRIVED", "CANCELLED"].map((key) =>
            <div key={key}><small>{human(key)}</small><strong>{valueText(status[key] ?? 0)}</strong></div>)}</div>
          <p className="ops-muted">Historical cancellations enter this view at scheduled departure.</p>
        </>}
      </Section>
    </div>
    <Planner key={`${day}/${station}/${minute}`} day={day} station={station} minute={minute} methods={methods} />
  </>;
}

type Restriction = "eligible" | "required" | "excluded";
type PlannerMode = "allocation" | "recovery";
type Submission = { mode: PlannerMode; input: AllocationInput };

function Planner({ day, station, minute, methods }: Pick<Props, "day" | "station" | "minute" | "methods">) {
  const [mode, setMode] = useState<PlannerMode>("allocation");
  const [start, setStart] = useState(minute);
  const [end, setEnd] = useState(1440);
  const [target, setTarget] = useState(3);
  const [unitType, setUnitType] = useState<"CYCLE" | "LEG">("CYCLE");
  const [rankingMode, setRankingMode] = useState<RankingMode>("plans");
  const [tieBreak, setTieBreak] = useState<NonNullable<AllocationInput["tie_break"]>>("unit_id");
  const [restrictions, setRestrictions] = useState<Record<string, Restriction>>({});
  const [candidateList, setCandidateList] = useState<Unit[]>([]);
  const [candidateFlights, setCandidateFlights] = useState<Envelope<Allocation>["context"]>();
  const [candidatePage, setCandidatePage] = useState(0);
  const [limitTo, setLimitTo] = useState("");
  const mutation = useMutation({
    mutationFn: async ({ mode, input }: Submission) => {
      if (mode === "allocation") {
        return { mode, result: await getOperations<Allocation>("allocate", undefined, input) } as const;
      }
      const { day, as_of_utc, station, start_minute, end_minute } = input;
      return { mode, result: await getOperations<Recovery>("recovery", undefined, { day, as_of_utc, station, start_minute, end_minute }) } as const;
    },
    onSuccess: (result) => {
      if (result.mode === "allocation" && result.result.data.units.length) {
        setCandidateList(result.result.data.units);
        setCandidateFlights(result.result.context);
        setCandidatePage(0);
      }
    },
  });
  const [validation, setValidation] = useState("");
  const ready = mode === "allocation" ? methods?.allocate_cuts : methods?.recommend_recovery;
  const candidatePreview = useMutation({
    mutationFn: (input: AllocationInput) => getOperations<Allocation>("candidates", undefined, input),
    onSuccess: (result) => { setCandidateList(result.data.units); setCandidateFlights(result.context); setCandidatePage(0); },
  });
  const active = mutation.isPending || candidatePreview.isPending;
  const fields = (goal: number): AllocationInput => ({
    station, day, as_of_utc: utcAt(day, minute), cut_target: goal,
    start_minute: start, end_minute: end, unit_type: unitType,
    alternatives_mode: rankingMode, tie_break: tieBreak,
    mandatory_unit_ids: Object.keys(restrictions).filter((id) => restrictions[id] === "required"),
    excluded_unit_ids: Object.keys(restrictions).filter((id) => restrictions[id] === "excluded"),
    eligible_unit_ids: limitTo.trim() ? limitTo.trim().split(/\s+/) : null,
  });
  function invalidate(clearCandidates = false) {
    mutation.reset();
    setValidation("");
    if (clearCandidates) {
      candidatePreview.reset();
      setCandidateList([]);
      setCandidateFlights(undefined);
      setRestrictions({});
      setLimitTo("");
    }
  }
  function valid() {
    if (!day || !station || !Number.isInteger(start) || !Number.isInteger(end) || start < minute || end <= start || end > 1440) {
      setValidation("Select a station and a window after the decision time, ending within this operating day.");
      return false;
    }
    return true;
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!valid()) return;
    if (mode === "allocation" && (!Number.isInteger(target) || target < 0 || target > 3000)) {
      setValidation("Enter a whole-number cut target between 0 and 3,000.");
      return;
    }
    setValidation("");
    mutation.mutate({ mode, input: fields(target) });
  }
  const response = mutation.data;
  return <Section title="Candidate actions and optimization" hint="Specify the intervention. Review the objective, network impact and independent checks before choosing a plan.">
    <div className="ops-mode-switch" role="group" aria-label="Recovery mode">
      <button type="button" aria-pressed={mode === "allocation"} disabled={active} onClick={() => { invalidate(true); setMode("allocation"); }}>Controller-directed cuts</button>
      <button type="button" aria-pressed={mode === "recovery"} disabled={active} onClick={() => { invalidate(true); setMode("recovery"); }}>Experimental network recovery</button>
    </div>
    <p className="ops-muted">{mode === "allocation"
      ? "Allocate an additional cut target for the selected station and departure window. The objective uses unverified solver units."
      : "Evaluate a bounded set of experimental recovery actions against a do-nothing baseline within supported constraints."}</p>
    {!ready && <Notice title={mode === "allocation" ? "Allocation service unavailable" : "Experimental recovery unavailable"}>
      The shared core has not exposed this calculation in the current session. Historical state remains available for review.
    </Notice>}
    <form onSubmit={submit}>
      <fieldset disabled={active} className="ops-form-grid">
        <label>Window start (IST)<input type="time" required value={minuteLabel(start)} onChange={(e) => { invalidate(true); setStart(fromTime(e.target.value)); }} /></label>
        <label>Window end (IST)<input type="time" disabled={end === 1440} required={end !== 1440} value={minuteLabel(end === 1440 ? 1439 : end)}
          onChange={(e) => { invalidate(true); setEnd(fromTime(e.target.value)); }} />
          <span className="ops-check"><input type="checkbox" checked={end === 1440} onChange={(e) => { invalidate(true); setEnd(e.target.checked ? 1440 : 1439); }} /> End of day (24:00)</span>
        </label>
        {mode === "allocation" && <>
          <label>Cut target<input type="number" min={0} max={3000} step={1} required value={target} onChange={(e) => { invalidate(); setTarget(e.target.valueAsNumber); }} /></label>
          <label>Unit<select value={unitType} onChange={(e) => { invalidate(true); setUnitType(e.target.value as "CYCLE" | "LEG"); }}>
            <option value="CYCLE">Out-and-back cycle</option><option value="LEG">Individual flight leg</option>
          </select></label>
          <label>Rank alternatives by<select value={rankingMode} onChange={(e) => { invalidate(); setRankingMode(e.target.value as RankingMode); }}>
            <option value="plans">Distinct plans (default)</option><option value="values">Distinct objective values</option>
            <option value="allocations">Distinct cut-count allocations</option>
          </select></label>
          <label>Order equal-cost plans<select value={tieBreak} onChange={(e) => {
            invalidate(); setTieBreak(e.target.value as NonNullable<AllocationInput["tie_break"]>);
          }}>
            <option value="unit_id">Stable unit order</option><option value="latest_departure_first">Prefer later departures</option>
          </select></label>
        </>}
      </fieldset>
      {mode === "allocation" && <details className="ops-details">
        <summary>Eligibility, restrictions and cost settings</summary>
        <div className="ops-fields">
          <label>Limit eligibility to candidate IDs<input placeholder="All eligible candidates" value={limitTo} disabled={active} onChange={(e) => { invalidate(); setLimitTo(e.target.value); }} /></label>
          <label>Cost interpretation<input value="Cancellation family v1 · unverified units" readOnly /></label>
        </div>
        {candidateList.length > 0 && <>
          <div className="ops-table-scroll" role="region" tabIndex={0} aria-label="Candidate recovery actions">
            <table className="ops-table">
              <thead><tr><th scope="col">Candidate</th><th scope="col">Outstation</th><th scope="col">Basis</th><th scope="col">Restriction</th></tr></thead>
              <tbody>{candidateList.slice(candidatePage * 8, candidatePage * 8 + 8).map((unit) => <tr key={unit.unit_id}>
                <td>{unit.leg_ids.map((id) => <div className="ops-mono" key={id}>{flightLabel(id, candidateFlights)}</div>)}</td><td>{unit.outstation}</td><td>{unitBasis(unit)}{unit.load_factor_filled && <><br/>{candidateFlights?.load_factor_available === false ? "No booking data at cutoff" : "Uses estimated load"}</>}</td>
                <td><select aria-label={`Restriction for ${unit.leg_ids.map((id) => flightLabel(id, candidateFlights)).join(" and ")}`} disabled={active} value={restrictions[unit.unit_id] ?? "eligible"}
                  onChange={(e) => { invalidate(); setRestrictions({ ...restrictions, [unit.unit_id]: e.target.value as Restriction }); }}>
                  <option value="eligible">Eligible</option><option value="required">Require</option><option value="excluded">Exclude</option>
                </select></td>
              </tr>)}</tbody>
            </table>
          </div>
          <div className="ops-actions">
            <button type="button" className="ops-button" disabled={candidatePage === 0} onClick={() => setCandidatePage(candidatePage - 1)}>Previous candidates</button>
            <span>{candidatePage * 8 + 1}–{Math.min(candidateList.length, (candidatePage + 1) * 8)} of {candidateList.length}</span>
            <button type="button" className="ops-button" disabled={(candidatePage + 1) * 8 >= candidateList.length} onClick={() => setCandidatePage(candidatePage + 1)}>Next candidates</button>
          </div>
        </>}
      </details>}
      {validation && <Notice title="Check the intervention window" tone="danger">{validation}</Notice>}
      {mutation.error && <Notice title="Calculation unavailable" tone="danger">{mutation.error.message}</Notice>}
      {candidatePreview.error && <Notice title="Candidate preview unavailable" tone="danger">{candidatePreview.error.message}</Notice>}
      {candidatePreview.data && candidateList.length === 0 && <CoreState core={candidatePreview.data.data}/>}
      <div className="ops-actions">
        {mode === "allocation" && <button type="button" className="ops-button" disabled={!ready || !station || active}
          onClick={() => { if (valid()) candidatePreview.mutate({ ...fields(0), eligible_unit_ids: null, mandatory_unit_ids: [], excluded_unit_ids: [] }); }}>Load eligible candidates</button>}
        <button type="submit" className="ops-button ops-button-primary" disabled={!ready || !station || active}>
          <Calculator size={17} aria-hidden="true" />{mode === "allocation" ? "Optimize cut allocation" : "Evaluate recovery options"}
        </button>
        {active && <Loading>{candidatePreview.isPending ? "Loading candidates" : "Evaluating the selected intervention"}</Loading>}
      </div>
    </form>
    {response?.mode === "allocation" && mutation.variables &&
      <AllocationResults key={response.result.request_id} response={response.result} input={mutation.variables.input} canSimulate={Boolean(methods?.simulate)} />}
    {response?.mode === "recovery" && <RecoveryResults response={response.result} />}
  </Section>;
}

const fromTime = (time: string) => {
  const [hours, minutes] = time.split(":").map(Number);
  return hours * 60 + minutes;
};

function flightLabel(id: string, context: Envelope<Allocation>["context"]) {
  const flight = context?.flights?.[id];
  return flight ? `${flight.flight_number} · ${flight.origin} → ${flight.destination} · ${timeIST(flight.std_utc)} IST` : id;
}

const objectiveUnits = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 6 });

function unitBasis(unit: Unit) {
  if (!unit.pairing) return human(unit.direction);
  if (unit.pairing.endsWith("same_tail=true")) return "Schedule pair · same aircraft in snapshot";
  if (unit.pairing.endsWith("same_tail=false")) return "Schedule pair · different aircraft in snapshot";
  return "Scheduled out-and-back pair · aircraft match unknown";
}

function Objective({ cost, missingBookingData = false }: { cost: Cost; missingBookingData?: boolean }) {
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

const impactMetrics: Record<string, string> = {
  legs_total: "Legs in scope", legs_operated: "Modeled operated legs", cancelled_by_action: "Cancellations by plan",
  cancelled_snapshot: "Cancellations already known", total_dep_delay_min: "Total positive departure delay (min)",
  total_arr_delay_min: "Total positive arrival delay (min)", legs_dep_delay_gt15: "Departures over 15 min late",
  max_dep_delay_min: "Maximum departure delay (min)", policy_warnings: "Policy warnings", continuity_breaks: "Aircraft continuity breaks",
  future_legs: "Future legs operated", future_total_dep_delay_min: "Future positive departure delay (min)",
  holds_binding: "Binding holds", otp15_share: "Departures within 15 min (%)", mean_dep_delay_min: "Mean positive departure delay (min)",
};

function AllocationResults({ response, input, canSimulate }: { response: Envelope<Allocation>; input: AllocationInput; canSimulate: boolean }) {
  const { data } = response;
  const [rank, setRank] = useState(data.plans[0]?.rank);
  const [recorded, setRecorded] = useState<{ rank: number; decisionId: string }>();
  const [showAllActions, setShowAllActions] = useState(false);
  const impact = useMutation({ mutationFn: (plan: Plan) => getOperations<Impact>(
    `allocation-impact?rank=${plan.rank}&result_request_id=${encodeURIComponent(response.request_id)}`, undefined, input,
  ) });
  const plan = data.plans.find((item) => item.rank === rank);
  const unitsById = new Map(data.units.map((unit) => [unit.unit_id, unit]));
  const verified = data.status === "OK" && data.validation.recompute_ok === true;
  const usableImpact = impact.data && plan && JSON.stringify(impact.data.data.plan_unit_ids) === JSON.stringify(plan.unit_ids);
  return <div className="ops-result" aria-live="polite">
    <CoreState core={data}/>
    {plan && <>
      <h3>Cost-effective alternatives</h3>
      <div className="ops-plan-switch" role="group" aria-label="Allocation alternatives">
        {data.plans.slice(0, 3).map((item, index) =>
          <button type="button" className="ops-button" aria-pressed={item.rank === rank} key={item.rank}
            onClick={() => { impact.reset(); setRank(item.rank); setShowAllActions(false); }}>
            {index === 0 ? "Recommended" : `Alternative ${index}`} <span className="ops-mono">{objectiveUnits.format(item.objective.value)}</span>
            {item.tie_with_rank != null && <span className="ops-muted">Equal cost to plan {item.tie_with_rank}</span>}
          </button>)}
      </div>
      {plan.tie_with_rank != null && <Notice title="Equally good under the configured costs">
        Plan {plan.rank} has the same objective as plan {plan.tie_with_rank}. The selected tie-break determines their order.
      </Notice>}
      {data.validation.optimal_class_size && <p className="ops-muted">
        <span className="ops-mono">{BigInt(data.validation.optimal_class_size).toLocaleString("en-IN")}</span> feasible plans share the best configured score. Flight selections can differ across tied plans.
      </p>}
      {data.validation.alternatives_exact === false && <Notice title="Alternative enumeration budget reached">
        The first plan is the optimum for the formulation. The remaining list may be incomplete.
      </Notice>}
      {data.optimality_scope && <p className="ops-muted">The first plan attains the best quantized score for this cut target, candidate set and cost interpretation. Scores use unverified solver units.</p>}
      {data.validation.quantisation && <details className="ops-details"><summary>Numerical precision bounds</summary>
        <p>The optimality gap bound is {data.validation.quantisation.optimality_gap_bound.toExponential(2)} solver units.
          The per-plan bound is {data.validation.quantisation.plan_error_bound.toExponential(2)} solver units.</p>
        {data.validation.quantisation.near_tie_ranks.length > 0 && <p>Float-precision rank order is uncertain near ranks {data.validation.quantisation.near_tie_ranks.join(", ")}.</p>}
      </details>}
      <div className="ops-result-grid">
        <div><h4>Cost breakdown</h4><Objective cost={plan.objective} missingBookingData={response.context?.load_factor_available === false}/></div>
        <div><h4>Selected actions</h4><p>{plan.unit_ids.length} units covering {plan.leg_ids.length} legs.</p>
          <ul className="ops-action-list">{(showAllActions ? plan.unit_ids : plan.unit_ids.slice(0, 12)).map((id) => {
            const unit = unitsById.get(id);
            return <li key={id}><strong>Cancel {unit?.outstation ?? ""} {input.unit_type === "CYCLE" ? "cycle" : "leg"}</strong>
              {unit ? unit.leg_ids.map((leg) => <span key={leg} className="ops-mono">{flightLabel(leg, response.context)}</span>) : <span className="ops-mono">{id}</span>}
              {unit?.pairing && <small>{unitBasis(unit)}</small>}</li>;
          })}</ul>
          {plan.unit_ids.length > 12 && <button type="button" className="ops-button" aria-expanded={showAllActions}
            onClick={() => setShowAllActions(!showAllActions)}>{showAllActions ? "Show first 12 actions" : `Show all ${plan.unit_ids.length} actions`}</button>}
        </div>
      </div>
      <h4>Network impact</h4>
      {canSimulate ? <button type="button" className="ops-button" disabled={!verified || impact.isPending} onClick={() => impact.mutate(plan)}>Compare with no intervention</button> :
        <p className="ops-muted">The core simulator is unavailable in this session.</p>}
      {impact.isPending && <Loading>Evaluating two modelled scenarios</Loading>}
      {impact.error && <Notice title="Network impact unavailable" tone="danger">{impact.error.message}</Notice>}
      {usableImpact && <>
        <div className="ops-table-scroll" role="region" aria-label="Modeled network comparison" tabIndex={0}>
          <table className="ops-table"><thead><tr><th scope="col">Metric</th><th scope="col">No intervention</th><th scope="col">With plan</th><th scope="col">Change</th></tr></thead>
            <tbody>{Object.entries(impact.data.data.baseline).map(([key, value]) => {
              const scenario = impact.data.data.scenario[key];
              const factor = key === "otp15_share" ? 100 : 1;
              const change = (scenario - value) * factor;
              const delta = Math.sign(change) * Math.round(Math.abs(change) * 10) / 10 || 0;
              return <tr key={key}><td>{impactMetrics[key] ?? human(key)}</td><td>{valueText(value == null ? null : value * factor)}</td><td>{valueText(scenario == null ? null : scenario * factor)}</td><td>{value == null || scenario == null ? "—" : `${delta > 0 ? "+" : ""}${valueText(delta)}${factor === 100 ? " pp" : ""}`}</td></tr>;
            })}</tbody></table>
        </div>
        {impact.data.data.affected_leg_count > 0 && <details className="ops-details">
          <summary>Affected flights · showing {impact.data.data.affected_legs.length} of {impact.data.data.affected_leg_count}</summary>
          <div role="region" aria-label="Simulated flight changes" className="ops-table-scroll" tabIndex={0}>
            <table className="ops-table"><thead><tr><th scope="col">Flight</th><th scope="col">Route</th><th scope="col">STD (IST)</th>
              <th scope="col">Baseline delay (min)</th><th scope="col">Plan delay (min)</th></tr></thead>
              <tbody>{impact.data.data.affected_legs.map((flight) => <tr key={flight.leg_id}><td>{flight.flight_number}</td>
                <td>{flight.origin} → {flight.destination}</td><td>{timeIST(flight.std_utc)}</td><td>{valueText(flight.baseline_dep_delay)}</td>
                <td>{flight.cancelled_by_action ? "Cancelled by plan" : valueText(flight.scenario_dep_delay)}</td></tr>)}</tbody>
            </table>
          </div>
        </details>}
        <Limits items={impact.data.data.warnings}/><Provenance response={impact.data}/>
      </>}
      <h4>Independent verification</h4>
      <Status tone={verified ? "positive" : "danger"}>{verified ? "Objective recomputation passed" : "Independent recomputation unavailable"}</Status>
      <details className="ops-details"><summary>Verification checks for this alternative</summary>
        <ul className="ops-limits">{(data.validation.verification?.find((item) => item.rank === plan.rank)?.checks ?? []).map((check) =>
          <li key={check.check_id}>{human(check.check_id)} · {check.passed ? "passed" : "failed"} {check.detail}</li>)}</ul>
      </details>
      <p className="ops-muted">Feasibility applies to supported constraints only. Operational certification is unavailable.</p>
      {plan.rank > 1 && <p className="ops-muted">Constraint summary for plan 1. The checks above apply to the selected alternative.</p>}
      <Constraints items={data.constraints}/>
      <Limits items={data.assumptions.filter((item) => !/solver_units_unverified|o1_cancel_family_v1/.test(item))}/>
      {data.comparator.objective != null && <details className="ops-details"><summary>Frequency-first benchmark</summary>
        <p>Uses the same cut target and cost interpretation, taking cuts on more frequent routes first.</p>
        <dl className="ops-facts"><dt>Frequency-first objective</dt><dd>{objectiveUnits.format(data.comparator.objective)} solver units</dd>
          <dt>Best plan objective</dt><dd>{objectiveUnits.format(data.plans[0].objective.value)} solver units</dd></dl>
      </details>}
      {recorded ? <p role="status">Plan {recorded.rank} recorded · <span className="ops-mono">{recorded.decisionId}</span></p> :
        plan.unit_ids.length > 0 && <DecisionRecord key={rank} responseId={response.request_id} rank={plan.rank} verified={verified}
          onRecorded={(decisionId) => setRecorded({ rank: plan.rank, decisionId })} />}
    </>}
    <Provenance response={response}/>
  </div>;
}

function DecisionRecord({ responseId, rank, verified, onRecorded }: {
  responseId: string; rank: number; verified: boolean; onRecorded: (decisionId: string) => void;
}) {
  const [note, setNote] = useState("");
  const decision = useMutation({ mutationFn: () => getOperations<{ decision_id: string }>("controller-decision", undefined, {
    result_request_id: responseId, rank, note,
  }), onSuccess: (result) => onRecorded(result.data.decision_id) });
  return <div className="ops-decision">
    <h4>Controller decision</h4><p className="ops-muted">Record this selection in the local historical review ledger.</p>
    <label>Review note<input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} placeholder="Optional" disabled={decision.isPending || !!decision.data}/></label>
    <button type="button" className="ops-button ops-button-primary" disabled={!verified || decision.isPending || !!decision.data}
      onClick={() => decision.mutate()}><ShieldCheck size={16}/> Record selected plan</button>
    {decision.data && <p role="status">Selection recorded · <span className="ops-mono">{decision.data.data.decision_id}</span></p>}
    {decision.error && <Notice title="Decision could not be recorded" tone="danger">{decision.error.message}</Notice>}
  </div>;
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
