"""Check a running, prepared public reader at the given origin."""
import json
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

base = sys.argv[1].rstrip("/")

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


opener = build_opener(NoRedirect())

def get(path, **kwargs):
    request = Request(base + path, **kwargs)
    request.add_header("User-Agent", "williams-journal-site-check")
    return opener.open(request, timeout=95)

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
assert search["total"] > 0 and search["days"] and "romeo" in json.dumps(search["days"]).lower()
coverage = {"start": "20250101", "end": "20251231"}
assert record("/app/map/api/index")["coverage"] == coverage
assert record("/app/body/api/index")["coverage"] == coverage
body = record("/app/body/api/day/20251230")
assert body["has_data"] and body["day"] == "20251230"
for day in ("20250810", "20251022", "20251230"):
    activities = record(f"/app/activities/api/day/{day}/view")["items"]
    assert any(item.get("title") for item in activities)
screens = record("/app/transcripts/api/segments/20250101")["segments"]
assert any(row["stream"] == "desk" and row.get("think") == "thought" for row in screens)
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
print(f"Journal {shell['version']}: fixed clock, prepared search, places, body data, person, media range and read-only edit verified")
