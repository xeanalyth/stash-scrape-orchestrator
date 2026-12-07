#!/usr/bin/env python3
"""Stash plugin backend: priority-aware scrape previews and applies.

The UI calls this through ``runPluginOperation``:

    {"args": {"mode": "preview", "scene_id": "123"}}
    {"args": {"mode": "apply", "scene_id": "123", "scraper": "kink",
              "title": "...", "url": "...", "fields": ["title", ...]}}

It talks to Stash's GraphQL API only.  Scraping is done by Stash's own
scrapers, and applying uses ``sceneUpdate`` so normal Stash hooks run.
"""

from __future__ import annotations

import html as _html
import json
import os
import re
import shutil
import signal
import sys
import threading
import time
import traceback
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import orchestrator_core as core  # noqa: E402

CONFIG_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_CONFIG", HERE / "priority.toml"))
SCAN_STATE_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_STATE", HERE / "scan-state.json"))
APPLIED_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_APPLIED", HERE / "applied.json"))
SKIPPED_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_SKIPPED", HERE / "skipped.json"))
QUEUE_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_QUEUE", HERE / "queue.json"))
HISTORY_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_HISTORY", HERE / "apply-history.jsonl"))
_CONFIG_WARNED = False

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None

_WRITE_LOCKS: Dict[str, threading.Lock] = {}
_WRITE_LOCKS_GUARD = threading.Lock()


def atomic_json_write(path: Path, data: Any) -> None:
    """Write JSON atomically with a unique temp file and a cross-process lock.

    Multiple plugin processes can update the scan state and queue at once.
    A shared ``*.tmp`` name let two writers interleave and produce valid JSON
    followed by a second writer's tail, which is unrecoverable to the UI.
    """
    path = Path(path)
    with _WRITE_LOCKS_GUARD:
        thread_lock = _WRITE_LOCKS.setdefault(str(path), threading.Lock())
    with thread_lock:
        lock_path = path.with_name(path.name + ".lock")
        lock_handle = None
        try:
            lock_handle = lock_path.open("a+", encoding="utf-8")
            if fcntl:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            tmp = path.with_name(
                f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
            try:
                with tmp.open("w", encoding="utf-8") as handle:
                    json.dump(data, handle, ensure_ascii=False)
                os.replace(tmp, path)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
        finally:
            if lock_handle is not None:
                if fcntl:
                    try:
                        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                lock_handle.close()


# Synthetic source used when a pasted URL has no matching Stash scraper.
GENERIC_SCRAPER = core.Scraper("generic-url", "Generic URL", [], ["URL"])


class GracefulStop(Exception):
    """Raised on SIGTERM so the plugin can exit with valid JSON."""


def _sigterm_handler(signum, frame):
    raise GracefulStop()


def answer(output: Any = None, error: Optional[str] = None) -> None:
    sys.stdout.write(json.dumps({"output": output, "error": error}))
    sys.stdout.flush()


def log(message: str) -> None:
    sys.stderr.write(f"[ScrapeOrchestrator] {message}\n")
    sys.stderr.flush()


def progress(value: float) -> None:
    try:
        value = max(0.0, min(1.0, float(value)))
        sys.stderr.write(f"\x01p\x02{value:.3f}\n")
        sys.stderr.flush()
    except Exception:
        pass


def load_scan_state() -> Dict[str, Any]:
    try:
        text = SCAN_STATE_PATH.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        # Recover the first complete object if a previous concurrent write
        # appended a second writer's tail.
        try:
            data, end = json.JSONDecoder().raw_decode(text.lstrip())
            log(f"scan state had {len(text) - end} trailing byte(s); recovered")
        except ValueError:
            return {}
    return data if isinstance(data, dict) else {}


def save_scan_state(state: Dict[str, Any]) -> None:
    state.setdefault("schema_version", 2)
    disk = load_scan_state()
    merged = {str(value) for value in state.get("applied") or []}
    merged |= {str(value) for value in disk.get("applied") or []}
    for scene_id, item in (disk.get("items") or {}).items():
        if isinstance(item, dict) and item.get("status") == "applied":
            merged.add(str(scene_id))
    if merged:
        state["applied"] = sorted(merged)
    if "stop_requested" not in state and disk.get("stop_requested"):
        state["stop_requested"] = True
    state["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    atomic_json_write(SCAN_STATE_PATH, state)


def load_applied_ids() -> set:
    """Applied scene ids kept in a separate file so background work cannot
    overwrite them while a scan is still running."""
    try:
        with APPLIED_PATH.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return set()
    if isinstance(data, dict):
        data = data.get("applied") or []
    return {str(value) for value in data or []}


def save_applied_ids(ids: set) -> None:
    atomic_json_write(APPLIED_PATH, sorted(ids))


def load_skipped_ids() -> set:
    try:
        with SKIPPED_PATH.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return set()
    if isinstance(data, dict):
        data = data.get("skipped") or []
    return {str(value) for value in data or []}


def save_skipped_ids(ids: set) -> None:
    atomic_json_write(SKIPPED_PATH, sorted(ids))


def applied_scene_ids(state: Dict[str, Any]) -> set:
    """Scene ids already applied, preserving results across later scans."""
    ids = load_applied_ids()
    ids |= {str(value) for value in state.get("applied") or []}
    disk = load_scan_state()
    ids |= {str(value) for value in disk.get("applied") or []}
    for scene_id, item in (disk.get("items") or {}).items():
        if isinstance(item, dict) and item.get("status") == "applied":
            ids.add(str(scene_id))
    return ids


def mark_scene_status(scene_id: str, status: str) -> None:
    """Persist a review status and remember applied scenes for future scans."""
    if not scene_id:
        return
    state = load_scan_state()
    if not state:
        return
    item = (state.get("items") or {}).get(scene_id)
    if item:
        item["status"] = status
    if status == "applied":
        applied = {str(value) for value in state.get("applied") or []}
        applied.add(scene_id)
        state["applied"] = sorted(applied)
        save_applied_ids(load_applied_ids() | {scene_id})
        save_skipped_ids(load_skipped_ids() - {scene_id})
    if status in ("applied", "ignored"):
        queue = load_queue()
        queue["jobs"] = [
            job for job in queue["jobs"]
            if not (job.get("type") == "deepen"
                    and str(job.get("sceneId") or "") == scene_id)
        ]
        save_queue(queue)
    elif status in ("skipped", "ignored"):
        save_skipped_ids(load_skipped_ids() | {scene_id})
    elif status == "pending":
        save_skipped_ids(load_skipped_ids() - {scene_id})
        # Explicitly returning an item to pending un-marks it.
        state["applied"] = sorted(
            {str(value) for value in state.get("applied") or []}
            - {scene_id})
        save_applied_ids(load_applied_ids() - {scene_id})
    save_scan_state(state)


def pid_alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return True


def stash_graphql_url(connection: Dict[str, Any]) -> str:
    scheme = str(connection.get("Scheme") or "http")
    host = str(connection.get("Host") or "localhost")
    if host in ("0.0.0.0", ""):
        host = "localhost"
    port = connection.get("Port") or 9999
    return f"{scheme}://{host}:{port}/graphql"


SCENE_FIELDS = """
  id
  title
  code
  details
  date
  urls
  files { path }
  studio { id name }
  performers { id name }
  tags { id name }
  stash_ids { endpoint stash_id }
  organized
"""


def canonical_scraper(base_url: str, value: str, url: Optional[str]
                      ) -> tuple:
    """Return (scraper_id, url) validated against listScrapers."""
    scraper = core.resolve_scraper(base_url, value)
    if scraper:
        if scraper.id != value:
            log(f"scraper id {value!r} -> {scraper.id!r}")
        value = scraper.id
    if url is not None:
        text = str(url).strip()
        if not re.match(r"^https?://", text, re.I):
            log(f"ignoring non-URL scraper input {url!r}")
            url = None
    if not url and scraper and "NAME" not in scraper.supported:
        raise core.OrchestratorError(
            f"scraper {value} needs a URL but none is available")
    return value, url


def get_scene(base_url: str, scene_id: str, timeout: float) -> Dict[str, Any]:
    query = f"""
      query($id: ID!) {{
        findScene(id: $id) {{ {SCENE_FIELDS} }}
      }}
    """
    result = core.graphql(base_url, query, {"id": scene_id}, timeout=timeout)
    if result.get("errors"):
        raise core.OrchestratorError(
            "findScene failed: " + json.dumps(result["errors"]))
    scene = (result.get("data") or {}).get("findScene")
    if not scene:
        raise core.OrchestratorError(f"scene {scene_id} not found")
    return scene


def scene_title(scene: Dict[str, Any]) -> str:
    if scene.get("title"):
        return str(scene["title"])
    files = scene.get("files") or []
    if files and isinstance(files[0], dict) and files[0].get("path"):
        return core.title_from_path(str(files[0]["path"]))
    urls = scene.get("urls") or []
    if urls:
        return core.clean_title(str(urls[0]).rstrip("/").rsplit("/", 1)[-1])
    return ""


def scene_filename(scene: Dict[str, Any]) -> str:
    files = scene.get("files") or []
    if files and isinstance(files[0], dict) and files[0].get("path"):
        return os.path.basename(str(files[0]["path"]))
    return ""


def compact_scene(scene: Dict[str, Any], scored: Optional[core.Scored] = None) -> Dict[str, Any]:
    performers = []
    for performer in scene.get("performers") or []:
        if not isinstance(performer, dict):
            continue
        performer = dict(performer)
        performer["name"] = core.space_camel_case(performer.get("name"))
        performers.append(performer)
    tags = scene.get("tags") or []
    if scored is not None:
        # A tag that is just the performer's slug (anita-bellini) should not
        # be offered as a tag when that performer is already in the result.
        performer_keys = {
            core.normalize_name(str((p or {}).get("name") or ""))
            for p in performers
        }
        tags = [
            tag for tag in tags
            if core.normalize_name(
                " ".join(str((tag or {}).get("name") or "").replace("-", " ").split())
            ) not in performer_keys
        ]
    data = {
        "title": scene.get("title"),
        "code": scene.get("code"),
        "date": scene.get("date"),
        "details": scene.get("details"),
        "urls": scene.get("urls") or [],
        "studio": scene.get("studio"),
        "performers": performers,
        "tags": tags,
        "image": (
            str(scene.get("image") or "")
            if str(scene.get("image") or "").startswith(("http://", "https://"))
            and len(str(scene.get("image") or "")) <= 2048
            else ""
        ),
        "stash_ids": scene.get("stash_ids") or [],
        "organized": bool(scene.get("organized")),
    }
    if scored is not None:
        data.update({
            "scraper": scored.candidate.scraper.id,
            "scraper_name": scored.candidate.scraper.name,
            "tier": scored.candidate.tier,
            "reason": scored.candidate.reason,
            "score": scored.score,
            "title_score": scored.title_score,
            "reasons": scored.reasons,
            "seconds": round(scored.seconds, 3),
            "error": scored.error,
            "source_url": scored.candidate.url or "",
            "result_index": scored.candidate.result_index,
            "result_url": scored.candidate.result_url or "",
            "generic": scored.candidate.scraper.id == "generic-url",
            "url_match": bool(scored.candidate.url),
        })
    return data


def annotate_candidate(base_url: str, candidate: Dict[str, Any],
                       apply_config: Dict[str, Any], timeout: float,
                       cache: Dict[tuple, Any]) -> None:
    """Attach studio/people match/create information during the scan."""
    def find(entity: str, value: str):
        key = (entity, core.name_key(value))
        if key not in cache:
            cache[key] = core.find_one(base_url, entity, value, timeout)
        return cache[key]

    studio_aliases: Dict[str, str] = {}
    for entry in apply_config.get("studio_aliases") or []:
        text = str(entry)
        if "=" in text:
            incoming, canonical = text.split("=", 1)
            studio_aliases[incoming.strip().casefold()] = canonical.strip()
    banned = {
        str(item).casefold()
        for item in apply_config.get("banned_studios") or []
    }

    studio = candidate.get("studio") or {}
    raw_studio = str(studio.get("name") or "").strip()
    if raw_studio:
        canonical = studio_aliases.get(raw_studio.casefold(), raw_studio)
        is_banned = canonical.casefold() in banned
        matched = None if is_banned else find("Studio", canonical)
        candidate["studio_match"] = {
            "name": raw_studio,
            "canonical": canonical,
            "matched_name": (matched or {}).get("name") or canonical,
            "id": str((matched or {}).get("id") or "") or None,
            "exists": bool(matched),
            "will_create": bool(not matched and not is_banned),
            "banned": is_banned,
        }

    people: List[Dict[str, Any]] = []
    seen = set()

    def add_person(name: str, source: str = "scraper") -> None:
        name = core.space_camel_case(name)
        if not name:
            return
        key = core.name_key(name)
        if key in seen:
            return
        seen.add(key)
        matched = find("Performer", name)
        people.append({
            "name": name,
            "matched_name": (matched or {}).get("name") or name,
            "id": str((matched or {}).get("id") or "") or None,
            "exists": bool(matched),
            "will_create": not bool(matched),
            "source": source,
        })

    for performer in candidate.get("performers") or []:
        add_person(str((performer or {}).get("name") or ""))

    promoted = set()
    if apply_config.get("tags_as_performers", True):
        for tag in candidate.get("tags") or []:
            raw = " ".join(str((tag or {}).get("name") or "").replace("-", " ").split())
            if len(raw.split()) < 2:
                continue
            person = find("Performer", raw)
            if person:
                add_person(str(person.get("name") or raw), "tag")
                promoted.add(core.name_key(raw))
    if promoted:
        candidate["tags"] = [
            tag for tag in candidate.get("tags") or []
            if core.name_key(str((tag or {}).get("name") or "")) not in promoted
        ]
    candidate["performers"] = people

    tag_matches = []
    name_keys = {core.name_key(person["name"]) for person in people}
    studio_match = candidate.get("studio_match") or {}
    if studio_match.get("matched_name"):
        name_keys.add(core.name_key(studio_match["matched_name"]))
    for tag in candidate.get("tags") or []:
        raw_name = str((tag or {}).get("name") or "")
        name = core.normalize_tag(raw_name, apply_config, name_keys)
        if not name:
            continue
        matched = find("Tag", name)
        tag_matches.append({
            "name": raw_name,
            "matched_name": (matched or {}).get("name") or name,
            "id": str((matched or {}).get("id") or "") or None,
            "exists": bool(matched),
            "will_create": not bool(matched),
        })
    candidate["tag_matches"] = tag_matches
    # Show the canonical tag names in the diff; the raw names stay in
    # tag_matches for the match/create pills.
    candidate["tags"] = [
        {"name": entry.get("matched_name") or entry.get("name")}
        for entry in tag_matches
    ]


def _meta_value(markup: str, *names: str) -> str:
    for name in names:
        for attr in ("property", "name", "itemprop"):
            patterns = (
                rf'<meta\b[^>]*{attr}=["\']{re.escape(name)}["\'][^>]*'
                r'content=["\']([^"\']*)["\']',
                rf'<meta\b[^>]*content=["\']([^"\']*)["\'][^>]*'
                rf'{attr}=["\']{re.escape(name)}["\']',
            )
            for pattern in patterns:
                match = re.search(pattern, markup or "", re.I | re.S)
                if match and match.group(1).strip():
                    return _html.unescape(match.group(1)).strip()
    return ""


def _json_ld_video(markup: str) -> Dict[str, Any]:
    for raw in re.findall(
            r'<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>'
            r'(.*?)</script>', markup or "", re.S | re.I):
        try:
            data = json.loads(_html.unescape(raw).strip())
        except (ValueError, TypeError):
            continue
        items = data if isinstance(data, list) else [data]
        if isinstance(data, dict) and isinstance(data.get("@graph"), list):
            items = data["@graph"]
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("@type") or "").casefold()
            if kind in ("videoobject", "movie", "tvepisode", "clip"):
                return item
    return {}


def _iso_date(value: Any) -> str:
    match = re.search(r"(\d{4}-\d{2}-\d{2})", str(value or ""))
    return match.group(1) if match else ""


def generic_scene(url: str, timeout: float) -> Dict[str, Any]:
    """Best-effort scene fragment from an arbitrary HTML page.

    Used only when a user pastes a URL and no installed Stash scraper matches
    its host.  It reads OpenGraph/Twitter meta tags, JSON-LD VideoObject and a
    few obvious HTML elements; it does not try to bypass paywalls or players.
    """
    url = str(url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        raise core.OrchestratorError("generic URL parse needs an http(s) URL")
    markup = core.http_text(url, timeout=timeout)
    ld = _json_ld_video(markup)

    title = _meta_value(markup, "og:title", "twitter:title")
    if not title:
        match = re.search(
            r"<h1\b[^>]*>(.*?)</h1>", markup, re.S | re.I)
        if match:
            title = re.sub(r"<[^>]+>", " ", match.group(1))
        title = _html.unescape(title or "").strip()
    if not title:
        match = re.search(r"<title\b[^>]*>(.*?)</title>", markup, re.S | re.I)
        if match:
            title = _html.unescape(re.sub(r"<[^>]+>", " ", match.group(1))).strip()
    if not title:
        title = str(ld.get("name") or "").strip()
    title = " ".join(title.split())
    site_name = _meta_value(markup, "og:site_name")
    if title and site_name:
        title = re.sub(
            rf"\s*[-|–—]\s*{re.escape(site_name)}\s*$", "", title,
            flags=re.I).strip()

    image = _meta_value(markup, "og:image", "twitter:image")
    if not image:
        image = str(ld.get("thumbnailUrl") or ld.get("image") or "").strip()
    if image:
        image = urllib.parse.urljoin(url, _html.unescape(image))

    details = _meta_value(
        markup, "og:description", "twitter:description", "description")
    if not details:
        details = " ".join(str(ld.get("description") or "").split())

    date = _iso_date(_meta_value(
        markup, "video:release_date", "og:release_date", "datePublished"))
    if not date:
        date = _iso_date(ld.get("uploadDate") or ld.get("datePublished"))

    studio_name = site_name
    if not studio_name:
        publisher = ld.get("publisher") or ld.get("productionCompany") or {}
        if isinstance(publisher, dict):
            studio_name = str(publisher.get("name") or "").strip()
    performers = []
    actors = ld.get("actor") or ld.get("actors") or []
    if isinstance(actors, dict):
        actors = [actors]
    for actor in actors if isinstance(actors, list) else []:
        if isinstance(actor, dict):
            name = " ".join(str(actor.get("name") or "").split())
        else:
            name = " ".join(str(actor or "").split())
        if name:
            performers.append({"name": name})

    scene: Dict[str, Any] = {"urls": [url]}
    for key, value in (
            ("title", title), ("details", details), ("date", date),
            ("image", image)):
        if value:
            scene[key] = value
    if studio_name:
        scene["studio"] = {"name": " ".join(str(studio_name).split())}
    if performers:
        scene["performers"] = performers
    if not scene.get("title") and not scene.get("image"):
        raise core.OrchestratorError(
            "generic URL parse found no usable metadata")
    return scene


def preview_scene(base_url: str, current: Dict[str, Any],
                  config: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    orchestrator = config.get("orchestrator") or {}
    timeout = float(args.get("timeout") or orchestrator.get("timeout_seconds", 45))
    concurrency = int(args.get("concurrency") or orchestrator.get("concurrency", 6))
    min_score = float(args.get("min_score") or orchestrator.get("min_score", 0.58))
    max_results = int(
        args.get("max_results_per_scraper")
        or orchestrator.get("max_results_per_scraper", 5))
    max_candidates = int(orchestrator.get("max_candidates", 40))
    scene_id = str(current.get("id") or "")

    title = scene_title(current)
    filename = scene_filename(current)
    if args.get("prefer_filename") and filename:
        # Existing titles can be wrong (from an earlier bad scrape); use the
        # original filename as the search title instead.
        title = core.title_from_path(filename)
    search_title = str(args.get("search_title") or "").strip()
    if search_title:
        # Explicit search string entered by the user for a deep search.
        title = search_title
    filename_only = bool(args.get("filename_only"))
    if filename_only:
        if filename:
            title = core.title_from_path(filename)
        ignore_existing_urls = True
    search_url = str(args.get("search_url") or "").strip()
    url_only = bool(args.get("url_only"))
    ignore_existing_urls = bool(args.get("ignore_existing_urls")) or filename_only
    all_urls = current.get("urls") or []
    if ignore_existing_urls:
        # Treat a reset/mismatched scene as if it had no URL at all, so the
        # match comes from the filename/title and not an old bad link.
        urls = []
        url = None
    else:
        urls = all_urls
        public_urls = [value for value in urls if not core.is_local_url(value)]
        # Never use a Jellyfin/local URL as the scrape source.
        url = str(public_urls[0]) if public_urls else None
    if search_url and re.match(r"^https?://", search_url, re.I):
        # A user-supplied source URL is authoritative and must survive the
        # ignore-existing-URLs reset above.
        url = search_url
        urls = [search_url]
        ignore_existing_urls = True
        url_only = True
    if not title and not url:
        raise core.OrchestratorError("scene has no title or URL to scrape from")

    scrapers = core.list_scrapers(base_url)
    global _CONFIG_WARNED
    if not _CONFIG_WARNED:
        _CONFIG_WARNED = True
        for warning in core.config_warnings(config, scrapers):
            log(f"config warning: {warning}")
    tiers = core.build_tiers(filename, url, scrapers, config, urls=urls,
                             url_only=url_only)
    skip_scrapers = {
        str(value) for value in args.get("skip_scrapers") or [] if value
    }
    deepen = bool(args.get("deepen") or args.get("deep_scan"))
    best: Optional[core.Scored] = None
    all_scored: List[core.Scored] = []
    attempted = set()
    stopped_tier = None
    for tier_name, candidates in tiers:
        candidates = [
            candidate for candidate in candidates
            if candidate.scraper.id not in skip_scrapers
        ]
        if not candidates:
            continue
        attempted.update(candidate.scraper.id for candidate in candidates)
        log(f"preview scene={scene_id} tier={tier_name} "
            f"scrapers={len(candidates)} deepen={deepen}")
        scored = core.run_tier(
            base_url, tier_name, candidates, title, url, timeout, concurrency,
            max_results=max_results, url_only=url_only)
        all_scored.extend(scored)
        if scored:
            tier_best = scored[0]
            if best is None or tier_best.score > best.score:
                best = tier_best
            # A real source-URL match can stop at min_score. Filename/title
            # only matches must clear the higher bar, otherwise keep looking
            # in the remaining tiers.
            if filename_only:
                # Filename-only scans are explicit recovery attempts: accept
                # very low similarity instead of stopping on the normal bar.
                tier_threshold = 0.10
            else:
                tier_threshold = (min_score if tier_best.candidate.url
                                  else min_score + 0.10)
            if not deepen and tier_best.score >= tier_threshold:
                stopped_tier = tier_name
                break

    generic_used = False
    if url_only and url and not attempted:
        # No installed scraper recognised this URL: fall back to a simple
        # HTML parse so the pasted link can still produce a candidate.
        try:
            generic = generic_scene(url, timeout)
        except Exception as exc:
            log(f"generic URL parse failed for {url}: {exc}")
            generic = {}
        if generic:
            generic_used = True
            generic_candidate = core.Candidate(
                GENERIC_SCRAPER, "source", "generic HTML parse",
                url=url, result_index=0, result_url=url)
            all_scored.append(core.Scored(
                generic_candidate, generic, 1.0, 1.0,
                ["generic HTML parse"], 0.0))
            log(f"generic URL parse ok scene={scene_id} url={url}")

    apply_config = config.get("apply") or {}
    match_cache: Dict[tuple, Any] = {}
    provisional = []
    for item in all_scored:
        if not item.scene:
            continue
        candidate = compact_scene(item.scene, item)
        if url_only and url:
            # The URL the reviewer pasted is part of the result, so it can be
            # shown and included even when the scraper returns a canonical or
            # different URL.
            candidate_urls = list(candidate.get("urls") or [])
            if url not in candidate_urls:
                candidate_urls.insert(0, url)
            candidate["urls"] = candidate_urls
        annotate_candidate(base_url, candidate, apply_config, timeout, match_cache)
        # A URL-matched source can pass at min_score. Filename/title-only
        # matches must be clearly better; generic-word overlap is not enough.
        if filename_only:
            threshold = 0.10
        else:
            threshold = (min_score if candidate.get("url_match")
                         else min_score + 0.10)
        candidate["weak"] = float(candidate.get("score") or 0) < threshold
        candidate["required_score"] = round(threshold, 3)
        provisional.append(candidate)
        if len(provisional) >= max_candidates:
            break
    provisional.sort(
        key=lambda value: float(value.get("score") or 0), reverse=True)
    strong = [value for value in provisional if not value.get("weak")]
    if filename_only:
        # Low-bar filename-only scans: keep every returned candidate.
        candidates = provisional
    elif deepen:
        # Deep scans/digs are exploratory: show every candidate, flagged weak
        # where appropriate, so the lower tiers remain inspectable.
        candidates = provisional
    elif strong:
        candidates = strong
    else:
        # Normal scan with nothing reliable: expose only the best weak result
        # as a last resort.
        candidates = provisional[:1]
    hidden_weak = len(provisional) - len(candidates)
    if hidden_weak:
        log(f"preview scene={scene_id} hid {hidden_weak} weak candidate(s)")
    scraper_stats: Dict[str, Dict[str, Any]] = {}
    for item in all_scored:
        stats = scraper_stats.setdefault(
            item.candidate.scraper.id, {
                "scraper": item.candidate.scraper.id,
                "name": item.candidate.scraper.name,
                "tier": item.candidate.tier,
                "results": 0,
                "best_score": 0.0,
                "seconds": 0.0,
                "error": "",
            })
        stats["tier"] = item.candidate.tier
        stats["seconds"] = round(item.seconds, 3)
        if item.scene:
            stats["results"] += 1
            stats["best_score"] = max(stats["best_score"], item.score)
        elif item.error and not stats["error"]:
            stats["error"] = item.error
    return {
        "scene": compact_scene(current),
        "source_title": title,
        "source_url": url,
        "min_score": min_score,
        "best_scraper": (candidates[0].get("scraper") if candidates else None),
        "candidates": candidates,
        "hidden_weak": hidden_weak,
        "tried_scrapers": sorted(attempted | skip_scrapers),
        "scrapers": list(scraper_stats.values()),
        "generic_used": generic_used,
        "attempted_scrapers": sorted(attempted),
        "stopped_tier": stopped_tier,
        "deepened": deepen,
        "ignore_existing_urls": ignore_existing_urls,
        "prefer_filename": bool(args.get("prefer_filename")),
        "search_title": search_title,
        "search_url": search_url,
        "url_only": url_only,
        "filename_only": filename_only,
        "filename_only_min_score": 0.10 if filename_only else None,
    }


def preview(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    base_url = stash_graphql_url(connection)
    scene_id = str(args.get("scene_id") or "")
    if not scene_id:
        raise core.OrchestratorError("scene_id is required")
    config = core.load_config(CONFIG_PATH)
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    current = get_scene(base_url, scene_id, timeout)
    return preview_scene(base_url, current, config, args)


def add_scene_url(base_url: str, scene_id: str, url: str,
                  timeout: float) -> Dict[str, Any]:
    """Make a user-supplied source URL the scene's external URL."""
    existing = scene_existing(base_url, scene_id, timeout)["urls"]
    # Keep Jellyfin/local links; replace other external URLs with this one.
    keep = [value for value in existing if core.is_local_url(value)]
    merged = merge_values(keep, [url])
    if merged == existing:
        return {"added": [], "urls": existing}
    mutation = """
      mutation($input: SceneUpdateInput!) {
        sceneUpdate(input: $input) { id }
      }
    """
    result = core.graphql(
        base_url, mutation, {"input": {"id": scene_id, "urls": merged}},
        timeout=timeout)
    if result.get("errors"):
        raise core.OrchestratorError(
            "could not add source URL: " + json.dumps(result["errors"]))
    added = [value for value in merged if value not in existing]
    removed = [value for value in existing if value not in merged]
    log(f"deep URL scene={scene_id} added={added} removed={removed}")
    return {"added": added, "removed": removed, "urls": merged}


def deepen(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Re-run a stored scene, skipping scrapers already tried.

    The normal scan stops at the first tier that scores above ``min_score``.
    Digging deeper skips every scraper already attempted and runs all the
    remaining tiers, merging the new candidates into the stored preview.
    """
    base_url = stash_graphql_url(connection)
    scene_id = str(args.get("scene_id") or "")
    if not scene_id:
        raise core.OrchestratorError("scene_id is required")
    state = load_scan_state()
    item = (state.get("items") or {}).get(scene_id)
    if not item or not item.get("preview"):
        raise core.OrchestratorError(
            f"no stored preview for scene {scene_id}; run a scan first")
    stored = item["preview"]
    search_title = str(args.get("search_title") or "").strip()
    search_url = str(args.get("search_url") or "").strip()
    custom_search = bool(search_title or search_url)
    tried = {str(value) for value in stored.get("tried_scrapers") or []}
    if not tried:
        # Older scans did not record attempted scrapers; use the candidates
        # we know returned a result.
        tried = {
            str(candidate.get("scraper"))
            for candidate in stored.get("candidates") or []
            if candidate.get("scraper")
        }
    installed = {scraper.id for scraper in core.list_scrapers(base_url)}

    config = core.load_config(CONFIG_PATH)
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    current = get_scene(base_url, scene_id, timeout)
    deep_args = dict(args)
    deep_args["deepen"] = True
    if custom_search:
        # A new query string or URL means rerun every scraper from scratch.
        if search_title:
            deep_args["search_title"] = search_title
        if search_url:
            deep_args["search_url"] = search_url
            if re.match(r"^https?://", search_url, re.I):
                # A pasted URL is authoritative: record it on the scene and
                # run only the scraper that understands that URL, with no
                # title text.
                deep_args["url_only"] = True
                deep_args["prefer_filename"] = True
                add_scene_url(base_url, scene_id, search_url, timeout)
                current = get_scene(base_url, scene_id, timeout)
        deep_args["skip_scrapers"] = []
        deep_args["ignore_existing_urls"] = True
        deep_args["prefer_filename"] = bool(search_url)
    else:
        # A generic dig deeper means "look again everywhere", not just at the
        # scrapers that have not been tried yet.
        deep_args["skip_scrapers"] = []
        if stored.get("ignore_existing_urls"):
            deep_args["ignore_existing_urls"] = True
        if stored.get("prefer_filename"):
            deep_args["prefer_filename"] = True
        if stored.get("filename_only"):
            # A filename-only scan searched by the original filename and
            # replaced metadata when applied.  A deeper dive stays in that
            # search mode, but must never inherit the destructive reset: the
            # resulting review merges with whatever is on the scene now.
            deep_args["prefer_filename"] = True
            deep_args["ignore_existing_urls"] = True
        deep_args["filename_only"] = False
    fresh = preview_scene(base_url, current, config, deep_args)
    pass_id = str(args.get("_job_key") or f"pass-{int(time.time() * 1000)}")
    pass_kind = ("deep-url" if search_url
                 else "deep-search" if search_title else "dig")

    def pass_entry(candidate_count: int) -> Dict[str, Any]:
        return {
            "id": pass_id,
            "ts": _now(),
            "kind": pass_kind,
            "status": "done",
            "search_title": search_title or fresh.get("source_title") or "",
            "search_url": search_url,
            "scrapers": fresh.get("scrapers") or [],
            "used_scrapers": [
                item.get("scraper")
                for item in fresh.get("scrapers") or []
                if item.get("results")
            ],
            "generic": bool(fresh.get("generic_used")),
            "attempted_scrapers": fresh.get("attempted_scrapers") or [],
            "tried_scrapers": fresh.get("tried_scrapers") or [],
            "candidates": candidate_count,
            "url_only": bool(search_url),
            "replaced": bool(search_url),
        }

    if custom_search:
        candidates = fresh.get("candidates") or []
        out = dict(stored)
        out.update({
            "candidates": candidates,
            "best_scraper": (candidates[0].get("scraper")
                             if candidates else None),
            "tried_scrapers": fresh.get("tried_scrapers") or [],
            "deepened": int(stored.get("deepened") or 0) + 1,
            "scene": fresh.get("scene") or stored.get("scene"),
            "source_url": fresh.get("source_url"),
            "source_title": fresh.get("source_title"),
            "ignore_existing_urls": not bool(search_url),
            "prefer_filename": bool(search_url),
            "filename_only": False,
            "url_only": bool(search_url),
            "search_title": search_title,
            "search_url": search_url,
        })
        append_history(out, pass_entry(len(candidates)))
        item["preview"] = out
        if item.get("status") in ("no_match", "error") and candidates:
            item["status"] = "pending"
        save_scan_state(state)
        log(
            f"deep search scene={scene_id} title={search_title!r} "
            f"url={search_url!r} candidates={len(candidates)}"
        )
        return {
            "scene_id": scene_id,
            "added": [c.get("scraper") for c in candidates],
            "candidates": len(candidates),
            "tried": out["tried_scrapers"],
            "exhausted": True,
            "replaced": True,
            "search_title": search_title,
            "preview": out,
        }

    def candidate_key(candidate: Dict[str, Any]) -> str:
        return "|".join([
            str(candidate.get("scraper") or ""),
            str(candidate.get("result_url") or ""),
            str(candidate.get("result_index") or ""),
            str(candidate.get("title") or ""),
        ])

    existing = {
        candidate_key(candidate): candidate
        for candidate in stored.get("candidates") or []
        if candidate.get("scraper")
    }
    added = []
    for candidate in fresh.get("candidates") or []:
        scraper_id = str(candidate.get("scraper") or "")
        if not scraper_id:
            continue
        key = candidate_key(candidate)
        if key not in existing:
            existing[key] = candidate
            added.append(scraper_id)
        elif (candidate.get("score") or 0) > (existing[key].get("score") or 0):
            existing[key] = candidate

    merged = sorted(
        existing.values(), key=lambda value: float(value.get("score") or 0),
        reverse=True)
    out = dict(stored)
    out.update({
        "candidates": merged,
        "best_scraper": (merged[0].get("scraper") if merged
                         else stored.get("best_scraper")),
        "tried_scrapers": sorted(
            tried | {str(value) for value in fresh.get("tried_scrapers") or []}),
        "deepened": int(stored.get("deepened") or 0) + 1,
        "source_url": fresh.get("source_url") or stored.get("source_url"),
        "source_title": fresh.get("source_title") or stored.get("source_title"),
        # Digging deeper is exploratory: applying a dug result must merge with
        # the scene's current metadata instead of resetting it.
        "filename_only": False,
    })
    append_history(out, pass_entry(len(merged)))
    item["preview"] = out
    if item.get("status") in ("no_match", "error") and merged:
        item["status"] = "pending"
    save_scan_state(state)
    log(
        f"deepen scene={scene_id} added={added} "
        f"tried={len(out['tried_scrapers'])} candidates={len(merged)}"
    )
    return {
        "scene_id": scene_id,
        "added": added,
        "candidates": len(merged),
        "tried": out["tried_scrapers"],
        "exhausted": not (installed - set(out["tried_scrapers"])),
        "preview": out,
    }


def bulk_list(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Return scenes that the UI can review one at a time."""
    base_url = stash_graphql_url(connection)
    config = core.load_config(CONFIG_PATH)
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    scope = str(args.get("scope") or "missing").strip().lower()
    effective_scope = "all" if scope in ("unorganized", "organized") else scope
    skip_existing_urls = bool(args.get("skip_existing_urls"))
    folder = str(args.get("folder") or "").strip()
    limit = max(1, min(int(args.get("limit") or 50), 200))
    scene_ids = [str(item) for item in (args.get("scene_ids") or []) if item]
    numeric_ids = []
    for item in scene_ids:
        try:
            numeric_ids.append(int(item))
        except (TypeError, ValueError):
            continue

    randomize = bool(args.get("random")) and not numeric_ids
    if randomize:
        pool_size = min(1000, max(limit * 3, 100)) if skip_existing_urls else limit
    elif skip_existing_urls:
        pool_size = min(1000, max(limit * 20, 100))
    else:
        pool_size = (limit if effective_scope == "all" and not numeric_ids
                     else min(500, limit * 5))
    variables: Dict[str, Any] = {
        "page": 1,
        "per": pool_size,
        "ids": numeric_ids or None,
    }
    filter_parts = []
    extra_vars = ""
    if folder:
        extra_vars += ", $folder: String!"
        filter_parts.append(
            "path: { modifier: INCLUDES, value: $folder }")
        variables["folder"] = folder
    if scope in ("unorganized", "organized"):
        extra_vars += ", $organized: Boolean!"
        filter_parts.append("organized: $organized")
        variables["organized"] = scope == "organized"
    scene_filter = (
        "scene_filter: { " + ", ".join(filter_parts) + " }"
        if filter_parts else "")
    filter_sort = ', sort: "random"' if randomize else ""
    query = f"""
      query($page: Int!, $per: Int!{extra_vars}, $ids: [Int!]) {{
        findScenes(
          filter: {{ page: $page, per_page: $per{filter_sort} }}
          {scene_filter}
          scene_ids: $ids
        ) {{
          scenes {{
            id
            title
            date
            urls
            files {{ path }}
            studio {{ id name }}
            performers {{ id name }}
            tags {{ id name }}
            organized
          }}
        }}
      }}
    """
    result = core.graphql(base_url, query, variables, timeout=timeout)
    if result.get("errors"):
        raise core.OrchestratorError(
            "findScenes failed: " + json.dumps(result["errors"]))
    scenes = ((result.get("data") or {}).get("findScenes") or {}).get(
        "scenes") or []

    items = []
    for scene in scenes:
        if not isinstance(scene, dict):
            continue
        if scene_ids and str(scene.get("id")) not in scene_ids:
            continue
        if scope == "missing":
            if (scene.get("title") and scene.get("date")
                    and scene.get("studio") and scene.get("performers")):
                continue
        if skip_existing_urls and scene.get("urls"):
            continue
        path = ""
        files = scene.get("files") or []
        if files and isinstance(files[0], dict):
            path = str(files[0].get("path") or "")
        items.append({
            "id": str(scene.get("id")),
            "title": scene.get("title") or "",
            "file": os.path.basename(path),
            "path": path,
            "date": scene.get("date") or "",
            "studio": (scene.get("studio") or {}).get("name") or "",
            "performers": len(scene.get("performers") or []),
            "organized": bool(scene.get("organized")),
        })
        if len(items) >= pool_size:
            break
    items = items[:limit]
    return {
        "items": items,
        "count": len(items),
        "scope": scope,
        "folder": folder,
        "skip_existing_urls": skip_existing_urls,
    }


def scan(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Run a scan in the background and persist the reviewed previews.

    This is invoked by the plugin task; the UI starts the task and may be
    closed.  Each finished scene is written to ``scan-state.json`` immediately
    so reopening the review later resumes from the saved state.
    """
    existing = load_scan_state()
    if (existing.get("status") in ("running", "stopping")
            and existing.get("pid") != os.getpid()
            and pid_alive(existing.get("pid"))):
        raise core.OrchestratorError(
            "a scrape scan is already running; wait for it or stop that task")
    applied = applied_scene_ids(existing)
    # Preserve the existing review list across scans. Completed and pending
    # scenes stay in state; new scans add to the order instead of wiping it.
    # Use a fresh state file if a clean review is needed.

    base_url = stash_graphql_url(connection)
    config = core.load_config(CONFIG_PATH)
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    # Resume uses the existing order, not a fresh random sample.
    scan_args = dict(existing.get("last_args") or {})
    scan_args.update(args)
    if args.get("resume") and existing.get("order"):
        scan_args["scene_ids"] = list(existing["order"])
        scan_args["random"] = False
    else:
        scan_args.setdefault("random", True)
    listed = bulk_list(connection, scan_args)
    item_rows = [row for row in listed.get("items") or []
                 if str(row.get("id")) not in applied]
    order = [item["id"] for item in item_rows]
    state: Dict[str, Any] = existing if existing else {
        "items": {},
        "order": [],
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    state.update({
        "status": "running",
        "pid": os.getpid(),
        "stop_requested": False,
        "stop_requested_at": None,
        "scope": listed.get("scope"),
        "folder": listed.get("folder"),
        "total": len(order),
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "applied": sorted(applied),
        "last_args": {
            key: value for key, value in scan_args.items()
            if key not in ("mode", "resume", "scene_ids", "random")
        },
    })
    state.setdefault("items", {})
    state.setdefault("order", [])
    for scene_id in order:
        if scene_id not in state["order"]:
            state["order"].append(scene_id)
    save_scan_state(state)

    processed = 0
    try:
        for index, scene_id in enumerate(order):
            if load_scan_state().get("stop_requested"):
                log("scan stop requested; stopping gracefully")
                state["status"] = "stopped"
                state["stop_requested"] = False
                state["stop_requested_at"] = None
                state["pid"] = None
                state["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                break
            applied = applied_scene_ids(state)
            state["applied"] = sorted(applied)
            if str(scene_id) in applied:
                processed = index + 1
                progress(processed / max(1, len(order)))
                continue
            if scene_id in state["items"] and state["items"][scene_id].get(
                    "preview"):
                processed = index + 1
                progress(processed / max(1, len(order)))
                continue
            progress(index / max(1, len(order)))
            log(f"scan {index + 1}/{len(order)} scene={scene_id}")
            try:
                current = get_scene(base_url, scene_id, timeout)
                pv = preview_scene(base_url, current, config, args)
                candidates = pv.get("candidates") or []
                append_history(pv, {
                    "id": f"scan-{scene_id}-{int(time.time() * 1000)}",
                    "ts": _now(),
                    "kind": "scan",
                    "status": "done",
                    "search_title": pv.get("source_title") or "",
                    "search_url": pv.get("source_url") or "",
                    "scrapers": pv.get("scrapers") or [],
                    "used_scrapers": [
                        item.get("scraper")
                        for item in pv.get("scrapers") or []
                        if item.get("results")
                    ],
                    "generic": bool(pv.get("generic_used")),
                    "attempted_scrapers": pv.get("attempted_scrapers") or [],
                    "tried_scrapers": pv.get("tried_scrapers") or [],
                    "candidates": len(candidates),
                    "url_only": bool(pv.get("url_only")),
                    "filename_only": bool(pv.get("filename_only")),
                })
                state["items"][scene_id] = {
                    "id": scene_id,
                    "title": current.get("title") or "",
                    "file": scene_filename(current),
                    "status": "pending" if candidates else "no_match",
                    "best_scraper": pv.get("best_scraper"),
                    "score": (candidates[0] or {}).get("score") if candidates else 0,
                    "preview": pv,
                    "error": "",
                }
            except Exception as exc:
                state["items"][scene_id] = {
                    "id": scene_id,
                    "title": "",
                    "file": "",
                    "status": "error",
                    "best_scraper": None,
                    "score": 0,
                    "preview": None,
                    "error": f"{type(exc).__name__}: {exc}",
                }
                log(f"scan error scene={scene_id}: {exc}")
                log(traceback.format_exc())
            processed = index + 1
            state["scanned"] = processed
            save_scan_state(state)
        state["status"] = "done"
        state["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        state["scanned"] = len(order)
    except GracefulStop:
        log("scan interrupted by signal; saving state")
        state["status"] = "stopped"
        state["pid"] = None
        state["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    finally:
        state["stop_requested"] = False
        state["stop_requested_at"] = None
        if state.get("status") == "running":
            state["status"] = "stopped"
        save_scan_state(state)
        progress(1.0)
    return {
        "status": state.get("status"),
        "total": len(order),
        "scanned": state.get("scanned", 0),
        "state_file": str(SCAN_STATE_PATH),
    }


def scan_stop(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    state = load_scan_state()
    pid = state.get("pid")
    already_requested = bool(state.get("stop_requested"))
    if state.get("status") in ("running", "stopping") and pid_alive(pid):
        if already_requested:
            # Second stop request: the graceful path is taking too long.
            log(f"forcing scan stop pid={pid}")
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError as exc:
                log(f"could not stop scan pid={pid}: {exc}")
            state["status"] = "stopped"
            state["pid"] = None
            state["stop_requested"] = False
            state["stop_requested_at"] = None
        else:
            # Let the scan loop finish the current scene and return cleanly.
            state["status"] = "stopping"
            state["stop_requested"] = True
            state["stop_requested_at"] = time.time()
    else:
        state["status"] = "stopped"
        state["pid"] = None
        state["stop_requested"] = False
    state["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_scan_state(state)
    return {"status": state.get("status", "stopped"),
            "scanned": state.get("scanned", 0),
            "total": state.get("total", 0)}


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def load_queue() -> Dict[str, Any]:
    try:
        with QUEUE_PATH.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {"pid": None, "jobs": []}
    if isinstance(data, list):
        return {"pid": None, "jobs": data}
    if not isinstance(data, dict):
        return {"pid": None, "jobs": []}
    data.setdefault("pid", None)
    data.setdefault("jobs", [])
    return data


def save_queue(data: Dict[str, Any]) -> None:
    atomic_json_write(QUEUE_PATH, data)


def append_history(preview: Dict[str, Any], entry: Dict[str, Any],
                   limit: int = 25) -> None:
    """Append a scraper-pass record, replacing an entry with the same id."""
    history = [
        item for item in (preview.get("history") or [])
        if str(item.get("id")) != str(entry.get("id"))
    ]
    history.append(entry)
    preview["history"] = history[-limit:]


def note_deep_request(scene_id: str, entry: Dict[str, Any]) -> None:
    """Append a deeper-search note to a scene's stored review record."""
    scene_id = str(scene_id or "")
    if not scene_id:
        return
    state = load_scan_state()
    item = (state.get("items") or {}).get(scene_id)
    if not item or not isinstance(item.get("preview"), dict):
        return
    notes = item["preview"].setdefault("deep_requests", [])
    notes.append(entry)
    del notes[:-25]
    save_scan_state(state)


def update_deep_request(scene_id: str, request_id: Any,
                        updates: Dict[str, Any]) -> None:
    scene_id = str(scene_id or "")
    if not scene_id or not request_id:
        return
    state = load_scan_state()
    item = (state.get("items") or {}).get(scene_id)
    notes = ((item or {}).get("preview") or {}).get("deep_requests") or []
    for entry in reversed(notes):
        if str(entry.get("id")) == str(request_id):
            entry.update(updates)
            save_scan_state(state)
            return


def queue_enqueue(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    job = dict(args.get("job") or {})
    job_type = str(job.get("type") or "")
    if job_type not in ("apply", "deepen", "scan"):
        raise core.OrchestratorError(
            "queue job type must be apply, deepen or scan")
    scene_id = str(job.get("sceneId") or job.get("scene_id") or "")
    if job_type != "scan" and not scene_id:
        raise core.OrchestratorError("queue job needs a scene id")
    data = load_queue()
    jobs = data["jobs"]
    job.update({
        "key": f"job-{int(time.time() * 1000)}-{len(jobs)}",
        "type": job_type,
        "sceneId": scene_id,
        "label": str(job.get("label") or f"scene {scene_id}"),
        "status": "queued",
        "error": "",
        "queued_at": _now(),
        "started_at": "",
        "finished_at": "",
        "changes": {},
        "payload": job.get("payload") or {},
    })
    jobs.append(job)
    save_queue(data)
    if job_type == "deepen":
        payload = job.get("payload") or {}
        search_url = str(payload.get("search_url") or "")
        search_title = str(payload.get("search_title") or "")
        note_deep_request(scene_id, {
            "id": job["key"],
            "ts": job["queued_at"],
            "status": "queued",
            "kind": "url" if search_url else (
                "search" if search_title else "dig"),
            "search_title": search_title,
            "search_url": search_url,
            "label": job["label"],
        })
    log(f"queue enqueue {job_type} scene={scene_id} key={job['key']}")
    return {"job": job}


def queue_list(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    return {"jobs": load_queue()["jobs"]}


def queue_clear(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    statuses = {str(v) for v in args.get("statuses") or ["done"]}
    data = load_queue()
    before = len(data["jobs"])
    data["jobs"] = [
        job for job in data["jobs"] if job.get("status") not in statuses
    ]
    save_queue(data)
    return {"removed": before - len(data["jobs"]), "statuses": sorted(statuses)}


def queue_remove(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    scene_id = str(args.get("scene_id") or "")
    types = {str(v) for v in args.get("types") or []}
    data = load_queue()
    before = len(data["jobs"])
    data["jobs"] = [
        job for job in data["jobs"]
        if not (str(job.get("sceneId") or "") == scene_id
                and (not types or job.get("type") in types))
    ]
    save_queue(data)
    return {"removed": before - len(data["jobs"])}


def queue_retry(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    key = str(args.get("key") or "")
    data = load_queue()
    for job in data["jobs"]:
        if job.get("key") == key:
            job["status"] = "queued"
            job["error"] = ""
            job["finished_at"] = ""
            save_queue(data)
            if job.get("type") == "deepen":
                update_deep_request(
                    str(job.get("sceneId") or ""), job.get("key"), {
                        "status": "queued", "error": "", "finished_at": "",
                    })
            return {"job": job}
    raise core.OrchestratorError(f"queue job {key} not found")


def queue_process(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    data = load_queue()
    pid = data.get("pid")
    if pid and pid_alive(pid) and int(pid) != os.getpid():
        raise core.OrchestratorError("the apply queue is already running")
    data["pid"] = os.getpid()
    save_queue(data)
    processed = 0
    try:
        while True:
            data = load_queue()
            job = next((item for item in data["jobs"]
                        if item.get("status") == "queued"), None)
            if not job:
                break
            job["status"] = "applying"
            job["started_at"] = _now()
            save_queue(data)
            try:
                if job.get("type") == "scan":
                    result = scan(connection, job.get("payload") or {})
                    job["changes"] = {
                        "status": result.get("status"),
                        "scanned": result.get("scanned"),
                        "total": result.get("total"),
                    }
                elif job.get("type") == "deepen":
                    payload = dict(job.get("payload") or {})
                    payload["_job_key"] = job.get("key")
                    result = deepen(connection, payload)
                    job["changes"] = {
                        "added": result.get("added") or [],
                        "candidates": result.get("candidates") or 0,
                    }
                    update_deep_request(
                        str(job.get("sceneId") or ""), job.get("key"), {
                            "status": "done",
                            "finished_at": _now(),
                            "added": result.get("added") or [],
                            "candidates": result.get("candidates") or 0,
                        })
                else:
                    result = apply_selected(connection, job.get("payload") or {})
                    mark_scene_status(str(job.get("sceneId")), "applied")
                    job["changes"] = result.get("changes") or {}
                job["status"] = "done"
                job["finished_at"] = _now()
            except GracefulStop:
                job["status"] = "error"
                job["error"] = "interrupted"
                job["finished_at"] = _now()
                if job.get("type") == "deepen":
                    update_deep_request(
                        str(job.get("sceneId") or ""), job.get("key"), {
                            "status": "error", "error": "interrupted",
                            "finished_at": job["finished_at"],
                        })
                data = load_queue()
                for current in data["jobs"]:
                    if current.get("key") == job.get("key"):
                        current.update(job)
                save_queue(data)
                break
            except Exception as exc:
                job["status"] = "error"
                job["error"] = f"{type(exc).__name__}: {exc}"
                job["finished_at"] = _now()
                if job.get("type") == "deepen":
                    update_deep_request(
                        str(job.get("sceneId") or ""), job.get("key"), {
                            "status": "error", "error": job["error"],
                            "finished_at": job["finished_at"],
                        })
                log(f"queue job {job.get('key')} failed: {exc}")
                log(traceback.format_exc())
            data = load_queue()
            for current in data["jobs"]:
                if current.get("key") == job.get("key"):
                    current.update(job)
                    break
            save_queue(data)
            processed += 1
    finally:
        data = load_queue()
        data["pid"] = None
        save_queue(data)
    return {"processed": processed}


def append_apply_history(entry: Dict[str, Any]) -> None:
    try:
        with HISTORY_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        log(f"could not write apply history: {exc}")


def apply_history(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    scene_id = str(args.get("scene_id") or "")
    limit = max(1, min(int(args.get("limit") or 50), 500))
    entries = []
    try:
        with HISTORY_PATH.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if scene_id and str(entry.get("scene_id")) != scene_id:
                    continue
                entries.append(entry)
    except OSError:
        pass
    return {"entries": entries[-limit:]}


def clear_current(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Remove a scene's metadata but keep Jellyfin links and file data.

    File fingerprints (oshash/phash), generated previews/screenshots, and play
    stats are not part of ``sceneUpdate`` and are left untouched.  Local URLs
    (Jellyfin/private links) are preserved; external source URLs are removed.
    """
    base_url = stash_graphql_url(connection)
    scene_id = str(args.get("scene_id") or "")
    if not scene_id:
        raise core.OrchestratorError("scene_id is required")
    config = core.load_config(CONFIG_PATH)
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    existing = scene_existing(base_url, scene_id, timeout)
    kept_urls = [
        value for value in existing["urls"] if core.is_local_url(value)
    ]
    update: Dict[str, Any] = {
        "id": scene_id,
        "title": "",
        "code": "",
        "details": "",
        "director": "",
        "date": None,
        "production_date": None,
        "rating100": None,
        "organized": False,
        "url": "",
        "urls": kept_urls,
        "studio_id": None,
        "performer_ids": [],
        "tag_ids": [],
        "movies": [],
        "groups": [],
        "gallery_ids": [],
        "cover_image": None,
        "stash_ids": [],
    }
    mutation = """
      mutation($input: SceneUpdateInput!) {
        sceneUpdate(input: $input) { id }
      }
    """
    result = core.graphql(
        base_url, mutation, {"input": update}, timeout=timeout)
    if result.get("errors"):
        log(f"clear current scene={scene_id} FAILED "
            f"errors={json.dumps(result['errors'])}")
        raise core.OrchestratorError(
            "clear current data failed: " + json.dumps(result["errors"]))
    log(
        f"cleared scene={scene_id} kept_urls={kept_urls} "
        f"removed_urls={[u for u in existing['urls'] if u not in kept_urls]}"
    )
    saved = get_scene(base_url, scene_id, timeout)
    state = load_scan_state()
    item = (state.get("items") or {}).get(scene_id)
    if item and item.get("preview"):
        item["preview"]["scene"] = compact_scene(saved)
        save_scan_state(state)
    mark_scene_status(scene_id, "pending")
    return {
        "scene_id": scene_id,
        "scene": compact_scene(saved),
        "kept_urls": kept_urls,
        "removed_urls": [
            value for value in existing["urls"] if value not in kept_urls
        ],
    }


def undo_apply(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    scene_id = str(args.get("scene_id") or "")
    if not scene_id:
        raise core.OrchestratorError("scene_id is required")
    history = apply_history(connection, {"scene_id": scene_id, "limit": 500})
    entries = history.get("entries") or []
    if not entries:
        raise core.OrchestratorError(f"no apply history for scene {scene_id}")
    entry = entries[-1]
    before = entry.get("before") or {}
    update = {"id": scene_id}
    for key in ("title", "code", "details", "date", "organized"):
        update[key] = before.get(key)
    update["urls"] = before.get("urls") or []
    update["studio_id"] = before.get("studio_id")
    update["performer_ids"] = before.get("performer_ids") or []
    update["tag_ids"] = before.get("tag_ids") or []
    config = core.load_config(CONFIG_PATH)
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    base_url = stash_graphql_url(connection)
    mutation = """
      mutation($input: SceneUpdateInput!) {
        sceneUpdate(input: $input) { id }
      }
    """
    result = core.graphql(base_url, mutation, {"input": update}, timeout=timeout)
    if result.get("errors"):
        raise core.OrchestratorError(
            "undo sceneUpdate failed: " + json.dumps(result["errors"]))
    mark_scene_status(scene_id, "pending")
    log(f"undo apply scene={scene_id} history={entry.get('ts')}")
    return {"scene_id": scene_id, "update": update}


def scan_status(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    state = load_scan_state()
    if not state:
        return {
            "status": "none", "items": [], "total": 0, "scanned": 0,
            "queue": load_queue()["jobs"],
        }
    # Self-heal a scan whose process died (for example after a plugin reload)
    # so the UI can start a new one instead of staying stuck on RUNNING.
    if (state.get("status") in ("running", "stopping")
            and not pid_alive(state.get("pid"))):
        log(f"scan process pid={state.get('pid')} is gone; marking stopped")
        state["status"] = "stopped"
        state["pid"] = None
        state["stop_requested"] = False
        state["stop_requested_at"] = None
        state["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save_scan_state(state)
    elif state.get("status") == "stopping":
        requested_at = state.get("stop_requested_at")
        if (requested_at
                and time.time() - float(requested_at) > 10
                and pid_alive(state.get("pid"))):
            log(f"graceful stop timed out; killing pid={state.get('pid')}")
            try:
                os.kill(int(state["pid"]), signal.SIGTERM)
            except (OSError, TypeError, ValueError) as exc:
                log(f"could not kill scan pid={state.get('pid')}: {exc}")
            state["status"] = "stopped"
            state["pid"] = None
            state["stop_requested"] = False
            state["stop_requested_at"] = None
            state["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            save_scan_state(state)
    # ``state`` was just read from disk, so avoid loading the (large) scan
    # state a second time via applied_scene_ids().
    applied = {
        str(value) for value in state.get("applied") or []
    } | {str(value) for value in load_applied_ids()}
    skipped = load_skipped_ids()
    pending = []
    for scene_id in state.get("order") or []:
        item = (state.get("items") or {}).get(scene_id)
        if not item:
            continue
        status = item.get("status") or "unknown"
        if str(scene_id) in applied:
            status = "applied"
        elif str(scene_id) in skipped:
            status = "ignored"
        pending.append({
            "id": scene_id,
            "title": item.get("title") or "",
            "file": item.get("file") or "",
            "status": status,
            "best_scraper": item.get("best_scraper"),
            "score": item.get("score"),
            "error": item.get("error") or "",
        })
    counts: Dict[str, int] = {}
    for scene_id, item in (state.get("items") or {}).items():
        status = item.get("status") or "unknown"
        if str(scene_id) in applied:
            status = "applied"
        elif str(scene_id) in skipped:
            status = "ignored"
        counts[status] = counts.get(status, 0) + 1
    return {
        "status": state.get("status"),
        "total": state.get("total", 0),
        "scanned": state.get("scanned", 0),
        "started_at": state.get("started_at"),
        "updated_at": state.get("updated_at"),
        "counts": counts,
        "items": pending,
        "queue": load_queue()["jobs"],
    }


def normalize_preview_performer_names(preview: Dict[str, Any]) -> Dict[str, Any]:
    """Space CamelCase performer names in previews stored by older scans."""
    scene = preview.get("scene") or {}
    for performer in scene.get("performers") or []:
        if isinstance(performer, dict):
            performer["name"] = core.space_camel_case(performer.get("name"))
    for candidate in preview.get("candidates") or []:
        for performer in candidate.get("performers") or []:
            if isinstance(performer, dict):
                performer["name"] = core.space_camel_case(performer.get("name"))
    return preview


def review_preview_for_ui(preview: Dict[str, Any]) -> Dict[str, Any]:
    preview = normalize_preview_performer_names(preview)
    if preview.get("filename_only"):
        # The review should show no current metadata: applying will replace it.
        preview = dict(preview)
        preview["scene"] = {}
    return preview


def review_get(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    scene_id = str(args.get("scene_id") or "")
    state = load_scan_state()
    item = (state.get("items") or {}).get(scene_id)
    if not item:
        # A stale review entry (for example after a new scan replaced state)
        # should not break the page.  The UI renders it with the current
        # thumbnail and a "no stored preview" note.
        return {
            "id": scene_id,
            "status": "no_preview",
            "title": "",
            "file": "",
            "preview": None,
            "scan_error": "no stored preview; run a scan first",
        }
    return {
        "id": scene_id,
        "status": item.get("status"),
        "title": item.get("title"),
        "file": item.get("file"),
        "preview": review_preview_for_ui(item["preview"])
        if item.get("preview") else None,
        "scan_error": item.get("error") or "",
    }


def reset_all(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Clear the entire review state: items, applied and ignored history."""
    state = load_scan_state()
    if (state.get("status") in ("running", "stopping")
            and pid_alive(state.get("pid"))):
        raise core.OrchestratorError(
            "stop the scan before using Reset all")
    queue = load_queue()
    if queue.get("pid") and pid_alive(queue.get("pid")):
        raise core.OrchestratorError(
            "wait for the apply queue to finish before using Reset all")
    for path in (SCAN_STATE_PATH, APPLIED_PATH, SKIPPED_PATH, QUEUE_PATH):
        try:
            if path.exists():
                shutil.copyfile(path, path.with_suffix(path.suffix + ".before-reset"))
                path.unlink()
        except OSError as exc:
            log(f"could not reset {path}: {exc}")
            raise core.OrchestratorError(f"could not reset review state: {exc}")
    log("reset all review state")
    return {"reset": True}


def clear_completed(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Remove completed items from the review list without touching Stash."""
    statuses = {
        str(value) for value in args.get("statuses") or ["applied", "ignored"]
    }
    state = load_scan_state()
    if not state:
        return {"removed": 0, "statuses": sorted(statuses)}
    applied = applied_scene_ids(state)
    skipped = load_skipped_ids()
    removed = []
    for scene_id in list(state.get("order") or []):
        item = (state.get("items") or {}).get(scene_id)
        if not item:
            continue
        status = item.get("status") or "unknown"
        if str(scene_id) in applied:
            status = "applied"
        elif str(scene_id) in skipped:
            status = "ignored"
        if status not in statuses:
            continue
        state["items"].pop(scene_id, None)
        removed.append({"id": scene_id, "status": status})
    removed_ids = {entry["id"] for entry in removed}
    state["order"] = [
        scene_id for scene_id in state.get("order") or []
        if scene_id not in removed_ids
    ]
    save_scan_state(state)
    log(f"cleared completed statuses={sorted(statuses)} removed={len(removed)}")
    return {
        "removed": len(removed),
        "statuses": sorted(statuses),
        "items": removed,
    }


def review_mark(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    scene_id = str(args.get("scene_id") or "")
    status = str(args.get("status") or "pending")
    state = load_scan_state()
    item = (state.get("items") or {}).get(scene_id)
    if not item:
        raise core.OrchestratorError(f"no scanned item for scene {scene_id}")
    mark_scene_status(scene_id, status)
    return {"scene_id": scene_id, "status": status}


def delete_scene(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Delete a scene through Stash so normal hooks run, then hide it here."""
    base_url = stash_graphql_url(connection)
    scene_id = str(args.get("scene_id") or "")
    if not scene_id:
        raise core.OrchestratorError("scene_id is required")
    delete_file = bool(args.get("delete_file"))
    delete_generated = bool(args.get("delete_generated"))
    input_value: Dict[str, Any] = {"id": scene_id}
    if delete_file:
        input_value["delete_file"] = True
    if delete_generated:
        input_value["delete_generated"] = True
    mutation = """
      mutation($input: SceneDestroyInput!) {
        sceneDestroy(input: $input)
      }
    """
    config = core.load_config(CONFIG_PATH)
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    result = core.graphql(
        base_url, mutation, {"input": input_value}, timeout=timeout)
    if result.get("errors"):
        raise core.OrchestratorError(
            "sceneDestroy failed: " + json.dumps(result["errors"]))
    state = load_scan_state()
    item = (state.get("items") or {}).get(scene_id)
    if item:
        item["status"] = "ignored"
    save_skipped_ids(load_skipped_ids() | {scene_id})
    save_scan_state(state)
    log(
        f"deleted scene={scene_id} delete_file={delete_file} "
        f"delete_generated={delete_generated}"
    )
    return {
        "scene_id": scene_id,
        "deleted": bool((result.get("data") or {}).get("sceneDestroy")),
        "delete_file": delete_file,
        "delete_generated": delete_generated,
    }


def candidate_image(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Return one candidate's downloaded image as a data URL for previewing."""
    base_url = stash_graphql_url(connection)
    scraper_id = str(args.get("scraper") or "")
    title = str(args.get("title") or "")
    url = args.get("url")
    url_only = bool(args.get("url_only"))
    if scraper_id:
        scraper_id, url = canonical_scraper(base_url, scraper_id, url)
    if not scraper_id:
        raise core.OrchestratorError("scraper is required")
    config = core.load_config(CONFIG_PATH)
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    result_index = int(args.get("result_index") or 0)
    result_url = args.get("result_url")
    generic = bool(args.get("generic")) or scraper_id == "generic-url"
    if generic:
        scene = generic_scene(str(url or ""), timeout)
        error = ""
    else:
        scenes, error, _ = core.scrape_scene_results(
            base_url, scraper_id, "" if url_only else title, url, timeout,
            include_image=True)
        scene = core.choose_scene(scenes, result_index, result_url)
    if not scene:
        raise core.OrchestratorError(
            f"scraper {scraper_id} returned no image: {error or 'empty'}")
    return {"image": scene.get("image") or ""}


def scene_existing(base_url: str, scene_id: str, timeout: float) -> Dict[str, List[str]]:
    query = """
      query($id: ID!) {
        findScene(id: $id) {
          title
          code
          date
          details
          organized
          urls
          studio { id name }
          performers { id name }
          tags { id name }
        }
      }
    """
    result = core.graphql(base_url, query, {"id": scene_id}, timeout=timeout)
    scene = (result.get("data") or {}).get("findScene") or {}
    performers = [p for p in scene.get("performers") or []
                  if isinstance(p, dict) and p.get("id")]
    tags = [t for t in scene.get("tags") or []
            if isinstance(t, dict) and t.get("id")]
    studio = scene.get("studio") or {}
    return {
        "before": {
            "title": scene.get("title") or "",
            "code": scene.get("code") or "",
            "date": scene.get("date"),
            "details": scene.get("details") or "",
            "organized": bool(scene.get("organized")),
            "urls": [str(url) for url in scene.get("urls") or [] if url],
            "studio_id": str(studio.get("id") or "") or None,
            "performer_ids": [str(p["id"]) for p in performers],
            "tag_ids": [str(t["id"]) for t in tags],
        },
        "urls": [str(url) for url in scene.get("urls") or [] if url],
        "studio_id": str(studio.get("id") or ""),
        "studio_name": studio.get("name") or "",
        "performer_ids": [str(p["id"]) for p in performers],
        "performer_names": {str(p["id"]): p.get("name") or "" for p in performers},
        "tag_ids": [str(t["id"]) for t in tags],
        "tag_names": {str(t["id"]): t.get("name") or "" for t in tags},
    }


def merge_values(existing: List[str], proposed: List[str]) -> List[str]:
    merged = list(existing)
    seen = set(existing)
    for value in proposed:
        if value not in seen:
            seen.add(value)
            merged.append(value)
    return merged


def apply_selected(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    base_url = stash_graphql_url(connection)
    scene_id = str(args.get("scene_id") or "")
    scraper_id = str(args.get("scraper") or "")
    title = str(args.get("title") or "")
    url = args.get("url")
    if scraper_id:
        scraper_id, url = canonical_scraper(base_url, scraper_id, url)
    fields = {str(field) for field in args.get("fields") or []}
    excluded_performers = {
        core.name_key(str(value))
        for value in args.get("excluded_performers") or []
    }
    excluded_tags = {
        core.name_key(str(value))
        for value in args.get("excluded_tags") or []
    }
    exclude_studio = bool(args.get("exclude_studio"))
    ignore_existing_urls = bool(args.get("ignore_existing_urls"))
    url_only = bool(args.get("url_only"))
    filename_only = bool(args.get("filename_only"))
    delete_performer_ids = {
        str(value) for value in args.get("delete_performers") or [] if value
    }
    delete_tag_ids = {
        str(value) for value in args.get("delete_tags") or [] if value
    }
    delete_urls = {
        str(value) for value in args.get("delete_urls") or [] if value
    }
    add_tags = bool(args.get("add_tags", True))
    add_performers = bool(args.get("add_performers", True))
    extra_performers = [
        " ".join(str(value).split())
        for value in args.get("extra_performers") or []
        if str(value).strip()
    ]
    extra_tags = [
        " ".join(str(value).split())
        for value in args.get("extra_tags") or []
        if str(value).strip()
    ]
    extra_urls = [
        str(value).strip()
        for value in args.get("extra_urls") or []
        if re.match(r"^https?://", str(value).strip(), re.I)
    ]
    manual_studio = " ".join(
        str(args.get("manual_studio") or "").split())
    manual_values: Dict[str, str] = {}
    raw_manual_values = args.get("manual_values") or {}
    if isinstance(raw_manual_values, dict):
        for key in ("title", "code", "details", "date", "studio"):
            if key not in raw_manual_values:
                continue
            value = raw_manual_values.get(key)
            value = " ".join(str(value or "").split())
            if value:
                manual_values[key] = value
    if manual_values.get("studio"):
        manual_studio = manual_values["studio"]
    clear_tags = bool(args.get("clear_tags"))
    clear_performers = bool(args.get("clear_performers"))
    clear_cover = bool(args.get("clear_cover"))
    if extra_performers:
        fields.add("performers")
    if extra_tags:
        fields.add("tags")
    if extra_urls:
        fields.add("urls")
    if manual_studio:
        fields.add("studio")
    for key in manual_values:
        fields.add(key)
    manual_only = bool(
        manual_values or extra_performers or extra_tags or extra_urls
        or manual_studio or delete_performer_ids or delete_tag_ids
        or delete_urls or clear_tags or clear_performers)
    organized_only = bool(args.get("organized")) and not fields
    log(
        "apply request "
        f"scene={scene_id} scraper={scraper_id or '-'} "
        f"fields={sorted(fields)} add_tags={add_tags} "
        f"add_performers={add_performers} "
        f"delete_tags={sorted(delete_tag_ids)} "
        f"delete_performers={sorted(delete_performer_ids)} "
        f"excluded_tags={sorted(excluded_tags)} "
        f"excluded_performers={sorted(excluded_performers)} "
        f"extra_performers={extra_performers} extra_tags={extra_tags} "
        f"extra_urls={extra_urls} manual_studio={manual_studio!r} "
        f"manual_values={manual_values} clear_cover={clear_cover} "
        f"exclude_studio={exclude_studio} organized={bool(args.get('organized'))}"
    )
    if not scene_id or (
            not scraper_id and not organized_only and not manual_only):
        raise core.OrchestratorError(
            "scene_id and scraper are required unless applying manual values")
    config = core.load_config(CONFIG_PATH)
    apply_config = config.get("apply") or {}
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    banned_studios = {
        str(item).casefold()
        for item in apply_config.get("banned_studios") or []
    }
    studio_aliases: Dict[str, str] = {}
    for entry in apply_config.get("studio_aliases") or []:
        text = str(entry)
        if "=" in text:
            incoming, canonical = text.split("=", 1)
            studio_aliases[incoming.strip().casefold()] = canonical.strip()

    if organized_only:
        update = {"id": scene_id, "organized": True}
        mutation = """
          mutation($input: SceneUpdateInput!) {
            sceneUpdate(input: $input) { id }
          }
        """
        result = core.graphql(base_url, mutation, {"input": update}, timeout=timeout)
        if result.get("errors"):
            raise core.OrchestratorError(
                "sceneUpdate failed: " + json.dumps(result["errors"]))
        log(f"organized scene={scene_id}")
        return {
            "scene_id": scene_id,
            "scraper": scraper_id,
            "fields": [],
            "changes": {"organized": True},
            "update": update,
            "cover_updated": False,
            "organized": True,
        }

    log(f"apply scrape scene={scene_id} scraper={scraper_id or '-'} "
        f"url={url or '-'}")
    result_index = int(args.get("result_index") or 0)
    result_url = args.get("result_url")
    generic = bool(args.get("generic")) or scraper_id == "generic-url"
    if not scraper_id:
        # No scraper result: apply only the reviewer's manual values.
        scene = {}
        error = ""
    elif generic:
        scene = generic_scene(str(url or ""), timeout)
        error = ""
    else:
        scenes, error, _ = core.scrape_scene_results(
            base_url, scraper_id, "" if url_only else title, url, timeout,
            include_image=True)
        scene = core.choose_scene(scenes, result_index, result_url)
    if not scene and scraper_id:
        raise core.OrchestratorError(
            f"scraper {scraper_id} returned no result: {error or 'empty'}")
    log(
        f"apply scrape result scene={scene_id} scraper={scraper_id} "
        f"title={str(scene.get('title') or '')[:80]!r} "
        f"urls={len(scene.get('urls') or [])} "
        f"performers={len(scene.get('performers') or [])} "
        f"tags={len(scene.get('tags') or [])} "
        f"studio={(scene.get('studio') or {}).get('name')!r}"
    )

    existing_cache: Dict[str, List[str]] = {}

    def existing_ids() -> Dict[str, List[str]]:
        if not existing_cache:
            existing_cache.update(scene_existing(base_url, scene_id, timeout))
        return existing_cache

    before = existing_ids().get("before") or {}
    update: Dict[str, Any] = {"id": scene_id}
    changes: Dict[str, Any] = {}
    if filename_only:
        # Reset-style apply: start from an empty scene so the old (wrong)
        # metadata is not merged back in. Selected fields override below.
        update.update({
            "title": "", "code": "", "details": "", "date": None,
            "urls": [], "studio_id": None, "performer_ids": [],
            "tag_ids": [], "cover_image": None,
        })
        changes["filename_only"] = True

    def apply_scalar(field: str, value: Any) -> None:
        if field not in fields:
            return
        manual = manual_values.get(field)
        if manual:
            value = manual
            log(f"apply scene={scene_id} {field}: manual {value!r}")
        elif value in (None, "", []):
            log(f"apply scene={scene_id} {field}: skipped (scraper returned empty)")
            return
        update[field] = value
        changes[field] = value
        log(f"apply scene={scene_id} {field}: {value!r}")

    apply_scalar("title", scene.get("title"))
    apply_scalar("code", scene.get("code"))
    apply_scalar("details", scene.get("details"))
    apply_scalar("date", scene.get("date"))

    if "urls" in fields and (
            scene.get("urls") or delete_urls or extra_urls):
        before = existing_ids()["urls"]
        if filename_only:
            before = []
        elif url_only:
            # The deep-search URL was already added to the scene.  Keep the
            # scene's URLs as they are and add nothing else from the scraper.
            before = list(before)
        elif ignore_existing_urls:
            # Keep local/Jellyfin links, drop old external links that did not
            # match this scene.
            before = [value for value in before if core.is_local_url(value)]
        proposed_urls = (
            [str(url)] if url_only and url else (scene.get("urls") or []))
        proposed_urls = merge_values(proposed_urls, extra_urls)
        after = merge_values(before, proposed_urls)
        if delete_urls:
            after = [value for value in after if value not in delete_urls]
        update["urls"] = after
        added = [value for value in after if value not in before]
        removed = [value for value in before if value not in after]
        changes["urls_added"] = added
        changes["urls_removed"] = removed
        log(
            f"apply scene={scene_id} urls: keeping={len(before)} {before} "
            f"adding={len(added)} {added} removing={len(removed)} {removed}"
        )
    if "cover" in fields:
        if clear_cover:
            update["cover_image"] = None
            changes["cover_removed"] = True
            log(f"apply scene={scene_id} cover: cleared")
        elif scene.get("image"):
            update["cover_image"] = scene["image"]
            changes["cover_updated"] = True
            image_text = str(scene["image"])
            image_desc = ("<data-url %d chars>" % len(image_text)
                          if image_text.startswith("data:") else image_text[:160])
            log(f"apply scene={scene_id} cover: {image_desc}")
    if args.get("organized"):
        update["organized"] = True
        changes["organized"] = True
        log(f"apply scene={scene_id} organized: true")

    studio_name = ""
    if "studio" in fields:
        if exclude_studio:
            log(f"apply scene={scene_id} studio: skipped (excluded by reviewer)")
        else:
            studio = scene.get("studio") or {}
            studio_name = manual_studio or str(studio.get("name") or "").strip()
            studio_name = studio_aliases.get(
                studio_name.casefold(), studio_name)
            if studio_name and studio_name.casefold() in banned_studios:
                log(f"apply scene={scene_id} studio: skipped (banned) "
                    f"{studio_name!r}")
                studio_name = ""
            if not studio_name:
                log(f"apply scene={scene_id} studio: skipped (scraper returned empty)")
            else:
                studio_id = core.resolve_entity(
                    base_url, "Studio", studio_name, studio.get("url"), timeout)
                existing = existing_ids()
                if studio_id and str(studio_id) == existing["studio_id"]:
                    log(
                        f"apply scene={scene_id} studio: keeping "
                        f"{studio_name!r} id={studio_id} (already on scene)")
                elif studio_id:
                    update["studio_id"] = studio_id
                    changes["studio"] = {
                        "id": studio_id, "name": studio_name}
                    log(f"apply scene={scene_id} studio: set {studio_name!r} "
                        f"id={studio_id} (was {existing['studio_name']!r})")

    performer_names: List[str] = []
    performer_ids: List[str] = []
    performer_add_names: Dict[str, str] = {}
    if "performers" in fields:
        if not add_performers:
            log(f"apply scene={scene_id} performers: additions disabled")
        existing_performer_ids = existing_ids()["performer_ids"]
        for performer in (scene.get("performers") or []) if add_performers else []:
            name = core.space_camel_case((performer or {}).get("name"))
            if not name:
                continue
            if core.name_key(name) in excluded_performers:
                log(f"apply scene={scene_id} performer: skipped (excluded) {name!r}")
                continue
            performer_names.append(name)
            identifier = core.resolve_entity(
                base_url, "Performer", name, (performer or {}).get("url"),
                timeout)
            if identifier and identifier not in performer_ids:
                performer_ids.append(identifier)
                if identifier in existing_performer_ids:
                    log(f"apply scene={scene_id} performer: keeping {name!r} "
                        f"id={identifier} (already on scene)")
                else:
                    performer_add_names[identifier] = name
                    log(f"apply scene={scene_id} performer: add {name!r} "
                        f"id={identifier}")
        for name in extra_performers:
            if core.name_key(name) in excluded_performers:
                continue
            if core.name_key(name) in {
                    core.name_key(value) for value in performer_names}:
                continue
            performer_names.append(name)
            identifier = core.resolve_entity(
                base_url, "Performer", name, None, timeout)
            if identifier and identifier not in performer_ids:
                performer_ids.append(identifier)
                if identifier in existing_performer_ids:
                    log(f"apply scene={scene_id} performer: keeping manual "
                        f"{name!r} id={identifier} (already on scene)")
                else:
                    performer_add_names[identifier] = name
                    log(f"apply scene={scene_id} performer: add manual "
                        f"{name!r} id={identifier}")

    if "tags" in fields:
        name_keys = {core.normalize_name(name) for name in performer_names}
        if studio_name:
            name_keys.add(core.normalize_name(studio_name))
        existing_tag_ids = existing_ids()["tag_ids"]
        tag_ids = []
        tag_add_names: Dict[str, str] = {}
        tags_as_performers = apply_config.get("tags_as_performers", True)
        for tag in (scene.get("tags") or []) if add_tags else []:
            raw_name = str((tag or {}).get("name") or "")
            if (core.name_key(raw_name) in excluded_tags
                    or core.name_key(" ".join(raw_name.replace("-", " ").split()))
                    in excluded_tags):
                continue
            name = core.normalize_tag(raw_name, apply_config, name_keys)
            if not name or core.name_key(name) in excluded_tags:
                continue
            # A tag such as "anita-bellini" may really be a performer name.
            # Only promote it when it is a multi-word/hyphenated name and an
            # exact (or unambiguous alias) performer match exists.
            person_name = " ".join(name.replace("-", " ").split())
            if tags_as_performers and len(person_name.split()) >= 2:
                person = core.find_one(
                    base_url, "Performer", person_name, timeout)
                if person and person.get("id"):
                    identifier = str(person["id"])
                    if identifier not in performer_ids:
                        performer_ids.append(identifier)
                    if person_name not in performer_names:
                        performer_names.append(person_name)
                    if identifier in existing_ids()["performer_ids"]:
                        log(f"apply scene={scene_id} tag {raw_name!r} maps to "
                            f"performer {person_name!r}: keeping (already on scene)")
                    else:
                        log(f"apply scene={scene_id} tag {raw_name!r} maps to "
                            f"performer {person_name!r}: add")
                    continue
            identifier = core.resolve_entity(
                base_url, "Tag", name, None, timeout)
            if identifier and identifier not in tag_ids:
                tag_ids.append(identifier)
                if identifier in existing_tag_ids:
                    log(f"apply scene={scene_id} tag: keeping {name!r} "
                        f"id={identifier} (already on scene)")
                else:
                    tag_add_names[identifier] = name
                    log(f"apply scene={scene_id} tag: add {name!r} "
                        f"id={identifier}")
        for raw_name in extra_tags:
            name = " ".join(str(raw_name).replace("-", " ").split())
            if not name or core.name_key(name) in excluded_tags:
                continue
            identifier = core.resolve_entity(
                base_url, "Tag", name, None, timeout)
            if identifier and identifier not in tag_ids:
                tag_ids.append(identifier)
                if identifier in existing_tag_ids:
                    log(f"apply scene={scene_id} tag: keeping manual "
                        f"{name!r} id={identifier} (already on scene)")
                else:
                    tag_add_names[identifier] = name
                    log(f"apply scene={scene_id} tag: add manual "
                        f"{name!r} id={identifier}")
        if tag_ids or delete_tag_ids or clear_tags:
            # sceneUpdate replaces the whole tag list, so merge with the
            # scene's existing tags instead of dropping them.
            existing = existing_ids()
            merged_tag_ids = merge_values(
                [] if (filename_only or clear_tags) else existing["tag_ids"],
                tag_ids)
            if delete_tag_ids:
                merged_tag_ids = [
                    tag_id for tag_id in merged_tag_ids
                    if tag_id not in delete_tag_ids
                ]
            removed_tag_ids = [
                tag_id for tag_id in existing["tag_ids"]
                if tag_id not in merged_tag_ids
            ]
            update["tag_ids"] = merged_tag_ids
            changes["tags_added"] = [
                tag_add_names.get(tag_id)
                or existing["tag_names"].get(tag_id, tag_id)
                for tag_id in tag_ids
                if tag_id not in existing["tag_ids"]
            ]
            changes["tags_removed"] = [
                existing["tag_names"].get(tag_id, tag_id)
                for tag_id in removed_tag_ids
            ]
            log(
                f"apply scene={scene_id} tags: before={len(existing['tag_ids'])} "
                f"after={len(merged_tag_ids)} "
                f"added={changes['tags_added']} "
                f"removed={changes['tags_removed']}"
            )

    if performer_ids or delete_performer_ids or clear_performers:
        existing = existing_ids()
        merged_performer_ids = merge_values(
            [] if (filename_only or clear_performers)
            else existing["performer_ids"], performer_ids)
        if delete_performer_ids:
            merged_performer_ids = [
                performer_id for performer_id in merged_performer_ids
                if performer_id not in delete_performer_ids
            ]
        removed_performer_ids = [
            performer_id for performer_id in existing["performer_ids"]
            if performer_id not in merged_performer_ids
        ]
        update["performer_ids"] = merged_performer_ids
        changes["performers_added"] = [
            performer_add_names.get(performer_id)
            or existing["performer_names"].get(performer_id, performer_id)
            for performer_id in performer_ids
            if performer_id not in existing["performer_ids"]
        ]
        changes["performers_removed"] = [
            existing["performer_names"].get(performer_id, performer_id)
            for performer_id in removed_performer_ids
        ]
        log(
            f"apply scene={scene_id} performers: "
            f"before={len(existing['performer_ids'])} "
            f"after={len(merged_performer_ids)} "
            f"added={changes['performers_added']} "
            f"removed={changes['performers_removed']}"
        )

    mutation = """
      mutation($input: SceneUpdateInput!) {
        sceneUpdate(input: $input) { id }
      }
    """
    log(
        f"apply scene={scene_id} sceneUpdate input="
        f"{json.dumps({key: value for key, value in update.items() if key != 'cover_image'}, ensure_ascii=False)}"
    )
    result = core.graphql(base_url, mutation, {"input": update}, timeout=timeout)
    if result.get("errors"):
        log(f"apply scene={scene_id} FAILED errors={json.dumps(result['errors'])}")
        raise core.OrchestratorError(
            "sceneUpdate failed: " + json.dumps(result["errors"]))
    if filename_only and "cover" not in fields:
        # No usable cover was selected; replace the old wrong cover with a
        # frame from the actual video.
        try:
            core.graphql(
                base_url,
                "mutation($id:ID!, $at:Float) { sceneGenerateScreenshot(id:$id, at:$at) }",
                {"id": scene_id, "at": 5.0}, timeout=timeout)
        except Exception as exc:
            log(f"could not regenerate screenshot for scene={scene_id}: {exc}")
    append_apply_history({
        "ts": _now(),
        "scene_id": scene_id,
        "scraper": scraper_id,
        "fields": sorted(fields),
        "before": before,
        "changes": changes,
        "update": {
            key: value for key, value in update.items()
            if key not in ("cover_image",)
        },
    })
    log(
        f"applied scene={scene_id} scraper={scraper_id} "
        f"fields={sorted(fields)} changes={json.dumps(changes, ensure_ascii=False)}"
    )
    return {
        "scene_id": scene_id,
        "scraper": scraper_id,
        "fields": sorted(fields),
        "changes": changes,
        "update": {
            key: value for key, value in update.items()
            if key not in ("cover_image",)
        },
        "cover_updated": bool(update.get("cover_image")),
        "organized": bool(update.get("organized")),
    }


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError as exc:
        answer(error=f"invalid input: {exc}")
        return 0
    args = payload.get("args") or {}
    connection = payload.get("server_connection") or {}
    try:
        signal.signal(signal.SIGTERM, _sigterm_handler)
    except (ValueError, OSError):
        pass
    mode = str(args.get("mode") or "").strip().lower()
    try:
        if mode == "preview":
            answer(output=preview(connection, args))
        elif mode == "deepen":
            answer(output=deepen(connection, args))
        elif mode == "bulk_list":
            answer(output=bulk_list(connection, args))
        elif mode == "scan":
            answer(output=scan(connection, args))
        elif mode == "scan_status":
            answer(output=scan_status(connection, args))
        elif mode == "scan_stop":
            answer(output=scan_stop(connection, args))
        elif mode == "review_get":
            answer(output=review_get(connection, args))
        elif mode == "review_mark":
            answer(output=review_mark(connection, args))
        elif mode == "clear_completed":
            answer(output=clear_completed(connection, args))
        elif mode == "queue_enqueue":
            answer(output=queue_enqueue(connection, args))
        elif mode == "queue_list":
            answer(output=queue_list(connection, args))
        elif mode == "queue_clear":
            answer(output=queue_clear(connection, args))
        elif mode == "queue_remove":
            answer(output=queue_remove(connection, args))
        elif mode == "queue_retry":
            answer(output=queue_retry(connection, args))
        elif mode == "queue_process":
            answer(output=queue_process(connection, args))
        elif mode == "apply_history":
            answer(output=apply_history(connection, args))
        elif mode == "undo_apply":
            answer(output=undo_apply(connection, args))
        elif mode == "reset_all":
            answer(output=reset_all(connection, args))
        elif mode == "candidate_image":
            answer(output=candidate_image(connection, args))
        elif mode == "delete_scene":
            answer(output=delete_scene(connection, args))
        elif mode == "clear_current":
            answer(output=clear_current(connection, args))
        elif mode == "apply":
            result = apply_selected(connection, args)
            try:
                mark_scene_status(str(args.get("scene_id") or ""), "applied")
            except Exception as exc:  # never fail the apply over bookkeeping
                log(f"could not record applied scene: {exc}")
            answer(output=result)
        else:
            answer(error=f"unknown mode: {mode}")
    except Exception as exc:
        log(f"error: {exc}")
        answer(error=f"{type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
