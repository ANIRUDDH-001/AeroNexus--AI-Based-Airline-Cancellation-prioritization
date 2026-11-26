"""R2 aircraft reconstruction (E-P2-W3-01). Builds on R1 (recon.py) with:
  masks   : single, roundtrip, mass (random 15% in round trips, = R1 proxy), closure (ALL round trips between a
            station and 2-3 spokes that day: spatially correlated, mimics destination closure), segment (a tail's
            last 3-4 legs of the day: rotation-segment loss)
  methods : R1 R_global (reference); R2_global = R_global + aircraft-family compatibility (unit planned type family
            == tail's family that day; decision-time-known) + idle-slack term; top-k candidate lists from posterior
            scores; confidence = posterior of the assigned tail (softmax over candidate costs)
  metrics : exact accuracy, coverage, conditional accuracy, top-1/2/3 coverage, candidate-set size, ECE of the
            confidence, accuracy at coverage 50/80/100 % (abstention curve), runtime per day.
  pairing : out-and-back pairing validation on operated legs: earliest-eligible return (O1 rule) vs
            same-tail truth, by station size.
Truth = OPERATED tail of masked operated legs (not the planned tail; planned assignments unavailable, R-001).
Prospective/retrospective: R_global uses the day's remaining legs (retrospective state of the rest of the day).
"""
from __future__ import annotations
import sys, pathlib, json, time
import numpy as np, pandas as pd
from scipy.optimize import linear_sum_assignment
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import os
import ledger, runtime, recon  # noqa: E402
SMOKE = os.environ.get("SMOKE") == "1"

ROOT = runtime.ROOT; OUT = ROOT / "experiments/R2_reconstruction"; OUT.mkdir(parents=True, exist_ok=True)
RNG = np.random.default_rng(20261126); JOB = "J-W3-r2" + ("-smoke" if os.environ.get("SMOKE") == "1" else "")
fam = lambda t: (str(t)[:2] if isinstance(t, str) else "NA")  # noqa: E731  '32'=A32x, 'AT'=ATR, '73'=B737


def load():
    L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet", columns=["record_id", "date", "flt", "dep", "arr", "std_utc", "sta_utc", "reg",
                        "movement_class", "is_final_movement", "ac_type_planned", "ac_type_assigned"])
    for c in ("std_utc", "sta_utc"):
        L[c] = L[c].dt.tz_convert("UTC").dt.tz_localize(None)
    L["date"] = pd.to_datetime(L.date)
    op = L[L.movement_class.isin(["operated", "diverted"]) & L.reg.notna() & L.is_final_movement].sort_values(["reg", "std_utc"]).reset_index(drop=True)
    cn = L[L.movement_class.eq("cancelled")]
    return op, cn


def make_units(day, kind):
    by_tail = {t: g.index.to_list() for t, g in day.groupby("reg")}
    if kind in ("single", "roundtrip", "mass"):
        recon.RNG = RNG
        return recon.make_units(day, kind, 40)
    if kind == "segment":
        tails = [t for t, ix in by_tail.items() if len(ix) >= 5]; units = []
        for t in RNG.choice(tails, size=min(15, len(tails)), replace=False):
            ix = by_tail[t]; n = int(RNG.integers(3, 5)); units.append(ix[-n:])
        return units
    if kind == "closure":  # all round trips between station s and a few of its spokes
        hubs = day.dep.value_counts(); s = hubs.index[int(RNG.integers(0, min(8, len(hubs))))]
        spokes = day[day.dep.eq(s)].arr.value_counts(); spokes = spokes[spokes >= 1].index.to_list()
        X = set(RNG.choice(spokes, size=min(3, len(spokes)), replace=False)); units = []
        for t, ix in by_tail.items():
            g = day.loc[ix]; i = 0
            while i < len(ix) - 1:
                a, b = g.iloc[i], g.iloc[i + 1]
                if a.dep == s and a.arr in X and b.dep == a.arr and b.arr == s:
                    units.append([ix[i], ix[i + 1]]); i += 2
                else:
                    i += 1
        return units
    raise ValueError(kind)


def solve_day(day, units, prior, key_reg, d, use_type):
    masked = sorted(i for u in units for i in u); rem = day.drop(index=masked)
    W = recon.windows(rem, None).reset_index(drop=True)
    tail_fam = rem.groupby("reg").ac_type_assigned.agg(lambda s: fam(s.mode().iloc[0]) if len(s.dropna()) else "NA")
    W["fam"] = W.reg.map(tail_fam)
    rem_key = dict(zip(zip(rem.flt, rem.dep), rem.reg)); rem_std = dict(zip(zip(rem.flt, rem.dep), rem.std_utc))
    out, cost_rows = [], []
    for ui, u in enumerate(units):
        U = day.loc[u]; f0 = U.iloc[0]
        pw = key_reg.get((f0.flt, f0.dep, d - pd.Timedelta(days=7))); pl = None; pp = prior.get((f0.flt, f0.dep))
        if pp is not None and pp in rem_key and rem_std[pp] < f0.std_utc:
            pl = rem_key[pp]
        ok = recon.fits(W, U)
        if use_type:
            ok &= W.fam.eq(fam(f0.ac_type_planned)) | W.fam.eq("NA")
        cand = W[ok]
        for wi, r in cand.iterrows():
            pr = 0.05 + 0.6 * (r.reg == pl) + 0.35 * (r.reg == pw)
            slack = ((min(r.free_to, pd.Timestamp("2100-01-01")) - U.sta_utc.iloc[-1]).total_seconds() / 60) if r.free_to.year < 2100 else 600
            c = -np.log(pr) + (0.002 * min(slack, 600) if use_type else 0.0)
            cost_rows.append((ui, wi, r.reg, c))
        out.append(dict(truth=U.reg.iloc[0], n_legs=len(u), cand_tails=list(dict.fromkeys(cand.reg))))
    if not cost_rows:
        return out
    cr = pd.DataFrame(cost_rows, columns=["u", "w", "reg", "c"])
    # posterior per unit over candidate tails (min cost per tail), softmax
    for ui, g in cr.groupby("u"):
        t = g.groupby("reg").c.min().sort_values(); p = np.exp(-(t - t.iloc[0])); p /= p.sum()
        out[ui]["ranked"] = list(t.index[:3]); out[ui]["post"] = dict(zip(t.index, p))
    uidx = {v: i for i, v in enumerate(sorted(cr.u.unique()))}; widx = {v: i for i, v in enumerate(sorted(cr.w.unique()))}
    BIG = 1e6; M = np.full((len(uidx), len(widx) + len(uidx)), BIG); M[:, len(widx):] = BIG
    np.fill_diagonal(M[:, len(widx):], 50.0)
    for r in cr.itertuples():
        M[uidx[r.u], widx[r.w]] = min(M[uidx[r.u], widx[r.w]], r.c)
    rr, cc = linear_sum_assignment(M); inv_u = {i: v for v, i in uidx.items()}; wreg = W.reg.to_dict(); inv_w = {i: v for v, i in widx.items()}
    for a, b in zip(rr, cc):
        if b < len(widx) and M[a, b] < BIG:
            reg = wreg[inv_w[b]]; out[inv_u[a]]["assigned"] = reg; out[inv_u[a]]["conf"] = out[inv_u[a]]["post"].get(reg, 0.0)
    return out


def main():
    with runtime.Job(JOB, "E-P2-W3-01", None, "day-kind units", ["experiments/R2_reconstruction/summary.json"], 2400, 3000) as job:
        op, cn = load(); job.beat(stage="loaded")
        key_reg, pairs = recon.history_tables(op)
        cpd = cn.groupby(pd.to_datetime(cn.date)).size()
        days_all = sorted(op.date.unique()); elig = [d for d in days_all if d >= days_all[0] + pd.Timedelta(days=35)]
        dis = [d for d in cpd.sort_values(ascending=False).index if d in set(elig)][:(1 if SMOKE else 20)]
        quiet = [d for d in elig if cpd.get(d, 0) < 10]; normal = list(RNG.choice(quiet, size=(1 if SMOKE else 30), replace=False))
        kinds = ["single", "roundtrip", "mass", "closure", "segment"]; job.total = (len(dis) + len(normal)) * len(kinds)
        for dset, days in (("normal", normal), ("disruption", dis)):
            for d in days:
                d = pd.Timestamp(d); day = op[op.date == d]; prior = recon.line_prior(pairs, d)
                for kind in kinds:
                    key = f"{dset}_{d.date()}_{kind}"
                    if runtime.unit_done(JOB, key):
                        job.tick(); continue
                    units = make_units(day, kind); rows = []
                    if units:
                        for meth, ut in (("R1_global", False), ("R2_global", True)):
                            t = time.perf_counter(); res = solve_day(day, units, prior, key_reg, d, ut); sec = time.perf_counter() - t
                            for r in res:
                                rk = r.get("ranked", [])
                                rows.append(dict(dset=dset, day=str(d.date()), kind=kind, method=meth, n_legs=r["n_legs"], truth=r["truth"],
                                                 assigned=r.get("assigned"), conf=r.get("conf", np.nan), n_cand=len(r["cand_tails"]),
                                                 truth_in_cand=r["truth"] in r["cand_tails"], top1=r["truth"] in rk[:1], top2=r["truth"] in rk[:2],
                                                 top3=r["truth"] in rk[:3], day_solve_s=sec))
                    runtime.unit_save(JOB, key, pd.DataFrame(rows)); job.tick(stage=key)
        R = pd.concat([v for v in runtime.unit_load_all(JOB).values() if len(v)], ignore_index=True)
        R["covered"] = R.assigned.notna(); R["correct"] = R.assigned.eq(R.truth)
        def ece(g):
            g = g[g.covered]; b = np.clip((g.conf * 10).astype(int), 0, 9); return float(sum((b == i).mean() * abs(g.correct[b == i].mean() - g.conf[b == i].mean()) for i in range(10) if (b == i).any()))
        def acc_at(g, cov):
            g = g[g.covered].sort_values("conf", ascending=False); n = int(np.ceil(cov * len(g))); return float(g.correct.iloc[:n].mean()) if n else np.nan
        S = R.groupby(["dset", "kind", "method"]).apply(lambda g: pd.Series(dict(units=len(g), coverage=g.covered.mean(), accuracy=g.correct.mean(),
                        cond_accuracy=g.correct[g.covered].mean(), truth_in_feasible=g.truth_in_cand.mean(), top1=g.top1.mean(), top2=g.top2.mean(),
                        top3=g.top3.mean(), median_cand=g.n_cand.median(), ece=ece(g), acc_at_cov50=acc_at(g, .5), acc_at_cov80=acc_at(g, .8),
                        solve_s_per_day=g.drop_duplicates("day").day_solve_s.mean()))).round(4).reset_index()
        S.to_csv(OUT / "summary.csv", index=False)
        job.beat(stage="pairing validation")
        # pairing validation: earliest eligible return vs same tail (operated legs, sample of 120 days)
        pv = []
        for d in RNG.choice(days_all, 3 if SMOKE else 120, replace=False):
            day = op[op.date == d].sort_values("std_utc"); size = day.dep.value_counts()
            for (s, X), outs in day.groupby(["dep", "arr"]):
                if size.get(s, 0) < size.get(X, 0):
                    continue
                ins = day[(day.dep == X) & (day.arr == s)]; used = set()
                for o_ in outs.itertuples():
                    c = ins[(ins.std_utc >= o_.sta_utc + pd.Timedelta(minutes=20)) & ~ins.index.isin(used)]
                    if c.empty:
                        continue
                    used.add(c.index[0]); pv.append(dict(s_size=size.get(s, 0), same=c.iloc[0].reg == o_.reg,
                                                         same_tail_return_exists=bool((ins.reg == o_.reg).any())))
        PV = pd.DataFrame(pv); PV["s_class"] = pd.cut(PV.s_size, [0, 20, 60, 150, 10_000], labels=["<=20", "21-60", "61-150", ">150"])
        pair = {"pairs": len(PV), "earliest_eligible_same_tail": round(float(PV.same.mean()), 4),
                "same_tail_return_exists_that_day": round(float(PV.same_tail_return_exists.mean()), 4),
                "by_anchor_station_size": PV.groupby("s_class", observed=True).same.mean().round(4).to_dict()}
        summ = {"pairing_validation": pair, "rows": S.to_dict("records")}
        runtime.atomic_write(OUT / "summary.json", json.dumps(summ, indent=1, default=str))
        ledger.append("experiments", {"title": "R2 aircraft reconstruction: correlated masks, type constraint, top-k, calibration, abstention; cycle pairing validation",
            "status": "completed", "category": "experimentally_validated", "executed_at": runtime._now(), "preregistered": True,
            "code_version": ledger.code_version(), "seed": 20261126, "results": {"pairing": pair}, "results_path": "experiments/R2_reconstruction",
            "reproduce": "python research/r2.py", "caveats": "truth = operated tail of masked operated legs, not planned tail; closure/segment masks are constructed, not observed cancellations"})
        pd.set_option("display.width", 250); print(S.to_string(index=False)); print(json.dumps(pair, indent=1))


if __name__ == "__main__":
    main()
