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
- Stale previews are rejected: an apply sent from a snapshot that a later
  scan or scrape phase replaced will not be written.

## Quick Start

Add this package source under Stash's **Settings → Plugins**:

```text
https://xeanalyth.github.io/stash-scrape-orchestrator/main/index.yml
```

Install **Scrape Orchestrator** from that source and enable it. Use the same
page to update the plugin. Stash must already have the scrapers you want
installed.

After installing or updating, hard-refresh the web UI (`Ctrl+Shift+R`) because
the JavaScript bundle is cached.

Once enabled, you'll find a **Scrape Orchestrator** button on your scenes page.

![The Scrape Orchestrator review page with scan options](docs/screenshots/scan-scenes.png)

*The review page: open it from the Scenes page, set a folder and limit, then
start a scan.*

For the full reviewer walkthrough, see the
[user guide](docs/user-guide.md).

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

![The review pane with candidate strip and Current vs Proposed comparison](docs/screenshots/preview-panel.png)

*Candidate strip on the left, Current vs Proposed comparison on the right.*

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
- Applies, clears, deletes, edits and undos run in the foreground when you
  click the button: the button changes while the request runs and the page
  waits for the result before refreshing and moving on. Failed applies show
  the error in the review pane and Apply history. Scans and scrape phases
  remain queued in the background.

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

## Queues

![The Current Queue table with action, filename and status columns](docs/screenshots/queue-status-panel.png)

*The Current Queue: one row per scene, with its action and status.*

Work runs in two independent background queues:

- **Apply queue** — writes your approved changes to scenes.
- **Scrape queue** — runs scans and **Next Scrape Phase** passes.

Because they are separate, a long scrape never holds up an apply and vice
versa. Neither queue uses Stash's single job slot, so screenshots, metadata
scans and other Stash tasks can keep running alongside them. The **Apply
Queue** and **Scrape Queue** buttons show `IDLE`/`BUSY`/`STUCK`; click a red
one to restart that stuck queue.

**Reset all** clears the review, history and queue, then restarts both queue
workers from scratch. It asks for confirmation first when either queue is busy.

## Development

See the [developer guide](docs/DEVELOPER.md) for the local install/deploy
workflow, the CLI, the `priority.toml` configuration file, the queue workers,
the state and cache files, and the test and check commands.

## Configuration

Most configuration happens in the plugin UI rather than in a file:

- The **Settings** tab holds **Exclude Tags** (removed from every scrape result
  and never applied) and **URLs to Keep when clearing data**.
- The **Scraper Phases** tab sets each scraper's pass (Primary, Secondary,
  Tertiary/xscrape or All the rest) and which scrapers are in **Don't try**.
  Excluded scrapers still run when a scene URL matches their manifest domains.

Both tabs save to `scraper-settings.json` beside the plugin. Changes apply to
the next preview, scan, apply or clear and never touch scene metadata. See the
[Settings tab](docs/user-guide.md#9-settings-tab) and
[Scraper Phases tab](docs/user-guide.md#10-scraper-phases-tab) sections of the
user guide for details.

![The Settings tab with exclude tags and kept URLs](docs/screenshots/config.png)

*The Settings tab.*

![The Scraper Phases tab with pass columns and the Don't try tier](docs/screenshots/scraper-tiers.png)

*The Scraper Phases tab: drag scrapers between passes or into **Don't try**.*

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

## Repository layout

```text
plugin/    Stash plugin: backend, JS UI, priority config, manifest
cli/       Command-line runner over the same core logic
tools/     Deploy and check helpers
tests/     Unit tests
docs/      User and developer guides
```

See the [user guide](docs/user-guide.md) for the reviewer walkthrough, the
[developer guide](docs/DEVELOPER.md) for local setup, state and tests, and
`AGENTS.md` for the operational deep dive (backend modes, state details,
logging, gotchas).
