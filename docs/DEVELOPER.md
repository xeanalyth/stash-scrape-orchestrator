# Developer guide

This guide covers local development, the CLI, the configuration file, the
queue workers, plugin state/cache files and the test commands. For the
reviewer walkthrough see the
[user guide](user-guide.md); for the operational deep dive (backend modes,
architectural details, logging and gotchas) see `../AGENTS.md`.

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

Publishing is automatic: a push to `main` that changes `plugin/**` builds
`index.yml` and the installable zip and deploys them to GitHub Pages (see
`.github/workflows/deploy.yml`).

## CLI

```sh
python3 cli/scrape_orchestrator.py --file /path/to/scene.mp4
python3 cli/scrape_orchestrator.py --url https://... --title "..."
python3 cli/scrape_orchestrator.py --scene-id 123 --file /path/to/scene.mp4 --apply
```

Useful flags: `--config`, `--timeout`, `--concurrency`, `--min-score`,
`--no-fallback`, `--verbose`, `--json`.

## Configuration

The reviewer-facing settings live in the plugin UI (see the
[user guide](user-guide.md#9-settings-tab)). The defaults and matching rules
are read from `plugin/priority.toml`:

| Section | Purpose |
| --- | --- |
| `[priority]` | `primary`, `secondary`, `xscrape` lists, plus `exclude`. Excluded scrapers are skipped except when a scene URL matches their manifest domains. |
| `[site_aliases]` | Filename/site aliases that identify a scraper. |
| `[apply]` | Banned studios, studio aliases, tag rules, tag→performer promotion. |
| `[search_hints]` | Optional DuckDuckGo/FlareSolverr lookups. |
| `[orchestrator]` | `timeout_seconds`, `concurrency`, `min_score`, `max_fallback`, and the preview budget (`preview_budget_seconds`, `preview_seconds_per_scraper`, `preview_max_seconds`). |

The same file is used by the plugin and the CLI. `cli/scrape_orchestrator.py`
intentionally mirrors `plugin/orchestrator_core.py`; keep the two in sync.

## Queue and workers

Apply and scrape jobs live in `plugin/queue.json`. They run in two detached
worker processes, both started with `queue_start`: a **scrape** runner for
scan/dig jobs and an **apply** runner retained in the backend for now. The UI
runs applies, clears, deletes, edits, undos and other metadata actions in the
foreground, waiting for the result before refreshing and moving on; only
scrapes are queued. Neither worker uses Stash's job runner, so Stash's single
job slot stays free for screenshots, metadata scans and other tasks.

The lanes have separate locks and logs: **apply** (`queue-worker.lock`,
`queue-worker.log`) and **scrape** (`queue-scraper.lock`,
`queue-scraper.log`). Stash stops reading a plugin's stderr when the process
that spawned the worker exits, so the plugin replays new lane-log lines to
stderr on each operation (tagged `[ScrapeOrchestrator] queue <lane>:`) and
tracks progress in `worker-log-offsets.json`; that puts worker output in
`docker logs` alongside the rest of Stash. The First Scrape pass is a `scan` job
in the scrape lane too: **Start scan** and the **Scan scenes** Stash task call
`scan_enqueue` instead of running in Stash's job slot.

The **Apply Queue** and **Scrape Queue** buttons at the right of the
Review/Settings row show `IDLE`/`BUSY`/`STUCK`. They stay in the UI while the
worker/queue infrastructure is retained; new applies no longer enter the queue.
They turn red only while a job has been running for more than five minutes
(`QUEUE_STUCK_SECONDS`); an idle lane stays green even if its worker has exited.
Clicking a red button calls `queue_restart` for that lane: it stops the old
worker (SIGTERM then SIGKILL), marks an interrupted job as `error` so a partial
write is never silently retried, clears the lane PID and starts the workers
again.

**Reset all** clears the review, history and queue, then stops both workers and
starts fresh ones. It warns first when a lane is busy. The ignored in-flight
apply is not retried.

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
| `worker-log-offsets.json` | How far each lane's worker log has been replayed into Stash's log stream. |

Deleting `scan-state.json` resets the review. Deleting `applied.json` makes
previously applied scenes eligible again. Ignored scenes intentionally return
in a fresh scan.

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
