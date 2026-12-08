"""Stage a checked-out reader release and deploy its Cloudflare Worker."""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
site = root / "site"


def git(*args):
    return subprocess.check_output(["git", "-C", root, *args], text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", nargs=2, metavar=("SITE_HOST", "READER_HOST"))
    mode.add_argument("--keep-container", action="store_true", help="retain the previous container during migration")
    mode.add_argument("--container", action="store_true", help="use the Cloudflare container before its retirement")
    args = parser.parse_args()

    if git("status", "--porcelain", "--untracked-files=normal"):
        raise SystemExit("Deploy from a clean checkout of the public repository.")
    revision = git("rev-parse", "HEAD")
    config = json.loads((site / "wrangler.json").read_text())
    config["vars"] = {"REVISION": revision}
    build = [sys.executable, str(site / "build.py")]
    if args.preview:
        site_host, reader_host = args.preview
        live_hosts = {route["pattern"] for route in config["routes"]}
        if site_host == reader_host or live_hosts.intersection(args.preview):
            parser.error("Preview requires two distinct non-production hostnames.")
        config["name"] += "-preview"
        config["routes"] = [{"pattern": host, "custom_domain": True} for host in args.preview]
        config["vars"].update({"SITE_HOST": site_host, "READER_HOST": reader_host})
        build += ["--reader", f"https://{reader_host}"]

    if args.container or args.keep_container:
        config["containers"][0]["images"]["reader"]["build_vars"] = {"REVISION": revision}
    else:
        del config["containers"]
        del config["durable_objects"]
        if args.preview:
            del config["migrations"]
        else:
            config["migrations"].append({"tag": "v2", "deleted_classes": ["WilliamReader"]})
    if not args.container:
        config["vpc_services"] = [{
            "binding": "READER_ORIGIN",
            "service_id": os.environ["WILLIAM_VPC_SERVICE_ID"],
        }]
        ssh = shlex.split(os.environ.get("WILLIAM_SSH", "ssh"))
        with (site / "reader/stage-origin.sh").open("rb") as stage:
            subprocess.run([*ssh, os.environ["WILLIAM_ORIGIN_SSH"], "sudo", "bash", "-s", "--", revision],
                           stdin=stage, check=True)

    subprocess.run(build, cwd=root, check=True)
    with tempfile.NamedTemporaryFile(mode="w", prefix=".deploy-", suffix=".json", dir=site) as handle:
        json.dump(config, handle)
        handle.flush()
        wrangler = [os.environ["WRANGLER"]] if os.environ.get("WRANGLER") else ["npx", "--yes", "wrangler@4.170.0"]
        subprocess.run([*wrangler, "deploy", "--config", handle.name], cwd=site, check=True)


if __name__ == "__main__":
    main()
