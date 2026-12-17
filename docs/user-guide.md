# Scene Orchestrator — reviewer's guide

This guide is for the person sitting in front of Stash, deciding what each
scene should become. It covers the full-page review workflow, the single-scene
preview, the Scraper Phases and Settings tabs, and the background queues. It
does not cover plugin development; see `AGENTS.md` and `README.md` for that.

Scene Orchestrator never writes anything until you press **Apply**. It asks
Stash's installed scrapers for candidates, ranks them, and shows the result
field by field next to what the scene already has. Applies go through
`sceneUpdate`, so Stash hooks and other plugins run normally.

## 1. Where to find it

| Where | What it opens |
| --- | --- |
| **Scrape** in the top navigation | The full review page at `/scrapeorchestrator`. |
| **Scrape Orchestrator** in the Scenes list toolbar | The same page. Ctrl/Cmd/Shift-click opens it in a new tab. |
| **Scrape preview** in a scene's operation (hamburger) menu | A single-scene preview modal, without the bulk review list. |
| `/scrapeorchestrator` in the address bar | The review page directly. |

All entry points share the same backend and configuration. The full page is
the one with the durable queue, the Current Queue, undo, settings and scan
form.

## 2. Quick start

### One scene

1. Open the scene in Stash.
2. Operation menu (hamburger) → **Scrape preview**.
3. Pick a candidate from the left; the right-hand table shows Current vs
   Proposed.
4. Untick anything you do not want to change, edit the studio or current
   values if needed, then press **Apply selected**.
5. The panel refreshes with what Stash now has. Nothing else is touched.

The modal runs its own scrape and applies immediately; it does not add the
scene to the review list or the queue.

### A batch of scenes

1. Open **Scrape** in the top navigation.
2. Set **Scope**, pick a **Library folder**, choose a **Limit**, and press
   **Start scan**.
3. The Current Queue fills with every scene in the run while the scan works
   through them. Results appear as each scene finishes.
4. Review one scene at a time and press **Apply Proposed**, **Keep Current**,
   **Ignore**, or **Next** when there is nothing to change.
5. Applies run one at a time in the background; the queue survives refreshes.

## 3. Starting a scan

The **Scan folder** card is at the bottom of the **Review** tab.

![Scan folder card showing scope, library folder, limit and scan options](screenshots/scan-scenes.png)

*The Scan folder card on the Review tab.*

| Control | Effect |
| --- | --- |
| **Scope** | **Missing metadata** (title, date, studio and performers are not all present), **Unorganized (organized = No)**, or **All scenes**. |
| **Library folder** | Opens Stash's folder tree. **Browse…** lists library roots; click a folder name to descend, **Select** to use it, **Use this folder** for the folder you are viewing, or **Any folder** to clear it. The chosen path filters scenes by path prefix, so it includes the folder and everything under it. |
| **Limit** | How many scenes the scan queues. The backend clamps this to 1–200. |
| **Deep Scan** | Runs every tier in one pass and keeps every candidate, including weak ones. Use it to inspect what the lower-tier scrapers can find. |
| **Ignore existing metadata** | Searches using the filename and ignores the scene's existing URLs, so a wrong or stale title/URL cannot steer the match. |
| **Use filename ONLY** | Like *Ignore existing metadata*, but also lowers the match bar to 0.10, keeps every returned candidate, defaults the cover to the scraper image, and treats an apply as a reset: fields you do not tick are cleared instead of merged. Use it for badly mismatched scenes. |
| **Start scan** | Queues the scan and starts the scrape worker. While it runs the button reads **SCANNING** and cannot be pressed again. |
| **Resume last scan** | Appears after a stopped scan. It replays the saved order, skips finished scenes and drops IDs that no longer exist. |

If the scan query matches fewer scenes than the requested limit, a **Scan
results** banner above the tab content explains why, for example "Only 12 of
50 requested scenes matched the scan query (30 matched the Stash query, 4
already applied)".

When a scan starts, the plugin writes the whole run into `scan-state.json`
immediately. Each scene is inserted as a `pending` placeholder with no preview,
then filled in as its scrape finishes. This is why the Current Queue shows the
entire batch from the first second rather than growing one row at a time.

A scan keeps the existing review list and adds to it. Scenes already applied
are skipped; ignored scenes are not, which is intentional — a later scan can
bring them back. When more scenes match than the limit allows, it samples
randomly from the matching folder. **Resume last scan** replays the saved order
instead of sampling again.

### What the first pass runs

Tiers in order:

1. **source** — scrapers whose name or domain appears in the filename or a
   scene URL. A scene with several source URLs is scraped on each matching
   site.
2. **search hints** — optional DuckDuckGo/FlareSolverr lookups, only when no
   source matched.
3. **primary** — the sites in the Primary column of **Scraper Phases**.
4. **secondary** — the Secondary column.
5. **xscrape** — the Tertiary column (the xscrape collection).
6. **fallback** — the remaining installed scrapers, capped by
   `max_fallback`.

A normal scan is the **first pass only**: source, search hints and primary. It
always runs the whole phase, even after a good result, and then stops. Later
tiers wait for **Next Scrape Phase** or **Deep Scan**. Jellyfin and other
local/kept URLs are never used as scrape sources.

Match quality: a URL match passes at `min_score`; a filename/title-only match
needs `min_score + 0.10`. If any candidate is strong, weak ones are hidden. If
nothing is strong, the single best weak candidate is shown marked **WEAK** and
applying asks for confirmation. Filename-only and deep scans are the
exception: they keep every candidate, and filename-only scans use the 0.10
bar.

## 4. The review page

The top row is the tab bar:

- **Review**
- **Scraper Phases**
- **Settings**
- **Apply Queue · IDLE/BUSY/SLEEPING/STUCK** and
  **Scrape Queue · IDLE/BUSY/SLEEPING/STUCK** at the right.

The queue buttons are green for a running runner and grey (**SLEEPING**) once it
has exited. A runner with nothing to do waits up to two minutes, then stops;
the plugin starts it again automatically when new work is queued. Only a job
that has been applying for more than five minutes turns a button red
(**STUCK**). Click a red button to restart that lane.

**Reset all** sits in the page header. It wipes the review list, completed
items, the queue, applied/ignored/deleted history, overrides and the image
cache. If the apply or scrape runner is busy, it warns first; agreeing stops
both runners and starts fresh ones. It still refuses to run while a scan is
running — stop the scan first.

### Current Queue

![Current Queue table with action, filename and status for each scene](screenshots/queue-status-panel.png)

*The Current Queue: one row per scene with its action and status.*

This card appears while a scan is running or while there are review items or
queue rows. It has one stable row per scene:

- **Action** — what the row is doing: `First Scrape`, `Apply`, `Keep Current`,
  `Ignore`, `Delete`, or an automated scrape phase such as `Scrape 2/4`. A
  deep search by title shows `Scrape Title`; a pasted URL shows `Scrape URL`.
- **Filename** — the scene file, or the job label when the scene has no file.
- **Status** — `pending`, `Applying`, `Applied`, `Kept`, `Failed`, `Ignored`,
  `Deleted`, `Deleting`, `ready`, or progress inside a scrape phase
  (`Scrape 1/4 Item 3/7`, then `Sorting 3/7` while candidates are annotated).
  A failed row also shows the recorded error under the status pill; hover it
  for the full message.
- Actions on the right — **Undo** for an applied or kept pass, **Re-review**
  for a kept pass, **Retry** after a failed job, **Go to item** to jump to the
  review entry.

Rows are ordered with queued/running jobs first in worker order, then the rest
of the review list in review order, and finished rows newest first.

The filter buttons show counts and narrow the table: **All**, **Pending**,
**Applied**, **Kept Current** (when any exist), **Ignored**, **Deleted** (when
any exist). The text box filters by filename. While a scan runs, a compact
progress bar above the table shows `Scanning scanned/total` and a **Stop**
button; its tooltip lists the status counts. A queued job can be kicked with
**Process queue** when it is waiting for a worker.

Deleted scenes stay in this table only. They never appear in the review pane.

## 5. Reviewing a scene

![The review pane with candidates on the left and Current vs Proposed fields on the right](screenshots/preview-panel.png)

*The review pane: pick a candidate on the left, compare Current and Proposed
on the right.*

### Header and navigation

The header title is the active search string when there is one, otherwise the
scene title. Below it are the original filename and the scene's full path.
Clicking the title copies it to the clipboard.

**First**, **←**, `n of m`, **→**, **Last** walk every non-deleted review
record, including applied, kept and ignored ones. **Next (to action)** jumps to
the first item that still needs a decision (not applied, kept, ignored, queued
or applying).
The selected scene is kept in the URL as `#scene=<id>`, so refreshing or
sharing the link returns to the same entry.

Badges next to the header show `DONE · APPLIED`, `DONE · KEPT` or
`DONE · IGNORED`, plus a pill for the current job (`Applying…`, `Apply
queued`, `Scraping…`, `Scrape queued`). **DuckDuckGo** opens a web search for
the filename.

If the scene has no stored preview yet, the pane says so and offers **Check
again**. While a scan is running it says "Waiting for this scene to be
scanned."

### Candidate strip

The left column lists the scraper results for the current pass, five per page,
with **Prev**/**Next** paging and a **Filter candidates by title…** box. Each
candidate shows its thumbnail, score, scraper, title/studio/performers/date and
a **WEAK** badge when it is below the threshold. Click one to compare it.

When no scraper returned anything, the pane shows **No scraper result** with
**Open in Stash**, the current thumbnail, **Take new thumbnail** and the search
box. You can still edit the Current column and apply those edits.

### Comparison table

Rows are **Cover**, **Title**, **Code**, **Date**, **Details**, **URLs**,
**Studio**, **Performers**, **Tags** and **Organised**. Every field row starts
ticked. A tick means "this field is part of the apply"; untick a row to leave
that field completely alone. The Cover row is the exception: its box is ticked
when the scraper image is selected, and clicking either thumbnail chooses the
cover.

- **Scalars** (title, code, date, details) replace the current value only when
  the scraper returned something. An empty scraper value never wipes a field.
- **URLs** are a union: existing URLs stay, scraper URLs are added, and a
  match is shown as a link. New URLs carry a **NEW** badge. Removing a URL on
  the Current side takes it out of the result.
- **Tags and performers** are unions too. Unknown names are created in Stash
  during the apply. The Proposed column is the result: everything shown there
  is kept, everything removed there is not applied.
- **Studio** is an editable text box on the Proposed side. As you type, the
  plugin resolves it against Stash and shows **MATCH**, **WILL CREATE** or
  **BANNED**. The row tick controls the scraper's studio; a name you typed is
  sent even if you untick the row afterwards.
- **Organised** shows the scene's current state. The box is ticked by default
  and locked for already-organised scenes. Leaving it unticked on an
  unorganised scene makes the apply ask whether to organise the scene.

An empty proposal on the tags or performers row still counts when that row is
ticked: applying clears the existing list. The row tick is reset-aware; the
`changed` marker is only used to decide whether anything needs doing.

#### Working on the Current side

Every current value is editable, and edits belong to **Keep Current**:

- Title, code, date, details and studio are text fields (a changed one is
  outlined; an empty studio shows **+** to open its editor).
- URLs, tags and performers are pills. Click a pill (or its **×**) to mark it
  for removal. Tags and performers also have a **Remove all** / **Keep all**
  control that marks the whole current list at once.
- Empty rows offer **+** to add a performer, tag or URL. Typed tags are checked
  against Stash and show **MATCH** for an existing tag or `will create` for a
  new one; performers show a **NEW** state. Additions made here stay in the
  Current column and are never echoed on the Proposed side, but they are still
  written to the scene when you apply.

Pills on the Proposed side toggle inclusion: matched values are removed from
the result, new values are excluded, and current-only values disappear from the
kept list. Pills on the Current side are plain; clicking one marks that value
for removal.

The cover row links to **Open in Stash** and to the scene's stash-box records
(**StashDB**, **ThePornDB**). Click either thumbnail to choose the cover, or
press **Take new thumbnail** to generate one from the video. If Stash cannot
download a scraper cover, the apply is retried without the cover and the rest
of the fields still apply.

If there is genuinely nothing to change, the page says "Nothing to review —
everything already matches" and the primary button becomes **Next** (or
**MARK ORGANISED** when the scene is still unorganised). With no candidate, it
suggests the **+**/edit controls, **Next Scrape Phase** or a deep search
instead.

## 6. The action row

From left to right:

- **Clear current data** — strips the scene's metadata but keeps Jellyfin/kept
  URLs, fingerprints and generated previews, and takes a fresh thumbnail.
- **Delete scene** — opens a confirmation with **Delete the file from disk**
  and **Delete generated files** options.
- **Keep Current** — keep the scene's own values instead of a scraper result.
- **Ignore** — mark the item done without changing Stash.
- **Next Scrape Phase (n/m)** — queue the next scrape phase.
- **Apply Proposed** — apply the current selection in the foreground. The
  button changes to **Applying…** (or **Organising…**) while the request runs
  and the page waits for the result before refreshing and moving on.

`MARK ORGANISED` appears when there is nothing to apply but the scene is not
organised; it runs an organisation-only pass in the foreground. `Return to
review` appears on applied/ignored items and puts them back in the pending
list.

### Apply Proposed

Pressing it runs the apply immediately and waits for Stash to finish before
refreshing the queue and moving to the next item. The button is disabled and
shows progress while the request runs. The scene stays in the review list and
is marked `DONE · APPLIED` when it succeeds; a failure is shown inline and in
the scene's Apply history.

A weak candidate asks for confirmation first, showing the score and the
required threshold. Every apply carries the review snapshot revision: if a new
scan or scrape phase replaces that snapshot before the apply is sent, the
apply is rejected before any write and the scene must be reviewed again.

### Keep Current

- **With no edits**, it logs a keep pass and writes nothing (apart from
  organising, if you accepted the prompt). It can be undone and re-reviewed.
- **With edits**, it applies exactly the values you left in the Current
  column in the foreground: edited scalars go as manual values, cleared fields
  stay cleared, the studio is created/kept/cleared, and additions/removals use
  the extra/delete lists. No scraper is involved, so nothing from the Proposed
  column is written.

For an unorganised scene it asks whether the pass should organise it. OK keeps
and organises; Cancel keeps it unorganised. **MARK ORGANISED** always
organises.

A kept item shows `DONE · KEPT`; in Current Queue its action is
**Keep Current** and its status **Kept**, with **Undo** and **Re-review**.

### Ignore and return to review

**Ignore** marks the item done and moves on. Ignored items stay in the list as
`DONE · IGNORED` and can be put back with **Return to review**. Ignored scenes
are intentionally eligible for a future scan; applied scenes are not.

### Clear current data

This is the "clean up metadata" action. It removes title, code, details,
director, date, production date, rating, studio, performers, tags, movies,
groups, galleries, cover, Stash IDs and external URLs. It keeps:

- the scene and file record, fingerprints and generated previews;
- URLs whose prefix is in **Settings → URLs to Keep when clearing data**, plus
  all local/private URLs (Jellyfin, `10.x`, localhost).

The scene becomes unorganised and a fresh thumbnail is generated from the
video. The cleared snapshot is saved separately until the next scan or apply,
so a running scan cannot resurrect the old metadata.

### Delete scene

**Delete scene** calls Stash's `sceneDestroy`, so hooks run. The confirmation
offers **Delete the file from disk** and **Delete generated files (sprites,
previews, …)**. The scene is hidden from the review pane and shown in Current
Queue as `Delete`/`Deleted`. Queued (not yet running) jobs for that scene are
dropped.

## 7. Scrape phases and deep search

The review header shows `Scrape N/M · <phase name>`, and the button reads
**Next Scrape Phase (N/M)**. Each press runs exactly one phase from
`[priority]`: primary, then secondary, then tertiary/xscrape, then all the
rest. Phases with no usable scrapers are omitted from the count. The button
disables when no untried phase remains.

Each phase replaces the candidate list with that pass's results rather than
merging. The **Scraper history** section at the bottom of the review keeps a
collapsible record of every pass: timestamp, kind (`Scan`, `Scrape Phase`,
`Deep search`, `URL deep search`), tier, search string or URL, scrapers that
were used or attempted, result counts, per-scraper best scores and errors, and
whether it replaced the previous results.

**Search Again** (below the candidates) accepts either:

- text — treated as a title search, restarting the phase sequence at phase 1;
- a URL — treated as an authoritative source URL, run in one pass. If no
  installed scraper recognises it, a simple HTML parse produces one candidate.

Scrapers that cannot handle the input are skipped without a request: title
searches only use scrapers that support `NAME` or `FRAGMENT`; URL searches
require URL support.

Queueing a scrape moves you to the next item that needs action (or back one
when none is left). The scraped scene stays in the list until its results
arrive. The review pane deliberately does not swap candidates underneath you
when a background pass finishes; it only advances the `Scrape N/M` counter.
The new results load when you navigate back to the item.

## 8. Undo, re-review and retry

Every apply and keep pass is appended to `apply-history.jsonl` with a before
snapshot; deletes are logged there as well. Failed applies and updates are
recorded too, marked `failed` with the error message, and appear in the
**Apply history** section at the bottom of the review pane and the single-scene
**Scrape preview** modal. Undo ignores failed entries.

- **Undo** restores the before snapshot: title, code, details, date, organised
  flag, URLs, studio, performers and tags. The scene returns to review.
  Covers are not restored, because Stash does not expose the current cover URL
  on the Scene type.
- **Re-review** is offered for kept items. It returns the scene to pending
  without changing its metadata.
- **Retry** appears on a failed queue job. It re-queues the same job.

The single-scene **Scrape preview** modal also writes history, but it has no
undo button of its own; use the Current Queue row when the scene is in the
review list.

## 9. Settings tab

![Settings tab with Exclude Tags and URLs to Keep when clearing data](screenshots/config.png)

*The Settings tab: exclude tags and URLs kept when clearing data.*

Two lists, saved to `scraper-settings.json` next to `priority.toml`:

- **Exclude Tags** — removed from every scrape result and never applied. They
  are merged into the denied-tag rules used by preview and apply.
- **URLs to Keep when clearing data** — prefixes kept by **Clear current
  data**, for other Stash instances or Jellyfin links. Local/private URLs are
  always kept regardless.

Add with **Add** (or Enter), remove with the pill's **×**, then **Save**.
**Reload** discards unsaved edits. These settings are read on the next
preview, scan, apply or clear.

## 10. Scraper Phases tab

![Scraper Phases tab with Primary, Secondary, Tertiary, All the rest and Don't try columns](screenshots/scraper-tiers.png)

*The Scraper Phases tab: drag scrapers between the pass columns and **Don't
try**.*

Drag scrapers between five columns:

| Column | Meaning |
| --- | --- |
| **Primary** | Run by a normal scan (phase 1) when the source is unknown. |
| **Secondary** | Phase 2. Never runs automatically — press **Next Scrape Phase** (or use **Deep Scan**) to try it. |
| **Tertiary** | The xscrape collection; runs on the following scrape phase. |
| **All the rest** | Every other installed scraper. Used by later **Next Scrape Phase** presses and as a last resort. |
| **Don't try** | Skipped for filename/title searches and every later phase. The exception is an explicit scene URL that matches the scraper's manifest domains: that still runs it in the source pass. |

A normal scan stops after Primary. It does not move on to Secondary because
Primary found nothing or only a weak result; that is a deliberate change from
the older behaviour. The reviewer decides when to spend the next phase:
**Next Scrape Phase** runs exactly one column at a time, and **Deep Scan** runs
every column in one pass.

The filter box narrows **All the rest**. Drag a scraper onto a column to move
it; the saved order within each column is kept. **Save** writes
`scraper-settings.json`; **Reload** re-reads it. The changes apply to the next
scan or preview and never touch scene metadata.

A source-matched scraper always runs first, ahead of these columns. A scraper
in **Don't try** is removed from filename/title matches and later phases, but
an explicit scene URL that matches its manifest domains still runs it in the
source pass.

## 11. The queue

Apply and scrape jobs live in `queue.json`, not in the browser, so a refresh
does not lose them. The UI starts detached workers, which are not Stash tasks
and therefore do not occupy Stash's single job slot. Screenshots and other
Stash jobs can run while applies are processing.

There are two independent lanes:

| Lane | Jobs | Lock/log | PID |
| --- | --- | --- | --- |
| apply | writes scene metadata | `queue-worker.lock`, `queue-worker.log` | `queue.pid` |
| scrape | scans and scrape phases (digs) | `queue-scraper.lock`, `queue-scraper.log` | `queue.scrape_pid` |

The queue is used for scrape work (scans and scrape phases). Apply, clear,
delete, edit, undo and other metadata actions run in the foreground when you
click their button and wait for the result. The apply lane/worker remains in
the backend for now while the scrape-only queue is being tested. Only one
worker runs per lane. A queued **scan** is claimed before queued digs. Worker output is
also replayed into Stash's own log on the next plugin call (the review page's
status poll), so `docker logs` shows apply and scrape progress alongside the
rest of Stash; the lane log files keep the full history.

**First Scrape wins**: while the initial scan is alive, both workers wait
(holding their locks) so no apply or dig can jump ahead of a scene's first
scrape. Once the scan finishes, the queue proceeds normally.

The **Apply Queue** and **Scrape Queue** buttons show the lane state:

- **IDLE** — the runner is alive with no job in flight.
- **BUSY** — a job is queued or running.
- **SLEEPING** (grey) — the runner process has exited. It waits up to two
  minutes with an empty queue, then shuts down. The plugin restarts it
  automatically as soon as a job is queued, so this usually only appears while
  the lane is truly empty.
- **STUCK** (red) — the current job has been applying for over five minutes.
  Click a red button to restart that lane. An interrupted apply is marked
  `error` and is never silently re-run.

The **Process queue** Stash task also starts the workers; the **Scan scenes**
task queues a scan. Neither holds Stash's job slot.

Administrators can drain a lane without failing the job in flight by sending
its worker `SIGUSR1`. It finishes the current job, claims nothing new, then
exits and releases the lane lock and PID. `SIGTERM` interrupts mid-job and
records it as interrupted.

## 12. Troubleshooting

| Symptom | What to do |
| --- | --- |
| Only one or two candidates, or none | You are seeing the first pass. Try **Next Scrape Phase**, **Deep Scan**, or **Search Again** with a cleaner title/URL. Check the scraper is installed and not in **Don't try**. |
| Candidate marked **WEAK** | Verify it by hand, or untick the fields you do not trust before applying. Applying asks for confirmation. |
| Scene never gets a preview | The scan may still be running. Use **Check again**, or check `scan-state.json` / the plugin log. A scene with no title or URL cannot be scraped. |
| A scraper result is missing | Jellyfin/local URLs are ignored as sources. A URL-only scraper is not used for a title search. Try a source URL or a title search instead. |
| Apply failed | Read the error shown in the review pane or the scene's Apply history, fix the cause, then apply again. |
| "This apply was queued from an older review snapshot…" | A scan or scrape phase replaced the results before the apply was sent. Review the scene and apply again. |
| Thumbnail stays "waiting" | Stash runs screenshot generation as a background job, sometimes behind a long job. The UI polls; clicking **Check thumbnail status** resumes polling. It backs off to every 15 seconds for up to about two hours. |
| Scrape Queue is red | Click it to restart that lane. An interrupted job is marked failed rather than re-run. |
| Scan appears stuck after a plugin reload | `scan_status` notices the dead PID and marks the scan stopped, so **Start scan** works again. If not, press **Stop**. |
| Everything is gone after a config change | **Reset all** clears the review on purpose. State files are backed up as `*.before-reset`. |
| UI looks stale after an update | Hard-refresh the browser (`Ctrl+Shift+R`); the JavaScript bundle is cached. |

Do not reload plugins while a scan or apply is running: a job running inside a
Stash operation can be interrupted and reported as failed. The detached queue
worker survives a reload, but avoid reloading mid-job anyway.

## 13. State and reset

State files sit beside the installed plugin:

| File | What it holds |
| --- | --- |
| `scan-state.json` | Review items, order, progress and stored previews. |
| `applied.json` | Applied scene IDs; excluded from future scans. |
| `skipped.json` | Ignored scene IDs. |
| `deleted.json` | Deleted scene IDs. |
| `queue.json` | Durable apply/scrape jobs and worker PIDs. |
| `apply-history.jsonl` | One line per apply, keep, organise or delete, with before snapshots. |
| `scene-overrides.json` | Cleared-metadata snapshots and pending thumbnail jobs. |
| `scraper-settings.json` | Your Settings and Scraper Phases choices. |
| `image-cache/` | Candidate images, uuencoded, capped at 400 files. |

Deleting `scan-state.json` resets the review. Deleting `applied.json` makes
previously applied scenes eligible for a new scan. Ignored scenes already
return in a fresh scan.

**Reset all** is the supported way to start over: it removes the review,
applied/skipped/deleted and queue state, the override file and the image cache,
and leaves `.before-reset` backups. It stops both queue runners first (after
warning if either is busy) and starts fresh ones. An idle scan is required.
`apply-history.jsonl` and `scraper-settings.json` are left alone.

## 14. CLI (dry runs and one-off applies)

The CLI shares the same core logic and `priority.toml`:

```sh
python3 cli/scrape_orchestrator.py --file /path/to/scene.mp4
python3 cli/scrape_orchestrator.py --url https://... --title "..."
python3 cli/scrape_orchestrator.py --scene-id 123 --file /path/to/scene.mp4 --apply
```

Flags: `--config`, `--timeout`, `--concurrency`, `--min-score`,
`--no-fallback`, `--verbose`, `--json`, plus `--url-endpoint` for a non-default
Stash GraphQL URL. Without `--apply` it is a dry run and writes nothing.

The CLI does not use the review queue, the image cache or the UI state files.

## 15. Configuration

`plugin/priority.toml` is the shared configuration:

| Section | Purpose |
| --- | --- |
| `[orchestrator]` | `timeout_seconds`, `concurrency`, `min_score`, `max_fallback`, `max_results_per_scraper`, `max_candidates`. |
| `[priority]` | `primary`, `secondary`, `xscrape` and `exclude` scraper lists. |
| `[site_aliases]` | Filename tokens/domains mapped to scraper IDs. |
| `[search_hints]` | DuckDuckGo/FlareSolverr lookup settings. |
| `[apply]` | Banned studios, studio aliases, denied tags, tag limits and tag→performer promotion. |
| `[general]` | Default exclude tags and URL prefixes; the Settings tab writes your live choices to `scraper-settings.json` instead. |

`scraper-settings.json` overrides the priority lists and general settings
without editing the TOML, so a deploy does not overwrite your layout. The
Settings tab's **tertiary** column is stored as the `xscrape` list.

Outbound requests honour `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and their
lowercase forms. Local addresses (loopback, private/RFC1918 ranges, `.local`
names and Docker services such as `flaresolverr` or `jellyfin`) always bypass
the proxy. The plugin talks only to Stash's GraphQL API; Stash scrapes the
sites with its own proxy settings.

## 16. Related documents

- `README.md` — project overview, install/update and the short feature tour.
- `AGENTS.md` — operational deep dive: backend modes, state internals,
  logging, queue internals and gotchas.
- `plugin/README.md` — plugin-local notes and backend call examples.
- `_local/session-2026-12-05.md` — the original build session and design
  decisions (local notes, not tracked).
