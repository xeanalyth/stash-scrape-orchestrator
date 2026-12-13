# xscrape → Scene Orchestrator report — 2026-12-13

Response to the orchestrator's issue export for the window
2026-12-12 18:00 → 2026-12-13 17:50 (`xscrape-issues-2026-12-13.md`).

xscrape triage is recorded in `~/xscrape/docs/BACKLOG.md` (`PLUGIN-ENHANCEMENTS.md`
is retired); the public-facing summary is in `~/xscrape/CHANGELOG.md`. The
working tree, manifests and live runs are clean and deployed to the `stash`
container.

## 1. What xscrape changed

### P1 — previously hard failures

| Site | Orchestrator symptom | xscrape change | Expected log change |
| --- | --- | --- | --- |
| PornZog | 71 × proxy `CONNECT 503` | One direct retry when the proxy fails and no proxy was requested explicitly; fallback thumbnail from the video id when `og:image` is absent | No repeated CONNECT errors; fewer empty candidate images |
| YouPorn | 40 × 404, 11 × fragment `EOF` | Removed `/watch/<id>/` and no-result `/search/` 404s are misses; the `EOF` fix already landed in `a372ac3` (last EOF 01:59, deployed 02:37) | No ERROR on deleted or unmatched items |
| BoyFriendTV | 41 × 403 on `/searchgate/` | Age gate/Cloudflare is a silent miss; cookie and residential-proxy setup was already documented | `results=0 error=none` instead of an ERROR per lookup |
| xRedWap | 38 × solver unavailable, 45 s timeout | Blocked challenge returns an empty result silently; solver budget cut to fit inside 45 s (`XREDWAP_FLARESOLVERR_TIMEOUT_MS`) | No ERROR; call returns well under 45 s |
| HQPorner | 34 × solver unavailable, 45 s timeout | Same as xRedWap (`HQPORNER_FLARESOLVERR_TIMEOUT_MS`) | Same |
| Sleazyneasy | 36 × 403 on `/search/` | Already fixed in `618d6e4` (unblocked `latest-updates/?q=` listing) | Name searches return results |
| GayHDPorno | 31 × 448/503 | Status captured, 448/429/503 retried at 2 s then 4 s | Transient blocks clear instead of surfacing an ERROR |
| ManyVids | 20 × 403/410 on `api.manyvids.com` | Detail 403/404/410 is an unavailable video (miss), so the next search hit is tried | No ERROR for private/deleted videos |
| iPornTV | 1 × fragment `EOF` | Search 404 is a miss and every Stash action prints JSON | No EOF |

### P2 — title-search 404s

No-result search 404s now return an empty result for RedTube, Nuvid,
Thumbzilla, XNXX, XXXBunker, XVideos, TNAFlix, WapBold, ManPorn, DefineBabe,
PornFlip, iPornTV and the KVS sites (XGroovy, HDTube, RAT.XXX, SexVid, …).
The underlying cause for several was that the curl path used `curl -f` and
discarded the HTTP status; it now keeps the status and the search wrapper
treats a genuine no-match as empty.

### P3 — noise and slow calls

- iXXX no-match returns an empty fragment; NastyClub and RealityLovers no longer
  print a no-match line to stderr (Stash logs every script stderr line at
  ERROR).
- Vxxx only reads a fragment URL as a Vxxx id when the host is `vxxx.com`; the
  observed `No video found for id 17` came from a foreign `/videos/17/…` URL.
- InPorn and StepRoleplay request timeouts dropped to 20 s.
- PornZog derives a thumbnail when the page omits one.

### Verification

- Full offline suite after the changes: **2572 passed, 11 skipped**.
- After deploying to the container:
  - P1 set: 6 passed, 2 failed
    (`logs/live-tests/orchestrator-p1-2026-12-13/2026-12-13T18-31-07`). The two
    were the **stale ManyVids yt-dlp target** (HTTP 410, deleted library video)
    and GayHDPorno's 503, which needed longer backoff; with 2 s + 4 s it passes
    (`orchestrator-gayhdporno-recheck-2026-12-13`).
  - P2 set: **28/28 passed**
    (`orchestrator-p2-2026-12-13/2026-12-13T18-33-19`).

## 2. What the orchestrator should change

### 2.1 Do not pass a foreign scene URL to a scraper

Observed:

```
[Scrape / XS: XVideos] Not an XVideos scene URL: 'https://www.xnxx.com/…'
```

`url_matches()` already matches hosts correctly, but `scene_input.urls` can
still carry the scene's URL into a scraper that did not match it (for example
through a fragment or an alias-tier candidate). Recommendation:

- Only include `scene_input.urls` for a candidate whose `url` matched that
  scraper's declared domains; omit URLs entirely for title tiers.
- Treat "Not a <site> scene URL" as a non-fatal miss in the preview.

xscrape hardened Vxxx and iPornTV against foreign URLs, but a URL should not
reach the wrong scraper in the first place.

### 2.2 Add an overall preview deadline and cap deep fan-out

The 45 s per-scraper `timeout_seconds` is only a per-call cap. With primary,
secondary, xscrape and fallback tiers plus `deepen=True`, one scene can exceed
Stash's plugin runtime (`Plugin returned error: signal: killed`). Cancelling an
in-flight script is also what produces false `EOF` attribution in the logs.
Suggested: an overall preview deadline or per-tier budgets, and a cap on the
fallback fan-out. xscrape has reduced its internal request/solver budgets, but
the tier chain is orchestrator policy.

### 2.3 Missing candidate images are not a preview failure

The working tree already returns `{"image": ""}` and logs
`candidate image ... unavailable` instead of raising. Make sure that version is
deployed; the remaining P3 image misses from the report (PornZog, `uanal`,
YouPorn) are all one-off pages with no usable image.

### 2.4 `Get "": unsupported protocol scheme ""` warning

This is a Stash 0.32 defect, not a scraper failure. The UI asks
`installedPackages(type: …) { source_package { … } }`, and
`pkg.Manager.ListInstalledRemotes` (`pkg/pkg/manager.go`) collects
`source_repository` from every installed manifest, includes the empty string,
and calls `ListRemote("")`.

- xscrape side is fixed (`4ec9d90`): all 104 package manifests now set
  `source_repository` to the published xscrape index, and the scraper-manager
  warning is gone.
- The remaining warning comes from the **plugin** manager because
  `plugin/manifest` in this repository has `source_repository: ""`. Options:
  1. Leave it: it is a WARN and harmless.
  2. Set it to the plugin's real published index if one exists.
  3. Fix upstream Stash to skip empty repositories in `remoteURLs()`.

  Do not point it at the xscrape index — that misrepresents the plugin's
  provenance, even though non-matching remote packages are ignored by
  `MakePackageStatusIndex`.

The older `Get "xscrape"` / `Get "community"` variants were the same code path
when installed manifests carried a bare local path as `source_repository`.

## 3. Not xscrape or not reproducible

- **ManyVids yt-dlp** 410: the harness target is a deleted library video,
  not a scraper or extractor regression.
- **PornOne** `curl: (47) Maximum (50) redirects followed`: the same queries
  now return 200 with one redirect; not reproducible.
- **PRNVIDS** search 403: query-specific WAF response; a shorter query returns
  200 in the same window.
- Geo/proxy 403/448/503 responses from the Australian egress remain site-side;
  the affected scrapers now degrade to empty results instead of per-item errors.

## 4. Suggested order of work in this repository

1. Guard `scene_input.urls` by `url_matches()` (2.1) and treat a foreign-URL
   error as a miss.
2. Add an overall preview deadline / tier budget (2.2).
3. Confirm the image-miss handling is deployed (2.3).
4. Decide on the plugin `source_repository` (2.4).
