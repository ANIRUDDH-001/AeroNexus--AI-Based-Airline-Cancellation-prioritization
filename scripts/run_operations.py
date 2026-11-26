"""Run the API and OCC together using local dependencies.

The API always binds to loopback. The console binds to loopback by default; another console host requires
--expose-console plus AERONEXUS_ALLOWED_ORIGINS (exact browser origins), and access control must then come from
the network in front of it (VPN / internal reverse proxy). Defaults come from AERONEXUS_API_PORT,
AERONEXUS_CONSOLE_PORT, AERONEXUS_CONSOLE_HOST and AERONEXUS_CONSOLE_MODE (dev | prod).
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener

REPO = Path(__file__).resolve().parents[1]
OCC = REPO / "apps" / "occ"
IMPORT_PATHS = [REPO / "packages" / "core", REPO / "packages" / "data", REPO / "apps" / "api"]
sys.path[:0] = [str(path) for path in IMPORT_PATHS]

OPENER = build_opener(ProxyHandler({}))
PROCESS_TREE_LIMIT_MIB = 3200


def port_number(value: str) -> int:
    port = int(value)
    if not 1024 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1024 and 65535")
    return port


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def check_socket(port: int, host: str = "127.0.0.1") -> None:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as probe:
        probe.bind((host, port))


def probe_host(host: str) -> str:
    """Address the launcher uses for its own readiness checks."""
    return "127.0.0.1" if host in LOOPBACK | {"0.0.0.0"} else (f"[{host}]" if ":" in host else host)


def wait_until_ready(process: subprocess.Popen, url: str, timeout: float) -> None:
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if process.poll() is not None:
            raise RuntimeError(f"Service exited with code {process.returncode}. See the local log.")
        try:
            with OPENER.open(url, timeout=2) as response:
                if response.status == 200:
                    return
        except HTTPError as error:
            if error.code == 503 and url.endswith("/v1/ready"):
                raise RuntimeError("Canonical data is unavailable. Check AERONEXUS_CONFIDENTIAL_ROOT.") from None
        except (OSError, URLError):
            pass
        time.sleep(0.4)
    raise RuntimeError("Service startup timed out. See the local log.")


def shutdown(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"], check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
        )
    else:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    env_get = os.environ.get
    parser.add_argument("--console-port", default=env_get("AERONEXUS_CONSOLE_PORT", "3000"), type=port_number)
    parser.add_argument("--api-port", default=env_get("AERONEXUS_API_PORT", "8000"), type=port_number)
    parser.add_argument("--console-host", default=env_get("AERONEXUS_CONSOLE_HOST", "127.0.0.1"))
    parser.add_argument("--console-mode", choices=("dev", "prod"), default=env_get("AERONEXUS_CONSOLE_MODE", "dev"),
                        help="dev = next dev; prod = next build (when missing or --rebuild) then next start.")
    parser.add_argument("--rebuild", action="store_true", help="Force a production console build.")
    parser.add_argument("--expose-console", action="store_true",
                        help="Allow a non-loopback console host (requires AERONEXUS_ALLOWED_ORIGINS).")
    parser.add_argument("--duration", type=int, default=0, help="Bound the ready service lifetime in seconds for QA.")
    args = parser.parse_args()
    if args.api_port == args.console_port or args.duration < 0:
        parser.error("Use distinct ports and a nonnegative duration.")
    if args.console_host not in LOOPBACK and not (args.expose_console and os.environ.get("AERONEXUS_ALLOWED_ORIGINS")):
        parser.error("A non-loopback console host needs --expose-console and AERONEXUS_ALLOWED_ORIGINS.")
    node = shutil.which("node")
    next_cli = OCC / "node_modules" / "next" / "dist" / "bin" / "next"
    missing = [module for module in ("fastapi", "uvicorn", "pydantic", "pyarrow", "pandas", "psutil")
               if importlib.util.find_spec(module) is None]
    if missing or not node or not next_cli.exists():
        print(f"Missing dependencies: {', '.join(missing) or 'none in Python'}. Check Node and apps/occ/node_modules.", file=sys.stderr)
        return 1
    from psutil import NoSuchProcess, Process

    from aeronexus_data.store import confidential_root

    try:
        root = confidential_root()
        check_socket(args.api_port)
        check_socket(args.console_port, args.console_host)
    except (ValueError, OSError) as error:
        print(f"Cannot start the local workspace: {error}", file=sys.stderr)
        return 1

    log_path = (root / "logs" / "product").resolve()
    run_path = (root / "runs").resolve()
    if not all(path.is_relative_to(root) for path in (log_path, run_path)):
        print("Process logs and controls must resolve inside the confidential root.", file=sys.stderr)
        return 1
    log_path.mkdir(parents=True, exist_ok=True)
    run_path.mkdir(parents=True, exist_ok=True)
    started = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    job_id = f"J-OCC-{started}-{os.getpid()}"
    env = {
        **os.environ, "AERONEXUS_CONFIDENTIAL_ROOT": str(root), "AERONEXUS_LOCAL_OPERATIONS": "1",
        "AERONEXUS_LOCAL_API_PORT": str(args.api_port), "NEXT_TELEMETRY_DISABLED": "1",
        "AERONEXUS_LOCAL_CONSOLE_PORT": str(args.console_port),
        "PYTHONPATH": os.pathsep.join(str(path) for path in IMPORT_PATHS), "OMP_NUM_THREADS": "4",
        "OPENBLAS_NUM_THREADS": "2", "MKL_NUM_THREADS": "2", "NUMEXPR_NUM_THREADS": "2",
    }
    # Disable browser/test instrumentation that could write real-data traces to the checkout.
    for key in ("NODE_OPTIONS", "PYTHONSTARTUP", "PWDEBUG", "NEXT_PUBLIC_API_URL"):
        env.pop(key, None)
    api = f"http://127.0.0.1:{args.api_port}"
    console = f"http://{probe_host(args.console_host)}:{args.console_port}"

    sys.path.insert(0, str(REPO))
    from contextlib import nullcontext

    from pipelines import runtime  # job registry + heartbeat in <root>/runs and <root>/ledger

    # A user-owned interactive server may run beyond the research watchdog's normal job budgets.
    budget = args.duration + 180 if args.duration else 365 * 24 * 3600
    registry = runtime.Job(job_id, "OCC_LOCAL_SESSION", 2, "services", [], budget, PROCESS_TREE_LIMIT_MIB,
                           note=f"API and console logs in {log_path}") if runtime else nullcontext()
    processes: list[subprocess.Popen] = []
    try:
        with registry as job, (log_path / f"{job_id}-api.log").open("wb") as api_log, (
            log_path / f"{job_id}-console.log"
        ).open("wb") as console_log:
            try:
                startup_at = time.monotonic()
                backend = subprocess.Popen(
                    [sys.executable, "-m", "uvicorn", "aeronexus_api.operations:app", "--host", "127.0.0.1",
                     "--port", str(args.api_port), "--no-access-log", "--no-proxy-headers",
                     "--limit-concurrency", "24", "--timeout-keep-alive", "5"],
                    cwd=REPO, env=env, stdout=api_log, stderr=subprocess.STDOUT,
                )
                processes.append(backend)
                if job:
                    job.beat(stage="starting API", api_pid=backend.pid)
                wait_until_ready(backend, api + "/v1/ready", 35)
                api_ready_at = time.monotonic()
                if args.console_mode == "prod" and (args.rebuild or not (OCC / ".next" / "BUILD_ID").exists()):
                    if job:
                        job.beat(stage="building console", api_pid=backend.pid)
                    built = subprocess.run([node, str(next_cli), "build", "--webpack"], cwd=OCC, env=env,
                                           stdout=console_log, stderr=subprocess.STDOUT, timeout=900)
                    if built.returncode:
                        raise RuntimeError("Production console build failed. See the local log.")
                command = ["dev", "--webpack"] if args.console_mode == "dev" else ["start"]
                frontend = subprocess.Popen(
                    [node, str(next_cli), *command, "--hostname", args.console_host, "--port", str(args.console_port)],
                    cwd=OCC, env=env, stdout=console_log, stderr=subprocess.STDOUT,
                )
                processes.append(frontend)
                if job:
                    job.beat(stage="starting console", done=1, api_pid=backend.pid, console_pid=frontend.pid)
                wait_until_ready(frontend, console + "/operations", 105)
                wait_until_ready(frontend, console + "/api/v1/ready", 15)
                ready_at = time.monotonic()
                print(f"Ready at {console}/operations. API health at {api}/v1/health.", flush=True)
                print(f"Startup: API {api_ready_at - startup_at:.2f}s, end-to-end {ready_at - startup_at:.2f}s.", flush=True)
                stop_signal = run_path / f"{job_id}.stop"
                print(f"Job {job_id}, API PID {backend.pid}, console PID {frontend.pid}. Ctrl+C or {stop_signal.name} stops both.", flush=True)
                supervisor = Process()
                while not args.duration or time.monotonic() - ready_at < args.duration:
                    if stop_signal.exists():
                        break
                    if any(process.poll() is not None for process in processes):
                        raise RuntimeError("A supervised service exited. See its local log.")
                    rss_bytes = 0
                    for process in [supervisor, *supervisor.children(recursive=True)]:
                        try:
                            rss_bytes += process.memory_info().rss
                        except NoSuchProcess:
                            continue
                    tree_rss = round(rss_bytes / 1024 ** 2, 1)
                    if tree_rss > PROCESS_TREE_LIMIT_MIB:
                        raise RuntimeError("AeroNexus exceeded the local process-tree memory budget.")
                    if job:
                        job.stage = "serving"
                        job.beat(done=2, api_pid=backend.pid, console_pid=frontend.pid, process_tree_rss_mib=tree_rss)
                    time.sleep(5)
            except KeyboardInterrupt:
                print("Stopping local services.", flush=True)
            finally:
                for process in reversed(processes):
                    shutdown(process)
    except (OSError, RuntimeError) as error:
        print(f"{error} Logs: {log_path}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
