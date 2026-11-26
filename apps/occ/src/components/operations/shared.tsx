import type { ReactNode } from "react";
import { AlertCircle, CheckCircle2, ChevronLeft, ChevronRight, LoaderCircle } from "lucide-react";
import { human, timeIST, valueText, type Capability, type Constraint, type CoreDetails, type Envelope, type Flight } from "./operations-api";

export function Status({ children, tone = "neutral" }: { children: ReactNode; tone?: "neutral" | "warning" | "positive" | "danger" }) {
  return <span className={`ops-status ops-status-${tone}`}><i aria-hidden="true" />{children}</span>;
}

export function Notice({ title, children, tone = "warning" }: { title: string; children?: ReactNode; tone?: "warning" | "positive" | "danger" }) {
  const Icon = tone === "positive" ? CheckCircle2 : AlertCircle;
  return <div className={`ops-notice ops-status-${tone}`} role={tone === "danger" ? "alert" : undefined}>
    <Icon size={17} aria-hidden="true" /><div><strong>{title}</strong>{children && <div>{children}</div>}</div>
  </div>;
}

export function Loading({ children }: { children: ReactNode }) {
  return <p className="ops-loading" role="status"><LoaderCircle size={16} aria-hidden="true" /> {children}</p>;
}

export function Section({ title, hint, children, actions }: { title: string; hint?: string; children: ReactNode; actions?: ReactNode }) {
  return <section className="ops-panel"><div className="ops-panel-head"><div><h2>{title}</h2>{hint && <p>{hint}</p>}</div>{actions}</div><div className="ops-panel-body">{children}</div></section>;
}

export function Limits({ items }: { items: string[] }) {
  return items.length ? <ul className="ops-limits">{items.map((item) => <li key={item}>{item}</li>)}</ul> : null;
}

export function Provenance({ response }: { response: Envelope<unknown> }) {
  return <details className="ops-details">
    <summary>Data provenance and limitations</summary>
    <dl className="ops-facts">
      <dt>Basis</dt><dd>{human(response.provenance.basis)}</dd>
      <dt>Dataset version</dt><dd className="ops-mono">{response.provenance.dataset_version ?? "Unavailable"}</dd>
      <dt>Dataset revision</dt><dd className="ops-mono">{response.provenance.dataset_revision ?? "Unavailable"}</dd>
      <dt>Contract version</dt><dd className="ops-mono">{response.provenance.contract_version}</dd>
      {response.provenance.snapshot_id && <><dt>Snapshot</dt><dd className="ops-mono">{response.provenance.snapshot_id}</dd></>}
      <dt>Request ID</dt><dd className="ops-mono">{response.request_id}</dd>
    </dl><Limits items={response.limitations} />
  </details>;
}

export function Pagination({ total, offset, limit, setOffset }: { total: number; offset: number; limit: number; setOffset: (n: number) => void }) {
  return <div className="ops-pagination"><span aria-live="polite">{total ? `${offset + 1}–${Math.min(total, offset + limit)} of ${valueText(total)}` : "0 records"}</span>
    <button type="button" className="ops-icon" aria-label="Previous page" disabled={offset === 0} onClick={() => setOffset(offset - limit)}><ChevronLeft size={17}/></button>
    <button type="button" className="ops-icon" aria-label="Next page" disabled={offset + limit >= total} onClick={() => setOffset(offset + limit)}><ChevronRight size={17}/></button>
  </div>;
}

export function FlightTable({ rows, onFlight, rotation = false }: { rows: Flight[]; onFlight?: (flight: Flight) => void; rotation?: boolean }) {
  if (!rows.length) return <p className="ops-muted">No flights match the selected filters.</p>;
  return <div className="ops-table-scroll" tabIndex={0} role="region" aria-label="Flight records">
    <table className="ops-table"><thead><tr><th scope="col">Flight</th><th scope="col">Route</th><th scope="col">STD (IST)</th><th scope="col">ATD (IST)</th><th scope="col">Status</th><th scope="col">Aircraft</th><th scope="col">Dep. delay</th>{rotation && <th scope="col">Ground buffer</th>}</tr></thead>
      <tbody>{rows.map((flight) => <tr key={flight.leg_id}>
        <td className="ops-mono">{onFlight ? <button type="button" className="ops-link" onClick={() => onFlight(flight)} aria-label={`Inspect flight ${flight.flight_number}`}>{flight.flight_number}{flight.suffix}</button> : flight.flight_number}</td>
        <td className="ops-mono">{flight.origin} → {flight.destination}</td><td className="ops-mono">{timeIST(flight.std_utc)}</td><td className="ops-mono">{timeIST(flight.atd_utc)}</td>
        <td><Status tone={flight.status.toLowerCase() === "cancelled" ? "danger" : "neutral"}>{human(flight.status)}</Status></td>
        <td className="ops-mono">{flight.tail_id ?? "—"}</td><td className="ops-mono">{valueText(flight.departure_delay_min)}{flight.departure_delay_min != null && " min"}</td>
        {rotation && <td>{flight.connected_to_previous ? `${valueText(flight.scheduled_ground_min)} min` : "—"}</td>}
      </tr>)}</tbody>
    </table>
  </div>;
}

export function CoreState({ core }: { core: CoreDetails }) {
  if (core.status === "OK") return null;
  return <Notice title={human(core.status)} tone={core.status === "ABSTAIN" ? "warning" : "danger"}>
    {[core.error?.code ?? core.abstention?.reason_code, core.error?.message ?? core.abstention?.message].filter(Boolean).join(" · ")}
  </Notice>;
}

export function Constraints({ items }: { items: Constraint[] }) {
  return items.length > 0 ? <ul className="ops-constraints">{items.map((item, index) =>
    <li key={`${item.constraint_id}-${index}`}><Status tone={item.status === "SATISFIED" ? "positive" : item.status === "VIOLATED" ? "danger" : "warning"}>{human(item.status)}</Status>
      <span><strong>{human(item.constraint_id)}</strong><small>{human(item.basis)}{item.detail && ` · ${item.detail}`}</small></span></li>)}</ul> : <p className="ops-muted">The core supplied no constraint evaluations.</p>;
}

export function Capabilities({ items }: { items: Capability[] }) {
  return <ul className="ops-constraints">{items.map((item) =>
    <li key={item.capability_id}><Status tone={item.status === "AVAILABLE" ? "positive" : "warning"}>{human(item.status)}</Status>
      <span><strong>{human(item.capability_id)}</strong><small>{item.reason} {item.data_dependency}</small></span></li>)}</ul>;
}
