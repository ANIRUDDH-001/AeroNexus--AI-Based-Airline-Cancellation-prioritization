"use client";

import { Activity, CalendarDays, CircleHelp, Gauge, History, Network, PanelTop, ShieldCheck } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { dayQuery, minuteLabel, useOperations, type EventRecord, type Health, type Overview, type Ready } from "./operations-api";
import { Evidence, Movements, OverviewView, ReplayView } from "./SupportingViews";
import { Workbench } from "./Workbench";
import { Loading, Notice, Provenance, Status } from "./shared";

const views = [
  { id: "control", name: "Disruption control", icon: PanelTop },
  { id: "overview", name: "Operations overview", icon: Gauge },
  { id: "network", name: "Network and movements", icon: Network },
  { id: "replay", name: "Historical replay", icon: History },
  { id: "evidence", name: "Research and validation", icon: CircleHelp },
] as const;
type View = (typeof views)[number]["id"];

export function OperationsConsole() {
  const [view, setView] = useState<View>("control");
  const [selectedDay, setSelectedDay] = useState("");
  const [minute, setMinute] = useState(360);
  const [nextMinute, setNextMinute] = useState("06:00");
  const [station, setStation] = useState("");
  const [eventId, setEventId] = useState("");
  const ready = useOperations<Ready>("ready");
  const health = useOperations<Health>("health", 20_000);
  const queryClient = useQueryClient();
  const lastRevision = useRef<string | null>(null);
  const eventCatalogue = useOperations<EventRecord[]>("events");
  const day = selectedDay || ready.data?.data.default_day || "";
  const overview = useOperations<Overview>(day ? dayQuery("overview", day) : null);
  const canonical = health.data?.data.canonical;
  const methods = canonical === "READY" && !health.error ? health.data?.data.methods : undefined;
  const title = views.find((entry) => entry.id === view)!.name;
  const retrospective = view === "overview" || view === "network";
  const stationOnDay = overview.data?.data.stations.includes(station) ? station : "";
  const revision = health.data?.provenance.dataset_revision ?? null;
  useEffect(() => {
    if (!revision || canonical !== "READY") return;
    if (lastRevision.current && lastRevision.current !== revision) {
      void queryClient.resetQueries({ predicate: ({ queryKey }) => queryKey[0] === "operations" && queryKey[1] !== "health" });
    }
    lastRevision.current = revision;
  }, [revision, canonical, queryClient]);

  function chooseDay(value: string) {
    setSelectedDay(value);
    setStation("");
    setEventId("");
  }

  function chooseEvent(event: EventRecord) {
    setEventId(event.id);
    setSelectedDay(event.peak);
    setStation(Object.keys(event.stations)[0] ?? "");
    setMinute(360);
    setNextMinute("06:00");
  }

  function changeView(next: View) {
    setView(next);
  }

  return <div className="ops-shell">
    <a className="ops-skip" href="#ops-main">Skip to workspace</a>
    <aside className="ops-sidebar">
      <div className="ops-brand"><div className="ops-brand-icon"><Activity size={23} aria-hidden="true"/></div>
        <div><strong>AeroNexus</strong><span>OCC decision support</span></div>
      </div>
      <nav aria-label="Operations workspace">
        {views.map(({ id, icon: Icon, name }) => <button key={id} type="button" className={id === view ? "ops-current" : undefined}
          aria-current={id === view ? "page" : undefined} onClick={() => changeView(id)}><Icon size={18} aria-hidden="true"/>{name}</button>)}
      </nav>
      <div className="ops-sidebar-footer"><ShieldCheck size={18} aria-hidden="true"/><div><strong>Local workspace</strong><span>Historical operating data</span></div></div>
    </aside>
    <div className="ops-console">
      <header className="ops-topbar">
        <div className="ops-top-status">
          <Status tone={canonical === "READY" && !health.error ? "positive" : "warning"}>{
            canonical === "RESTART_REQUIRED" ? "Canonical restart required" :
              canonical === "READY" && !health.error ? "Canonical data ready" :
                ready.error || health.error ? "Canonical data unavailable" : "Checking local data"
          }</Status>
          <Status tone={methods?.allocate_cuts ? "positive" : "warning"}>{methods?.allocate_cuts ? "Allocation connected" : "Allocation unavailable"}</Status>
        </div>
        <div className="ops-top-time"><CalendarDays size={16} aria-hidden="true"/><span className="ops-mono">{day || "—"}</span><span>·</span>
          {retrospective ? <span>Final historical record</span> : <span className="ops-mono">Cutoff {minuteLabel(minute)} IST</span>}</div>
      </header>
      <main id="ops-main" className="ops-main" tabIndex={-1}>
        <div className="ops-page-head">
          <div><h1>{title}</h1><p>{view === "control" ? "Assess a disruption, optimize the intervention and verify the result." : "Historical airline operations and decision support (independent student project)."}</p></div>
          <Status>Historical workspace</Status>
        </div>
        {ready.error && <Notice title="Canonical readiness check failed" tone="danger">
          {ready.error.message} <button type="button" className="ops-link" onClick={() => ready.refetch()}>Retry readiness</button>
        </Notice>}
        {ready.isPending && <Loading>Opening local operations data</Loading>}
        {health.error && <Notice title="Service status unavailable" tone="danger">{health.error.message} <button className="ops-link" type="button" onClick={() => health.refetch()}>Retry service check</button></Notice>}
        {canonical === "RESTART_REQUIRED" && <Notice title="Canonical inputs changed" tone="danger">Restart both local services to use the updated inputs.</Notice>}
        {eventCatalogue.error && view === "control" && <Notice title="Event catalogue unavailable">{eventCatalogue.error.message} You can select an operating day directly.</Notice>}
        {day && canonical !== "RESTART_REQUIRED" && <div className="ops-workspace-content" key={revision ?? "initial"}>
          <div className="ops-time-controls">
            <label>Operating date (IST)<input type="date" value={day} min={ready.data?.data.first_day} max={ready.data?.data.last_day}
              onChange={(e) => { if (e.target.value && e.target.validity.valid) chooseDay(e.target.value); }}/></label>
            {view !== "overview" && view !== "evidence" && <form className="ops-clock-form" onSubmit={(e) => {
              e.preventDefault();
              const [h, m] = nextMinute.split(":").map(Number);
              if (Number.isInteger(h) && Number.isInteger(m)) setMinute(h * 60 + m);
            }}>
              <label>{view === "network" ? "Forecast cutoff (IST)" : "Decision time (IST)"}<input type="time" value={nextMinute} required onChange={(e) => setNextMinute(e.target.value)}/></label>
              <button className="ops-button" type="submit">Set cutoff</button>
            </form>}
            {view === "replay" && <div className="ops-time-step">
              <button type="button" className="ops-button" disabled={minute === 0} onClick={() => {
                const previous = Math.max(0, minute - 60); setMinute(previous); setNextMinute(minuteLabel(previous));
              }}>−1 hour</button>
              <button type="button" className="ops-button" disabled={minute >= 1439} onClick={() => {
                const next = Math.min(1439, minute + 60); setMinute(next); setNextMinute(minuteLabel(next));
              }}>+1 hour</button>
            </div>}
          </div>
          {overview.error && <Notice title="Operating day unavailable" tone="danger">{overview.error.message}</Notice>}
          {(view === "network" || view === "replay") && <label className="ops-station-filter">Filter station<select value={stationOnDay} onChange={(e) => setStation(e.target.value)}>
            <option value="">All stations</option>{overview.data?.data.stations.map((code) => <option key={code}>{code}</option>)}
          </select></label>}
          {view === "control" && <Workbench day={day} minute={minute} station={stationOnDay} setStation={setStation}
            events={eventCatalogue.data?.data ?? []} eventId={eventId} chooseEvent={chooseEvent} overview={overview.data?.data}
            methods={methods} openReplay={() => changeView("replay")}/>}
          {view === "overview" && !overview.error && <><OverviewView data={overview.data?.data}/>{overview.data && <Provenance response={overview.data}/>}</>}
          {view === "network" && <Movements key={`${day}/${stationOnDay}`} day={day} station={stationOnDay} minute={minute} methods={methods}/>}
          {view === "replay" && <ReplayView key={`${day}/${stationOnDay}/${minute}`} day={day} station={stationOnDay} minute={minute} methods={methods}/>}
          {view === "evidence" && <Evidence day={day}/>}
        </div>}
      </main>
    </div>
  </div>;
}
