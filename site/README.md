# William’s journal on the web

The landing page opens the read-only journal on Home. It also links to three full days and to William’s desktop.

Cloudflare serves the landing. Its VPC Service connects the reader Worker to an always-on Linux host through a Tunnel. The release image uses the pinned journal archive and prepared fixture. The reader opens on 31 December 2025, the calendar used for Shakespeare’s 1595.

## Deploy

Start from a clean checkout of a commit that passed the Journal site workflow on main. Authenticate Wrangler and set `WILLIAM_VPC_SERVICE_ID` to the Cloudflare VPC Service ID and `WILLIAM_ORIGIN_SSH` to the SSH target. Set `WILLIAM_SSH` if SSH needs a separate config file. The browser check uses Chrome at `/usr/bin/google-chrome` or Playwright Chromium.

Use an x86-64 Linux host with Docker, its buildx plugin, and noninteractive sudo for the SSH staging command. Place a clone of this repository in `/var/lib/william-reader/source`. Staging builds the reader with William’s identity key, which this repository never contains: put it on the host as a root-only regular file at `/var/lib/william-reader/identity/private.pem`, outside the clone. Enable the Nginx systemd service with [the supplied configuration](reader/nginx.conf), which uses the `www-data` account. Point the VPC Service at its loopback listener on port 18080.

Build a preview at two temporary hostnames in the same zone. This stages the exact revision on the reader host and builds the landing with links to the preview reader.

```sh
python3 site/deploy.py --preview "$PREVIEW_SITE" "$PREVIEW_READER"
python3 site/check_reader.py "https://$PREVIEW_READER"
uv run --with playwright python site/check.py --live "https://$PREVIEW_SITE" --reader "https://$PREVIEW_READER"
```

After both preview checks pass, promote the same checkout. During the migration, use `python3 site/deploy.py --keep-container` to retain the Cloudflare container for rollback. Once it can be retired, use `python3 site/deploy.py` to remove the old Durable Object class. Use that same command for subsequent releases.

```sh
python3 site/check_reader.py https://read.williams-journal.org
uv run --with playwright python site/check.py --live https://williams-journal.org
```

Confirm that `/.well-known/journal-release` on both hosts reports the deployed commit. The reader caches eligible scripts, styles and fonts at the edge under the commit SHA. Journal pages and API requests use the origin.

## Roll back

Keep the previous verified reader image, container, and Nginx route ready. Before removing the Durable Object class, use Wrangler rollback to restore the verified Worker version that served the release. After removal, roll back to a verified version deployed after that change, or redeploy a verified AWS-backed commit with the removal migration. Repeat the live checks and compare the two release endpoints.

The zone’s browser privacy rules can be set with `site/configure_zone.py`. Set `CLOUDFLARE_API_TOKEN` to a token that can read the zone and edit its Configuration Rules and Response Header Transform Rules.
