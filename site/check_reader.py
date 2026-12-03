"""Check a running, prepared public reader at the given origin."""
import json
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

base = sys.argv[1].rstrip("/")

def get(path, **kwargs):
    return urlopen(Request(base + path, **kwargs), timeout=95)

def record(path):
    with get(path) as resp:
        return json.load(resp)

shell = record("/api/shell")
assert shell["clock"]["today"] == "20251231"
assert shell["clock"]["tz"] == "Europe/London"
status = record("/app/search/api/status")
assert status["state"] == "ready" and status["pending_changes"] == 0
assert status["indexed"] == status["discovered"] > 0
search = record("/app/search/api/search?q=Romeo")
assert "romeo" in json.dumps(search).lower() and len(json.dumps(search)) > 1000
assert "20251231" in json.dumps(record("/app/map/api/index"))
entity = "/app/entities/api/journal/entity/anne_shakespeare"
before = record(entity)
assert "Anne Shakespeare" in json.dumps(before)
with get("/app/transcripts/api/serve_file/20251230/memos/224000_60/audio.flac",
         headers={"Range":"bytes=0-255"}) as res:
    assert res.status == 206 and res.read()[:4] == b"fLaC"
try:
    get(entity, method="PUT", data=b"{}", headers={"Content-Type":"application/json"})
except HTTPError as exc:
    assert exc.code == 405 and json.load(exc)["reason_code"] == "read_only"
else:
    raise AssertionError("The reader accepted an edit")
assert record(entity) == before
print(f"Journal {shell['version']}: fixed clock, prepared search, places, person, media range and read-only edit verified")
