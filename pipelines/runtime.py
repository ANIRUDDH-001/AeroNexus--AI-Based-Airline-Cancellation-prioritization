"""Process supervision for research jobs (Phase II).

Every computational script wraps its work in `with Job(...) as job:` which
  * registers the job (job id, experiment id, pid, command, expected units, log, outputs, budget) in
    ledger/process_registry.jsonl (append-only status events),
  * writes a heartbeat file runs/<job_id>.hb (JSON: done/total units, stage, elapsed, throughput, ETA, RSS),
  * records completed / failed (with traceback) / exited_without_result and peak RSS at exit.
`unit_done/unit_save/unit_load_all` give resumable per-unit persistence with atomic writes.
`python -m pipelines.runtime watch` classifies every running job (healthy / investigate / stalled / hung /
crashed / over budget) from pid liveness, heartbeat age, CPU use and progress.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import sys
import time
import traceback

from pipelines._root import ROOT_DIR

ROOT = ROOT_DIR
REG = ROOT / "ledger" / "process_registry.jsonl"
RUNS = ROOT / "runs"; RUNS.mkdir(exist_ok=True)


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _rss_mb() -> float:
    try:
        import psutil
        return round(psutil.Process().memory_info().rss / 2**20, 1)
    except Exception:
        return -1.0


def atomic_write(path, data) -> None:
    path = pathlib.Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    os.replace(tmp, path)


def atomic_parquet(df, path) -> None:
    path = pathlib.Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.parquet"); df.to_parquet(tmp, index=False); os.replace(tmp, path)


def _reg(ev: dict) -> None:
    REG.parent.mkdir(exist_ok=True)
    with REG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": _now(), **ev}, default=str) + "\n")


class Job:
    def __init__(self, job_id, exp_id, total_units, unit, outputs, budget_s, mem_budget_mb=4000, note=""):
        self.job_id, self.exp_id, self.total, self.unit = job_id, exp_id, total_units, unit
        self.outputs, self.budget_s, self.mem_budget = outputs, budget_s, mem_budget_mb
        self.note, self.done, self.stage, self.peak = note, 0, "start", 0.0
        self.t0 = time.perf_counter(); self.hb = RUNS / f"{job_id}.hb"; self._last = self.t0

    def __enter__(self):
        _reg({"event": "start", "job_id": self.job_id, "exp_id": self.exp_id, "pid": os.getpid(),
              "cmd": " ".join([sys.executable] + sys.argv), "expected_units": self.total, "unit": self.unit,
              "outputs": self.outputs, "budget_s": self.budget_s, "mem_budget_mb": self.mem_budget,
              "heartbeat": str(self.hb), "note": self.note})
        self.beat(force=True)
        return self

    def beat(self, stage=None, done=None, force=False, **extra):
        if stage is not None:
            self.stage = stage
        if done is not None:
            self.done = done
        now = time.perf_counter(); el = now - self.t0; rss = _rss_mb(); self.peak = max(self.peak, rss)
        thr = self.done / el if el > 0 else 0.0
        eta = (self.total - self.done) / thr if (self.total and thr > 0) else None
        rec = {"job_id": self.job_id, "pid": os.getpid(), "stage": self.stage, "done": self.done, "total": self.total,
               "unit": self.unit, "elapsed_s": round(el, 1), "units_per_s": round(thr, 4),
               "eta_s": round(eta, 1) if eta is not None else None, "rss_mb": rss, "peak_mb": self.peak,
               "budget_s": self.budget_s, "updated": _now(), "status": "running", **extra}
        atomic_write(self.hb, json.dumps(rec, default=str))
        if force or stage is not None or now - self._last > 15:
            print(f"[hb {self.job_id}] {self.stage} {self.done}/{self.total} {self.unit} el={el:.0f}s "
                  f"eta={rec['eta_s']}s rss={rss}MB", flush=True)
            self._last = now

    def tick(self, n=1, **extra):
        self.beat(done=self.done + n, **extra)

    def __exit__(self, et, ev, tb):
        el = round(time.perf_counter() - self.t0, 1)
        if et is None:
            missing = [o for o in self.outputs if not (ROOT / o).exists()]
            status = "completed" if not missing else "exited_without_result"
            _reg({"event": status, "job_id": self.job_id, "runtime_s": el, "peak_rss_mb": self.peak,
                  "units_done": self.done, "missing_outputs": missing})
        else:
            status = "failed"
            _reg({"event": "failed", "job_id": self.job_id, "runtime_s": el, "peak_rss_mb": self.peak,
                  "units_done": self.done, "error": "".join(traceback.format_exception(et, ev, tb))[-2000:]})
        d = json.loads(self.hb.read_text()) if self.hb.exists() else {}
        d.update(status=status, updated=_now(), elapsed_s=el); atomic_write(self.hb, json.dumps(d, default=str))
        return False


def checkpoint_dir(job_id):
    p = RUNS / job_id / "units"; p.mkdir(parents=True, exist_ok=True); return p


def unit_done(job_id, key) -> bool:
    return (checkpoint_dir(job_id) / f"{key}.done").exists()


def unit_save(job_id, key, obj) -> None:
    d = checkpoint_dir(job_id)
    if hasattr(obj, "to_parquet"):
        atomic_parquet(obj, d / f"{key}.parquet")
    else:
        atomic_write(d / f"{key}.json", json.dumps(obj, default=str))
    atomic_write(d / f"{key}.done", _now())


def unit_load_all(job_id):
    import pandas as pd
    d = checkpoint_dir(job_id); out = {}
    for m in sorted(d.glob("*.done")):
        k = m.stem
        if (d / f"{k}.parquet").exists():
            out[k] = pd.read_parquet(d / f"{k}.parquet")
        elif (d / f"{k}.json").exists():
            out[k] = json.loads((d / f"{k}.json").read_text())
    return out


def watch():
    import psutil
    if not REG.exists():
        print("no registry"); return []
    last, start = {}, {}
    for line in REG.read_text(encoding="utf-8").splitlines():
        e = json.loads(line); last[e["job_id"]] = e
        if e["event"] == "start":
            start[e["job_id"]] = e
    out = []
    for jid, e in last.items():
        if e["event"] != "start":
            continue
        s = start[jid]; hbp = pathlib.Path(s["heartbeat"])
        hb = json.loads(hbp.read_text()) if hbp.exists() else {}
        alive = psutil.pid_exists(s["pid"]); cpu = None
        age = time.time() - hbp.stat().st_mtime if hbp.exists() else 1e9
        if alive:
            try:
                cpu = psutil.Process(s["pid"]).cpu_percent(interval=1.0)
            except Exception:
                alive = False
        el = hb.get("elapsed_s", 0)
        if not alive:
            cls = "CRASHED/KILLED (no exit event)"
        elif age > 300 and (cpu or 0) < 5:
            cls = "HUNG? no heartbeat >5 min, idle CPU"
        elif age > 300:
            cls = "STALLED-PROGRESS: busy CPU, no heartbeat >5 min"
        elif age > 120:
            cls = "investigate: no heartbeat >2 min"
        elif el > 1.5 * s.get("budget_s", 1e9):
            cls = "over time budget (>1.5x)"
        elif (hb.get("rss_mb") or 0) > s.get("mem_budget_mb", 1e9):
            cls = "over memory budget"
        else:
            cls = "healthy"
        r = {"job_id": jid, "pid": s["pid"], "class": cls, "hb_age_s": round(age), "cpu%": cpu,
             **{k: hb.get(k) for k in ("stage", "done", "total", "elapsed_s", "eta_s", "rss_mb")}}
        out.append(r); print(json.dumps(r))
    vm = psutil.virtual_memory()
    print(json.dumps({"system_avail_gb": round(vm.available / 1e9, 2), "cpu%": psutil.cpu_percent(0.5), "running_jobs": len(out)}))
    return out


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "watch":
    watch()
