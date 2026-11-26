import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { dayQuery, getOperations, human, timeIST, useOperations, utcAt, valueText,
  type Capability, type Flight, type Methods, type Forecast, type Overview, type Page, type Replay } from "./operations-api";
import { Capabilities, CoreState, FlightTable, Limits, Loading, Notice, Pagination, Provenance, Section, Status } from "./shared";

export function OverviewView({ data }: { data?: Overview }) {
  if (!data) return <Loading>Loading observed operations</Loading>;
  const max = Math.max(1, ...data.timeline.map((point) => point.scheduled));
  return <>
    <Section title="Observed operating day" hint="Full-day historical outcomes. Departure OTP uses departures with usable timestamps.">
      <div className="ops-inline-metrics">
        {[["Scheduled", data.scheduled], ["Operated", data.operated], ["Cancelled", data.cancelled], ["Aircraft observed", data.aircraft_observed]].map(([label, value]) =>
          <div key={label}><small>{label}</small><strong>{valueText(Number(value))}</strong></div>)}
        <div><small>Departure OTP15</small><strong>{data.otp15_pct == null ? "—" : `${valueText(data.otp15_pct)}%`}</strong></div>
        <div><small>Timed departures</small><strong>{valueText(data.timed_departures)}</strong></div>
      </div>
    </Section>
    <div className="ops-workspace">
      <Section title="Departure schedule" hint="Bars show scheduled departure volume by IST hour, with recorded cancellations in coral.">
        <div className="ops-histogram" aria-label="Hourly departure volume" role="img">
          {data.timeline.map((slot) => <div key={slot.hour} title={`${slot.hour}:00: ${slot.scheduled} scheduled, ${slot.cancelled} cancelled`}>
            <i style={{ height: `${100 * slot.scheduled / max}%` }}><b style={{ height: `${100 * slot.cancelled / Math.max(1, slot.scheduled)}%` }}/></i>
          </div>)}
        </div><div className="ops-axis ops-mono"><span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>23:59</span></div>
        <details className="ops-details"><summary>Hourly data</summary>
          <SimpleTable headers={["Hour", "Scheduled", "Cancelled", "Departures >15 min late"]}
            rows={data.timeline.map((item) => [`${item.hour}:00`, item.scheduled, item.cancelled, item.late])}/>
        </details>
      </Section>
      <Section title="Disruption concentration" hint="Stations with the most recorded departure cancellations.">
        {data.station_cancellations.length ? <SimpleTable headers={["Station", "Cancellations"]} rows={data.station_cancellations.map((item) => [item.station, item.count])}/> :
          <p className="ops-muted">No cancellations are recorded on this day.</p>}
      </Section>
    </div>
    <div className="ops-workspace">
      <Section title="Busiest routes"><SimpleTable headers={["Route", "Scheduled"]} rows={data.routes.map((row) => [`${row.origin} → ${row.destination}`, row.scheduled])}/></Section>
      <Section title="Departure delays"><SimpleTable headers={["Delay", "Departures"]} rows={data.delay_distribution.map((row) => [row.label, row.count])}/></Section>
    </div>
  </>;
}

export function Movements({ day, station, minute, methods }: { day: string; station: string; minute: number; methods?: Methods }) {
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Flight>();
  const [cancelled, setCancelled] = useState(false);
  const [delaySort, setDelaySort] = useState(false);
  const [tail, setTail] = useState("");
  const [tailSearch, setTailSearch] = useState("");
  const [tailOffset, setTailOffset] = useState(0);
  const [tab, setTab] = useState<"flights" | "aircraft" | "station">("flights");
  const flights = useOperations<Page<Flight>>(tab === "flights" ? dayQuery("flights", day, {
    search, offset, sort: delaySort ? "delay" : "schedule", ...(station ? { station } : {}), ...(cancelled ? { cancelled: "true" } : {}),
  }) : null);
  const aircraft = useOperations<Page<{ tail: string; legs: number; aircraft_type: string | null; first_station: string; last_station: string }>>(
    tab === "aircraft" && !tail ? dayQuery("aircraft", day, { search: tailSearch, offset: tailOffset }) : null);
  const rotation = useOperations<{ items: Flight[] }>(tab === "aircraft" && tail ? dayQuery("aircraft", day, { tail }) : null);
  const stationData = useOperations<{ departures: Overview; curfew_records: Record<string, string | boolean | null>[];
    crew_qualification_counts: { aircraft_type: string; code: string; distinct_crew: number }[] }>(
    tab === "station" && station ? dayQuery(`stations/${station}`, day) : null);
  return <Section title="Network and movements" hint="Inspect observed flights, aircraft rotations and reported station references.">
    <Notice title="Final recorded outcomes">This historical view includes events after the selected decision time. Use Historical replay for the cutoff-masked decision state.</Notice>
    <div className="ops-mode-switch" role="group" aria-label="Network view">
      {(["flights", "aircraft", "station"] as const).map((item) =>
        <button type="button" key={item} aria-pressed={tab === item}
          onClick={() => { setTab(item); setSelected(undefined); }}>{item[0].toUpperCase() + item.slice(1)}</button>)}
    </div>
    {tab === "flights" && <>
      <div className="ops-fields">
        <label>Find a flight<input type="search" placeholder="Flight, station or aircraft" value={search} maxLength={30}
          onChange={(e) => { setSearch(e.target.value); setOffset(0); setSelected(undefined); }}/></label>
        <label>Order<select value={delaySort ? "delay" : "schedule"} onChange={(e) => { setDelaySort(e.target.value === "delay"); setOffset(0); }}>
          <option value="schedule">Scheduled departure</option><option value="delay">Longest departure delay</option></select></label>
        <label className="ops-check"><input type="checkbox" checked={cancelled} onChange={(e) => { setCancelled(e.target.checked); setOffset(0); setSelected(undefined); }}/> Cancellations only</label>
      </div>
      {flights.isFetching && <Loading>Loading flights</Loading>}
      {flights.error && <Notice title="Flights unavailable" tone="danger">{flights.error.message}</Notice>}
      {flights.data && <>
        <FlightTable rows={flights.data.data.items} onFlight={setSelected}/>
        <Pagination {...flights.data.data} setOffset={setOffset}/>
        <Provenance response={flights.data}/>
      </>}
      {selected && <div className="ops-result"><h3>Flight {selected.flight_number} · {selected.origin} to {selected.destination}</h3>
        <dl className="ops-facts">
          <dt>Actual arrival (IST)</dt><dd>{timeIST(selected.ata_utc)}</dd>
          <dt>Registration basis</dt><dd>{human(selected.tail_provenance)}</dd>
          <dt>Timestamp confidence</dt><dd>{selected.timestamp_quality ? human(selected.timestamp_quality) : "Unclassified"}</dd>
          <dt>Booked passengers</dt><dd>{valueText(selected.pax_booked)}</dd>
          <dt>Checked-in passengers</dt><dd>{valueText(selected.pax_checked)}</dd>
          {selected.cancellation_reason_family && <><dt>Historical reason family</dt><dd>{selected.cancellation_reason_family}</dd></>}
        </dl>
        {selected.tail_id && <button type="button" className="ops-button" onClick={() => { setTail(selected.tail_id!); setTab("aircraft"); setSelected(undefined); }}>Open observed rotation</button>}
        <Prediction key={`${selected.leg_id}/${minute}`} day={day} minute={minute} flight={selected} methods={methods}/>
      </div>}
    </>}
    {tab === "aircraft" && <>
      {tail && <button type="button" className="ops-button" onClick={() => setTail("")}>Back to aircraft</button>}
      {!tail && <label>Find aircraft<input type="search" value={tailSearch} maxLength={24} onChange={(e) => { setTailSearch(e.target.value); setTailOffset(0); }}/></label>}
      {(aircraft.isFetching || rotation.isFetching) && <Loading>Loading observed aircraft</Loading>}
      {(aircraft.error || rotation.error) && <Notice title="Aircraft unavailable" tone="danger">{(aircraft.error || rotation.error)?.message}</Notice>}
      {aircraft.data && !tail && <>
        <SimpleTable headers={["Registration", "Type", "Route span", "Legs"]} rows={aircraft.data.data.items.map((item) => [
          <button type="button" key={item.tail} className="ops-link ops-mono" onClick={() => setTail(item.tail)}>{item.tail}</button>,
          item.aircraft_type ?? "—", `${item.first_station} → ${item.last_station}`, item.legs,
        ])}/><Pagination {...aircraft.data.data} setOffset={setTailOffset}/>
      </>}
      {rotation.data && <div className="ops-result"><h3>Rotation · {tail}</h3>
        <ol className="ops-rotation" aria-label="Observed aircraft flight sequence">
          {rotation.data.data.items.map((item, index) => <li key={item.leg_id}>
            <small>{index === 0 ? "First observed leg" : item.connected_to_previous
              ? `${valueText(item.scheduled_ground_min)} min scheduled ground time` : "Sequence gap"}</small>
            <button type="button" className="ops-button" onClick={() => setSelected(item)}>
              <span className="ops-mono">{item.origin} → {item.destination}</span>
              <span>{item.flight_number} · {timeIST(item.std_utc)}</span>
            </button>
          </li>)}
        </ol>
        <FlightTable rows={rotation.data.data.items} rotation onFlight={setSelected}/>
        {selected && <Prediction key={`${selected.leg_id}/${minute}`} day={day} minute={minute} flight={selected} methods={methods}/>}
        <Provenance response={rotation.data}/></div>}
    </>}
    {tab === "station" && <>
      {!station && <p>Select a station in the disruption workbench.</p>}
      {stationData.isFetching && <Loading>Loading station reference</Loading>}
      {stationData.error && <Notice title="Station records unavailable" tone="danger">{stationData.error.message}</Notice>}
      {stationData.data && <>
        <p>{station} · {stationData.data.data.departures.scheduled} scheduled departures · {stationData.data.data.departures.cancelled} cancellations</p>
        <h3>Curfew reference records</h3>
        <SimpleTable headers={["From", "To", "Weekdays", "Start", "End", "Departure", "Arrival"]} rows={stationData.data.data.curfew_records.map((row) =>
          [row.start_date, row.end_date, row.weekdays, row.start_time, row.end_time, row.applies_dep, row.applies_arr].map((item) => typeof item === "boolean" ? item ? "Yes" : "No" : item ?? "—"))}/>
        <h3>Crew qualification counts</h3>
        <SimpleTable headers={["Aircraft type", "Qualification code", "Distinct crew"]} rows={stationData.data.data.crew_qualification_counts.map((row) =>
          [row.aircraft_type, row.code, row.distinct_crew])}/><Provenance response={stationData.data}/>
      </>}
    </>}
  </Section>;
}

function Prediction({ day, flight, minute, methods }: { day: string; flight: Flight; minute: number; methods?: Methods }) {
  const [useInferred, setUseInferred] = useState(false);
  const enabled = Boolean(methods?.forecast);
  const forecast = useMutation({ mutationFn: (cutoff: number) => getOperations<Forecast>("forecast", undefined, {
    day, as_of_utc: utcAt(day, cutoff), leg_ids: [flight.leg_id],
    use_inferred_tails: cutoff > 0 && useInferred && Boolean(methods?.reconstruct),
  }) });
  return <div className="ops-result"><h3>Delay forecast · {flight.flight_number}</h3>
    <p className="ops-muted">Request a forecast at day open or at the selected historical decision time. The panel shows the latest request and its cutoff.</p>
    {methods?.reconstruct && <label className="ops-check">
      <input type="checkbox" checked={useInferred} disabled={forecast.isPending} onChange={(event) => {
        setUseInferred(event.target.checked); forecast.reset();
      }}/> Include confident inferred assignments at decision time
    </label>}
    <div className="ops-actions">
      <button type="button" className="ops-button" disabled={!enabled || forecast.isPending} onClick={() => forecast.mutate(0)}>Request day-open forecast</button>
      <button type="button" className="ops-button" disabled={!enabled || forecast.isPending} onClick={() => forecast.mutate(minute)}>Forecast at decision time</button>
    </div>
    {!enabled && <Notice title="Forecast serving unavailable">The shared core forecast method is unavailable in this session.</Notice>}
    {forecast.isPending && <Loading>Requesting delay forecast</Loading>}
    {forecast.error && <Notice title="Forecast request failed" tone="danger">{forecast.error.message}</Notice>}
    {forecast.data && <>
      <CoreState core={forecast.data.data} />
      {forecast.data.data.forecasts.map((item) => <div className="ops-result" key={item.leg_id}>
        <Status tone={item.valid ? "positive" : "warning"}>{item.valid ? `${human(item.confidence)} confidence` : "Forecast unavailable"}</Status>
        <dl className="ops-facts">
          <dt>Forecast cutoff</dt><dd>{timeIST(item.as_of_utc)} IST</dd>
          <dt>Horizon and depth</dt><dd>{item.horizon} · {item.recursion_depth}</dd>
          <dt>Model and fingerprint</dt><dd className="ops-mono">{item.model_id} · {item.model_version}</dd>
          <dt>Expected departure delay</dt><dd>{item.valid && item.expected_dep_delay != null ? `${valueText(item.expected_dep_delay)} min` : "Unavailable"}</dd>
          <dt>Expected arrival delay</dt><dd>{item.valid && item.expected_arr_delay != null ? `${valueText(item.expected_arr_delay)} min` : "Unavailable"}</dd>
          <dt>Departure &gt;15 min late</dt><dd>{item.valid && item.p_dep_delay_gt15 != null ? `${valueText(100 * item.p_dep_delay_gt15)}% · ${item.p_method ?? ""}` : "Unavailable"}</dd>
          <dt>Departure &gt;60 min late</dt><dd>{item.valid && item.p_gt60_valid === true && item.p_dep_delay_gt60 != null
            ? `${valueText(100 * item.p_dep_delay_gt60)}% · validated for this historical calibration cell`
            : item.p_gt60_valid === false ? "Unvalidated for this calibration cell" : "Unavailable"}</dd>
          {item.valid && ([["Departure interval", item.dep_interval], ["Arrival interval", item.arr_interval]] as const).map(([name, interval]) =>
            interval?.valid && <div className="ops-workspace-content" key={name}><dt>{name}</dt><dd>
              {valueText(interval.lower)} to {valueText(interval.upper)} min · {valueText(100 * interval.level)}% nominal
              {interval.marginal_only ? " per leg" : ""}
              {interval.validated_coverage != null && <> · {valueText(100 * interval.validated_coverage)}% validated</>}
              {interval.validated_period && <> · {interval.validated_period}</>}
              {interval.calibration_version && <small> · {interval.calibration_version}</small>}
            </dd></div>)}
          {item.decomposition && item.valid && <><dt>Delay components</dt><dd>{valueText(item.decomposition.total)} min total · {valueText(item.decomposition.inherited)} inherited · {valueText(item.decomposition.primary)} primary</dd></>}
          {item.fallback?.reason && <><dt>Fallback reason</dt><dd>{item.fallback.reason}</dd></>}
        </dl>
        {item.horizon === "H0" && <p className="ops-muted">Schedule and prior-history baseline. Current disruption observations are unavailable to this forecast horizon.</p>}
        <Limits items={item.limitations}/>
        <details className="ops-details"><summary>Feature availability</summary>
          <SimpleTable headers={["Feature", "Availability"]} rows={Object.entries(item.feature_availability).map(([key, value]) => [human(key), human(value)])}/>
        </details></div>)}
      <Limits items={forecast.data.data.abstained.map((item) => `${item.reason_code} · ${item.message}`)}/><Provenance response={forecast.data}/>
    </>}
  </div>;
}

export function ReplayView({ day, station, minute, methods }: { day: string; station: string; minute: number; methods?: Methods }) {
  const [offset, setOffset] = useState(0);
  const [mode, setMode] = useState<"reconstructed" | "observed">("reconstructed");
  const [flight, setFlight] = useState<Flight>();
  const asOf = utcAt(day, minute);
  const source = useOperations<Replay>(dayQuery(mode === "reconstructed" ? "replay" : "flights", day, {
    ...(mode === "reconstructed" ? { as_of_utc: asOf } : { cancelled: "true" }), ...(station ? { station } : {}), offset,
  }));
  const reconstruction = useMutation({ mutationFn: () => getOperations<{
    status: string; confidence_threshold: number; notes: string[];
    assignments: { leg_id: string; tail_id: string | null; provenance: string; confidence: number | null; abstained: boolean; method: string }[];
  }>("reconstruct", undefined, { day, as_of_utc: asOf }) });
  const [assignOffset, setAssignOffset] = useState(0);
  return <Section title="Historical replay" hint="Use the decision-time control above to move through the operating day.">
    <div className="ops-mode-switch" role="group" aria-label="Replay data basis">
      <button type="button" aria-pressed={mode === "reconstructed"} onClick={() => { setMode("reconstructed"); setOffset(0); setFlight(undefined); }}>Decision-time state</button>
      <button type="button" aria-pressed={mode === "observed"} onClick={() => { setMode("observed"); setOffset(0); setFlight(undefined); }}>Observed cancellations</button>
    </div>
    {mode === "observed" && <Notice title="Final recorded cancellations">This view includes cancellations recorded after the selected decision time.</Notice>}
    {source.isFetching && <Loading>Loading replay records</Loading>}
    {source.error && <Notice title="Replay unavailable" tone="danger">{source.error.message}</Notice>}
    {source.data && <>
      {mode === "reconstructed" && <div className="ops-inline-metrics">
        {["SCHEDULED", "DEPARTED", "ARRIVED", "CANCELLED"].map((status) =>
          <div key={status}><small>{human(status)}</small><strong>{valueText(source.data!.data.counts[status] ?? 0)}</strong></div>)}</div>}
      <FlightTable rows={source.data.data.items} onFlight={mode === "reconstructed" ? setFlight : undefined}/>
      <Pagination {...source.data.data} setOffset={setOffset}/><Provenance response={source.data}/>
    </>}
    {flight && <Prediction key={flight.leg_id} day={day} minute={minute} flight={flight} methods={methods}/>}
    <div className="ops-result">
      <h3>Tail reconstruction</h3>
      <button className="ops-button" type="button" disabled={!methods?.reconstruct || reconstruction.isPending} onClick={() => {
        setAssignOffset(0); reconstruction.mutate();
      }}>Evaluate missing assignments</button>
      {!methods?.reconstruct && <p className="ops-muted">Core reconstruction is unavailable. Visible registrations come from observed departures.</p>}
      {reconstruction.isPending && <Loading>Evaluating missing assignments</Loading>}
      {reconstruction.error && <Notice title="Reconstruction failed" tone="danger">{reconstruction.error.message}</Notice>}
      {reconstruction.data && <>
        <CoreState core={reconstruction.data.data}/>
        <Limits items={reconstruction.data.data.notes}/>
        <p className="ops-muted">The assignment score is an uncalibrated ranking signal on a scale from 0 to 1.</p>
        <SimpleTable headers={["Flight", "Aircraft", "Provenance", "Assignment score"]} rows={
          reconstruction.data.data.assignments.slice(assignOffset, assignOffset + 25).map((record) => {
            const flight = reconstruction.data.context?.flights?.[record.leg_id];
            return [flight ? `${flight.flight_number} · ${flight.origin} → ${flight.destination} · ${timeIST(flight.std_utc)} IST` : "—",
              record.tail_id ?? "—", record.abstained ? "Abstained" : human(record.provenance),
              record.confidence == null ? "—" : record.confidence.toFixed(2)];
          })}/>
        <Pagination total={reconstruction.data.data.assignments.length} limit={25} offset={assignOffset} setOffset={setAssignOffset}/>
      </>}
    </div>
  </Section>;
}

const TOPICS: Record<string, string> = { readiness: "Capability readiness", benchmark: "Model benchmarks and calibration", reconstruction: "Reconstruction and validation",
  optimization: "Optimization verification", simulator: "Propagation and replay", performance: "Research performance", requirements: "Additional data requirements" };

export function Evidence({ day }: { day: string }) {
  const [topic, setTopic] = useState("readiness");
  const evidence = useOperations<{ markdown: string }>(`research?topic=${topic}`);
  const capabilities = useOperations<{ features: Capability[]; operations: Record<string, string> }>("capabilities");
  const quality = useOperations<{ timestamp_quality: Record<string, number>; passenger_status: Record<string, number> }>(dayQuery("quality", day));
  const models = useOperations<{ models: { model_id: string; version: string | null; fingerprint: string | null; status: string }[];
    serving_connected: boolean }>("models");
  const reliability = useOperations<{
    coverage: { coverage: number; coverage_y_ge60: number; coverage_y_ge180: number };
    p60_condition_groups: number; p60_miscalibrated_groups: number; p60_evaluated_cells: number; p60_valid_cells: number;
    recovery_calls: number; recovery_plans: number; recovery_abstentions: Record<string, number>;
    recovery_exante_candidates: number; recovery_single_cycles: number; recovery_multi_cycle_subsets: number;
    recovery_exante_positive_both: number; recovery_hindsight_positive_snapshots: number;
  }>("reliability");
  return <>
    <Section title="Capability availability" hint="Missing inputs and current core connections.">
      {capabilities.isFetching && <Loading>Loading capability registry</Loading>}
      {capabilities.error && <Notice title="Capability registry unavailable" tone="danger">{capabilities.error.message}</Notice>}
      {capabilities.data && <>
        <SimpleTable headers={["Operation", "Service status"]} rows={Object.entries(capabilities.data.data.operations).map(([key, value]) => [human(key), human(value)])}/>
        <Capabilities items={capabilities.data.data.features}/>
      </>}
    </Section>
    <Section title="Forecast model artifacts" hint="Registry versions and feature fingerprint checks.">
      {models.isFetching && <Loading>Checking local model metadata</Loading>}
      {models.error && <Notice title="Model registry unavailable">{models.error.message}</Notice>}
      {models.data && <><p>Forecast service {models.data.data.serving_connected ? "connected" : "unavailable"}.</p>
        <SimpleTable headers={["Model", "Version", "Fingerprint", "Artifact status"]} rows={models.data.data.models.map((model) =>
          [model.model_id, model.version ?? "—", model.fingerprint ?? "—", human(model.status)])}/></>}
    </Section>
    <Section title="Data quality" hint="Canonical timestamp classes and passenger-record coverage for the operating day.">
      {quality.isFetching && <Loading>Loading data quality</Loading>}
      {quality.error && <Notice title="Quality records unavailable" tone="danger">{quality.error.message}</Notice>}
      {quality.data && <><div className="ops-workspace">
        <SimpleTable headers={["Timestamp class", "Records"]} rows={Object.entries(quality.data.data.timestamp_quality).map(([key, value]) => [human(key), value])}/>
        <SimpleTable headers={["Passenger status", "Records"]} rows={Object.entries(quality.data.data.passenger_status).map(([key, value]) => [human(key), value])}/>
      </div><Provenance response={quality.data}/></>}
    </Section>
    <Section title="Severe-delay and recovery reliability" hint="Historical evidence from the targeted core investigations.">
      {reliability.isFetching && <Loading>Loading reliability evidence</Loading>}
      {reliability.error && <Notice title="Reliability evidence unavailable" tone="danger">{reliability.error.message}</Notice>}
      {reliability.data && (() => {
        const evidence = reliability.data.data;
        return <>
          <Notice title="Fresh-data validation required">Seasonal shifts limit severe-delay forecasts. A probability above 60 minutes is shown only for historically validated calibration cells.</Notice>
          <SimpleTable headers={["80% nominal interval, F4", "Observed coverage"]} rows={[
            ["All assessed delays", `${valueText(evidence.coverage.coverage * 100)}%`],
            ["Actual delay at least 60 minutes", `${valueText(evidence.coverage.coverage_y_ge60 * 100)}%`],
            ["Actual delay at least 180 minutes", `${valueText(evidence.coverage.coverage_y_ge180 * 100)}%`],
          ]}/>
          <p>{evidence.p60_miscalibrated_groups} of {evidence.p60_condition_groups} F3 condition groups were miscalibrated. {evidence.p60_valid_cells} of {evidence.p60_evaluated_cells} serving cells met the reliability rule on both folds.</p>
          <h3>Experimental recovery and bidirectional stress</h3>
          <p>The core doubles exceedance probabilities past the 75th percentile in one test and halves exceedance probabilities past the median in the other. A finalist must pass both on the hold-out draws.</p>
          <p>Benchmark E-CORE-07j produced {evidence.recovery_plans} plans from {evidence.recovery_calls} network runs. No real-day finalist reached the tail-stress stage in that benchmark.</p>
          <SimpleTable headers={["Benchmark abstention", "Runs"]} rows={Object.entries(evidence.recovery_abstentions).map(([reason, count]) => [human(reason), count])}/>
          <p>{valueText(evidence.recovery_exante_positive_both)} of {valueText(evidence.recovery_exante_candidates)} investigated candidates were positive on both ex-ante draw sets. The sample contained {valueText(evidence.recovery_single_cycles)} individual cycles and {valueText(evidence.recovery_multi_cycle_subsets)} multi-cycle combinations. Positive individual cycles appeared in hindsight in {evidence.recovery_hindsight_positive_snapshots} snapshots.</p>
          <Provenance response={reliability.data}/>
        </>;
      })()}
    </Section>
    <Section title="Phase II evidence" hint="Research on the previously inspected historical extract.">
      <label>Evidence topic<select value={topic} onChange={(e) => setTopic(e.target.value)}>
        {Object.entries(TOPICS).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
      </select></label>
      {evidence.isFetching && <Loading>Loading the local report</Loading>}
      {evidence.error && <Notice title="Report unavailable" tone="danger">{evidence.error.message}</Notice>}
      {evidence.data && <article className="ops-research" aria-label="Phase II report"><Report source={evidence.data.data.markdown}/><Provenance response={evidence.data}/></article>}
    </Section>
  </>;
}

function SimpleTable({ headers, rows }: { headers: string[]; rows: (React.ReactNode)[][] }) {
  return rows.length ? <div className="ops-table-scroll" role="region" aria-label={headers.join(", ")} tabIndex={0}>
    <table className="ops-table"><thead><tr>{headers.map((header) => <th scope="col" key={header}>{header}</th>)}</tr></thead>
      <tbody>{rows.map((row, index) => <tr key={index}>{row.map((cell, column) => <td key={column}>{cell}</td>)}</tr>)}</tbody></table>
  </div> : <p className="ops-muted">No records available.</p>;
}

function Report({ source }: { source: string }) {
  const lines = source.split(/\r?\n/);
  const output: React.ReactNode[] = [];
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index].trim();
    if (!line) continue;
    if (/^#+ /.test(line)) {
      output.push(<h3 key={index}>{line.replace(/^#+ /, "")}</h3>);
    } else if (line.startsWith("|") && /^\|\s*[:\-]/.test(lines[index + 1] ?? "")) {
      const columns = (row: string) => row.trim().slice(1, -1).split("|").map((item) => item.trim());
      const headers = columns(line);
      const rows: string[][] = [];
      const key = index;
      index += 2;
      while (index < lines.length && lines[index].trim().startsWith("|")) {
        rows.push(columns(lines[index]));
        index += 1;
      }
      index -= 1;
      output.push(<SimpleTable key={key} headers={headers} rows={rows}/>);
    } else {
      output.push(<p key={index}>{line.replace(/\*\*([^*]+)\*\*/g, "$1")}</p>);
    }
  }
  return output;
}
