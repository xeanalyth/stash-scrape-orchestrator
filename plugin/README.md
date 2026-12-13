# Scrape Orchestrator plugin

A backend + UI Stash plugin that runs the collection's priority-aware scraper
orchestration and shows a field-by-field diff before writing anything.

## What it does

On a scene page, **Scrape preview** is in the operation (hamburger) menu.

1. **Filename/URL-matched scrapers run first.** A scraper in the **Don't
   try** tier is skipped for filename and title matches, but an explicit scene
   URL that matches its manifest domains still runs it in this pass.
2. Then the primary sites: **Pornhub, XNXX, XVideos, xHamster**.
3. Then the secondary collection sites.
4. Then the remaining installed scrapers, capped by `priority.toml`.

The preview shows:

- ranked candidates with score, scraper, title, studio, performers and date;
- current value vs proposed value for every changed field;
- a checkbox per field; nothing is applied until you tick fields and press
  **Apply selected**.

The apply step uses Stash's `sceneUpdate` mutation, so normal Stash hooks and
plugins run. The plugin never writes to the database directly.

## Files

| File | Purpose |
| --- | --- |
| `ScrapeOrchestrator.yml` | Plugin definition, UI registration, raw backend command. |
| `ScrapeOrchestrator.py` | Backend: `preview` and `apply` operations. |
| `orchestrator_core.py` | Priority, filename matching, scraper execution and scoring. |
| `priority.toml` | Primary/secondary site lists and filename aliases. |
| `ScrapeOrchestrator.js` | Scene-page UI: button, candidate list, diff table. |
| `manifest` | Plugin manifest. |

## Bulk scan and review

The scenes list page has a **Bulk scrape review** button. It can scan:

- scenes missing metadata;
- scenes with `organized = No`;
- all scenes under a folder chosen in the library folder browser.

The scan runs in the plugin's scrape queue (not Stash's job slot) and writes
each finished preview to `scan-state.json` immediately. You can close the
review, leave Stash, or come back later; `Scan scenes` can be resumed from the
Tasks page. If the query returns fewer scenes than the requested limit, the
review shows how many matched and what was filtered out.
The review screen steps through pending results one at a time with Previous,
Next, Skip, and Apply selected & next.

Each apply can optionally set `organized = yes` with the **Mark scene
organized after apply** checkbox. This is off by default.

## Performer / studio / tag lookup

Apply uses alias-aware lookups, matching stashapi's behaviour:

- performers: exact name, then `alias_list`; ambiguous matches are left
  unlinked rather than guessed;
- studios: exact name, then aliases; studio aliases and banned studios from
  `[apply]` are applied first;
- tags: exact name, then aliases; getdown's tag rules are applied first
  (`denied_tags`, short tags, max words/chars, performer/studio-name-derived
  tags, allowed exceptions, Asian-script rejection).

The `[apply]` block in `priority.toml` mirrors getdown's Stash finalizer
settings. If a performer/studio/tag has an alias that matches, the existing
entity is used instead of creating a duplicate.

The `[general]` block holds defaults for the **Settings** page: `exclude_tags`
(removed from every scrape result, e.g. `HD Porn`) and `keep_url_prefixes`
(URLs kept when clearing scene data, e.g. a Jellyfin or another Stash
instance). Both can be edited in the UI and are saved to
`scraper-settings.json`.

## Search hints

Before falling back through the whole scraper list, the orchestrator can ask
DuckDuckGo for the title and use result domains as extra scraper hints. Direct
DuckDuckGo requests often get an anomaly challenge, so the plugin falls back to
the local FlareSolverr service (`http://flaresolverr:8191/v1`). Search hints
are optional and failures are ignored. Configure them in `[search_hints]` in
`priority.toml`.

## Preview vs apply

UI preview calls:

```json
{"args": {"mode": "preview", "scene_id": "123"}}
```

Apply calls:

```json
{"args": {
  "mode": "apply",
  "scene_id": "123",
  "scraper": "xnxx",
  "title": "scene title",
  "url": "https://www.xnxx.com/...",
  "fields": ["title", "date", "studio", "performers", "tags"]
}}
```

Supported field keys: `title`, `code`, `details`, `date`, `urls`, `studio`,
`performers`, `tags`, `cover`.

## Candidate image cache

Candidate thumbnails are downloaded once and cached as uuencoded text in
`image-cache/` beside the plugin state (`image-cache/<sha256>.uu`). The cache
key covers the scene, scraper and chosen result, so the candidate strip, the
preview panel and later reloads reuse one copy instead of re-scraping the site
or reloading a hotlink-blocked URL. Cached images are returned as data URLs;
the MIME type is sniffed from the image bytes. The cache holds at most 400
files (the oldest are pruned) and **Reset all** clears it.

## Install

Copy this directory to Stash's plugins directory (inside the container):

```text
/root/.stash/plugins/ScrapeOrchestrator
```

Then in Stash: **Settings → Plugins → Reload plugins**. The plugin is enabled
by default and appears as **Scrape Orchestrator**.

## Notes

- The backend talks to Stash's local GraphQL API only. External scraper
  requests are made by Stash itself, so Stash's proxy configuration is used.
- `NO_PROXY` must include localhost / `127.0.0.1` / `::1` (the Stash container
  already sets this).
- The plugin preview is read-only. Applying is explicit and per-field.
- `priority.toml` is the same file used by `cli/scrape_orchestrator.py`.
