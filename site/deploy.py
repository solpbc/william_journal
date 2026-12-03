"""Deploy the checked-out public revision using Wrangler and an amd64 Docker builder."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
site = root / "site"

def git(*args):
    return subprocess.check_output(["git", "-C", root, *args], text=True).strip()

if git("status", "--porcelain", "--untracked-files=normal"):
    raise SystemExit("Deploy from a clean checkout of the public repository.")
revision = git("rev-parse", "HEAD")
subprocess.run(["python3", str(site / "build.py")], cwd=root, check=True)
config = json.loads((site / "wrangler.json").read_text())
config["vars"] = {"REVISION": revision}
config["containers"][0]["images"]["reader"]["build_vars"] = {"REVISION": revision}
with tempfile.NamedTemporaryFile(mode="w", prefix=".deploy-", suffix=".json", dir=site) as handle:
    json.dump(config, handle)
    handle.flush()
    subprocess.run([os.environ.get("WRANGLER", "wrangler"), "deploy", "--config", handle.name], cwd=root, check=True)
