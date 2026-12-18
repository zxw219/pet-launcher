import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.originals import youmind_cache_status
from scripts.update_youmind import refresh


class RefreshTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        (self.folder / "SKILL.md").write_text("test")
        self.records = {"manifest.json": b'{"categories":[{"file":"one.json","slug":"one","count":1}]}',
                        "one.json": b'[{"content":"example"}]'}

    def test_fresh_install_update_and_failed_refresh(self):
        self.assertEqual(refresh(self.folder, self.records.__getitem__), 1)
        self.assertTrue(youmind_cache_status(self.folder)["available"])
        self.records["one.json"] = b'[{"content":"version two"}]'
        refresh(self.folder, self.records.__getitem__)
        expected = self.records["one.json"]
        self.records["one.json"] = b"[]"
        with self.assertRaises(ValueError):
            refresh(self.folder, self.records.__getitem__)
        self.assertEqual((self.folder / "references/one.json").read_bytes(), expected)

    def test_unsafe_paths_never_downloaded(self):
        for name in ("../other.json", "CON.json", "nul.json", "manifest.json"):
            self.records["manifest.json"] = json.dumps({"categories": [{"file": name}]}).encode()
            with self.assertRaises(ValueError):
                refresh(self.folder, self.records.__getitem__)
        self.assertFalse((self.folder / "references").exists())
