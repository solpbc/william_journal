# William’s journal on Cloudflare

The landing page opens the read-only journal on Home. It also links to three enriched days and to William’s desktop. The desktop uses the same files that produce his screenshots.

The site runs from this repository. GitHub Actions builds the landing and the Linux/AMD64 reader image on pushes to main and tests the prepared journal. To deploy, check out the tested commit in a clean clone, authenticate Wrangler with the destination Cloudflare account, and run the following with Docker and Wrangler 4.170.0 available.

```sh
python3 site/deploy.py
python3 site/check_reader.py https://read.williams-journal.org
uv run --with playwright python site/check.py --live https://williams-journal.org
```

The deploy rebuilds the desktop feed from the checked-out journal. The image build verifies the pinned release archive, restores the fixture timestamps, and prepares the search and location indexes. Each revision gets its own reader instance. The reader refuses writes and opens on 31 December 2025, the calendar used for Shakespeare’s 1595.

Compare the checkout SHA with `/.well-known/journal-release` on the landing and reader hosts. To roll back, deploy the preceding verified commit from a clean clone and repeat the checks. The zone’s browser privacy rules are set by running `site/configure_zone.py` with a zone-edit token in `CLOUDFLARE_API_TOKEN`.
