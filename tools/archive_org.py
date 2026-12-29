"""Archive.org (extra) catalog builder for Secret Stash Catalogs Updater.

Only factual metadata and links are stored in the catalog. Covers are kept as
``cover_url`` links (never embedded images). The module is standard-library only.
"""

import re
import time
from urllib.parse import urlparse

CONTENT_ID = re.compile(r"^([A-Z]{2})[0-9]{4}-([A-Z]{4}[0-9]{5})_[0-9]{2}-[A-Z0-9]{16}$")
TITLE_ID = re.compile(r"^[A-Z]{4}[0-9]{5}$")
PKG_VERSION = re.compile(r"^[0-9]{1,3}(?:\.[0-9]{1,3}){0,3}$")

REGIONS = {
    "EP": "EU",
    "EC": "EU",
    "UP": "US",
    "UC": "US",
    "JP": "JP",
    "AS": "ASIA",
    "KR": "KR",
}


def min_fw_from_code(code):
    """Turn the 8-digit firmware column from a known-packages TSV into ``X.YY``.

    ``07508000`` means 7.50, ``00000000`` means unknown (None).
    """
    code = (code or "").strip()
    if len(code) != 8 or not code.isdigit() or code == "00000000":
        return None
    return "%d.%02d" % (int(code[:2]), int(code[2:4]))


def _parse_known(text):
    entries = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        cols = line.split("\t")
        if len(cols) < 7:
            continue
        match = CONTENT_ID.match(cols[2].strip())
        if not match:
            continue
        try:
            size = int(cols[6])
        except ValueError:
            size = 0
        entries.append(
            {
                "name": cols[1].strip(),
                "content_id": cols[2].strip(),
                "title_id": match.group(2),
                "region": REGIONS.get(match.group(1)),
                "version": cols[3].strip(),
                "fw_code": cols[5].strip(),
                "size": size,
            }
        )
    return entries


def _parse_relay(text):
    entries = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        cols = line.split("\t")
        if len(cols) < 7:
            continue
        content_id = cols[1].strip()
        match = CONTENT_ID.match(content_id)
        if not match:
            continue
        url = cols[4].strip()
        if urlparse(url).scheme != "https":
            continue
        try:
            size = int(cols[3])
        except ValueError:
            size = 0
        entries.append(
            {
                "status": cols[0].strip(),
                "content_id": content_id,
                "title_id": match.group(2),
                "region": REGIONS.get(match.group(1)),
                "size": size,
                "url": url,
                "name": cols[5].strip(),
            }
        )
    return entries


def _valid_cover(url):
    if not isinstance(url, str):
        return None
    url = url.strip()
    if not url or any(ch.isspace() for ch in url):
        return None
    parsed = urlparse(url)
    if parsed.scheme != "https" or "." not in parsed.netloc:
        return None
    if len(url) > 2000:
        return None
    return url


def build_archive_catalog(known_tsv, relay_tsv, covers=None):
    """Build a ``secret-stash-catalog`` v1 document from local manifests.

    ``known_tsv`` is the flattened ``cache/packages/known.tsv`` table and
    ``relay_tsv`` is the app's relay-tasks log (which holds the download URL).
    No network access is done here, so a temporary archive.org outage cannot
    break catalog generation. Rows without a known URL are skipped.
    """
    covers = covers or {}
    known = _parse_known(known_tsv)
    relay = _parse_relay(relay_tsv)
    by_content = {item["content_id"]: item for item in relay}
    by_title = {item["title_id"]: item for item in relay}

    titles = {}
    seen = set()

    def add_package(title_id, content_id, name, version, min_fw, size, url, region):
        key = (title_id, content_id, version or "", url)
        if key in seen:
            return
        seen.add(key)
        package = {
            "sources": [{"access": "direct", "urls": [url]}],
            "size": int(size),
        }
        if version:
            if PKG_VERSION.match(version):
                package["version"] = version
            else:
                package["note"] = "Version " + version[:90]
        if min_fw:
            package["min_fw"] = min_fw
        title = titles.setdefault(title_id, {"game": []})
        title["game"].append(package)
        if content_id:
            title["content_id"] = content_id
        if region:
            title["region"] = region
        info = {"name": name or title_id, "type": "game"}
        cover = _valid_cover(covers.get(title_id) or covers.get(content_id))
        if cover:
            info["cover_url"] = cover
        title["info"] = info

    for entry in known:
        relay_item = by_content.get(entry["content_id"]) or by_title.get(entry["title_id"])
        if not relay_item:
            continue
        add_package(
            title_id=entry["title_id"],
            content_id=entry["content_id"],
            name=entry["name"] or relay_item["name"],
            version=entry["version"],
            min_fw=min_fw_from_code(entry["fw_code"]),
            size=entry["size"] or relay_item["size"],
            url=relay_item["url"],
            region=entry["region"],
        )

    known_contents = {entry["content_id"] for entry in known}
    known_titles = {entry["title_id"] for entry in known}
    for relay_item in relay:
        if relay_item["content_id"] in known_contents:
            continue
        if relay_item["title_id"] in known_titles:
            continue
        add_package(
            title_id=relay_item["title_id"],
            content_id=relay_item["content_id"],
            name=relay_item["name"],
            version="",
            min_fw=None,
            size=relay_item["size"],
            url=relay_item["url"],
            region=relay_item["region"],
        )

    ordered = {title_id: titles[title_id] for title_id in sorted(titles)}
    return {"format": "secret-stash-catalog", "version": 1, "titles": ordered}


class ArchiveMetadataClient:
    """Small rate-limited, caching client for archive.org metadata.

    Keeps requests at most one per ``min_interval`` seconds and caches every
    answer (including failures/dark items) so repeated builds do not hammer
    archive.org. Dark or failed items return ``None`` instead of raising.
    """

    def __init__(self, min_interval=1.0, fetch=None, clock=None, sleep=None):
        self.min_interval = float(min_interval)
        self._fetch = fetch
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._cache = {}
        self._last = None

    def get(self, item_id):
        if item_id in self._cache:
            return self._cache[item_id]
        if self._last is not None:
            wait = self.min_interval - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()
        value = None
        if self._fetch is not None:
            try:
                result = self._fetch(item_id)
            except Exception:
                result = None
            if isinstance(result, dict) and not result.get("is_dark"):
                value = result
        self._cache[item_id] = value
        return value
