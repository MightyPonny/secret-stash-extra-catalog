import json
import subprocess
import unittest
from pathlib import Path

from secretstash_updater import archive_org

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
VALIDATOR = HERE.parent / "registry_validate.cjs"


class ArchiveOrgCatalogTests(unittest.TestCase):
    def setUp(self):
        self.known = (FIXTURES / "packages_known.tsv").read_text(encoding="utf-8")
        self.relay = (FIXTURES / "relay-tasks.tsv").read_text(encoding="utf-8")

    def test_builds_v1_catalog_from_known_manifest_and_relay_urls(self):
        doc = archive_org.build_archive_catalog(self.known, self.relay)

        self.assertEqual(doc["format"], "secret-stash-catalog")
        self.assertEqual(doc["version"], 1)
        self.assertEqual(set(doc["titles"]), {"TEST00001", "TEST00002", "TEST00003"})

        title = doc["titles"]["TEST00001"]
        self.assertEqual(title["content_id"], "EP0001-TEST00001_00-TESTGAME00000001")
        self.assertEqual(title["region"], "EU")
        self.assertEqual(title["info"], {"name": "Test Game One", "type": "game"})
        self.assertEqual(set(title), {"game", "content_id", "region", "info"})

        package = title["game"][0]
        self.assertEqual(package["version"], "01.20")
        self.assertEqual(package["min_fw"], "7.50")
        self.assertEqual(package["size"], 2300313600)
        self.assertEqual(
            package["sources"],
            [{
                "access": "direct",
                "urls": [
                    "https://archive.org/download/test-one/Test%20Game%20One.pkg"
                ],
            }],
        )
        self.assertNotIn("sha256", package)
        self.assertEqual(
            set(package),
            {"sources", "version", "min_fw", "size"},
        )

    def test_skips_known_rows_without_download_url(self):
        doc = archive_org.build_archive_catalog(self.known, self.relay)
        self.assertEqual(len(doc["titles"]), 3)
        self.assertNotIn("TEST00004", doc["titles"])

    def test_cover_is_only_a_url_link_not_embedded_data(self):
        covers = {
            "TEST00001": "https://example.org/covers/one.jpg",
        }
        doc = archive_org.build_archive_catalog(self.known, self.relay, covers=covers)
        info = doc["titles"]["TEST00001"]["info"]
        self.assertEqual(
            info["cover_url"],
            "https://example.org/covers/one.jpg",
        )
        self.assertNotIn("cover_url", doc["titles"]["TEST00002"]["info"])
        blob = json.dumps(doc)
        self.assertNotIn("data:image", blob)
        self.assertNotIn("base64", blob)

    def test_ignores_non_https_cover_url(self):
        doc = archive_org.build_archive_catalog(
            self.known, self.relay, covers={"TEST00001": "http://example.org/a.jpg"}
        )
        self.assertNotIn("cover_url", doc["titles"]["TEST00001"]["info"])

    def test_is_deterministic_and_deduplicates_repeated_entries(self):
        first = archive_org.build_archive_catalog(self.known, self.relay)
        duplicated_relay = self.relay + "\n" + self.relay.strip().splitlines()[0] + "\n"
        second = archive_org.build_archive_catalog(self.known, duplicated_relay)
        self.assertEqual(first, second)
        self.assertEqual(
            len(first["titles"]["TEST00001"]["game"]), 1
        )

    def test_includes_relay_entry_missing_from_known_manifest(self):
        extra = (
            "done\tEP0009-TEST00099_00-TESTGAME00000099\tTEST00099\t123456\t"
            "https://example.org/download/example/Test%20Game.pkg\tTest Game\t1797550000\n"
        )
        doc = archive_org.build_archive_catalog(self.known, self.relay + extra)
        title = doc["titles"]["TEST00099"]
        self.assertEqual(title["info"], {"name": "Test Game", "type": "game"})
        self.assertEqual(title["region"], "EU")
        package = title["game"][0]
        self.assertEqual(package["size"], 123456)
        self.assertEqual(
            package["sources"][0]["urls"], ["https://example.org/download/example/Test%20Game.pkg"]
        )
        self.assertNotIn("version", package)

    def test_uses_us_region_for_up_content_ids(self):
        doc = archive_org.build_archive_catalog(self.known, self.relay)
        self.assertEqual(doc["titles"]["TEST00002"]["region"], "US")
        self.assertEqual(doc["titles"]["TEST00003"]["region"], "EU")

    def test_parses_firmware_code_and_omits_zero(self):
        self.assertEqual(archive_org.min_fw_from_code("07508000"), "7.50")
        self.assertEqual(archive_org.min_fw_from_code("05050000"), "5.05")
        self.assertEqual(archive_org.min_fw_from_code("04008000"), "4.00")
        self.assertIsNone(archive_org.min_fw_from_code("00000000"))
        self.assertIsNone(archive_org.min_fw_from_code("junk"))

    def test_official_validator_accepts_generated_catalog(self):
        doc = archive_org.build_archive_catalog(self.known, self.relay)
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
            self.skipTest("node is not installed")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["titles"], 3)
        self.assertEqual(result["counts"]["game"], 3)
        self.assertEqual(result["counts"]["direct"], 3)


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class ArchiveMetadataClientTests(unittest.TestCase):
    def test_rate_limits_requests_and_caches_responses(self):
        clock = FakeClock()
        calls = []

        def fetch(item_id):
            calls.append((item_id, clock.now))
            if len(calls) == 1:
                raise OSError("HTTP 403")
            return {"metadata": {"title": "Item " + item_id}, "is_dark": False}

        client = archive_org.ArchiveMetadataClient(
            min_interval=1.0, fetch=fetch, clock=clock.clock, sleep=clock.sleep
        )

        self.assertIsNone(client.get("item-a"))
        self.assertIsNone(client.get("item-a"))
        self.assertEqual(len(calls), 1)

        result = client.get("item-b")
        self.assertEqual(result["metadata"]["title"], "Item item-b")
        self.assertEqual(calls[1], ("item-b", 1.0))
        self.assertEqual(clock.sleeps, [1.0])

        client.get("item-b")
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(clock.sleeps), 1)

    def test_does_not_return_dark_item_as_usable(self):
        clock = FakeClock()
        client = archive_org.ArchiveMetadataClient(
            min_interval=1.0,
            fetch=lambda item_id: {"is_dark": True, "metadata": {}},
            clock=clock.clock,
            sleep=clock.sleep,
        )
        self.assertIsNone(client.get("dark-item"))


if __name__ == "__main__":
    unittest.main()
