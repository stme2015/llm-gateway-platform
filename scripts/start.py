"""Starts everything the container needs, and stops the container if any part stops."""

import os
import signal
import subprocess
import sys
import time

STOP_SECONDS = 25


def programs(port: str) -> list[list[str]]:
    gateway = [sys.executable, "-m", "uvicorn", "gateway.main:app"]
    gateway += ["--host", "0.0.0.0", "--port", port]
    # The circuit breaker lives in memory, so two gateway processes would not share it.
    gateway += ["--workers", "1", "--timeout-graceful-shutdown", str(STOP_SECONDS - 5)]
    worker = [sys.executable, "-m", "worker.main"]
    return [gateway, worker]


def run(commands: list[list[str]]) -> int:
    """Runs all commands until one stops or we are asked to stop. Returns the exit code."""
    asked_to_stop = False

    def ask_to_stop(*_):
        nonlocal asked_to_stop
        asked_to_stop = True

    signal.signal(signal.SIGTERM, ask_to_stop)
    signal.signal(signal.SIGINT, ask_to_stop)

    running = [subprocess.Popen(command) for command in commands]
    while not asked_to_stop and all(p.poll() is None for p in running):
        time.sleep(0.2)

    if not asked_to_stop:
        print("A program stopped, so everything stops.", flush=True)
    for p in running:
        if p.poll() is None:
            p.terminate()
    deadline = time.monotonic() + STOP_SECONDS
    for p in running:
        try:
            p.wait(max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    return 0 if asked_to_stop else 1


if __name__ == "__main__":
    subprocess.run([sys.executable, "-m", "scripts.migrate"], check=True)
    gateway_port = os.environ.get("PORT", "8000")
    # The refund agent calls the gateway in this same container.
    os.environ["GATEWAY_URL"] = f"http://127.0.0.1:{gateway_port}"
    sys.exit(run(programs(gateway_port)))
