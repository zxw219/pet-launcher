import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from core.settings import parse_config


class PortableSettingsTests(unittest.TestCase):
    def test_expand_filesystem_fields_only(self):
        data = {
            "icons": [
                {"id": "a", "name": "A", "target": "~/tool.exe"},
                {"id": "b", "name": "B", "kind": "lnk", "target": "$PROGRAMDATA/tool.lnk"},
                {"id": "c", "name": "C", "kind": "url", "target": "https://example.org/$PROGRAMDATA"},
                {"id": "d", "name": "D", "kind": "uwp", "target": "$PROGRAMDATA!App"},
            ],
            "skills": {"selector_repo": "~/selector", "skill_roots": ["~/skills"], "youmind_cache_roots": ["~/cache"]},
            "skill_center": {"entry": "~/app.py"},
        }
        home = Path.home()
        with patch.dict(os.environ, {"PROGRAMDATA": str(home / "common")}):
            cfg = parse_config(json.dumps(data))
        self.assertEqual(cfg["icons"][0]["target"], (home / "tool.exe").as_posix())
        self.assertEqual(cfg["icons"][1]["target"], (home / "common/tool.lnk").as_posix())
        self.assertEqual(cfg["icons"][2:], data["icons"][2:])
        self.assertEqual(cfg["skills"]["selector_repo"], (home / "selector").as_posix())
        self.assertEqual(cfg["skills"]["skill_roots"], [(home / "skills").as_posix()])
        self.assertEqual(cfg["skills"]["youmind_cache_roots"], [(home / "cache").as_posix()])
        self.assertEqual(cfg["skill_center"]["entry"], (home / "app.py").as_posix())

    @unittest.skipUnless(os.name == "nt", "Windows environment syntax")
    def test_windows_appdata(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(Path.home() / "local")}):
            cfg = parse_config('{"icons":[{"id":"a","name":"A","target":"%LOCALAPPDATA%/a.exe"}]}')
        self.assertEqual(cfg["icons"][0]["target"], (Path.home() / "local/a.exe").as_posix())
