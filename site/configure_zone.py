"""Set the two visitor privacy rules on the William's Journal zone."""
import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

host = "williams-journal.org"

def api(path, method="GET", data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = Request("https://api.cloudflare.com/client/v4" + path, method=method, data=body,
                  headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"],
                           "Content-Type": "application/json"})
    with urlopen(req, timeout=30) as response:
        return json.load(response)["result"]

zones = api("/zones?name=" + host)
if len(zones) != 1 or zones[0]["status"] != "active":
    raise SystemExit("The active domain must be visible to the operator.")
base = "/zones/" + zones[0]["id"] + "/rulesets"
policies = [
    ("http_config_settings", "set_config", {"disable_rum": True}, "Disable automatic visitor analytics"),
    ("http_response_headers_transform", "rewrite", {"headers": {
        key: {"operation": "remove"} for key in ("nel", "report-to", "reporting-endpoints")
    }}, "Remove browser reporting endpoints"),
]
for phase, action, params, description in policies:
    entry = base + "/phases/" + phase + "/entrypoint"
    rule = dict(expression="true", enabled=True, action=action, action_parameters=params, description=description)
    try:
        ruleset = api(entry)
    except HTTPError as exc:
        if exc.code != 404:
            raise
        api(base, "POST", dict(name=description, kind="zone", phase=phase, rules=[rule]))
    else:
        if not any(all(r.get(k) == v for k, v in rule.items() if k != "description") for r in ruleset["rules"]):
            api(base + "/" + ruleset["id"] + "/rules", "POST", rule)
    assert any(all(r.get(k) == v for k, v in rule.items() if k != "description") for r in api(entry)["rules"])
    print(phase, "verified")
