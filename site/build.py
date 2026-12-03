#!/usr/bin/env python3
"""Build williams-journal.org's static files into site/public/.

The landing comes from site/src/, the desktop from desktop/. The desktop's
feed is rebuilt from build/journal first (desktop/feed.py), so the site shows
the journal as it stands, and the faces it uses are copied in beside it.
Everything here is already public in this repo. Standard library only.

usage: python3 site/build.py [--reader https://read.williams-journal.org] [--no-feed]
"""
import argparse, json, pathlib, re, shutil, subprocess, sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SRC, OUT, DESK = HERE / "src", HERE / "public", ROOT / "desktop"
DESK_FILES = ["index.html", "base.css", "core.js", "stage.js", "data.js"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reader", default="https://read.williams-journal.org", help="the read-only journal's origin")
    ap.add_argument("--no-feed", action="store_true", help="use desktop/feed.js as it is")
    a = ap.parse_args()
    reader = a.reader.rstrip("/")

    if not a.no_feed:
        subprocess.run([sys.executable, str(DESK / "feed.py")], check=True, cwd=ROOT)

    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "static").mkdir(parents=True)

    # the landing
    html = (SRC / "index.html").read_text()
    html = html.replace("{{SUN_SVG}}", (SRC / "sun.svg").read_text().strip().replace("<svg ", '<svg aria-hidden="true" ', 1))
    html = html.replace("{{THEATRE_SVG}}", (SRC / "theatre.svg").read_text().strip()).replace("{{READER}}", reader)
    left = re.findall(r"\{\{[A-Z_]+\}\}", html)
    assert not left, f"unfilled: {left}"
    (OUT / "index.html").write_text(html)
    shutil.copytree(SRC / "static", OUT / "static", dirs_exist_ok=True)
    # files that sit at the site's root as they are (robots.txt, a sitemap, headers):
    # put them in src/root/, never in public/, which this script rebuilds from scratch
    if (SRC / "root").is_dir():
        shutil.copytree(SRC / "root", OUT, dirs_exist_ok=True)

    # the desktop, with its faces beside it
    d = OUT / "desktop"
    (d / "faces").mkdir(parents=True)
    for name in DESK_FILES:
        shutil.copy2(DESK / name, d / name)
    shutil.copytree(DESK / "fonts", d / "fonts")
    feed = (DESK / "feed.js").read_text()
    faces = sorted(set(re.findall(r'"\.\./build/journal/entities/([a-z0-9_]+)/photo\.jpg"', feed)))
    for fid in faces:
        shutil.copy2(ROOT / "build/journal/entities" / fid / "photo.jpg", d / "faces" / f"{fid}.jpg")
    feed = re.sub(r'"\.\./build/journal/entities/([a-z0-9_]+)/photo\.jpg"', r'"faces/\1.jpg"', feed)
    assert "../" not in feed, "the feed still points outside the desktop"
    (d / "feed.js").write_text(feed)
    page = (d / "index.html").read_text()
    if 'rel="icon"' not in page:
        page = page.replace("<title>", '<link rel="icon" href="data:,">\n<title>', 1)
    (d / "index.html").write_text(page)

    files = [p for p in OUT.rglob("*") if p.is_file()]
    size = sum(p.stat().st_size for p in files)
    print(json.dumps({"out": str(OUT.relative_to(ROOT)), "files": len(files), "bytes": size,
                      "faces": len(faces), "reader": reader}))


if __name__ == "__main__":
    main()
