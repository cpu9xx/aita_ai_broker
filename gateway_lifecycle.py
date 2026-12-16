import os
import socket
import subprocess
import time
from pathlib import Path

import psutil


IBC_CONTROL_PORT = 7462
GATEWAY_STOP_FAILED = 20  # main.py finished the rebalance; do not retry orders.


def _listener_pids(port):
    return {
        connection.pid
        for connection in psutil.net_connections(kind="tcp")
        if connection.status == psutil.CONN_LISTEN and connection.laddr.port == port
    }


def _send_stop(process):
    if not process.is_running() or _listener_pids(IBC_CONTROL_PORT) != {process.pid}:
        raise RuntimeError("IBC control port is not owned by the expected Gateway")
    with socket.create_connection(("127.0.0.1", IBC_CONTROL_PORT), timeout=3) as control:
        control.sendall(b"STOP\r\n")
        control.shutdown(socket.SHUT_WR)


def cleanup_failed_gateway(launcher):
    if launcher is None:
        return
    try:
        # /INLINE keeps the launcher alive while its Java child is running.
        descendants = launcher.children(recursive=True) if launcher.is_running() else []
        try:
            control_pids = _listener_pids(IBC_CONTROL_PORT)
            for process in descendants:
                if control_pids == {process.pid}:
                    _send_stop(process)
                    launcher.wait(timeout=10)
                    break
        except (OSError, RuntimeError, psutil.Error, subprocess.TimeoutExpired):
            pass

        # Stop the launcher first, so it cannot respawn Java during cleanup.
        for process in [launcher, *reversed(descendants)]:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs([launcher, *descendants], timeout=5)
        if alive:
            print(f"Gateway startup cleanup incomplete; PIDs {[p.pid for p in alive]}", flush=True)
        else:
            print(f"Cleaned up failed Gateway launcher {launcher.pid}", flush=True)
    except (OSError, psutil.Error) as exc:
        print(f"Could not clean up failed Gateway launcher {launcher.pid}: {exc}", flush=True)


def ensure_gateway_online(host, port, gateway_bat, wait_seconds=180, poll_seconds=5, launcher_env=None):
    try:
        with socket.create_connection((host, port), timeout=2):
            print(f"IB Gateway API is already reachable at {host}:{port}", flush=True)
            return None
    except OSError:
        pass

    gateway_bat = Path(gateway_bat)
    if not gateway_bat.is_file():
        raise FileNotFoundError(f"Gateway launcher not found: {gateway_bat}")

    env = os.environ.copy()
    env.update(launcher_env or {})
    launcher = psutil.Popen(
        [str(gateway_bat), "/INLINE"],
        cwd=str(gateway_bat.parent),
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        stdin=subprocess.DEVNULL,
        env=env,
    )
    print(f"Started Gateway launcher {launcher.pid}: {gateway_bat}", flush=True)
    try:
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if launcher.poll() is not None:
                raise RuntimeError(f"Gateway launcher {launcher.pid} exited ({launcher.returncode}); check IBC logs")
            try:
                with socket.create_connection((host, port), timeout=2):
                    return launcher
            except OSError:
                time.sleep(poll_seconds)
        raise TimeoutError(f"Gateway API did not become reachable at {host}:{port} within {wait_seconds}s")
    except BaseException:
        cleanup_failed_gateway(launcher)
        raise


def stop_paper_gateway(launcher, api_port, ibc_config, timeout=30):
    if launcher is None:
        print("Keeping the reused Gateway running", flush=True)
        return

    api_pids = _listener_pids(api_port)
    control_pids = _listener_pids(IBC_CONTROL_PORT)
    if not api_pids and not control_pids:
        print("Gateway already stopped", flush=True)
        return
    if len(control_pids) != 1 or None in control_pids or (api_pids and api_pids != control_pids):
        raise RuntimeError("Gateway API and IBC control listeners could not be matched")

    process = psutil.Process(control_pids.pop())
    if not launcher.is_running() or process not in launcher.children(recursive=True):
        raise RuntimeError("Gateway does not belong to this task's launcher")
    args = process.cmdline()
    config = os.path.normcase(os.path.abspath(ibc_config))
    if (
        "ibcalpha.ibc.IbcGateway" not in args
        or "paper" not in args
        or not any(os.path.normcase(os.path.abspath(arg)) == config for arg in args)
    ):
        raise RuntimeError(f"PID {process.pid} is not the configured paper Gateway")
    if any(
        connection.status == psutil.CONN_ESTABLISHED and connection.laddr.port == api_port
        for connection in process.net_connections(kind="tcp")
    ):
        print("Keeping Gateway running: another API client is connected", flush=True)
        return

    _send_stop(process)
    process.wait(timeout=timeout)
    launcher.wait(timeout=timeout)
    if _listener_pids(api_port) or _listener_pids(IBC_CONTROL_PORT):
        raise RuntimeError("Gateway exited but its API or IBC control port is still in use")
    print(f"Paper Gateway PID {process.pid} stopped; API and IBC control ports released", flush=True)
