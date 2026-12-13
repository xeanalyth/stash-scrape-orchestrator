# Scene Orchestrator

Priority-aware scene scraping for [Stash](https://stashapp.cc), with a
field-by-field review UI and a durable background queue. Nothing is written
until you approve the proposed changes.

The project has two front ends over the same core logic:

- a **Stash plugin** with a full-page review UI at `/scrapeorchestrator` and a
  **Scrape preview** button on scene pages;
- a **CLI** for dry runs, benchmarking and one-off applies.

Scraping goes through Stash's own `scrapeSingleScene`; applying uses
`sceneUpdate`, so Stash hooks and plugins run normally. The Stash database is
never edited directly.

## Highlights

- Ranks candidates across the scrapers installed in Stash (ideally the
  [**xscrape**](https://github.com/xeanalyth/xscrape) collection) instead of
  trusting the first result.
- Phased scraping: the **1st Pass** covers source/filename matches, search
  hints and the primary sites; later passes run only when you ask for them.
- One review screen per scene: current vs proposed values, candidate
  thumbnails, per-field ticks, editable studio, tag/performer pills.
- Manual edits: add performers, tags, URLs, studio or scalar values, and clear
  unwanted current values before applying.
- Durable apply/scrape queue that survives refreshes, with apply history,
  undo, re-review and thumbnail regeneration.
- Stale previews are rejected: an apply queued from a snapshot that a later
  scan or scrape phase replaced will not be written.

## How scraping works

The passes, in order, plus the exclusion tier:

1. **1st Pass** — scrapers whose name/domain appears in the filename or a
   scene URL, optional DuckDuckGo/FlareSolverr search hints (only when no
   source matched), and the configured primary lookup sites.
2. **2nd Pass** — the configured secondary sites.
3. **3rd Pass** — the
   [xscrape](https://github.com/xeanalyth/xscrape) collection. xscrape
   scrapers are added here by default, including newly installed ones.
4. **4th Pass** — every other installed scene scraper. Scrapers that are not
   part of xscrape go here by default.
5. **Don't try** — an exclusion tier, not a scrape pass: scrapers placed here
   are skipped for filename/title matches and for every later pass. The one
   exception is a scene URL that matches the scraper's own manifest domains:
   an explicit URL is authoritative, so that scraper still runs in the 1st
   Pass. It is never offered a title search.

A pass always queries every scraper in it; a good early result does not skip
the rest of the pass. When the pass finishes, the orchestrator sorts the
results and returns a candidate list, best first. The passes are configurable
on the **Scraper Phases** screen (Scraper Priority): drag scrapers between the
1st, 2nd, 3rd and 4th Pass columns, or into **Don't try**, then Save.

A normal scan runs the 1st Pass only. **Next Scrape Phase** advances one pass
per press and replaces the candidate list with that pass's results, while the
Scraper history keeps a note of earlier passes.

Each scraper gets the URL that matched it, so a scene with several source URLs
can be scraped on several sites. A matching URL also lets a scraper in **Don't
try** run for that one pass; it still never runs a title or filename search.
Jellyfin/local URLs are never used as scrape sources.

Filename/title-only matches must be clearly better than URL matches: a URL
match passes at `min_score`, a title match needs `min_score + 0.10`. Weak
candidates are hidden when a strong one exists; otherwise the single best weak
candidate is shown marked **WEAK** and apply asks for confirmation.

## Review UI

The full page at `/scrapeorchestrator` contains:

- **Current Queue** — where a current scan is detailed: progress, counts, the
  **Stop** control, and every scene in the run as one stable row. Scans run in
  the queue (not Stash's job slot) and write every scene into `scan-state.json`
  up front, so the whole run is visible immediately. If the query returns fewer
  scenes than requested, a message above the review explains how many matched.
  Each scene starts as **First Scrape** and the scan's First Scrape pass
  finishes before any queued apply or dig job runs. Rows show queued/running
  jobs first, then the review list, then finished rows newest first; running
  scrapes show the pass and progress (`Scrape 2/4`, `2nd Pass 3/7`). Filters: Pending,
  Applied, Kept Current, Ignored, Deleted, plus a filename search.
- **Review pane** — one scene at a time. `First`/`Last` and the `←`/`→` arrows
  walk every record regardless of status; **Next (to action)** jumps to the
  next later item that still needs attention (not applied, kept, ignored,
  queued or applying). The selected scene is mirrored as `#scene=<id>`.
- **Comparison table** — Cover, Title, Code, Date, Details, URLs, Studio,
  Performers, Tags, plus an **Organised** row. Every row is ticked by default;
  untick a row to leave that field untouched.
- **Candidate strip** — thumbnails and scores for each scraper result. Click a
  candidate to compare it; click a thumbnail to choose the cover.
- **Search** — the box is prefilled with the filename. A search string reruns
  the passes from the 1st Pass, one pass at a time; a pasted URL is treated as
  an authoritative source URL and runs in one pass.
- **Actions** — Clear current data, Delete scene, Keep Current, Ignore,
  Next Scrape Phase and Apply Proposed.

### Review details

- The header shows the active search string as its title, the original
  filename in smaller text, and the scene's full file path underneath.
- Tags and performers are pills on both sides. The Proposed column is the
  result; clicking a Proposed pill toggles its inclusion. Clicking a Current
  pill toggles keeping that current value; removing it also removes it from
  the Proposed result. Unknown tags/performers are created in Stash on apply.
- The Proposed URL list contains the candidate's URLs plus the current ones
  you kept. Each URL opens in a new tab, with matches highlighted and new URLs
  badged **NEW**.
- Studio is an editable text field on the Proposed side. While typing, the
  plugin resolves it against Stash and shows **MATCH**, **WILL CREATE** or
  **BANNED**.
- **Take new thumbnail** calls Stash's `sceneGenerateScreenshot`; the UI polls
  until the screenshot's ETag changes, so the browser never reuses the old
  cached cover.
- Applies are queued and processed one at a time. Failed jobs show **Retry**
  and **Go to item**.

## Apply semantics

All fields are applied from the candidate by default: every comparison row is
ticked, and the Proposed column is what gets written. Untick a field's checkbox
to exclude that field from the apply; an unticked field is left untouched.

- **Scalars** (title, code, date, details) take the Proposed value when the
  scraper returned one.
- **URLs, performers and tags** replace the field with the Proposed column:
  the candidate's values plus any current values you kept there. Remove a
  current pill or URL to drop it from the result.
- The cover follows the selected thumbnail; a cover that Stash cannot download
  is skipped without failing the rest of the apply.
- **Organised** is ticked by default and locked for already-organised scenes.
- **Keep Current** / **MARK ORGANISED** work without a scraper hit. Every
  value in the Current column is editable (title, code, date, details and
  studio as text; URLs, performers and tags by removing pills/URLs or adding
  with the **+** control). **Keep Current** with no edits just logs a keep
  pass; with edits it applies exactly those current-side values. **MARK
  ORGANISED** always organises; **Keep Current** asks whether to organise an
  unorganised scene (declining keeps it unorganised). Both log the pass and
  can be undone or returned to review.
- Every apply is appended to `apply-history.jsonl` with a before-snapshot, so
  the last one can be undone from the Current Queue page.

## Queue and worker

Apply and scrape jobs live in `plugin/queue.json`. They run in two detached
worker processes, both started with `queue_start`: a **scrape** runner for
scan/dig jobs and an **action** runner for applies. Neither uses Stash's job
runner, so Stash's single job slot stays free for screenshots, metadata scans
and other tasks. Keeping actions on their own runner means a queued apply is
written quickly instead of waiting behind a long scrape. The lanes have
separate locks and logs: **apply** (`queue-worker.lock`,
`queue-worker.log`) and **scrape** (`queue-scraper.lock`,
`queue-scraper.log`). The First Scrape pass is a `scan` job in the scrape lane
too: **Start scan** and the **Scan scenes** Stash task call `scan_enqueue`
instead of running in Stash's job slot.

The **Apply Queue** and **Scrape Queue** buttons at the right of the
Review/Settings row show `IDLE`/`BUSY`/`STUCK`. They turn red only while a job
has been applying for more than five minutes; an idle lane stays green even if
its worker has exited. Clicking a red button restarts that lane's worker
(`queue_restart`).

**Reset all** clears the review and stops both runners before starting fresh
ones; it warns first when a lane is busy.

## Install / update

Add this package source under Stash's **Settings → Plugins**:

```text
https://xeanalyth.github.io/stash-scrape-orchestrator/main/index.yml
```

Install **Scrape Orchestrator** from that source and enable it. Use the same
page to update the plugin. Stash must already have the scrapers you want
installed.

After installing or updating, hard-refresh the web UI (`Ctrl+Shift+R`) because
the JavaScript bundle is cached.

Publishing is automatic: a push to `main` that changes `plugin/**` builds
`index.yml` and the installable zip and deploys them to GitHub Pages (see
`.github/workflows/deploy.yml`).

## Development install

For development from this checkout, `tools/deploy.py` copies `plugin/*` into
the Stash plugin directory inside the container and reloads plugins:

```sh
python3 tools/deploy.py                 # bump manifest, copy, reload
python3 tools/deploy.py --no-reload
```

Override the defaults with `--container`, `--plugin-path` and `--graphql`, or
`STASH_CONTAINER`, `STASH_PLUGIN_PATH` and `STASH_GRAPHQL`. A manual install is
a copy of `plugin/*` to the installed path followed by **Settings → Plugins →
Reload plugins**. Do not reload plugins while a scan or apply is running; the
Stash task process is killed and the job is reported as failed.

## CLI

```sh
python3 cli/scrape_orchestrator.py --file /path/to/scene.mp4
python3 cli/scrape_orchestrator.py --url https://... --title "..."
python3 cli/scrape_orchestrator.py --scene-id 123 --file /path/to/scene.mp4 --apply
```

Useful flags: `--config`, `--timeout`, `--concurrency`, `--min-score`,
`--no-fallback`, `--verbose`, `--json`.

## Configuration

`plugin/priority.toml` drives matching:

| Section | Purpose |
| --- | --- |
| `[priority]` | `primary`, `secondary`, `xscrape` lists, plus `exclude`. Excluded scrapers are skipped except when a scene URL matches their manifest domains. |
| `[site_aliases]` | Filename/site aliases that identify a scraper. |
| `[apply]` | Banned studios, studio aliases, tag rules, tag→performer promotion. |
| `[search_hints]` | Optional DuckDuckGo/FlareSolverr lookups. |
| `[orchestrator]` | `timeout_seconds`, `concurrency`, `min_score`, `max_fallback`, and the preview budget (`preview_budget_seconds`, `preview_seconds_per_scraper`, `preview_max_seconds`). |

The same file is used by the plugin and the CLI. `cli/scrape_orchestrator.py`
intentionally mirrors `plugin/orchestrator_core.py`; keep the two in sync.

## State and cache

State files live beside the installed plugin:

| File | Purpose |
| --- | --- |
| `scan-state.json` | Review items, order, progress and stored previews. |
| `applied.json` | Applied scene IDs, excluded from future scans. |
| `skipped.json` | Ignored scene IDs, used to mark items done in a scan. |
| `deleted.json` | Scenes destroyed through Delete; shown only in Current Queue. |
| `queue.json` | Durable apply/scrape jobs and the worker PID. |
| `apply-history.jsonl` | One line per apply/keep/delete, with before snapshots. |
| `scene-overrides.json` | Cleared-metadata snapshots and thumbnail overrides. |
| `image-cache/` | Uuencoded candidate images, capped at 400 files. |

Deleting `scan-state.json` resets the review. Deleting `applied.json` makes
previously applied scenes eligible again. Ignored scenes intentionally return
in a fresh scan.

## Proxy / environment

The Stash GraphQL endpoint defaults to `http://localhost:9999/graphql` and
can be overridden with `STASH_GRAPHQL_URL` (CLI: `--url-endpoint`). Set
`SCRAPE_ORCHESTRATOR_STATE` and the related variables to relocate state.
Copy `.env.example` to `.env` for local endpoint/deploy settings;
`tools/deploy.py` loads it automatically, and `.env` is gitignored.

`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and their lowercase forms are honoured
for outbound requests. Local/private hosts are always bypassed: loopback
(`localhost`, `127.0.0.1`, `::1`), private/RFC1918 addresses, `.local` names
and single-label Docker services such as `flaresolverr` and `jellyfin`.
Never commit proxy credentials.

The plugin talks only to Stash's GraphQL API and, for search hints,
DuckDuckGo/FlareSolverr. Individual sites are scraped by Stash itself using
Stash's own proxy settings.

## Tests and checks

```sh
python3 -m unittest discover -s tests
python3 tools/check.py
```

`check.py` runs syntax checks, the unit tests and the manifest/core-sync
checks without deploying. Individual syntax checks:

```sh
python3 -m py_compile plugin/ScrapeOrchestrator.py \
  plugin/orchestrator_core.py cli/scrape_orchestrator.py tools/deploy.py
node --check plugin/ScrapeOrchestrator.js
```

## Repository layout

```text
plugin/    Stash plugin: backend, JS UI, priority config, manifest
cli/       Command-line runner over the same core logic
tools/     Deploy and check helpers
tests/     Unit tests
docs/      User guide
```

See `docs/user-guide.md` for the reviewer walkthrough and `AGENTS.md` for the
operational deep dive (backend modes, state details, logging, gotchas).
