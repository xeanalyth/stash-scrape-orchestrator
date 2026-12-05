# Scrape Orchestrator

Priority-aware scene scraping for [Stash](https://stashapp.cc), with a
full-page review UI that shows every proposed change before anything is
written.

The project has two entry points over the same core logic:

- a **Stash plugin** (backend + review UI) mounted at `/scrapeorchestrator`;
- a **CLI** for dry runs, benchmarking and one-off applies.

Scraping always goes through Stash's own `scrapeSingleScene`; applying uses
`sceneUpdate`, so Stash hooks and plugins run normally. Nothing writes to the
database directly.

## Order of work

1. Scrapers whose name or domain appears in the filename or scene URL.
2. Primary sites: Pornhub, XNXX, XVideos, xHamster.
3. Secondary collection sites.
4. The remaining installed scene scrapers, capped by `max_fallback`.

A tier stops early when a result scores at least `min_score`.

## Repository layout

```text
plugin/    Stash plugin (backend, JS UI, priority config, manifest)
cli/       Command-line runner over the same core logic
tools/     Deployment helper (manifest bump + docker cp + reload)
docs/      Design and session notes
```

| File | Purpose |
| --- | --- |
| `plugin/ScrapeOrchestrator.yml` | Plugin definition, route, task, UI registration. |
| `plugin/ScrapeOrchestrator.py` | Backend operations: preview, scan, review, apply. |
| `plugin/orchestrator_core.py` | Priority tiers, matching, scraping, scoring, alias lookup. |
| `plugin/priority.toml` | Primary/secondary lists, aliases, apply rules, search hints. |
| `plugin/ScrapeOrchestrator.js` | Review UI: scan panel, diff table, pills, apply. |
| `cli/scrape_orchestrator.py` | CLI runner (mirrors `orchestrator_core.py`). |
| `tools/deploy.py` | Bump manifest, copy files into Stash, reload plugins. |

## Install / update

The plugin is installed into Stash's plugin directory. From this repo:

```sh
python3 tools/deploy.py
```

That recomputes the manifest hash, `docker cp`s the plugin files into
`stash:/root/.stash/plugins/ScrapeOrchestrator`, and reloads plugins through
the Stash GraphQL API. Hard-refresh the Stash web UI afterwards
(`Ctrl+Shift+R`) because the JS bundle is cached.

Manual install is a copy of `plugin/*` to
`/data/stash/config/plugins/ScrapeOrchestrator`, then
**Settings → Plugins → Reload plugins**.

## CLI

```sh
python3 cli/scrape_orchestrator.py --file /path/to/scene.mp4
python3 cli/scrape_orchestrator.py --url https://... --title "..."
python3 cli/scrape_orchestrator.py --scene-id 123 --file /path/to/scene.mp4 --apply
```

The CLI reads `plugin/priority.toml` by default. It honours `HTTP_PROXY`,
`HTTPS_PROXY`, `ALL_PROXY` and their lowercase forms, except for local/private
hosts (including the Stash API and Jellyfin).

## Review behaviour

- Scans run in the background and persist each preview immediately.
- Scenes that were already applied are remembered and excluded from later
  scans. Skipped scenes are excluded from the current review list.
- Several scene URLs may match different scrapers; every matching scraper is
  queried with its own URL. Jellyfin/local URLs are never scraped.
- URLs, performers and tags are **merged**, never wholesale replaced.
- Tags/performers present on the scene but absent from the scrape appear as
  grey pills; click one to toggle a `DELETE` and remove it on apply.
- Unknown tags/performers are created in Stash and added on apply.
- Each field is opt-in. When there is nothing to change the page says so and
  the primary button becomes **Next**.

See `docs/session-2026-12-05.md` for the design history and
`AGENTS.md` for operational details.
