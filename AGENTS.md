# AGENTS.md — Scene Orchestrator (`orchestrator`)

Operational guide for agents working on this repository. Read this before
changing the plugin or CLI.

## What this project is

This repository is **orchestrator**, also called **Scene Orchestrator**: a
scene management UI inside Stash. It adds ranking, review, queueing and apply
workflows on top of Stash's native scraping. It leverages the scrapers
installed in Stash — ideally the **xscrape** collection — to make bulk scene
scraping smarter and safer.

It scrapes scenes through Stash's own scrapers, ranks candidates, and presents
a field-by-field review before writing anything. Writes use `sceneUpdate` so
Stash hooks run. The project never edits the Stash database directly.

Two front ends share one core:

- **Plugin** (`plugin/`): Stash backend + JS review UI at
  `/scrapeorchestrator`; also adds a **Scrape preview** button to scene pages.
- **CLI** (`cli/scrape_orchestrator.py`): dry runs, one-off applies,
  benchmarking.

## Repository boundaries

This repository owns only the orchestrator plugin and CLI.

- `../xscrape` is a separate project with its own `AGENTS.md`, packages,
  manifests, install scripts and release pipeline. Do **not** edit, move,
  delete, build, install or release anything under `../xscrape` from this
  repository or session.
- That includes xscrape scraper YAMLs, `*_scraper.py` files, `search-helper`,
  `_xscrape_shared`, package manifests, `install-scrapers.sh`,
  `tools/packages.toml`, `dist/`, and the published package index.
- Reading `../xscrape` is fine when verifying scraper IDs, manifests or
  behaviour, but treat it as read-only input.
- If orchestrator work needs a scraper-side change (for example a new scraper
  ID, a `-script` default, search-helper packaging, or proxy handling), write
  down the exact requirement and hand it to an agent working in `../xscrape`.
  Do not make the change here.
- Every xscrape enhancement identified here must be recorded by that agent in
  `../xscrape/docs/BACKLOG.md` (the successor to the retired
  `PLUGIN-ENHANCEMENTS.md`). Include the site/target, current behaviour,
  desired change and priority. That document is the standard backlog; a
  chat-only note is not sufficient.
- The orchestrator may adapt to scraper changes at runtime (see
  `scraper_id_alias()`), but that adaptation belongs in this repo and must not
  require editing xscrape.
- Deploying or reloading scrapers is an xscrape responsibility. This repo only
  deploys its own plugin via `tools/deploy.py`.

## Environment

- Stash GraphQL endpoint: `STASH_GRAPHQL_URL` (CLI also accepts
  `--url-endpoint`); the code defaults to `http://localhost:9999/graphql`.
- Deploy target: `tools/deploy.py` takes `--container` / `STASH_CONTAINER`
  and `--plugin-path` / `STASH_PLUGIN_PATH` (default
  `/root/.stash/plugins/ScrapeOrchestrator`).
- Python: 3.11+ (`tomllib`), no third-party dependencies.
- Scraping happens inside Stash using Stash's proxy configuration. This
  project only talks to Stash's GraphQL API and (for search hints)
  DuckDuckGo/FlareSolverr.

Workstation-specific values (hosts, bind mounts, checkout paths) belong in
`_local/environment.md`, which is gitignored. Do not add them to tracked files.

### Proxy rules

Honour `HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY` and lowercase variants in
code and shell tests. Never hard-code credentials.

Always bypass the proxy for:

- loopback: `localhost`, `127.0.0.1`, `::1`
- private/RFC1918 addresses and anything ending in `.local`
- single-label Docker service names such as `flaresolverr` and `jellyfin`

`orchestrator_core.py` does this automatically via `_local_host` /
`is_local_url`; the CLI's Stash calls use the same helpers. When testing from
the shell, set `NO_PROXY` / `no_proxy` for the command rather than bypassing
the proxy logic.

## Deploying changes

```sh
cd <repository>
python3 tools/deploy.py                 # bump manifest, docker cp, reload
python3 tools/deploy.py --no-reload
```

Then hard-refresh the Stash UI (`Ctrl+Shift+R`). The JS bundle is cached.
Do **not** reload plugins while an apply is running: the plugin process is
terminated (`signal: terminated`) and the apply is reported as failed.

Manual deploy is a copy of `plugin/*` into the installed path, then
**Settings → Plugins → Reload plugins**.

## Publishing the plugin package

The public repository is
`git@github.com:xeanalyth/stash-scrape-orchestrator.git`. Its GitHub Pages
site is the Stash plugin package source:

```text
https://xeanalyth.github.io/stash-scrape-orchestrator/main/index.yml
```

A push to `main` that touches `plugin/**`, `build_site.sh` or the workflow runs
`.github/workflows/deploy.yml`. The build step runs `build_site.sh
_site/<branch>`, which:

- zips the tracked contents of `plugin/` at `HEAD` into
  `ScrapeOrchestrator.zip` (runtime files never enter the package);
- writes `index.yml` with the id/name/description from `plugin/manifest`, the
  version from `plugin/ScrapeOrchestrator.yml` plus the plugin commit hash,
  the commit date, and the zip's SHA-256.

The Pages artifact is `_site/`, so the published paths are
`/main/index.yml` and `/main/ScrapeOrchestrator.zip`. Use
`workflow_dispatch` to republish without a code change. `plugin/manifest` has
`source_repository` set to the same index URL so Stash's plugin manager can
check for updates.

Build locally with `./build_site.sh _site/main` (the output is gitignored).
`.github/workflows/check.yml` runs syntax checks and the unit tests on pushes
and pull requests.

## Repository layout

| Path | Purpose |
| --- | --- |
| `plugin/ScrapeOrchestrator.yml` | Plugin definition, task, route/UI registration. |
| `plugin/ScrapeOrchestrator.py` | Backend operations (preview/scan/review/apply). |
| `plugin/orchestrator_core.py` | Tiers, matching, scraping, scoring, alias lookup. |
| `plugin/priority.toml` | Site priority, aliases, apply rules, search hints. |
| `plugin/ScrapeOrchestrator.js` | Full-page review UI and scene-page panel. |
| `plugin/manifest` | Version hash + date. Updated by `tools/deploy.py`. |
| `cli/scrape_orchestrator.py` | CLI copy of the core logic; keep in sync. |
| `tools/deploy.py` | Manifest bump + deploy + reload. |
| `docs/` | User-facing documentation (for example `docs/user-guide.md`). |
| `_local/` | Local development notes, reports and session logs. Gitignored. |

Put reports, session notes and other development-only documents in `_local/`,
never in `docs/` or elsewhere in the tracked tree. `docs/` is for material that
belongs with the published repository (the user guide).

`cli/scrape_orchestrator.py` intentionally duplicates
`plugin/orchestrator_core.py`. When you change one, copy it to the other and
keep the only differences path-related.

## Backend operations

All calls use `runPluginOperation` and an args map with `mode`:

| Mode | Purpose |
| --- | --- |
| `preview` | Live preview for one scene (`scene_id`). |
| `bulk_list` | List candidate scenes without scanning. |
| `folder_list` | List Stash library roots or a folder's children (folder browser). |
| `scan` | Scan loop; runs in the detached scrape worker, writes previews to state as it goes. Args include `skip_existing_urls`. |
| `scan_enqueue` | Queue a scan for the scrape worker and start it; used by the UI and the **Scan scenes** Stash task. |
| `scan_status` | Progress, counts, pending review list, per-lane queue state. |
| `scan_stop` | Terminate a running scan (or drop a queued one). |
| `review_get` | Stored preview for one scene. |
| `review_mark` | Set an item status (`applied`, `ignored`, `pending`). |
| `studio_check` | Resolve a typed studio name (aliases, bans) against Stash and report MATCH / WILL CREATE. |
| `candidate_image` | Download one candidate image as a data URL. |
| `candidate_images` | Batch-read candidate images from the uuencoded image cache (optional bounded fetch). |
| `generate_thumbnail` | Regenerate a scene thumbnail from the video via `sceneGenerateScreenshot`. |
| `thumbnail_status` | Report whether the generated thumbnail is on disk yet and return a fresh cache-busted URL. |
| `deepen` | Run the next scrape phase for a stored scene. |
| `delete_scene` | Delete a scene through `sceneDestroy`; optional file/generated deletion. |
| `queue_enqueue` | Persist an apply/dig job in `queue.json`. |
| `queue_list` / `queue_clear` / `queue_remove` / `queue_retry` | Manage the durable job queue. |
| `queue_start` | Spawns the detached queue workers and returns; does not hold Stash's job slot. |
| `queue_restart` | Restart one lane's worker (`lane`), clearing a dead/stuck runner. |
| `queue_process` | Worker loop that processes queued jobs for one lane. |
| `reset_all` | Wipe the review, history, queue, overrides and image cache; stops both queue runners and starts fresh ones (see below). |
| `apply_history` | Read the apply history for a scene. |
| `undo_apply` | Restore the last before-snapshot for a scene and return it to review. |
| `clear_current` | Remove scene metadata (keeping local/configured URLs and fingerprints) and take a fresh thumbnail from the video. |
| `general_settings` / `general_settings_save` | Read/save the Settings page: excluded tags and URL prefixes kept when clearing. |
| `scrapers_list` / `priority_save` | Read/save the Scraper Phases tier assignments. |
| `xscrape_status` | Check Stash's Metadata Providers → Scrapers package source and how much of the xscrape collection is installed. |
| `xscrape_setup` | Add the xscrape package source and queue missing/outdated xscrape packages for install (`add_source`, `install`, `update` flags). |
| `apply` | Scrape and write selected fields via `sceneUpdate`. |

Important: `runPluginOperation` returns the plugin answer object directly
(not wrapped in `{ "output": ... }`). The UI's `runOperation` handles both
shapes.

### Apply payload

```json
{
  "mode": "apply",
  "scene_id": "123",
  "scraper": "xnxx",
  "title": "source title",
  "url": "https://the-matching-scene-url",
  "fields": ["title", "urls", "tags", "performers"],
  "organized": false,
  "performers": ["Name", "Another Name"],
  "tags": ["Tag Name", "Another Tag"],
  "delete_urls": ["https://old.example/scene"],
  "exclude_studio": false
}
```

- `fields` controls which blocks run. `cover` is a field key.
- `preview_rev` is the stored review snapshot the field selection came from.
  The queued apply is rejected before any write if the scene's stored preview
  now has a different revision (a new scan or dig replaced it), so an older
  field selection can never be applied to newer results. Jobs without the
  field (older queue entries, the scene-page panel) skip the check.
  `clear_current` returns the item to review, which stamps a new revision, so
  its reply includes that `preview_rev`; the review pane adopts it and a
  following **Keep Current** is not mistaken for a stale selection.
- `tags` and `performers` are the exact reviewed result: the current values
  kept, the selected candidate's values, and manual additions, with removals
  already applied. `sceneUpdate` replaces the whole list, so apply never merges
  a fresh scrape result into the scene and there are no include/exclude lists.
  An empty list clears that field. Keep Current sends the current-side list;
  Apply Proposed sends the proposed-side list.
- If `tags`/`performers` is absent (an older queued job or a cached UI bundle),
  that block is left untouched and logged. It is never interpreted as a clear.
- After the re-scrape, the apply compares the result with the stored preview
  candidate. URLs the reviewer never saw, and scalars or a studio that
  changed, are returned as `warnings`, logged, stored in apply history and
  shown as a ⚠ on the Current Queue row. Tags and performers cannot drift:
  they come only from the approved list. This warns but never blocks;
  `preview_rev` still rejects a preview that was replaced entirely.
- Manual values (the review's edit controls, and **Keep Current**): send the
  touched fields in `fields` plus `manual_values` (`title`, `code`, `details`,
  `date`), `manual_studio`, `extra_urls` and `delete_urls`. Manual tag and
  performer additions are folded into the final `tags`/`performers` lists.
  `keep_as_is: true` marks the pass as a keep in history and on the item.
  `allow_empty_manual: true` lets an empty `manual_values` entry clear that
  field instead of falling back to the scraper value; `clear_studio: true`
  clears the studio. **Keep Current** sends no scraper, so the lists are built
  from what the scene already has.

## Scan and review state

State lives beside the installed plugin:

- `scan-state.json` — items, order, progress, stored previews.
- `applied.json` — scene IDs applied; excluded from future scans.
- `skipped.json` — scene IDs ignored; used to mark items done in a scan.
- `deleted.json` — scene IDs destroyed through Delete; never shown in the
  review pane, only in Current Queue.
- `worker-log-offsets.json` — bytes already replayed from each lane's worker
  log into Stash's log stream. Deleting it makes the next plugin call resume at
  the end of the existing worker logs (old history is not replayed).

The separate `applied.json` / `skipped.json` / `deleted.json` files exist
because a scan task holds its own in-memory state and rewrites
`scan-state.json` on every item. Without them, applying/skipping/deleting
during a running scan was overwritten back to `pending`. New scans only exclude
**applied** scenes; skipped scenes return in a fresh scan, which is intentional.

`applied.json` is the single source of truth for applied scenes; `scan_status`
and `applied_scene_ids` ignore the `applied` list and stale item statuses in
`scan-state.json` (and an item status of `applied`/`ignored` whose file entry is
gone is shown as `pending`). Saves from long-running tasks only replace a
stored preview when their own preview revision is newer, so a snapshot loaded
before a return-to-review cannot resurrect the old status.

Deleting `scan-state.json` resets the review; deleting `applied.json` makes
previously applied scenes eligible again.

Candidate images (both the candidate-strip thumbnails and the big preview
thumbnail) are cached as **uuencoded text**: one `image-cache/<sha256>.uu` file
per scene/scraper/result beside the plugin state, MIME sniffed from the bytes
and served as a data URL. `candidate_image` returns a cached copy without
touching the scraper or the site; on a miss it downloads the image URL stored
with the preview (no scraper run) and only then re-scrapes. `candidate_images`
reads the cache for the whole candidate list first and, when `fetch` is set,
downloads up to eight missing images in parallel (four workers, one prune at
the end) from their stored URLs. The UI calls it twice: a cache-only pass
paints ready thumbnails immediately, then a fetch pass fills the rest in the
background. The cache is capped at 400 files (oldest pruned) and `reset_all`
clears it.

`reset_all` (the header's **Reset all**) discards the review, applied/skipped/
deleted history, queue, overrides and image cache, keeping `.before-reset`
backups. It stops both queue workers first (SIGTERM then SIGKILL, the same
path as `queue_restart`), clears `queue.json`, then calls `queue_start` so both
lanes come up fresh; an interrupted apply is not retried. A running scan still
blocks it. The UI asks for confirmation twice when a lane is busy: once for the
reset and once to stop the busy runners.

### Statuses

`pending`, `error`, `no_match` are reviewable. Applied and ignored items stay
in the review list (marked `DONE · APPLIED` / `DONE · IGNORED`, with a
**Return to review** button) so every item can be revisited. Returning an item
removes its `applied.json`/`skipped.json` entry, re-reads the pane, and forgets
the previous scrape-phase progress: the next scrape starts again at phase 1
(`Scrape 1/N`). `deleted` items
are the exception: they leave the review pane and appear only in Current Queue
as `Delete`/`Deleted`, with no **Go to item** button.

When there is nothing to change, the UI's primary button is **Next**
and advances to the next unactioned item. If the scene is not organized, that
button is **MARK ORGANISED** and queues an organization-only apply (no values).
**Ignore** marks the current item done and advances.

**Keep Current** keeps the scene's own metadata instead of applying a scraper
result. Every value in the Current column is editable: title, code, date,
details and studio are text fields (a changed one is outlined; an empty studio
shows a **+** that opens the same editor), URLs and
tags/performers are removed by clicking their pill or **×**, and new ones are
added with the row's **+** control. The Performers and Tags rows also have a
**+** on the Current side: what you type there appears as a pill in the Current
column only (it is still sent to apply through the `extra_*` list so it gets
written to the scene), never echoed on the Proposed side. Typed tags are
checked against Stash and the pill shows MATCH for an existing tag or
will create for a new one. Pressing **Keep Current** with
no edits
just logs a keep pass (no scraper hit), with `action: "keep"` and a
before-snapshot. With edits it applies those current-side values in the
foreground (no scraper, so the merge starts from what Stash already has): edited
scalars go as manual values (clearing a field writes an empty value), the
studio is created/kept/cleared, and additions/removals use the extra/delete
lists. When the scene is not organised yet, **Keep Current** first asks
whether to organise it as part of the pass (OK keeps and organises, Cancel
keeps it unorganised); **MARK ORGANISED** always organises. A kept item shows
`DONE · KEPT`, appears in Current Queue as `Keep Current`/`Kept`, and its row
offers **Undo** (restore the snapshot and return to review) and **Go To Item**
(open the scene in the review panel).

## Selection / ranking logic

`priority.toml` drives everything:

- `[priority] primary` / `secondary` / `xscrape`: scraper IDs or names.
  `xscrape` lists the remaining xscrape collection; anything installed outside
  those groups is treated as "other".
- `[site_aliases]`: filename aliases.
- `[apply]`: banned studios, studio aliases, tag rules,
  `tags_as_performers`.
- `[search_hints]`: optional DuckDuckGo/FlareSolverr lookups.
- `orchestrator`: `timeout_seconds`, `concurrency`, `min_score`,
  `max_fallback`, plus the preview budget (`preview_budget_seconds`,
  `preview_seconds_per_scraper`, `preview_max_seconds`). The budget bounds a
  whole preview (all calls and tiers), not one scraper: it starts at the base,
  grows for every scraper in the run and stops at the cap. Calls near the
  deadline get the remaining time, and later tiers are skipped once it passes.

Tiers: source (filename/URL) → search hints (only when no source) → primary →
secondary → xscrape (remaining xscrape scrapers) → fallback. A first pass runs
source, search hints and primary only, and always runs the whole phase even
when a result already looks good; it never advances into secondary, xscrape or
fallback by itself. Those later tiers run only when the reviewer presses
**Next Scrape Phase**.

The xscrape collection was previously installed as `me`, and some scrapers
were installed from `<site>-script.yml` files. Old ids such as `xnxx-script`,
`fuxxx-script` and `01tube-script` still appear in stored previews, queue jobs
and apply history. `orchestrator_core.scraper_id_alias` maps them (and any
other `*-script` id) to the current xscrape id on resolution; exact current ids
always win.

### Match quality / weak candidates

- `title_score` requires at least one **distinctive** source token (long,
  non-generic, non-numeric) to appear in the candidate. Generic release/kink
  vocabulary (slave, suspension, master, bondage, fucking, etc.) cannot make a
  match on its own.
- A source URL match uses `min_score`. Filename/title-only matches must clear
  `min_score + 0.10`.
- Candidates below the applicable threshold are `weak`. If any strong
  candidate exists, weak ones are hidden. If none exist, only the single best
  weak candidate is returned, marked **WEAK**, and apply asks for confirmation.

### Multi-URL scenes

`build_tiers` considers every scene URL. Each matching scraper carries the
URL that matched it (`Candidate.url`), and `run_tier` scrapes with that URL.
This means a scene with both a Pornhub and an XNXX URL queries both scrapers
and shows both results.

`run_tier` only sends `scene_input.urls` to a scraper whose declared domains
match the URL; a title-tier candidate never receives a foreign scene URL.

Local/private URLs (Jellyfin, `10.x`, localhost, docker names) are skipped
with `is_local_url` / `_local_host`. Jellyfin is a destination, not a scrape
source: `http://jellyfin:8096/...` must never be queried.

`builtin_autotag` and the other `UTILITY_SCRAPERS` are never called as scrape
sources: the tier filters exclude them and `scrape_scene_results` refuses them.
A scraper that answers "operation not supported" is remembered in
`UNSUPPORTED_SCRAPERS` for the rest of the process (a scan/queue worker), so
later scenes in that run skip it instead of repeating the failing call.

## Alias-aware matching

`core.find_one` searches exact names and aliases, preferring exact match over
alias and leaving ambiguous matches unresolved. During a scan it is given a
scan-wide index: the full name/alias list for each entity type is loaded once
(`_entity_index`) and matched in memory. Without an index it queries Stash's
exact `name`/`aliases` filters for a few spelling variants (`lookup_spellings`,
including the lower-case hyphenated slug). Do not reintroduce a broad `q`
search with `per_page: -1`: it returns every fuzzy match with all its aliases
and turned tag annotation into minutes of parsing. `resolve_entity` creates the
entity when missing and retries lookup if a hook merges/destroys it.

- Performers: `alias_list`.
- Studios: `aliases`; name variants (`Old4K` ↔ `Old 4K`) via `name_variants`.
- Tags: `aliases`; `normalize_tag` applies getdown-style rules (denied tags,
  short-tag allow list, max words/chars, Asian-script rejection, name-derived
  tag filtering). Multi-word/hyphenated tags that exactly match an existing
  performer are promoted to performers when `tags_as_performers = true`.

Unknown tags/performers returned by a scraper are created and added at apply
time. This is verified working; `resolve_entity` creates both.

## Merge semantics

- **URLs**: union existing + scraper URLs, order preserved.
- **Performers**: exact reviewed list from the payload; the scene's list is
  replaced (empty clears).
- **Tags**: exact reviewed list from the payload; the scene's list is replaced
  (empty clears).
- Tags and performers are never re-read from the apply-time scrape and never
  merged with the scene's current list, so values the reviewer did not see
  cannot be written.
- Scalar fields (title, code, date, details) replace only when ticked and only
  when the scraper returned a value.
- Cover replaces only when the scraper thumbnail is selected. If Stash cannot
  download that image (404, hotlink block), the apply is retried without the
  cover, `changes.cover_skipped` records the reason, and the other fields
  still apply.

## Review UI behaviour

Full-page route: `/scrapeorchestrator`.

- Scan panel (scope, library-folder browser, limit) starts a scan in the
  scrape queue; random sampling of the matching folder; **Stop scan** while
  running. The folder browser walks Stash's folder tree (`folder_list`), so
  the path filter is a real folder rather than typed text. If a new scan
  returns fewer scenes than the requested limit, `scan_warning` is stored and
  shown above the review (e.g. "Only 12 of 50 requested scenes matched the
  scan query (30 matched the Stash query, 4 already applied)"). While a scan
  runs, a compact progress bar (scanned/total, counts in its tooltip and a
  **Stop** button) sits at the top of the Current Queue card.
- A scan writes **every** scene it is going to process into `scan-state.json`
  (placeholder `pending` items with no preview) before the first scraper runs,
  so the whole run appears in the Current Queue immediately rather than
  growing scene by scene. Each placeholder is filled in as its scrape
  finishes; opening one shows "Waiting for this scene to be scanned." with a
  **Check again** button.
- The **Current Queue** card lists every scene the scan is dealing with from
  the start — one stable row per scene (newest action/status wins), action
  **First Scrape** / status **pending** until its results are ready. The
  scan's First Scrape pass always finishes before the queue worker takes any
  queued apply or dig job: the worker idles (holding its lock) while
  `scan_task_running()` is true, so review actions never jump ahead of a
  scene's first scrape. Rows follow queue order: queued/running jobs first in
  worker order, then the rest of the review list in review order, then
  finished rows newest first. Running scrapes show `Scrape x/y` in the Action
  column. A deleted scene shows action **Delete**
  and status **Deleted** (or **Deleting** while the request is in flight), with
  no **Go to item** or **Retry**. Filters cover Pending, Applied, Kept
  Current, Ignored and Deleted, plus a filename search box.
- One item at a time with arrow navigation; **First**/**Last** and the
  `←`/`→` arrows step through every record regardless of status, while
  **Next (to action)** jumps to the first item in the queue that is still
  awaiting attention (not applied, kept, ignored, queued or applying). **Ignore**
  removes the current item from the list. Applied items stay in the list
  marked done (see **Go to item** in Current Queue). The selected item is
  mirrored in the URL as `#scene=<id>` so a refresh keeps the same review entry.
- Candidate buttons show a thumbnail from the scraper result when available;
  previews stored before thumbnails were retained show a `no image` placeholder
  until rescanned.
- Background scrape results are written to `scan-state.json` first. The UI
  refreshes the review data set (queue, counts), but it never reloads the
  active pane on its own — not when a background scrape/dig/apply finishes and
  not while waiting for an unscanned scene. The pane changes only in response
  to a user action that navigates (Next (to action), arrows, Go to item,
  Check again), so results never swap in under the reviewer mid-read. The one
  exception is a finished dig for the pane's own scene: its phase fields
  (`dig_phase`/`dig_phases`/`dig_phase_name`/`can_dig`/`tried_scrapers`) are
  re-read so the `Scrape N/M` counter and **Next Scrape Phase** control move on
  to the next pass instead of looking stuck on the one that just ran; the
  candidates and Current/Proposed values stay untouched.
- When nothing is left to action, the reviewer is taken once to the first
  scene with a queued/running action and the review panel collapses to
  `<action> is running, item will load when complete.` (for example `Apply is
  running…` or `Scrape 2/3 is running…`; a not-yet-claimed job says `queued`).
  The pane loads that item when the watched action finishes. Manual navigation
  still works and opens the panel for whatever item is selected. When the queue
  is idle and every scene is complete, the panel says "Nothing left to review
  — every item is complete."
- Current/Proposed table with rows: Cover, Title, Code, Date, Details, URLs,
  Studio, Performers, Tags.
- Studio is a single editable text field on the Proposed side (prefilled from
  the selected candidate, never shown as a pill). An empty current studio shows
  a **+** on the Current side that opens its editor. As the reviewer types, the
  UI calls `studio_check` and shows a compact **MATCH** / **WILL CREATE**
  badge beside the field (plus **BANNED** for studios in the priority ban
  list). An edited value is sent as `manual_studio`; the row tick still
  controls whether the studio field is applied at all.
- Thumbnails live in the Cover row. Links sit above the thumbnails: the
  current side has **Open in Stash** and stash-box pills (StashDB/ThePornDB);
  the scraper side has **Open external site**. Below the current thumbnail is
  **Take new thumbnail**, which calls `sceneGenerateScreenshot` and updates
  the stored review thumbnail URL. Stash runs screenshot generation as a
  background job (which may sit behind a long apply/dig on Stash's single job
  slot). The plugin records the job id and the cover's ETag before generating;
  the UI polls `thumbnail_status` until the ETag changes or the job finishes,
  then swaps in a URL keyed to the new ETag. `paths.screenshot` is a URL in
  Stash v0.32, so the ETag (not a file mtime) is the readiness signal, and the
  browser's immutable cache of the old cover is never reused. Clicking again
  while a job is still queued or running reuses that job instead of stacking
  duplicates, and the pane shows "Thumbnail queued behind Stash jobs — waiting…"
  (or "Stash is generating…"). Polling runs every 3s for ten minutes, then
  every 15s for about two more hours; a reload resumes it from the stored
  `thumbnail_pending` flag.
  Click a thumbnail to choose the cover (green border).
- Tags and performers are always shown as pills on both sides. The Proposed
  column is the result ("replace these with these"), so values there are green
  with no badge when they exist on the scene and in the scrape result. The
  Current column does not highlight those values: a current pill that also
  appears in the Proposed column renders plain/grey, like any other current
  value, and clicking it still marks it for removal. New tag badge says
  **NEW**; new performers say **will create**.
- Clicking any pill on the Proposed side toggles its inclusion in the applied
  result, even when the value also appears on the Current side. Matched
  values (already on the scene and in the scrape result) are removed from the
  result, new values are excluded, and kept current-only values are removed.
  Excluded pills render grey/struck-through (or disappear from the Proposed
  kept list).
- Clicking any pill on the Current side toggles that current value's keep-as-is
  state. Removing it also removes it from the Proposed result. Current-only
  tags/performers appear as plain pills (no KEPT/DELETE badge) and stay on the
  scene by default; the Proposed side shows them as kept.
- Tag/performer row ticks mean the Proposed column is the result: everything
  shown there is kept, everything removed there is not applied. Apply sends
  that exact list and the backend replaces the scene's list with it; there is
  no separate include/exclude payload. **Keep Current** does the same with the
  Current column's list.
- URL row is one URL per line, truncated with hover title, matching URLs
  green, new URLs with a **NEW** badge. Every URL is a link that opens in a
  new window/tab.
- Every comparison row is ticked by default; untick a row to leave that field
  untouched. The bottom row of the
  table is **Organised**: the label sits in the Field column, the scene's
  current organised state (`Yes`/`No`) in the Current column, and a tick box
  in the Proposed column (note: "Tick to organise this scene after applying").
  The box is ticked by default and locked for already-organised scenes.
  Unticking it means applying asks whether the scene should be organised
  (OK organises, Cancel applies without organising).
  If nothing at all needs changing, the page says so and the button becomes
  **Next** (or **MARK ORGANISED** when the scene is still unorganized).
  Otherwise the primary button always reads **Apply Proposed** (it no longer
  names the next/previous direction) and still queues the apply before moving.
- Below the candidate list is the **Search Terms/URL** box, prefilled with
  the current filename and followed by **Search Again**. A value starting with
  `http://` or `https://` is treated as a deep-search URL; anything else is
  treated as a title search. **Clear current data** and **Delete scene** sit on
  the left of the action row (Clear, Delete, then Keep Current/Ignore/Next
  Scrape Phase/Apply on the right).
- A first pass is exactly one phase: source/filename matches, search hints and
  the primary sites. It never falls through to secondary, xscrape or fallback
  automatically, even when phase 1 finds no good match.
- **Next Scrape Phase** advances one phase at a time: remaining primary
  sites, then secondary (when the scan stopped after a primary match), then the
  rest of the xscrape collection, then every remaining installed scraper. The
  review header shows `Scrape N/M · <phase name>` and the button itself shows
  the phase it will run next as `Next Scrape Phase (N/M)`; phases with no
  usable scrapers are
  omitted, and the button disables once no untried phase remains. Each scrape
  replaces the
  candidate list with that pass's results rather than merging them, while the
  Scraper history keeps a note of every earlier pass and how many candidates it
  replaced. It is queued in the same background queue as applies.
  While it runs, the Current Queue row's action pill names the automated phase
  (`Scrape 2/4`) and its status shows the phase and scraper progress within
  that pass (`Scrape 2/4 Item 3/7`); once the scrapers finish, candidate
  annotation reports `Sorting x/y` (candidates sorted) instead of a frozen
  `Item N/N`. A queued scrape stays `pending` and a
  finished one `ready`.
  Queueing a scrape (Next Scrape Phase or a deep search) moves straight to the next
  item that still needs action, or back to the previous one when nothing after
  it is left; the scraped scene stays in the review list until its results
  arrive.
- A new search from the box also runs one phase at a time: a title search
  restarts at phase 1 and later **Next Scrape Phase** presses continue the same
  query through secondary, xscrape and fallback. Each pass is logged in Scraper
  history with its tier label. A URL search pinpoints the site and runs in one
  pass; the next scrape then restarts the phase sequence at primary.
- The review header shows the active search string as its title, with the
  original filename in smaller text and the scene's full file path underneath
  (the path is shown even without an active search).
- Scrapers that cannot handle the requested input are skipped without a
  request: title searches use `NAME` (query) or `FRAGMENT` scrapers, URL
  searches require `URL` support.
- Apply, Keep Current, Clear, Delete, Undo, Ignore and other metadata actions
  run in the foreground when their button is clicked. The button changes
  immediately (`Applying…`/`Organising…`, `Keeping…`, `Clearing…`, `Deleting…`,
  `Undoing…`, ...) and is disabled while the request runs. The after-action
  (refresh the queue/review data and advance) waits for the plugin operation to
  finish. A failed foreground action leaves the reviewer on the scene and shows
  the error; it does not advance.
- Only scrapes (scan and dig/deepen jobs) use the background queue now. The
  apply lane/worker and queue endpoints remain in the backend for now while
  the scrape-only queue is being tested.
- After a foreground apply succeeds, the scene stays in the list marked
  `DONE · APPLIED` and the UI advances to the next unactioned item.

## Logging

The backend writes detailed progress to stderr, which Stash logs as
`[Plugin / Scrape Orchestrator]`. Each scraper logs `scraper start:` and then a
`scraper result:` summary (result count, best score, elapsed seconds and the
best title, or the error). Each scan item logs its position, scene id, filename,
title, URL counts, organized flag, scope and folder, followed by a
`scan result` line with the candidate count, best scraper/score, tried-scraper
count and elapsed seconds. The scan's `findScenes` query text and variables
(ids summarised) are logged before it runs, plus a result line with scene/item
counts. Every apply logs:

- the request: scene, scraper, fields, add/delete/exclusion flags;
- the scrape source and result counts;
- each scalar field applied or skipped;
- URLs: `keeping=[...] adding=[...]`;
- studio: `keeping` when already current, otherwise `set ... (was ...)`;
- performers/tags: `keeping 'Name' id=... (already on scene)` or
  `add 'Name' id=...`;
- tag→performer promotions;
- before/after counts plus added/removed names;
- the exact `sceneUpdate` input (cover image excluded) and the result.

The detached apply/scrape workers write to their lane logs
(`queue-worker.log` / `queue-scraper.log`) because they outlive the plugin
process that spawned them. So that their output still reaches `docker logs`,
every plugin operation first replays new worker lines from both lane logs to
stderr, prefixed as `[ScrapeOrchestrator] queue <lane>:`. The UI's two-second
`scan_status` poll makes this near-real-time while the review page is open;
without polling, lines appear on the next plugin call. `worker-log-offsets.json`
tracks how far each log has been replayed, complete lines only are forwarded,
progress control bytes are dropped, and each call replays at most 200 lines /
64 KiB so a long-idle backlog cannot burst. A `queue_process` worker never
replays its own lane logs (its stderr is the file it would append to).

Apply returns a `changes` object:

```json
{
  "title": "...",
  "urls_added": ["..."],
  "studio": {"id": "50", "name": "Studio X"},
  "tags_added": ["New Tag"],
  "tags_removed": ["Old Tag"],
  "performers_added": ["Carol"],
  "performers_removed": ["Bob"],
  "cover_updated": true,
  "organized": true
}
```

Inspect the plugin's own log stream directly from the Stash container:

```sh
docker logs --since 30m <stash-container> 2>&1 | grep -F '[Plugin / Scrape Orchestrator]'
```

## Durable scrape queue (apply lane retained)

Scan and dig jobs live in `plugin/queue.json`, not just in the browser.
`queue_enqueue` adds a job; `queue_start` spawns the detached workers
(`python3 ScrapeOrchestrator.py` in `queue_process` mode, each in its own
session) and returns immediately. Because a worker is not a Stash task, it
does not occupy Stash's single job slot, so screenshots and other Stash jobs
can run while digs/scans are processing. The **Process queue** Stash task also
just calls `queue_start`. The UI polls `scan_status.queue` and starts the
workers after enqueueing (with a short throttle). Queued/running jobs survive
a page refresh and are hidden from the active review list.

Apply/update/clear/delete/undo actions do **not** use the queue: the UI calls
the `apply`/`clear_current`/`delete_scene`/`undo_apply` plugin operations
directly in the foreground and waits for the result before refreshing and
advancing. The backend apply lane and queue job type remain for now while the
scrape-only queue is being tested.

The queue is split into two independent lanes, each with its own worker, lock
and log:

- **apply** — retained backend lane that can still process legacy `apply`
  jobs (writes back to Stash). Lock `queue-worker.lock`, log
  `queue-worker.log`, pid in `queue.pid`.
- **scrape** — processes `deepen` and `scan` jobs (scraper traffic only). Lock
  `queue-scraper.lock`, log `queue-scraper.log`, pid in `queue.scrape_pid`.

Both lane logs are mirrored into Stash's log stream by `forward_worker_logs`
(see **Logging**), so `docker logs` shows worker output alongside the plugin's
own lines.

This lets queued applies keep completing while a long scrape phase is still
running, and vice versa. Each worker only claims jobs for its lane. All
read-modify-write operations on `queue.json` hold `queue.json.mutex`, so the
two workers (and UI operations) cannot overwrite each other's status updates.

The **First Scrape** pass is a `scan` job in the scrape lane, not a Stash task:
the UI and the **Scan scenes** Stash task call `scan_enqueue`, which adds the
job and starts the workers. A queued scan is claimed ahead of queued dig jobs,
so a new review fills in before deepening resumes. The scan still writes its
progress to `scan-state.json` as before, and `scan_stop` either drops a queued
scan job or stops the running one.

`scan_status` reports `queue_running`/`scrape_queue_running` plus
`queue_state`/`scrape_queue_state` (`running`, `busy`, `stuck`, `active`,
`applying`) for the tab-row buttons. The **Apply Queue** and **Scrape Queue**
buttons sit at the right of the Review/Settings row and show `IDLE`/`BUSY`/
`SLEEPING`/`STUCK`. A lane is red only while an `applying` job has been running
for more than five minutes (`QUEUE_STUCK_SECONDS`); an alive but empty lane is
green **IDLE**, and a lane whose worker has exited is grey **SLEEPING**. Clicking
a red button calls `queue_restart` for that lane: it stops the old worker (SIGTERM
then SIGKILL), marks an interrupted `applying` job as `error` (never silently
reruns a partial apply), clears the lane pid, and starts the workers again.
Each worker holds its lane's exclusive lock for its lifetime, so concurrent
`queue_start` calls cannot spawn parallel workers for the same lane.

A worker with nothing to claim waits up to `QUEUE_IDLE_EXIT_SECONDS` (two
minutes), polling every `QUEUE_IDLE_POLL_SECONDS`, then exits and releases its
lock. It exits at once when it has no work for its lane but the other lane still
has queued jobs. Every `scan_status` poll calls `ensure_queue_runners`, which
restarts a sleeping lane that has queued jobs (subject to the
`QUEUE_AUTO_START_SECONDS` cooldown so a freshly spawned child can take its
lock), so queued work never waits for a manual **Process queue** click.

To stop a lane without failing the job in flight, send its worker `SIGUSR1`
(`kill -USR1 <pid>` with the pid from `queue.json` / `queue.pid` or
`queue.scrape_pid`). A drain request lets the running job finish, requeues a
job that was only claimed to test the First Scrape gate, claims nothing new,
then exits and releases the lane lock and pid. This differs from `SIGTERM`,
which raises `GracefulStop` mid-job and records that job as interrupted.

Both workers never let an actioned job jump ahead of the scan: while
`scan_task_running()` is true (the scan state says `running`/`stopping` and
its pid is alive) each logs once, sleeps briefly and re-checks, so every
scene's **First Scrape** finishes before queued applies/digs are claimed. A
dead scan process counts as finished, and a queued `scan` job (rare) is not
gated.

## Apply history / undo

Every plugin apply appends a line to `plugin/apply-history.jsonl` with:
timestamp, scene id, scraper, `action` (`apply` or `keep`), fields, before
snapshot, changes, and the update (cover excluded). Organization-only passes
(**MARK ORGANISED**, and **Keep Current** with no edits when the reviewer says
yes to the organise prompt) are logged the same way with `organized_only: true`
and `fields: []`. A **Keep Current** pass that leaves the scene unorganised is
logged with `organized_only: false`, `fields: []`, `changes: {}` and no
`sceneUpdate`; a **Keep Current** pass with edited values is a normal apply
(`action: "keep"`, `organized_only` absent/False) whose fields are the edited
current values. Applied items in the Completed list have an **Undo** button
that restores the last before-snapshot and returns the scene to review.
Kept items get the same **Undo** plus **Go To Item** to open the scene in the
review panel without touching Stash.
Cover image restoration is not included because Stash does not expose the
current cover URL on the Scene type.

After every successful apply (and undo) the stored review copy is refreshed
from Stash: `preview.scene`, the item title and a cover URL keyed to the new
ETag are updated, so navigating back to a done item shows the values Stash now
has instead of the pre-apply snapshot. This bookkeeping never fails the apply.

## Tests

`python3 -m unittest discover -s tests` covers scoring, ID/name resolution,
config warnings, CLI/core sync and the manifest hash. `tools/check.py` runs
syntax checks, tests and the sync/hash checks without deploying.

## Cleanup convention

When asked to "clean up metadata" (for a scene or a batch):

- Keep: scene/file record, paths, size, **oshash**, **phash**, and **Jellyfin URLs**.
- Keep: generated previews/screenshots derived from the video.
- Remove: title, code, date, details, external/scraper URLs, studio,
  performers, tags, organized flag, and any custom/scraped cover image.
- Take a fresh thumbnail from the video (`sceneGenerateScreenshot`) so the
  scene still has an image after the cover is removed.
- Do not delete the media file or its fingerprints.

## Verification recipes

Check a scene after an apply:

```sh
curl -sS -X POST "${STASH_GRAPHQL_URL:-http://localhost:9999/graphql}" \
  -H 'Content-Type: application/json' \
  -d '{"query":"query { findScene(id: \"<scene-id>\") { title organization tags { id name } performers { id name } urls } }"}'
```

Call a plugin operation:

```sh
curl -sS -X POST "${STASH_GRAPHQL_URL:-http://localhost:9999/graphql}" \
  -H 'Content-Type: application/json' \
  -d '{"query":"mutation { runPluginOperation(plugin_id: \"ScrapeOrchestrator\", args: {mode: \"scan_status\"}) }"}'
```

Syntax checks before deploying:

```sh
python3 -m py_compile plugin/ScrapeOrchestrator.py \
  plugin/orchestrator_core.py cli/scrape_orchestrator.py tools/deploy.py
node --check plugin/ScrapeOrchestrator.js
```

The manifest hash is SHA-256 over the concatenated `HASH_FILES` in
`tools/deploy.py`, truncated to 8 hex characters.

## Gotchas

- Reloading plugins during an in-flight apply or scan kills the Stash task
  process. Wait for both to finish. The detached queue worker is not a Stash
  task and survives a reload, but reloading while it runs is still best
  avoided.
- Hard-refresh after every deploy; the UI is cached.
- Old scan processes keep their loaded Python code. If you change state
  handling mid-scan, restart/stop the scan or rely on the separate
  `applied.json` / `skipped.json` files.
- `scan_status` self-heals: if `status: running` points at a pid that no longer
  exists (for example after a plugin reload), it marks the scan `stopped` so
  Start works again.
- `candidate_image` re-runs the scraper for the selected candidate, using
  `candidate.source_url` when present. Keep that URL per candidate; using the
  first scene URL breaks multi-URL results.
- Tags-as-performers promotion only applies to multi-word/hyphenated names
  with a real performer match; do not promote generic single words.
- Performer names with no spaces that arrive in CamelCase are split for
  display, matching and creation (`JaneDoe` → `Jane Doe`,
  `AJApplegate` → `AJ Applegate`). Names that already contain spaces are
  left alone.
- Do not log or hard-code proxy credentials.

## History

See `_local/session-2026-12-05.md` for the full build session: review UI
changes, merge semantics, delete pills, applied/skipped persistence,
multi-URL scraping, detailed apply logging, and the verified tag-add test
for scene 5081.
