"""Acceptance for task-oriented selection using the user's installed, read-only library."""
from collections import Counter
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from core.settings import parse_config, write_json
from core.skill_catalog import SkillCatalog
from core.skill_logic import CATEGORY_LABELS, dsh_commands, recommend_skills
from core.skill_store import SkillStore
from core.taxonomy import TaxonomyOverlay

ROOT = Path(__file__).resolve().parents[1]

# Independent relevance labels: acceptable deliverables, not just a category match.
TASKS = (
    ("两个人交谈切反打，我怕摄影机越轴，怎么摆机位？", {"cinematography-180-degree-rule"}),
    ("人物面部颜色不自然，想用矢量示波器检查肤色", {"color-grading-skin-tone-vectorscope"}),
    ("拍好的几条素材色调不一致，帮我给镜头匹配颜色", {"color-grading-shot-matching", "color-grading-primary-workflow"}),
    ("对白戏拍到什么节骨眼才应该切人物特写？", {"dialogue-closeup-timing"}),
    ("一张静帧想做出罗杰·迪金斯的光影质感", {"roger-deakins-cinematography"}),
    ("想把短剧剧本拆成逐镜分镜表，安排景别和镜头运动", {"short-drama-storyboard", "storyboard-shot-breakdown", "professional-storyboard-director"}),
    ("Seedance 的这段镜头要接着上一段拍，如何保持动作和画面连续？", {"seedance-continuation", "seedance-sequence", "seedance-characters"}),
    ("我有一张参考图，需要反推画面风格和可复用的生图提示词", {"image-prompt-reverse", "prompt-reverse-engineer", "style-replicator", "pack:image-prompt-reverse"}),
    ("帮我逐镜拆解这条参考视频，判断哪些是实拍、哪些做了合成", {"rea-video", "film-breakdown-distiller", "prompt-reverse-engineer"}),
    ("给人物做三点布光，想弄清主光、补光、轮廓光怎么摆", {"cinematography-three-point-lighting", "lighting", "blender-lighting-analysis"}),
    ("想在 Blender 里做老录像带质感的伪纪录片恐怖镜头", {"analog-found-footage-horror"}),
    ("Blender 角色抬胳膊时网格变形很奇怪，检查骨骼绑定和权重", {"rigging", "blender-deformation-rigging"}),
    ("三维模型的 UV 拆缝怎么放，展开以后贴图才不拉伸？", {"uv-workflow", "texture-workflow"}),
    ("让桌布搭在椅子上自然下垂，我需要做布料模拟", {"cloth-sim"}),
    ("要用 Blender 几何节点程序化生成重复结构，怎么搭节点树？", {"geometry-nodes", "blender-geometry-nodes-studio", "blender-procedural-systems"}),
    ("动作场面先搭白模验证调度，帮我做 Blender 白盒预演", {"blender-mcp-previs", "blender-whitebox-action-previs"}),
    ("想审查这次代码改动，找出逻辑错误和漏测的边界", {"code-review", "qa-review"}),
    ("功能还没写，先写一个失败的测试，再用红绿重构推动开发", {"tdd"}),
    ("代码偶发报错，想先复现并定位根因再动手修", {"diagnosing-bugs"}),
    ("换一个 AI 继续做，帮我整理上下文、已做决定和接手步骤", {"handoff", "claude-handoff"}),
    ("去我的 QQ 邮箱查新邮件，帮我看一下收件箱", {"qq-email"}),
    ("在 Obsidian 本地笔记库按标签找笔记，再用 REST API 更新", {"obsidian", "obsidian-rest-api"}),
    ("帮我找今天 GitHub 趋势榜里热度上升的开源项目", {"github-trending-cn", "github-ai-trends"}),
    ("给团队安排腾讯会议，整理开会的时间和参会信息", {"tencent-meeting-skill"}),
    ("这个 PDF 有表格，我要提取内容并核对页面排版", {"pdf"}),
)


class SharedTaxonomyTests(unittest.TestCase):
    def test_invalid_taxonomy_keeps_last_good_across_restart(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "custom_taxonomy.json"
            good = {"version": 1, "skills": {}, "origins": {}, "scenes": [], "families": []}
            write_json(path, good)
            self.assertEqual(TaxonomyOverlay(path).load(), (good, ""))
            write_json(path, {**good, "scenes": ["oops"]})
            recovered, warning = TaxonomyOverlay(path).load()
            self.assertEqual(recovered, good)
            self.assertIn("custom_taxonomy.json", warning)


class InstalledCatalogueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        from ui.skill_window import SkillWindow
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        conf = parse_config((ROOT / "config/agents.json").read_text(encoding="utf8"))["skills"]
        local = ROOT / "data"
        if not (local / "custom_taxonomy.json").is_file() or not Path(conf["skill_roots"][0]).is_dir():
            raise unittest.SkipTest("需安装真实共享目录和分类底账")
        cls.temp = TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        data = Path(cls.temp.name)
        for name in ("custom_taxonomy.json", "custom_localizations.json"):
            (data / name).write_bytes((local / name).read_bytes())
        cls.qt = QApplication.instance() or QApplication([])
        cls.store = SkillStore(data / "state.json")
        cls.catalog = SkillCatalog(conf, overlay_path=data / "custom_localizations.json")
        cls.window = SkillWindow([], cls.catalog, cls.store, conf)
        cls.addClassCleanup(cls.window.close)
        cls.addClassCleanup(cls.window.stop_background)
        cls.snap = cls.window._snapshot
        ids = {row[2] for row in cls.snap.inventory}
        cls.rows = {s["id"]: s for s in cls.snap.skills if s["id"] in ids}
        cls.physical = {p.resolve() for root in conf["skill_roots"] for p in Path(root).glob("*/SKILL.md")}
        cls.reference = json.loads((data / "custom_taxonomy.json").read_bytes())["skills"]

    def test_real_localized_inventory_and_family_semantics(self):
        self.assertEqual(self.snap.warnings, [])
        # The shared catalogue retains cards for skills removed on this computer.
        self.assertEqual(len(self.reference), 484)
        self.assertEqual(len(self.rows), len(self.physical))
        self.assertEqual({Path(row["path"]).resolve() for row in self.rows.values()}, self.physical)
        self.assertLessEqual(self.rows.keys(), self.reference.keys())
        for key, row in self.rows.items():
            with self.subTest(skill=key):
                for field in ("title", "description", "whenToUse"):
                    self.assertRegex(row[field], r"[\u3400-\u9fff]")
                self.assertGreaterEqual(sum(bool(re.search(r"[\u3400-\u9fff]", token)) for token in set(row["keywords"])), 6)
                self.assertIn(row["category"], CATEGORY_LABELS)
                self.assertTrue(row["originId"] and row["sourceDetail"])
                if row.get("familyRelation") == "category":
                    self.assertFalse(row["familyRoot"])
                    commandable = row["userInvocable"] is not False and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", key)
                    self.assertEqual(bool(dsh_commands([row], key)), bool(commandable))
        counts = Counter(s["category"] for s in self.rows.values())
        self.assertLessEqual(counts["other"], 10)
        self.assertGreater(counts["reverse"], 0)
        film = [s for s in self.rows.values() if s.get("familyId") == "film-knowledge"]
        self.assertEqual(len(film), 91)
        self.assertTrue(all(s["category"] == "knowledge" for s in film if not s["familyRoot"]))

    def test_collapsed_drawers_search_scene_origin_and_expand_all(self):
        w = self.window
        w._clear_filters()
        groups = dict(w._family_groups)
        self.assertEqual(len(groups), 8)
        for key, (_, members) in groups.items():
            child = members[-1]["id"]
            self.assertFalse(w._catalog_model.find(child).isValid())
            w._toggle_family(key[1], True)
            self.assertTrue(w._catalog_model.find(child).isValid())
            w._toggle_family(key[1], False)
            w._search.setText(self.rows[child]["title"])
            w._render_catalog()
            self.assertTrue(w._catalog_model.find(key).isValid())
            self.assertTrue(w._catalog_model.find(child).isValid())
            w._clear_filters()
        w._show_children.click()
        for _, members in groups.values():
            self.assertTrue(all(w._catalog_model.find(s["id"]).isValid() for s in members))
        w._show_children.click()
        for scene in w._scenes.values():
            w._scene_buttons[scene["id"]].click()
            cores = [sid for sid in scene["coreIds"] if sid in self.rows]
            if cores:
                self.assertEqual(w._catalog_model.rows[0].key, cores[0])
            for row in w._catalog_model.rows:
                self.assertTrue(row.family or row.key in scene["memberIds"])
        w._clear_filters()
        w._origin.setCurrentIndex(1)
        w._show_children.click()
        selected = w._origin.currentData()
        self.assertTrue(all(r.family or w._skills[r.key]["originId"] == selected for r in w._catalog_model.rows))
        w._clear_filters()

    def test_25_natural_language_queries(self):
        self.assertEqual(len(TASKS), 25)
        misses, unavailable = {}, 0
        for task, expected in TASKS:
            top = [s["id"] for s in recommend_skills(self.snap.skills, task)]
            self.assertLessEqual(len(top), 6)
            if not expected.intersection(self.rows):
                self.assertTrue(expected.intersection(self.reference))
                self.assertFalse(expected.intersection(top), "Removed skill was recommended")
                unavailable += 1
                continue
            if not expected.intersection(top):
                misses[task] = top
        active = len(TASKS) - unavailable
        self.assertGreater(active, 0)
        print(f"[选技能] 已安装任务 Top 6 命中 {active-len(misses)}/{active}，另有 {unavailable} 项核验未安装技能不会被推荐", flush=True)
        self.assertLessEqual(len(misses), 2, misses)
