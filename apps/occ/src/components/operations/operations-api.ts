import { useQuery } from "@tanstack/react-query";

export type Envelope<T> = {
  request_id: string;
  status: string;
  provenance: { basis: string; dataset_version: string | null; dataset_revision: string | null; snapshot_id: string | null; contract_version: string };
  limitations: string[];
  context?: { flights?: Record<string, Pick<Flight, "flight_number" | "origin" | "destination" | "std_utc">>;
    load_factor_available?: boolean } | null;
  data: T;
};
export type Ready = { first_day: string; last_day: string; default_day: string };
export type Methods = Record<"forecast" | "allocate_cuts" | "reconstruct" | "simulate" | "recommend_recovery", boolean>;
export type Health = { canonical: "READY" | "UNAVAILABLE" | "RESTART_REQUIRED"; core: string; methods: Methods };
export type EventRecord = { id: string; start: string; end: string; peak: string; cancellations: number; stations: Record<string, number> };
export type Flight = {
  leg_id: string; flight_number: string; suffix?: string | null; origin: string; destination: string;
  std_utc: string | null; atd_utc: string | null; ata_utc: string | null; status: string; tail_id: string | null;
  departure_delay_min?: number | null; timestamp_quality?: string | null; tail_provenance: string;
  pax_booked?: number | null; pax_checked?: number | null; scheduled_ground_min?: number | null;
  connected_to_previous?: boolean; cancellation_reason_family?: string | null;
};
export type Page<T> = { items: T[]; total: number; offset: number; limit: number };
export type Replay = Page<Flight> & { counts: Record<string, number>; as_of_utc: string };
export type Overview = {
  scheduled: number; operated: number; cancelled: number; timed_departures: number; otp15_pct: number | null;
  median_delay_min: number | null; aircraft_observed: number; stations: string[];
  station_cancellations: { station: string; count: number }[];
  routes: { origin: string; destination: string; scheduled: number }[];
  delay_distribution: { label: string; count: number }[];
  timeline: { hour: number; scheduled: number; cancelled: number; timed: number; late: number }[];
};
export type Capability = { capability_id: string; status: string; reason: string; data_dependency: string | null };
export type CoreDetails = {
  status: string;
  error?: { code: string; message: string } | null;
  abstention?: { reason_code: string; message: string; missing_capabilities?: string[];
    details?: { finalists_not_beyond_noise?: { tail_stress_failed?: string; tail_inflated_improvement?: number;
      tail_deflated_improvement?: number }[] } } | null;
  audit?: { wall_ms: number; request_id: string; provenance: { model_versions: Record<string, string>; core_version: string } } | null;
};
export type Cost = { value: number; interpretation_id: string; explanation: string; recomputed_value: number | null;
  components: { term_id: string; label: string; value: number; semantic_status: string; detail?: Record<string, unknown> }[] };
export type Constraint = { constraint_id: string; status: string; basis: string; detail: string };
export type Unit = { unit_id: string; leg_ids: string[]; outstation: string; direction: string; pairing: string | null; load_factor_filled: boolean };
export type Plan = { rank: number; unit_ids: string[]; leg_ids: string[]; objective: Cost; ranking_scope: string; tie_with_rank: number | null };
export type Allocation = CoreDetails & {
  plans: Plan[]; units: Unit[]; constraints: Constraint[]; assumptions: string[]; optimality_scope: string;
  validation: { recompute_ok?: boolean; alternatives_exact?: boolean; alternatives_mode?: RankingMode;
    optimal_class_size?: string; optimum_is_unique?: boolean; tie_break?: string;
    quantisation?: { plan_error_bound: number; optimality_gap_bound: number; near_tie_ranks: number[] };
    verification?: {
    rank: number; passed: boolean; checks: { check_id: string; passed: boolean; detail: string }[];
  }[] }; capabilities: Capability[]; comparator: { name?: string; objective?: number | null; unit_ids?: string[]; optimum_minus_heuristic?: number };
  marginal_costs?: { group: string; cut_count: number; next_marginal_cost: number | null; last_marginal_cost: number | null }[];
};
export type Recovery = CoreDetails & { search?: { evaluations_completed: number; timed_out: boolean; wall_ms: number;
  candidates_generated: Record<string, number>; candidates_rejected: Record<string, number> } | null; plans: {
  rank: number; actions: { action_type: string; leg_ids: string[]; hold_minutes: number | null; rationale: string }[];
  objective: Cost; baseline_objective: Cost; improvement: number; explanation: string; constraints: Constraint[];
  scenario_stats?: { n_scenarios: number; total_delay_minutes: Record<string, number>; dependence_note: string } | null;
  verification: { passed: boolean; feasibility_scope: string; unknown_constraints: string[]; checks: { check_id: string; passed: boolean; detail: string }[] };
}[] };
export type Impact = { plan_unit_ids: string[]; baseline: Record<string, number>; scenario: Record<string, number>; warnings: string[];
  affected_leg_count: number; affected_legs: { leg_id: string; flight_number: string; origin: string; destination: string;
    std_utc: string; cancelled_by_action: boolean; baseline_dep_delay: number | null; scenario_dep_delay: number | null }[] };
export type ForecastInterval = {
  valid: boolean; lower: number; upper: number; level: number; method: string; marginal_only: boolean;
  validated_period: string | null; validated_coverage: number | null; calibration_version: string | null;
};
export type Forecast = CoreDetails & {
  forecasts: {
    leg_id: string; as_of_utc: string; model_id: string; model_version: string; horizon: string; recursion_depth: number;
    expected_dep_delay: number | null; expected_arr_delay: number | null; p_dep_delay_gt15: number | null;
    p_dep_delay_gt60: number | null; p_gt60_valid: boolean | null;
    confidence: string; valid: boolean; feature_availability: Record<string, string>; limitations: string[];
    fallback: { used?: boolean; reason?: string | null }; p_method: string | null;
    dep_interval: ForecastInterval | null; arr_interval: ForecastInterval | null;
    decomposition: { total: number; inherited: number; primary: number } | null;
  }[];
  abstained: { reason_code: string; message: string }[];
};
export type Decision = { day: string; as_of_utc: string };
export type RankingMode = "plans" | "values" | "allocations";
export type AllocationInput = Decision & { station: string; start_minute: number; end_minute: number; cut_target: number;
  unit_type: "CYCLE" | "LEG"; alternatives_mode?: RankingMode; tie_break?: "unit_id" | "latest_departure_first";
  excluded_unit_ids: string[]; mandatory_unit_ids: string[]; eligible_unit_ids: string[] | null };

export async function getOperations<T>(path: string, signal?: AbortSignal, body?: object): Promise<Envelope<T>> {
  const timeout = AbortSignal.timeout(body ? 25_000 : 12_000);
  const response = await fetch(`/api/v1/${path}`, {
    cache: "no-store",
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    ...(body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  }).catch((error: unknown) => {
    if (timeout.aborted) throw new Error("The local service timed out. Check its readiness before retrying.");
    if (signal?.aborted) throw error;
    throw new Error("The local service is unreachable. Check that both services are running.");
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || !result?.provenance) {
    throw new Error(result?.data?.message ?? "The local service returned an unexpected response.");
  }
  return result;
}

export function useOperations<T>(path: string | null, refetchInterval?: number) {
  return useQuery({ queryKey: ["operations", path], enabled: path !== null, retry: false,
    queryFn: ({ signal }) => getOperations<T>(path!, signal), refetchInterval });
}

export function dayQuery(path: string, day: string, params: Record<string, string | number> = {}) {
  return `${path}?${new URLSearchParams({ day, ...Object.fromEntries(Object.entries(params).map(([key, value]) => [key, String(value)])) })}`;
}

export function utcAt(day: string, minute: number) {
  return new Date(Date.parse(`${day}T00:00:00+05:30`) + minute * 60_000).toISOString();
}

const clock = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hourCycle: "h23", hour: "2-digit", minute: "2-digit" });
const numbers = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 1 });

export const timeIST = (value: string | null | undefined) => value ? clock.format(new Date(value)) : "—";
export const valueText = (value: number | null | undefined) => typeof value === "number" && Number.isFinite(value) ? numbers.format(value) : "—";
export const human = (value: string) => value.toLowerCase().replaceAll("_", " ");
export const minuteLabel = (minute: number) => `${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")}`;
export type LedgerEntry = { decision_id: string; recorded_at_utc: string; rank: number; snapshot_id: string; note: string;
  station: string | null; day: string | null; as_of_utc: string | null; cut_target: number | null; unit_type: string | null;
  start_minute: number | null; end_minute: number | null; objective: number | null; leg_count: number | null; comparator_objective: number | null };
