# AGENTS.md — Scrape Orchestrator

Operational guide for agents working on this repository. Read this before
changing the plugin or CLI.

## What this project is

A priority-aware scraping workflow for Stash. It scrapes scenes through
Stash's own scrapers, ranks candidates, and presents a field-by-field review
before writing anything. Writes use `sceneUpdate` so Stash hooks run. The
project never edits the Stash database directly.

Two front ends share one core:

- **Plugin** (`plugin/`): Stash backend + JS review UI at
  `/scrapeorchestrator`; also adds a **Scrape preview** button to scene pages.
- **CLI** (`cli/scrape_orchestrator.py`): dry runs, one-off applies,
  benchmarking.

## Environment

- Stash GraphQL: `http://10.10.10.6:9999/graphql`
- Stash web UI: `http://10.10.10.6:9999`
- Stash container: `stash`
- Installed plugin path (inside container):
  `/root/.stash/plugins/ScrapeOrchestrator`
- Installed plugin path (host bind mount):
  `/data/stash/config/plugins/ScrapeOrchestrator`
- Python: 3.11+ (`tomllib`), no third-party dependencies.
- The machine is in Australia. Some adult sites geo-block or behave
  differently; Stash scrapes from inside its own container, using Stash's
  proxy configuration. This project only talks to Stash's GraphQL API and
  (for search hints) DuckDuckGo/FlareSolverr.

### Proxy rules

Honour `HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY` and lowercase variants in
code and shell tests. Never hard-code credentials.

Always bypass the proxy for:

- `localhost`, `127.0.0.1`, `::1`
- `10.10.0.0/16` (includes the Stash and Jellyfin hosts)
- `flaresolverr`, `jellyfin`

`orchestrator_core.py` does this automatically via `_local_host` /
`is_local_url`; the CLI's Stash calls use the same helpers. When testing from
the shell, set `NO_PROXY` / `no_proxy` for the command rather than bypassing
the proxy logic.

## Deploying changes

```sh
cd ~/orchestrator
python3 tools/deploy.py                 # bump manifest, docker cp, reload
python3 tools/deploy.py --no-reload
```

Then hard-refresh the Stash UI (`Ctrl+Shift+R`). The JS bundle is cached.
Do **not** reload plugins while an apply is running: the plugin process is
terminated (`signal: terminated`) and the apply is reported as failed.

Manual deploy is a copy of `plugin/*` into the installed path, then
**Settings → Plugins → Reload plugins**.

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
| `docs/` | Design/session notes. |

`cli/scrape_orchestrator.py` intentionally duplicates
`plugin/orchestrator_core.py`. When you change one, copy it to the other and
keep the only differences path-related.

## Backend operations

All calls use `runPluginOperation` and an args map with `mode`:

| Mode | Purpose |
| --- | --- |
| `preview` | Live preview for one scene (`scene_id`). |
| `bulk_list` | List candidate scenes without scanning. |
| `scan` | Background scan task; writes previews to state as it goes. Args include `skip_existing_urls`. |
| `scan_status` | Progress, counts and the pending review list. |
| `scan_stop` | Terminate a running scan task. |
| `review_get` | Stored preview for one scene. |
| `review_mark` | Set an item status (`applied`, `ignored`, `pending`). |
| `candidate_image` | Download one candidate image as a data URL. |
| `deepen` | Re-scrape a stored scene past the first-pass early stop. |
| `delete_scene` | Delete a scene through `sceneDestroy`; optional file/generated deletion. |
| `queue_enqueue` | Persist an apply/dig job in `queue.json`. |
| `queue_list` / `queue_clear` / `queue_remove` / `queue_retry` | Manage the durable job queue. |
| `queue_process` | Task worker that processes queued apply/dig jobs. |
| `apply_history` | Read the apply history for a scene. |
| `undo_apply` | Restore the last before-snapshot for a scene and return it to review. |
| `apply` | Scrape and write selected fields via `sceneUpdate`. |

Important: `runPluginOperation` returns the plugin answer object directly
(not wrapped in `{ "output": ... }`). The UI's `runOperation` handles both
shapes.

### Apply payload

```json
{
  "mode": "apply",
  "scene_id": "123",
  "scraper": "xnxx-script",
  "title": "source title",
  "url": "https://the-matching-scene-url",
  "fields": ["title", "urls", "tags", "performers"],
  "organized": false,
  "excluded_performers": ["Name"],
  "excluded_tags": ["Tag Name"],
  "exclude_studio": false,
  "add_tags": true,
  "add_performers": true,
  "delete_tags": ["tag-id"],
  "delete_performers": ["performer-id"]
}
```

- `fields` controls which blocks run. `cover` is a field key.
- `add_tags` / `add_performers` are false when the reviewer only wants
  deletions. Otherwise a delete-only action would also add the scraper's
  whole tag/performer list.
- `delete_*` receive Stash IDs from the current scene.

## Scan and review state

State lives beside the installed plugin:

- `scan-state.json` — items, order, progress, stored previews.
- `applied.json` — scene IDs applied; excluded from future scans.
- `skipped.json` — scene IDs ignored; excluded from the current review list.

The separate `applied.json` / `skipped.json` files exist because a scan task
holds its own in-memory state and rewrites `scan-state.json` on every item.
Without them, applying/skipping during a running scan was overwritten back to
`pending`. New scans only exclude **applied** scenes; skipped scenes return in
a fresh scan, which is intentional.

Deleting `scan-state.json` resets the review; deleting `applied.json` makes
previously applied scenes eligible again.

### Statuses

`pending`, `error`, `no_match` are reviewable. `applied` and `ignored` are
hidden. When there is nothing to change, the UI's primary button is **Next**
and advances to the next unactioned item. **Ignore** hides the current item
and advances.

## Selection / ranking logic

`priority.toml` drives everything:

- `[priority] primary` / `secondary`: scraper IDs or names.
- `[site_aliases]`: filename aliases.
- `[apply]`: banned studios, studio aliases, tag rules,
  `tags_as_performers`.
- `[search_hints]`: optional DuckDuckGo/FlareSolverr lookups.
- `orchestrator`: `timeout_seconds`, `concurrency`, `min_score`,
  `max_fallback`.

Tiers: source (filename/URL) → search hints (only when no source) → primary →
secondary → fallback.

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

Local/private URLs (Jellyfin, `10.x`, localhost, docker names) are skipped
with `is_local_url` / `_local_host`. Jellyfin is a destination, not a scrape
source: `http://10.10.10.5:8096/...` must never be queried.

## Alias-aware matching

`core.find_one` searches exact names and aliases, preferring exact match over
alias and leaving ambiguous matches unresolved. `resolve_entity` creates the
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
- **Performers**: union existing + scrape, minus requested deletions.
- **Tags**: union existing + scrape, minus requested deletions.
- Scalar fields (title, code, date, details) replace only when ticked and only
  when the scraper returned a value.
- Cover replaces only when the scraper thumbnail is selected.

## Review UI behaviour

Full-page route: `/scrapeorchestrator`.

- Scan panel (scope, folder substring, limit) starts a background task;
  random sampling of the matching folder; **Stop scan** while running.
- One item at a time with arrow navigation; the right arrow goes to the
  next unactioned item. **Ignore** removes the current item from the list.
  Applied items leave the list. The selected item is mirrored in the URL as
  `#scene=<id>` so a refresh keeps the same review entry.
- Background dig results are written to `scan-state.json` first. The UI
  refreshes the review data set, and only reloads the active pane if the
  current `#scene` id still matches the scene whose dig finished.
- Current/Proposed table with rows: Cover, Title, Code, Date, Details, URLs,
  Studio, Performers, Tags.
- Thumbnails live in the Cover row. Current scene thumbnail has **Open in
  Stash** below it; scraper thumbnail has **Open external site** below it.
  Click a thumbnail to choose the cover (green border).
- Current-side stash-box links (StashDB/ThePornDB) appear as pills under the
  current thumbnail.
- Matching values are green on both sides. New tags/performers/studio are
  pills below the text. New tag badge says **NEW**; new performers say
  **will create**.
- Clicking a new pill toggles it to grey/struck-through and excludes it.
- Current-only tags/performers appear as grey pills under the matched text.
  Click one to toggle it red with a **DELETE** badge; apply removes it.
- URL row is one URL per line, truncated with hover title, matching URLs
  green, new URLs with a **NEW** badge.
- Rows auto-untick when there is nothing to change. If nothing at all needs
  changing, the page says so and the button becomes **Next**.
- **Dig deeper** re-runs a scene after the first pass. Previews record
  `tried_scrapers`; deepen skips those and runs every remaining tier without
  the early `min_score` stop, merging new candidates into the stored preview.
  It is queued in the same background queue as applies (`DIG` badge).
- Applies are queued and processed one at a time in the background. Queueing
  an item advances to the next immediately; the status window below the
  preview lists every job (`Queued`, `Applying…`, `Applied`, `Failed`).
  Failed jobs show **Go to item**, which jumps back to that review entry.
  The button for a queued item reads **Queued**/**Applying** and is disabled;
  other items can still be queued.
- Applied scenes leave the list immediately and are not revisited.

## Logging

The backend writes detailed progress to stderr, which Stash logs as
`[Plugin / Scrape Orchestrator]`. Every apply logs:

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

Collect Stash logs with the scraper project's log collector if needed:
`/home/jared/scraper/tools/scraper_logs.py`.

## Durable apply/dig queue

Apply and dig jobs live in `plugin/queue.json`, not just in the browser.
`queue_enqueue` adds a job; the **Process queue** Stash task calls
`queue_process` and runs jobs one at a time. The UI polls `scan_status.queue`
and starts the task after enqueueing (with a short throttle). Queued/running
jobs survive a page refresh and are hidden from the active review list.

## Apply history / undo

Every plugin apply appends a line to `plugin/apply-history.jsonl` with:
timestamp, scene id, scraper, fields, before snapshot, changes, and the update
(cover excluded). Applied items in the Completed list have an **Undo** button
that restores the last before-snapshot and returns the scene to review.
Cover image restoration is not included because Stash does not expose the
current cover URL on the Scene type.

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
- Do not delete the media file or its fingerprints.

## Verification recipes

Check a scene after an apply:

```sh
curl -sS -X POST http://10.10.10.6:9999/graphql \
  -H 'Content-Type: application/json' \
  -d '{"query":"query { findScene(id: \"5081\") { title organization tags { id name } performers { id name } urls } }"}'
```

Call a plugin operation:

```sh
curl -sS -X POST http://10.10.10.6:9999/graphql \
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

- Reloading plugins during an in-flight apply kills the process. Wait.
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

See `docs/session-2026-12-05.md` for the full build session: review UI
changes, merge semantics, delete pills, applied/skipped persistence,
multi-URL scraping, detailed apply logging, and the verified tag-add test
for scene 5081.
