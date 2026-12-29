import copy
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from secretstash_updater import availability

HERE = Path(__file__).resolve().parent
VALIDATOR = HERE.parent / "registry_validate.cjs"


def _validate_with_node(doc):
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
            timeout=20,
        )
    except FileNotFoundError:
        raise unittest.SkipTest("node is not installed")
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return json.loads(proc.stdout)


class ExtractArchiveItemTests(unittest.TestCase):
    def test_extracts_item_from_download_urls(self):
        self.assertEqual(
            availability.extract_archive_item(
                "https://archive.org/download/sscu-test-item-a/A%20Game.pkg"
            ),
            "sscu-test-item-a",
        )
        self.assertEqual(
            availability.extract_archive_item(
                "https://archive.org/download/my%20item/file.pkg"
            ),
            "my item",
        )
        self.assertEqual(
            availability.extract_archive_item(
                "https://www.archive.org/download/item/sub/file.pkg"
            ),
            "item",
        )

    def test_returns_none_for_non_archive_or_malformed_urls(self):
        cases = [
            "https://example.com/download/item/file.pkg",
            "https://notarchive.org/download/item/file.pkg",
            "https://archive.org/metadata/item",
            "https://archive.org/download/",
            "https://archive.org/download/item",
            "https://archive.org/download//file.pkg",
            "",
            "not a url",
            None,
        ]
        for value in cases:
            with self.subTest(value=value):
                self.assertIsNone(availability.extract_archive_item(value))


class CatalogAvailabilityTests(unittest.TestCase):
    def test_treats_dark_empty_and_available_metadata(self):
        responses = {
            "dark": {"is_dark": True, "files": [{"name": "a.pkg"}]},
            "empty": {"is_dark": False, "files": []},
            "missing-files": {"is_dark": False},
            "no-dark-key": {"files": [{"name": "a.pkg"}]},
            "live": {"is_dark": False, "files": [{"name": "a.pkg"}]},
        }
        calls = []

        def probe(item_id):
            calls.append(item_id)
            return responses[item_id]

        avail = availability.CatalogAvailability(probe=probe, min_interval=0)
        self.assertFalse(avail.is_item_available("dark"))
        self.assertFalse(avail.is_item_available("empty"))
        self.assertFalse(avail.is_item_available("missing-files"))
        self.assertTrue(avail.is_item_available("no-dark-key"))
        self.assertTrue(avail.is_item_available("live"))
        self.assertEqual(calls, ["dark", "empty", "missing-files", "no-dark-key", "live"])
        self.assertEqual(avail.reason_for("dark"), "dark")
        self.assertEqual(avail.reason_for("empty"), "empty")
        self.assertEqual(avail.reason_for("missing-files"), "empty")
        self.assertIsNone(avail.reason_for("no-dark-key"))
        self.assertIsNone(avail.reason_for("live"))

    def test_probe_errors_are_unavailable_without_raising(self):
        state = {"now": 100.0}
        sleeps = []
        calls = []

        def clock():
            return state["now"]

        def sleep(seconds):
            sleeps.append(seconds)
            state["now"] += seconds

        def probe(item_id):
            calls.append((item_id, state["now"]))
            raise OSError("403 forbidden")

        avail = availability.CatalogAvailability(
            probe=probe, min_interval=0, clock=clock, sleep=sleep
        )
        self.assertFalse(avail.is_item_available("broken"))
        self.assertEqual(
            calls, [("broken", 100.0), ("broken", 100.5), ("broken", 101.5)]
        )
        self.assertEqual(sleeps, [0.5, 1.0])
        self.assertEqual(avail.reason_for("broken"), "network")
        self.assertFalse(avail.is_item_available("broken"))
        self.assertEqual(len(calls), 3)

    def test_transient_probe_error_retries_then_succeeds(self):
        state = {"now": 100.0}
        sleeps = []
        calls = []

        def clock():
            return state["now"]

        def sleep(seconds):
            sleeps.append(seconds)
            state["now"] += seconds

        def probe(item_id):
            calls.append((item_id, state["now"]))
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    "https://archive.org/metadata/item", 503, "unavailable", {}, None
                )
            return {"is_dark": False, "files": [{"name": "a.pkg"}]}

        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "availability.json"
            avail = availability.CatalogAvailability(
                probe=probe,
                min_interval=0,
                cache_path=cache_path,
                clock=clock,
                sleep=sleep,
            )
            self.assertTrue(avail.is_item_available("item"))
            self.assertEqual(calls, [("item", 100.0), ("item", 100.5)])
            self.assertEqual(sleeps, [0.5])
            self.assertIsNone(avail.reason_for("item"))
            stored = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(
                stored["items"]["item"], {"checked_at": 100.5, "available": True}
            )

    def test_probe_retries_use_exponential_backoff_and_http_reason(self):
        state = {"now": 10.0}
        sleeps = []
        calls = []

        def clock():
            return state["now"]

        def sleep(seconds):
            sleeps.append(seconds)
            state["now"] += seconds

        def probe(item_id):
            calls.append(item_id)
            raise urllib.error.HTTPError(
                "https://archive.org/metadata/item", 503, "unavailable", {}, None
            )

        avail = availability.CatalogAvailability(
            probe=probe,
            min_interval=0,
            clock=clock,
            sleep=sleep,
            probe_retries=3,
            probe_backoff=0.25,
        )
        self.assertFalse(avail.is_item_available("item"))
        self.assertEqual(len(calls), 4)
        self.assertEqual(sleeps, [0.25, 0.5, 1.0])
        self.assertEqual(avail.reason_for("item"), "HTTP 503")

    def test_persistent_probe_error_is_cached_transiently_and_reprobed(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "availability.json"
            state = {"now": 1000.0}
            sleeps = []
            calls = []

            def clock():
                return state["now"]

            def sleep(seconds):
                sleeps.append(seconds)
                state["now"] += seconds

            def failing_probe(item_id):
                calls.append(item_id)
                raise OSError("network down")

            first = availability.CatalogAvailability(
                probe=failing_probe,
                cache_path=cache_path,
                max_age=3600,
                clock=clock,
                sleep=sleep,
                min_interval=0,
                probe_retries=1,
                probe_backoff=0.5,
            )
            self.assertFalse(first.is_item_available("item"))
            self.assertEqual(calls, ["item", "item"])
            self.assertEqual(sleeps, [0.5])
            self.assertEqual(first.reason_for("item"), "network")
            stored = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(
                stored["items"]["item"],
                {"checked_at": 1000.5, "available": False, "transient": True},
            )

            state["now"] = 1030.0
            within_calls = []

            def should_not_probe(item_id):
                within_calls.append(item_id)
                return {"is_dark": False, "files": [{"name": "a.pkg"}]}

            second = availability.CatalogAvailability(
                probe=should_not_probe,
                cache_path=cache_path,
                max_age=3600,
                clock=clock,
                sleep=sleep,
                min_interval=0,
            )
            self.assertFalse(second.is_item_available("item"))
            self.assertEqual(within_calls, [])

            state["now"] = 1061.0
            later_calls = []

            def later_probe(item_id):
                later_calls.append(item_id)
                return {"is_dark": False, "files": [{"name": "a.pkg"}]}

            third = availability.CatalogAvailability(
                probe=later_probe,
                cache_path=cache_path,
                max_age=3600,
                clock=clock,
                sleep=sleep,
                min_interval=0,
            )
            self.assertTrue(third.is_item_available("item"))
            self.assertEqual(later_calls, ["item"])
            stored = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(
                stored["items"]["item"], {"checked_at": 1061.0, "available": True}
            )

    def test_dark_metadata_is_cached_for_full_max_age(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "availability.json"
            state = {"now": 500.0}
            calls = []

            def clock():
                return state["now"]

            def dark_probe(item_id):
                calls.append(item_id)
                return {"is_dark": True, "files": []}

            first = availability.CatalogAvailability(
                probe=dark_probe,
                cache_path=cache_path,
                max_age=3600,
                clock=clock,
                min_interval=0,
            )
            self.assertFalse(first.is_item_available("item"))
            self.assertEqual(first.reason_for("item"), "dark")
            stored = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(
                stored["items"]["item"], {"checked_at": 500.0, "available": False}
            )

            state["now"] = 3000.0
            within_calls = []

            def should_not_probe(item_id):
                within_calls.append(item_id)
                return {"is_dark": False, "files": [{"name": "a.pkg"}]}

            second = availability.CatalogAvailability(
                probe=should_not_probe,
                cache_path=cache_path,
                max_age=3600,
                clock=clock,
                min_interval=0,
            )
            self.assertFalse(second.is_item_available("item"))
            self.assertEqual(within_calls, [])

            state["now"] = 4101.0
            later_calls = []

            def later_probe(item_id):
                later_calls.append(item_id)
                return {"is_dark": False, "files": [{"name": "a.pkg"}]}

            third = availability.CatalogAvailability(
                probe=later_probe,
                cache_path=cache_path,
                max_age=3600,
                clock=clock,
                min_interval=0,
            )
            self.assertTrue(third.is_item_available("item"))
            self.assertEqual(later_calls, ["item"])

    def test_corrupted_cache_file_is_ignored_and_extra_fields_are_tolerated(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "availability.json"
            cache_path.write_text("{not valid json", encoding="utf-8")
            calls = []

            def probe(item_id):
                calls.append(item_id)
                return {"is_dark": False, "files": [{"name": "a.pkg"}]}

            first = availability.CatalogAvailability(
                probe=probe,
                cache_path=cache_path,
                clock=lambda: 10.0,
                min_interval=0,
            )
            self.assertTrue(first.is_item_available("item"))
            self.assertEqual(calls, ["item"])
            stored = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(
                stored["items"]["item"], {"checked_at": 10.0, "available": True}
            )

            cache_path.write_text(
                json.dumps(
                    {
                        "items": {
                            "bad-time": {"checked_at": "x", "available": True},
                            "bad-bool-time": {"checked_at": True, "available": True},
                            "bad-available": {"checked_at": 9, "available": "yes"},
                            "future": {
                                "checked_at": 9.0,
                                "available": False,
                                "transient": False,
                                "extra": "ignored",
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            calls.clear()
            second = availability.CatalogAvailability(
                probe=probe,
                cache_path=cache_path,
                clock=lambda: 10.0,
                min_interval=0,
            )
            self.assertFalse(second.is_item_available("future"))
            self.assertEqual(calls, [])
            for item_id in ("bad-time", "bad-bool-time", "bad-available"):
                self.assertTrue(second.is_item_available(item_id))
            self.assertEqual(calls, ["bad-time", "bad-bool-time", "bad-available"])

    def test_rate_limit_is_respected_between_probe_retries(self):
        state = {"now": 100.0}
        sleeps = []
        calls = []

        def clock():
            return state["now"]

        def sleep(seconds):
            sleeps.append(seconds)
            state["now"] += seconds

        def probe(item_id):
            calls.append((item_id, state["now"]))
            if len(calls) == 1:
                raise OSError("temporary")
            return {"is_dark": False, "files": [{"name": "a.pkg"}]}

        avail = availability.CatalogAvailability(
            probe=probe,
            min_interval=1.0,
            clock=clock,
            sleep=sleep,
            probe_backoff=0.5,
        )
        self.assertTrue(avail.is_item_available("item"))
        self.assertEqual(calls, [("item", 100.0), ("item", 101.0)])
        self.assertEqual(sleeps, [0.5, 0.5])

    def test_caches_in_memory_and_rate_limits_probes_with_injected_clock(self):
        state = {"now": 100.0}
        sleeps = []
        calls = []

        def clock():
            return state["now"]

        def sleep(seconds):
            sleeps.append(seconds)
            state["now"] += seconds

        def probe(item_id):
            calls.append((item_id, state["now"]))
            return {"is_dark": False, "files": [{"name": "a.pkg"}]}

        avail = availability.CatalogAvailability(
            probe=probe, min_interval=1.0, clock=clock, sleep=sleep
        )
        self.assertTrue(avail.is_item_available("a"))
        self.assertTrue(avail.is_item_available("a"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])

        self.assertTrue(avail.is_item_available("b"))
        self.assertEqual(calls, [("a", 100.0), ("b", 101.0)])
        self.assertEqual(sleeps, [1.0])

        state["now"] += 5.0
        self.assertTrue(avail.is_item_available("c"))
        self.assertEqual(calls[-1], ("c", 106.0))
        self.assertEqual(sleeps, [1.0])

    def test_cache_file_hit_within_max_age_and_reprobe_after_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / ".cache" / "availability.json"
            state = {"now": 1000.0}
            calls = []

            def clock():
                return state["now"]

            def probe_live(item_id):
                calls.append(item_id)
                return {"is_dark": False, "files": [{"name": "a.pkg"}]}

            first = availability.CatalogAvailability(
                probe=probe_live,
                cache_path=cache_path,
                max_age=60,
                clock=clock,
                min_interval=0,
            )
            self.assertTrue(first.is_item_available("item"))

            state["now"] = 1030.0
            second_calls = []

            def probe_dark(item_id):
                second_calls.append(item_id)
                return {"is_dark": True, "files": []}

            second = availability.CatalogAvailability(
                probe=probe_dark,
                cache_path=cache_path,
                max_age=60,
                clock=clock,
                min_interval=0,
            )
            self.assertTrue(second.is_item_available("item"))
            self.assertEqual(second_calls, [])

            state["now"] = 1061.0
            self.assertFalse(second.is_item_available("item"))
            self.assertEqual(second_calls, ["item"])
            stored = json.loads(cache_path.read_text(encoding="utf-8"))
            entry = stored["items"]["item"]
            self.assertEqual(entry["available"], False)
            self.assertEqual(entry["checked_at"], 1061.0)

    def test_cache_file_write_is_atomic_and_leaves_no_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / ".cache" / "availability.json"
            avail = availability.CatalogAvailability(
                probe=lambda item_id: {"files": [{"name": "a.pkg"}]},
                cache_path=cache_path,
                min_interval=0,
                clock=lambda: 123.0,
            )
            real_replace = os.replace
            replaced = []

            def spy_replace(src, dst):
                replaced.append((Path(src), Path(dst)))
                return real_replace(src, dst)

            with mock.patch.object(availability.os, "replace", spy_replace):
                self.assertTrue(avail.is_item_available("item"))

            self.assertEqual(len(replaced), 1)
            src, dst = replaced[0]
            self.assertEqual(dst, cache_path)
            self.assertEqual(src.parent, cache_path.parent)
            self.assertEqual(sorted(os.listdir(cache_path.parent)), ["availability.json"])
            stored = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(
                stored["items"]["item"], {"checked_at": 123.0, "available": True}
            )

    def test_default_probe_uses_metadata_endpoint_with_user_agent_and_timeout(self):
        captured = {}

        class FakeResponse:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return self.payload

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["user_agent"] = request.get_header("User-agent")
            captured["timeout"] = timeout
            return FakeResponse(json.dumps({"is_dark": False, "files": [{"name": "x"}]}).encode())

        with mock.patch.object(availability.urllib.request, "urlopen", fake_urlopen):
            avail = availability.CatalogAvailability(min_interval=0)
            self.assertTrue(avail.is_item_available("some-item"))

        self.assertEqual(captured["url"], "https://archive.org/metadata/some-item")
        self.assertEqual(captured["user_agent"], "SecretStashCatalogsUpdater/0.1")
        self.assertEqual(captured["timeout"], 15)


def _catalog(doc):
    return {
        "format": "secret-stash-catalog",
        "version": 1,
        "titles": doc,
    }


MIXED = _catalog(
    {
        "CUSA00001": {
            "region": "US",
            "info": {"name": "Partial", "type": "game"},
            "game": [
                {
                    "version": "01.00",
                    "size": 100,
                    "sources": [
                        {
                            "access": "direct",
                            "urls": [
                                "https://archive.org/download/live-one/a.pkg",
                                "https://archive.org/download/dark-one/b.pkg",
                            ],
                        },
                        {
                            "access": "direct",
                            "urls": ["https://archive.org/download/dark-one/only.pkg"],
                        },
                    ],
                },
                {
                    "version": "01.01",
                    "size": 200,
                    "sources": [
                        {
                            "access": "direct",
                            "urls": ["https://archive.org/download/dark-one/c.pkg"],
                        }
                    ],
                },
            ],
            "updates": [
                {
                    "version": "01.02",
                    "size": 300,
                    "sources": [
                        {
                            "access": "direct",
                            "urls": ["https://archive.org/download/live-one/up.pkg"],
                        }
                    ],
                }
            ],
            "dlc": [
                {
                    "name": "Add-on",
                    "version": "01.03",
                    "size": 400,
                    "sources": [
                        {
                            "access": "direct",
                            "urls": ["https://archive.org/download/dark-one/dlc.pkg"],
                        }
                    ],
                }
            ],
        },
        "CUSA00002": {
            "region": "EU",
            "info": {"name": "All Dark", "type": "game"},
            "game": [
                {
                    "version": "01.00",
                    "size": 500,
                    "sources": [
                        {
                            "access": "direct",
                            "urls": ["https://archive.org/download/dark-one/d.pkg"],
                        }
                    ],
                }
            ],
        },
        "CUSA00003": {
            "region": "US",
            "info": {"name": "Other Host", "type": "game"},
            "game": [
                {
                    "version": "01.00",
                    "size": 600,
                    "sources": [
                        {
                            "access": "direct",
                            "urls": ["https://share.example.test/other.pkg"],
                        },
                        {
                            "access": "direct",
                            "urls": [
                                "https://archive.org/download/dark-one/e.pkg",
                                "https://mirror.example.test/fallback.pkg",
                            ],
                        },
                    ],
                }
            ],
        },
    }
)


class FakeAvailability:
    def __init__(self, mapping):
        self.mapping = dict(mapping)
        self.calls = []

    def is_item_available(self, item_id):
        self.calls.append(item_id)
        return self.mapping[item_id]


class FilterCatalogTests(unittest.TestCase):
    def test_mixed_catalog_filters_titles_packages_and_sources(self):
        original = copy.deepcopy(MIXED)
        fake = FakeAvailability(
            {"live-one": True, "dark-one": False}
        )
        available_doc, disabled_doc, report = availability.filter_catalog(
            MIXED, fake
        )

        self.assertEqual(MIXED, original)
        self.assertEqual(set(available_doc["titles"]), {"CUSA00001", "CUSA00003"})
        partial = available_doc["titles"]["CUSA00001"]
        self.assertEqual(len(partial["game"]), 1)
        self.assertEqual(
            partial["game"][0]["sources"],
            [
                {
                    "access": "direct",
                    "urls": [
                        "https://archive.org/download/live-one/a.pkg",
                    ],
                }
            ],
        )
        self.assertEqual(len(partial["updates"]), 1)
        self.assertNotIn("dlc", partial)
        other = available_doc["titles"]["CUSA00003"]
        self.assertEqual(
            other["game"][0]["sources"],
            [
                {"access": "direct", "urls": ["https://share.example.test/other.pkg"]},
                {"access": "direct", "urls": ["https://mirror.example.test/fallback.pkg"]},
            ],
        )

        self.assertEqual(set(disabled_doc["titles"]), {"CUSA00001", "CUSA00002"})
        disabled_partial = disabled_doc["titles"]["CUSA00001"]
        self.assertEqual(len(disabled_partial["game"]), 1)
        self.assertEqual(
            disabled_partial["game"][0]["sources"],
            [
                {
                    "access": "direct",
                    "urls": ["https://archive.org/download/dark-one/c.pkg"],
                }
            ],
        )
        self.assertEqual(len(disabled_partial["dlc"]), 1)
        self.assertNotIn("updates", disabled_partial)
        self.assertEqual(
            disabled_doc["titles"]["CUSA00002"],
            original["titles"]["CUSA00002"],
        )

        self.assertEqual(self._report(report), report)
        self.assertEqual(
            report["items"], {"dark-one": False, "live-one": True}
        )
        self.assertEqual(report["errors"], {})
        self.assertEqual(report["available_titles"], 2)
        self.assertEqual(report["disabled_titles"], 1)
        self.assertEqual(report["disabled_packages"], 3)

        available_again, disabled_again, report_again = availability.filter_catalog(
            MIXED, FakeAvailability({"live-one": True, "dark-one": False})
        )
        self.assertEqual(available_again, available_doc)
        self.assertEqual(disabled_again, disabled_doc)
        self.assertEqual(report_again, report)

    def test_filter_catalog_reports_error_reasons_alongside_bool_items(self):
        doc = _catalog(
            {
                "CUSA00010": {
                    "info": {"name": "Reasons", "type": "game"},
                    "game": [
                        {
                            "sources": [
                                {
                                    "access": "direct",
                                    "urls": [
                                        "https://archive.org/download/live-one/live.pkg",
                                        "https://archive.org/download/dark-one/dark.pkg",
                                        "https://archive.org/download/empty-one/empty.pkg",
                                        "https://archive.org/download/error-one/error.pkg",
                                    ],
                                }
                            ]
                        }
                    ],
                }
            }
        )

        def probe(item_id):
            if item_id == "live-one":
                return {"is_dark": False, "files": [{"name": "a.pkg"}]}
            if item_id == "dark-one":
                return {"is_dark": True, "files": []}
            if item_id == "empty-one":
                return {"is_dark": False, "files": []}
            raise urllib.error.HTTPError(
                "https://archive.org/metadata/error-one",
                503,
                "unavailable",
                {},
                None,
            )

        avail = availability.CatalogAvailability(
            probe=probe,
            min_interval=0,
            clock=lambda: 100.0,
            sleep=lambda seconds: None,
        )
        available_doc, disabled_doc, report = availability.filter_catalog(doc, avail)
        self.assertEqual(
            report["items"],
            {
                "dark-one": False,
                "empty-one": False,
                "error-one": False,
                "live-one": True,
            },
        )
        self.assertEqual(
            report["errors"],
            {
                "dark-one": "dark",
                "empty-one": "empty",
                "error-one": "HTTP 503",
            },
        )
        self.assertEqual(
            available_doc["titles"]["CUSA00010"]["game"][0]["sources"],
            [
                {
                    "access": "direct",
                    "urls": [
                        "https://archive.org/download/live-one/live.pkg",
                    ],
                }
            ],
        )
        self.assertIsNone(disabled_doc)

    @staticmethod
    def _report(report):
        return {
            "items": dict(sorted(report["items"].items())),
            "errors": dict(sorted(report.get("errors", {}).items())),
            "available_titles": report["available_titles"],
            "disabled_titles": report["disabled_titles"],
            "disabled_packages": report["disabled_packages"],
        }

    def test_all_dark_returns_none_available_and_full_disabled(self):
        doc = _catalog(
            {
                "CUSA00002": copy.deepcopy(MIXED["titles"]["CUSA00002"]),
                "CUSA00004": {
                    "info": {"name": "Also Dark", "type": "game"},
                    "game": [
                        {
                            "sources": [
                                {
                                    "access": "direct",
                                    "urls": [
                                        "https://archive.org/download/dark-two/x.pkg"
                                    ],
                                }
                            ]
                        }
                    ],
                },
            }
        )
        original = copy.deepcopy(doc)
        fake = FakeAvailability({"dark-one": False, "dark-two": False})
        available_doc, disabled_doc, report = availability.filter_catalog(doc, fake)
        self.assertIsNone(available_doc)
        self.assertEqual(disabled_doc, original)
        self.assertEqual(doc, original)
        self.assertEqual(report["available_titles"], 0)
        self.assertEqual(report["disabled_titles"], 2)
        self.assertEqual(report["disabled_packages"], 2)
        self.assertEqual(report["items"], {"dark-one": False, "dark-two": False})

    def test_all_available_keeps_doc_and_has_no_disabled_doc(self):
        live = _catalog(
            {
                "CUSA00005": {
                    "info": {"name": "Live", "type": "game"},
                    "game": [
                        {
                            "sources": [
                                {
                                    "access": "direct",
                                    "urls": [
                                        "https://archive.org/download/live-one/a.pkg",
                                        "https://example.test/b.pkg",
                                    ],
                                }
                            ]
                        }
                    ],
                }
            }
        )
        available_doc, disabled_doc, report = availability.filter_catalog(
            live, FakeAvailability({"live-one": True})
        )
        self.assertEqual(available_doc, live)
        self.assertIsNone(disabled_doc)
        self.assertEqual(report["items"], {"live-one": True})
        self.assertEqual(report["available_titles"], 1)
        self.assertEqual(report["disabled_titles"], 0)
        self.assertEqual(report["disabled_packages"], 0)

    def test_available_and_disabled_docs_pass_official_validator(self):
        available_doc, disabled_doc, _ = availability.filter_catalog(
            MIXED, FakeAvailability({"live-one": True, "dark-one": False})
        )
        for name, doc in (
            ("available", available_doc),
            ("disabled", disabled_doc),
        ):
            with self.subTest(name=name):
                result = _validate_with_node(doc)
                self.assertTrue(result["ok"], result["errors"])


if __name__ == "__main__":
    unittest.main()
