"""Shared-machine supervisor for memory-intensive jobs (shared resource_slot.lock protocol).

Usage:
  python -m pipelines.watchdog --job-id E-CORE-03 --mem-mb 4000 --timeout-s 900 --log path [--slot-wait-s 1800]
                     [--threads 4] [--light] -- <command ...>

Protocol:
  * Exclusive OS-held lock on byte 0 of integration_coordination/resource_slot.lock, acquired NON-blocking with a
    deferred retry loop (no persistent ownership: the OS releases it if this process dies).  --light skips the slot
    for small jobs (tests) but still applies the headroom checks.
  * Admission only if machine-wide available RAM >= 2 GiB reserve + this job's cap, and Windows commit headroom
    (commit limit - commit total) >= 3 GiB.  Thread budget: OMP/MKL/OPENBLAS/LIGHTGBM threads capped (default 4).
  * While running: per-tree RSS cap, wall-clock cap, and an EARLY kill if machine-wide available RAM falls under the
    reserve or commit headroom under 1 GiB (another workload grew) -- the job is the one we own, so it yields.
  * Heartbeat runs/<job_id>.hb every 2 s; start/finish/peak appended to ledger/process_registry.jsonl.
  * Kills only the process tree it started.
Exit code: child's code, 137 memory kill, 124 timeout, 75 (EX_TEMPFAIL) slot/headroom unavailable after waiting,
           138 machine-pressure kill.
(Motivation: an unbounded job once exhausted machine memory and forced a reboot.)
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil

from pipelines._root import ROOT_DIR

ROOT = ROOT_DIR
SLOT = ROOT / "integration_coordination" / "resource_slot.lock"
REGISTRY = ROOT / "ledger" / "process_registry.jsonl"
RUNS = ROOT / "runs"
OWNER = os.environ.get("AERONEXUS_JOB_OWNER", "watchdog")
GiB = 1024 ** 3
RESERVE_RAM = 2 * GiB
RESERVE_COMMIT = 3 * GiB
PRESSURE_COMMIT = 1 * GiB


class _PerfInfo(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("CommitTotal", ctypes.c_size_t), ("CommitLimit", ctypes.c_size_t),
                ("CommitPeak", ctypes.c_size_t), ("PhysicalTotal", ctypes.c_size_t),
                ("PhysicalAvailable", ctypes.c_size_t), ("SystemCache", ctypes.c_size_t),
                ("KernelTotal", ctypes.c_size_t), ("KernelPaged", ctypes.c_size_t),
                ("KernelNonpaged", ctypes.c_size_t), ("PageSize", ctypes.c_size_t),
                ("HandleCount", ctypes.c_ulong), ("ProcessCount", ctypes.c_ulong), ("ThreadCount", ctypes.c_ulong)]


def machine() -> dict:
    """Available RAM and commit headroom in bytes (commit via psapi.GetPerformanceInfo on Windows)."""
    avail = psutil.virtual_memory().available
    head = None
    if os.name == "nt":
        pi = _PerfInfo()
        pi.cb = ctypes.sizeof(pi)
        if ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(pi), pi.cb):
            head = (pi.CommitLimit - pi.CommitTotal) * pi.PageSize
    return {"available": avail, "commit_headroom": head}


def admission(cap_bytes: float) -> str | None:
    m = machine()
    if m["available"] < RESERVE_RAM + cap_bytes:
        return f"available RAM {m['available'] / GiB:.2f} GiB < reserve 2 GiB + cap {cap_bytes / GiB:.2f} GiB"
    if m["commit_headroom"] is not None and m["commit_headroom"] < RESERVE_COMMIT:
        return f"commit headroom {m['commit_headroom'] / GiB:.2f} GiB < 3 GiB reserve"
    return None


class Slot:
    """Same lock as aeronexus_data.resources.compute_slot: byte 0, exclusive, non-blocking."""

    def __init__(self, path: Path = SLOT):
        self.path, self.h = path, None

    def try_acquire(self) -> bool:
        h = self.path.open("a+b")
        h.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(h.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(h.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            h.close()
            return False
        self.h = h
        return True

    def release(self):
        if self.h is not None:
            try:
                self.h.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self.h.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self.h.close()
            self.h = None


def tree(p: psutil.Process) -> list[psutil.Process]:
    try:
        return [p] + p.children(recursive=True)
    except psutil.Error:
        return [p]


def tree_rss(p: psutil.Process) -> int:
    tot = 0
    for q in tree(p):
        try:
            tot += q.memory_info().rss
        except psutil.Error:
            pass
    return tot


def kill_tree(p: psutil.Process):
    procs = tree(p)
    for q in reversed(procs):
        try:
            q.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(procs, timeout=10)


def record(ev: dict):
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    with REGISTRY.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "owner": OWNER, **ev}) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job-id", default=None)
    ap.add_argument("--mem-mb", type=float, default=4000)
    ap.add_argument("--timeout-s", type=float, default=1800)
    ap.add_argument("--slot-wait-s", type=float, default=1800)
    ap.add_argument("--retry-s", type=float, default=15)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--light", action="store_true", help="skip the exclusive slot (small jobs); headroom still checked")
    ap.add_argument("--slot-path", default=str(SLOT))
    ap.add_argument("--log", required=True)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    job = a.job_id or f"core-{int(time.time())}"
    cap = a.mem_mb * 2 ** 20
    RUNS.mkdir(parents=True, exist_ok=True)
    hb = RUNS / f"{job}.hb"
    slot = Slot(Path(a.slot_path))
    with open(a.log, "a", encoding="utf-8") as log:
        def say(s):
            log.write(f"[watchdog {time.strftime('%H:%M:%S')}] {s}\n")
            log.flush()

        say(f"job={job} cap={a.mem_mb}MB timeout={a.timeout_s}s threads={a.threads} light={a.light} cmd={cmd}")
        t_wait = time.time()
        while True:  # deferred retry: never block on the lock, never start under pressure
            why = None
            if not a.light and not slot.try_acquire():
                why = "resource slot held by another workload"
            elif (why := admission(cap)) is not None:
                slot.release()
            if why is None:
                break
            if time.time() - t_wait > a.slot_wait_s:
                say(f"DEFERRED-GIVEUP after {a.slot_wait_s}s: {why}")
                record({"job_id": job, "event": "admission_refused", "reason": why, "cmd": cmd})
                return 75
            say(f"deferred: {why}; retry in {a.retry_s}s")
            time.sleep(a.retry_s)
        env = dict(os.environ)
        for k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS",
                  "AERONEXUS_THREADS", "LIGHTGBM_NUM_THREADS"):
            env[k] = str(a.threads)
        m0 = machine()
        child = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env)
        p = psutil.Process(child.pid)
        record({"job_id": job, "event": "start", "pid": child.pid, "cmd": cmd, "mem_cap_mb": a.mem_mb,
                "threads": a.threads, "slot": not a.light, "available_gib": round(m0["available"] / GiB, 2),
                "log": str(a.log)})
        say(f"pid={child.pid} slot={'held' if slot.h else 'none'}")
        t0, peak, code, reason, last_hb = time.time(), 0.0, None, "exit", 0.0
        try:
            while True:
                code = child.poll()
                if code is not None:
                    break
                rss = tree_rss(p)
                peak = max(peak, rss)
                m = machine()
                if rss > cap:
                    code, reason = 137, f"rss {rss / 2**20:.0f}MB > cap {a.mem_mb}MB"
                elif time.time() - t0 > a.timeout_s:
                    code, reason = 124, "timeout"
                elif m["available"] < RESERVE_RAM or (m["commit_headroom"] is not None
                                                      and m["commit_headroom"] < PRESSURE_COMMIT):
                    code, reason = 138, (f"machine pressure: available {m['available'] / GiB:.2f} GiB, "
                                         f"commit headroom {(m['commit_headroom'] or 0) / GiB:.2f} GiB")
                if code is not None:
                    kill_tree(p)
                    child.wait()
                    say(f"KILLED: {reason}")
                    break
                if time.time() - last_hb > 2:
                    hb.write_text(json.dumps({"job_id": job, "owner": OWNER, "pid": child.pid,
                                              "ts": time.time(), "rss_mib": round(rss / 2**20),
                                              "peak_mib": round(peak / 2**20),
                                              "available_gib": round(m["available"] / GiB, 2)}), encoding="utf-8")
                    last_hb = time.time()
                time.sleep(0.25)
        finally:
            slot.release()
        wall = time.time() - t0
        say(f"exit={code} reason={reason} peak_rss={peak / 2**20:.0f}MB wall={wall:.1f}s")
        record({"job_id": job, "event": "finish", "pid": child.pid, "exit": code, "reason": reason,
                "peak_rss_mib": round(peak / 2**20), "wall_s": round(wall, 1)})
        try:
            hb.write_text(json.dumps({"job_id": job, "owner": OWNER, "finished": True, "exit": code,
                                      "peak_mib": round(peak / 2**20), "ts": time.time()}), encoding="utf-8")
        except OSError:
            pass
    return code


if __name__ == "__main__":
    sys.exit(main())
