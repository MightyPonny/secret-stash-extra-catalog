import json
import tempfile
import unittest
from pathlib import Path

from secretstash_updater import superpsx


class SuperPsxPasswordTests(unittest.TestCase):
    def test_copies_release_archive_password_to_hoster_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index").mkdir()
            (root / "packages").mkdir()
            (root / "catalog.json").write_text(
                json.dumps({"format": "embedded-catalog-v1", "formatVersion": 1}),
                encoding="utf-8",
            )
            titles = [
                {"titleId": "CUSA70001", "name": "Protected Game PS4", "region": "US",
                 "icon": "https://cdn.example.test/icon.jpg"},
                {"titleId": "CUSA70002", "name": "Open Game PS4", "region": "EU",
                 "icon": "https://cdn.example.test/icon2.jpg"},
            ]
            packages = {
                "CUSA70001": [
                    {"id": "a", "url": "https://1fichier.com/?aaa", "kind": "base",
                     "hoster": "1fichier.com", "groupId": "g1", "size": 100,
                     "requiredFirmware": "9.00+", "archivePassword": "SuperPSX"},
                    {"id": "b", "url": "https://mocha.my/share/bbb", "kind": "base",
                     "hoster": "mocha.my", "groupId": "g1",
                     "archivePassword": "SuperPSX"},
                ],
                "CUSA70002": [
                    {"id": "c", "url": "https://vikingfile.com/f/ccc", "kind": "base",
                     "hoster": "vikingfile.com", "groupId": "g2"},
                ],
            }
            (root / "index" / "titles-001.json").write_text(
                json.dumps({"titles": titles}), encoding="utf-8"
            )
            (root / "packages" / "titles-001.json").write_text(
                json.dumps({"titles": packages}), encoding="utf-8"
            )

            doc = superpsx.build_superpsx_catalog(root)
            self.assertEqual(doc["format"], "secret-stash-catalog")
            protected = doc["titles"]["CUSA70001"]["game"][0]["sources"]
            self.assertEqual(protected[0]["host_passwords"], ["SuperPSX"])
            self.assertTrue(all(s["host_passwords"] == ["SuperPSX"] for s in protected))
            open_sources = doc["titles"]["CUSA70002"]["game"][0]["sources"]
            self.assertNotIn("host_passwords", open_sources[0])


if __name__ == "__main__":
    unittest.main()
