import json
import os
from pathlib import Path
import sqlite3
import subprocess
from stamp import stamp_journal_tree

journal = Path("/journal")
if (journal / "link/ca/private.pem").exists() or any(p.is_symlink() for p in journal.rglob("*")):
    raise SystemExit("A public reader build requires a keyless, self-contained fixture.")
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
views = ["activities", "transcripts", "entities", "map", "body", "year", "search"]
convey = data.setdefault("convey", {})
convey["pin_offers_seen"] = list(dict.fromkeys(convey.get("pin_offers_seen", []) + views))
config.write_text(json.dumps(data, ensure_ascii=False) + "\n")
subprocess.run(["chmod", "-R", "a+rX,a-w", str(journal)], check=True)
