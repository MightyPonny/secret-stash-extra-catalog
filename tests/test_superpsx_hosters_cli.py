import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from secretstash_updater import __main__ as cli
from secretstash_updater import availability as availability_module

HERE = Path(__file__).resolve().parent
RAW_PKGZONE = HERE.parent / "out" / "PKG-Zone.raw.json"


class SuperPsxHosterCliTests(unittest.TestCase):
    def test_cli_superpsx_hosters_filters_catalog_to_1fichier(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            (src / "index").mkdir(parents=True)
            (src / "packages").mkdir(parents=True)
            (src / "catalog.json").write_text(
                json.dumps({"format": "embedded-catalog-v1", "formatVersion": 1}),
                encoding="utf-8",
            )
            (src / "index" / "titles-001.json").write_text(
                json.dumps({"titles": [
                    {"titleId": "CUSA70003", "name": "Game PS4", "region": "US",
                     "icon": "https://cdn.example.test/i.jpg"}
                ]}),
                encoding="utf-8",
            )
            (src / "packages" / "titles-001.json").write_text(
                json.dumps({"titles": {
                    "CUSA70003": [
                        {"id": "1", "url": "https://1fichier.com/?ok", "kind": "base",
                         "hoster": "1fichier.com", "groupId": "g", "archivePassword": "SuperPSX"},
                        {"id": "2", "url": "https://mocha.my/share/dead", "kind": "base",
                         "hoster": "mocha.my", "groupId": "g"},
                        {"id": "3", "url": "https://vikingfile.com/f/dead", "kind": "base",
                         "hoster": "vikingfile.com", "groupId": "g"},
                    ]
                }}),
                encoding="utf-8",
            )
            out = root / "out"
            rc = cli.main([
                "build", "--out", str(out), "--base-url", "https://example.org",
                "--pkgzone", str(RAW_PKGZONE), "--superpsx", str(src),
                "--superpsx-hosters", "1fichier.com",
            ])
            self.assertEqual(rc, 0)
            doc = json.loads((out / "catalogs" / "superpsx-commercial.json").read_text())
            sources = doc["titles"]["CUSA70003"]["game"][0]["sources"]
            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0]["urls"], ["https://1fichier.com/?ok"])
            self.assertEqual(sources[0]["host_passwords"], ["SuperPSX"])


if __name__ == "__main__":
    unittest.main()
