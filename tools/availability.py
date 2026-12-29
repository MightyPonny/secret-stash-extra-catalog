"""Archive.org item availability probing, caching and catalog filtering."""

import copy
import json
import os
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_USER_AGENT = "SecretStashCatalogsUpdater/0.1"
METADATA_URL = "https://archive.org/metadata/"
PACKAGE_KINDS = ("game", "updates", "dlc")
TRANSIENT_ERROR_TTL = 60.0


def extract_archive_item(url):
    """Return the Archive.org item identifier from a ``/download/`` URL."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower()
    if host != "archive.org" and not host.endswith(".archive.org"):
        return None
    segments = parts.path.split("/")
    # Leading empty segment from the absolute path: ["", "download", item, file...]
    if len(segments) < 4 or segments[1] != "download":
        return None
    item = urllib.parse.unquote(segments[2])
    filename = segments[3]
    if not item.strip() or not filename.strip():
        return None
    return item


def _default_probe(item_id, user_agent=DEFAULT_USER_AGENT):
    url = METADATA_URL + urllib.parse.quote(item_id, safe="")
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = response.read()
    return json.loads(payload.decode("utf-8"))


def _metadata_is_available(metadata):
    if not isinstance(metadata, dict):
        return False
    if metadata.get("is_dark"):
        return False
    files = metadata.get("files")
    return isinstance(files, list) and len(files) > 0


def _metadata_status(metadata):
    if not isinstance(metadata, dict):
        return False, "invalid"
    if metadata.get("is_dark"):
        return False, "dark"
    files = metadata.get("files")
    if not isinstance(files, list) or not files:
        return False, "empty"
    return True, None


def _short_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP %s" % exc.code
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(exc, (urllib.error.URLError, OSError)):
        return "network"
    if isinstance(exc, ValueError):
        return "invalid"
    return type(exc).__name__


class CatalogAvailability:
    """Cache and rate-limit Archive.org metadata probes per item identifier.

    Failed probes are retried ``probe_retries`` times with exponential backoff
    (``probe_backoff * 2**attempt``), and the rate limit applies to every probe
    attempt. If all attempts fail the item is treated as temporarily
    unavailable: the result is cached with ``"transient": true`` for at most
    ``min(TRANSIENT_ERROR_TTL, max_age)`` seconds, while a successful dark or
    empty metadata response is cached as a normal result for the full
    ``max_age``.
    """

    def __init__(
        self,
        probe=None,
        min_interval=1.0,
        cache_path=None,
        max_age=3600,
        clock=None,
        sleep=None,
        user_agent=DEFAULT_USER_AGENT,
        probe_retries=2,
        probe_backoff=0.5,
    ):
        self._probe = probe
        self._min_interval = max(0.0, float(min_interval))
        self._cache_path = cache_path
        self._max_age = float(max_age)
        self._clock = clock if clock is not None else time.time
        self._sleep = sleep if sleep is not None else time.sleep
        self._user_agent = user_agent
        self._probe_retries = max(0, int(probe_retries))
        self._probe_backoff = max(0.0, float(probe_backoff))
        self._last_probe = None
        self._items = {}
        self._reasons = {}
        self._load_cache()

    def _load_cache(self):
        if self._cache_path is None:
            return
        try:
            with open(self._cache_path, "r", encoding="utf-8") as handle:
                raw = json.loads(handle.read())
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(raw, dict):
            return
        items = raw.get("items")
        if not isinstance(items, dict):
            return
        for item_id, entry in items.items():
            if not isinstance(item_id, str) or not isinstance(entry, dict):
                continue
            checked_at = entry.get("checked_at")
            available = entry.get("available")
            if isinstance(checked_at, bool) or not isinstance(
                checked_at, (int, float)
            ):
                continue
            if not isinstance(available, bool):
                continue
            normalized = {
                "checked_at": float(checked_at),
                "available": available,
            }
            if available is False and entry.get("transient") is True:
                normalized["transient"] = True
            self._items[item_id] = normalized
            if not available:
                self._reasons[item_id] = "unavailable"

    def _save_cache(self):
        if self._cache_path is None:
            return
        path = os.fspath(self._cache_path)
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        items = {}
        for item_id in sorted(self._items):
            entry = self._items[item_id]
            serialized = {
                "checked_at": entry["checked_at"],
                "available": entry["available"],
            }
            if entry["available"] is False and entry.get("transient") is True:
                serialized["transient"] = True
            items[item_id] = serialized
        data = json.dumps(
            {"items": items},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(
            prefix="." + os.path.basename(path) + ".",
            suffix=".tmp",
            dir=parent,
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _probe_item(self, item_id):
        if self._probe is not None:
            return self._probe(item_id)
        return _default_probe(item_id, user_agent=self._user_agent)

    def _wait_for_probe_slot(self, now):
        if self._last_probe is not None:
            elapsed = now - self._last_probe
            if elapsed < self._min_interval:
                self._sleep(self._min_interval - elapsed)
                now = self._clock()
                earliest = self._last_probe + self._min_interval
                if now < earliest:
                    now = earliest
        self._last_probe = now
        return now

    def reason_for(self, item_id):
        """Return the short last known reason for an unavailable item."""
        return self._reasons.get(item_id)

    def is_item_available(self, item_id):
        if not isinstance(item_id, str) or not item_id:
            return False
        now = self._clock()
        cached = self._items.get(item_id)
        if cached is not None:
            if cached.get("transient") is True:
                ttl = min(TRANSIENT_ERROR_TTL, self._max_age)
            else:
                ttl = self._max_age
            if now - cached["checked_at"] <= ttl:
                return cached["available"]

        attempts = 1 + self._probe_retries
        last_error = None
        for attempt in range(attempts):
            now = self._wait_for_probe_slot(self._clock())
            try:
                metadata = self._probe_item(item_id)
            except Exception as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    delay = self._probe_backoff * (2 ** attempt)
                    if delay > 0:
                        self._sleep(delay)
                    continue
                break
            available, reason = _metadata_status(metadata)
            self._items[item_id] = {"checked_at": now, "available": available}
            self._reasons[item_id] = reason
            self._save_cache()
            return available

        reason = _short_error(last_error)
        self._items[item_id] = {
            "checked_at": now,
            "available": False,
            "transient": True,
        }
        self._reasons[item_id] = reason
        self._save_cache()
        return False


def _filter_package(package, resolve):
    if not isinstance(package, dict):
        return None, False
    sources = package.get("sources")
    if not isinstance(sources, list):
        return None, False
    kept_sources = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        urls = source.get("urls")
        if not isinstance(urls, list):
            continue
        allowed = []
        for url in urls:
            item_id = extract_archive_item(url)
            if item_id is None:
                allowed.append(copy.deepcopy(url))
                continue
            if resolve(item_id):
                allowed.append(copy.deepcopy(url))
        if allowed:
            new_source = copy.deepcopy(source)
            new_source["urls"] = allowed
            kept_sources.append(new_source)
    if not kept_sources:
        return None, False
    new_package = copy.deepcopy(package)
    new_package["sources"] = kept_sources
    return new_package, True


def filter_catalog(doc, availability):
    """Split a catalog into available and disabled documents plus a report."""
    if not isinstance(doc, dict):
        raise ValueError("catalog document must be a JSON object")
    titles = doc.get("titles")
    if not isinstance(titles, dict):
        titles = {}

    items = {}
    errors = {}

    def resolve(item_id):
        if item_id not in items:
            available = bool(availability.is_item_available(item_id))
            items[item_id] = available
            if not available:
                reason_for = getattr(availability, "reason_for", None)
                if callable(reason_for):
                    reason = reason_for(item_id)
                    if reason:
                        errors[item_id] = str(reason)
        return items[item_id]

    base = {
        key: copy.deepcopy(value)
        for key, value in doc.items()
        if key != "titles"
    }
    available_titles = {}
    disabled_titles = {}
    available_count = 0
    disabled_title_count = 0
    disabled_package_count = 0

    for title_id in sorted(titles):
        title = titles[title_id]
        if not isinstance(title, dict):
            disabled_titles[title_id] = copy.deepcopy(title)
            disabled_title_count += 1
            continue
        kept_title = copy.deepcopy(title)
        disabled_title = copy.deepcopy(title)
        title_kept_packages = 0
        title_removed_packages = 0
        for kind in PACKAGE_KINDS:
            if kind not in title:
                continue
            packages = title.get(kind)
            if not isinstance(packages, list):
                disabled_title.pop(kind, None)
                continue
            kept_packages = []
            removed_packages = []
            if isinstance(packages, list):
                for package in packages:
                    new_package, kept = _filter_package(package, resolve)
                    if kept:
                        kept_packages.append(new_package)
                    else:
                        removed_packages.append(copy.deepcopy(package))
            if kept_packages:
                kept_title[kind] = kept_packages
                title_kept_packages += len(kept_packages)
            else:
                kept_title.pop(kind, None)
            if removed_packages:
                disabled_title[kind] = removed_packages
                title_removed_packages += len(removed_packages)
            else:
                disabled_title.pop(kind, None)
        if title_kept_packages > 0:
            available_titles[title_id] = kept_title
            available_count += 1
            if title_removed_packages > 0:
                disabled_titles[title_id] = disabled_title
                disabled_package_count += title_removed_packages
        else:
            disabled_titles[title_id] = copy.deepcopy(title)
            disabled_title_count += 1
            disabled_package_count += title_removed_packages

    available_doc = None
    if available_titles:
        available_doc = copy.deepcopy(base)
        available_doc["titles"] = {
            title_id: available_titles[title_id] for title_id in sorted(available_titles)
        }

    disabled_doc = None
    if disabled_titles:
        disabled_doc = copy.deepcopy(base)
        disabled_doc["titles"] = {
            title_id: disabled_titles[title_id] for title_id in sorted(disabled_titles)
        }

    report = {
        "items": {item_id: items[item_id] for item_id in sorted(items)},
        "errors": {item_id: errors[item_id] for item_id in sorted(errors)},
        "available_titles": available_count,
        "disabled_titles": disabled_title_count,
        "disabled_packages": disabled_package_count,
    }
    return available_doc, disabled_doc, report
