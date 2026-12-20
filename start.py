"""Launch both services (topic_server + bot_manager) with a single command.

Usage:
    python start.py            # run both, Ctrl+C stops both

Ports match AGENTS.md: topic_server on 8100, bot_manager on 8200.
"""

import subprocess
import sys
import threading

SERVICES = [
    ("topic  ", ["topic_server.main:app"], 8100),
    ("manager", ["bot_manager.main:app"], 8200),
]


def pump(name, proc):
    """Relay a child process stdout/stderr to our stdout with a prefix."""
    stream = proc.stdout
    try:
        for line in iter(stream.readline, ""):
            print(f"[{name}] {line}", end="", flush=True)
    finally:
        stream.close()


def main():
    procs = []
    for name, app, port in SERVICES:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", *app, "--port", str(port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        procs.append((name, proc))
        threading.Thread(target=pump, args=(name, proc), daemon=True).start()
        print(f"[start  ] {name.strip()} -> http://127.0.0.1:{port} (pid {proc.pid})")

    print("[start  ] GUI available at http://127.0.0.1:8200/ — Ctrl+C to stop both")
    try:
        codes = [proc.wait() for _, proc in procs]
        print(f"[start  ] both services exited: exit codes {codes}")
        return max(codes)
    except KeyboardInterrupt:
        print("\n[start  ] stopping both services...")
        for _, proc in procs:
            proc.terminate()
        for name, proc in procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                print(f"[start  ] {name.strip()} did not stop, killing it")
                proc.kill()
        return 0


if __name__ == "__main__":
    sys.exit(main())
