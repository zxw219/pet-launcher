import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from core import launcher
from core.originals import (
    ORIGINALS, YOUMIND_SKILL_PATH, original_web_url, search_youmind_local, youmind_cache_status,
)
from core.skill_catalog import DEFAULT_SELECTOR_REPO, SkillCatalog, _parse_skill_md, _scan_skill_roots
from core.skill_logic import (
    assign_skill_families, build_dispatch_prompt, build_dsh_prompt, build_portable_prompt,
    classify, filter_and_score_skills, localize_skill, recommend_skills, reference_list,
)
from core.skill_store import SkillStore

ROOT = Path(__file__).resolve().parents[1]
SELECTOR = Path(DEFAULT_SELECTOR_REPO).expanduser()


def temporary_workspace():
    return tempfile.TemporaryDirectory(prefix=".skill-workbench-test-", dir=ROOT)


def write_file(path, content=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def wait_for(predicate, timeout=3):
    from PySide6.QtCore import QEventLoop, QTimer

    if predicate():
        return
    loop = QEventLoop()
    probe = QTimer()
    deadline = QTimer()
    deadline.setSingleShot(True)
    deadline.timeout.connect(loop.quit)

    def check():
        if predicate():
            loop.quit()

    probe.timeout.connect(check)
    probe.start(10)
    deadline.start(round(timeout * 1000))
    loop.exec()
    probe.stop()
    deadline.stop()
    if not predicate():
        raise AssertionError("Qt updates did not arrive before the deadline")


def skill(skill_id, **fields):
    return {"id": skill_id, "title": skill_id, "available": True, "status": "testing", **fields}


class FrontmatterTests(unittest.TestCase):
    def test_quoted_values_multiline_blocks_and_invocation_flags(self):
        with temporary_workspace() as folder:
            entry = write_file(Path(folder) / "SKILL.md", """---
name: "sample-skill"
description: |
  Line one
  Line two
when_to_use: >-
  Use when
  the task matches.
user-invocable: 'false'
disable-model-invocation: true
metadata:
  name: not-the-skill
---
# Heading
Body.
""")
            parsed = _parse_skill_md(entry)
            self.assertEqual(parsed, {
                "name": "sample-skill", "description": "Line one\nLine two\n",
                "whenToUse": "Use when the task matches.",
                "userInvocable": False, "modelInvocable": False,
            })
            entry.write_text(
                "---\nname: 'quoted''name'\ndescription: >\n  Folded\n  text.\n"
                "whenToUse: |-\n  Keep\n  lines.\nuserInvocable: false\n---\n",
                encoding="utf-8",
            )
            parsed = _parse_skill_md(entry)
            self.assertEqual(parsed["name"], "quoted'name")
            self.assertEqual(parsed["description"], "Folded text.\n")
            self.assertEqual(parsed["whenToUse"], "Keep\nlines.")
            self.assertFalse(parsed["userInvocable"])

    def test_body_fallback_case_insensitive_scan_priority_and_depth(self):
        with temporary_workspace() as folder:
            root = Path(folder)
            first, second = root / "one", root / "two"
            primary = write_file(first / "example" / "skill.md", "\ufeff# Title\n\nSentence one\nand two.\n\nOther.")
            duplicate = write_file(second / "example" / "SKILL.md", "\nDuplicate.")
            write_file(first / "one" / "two" / "three" / "at-limit" / "SKILL.md", "Visible.")
            write_file(first / "one" / "two" / "three" / "four" / "too-deep" / "SKILL.md", "Hidden.")
            for hidden in (".system", ".git", "node_modules", "__pycache__", ".venv"):
                write_file(first / hidden / "excluded" / "SKILL.md", "Hidden.")
            stats = {}
            with patch.dict(os.environ, {"PET_SKILL_TEST_ROOT": str(first)}):
                items = _scan_skill_roots(["$PET_SKILL_TEST_ROOT", str(second), str(root / "missing")], stats=stats)
            self.assertEqual(set(items), {"example", "at-limit"})
            self.assertEqual(items["example"]["path"], str(primary.resolve()))
            self.assertEqual(items["example"]["duplicate_paths"], [str(duplicate.resolve())])
            self.assertEqual(items["example"]["description"], "Sentence one and two.")
            self.assertTrue(items["example"]["userInvocable"])
            self.assertTrue(items["example"]["modelInvocable"])
            self.assertEqual(stats["scanned_roots"], 2)
            self.assertEqual(stats["missing_roots"], [str(root / "missing")])


class CatalogTests(unittest.TestCase):
    def test_real_selector_assets_are_read_in_place(self):
        with temporary_workspace() as folder:
            state_path = Path(folder) / "state.json"
            catalog = SkillCatalog({"selector_repo": str(SELECTOR)})
            snapshot = catalog.load(SkillStore(state_path))
            self.assertFalse(state_path.exists())
        self.assertGreater(snapshot.stats["localizations"], 100)
        by_id = {row["id"]: row for row in snapshot.skills}
        film = next(family for family in snapshot.families if family["id"] == "film-knowledge")
        self.assertIn("film-knowledge", film["rootIds"])
        self.assertTrue(by_id["film-knowledge"]["familyRoot"])
        self.assertTrue(any(row["id"] in film["memberIds"] and row.get("familyId") == "film-knowledge"
                            and not row.get("familyRoot") for row in snapshot.skills))
        for pack in ("image-prompt-reverse", "prompt-reverse-engineer"):
            row = by_id[f"pack:{pack}"]
            self.assertTrue(row["available"])
            self.assertEqual(Path(row["path"]).resolve(), (SELECTOR / "packs" / pack / "SKILL.md").resolve())
            self.assertTrue(Path(row["path"]).is_file())
        self.assertIn("originalTitle", by_id["cinematic-frame-director"])
        self.assertGreater(snapshot.stats["total"], 200)
        recommendations = recommend_skills(snapshot.skills, "雨夜车站的静态电影画面提示词")
        self.assertTrue(recommendations)
        self.assertTrue(any(row["category"] == "image" for row in recommendations[:3]))

    def test_missing_assets_and_unavailable_curated_card(self):
        with temporary_workspace() as folder:
            root = Path(folder)
            store = SkillStore(root / "state.json")
            with patch.dict(os.environ, {"PET_SELECTOR_TEST_ROOT": str(root / "selector")}):
                catalog = SkillCatalog({"selector_repo": "%PET_SELECTOR_TEST_ROOT%", "skill_roots": []},
                                       youmind_profile=root / "unused-profile")
                missing = catalog.load(store)
            self.assertEqual(missing.stats["available"], 0)
            self.assertTrue(missing.warnings)
            write_file(root / "selector" / "curated-skills.json", json.dumps([
                {"id": "missing", "title": "精选卡片", "category": "image"},
            ]))
            store.set_choice("missing", "watch", True)
            store.add_review("missing", 4)
            card = catalog.load(store).skills[0]
            self.assertFalse(card["available"])
            self.assertEqual((card["status"], card["favorite"], card["reviewCount"], card["averageRating"]),
                             ("watch", True, 1, 4.0))


class SkillLogicTests(unittest.TestCase):
    def test_classification_order_and_all_categories(self):
        cases = [
            ("mj-browser", "分镜", "execution"),
            ("camera-lens-anchoring", "STORYBOARD", "storyboard"),
            ("motion", "为音乐视频制作提示词", "video"),
            ("cinematography-helper", "image generation prompt", "image"),
            ("cinematography-back-lighting", "浏览器", "knowledge"),
            ("reverse-method", "参考解析", "reverse"),
            ("script-helper", "小说和剧本", "writing"),
            ("query-helper", "浏览器检索", "browser"),
            ("office-helper", "整理 XLSX 表格", "documents"),
            ("preview", "Blender", "3d"),
            ("debugger", "代码开发", "coding"),
            ("task-helper", "记录节奏", "other"),
        ]
        for name, description, category in cases:
            with self.subTest(category=category):
                self.assertEqual(classify(name, description), category)

    def test_family_priority_localization_and_search(self):
        families = [
            {"id": "broad", "prefixes": ["film-"], "rootIds": ["film-main"]},
            {"id": "exact", "title": {"zh": "电影蓝调库", "en": "Film Notebook"},
             "rootIds": ["exact-main"], "memberIds": ["film-child"]},
        ]
        root, child, retired, unavailable = assign_skill_families([
            skill("exact-main", title="电影库", category="knowledge"),
            skill("film-child", title="Original Frame", description="camera", category="image",
                  userInvocable=False, modelInvocable=True, status="keep", favorite=True),
            skill("film-retired", status="retired"),
            skill("offline", available=False),
        ], families)
        self.assertEqual(child["familyId"], "exact")
        self.assertFalse(child["userInvocable"])
        self.assertTrue(child["modelInvocable"])
        child = localize_skill(child, {"film-child": {
            "title": "夜景片段", "description": "雨夜的画面", "keywords": ["底片"],
        }})
        self.assertEqual(child["originalTitle"], "Original Frame")
        self.assertEqual(child["originalDescription"], "camera")
        self.assertEqual(child["whenToUse"], child["description"])
        records = [root, child, retired, unavailable]
        self.assertEqual(filter_and_score_skills(records), [root])
        self.assertEqual(filter_and_score_skills(records, status_filter="retired"), [retired])
        self.assertEqual(filter_and_score_skills(records, "底片 CAMERA 蓝调库 camera"), [child])
        self.assertEqual(filter_and_score_skills(records, "底片 无匹配"), [])
        self.assertIn(child, filter_and_score_skills(records, show_children=True))
        self.assertIn(child, filter_and_score_skills(records, favorites_only=True))
        self.assertIn(unavailable, filter_and_score_skills(records, available_only=False))
        exact = skill("a", title="夜景", description="底片", status="keep")
        partial = skill("b", title="夜景记录", keywords=["底片"], favorite=True)
        self.assertEqual(filter_and_score_skills([partial, exact], "夜景 底片"), [exact, partial])

    def test_recommendations_reject_unavailable_and_hidden_skills(self):
        matching = skill("good", title="静态电影画面提示词", category="image")
        records = [
            skill("a", title=matching["title"], favorite=True, status="retired"),
            skill("b", title=matching["title"], available=False),
            skill("c", title="表格"),
            matching,
        ]
        recommended = recommend_skills(records, "雨夜车站的静态电影画面提示词")
        self.assertEqual([row["id"] for row in recommended], ["good"])
        self.assertTrue(recommended[0]["reason"].startswith("用途匹配："))
        self.assertEqual(recommend_skills([skill("a", keywords=["摄影"])], "a" * 1000 + "摄影"), [])
        self.assertEqual(recommend_skills([skill("a", keywords=["video"])], "视频 视频")[0]["reason"], "用途匹配：视频")

    def test_reference_list_hides_special_files_sorted_and_bounded(self):
        with temporary_workspace() as folder:
            root = Path(folder)
            entry = write_file(root / "SKILL.md")
            kept = ["a.CSV", "notes/guide.md", "notes/settings.JSON", "notes/setup.YML", "template.yaml"]
            for name in [*kept, "notes/SKILL.md", ".private.txt", ".hidden/data.json", "image.png", "code.py"]:
                write_file(root / name)
            self.assertEqual(reference_list(str(entry)), kept)
            for index in reversed(range(50)):
                write_file(root / "z" / f"{index:02d}.txt")
            expanded = [*kept, *(f"z/{index:02d}.txt" for index in range(50))]
            self.assertEqual(reference_list(str(entry), 99), expanded[:40])
            self.assertEqual(reference_list(str(entry), 2), expanded[:2])

    def test_portable_and_dsh_draft_formats(self):
        with temporary_workspace() as folder:
            root = Path(folder)
            path = write_file(root / "main" / "SKILL.md")
            write_file(path.parent / "references" / "guide.md")
            main = skill("native-main", title="主入口", path=str(path), userInvocable=True)
            helper = skill("native-helper", title="辅助入口", path=str(root / "helper" / "SKILL.md"))
            pack = skill("pack:example", path=str(root / "pack" / "SKILL.md"))
            path_only = skill("path-only", path=str(root / "other" / "SKILL.md"), userInvocable=False)
            invalid_slash_id = skill("legacy_id", path=str(root / "legacy" / "SKILL.md"))
            roles = {"native-helper": "补充资料"}
            brief = "雨夜车站"
            text = build_portable_prompt([helper, main], main["id"], roles, brief)
            self.assertLess(text.index("1. 【主技能】主入口"), text.index("2. 【辅助技能】辅助入口"))
            self.assertIn("职责：补充资料", text)
            self.assertIn(f"技能入口：{path.resolve()}", text)
            self.assertIn("参考文件：references/guide.md", text)
            self.assertIn(f"我的需求：\n{brief}", text)
            self.assertEqual(build_dispatch_prompt("portable", [helper, main], main["id"], roles, brief), (text, []))

            dsh, warnings = build_dsh_prompt([pack, helper, main, path_only, invalid_slash_id], main["id"], roles, brief)
            self.assertEqual(dsh.splitlines()[:3], ["/native-main", "/native-helper", ""])
            self.assertEqual(dsh.splitlines().count("/native-helper"), 1)
            self.assertNotIn("[DSH技能选择:", dsh)
            self.assertNotIn("/pack:", dsh)
            self.assertNotIn("/legacy_id", dsh)
            self.assertIn(f"请完整读取技能入口 {pack['path']}", dsh)
            self.assertIn(f"请完整读取技能入口 {path_only['path']}", dsh)
            self.assertIn("职责：补充资料", dsh)
            self.assertTrue(warnings and "手动模式" in warnings[0])

            single, warnings = build_dispatch_prompt("dsh_slash", [main], main["id"], {}, "任" * 6001)
            self.assertTrue(single.startswith("/native-main\n\n我的需求：\n"))
            self.assertIn("任" * 6000 + "\n\n本次主要使用", single)
            self.assertFalse(warnings)
            text = build_portable_prompt([main], main["id"], {main["id"]: "责" * 1001}, "任" * 6001)
            self.assertIn("责" * 1000 + "\n", text)
            self.assertNotIn("责" * 1001, text)


class StoreTests(unittest.TestCase):
    def setUp(self):
        directory = temporary_workspace()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "data" / "skill_state.json"
        self.store = SkillStore(self.path)

    def test_atomic_persistence_and_failed_replace(self):
        self.store.set_choice("film", "keep", True)
        before = self.path.read_bytes()
        loaded = SkillStore(self.path)
        self.assertEqual(loaded.choices, self.store.choices)
        self.assertEqual(json.loads(before)["schemaVersion"], 2)
        with patch("core.settings.os.replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                self.store.set_choice("film", "watch")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.choices, loaded.choices)
        self.assertFalse(self.path.with_name("skill_state.json.tmp").exists())

    def test_dsh_objects_arrays_and_newer_choices_merge(self):
        self.store.set_choice("film", "testing")
        single = self.store.add_trial("film", "电影", "试用", "dsh", "/film")
        future = "2099-12-08T08:00:00.123Z"
        incoming = {
            "schemaVersion": 1,
            "choices": {
                "film": {"status": "watch", "favorite": True, "updatedAt": future},
                "fresh": {"status": "testing", "favorite": False, "updatedAt": future},
            },
            "trials": {
                single["id"]: single,
                "imported": {**single, "id": "imported", "time": future},
            },
            "reviews": {
                "rating": {"id": "rating", "skillId": "film", "trialId": "imported",
                           "rating": 4, "note": "有效", "time": future},
            },
        }
        self.assertEqual(self.store.import_dsh_json(json.dumps(incoming)), {
            "choices_added": 1, "choices_updated": 1, "trials_added": 1, "reviews_added": 1,
        })
        self.assertEqual(self.store.choices["film"]["status"], "watch")
        self.assertEqual(len(self.store.trials), 2)
        incoming["trials"] = list(incoming["trials"].values())
        incoming["reviews"] = list(incoming["reviews"].values())
        incoming["choices"]["film"].update(status="retired", updatedAt="2000-01-01T00:00:00Z")
        self.assertEqual(set(self.store.import_dsh_json(json.dumps(incoming)).values()), {0})
        self.assertEqual(self.store.choices["film"]["status"], "watch")
        self.assertEqual(self.store.skill_rating_summary("film"), (1, 4.0))
        exported = json.loads(self.store.export_json())
        self.assertEqual(exported["reviews"]["rating"]["trialId"], "imported")
        self.assertEqual(exported["trials"]["imported"]["sessionId"], "pet-launcher")
        self.assertEqual(SkillStore(self.path).trials, self.store.trials)

    def test_combination_reviews_are_isolated_after_reload_and_retention(self):
        single = self.store.add_trial("film", "电影", "单用", "chatgpt", "草稿")
        combined = self.store.add_trial("film", "电影", "组合", "dsh", "/film", kind="combination",
                                        primary_id="film", members=[
                                            {"skillId": "film", "title": "电影", "role": "主", "isPrimary": True},
                                            {"skillId": "helper", "title": "辅助", "role": "辅", "isPrimary": False},
                                        ])
        self.store.add_review("film", 2, trial_id=single["id"], status="watch", favorite=True)
        for update in ({"status": "keep"}, {"favorite": False}):
            with self.assertRaises(ValueError):
                self.store.add_review("film", 5, trial_id=combined["id"], **update)
        review = self.store.add_review("film", 5, "字" * 2001, trial_id=combined["id"])
        self.assertEqual(len(review["note"]), 2000)
        self.assertEqual(self.store.skill_rating_summary("film"), (1, 2.0))
        self.assertEqual(self.store.choices["film"]["status"], "watch")
        self.assertTrue(self.store.choices["film"]["favorite"])
        for rating in (0, 6, 4.5, True):
            with self.assertRaises(ValueError):
                self.store.add_review("film", rating)

        later = datetime(2099, 1, 1, tzinfo=timezone.utc)
        extra = [{**single, "id": str(index), "time": (later + timedelta(seconds=index)).isoformat()}
                 for index in range(501)]
        self.store.import_dsh_json(json.dumps({"schemaVersion": 1, "trials": extra}))
        reloaded = SkillStore(self.path)
        self.assertEqual(len(reloaded.trials), 500)
        self.assertEqual(reloaded.trials[-1]["id"], "1")
        self.assertEqual(len(reloaded.reviews), 2)
        self.assertEqual(reloaded.skill_rating_summary("film"), (1, 2.0))


class OriginalsTests(unittest.TestCase):
    def test_only_fixed_web_ids_are_accepted(self):
        self.assertEqual(len(ORIGINALS), 3)
        self.assertEqual(original_web_url("visual-cookbook"), "https://prompts.vigocreativeai.com/site/")
        self.assertEqual(original_web_url("promptfill"), "https://www.aipromptfill.com/")
        for value in ("youmind", "https://example.com", "https://www.aipromptfill.com/", "unknown", ""):
            self.assertIsNone(original_web_url(value))

    def test_chrome_discovery_priority_arguments_and_fallback(self):
        url = original_web_url("promptfill")
        environment = {"ProgramFiles": "C:/first", "ProgramFiles(x86)": "C:/second", "LOCALAPPDATA": "C:/third"}
        with patch.dict(os.environ, environment, clear=True), patch.object(launcher.os.path, "isfile") as exists, \
                patch.object(launcher.subprocess, "Popen") as popen, patch.object(launcher, "launch") as fallback:
            for invalid in ("http://example.com", "file:///C:/test", "https://"):
                self.assertEqual(launcher.open_url_in_chrome(invalid)[0], launcher.DENIED)
            exists.assert_not_called()
            popen.assert_not_called()
            exists.side_effect = [False, True]
            status, _notice = launcher.open_url_in_chrome(url)
            self.assertEqual(status, launcher.STARTED)
            command = popen.call_args.args[0]
            self.assertEqual(Path(command[0]), Path("C:/second/Google/Chrome/Application/chrome.exe"))
            self.assertEqual(command[1:], ["--new-window", url])
            self.assertEqual(popen.call_args.kwargs["creationflags"],
                             launcher.subprocess.DETACHED_PROCESS | launcher.subprocess.CREATE_NEW_PROCESS_GROUP)
            fallback.assert_not_called()
            exists.side_effect = None
            exists.return_value = False
            fallback.return_value = (launcher.STARTED, 0)
            status, notice = launcher.open_url_in_chrome(url)
            self.assertEqual(status, launcher.STARTED)
            self.assertIn("系统默认浏览器", notice)
            self.assertEqual((fallback.call_args.args[0].kind, fallback.call_args.args[0].path), ("url", url))

    def test_local_cache_search_filters_media_and_preserves_full_template(self):
        with temporary_workspace() as folder:
            selector = Path(folder)
            write_file(selector / YOUMIND_SKILL_PATH, "Original library.")
            references = (selector / YOUMIND_SKILL_PATH).parent / "references"
            cache = {"totalPrompts": 6, "categories": [{"slug": "portrait", "file": "portrait.json", "count": 6}]}
            manifest = write_file(references / "manifest.json", json.dumps(cache))
            self.assertFalse(youmind_cache_status(selector)["available"])
            records = [
                {"id": "unillustrated", "content": "portrait rain", "sourceMedia": []},
                {"id": "best", "title": "Rain portrait", "content": "rain " * 80,
                 "sourceMedia": ["https://example.com/photo.jpg", "unused"], "attribution": "Original author"},
                *({"id": index, "title": "Plain", "content": "portrait", "sourceMedia": ["https://example.com/p.jpg"]}
                  for index in range(4)),
            ]
            write_file(references / "portrait.json", json.dumps(records))
            status = youmind_cache_status(selector)
            self.assertTrue(status["available"])
            self.assertEqual(status["category_count"], 1)
            self.assertIsNone(status["updated_at"])
            before = manifest.read_bytes()
            result = search_youmind_local(selector, "portrait rain", category="portrait", limit=8)
            self.assertEqual(result["scanned_records"], 6)
            items = result["items"]
            self.assertEqual(len(items), 3)
            self.assertEqual(items[0]["id"], "best")
            self.assertEqual(items[0]["sourceMedia"], records[1]["sourceMedia"][:1])
            self.assertEqual(items[0]["content"], records[1]["content"])
            self.assertLessEqual(len(items[0]["preview"]), 100)
            self.assertEqual(items[0]["attribution"], "Original author")
            self.assertEqual(manifest.read_bytes(), before)


class WorkbenchOffscreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        directory = temporary_workspace()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.selector = self.root / "selector"
        self.skill_root = self.root / "skills"
        self.icons = [
            {"id": "chatgpt", "name": "ChatGPT", "kind": "uwp", "target": "Sample!App"},
            {"id": "dsh", "name": "DSH", "kind": "exe", "target": "DSH.exe"},
        ]
        for icon, avatar in zip(self.icons, ("chatgpt.png", "dsh.png")):
            icon.update(avatar=str(ROOT / "assets" / avatar), _avatar=str(ROOT / "assets" / avatar))
        self.config = {"selector_repo": str(self.selector), "skill_roots": [str(self.skill_root)]}
        self.catalog = SkillCatalog(self.config, youmind_profile=self.root / "unused-profile")
        for skill_id, description in (
            ("film-root", "image prompt camera"), ("film-child", "image storyboard camera"),
            ("lighting", "light camera"),
        ):
            write_file(self.skill_root / skill_id / "SKILL.md",
                       f"---\nname: {skill_id}\ndescription: {description}\n---\n")
        write_file(self.skill_root / "film-root" / "references" / "guide.md", "Guide.")
        write_file(self.selector / "curated-skills.json", json.dumps([
            {"id": "film-root", "title": "电影库", "category": "image"},
            {"id": "film-child", "title": "电影分镜", "category": "storyboard"},
            {"id": "unavailable", "title": "未安装", "category": "image"},
        ]))
        write_file(self.selector / "skill-families.json", json.dumps({"families": [{
            "id": "film", "title": {"zh": "电影库"}, "rootIds": ["film-root"], "memberIds": ["film-child"],
        }]}))
        write_file(self.selector / "packs" / "image-prompt-reverse" / "SKILL.md", "Original pack.")
        write_file(self.selector / YOUMIND_SKILL_PATH, "Original library.")

    def choose_skill(self, window, skill_id):
        self.assertTrue(window._catalog_model.find(skill_id).isValid())
        window._catalog_view.focus_row(skill_id)
        window._current_choose.click()

    def test_open_search_select_reorder_preview_and_dispatch_signal(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QSignalSpy, QTest
        from PySide6.QtWidgets import QLineEdit, QPushButton

        from ui.panel import Panel, SearchGlyph, SkillGlyph
        from ui.pet_window import PetWindow
        from ui.skill_window import SkillWindow

        pet = PetWindow(str(ROOT / "assets" / "pet.png"), size=96)
        panel = Panel(self.icons, rows=[["chatgpt"], ["dsh"]])
        store = SkillStore(self.root / "state.json")
        window = SkillWindow(self.icons, self.catalog, store, self.config)
        for widget in (pet, panel, window):
            self.addCleanup(widget.close)
        pet.skill_workbench_requested.connect(window.show_centered)
        panel.skill_workbench_requested.connect(window.show_centered)
        pet_spy = QSignalSpy(pet.skill_workbench_requested)
        panel_spy = QSignalSpy(panel.skill_workbench_requested)
        dispatch_spy = QSignalSpy(window.dispatch_requested)

        last_row = panel.layout().itemAt(1).layout()
        self.assertIsInstance(last_row.itemAt(1).widget(), SkillGlyph)
        self.assertIsInstance(last_row.itemAt(2).widget(), SearchGlyph)
        QTest.mouseDClick(pet, Qt.LeftButton)
        self.assertEqual(pet_spy.count(), 1)
        self.assertIsNone(pet._drag_origin)
        self.assertTrue(window.isVisible())
        screen = self.qt.primaryScreen().availableGeometry()
        self.assertLessEqual(window.width(), int(screen.width() * 0.9))
        self.assertLessEqual(window.height(), int(screen.height() * 0.9))
        window.hide()
        panel._skill_toggle.click()
        self.assertEqual(panel_spy.count(), 1)
        self.assertTrue(window.isVisible())

        self.assertFalse(window._catalog_model.find("film-child").isValid())
        window._catalog_view.focus_row(("family", "film"))
        window._current_choose.click()
        self.assertTrue(window._catalog_model.find("film-child").isValid())
        window._search.setText("storyboard camera")
        QTest.qWait(200)
        self.assertTrue(window._catalog_model.find("film-child").isValid())
        self.assertFalse(window._catalog_model.find("film-root").isValid())
        window._search.setText("storyboard unmatched")
        QTest.qWait(200)
        self.assertFalse(window._catalog_model.find("film-child").isValid())
        window._clear_filters()

        window._dispatch_buttons[""].click()
        self.assertIn("填写任务", window._draft_status.text())
        self.assertEqual(dispatch_spy.count(), 0)
        window._task.setPlainText("测试 image prompt")
        window._recommend()
        self.assertTrue(window._recommend_scroll.isVisible())
        self.choose_skill(window, "film-root")
        self.assertIn("【主技能】电影库", window._preview.toPlainText())
        self.assertIn("references/guide.md", window._preview.toPlainText())
        window._dispatch_buttons[""].click()
        self.assertEqual(dispatch_spy.at(0)[0], "")

        window._combine.click()
        window._task.setPlainText("测试 image prompt")
        window._dispatch_buttons["dsh"].click()
        self.assertIn("至少需要", window._draft_status.text())
        self.assertEqual(dispatch_spy.count(), 1)
        window._show_children.setChecked(True)
        for skill_id in ("film-root", "film-child", "lighting", "pack:image-prompt-reverse"):
            self.choose_skill(window, skill_id)
        window._move_helper("lighting", -1)
        window._set_primary("film-child")
        current = window._selected_cards.itemAt(1).widget()
        current.findChild(QLineEdit).setText("负责确定摄影方案")
        window._dispatch_buttons["dsh"].click()
        self.assertEqual(dispatch_spy.count(), 1)
        confirmed = window._preview.toPlainText()
        window._dispatch_buttons["dsh"].click()
        agent, draft, payload = dispatch_spy.at(1)
        self.assertEqual(draft, confirmed)
        self.assertEqual(agent, "dsh")
        self.assertEqual(draft.splitlines()[:4], ["/film-child", "/film-root", "/lighting", ""])
        self.assertEqual(payload["kind"], "combination")
        self.assertEqual(payload["primary_id"], "film-child")
        self.assertEqual(payload["members"][1]["role"], "负责确定摄影方案")
        self.assertTrue(payload["warnings"])
        self.assertTrue(window._draft_warning.isVisible())
        window._draft_format.setCurrentIndex(window._draft_format.findData("portable"))
        self.assertIn("【主技能】电影分镜", window._preview.toPlainText())
        self.assertFalse(window._draft_warning.isVisible())
        QTest.keyClick(window._task, Qt.Key_Escape)
        self.assertFalse(window.isVisible())

    def test_details_dialog_stays_above_workbench_on_reopen(self):
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtWidgets import QDialog, QPushButton

        from ui.skill_window import SkillWindow

        store = SkillStore(self.root / "state.json")
        window = SkillWindow(self.icons, self.catalog, store, self.config)
        self.addCleanup(window.close)
        window.show_centered()
        window._task.setPlainText("保留正在编辑的任务")
        self.choose_skill(window, "film-root")
        draft = window._preview.toPlainText()
        observed = {}

        def reopen_workbench():
            dialog = self.qt.activeModalWidget() or window.findChild(QDialog)
            try:
                observed["owner"] = dialog.parentWidget()
                observed["topmost"] = bool(dialog.windowFlags() & Qt.WindowStaysOnTopHint)
                observed["modality"] = dialog.windowModality()
                with patch.object(window, "_force_foreground") as foreground:
                    window.show_centered()
                observed["targeted_dialog"] = foreground.call_args.args == (dialog,)
            finally:
                dialog.reject()

        QTimer.singleShot(0, reopen_workbench)
        window._current_details.click()
        self.assertEqual(observed, {
            "owner": window, "topmost": True, "modality": Qt.WindowModal, "targeted_dialog": True,
        })
        self.assertEqual(window._task.toPlainText(), "保留正在编辑的任务")
        self.assertEqual(window._preview.toPlainText(), draft)

    def test_launcher_dispatch_history_originals_and_reload_wiring(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QComboBox, QPushButton

        import app
        from core.settings import Loaded

        outcomes = iter([
            launcher.LaunchUpdate(launcher.LaunchState.LAUNCH_ACCEPTED, True),
            launcher.LaunchUpdate(launcher.FOCUSED, True, 123),
            launcher.LaunchUpdate(launcher.LaunchState.LAUNCH_ACCEPTED, True),
        ])

        def complete_launch(_target, callback):
            callback(next(outcomes))
            return True

        settings = {"icons": self.icons, "skills": self.config, "pet": {"avatar": self.icons[0]["avatar"]}}
        with patch.object(app, "ROOT", self.root), patch.object(app, "POS_PATH", self.root / "pos.json"), \
                patch.object(app, "load_config", return_value=Loaded(settings)), patch.object(app, "SkillCatalog", return_value=self.catalog), \
                patch.object(app.search_tool, "build_index", return_value=[]), \
                patch.object(app, "autostart_enabled", return_value=False), patch.object(app.LauncherApp, "_skill_notice") as notice, \
                patch.object(launcher.LaunchController, "request", side_effect=complete_launch) as launch, \
                patch.object(launcher, "open_url_in_chrome", return_value=(launcher.STARTED, "已打开")) as open_web:
            instance = app.LauncherApp()
            self.assertIsNone(instance.skill_window)
            self.assertIsNone(instance.skill_store)
            for widget in (instance.pet, instance.panel, instance.search):
                self.addCleanup(widget.close)
            self.addCleanup(instance.shutdown)
            with patch.object(app, "set_autostart", return_value=False) as set_autostart:
                instance._autostart_action.setChecked(True)
                set_autostart.assert_called_once_with(True)
                self.assertFalse(instance._autostart_action.isChecked())
            fixed_avatar = instance.pet._pixmap.cacheKey()
            tray_actions = {action.text(): action for action in instance.tray.contextMenu().actions()}
            tray_actions["技能选择器"].trigger()
            window = instance.skill_window
            self.addCleanup(window.close)
            self.assertTrue(window.isVisible())
            wait_for(lambda: window._catalog_model.find("film-root").isValid())
            window._task.setPlainText("制作电影分镜")
            self.choose_skill(window, "film-root")
            window._dispatch_buttons[""].click()
            launch.assert_not_called()
            self.assertEqual(len(instance.skill_store.trials), 1)
            self.assertIn("【主技能】", self.qt.clipboard().text())
            self.assertTrue(window.isVisible())

            window._dispatch_buttons["dsh"].click()
            launch.assert_not_called()
            window._dispatch_buttons["dsh"].click()
            self.assertTrue(window.isVisible())
            self.assertIn("前台未核验", notice.call_args.args[0])
            self.assertTrue(self.qt.clipboard().text().startswith("/film-root\n\n"))
            window._dispatch_buttons["dsh"].click()
            self.assertFalse(window.isVisible())
            self.assertEqual(launch.call_count, 2)
            self.assertIn("手动粘贴", notice.call_args.args[0])
            self.assertEqual(instance.pet._pixmap.cacheKey(), fixed_avatar)
            self.assertEqual(len(SkillStore(instance.skill_store.path).trials), 3)
            self.assertEqual([trial["deliveryStatus"] for trial in instance.skill_store.trials],
                             ["focused", "launch_accepted", "copied"])
            self.assertEqual(len({trial["id"] for trial in instance.skill_store.trials}), 3)

            tray_actions["技能选择器"].trigger()
            self.assertEqual(window._task.toPlainText(), "制作电影分镜")
            self.assertEqual(window._selected, ["film-root"])
            window._tabs.setCurrentIndex(1)
            window._history_query.setText("DSH")
            window._render_history()
            self.assertEqual(window._history_model.rowCount(), 2)
            window._history_view.setCurrentIndex(window._history_model.index(0, 0))

            def confirm_review():
                dialog = self.qt.activeModalWidget()
                next(combo for combo in dialog.findChildren(QComboBox) if combo.findData(4) != -1).setCurrentIndex(3)
                dialog.accept()

            QTimer.singleShot(0, confirm_review)
            next(button for button in window._history_buttons if button.text() == "评价").click()
            self.assertEqual(instance.skill_store.skill_rating_summary("film-root"), (1, 4.0))
            window._load_trial(instance.skill_store.trials[0])
            self.assertEqual(window._tabs.currentIndex(), 0)
            self.assertEqual(window._selected, ["film-root"])

            window._tabs.setCurrentIndex(2)
            window.open_original_web_requested.emit("https://www.aipromptfill.com/")
            open_web.assert_not_called()
            window.open_original_web_requested.emit("promptfill")
            wait_for(lambda: open_web.called)
            open_web.assert_called_once_with("https://www.aipromptfill.com/")
            self.assertIn("尚未拉取完整库", window._youmind_status.text())
            window._dispatch_youmind("chatgpt")
            self.assertEqual(launch.call_count, 2)
            window._dispatch_youmind("chatgpt")
            self.assertIn(str(window._snapshot.youmind_source.manifest_path), self.qt.clipboard().text())
            self.assertIn(str(self.selector / YOUMIND_SKILL_PATH), self.qt.clipboard().text())
            self.assertEqual(instance.skill_store.trials[0]["skillId"], "ai-image-prompts-skill")

            new_skill = write_file(self.skill_root / "new-skill" / "SKILL.md", "New skill.")
            tray_actions["刷新技能目录"].trigger()
            wait_for(lambda: "new-skill" in window._skills)
            self.assertEqual(window._skills["new-skill"]["path"], str(new_skill.resolve()))
            with patch.object(self.catalog, "skill_roots", [self.root / "unavailable-root"]):
                tray_actions["刷新技能目录"].trigger()
                wait_for(lambda: not instance._catalog_loading)
            self.assertIn("unavailable-root", window._notice.text())
            self.assertIn("new-skill", window._skills)

    def test_import_export_and_copy_original_template(self):
        from PySide6.QtWidgets import QPushButton

        from ui.skill_window import SkillWindow

        store = SkillStore(self.root / "state.json")
        window = SkillWindow(self.icons, self.catalog, store, self.config)
        self.addCleanup(window.close)
        self.addCleanup(window.stop_background)
        state = write_file(self.root / "incoming.json", json.dumps({
            "schemaVersion": 1,
            "choices": {
                "film-root": {"status": "keep", "favorite": True, "updatedAt": "2026-12-08T08:00:00Z"},
            },
        }))
        with patch.object(window, "_select_state_file", return_value=str(state)):
            window._import_json()
        self.assertEqual(window._skills["film-root"]["status"], "keep")
        self.assertTrue(window._skills["film-root"]["favorite"])
        exported = self.root / "exported.json"
        with patch.object(window, "_select_state_file", return_value=str(exported)):
            window._export_json()
        self.assertEqual(json.loads(exported.read_text(encoding="utf-8"))["choices"], store.choices)
        protected = self.selector / "exported.json"
        with patch.object(window, "_select_state_file", return_value=str(protected)):
            window._export_json()
        self.assertFalse(protected.exists())

        references = (self.selector / YOUMIND_SKILL_PATH).parent / "references"
        body = "An original portrait template " * 30
        write_file(references / "manifest.json", json.dumps({
            "totalPrompts": 1, "categories": [{"slug": "portrait", "file": "portrait.json", "count": 1}],
        }))
        write_file(references / ".last-updated", "1796716800000")
        write_file(references / "portrait.json", json.dumps([{
            "id": 1, "title": "Portrait", "content": body,
            "sourceMedia": ["https://example.com/portrait.jpg"], "attribution": "Original author",
        }]))
        window._tabs.setCurrentIndex(2)
        window._youmind_query.setText("portrait")
        window._search_youmind()
        wait_for(lambda: window._youmind_counts == (1, 1))
        self.assertEqual(window._youmind_results.count(), 1)
        window._youmind_results.itemAt(0).widget().findChild(QPushButton).click()
        self.assertEqual(self.qt.clipboard().text(), body)


if __name__ == "__main__":
    unittest.main()
