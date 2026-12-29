"""FPKGi GAMES.json converter for the Archive.org (extra) catalog.

Only links and factual metadata are kept: title ID, name, region, version,
minimum firmware, size and a ``cover_url`` link. No images are embedded.
"""

import re
from urllib.parse import urlparse

TITLE_ID = re.compile(r"^[A-Z]{4}[0-9]{5}$")
PKG_VERSION = re.compile(r"^[0-9]{1,3}(?:\.[0-9]{1,3}){0,3}$")
FIRMWARE = re.compile(r"^[0-9]{1,2}\.[0-9]{2}$")
URL = re.compile(
    r"^https://([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)(?::[0-9]{1,5})?/[^\s<>\"\\^`{|}]*$"
)
IPV4 = re.compile(r"^[0-9]+(?:\.[0-9]+){3}$")
UNSAFE_TEXT = re.compile(r"[\x00-\x1f\x7f<>]")
MAX_PACKAGES_PER_TITLE = 20

REGIONS = {
    "USA": "US",
    "US": "US",
    "EUR": "EU",
    "EU": "EU",
    "JAP": "JP",
    "JP": "JP",
    "ASI": "ASIA",
    "ASIA": "ASIA",
    "KOR": "KR",
    "KR": "KR",
}


def _valid_url(value):
    if not isinstance(value, str) or not value or len(value) > 2000:
        return False
    match = URL.match(value)
    if not match:
        return False
    host = match.group(1).lower()
    if IPV4.match(host):
        return False
    if host == "localhost" or host.endswith(".local") or host.endswith(".localhost"):
        return False
    return True


def _clean_name(value, fallback):
    if not isinstance(value, str):
        value = ""
    value = re.sub(r"[<>]", "", value)
    value = re.sub(r"[\x00-\x1f\x7f]+", " ", value)
    value = " ".join(value.split()).strip()
    value = value[:200].rstrip()
    return value or fallback


def _clean_note(value):
    value = UNSAFE_TEXT.sub(" ", str(value))
    value = " ".join(value.split()).strip()
    return value[:100]


def _is_archive_org(url):
    host = urlparse(url).netloc.lower()
    return host == "archive.org" or host.endswith(".archive.org")


def convert_fpkgi_games(doc, archive_org_only=True, max_packages=MAX_PACKAGES_PER_TITLE):
    """Convert an FPKGi ``GAMES.json`` document into Secret Stash catalog v1."""
    if not isinstance(doc, dict) or not isinstance(doc.get("DATA"), dict):
        raise ValueError("FPKGi catalog must be an object with a DATA object")
    titles = {}
    seen = set()
    for raw_url, info in doc["DATA"].items():
        if not isinstance(info, dict):
            continue
        title_id = info.get("title_id")
        if not isinstance(title_id, str) or not TITLE_ID.match(title_id):
            continue
        url = raw_url.strip() if isinstance(raw_url, str) else ""
        if not _valid_url(url):
            continue
        if archive_org_only and not _is_archive_org(url):
            continue
        size = info.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            continue
        key = (title_id, url)
        if key in seen:
            continue
        existing = titles.get(title_id)
        if existing is not None and len(existing["game"]) >= max_packages:
            continue
        seen.add(key)
        package = {
            "size": size,
            "sources": [{"access": "direct", "urls": [url]}],
        }
        version = info.get("version")
        if isinstance(version, str) and version.strip():
            version = version.strip()
            if PKG_VERSION.match(version):
                package["version"] = version
            else:
                package["note"] = _clean_note("Version " + version)
        min_fw = info.get("min_fw")
        if isinstance(min_fw, str):
            min_fw = min_fw.strip().rstrip("+").strip()
            if FIRMWARE.match(min_fw):
                package["min_fw"] = min_fw
        if existing is None:
            info_doc = {"name": _clean_name(info.get("name"), title_id), "type": "game"}
            cover = info.get("cover_url")
            if isinstance(cover, str):
                cover = cover.strip()
                if _valid_url(cover):
                    info_doc["cover_url"] = cover
            title = {"game": [package], "info": info_doc}
            region = REGIONS.get(str(info.get("region", "")).strip().upper())
            if region:
                title["region"] = region
            titles[title_id] = title
        else:
            existing["game"].append(package)
    for title in titles.values():
        title["game"].sort(
            key=lambda p: (p.get("version", ""), p["sources"][0]["urls"][0])
        )
    ordered = {title_id: titles[title_id] for title_id in sorted(titles)}
    return {"format": "secret-stash-catalog", "version": 1, "titles": ordered}
