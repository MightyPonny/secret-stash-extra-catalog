import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from secretstash_updater import __main__ as cli
from secretstash_updater import fpkgi

HERE = Path(__file__).resolve().parent
VALIDATOR = HERE.parent / "registry_validate.cjs"
RAW_PKGZONE = HERE.parent / "out" / "PKG-Zone.raw.json"

SAMPLE = {
    "DATA": {
        "https://archive.org/download/sscu-test-item-a/A%20Game.pkg": {
            "title_id": "CUSA09267",
            "region": "USA",
            "name": "A Game",
            "version": "01.04",
            "size": 1000,
            "min_fw": "9.00",
            "cover_url": "https://icons.example/CUSA09267.png",
        },
        "https://archive.org/download/sscu-test-item-a/B%20Game.pkg": {
            "title_id": "CUSA09268",
            "region": "EUR",
            "name": "B <Game>",
            "version": "01.00",
            "size": 2000,
            "min_fw": "5.05",
            "cover_url": "http://insecure.example/B.png",
        },
        "https://share.deepstorage.dev/other.pkg": {
            "title_id": "CUSA12345",
            "region": "JAP",
            "name": "Other Host",
            "version": "1.0",
            "size": 3000,
            "min_fw": "9.00+",
            "cover_url": "https://icons.example/CUSA12345.png",
        },
        "not-a-url-uuid": {
            "title_id": "CUSA99999",
            "region": "USA",
            "name": "Mocha Share",
            "version": "01.00",
            "size": 4000,
            "min_fw": "9.00",
            "cover_url": "https://icons.example/CUSA99999.png",
        },
        "https://archive.org/download/sscu-test-item-a/Bad.pkg": {
            "title_id": "bad-id",
            "region": "USA",
            "name": "Bad Title",
            "version": "01.00",
            "size": 5000,
            "min_fw": "9.00",
            "cover_url": "https://icons.example/bad.png",
        },
    }
}


class FpkgiCatalogTests(unittest.TestCase):
    def test_converts_fpkgi_games_to_secret_stash_catalog_v1(self):
        doc = fpkgi.convert_fpkgi_games(SAMPLE)
        self.assertEqual(doc["format"], "secret-stash-catalog")
        self.assertEqual(doc["version"], 1)
        self.assertEqual(set(doc["titles"]), {"CUSA09267", "CUSA09268"})

        first = doc["titles"]["CUSA09267"]
        self.assertEqual(first["region"], "US")
        self.assertEqual(
            first["info"],
            {
                "name": "A Game",
                "type": "game",
                "cover_url": "https://icons.example/CUSA09267.png",
            },
        )
        self.assertEqual(
            first["game"],
            [
                {
                    "version": "01.04",
                    "min_fw": "9.00",
                    "size": 1000,
                    "sources": [
                        {
                            "access": "direct",
                            "urls": [
                                "https://archive.org/download/sscu-test-item-a/A%20Game.pkg"
                            ],
                        }
                    ],
                }
            ],
        )

    def test_sanitizes_name_and_drops_invalid_cover(self):
        doc = fpkgi.convert_fpkgi_games(SAMPLE)
        second = doc["titles"]["CUSA09268"]
        self.assertEqual(second["region"], "EU")
        self.assertEqual(second["info"], {"name": "B Game", "type": "game"})
        self.assertEqual(second["game"][0]["min_fw"], "5.05")

    def test_archive_org_only_can_be_disabled_and_handles_regions_and_plus_firmware(self):
        doc = fpkgi.convert_fpkgi_games(SAMPLE, archive_org_only=False)
        self.assertIn("CUSA12345", doc["titles"])
        title = doc["titles"]["CUSA12345"]
        self.assertEqual(title["region"], "JP")
        self.assertEqual(title["game"][0]["min_fw"], "9.00")

    def test_merges_duplicate_title_ids_dedupes_and_caps_packages(self):
        data = {"DATA": {}}
        for index in range(25):
            url = "https://archive.org/download/item/Game%d.pkg" % index
            data["DATA"][url] = {
                "title_id": "CUSA00419",
                "region": "USA",
                "name": "Test Drive Legends",
                "version": "01.00",
                "size": 1000 + index,
                "min_fw": "9.00",
                "cover_url": "https://icons.example/CUSA00419.png",
            }
        doc = fpkgi.convert_fpkgi_games(data)
        packages = doc["titles"]["CUSA00419"]["game"]
        self.assertEqual(len(packages), 20)
        self.assertEqual(len({p["sources"][0]["urls"][0] for p in packages}), 20)

    def test_bad_version_becomes_note_and_invalid_size_entry_is_skipped(self):
        data = {
            "DATA": {
                "https://archive.org/download/item/BadVersion.pkg": {
                    "title_id": "CUSA11111",
                    "region": "USA",
                    "name": "Bad Version",
                    "version": "1.2.3.4.5",
                    "size": 100,
                    "min_fw": "9.00",
                    "cover_url": "https://icons.example/CUSA11111.png",
                },
                "https://archive.org/download/item/BadSize.pkg": {
                    "title_id": "CUSA22222",
                    "region": "USA",
                    "name": "Bad Size",
                    "version": "01.00",
                    "size": 0,
                    "min_fw": "9.00",
                    "cover_url": "https://icons.example/CUSA22222.png",
                },
            }
        }
        doc = fpkgi.convert_fpkgi_games(data)
        self.assertEqual(set(doc["titles"]), {"CUSA11111"})
        package = doc["titles"]["CUSA11111"]["game"][0]
        self.assertNotIn("version", package)
        self.assertIn("note", package)

    def test_official_validator_accepts_converted_sample(self):
        doc = fpkgi.convert_fpkgi_games(SAMPLE, archive_org_only=False)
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
        self.assertEqual(result["counts"]["direct"], 3)


class FpkgiCliTests(unittest.TestCase):
    def test_cli_build_accepts_fpkgi_catalog_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            fpkgi_path = tmp / "games.json"
            fpkgi_path.write_text(json.dumps(SAMPLE), encoding="utf-8")
            out = tmp / "out"
            rc = cli.main(
                [
                    "build",
                    "--out",
                    str(out),
                    "--base-url",
                    "https://example.org/sscu",
                    "--pkgzone",
                    str(RAW_PKGZONE),
                    "--fpkgi",
                    str(fpkgi_path),
                ]
            )
            self.assertEqual(rc, 0)
            archive = json.loads((out / "catalogs" / "archiveorg-commercial.json").read_text())
            self.assertEqual(set(archive["titles"]), {"CUSA09267", "CUSA09268"})
            listing = json.loads(
                (out / "registry" / "api" / "registry" / "catalogs").read_text()
            )
            counts = {item["name"]: item["titles"] for item in listing["items"]}
            self.assertEqual(counts["Archive.org Commercial"], 2)
            self.assertEqual(counts["PKG-Zone Homebrew"], 231)


if __name__ == "__main__":
    unittest.main()
