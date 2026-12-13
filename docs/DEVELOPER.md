# Developer guide

This guide covers local development, plugin state/cache files and the test
commands. For the reviewer walkthrough see the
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
