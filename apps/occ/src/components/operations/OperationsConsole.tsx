"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { dayQuery, minuteLabel, useOperations, type EventRecord, type Health, type LedgerEntry, type Overview, type Ready } from "./operations-api";
import { PlanCuts, prettyDay } from "./PlanCuts";
import { RecoveryView } from "./Recovery";
import { Evidence, Movements, OverviewView, ReplayView } from "./SupportingViews";
import { Loading, Notice, Provenance } from "./shared";

/* AeroNexus OCC console (design direction B, "Control surface").
   Primary work: Plan cuts → Decision log. Secondary: Analysis (day overview, forecast and rotations, replay,
   experimental recovery, evidence). One context bar carries the day, station and decision time for every view. */

const analysis = [
  { id: "overview", name: "Day overview" },
  { id: "network", name: "Forecast and rotations" },
  { id: "replay", name: "Historical replay" },
  { id: "recovery", name: "Recovery (experimental)" },
  { id: "evidence", name: "Evidence and methods" },
] as const;
type Analysis = (typeof analysis)[number]["id"];
type View = "plan" | "log" | Analysis;

export function OperationsConsole() {
  const [view, setView] = useState<View>("plan");
  const [selectedDay, setSelectedDay] = useState("");
  const [minute, setMinute] = useState(360);
  const [clock, setClock] = useState("06:00");
  const [station, setStation] = useState("");
  const ready = useOperations<Ready>("ready");
  const health = useOperations<Health>("health", 20_000);
  const events = useOperations<EventRecord[]>("events");
  const queryClient = useQueryClient();
  const lastRevision = useRef<string | null>(null);
  const day = selectedDay || ready.data?.data.default_day || "";
  const overview = useOperations<Overview>(day ? dayQuery("overview", day) : null);
  const canonical = health.data?.data.canonical;
  const methods = canonical === "READY" && !health.error ? health.data?.data.methods : undefined;
  const revision = health.data?.provenance.dataset_revision ?? null;
  const stationOnDay = overview.data?.data.stations.includes(station) ? station : "";
  const inAnalysis = analysis.some((a) => a.id === view);

  useEffect(() => {
    if (!revision || canonical !== "READY") return;
    if (lastRevision.current && lastRevision.current !== revision) {
      void queryClient.resetQueries({ predicate: ({ queryKey }) => queryKey[0] === "operations" && queryKey[1] !== "health" });
    }
    lastRevision.current = revision;
  }, [revision, canonical, queryClient]);

  const chooseDay = (next: string) => { setSelectedDay(next); };
  const chooseStation = (nextDay: string, code: string) => { setSelectedDay(nextDay); setStation(code); };
  const setTime = (m: number) => { setMinute(m); setClock(minuteLabel(m)); };

  const status = canonical === "RESTART_REQUIRED" ? { tone: "bad", text: "Restart required" }
    : canonical === "READY" && !health.error ? { tone: "ok", text: methods?.allocate_cuts ? "Engine ready" : "Engine ready · allocation off" }
      : ready.error || health.error ? { tone: "bad", text: "Engine unavailable" } : { tone: "", text: "Connecting" };

  return <div className="ops-shell">
    <a className="ops-skip" href="#ops-main">Skip to workspace</a>
    <header className="cx">
      <span className="cx-brand">AeroNexus</span>
      <div className="cx-ctx">
        <label>Day<input type="date" value={day} min={ready.data?.data.first_day} max={ready.data?.data.last_day}
          onChange={(e) => { if (e.target.value && e.target.validity.valid) chooseDay(e.target.value); }}/></label>
        <label>Station<select value={stationOnDay} onChange={(e) => setStation(e.target.value)}>
          <option value="">{view === "plan" ? "Choose" : "All"}</option>
          {overview.data?.data.stations.map((code) => <option key={code}>{code}</option>)}
        </select></label>
        <form onSubmit={(e) => { e.preventDefault(); const [h, m] = clock.split(":").map(Number); if (Number.isInteger(h) && Number.isInteger(m)) setTime(h * 60 + m); }}>
          <label>Decision time (IST)<input type="time" value={clock} required onChange={(e) => setClock(e.target.value)}/></label>
          {clock !== minuteLabel(minute) && <button type="submit">Set</button>}
        </form>
      </div>
      <nav className="cx-nav" aria-label="Workspace">
        <button type="button" aria-current={view === "plan" ? "page" : undefined} onClick={() => setView("plan")}>Plan cuts</button>
        <button type="button" aria-current={view === "log" ? "page" : undefined} onClick={() => setView("log")}>Decision log</button>
        <button type="button" aria-current={inAnalysis ? "page" : undefined} onClick={() => setView(inAnalysis ? view : "overview")}>Analysis</button>
      </nav>
      <span className={`cx-status ${status.tone}`} role="status"><i aria-hidden="true"/>{status.text}</span>
    </header>
    {inAnalysis && <nav className="subnav" aria-label="Analysis">{analysis.map((a) =>
      <button key={a.id} type="button" aria-current={view === a.id ? "page" : undefined} onClick={() => setView(a.id)}>{a.name}</button>)}</nav>}
    {(ready.error || health.error) && <div className="banner" role="alert">
      <span>The local engine is not answering ({(ready.error ?? health.error)!.message}). Historical data and calculations need both local services running.</span>
      <button type="button" onClick={() => { void ready.refetch(); void health.refetch(); }}>Retry</button></div>}
    {canonical === "RESTART_REQUIRED" && <div className="banner" role="alert">The engine’s input data changed. Restart both local services to use it.</div>}
    {events.error && !ready.error && !health.error && view === "plan" && <div className="banner">The disruption list is unavailable ({events.error.message}). You can still choose a day and station directly.</div>}

    <main id="ops-main" tabIndex={-1}>
      {ready.isPending && <div className="ops-main"><Loading>Opening local operations data</Loading></div>}
      {day && canonical !== "RESTART_REQUIRED" && <div key={revision ?? "initial"}>
        {view === "plan" && <PlanCuts day={day} minute={minute} station={stationOnDay} events={events.data?.data ?? []} overview={overview.data?.data}
          methods={methods} chooseDay={chooseDay} chooseStation={chooseStation}/>}
        {view === "log" && <DecisionLog/>}
        {inAnalysis && <div className="ops-main">
          <div className="page-h"><h1>{analysis.find((a) => a.id === view)!.name}</h1>
            <p>{view === "overview" ? `How ${prettyDay(day)} actually ended across the network. Known only afterwards; use it for context, not decisions.`
              : view === "evidence" ? "How the methods were evaluated, and what the evidence does and does not show."
                : `${prettyDay(day)} as known at ${minuteLabel(minute)} IST${stationOnDay ? `, ${stationOnDay}` : ", all stations"}.`}</p></div>
          {overview.error && <Notice title="Operating day unavailable" tone="danger">{overview.error.message}</Notice>}
          {view === "replay" && <div className="ops-time-controls"><div className="ops-time-step">
            <button type="button" className="ops-button" disabled={minute === 0} onClick={() => setTime(Math.max(0, minute - 60))}>One hour earlier</button>
            <button type="button" className="ops-button" disabled={minute >= 1439} onClick={() => setTime(Math.min(1439, minute + 60))}>One hour later</button>
          </div></div>}
          {view === "overview" && !overview.error && <><OverviewView data={overview.data?.data}/>{overview.data && <Provenance response={overview.data}/>}</>}
          {view === "network" && <Movements key={`${day}/${stationOnDay}`} day={day} station={stationOnDay} minute={minute} methods={methods}/>}
          {view === "replay" && <ReplayView key={`${day}/${stationOnDay}/${minute}`} day={day} station={stationOnDay} minute={minute} methods={methods}/>}
          {view === "recovery" && <RecoveryView key={`${day}/${stationOnDay}/${minute}`} day={day} station={stationOnDay} minute={minute} methods={methods}/>}
          {view === "evidence" && <Evidence day={day}/>}
        </div>}
      </div>}
    </main>
  </div>;
}

const stamp = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kolkata" });
const clockIST = new Intl.DateTimeFormat("en-IN", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "Asia/Kolkata" });
const whole = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

function DecisionLog() {
  const log = useOperations<LedgerEntry[]>("controller-decisions?limit=100");
  return <div className="ops-main">
    <div className="page-h"><h1>Decision log</h1><p>Plans recorded by controllers, newest first. Each entry keeps its inputs and the decision-time snapshot for review. Nothing here is dispatched.</p></div>
    {log.isPending && <Loading>Reading the local decision log</Loading>}
    {log.error && <Notice title="Decision log unavailable" tone="danger">{log.error.message} <button type="button" className="ops-link" onClick={() => log.refetch()}>Retry</button></Notice>}
    {log.data && log.data.data.length === 0 && <div className="empty"><strong>No decisions recorded yet.</strong><p>Find the lowest-cost cuts on Plan cuts, then record the plan you choose. It will appear here.</p></div>}
    {log.data && log.data.data.length > 0 && <div className="ops-table-scroll"><table className="ops-table">
      <thead><tr><th>Recorded (IST)</th><th>Station</th><th>Day</th><th>Decision time</th><th>Cut</th><th>Plan</th><th>Cost units</th><th>Rule</th><th>Note</th><th>Reference</th></tr></thead>
      <tbody>{log.data.data.map((row) => <tr key={row.decision_id}>
        <td className="num">{stamp.format(new Date(row.recorded_at_utc))}</td><td className="num">{row.station ?? "—"}</td>
        <td className="num">{row.day ? prettyDay(row.day) : "—"}</td><td className="num">{row.as_of_utc ? clockIST.format(new Date(row.as_of_utc)) : "—"}</td>
        <td className="num">{row.unit_type === "CYCLE" ? `${row.cut_target ?? "—"} round trips (${row.leg_count ?? "—"} flights)` : `${row.leg_count ?? "—"} flights`}</td>
        <td>{row.rank === 1 ? "Recommended" : `Alternative ${row.rank - 1}`}</td>
        <td className="num">{row.objective == null ? "—" : whole.format(row.objective)}</td>
        <td className="num">{row.comparator_objective == null ? "—" : whole.format(row.comparator_objective)}</td>
        <td>{row.note || "—"}</td><td className="num">{row.decision_id.slice(0, 12)}</td>
      </tr>)}</tbody></table></div>}
    {log.data && <Provenance response={log.data}/>}
  </div>;
}
