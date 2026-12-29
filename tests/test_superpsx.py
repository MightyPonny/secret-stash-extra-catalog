import json
import re
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from secretstash_updater import superpsx

HERE = Path(__file__).resolve().parent
VALIDATOR = HERE.parent / "registry_validate.cjs"
REAL_SOURCE = Path("/tmp/superpsx.gssource")
TITLE_ID = re.compile(r"^[A-Z]{4}[0-9]{5}$")
DEFAULT_HOSTERS = {"1fichier.com", "mocha.my", "vikingfile.com"}


def _title(tid, name, region="US", icon="https://cdn.example.test/icon.jpg"):
    return {
        "titleId": tid,
        "name": name,
        "region": region,
        "icon": icon,
        "packagesFile": "packages/titles-001.json",
        "releaseCount": 0,
        "kinds": ["base"],
    }


def _release(
    url,
    kind="base",
    hoster=None,
    fw="9.00+",
    group=None,
    rid=None,
    size=1000,
    region="US",
    version=None,
    include_fw=True,
):
    doc = {
        "id": rid if rid is not None else "id-" + url,
        "url": url,
        "kind": kind,
        "accessType": "HosterLanding",
        "hoster": hoster
        if hoster is not None
        else (urlparse(url).hostname or ""),
        "groupId": group,
        "size": size,
        "region": region,
        "label": "Game",
    }
    if include_fw:
        doc["requiredFirmware"] = fw
    if version is not None:
        doc["version"] = version
    if group is None:
        del doc["groupId"]
    return doc


def _write_source(directory, titles, packages, parts=1):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    title_chunks = [titles[i::parts] for i in range(parts)]
    package_items = list(packages.items())
    package_chunks = [dict(package_items[i::parts]) for i in range(parts)]
    index_files = []
    package_files = []
    for i in range(parts):
        index_name = "index/titles-%03d.json" % (i + 1)
        package_name = "packages/titles-%03d.json" % (i + 1)
        index_files.append(index_name)
        package_files.append(package_name)
        (directory / index_name).parent.mkdir(parents=True, exist_ok=True)
        (directory / package_name).parent.mkdir(parents=True, exist_ok=True)
        (directory / index_name).write_text(
            json.dumps({"titles": title_chunks[i]}), encoding="utf-8"
        )
        (directory / package_name).write_text(
            json.dumps({"titles": package_chunks[i]}), encoding="utf-8"
        )
    catalog = {
        "format": "embedded-catalog-v1",
        "formatVersion": 1,
        "indexFiles": index_files,
        "packageFiles": package_files,
    }
    (directory / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    return directory


def _write_zip(path, titles, packages, parts=1):
    source_dir = _write_source(Path(str(path) + ".d"), titles, packages, parts=parts)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for file_path in sorted(source_dir.rglob("*")):
            if file_path.is_file():
                archive.write(
                    file_path,
                    file_path.relative_to(source_dir).as_posix(),
                )
    return path


def _validate(testcase, doc):
    script = (
        "const fs=require('fs');"
        "const v=require(process.argv[1]).validateCatalog;"
        "const r=v(fs.readFileSync(0,'utf8'));"
        "process.stdout.write(JSON.stringify(r));"
    )
    try:
        proc = subprocess.run(
            ["node", "-e", script, str(VALIDATOR)],
            input=json.dumps(doc),
            text=True,
            capture_output=True,
            timeout=30,
        )
    except FileNotFoundError:
        testcase.skipTest("node is not installed")
    testcase.assertEqual(proc.returncode, 0, proc.stderr)
    return json.loads(proc.stdout)


class SuperPsxSyntheticTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_groups_mirrors_filters_hosters_and_kinds(self):
        source = _write_zip(
            self.tmp / "source.gssource",
            [_title("CUSA00001", "Game\u00ae <PS4>  PS4 PKG")],
            {
                "CUSA00001": [
                    _release(
                        "https://filekeeper.net/only/x.pkg",
                        hoster="filekeeper.net",
                        group="g1",
                    ),
                    _release(
                        "https://1fichier.com/?a",
                        hoster="1fichier.com",
                        group="g1",
                        fw="7.50+",
                    ),
                    _release(
                        "https://mocha.my/share/a",
                        hoster="mocha.my",
                        group="g1",
                        fw="7.50+",
                    ),
                    _release(
                        "https://vikingfile.com/f/a",
                        hoster="vikingfile.com",
                        group="g1",
                        fw="7.50+",
                    ),
                    _release(
                        "https://vikingfile.com/f/a",
                        hoster="vikingfile.com",
                        group="g1",
                        fw="7.50+",
                    ),
                    _release(
                        "https://1fichier.com/?upd",
                        kind="update",
                        hoster="1fichier.com",
                        group="g1",
                    ),
                    _release(
                        "https://1fichier.com/?dlc",
                        kind="dlc",
                        hoster="1fichier.com",
                        group="g2",
                    ),
                    _release(
                        "http://1fichier.com/?insecure",
                        hoster="1fichier.com",
                        group="g3",
                    ),
                    _release(
                        "https://not a url",
                        hoster="1fichier.com",
                        group="g4",
                    ),
                    _release(
                        "https://mocha.my/share/mismatch",
                        hoster="filekeeper.net",
                        group="g5",
                    ),
                    _release(
                        "https://archive.org/download/item/game.pkg",
                        hoster="archive.org",
                        group="g6",
                    ),
                    _release(
                        "https://ouo.io/redirect",
                        hoster="1fichier.com",
                        group="g7",
                    ),
                ]
            },
        )
        doc = superpsx.build_superpsx_catalog(source)
        self.assertEqual(doc["format"], "secret-stash-catalog")
        self.assertEqual(doc["version"], 1)
        self.assertEqual(list(doc["titles"]), ["CUSA00001"])
        title = doc["titles"]["CUSA00001"]
        self.assertEqual(title["info"]["name"], "Game")
        self.assertEqual(title["info"]["type"], "game")
        self.assertEqual(title["info"]["cover_url"], "https://cdn.example.test/icon.jpg")
        self.assertNotIn("content_id", title)
        self.assertEqual(title["region"], "US")
        self.assertEqual(len(title["game"]), 1)
        package = title["game"][0]
        self.assertNotIn("content_id", package)
        self.assertEqual(package["min_fw"], "7.50")
        self.assertEqual(package["size"], 1000)
        self.assertNotIn("version", package)
        self.assertEqual(
            package["sources"],
            [
                {"access": "hoster", "urls": ["https://vikingfile.com/f/a"]},
                {"access": "hoster", "urls": ["https://mocha.my/share/a"]},
                {"access": "hoster", "urls": ["https://1fichier.com/?a"]},
            ],
        )
        validation = _validate(self, doc)
        self.assertTrue(validation["ok"], validation["errors"])

    def test_group_without_group_id_uses_release_id_or_url(self):
        # A release without id falls back to its url as the group key.
        release_no_id = _release(
            "https://1fichier.com/?c", hoster="1fichier.com", fw="9.00+"
        )
        del release_no_id["id"]
        source = _write_zip(
            self.tmp / "source.gssource",
            [_title("CUSA00002", "Grouped Game")],
            {
                "CUSA00002": [
                    _release(
                        "https://mocha.my/share/x",
                        rid="same-id",
                        hoster="mocha.my",
                        fw="8.00+",
                        size=500,
                    ),
                    _release(
                        "https://1fichier.com/?b",
                        rid="same-id",
                        hoster="1fichier.com",
                        fw="8.00+",
                        size=500,
                    ),
                    _release(
                        "https://vikingfile.com/f/x",
                        rid="other-id",
                        hoster="vikingfile.com",
                        fw="9.00+",
                        size=800,
                    ),
                    release_no_id,
                ]
            },
        )
        doc = superpsx.build_superpsx_catalog(source)
        packages = doc["titles"]["CUSA00002"]["game"]
        self.assertEqual(len(packages), 3)
        by_first = {p["sources"][0]["urls"][0]: p for p in packages}
        self.assertEqual(
            sorted(s["urls"][0] for s in by_first["https://mocha.my/share/x"]["sources"]),
            ["https://1fichier.com/?b", "https://mocha.my/share/x"],
        )
        self.assertEqual(
            by_first["https://vikingfile.com/f/x"]["sources"],
            [{"access": "hoster", "urls": ["https://vikingfile.com/f/x"]}],
        )
        self.assertEqual(by_first["https://vikingfile.com/f/x"]["size"], 800)
        self.assertEqual(by_first["https://mocha.my/share/x"]["size"], 500)
        self.assertEqual(by_first["https://1fichier.com/?c"]["sources"][0]["urls"], ["https://1fichier.com/?c"])

    def test_firmware_parsing(self):
        cases = [
            ("7.50+", "7.50"),
            ("5.05/6.72/7.xx", "5.05"),
            ("5.05/6.72/7.xx/9.00", "5.05"),
            ("5.05/6.72/7.xx/9.00/11.00+", "5.05"),
            ("10.00/9.00", "9.00"),
            (" 11.00+ ", "11.00"),
            ("9.00", "9.00"),
            ("9.00-11.00", None),
            ("7.xx", None),
            (None, None),
            ("", None),
            ("not a version", None),
        ]
        titles = []
        packages = {}
        for index, (raw, expected) in enumerate(cases):
            tid = "CUSA1%04d" % index
            titles.append(_title(tid, "FW %d" % index))
            packages[tid] = [
                _release(
                    "https://1fichier.com/?fw%d" % index,
                    hoster="1fichier.com",
                    group="fw%d" % index,
                    fw=raw,
                )
            ]
        source = _write_zip(self.tmp / "fw.gssource", titles, packages)
        doc = superpsx.build_superpsx_catalog(source)
        for index, (raw, expected) in enumerate(cases):
            tid = "CUSA1%04d" % index
            package = doc["titles"][tid]["game"][0]
            if expected is None:
                self.assertNotIn("min_fw", package, raw)
            else:
                self.assertEqual(package.get("min_fw"), expected, raw)

    def test_size_version_and_optional_fields(self):
        source = _write_zip(
            self.tmp / "fields.gssource",
            [
                _title("CUSA20001", "With Size Version"),
                _title("CUSA20002", "Bool Size"),
                _title("CUSA20003", "Zero Size"),
                _title("CUSA20004", "Bad Version"),
            ],
            {
                "CUSA20001": [
                    _release(
                        "https://1fichier.com/?s1",
                        hoster="1fichier.com",
                        group="g1",
                        size=123,
                        version="01.02",
                    )
                ],
                "CUSA20002": [
                    _release(
                        "https://1fichier.com/?s2",
                        hoster="1fichier.com",
                        group="g2",
                        size=True,
                    )
                ],
                "CUSA20003": [
                    _release(
                        "https://1fichier.com/?s3",
                        hoster="1fichier.com",
                        group="g3",
                        size=0,
                        version="v1.0",
                    )
                ],
                "CUSA20004": [
                    _release(
                        "https://1fichier.com/?s4",
                        hoster="1fichier.com",
                        group="g4",
                        size=-5,
                        version="1.00",
                    )
                ],
            },
        )
        doc = superpsx.build_superpsx_catalog(source)
        p1 = doc["titles"]["CUSA20001"]["game"][0]
        self.assertEqual(p1["size"], 123)
        self.assertEqual(p1["version"], "01.02")
        p2 = doc["titles"]["CUSA20002"]["game"][0]
        self.assertNotIn("size", p2)
        self.assertNotIn("version", p2)
        p3 = doc["titles"]["CUSA20003"]["game"][0]
        self.assertNotIn("size", p3)
        self.assertNotIn("version", p3)
        p4 = doc["titles"]["CUSA20004"]["game"][0]
        self.assertNotIn("size", p4)
        self.assertEqual(p4["version"], "1.00")

    def test_name_cleaning_suffixes_symbols_and_fallback(self):
        cases = [
            ("Game PS4", "Game"),
            ("Game PS4 PKG", "Game"),
            ("Game PKG", "Game"),
            ("Game PKG PS4", "Game"),
            ("Game PS4 PS4", "Game"),
            ("Game\u2122 PS4", "Game"),
            ("Game\u00ae <Deluxe> PS4\x07", "Game Deluxe"),
            ("PS4", "PS4"),
            ("Game ps4 pkg", "Game"),
            ("  ", "CUSA30009"),
        ]
        titles = []
        packages = {}
        for index, (raw, _expected) in enumerate(cases):
            tid = "CUSA3%04d" % index
            titles.append(_title(tid, raw))
            packages[tid] = [
                _release(
                    "https://1fichier.com/?n%d" % index,
                    hoster="1fichier.com",
                    group="n%d" % index,
                )
            ]
        source = _write_zip(self.tmp / "names.gssource", titles, packages)
        doc = superpsx.build_superpsx_catalog(source)
        for index, (raw, expected) in enumerate(cases):
            tid = "CUSA3%04d" % index
            name = doc["titles"][tid]["info"]["name"]
            self.assertEqual(name, expected, raw)
            self.assertLessEqual(len(name), 200)
            self.assertNotRegex(name, r"[<>\x00-\x1f\x7f\u00ae\u2122\u00a9]")

    def test_regions_and_cover_url_validation(self):
        long_icon = "https://cdn.example.test/" + "a" * 2000
        source = _write_zip(
            self.tmp / "meta.gssource",
            [
                _title("CUSA40001", "Region US", region="US", icon="https://cdn.example.test/ok.webp"),
                _title("CUSA40002", "Region Unknown", region="ZZ", icon="http://cdn.example.test/no.jpg"),
                _title("CUSA40003", "Region Blank", region="", icon=long_icon),
                _title("CUSA40004", "Region Asia", region="ASIA", icon="https://localhost/icon.jpg"),
                _title("CUSA40005", "Region JP", region="JP", icon="https://127.0.0.1/icon.jpg"),
            ],
            {
                "CUSA40001": [_release("https://1fichier.com/?r1", group="g1")],
                "CUSA40002": [_release("https://1fichier.com/?r2", group="g2")],
                "CUSA40003": [_release("https://1fichier.com/?r3", group="g3")],
                "CUSA40004": [_release("https://1fichier.com/?r4", group="g4")],
                "CUSA40005": [_release("https://1fichier.com/?r5", group="g5")],
            },
        )
        doc = superpsx.build_superpsx_catalog(source)
        self.assertEqual(doc["titles"]["CUSA40001"]["region"], "US")
        self.assertEqual(
            doc["titles"]["CUSA40001"]["info"]["cover_url"],
            "https://cdn.example.test/ok.webp",
        )
        self.assertNotIn("region", doc["titles"]["CUSA40002"])
        self.assertNotIn("cover_url", doc["titles"]["CUSA40002"]["info"])
        self.assertNotIn("region", doc["titles"]["CUSA40003"])
        self.assertNotIn("cover_url", doc["titles"]["CUSA40003"]["info"])
        self.assertEqual(doc["titles"]["CUSA40004"]["region"], "ASIA")
        self.assertNotIn("cover_url", doc["titles"]["CUSA40004"]["info"])
        self.assertEqual(doc["titles"]["CUSA40005"]["region"], "JP")
        self.assertNotIn("cover_url", doc["titles"]["CUSA40005"]["info"])
        self.assertEqual(
            set(doc["titles"]["CUSA40002"]["info"]), {"name", "type"}
        )

    def test_max_packages_cap_determinism_and_sorting(self):
        titles = [
            _title("CUSA50003", "Zeta"),
            _title("CUSA50001", "Alpha"),
            _title("CUSA50002", "Beta"),
        ]
        packages = {
            "CUSA50003": [],
            "CUSA50002": [],
            "CUSA50001": [
                _release(
                    "https://1fichier.com/?g%02d" % i,
                    hoster="1fichier.com",
                    group="g%02d" % i,
                    fw="9.00+",
                )
                for i in range(25)
            ],
        }
        # Other titles get one release each, out of order.
        packages["CUSA50003"].append(
            _release("https://1fichier.com/?z", group="z", fw="9.00+")
        )
        packages["CUSA50002"].append(
            _release("https://1fichier.com/?b", group="b", fw="9.00+")
        )
        source = _write_zip(self.tmp / "cap.gssource", titles, packages)
        first = superpsx.build_superpsx_catalog(source)
        self.assertEqual(list(first["titles"]), ["CUSA50001", "CUSA50002", "CUSA50003"])
        self.assertEqual(len(first["titles"]["CUSA50001"]["game"]), 20)

        reversed_packages = {
            tid: list(reversed(releases)) for tid, releases in packages.items()
        }
        source2 = _write_zip(
            self.tmp / "cap2.gssource",
            list(reversed(titles)),
            reversed_packages,
        )
        second = superpsx.build_superpsx_catalog(source2)
        self.assertEqual(first, second)

        limited = superpsx.build_superpsx_catalog(source, max_packages_per_title=2)
        self.assertEqual(len(limited["titles"]["CUSA50001"]["game"]), 2)
        none = superpsx.build_superpsx_catalog(source, max_packages_per_title=0)
        self.assertEqual(none["titles"], {})

    def test_skips_invalid_titles_and_titles_without_kept_packages(self):
        source = _write_zip(
            self.tmp / "invalid.gssource",
            [
                _title("bad", "Bad ID"),
                _title("CUSA6001", "Short ID"),
                _title("CUSA60001", "Only Update"),
                _title("CUSA60002", "Only Filekeeper"),
                _title("CUSA60003", "Good Game"),
            ],
            {
                "CUSA60001": [
                    _release(
                        "https://1fichier.com/?u",
                        kind="update",
                        hoster="1fichier.com",
                        group="g1",
                    )
                ],
                "CUSA60002": [
                    _release(
                        "https://filekeeper.net/x.pkg",
                        hoster="filekeeper.net",
                        group="g2",
                    )
                ],
                "CUSA60003": [
                    _release(
                        "https://mocha.my/share/good",
                        hoster="mocha.my",
                        group="g3",
                    )
                ],
            },
        )
        doc = superpsx.build_superpsx_catalog(source)
        self.assertEqual(list(doc["titles"]), ["CUSA60003"])
        validation = _validate(self, doc)
        self.assertTrue(validation["ok"], validation["errors"])

    def test_allowed_hosters_override(self):
        source = _write_zip(
            self.tmp / "hosters.gssource",
            [_title("CUSA70001", "Hosters")],
            {
                "CUSA70001": [
                    _release("https://vikingfile.com/f/h", group="g", hoster="vikingfile.com"),
                    _release("https://mocha.my/share/h", group="g", hoster="mocha.my"),
                    _release("https://1fichier.com/?h", group="g", hoster="1fichier.com"),
                ]
            },
        )
        only_mocha = superpsx.build_superpsx_catalog(
            source, allowed_hosters={"mocha.my"}
        )
        self.assertEqual(
            only_mocha["titles"]["CUSA70001"]["game"][0]["sources"],
            [{"access": "hoster", "urls": ["https://mocha.my/share/h"]}],
        )
        empty = superpsx.build_superpsx_catalog(source, allowed_hosters=set())
        self.assertEqual(empty["titles"], {})

    def test_reads_split_zip_members_and_extracted_directory(self):
        titles = [_title("CUSA80001", "One"), _title("CUSA80002", "Two"), _title("CUSA80003", "Three")]
        packages = {
            tid: [_release("https://1fichier.com/?%s" % tid, group="g" + tid)]
            for tid in ("CUSA80001", "CUSA80002", "CUSA80003")
        }
        zip_path = _write_zip(self.tmp / "split.gssource", titles, packages, parts=2)
        zip_doc = superpsx.build_superpsx_catalog(zip_path)
        directory = _write_source(self.tmp / "extracted", titles, packages, parts=2)
        dir_doc = superpsx.build_superpsx_catalog(directory)
        self.assertEqual(zip_doc, dir_doc)
        self.assertEqual(
            list(dir_doc["titles"]), ["CUSA80001", "CUSA80002", "CUSA80003"]
        )


class SuperPsxRealSourceTests(unittest.TestCase):
    def test_real_gssource_catalog_validates_and_contains_only_allowed_hosters(self):
        if not REAL_SOURCE.is_file():
            self.skipTest("real /tmp/superpsx.gssource is not available")
        doc = superpsx.build_superpsx_catalog(REAL_SOURCE)
        self.assertGreater(len(doc["titles"]), 2000)
        validation = _validate(self, doc)
        self.assertTrue(validation["ok"], validation["errors"])
        self.assertEqual(validation["titles"], len(doc["titles"]))
        self.assertEqual(validation["counts"]["direct"], 0)
        self.assertEqual(validation["counts"]["updates"], 0)
        self.assertEqual(validation["counts"]["dlc"], 0)
        for tid, title in doc["titles"].items():
            self.assertRegex(tid, TITLE_ID)
            self.assertEqual(title["info"]["type"], "game")
            self.assertNotIn("content_id", title)
            if "region" in title:
                self.assertIn(title["region"], {"US", "EU", "JP", "ASIA"})
            self.assertTrue(1 <= len(title["game"]) <= 20)
            for package in title["game"]:
                self.assertNotIn("content_id", package)
                self.assertTrue(1 <= len(package["sources"]) <= 10)
                for source in package["sources"]:
                    self.assertEqual(source["access"], "hoster")
                    self.assertEqual(len(source["urls"]), 1)
                    url = source["urls"][0]
                    self.assertTrue(url.startswith("https://"))
                    self.assertNotIn("archive.org", url.lower())
                    host = urlparse(url).hostname
                    self.assertIn(host, DEFAULT_HOSTERS)
        self.assertEqual(
            doc["titles"]["CUSA19610"]["info"]["name"],
            "13 Sentinels Aegis Rim",
        )


if __name__ == "__main__":
    unittest.main()
