"""SuperPSX (``.gssource``) commercial catalog converter.

The source is either a ``.gssource`` zip archive or an already-extracted
directory with ``catalog.json``, ``index/*.json`` and ``packages/*.json``.
Only factual metadata and hoster links are kept; updates and DLC are skipped
for now.

Assumptions:
- Allowed hosters default to ``1fichier.com``, ``mocha.my`` and
  ``vikingfile.com``. A base release is kept only when its ``hoster`` (if
  given) and the URL host are both in that set and the URL is a valid https
  link accepted by the catalog format. ``filekeeper.net`` and other hosts are
  skipped.
- Mirrors of one edition share a ``groupId`` (or a release ``id`` / URL when
  missing) and become one package with one ``hoster`` source per URL. Sources
  are sorted by hoster preference (``vikingfile.com``, ``mocha.my``,
  ``1fichier.com``, then alphabetical) and capped at 10; identical URLs are
  kept once per title.
- Packages are ordered by their group key (deterministic) and capped at
  ``max_packages_per_title`` (default 20). Titles without kept packages are
  skipped and title keys are sorted.
- ``min_fw`` comes from ``requiredFirmware``: a trailing ``+`` is dropped, an
  exact ``X.YY`` value is accepted, and for slash-separated lists the lowest
  exact numeric token is used. Other values (ranges, ``7.xx``, ``None``) are
  omitted. ``size`` is included only for a positive integer (not a bool);
  ``version`` is included only when present and valid. Notes are omitted.
"""

import json
import re
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from . import fpkgi, naming

DEFAULT_ALLOWED_HOSTERS = frozenset({"1fichier.com", "mocha.my", "vikingfile.com"})
HOSTER_PRIORITY = ("vikingfile.com", "mocha.my", "1fichier.com")
MAX_SOURCES = 10
MAX_PACKAGES_PER_TITLE = 20
ALLOWED_REGIONS = {"US": "US", "EU": "EU", "JP": "JP", "ASIA": "ASIA"}
_TRAILING_SUFFIX = re.compile(r"\s+(?:ps4\s+pkg|ps4|pkg)\s*$", re.IGNORECASE)


def parse_min_fw(value):
    """Return the lowest exact firmware version from a SuperPSX value."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("+"):
        text = text[:-1].strip()
    if fpkgi.FIRMWARE.fullmatch(text):
        return text
    if "/" in text:
        candidates = []
        for token in text.split("/"):
            token = token.strip()
            if token.endswith("+"):
                token = token[:-1].strip()
            if not fpkgi.FIRMWARE.fullmatch(token):
                continue
            major, minor = token.split(".")
            candidates.append(((int(major), int(minor)), token))
        if candidates:
            return min(candidates, key=lambda item: item[0])[1]
    return None


def _clean_game_name(value, fallback):
    text = naming.clean_title_name(value) if isinstance(value, str) else ""
    while True:
        match = _TRAILING_SUFFIX.search(text)
        if not match:
            break
        text = text[: match.start()].rstrip()
    return naming.clean_title_name(text, fallback)


def _url_host(url):
    host = urlparse(url).hostname
    return host.lower() if isinstance(host, str) else ""


def _hoster_rank(hoster):
    try:
        return HOSTER_PRIORITY.index(hoster)
    except ValueError:
        return len(HOSTER_PRIORITY)


def _group_key(release, url):
    group_id = release.get("groupId")
    if isinstance(group_id, str) and group_id.strip():
        return ("group", group_id.strip())
    release_id = release.get("id")
    if isinstance(release_id, str) and release_id.strip():
        return ("id", release_id.strip())
    return ("url", url)


def _iter_members(source):
    path = Path(source)
    if path.is_dir():
        catalog = path / "catalog.json"
        if catalog.is_file():
            yield "catalog.json", catalog.read_bytes()
        for folder in ("index", "packages"):
            directory = path / folder
            if not directory.is_dir():
                continue
            for file_path in sorted(directory.glob("*.json")):
                if file_path.is_file():
                    yield folder + "/" + file_path.name, file_path.read_bytes()
        return
    if not path.is_file():
        raise FileNotFoundError(f"SuperPSX source not found: {source}")
    try:
        with zipfile.ZipFile(str(path)) as archive:
            for info in sorted(archive.infolist(), key=lambda item: item.filename):
                name = info.filename
                if info.is_dir():
                    continue
                if (
                    name == "catalog.json"
                    or (name.startswith("index/") and name.endswith(".json"))
                    or (name.startswith("packages/") and name.endswith(".json"))
                ):
                    yield name, archive.read(info)
    except zipfile.BadZipFile as exc:
        raise ValueError(f"invalid SuperPSX source: {source}") from exc


def _load_source(source):
    index_titles = {}
    packages = {}
    for name, data in _iter_members(source):
        try:
            doc = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid JSON in {name}: {exc}") from exc
        if name == "catalog.json":
            continue
        titles = doc.get("titles") if isinstance(doc, dict) else None
        if name.startswith("index/"):
            if isinstance(titles, list):
                for item in titles:
                    if not isinstance(item, dict):
                        continue
                    title_id = item.get("titleId")
                    if isinstance(title_id, str) and title_id:
                        index_titles.setdefault(title_id, item)
            elif isinstance(titles, dict):
                for title_id, item in titles.items():
                    if isinstance(title_id, str) and isinstance(item, dict):
                        index_titles.setdefault(title_id, item)
        elif name.startswith("packages/") and isinstance(titles, dict):
            for title_id, releases in titles.items():
                if not isinstance(title_id, str) or not isinstance(releases, list):
                    continue
                bucket = packages.setdefault(title_id, [])
                for release in releases:
                    if isinstance(release, dict):
                        bucket.append(release)
    return index_titles, packages


def _normalize_allowed(allowed_hosters):
    if allowed_hosters is None:
        return set(DEFAULT_ALLOWED_HOSTERS)
    allowed = set()
    for hoster in allowed_hosters:
        if isinstance(hoster, str) and hoster.strip():
            allowed.add(hoster.strip().lower())
    return allowed


def _first_value(entries, getter):
    for _, _, release in entries:
        value = getter(release)
        if value is not None:
            return value
    return None


def _valid_size(release):
    size = release.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        return None
    return size


def _valid_version(release):
    version = release.get("version")
    if not isinstance(version, str):
        return None
    version = version.strip()
    if not version or not fpkgi.PKG_VERSION.fullmatch(version):
        return None
    return version


def _build_title(title_id, entry, releases, allowed, limit):
    entry = entry if isinstance(entry, dict) else {}
    info = {"name": _clean_game_name(entry.get("name"), title_id), "type": "game"}
    icon = entry.get("icon")
    if isinstance(icon, str):
        icon = icon.strip()
        if fpkgi._valid_url(icon):
            info["cover_url"] = icon
    title = {"info": info}
    region_value = entry.get("region")
    if isinstance(region_value, str):
        region = ALLOWED_REGIONS.get(region_value.strip().upper())
        if region:
            title["region"] = region

    groups = {}
    for release in releases:
        if not isinstance(release, dict) or release.get("kind") != "base":
            continue
        raw_url = release.get("url")
        if not isinstance(raw_url, str):
            continue
        url = raw_url.strip()
        if not fpkgi._valid_url(url):
            continue
        url_host = _url_host(url)
        if url_host not in allowed:
            continue
        hoster = release.get("hoster")
        hoster_name = hoster.strip().lower() if isinstance(hoster, str) else ""
        if hoster_name and hoster_name not in allowed:
            continue
        if not hoster_name:
            hoster_name = url_host
        key = _group_key(release, url)
        groups.setdefault(key, []).append((hoster_name, url, release))

    if not groups:
        return None
    seen_urls = set()
    packages = []
    for key in sorted(groups):
        entries = sorted(
            groups[key],
            key=lambda item: (_hoster_rank(item[0]), item[0], item[1]),
        )
        password = _first_value(
            entries,
            lambda release: release.get("archivePassword")
            if isinstance(release.get("archivePassword"), str)
            and release.get("archivePassword").strip()
            else None,
        )
        if isinstance(password, str):
            password = " ".join(password.split()).strip()[:100]
            if any(ch in password for ch in "<>") or not password:
                password = None
        sources = []
        for _, url, _ in entries:
            if len(sources) >= MAX_SOURCES:
                break
            if url in seen_urls:
                continue
            seen_urls.add(url)
            source = {"access": "hoster", "urls": [url]}
            if password:
                source["host_passwords"] = [password]
            sources.append(source)
        if not sources:
            continue
        package = {"sources": sources}
        min_fw = _first_value(
            entries, lambda release: parse_min_fw(release.get("requiredFirmware"))
        )
        if min_fw:
            package["min_fw"] = min_fw
        size = _first_value(entries, _valid_size)
        if size is not None:
            package["size"] = size
        version = _first_value(entries, _valid_version)
        if version:
            package["version"] = version
        packages.append(package)
    if not packages:
        return None
    if limit is not None:
        packages = packages[:limit]
        if not packages:
            return None
    title["game"] = packages
    return title


def build_superpsx_catalog(
    source,
    allowed_hosters=None,
    max_packages_per_title=MAX_PACKAGES_PER_TITLE,
):
    """Convert SuperPSX ``.gssource`` zip or extracted directory to catalog v1."""
    allowed = _normalize_allowed(allowed_hosters)
    index_titles, packages = _load_source(source)
    if isinstance(max_packages_per_title, bool) or max_packages_per_title is None:
        limit = None if max_packages_per_title is None else int(max_packages_per_title)
    else:
        limit = max(0, int(max_packages_per_title))
    titles = {}
    for title_id in sorted(index_titles):
        if not fpkgi.TITLE_ID.fullmatch(title_id):
            continue
        title = _build_title(
            title_id,
            index_titles[title_id],
            packages.get(title_id, ()),
            allowed,
            limit,
        )
        if title is not None:
            titles[title_id] = title
    return {"format": "secret-stash-catalog", "version": 1, "titles": titles}
