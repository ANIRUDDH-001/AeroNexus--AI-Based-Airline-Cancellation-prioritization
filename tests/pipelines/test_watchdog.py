"""Controlled enforcement tests for pipelines/watchdog.py (small allocations only; never near machine limits)."""
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from pipelines import watchdog

PY = sys.executable
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _isolated_registry(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "REGISTRY", tmp_path / "process_registry.jsonl")
    monkeypatch.setattr(watchdog, "RUNS", tmp_path / "runs")


def run(tmp_path, *args, child):
    log = tmp_path / "wd.log"
    code = watchdog.main(["--job-id", f"T-WD-{tmp_path.name[-12:]}", "--log", str(log),
                          "--slot-path", str(tmp_path / "slot.lock"), "--retry-s", "0.5", *args, "--", PY, "-c", child])
    return code, log.read_text(encoding="utf-8")


def test_memory_cap_kills(tmp_path):
    child = "import time\nb=[]\nfor _ in range(60):\n    b.append(bytearray(20*2**20)); time.sleep(0.05)\ntime.sleep(5)"
    code, log = run(tmp_path, "--mem-mb", "300", "--timeout-s", "30", child=child)
    assert code == 137 and "KILLED: rss" in log


def test_timeout_kills(tmp_path):
    code, log = run(tmp_path, "--mem-mb", "500", "--timeout-s", "1", child="import time; time.sleep(30)")
    assert code == 124 and "timeout" in log


def test_kills_whole_tree_only(tmp_path):
    marker = tmp_path / "gc.pid"
    child = (f"import subprocess,sys,time\np=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n"
             f"open(r'{marker}','w').write(str(p.pid))\ntime.sleep(60)")
    bystander = subprocess.Popen([PY, "-c", "import time; time.sleep(30)"])
    try:
        code, _ = run(tmp_path, "--mem-mb", "500", "--timeout-s", "2", child=child)
        assert code == 124
        gc = int(marker.read_text())
        time.sleep(0.5)
        assert not psutil.pid_exists(gc)
        assert bystander.poll() is None  # a process we did not start is untouched
    finally:
        bystander.kill()


def test_success_exit_and_registry(tmp_path):
    code, log = run(tmp_path, "--mem-mb", "500", "--timeout-s", "20", child="print('ok')")
    assert code == 0 and "exit=0" in log
    tail = watchdog.REGISTRY.read_text(encoding="utf-8").splitlines()[-1]
    assert '"event": "finish"' in tail and '"owner": ' in tail


def test_slot_contention_defers_then_gives_up(tmp_path):
    holder = watchdog.Slot(tmp_path / "slot.lock")
    assert holder.try_acquire()
    try:
        t0 = time.time()
        code, log = run(tmp_path, "--mem-mb", "200", "--slot-wait-s", "2", child="print('CHILD'+'RAN')")
        assert code == 75 and "deferred: resource slot held" in log and "CHILDRAN" not in log
        assert time.time() - t0 < 10
    finally:
        holder.release()
    code, _ = run(tmp_path, "--mem-mb", "200", "--slot-wait-s", "2", child="print('after release')")
    assert code == 0


def test_interop_with_product_compute_slot(tmp_path):
    """The product's compute_slot and the watchdog Slot exclude each other on the same file, across processes."""
    from aeronexus_data.resources import ResourceUnavailable, compute_slot
    lock = tmp_path / "slot.lock"
    s = watchdog.Slot(lock)
    assert s.try_acquire()
    with pytest.raises(ResourceUnavailable):
        with compute_slot(lock):
            pass
    s.release()
    code = (f"import sys; sys.path.insert(0, r'{REPO / 'packages' / 'data'}')\n"
            f"import aeronexus_data.resources as r; r.require_host_headroom=lambda: None\n"
            f"from pathlib import Path\nimport time\n"
            f"with r.compute_slot(Path(r'{lock}')):\n    print('held', flush=True); time.sleep(30)")
    p = subprocess.Popen([PY, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "held"
        assert not watchdog.Slot(lock).try_acquire()
    finally:
        p.kill()
        p.wait()
    s2 = watchdog.Slot(lock)
    deadline = time.time() + 5  # the OS releases a dead holder's lock, possibly after a short delay
    while not s2.try_acquire():
        assert time.time() < deadline, "lock not released after holder died"
        time.sleep(0.1)
    s2.release()


def test_admission_refuses_impossible_cap():
    assert watchdog.admission(10 ** 15) is not None
