"""Capture answers the read-only reader cannot give, from this release's own journal.

A few pages ask for something only a running journal computes, such as the
export size estimate. The read-only server refuses those requests, so the
pages stay in a loading or error state. At build time this script starts the
same journal binary normally on a scratch copy of the prepared fixture, asks
it those questions, and saves its answers under /canned. The reader host
serves the saved answers for these exact paths and proxies everything else.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.request

CORE = "/opt/solstone/bin/solstone-core"
PORT = 8090
OUT = Path("/canned")
SCRATCH = Path("/tmp/canned-journal")

# path served by the reader host -> (file, query used to capture it)
CAPTURED = {
    "/app/export/api/estimate": ("estimate.json", ""),
    "/app/agents/api/suggestions": ("suggestions.json", "?status=pending&limit=100"),
    # As the journal reports it on Linux, where the local network is open.
    "/app/network/api/local-network": ("local-network.json", ""),
    "/app/agents/api/state": ("agents-state.json", ""),
}
# The product's own empty answer. Capturing it would list this script's probes.
FIXED = {
    "/app/health/api/local-programs": ("local-programs.json", {"total": 0, "items": []}),
}


def get(path: str) -> dict:
    request = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", headers={"Host": f"localhost:{PORT}"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def main() -> None:
    shutil.rmtree(SCRATCH, ignore_errors=True)
    shutil.copytree("/journal", SCRATCH, symlinks=True)
    for root, dirs, files in os.walk(SCRATCH):
        for name in dirs + files:
            os.chmod(os.path.join(root, name), 0o755 if name in dirs else 0o644)
    home = Path("/tmp/canned-home")
    home.mkdir(exist_ok=True)
    env = dict(os.environ, HOME=str(home), SOLSTONE_JOURNAL=str(SCRATCH))
    server = subprocess.Popen([CORE, "convey", "--journal", str(SCRATCH), "--port", str(PORT)],
                              env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 300
        estimate = None
        while time.monotonic() < deadline:
            try:
                estimate = get("/app/export/api/estimate")
                if estimate.get("status") in ("ready", "error"):
                    break
            except OSError:
                pass
            time.sleep(2)
        if not estimate or estimate.get("status") != "ready":
            sys.exit(f"canned.py: the journal did not finish its export estimate: {estimate!r}")
        # The page compares this to the visitor's clock; no time reads "sized just now".
        estimate["measured_at"] = None
        OUT.mkdir()
        routes = []
        for path, (name, query) in CAPTURED.items():
            body = estimate if name == "estimate.json" else get(path + query)
            (OUT / name).write_text(json.dumps(body, ensure_ascii=False) + "\n")
            routes.append((path, name))
        for path, (name, body) in FIXED.items():
            (OUT / name).write_text(json.dumps(body) + "\n")
            routes.append((path, name))
        # Read-only serving answers this one, but cannot make a staging folder and
        # reports a failed copy. "replace" keeps the captured answer; "fill" yields
        # to the reader once it answers a path itself.
        state = get("/app/export/api/state")
        (OUT / "export-state.json").write_text(json.dumps(state, ensure_ascii=False) + "\n")
        lines = [f"{path}\t{name}\tfill\n" for path, name in routes]
        lines.append("/app/export/api/state\texport-state.json\treplace\n")
        (OUT / "routes.tsv").write_text("".join(lines))
        breakdown = estimate["breakdown"]
        print(f"canned.py: {len(lines)} answers; export {breakdown['full_bytes']} bytes, "
              f"{breakdown['full_files']} files, {estimate['days_counted']} days")
    finally:
        server.kill()
        server.wait()
        shutil.rmtree(SCRATCH, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
