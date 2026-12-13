#!/usr/bin/env python3
"""Priority-aware scene scraping through Stash's GraphQL API.

This is the CLI manager for the collection.  It does not write to the Stash
database directly: it calls ``scrapeSingleScene`` and, with ``--apply``,
``sceneUpdate`` so Stash hooks/plugins see the normal update event.

Priority order:

1. Scrapers whose name/domain appears in the filename or URL.
2. The primary lookup sites from ``plugin/priority.toml``
   (Pornhub, XNXX, XVideos, xHamster).
3. The secondary collection sites from the same config.
4. The remaining installed scene scrapers, capped by ``max_fallback``.

A tier stops early when a result scores at least ``min_score``.

Examples:

    # Dry run: show ranked candidates for a file
    python3 cli/scrape_orchestrator.py --file /path/to/scene.mp4

    # Use a URL and title
    python3 cli/scrape_orchestrator.py --url https://... --title "..."

    # Apply the winning result to an existing Stash scene
    python3 cli/scrape_orchestrator.py --scene-id 123 --file /path/to/scene.mp4 --apply
"""

from __future__ import annotations

import argparse
import concurrent.futures
import difflib
import ipaddress
import json
import os
import re
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_URL = os.environ.get(
    "STASH_GRAPHQL_URL", "http://localhost:9999/graphql")
DEFAULT_CONFIG = ROOT / "plugin" / "priority.toml"


def log_start(message: str) -> None:
    """Write a per-scraper progress line to stderr (captured by Stash)."""
    print(message, file=sys.stderr, flush=True)

EXTENSION_RE = re.compile(
    r"(?i)\.(mp4|mkv|avi|mov|wmv|m4v|webm|ts|flv|mpe?g)$")
DOMAIN_RE = re.compile(
    r"(?i)(?<![a-z0-9-])([a-z0-9][a-z0-9-]*\.(?:com|tube|net|org|tv|xxx|cc|co|"
    r"club|porn|site|party|studio|me|to))(?:[/\s\]\[()]|$)")
TITLE_NOISE_RE = re.compile(r"[\W_]+", re.UNICODE)
BRACKET_ID_RE = re.compile(r"[\[\(\{]\s*(?:[0-9a-z_-]{4,})\s*[\]\)\}]", re.I)
RESOLUTION_RE = re.compile(
    r"\b(?:2160p?|1440p?|1080p?|720p?|540p?|480p?|360p?|240p?|4k|8k|uhd|hd)\b",
    re.I)
SITE_SUFFIX_RE = re.compile(
    r"(?i)\s*[-–—|]\s*(?:[a-z0-9-]+\.(?:com|tube|net|org|tv|xxx|cc|co|club|"
    r"porn|site|party|studio|me|to))\s*$")
GENERIC_TITLE_RE = re.compile(
    r"(?i)\b(?:full[- ]length|xxx videos?|porn video|free porn|hd|4k|"
    r"watch online|full video|porn movie|sex video)\b")
GENERIC_TAGS = {
    "hd", "hardcore", "sex", "porn", "xxx", "video", "adult", "streaming",
    "free", "movie", "scene", "clips", "clip", "exclusive", "new",
}
# Stash's own helpers are not site scrapers and must never be selected by the
# orchestrator's fallback pass.
UTILITY_SCRAPERS = {"builtin_autotag", "FileMetadata", "ScrapeWithURL"}
# Scrapers that advertise FRAGMENT in listScrapers but reject fragment scraping
# at runtime (Stash returns "scraper operation not supported"). Keep them for
# URL matches only.
BROKEN_FRAGMENT_SCRAPERS = {"AnalVids"}
# Scrapers that returned "operation not supported" in this process. A long-lived
# scan/queue worker reuses the same Python process, so later scenes skip them
# instead of paying for the same failing call on every item. A new process (a
# single preview) starts empty, which is intentional: a scraper update can add
# the missing action.
UNSUPPORTED_SCRAPERS: set = set()
_UNSUPPORTED_LOCK = threading.Lock()
TAG_NOISE_WORDS = 4
TAG_MAX_CHARS = 30

SCENE_FIELDS = """
  title
  code
  date
  urls
  studio { name url }
  performers { name url }
  tags { name }
  image
"""
SCENE_FIELDS_WITH_IMAGE = SCENE_FIELDS


class OrchestratorError(RuntimeError):
    pass


@dataclass
class Scraper:
    id: str
    name: str
    urls: List[str]
    supported: List[str]


# Scrapers that moved from the old ``me`` install tree to ``xscrape``. Their
# YAML-based ids (``fuxxx-script``) are still present in stored previews, queue
# jobs and apply history, so resolve both forms to the current install.
SCRAPER_ID_ALIASES = {
    "01tube-script": "01tube",
    "bdsmx-script": "bdsmx",
    "definebabe-script": "definebabe",
    "fuxxx-script": "fuxxx",
    "inporn-script": "inporn",
    "keporn-script": "keporn",
    "teen21-script": "teen21",
    "uanal-script": "uanal",
    "vxxx-script": "vxxx",
    "xnxx-script": "xnxx",
}


def scraper_id_alias(value: str) -> str:
    """Return the current xscrape id for a legacy ``me`` scraper id."""
    text = str(value or "").strip()
    if not text:
        return text
    alias = SCRAPER_ID_ALIASES.get(text.casefold())
    if alias:
        return alias
    if text.casefold().endswith("-script"):
        return text[: -len("-script")]
    return text


@dataclass
class Candidate:
    scraper: Scraper
    tier: str
    reason: str
    url: Optional[str] = None
    result_index: int = 0
    result_url: Optional[str] = None


@dataclass
class Scored:
    candidate: Candidate
    scene: Dict[str, Any]
    score: float
    title_score: float
    reasons: List[str]
    seconds: float
    error: str = ""
    metadata: float = 0.0


# ---------------------------------------------------------------------------
# Stash API
# ---------------------------------------------------------------------------


def http_text(url: str, timeout: float = 10.0,
              data: Optional[bytes] = None,
              headers: Optional[Dict[str, str]] = None) -> str:
    request = urllib.request.Request(
        url, data=data, headers=headers or {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0 Safari/537.36"),
            "Accept-Language": "en-US,en;q=0.9",
        })
    host = urllib.parse.urlsplit(url).hostname or ""
    opener = (urllib.request.build_opener(urllib.request.ProxyHandler({}))
              if _local_host(host) else urllib.request.build_opener())
    with opener.open(request, timeout=timeout) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return response.read().decode(charset, "replace")


def http_bytes(url: str, timeout: float = 10.0,
               headers: Optional[Dict[str, str]] = None,
               max_bytes: int = 0) -> bytes:
    """Download a binary resource (candidate images, covers).

    Same proxy rules as :func:`http_text`: local/private hosts bypass the
    proxy, everything else honours the environment proxy settings.  A
    ``max_bytes`` limit rejects oversized responses instead of buffering them.
    """
    request = urllib.request.Request(url, headers=headers or {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0 Safari/537.36"),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    host = urllib.parse.urlsplit(url).hostname or ""
    opener = (urllib.request.build_opener(urllib.request.ProxyHandler({}))
              if _local_host(host) else urllib.request.build_opener())
    with opener.open(request, timeout=timeout) as response:
        data = response.read(max_bytes + 1) if max_bytes else response.read()
    if max_bytes and len(data) > max_bytes:
        raise OrchestratorError(
            f"response larger than {max_bytes} bytes: {url}")
    return data


def _local_host(host: str) -> bool:
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1", "flaresolverr", "jellyfin"):
        return True
    if "." not in host:
        # Docker service names such as flaresolverr.
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host.endswith(".local")
    return address.is_loopback or address.is_private


def is_local_url(url: str) -> bool:
    """True for Jellyfin/local/private URLs that should not be scraped."""
    host = urllib.parse.urlsplit(str(url or "")).hostname or ""
    return _local_host(host)


def keep_url_prefixes(config: Optional[Dict[str, Any]] = None) -> List[str]:
    """URL prefixes the reviewer wants kept (other Stash/Jellyfin links)."""
    general = (config or {}).get("general") or {}
    return [str(value).strip() for value in general.get("keep_url_prefixes") or []
            if str(value).strip()]


def is_kept_url(url: str, prefixes: Optional[Iterable[str]] = None) -> bool:
    """True for a URL that should be preserved rather than cleared/replaced."""
    if is_local_url(url):
        return True
    text = str(url or "").casefold()
    if not text:
        return False
    return any(text.startswith(str(prefix).strip().casefold())
               for prefix in prefixes or [] if str(prefix).strip())


def graphql(base_url: str, query: str,
            variables: Optional[Dict[str, Any]] = None,
            timeout: float = 60.0) -> Dict[str, Any]:
    payload = json.dumps({"query": query, "variables": variables or {}}).encode()
    request = urllib.request.Request(
        base_url, data=payload, headers={"Content-Type": "application/json"})
    # The Stash API is local/private; never send it through the external proxy.
    host = urllib.parse.urlsplit(base_url).hostname or ""
    opener = (urllib.request.build_opener(urllib.request.ProxyHandler({}))
              if _local_host(host) else urllib.request.build_opener())
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        return {"errors": [{"message": f"HTTP {exc.code}"}]}
    except Exception as exc:
        return {"errors": [{"message": repr(exc)}]}


def list_scrapers(base_url: str) -> List[Scraper]:
    query = """
      query {
        listScrapers(types: [SCENE]) {
          id
          name
          scene { urls supported_scrapes }
        }
      }
    """
    result = graphql(base_url, query, timeout=30)
    if result.get("errors"):
        raise OrchestratorError(
            "could not list scrapers: " + json.dumps(result["errors"]))
    scrapers = []
    for item in result.get("data", {}).get("listScrapers") or []:
        spec = item.get("scene") or {}
        scrapers.append(Scraper(
            id=str(item.get("id") or ""),
            name=str(item.get("name") or ""),
            urls=[str(url) for url in spec.get("urls") or [] if url],
            supported=[str(s) for s in spec.get("supported_scrapes") or []],
        ))
    return [scraper for scraper in scrapers if scraper.id]


def scrape_scene_results(base_url: str, scraper_id: str, title: str,
                         url: Optional[str], timeout: float,
                         include_image: bool = False,
                         title_query: bool = False
                         ) -> Tuple[List[Dict[str, Any]], str, float]:
    if scraper_id in UTILITY_SCRAPERS:
        # Stash's own helpers (auto tag, file metadata, scrape with URL) are
        # not site scrapers. Never call them, whatever tier asked.
        return [], "utility scraper is not a scrape source", 0.0
    input_value: Dict[str, Any] = {}
    if url:
        url = str(url).strip()
        # Never send placeholders such as "{url}" or None to Stash.
        if not re.match(r"^https?://", url, re.I):
            url = None
    if title_query and title and not url:
        # NAME-only scrapers (sceneByName/sceneByQueryFragment) require the
        # search string in ``query``; a fragment scrape sends a literal "{url}"
        # and fails. FRAGMENT scrapers keep using scene_input below.
        input_value["query"] = title
    else:
        scene_input: Dict[str, Any] = {}
        if title:
            scene_input["title"] = title
        if url:
            scene_input["urls"] = [url]
        input_value["scene_input"] = scene_input
    fields = SCENE_FIELDS_WITH_IMAGE if include_image else SCENE_FIELDS
    query = f"""
      query($id: ID!, $input: ScrapeSingleSceneInput!) {{
        scrapeSingleScene(source: {{scraper_id: $id}}, input: $input) {{
          {fields}
        }}
      }}
    """
    started = time.monotonic()
    result = graphql(base_url, query,
                     {"id": scraper_id, "input": input_value},
                     timeout=timeout)
    elapsed = time.monotonic() - started
    scenes = (result.get("data") or {}).get("scrapeSingleScene") or []
    errors = result.get("errors") or []
    error = str(errors[0].get("message") or "") if errors else ""
    usable = [
        scene for scene in scenes
        if isinstance(scene, dict)
        and (scene.get("title") or scene.get("urls") or scene.get("code"))
    ]
    return usable, error, elapsed


def scrape_scene(base_url: str, scraper_id: str, title: str,
                 url: Optional[str], timeout: float,
                 include_image: bool = False,
                 title_query: bool = False) -> Tuple[Dict[str, Any], str, float]:
    scenes, error, elapsed = scrape_scene_results(
        base_url, scraper_id, title, url, timeout, include_image=include_image,
        title_query=title_query)
    return (scenes[0] if scenes else {}), error, elapsed


def choose_scene(scenes: Sequence[Dict[str, Any]], result_index: int = 0,
                 result_url: Optional[str] = None) -> Dict[str, Any]:
    """Select the previewed result from a scraper's returned scenes."""
    if result_url:
        for scene in scenes:
            if result_url in (scene.get("urls") or []):
                return scene
    if 0 <= result_index < len(scenes):
        return scenes[result_index]
    return scenes[0] if scenes else {}


def settings_path(config_path: Path) -> Path:
    """Where the UI saves its primary/secondary overrides."""
    return config_path.parent / "scraper-settings.json"


def load_config(path: Path) -> Dict[str, Any]:
    try:
        with path.open("rb") as handle:
            config = tomllib.load(handle)
    except FileNotFoundError:
        raise OrchestratorError(f"config not found: {path}")
    except tomllib.TOMLDecodeError as exc:
        raise OrchestratorError(f"invalid config {path}: {exc}")
    # The Settings tab writes scraper-settings.json next to priority.toml so a
    # deploy never overwrites the reviewer's primary/secondary choices.
    try:
        with settings_path(path).open("r", encoding="utf-8") as handle:
            settings = json.load(handle)
    except FileNotFoundError:
        settings = None
    except (OSError, ValueError):
        settings = None
    if isinstance(settings, dict):
        priority = config.setdefault("priority", {})
        # "tertiary" is the Settings column for the xscrape collection.
        for key, target in (("primary", "primary"),
                            ("secondary", "secondary"),
                            ("tertiary", "xscrape"),
                            ("exclude", "exclude")):
            values = settings.get(key)
            if isinstance(values, list):
                priority[target] = [str(value) for value in values
                                    if str(value).strip()]
        general = config.setdefault("general", {})
        for key in ("exclude_tags", "keep_url_prefixes"):
            values = settings.get(key)
            if isinstance(values, list):
                general[key] = [str(value).strip() for value in values
                                if str(value).strip()]
    # Tags excluded in the new Settings page are just extra denied tags for
    # tag normalisation (previews and applies).
    excluded = [str(value).strip()
                for value in (config.get("general") or {}).get("exclude_tags")
                or [] if str(value).strip()]
    if excluded:
        apply_config = config.setdefault("apply", {})
        denied = [str(value) for value in apply_config.get("denied_tags") or []]
        seen = {value.casefold() for value in denied}
        for value in excluded:
            if value.casefold() not in seen:
                denied.append(value)
                seen.add(value.casefold())
        apply_config["denied_tags"] = denied
    return config


def normalize_name(value: str) -> str:
    value = re.sub(r"(?i)\s*\(script\)\s*$", "", value or "")
    return " ".join(TITLE_NOISE_RE.sub(" ", value).split()).casefold()


def name_key(value: str) -> str:
    """Comparison key that ignores spacing and punctuation (Old4K/Old 4K)."""
    return re.sub(r"[^a-z0-9]+", "", normalize_name(value))


def space_camel_case(value: str) -> str:
    """Insert spaces into CamelCase names from scrapers (JaneDoe -> Jane Doe).

    Only names without existing whitespace are touched; names that already
    have a space are left alone. Acronym runs are kept together
    (AJApplegate -> AJ Applegate).
    """
    text = " ".join(str(value or "").split())
    if not text or any(char.isspace() for char in text):
        return text
    if not re.search(r"[A-Z]", text) or not re.search(r"[a-z]", text):
        return text
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return " ".join(text.split())


def text_key(value: str) -> str:
    """Comparison key that keeps word spacing but ignores punctuation/case."""
    return " ".join(str(value or "").lower().replace("-", " ").split())


def scraper_keys(scraper: Scraper) -> List[str]:
    keys = {normalize_name(scraper.name), normalize_name(scraper.id)}
    for url in scraper.urls:
        parsed = re.sub(r"^https?://", "", url, flags=re.I)
        host = parsed.split("/", 1)[0].lower()
        for prefix in ("www.", "m.", "f1."):
            if host.startswith(prefix):
                host = host[len(prefix):]
        if host:
            keys.add(host)
            keys.add(host.split(".", 1)[0])
    return [key for key in keys if len(key) >= 3]


def scraper_hosts(scraper: Scraper) -> List[str]:
    hosts = []
    for url in scraper.urls:
        text = re.sub(r"^https?://", "", url, flags=re.I).lstrip("/")
        host = text.split("/", 1)[0].lower()
        if host and "." in host and host not in hosts:
            hosts.append(host)
    return hosts


def _host_matches(domain: str, host: str) -> bool:
    if not domain or not host:
        return False
    return (domain == host or domain.endswith("." + host)
            or host.endswith("." + domain))


def resolve_entries(entries: Iterable[str],
                    scrapers: Sequence[Scraper]) -> List[Scraper]:
    """Resolve configured scraper entries to scrapers.

    IDs from listScrapers are the canonical reference. Exact IDs are checked
    first, then unique case-insensitive IDs, then unique display names. This
    avoids collisions such as the two installed xHamster scrapers
    (id xhamster and id Xhamster).
    """
    by_id = {scraper.id: scraper for scraper in scrapers}
    by_id_fold = {}
    ambiguous_ids = set()
    for scraper in scrapers:
        key = scraper.id.casefold()
        if key in by_id_fold and by_id_fold[key].id != scraper.id:
            ambiguous_ids.add(key)
        else:
            by_id_fold[key] = scraper
    by_name = {}
    ambiguous_names = set()
    for scraper in scrapers:
        key = normalize_name(scraper.name)
        if key in by_name and by_name[key].id != scraper.id:
            ambiguous_names.add(key)
        else:
            by_name[key] = scraper

    resolved = []
    seen = set()

    def lookup(raw: str) -> Optional[Scraper]:
        scraper = by_id.get(raw)
        if scraper:
            return scraper
        key = raw.casefold()
        if key not in ambiguous_ids:
            scraper = by_id_fold.get(key)
        if scraper:
            return scraper
        key = normalize_name(raw)
        if key not in ambiguous_names:
            return by_name.get(key)
        return None

    for entry in entries:
        raw = str(entry)
        scraper = lookup(raw)
        if not scraper:
            alias = scraper_id_alias(raw)
            if alias != raw:
                scraper = lookup(alias)
        # A legacy install may still use the <site>-script.yml variant.
        if not scraper and not raw.casefold().endswith("-script"):
            scraper = lookup(raw + "-script")
        if not scraper:
            continue
        if scraper.id not in seen:
            seen.add(scraper.id)
            resolved.append(scraper)
    return resolved


def resolve_scraper(base_url: str, value: str) -> Optional[Scraper]:
    """Resolve an id or display name to the canonical listScrapers entry."""
    wanted = str(value or "").strip()
    if not wanted:
        return None
    scrapers = list_scrapers(base_url)

    def lookup(raw: str) -> Optional[Scraper]:
        for scraper in scrapers:
            if scraper.id == raw:
                return scraper
        matches = [scraper for scraper in scrapers
                   if scraper.id.casefold() == raw.casefold()]
        if len(matches) == 1:
            return matches[0]
        matches = [scraper for scraper in scrapers
                   if normalize_name(scraper.name) == normalize_name(raw)]
        if len(matches) == 1:
            return matches[0]
        return None

    scraper = lookup(wanted)
    if scraper:
        return scraper
    alias = scraper_id_alias(wanted)
    if alias != wanted:
        scraper = lookup(alias)
        if scraper:
            return scraper
    if not wanted.casefold().endswith("-script"):
        return lookup(wanted + "-script")
    return None


def resolve_scraper_id(base_url: str, value: str,
                       timeout: float = 60.0) -> Optional[str]:
    """Return the canonical listScrapers id for an id or display name."""
    scraper = resolve_scraper(base_url, value)
    return scraper.id if scraper else None


def config_warnings(config: Dict[str, Any],
                    scrapers: Sequence[Scraper]) -> List[str]:
    """Return unresolved or ambiguous scraper config entries."""
    warnings = []
    priority = config.get("priority") or {}
    entries = []
    for group in ("primary", "secondary", "xscrape"):
        entries.extend(
            (group, str(value)) for value in priority.get(group) or [])
    for key, values in (config.get("site_aliases") or {}).items():
        for value in values or []:
            entries.append((f"site_aliases[{key}]", str(value)))
    seen_ids = {}
    for group, entry in entries:
        resolved = resolve_entries([entry], scrapers)
        if not resolved:
            warnings.append(f"unresolved scraper {entry!r} in {group}")
            continue
        scraper = resolved[0]
        if group not in ("primary", "secondary"):
            continue
        key = scraper.id.casefold()
        if key in seen_ids:
            warnings.append(
                f"duplicate scraper id {scraper.id!r} referenced by "
                f"{seen_ids[key]!r} and {group}")
        else:
            seen_ids[key] = group
    return warnings


def filename_domains(value: str) -> List[str]:
    return [match.group(1).lower() for match in DOMAIN_RE.finditer(value or "")]


def filename_matches(filename: str, scrapers: Sequence[Scraper],
                     aliases: Dict[str, List[str]]) -> List[Tuple[Scraper, str]]:
    text = (filename or "").lower()
    normalized = normalize_name(filename)
    matched: List[Tuple[Scraper, str, int]] = []
    seen = set()

    alias_map: Dict[str, List[str]] = {}
    for key, values in aliases.items():
        alias_map[str(key).casefold()] = [str(value) for value in values or []]

    for alias, ids in alias_map.items():
        if alias and alias in text:
            for scraper in resolve_entries(ids, scrapers):
                if scraper.id not in seen:
                    seen.add(scraper.id)
                    matched.append((scraper, f"filename alias: {alias}", len(alias)))

    domains = filename_domains(filename)
    for scraper in scrapers:
        for domain in domains:
            base = domain.split(".", 1)[0]
            if any(_host_matches(domain, host) for host in scraper_hosts(scraper)):
                if scraper.id not in seen:
                    seen.add(scraper.id)
                    matched.append((scraper, f"filename domain: {domain}", len(domain)))
                    break
            if base and any(base == key for key in scraper_keys(scraper)):
                if scraper.id not in seen:
                    seen.add(scraper.id)
                    matched.append((scraper, f"filename site: {base}", len(base)))
                    break

    for scraper in scrapers:
        for key in scraper_keys(scraper):
            if len(key) < 4:
                continue
            pattern = r"(?<![a-z0-9])" + re.escape(key) + r"(?![a-z0-9])"
            if re.search(pattern, normalized):
                if scraper.id not in seen:
                    seen.add(scraper.id)
                    matched.append((scraper, f"filename name: {key}", len(key)))
                break

    matched.sort(key=lambda item: item[2], reverse=True)
    return [(scraper, reason) for scraper, reason, _ in matched]


def url_matches(url: str, scrapers: Sequence[Scraper]) -> List[Tuple[Scraper, str]]:
    if not url:
        return []
    host = urllib.parse.urlsplit(url).hostname or ""
    host = host.lower()
    matched = []
    for scraper in scrapers:
        for pattern in scraper.urls:
            pattern_lower = pattern.lower()
            pattern_host = re.sub(r"^https?://", "", pattern_lower).split("/", 1)[0]
            if host and (host == pattern_host or host.endswith("." + pattern_host)):
                matched.append((scraper, f"URL match: {pattern_host}"))
                break
            if pattern_lower and pattern_lower in url.lower():
                matched.append((scraper, f"URL match: {pattern}"))
                break
    return matched


def _result_links(markup: str) -> List[str]:
    links = []
    for match in re.finditer(
            r'<a\b[^>]*class=["\'][^"\']*result(?:__a|-link)[^"\']*["\']'
            r'[^>]*href=["\']([^"\']+)["\']', markup, re.I | re.S):
        links.append(match.group(1))
    for match in re.finditer(
            r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*'
            r'class=["\'][^"\']*result(?:__a|-link)[^"\']*["\']',
            markup, re.I | re.S):
        links.append(match.group(1))
    cleaned = []
    for link in links:
        link = link.replace("&amp;", "&")
        if "uddg=" in link:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
            link = (query.get("uddg") or [link])[0]
        if link.startswith("//"):
            link = "https:" + link
        if link.startswith("http"):
            cleaned.append(link)
    return cleaned


def _search_domains(title: str, config: Dict[str, Any]) -> List[str]:
    hints = config.get("search_hints") or {}
    if hints.get("enabled") is False:
        return []
    max_results = int(hints.get("max_results", 12) or 12)
    timeout = float(hints.get("timeout_seconds", 12) or 12)
    query = urllib.parse.quote_plus(clean_title(title) or title)
    url = f"https://html.duckduckgo.com/html/?q={query}"
    markup = ""
    try:
        markup = http_text(url, timeout=timeout)
    except Exception:
        markup = ""
    if not _result_links(markup):
        flare = str(
            hints.get("flaresolverr_url")
            or os.environ.get("FLARESOLVERR_URL")
            or "http://flaresolverr:8191/v1")
        try:
            payload = json.dumps({
                "cmd": "request.get",
                "url": url,
                "maxTimeout": int(timeout * 1000),
            }).encode()
            response = http_text(
                flare, timeout=timeout + 15, data=payload,
                headers={"Content-Type": "application/json"})
            wrapper = json.loads(response)
            markup = str((wrapper.get("solution") or {}).get("response") or "")
        except Exception:
            markup = ""
    domains = []
    for link in _result_links(markup):
        host = (urllib.parse.urlsplit(link).hostname or "").lower()
        for prefix in ("www.", "m."):
            if host.startswith(prefix):
                host = host[len(prefix):]
        if host and host not in domains:
            domains.append(host)
        if len(domains) >= max_results:
            break
    return domains


def search_hint_candidates(title: str, scrapers: Sequence[Scraper],
                           config: Dict[str, Any],
                           aliases: Dict[str, List[str]]) -> List[Tuple[Scraper, str]]:
    domains = _search_domains(title, config)
    if not domains:
        return []
    matches: List[Tuple[Scraper, str]] = []
    seen = set()
    for scraper in scrapers:
        keys = scraper_keys(scraper)
        for domain in domains:
            base = domain.split(".", 1)[0]
            if (any(_host_matches(domain, host)
                    for host in scraper_hosts(scraper))
                    or any(base == key for key in keys if len(key) >= 4)):
                if scraper.id not in seen:
                    seen.add(scraper.id)
                    matches.append((scraper, f"search hint: {domain}"))
                break
    for alias, ids in (aliases or {}).items():
        if any(alias.casefold() in domain for domain in domains):
            for scraper in resolve_entries(ids, scrapers):
                if scraper.id not in seen:
                    seen.add(scraper.id)
                    matches.append((scraper, f"search hint alias: {alias}"))
    return matches


def scraper_usable(scraper: Scraper) -> bool:
    """False for utility helpers and scrapers that reject the operation."""
    return (scraper.id not in UTILITY_SCRAPERS
            and scraper.id not in UNSUPPORTED_SCRAPERS)


def mark_unsupported(scraper_id: str) -> None:
    """Remember that Stash reported the scraper operation as unsupported."""
    scraper_id = str(scraper_id or "")
    if not scraper_id or scraper_id in UTILITY_SCRAPERS:
        return
    with _UNSUPPORTED_LOCK:
        if scraper_id in UNSUPPORTED_SCRAPERS:
            return
        UNSUPPORTED_SCRAPERS.add(scraper_id)
    log_start(f"scraper unsupported: {scraper_id} (skipping for the rest of "
              "this process)")


def supports_title(scraper: Scraper) -> bool:
    # The orchestrator can search by title through a NAME scraper
    # (sceneByName/sceneByQueryFragment) or a FRAGMENT scraper.  Scrapers that
    # only accept URLs must never be called for a title search.
    if not scraper_usable(scraper):
        return False
    supported = set(scraper.supported)
    if "NAME" in supported:
        return True
    return ("FRAGMENT" in supported
            and scraper.id not in BROKEN_FRAGMENT_SCRAPERS)


def preview_budget(scraper_count: int, config: Dict[str, Any]) -> float:
    """Total wall-clock budget for one preview, scaling with scraper count.

    ``timeout_seconds`` only bounds a single ``scrapeSingleScene`` call.  A
    full tier chain can therefore outlive Stash's plugin runtime.  The budget
    starts at ``preview_budget_seconds`` and grows by
    ``preview_seconds_per_scraper`` for every scraper in the run, capped by
    ``preview_max_seconds``.
    """
    orchestrator = config.get("orchestrator") or {}

    def number(key: str, default: float) -> float:
        try:
            return max(0.0, float(orchestrator.get(key, default) or default))
        except (TypeError, ValueError):
            return default

    base = number("preview_budget_seconds", 60.0)
    per_scraper = number("preview_seconds_per_scraper", 2.0)
    cap = number("preview_max_seconds", 210.0)
    budget = base + per_scraper * max(0, int(scraper_count or 0))
    return max(base, min(cap, budget)) if cap else budget


def dig_phases(scrapers: Sequence[Scraper], config: Dict[str, Any]
               ) -> List[Tuple[str, List[Scraper]]]:
    """Return the ordered groups that an automated dig can advance through.

    Groups with no usable title-scraping scraper are omitted, so the UI can
    show an honest "phase N/M" counter instead of counting empty tiers.
    """
    priority = config.get("priority") or {}
    excluded = {scraper.id for scraper in resolve_entries(
        priority.get("exclude") or [], scrapers)}
    if excluded:
        scrapers = [scraper for scraper in scrapers
                    if scraper.id not in excluded]
    primary = resolve_entries(priority.get("primary") or [], scrapers)
    secondary = resolve_entries(priority.get("secondary") or [], scrapers)
    xscrape = resolve_entries(priority.get("xscrape") or [], scrapers)
    configured = {s.id for s in primary + secondary + xscrape}
    fallback = [
        scraper for scraper in scrapers
        if scraper.id not in configured
        and scraper_usable(scraper)
    ]
    groups = [
        ("primary", primary),
        ("secondary", secondary),
        ("xscrape", xscrape),
        ("fallback", fallback),
    ]
    phases: List[Tuple[str, List[Scraper]]] = []
    seen = set()
    for name, group in groups:
        unique = []
        for scraper in group:
            if scraper.id in seen:
                continue
            seen.add(scraper.id)
            if supports_title(scraper):
                unique.append(scraper)
        if unique:
            phases.append((name, unique))
    return phases


def next_dig_phase(scrapers: Sequence[Scraper], config: Dict[str, Any],
                   tried: Optional[Sequence[str]] = None
                   ) -> Tuple[str, List[Scraper]]:
    """Return the next phase name and its untried scrapers, if any."""
    tried = {str(value) for value in tried or []}
    for name, group in dig_phases(scrapers, config):
        remaining = [scraper for scraper in group if scraper.id not in tried]
        if remaining:
            return name, remaining
    return "", []


def dig_phase_status(scrapers: Sequence[Scraper], config: Dict[str, Any],
                     tried: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Describe which automated dig phase comes next."""
    tried = {str(value) for value in tried or []}
    phases = dig_phases(scrapers, config)
    next_index = None
    phase_name = ""
    for index, (name, group) in enumerate(phases):
        if any(scraper.id not in tried for scraper in group):
            next_index = index
            phase_name = name
            break
    can_dig = next_index is not None
    if phases:
        phase_number = (next_index + 1) if can_dig else len(phases)
    else:
        phase_number = 0
    return {
        "dig_phase": phase_number,
        "dig_phases": len(phases),
        "dig_phase_name": phase_name,
        "can_dig": can_dig,
    }


def build_tiers(filename: Optional[str], url: Optional[str],
                scrapers: Sequence[Scraper],
                config: Dict[str, Any],
                urls: Optional[Sequence[str]] = None,
                url_only: bool = False,
                include_fallback: bool = True,
                fallback_only: bool = False,
                ) -> List[Tuple[str, List[Candidate]]]:
    priority = config.get("priority") or {}
    aliases = config.get("site_aliases") or {}
    excluded = {scraper.id for scraper in resolve_entries(
        priority.get("exclude") or [], scrapers)}
    # Excluded scrapers are kept for the URL-source pass: an explicit scene URL
    # that matches the scraper's manifest is authoritative and may run even a
    # "Don't try" scraper.  They are dropped from every title-based tier below.
    all_scrapers = [scraper for scraper in scrapers
                    if scraper.id not in UNSUPPORTED_SCRAPERS]
    if excluded:
        scrapers = [scraper for scraper in all_scrapers
                    if scraper.id not in excluded]
    else:
        scrapers = list(all_scrapers)
    max_fallback = int((config.get("orchestrator") or {}).get(
        "max_fallback", 0) or 0)
    xscrape = resolve_entries(priority.get("xscrape") or [], scrapers)

    if fallback_only:
        # Scraping further runs the scrapers that are not part of the xscrape
        # collection, regardless of the normal priority order.
        configured = {
            scraper.id
            for group in ("primary", "secondary", "xscrape")
            for scraper in resolve_entries(priority.get(group) or [], scrapers)
        }
        other = [
            Candidate(scraper, "fallback", "remaining installed scraper")
            for scraper in scrapers
            if scraper.id not in configured
            and scraper_usable(scraper)
            and supports_title(scraper)
        ]
        return [("fallback", other)] if other else []

    source: List[Tuple[Scraper, str, Optional[str]]] = []
    seen = set()

    scene_urls = []
    for candidate_url in [url, *(urls or [])]:
        candidate_url = str(candidate_url or "").strip()
        if (candidate_url and candidate_url not in scene_urls
                and not is_local_url(candidate_url)):
            scene_urls.append(candidate_url)
    for candidate_url in scene_urls:
        for scraper, reason in url_matches(candidate_url, all_scrapers):
            if scraper.id not in seen:
                seen.add(scraper.id)
                source.append((scraper, reason, candidate_url))

    if url_only:
        # A user-supplied source URL is authoritative: only run the scrapers
        # that understand that URL, and don't fall back to title searches.
        return ([("source", [
            Candidate(s, "source", r, url=matched_url)
            for s, r, matched_url in source
        ])] if source else [])

    if filename:
        for scraper, reason in filename_matches(filename, scrapers, aliases):
            if scraper.id in seen:
                continue
            # Prefer a scene URL that belongs to this scraper.
            matched_url = None
            for scene_url in scene_urls:
                if url_matches(scene_url, [scraper]):
                    matched_url = scene_url
                    break
            if matched_url is None and not supports_title(scraper):
                # Filename aliases also match URL-only scrapers; they cannot be
                # searched by title, so leave them out entirely.
                continue
            seen.add(scraper.id)
            source.append((scraper, reason, matched_url))

    tiers: List[Tuple[str, List[Candidate]]] = []
    if source:
        tiers.append(("source", [
            Candidate(s, "source", r, url=matched_url)
            for s, r, matched_url in source
        ]))

    # Search hints are only needed when the filename/URL did not identify a
    # source scraper.  This keeps known-site previews fast.
    if not source:
        hint_title = filename or url or ""
        hints = search_hint_candidates(hint_title, scrapers, config, aliases)
        hint_candidates = []
        for scraper, reason in hints:
            if scraper.id not in seen and supports_title(scraper):
                seen.add(scraper.id)
                hint_candidates.append(Candidate(scraper, "search hints", reason))
        if hint_candidates:
            tiers.append(("search hints", hint_candidates))

    primary = resolve_entries(priority.get("primary") or [], scrapers)
    tiers.append(("primary", [
        Candidate(s, "primary", "configured primary site")
        for s in primary if s.id not in seen and supports_title(s)
    ]))
    seen.update(s.id for s in primary)

    secondary = resolve_entries(priority.get("secondary") or [], scrapers)
    tiers.append(("secondary", [
        Candidate(s, "secondary", "configured secondary site")
        for s in secondary if s.id not in seen and supports_title(s)
    ]))
    seen.update(s.id for s in secondary)

    tiers.append(("xscrape", [
        Candidate(s, "xscrape", "remaining xscrape collection")
        for s in xscrape if s.id not in seen and supports_title(s)
    ]))
    seen.update(s.id for s in xscrape)

    if include_fallback:
        fallback = [
            Candidate(s, "fallback", "remaining installed scraper")
            for s in scrapers
            if s.id not in seen
            and scraper_usable(s)
            and supports_title(s)
        ][:max_fallback]
        tiers.append(("fallback", fallback))
    return [tier for tier in tiers if tier[1]]


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def clean_title(value: str) -> str:
    text = value or ""
    text = EXTENSION_RE.sub("", text)
    text = BRACKET_ID_RE.sub(" ", text)
    # Underscores are word characters, so \b would not see the start of a
    # token in "Title_720p".  Normalise them before removing release noise.
    text = text.replace("_", " ")
    text = RESOLUTION_RE.sub(" ", text)
    text = SITE_SUFFIX_RE.sub(" ", text)
    text = GENERIC_TITLE_RE.sub(" ", text)
    text = text.replace(".", " ")
    return " ".join(text.split()).strip()


GENERIC_TITLE_TOKENS = {
    # stopwords
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "for",
    "from", "he", "her", "his", "i", "in", "is", "it", "its", "my", "of",
    "on", "or", "our", "she", "that", "the", "their", "them", "they", "this",
    "to", "was", "we", "were", "with", "you", "your",
    # generic release/porn words
    "amateur", "anal", "ass", "babe", "babes", "big", "bitch", "blowjob",
    "body", "clip", "clips", "cock", "cum", "cumming", "cumshot", "dick",
    "episode", "fuck", "fucked", "fucking", "full", "girl", "girls", "guy",
    "guys", "hard", "hardcore", "hd", "horny", "hot", "huge", "man", "men",
    "milf", "naked", "natural", "nude", "oral", "part", "porn", "porno",
    "pussy", "scene", "scenes", "semen", "sex", "sexy", "slut", "sluts",
    "small", "soft", "sperm", "teen", "teenage", "tits", "video", "videos",
    "woman", "women", "xxx",
    # generic BDSM/kink words
    "bdsm", "bizarre", "bondage", "bound", "cage", "cane", "clamps",
    "clothespins", "collar", "discipline", "domination", "dominant",
    "dungeon", "fetish", "gagging", "hogtie", "hogtied", "kink", "leash",
    "master", "metal", "mistress", "pain", "restrain", "restrained", "rope",
    "rough", "slave", "spanking", "strapped", "straps", "sub", "submission",
    "submissive", "suspension", "tied", "torment", "tormented", "toy", "toys",
    "whip", "whips",
}


def title_tokens(value: str) -> List[str]:
    return [token for token in normalize_name(clean_title(value)).split()
            if len(token) > 1]


def title_score(source: str, candidate: str) -> Tuple[float, List[str]]:
    left = title_tokens(source)
    right = title_tokens(candidate)
    if not left or not right:
        return 0.0, []
    left_text = " ".join(left)
    right_text = " ".join(right)
    left_set, right_set = set(left), set(right)
    overlap = len(left_set & right_set) / max(1, len(left_set | right_set))
    ratio = difflib.SequenceMatcher(None, left_text, right_text).ratio()
    if left_text == right_text:
        score = 1.0
        reasons = ["exact title"]
    elif left_text in right_text or right_text in left_text:
        score = 0.9
        reasons = ["title contained"]
    else:
        score = max(overlap, ratio)
        reasons = [f"title {score:.2f}"]
        if overlap >= 0.6:
            reasons.append("strong token overlap")

    # Generic release/kink words must not create a "match" on their own.
    # Require at least one distinctive (longer, non-generic) source token to
    # appear in the candidate. This is what stops an XNXX "suspension/slave"
    # search from matching a different performer's scene.
    distinctive = sorted({
        token for token in left_set
        if len(token) >= 4 and token not in GENERIC_TITLE_TOKENS
        and not token.isdigit()
    })
    if distinctive:
        matched = [token for token in distinctive if token in right_set]
        if not matched:
            reasons.append(
                "distinctive tokens missing: " + ", ".join(distinctive[:4]))
            return min(round(score, 3), 0.35), reasons
        coverage = len(matched) / len(distinctive)
        if coverage < 0.5:
            score *= 0.75
            reasons.append(
                f"distinctive token coverage {coverage:.2f}: "
                + ", ".join(matched))
        else:
            reasons.append("distinctive tokens matched")
    else:
        # Nothing distinctive in the source (mostly generic words): do not
        # let a high generic-word overlap look like a strong match.
        score = min(score, 0.65)
        reasons.append("no distinctive source tokens")
    return round(score, 3), reasons


METADATA_WEIGHTS = {
    "title": 0.14,
    "date": 0.10,
    "code": 0.05,
    "details": 0.15,
    "urls": 0.10,
    "studio": 0.11,
    "performers": 0.15,
    "tags": 0.15,
    "image": 0.05,
}


def scene_completeness(scene: Dict[str, Any]) -> float:
    """How much usable metadata a result carries, as 0..1.

    Weighted by review value: a result with a studio, performers, tags,
    details and a cover should outrank a bare title-only result when their
    title matches are comparable.
    """
    if not scene:
        return 0.0
    total = 0.0
    for field, weight in METADATA_WEIGHTS.items():
        value = scene.get(field)
        if field in ("urls", "performers", "tags", "image"):
            present = bool(value)
        elif field == "studio":
            if isinstance(value, dict):
                present = bool(str(value.get("name") or "").strip())
            else:
                present = bool(str(value or "").strip())
        else:
            present = bool(str(value or "").strip())
        if present:
            total += weight
    return round(total, 3)


def score_scene(source_title: str, source_url: Optional[str],
                scene: Dict[str, Any],
                url_matched: bool = False) -> Tuple[float, float, List[str]]:
    title = str(scene.get("title") or "")
    title_value, reasons = title_score(source_title, title)
    reasons.append("source URL matched" if url_matched
                   else "filename/title match only")
    if title_value < 0.25:
        return round(title_value * 0.4, 3), title_value, reasons + ["title mismatch"]

    completeness = scene_completeness(scene)
    if completeness:
        reasons.append(f"metadata {completeness:.2f}")
    performer_bonus = 0.0
    studio_bonus = 0.0
    url_bonus = 0.0
    source_tokens = set(title_tokens(source_title))

    for performer in scene.get("performers") or []:
        name = str((performer or {}).get("name") or "")
        if name and set(title_tokens(name)) & source_tokens:
            performer_bonus = 0.08
            reasons.append(f"performer match: {name}")
            break

    studio = str((scene.get("studio") or {}).get("name") or "")
    if studio and set(title_tokens(studio)) & source_tokens:
        studio_bonus = 0.05
        reasons.append(f"studio match: {studio}")

    if source_url:
        source_host = urllib.parse.urlsplit(source_url).hostname or ""
        for result_url in scene.get("urls") or []:
            result_host = urllib.parse.urlsplit(str(result_url)).hostname or ""
            if source_host and result_host and (
                    source_host == result_host
                    or source_host.endswith("." + result_host)
                    or result_host.endswith("." + source_host)):
                url_bonus = 0.05
                reasons.append("URL host match")
                break

    # Metadata only lifts a result once the title is a plausible match; a
    # weak/generic title must not clear min_score just because a scraper
    # happened to return a lot of fields.
    has_distinctive = "no distinctive source tokens" not in reasons
    metadata_weight = (0.18 if title_value >= 0.6 and has_distinctive
                       else 0.10)
    score = (
        title_value * 0.70
        + completeness * metadata_weight
        + performer_bonus
        + studio_bonus
        + url_bonus
    )
    return round(min(1.0, score), 3), title_value, reasons


# ---------------------------------------------------------------------------
# Apply through Stash
# ---------------------------------------------------------------------------


def name_variants(name: str) -> List[str]:
    """Spelling variants for names such as Old4K / Old 4K / Old4 K."""
    base = " ".join(str(name or "").split())
    if not base:
        return []
    variants = [base]
    patterns = [
        r"(?<=[A-Za-z])(?=[0-9])",
        r"(?<=[0-9])(?=[A-Za-z])",
        r"(?<=[a-z])(?=[A-Z])",
    ]
    combined = base
    for pattern in patterns:
        variant = " ".join(re.sub(pattern, " ", base).split())
        if variant and variant not in variants:
            variants.append(variant)
        combined = re.sub(pattern, " ", combined)
    combined = " ".join(combined.split())
    if combined and combined not in variants:
        variants.append(combined)
    together = re.sub(r"[^A-Za-z0-9]+", "", base)
    if together and together not in variants:
        variants.append(together)
    return variants


def lookup_spellings(name: str) -> List[str]:
    """Spellings worth querying for an exact name match.

    Stash's ``name`` filter is case-insensitive but punctuation-sensitive:
    ``Big Cock``, ``BigCock`` and ``big-cock`` are different names.  The
    lower-case hyphenated slug is what catches the tags many scrapers store.
    """
    base = " ".join(str(name or "").split())
    if not base:
        return []
    spellings: List[str] = []
    seen = set()

    def add(value: str) -> None:
        value = " ".join(str(value or "").split())
        if not value:
            return
        # Spellings are deduplicated case-sensitively: Stash's alias filter is
        # not reliably case-insensitive, so "Teen" and "teen" are both worth
        # querying.
        if value not in seen:
            seen.add(value)
            spellings.append(value)

    for value in name_variants(base):
        add(value)
    # Stash's alias filter is not reliably case-insensitive; a tag stored as
    # alias "teen" is otherwise created again for an incoming "Teen".
    add(base.lower())
    add(re.sub(r"[^A-Za-z0-9]+", "-", base).strip("-"))
    add(re.sub(r"[^A-Za-z0-9]+", " ", base).strip())
    return spellings


def _choose_match(name: str, exact: Dict[str, Dict[str, Any]],
                  alias_text: Dict[str, Dict[str, Any]],
                  aliases: Dict[str, Dict[str, Any]],
                  ) -> Optional[Dict[str, Any]]:
    """Apply the exact/alias precedence shared by both lookup strategies."""
    if len(exact) == 1:
        return next(iter(exact.values()))
    if len(exact) > 1:
        # Normalised duplicates ("Big Tits" and "big-tits") are ambiguous, but
        # the canonically-spelled one is the intended target.
        exact_spelling = {
            identifier: item
            for identifier, item in exact.items()
            if str(item.get("name") or "").strip().casefold()
            == name.strip().casefold()
        }
        if len(exact_spelling) == 1:
            return next(iter(exact_spelling.values()))
        return None
    if len(alias_text) == 1:
        return next(iter(alias_text.values()))
    if len(alias_text) > 1:
        return None
    if len(aliases) == 1:
        return next(iter(aliases.values()))
    return None


def _entity_index(base_url: str, entity: str,
                  timeout: float) -> Optional[Dict[str, Any]]:
    """Load every name/alias for one entity type in a single query.

    Annotating a scan resolves hundreds of names.  One full list beats one
    GraphQL round trip per name, and the same index serves every candidate.
    """
    alias_field = "alias_list" if entity == "Performer" else "aliases"
    plural = entity.lower() + "s"
    query = f"""
      query {{
        find{entity}s(filter: {{ per_page: -1 }}) {{
          {plural} {{ id name {alias_field} }}
        }}
      }}
    """
    result = graphql(base_url, query, {}, timeout=timeout)
    if result.get("errors"):
        return None
    items = ((result.get("data") or {}).get(f"find{entity}s") or {}).get(
        plural) or []
    index: Dict[str, Any] = {
        "items": {}, "names": {}, "aliases": {}, "alias_text": {},
    }
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        identifier = str(item["id"])
        index["items"][identifier] = item
        item_name = name_key(str(item.get("name") or ""))
        if item_name:
            index["names"].setdefault(item_name, []).append(identifier)
        for alias in item.get(alias_field) or []:
            alias_value = str(alias or "")
            alias_name = name_key(alias_value)
            if alias_name:
                index["aliases"].setdefault(alias_name, []).append(identifier)
            alias_text = text_key(alias_value)
            if alias_text:
                index["alias_text"].setdefault(alias_text, []).append(identifier)
    return index


def find_one(base_url: str, entity: str, name: str,
             timeout: float,
             index: Optional[Dict[str, Any]] = None,
             ) -> Optional[Dict[str, Any]]:
    """Find an entity by exact name first, then by alias.

    When ``index`` is supplied (a scan-wide cache dict) the whole name/alias
    list for the entity type is loaded once and matched in memory.  Otherwise
    Stash's exact name/alias filters are queried for a few spelling variants.
    Both replace the old broad ``q`` text search, which returned every fuzzy
    match with all of its aliases and could spend minutes parsing a few
    hundred candidate tags.  Ambiguous matches are left unresolved rather
    than linked to the wrong entity.
    """
    alias_field = "alias_list" if entity == "Performer" else "aliases"
    plural = entity.lower() + "s"
    filter_name = f"{entity.lower()}_filter"
    name_query = f"""
      query($name: String!) {{
        find{entity}s({filter_name}: {{
          name: {{ modifier: EQUALS, value: $name }}
        }}, filter: {{ per_page: -1 }}) {{
          {plural} {{ id name {alias_field} }}
        }}
      }}
    """
    alias_query = f"""
      query($name: String!) {{
        find{entity}s({filter_name}: {{
          aliases: {{ modifier: EQUALS, value: $name }}
        }}, filter: {{ per_page: -1 }}) {{
          {plural} {{ id name {alias_field} }}
        }}
      }}
    """
    wanted = name_key(name)
    wanted_text = text_key(name)
    exact: Dict[str, Dict[str, Any]] = {}
    alias_text: Dict[str, Dict[str, Any]] = {}
    aliases: Dict[str, Dict[str, Any]] = {}
    items_by_id: Dict[str, Dict[str, Any]] = {}
    spellings = lookup_spellings(name)

    if index is not None:
        if entity in index:
            cached = index[entity]
        else:
            cached = _entity_index(base_url, entity, timeout)
            index[entity] = cached
        if cached:
            items = cached["items"]
            exact = {
                identifier: items[identifier]
                for identifier in cached["names"].get(wanted, [])
                if identifier in items
            }
            if not exact:
                alias_text = {
                    identifier: items[identifier]
                    for identifier in cached["alias_text"].get(wanted_text, [])
                    if identifier in items
                }
                aliases = {
                    identifier: items[identifier]
                    for identifier in cached["aliases"].get(wanted, [])
                    if identifier in items
                }
            return _choose_match(name, exact, alias_text, aliases)

    def collect(query_text: str, spelling: str) -> None:
        result = graphql(base_url, query_text, {"name": spelling},
                         timeout=timeout)
        if result.get("errors"):
            return
        items = ((result.get("data") or {}).get(f"find{entity}s") or {}).get(
            plural) or []
        for item in items:
            if isinstance(item, dict) and item.get("id"):
                items_by_id[str(item["id"])] = item

    for spelling in spellings:
        collect(name_query, spelling)
    for identifier, item in items_by_id.items():
        if name_key(str(item.get("name") or "")) == wanted:
            exact[identifier] = item
    # An exact name always beats an alias, so alias rows are only worth
    # fetching when no exact name matched.
    if not exact:
        for spelling in spellings:
            collect(alias_query, spelling)
        for identifier, item in items_by_id.items():
            for alias in item.get(alias_field) or []:
                alias_value = str(alias or "")
                if text_key(alias_value) == wanted_text:
                    alias_text[identifier] = item
                if name_key(alias_value) == wanted:
                    aliases[identifier] = item
    return _choose_match(name, exact, alias_text, aliases)


def find_by_normalized_name(base_url: str, entity: str, name: str,
                           timeout: float) -> Optional[Dict[str, Any]]:
    """Find an entity whose spaced/punctuation variant matches ``name``.

    Used as a last resort when a create hook merges a new studio into an
    existing one without copying the alias (e.g. Pornpros -> Porn Pros).
    Only call this for small entity types such as Studio.
    """
    alias_field = "alias_list" if entity == "Performer" else "aliases"
    plural = entity.lower() + "s"
    query = f"""
      query {{
        find{entity}s(filter: {{ per_page: -1 }}) {{
          {plural} {{ id name {alias_field} }}
        }}
      }}
    """
    result = graphql(base_url, query, {}, timeout=timeout)
    if result.get("errors"):
        return None
    items = ((result.get("data") or {}).get(f"find{entity}s") or {}).get(
        plural) or []
    wanted = name_key(name)
    matches = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        values = [item.get("name")]
        values.extend(item.get(alias_field) or [])
        if any(name_key(value) == wanted for value in values if value):
            matches.append(item)
    if len(matches) > 1:
        exact_spelling = [
            item for item in matches
            if str(item.get("name") or "").strip().casefold()
            == name.strip().casefold()
        ]
        if len(exact_spelling) == 1:
            return exact_spelling[0]
    return matches[0] if len(matches) == 1 else None


def create_entity(base_url: str, entity: str, name: str,
                  url: Optional[str], timeout: float) -> Dict[str, Any]:
    mutation_name = f"{entity.lower()}Create"
    input_name = f"{entity}CreateInput"
    input_value: Dict[str, Any] = {"name": name}
    if url:
        input_value["url"] = url
    query = f"""
      mutation($input: {input_name}!) {{
        {mutation_name}(input: $input) {{ id name }}
      }}
    """
    result = graphql(base_url, query, {"input": input_value}, timeout=timeout)
    if result.get("errors"):
        raise OrchestratorError(
            f"could not create {entity.lower()} {name!r}: "
            + json.dumps(result["errors"]))
    data = (result.get("data") or {}).get(mutation_name)
    if not isinstance(data, dict) or not data.get("id"):
        # A plugin hook can merge/destroy the new entity during the mutation;
        # the caller retries the lookup before deciding creation failed.
        return {}
    return data


def resolve_entity(base_url: str, entity: str, name: str,
                   url: Optional[str], timeout: float) -> Optional[str]:
    name = " ".join(str(name or "").split())
    if not name:
        return None
    found = find_one(base_url, entity, name, timeout)
    if found:
        return str(found["id"])
    if entity == "Studio":
        # A create hook may merge a new studio into an existing spaced name
        # (Pornpros -> Porn Pros) without preserving the alias.
        normalized = find_by_normalized_name(
            base_url, entity, name, timeout)
        if normalized:
            return str(normalized["id"])
    try:
        created = create_entity(base_url, entity, name, url, timeout)
    except OrchestratorError:
        # A name can already exist only as an alias; the create mutation then
        # refuses it.  Look once more before giving up.
        found = find_one(base_url, entity, name, timeout)
        if found and found.get("id"):
            return str(found["id"])
        if entity in ("Studio", "Tag"):
            normalized = find_by_normalized_name(
                base_url, entity, name, timeout)
            if normalized:
                return str(normalized["id"])
        raise
    if isinstance(created, dict) and created.get("id"):
        return str(created["id"])
    # A hook may have merged the new entity into an existing one.
    found = find_one(base_url, entity, name, timeout)
    if found and found.get("id"):
        return str(found["id"])
    if entity in ("Studio", "Tag"):
        normalized = find_by_normalized_name(
            base_url, entity, name, timeout)
        if normalized:
            return str(normalized["id"])
    raise OrchestratorError(
        f"could not create or find {entity.lower()} {name!r}")


def normalize_tag(value: str, apply_config: Optional[Dict[str, Any]] = None,
                  name_keys: Optional[Iterable[str]] = None) -> Optional[str]:
    """Normalise and filter a tag using getdown's Stash tag rules."""
    config = apply_config or {}
    text = " ".join(str(value or "").replace("-", " ").split())
    if not text:
        return None
    denied = {item.casefold() for item in GENERIC_TAGS}
    denied.update(str(item).casefold() for item in config.get("denied_tags") or [])
    if text.casefold() in denied:
        return None
    allowed_short = {
        str(item).casefold() for item in config.get("allowed_short_tags") or []
    }
    if len(text) < 3:
        return text.upper() if text.casefold() in allowed_short else None
    max_words = int(config.get("max_tag_words", TAG_NOISE_WORDS) or TAG_NOISE_WORDS)
    max_chars = int(config.get("max_tag_chars", TAG_MAX_CHARS) or TAG_MAX_CHARS)
    if len(text) > max_chars or len(text.split()) > max_words:
        return None
    # East/South/Southeast Asian scripts are dropped rather than aliased.
    if re.search(
            r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"
            r"\u0e00-\u0e7f\u0e80-\u0eff\u1000-\u109f\u1780-\u17ff"
            r"\u0900-\u097f\u0980-\u09ff\u0a00-\u0a7f\u0a80-\u0aff"
            r"\u0b00-\u0b7f\u0b80-\u0bff\u0c00-\u0c7f\u0c80-\u0cff"
            r"\u0d00-\u0d7f]", text):
        return None
    if text.islower() or text.isupper():
        text = text.title()
    if name_keys:
        wanted = text.casefold()
        allowed_name = {
            str(item).casefold()
            for item in config.get("allowed_name_derived_tags") or []
        }
        normalized = normalize_name(text)
        for key in name_keys:
            if not key:
                continue
            pattern = r"(?<![a-z0-9])" + re.escape(key) + r"(?![a-z0-9])"
            if re.search(pattern, normalized) and wanted not in allowed_name:
                return None
    return text


def apply_result(base_url: str, scene_id: str, source_title: str,
                 source_url: Optional[str], candidate: Candidate,
                 timeout: float) -> Dict[str, Any]:
    scenes, error, _ = scrape_scene_results(
        base_url, candidate.scraper.id, source_title, source_url, timeout,
        include_image=True)
    scene = choose_scene(
        scenes, candidate.result_index, candidate.result_url)
    if not scene:
        raise OrchestratorError(
            f"could not re-fetch winning result: {error or 'empty result'}")

    update: Dict[str, Any] = {"id": scene_id}
    for field in ("title", "code", "details", "date"):
        if scene.get(field):
            update[field] = scene[field]
    if scene.get("urls"):
        update["urls"] = scene["urls"]
    if scene.get("image"):
        update["cover_image"] = scene["image"]

    studio = scene.get("studio") or {}
    studio_name = str(studio.get("name") or "").strip()
    if studio_name:
        studio_id = resolve_entity(
            base_url, "Studio", studio_name, studio.get("url"), timeout)
        if studio_id:
            update["studio_id"] = studio_id

    performer_ids = []
    performer_names = []
    for performer in scene.get("performers") or []:
        name = str((performer or {}).get("name") or "").strip()
        if not name:
            continue
        performer_names.append(name)
        identifier = resolve_entity(
            base_url, "Performer", name, (performer or {}).get("url"), timeout)
        if identifier:
            performer_ids.append(identifier)
    if performer_ids:
        update["performer_ids"] = performer_ids

    tag_ids = []
    name_keys = {normalize_name(name) for name in performer_names}
    if studio_name:
        name_keys.add(normalize_name(studio_name))
    for tag in scene.get("tags") or []:
        name = normalize_tag(str((tag or {}).get("name") or ""))
        if not name or normalize_name(name) in name_keys:
            continue
        identifier = resolve_entity(base_url, "Tag", name, None, timeout)
        if identifier and identifier not in tag_ids:
            tag_ids.append(identifier)
    if tag_ids:
        update["tag_ids"] = tag_ids

    mutation = """
      mutation($input: SceneUpdateInput!) {
        sceneUpdate(input: $input) { id }
      }
    """
    result = graphql(base_url, mutation, {"input": update}, timeout=timeout)
    if result.get("errors") and update.get("cover_image"):
        messages = " ".join(
            str((error or {}).get("message") or "")
            for error in result["errors"])
        if "cover image" in messages.casefold():
            # Stash downloads the cover itself; a dead scraper image should
            # not fail the whole apply.  Retry with the metadata only.
            update.pop("cover_image", None)
            result = graphql(
                base_url, mutation, {"input": update}, timeout=timeout)
    if result.get("errors"):
        raise OrchestratorError(
            "sceneUpdate failed: " + json.dumps(result["errors"]))
    return {"scene": scene, "update": update, "result": result.get("data")}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def title_from_path(path: str) -> str:
    return clean_title(os.path.basename(path))


def run_tier(base_url: str, tier: str, candidates: Sequence[Candidate],
             title: str, url: Optional[str], timeout: float,
             concurrency: int, max_results: int = 5,
             url_only: bool = False,
             on_progress: Optional[Any] = None,
             deadline: Optional[float] = None) -> List[Scored]:
    if not candidates:
        return []
    workers = max(1, min(concurrency, len(candidates)))
    scored: List[Scored] = []
    progress_lock = threading.Lock()
    completed = [0]

    def report() -> None:
        if on_progress is None:
            return
        # Serialise the callbacks so a dig's queue update cannot interleave.
        with progress_lock:
            completed[0] += 1
            on_progress(completed[0], len(candidates))

    def run(candidate: Candidate) -> List[Scored]:
        try:
            label = candidate.scraper.id
            if (candidate.scraper.name
                    and candidate.scraper.name != candidate.scraper.id):
                label += f" ({candidate.scraper.name})"
            if candidate.scraper.id in UTILITY_SCRAPERS:
                log_start(
                    f"scraper skip: {label} tier={tier} utility scraper")
                return [Scored(
                    candidate, {}, 0.0, 0.0, ["utility scraper"], 0.0,
                    "skipped: utility scraper")]
            if candidate.scraper.id in UNSUPPORTED_SCRAPERS:
                log_start(
                    f"scraper skip: {label} tier={tier} "
                    "operation not supported earlier")
                return [Scored(
                    candidate, {}, 0.0, 0.0,
                    ["scraper operation not supported"], 0.0,
                    "skipped: scraper operation not supported")]
            # Never hand a scene URL to a scraper that did not match it.  A
            # candidate carries the URL that matched it; title-tier candidates
            # get the scene URL only when it belongs to that scraper.
            target_url = candidate.url
            if (not target_url and url
                    and url_matches(url, [candidate.scraper])):
                target_url = url
            if target_url:
                if "URL" not in candidate.scraper.supported:
                    log_start(
                        f"scraper skip: {label} tier={tier} "
                        "no URL support")
                    return [Scored(
                        candidate, {}, 0.0, 0.0,
                        ["scraper cannot scrape a URL"], 0.0,
                        "skipped: scraper cannot scrape a URL")]
            elif not supports_title(candidate.scraper):
                log_start(
                    f"scraper skip: {label} tier={tier} "
                    "no title/fragment support")
                return [Scored(
                    candidate, {}, 0.0, 0.0,
                    ["scraper cannot search by title"], 0.0,
                    "skipped: scraper cannot search by title")]
            call_timeout = timeout
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0.5:
                    log_start(
                        f"scraper skip: {label} tier={tier} "
                        "preview deadline reached")
                    return [Scored(
                        candidate, {}, 0.0, 0.0,
                        ["preview deadline reached"], 0.0,
                        "skipped: preview deadline reached")]
                call_timeout = max(1.0, min(timeout, remaining))
            source = f"url={target_url}" if target_url else f"title={title!r}"
            # NAME-only scrapers need a query search; FRAGMENT/URL scrapers use
            # scene_input (see scrape_scene_results).
            supported = set(candidate.scraper.supported)
            title_query = bool(
                not target_url and title
                and "NAME" in supported and "FRAGMENT" not in supported)
            log_start(f"scraper start: {label} tier={tier} {source}")
            scenes, error, seconds = scrape_scene_results(
                base_url, candidate.scraper.id,
                "" if url_only else title, target_url, call_timeout,
                title_query=title_query)
            if (not scenes and error
                    and re.search(r"operation not supported|not supported",
                                  error, re.I)):
                mark_unsupported(candidate.scraper.id)
            if not scenes:
                log_start(
                    f"scraper result: {label} tier={tier} results=0 "
                    f"seconds={seconds:.2f} error={error[:160] or 'none'}")
                return [Scored(candidate, {}, 0.0, 0.0, [], seconds, error)]
            output = []
            for index, scene in enumerate(scenes[:max(1, max_results)]):
                result_url = (scene.get("urls") or [None])[0]
                result = Candidate(
                    candidate.scraper, candidate.tier, candidate.reason,
                    url=candidate.url, result_index=index,
                    result_url=str(result_url) if result_url else None)
                score, title_value, reasons = score_scene(
                    title, target_url, scene, url_matched=bool(candidate.url))
                output.append(Scored(
                    result, scene, score, title_value, reasons, seconds,
                    metadata=scene_completeness(scene)))
            best = max(output, key=lambda value: (value.score, value.metadata))
            best_title = str((best.scene or {}).get("title") or "")[:80]
            log_start(
                f"scraper result: {label} tier={tier} "
                f"results={len(output)}/{len(scenes)} "
                f"best={best.score:.3f} seconds={seconds:.2f} "
                f"title={best_title!r}")
            return output
        finally:
            report()

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for group in pool.map(run, candidates):
            scored.extend(group)
    # Rank by score, then by metadata richness, then prefer the faster
    # scraper. Richer results must not lose to sparser ones on a tie.
    scored.sort(
        key=lambda item: (item.score, item.metadata, -item.seconds),
        reverse=True)
    return scored


def print_result(item: Scored, verbose: bool = False) -> None:
    scene = item.scene
    title = scene.get("title") or "-"
    print(f"  {item.score:5.3f}  {item.candidate.scraper.id:24} "
          f"{item.seconds:6.2f}s  {title[:90]}")
    if verbose:
        print(f"         reason: {item.candidate.reason}")
        for reason in item.reasons:
            print(f"         score:  {reason}")
        if item.error:
            print(f"         error:  {item.error[:160]}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--file", help="Media filename to scrape")
    source.add_argument("--title", help="Scene title to search")
    source.add_argument("--url", help="Scene URL to scrape")
    parser.add_argument("--scene-id", help="Stash scene id for --apply")
    parser.add_argument("--apply", action="store_true",
                        help="Apply the winning result to --scene-id")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--url-endpoint", default=DEFAULT_URL)
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--concurrency", type=int, default=None)
    parser.add_argument("--min-score", type=float, default=None)
    parser.add_argument("--no-fallback", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if not any((args.file, args.title, args.url)):
        parser.error("one of --file, --title or --url is required")
    if args.apply and not args.scene_id:
        parser.error("--apply requires --scene-id")

    try:
        config = load_config(Path(args.config))
        orchestrator = config.get("orchestrator") or {}
        timeout = args.timeout or float(orchestrator.get("timeout_seconds", 45))
        concurrency = args.concurrency or int(
            orchestrator.get("concurrency", 6))
        min_score = args.min_score if args.min_score is not None else float(
            orchestrator.get("min_score", 0.58))

        scrapers = list_scrapers(args.url_endpoint)
        title = args.title or (title_from_path(args.file) if args.file else "")
        filename = os.path.basename(args.file) if args.file else title
        url = args.url
        if not title and url:
            title = clean_title(url.rstrip("/").rsplit("/", 1)[-1])

        tiers = build_tiers(filename, url, scrapers, config)
        if args.no_fallback:
            tiers = [tier for tier in tiers if tier[0] != "fallback"]
        if not tiers:
            raise OrchestratorError("no candidate scrapers")

        if not args.json:
            print(f"Source title: {title}")
            if url:
                print(f"Source URL:   {url}")
            print()

        best: Optional[Scored] = None
        all_scored: List[Scored] = []
        for tier_name, candidates in tiers:
            if not args.json:
                print(f"Tier: {tier_name} ({len(candidates)} scraper(s))")
            scored = run_tier(args.url_endpoint, tier_name, candidates, title,
                              url, timeout, concurrency)
            all_scored.extend(scored)
            for item in scored[:5] if not args.json else []:
                print_result(item, verbose=args.verbose)
            if scored:
                tier_best = scored[0]
                if best is None or (
                        tier_best.score, tier_best.metadata
                ) > (best.score, best.metadata):
                    best = tier_best
                if tier_best.score >= min_score:
                    break
            if not args.json:
                print()

        if best is None:
            raise OrchestratorError("no scraper returned a usable result")
        if not args.json:
            print(
                f"Best: {best.candidate.scraper.id} "
                f"score={best.score:.3f}  {best.scene.get('title')}")
        if best.score < min_score:
            print(
                f"Best score {best.score:.3f} is below min_score {min_score:.3f}",
                file=sys.stderr)
            if not args.apply:
                if args.json:
                    print(json.dumps({
                        "best": best.candidate.scraper.id,
                        "score": best.score,
                        "scene": best.scene,
                        "applied": False,
                    }, ensure_ascii=False, indent=2))
                return 2

        if args.apply:
            applied = apply_result(
                args.url_endpoint, args.scene_id, title, url, best.candidate,
                timeout)
            if args.json:
                print(json.dumps({
                    "best": best.candidate.scraper.id,
                    "score": best.score,
                    "scene": best.scene,
                    "applied": True,
                    "update": applied["update"],
                }, ensure_ascii=False, indent=2))
            else:
                print(f"Applied to scene {args.scene_id}.")
            return 0

        if args.json:
            print(json.dumps({
                "best": best.candidate.scraper.id,
                "score": best.score,
                "scene": best.scene,
                "candidates": [
                    {
                        "scraper": item.candidate.scraper.id,
                        "tier": item.candidate.tier,
                        "score": item.score,
                        "seconds": round(item.seconds, 3),
                        "error": item.error,
                        "title": item.scene.get("title"),
                        "urls": item.scene.get("urls"),
                    }
                    for item in all_scored
                ],
                "applied": False,
            }, ensure_ascii=False, indent=2))
        return 0
    except OrchestratorError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
