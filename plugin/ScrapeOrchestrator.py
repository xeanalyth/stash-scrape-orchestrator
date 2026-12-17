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
import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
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
DELETED_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_DELETED", HERE / "deleted.json"))
SCENE_OVERRIDES_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_OVERRIDES", HERE / "scene-overrides.json"))
QUEUE_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_QUEUE", HERE / "queue.json"))
QUEUE_WORKER_LOCK_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_QUEUE_LOCK", HERE / "queue-worker.lock"))
SCRAPE_QUEUE_WORKER_LOCK_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_SCRAPE_QUEUE_LOCK", HERE / "queue-scraper.lock"))
QUEUE_MUTEX_PATH = QUEUE_PATH.with_name(QUEUE_PATH.name + ".mutex")
HISTORY_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_HISTORY", HERE / "apply-history.jsonl"))
IMAGE_CACHE_DIR = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_IMAGES", HERE / "image-cache"))
IMAGE_CACHE_MAX_FILES = 400
IMAGE_CACHE_MAX_BYTES = 8 * 1024 * 1024
IMAGE_CACHE_LIMIT = 8
IMAGE_DOWNLOAD_TIMEOUT = 10.0
_CONFIG_WARNED = False

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None

_WRITE_LOCKS: Dict[str, threading.Lock] = {}
_WRITE_LOCKS_GUARD = threading.Lock()
# One lock handle per queue lane ("apply" and "scrape"), held for the lifetime
# of that lane's worker process.
_QUEUE_WORKER_LOCKS: Dict[str, Any] = {}

# The queue runs as two independent workers so a long scrape phase cannot
# hold up a queued apply (and vice versa):
#   apply  -> apply jobs (writes back to Stash)
#   scrape -> deepen and scan jobs (scraper traffic only)
QUEUE_LANES = ("apply", "scrape")
QUEUE_LANE_PID_FIELDS = {"apply": "pid", "scrape": "scrape_pid"}
QUEUE_LANE_LOG_NAMES = {
    "apply": "queue-worker.log",
    "scrape": "queue-scraper.log",
}
QUEUE_LANE_LOG_ENV = {
    "apply": "SCRAPE_ORCHESTRATOR_APPLY_LOG",
    "scrape": "SCRAPE_ORCHESTRATOR_SCRAPE_LOG",
}
# How far each lane's worker log has been replayed into Stash's log stream.
WORKER_LOG_OFFSETS_PATH = Path(os.environ.get(
    "SCRAPE_ORCHESTRATOR_WORKER_LOG_OFFSETS",
    HERE / "worker-log-offsets.json"))
# Bounds one replay so a long-idle worker log cannot burst into Stash's log.
WORKER_LOG_MAX_BYTES = 64 * 1024
WORKER_LOG_MAX_LINES = 200
# A job still marked "applying" after this long is treated as stuck so the UI
# can offer to restart that lane's worker.
QUEUE_STUCK_SECONDS = 300
# A worker exits after this many seconds with an empty queue. The plugin then
# relaunches it when new work arrives (see ensure_queue_runners).
QUEUE_IDLE_EXIT_SECONDS = 120
# How often an idle worker checks for newly queued work before giving up.
QUEUE_IDLE_POLL_SECONDS = 3
# Do not respawn a lane faster than this; a freshly spawned child needs a
# moment to take the lane lock and record its pid.
QUEUE_AUTO_START_SECONDS = 10

# Stash's Metadata Providers -> Scrapers page installs scrapers through package
# sources. The Settings page offers to add this source and install the whole
# xscrape collection when it is missing.
XSCRAPE_PACKAGE_SOURCE = {
    "name": "XScrape",
    "url": "https://xeanalyth.github.io/xscrape/index.yml",
    "local_path": "xscrape",
}


def queue_job_lane(job_type: Any) -> str:
    """Return the lane that owns a job type."""
    return "apply" if str(job_type or "") == "apply" else "scrape"


def _normalize_lane(lane: Any) -> str:
    lane = str(lane or "apply")
    return lane if lane in QUEUE_LANES else "apply"


def queue_lane_lock_path(lane: str) -> Path:
    """Lock file for one lane (read at call time so tests can override)."""
    return (SCRAPE_QUEUE_WORKER_LOCK_PATH if _normalize_lane(lane) == "scrape"
            else QUEUE_WORKER_LOCK_PATH)


def queue_lane_log_path(lane: str) -> Path:
    """Log file for one lane (read at call time so tests can override)."""
    lane = _normalize_lane(lane)
    override = os.environ.get(QUEUE_LANE_LOG_ENV[lane])
    return Path(override) if override else HERE / QUEUE_LANE_LOG_NAMES[lane]


@contextmanager
def _path_transaction(mutex_path: Path):
    """Exclusive cross-process mutex for a read-modify-write transaction."""
    mutex_path = Path(mutex_path)
    with _WRITE_LOCKS_GUARD:
        thread_lock = _WRITE_LOCKS.setdefault(str(mutex_path), threading.Lock())
    with thread_lock:
        handle = None
        if fcntl is not None:
            try:
                handle = open(mutex_path, "a+")
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            except OSError:
                if handle is not None:
                    handle.close()
                handle = None
        try:
            yield
        finally:
            if handle is not None:
                if fcntl is not None:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                handle.close()


@contextmanager
def queue_transaction():
    """Serialize a read-modify-write of ``queue.json`` across processes.

    The two queue workers and the UI's plugin operations all update the same
    file.  ``atomic_json_write`` keeps the file itself intact, but a plain
    load/save pair can still lose the other writer's status update, so hold a
    dedicated mutex for the whole transaction.
    """
    with _path_transaction(QUEUE_MUTEX_PATH):
        yield


@contextmanager
def scan_state_transaction():
    """Serialize the merge-and-write in ``save_scan_state``.

    The scan task, the scrape worker and the apply worker can all save the
    same state file.  Merging the on-disk copy only prevents lost items when
    the load and the write cannot interleave with another writer.
    """
    with _path_transaction(SCAN_STATE_PATH.with_name(
            SCAN_STATE_PATH.name + ".mutex")):
        yield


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


def _load_worker_log_offsets() -> Dict[str, Any]:
    try:
        data = json.loads(WORKER_LOG_OFFSETS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _emit_worker_log_line(lane: str, text: str) -> int:
    """Re-emit one stored worker line on this process's stderr.

    Stash logs plugin stderr with its ``[Plugin / ...]`` prefix, so a line
    replayed here lands in the container log exactly like the operation's own
    output.  The stored line already carries the worker's
    ``[ScrapeOrchestrator]`` prefix; tag it with the lane so the two workers
    stay distinguishable.
    """
    message = text.replace("\x00", "")
    prefix = "[ScrapeOrchestrator] "
    if message.startswith(prefix):
        message = message[len(prefix):]
    # Stash parses level markers on the live plugin pipe, not here.  Never
    # replay progress: it would overwrite the current operation's progress.
    if message[:1] == "\x01" and len(message) >= 3 and message[2] == "\x02":
        if message[1] == "p":
            return 0
        message = message[3:]
    message = message.strip()
    if not message:
        return 0
    sys.stderr.write(f"[ScrapeOrchestrator] queue {lane}: {message}\n")
    sys.stderr.flush()
    return 1


def forward_worker_logs() -> int:
    """Replay new detached-worker log lines into Stash's log stream.

    The workers outlive the plugin process that spawned them, and Stash stops
    reading a plugin's stderr when that process exits, so a worker's output
    only reaches its lane log file.  Each plugin operation (the UI polls
    ``scan_status`` every two seconds) calls this to emit whatever the workers
    appended since the last call.  Offsets persist so lines are not repeated.

    Returns the number of lines forwarded.
    """
    forwarded = 0
    mutex = WORKER_LOG_OFFSETS_PATH.with_name(
        WORKER_LOG_OFFSETS_PATH.name + ".mutex")
    with _path_transaction(mutex):
        offsets = dict(_load_worker_log_offsets())
        changed = False
        for lane in QUEUE_LANES:
            path = queue_lane_log_path(lane)
            try:
                size = path.stat().st_size
            except OSError:
                # The lane has not spawned a log yet.  Record 0 so the first
                # lines are replayed when it appears, rather than skipped.
                if lane not in offsets:
                    offsets[lane] = 0
                    changed = True
                continue
            if lane not in offsets:
                # First observation: start at the end so existing history is
                # not replayed from the beginning.
                offsets[lane] = size
                changed = True
                continue
            try:
                offset = max(0, int(offsets[lane]))
            except (TypeError, ValueError):
                offset = 0
            if offset > size:
                # The log was truncated or rotated; read it from the start.
                offset = 0
            if offset >= size:
                if offsets[lane] != offset:
                    offsets[lane] = offset
                    changed = True
                continue
            try:
                with path.open("rb") as handle:
                    handle.seek(offset)
                    chunk = handle.read(WORKER_LOG_MAX_BYTES)
            except OSError:
                continue
            # Only consume complete lines; a partial tail waits for the next
            # call, when the writer has finished it.  A line longer than the
            # read cap is emitted in pieces rather than stalling forever.
            end = chunk.rfind(b"\n")
            if end < 0:
                if len(chunk) < WORKER_LOG_MAX_BYTES:
                    continue
                end = len(chunk) - 1
            chunk = chunk[:end + 1]
            lines = chunk.splitlines(keepends=True)[:WORKER_LOG_MAX_LINES]
            consumed = sum(len(line) for line in lines)
            for line in lines:
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                forwarded += _emit_worker_log_line(lane, text)
            offsets[lane] = offset + consumed
            changed = True
        if changed:
            try:
                atomic_json_write(WORKER_LOG_OFFSETS_PATH, offsets)
            except OSError as exc:
                # Never fail the operation because log bookkeeping failed.
                log(f"could not save worker log offsets: {exc}")
    return forwarded


# Synthetic source used when a pasted URL has no matching Stash scraper.
GENERIC_SCRAPER = core.Scraper("generic-url", "Generic URL", [], ["URL"])


class GracefulStop(Exception):
    """Raised on SIGTERM so the plugin can exit with valid JSON."""


def _sigterm_handler(signum, frame):
    raise GracefulStop()


# Set by SIGUSR1 in a queue worker.  Unlike SIGTERM it never interrupts the
# job in flight: the worker finishes it, stops claiming new jobs and exits.
_drain_requested = False


def _sigusr1_handler(signum, frame):
    global _drain_requested
    _drain_requested = True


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
    """Merge and save the scan state under a cross-process lock."""
    with scan_state_transaction():
        _save_scan_state_locked(state)


def _save_scan_state_locked(state: Dict[str, Any]) -> None:
    state.setdefault("schema_version", 2)
    disk = load_scan_state()
    # ``applied.json`` is the single source of truth for applied scene ids.
    # Long-running scan/dig tasks hold their own state snapshot for minutes;
    # merging the in-memory (or on-disk) ``applied`` list back in resurrects
    # scenes the reviewer already returned to review.
    if APPLIED_PATH.exists():
        state["applied"] = sorted(load_applied_ids())
    else:
        merged = {str(value) for value in state.get("applied") or []}
        merged |= {str(value) for value in disk.get("applied") or []}
        for scene_id, item in (disk.get("items") or {}).items():
            if isinstance(item, dict) and item.get("status") == "applied":
                merged.add(str(scene_id))
        if merged:
            state["applied"] = sorted(merged)
            save_applied_ids(merged)
    if "stop_requested" not in state and disk.get("stop_requested"):
        state["stop_requested"] = True
    # A scan process keeps its state in memory for a long time; queue workers
    # and review actions write the same file meanwhile.  Merge back anything
    # another writer added so a stale in-memory copy cannot drop scanned items
    # or the final scan status.  Applied/ignored/deleted statuses are overlaid
    # from their own files, so keeping an extra item here cannot make it
    # reappear in the review list.
    items = dict(state.get("items") or {})

    def preview_rev(entry: Any) -> str:
        preview = entry.get("preview") if isinstance(entry, dict) else None
        return str(preview.get("rev") or "") if isinstance(preview, dict) else ""

    for scene_id, item in (disk.get("items") or {}).items():
        current = items.get(scene_id)
        if scene_id not in items:
            items[scene_id] = item
        elif (not (current or {}).get("preview")
              and isinstance(item, dict) and item.get("preview")):
            items[scene_id] = item
        elif (preview_rev(item) and preview_rev(current)
              and preview_rev(item) > preview_rev(current)):
            # The on-disk snapshot is newer than this task's in-memory copy
            # (for example the item was returned to review while a scan or dig
            # was running). Keep the newer review data.
            items[scene_id] = item
    if items or "items" in state:
        state["items"] = items
    order = list(state.get("order") or [])
    seen_order = {str(value) for value in order}
    for scene_id in disk.get("order") or []:
        if str(scene_id) not in seen_order:
            order.append(scene_id)
            seen_order.add(str(scene_id))
    if order:
        state["order"] = order
    state_started = str(state.get("started_at") or "")
    disk_started = str(disk.get("started_at") or "")
    if disk_started and (not state_started or disk_started > state_started):
        # This writer loaded an older scan run.  Keep its item/review changes
        # but never let it revert the run metadata (status, progress, pid) of
        # the newer scan that has since started.
        for key in ("status", "pid", "stop_requested", "stop_requested_at",
                    "scope", "folder", "total", "scanned", "started_at",
                    "finished_at", "last_args", "created_at"):
            if key in disk:
                state[key] = disk[key]
    same_run = bool(state_started and state_started == disk_started)
    if same_run:
        try:
            state["scanned"] = max(
                int(state.get("scanned") or 0), int(disk.get("scanned") or 0))
        except (TypeError, ValueError):
            pass
        disk_status = disk.get("status")
        if disk_status == "done" and state.get("status") != "done":
            state["status"] = "done"
            state["finished_at"] = disk.get("finished_at") or state.get(
                "finished_at")
        elif (disk_status in ("stopped", "error")
              and state.get("status") in ("running", "stopping")):
            state["status"] = disk_status
            state["finished_at"] = disk.get("finished_at") or state.get(
                "finished_at")
            state["pid"] = disk.get("pid")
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


def load_deleted_ids() -> set:
    """Scene ids destroyed through the delete action.

    Kept separately so a scan task rewriting scan-state.json (or marking the
    item ignored) cannot make a deleted scene reappear in the review list.
    """
    try:
        with DELETED_PATH.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return set()
    if isinstance(data, dict):
        data = data.get("deleted") or []
    return {str(value) for value in data or []}


def save_deleted_ids(ids: set) -> None:
    atomic_json_write(DELETED_PATH, sorted(ids))


def load_scene_overrides() -> Dict[str, Any]:
    """Per-scene overrides that must survive a running scan rewriting state.

    ``clear_current`` stores the cleared scene here so navigating back to the
    item does not resurrect the metadata the scan still has in memory.
    """
    try:
        with SCENE_OVERRIDES_PATH.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_scene_overrides(data: Dict[str, Any]) -> None:
    atomic_json_write(SCENE_OVERRIDES_PATH, data)


def set_scene_override(scene_id: str, scene: Dict[str, Any],
                       thumbnail: str = "",
                       thumbnail_started: float = 0.0,
                       thumbnail_pending: bool = False) -> None:
    data = load_scene_overrides()
    data[str(scene_id)] = {
        "scene": scene,
        "thumbnail": thumbnail,
        "thumbnail_generated_at": float(thumbnail_started or 0.0),
        "thumbnail_pending": bool(thumbnail_pending),
        "cleared_at": _now(),
    }
    save_scene_overrides(data)


def clear_scene_override(scene_id: str) -> None:
    scene_id = str(scene_id or "")
    data = load_scene_overrides()
    if scene_id in data:
        data.pop(scene_id, None)
        save_scene_overrides(data)


def applied_scene_ids(state: Dict[str, Any]) -> set:
    """Scene ids already applied, preserving results across later scans.

    ``applied.json`` wins: a running scan keeps its own copy of the state, so
    the ``applied`` list inside scan-state.json can be stale and must never
    override a return-to-review that only updated the file.
    """
    if APPLIED_PATH.exists():
        return load_applied_ids()
    ids = {str(value) for value in state.get("applied") or []}
    disk = load_scan_state()
    ids |= {str(value) for value in disk.get("applied") or []}
    for scene_id, item in (disk.get("items") or {}).items():
        if isinstance(item, dict) and item.get("status") == "applied":
            ids.add(str(scene_id))
    return ids


def mark_scene_status(scene_id: str, status: str, kept: bool = False) -> None:
    """Persist a review status and remember applied scenes for future scans."""
    if not scene_id:
        return
    state = load_scan_state()
    if not state:
        return
    item = (state.get("items") or {}).get(scene_id)
    if item:
        item["status"] = status
        if status == "ignored":
            item["ignored_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        elif status == "pending":
            item.pop("ignored_at", None)
        if status == "applied":
            if kept:
                item["kept"] = True
                item["kept_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            else:
                item.pop("kept", None)
                item.pop("kept_at", None)
        elif status == "pending":
            item.pop("kept", None)
            item.pop("kept_at", None)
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
        # A returned item starts its scrape phases over: the next phase is
        # phase 1, not wherever the previous apply left off.
        preview = item.get("preview") if isinstance(item, dict) else None
        if isinstance(preview, dict):
            preview.pop("tried_scrapers", None)
            preview.pop("attempted_scrapers", None)
            for key in ("can_dig", "dig_phase", "dig_phases",
                        "dig_phase_name"):
                preview.pop(key, None)
            # A new revision makes the reset win over any stale scan/dig
            # snapshot that is saved after this, and invalidates field
            # selections queued from the pre-return preview.
            preview["rev"] = preview_revision()
    save_scan_state(state)


def pid_alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return True


def scan_task_running() -> bool:
    """True while the scan's First Scrape pass is still running.

    The queue worker waits for this to finish before it takes queued apply and
    dig jobs, so every scene gets its first scrape before anything actioned in
    the review gets processed.  A scan whose process died counts as finished
    (``scan_status`` performs the same self-heal).
    """
    state = load_scan_state()
    return (state.get("status") in ("running", "stopping")
            and pid_alive(state.get("pid")))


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
            log(f"scraper {value!r}: ignoring non-URL input {url!r}")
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


def scene_path(scene: Dict[str, Any]) -> str:
    files = scene.get("files") or []
    if files and isinstance(files[0], dict) and files[0].get("path"):
        return str(files[0]["path"])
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
        "path": scene_path(scene),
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
            "metadata": round(core.scene_completeness(scene), 3),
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


def studio_meta(base_url: str, name: str, apply_config: Dict[str, Any],
                timeout: float, cache: Optional[Dict[tuple, Any]] = None,
                index: Optional[Dict[str, Any]] = None,
                ) -> Dict[str, Any]:
    """Resolve a studio name through priority aliases, bans and Stash.

    Returns the same shape the review UI uses for candidates, so the editable
    studio field can show MATCH or WILL CREATE while the reviewer types.
    """
    raw = " ".join(str(name or "").split())
    if not raw:
        return {}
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
    canonical = studio_aliases.get(raw.casefold(), raw)
    is_banned = canonical.casefold() in banned
    matched = None
    if not is_banned:
        if cache is None:
            matched = (core.find_one(base_url, "Studio", canonical, timeout)
                       if index is None else
                       core.find_one(base_url, "Studio", canonical, timeout,
                                     index=index))
        else:
            key = ("Studio", core.name_key(canonical))
            if key not in cache:
                cache[key] = (core.find_one(
                    base_url, "Studio", canonical, timeout)
                    if index is None else
                    core.find_one(base_url, "Studio", canonical, timeout,
                                  index=index))
            matched = cache[key]
    return {
        "name": raw,
        "canonical": canonical,
        "matched_name": (matched or {}).get("name") or canonical,
        "id": str((matched or {}).get("id") or "") or None,
        "exists": bool(matched),
        "will_create": bool(not matched and not is_banned),
        "banned": is_banned,
    }


def studio_check(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Live Stash lookup for the studio text field in the review UI."""
    base_url = stash_graphql_url(connection)
    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    meta = studio_meta(base_url, str(args.get("name") or ""),
                       config.get("apply") or {}, timeout)
    return meta or {
        "name": "", "canonical": "", "matched_name": "", "id": None,
        "exists": False, "will_create": False, "banned": False,
    }


def tag_check(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Live Stash lookup for a manually entered tag name."""
    base_url = stash_graphql_url(connection)
    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    # Apply normalises manual tags this way before resolving them, so the
    # check must use the same name or it would report a different match.
    name = " ".join(str(args.get("name") or "").replace("-", " ").split())
    if not name:
        return {
            "name": "", "matched_name": "", "id": None,
            "exists": False, "will_create": False,
        }
    matched = core.find_one(base_url, "Tag", name, timeout)
    return {
        "name": name,
        "matched_name": str((matched or {}).get("name") or name),
        "id": str((matched or {}).get("id") or "") or None,
        "exists": bool(matched),
        "will_create": not bool(matched),
    }


def annotate_candidate(base_url: str, candidate: Dict[str, Any],
                       apply_config: Dict[str, Any], timeout: float,
                       cache: Dict[tuple, Any],
                       index: Optional[Dict[str, Any]] = None) -> None:
    """Attach studio/people match/create information during the scan."""
    def find(entity: str, value: str):
        key = (entity, core.name_key(value))
        if key not in cache:
            cache[key] = (core.find_one(base_url, entity, value, timeout)
                          if index is None else
                          core.find_one(base_url, entity, value, timeout,
                                        index=index))
        return cache[key]

    studio = candidate.get("studio") or {}
    raw_studio = str(studio.get("name") or "").strip()
    if raw_studio:
        candidate["studio_match"] = studio_meta(
            base_url, raw_studio, apply_config, timeout, cache, index)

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
    seen_tags = set()
    seen_matched = set()
    name_keys = {core.name_key(person["name"]) for person in people}
    studio_match = candidate.get("studio_match") or {}
    if studio_match.get("matched_name"):
        name_keys.add(core.name_key(studio_match["matched_name"]))
    for tag in candidate.get("tags") or []:
        raw_name = str((tag or {}).get("name") or "")
        name = core.normalize_tag(raw_name, apply_config, name_keys)
        if not name:
            continue
        tag_key = core.name_key(name)
        if tag_key in seen_tags:
            continue
        seen_tags.add(tag_key)
        matched = find("Tag", name)
        matched_name = (matched or {}).get("name") or name
        matched_id = str((matched or {}).get("id") or "") or None
        # Different scraper spellings can resolve to the same Stash tag
        # ("Babe" -> "Babes", "Group"/"GroupSex" -> "Group Sex"). Show the
        # canonical tag once instead of repeating it in the preview.
        canonical_key = matched_id or core.name_key(matched_name)
        if canonical_key in seen_matched:
            continue
        seen_matched.add(canonical_key)
        tag_matches.append({
            "name": raw_name,
            "matched_name": matched_name,
            "id": matched_id,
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
                  config: Dict[str, Any], args: Dict[str, Any],
                  progress: Optional[Any] = None) -> Dict[str, Any]:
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
        keep_prefixes = core.keep_url_prefixes(config)
        public_urls = [
            value for value in urls
            if not core.is_kept_url(value, keep_prefixes)]
        # Never use a Jellyfin/local/kept URL as the scrape source.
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
    deepen = bool(args.get("deepen") or args.get("deep_scan"))
    fallback_only = bool(args.get("fallback_only"))
    # A first pass is exactly one phase: source/filename matches, search hints
    # and the primary lookup sites.  It never falls through to secondary,
    # xscrape or fallback on its own; the reviewer presses Next Scrape Phase
    # to run the next phase explicitly.  Explicit deep scans (deep_scan/deepen)
    # keep their old all-tier behaviour.
    first_pass = not deepen
    first_pass_tiers = {"source", "search hints", "primary"}
    tiers = core.build_tiers(
        filename, url, scrapers, config, urls=urls, url_only=url_only,
        include_fallback=deepen, fallback_only=fallback_only)
    skip_scrapers = {
        str(value) for value in args.get("skip_scrapers") or [] if value
    }
    planned = sum(
        len(candidates) for name, candidates in tiers
        if not first_pass or name in first_pass_tiers)
    budget = core.preview_budget(planned, config)
    deadline = time.monotonic() + budget
    log(f"preview budget scene={scene_id} scrapers={planned} "
        f"seconds={budget:.0f}")
    best: Optional[core.Scored] = None
    all_scored: List[core.Scored] = []
    attempted = set()
    stopped_tier = None
    for tier_name, candidates in tiers:
        if first_pass and tier_name not in first_pass_tiers:
            # Phase 1 is done.  Lower phases wait for an explicit Scrape
            # Further instead of advancing automatically.
            break
        if time.monotonic() >= deadline:
            log(f"preview deadline reached scene={scene_id} "
                f"tier={tier_name} before start")
            break
        candidates = [
            candidate for candidate in candidates
            if candidate.scraper.id not in skip_scrapers
        ]
        if not candidates:
            continue
        attempted.update(candidate.scraper.id for candidate in candidates)
        log(f"preview scene={scene_id} tier={tier_name} "
            f"scrapers={len(candidates)} deepen={deepen}")

        def tier_progress(done: int, total: int,
                          name: str = tier_name) -> None:
            if progress is not None:
                progress(name, done, total)

        tier_progress(0, len(candidates))
        scored = core.run_tier(
            base_url, tier_name, candidates, title, url, timeout, concurrency,
            max_results=max_results, url_only=url_only,
            on_progress=tier_progress, deadline=deadline)
        all_scored.extend(scored)
        if scored:
            tier_best = scored[0]
            if best is None or (
                    tier_best.score, tier_best.metadata
            ) > (best.score, best.metadata):
                best = tier_best
            # A first pass always runs the whole phase, even after a good
            # result. It never decides on its own to move on to phase 2; the
            # reviewer presses Next Scrape Phase instead.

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
    # One full name/alias list per entity type for the whole scan; resolving
    # hundreds of candidate tags otherwise costs a GraphQL round trip each.
    entity_index: Dict[str, Any] = {}
    provisional = []
    sort_total = min(
        sum(1 for scored in all_scored if scored.scene), max_candidates)
    if sort_total and progress is not None:
        # Name the annotation tail in the queue row; without this the scraper
        # counter sits at "Item N/N" while tags resolve, which looks hung.
        progress("sorting", 0, sort_total)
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
        annotate_candidate(base_url, candidate, apply_config, timeout,
                           match_cache, entity_index)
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
        if progress is not None:
            progress("sorting", len(provisional), sort_total)
        if len(provisional) >= max_candidates:
            break
    provisional.sort(
        key=lambda value: (
            float(value.get("score") or 0),
            float(value.get("metadata") or 0)),
        reverse=True)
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
    dig_status = core.dig_phase_status(scrapers, config, attempted)
    return {
        "rev": preview_revision(),
        "scene": compact_scene(current),
        "source_title": title,
        "source_url": url,
        "min_score": min_score,
        **dig_status,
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
    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    current = get_scene(base_url, scene_id, timeout)
    result = preview_scene(base_url, current, config, args)
    result["apply_history"] = read_apply_history(scene_id, 10)
    return result


def add_scene_url(base_url: str, scene_id: str, url: str,
                  timeout: float) -> Dict[str, Any]:
    """Make a user-supplied source URL the scene's external URL."""
    existing = scene_existing(base_url, scene_id, timeout)["urls"]
    # Keep local/configured links; replace other external URLs with this one.
    keep_prefixes = core.keep_url_prefixes(load_config())
    keep = [value for value in existing
            if core.is_kept_url(value, keep_prefixes)]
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

    The normal scan stops at the end of the first phase. Scraping further
    skips every scraper already attempted and runs the next automated phase,
    replacing the stored candidates with that pass's results.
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
    new_search = bool(search_title or search_url)
    if new_search:
        # A query/URL typed by the reviewer replaces the previous search.
        pass
    elif stored.get("search_active"):
        # Scraping further after a deep search continues that search through the
        # remaining phases instead of falling back to the filename.
        search_title = str(stored.get("search_title") or "").strip()
        search_url = str(stored.get("search_url") or "").strip()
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
    installed_scrapers = core.list_scrapers(base_url)
    installed = {scraper.id for scraper in installed_scrapers}

    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    current = get_scene(base_url, scene_id, timeout)
    deep_args = dict(args)
    deep_args["deepen"] = True
    phase_name = ""
    dig_phase_number = 0
    dig_phase_total = 0
    custom_tried = set()
    if custom_search:
        if search_title:
            # New searches and later scrape presses both advance one phase at a
            # time, exactly like Next Scrape Phase. A brand-new search restarts
            # at phase 1; a continuation resumes after the last phase.
            phase_tried = set() if new_search else tried
            phase_name, phase_scrapers = core.next_dig_phase(
                installed_scrapers, config, phase_tried)
            phase_status = core.dig_phase_status(
                installed_scrapers, config, phase_tried)
            dig_phase_number = int(phase_status.get("dig_phase") or 0)
            dig_phase_total = int(phase_status.get("dig_phases") or 0)
            if not phase_scrapers:
                out = dict(stored)
                out.update(core.dig_phase_status(
                    installed_scrapers, config, phase_tried))
                item["preview"] = out
                save_scan_state(state)
                return {
                    "scene_id": scene_id,
                    "added": [],
                    "candidates": len(stored.get("candidates") or []),
                    "tried": out.get("tried_scrapers") or [],
                    "exhausted": True,
                    "preview": out,
                }
            phase_ids = {scraper.id for scraper in phase_scrapers}
            custom_tried = phase_tried | phase_ids
            deep_args["skip_scrapers"] = sorted(installed - phase_ids)
            deep_args["ignore_existing_urls"] = True
            deep_args["prefer_filename"] = False
            deep_args["search_title"] = search_title
            deep_args["search_url"] = ""
            log(f"deep search scene={scene_id} title={search_title!r} "
                f"phase={phase_name} scrapers={len(phase_ids)}")
        else:
            deep_args["search_title"] = ""
            if search_url:
                deep_args["search_url"] = search_url
                if new_search and re.match(r"^https?://", search_url, re.I):
                    # A pasted URL is authoritative: record it on the scene
                    # and run only the scraper that understands that URL,
                    # with no title text.
                    deep_args["url_only"] = True
                    deep_args["prefer_filename"] = True
                    add_scene_url(base_url, scene_id, search_url, timeout)
                    current = get_scene(base_url, scene_id, timeout)
            # A URL search pinpoints the site, so it runs in one pass. The
            # phase sequence then restarts from phase 1 on the next dig.
            deep_args["skip_scrapers"] = []
            deep_args["ignore_existing_urls"] = True
            deep_args["prefer_filename"] = True
    else:
        # A generic dig advances one automated phase: secondary sites first
        # (when the scan stopped after a primary match), then the rest of the
        # xscrape collection, then every remaining installed scraper.
        phase_name, phase_scrapers = core.next_dig_phase(
            installed_scrapers, config, tried)
        phase_status = core.dig_phase_status(installed_scrapers, config, tried)
        dig_phase_number = int(phase_status.get("dig_phase") or 0)
        dig_phase_total = int(phase_status.get("dig_phases") or 0)
        if not phase_scrapers:
            out = dict(stored)
            out.update(core.dig_phase_status(installed_scrapers, config, tried))
            item["preview"] = out
            save_scan_state(state)
            return {
                "scene_id": scene_id,
                "added": [],
                "candidates": len(stored.get("candidates") or []),
                "tried": out.get("tried_scrapers") or [],
                "exhausted": True,
                "preview": out,
            }
        phase_ids = {scraper.id for scraper in phase_scrapers}
        deep_args["skip_scrapers"] = sorted(installed - phase_ids)
        log(f"deepen scene={scene_id} phase={phase_name} "
            f"scrapers={len(phase_ids)}")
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
    # Live progress for the Current Queue: "Scrape <phase>/<phases>" in the
    # action column, with the running scraper progress in the status column.
    # "sorting" reports the annotation/sorting tail after the scrapers finish.
    def report_dig_progress(tier: str, done: int, total: int) -> None:
        sorting = str(tier or "") == "sorting"
        update_queue_job(str(args.get("_job_key") or ""), {
            "dig_tier": str(tier or ""),
            "dig_stage": "sorting" if sorting else "scrape",
            "dig_done": int(done),
            "dig_total": int(total),
        })

    if str(args.get("_job_key") or ""):
        update_queue_job(str(args.get("_job_key")), {
            "dig_phase": dig_phase_number,
            "dig_phases": dig_phase_total,
            "dig_phase_name": phase_name,
        })

    fresh = preview_scene(
        base_url, current, config, deep_args,
        progress=(report_dig_progress
                  if str(args.get("_job_key") or "") else None))
    pass_id = str(args.get("_job_key") or f"pass-{int(time.time() * 1000)}")
    pass_kind = ("deep-url" if search_url
                 else "deep-search" if search_title else "dig")

    def pass_entry(candidate_count: int) -> Dict[str, Any]:
        return {
            "id": pass_id,
            "ts": _now(),
            "kind": pass_kind,
            "tier": phase_name,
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
            "replaced": True,
            "replaced_candidates": len(stored.get("candidates") or []),
        }

    if custom_search:
        candidates = fresh.get("candidates") or []
        if not search_title:
            attempted = {
                str(value)
                for value in fresh.get("attempted_scrapers") or []}
            custom_tried = attempted if new_search else tried | attempted
        out = dict(stored)
        out.update({
            "rev": fresh.get("rev") or preview_revision(),
            "candidates": candidates,
            "best_scraper": (candidates[0].get("scraper")
                             if candidates else None),
            "tried_scrapers": sorted(custom_tried),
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
            "search_active": bool(search_title),
        })
        out.update(core.dig_phase_status(
            installed_scrapers, config, custom_tried))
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
            "exhausted": not out.get("can_dig", True),
            "replaced": True,
            "search_title": search_title,
            "preview": out,
        }

    fresh_candidates = sorted(
        [candidate for candidate in fresh.get("candidates") or []
         if candidate.get("scraper")],
        key=lambda value: (
            float(value.get("score") or 0),
            float(value.get("metadata") or 0)),
        reverse=True)
    added = [str(candidate.get("scraper") or "")
             for candidate in fresh_candidates]
    new_tried = tried | {
        str(value) for value in fresh.get("attempted_scrapers") or []}
    out = dict(stored)
    out.update({
        "rev": fresh.get("rev") or preview_revision(),
        "candidates": fresh_candidates,
        "best_scraper": (fresh_candidates[0].get("scraper")
                         if fresh_candidates else None),
        "tried_scrapers": sorted(new_tried),
        "deepened": int(stored.get("deepened") or 0) + 1,
        "source_url": fresh.get("source_url") or stored.get("source_url"),
        "source_title": fresh.get("source_title") or stored.get("source_title"),
        # Scraping further is exploratory: applying a scraped result must merge
        # with the scene's current metadata instead of resetting it.
        "filename_only": False,
    })
    out.update(core.dig_phase_status(
        installed_scrapers, config, new_tried))
    entry = pass_entry(len(fresh_candidates))
    entry["replaced"] = True
    entry["replaced_candidates"] = len(stored.get("candidates") or [])
    append_history(out, entry)
    item["preview"] = out
    if item.get("status") in ("no_match", "error") and fresh_candidates:
        item["status"] = "pending"
    save_scan_state(state)
    log(
        f"deepen scene={scene_id} added={added} "
        f"tried={len(out['tried_scrapers'])} candidates={len(fresh_candidates)} "
        f"replaced={entry['replaced_candidates']}"
    )
    return {
        "scene_id": scene_id,
        "added": added,
        "candidates": len(fresh_candidates),
        "tried": out["tried_scrapers"],
        "exhausted": not out.get("can_dig", True),
        "replaced": True,
        "preview": out,
    }


def bulk_list(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Return scenes that the UI can review one at a time."""
    base_url = stash_graphql_url(connection)
    config = load_config()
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
          count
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
    totals: Dict[str, Any] = {"count": None}

    def fetch(page: int, per_page: int) -> List[Dict[str, Any]]:
        variables["page"] = page
        variables["per"] = per_page
        log("findScenes query: " + " ".join(query.split()))
        logged = dict(variables)
        ids = logged.get("ids")
        if ids:
            logged["ids"] = (
                f"{len(ids)} ids, first {ids[:10]}" if len(ids) > 10 else ids)
        log("findScenes variables: " + json.dumps(logged, sort_keys=True))
        result = core.graphql(base_url, query, variables, timeout=timeout)
        if result.get("errors"):
            raise core.OrchestratorError(
                "findScenes failed: " + json.dumps(result["errors"]))
        found = (result.get("data") or {}).get("findScenes") or {}
        if found.get("count") is not None:
            try:
                totals["count"] = int(found["count"])
            except (TypeError, ValueError):
                pass
        return found.get("scenes") or []

    scenes: List[Dict[str, Any]] = []
    if numeric_ids:
        # Explicit set (scan resume or a selected list): fetch every requested
        # scene, paging past Stash's 500-result cap, and restore the caller's
        # order. A resume must never silently drop the tail of the review.
        remaining = list(numeric_ids)
        by_id: Dict[str, Dict[str, Any]] = {}
        while remaining:
            wanted = {str(value) for value in remaining}
            variables["ids"] = remaining
            per_page = min(500, max(1, len(wanted)))
            page = 1
            try:
                while page <= 20:
                    page_scenes = fetch(page, per_page)
                    for scene in page_scenes:
                        if (isinstance(scene, dict)
                                and str(scene.get("id")) in wanted):
                            by_id[str(scene.get("id"))] = scene
                    if len(by_id) >= len(wanted) or len(page_scenes) < per_page:
                        break
                    page += 1
                break
            except core.OrchestratorError as exc:
                # Stash rejects the whole query when one id no longer exists
                # (for example a scene deleted after the previous scan). Drop
                # those ids and retry so a resume can still finish.
                missing = {
                    int(value) for value in
                    re.findall(r"scene with id (\d+) not found", str(exc))
                }
                missing &= set(remaining)
                if not missing:
                    raise
                log(f"findScenes: dropping missing scene ids {sorted(missing)}")
                remaining = [value for value in remaining
                             if value not in missing]
        scenes = [by_id[str(scene_id)] for scene_id in numeric_ids
                  if str(scene_id) in by_id]
        pool_size = len(scenes)
    else:
        scenes = fetch(1, pool_size)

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
    if not numeric_ids:
        items = items[:limit]
    log(f"findScenes result scenes={len(scenes)} items={len(items)} "
        f"scope={scope} folder={folder!r}")
    return {
        "items": items,
        "count": len(items),
        "requested": limit,
        "total": totals["count"] if not numeric_ids else None,
        "scope": scope,
        "folder": folder,
        "skip_existing_urls": skip_existing_urls,
    }


def folder_list(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """List Stash library folders (roots by default, children of one folder).

    ``args`` may carry ``path`` (open that folder) or ``parent_id`` (its
    children). With neither, the library roots are returned.
    """
    base_url = stash_graphql_url(connection)
    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    path = str(args.get("path") or "").strip()
    parent_id = str(args.get("parent_id") or "").strip()
    folder = None
    if path or parent_id:
        resolve_query = """
          query($ids: [ID!], $path: StringCriterionInput) {
            findFolders(
              ids: $ids,
              folder_filter: { path: $path },
              filter: { per_page: 1 }
            ) {
              folders {
                id
                path
                basename
                parent_folders { id path basename }
              }
            }
          }
        """
        variables: Dict[str, Any] = {"ids": None, "path": None}
        if parent_id:
            variables["ids"] = [parent_id]
        else:
            variables["path"] = {"value": path, "modifier": "EQUALS"}
        resolved = core.graphql(base_url, resolve_query, variables,
                                timeout=timeout)
        if resolved.get("errors"):
            raise core.OrchestratorError(
                "findFolders failed: " + json.dumps(resolved["errors"]))
        found = ((resolved.get("data") or {}).get("findFolders") or {})
        folders = found.get("folders") or []
        folder = folders[0] if folders else None
        if folder is None:
            raise core.OrchestratorError(f"folder not found: {path or parent_id}")
    list_query = """
      query($parent: HierarchicalMultiCriterionInput, $per: Int!) {
        findFolders(
          folder_filter: { parent_folder: $parent },
          filter: { per_page: $per, sort: "basename" }
        ) {
          count
          folders { id path basename }
        }
      }
    """
    parent = ({"value": [folder["id"]], "modifier": "INCLUDES"}
              if folder else {"value": [], "modifier": "IS_NULL"})
    listing = core.graphql(base_url, list_query, {"parent": parent, "per": 500},
                           timeout=timeout)
    if listing.get("errors"):
        raise core.OrchestratorError(
            "findFolders failed: " + json.dumps(listing["errors"]))
    found_list = ((listing.get("data") or {}).get("findFolders") or {})
    children = [
        {"id": str(item.get("id")), "path": item.get("path") or "",
         "basename": item.get("basename") or ""}
        for item in found_list.get("folders") or []
        if isinstance(item, dict)
    ]
    return {
        "folder": ({key: folder.get(key) for key in ("id", "path", "basename")}
                   if folder else None),
        "ancestors": [
            {"id": str(item.get("id")), "path": item.get("path") or "",
             "basename": item.get("basename") or ""}
            for item in (folder or {}).get("parent_folders") or []
            if isinstance(item, dict)
        ],
        "folders": children,
        "count": int(found_list.get("count") or 0),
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
    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    # Resume uses the existing order, not a fresh random sample.
    scan_args = dict(existing.get("last_args") or {})
    scan_args.update(args)
    if args.get("resume") and existing.get("order"):
        # A resume replays the saved review order exactly.  Ignore the current
        # folder/scope filters: scenes that were applied (and therefore became
        # organized) during the previous run must still be counted and skipped,
        # not silently shrunk out of the list.
        scan_args["scene_ids"] = list(existing["order"])
        scan_args["random"] = False
        scan_args["scope"] = "all"
        scan_args["folder"] = ""
        scan_args["skip_existing_urls"] = False
    else:
        scan_args.setdefault("random", True)
    listed = bulk_list(connection, scan_args)
    item_rows = [row for row in listed.get("items") or []
                 if str(row.get("id")) not in applied]
    order = [item["id"] for item in item_rows]
    requested = int(listed.get("requested") or 0)
    matched = len(listed.get("items") or [])
    scan_warning = ""
    if not args.get("resume") and requested and len(item_rows) < requested:
        scan_warning = (
            f"Only {len(item_rows)} of {requested} requested scenes matched "
            "the scan query")
        details = []
        total = listed.get("total")
        if total is not None and total != matched:
            details.append(f"{total} matched the Stash query")
        excluded = max(0, matched - len(item_rows))
        if excluded:
            details.append(f"{excluded} already applied")
        if details:
            scan_warning += " (" + ", ".join(details) + ")"
        log(scan_warning)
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
        "scanned": 0,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scan_warning": scan_warning,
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
    # Put every scene into the review list before the first scraper runs, so
    # the Current Queue shows the whole run immediately (action Scrape, status
    # pending) instead of growing scene by scene. Placeholders have no preview;
    # the scan loop fills each one in as it goes, and re-scrapes any scene that
    # only has a placeholder or a previous error.
    rows_by_id = {str(row.get("id")): row for row in item_rows}
    for scene_id in order:
        entry = state["items"].get(scene_id)
        row = rows_by_id.get(str(scene_id)) or {}
        if isinstance(entry, dict) and entry.get("preview"):
            continue
        state["items"][scene_id] = {
            "id": scene_id,
            "title": row.get("title") or (entry or {}).get("title") or "",
            "file": row.get("file") or (entry or {}).get("file") or "",
            "path": row.get("path") or (entry or {}).get("path") or "",
            "status": "pending",
            "best_scraper": None,
            "score": 0,
            "preview": None,
            "error": "",
            "queued_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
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
            started = time.monotonic()
            try:
                current = get_scene(base_url, scene_id, timeout)
                all_urls = [str(value) for value in current.get("urls") or []
                            if value]
                keep_prefixes = core.keep_url_prefixes(config)
                public_urls = [
                    value for value in all_urls
                    if not core.is_kept_url(value, keep_prefixes)]
                log(
                    f"scan {index + 1}/{len(order)} scene={scene_id} "
                    f"file={scene_filename(current)!r} "
                    f"title={str(current.get('title') or '')[:80]!r} "
                    f"urls={len(public_urls)} local_urls="
                    f"{len(all_urls) - len(public_urls)} "
                    f"organized={bool(current.get('organized'))} "
                    f"scope={state.get('scope') or '-'} "
                    f"folder={(state.get('folder') or '-')!r}")
                # Use the merged scan arguments, not just this call's: a resume
                # carries only ``resume`` and must keep the saved search mode
                # (filename-only / prefer-filename) instead of falling back to
                # the scene's current title.
                pv = preview_scene(base_url, current, config, scan_args)
                candidates = pv.get("candidates") or []
                best_score = float(
                    (candidates[0] or {}).get("score") or 0) if candidates else 0.0
                log(
                    f"scan result scene={scene_id} "
                    f"status={'pending' if candidates else 'no_match'} "
                    f"candidates={len(candidates)} "
                    f"best={pv.get('best_scraper') or '-'} "
                    f"score={best_score:.3f}"
                    f" tried={len(pv.get('tried_scrapers') or [])} "
                    f"seconds={time.monotonic() - started:.2f}")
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
                    "path": scene_path(current),
                    "status": "pending" if candidates else "no_match",
                    "best_scraper": pv.get("best_scraper"),
                    "score": (candidates[0] or {}).get("score") if candidates else 0,
                    "preview": pv,
                    "error": "",
                }
                # A fresh scan/preview is the new source of truth for this
                # scene; drop an earlier clear-current snapshot.
                clear_scene_override(scene_id)
            except Exception as exc:
                state["items"][scene_id] = {
                    "id": scene_id,
                    "title": "",
                    "file": "",
                    "path": "",
                    "status": "error",
                    "best_scraper": None,
                    "score": 0,
                    "preview": None,
                    "error": f"{type(exc).__name__}: {exc}",
                }
                log(f"scan error scene={scene_id} "
                    f"after={time.monotonic() - started:.2f}s: {exc}")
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
    # A scan that has been queued but not claimed by the scrape worker has no
    # process to signal; take it off the queue instead.
    removed = 0
    with queue_transaction():
        data = load_queue()
        kept = []
        for job in data["jobs"]:
            if (job.get("type") == "scan"
                    and job.get("status") == "queued"):
                removed += 1
                continue
            kept.append(job)
        if len(kept) != len(data["jobs"]):
            data["jobs"] = kept
            save_queue(data)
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
            "total": state.get("total", 0),
            "removed_jobs": removed}


def scan_enqueue(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Queue a scan for the detached scrape worker.

    The Stash task and the UI both use this instead of running ``scan`` in
    Stash's single job slot: the scan then shares the scrape lane with dig
    jobs, and screenshots/other Stash jobs keep running while it scans.
    """
    if scan_task_running():
        raise core.OrchestratorError(
            "a scrape scan is already running; wait for it or stop it")
    payload = {key: value for key, value in args.items() if key != "mode"}
    existing = None
    with queue_transaction():
        data = load_queue()
        for job in data["jobs"]:
            if (job.get("type") == "scan"
                    and job.get("status") in ("queued", "applying")):
                existing = job
                break
    already_queued = existing is not None
    if already_queued:
        log(f"scan already queued as {existing.get('key')}; not adding another")
    else:
        existing = queue_enqueue(connection, {"job": {
            "type": "scan",
            "label": "Scan scenes",
            "payload": payload,
        }})["job"]
    started = queue_start(connection, {})
    return {
        "job": existing,
        "already_queued": already_queued,
        "queue": started,
    }


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def preview_revision() -> str:
    """Opaque token identifying one stored review snapshot.

    Apply jobs carry the revision they were queued from so a job cannot write
    a field selection that belonged to a scan/dig that has since been replaced.
    """
    return f"{time.time_ns():x}-{os.getpid():x}"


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
    with queue_transaction():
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
    with queue_transaction():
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
    with queue_transaction():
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
    with queue_transaction():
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
                            "status": "queued", "error": "",
                            "finished_at": "",
                        })
                return {"job": job}
    raise core.OrchestratorError(f"queue job {key} not found")


def update_queue_job(key: str, fields: Dict[str, Any]) -> None:
    """Update fields on one queue job (used for live dig progress)."""
    key = str(key or "")
    if not key:
        return
    with queue_transaction():
        data = load_queue()
        changed = False
        for job in data.get("jobs") or []:
            if job.get("key") == key:
                job.update(fields)
                changed = True
                break
        if changed:
            save_queue(data)


def _acquire_queue_worker_lock(lane: str = "apply"):
    """Exclusive per-lane lock held for the lifetime of that worker process."""
    lane = _normalize_lane(lane)
    if fcntl is None:
        return None
    existing = _QUEUE_WORKER_LOCKS.get(lane)
    if existing is not None:
        return existing
    try:
        handle = open(queue_lane_lock_path(lane), "a+")
    except OSError:
        return None
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    _QUEUE_WORKER_LOCKS[lane] = handle
    return handle


def _release_queue_worker_lock(lane: str = "apply") -> None:
    lane = _normalize_lane(lane)
    handle = _QUEUE_WORKER_LOCKS.pop(lane, None)
    if handle is None:
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    handle.close()


def queue_worker_running(lane: str = "apply") -> bool:
    """True when that lane's worker holds its lock (or its PID lives)."""
    lane = _normalize_lane(lane)
    if fcntl is not None:
        if _QUEUE_WORKER_LOCKS.get(lane) is not None:
            return True
        try:
            handle = open(queue_lane_lock_path(lane), "a+")
        except OSError:
            handle = None
        if handle is not None:
            try:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    return True
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
    pid = load_queue().get(QUEUE_LANE_PID_FIELDS[lane])
    return bool(pid and pid_alive(pid))


def _job_started_epoch(job: Dict[str, Any]) -> Optional[float]:
    raw = str(job.get("started_at") or "").strip()
    if not raw:
        return None
    try:
        return time.mktime(time.strptime(raw, "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def queue_lane_state(lane: str, data: Optional[Dict[str, Any]] = None,
                     running: Optional[bool] = None) -> Dict[str, Any]:
    """Status summary for one queue lane (used by the runner buttons)."""
    lane = _normalize_lane(lane)
    if running is None:
        running = queue_worker_running(lane)
    if data is None:
        data = load_queue()
    jobs = [
        job for job in data.get("jobs") or []
        if queue_job_lane(job.get("type")) == lane
    ]
    active = [
        job for job in jobs
        if job.get("status") in ("queued", "applying")
    ]
    applying = [job for job in jobs if job.get("status") == "applying"]
    now = time.time()
    stuck = any(
        (started := _job_started_epoch(job)) is not None
        and now - started > QUEUE_STUCK_SECONDS
        for job in applying
    )
    return {
        "running": bool(running),
        "busy": bool(active),
        "stuck": stuck,
        "active": len(active),
        "applying": len(applying),
    }


def _stop_queue_worker(lane: str) -> Dict[str, Any]:
    """Stop one lane's worker process (SIGTERM, then SIGKILL).

    Returns the pid that was stopped, if any.  The caller owns queue.json
    updates (marking an interrupted job as error, clearing the pid), because a
    reset may be discarding the queue altogether.
    """
    lane = _normalize_lane(lane)
    pid_field = QUEUE_LANE_PID_FIELDS[lane]
    pid = load_queue().get(pid_field)
    stopped = False
    forced = False
    if pid and pid_alive(pid) and int(pid) != os.getpid():
        stopped = True
        log(f"queue {lane} restart requested; stopping pid={pid}")
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError as exc:
            log(f"could not stop queue {lane} pid={pid}: {exc}")
        deadline = time.time() + 5
        while time.time() < deadline and pid_alive(pid):
            time.sleep(0.2)
        if pid_alive(pid):
            log(f"queue {lane} pid={pid} did not exit; forcing")
            try:
                os.kill(int(pid), signal.SIGKILL)
            except OSError as exc:
                log(f"could not force queue {lane} pid={pid}: {exc}")
            forced = True
            time.sleep(0.2)
    return {"lane": lane, "pid": pid, "stopped": stopped, "forced": forced}


def queue_restart(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Restart one lane's worker, recovering from a dead or stuck runner."""
    lane = _normalize_lane(args.get("lane"))
    pid_field = QUEUE_LANE_PID_FIELDS[lane]
    stopped_info = _stop_queue_worker(lane)
    pid = stopped_info["pid"]
    stopped = stopped_info["stopped"]
    forced = stopped_info["forced"]
    with queue_transaction():
        data = load_queue()
        changed = False
        if stopped:
            for job in data.get("jobs") or []:
                if (queue_job_lane(job.get("type")) == lane
                        and job.get("status") == "applying"):
                    # The worker was killed under this job. Do not silently
                    # rerun a partial apply; surface it for the reviewer to
                    # retry.
                    job["status"] = "error"
                    job["error"] = "interrupted by queue restart"
                    job["finished_at"] = _now()
                    if job.get("type") == "apply":
                        record_apply_failure(
                            job.get("payload") or {}, job["error"],
                            queue_key=str(job.get("key") or ""))
                    changed = True
        if stopped and data.get(pid_field) == pid:
            data[pid_field] = None
            changed = True
        if changed:
            save_queue(data)
    started = queue_start(connection, {})
    return {
        "lane": lane,
        "stopped_pid": pid if stopped else None,
        "forced": forced,
        "queue": started,
    }


def _spawn_queue_worker(connection: Dict[str, Any], lane: str) -> Dict[str, Any]:
    """Spawn one detached worker process for ``lane``."""
    lane = _normalize_lane(lane)
    payload = json.dumps({
        "args": {"mode": "queue_process", "lane": lane},
        "server_connection": connection,
    }).encode("utf-8")
    log_path = queue_lane_log_path(lane)
    try:
        log_handle = open(log_path, "ab")
    except OSError:
        log_handle = subprocess.DEVNULL
    python = sys.executable or shutil.which("python3") or "python3"
    try:
        proc = subprocess.Popen(
            [python, str(Path(__file__).resolve())],
            stdin=subprocess.PIPE, stdout=log_handle,
            stderr=subprocess.STDOUT, cwd=str(HERE),
            start_new_session=True, close_fds=True)
        try:
            if proc.stdin:
                proc.stdin.write(payload)
                proc.stdin.close()
        except OSError as exc:
            log(f"queue {lane} worker stdin failed: {exc}")
    except OSError as exc:
        if hasattr(log_handle, "close"):
            log_handle.close()
        raise core.OrchestratorError(
            f"could not start {lane} queue worker: {exc}")
    if hasattr(log_handle, "close"):
        log_handle.close()
    # Remember the spawn so a status poll cannot start a duplicate before the
    # child takes the lane lock and records its pid.
    try:
        with queue_transaction():
            data = load_queue()
            starts = data.get("auto_start")
            if not isinstance(starts, dict):
                starts = {}
                data["auto_start"] = starts
            starts[lane] = time.time()
            save_queue(data)
    except OSError as exc:
        log(f"could not record queue {lane} spawn: {exc}")
    # The child records its own pid after taking the worker lock.  A parent
    # write here could overwrite it with a duplicate child that exits at once.
    log(f"queue {lane} worker spawned pid={proc.pid} log={log_path}")
    return {"started": True, "pid": proc.pid}


def queue_start(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Start the apply and scrape queue workers as detached processes.

    Stash runs plugin tasks in its single job slot, so a task that processes
    the whole queue stops screenshots and other jobs from running.  Each
    worker is the same script in ``queue_process`` mode, spawned in its own
    session with its output redirected, so the plugin operation returns
    immediately and Stash can keep running other jobs alongside it.

    The workers are split into lanes so queued applies keep completing while a
    long scrape (dig/scan) is still running, and vice versa.
    """
    result: Dict[str, Any] = {}
    data = load_queue()
    for lane in QUEUE_LANES:
        pid_field = QUEUE_LANE_PID_FIELDS[lane]
        prefix = "" if lane == "apply" else "scrape_"
        if queue_worker_running(lane):
            result[f"{prefix}started"] = False
            result[f"{prefix}pid"] = data.get(pid_field)
            continue
        spawned = _spawn_queue_worker(connection, lane)
        result[f"{prefix}started"] = spawned["started"]
        result[f"{prefix}pid"] = spawned["pid"]
    return result


def ensure_queue_runners(connection: Dict[str, Any]) -> Dict[str, Any]:
    """Relaunch a lane's worker when queued work exists and it is sleeping.

    Workers exit after ``QUEUE_IDLE_EXIT_SECONDS`` with nothing to claim, so a
    queue that sat idle has no runner. Every plugin poll calls this: it starts
    only the lanes with queued jobs and respects a short cooldown so a worker
    still taking its lock cannot be spawned repeatedly.
    """
    due: List[str] = []
    started: Dict[str, Any] = {}
    now = time.time()
    with queue_transaction():
        data = load_queue()
        starts = data.get("auto_start")
        if not isinstance(starts, dict):
            starts = {}
            data["auto_start"] = starts
        changed = False
        for lane in QUEUE_LANES:
            if queue_worker_running(lane):
                continue
            if not any(item.get("status") == "queued"
                       and queue_job_lane(item.get("type")) == lane
                       for item in data.get("jobs") or []):
                continue
            try:
                last = float(starts.get(lane) or 0)
            except (TypeError, ValueError):
                last = 0.0
            if now - last < QUEUE_AUTO_START_SECONDS:
                continue
            starts[lane] = now
            due.append(lane)
            changed = True
        if changed:
            save_queue(data)
    for lane in due:
        try:
            started[lane] = _spawn_queue_worker(connection, lane)
            log(f"queue {lane} worker was sleeping with queued work; restarted")
        except Exception as exc:  # pragma: no cover - startup failures
            log(f"could not restart queue {lane} worker: {exc}")
    return started


def queue_process(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    global _drain_requested
    lane = _normalize_lane(args.get("lane") or "apply")
    _drain_requested = False
    try:
        # SIGUSR1 drains the worker: finish the running job, claim nothing new.
        signal.signal(signal.SIGUSR1, _sigusr1_handler)
    except (ValueError, OSError, AttributeError):
        # Some platforms (notably Windows) have no SIGUSR1.
        pass
    pid_field = QUEUE_LANE_PID_FIELDS[lane]
    # Only one worker per lane may process the queue.  Without this, several
    # queue_start calls (enqueue, boot, status poll) could spawn parallel
    # workers that each claim the same job before its status changes.
    worker_lock = _acquire_queue_worker_lock(lane)
    if fcntl is not None and worker_lock is None:
        log(f"queue {lane} worker already running; this worker exits")
        return {"processed": 0, "already_running": True, "lane": lane}
    with queue_transaction():
        data = load_queue()
        pid = data.get(pid_field)
        if pid and pid_alive(pid) and int(pid) != os.getpid():
            if worker_lock is not None:
                _release_queue_worker_lock(lane)
            raise core.OrchestratorError(
                f"the {lane} queue is already running")
        data[pid_field] = os.getpid()
        save_queue(data)
    processed = 0
    waiting_for_scan = False
    # Start the idle clock now: a worker spawned with nothing to do waits for
    # work for up to QUEUE_IDLE_EXIT_SECONDS instead of exiting at once, then
    # releases its lane lock. The plugin restarts it when a job arrives.
    last_active = time.monotonic()

    def finish_job(job: Dict[str, Any]) -> None:
        with queue_transaction():
            data = load_queue()
            for current in data["jobs"]:
                if current.get("key") == job.get("key"):
                    current.update(job)
                    break
            save_queue(data)

    try:
        while True:
            if _drain_requested:
                log(f"queue {lane} worker draining (SIGUSR1); "
                    "not claiming new jobs")
                break
            job = None
            gated = False
            queued_any = False
            with queue_transaction():
                data = load_queue()
                queued_any = any(item.get("status") == "queued"
                                 for item in data["jobs"])
                queued = [item for item in data["jobs"]
                          if item.get("status") == "queued"
                          and queue_job_lane(item.get("type")) == lane]
                if lane == "scrape":
                    # A queued scan (the First Scrape pass) jumps ahead of dig
                    # jobs so a new review fills in before deepening resumes.
                    job = next((item for item in queued
                                if item.get("type") == "scan"), None)
                    if job is None and queued:
                        job = queued[0]
                else:
                    job = queued[0] if queued else None
                if job is not None:
                    # Every scene's First Scrape pass runs before queued apply
                    # and dig jobs get a turn.  The worker idles (holding its
                    # lock) while the scan task is alive, then processes the
                    # queue normally.
                    if job.get("type") != "scan" and scan_task_running():
                        gated = True
                    else:
                        job["status"] = "applying"
                        job["started_at"] = _now()
                        save_queue(data)
            if job is None:
                if queued_any:
                    # The queued work belongs to the other lane, which has its
                    # own worker; this one has nothing to do.
                    break
                idle_for = time.monotonic() - last_active
                if idle_for >= QUEUE_IDLE_EXIT_SECONDS:
                    log(f"queue {lane} worker idle for "
                        f"{int(idle_for)}s; exiting")
                    break
                time.sleep(QUEUE_IDLE_POLL_SECONDS)
                continue
            last_active = time.monotonic()
            if gated:
                if _drain_requested:
                    # The claim was only made to test the gate; hand it back
                    # instead of leaving an "applying" job behind.
                    with queue_transaction():
                        data = load_queue()
                        for current in data["jobs"]:
                            if (current.get("key") == job.get("key")
                                    and current.get("status") == "applying"):
                                current["status"] = "queued"
                                current.pop("started_at", None)
                                break
                        save_queue(data)
                    log(f"queue {lane} worker draining (SIGUSR1); "
                        "requeued the gated job")
                    break
                if not waiting_for_scan:
                    log(f"queue {lane} worker waiting for the First Scrape "
                        "pass to finish")
                    waiting_for_scan = True
                time.sleep(3)
                continue
            if waiting_for_scan:
                log(f"First Scrape pass finished; {lane} worker processing "
                    "the queue")
                waiting_for_scan = False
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
                    mark_scene_status(
                        str(job.get("sceneId")), "applied",
                        kept=bool((job.get("payload") or {}).get("keep_as_is")))
                    job["changes"] = result.get("changes") or {}
                    job["warnings"] = result.get("warnings") or []
                job["status"] = "done"
                job["finished_at"] = _now()
            except GracefulStop:
                job["status"] = "error"
                job["error"] = "interrupted"
                job["finished_at"] = _now()
                if job.get("type") == "apply":
                    record_apply_failure(
                        job.get("payload") or {}, job["error"],
                        queue_key=str(job.get("key") or ""))
                if job.get("type") == "deepen":
                    update_deep_request(
                        str(job.get("sceneId") or ""), job.get("key"), {
                            "status": "error", "error": "interrupted",
                            "finished_at": job["finished_at"],
                        })
                finish_job(job)
                break
            except Exception as exc:
                job["status"] = "error"
                job["error"] = f"{type(exc).__name__}: {exc}"
                job["finished_at"] = _now()
                if job.get("type") == "apply":
                    record_apply_failure(
                        job.get("payload") or {}, job["error"],
                        queue_key=str(job.get("key") or ""))
                if job.get("type") == "deepen":
                    update_deep_request(
                        str(job.get("sceneId") or ""), job.get("key"), {
                            "status": "error", "error": job["error"],
                            "finished_at": job["finished_at"],
                        })
                log(f"queue job {job.get('key')} failed: {exc}")
                log(traceback.format_exc())
            finish_job(job)
            processed += 1
            # The idle timeout runs from the end of the last job, not from
            # when it was claimed.
            last_active = time.monotonic()
    finally:
        try:
            with queue_transaction():
                data = load_queue()
                if str(data.get(pid_field)) == str(os.getpid()):
                    data[pid_field] = None
                save_queue(data)
        finally:
            _release_queue_worker_lock(lane)
    return {"processed": processed, "lane": lane}



def append_apply_history(entry: Dict[str, Any]) -> None:
    try:
        with HISTORY_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        log(f"could not write apply history: {exc}")


def read_apply_history(scene_id: str = "", limit: int = 50) -> List[Dict[str, Any]]:
    scene_id = str(scene_id or "")
    limit = max(1, min(int(limit or 50), 500))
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
    return entries[-limit:]


def record_apply_failure(payload: Dict[str, Any], error: str,
                         queue_key: str = "") -> None:
    """Record a failed apply/update so the queue and preview can show it.

    The entry is marked ``status: failed`` and carries no ``update``; undo and
    the applied badge ignore it, but the review pane and queue can display the
    error next to the scene.
    """
    payload = payload or {}
    scene_id = str(payload.get("scene_id") or payload.get("sceneId") or "")
    if not scene_id:
        return
    entry: Dict[str, Any] = {
        "ts": _now(),
        "scene_id": scene_id,
        "scraper": str(payload.get("scraper") or ""),
        "action": "keep" if payload.get("keep_as_is") else "apply",
        "status": "failed",
        "fields": sorted({str(field) for field in payload.get("fields") or []}),
        "error": str(error or "apply failed"),
        "warnings": [],
        "update": {},
    }
    if queue_key:
        entry["queue_key"] = str(queue_key)
    append_apply_history(entry)
    log(f"apply failure recorded scene={scene_id} error={entry['error']}")


def apply_history(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    scene_id = str(args.get("scene_id") or "")
    limit = max(1, min(int(args.get("limit") or 50), 500))
    return {"entries": read_apply_history(scene_id, limit)}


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
    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    existing = scene_existing(base_url, scene_id, timeout)
    keep_prefixes = core.keep_url_prefixes(config)
    kept_urls = [
        value for value in existing["urls"]
        if core.is_kept_url(value, keep_prefixes)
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
    # Clearing removes the cover, so take a fresh thumbnail from the video to
    # leave the scene with an image again.  A failed screenshot is not fatal;
    # the metadata still gets cleared.
    thumbnail = ""
    thumbnail_error = ""
    thumbnail_ready = True
    thumbnail_started = 0.0
    thumbnail_job = ""
    thumbnail_etag = ""
    try:
        payload = generate_scene_screenshot(base_url, scene_id, timeout)
        thumbnail = payload["image"]
        thumbnail_ready = payload["ready"]
        thumbnail_started = payload["started"]
        thumbnail_job = payload["job_id"]
        thumbnail_etag = payload["etag_before"]
    except core.OrchestratorError as exc:
        thumbnail_error = str(exc)
        log(f"clear current scene={scene_id} thumbnail failed: {exc}")
    saved = get_scene(base_url, scene_id, timeout)
    scene = compact_scene(saved)
    if thumbnail:
        scene["thumbnail"] = thumbnail
    # Persist the cleared snapshot separately as well: a scan still holding
    # the old state in memory rewrites scan-state.json on its next item and
    # would otherwise resurrect the metadata when the item is revisited.
    set_scene_override(scene_id, scene,
                       thumbnail if thumbnail_ready else "",
                       thumbnail_started,
                       thumbnail_pending=not thumbnail_ready)
    if thumbnail and not thumbnail_ready:
        # Remember the queued screenshot job so thumbnail_status can detect
        # when the replacement image actually lands.
        store_thumbnail(scene_id, "", thumbnail_started, pending=True,
                        job_id=thumbnail_job, etag_before=thumbnail_etag)
    state = load_scan_state()
    item = (state.get("items") or {}).get(scene_id)
    if item and item.get("preview"):
        item["preview"]["scene"] = scene
        save_scan_state(state)
    mark_scene_status(scene_id, "pending")
    # Returning the item to review stamps a new preview revision. Hand that
    # revision back to the UI: it keeps the review pane open after a clear, and
    # a Keep Current queued from the pre-clear snapshot would otherwise be
    # rejected as stale even though the reviewer is looking at cleared data.
    cleared_state = load_scan_state()
    cleared_item = (cleared_state.get("items") or {}).get(scene_id) or {}
    cleared_rev = str(
        (cleared_item.get("preview") or {}).get("rev") or "")
    return {
        "scene_id": scene_id,
        "scene": scene,
        "preview_rev": cleared_rev,
        "thumbnail": thumbnail,
        "thumbnail_ready": thumbnail_ready,
        "thumbnail_started": thumbnail_started,
        "thumbnail_error": thumbnail_error,
        "kept_urls": kept_urls,
        "removed_urls": [
            value for value in existing["urls"] if value not in kept_urls
        ],
    }


def scene_current(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Return a scene's current metadata for an in-place UI refresh.

    Used after an apply so the preview panel can be updated with AJAX instead
    of reloading the whole Stash page.
    """
    base_url = stash_graphql_url(connection)
    scene_id = str(args.get("scene_id") or "")
    if not scene_id:
        raise core.OrchestratorError("scene_id is required")
    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    return {
        "scene_id": scene_id,
        "scene": compact_scene(get_scene(base_url, scene_id, timeout)),
    }


def scrapers_directory() -> Optional[Path]:
    """Locate the installed Stash scraper tree, if it is visible."""
    override = os.environ.get("STASH_SCRAPERS_DIR")
    candidates = []
    if override:
        candidates.append(Path(override))
    # HERE is <stash>/plugins/ScrapeOrchestrator, so sibling is <stash>/scrapers.
    try:
        candidates.append(HERE.parents[1] / "scrapers")
    except IndexError:
        pass
    for path in candidates:
        if path.is_dir():
            return path
    return None


def scraper_directories() -> Dict[str, str]:
    """Map scraper id -> directory relative to the scrapers root."""
    root = scrapers_directory()
    if not root:
        return {}
    found: Dict[str, str] = {}
    try:
        for pattern in ("*.yml", "*.yaml"):
            for entry in root.rglob(pattern):
                try:
                    relative = entry.relative_to(root)
                except ValueError:
                    continue
                if len(relative.parts) > 4 or entry.stem.startswith("_"):
                    continue
                found.setdefault(entry.stem, str(relative.parent))
    except OSError as exc:
        log(f"could not scan scrapers directory: {exc}")
    return found


def apply_xscrape_defaults(config: Dict[str, Any],
                           directories: Dict[str, str]) -> Dict[str, Any]:
    """Put installed xscrape scrapers in the 3rd Pass unless already assigned.

    The Scraper Phases page treats the xscrape directory as the 3rd Pass by
    default (and everything else as the 4th Pass). A saved page only contains
    the scrapers that existed at the time, so a newly installed xscrape package
    would otherwise stay out of previews until the reviewer saves again. This
    adds those defaults at load time; non-xscrape scrapers already default to
    the 4th (fallback) group in ``build_tiers``.
    """
    priority = config.setdefault("priority", {})
    assigned = {
        str(value).strip().casefold()
        for key in ("primary", "secondary", "xscrape", "exclude")
        for value in priority.get(key) or [] if str(value).strip()
    }
    current = [str(value) for value in priority.get("xscrape") or []
               if str(value).strip()]
    added = []
    for scraper_id, directory in (directories or {}).items():
        if str(directory or "").split("/", 1)[0] != "xscrape":
            continue
        if scraper_id.casefold() in assigned:
            continue
        added.append(scraper_id)
    if added:
        priority["xscrape"] = current + sorted(added)
    return config


def load_config() -> Dict[str, Any]:
    """Load priority.toml/settings with the current xscrape default tiers."""
    return apply_xscrape_defaults(
        core.load_config(CONFIG_PATH), scraper_directories())


def settings_file_data() -> Dict[str, Any]:
    """Read scraper-settings.json without raising on a missing/invalid file."""
    try:
        with core.settings_path(CONFIG_PATH).open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def general_settings(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Return the Settings page's effective exclude tags / kept URL prefixes."""
    config = load_config()
    general = config.get("general") or {}
    return {
        "exclude_tags": [str(value) for value in general.get("exclude_tags") or []
                         if str(value).strip()],
        "keep_url_prefixes": [str(value) for value
                              in general.get("keep_url_prefixes") or []
                              if str(value).strip()],
        "path": str(core.settings_path(CONFIG_PATH)),
    }


def general_settings_save(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Persist the Settings page lists alongside the scraper priority."""
    def clean(values: Any) -> List[str]:
        seen = set()
        output = []
        for value in values or []:
            text = " ".join(str(value).split())
            if not text or text.casefold() in seen:
                continue
            seen.add(text.casefold())
            output.append(text)
        return output

    exclude_tags = clean(args.get("exclude_tags"))
    keep_url_prefixes = clean(args.get("keep_url_prefixes"))
    path = core.settings_path(CONFIG_PATH)
    data = settings_file_data()
    data["exclude_tags"] = exclude_tags
    data["keep_url_prefixes"] = keep_url_prefixes
    atomic_json_write(path, data)
    log(f"settings saved exclude_tags={exclude_tags} "
        f"keep_url_prefixes={keep_url_prefixes} path={path}")
    return {
        "exclude_tags": exclude_tags,
        "keep_url_prefixes": keep_url_prefixes,
        "path": str(path),
    }


def scrapers_list(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """List every installed scraper with its directory and current tier."""
    base_url = stash_graphql_url(connection)
    scrapers = core.list_scrapers(base_url)
    directories = scraper_directories()
    config = load_config()
    priority = config.get("priority") or {}
    primary = [scraper.id for scraper in core.resolve_entries(
        priority.get("primary") or [], scrapers)]
    secondary = [scraper.id for scraper in core.resolve_entries(
        priority.get("secondary") or [], scrapers)]
    tertiary = [scraper.id for scraper in core.resolve_entries(
        priority.get("xscrape") or [], scrapers)]
    excluded = [scraper.id for scraper in core.resolve_entries(
        priority.get("exclude") or [], scrapers)]
    primary_set, secondary_set = set(primary), set(secondary)
    excluded_set = set(excluded)
    tertiary_set = set(tertiary)
    # Default the tertiary column to the whole xscrape collection, including
    # any site whose YAML is installed under the xscrape directory but is not
    # explicitly listed in priority.toml.
    for scraper in scrapers:
        directory = directories.get(scraper.id, "")
        if (scraper.id not in primary_set and scraper.id not in secondary_set
                and scraper.id not in excluded_set
                and scraper.id not in tertiary_set
                and directory.split("/", 1)[0] == "xscrape"):
            tertiary.append(scraper.id)
            tertiary_set.add(scraper.id)
    rows = []
    for scraper in scrapers:
        if scraper.id in excluded_set:
            tier = "excluded"
        elif scraper.id in primary_set:
            tier = "primary"
        elif scraper.id in secondary_set:
            tier = "secondary"
        elif scraper.id in tertiary_set:
            tier = "tertiary"
        else:
            tier = "other"
        rows.append({
            "id": scraper.id,
            "name": scraper.name or scraper.id,
            "directory": directories.get(scraper.id, ""),
            "tier": tier,
            "supported": scraper.supported,
        })
    rows.sort(key=lambda row: (row["name"].casefold(), row["id"]))
    root = scrapers_directory()
    return {
        "scrapers": rows,
        "primary": primary,
        "secondary": secondary,
        "tertiary": tertiary,
        "exclude": excluded,
        "scrapers_dir": str(root) if root else "",
    }


def priority_save(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Persist the primary/secondary scraper choices for the Settings tab."""
    def clean(values: Any) -> List[str]:
        seen = set()
        output = []
        for value in values or []:
            text = str(value).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            output.append(text)
        return output

    primary = clean(args.get("primary"))
    primary_set = set(primary)
    secondary = [value for value in clean(args.get("secondary"))
                 if value not in primary_set]
    secondary_set = set(secondary)
    tertiary = [value for value in clean(args.get("tertiary"))
                if value not in primary_set and value not in secondary_set]
    tertiary_set = set(tertiary)
    exclude = [value for value in clean(args.get("exclude"))
               if value not in primary_set and value not in secondary_set
               and value not in tertiary_set]
    path = core.settings_path(CONFIG_PATH)
    data = settings_file_data()
    data.update({
        "primary": primary,
        "secondary": secondary,
        "tertiary": tertiary,
        "exclude": exclude,
    })
    atomic_json_write(path, data)
    log(f"priority saved primary={primary} secondary={secondary} "
        f"tertiary={len(tertiary)} exclude={exclude} path={path}")
    return {
        "primary": primary,
        "secondary": secondary,
        "tertiary": tertiary,
        "exclude": exclude,
        "path": str(path),
    }


def xscrape_package_plan(available: Any, installed: Any) -> tuple:
    """Split the xscrape package list into (missing, outdated).

    Package ids are compared case-insensitively so a package installed as
    ``BoyFriendTV`` still matches the index entry of the same name.
    """
    installed_by_id: Dict[str, Dict[str, Any]] = {}
    for package in installed or []:
        package_id = str((package or {}).get("package_id") or "")
        if package_id:
            installed_by_id[package_id.casefold()] = package
    missing: List[Dict[str, Any]] = []
    outdated: List[Dict[str, Any]] = []
    for package in available or []:
        package_id = str((package or {}).get("package_id") or "")
        if not package_id:
            continue
        current = installed_by_id.get(package_id.casefold())
        if current is None:
            missing.append(package)
        elif str(current.get("version") or "") != str(
                package.get("version") or ""):
            outdated.append(package)
    return missing, outdated


def _stash_data(base_url: str, query: str,
                variables: Optional[Dict[str, Any]] = None,
                timeout: float = 60.0) -> Dict[str, Any]:
    """Run a Stash GraphQL request and return its data, raising on errors."""
    result = core.graphql(base_url, query, variables=variables, timeout=timeout)
    if result.get("errors"):
        raise core.OrchestratorError(
            "Stash request failed: " + json.dumps(result["errors"]))
    return result.get("data") or {}


def _package_source_is_xscrape(source: Any) -> bool:
    source = source or {}
    haystack = " ".join(str(source.get(key) or "") for key in (
        "url", "name", "local_path")).casefold()
    return "xscrape" in haystack


def _xscrape_source(sources: Any) -> Optional[Dict[str, str]]:
    for source in sources or []:
        if _package_source_is_xscrape(source):
            return {
                "name": str(source.get("name")
                            or XSCRAPE_PACKAGE_SOURCE["name"]),
                "url": str(source.get("url")
                           or XSCRAPE_PACKAGE_SOURCE["url"]),
                "local_path": str(source.get("local_path") or ""),
            }
    return None


def _package_sources(base_url: str, timeout: float = 120.0) -> tuple:
    data = _stash_data(
        base_url,
        """
        query {
          configuration {
            general {
              scrapersPath
              scraperPackageSources { name url local_path }
            }
          }
        }
        """,
        timeout=timeout)
    general = ((data.get("configuration") or {}).get("general") or {})
    return general, general.get("scraperPackageSources") or []


def _installed_packages(base_url: str,
                        timeout: float = 120.0) -> List[Dict[str, Any]]:
    data = _stash_data(
        base_url,
        """
        query {
          installedPackages(type: Scraper) { package_id name version }
        }
        """,
        timeout=timeout)
    return data.get("installedPackages") or []


def _available_packages(base_url: str, source_url: str,
                        timeout: float = 120.0) -> List[Dict[str, Any]]:
    data = _stash_data(
        base_url,
        """
        query($source: String!) {
          availablePackages(type: Scraper, source: $source) {
            package_id
            name
            version
            sourceURL
          }
        }
        """,
        {"source": source_url},
        timeout=timeout)
    return data.get("availablePackages") or []


def xscrape_status(connection: Dict[str, Any],
                   args: Dict[str, Any]) -> Dict[str, Any]:
    """Report the xscrape package source and installed-package state.

    The Scraper Phases page uses this to prompt when the xscrape collection is
    missing from Stash's Metadata Providers -> Scrapers list or has packages
    that were never installed.
    """
    base_url = stash_graphql_url(connection)
    status: Dict[str, Any] = {
        "configured": False,
        "source": dict(XSCRAPE_PACKAGE_SOURCE),
        "source_url": XSCRAPE_PACKAGE_SOURCE["url"],
        "scrapers_path": "",
        "available": 0,
        "installed": 0,
        "missing": [],
        "outdated": [],
        "needs_setup": False,
        "error": "",
    }
    try:
        general, sources = _package_sources(base_url)
        installed = _installed_packages(base_url)
    except core.OrchestratorError as exc:
        status["error"] = str(exc)
        return status
    status["scrapers_path"] = str(general.get("scrapersPath") or "")
    source = _xscrape_source(sources)
    if source:
        status["configured"] = True
        status["source"] = source
        status["source_url"] = source["url"] or XSCRAPE_PACKAGE_SOURCE["url"]
    try:
        available = _available_packages(
            base_url, status["source_url"] or XSCRAPE_PACKAGE_SOURCE["url"])
    except core.OrchestratorError as exc:
        status["error"] = str(exc)
        status["needs_setup"] = not status["configured"]
        return status
    missing, outdated = xscrape_package_plan(available, installed)
    status.update({
        "available": len(available),
        "installed": len(available) - len(missing),
        "missing": [str(package.get("package_id") or "")
                    for package in missing],
        "outdated": [str(package.get("package_id") or "")
                     for package in outdated],
    })
    status["missing"] = [value for value in status["missing"] if value]
    status["outdated"] = [value for value in status["outdated"] if value]
    # A reviewer is free to install only the xscrape sites they want.  The
    # Setup prompt only cares that the collection is present at all (at least
    # one package) and that every installed package is current.
    status["needs_update"] = bool(status["outdated"])
    status["needs_setup"] = (not status["configured"]
                             or status["installed"] == 0)
    return status


def xscrape_setup(connection: Dict[str, Any],
                  args: Dict[str, Any]) -> Dict[str, Any]:
    """Add the xscrape package source and install/update its whole collection."""
    base_url = stash_graphql_url(connection)
    add_source = bool(args.get("add_source", True))
    install_missing = bool(args.get("install", True))
    update_installed = bool(args.get("update", True))
    actions: List[str] = []
    errors: List[str] = []
    job_id = ""
    status = xscrape_status(connection, {})
    if status.get("error"):
        return {"actions": actions, "errors": [status["error"]],
                "job_id": "", "status": status}
    if not status["configured"] and add_source:
        try:
            _general, sources = _package_sources(base_url)
            sources = [dict(source) for source in sources]
            sources.append(dict(XSCRAPE_PACKAGE_SOURCE))
            _stash_data(
                base_url,
                """
                mutation($input: ConfigGeneralInput!) {
                  configureGeneral(input: $input) {
                    general { scraperPackageSources { name url local_path } }
                  }
                }
                """,
                {"input": {"scraperPackageSources": sources}})
            actions.append(
                "added the XScrape package source to Metadata Providers")
            log("xscrape setup: added package source "
                + XSCRAPE_PACKAGE_SOURCE["url"])
            status = xscrape_status(connection, {})
        except core.OrchestratorError as exc:
            errors.append(str(exc))
    wanted: List[str] = []
    # Installing the whole collection is only a starting point: once the
    # reviewer has at least one xscrape scraper installed, missing packages are
    # their choice.  Outdated installed packages are always offered.
    if install_missing and int(status.get("installed") or 0) == 0:
        wanted.extend(status.get("missing") or [])
    if update_installed:
        wanted.extend(status.get("outdated") or [])
    seen = set()
    unique: List[str] = []
    for value in wanted:
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(value)
    wanted = unique
    if wanted:
        specs = [{"id": package_id,
                  "sourceURL": status.get("source_url")
                  or XSCRAPE_PACKAGE_SOURCE["url"]}
                 for package_id in wanted]
        try:
            data = _stash_data(
                base_url,
                """
                mutation($type: PackageType!, $packages: [PackageSpecInput!]!) {
                  installPackages(type: $type, packages: $packages)
                }
                """,
                {"type": "Scraper", "packages": specs})
            job_id = str(data.get("installPackages") or "")
            actions.append(
                f"queued {len(specs)} xscrape package(s) for install")
            log(f"xscrape setup: queued {len(specs)} package(s) "
                f"job={job_id} source={status.get('source_url')}")
        except core.OrchestratorError as exc:
            errors.append(str(exc))
    elif install_missing or update_installed:
        actions.append("no xscrape packages needed installing or updating")
    return {
        "actions": actions,
        "errors": errors,
        "job_id": job_id,
        "status": xscrape_status(connection, {}),
    }


def undo_apply(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    scene_id = str(args.get("scene_id") or "")
    if not scene_id:
        raise core.OrchestratorError("scene_id is required")
    history = apply_history(connection, {"scene_id": scene_id, "limit": 500})
    entries = [
        entry for entry in (history.get("entries") or [])
        if str(entry.get("status") or "") != "failed"
    ]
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
    config = load_config()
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
    clear_scene_override(scene_id)
    refresh_stored_scene(base_url, scene_id, timeout)
    log(f"undo apply scene={scene_id} history={entry.get('ts')}")
    return {"scene_id": scene_id, "update": update}


def scan_status(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    # Workers exit after a couple of idle minutes, so every poll first makes
    # sure a lane with queued work has a runner again.
    auto_started = ensure_queue_runners(connection)
    state = load_scan_state()
    queue_data = load_queue()
    queue_running = queue_worker_running("apply") or "apply" in auto_started
    scrape_queue_running = (queue_worker_running("scrape")
                            or "scrape" in auto_started)
    queue_state = queue_lane_state("apply", queue_data, queue_running)
    scrape_queue_state = queue_lane_state(
        "scrape", queue_data, scrape_queue_running)
    if not state:
        return {
            "status": "none", "items": [], "total": 0, "scanned": 0,
            "queue": queue_data["jobs"],
            "queue_running": queue_running,
            "scrape_queue_running": scrape_queue_running,
            "queue_state": queue_state,
            "scrape_queue_state": scrape_queue_state,
            "scan_warning": "",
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
    # ``applied.json`` is authoritative; the state snapshot can be stale while
    # a scan or dig task is running.
    applied = applied_scene_ids(state)
    skipped = load_skipped_ids()
    deleted = load_deleted_ids()
    pending = []
    # The scan's saved mode decides what an unscanned row will search: a
    # filename-only/prefer-filename scan uses the file name, a normal scan the
    # scene's current title. Without this a queued scene showed its existing
    # (possibly bad scraped) title as the upcoming search term.
    scan_mode = state.get("last_args") or {}
    prefer_filename = bool(
        scan_mode.get("filename_only") or scan_mode.get("prefer_filename"))
    for scene_id in state.get("order") or []:
        item = (state.get("items") or {}).get(scene_id)
        if not item:
            continue
        status = item.get("status") or "unknown"
        if str(scene_id) in deleted:
            status = "deleted"
        elif str(scene_id) in applied:
            status = "applied"
        elif str(scene_id) in skipped:
            status = "ignored"
        elif status in ("applied", "ignored"):
            # A stale state save restored the old status, but the reviewer
            # returned the item to review. The status files win.
            status = "pending"
        preview = item.get("preview")
        preview = preview if isinstance(preview, dict) else {}
        # The search the scrapers actually received: an explicit deep-search
        # term/URL when there is one, otherwise the title (or filename-derived
        # title) from the preview. Older previews and not-yet-scanned items
        # fall back according to the scan's saved mode below.
        search_url = str(preview.get("source_url") or "").strip()
        search_title = str(preview.get("source_title") or "").strip()
        if not search_title:
            fallback_title = str(item.get("title") or "").strip()
            fallback_file = (
                core.title_from_path(str(item["file"]))
                if item.get("file") else "")
            # A filename-only scan searches the file name, so a not-yet-scanned
            # row must not advertise the scene's current title as its search.
            search_title = (
                (fallback_file or fallback_title) if prefer_filename
                else (fallback_title or fallback_file))
        pending.append({
            "id": scene_id,
            "title": item.get("title") or "",
            "file": item.get("file") or "",
            "path": item.get("path") or "",
            "search_title": search_title,
            "search_url": search_url,
            "status": status,
            "best_scraper": item.get("best_scraper"),
            "score": item.get("score"),
            "error": item.get("error") or "",
            "ignored_at": item.get("ignored_at") or "",
            "kept": status == "applied" and bool(item.get("kept")),
            "kept_at": item.get("kept_at") or "",
            "deleted_at": item.get("deleted_at") or "",
        })
    counts: Dict[str, int] = {}
    for scene_id, item in (state.get("items") or {}).items():
        status = item.get("status") or "unknown"
        if str(scene_id) in deleted:
            status = "deleted"
        elif str(scene_id) in applied:
            status = "applied"
        elif str(scene_id) in skipped:
            status = "ignored"
        elif status in ("applied", "ignored"):
            status = "pending"
        counts[status] = counts.get(status, 0) + 1
    return {
        "status": state.get("status"),
        "total": state.get("total", 0),
        "scanned": state.get("scanned", 0),
        "started_at": state.get("started_at"),
        "updated_at": state.get("updated_at"),
        "counts": counts,
        "items": pending,
        "queue": queue_data["jobs"],
        "queue_running": queue_running,
        "scrape_queue_running": scrape_queue_running,
        "queue_state": queue_state,
        "scrape_queue_state": scrape_queue_state,
        "scan_warning": state.get("scan_warning") or "",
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


def dedupe_tag_entries(tags: Any) -> List[Any]:
    """Keep the first tag for each normalised name."""
    result: List[Any] = []
    seen = set()
    for tag in tags or []:
        if isinstance(tag, dict):
            name = tag.get("matched_name") or tag.get("name")
        else:
            name = tag
        key = core.name_key(str(name or ""))
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(tag)
    return result


def review_preview_for_ui(preview: Dict[str, Any]) -> Dict[str, Any]:
    # Always show the scene's real metadata.  Filename-only previews apply in
    # reset mode, but hiding the current values made a later dig look as if it
    # had written metadata that was already on the scene.
    preview = normalize_preview_performer_names(preview)
    scene = preview.get("scene") or {}
    if scene:
        scene["tags"] = dedupe_tag_entries(scene.get("tags"))
    for candidate in preview.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        candidate["tags"] = dedupe_tag_entries(candidate.get("tags"))
        candidate["tag_matches"] = dedupe_tag_entries(
            candidate.get("tag_matches"))
    return preview


def ensure_dig_status(connection: Dict[str, Any],
                      preview: Dict[str, Any]) -> bool:
    """Backfill dig phase fields for previews stored before phase tracking."""
    if "can_dig" in preview:
        return False
    try:
        base_url = stash_graphql_url(connection)
        config = load_config()
        scrapers = core.list_scrapers(base_url)
        tried = {str(value) for value in preview.get("tried_scrapers") or []}
        preview.update(core.dig_phase_status(scrapers, config, tried))
        return True
    except Exception as exc:
        log(f"could not compute dig phase for preview: {exc}")
        return False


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
            "path": "",
            "preview": None,
            "scan_error": "no stored preview; run a scan first",
        }
    preview = item.get("preview")
    state_dirty = False
    if isinstance(preview, dict) and not preview.get("rev"):
        # Older stored previews have no revision token; stamp one so queued
        # applies can be checked against this snapshot.
        preview["rev"] = preview_revision()
        state_dirty = True
    if not item.get("path"):
        # Older scan entries only stored the filename. Backfill the full path
        # once so the review header can always show it.
        path = ""
        if isinstance(preview, dict):
            path = str((preview.get("scene") or {}).get("path") or "")
        if not path:
            try:
                path = scene_path(get_scene(
                    stash_graphql_url(connection), scene_id,
                    float((load_config().get("orchestrator")
                           or {}).get("timeout_seconds", 45))))
            except Exception as exc:
                log(f"could not backfill path for scene {scene_id}: {exc}")
        if path:
            item["path"] = path
            state_dirty = True
    override = load_scene_overrides().get(scene_id)
    if isinstance(preview, dict) and isinstance(override, dict):
        scene = override.get("scene")
        if isinstance(scene, dict):
            preview = dict(preview)
            scene = dict(scene)
            if override.get("thumbnail"):
                scene["thumbnail"] = override["thumbnail"]
            if override.get("thumbnail_pending"):
                preview["thumbnail_pending"] = True
            preview["scene"] = scene
            # Keep the in-memory state consistent so ensure_dig_status and
            # later saves keep the cleared values too.
            item["preview"] = preview
    if preview and ensure_dig_status(connection, preview):
        state_dirty = True
    if state_dirty:
        save_scan_state(state)
    return {
        "id": scene_id,
        "status": item.get("status"),
        "title": item.get("title"),
        "file": item.get("file"),
        "path": item.get("path") or "",
        "preview": review_preview_for_ui(preview) if preview else None,
        "scan_error": item.get("error") or "",
        "apply_history": read_apply_history(scene_id, 10),
    }


def reset_all(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Clear the entire review state: items, applied and ignored history.

    Running queue workers are stopped so nothing writes into the state being
    discarded, then fresh workers are started for both lanes.  The UI warns
    before this happens when a lane is busy.
    """
    state = load_scan_state()
    if (state.get("status") in ("running", "stopping")
            and pid_alive(state.get("pid"))):
        raise core.OrchestratorError(
            "stop the scan before using Reset all")
    stopped: Dict[str, Any] = {}
    for lane in QUEUE_LANES:
        info = _stop_queue_worker(lane)
        if info["stopped"]:
            stopped[lane] = {
                "pid": info["pid"], "forced": info["forced"],
            }
    for path in (SCAN_STATE_PATH, APPLIED_PATH, SKIPPED_PATH, DELETED_PATH,
                 QUEUE_PATH, SCENE_OVERRIDES_PATH):
        try:
            if path.exists():
                shutil.copyfile(path, path.with_suffix(path.suffix + ".before-reset"))
                path.unlink()
        except OSError as exc:
            log(f"could not reset {path}: {exc}")
            raise core.OrchestratorError(f"could not reset review state: {exc}")
    # Cached candidate images belong to the review being discarded.
    try:
        for cached in IMAGE_CACHE_DIR.glob("*.uu"):
            cached.unlink()
    except OSError as exc:
        log(f"could not clear image cache: {exc}")
    # Start both lanes fresh; empty lanes wait up to their idle timeout before
    # exiting, so a worker from before the reset is never reused.
    started = queue_start(connection, {})
    log(f"reset all review state; stopped runners={sorted(stopped)}")
    return {"reset": True, "stopped": stopped, "queue": started}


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
    mark_scene_status(scene_id, status, kept=bool(args.get("kept")))
    return {"scene_id": scene_id, "status": status,
            "kept": bool(args.get("kept"))}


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
    config = load_config()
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
        item["status"] = "deleted"
        item["deleted_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_deleted_ids(load_deleted_ids() | {scene_id})
    save_skipped_ids(load_skipped_ids() - {scene_id})
    save_scan_state(state)
    # Drop queued jobs for a scene that no longer exists; applying to it would
    # only produce a failed job in the history.
    queue = load_queue()
    before_jobs = len(queue.get("jobs") or [])
    queue["jobs"] = [
        job for job in queue.get("jobs") or []
        if not (str(job.get("sceneId") or "") == scene_id
                and job.get("status") == "queued")
    ]
    if len(queue["jobs"]) != before_jobs:
        save_queue(queue)
    clear_scene_override(scene_id)
    append_apply_history({
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scene_id": scene_id,
        "action": "delete",
        "delete_file": delete_file,
        "delete_generated": delete_generated,
    })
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


def uuencode_image(data: bytes, name: str = "image") -> str:
    """uuencode bytes as ASCII text, framed with ``begin``/``end`` lines."""
    lines = [f"begin 644 {name or 'image'}"]
    for offset in range(0, len(data), 45):
        chunk = data[offset:offset + 45]
        lines.append(binascii.b2a_uu(chunk).decode("ascii").rstrip("\n"))
    lines.append("`")
    lines.append("end")
    return "\n".join(lines) + "\n"


def uudecode_image(text: str) -> bytes:
    """Decode a ``begin``/``end`` uuencoded block back to bytes."""
    chunks: List[bytes] = []
    started = False
    for line in text.splitlines():
        if not started:
            started = line.startswith("begin ")
            continue
        if line == "end" or line.strip() in ("", "`"):
            break
        try:
            chunks.append(binascii.a2b_uu(line.encode("ascii")))
        except (binascii.Error, ValueError):
            break
    return b"".join(chunks)


def image_mime_type(data: bytes) -> str:
    """Sniff the MIME type of an image so the data URL needs no metadata."""
    if not data:
        return ""
    for magic, mime in (
            (b"\x89PNG\r\n\x1a\n", "image/png"),
            (b"\xff\xd8\xff", "image/jpeg"),
            (b"GIF87a", "image/gif"),
            (b"GIF89a", "image/gif"),
            (b"BM", "image/bmp")):
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp":
        return "image/avif" if data[8:12] in (b"avif", b"avis") else "image/heic"
    head = data[:512].lstrip().lower()
    if head.startswith(b"<svg") or b"<svg" in head[:256]:
        return "image/svg+xml"
    return ""


def image_data_url(data: bytes) -> str:
    mime = image_mime_type(data)
    if not mime:
        return ""
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def image_cache_key(args: Dict[str, Any]) -> str:
    """Stable key for one candidate image.

    The key covers the scene, the scraper and the chosen result only, so the
    review pane, the candidate thumbnails and later reloads all find the same
    cached copy.  It is computed from the raw arguments (before scraper ids are
    aliased) so the UI and the backend always agree on it.
    """
    parts = {
        "scene": str(args.get("scene_id") or "-"),
        "scraper": str(args.get("scraper") or ""),
        "title": str(args.get("title") or ""),
        "url": str(args.get("url") or ""),
        "result_index": _as_int(args.get("result_index")),
        "result_url": str(args.get("result_url") or ""),
        "generic": bool(args.get("generic")),
        "url_only": bool(args.get("url_only")),
    }
    digest = hashlib.sha256(
        json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()
    return digest[:32]


def image_cache_path(key: str) -> Path:
    return IMAGE_CACHE_DIR / f"{key}.uu"


def load_cached_image(key: str) -> str:
    """Return the cached image as a data URL, or "" when there is no copy."""
    if not key or not re.fullmatch(r"[0-9a-f]{32}", key):
        return ""
    try:
        text = image_cache_path(key).read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return ""
    return image_data_url(uudecode_image(text))


def prune_image_cache(max_files: int = IMAGE_CACHE_MAX_FILES) -> None:
    """Keep the uuencoded image cache bounded by dropping the oldest entries."""
    try:
        files = sorted(IMAGE_CACHE_DIR.glob("*.uu"),
                       key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return
    for stale in files[max_files:]:
        try:
            stale.unlink()
        except OSError:
            pass


def store_cached_image(key: str, data_url: str, prune: bool = True) -> bool:
    """Persist one candidate image as a uuencoded text file."""
    match = re.match(r"^data:([^;,]+);base64,(.*)$", str(data_url or ""), re.S)
    if not key or not match:
        return False
    try:
        data = base64.b64decode(match.group(2), validate=False)
    except (binascii.Error, ValueError):
        return False
    if not data or len(data) > IMAGE_CACHE_MAX_BYTES:
        return False
    # Trust the bytes, not the response's content type: an HTML error page
    # served with image/jpeg must not be cached as a thumbnail.
    mime = image_mime_type(data)
    if not mime:
        return False
    extension = {
        "image/jpeg": "jpg", "image/png": "png", "image/gif": "gif",
        "image/webp": "webp", "image/avif": "avif", "image/bmp": "bmp",
        "image/svg+xml": "svg", "image/heic": "heic",
    }.get(mime, "img")
    try:
        IMAGE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        target = image_cache_path(key)
        temp = target.with_suffix(f".tmp-{os.getpid()}-{threading.get_ident()}")
        temp.write_text(uuencode_image(data, f"image.{extension}"),
                        encoding="ascii")
        os.replace(temp, target)
    except OSError as exc:
        log(f"image cache write failed for {key}: {exc}")
        return False
    if prune:
        prune_image_cache()
    return True


def download_image_data_url(url: str, timeout: float,
                            referer: str = "") -> str:
    """Download an image and return it as a base64 data URL (or "")."""
    url = str(url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        return ""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0 Safari/537.36"),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    data = core.http_bytes(url, timeout=timeout, headers=headers,
                           max_bytes=IMAGE_CACHE_MAX_BYTES)
    return image_data_url(data)


def candidate_image(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Return one candidate's image as a data URL, cached as uuencoded text.

    The cache lives in ``image-cache/<key>.uu`` beside the plugin state.  A
    cached copy is returned without touching the scraper or the site.  On a
    miss the image URL stored with the preview is downloaded first (cheap, no
    scraper run) and only then the scraper is asked again.
    """
    base_url = stash_graphql_url(connection)
    scraper_id = str(args.get("scraper") or "")
    title = str(args.get("title") or "")
    url = args.get("url")
    url_only = bool(args.get("url_only"))
    scene_id = str(args.get("scene_id") or "")
    key = image_cache_key(args)
    cached = load_cached_image(key)
    if cached:
        log(f"candidate image scene={scene_id or '-'} scraper={scraper_id} "
            f"served from cache")
        return {"image": cached, "cached": True, "key": key}
    if scraper_id:
        scraper_id, url = canonical_scraper(base_url, scraper_id, url)
    if not scraper_id:
        raise core.OrchestratorError("scraper is required")
    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    result_index = int(args.get("result_index") or 0)
    result_url = args.get("result_url")
    generic = bool(args.get("generic")) or scraper_id == "generic-url"
    referer = str(url or args.get("image_url") or "")

    # The preview already knows the scraper's image URL: download that before
    # paying for another scrape.
    image_url = str(args.get("image_url") or "").strip()
    if image_url:
        try:
            data_url = download_image_data_url(
                image_url, min(timeout, IMAGE_DOWNLOAD_TIMEOUT), referer)
        except Exception as exc:
            data_url = ""
            log(f"candidate image scene={scene_id or '-'} scraper={scraper_id} "
                f"download failed: {exc}")
        if data_url:
            store_cached_image(key, data_url)
            return {"image": data_url, "cached": False, "key": key}

    if generic:
        scene = generic_scene(str(url or ""), timeout)
        error = ""
    else:
        scenes, error, _ = core.scrape_scene_results(
            base_url, scraper_id, "" if url_only else title, url, timeout,
            include_image=True)
        scene = core.choose_scene(scenes, result_index, result_url)
    if not scene:
        # A scraper can return its metadata without a downloadable image, or
        # time out while fetching one.  That must not fail the preview: the UI
        # already renders a "no image" placeholder when this is empty.
        log(
            f"candidate image scene={args.get('scene_id') or '-'} "
            f"scraper={scraper_id} unavailable: {error or 'empty'}")
        return {"image": "", "error": error or "empty", "key": key}
    image = str(scene.get("image") or "")
    if image.startswith("data:"):
        store_cached_image(key, image)
        return {"image": image, "cached": False, "key": key}
    if image:
        try:
            data_url = download_image_data_url(
                image, min(timeout, IMAGE_DOWNLOAD_TIMEOUT), referer)
        except Exception as exc:
            data_url = ""
            log(f"candidate image scene={scene_id or '-'} scraper={scraper_id} "
                f"scrape image download failed: {exc}")
        if data_url:
            store_cached_image(key, data_url)
            return {"image": data_url, "cached": False, "key": key}
        # Keep the bare URL so the browser can still try it directly.
        return {"image": image, "cached": False, "key": key}
    log(
        f"candidate image scene={args.get('scene_id') or '-'} "
        f"scraper={scraper_id} returned no image")
    return {"image": "", "key": key}


def candidate_images(connection: Dict[str, Any],
                     args: Dict[str, Any]) -> Dict[str, Any]:
    """Return cached images for many candidates in one call.

    The cache is read for every candidate first, so a warm preview paints its
    thumbnails immediately.  With ``fetch`` the missing images are then
    downloaded from the URLs already stored with the preview, in parallel and
    capped at ``limit`` (and at the configured timeout) per call.
    """
    items = args.get("candidates") or []
    scene_id = str(args.get("scene_id") or "")
    fetch = bool(args.get("fetch"))
    try:
        limit = int(args.get("limit") if args.get("limit") is not None
                    else IMAGE_CACHE_LIMIT)
    except (TypeError, ValueError):
        limit = IMAGE_CACHE_LIMIT
    limit = max(0, min(limit, IMAGE_CACHE_LIMIT))
    timeout = IMAGE_DOWNLOAD_TIMEOUT
    entries: List[Dict[str, Any]] = []
    missing: List[Dict[str, Any]] = []
    for index, item in enumerate(items if isinstance(items, list) else []):
        if not isinstance(item, dict):
            continue
        payload = dict(item)
        payload["scene_id"] = str(payload.get("scene_id") or scene_id)
        key = image_cache_key(payload)
        image = load_cached_image(key)
        entry = {"index": index, "key": key, "image": image}
        entries.append(entry)
        image_url = str(payload.get("image_url") or "")
        if (not image and fetch and len(missing) < limit
                and re.match(r"^https?://", image_url, re.I)):
            missing.append({
                "entry": entry,
                "image_url": image_url,
                "referer": str(payload.get("url") or ""),
            })

    fetched = 0
    if missing:
        def download(task: Dict[str, Any]) -> str:
            try:
                return download_image_data_url(
                    task["image_url"], timeout, task["referer"])
            except Exception as exc:
                log(f"candidate images scene={scene_id or '-'} "
                    f"#{task['entry']['index']} download failed: {exc}")
                return ""

        # Candidate images are independent; fetching four at a time turns a
        # stack of 10s timeouts into roughly one timeout's worth of waiting.
        workers = min(4, len(missing))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(download, task): task for task in missing}
            for future in as_completed(futures):
                task = futures[future]
                data_url = future.result()
                if not data_url:
                    continue
                if store_cached_image(task["entry"]["key"], data_url,
                                      prune=False):
                    task["entry"]["image"] = data_url
                    fetched += 1
        if fetched:
            prune_image_cache()
    return {"images": entries, "fetched": fetched}


def screenshot_probe(base_url: str, scene_id: str,
                     timeout: float) -> Dict[str, str]:
    """Read the live cover image's ETag from Stash.

    Stash serves ``/scene/<id>/screenshot`` with an immutable cache and an
    ETag that changes whenever the cover changes.  Stash v0.32 reports
    ``paths.screenshot`` as a URL rather than a file path, so the ETag is the
    only reliable way to tell that a queued screenshot job has landed.
    """
    parts = urllib.parse.urlsplit(base_url)
    url = (f"{parts.scheme}://{parts.netloc}/scene/{scene_id}/screenshot"
           f"?probe={time.time_ns()}")
    # Stash is local: never route the probe through the external proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, method="GET")
    try:
        with opener.open(request, timeout=timeout) as response:
            etag = str(response.headers.get("ETag") or "").strip().strip('"')
            length = str(response.headers.get("Content-Length") or "")
            return {"etag": etag, "length": length, "error": ""}
    except Exception as exc:
        return {"etag": "", "length": "", "error": str(exc)}


def screenshot_job_status(base_url: str, job_id: str,
                          timeout: float) -> str:
    """Stash job status for a screenshot job ("" when unknown/pruned)."""
    if not job_id:
        return ""
    result = core.graphql(
        base_url,
        "query($input: FindJobInput!) { findJob(input:$input) { status } }",
        {"input": {"id": job_id}}, timeout=timeout)
    if result.get("errors"):
        return ""
    job = (result.get("data") or {}).get("findJob") or {}
    return str(job.get("status") or "")


def screenshot_token(probe: Dict[str, Any], fallback: int) -> int:
    """Stable cache key for one image version (the ETag when available)."""
    etag = str(probe.get("etag") or "")
    hex_digits = re.sub(r"[^0-9a-fA-F]", "", etag)
    if len(hex_digits) >= 8:
        return int(hex_digits[:16], 16)
    return int(fallback)


def thumbnail_url(scene_id: str, token: int) -> str:
    return f"/scene/{scene_id}/screenshot?t={token}"


def thumbnail_state(source: Dict[str, Any]) -> Dict[str, Any]:
    """Generation fields stored on a preview or a scene override."""
    if not isinstance(source, dict):
        return {}
    try:
        started = float(source.get("thumbnail_generated_at") or 0.0)
    except (TypeError, ValueError):
        started = 0.0
    return {
        "started": started,
        "pending": bool(source.get("thumbnail_pending")),
        "job": str(source.get("thumbnail_job") or ""),
        "etag_before": str(source.get("thumbnail_etag_before") or ""),
    }


def stored_thumbnail_state(scene_id: str) -> Dict[str, Any]:
    """Merged screenshot-generation state for a scene (review + overrides)."""
    scene_id = str(scene_id or "")
    merged = {
        "started": 0.0, "pending": False, "job": "",
        "etag_before": "", "image": "",
    }
    if not scene_id:
        return merged
    item = (load_scan_state().get("items") or {}).get(scene_id)
    preview = item.get("preview") if isinstance(item, dict) else None
    if isinstance(preview, dict):
        fields = thumbnail_state(preview)
        merged["started"] = max(merged["started"], fields["started"])
        merged["pending"] = merged["pending"] or fields["pending"]
        merged["job"] = merged["job"] or fields["job"]
        merged["etag_before"] = merged["etag_before"] or fields["etag_before"]
        merged["image"] = str((preview.get("scene") or {}).get("thumbnail") or "")
    override = load_scene_overrides().get(scene_id)
    if isinstance(override, dict):
        fields = thumbnail_state(override)
        merged["started"] = max(merged["started"], fields["started"])
        merged["pending"] = merged["pending"] or fields["pending"]
        merged["job"] = merged["job"] or fields["job"]
        merged["etag_before"] = merged["etag_before"] or fields["etag_before"]
        merged["image"] = merged["image"] or str(override.get("thumbnail") or "")
    return merged


def generate_scene_screenshot(base_url: str, scene_id: str, timeout: float,
                              at: Optional[float] = None) -> Dict[str, Any]:
    """Regenerate a scene's image from the video.

    Stash queues screenshot generation as a background job, so the new image
    is usually not servable yet.  ``ready`` is only true when the cover ETag
    already changed; otherwise callers poll ``thumbnail_status`` with the
    returned ``job_id``/``etag_before`` until the image lands.
    """
    started = time.time()
    before = screenshot_probe(base_url, scene_id, timeout)
    result = core.graphql(
        base_url,
        "mutation($id:ID!, $at:Float) { sceneGenerateScreenshot(id:$id, at:$at) }",
        {"id": scene_id, "at": at}, timeout=timeout)
    if result.get("errors"):
        raise core.OrchestratorError(
            "sceneGenerateScreenshot failed: "
            + json.dumps(result["errors"]))
    job_id = str((result.get("data") or {}).get("sceneGenerateScreenshot") or "")
    after = screenshot_probe(base_url, scene_id, timeout)
    etag_before = str(before.get("etag") or "")
    etag_after = str(after.get("etag") or "")
    changed = bool(etag_before and etag_after and etag_after != etag_before)
    # While pending, keep showing the previous version's stable URL; once the
    # ETag changes the URL changes with it, so the browser cannot reuse the
    # old cover from its immutable cache.
    token = screenshot_token(
        after if changed else before, int(started * 1_000_000_000))
    return {
        "image": thumbnail_url(scene_id, token),
        "ready": changed,
        "job_id": job_id,
        "started": started,
        "etag_before": etag_before,
    }


def store_thumbnail(scene_id: str, image_url: str, started: float,
                    pending: Optional[bool] = None,
                    job_id: Optional[str] = None,
                    etag_before: Optional[str] = None) -> None:
    """Persist a thumbnail (and its generation state) so reloads stay fresh."""
    scene_id = str(scene_id or "")
    if not scene_id:
        return
    state = load_scan_state()
    item = (state.get("items") or {}).get(scene_id)
    changed = False
    if isinstance(item, dict) and isinstance(item.get("preview"), dict):
        preview = item["preview"]
        preview["thumbnail_generated_at"] = float(started or 0.0)
        if pending is not None:
            preview["thumbnail_pending"] = bool(pending)
        if job_id is not None:
            preview["thumbnail_job"] = str(job_id)
        if etag_before is not None:
            preview["thumbnail_etag_before"] = str(etag_before)
        if image_url:
            scene = preview.setdefault("scene", {})
            if isinstance(scene, dict):
                scene["thumbnail"] = image_url
        changed = True
    if changed:
        save_scan_state(state)
    overrides = load_scene_overrides()
    override = overrides.get(scene_id)
    if isinstance(override, dict):
        override["thumbnail_generated_at"] = float(started or 0.0)
        if pending is not None:
            override["thumbnail_pending"] = bool(pending)
        if job_id is not None:
            override["thumbnail_job"] = str(job_id)
        if etag_before is not None:
            override["thumbnail_etag_before"] = str(etag_before)
        if image_url:
            override["thumbnail"] = image_url
        save_scene_overrides(overrides)


def generate_thumbnail(connection: Dict[str, Any],
                       args: Dict[str, Any]) -> Dict[str, Any]:
    """Generate a fresh scene thumbnail from the video."""
    base_url = stash_graphql_url(connection)
    scene_id = str(args.get("scene_id") or "")
    if not scene_id:
        raise core.OrchestratorError("scene_id is required")
    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    at = args.get("at")
    if at is not None:
        try:
            at = float(at)
        except (TypeError, ValueError):
            at = None
    # A screenshot job that is still queued or running is reused instead of
    # queueing another one: Stash runs jobs one at a time, so clicking again
    # while a dig/apply holds the slot would only stack duplicate jobs.
    existing = stored_thumbnail_state(scene_id)
    if at is None and existing["pending"] and existing["job"]:
        running = screenshot_job_status(
            base_url, existing["job"], timeout)
        if running in ("READY", "RUNNING"):
            image_url = thumbnail_url(
                scene_id,
                screenshot_token({"etag": existing["etag_before"]},
                                 int(existing["started"] * 1_000_000_000)))
            log(f"generate thumbnail scene={scene_id} reusing queued job "
                f"{existing['job']} status={running}")
            return {
                "scene_id": scene_id,
                "at": at,
                "image": image_url,
                "ready": False,
                "pending": True,
                "screenshot_id": existing["job"],
                "job_status": running,
                "reused": True,
            }
    payload = generate_scene_screenshot(base_url, scene_id, timeout, at)
    image_url = payload["image"]
    # Store the job id and the pre-generation ETag even while the job is
    # still queued so ``thumbnail_status`` can detect when the new image
    # lands, and only replace the stored thumbnail once it is ready.
    store_thumbnail(scene_id, image_url if payload["ready"] else "",
                    payload["started"], pending=not payload["ready"],
                    job_id=payload["job_id"],
                    etag_before=payload["etag_before"])
    log(f"generate thumbnail scene={scene_id} at={at} "
        f"ready={payload['ready']} job={payload['job_id'] or '-'} "
        f"etag_before={payload['etag_before'] or '-'} url={image_url}")
    return {
        "scene_id": scene_id,
        "at": at,
        "image": image_url,
        "ready": payload["ready"],
        "pending": not payload["ready"],
        "screenshot_id": payload["job_id"],
    }


def thumbnail_status(connection: Dict[str, Any],
                     args: Dict[str, Any]) -> Dict[str, Any]:
    """Report whether a queued screenshot job has updated the cover."""
    base_url = stash_graphql_url(connection)
    scene_id = str(args.get("scene_id") or "")
    if not scene_id:
        raise core.OrchestratorError("scene_id is required")
    config = load_config()
    timeout = float((config.get("orchestrator") or {}).get(
        "timeout_seconds", 45))
    stored = stored_thumbnail_state(scene_id)
    started = stored["started"]
    pending = stored["pending"]
    job_id = stored["job"]
    etag_before = stored["etag_before"]
    stored_image = stored["image"]
    probe = screenshot_probe(base_url, scene_id, timeout)
    etag = str(probe.get("etag") or "")
    status = screenshot_job_status(base_url, job_id, timeout)
    changed = bool(etag_before and etag and etag != etag_before)
    ready = (not pending) or changed or status in (
        "FINISHED", "CANCELLED", "FAILED")
    waited = max(0.0, time.time() - started) if started else 0.0
    if (pending and not ready and not status and waited > 1800):
        # Stash purges finished job records.  Stop polling rather than spin
        # forever; if the image was regenerated the ETag already told us.
        # Give a queued job half an hour: screenshots wait behind any running
        # apply or dig on Stash's single job slot.
        ready = True
    if ready:
        image = thumbnail_url(scene_id, screenshot_token(probe, time.time_ns()))
        if pending or (stored_image and stored_image != image):
            store_thumbnail(scene_id, image, started, pending=False)
    else:
        image = thumbnail_url(
            scene_id,
            screenshot_token({"etag": etag_before},
                             int(started * 1_000_000_000)))
    return {
        "scene_id": scene_id,
        "image": image,
        "ready": ready,
        "pending": pending and not ready,
        "job_status": status,
        "waited": round(waited, 1),
    }


def refresh_stored_scene(base_url: str, scene_id: str,
                         timeout: float) -> None:
    """Refresh the review's stored copy after a write to Stash.

    Applied items stay in the review list, so the stored preview must reflect
    what Stash now has or going back shows the pre-apply snapshot. The cover URL
    is re-keyed to the current ETag so a cached pre-apply image is not reused.
    """
    scene_id = str(scene_id or "")
    if not scene_id:
        return
    try:
        state = load_scan_state()
        item = (state.get("items") or {}).get(scene_id)
        if not isinstance(item, dict):
            return
        scene = compact_scene(get_scene(base_url, scene_id, timeout))
        probe = screenshot_probe(base_url, scene_id, timeout)
        scene["thumbnail"] = thumbnail_url(
            scene_id, screenshot_token(probe, time.time_ns()))
        preview = item.get("preview")
        if isinstance(preview, dict):
            preview["scene"] = scene
            preview["thumbnail_pending"] = False
            preview.pop("thumbnail_job", None)
            preview.pop("thumbnail_etag_before", None)
            preview.pop("thumbnail_generated_at", None)
        item["title"] = str(scene.get("title") or item.get("title") or "")
        save_scan_state(state)
        log(f"stored preview refreshed scene={scene_id} "
            f"title={item['title'][:80]!r}")
    except Exception as exc:
        # Bookkeeping must never fail an otherwise successful apply.
        log(f"could not refresh stored preview scene={scene_id}: {exc}")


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


def scene_metadata_dump(base_url: str, scene_id: str,
                        timeout: float) -> Dict[str, Any]:
    """Return the full scene metadata that an apply can change."""
    scene = get_scene(base_url, scene_id, timeout)
    studio = scene.get("studio") or {}
    files = [
        str(entry.get("path")) for entry in scene.get("files") or []
        if isinstance(entry, dict) and entry.get("path")
    ]

    def named(entries: Any) -> List[Dict[str, str]]:
        return sorted(
            (
                {"id": str(entry.get("id") or ""),
                 "name": str(entry.get("name") or "")}
                for entry in entries or []
                if isinstance(entry, dict)
            ),
            key=lambda entry: (entry["name"].casefold(), entry["id"]),
        )

    return {
        "id": str(scene.get("id") or scene_id),
        "title": str(scene.get("title") or ""),
        "code": str(scene.get("code") or ""),
        "date": scene.get("date"),
        "details": str(scene.get("details") or ""),
        "organized": bool(scene.get("organized")),
        "urls": [str(url) for url in scene.get("urls") or [] if url],
        "files": files,
        "studio": {
            "id": str(studio.get("id") or ""),
            "name": str(studio.get("name") or ""),
        },
        "performers": named(scene.get("performers")),
        "tags": named(scene.get("tags")),
        "stash_ids": scene.get("stash_ids") or [],
    }


def log_scene_metadata(stage: str, base_url: str, scene_id: str,
                       timeout: float) -> None:
    """Log a before/after metadata dump without ever failing the apply."""
    if not scene_id:
        return
    try:
        data = scene_metadata_dump(base_url, scene_id, timeout)
    except Exception as exc:
        log(f"apply scene={scene_id} metadata {stage}: unavailable ({exc})")
        return
    log(
        f"apply scene={scene_id} metadata {stage}: "
        f"{json.dumps(data, ensure_ascii=False, sort_keys=True)}"
    )


def log_apply_changes(scene_id: str, changes: Dict[str, Any]) -> None:
    """Log the added, updated and removed values in one place."""
    added_keys = ("urls_added", "tags_added", "performers_added")
    removed_keys = ("urls_removed", "tags_removed", "performers_removed")
    updated_keys = (
        "title", "code", "date", "details", "studio", "cover_updated",
        "cover_removed", "organized", "filename_only",
    )
    summary = {
        "added": {key: changes[key] for key in added_keys if changes.get(key)},
        "updated": {key: changes[key] for key in updated_keys if key in changes},
        "removed": {
            key: changes[key] for key in removed_keys if changes.get(key)
        },
    }
    log(
        f"apply scene={scene_id} changes: "
        f"{json.dumps(summary, ensure_ascii=False, sort_keys=True)}"
    )


def stored_preview_candidate(scene_id: str, scraper_id: str,
                             result_index: int,
                             result_url: Optional[str]) -> Dict[str, Any]:
    """Return the reviewed candidate for a scene, if the scan state has one.

    Applies normally re-scrape so they write fresh values.  When a scraper is
    temporarily unavailable (for example an HTTP 429 rate limit), applying the
    result the reviewer actually saw is better than failing the whole job.
    """
    state = load_scan_state()
    item = (state.get("items") or {}).get(str(scene_id)) or {}
    preview = item.get("preview") or {}
    wanted = {core.scraper_id_alias(str(scraper_id or ""))}
    fallback: Dict[str, Any] = {}
    for candidate in preview.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        current = core.scraper_id_alias(
            str(candidate.get("scraper") or ""))
        if current not in wanted:
            continue
        if result_url and str(candidate.get("result_url") or "") == result_url:
            return candidate
        if int(candidate.get("result_index") or 0) == result_index:
            fallback = fallback or candidate
    return fallback


def preview_drift_warnings(scene: Dict[str, Any], reviewed: Dict[str, Any],
                           fields: set, extra_urls: List[str],
                           manual_values: Dict[str, str],
                           manual_studio: str,
                           existing: Optional[Dict[str, Any]] = None
                           ) -> List[str]:
    """Warn when the fresh apply scrape changes values the reviewer never saw.

    A scraper update (or a rescan) can change what a re-scrape returns after
    the item was reviewed.  Tags and performers are not checked here: apply
    writes exactly the list the reviewer approved, so a fresh scrape cannot
    introduce them.  URLs and scalars are still re-read from the scrape, so a
    changed value inside a selected block would be written unseen.  The
    ``preview_rev`` check catches a replaced preview; this catches the
    remaining gap without blocking the apply.
    """
    if not reviewed:
        return []
    existing = existing or {}
    warnings: List[str] = []
    if "urls" in fields:
        before = {str(value).strip() for value in reviewed.get("urls") or []
                  if value}
        before.update(str(value).strip()
                      for value in existing.get("urls") or [] if value)
        extra = {str(value).strip() for value in extra_urls}
        added = [
            str(value).strip() for value in scene.get("urls") or []
            if value and str(value).strip() not in before
            and str(value).strip() not in extra]
        if added:
            warnings.append(
                "new URLs not in the reviewed preview: "
                + ", ".join(added)[:200])
    for field in ("title", "code", "date", "details"):
        if field not in fields or field in manual_values:
            continue
        before = str(reviewed.get(field) or "").strip()
        after = str(scene.get(field) or "").strip()
        if before and after and after != before:
            warnings.append(f"{field} changed since review: "
                            f"{before!r} -> {after!r}"[:240])
    if "studio" in fields and not manual_studio:
        before = str((reviewed.get("studio") or {}).get("name") or "").strip()
        after = str((scene.get("studio") or {}).get("name") or "").strip()
        if (before and after
                and core.name_key(before) != core.name_key(after)):
            warnings.append(f"studio changed since review: "
                            f"{before!r} -> {after!r}"[:240])
    return warnings


def apply_selected(connection: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    base_url = stash_graphql_url(connection)
    scene_id = str(args.get("scene_id") or "")
    scraper_id = str(args.get("scraper") or "")
    title = str(args.get("title") or "")
    url = args.get("url")
    if scraper_id:
        scraper_id, url = canonical_scraper(base_url, scraper_id, url)
        if scraper_id in core.UTILITY_SCRAPERS:
            raise core.OrchestratorError(
                f"{scraper_id} is a Stash helper, not a scrape source")
    fields = {str(field) for field in args.get("fields") or []}
    # Tags and performers are applied as an exact list: the UI resolves the
    # reviewed result (current + candidate - removals + manual additions) and
    # sends the final names. The backend replaces the scene's list, so values
    # the reviewer never saw can never be written. ``None`` means the payload
    # predates this contract (an old queued job or a cached UI bundle); the
    # block is left untouched rather than clearing the scene.
    explicit_performers = (
        [" ".join(str(value).split()) for value in args.get("performers") or []
         if str(value).strip()]
        if args.get("performers") is not None else None
    )
    explicit_tags = (
        [" ".join(str(value).split()) for value in args.get("tags") or []
         if str(value).strip()]
        if args.get("tags") is not None else None
    )
    exclude_studio = bool(args.get("exclude_studio"))
    ignore_existing_urls = bool(args.get("ignore_existing_urls"))
    url_only = bool(args.get("url_only"))
    filename_only = bool(args.get("filename_only"))
    delete_urls = {
        str(value) for value in args.get("delete_urls") or [] if value
    }
    extra_urls = [
        str(value).strip()
        for value in args.get("extra_urls") or []
        if re.match(r"^https?://", str(value).strip(), re.I)
    ]
    manual_studio = " ".join(
        str(args.get("manual_studio") or "").split())
    # Keep Current can clear a field, so empty manual values are meaningful
    # there while normal applies keep falling back to the scraper value.
    allow_empty_manual = bool(args.get("allow_empty_manual"))
    clear_studio = bool(args.get("clear_studio"))
    manual_values: Dict[str, str] = {}
    raw_manual_values = args.get("manual_values") or {}
    if isinstance(raw_manual_values, dict):
        for key in ("title", "code", "details", "date", "studio"):
            if key not in raw_manual_values:
                continue
            value = raw_manual_values.get(key)
            if isinstance(value, str) and allow_empty_manual and key == "details":
                value = value.strip()
            else:
                value = " ".join(str(value or "").split())
            if value or allow_empty_manual:
                manual_values[key] = value
    if manual_values.get("studio"):
        manual_studio = manual_values["studio"]
    clear_cover = bool(args.get("clear_cover"))
    if extra_urls:
        fields.add("urls")
    if manual_studio:
        fields.add("studio")
    if clear_studio:
        fields.add("studio")
    for key in manual_values:
        fields.add(key)
    manual_only = bool(
        manual_values or extra_urls or manual_studio or clear_studio
        or delete_urls or explicit_performers is not None
        or explicit_tags is not None)
    organized_only = bool(args.get("organized")) and not fields
    keep_as_is = bool(args.get("keep_as_is"))
    # Keep Current without organising: snapshot and log the pass, but leave the
    # scene exactly as it is (no sceneUpdate at all).
    keep_only = keep_as_is and not fields and not organized_only
    log(
        "apply request "
        f"scene={scene_id} scraper={scraper_id or '-'} "
        f"fields={sorted(fields)} "
        f"performers={explicit_performers} tags={explicit_tags} "
        f"extra_urls={extra_urls} manual_studio={manual_studio!r} "
        f"manual_values={manual_values} clear_cover={clear_cover} "
        f"exclude_studio={exclude_studio} organized={bool(args.get('organized'))}"
    )
    if not scene_id or (
            not scraper_id and not organized_only and not keep_only
            and not manual_only):
        raise core.OrchestratorError(
            "scene_id and scraper are required unless applying manual values")
    expected_rev = str(args.get("preview_rev") or "")
    if expected_rev:
        stored_item = ((load_scan_state().get("items") or {})
                       .get(scene_id) or {})
        stored_preview = stored_item.get("preview") or {}
        stored_rev = str(stored_preview.get("rev") or "")
        if stored_rev != expected_rev:
            log(f"apply rejected scene={scene_id} stale preview "
                f"expected={expected_rev} stored={stored_rev or '-'}")
            raise core.OrchestratorError(
                "This apply was queued from an older review snapshot "
                "(a new scan or dig has replaced it). Review the scene and "
                "apply again.")
    config = load_config()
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

    log_scene_metadata("before", base_url, scene_id, timeout)

    if organized_only or keep_only:
        # Keep Current: no scraper result is written.  The reviewer chooses
        # whether an unorganised scene is organised as part of the pass
        # (organized_only) or left untouched (keep_only).  Either way the scene
        # is snapshotted and the pass logged so History can undo it and return
        # the scene to review.
        before = scene_existing(base_url, scene_id, timeout).get("before") or {}
        update = {"id": scene_id}
        changes: Dict[str, Any] = {}
        if organized_only:
            update["organized"] = True
            mutation = """
              mutation($input: SceneUpdateInput!) {
                sceneUpdate(input: $input) { id }
              }
            """
            result = core.graphql(
                base_url, mutation, {"input": update}, timeout=timeout)
            if result.get("errors"):
                raise core.OrchestratorError(
                    "sceneUpdate failed: " + json.dumps(result["errors"]))
            log(f"organized scene={scene_id} keep_as_is={keep_as_is}")
            changes = {"organized": True}
        else:
            log(f"kept scene without organising scene={scene_id}")
        log_apply_changes(scene_id, changes)
        log_scene_metadata("after", base_url, scene_id, timeout)
        append_apply_history({
            "ts": _now(),
            "scene_id": scene_id,
            "scraper": "",
            "action": "keep" if keep_as_is else "apply",
            "organized_only": organized_only,
            "fields": [],
            "before": before,
            "changes": changes,
            "update": update,
        })
        clear_scene_override(scene_id)
        # Keep the review's stored copy in sync with Stash.
        refresh_stored_scene(base_url, scene_id, timeout)
        return {
            "scene_id": scene_id,
            "scraper": scraper_id,
            "action": "keep" if keep_as_is else "apply",
            "fields": [],
            "changes": changes,
            "update": update,
            "cover_updated": False,
            "organized": organized_only,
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
        if not scene:
            stored = stored_preview_candidate(
                scene_id, scraper_id, result_index, result_url)
            if stored:
                scene = stored
                log(
                    f"apply scrape failed scene={scene_id} "
                    f"scraper={scraper_id} ({error or 'empty'}); "
                    "using the stored preview candidate")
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
    warnings: List[str] = []
    if scraper_id:
        reviewed = stored_preview_candidate(
            scene_id, scraper_id, result_index, result_url)
        warnings = preview_drift_warnings(
            scene, reviewed, fields, extra_urls, manual_values,
            manual_studio, existing_ids())
        if warnings:
            log(f"apply warning scene={scene_id} scraper={scraper_id} "
                + " | ".join(warnings))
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
        manual_present = field in manual_values and (
            manual not in (None, "", []) or allow_empty_manual)
        if manual_present:
            value = None if (field == "date" and manual in (None, "")) else manual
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
            # Keep local/configured links, drop old external links that did not
            # match this scene.
            keep_prefixes = core.keep_url_prefixes(config)
            before = [value for value in before
                      if core.is_kept_url(value, keep_prefixes)]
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
        elif clear_studio:
            # Keep Current cleared the studio field.
            update["studio_id"] = None
            changes["studio"] = None
            log(f"apply scene={scene_id} studio: cleared")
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

    if "performers" in fields:
        if explicit_performers is None:
            log(f"apply scene={scene_id} performers: skipped "
                "(payload has no reviewed performer list; refresh the UI)")
        else:
            # sceneUpdate replaces the whole list, so this is the exact
            # reviewed result: no merge with a fresh scrape and no
            # include/exclude lists.
            existing = existing_ids()
            performer_ids: List[str] = []
            performer_add_names: Dict[str, str] = {}
            for raw_name in explicit_performers:
                name = core.space_camel_case(raw_name)
                if not name:
                    continue
                identifier = core.resolve_entity(
                    base_url, "Performer", name, None, timeout)
                if not identifier or identifier in performer_ids:
                    continue
                performer_ids.append(identifier)
                if identifier in existing["performer_ids"]:
                    log(f"apply scene={scene_id} performer: keeping {name!r} "
                        f"id={identifier} (already on scene)")
                else:
                    performer_add_names[identifier] = name
                    log(f"apply scene={scene_id} performer: add {name!r} "
                        f"id={identifier}")
            update["performer_ids"] = performer_ids
            changes["performers_added"] = [
                performer_add_names.get(performer_id)
                or existing["performer_names"].get(performer_id, performer_id)
                for performer_id in performer_ids
                if performer_id not in existing["performer_ids"]
            ]
            changes["performers_removed"] = [
                existing["performer_names"].get(performer_id, performer_id)
                for performer_id in existing["performer_ids"]
                if performer_id not in performer_ids
            ]
            log(
                f"apply scene={scene_id} performers: "
                f"before={len(existing['performer_ids'])} "
                f"after={len(performer_ids)} "
                f"added={changes['performers_added']} "
                f"removed={changes['performers_removed']}"
            )

    if "tags" in fields:
        if explicit_tags is None:
            log(f"apply scene={scene_id} tags: skipped "
                "(payload has no reviewed tag list; refresh the UI)")
        else:
            existing = existing_ids()
            tag_ids: List[str] = []
            tag_add_names: Dict[str, str] = {}
            for raw_name in explicit_tags:
                name = " ".join(str(raw_name).replace("-", " ").split())
                if not name:
                    continue
                identifier = core.resolve_entity(
                    base_url, "Tag", name, None, timeout)
                if not identifier or identifier in tag_ids:
                    continue
                tag_ids.append(identifier)
                if identifier in existing["tag_ids"]:
                    log(f"apply scene={scene_id} tag: keeping {name!r} "
                        f"id={identifier} (already on scene)")
                else:
                    tag_add_names[identifier] = name
                    log(f"apply scene={scene_id} tag: add {name!r} "
                        f"id={identifier}")
            update["tag_ids"] = tag_ids
            changes["tags_added"] = [
                tag_add_names.get(tag_id)
                or existing["tag_names"].get(tag_id, tag_id)
                for tag_id in tag_ids
                if tag_id not in existing["tag_ids"]
            ]
            changes["tags_removed"] = [
                existing["tag_names"].get(tag_id, tag_id)
                for tag_id in existing["tag_ids"]
                if tag_id not in tag_ids
            ]
            log(
                f"apply scene={scene_id} tags: before={len(existing['tag_ids'])} "
                f"after={len(tag_ids)} "
                f"added={changes['tags_added']} "
                f"removed={changes['tags_removed']}"
            )

    log_apply_changes(scene_id, changes)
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
    if result.get("errors") and update.get("cover_image"):
        # Stash downloads the cover itself and fails the whole sceneUpdate when
        # the scraper image is dead (404, hotlink block, timeout).  Keep the
        # metadata apply and drop only the broken cover instead of losing the
        # entire job.
        messages = " ".join(
            str((error or {}).get("message") or "")
            for error in result["errors"])
        if "cover image" in messages.casefold():
            log(f"apply scene={scene_id} cover: Stash could not download "
                f"image, retrying without cover: {messages}")
            update.pop("cover_image", None)
            changes.pop("cover_updated", None)
            changes["cover_skipped"] = messages
            result = core.graphql(
                base_url, mutation, {"input": update}, timeout=timeout)
    if result.get("errors"):
        log(f"apply scene={scene_id} FAILED errors={json.dumps(result['errors'])}")
        raise core.OrchestratorError(
            "sceneUpdate failed: " + json.dumps(result["errors"]))
    if filename_only and not update.get("cover_image") and not clear_cover:
        # No usable cover was selected (or Stash could not download it);
        # replace the old wrong cover with a frame from the actual video.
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
        "action": "keep" if keep_as_is else "apply",
        "fields": sorted(fields),
        "before": before,
        "changes": changes,
        "warnings": warnings,
        "update": {
            key: value for key, value in update.items()
            if key not in ("cover_image",)
        },
    })
    log(
        f"applied scene={scene_id} scraper={scraper_id} "
        f"fields={sorted(fields)} changes={json.dumps(changes, ensure_ascii=False)}"
    )
    log_scene_metadata("after", base_url, scene_id, timeout)
    # The apply wrote new metadata; any clear-current snapshot is obsolete.
    clear_scene_override(scene_id)
    # Applied items remain in the review list: keep their stored scene copy in
    # sync so going back shows the new values.
    refresh_stored_scene(base_url, scene_id, timeout)
    return {
        "scene_id": scene_id,
        "scraper": scraper_id,
        "fields": sorted(fields),
        "changes": changes,
        "warnings": warnings,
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
    # Replay detached-worker output first so the workers' lines land in Stash's
    # log stream on the next plugin call.  A queue worker must not do this: its
    # stderr is the lane log file, so replaying would append to its own input.
    if mode and mode != "queue_process":
        try:
            forward_worker_logs()
        except Exception:
            pass
    try:
        if mode == "preview":
            answer(output=preview(connection, args))
        elif mode == "deepen":
            answer(output=deepen(connection, args))
        elif mode == "bulk_list":
            answer(output=bulk_list(connection, args))
        elif mode == "folder_list":
            answer(output=folder_list(connection, args))
        elif mode == "scan":
            answer(output=scan(connection, args))
        elif mode == "scan_enqueue":
            answer(output=scan_enqueue(connection, args))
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
        elif mode == "queue_start":
            answer(output=queue_start(connection, args))
        elif mode == "queue_restart":
            answer(output=queue_restart(connection, args))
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
        elif mode == "candidate_images":
            answer(output=candidate_images(connection, args))
        elif mode == "generate_thumbnail":
            answer(output=generate_thumbnail(connection, args))
        elif mode == "thumbnail_status":
            answer(output=thumbnail_status(connection, args))
        elif mode == "delete_scene":
            answer(output=delete_scene(connection, args))
        elif mode == "clear_current":
            answer(output=clear_current(connection, args))
        elif mode == "scene_current":
            answer(output=scene_current(connection, args))
        elif mode == "studio_check":
            answer(output=studio_check(connection, args))
        elif mode == "tag_check":
            answer(output=tag_check(connection, args))
        elif mode == "scrapers_list":
            answer(output=scrapers_list(connection, args))
        elif mode == "priority_save":
            answer(output=priority_save(connection, args))
        elif mode == "xscrape_status":
            answer(output=xscrape_status(connection, args))
        elif mode == "xscrape_setup":
            answer(output=xscrape_setup(connection, args))
        elif mode == "general_settings":
            answer(output=general_settings(connection, args))
        elif mode == "general_settings_save":
            answer(output=general_settings_save(connection, args))
        elif mode == "apply":
            try:
                result = apply_selected(connection, args)
            except Exception as exc:
                record_apply_failure(
                    args, f"{type(exc).__name__}: {exc}")
                raise
            try:
                mark_scene_status(
                    str(args.get("scene_id") or ""), "applied",
                    kept=bool(args.get("keep_as_is")))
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
