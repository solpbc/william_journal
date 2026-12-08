#!/usr/bin/env python3
"""Check williams-journal.org: the built files, or the live site.

  uv run --with playwright python site/check.py                 # serve site/public locally and check it
  uv run --with playwright python site/check.py --live https://williams-journal.org

It opens the landing at 1280, 768 and 390 wide in light and dark, and the
desktop at 1440 and 390 and on three moments. It fails on a page error, a
failed request, a request to any other host, sideways overflow on the landing,
an image that stays empty, or a landing link to the journal that does not answer 200. With --live it
also follows those journal links. Screenshots go to --shots.
"""
import argparse, functools, http.server, json, pathlib, socketserver, sys, threading, urllib.request
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

HERE = pathlib.Path(__file__).resolve().parent
CHROME = "/usr/bin/google-chrome"
MOMENTS = ["frame=2025-08-10/", "frame=2025-10-22/", "frame=2025-12-30/"]  # one desk frame on each full day
READER = "https://read.williams-journal.org"
REQUIRED_READER_PATHS = {"/app/home/", "/app/activities/20250810", "/app/activities/20251022",
                         "/app/activities/20251230", "/app/entities/#anne_shakespeare"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


opener = urllib.request.build_opener(NoRedirect())


def serve(root):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *a: None
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def first_frames():
    feed = (HERE / "public/desktop/feed.js").read_text()
    j = json.loads(feed[feed.index("{"):feed.rindex("}") + 1])
    out = []
    for m in MOMENTS:
        day = m.split("=")[1].rstrip("/")
        seg = next(f["seg"] for f in j["frames"] if f["day"] == day)
        out.append(f"?frame={day}/{seg}&quiet=1&reset=1")
    return out


def status(url):
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "williams-journal-site-check"})
    try:
        with opener.open(req, timeout=60) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:  # noqa: BLE001
        return repr(e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", help="check this origin instead of the built files")
    ap.add_argument("--reader", default=READER, help="expected journal origin in the landing links")
    ap.add_argument("--shots", default="/var/tmp/williams-journal-site-check")
    a = ap.parse_args()
    reader = a.reader.rstrip("/")
    shots = pathlib.Path(a.shots); shots.mkdir(parents=True, exist_ok=True)
    srv = None
    if a.live:
        base = a.live.rstrip("/")
    else:
        srv, base = serve(HERE / "public")
    host = urlsplit(base).hostname
    fails, journal_links = [], set()

    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=CHROME if pathlib.Path(CHROME).exists() else None)

        def visit(path, w, h, scheme, tag, mobile=False, landing=False):
            ctx = b.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                color_scheme=scheme, timezone_id="Europe/London", locale="en-GB")
            pg = ctx.new_page(); errs, bad, other = [], [], []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
            pg.on("response", lambda r: bad.append(f"{r.status} {r.url}") if r.status >= 400 else None)
            pg.on("requestfailed", lambda r: bad.append(f"failed {r.url}"))
            pg.on("request", lambda r: other.append(r.url) if not r.url.startswith("data:") and urlsplit(r.url).hostname != host else None)
            pg.goto(base + path, wait_until="networkidle"); pg.wait_for_timeout(1200)
            row = {"page": path, "tag": tag, "errors": errs, "bad": bad, "other_hosts": other}
            if landing:
                row["overflow"] = pg.evaluate("document.documentElement.scrollWidth - innerWidth")
                for href in pg.eval_on_selector_all("a[href]", "xs => xs.map(x => x.href)"):
                    if href.startswith(reader + "/"):
                        journal_links.add(href)
                    if reader != READER and href.startswith(READER + "/"):
                        bad.append(f"preview links to the production reader: {href}")
                    if href.endswith("/desktop/") and urlsplit(href).hostname != host:
                        row.setdefault("bad", []).append(f"desktop link leaves the site: {href}")
                pg.set_viewport_size({"width": w, "height": pg.evaluate("document.documentElement.scrollHeight")})
            # lazy images load once the page is tall enough to show them: wait, then fail on any that stayed empty
            pg.wait_for_function("[...document.images].every(i => i.complete)", timeout=30000)
            row["empty_images"] = pg.eval_on_selector_all("img", "xs => xs.filter(i => !i.naturalWidth).map(i => i.currentSrc || i.src)")
            pg.screenshot(path=str(shots / f"{tag}.png"))
            ctx.close()
            if errs or bad or other or row.get("overflow", 0) > 0 or row["empty_images"]:
                fails.append(row)
            print(json.dumps(row))

        for w, h, mob in [(1280, 800, False), (768, 1024, True), (390, 844, True)]:
            for scheme in ["light", "dark"]:
                visit("/", w, h, scheme, f"landing-{w}-{scheme}", mob, landing=True)
        visit("/desktop/?quiet=1&reset=1", 1440, 900, "light", "desktop-1440")
        visit("/desktop/?quiet=1&reset=1", 390, 844, "light", "desktop-390", True)
        for i, q in enumerate(first_frames()):
            visit("/desktop/" + q, 1440, 900, "light", f"desktop-moment-{i}")
        b.close()

    missing = sorted(reader + path for path in REQUIRED_READER_PATHS if reader + path not in journal_links)
    if missing:
        row = {"missing_reader_links": missing}
        fails.append(row)
        print(json.dumps(row))
    if a.live:
        for url in sorted(journal_links):
            s = status(url)
            print(json.dumps({"journal_link": url, "status": s}))
            if s != 200:
                fails.append({"journal_link": url, "status": s})
    else:
        print(json.dumps({"journal_links_not_followed_offline": sorted(journal_links)}))
    if srv:
        srv.shutdown()
    print(json.dumps({"ok": not fails, "failures": len(fails), "shots": str(shots)}))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
