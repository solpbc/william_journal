import json
import os
from pathlib import Path
import sqlite3
import subprocess

PUBLIC_FIXTURE_MESSAGE = "A public reader build requires a keyless, self-contained fixture."


def refuse_unkeyed_fixture(journal: Path) -> None:
    """A public build stays keyless. A private build may hold the one identity key."""
    private = os.environ.get("WILLIAM_READER_PRIVATE") == "1"
    key = journal / "link" / "ca" / "private.pem"
    symlinks = [path for path in journal.rglob("*") if path.is_symlink()]
    pems = list(journal.rglob("private.pem"))
    if symlinks or (key.is_symlink() if key.exists() else False):
        raise SystemExit(PUBLIC_FIXTURE_MESSAGE)
    if private:
        extras = [path for path in pems if path != key]
        if extras or (key.exists() and not key.is_file()):
            raise SystemExit(PUBLIC_FIXTURE_MESSAGE)
        return
    if key.exists() or pems:
        raise SystemExit(PUBLIC_FIXTURE_MESSAGE)


def main() -> None:
    from stamp import stamp_journal_tree

    journal = Path("/journal")
    refuse_unkeyed_fixture(journal)
    core = "/opt/solstone/bin/solstone-core"
    os.environ["SOLSTONE_JOURNAL"] = str(journal)
    stamp_journal_tree(journal)
    subprocess.run([core, "convey", "--prepare-read-only", "--journal", str(journal)], check=True)
    subprocess.run([core, "indexer", "--journal", str(journal), "--reset", "--rescan-full"], check=True)
    subprocess.run([core, "indexer", "drain", "--journal", str(journal), "--force"], check=True)
    db = journal / "indexer/journal.sqlite"
    with sqlite3.connect(f"file:{db}?mode=rw", uri=True) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
        assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
    config = journal / "config/journal.json"
    data = json.loads(config.read_text())
    views = ["activities", "transcripts", "entities", "map", "body", "year", "search", "speakers"]
    convey = data.setdefault("convey", {})
    convey["pin_offers_seen"] = list(dict.fromkeys(convey.get("pin_offers_seen", []) + views))
    config.write_text(json.dumps(data, ensure_ascii=False) + "\n")
    subprocess.run(["chmod", "-R", "a+rX,a-w", str(journal)], check=True)


if __name__ == "__main__":
    main()
