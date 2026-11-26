"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { dayQuery, getOperations, human, minuteLabel, timeIST, utcAt, valueText,
  type Allocation, type AllocationInput, type Envelope, type EventRecord, type Flight, type Impact, type Methods,
  type Overview, type Plan, type RankingMode, type Replay, type Unit } from "./operations-api";
import { Objective, flightLabel, unitBasis } from "./Recovery";

/* Plan cuts: the controller's working surface (design direction B).
   Left: disruption queue. Centre: the station's day as route lanes. Right: requirement, result, checks, decision.
   Every value shown comes from the local /v1 service; the console only counts the flights the service listed. */

type Props = {
  day: string; minute: number; station: string; events: EventRecord[]; overview?: Overview; methods?: Methods;
  chooseDay: (day: string) => void; chooseStation: (day: string, station: string) => void;
};

const units = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const cost = (value: number | null | undefined) => value == null ? "—" : units.format(Math.round(value));
const dayLabel = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
export const prettyDay = (iso: string) => dayLabel.format(new Date(`${iso}T00:00:00Z`));
const istMinute = (day: string, utc: string | null) => utc == null ? null : Math.round((Date.parse(utc) - Date.parse(`${day}T00:00:00+05:30`)) / 60_000);

/** All flights touching the station, as reconstructed at the decision time (paged through /v1/replay). */
function useStationDay(day: string, minute: number, station: string) {
  return useQuery({
    queryKey: ["operations", "station-day", day, minute, station], enabled: Boolean(day && station), retry: false,
    queryFn: async ({ signal }) => {
      const asOf = utcAt(day, minute);
      const items: Flight[] = [];
      let first: Envelope<Replay> | undefined;
      for (let offset = 0; ; offset += 100) {
        const page = await getOperations<Replay>(dayQuery("replay", day, { as_of_utc: asOf, station, limit: 100, offset }), signal);
        first ??= page;
        items.push(...page.data.items);
        if (offset + 100 >= page.data.total) break;
      }
      return { items, counts: first!.data.counts };
    },
  });
}

type Shown = { kind: "plan"; rank: number } | { kind: "rule" };
type Restriction = "eligible" | "required" | "excluded";
type Lane = { route: string; legs: (Flight & { at: number | null })[]; total: number; cancelled: number };

export function PlanCuts(props: Props) {
  const { day, minute, station, events, overview, methods, chooseDay, chooseStation } = props;
  return <div className="pc">
    <Queue day={day} station={station} events={events} overview={overview} chooseDay={chooseDay} chooseStation={chooseStation}/>
    {station ? <Workspace key={`${day}/${station}/${minute}`} day={day} minute={minute} station={station} methods={methods}/>
      : <><div className="board"><div className="empty"><strong>Choose a station to plan cuts.</strong>
        <p>Open a disruption on the left and pick one of its stations, or choose any station for the selected day below the list.
          The station’s flights for the rest of the day appear here as route lanes.</p></div></div><aside className="insp"/></>}
  </div>;
}

function Queue({ day, station, events, overview, chooseDay, chooseStation }: Pick<Props, "day" | "station" | "events" | "overview" | "chooseDay" | "chooseStation">) {
  const ordered = useMemo(() => [...events].sort((a, b) => b.peak.localeCompare(a.peak)), [events]);
  const [open, setOpen] = useState<string | null>(() => ordered.find((event) => event.peak === day)?.id ?? null);
  return <nav className="queue" aria-label="Disruptions">
    <div className="pane-h"><h2>Disruptions</h2><small>{events.length} found</small></div>
    <ol>{ordered.map((event) => {
      const expanded = open === event.id;
      const top = Object.entries(event.stations).sort((a, b) => b[1] - a[1]);
      const length = Math.round((Date.parse(event.end) - Date.parse(event.start)) / 864e5) + 1;
      return <li key={event.id}>
        <button type="button" className="ev" aria-expanded={expanded} onClick={() => { setOpen(expanded ? null : event.id); if (!expanded) chooseDay(event.peak); }}>
          <b>{prettyDay(event.peak)}</b><span className="k">{valueText(event.cancellations)}</span>
          <small>{length === 1 ? "1 day" : `${length} days`} · {top.slice(0, 3).map(([code]) => code).join(", ")}</small>
        </button>
        {expanded && <ul className="st" aria-label={`Stations on ${prettyDay(event.peak)}`}>{top.slice(0, 8).map(([code, count]) =>
          <li key={code}><button type="button" aria-current={day === event.peak && station === code ? "true" : undefined}
            onClick={() => chooseStation(event.peak, code)}><span>{code}</span><span>{valueText(count)}</span></button></li>)}</ul>}
      </li>;
    })}</ol>
    <div className="other">
      <p>Counts are cancellations across each whole event, known only afterwards. They show where to look, not what to cut.</p>
      <label>Any station on {day ? prettyDay(day) : "the selected day"}
        <select value={station} onChange={(e) => chooseStation(day, e.target.value)}>
          <option value="">Choose a station</option>
          {overview?.stations.map((code) => <option key={code}>{code}</option>)}
        </select></label>
    </div>
  </nav>;
}

function Workspace({ day, minute, station, methods }: { day: string; minute: number; station: string; methods?: Methods }) {
  const stationDay = useStationDay(day, minute, station);
  const [target, setTarget] = useState(5);
  const [unitType, setUnitType] = useState<"LEG" | "CYCLE">("LEG");
  const [start, setStart] = useState(minute);
  const [end, setEnd] = useState(1440);
  const [rankingMode, setRankingMode] = useState<RankingMode>("plans");
  const [tieBreak, setTieBreak] = useState<NonNullable<AllocationInput["tie_break"]>>("unit_id");
  const [restrictions, setRestrictions] = useState<Record<string, Restriction>>({});
  const [shown, setShown] = useState<Shown>({ kind: "plan", rank: 1 });
  const [allRoutes, setAllRoutes] = useState(false);
  const [problem, setProblem] = useState("");

  const input = (goal: number): AllocationInput => ({
    day, as_of_utc: utcAt(day, minute), station, start_minute: start, end_minute: end, cut_target: goal, unit_type: unitType,
    alternatives_mode: rankingMode, tie_break: tieBreak,
    mandatory_unit_ids: Object.keys(restrictions).filter((id) => restrictions[id] === "required"),
    excluded_unit_ids: Object.keys(restrictions).filter((id) => restrictions[id] === "excluded"),
    eligible_unit_ids: null,
  });
  const solve = useMutation({
    mutationFn: (body: AllocationInput) => getOperations<Allocation>("allocate", undefined, body).then((response) => ({ response, body })),
    onSuccess: ({ response }) => setShown({ kind: "plan", rank: response.data.plans[0]?.rank ?? 1 }),
  });
  const candidates = useMutation({ mutationFn: (body: AllocationInput) => getOperations<Allocation>("candidates", undefined, body) });
  const result = solve.data?.response;
  const data = result?.data;
  const ok = data?.status === "OK" && data.plans.length > 0;
  const plan = ok && shown.kind === "plan" ? data.plans.find((p) => p.rank === shown.rank) ?? data.plans[0] : undefined;
  const ruleLegs = useMemo(() => {
    const byId = new Map((data?.units ?? []).map((u) => [u.unit_id, u]));
    return new Set((data?.comparator.unit_ids ?? []).flatMap((id) => byId.get(id)?.leg_ids ?? []));
  }, [data]);
  const cutLegs = useMemo(() => !ok ? new Set<string>() : shown.kind === "rule" ? ruleLegs : new Set(plan?.leg_ids ?? []), [ok, shown, ruleLegs, plan]);

  function reset() { solve.reset(); setProblem(""); }
  function optimize() {
    if (start < minute || end <= start || end > 1440) { setProblem("The window must start at or after the decision time and end by 24:00."); return; }
    if (!Number.isInteger(target) || target < 1 || target > 3000) { setProblem("Enter a whole number of flights to cancel, from 1 to 3,000."); return; }
    setProblem("");
    solve.mutate(input(target));
  }

  const lanes = useMemo<Lane[]>(() => {
    const byRoute = new Map<string, Lane>();
    for (const leg of stationDay.data?.items ?? []) {
      const route = `${leg.origin}-${leg.destination}`;
      const lane = byRoute.get(route) ?? { route, legs: [], total: 0, cancelled: 0 };
      lane.legs.push({ ...leg, at: istMinute(day, leg.std_utc) });
      lane.total += 1;
      if (leg.status === "CANCELLED") lane.cancelled += 1;
      byRoute.set(route, lane);
    }
    for (const lane of byRoute.values()) lane.legs.sort((a, b) => (a.at ?? 0) - (b.at ?? 0));
    return [...byRoute.values()].sort((a, b) => b.total - a.total || a.route.localeCompare(b.route));
  }, [stationDay.data, day]);
  const visible = lanes.filter((lane, i) => allRoutes || i < 14 || lane.legs.some((l) => cutLegs.has(l.leg_id)));
  const marginal = new Map((data?.marginal_costs ?? []).map((m) => [m.group.split("@")[0], m]));
  const showNext = ok && shown.kind === "plan" && shown.rank === data.plans[0].rank && marginal.size > 0;
  const counts = stationDay.data?.counts;

  return <>
    <section className="board" aria-label={`${station} flights`}>
      <div className="board-h">
        <h2>{station} · rest of day</h2>
        <div className="seg" role="group" aria-label="Plan shown on the board">
          <button type="button" aria-pressed={ok && shown.kind === "plan"} disabled={!ok} onClick={() => setShown({ kind: "plan", rank: plan?.rank ?? data!.plans[0].rank })}>Recommended</button>
          <button type="button" aria-pressed={ok && shown.kind === "rule"} disabled={!ok || data?.comparator.objective == null} onClick={() => setShown({ kind: "rule" })}>Frequency-first rule</button>
        </div>
        <div className="legend"><span><i className="k-dep"/>Departed</span><span><i className="k-can"/>Already cancelled</span>
          <span><i className="k-op"/>Operates</span><span><i className="k-cut"/>Cut by {shown.kind === "rule" ? "rule" : "plan"}</span></div>
      </div>
      {stationDay.isPending && <p className="inline-status ops-loading" role="status">Reconstructing {station} at {minuteLabel(minute)} IST…</p>}
      {stationDay.error && <div className="inline-status"><p className="err" role="alert">{stationDay.error.message}</p>
        <button type="button" className="secondary" onClick={() => stationDay.refetch()}>Retry</button></div>}
      {stationDay.data && lanes.length === 0 && <div className="empty"><strong>No flights at {station} on {prettyDay(day)}.</strong><p>Choose another station or day.</p></div>}
      {lanes.length > 0 && <Timeline lanes={visible} minute={minute} cutLegs={cutLegs}
        next={showNext ? (route) => marginal.get(route)?.next_marginal_cost ?? null : undefined}/>}
      {lanes.length > 0 && <div className="tl-foot">
        <span>Showing {visible.length} of {lanes.length} routes, busiest first{ok ? ", plus every route with a cut" : ""}. “Operate” counts the route’s flights left today after known cancellations and the cuts shown.{showNext && " “Next cut” is what one more cancellation on that route would add to the recommended plan."}</span>
        {lanes.length > 14 && <button type="button" className="secondary" onClick={() => setAllRoutes(!allRoutes)}>{allRoutes ? "Show busiest routes" : `Show all ${lanes.length} routes`}</button>}
        {counts && <span>At {minuteLabel(minute)} IST: {valueText(counts.SCHEDULED ?? 0)} still to operate · {valueText((counts.DEPARTED ?? 0) + (counts.ARRIVED ?? 0))} departed or arrived · {valueText(counts.CANCELLED ?? 0)} already cancelled.</span>}
      </div>}
      {ok && plan && <ImpactDrawer key={`${result!.request_id}/${plan.rank}`} response={result!} input={solve.data!.body} plan={plan} canSimulate={Boolean(methods?.simulate)}/>}
      {ok && shown.kind === "rule" && <div className="drawer"><h3>Network impact</h3><p className="fine">The simulation runs on the engine’s ranked plans. Switch back to Recommended to compare it with doing nothing.</p></div>}
    </section>

    <aside className="insp" aria-label="Recommendation">
      <section>
        <h3>Requirement</h3>
        <div className="row"><span id="target-label">Flights to cancel</span>
          <span className="stepper"><button type="button" aria-label="One fewer" onClick={() => { reset(); setTarget(Math.max(1, (target || 1) - 1)); }}>−</button>
            <input aria-labelledby="target-label" type="number" min={1} max={3000} value={Number.isFinite(target) ? target : ""} onChange={(e) => { reset(); setTarget(e.target.valueAsNumber); }}/>
            <button type="button" aria-label="One more" onClick={() => { reset(); setTarget((target || 0) + 1); }}>+</button></span></div>
        <div className="row"><span>Cancel as</span><select value={unitType} onChange={(e) => { reset(); setRestrictions({}); candidates.reset(); setUnitType(e.target.value as "LEG" | "CYCLE"); }}>
          <option value="LEG">Single flights</option><option value="CYCLE">Round trips</option></select></div>
        <div className="row"><span>Departing (IST)</span><span className="time-pair">
          <input type="time" aria-label="Window start (IST)" value={minuteLabel(start)} onChange={(e) => { reset(); setStart(toMinute(e.target.value)); }}/>–
          <input type="time" aria-label="Window end (IST)" value={end === 1440 ? "23:59" : minuteLabel(end)} onChange={(e) => { reset(); const m = toMinute(e.target.value); setEnd(m >= 1439 ? 1440 : m); }}/></span></div>
        <details className="ops-details"><summary>Ranking and restrictions</summary>
          <div className="row"><span>Alternatives</span><select value={rankingMode} onChange={(e) => { reset(); setRankingMode(e.target.value as RankingMode); }}>
            <option value="plans">Distinct plans</option><option value="values">Distinct costs</option><option value="allocations">Distinct route splits</option></select></div>
          <div className="row"><span>Equal-cost order</span><select value={tieBreak} onChange={(e) => { reset(); setTieBreak(e.target.value as NonNullable<AllocationInput["tie_break"]>); }}>
            <option value="unit_id">Stable order</option><option value="latest_departure_first">Later departures first</option></select></div>
          <button type="button" className="secondary" disabled={!methods?.allocate_cuts || candidates.isPending}
            onClick={() => candidates.mutate({ ...input(0), mandatory_unit_ids: [], excluded_unit_ids: [] })}>{candidates.isPending ? "Loading…" : "List flights that can be cut"}</button>
          {candidates.error && <p className="err">{candidates.error.message}</p>}
          {candidates.data && <Restrictions units={candidates.data.data.units} context={candidates.data.context} restrictions={restrictions}
            set={(id, value) => { reset(); setRestrictions({ ...restrictions, [id]: value }); }}/>}
        </details>
        {problem && <p className="err" role="alert">{problem}</p>}
        <button type="button" className="primary" disabled={!methods?.allocate_cuts || solve.isPending} onClick={optimize}>
          {solve.isPending ? "Finding the lowest-cost cuts…" : "Find the lowest-cost cuts"}</button>
        {!methods?.allocate_cuts && <p className="fine">The allocation service is not available in this session.</p>}
        {solve.error && <p className="err" role="alert">{solve.error.message}</p>}
      </section>
      {data && !ok && <section><h3>{data.status === "INFEASIBLE" ? "This target cannot be met" : human(data.status)}</h3>
        <p>{data.error?.message ?? data.abstention?.message ?? "No plan was returned."}</p>
        {data.status === "INFEASIBLE" && <p className="fine">Lower the number of flights, widen the window, or remove restrictions.</p>}</section>}
      {ok && result && <Result response={result} lanes={lanes} shown={shown} setShown={setShown} ruleLegs={ruleLegs}/>}
      {ok && result && plan && <Decision key={`${result.request_id}/${plan.rank}`} response={result} plan={plan}/>}
    </aside>
  </>;
}

const toMinute = (time: string) => { const [h, m] = time.split(":").map(Number); return h * 60 + m; };
const leftOn = (lane: Lane, cuts: Set<string>) => lane.total - lane.cancelled - lane.legs.filter((l) => cuts.has(l.leg_id)).length;

function Timeline({ lanes, minute, cutLegs, next }: { lanes: Lane[]; minute: number; cutLegs: Set<string>; next?: (route: string) => number | null }) {
  const t0 = Math.floor(minute / 60) * 60, t1 = 1440, span = t1 - t0;
  const x = (m: number) => ((Math.min(Math.max(m, t0), t1) - t0) / span) * 100;
  const all = Array.from({ length: Math.floor(span / 60) + 1 }, (_, i) => t0 / 60 + i);
  const hours = all.length < 13 ? all : all.filter((h) => h % 2 === 0);
  return <div className="tl-wrap"><div className="tl" role="table" aria-label="Flights by route">
    <div className="tl-axis" role="row"><div role="columnheader">Route</div>
      <div className="hrs" role="columnheader" aria-label="Time of day (IST)">{hours.map((h) => <span key={h} style={{ left: `${x(h * 60)}%` }}>{String(h).padStart(2, "0")}:00</span>)}</div>
      <div className="c" role="columnheader">Operate</div><div className="c" role="columnheader">{next ? "Next cut" : ""}</div></div>
    {lanes.map((lane) => {
      const hit = lane.legs.some((l) => cutLegs.has(l.leg_id));
      const drawn = lane.legs.filter((l) => l.at != null && l.at >= t0 - 20 && l.at <= t1 + 20);
      const ends = [-1e9, -1e9];
      const rows = drawn.map((l) => { const m = l.at!; const r = m - ends[0] >= 72 ? 0 : m - ends[1] >= 72 ? 1 : ends[0] <= ends[1] ? 0 : 1; ends[r] = m; return r; });
      const two = rows.some(Boolean);
      return <div className={`lane${hit ? " hit" : ""}`} role="row" key={lane.route}>
        <div className="r" role="rowheader">{lane.route.replace("-", "–")}<small>{lane.total}/day</small></div>
        <div className="track" role="cell" style={{ ["--hour" as string]: `${(60 / span) * 100}%`, ["--hour0" as string]: "0" }}>
          {minute > t0 && <span className="nowline" style={{ left: `${x(minute)}%` }} aria-hidden="true"/>}
          {drawn.map((leg, i) => {
            const state = cutLegs.has(leg.leg_id) ? "cut" : leg.status === "CANCELLED" ? "can" : leg.status === "DEPARTED" || leg.status === "ARRIVED" ? "dep" : "op";
            const label = { cut: "cut", can: "already cancelled", dep: "departed", op: "operates" }[state];
            return <span key={leg.leg_id} className={`f${state === "op" ? "" : ` ${state}`}${two ? ` two r${rows[i]}` : ""}`} style={{ left: `${x(leg.at!)}%` }}
              title={`${leg.flight_number} ${leg.origin}–${leg.destination} ${timeIST(leg.std_utc)} IST · ${label}`}>{leg.flight_number}</span>;
          })}
        </div>
        <div className="c left" role="cell">{leftOn(lane, cutLegs)}</div>
        <div className="c next" role="cell">{next ? cost(next(lane.route)) : ""}</div>
      </div>;
    })}
  </div></div>;
}

function Restrictions({ units: list, context, restrictions, set }: {
  units: Unit[]; context: Envelope<Allocation>["context"]; restrictions: Record<string, Restriction>; set: (id: string, value: Restriction) => void;
}) {
  const [page, setPage] = useState(0);
  return <div className="ops-table-scroll"><table className="steps"><thead><tr><th>Flight</th><th>Use</th></tr></thead>
    <tbody>{list.slice(page * 10, page * 10 + 10).map((unit) => <tr key={unit.unit_id}>
      <td className="num">{unit.leg_ids.map((id) => <div key={id}>{flightLabel(id, context)}</div>)}<div className="fine">{unitBasis(unit)}</div></td>
      <td><select aria-label={`Use of ${unit.leg_ids.map((id) => flightLabel(id, context)).join(" and ")}`} value={restrictions[unit.unit_id] ?? "eligible"}
        onChange={(e) => set(unit.unit_id, e.target.value as Restriction)}><option value="eligible">May cut</option><option value="required">Must cut</option><option value="excluded">Keep</option></select></td>
    </tr>)}</tbody></table>
    <div className="row"><button type="button" className="secondary" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
      <span className="fine">{page * 10 + 1}–{Math.min(list.length, page * 10 + 10)} of {list.length}</span>
      <button type="button" className="secondary" disabled={(page + 1) * 10 >= list.length} onClick={() => setPage(page + 1)}>Next</button></div>
  </div>;
}

function summarise(cuts: Set<string>, lanes: Lane[]) {
  const counted = new Map<string, number>();
  for (const lane of lanes) {
    const n = lane.legs.filter((l) => cuts.has(l.leg_id)).length;
    if (n) counted.set(lane.route, n);
  }
  const touched = lanes.filter((lane) => counted.has(lane.route));
  const fewest = touched.length ? Math.min(...touched.map((lane) => leftOn(lane, cuts))) : null;
  const top = [...counted.entries()].sort((a, b) => b[1] - a[1])[0];
  return { routes: counted.size, fewest, top };
}

function Result({ response, lanes, shown, setShown, ruleLegs }: {
  response: Envelope<Allocation>; lanes: Lane[]; shown: Shown; setShown: (s: Shown) => void; ruleLegs: Set<string>;
}) {
  const data = response.data;
  const best = data.plans[0];
  const rule = data.comparator.objective ?? null;
  const gap = rule == null ? null : rule - best.objective.value;
  const flights = (ids: Iterable<string>) => [...ids].map((id) => response.context?.flights?.[id]).filter((f) => f != null)
    .sort((a, b) => (a.std_utc ?? "").localeCompare(b.std_utc ?? "")).map((f) => f.flight_number).join(" · ");
  const mine = summarise(new Set(best.leg_ids), lanes);
  const theirs = summarise(ruleLegs, lanes);
  const rank = shown.kind === "plan" ? shown.rank : best.rank;
  const verification = data.validation.verification?.find((v) => v.rank === rank);
  const tied = data.validation.optimal_class_size ? BigInt(data.validation.optimal_class_size) : null;
  const cutRows = (data.marginal_costs ?? []).filter((m) => m.cut_count > 0);
  return <>
    <section aria-live="polite">
      <h3>Result</h3>
      {gap != null && <div className={`verdict${gap > 1e-6 ? "" : " same"}`}>
        <b>{gap > 1e-6 ? `${((gap / rule!) * 100).toFixed(2)}% lower` : "Same cost"}</b><span>{gap > 1e-6 ? "than the frequency-first rule" : "as the frequency-first rule"}</span></div>}
      <div className="plans" role="group" aria-label="Plans">
        {data.plans.slice(0, 3).map((p, i) => <button type="button" key={p.rank} aria-pressed={shown.kind === "plan" && shown.rank === p.rank} onClick={() => setShown({ kind: "plan", rank: p.rank })}>
          <b>{i === 0 ? "Recommended" : p.tie_with_rank != null ? `Equal alternative ${i}` : `Alternative ${i}`}</b><span className="num">{cost(p.objective.value)}</span>
          <small>{flights(p.leg_ids)}</small></button>)}
        {rule != null && <button type="button" className="rule" aria-pressed={shown.kind === "rule"} onClick={() => setShown({ kind: "rule" })}>
          <b>Frequency-first rule</b><span className="num">{cost(rule)}</span><small>{flights(ruleLegs)}</small></button>}
      </div>
      <p className="fine">Cost units come from IndiGo’s configured solver settings; their monetary meaning is unconfirmed, so they are not rupees. The frequency-first rule cuts the busiest route first. It is a reference rule, not a description of controller practice.</p>
      {tied != null && tied > BigInt(1) && <p className="fine">{tied.toLocaleString("en-IN")} different plans reach the same lowest cost. They are equally good under these settings, so the controller can choose among them on operational grounds.</p>}
    </section>
    {gap != null && <section><h3>Why</h3><div className="why">
      <p>The recommendation spreads {best.leg_ids.length} cancellations over {mine.routes} route{mine.routes === 1 ? "" : "s"}{mine.fewest != null && <>; every route it touches keeps at least <b className="num">{mine.fewest}</b> flight{mine.fewest === 1 ? "" : "s"} today</>}.</p>
      {theirs.top && <p>The rule starts with the busiest route, {theirs.top[0].replace("-", "–")}, and takes {theirs.top[1]} there{theirs.fewest != null && <>, leaving <b className="num">{theirs.fewest}</b></>}.</p>}
      <p>{gap > 1e-6 ? "Under the configured costs, each further cut on the same route costs more, because passengers have fewer flights left to move to. Keeping cuts on routes that still have many flights is what makes the recommendation cheaper."
        : "Here both choices keep every route well served, so no plan can beat the rule. The value is in confirming that, and in the equally good alternatives."}</p>
    </div></section>}
    {cutRows.length > 0 && <section><h3>Recommended plan by route</h3>
      <table className="steps"><thead><tr><th>Route</th><th className="c">Cuts</th><th className="c">Last cut</th><th className="c">Next cut</th></tr></thead>
        <tbody>{cutRows.map((m) => <tr key={m.group}><td className="num">{m.group.split("@")[0].replace("-", "–")}</td><td className="c">{m.cut_count}</td>
          <td className="c">{cost(m.last_marginal_cost)}</td><td className="c">{cost(m.next_marginal_cost)}</td></tr>)}
          <tr><td><b>Total</b></td><td className="c"><b>{best.leg_ids.length}</b></td><td className="c" colSpan={2}><b>{cost(best.objective.value)}</b></td></tr></tbody></table>
      <details className="ops-details"><summary>Cost terms</summary><Objective cost={best.objective} missingBookingData={response.context?.load_factor_available === false}/></details>
    </section>}
    <section><h3>Checks</h3>
      <div className="chk"><span className={data.validation.recompute_ok ? "y" : "x"}>{data.validation.recompute_ok ? "✓" : "✗"}</span><span>Cost recomputed independently{best.objective.recomputed_value != null && `: ${cost(best.objective.recomputed_value)}`}</span></div>
      {verification && (verification.passed ? <div className="chk"><span className="y">✓</span><span>All {verification.checks.length} structural checks passed for this plan
          <details><summary className="fine">Show checks</summary>{verification.checks.map((c) => <p className="fine" key={c.check_id}>✓ {human(c.check_id)}{c.detail && ` · ${c.detail}`}</p>)}</details></span></div>
        : verification.checks.filter((c) => !c.passed).map((c) => <div className="chk" key={c.check_id}><span className="x">✗</span><span>{human(c.check_id)}{c.detail && <span className="fine"> · {c.detail}</span>}</span></div>))}
      {response.context?.load_factor_available === false && <div className="chk"><span className="n">–</span><span>Passenger loads left out: no booking data at the decision time</span></div>}
      {data.constraints.filter((c) => c.status === "VIOLATED").map((c, i) => <div className="chk" key={`${c.constraint_id}-${i}`}><span className="x">✗</span>
        <span>{human(c.constraint_id)} violated<span className="fine"> · {c.detail || human(c.basis)}</span></span></div>)}
      {data.constraints.some((c) => c.status !== "SATISFIED" && c.status !== "VIOLATED") && <div className="chk"><span className="n">–</span><span>Not checked: {data.constraints.filter((c) => c.status !== "SATISFIED" && c.status !== "VIOLATED").map((c) => human(c.constraint_id).replace(/ not checked$/, "")).join(", ")}
        <details><summary className="fine">Why each is not checked</summary>{data.constraints.filter((c) => c.status !== "SATISFIED" && c.status !== "VIOLATED").map((c, i) => <p className="fine" key={`${c.constraint_id}-${i}`}>{human(c.constraint_id)} · {c.detail || human(c.basis)}</p>)}</details></span></div>}
      <div className="chk"><span className="n">–</span><span>No minimum notice before departure is applied; review flights leaving soon after the decision time</span></div>
    </section>
  </>;
}

const impactRows: [string, string, number][] = [
  ["legs_operated", "Flights operated", 1], ["total_dep_delay_min", "Total departure delay (min)", 1],
  ["legs_dep_delay_gt15", "Departures over 15 min late", 1], ["otp15_share", "Departures within 15 min (%)", 100],
];

// Same rule as the simulator's totals: an early departure counts as zero delay, not negative delay.
const late = (m: number | null | undefined) => Math.max(m ?? 0, 0);

function ImpactDrawer({ response, input, plan, canSimulate }: { response: Envelope<Allocation>; input: AllocationInput; plan: Plan; canSimulate: boolean }) {
  const impact = useMutation({ mutationFn: () => getOperations<Impact>(
    `allocation-impact?rank=${plan.rank}&result_request_id=${encodeURIComponent(response.request_id)}`, undefined, input) });
  const d = impact.data?.data;
  const removed = d?.affected_legs.filter((l) => l.cancelled_by_action).reduce((s, l) => s + late(l.baseline_dep_delay), 0);
  const continuing = d?.affected_legs.filter((l) => !l.cancelled_by_action).reduce((s, l) => s + late(l.scenario_dep_delay) - late(l.baseline_dep_delay), 0);
  const complete = d ? d.affected_legs.length >= d.affected_leg_count : false;
  return <div className="drawer">
    <h3>Network impact of this plan</h3>
    <p className="fine">Simulates the network for the rest of the day twice, once with nothing cancelled and once with this plan, using aircraft rotations and the delay forecast. Both runs start from the same decision-time state.</p>
    {!d && <div><button type="button" className="secondary" disabled={!canSimulate || impact.isPending || response.data.validation.recompute_ok !== true} onClick={() => impact.mutate()}>
      {impact.isPending ? "Simulating both scenarios…" : "Compare with no intervention"}</button>
      {!canSimulate && <p className="fine">The simulator is not available in this session.</p>}</div>}
    {impact.error && <div><p className="err" role="alert">{impact.error.message}</p><button type="button" className="secondary" onClick={() => impact.mutate()}>Retry</button></div>}
    {d && <>
      <div className="metrics">{impactRows.map(([key, label, factor]) => {
        const a = d.baseline[key], b = d.scenario[key];
        const delta = a == null || b == null ? null : (b - a) * factor;
        return <div key={key}><small>{label}</small><b>{b == null ? "—" : factor === 100 ? (b * 100).toFixed(2) : valueText(b)}</b>
          <em>{a == null ? "—" : `${factor === 100 ? (a * 100).toFixed(2) : valueText(a)} with no cuts`}{delta != null && ` · ${delta > 0 ? "+" : delta < 0 ? "−" : "±"}${factor === 100 ? Math.abs(delta).toFixed(2) + " pts" : valueText(Math.abs(Math.round(delta * 10) / 10))}`}</em></div>;
      })}</div>
      {removed != null && continuing != null && <div className="why">
        <p>Of the change in departure delay, <b className="num">{valueText(Math.round(removed))} min</b> disappears with the cancelled flights themselves. Flights that still operate change by <b className="num">{continuing > 0 ? "+" : ""}{valueText(Math.round(continuing))} min</b>.</p>
        {!complete && <p className="fine">Split computed over the {d.affected_legs.length} flights listed, of {d.affected_leg_count} affected.</p>}
        <p className="fine">The delay figure mostly reflects flights removed, not a better-running network. Rebooking cancelled passengers is not modelled.</p>
      </div>}
      <details className="ops-details"><summary>Affected flights · {d.affected_legs.length} of {d.affected_leg_count}</summary>
        <div className="ops-table-scroll"><table className="ops-table"><thead><tr><th>Flight</th><th>Route</th><th>STD (IST)</th><th>Delay, no cuts (min)</th><th>Delay, with plan (min)</th></tr></thead>
          <tbody>{d.affected_legs.map((l) => <tr key={l.leg_id}><td className="num">{l.flight_number}</td><td className="num">{l.origin}–{l.destination}</td><td className="num">{timeIST(l.std_utc)}</td>
            <td className="num">{valueText(l.baseline_dep_delay)}</td><td className="num">{l.cancelled_by_action ? "Cancelled by plan" : valueText(l.scenario_dep_delay)}</td></tr>)}</tbody></table></div>
      </details>
      {d.warnings.length > 0 && <ul className="ops-limits">{d.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
    </>}
  </div>;
}

function Decision({ response, plan }: { response: Envelope<Allocation>; plan: Plan }) {
  const queryClient = useQueryClient();
  const [note, setNote] = useState("");
  const verified = response.data.status === "OK" && response.data.validation.recompute_ok === true;
  const recommended = plan.rank === response.data.plans[0].rank;
  const record = useMutation({
    mutationFn: () => getOperations<{ decision_id: string }>("controller-decision", undefined, { result_request_id: response.request_id, rank: plan.rank, note }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["operations", "controller-decisions"] }),
  });
  return <section><h3>Decision</h3>
    <p className="fine">Records this plan with its inputs and the decision-time snapshot in the local decision log. Nothing is sent to operations.</p>
    <label className="fine" htmlFor="decision-note">Note for the log (optional)</label>
    <input id="decision-note" className="note" value={note} maxLength={500} disabled={record.isPending || Boolean(record.data)} onChange={(e) => setNote(e.target.value)}/>
    {record.data ? <p className="recorded" role="status">Recorded in the decision log · <code>{record.data.data.decision_id.slice(0, 12)}</code></p>
      : <button type="button" className="primary" disabled={!verified || record.isPending} onClick={() => record.mutate()}>
        {record.isPending ? "Recording…" : recommended ? "Record the recommended plan" : `Record alternative ${response.data.plans.findIndex((p) => p.rank === plan.rank)}`}</button>}
    {record.error && <p className="err" role="alert">{record.error.message}</p>}
  </section>;
}
