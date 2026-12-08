#!/usr/bin/env python3
"""Write the reader's integrity receipt from a heartbeat of the pinned binary.

The scan runs on a copy. Only ``health/integrity.json`` comes back, and only
when the receipt recomputes to ok after a build-machine disk finding is dropped.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

PROJECT = Path(__file__).resolve().parents[1]
JOURNAL = PROJECT / "build" / "journal"
RELEASE = PROJECT / "site" / "reader" / "release.json"
CACHE = Path("/var/tmp/william-reader-binary")
READER_CLOCK_MS = 1767218400000  # 2025-12-31T22:00:00Z


def recompute(receipt: dict) -> str:
    findings = receipt.get("findings") or []
    urgent = sum(1 for finding in findings if finding.get("tier") == 1)
    maintenance = sum(1 for finding in findings if finding.get("tier") == 2)
    receipt["urgent_count"] = urgent
    receipt["maintenance_count"] = maintenance
    if receipt.get("unavailable"):
        state = "unavailable"
    elif receipt.get("checked_at_ms") is None:
        state = "not_checked_yet"
    elif urgent:
        state = "needs_attention"
    elif receipt.get("incomplete") or (receipt.get("days_unreadable") or 0) > 0:
        state = "incomplete"
    elif maintenance:
        state = "maintenance"
    else:
        state = "ok"
    receipt["state"] = state
    return state


def reader_binary() -> Path:
    """The pinned reader, with the talent roots that sit beside ``bin/``."""
    release = json.loads(RELEASE.read_text(encoding="utf-8"))
    CACHE.mkdir(parents=True, exist_ok=True)
    stamp = CACHE / "sha256"
    prefix = Path("/var/tmp/william-reader-prefix")
    binary = prefix / "bin" / "solstone-core"
    if (
        binary.is_file()
        and stamp.is_file()
        and stamp.read_text(encoding="utf-8").strip() == release["sha256"]
    ):
        return binary
    archive = CACHE / "journal.tgz"
    if not archive.is_file():
        urllib.request.urlretrieve(release["url"], archive)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != release["sha256"]:
        raise SystemExit(f"reader archive sha256 {digest} != {release['sha256']}")
    if prefix.exists():
        shutil.rmtree(prefix)
    prefix.mkdir(parents=True)
    with tarfile.open(archive) as tar:
        tar.extractall(prefix, filter="data")
    binary.chmod(0o755)
    stamp.write_text(release["sha256"] + "\n", encoding="utf-8")
    return binary


def _drop_build_disk(receipt: dict) -> None:
    findings = receipt.get("findings") or []
    kinds = [finding.get("kind") for finding in findings if finding.get("tier") == 1]
    if kinds == ["low_disk_space"] or (kinds and set(kinds) == {"low_disk_space"}):
        receipt["findings"] = [finding for finding in findings if finding.get("kind") != "low_disk_space"]
    receipt.pop("journal_disk", None)


def write_receipt(journal: Path = JOURNAL) -> dict:
    binary = reader_binary()
    copy_root = Path(tempfile.mkdtemp(prefix="william-integrity-", dir="/var/tmp"))
    try:
        copy = copy_root / "journal"
        subprocess.run(["cp", "-a", str(journal), str(copy)], check=True)
        env = os.environ.copy()
        env["SOLSTONE_JOURNAL"] = str(copy)
        completed = subprocess.run(
            [str(binary), "heartbeat", "--force"],
            cwd=copy,
            env=env,
            text=True,
            capture_output=True,
        )
        receipt_path = copy / "health" / "integrity.json"
        if completed.returncode != 0 or not receipt_path.is_file():
            raise SystemExit(
                "heartbeat did not write a receipt\n"
                + completed.stdout
                + completed.stderr
            )
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        _drop_build_disk(receipt)
        receipt["checked_at_ms"] = READER_CLOCK_MS
        state = recompute(receipt)
        if state != "ok":
            kinds = sorted({finding.get("kind") for finding in receipt.get("findings") or []})
            raise SystemExit(f"integrity recomputed to {state}: {kinds}")
        target = journal / "health" / "integrity.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        target.chmod(0o644)
        return receipt
    finally:
        shutil.rmtree(copy_root, ignore_errors=True)


def main() -> None:
    receipt = write_receipt()
    print(json.dumps({
        "state": receipt["state"],
        "checked_at_ms": receipt["checked_at_ms"],
        "days_checked": receipt.get("days_checked"),
        "findings": len(receipt.get("findings") or []),
    }, sort_keys=True))


if __name__ == "__main__":
    main()
