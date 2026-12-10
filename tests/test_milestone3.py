import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QPoint, QTimer, Qt
from PySide6.QtGui import QImageReader, QMovie
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from core.settings import parse_config, write_json
from core.skill_catalog import SkillCatalog
from core.skill_store import SkillStore
from core.skill_trash import SkillTrash
from test_skill_workbench import ROOT, wait_for
from ui.pet_animation import build_union_bitmap
from ui.pet_window import PetWindow
from ui.skill_list import ROW_ROLE
from ui.skill_window import SkillWindow


def _digest_tree(root):
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*")) if path.is_file()}


def _spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


class TrashTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="pet-m3-trash-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.library, self.data = self.root / "my-skills", self.root / "data"
        self.library.mkdir()
        self.data.mkdir()
        self.alias = self.root / "dsh-skills"
        self.trash = SkillTrash(self.library, self.data, dsh_alias=self.alias)
        self.assertEqual(self.trash.recover(), {})

    def _junction(self, source, target):
        self.assertTrue(source.parent.resolve().is_relative_to(self.root))
        self.assertTrue(target.resolve().is_relative_to(self.root))
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(source), str(target)],
                                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.addCleanup(source.rmdir)

    def _make(self, name="alpha", *, relative=None, declared_id=None):
        folder = self.library / (relative or name)
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {declared_id or name}\ndescription: Fixture.\n---\nBody.\n", encoding="utf-8")
        (folder / "references").mkdir()
        (folder / "references" / "support.txt").write_bytes(b"\0\xFFsample\r\n")
        return folder, {"id": name, "title": f"Title {name}", "path": str(folder / "SKILL.md"), "available": True,
                        "source_root": str(self.library), "declared_root": str(self.library)}

    def test_round_trip_hash_with_git_and_dsh_alias(self):
        folder, skill = self._make()
        self._junction(self.alias, self.library)
        for args in (["init", "-q"], ["add", "--", "alpha/SKILL.md"]):
            git = subprocess.run(["git", "-C", str(self.library), *args], capture_output=True,
                                 creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
            self.assertEqual(git.returncode, 0, git.stderr)
        before, git_before = _digest_tree(folder), _digest_tree(self.library / ".git")
        ticket = self.trash.inspect(skill)
        self.assertTrue(ticket.dsh_shared)
        self.assertEqual((ticket.file_count, ticket.git), (2, "Git 已跟踪 1 个路径"))
        self.assertIsNone(self.trash.candidate({**skill, "declared_root": str(self.alias)}))
        self.assertIsNone(self.trash.candidate({**skill, "path": str(self.alias / "alpha" / "SKILL.md")}))
        token = self.trash.move(ticket)
        self.assertRegex(token, r"^[0-9a-f-]{36}$")
        self.assertFalse(folder.exists())
        self.assertFalse((self.alias / "alpha").exists())
        self.assertEqual(before, _digest_tree(self.trash.bin / token))
        self.assertEqual(self.trash.blocked_ids, {"alpha"})
        self.assertEqual(self.trash.restore(token), "alpha")
        self.assertEqual(self.trash.recover(), {})
        self.assertEqual(self.trash.blocked_ids, set())
        self.assertEqual(before, _digest_tree(folder))
        self.assertEqual(git_before, _digest_tree(self.library / ".git"))
        self.assertTrue((self.alias / "alpha" / "SKILL.md").is_file())
        print(f"\n[M3] round-trip file SHA-256 equality {len(before)}/{len(before)}; Git metadata equal", flush=True)

    def test_root_parent_prefix_nested_pack_and_invalid_names_are_blocked(self):
        folder, skill = self._make()
        _, nested = self._make("nested", relative="alpha/references/nested")
        lookalike = self.root / "my-skills-other"
        lookalike.mkdir()
        outside = lookalike / "SKILL.md"
        outside.write_bytes(b"external sentinel")
        for invalid in ({**skill, "path": str(self.library / "SKILL.md")},
                        {**skill, "path": str(self.root / "SKILL.md")}, {**skill, "path": str(outside)},
                        nested, {**skill, "available": False}, {**skill, "id": "pack:alpha"},
                        {**skill, "id": "ai-image-prompts-skill"}, {**skill, "id": "youmind"}):
            self.assertIsNone(self.trash.candidate(invalid))
            with self.assertRaises(ValueError):
                self.trash.inspect(invalid)
        with self.assertRaisesRegex(ValueError, "嵌套|多个"):
            self.trash.inspect(skill)
        git_folder, git_skill = self._make("git-skill")
        (git_folder / "references" / ".git").write_text("gitdir: external", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Git"):
            self.trash.inspect(git_skill)
        _, invalid_name = self._make("wrong-name", declared_id="another-name")
        with self.assertRaisesRegex(ValueError, "一致"):
            self.trash.inspect(invalid_name)
        self.assertEqual(outside.read_bytes(), b"external sentinel")
        self.assertTrue(folder.exists())
        self.assertEqual(self.trash.recover(), {})

    def test_real_junctions_and_symbolic_link_branch(self):
        folder, skill = self._make()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "sentinel").write_bytes(b"only read")
        before = _digest_tree(outside)
        link = folder / "references" / "redirected"
        self._junction(link, outside)
        with self.assertRaises((OSError, ValueError)):
            self.trash.inspect(skill)
        # On non-elevated Windows the fixture may be unable to create a symlink.
        # In that case exercise the identical no-follow native file rejection
        # with the reparse attribute reported for a symbolic-link handle.
        clean, clean_skill = self._make("symbolic")
        redirected = clean / "references" / "outside-file"
        try:
            os.symlink(outside / "sentinel", redirected)
        except OSError as error:
            self.assertEqual(error.winerror, 1314)
            if os.environ.get("PET_LAUNCHER_REQUIRE_NATIVE_SYMLINK") == "1":
                self.fail(f"真实符号链接夹具无法创建，回收站发布门槛未过：{error}")
            redirected.write_bytes(b"fixture placeholder")
            native = self.trash._native
            with self.trash._transaction() as roots, native.child(roots.library, "symbolic", directory=True) as root_handle, \
                    native.child(root_handle, "references", directory=True) as refs, native.child(refs, redirected.name) as handle:
                link_id = native.info(handle).identity
            real = native.info

            def with_symbolic_reparse(handle):
                info = real(handle)
                return replace(info, attributes=info.attributes | 0x400) if info.identity == link_id else info

            with patch.object(native, "info", side_effect=with_symbolic_reparse):
                with self.assertRaisesRegex(ValueError, "非独立普通文件"):
                    self.trash.inspect(clean_skill)
            print("\n[M3] symbolic link guard exercised via Windows reparse metadata (OS error 1314 creating fixture)", flush=True)
        else:
            self.addCleanup(redirected.unlink)
            with self.assertRaises((OSError, ValueError)):
                self.trash.inspect(clean_skill)
            print("\n[M3] native symbolic-link fixture rejected", flush=True)
        self.assertEqual(before, _digest_tree(outside))
        self.assertEqual(self.trash.recover(), {})

    def test_junction_on_destination_side_cannot_redirect_intent(self):
        self.assertEqual(list(self.trash.bin.iterdir()), [])
        self.trash.bin.rmdir()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "guard.txt").write_bytes(b"untouched")
        baseline = _digest_tree(outside)
        self._junction(self.trash.bin, outside)
        with self.assertRaises(ValueError):
            self.trash.recover()
        self.assertFalse(self.trash.ready)
        self.assertEqual(baseline, _digest_tree(outside))

    def test_identity_replacement_and_tree_change_after_intent_both_blocked(self):
        folder, skill = self._make()
        ticket = self.trash.inspect(skill)
        before = _digest_tree(folder)
        former = self.library / "former"
        self.assertTrue(former.parent.resolve().is_relative_to(self.root))
        folder.rename(former)
        new, skill = self._make(declared_id="alpha")
        (new / "references" / "support.txt").write_text("replacement", encoding="utf-8")
        newer = _digest_tree(new)
        with self.assertRaisesRegex(ValueError, "身份或内容"):
            self.trash.move(ticket)
        self.assertEqual(before, _digest_tree(former))
        self.assertEqual(newer, _digest_tree(new))
        second = self.trash.inspect(skill)
        write = self.trash._write_manifest

        def persist_and_change(roots, records):
            write(roots, records)
            with self.assertRaises(OSError):
                new.rename(self.library / "cannot-move")
            with self.assertRaises(OSError):
                self.trash.bin.rename(self.data / "cannot-redirect-bin")
            (new / "late-added.txt").write_bytes(b"race")

        with patch.object(self.trash, "_write_manifest", side_effect=persist_and_change):
            with self.assertRaisesRegex(ValueError, "变动"):
                self.trash.move(second)
        self.assertEqual(_digest_tree(new), {**newer, "late-added.txt": hashlib.sha256(b"race").hexdigest()})
        self.assertEqual(self.trash.recover(), {})

    def test_file_lock_and_cross_volume_do_not_move_content(self):
        folder, skill = self._make()
        before = _digest_tree(folder)
        ticket = self.trash.inspect(skill)
        with (folder / "references" / "support.txt").open("rb"):
            with self.assertRaisesRegex(OSError, "占用|权限"):
                self.trash.move(ticket)
        self.assertEqual(self.trash.recover(), {})
        real = self.trash._native.info

        def different_volume(handle):
            info = real(handle)
            return replace(info, identity=(info.identity[0] + 1, *info.identity[1:])) if info.identity == ticket.trash else info

        with patch.object(self.trash._native, "info", side_effect=different_volume):
            with self.assertRaisesRegex(ValueError, "同一卷"):
                self.trash.move(ticket)
        self.assertEqual(_digest_tree(folder), before)
        self.assertEqual(self.trash.recover(), {})

    def test_restore_conflict_and_atomic_no_overwrite_at_execution(self):
        folder, skill = self._make()
        content = _digest_tree(folder)
        token = self.trash.move(self.trash.inspect(skill))
        folder.mkdir()
        sentinel = folder / "SKILL.md"
        sentinel.write_bytes(b"do not overwrite")
        with self.assertRaisesRegex(FileExistsError, "原位已占用"):
            self.trash.restore(token)
        self.assertEqual(sentinel.read_bytes(), b"do not overwrite")
        self.assertEqual(content, _digest_tree(self.trash.bin / token))
        sentinel.unlink()
        folder.rmdir()
        native_rename = self.trash._native.rename

        def occupy_destination(source, parent, name):
            folder.mkdir()
            sentinel.write_bytes(b"raced in")
            native_rename(source, parent, name)

        with patch.object(self.trash._native, "rename", side_effect=occupy_destination):
            with self.assertRaisesRegex(OSError, "原位已占用|原位保留"):
                self.trash.restore(token)
        self.assertEqual(sentinel.read_bytes(), b"raced in")
        self.assertEqual(content, _digest_tree(self.trash.bin / token))
        self.assertIn(token, self.trash.recover())

    def test_process_termination_before_and_after_both_renames(self):
        folder, _ = self._make()
        before = _digest_tree(folder)
        script = """
from pathlib import Path
from core.skill_trash import SkillTrash
import os,sys
root, mode, before, token = sys.argv[1:]
base=Path(root)/'my-skills'
trash=SkillTrash(base,base.parent/'data')
trash.recover()
rename=trash._native.rename
def crash(*args):
    if before=='after': rename(*args)
    os._exit(71)
trash._native.rename=crash
if mode=='move':
    skill={'id':'alpha','path':str(base/'alpha'/'SKILL.md'),'available':True,'source_root':str(base),'declared_root':str(base)}
    trash.move(trash.inspect(skill))
else:
    trash.restore(token)
"""

        def kill(mode, stage, token=""):
            result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script, str(self.root), mode, stage, token],
                                    cwd=ROOT, capture_output=True, timeout=12, creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(result.returncode, 71, result.stderr.decode("utf-8", errors="replace"))
            service = SkillTrash(self.library, self.data)
            return service.recover()

        self.assertEqual(kill("move", "before"), {})
        self.assertEqual(_digest_tree(folder), before)
        recorded = kill("move", "after")
        self.assertEqual(len(recorded), 1)
        token = next(iter(recorded))
        self.assertEqual(recorded[token]["phase"], "stored")
        self.assertFalse(folder.exists())
        self.assertEqual(kill("restore", "before", token)[token]["phase"], "stored")
        self.assertEqual(kill("restore", "after", token), {})
        self.assertEqual(_digest_tree(folder), before)

    def test_invalid_journal_is_preserved_and_does_not_escape(self):
        folder, _ = self._make()
        before = _digest_tree(folder)
        manifest = self.trash.bin / "trash_manifest.json"
        payload = b'{"version":1,"records":{"../escape":{"folder":"../alpha"}}}'
        manifest.write_bytes(payload)
        with self.assertRaises(ValueError):
            self.trash.recover()
        self.assertFalse(self.trash.ready)
        self.assertEqual(manifest.read_bytes(), payload)
        self.assertEqual(_digest_tree(folder), before)


class AnimationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def _pet(self, filename, *, avatar="pet.png", size=140):
        pet = PetWindow(ROOT / "assets" / avatar, size=size,
                        animation_path=ROOT / "assets/desktop-pets" / filename, animated=True)
        self.addCleanup(pet.close)
        self.addCleanup(pet._mask_jobs.wait, 2)
        self.addCleanup(pet.stop_animation)
        return pet

    def test_webp_asset_contract_and_logical_union_corners(self):
        paths = sorted((ROOT / "assets/desktop-pets").glob("*.webp"))
        self.assertEqual(len(paths), 7)
        for path in paths:
            reader = QImageReader(str(path), b"webp")
            self.assertTrue(reader.supportsAnimation())
            self.assertEqual((reader.imageCount(), reader.size().width(), reader.size().height()), (60, 320, 320))
            for _ in range(60):
                image = reader.read()
                self.assertFalse(image.isNull())
                self.assertTrue(image.hasAlphaChannel())
                self.assertEqual(reader.nextImageDelay(), 50)
        for size in (140, 320):
            image = build_union_bitmap(paths[0], size, 1.5, Event())
            self.assertEqual((image.width(), image.height()), (size, size))
            for x, y in ((0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1)):
                self.assertEqual(image.pixelIndex(x, y), 0)
            self.assertEqual(image.pixelIndex(size // 2, size // 2), 1)

    def test_animated_is_opt_in_and_mapped_to_all_four_roles(self):
        config = parse_config((ROOT / "config/agents.json").read_text(encoding="utf-8"))
        self.assertFalse(config["pet"]["animated"])
        self.assertEqual({icon["id"]: Path(icon["pet_animation"]).name for icon in config["icons"]}, {
            "workbuddy": "01-WorkBuddy-CN.webp", "dsh": "05-DeepSeek-Harness.webp", "chatgpt": "06-Codex.webp",
            "antigravity": "07-Antigravity.webp",
        })

    def test_movie_cache_and_debounced_resize_no_frame_masks_pause_and_resume(self):
        pet = self._pet("06-Codex.webp")
        computed = build_union_bitmap
        with patch("ui.pet_window.build_union_bitmap", wraps=computed) as calls:
            pet.show()
            wait_for(lambda: pet._movie is not None and pet._movie.currentFrameNumber() >= 0, 5)
            self.assertEqual(pet._movie.cacheMode(), QMovie.CacheMode.CacheNone)
            frames = QSignalSpy(pet._movie.frameChanged)
            original_mask = pet.mask()
            wait_for(lambda: frames.count() >= 5)
            self.assertEqual(calls.call_count, 1)
            self.assertEqual(pet.mask(), original_mask)
            pet.hide()
            count = frames.count()
            _spin(200)
            self.assertEqual(pet._movie.state(), QMovie.MovieState.Paused)
            self.assertEqual(frames.count(), count)
            pet.show()
            wait_for(lambda: frames.count() > count)
            for size in (180, 240, 320):
                pet._apply_size(size)
            wait_for(lambda: pet._active_mask is not None and pet._active_mask[1] == 320, 6)
            self.assertEqual(calls.call_count, 2)
            pet._apply_size(140)
            wait_for(lambda: pet._active_mask is not None and pet._active_mask[1] == 140)
            self.assertEqual(calls.call_count, 2)
            self.assertEqual(pet.mask(), original_mask)
            pet.set_avatar(ROOT / "assets/chatgpt.png", ROOT / "assets/desktop-pets/07-Antigravity.webp")
            wait_for(lambda: pet._movie is not None and pet._movie.currentFrameNumber() >= 0, 6)
            self.assertEqual(len(pet.findChildren(QMovie)), 1)
            self.assertEqual(calls.call_count, 3)

    def test_static_fallback_and_nonactivating_status_bubble(self):
        pet = self._pet("missing.webp", avatar="missing.png")
        failure = QSignalSpy(pet.animation_failed)
        pet.show()
        wait_for(lambda: failure.count() == 1)
        self.assertIsNone(pet._movie)
        self.assertFalse(pet._surface.isNull())
        self.assertTrue(pet.mask().contains(QPoint(70, 70)))
        pet.set_busy("catalog", "扫描目录")
        self.assertTrue(pet._bubble.testAttribute(Qt.WA_ShowWithoutActivating))
        self.assertTrue(bool(pet._bubble.windowFlags() & Qt.WindowTransparentForInput))
        self.assertTrue(bool(pet._bubble.windowFlags() & Qt.WindowDoesNotAcceptFocus))
        self.assertTrue(pet._bubble.isVisible())
        pet.set_busy("launch", "等窗")
        self.assertEqual(pet._bubble.text(), "等窗")
        pet.set_busy("skill-center", "正在打开技能中心…")
        self.assertEqual(pet._bubble.text(), "正在打开技能中心…")
        pet.set_busy("skill-center")
        self.assertEqual(pet._bubble.text(), "等窗")
        pet.set_busy("launch")
        self.assertEqual(pet._bubble.text(), "扫描目录")
        pet.hide()
        self.assertFalse(pet._bubble.isVisible())
        with tempfile.TemporaryDirectory(prefix="pet-m3-broken-") as directory:
            corrupt = Path(directory) / "broken.webp"
            corrupt.write_bytes(b"not a WebP")
            pet.set_avatar(ROOT / "assets/pet.png", corrupt)
            pet.show()
            wait_for(lambda: failure.count() == 2)
            self.assertIsNone(pet._movie)
            self.assertFalse(pet._pixmap.isNull())


class TrashWorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_confirmed_ui_move_and_restore_keep_members_roles_presets_and_history(self):
        directory = tempfile.TemporaryDirectory(prefix="pet-m3-workbench-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        library, data, selector = root / "my-skills", root / "data", root / "selector"
        data.mkdir()
        selector.mkdir()
        write_json(selector / "curated-skills.json", [])
        for skill in ("alpha", "beta"):
            folder = library / skill
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(f"---\nname: {skill}\ndescription: test\n---\n", encoding="utf-8")
        config = {"selector_repo": str(selector), "skill_roots": [str(library)]}
        catalog = SkillCatalog(config, youmind_profile=root / "unused")
        store = SkillStore(data / "state.json")
        trash = SkillTrash(library, data)
        trash.recover()
        window = SkillWindow([], catalog, store, config, trash=trash)
        self.addCleanup(window.close)
        self.addCleanup(window.stop_background)
        window.show_centered()
        window._change_mode(True)
        window._task.setPlainText("保留组合职责")
        window._select_skill("alpha")
        window._select_skill("beta")
        window._set_role("beta", "负责验证")
        window._update_preview()
        store.save_preset("备份组合", ["alpha", "beta"], {"beta": "负责验证"}, "portable")
        trial = store.add_trial("alpha", "组合", "任务", "", "原稿", kind="combination", primary_id="alpha",
                                members=[{"skillId": "alpha", "title": "主", "role": "", "isPrimary": True},
                                         {"skillId": "beta", "title": "辅", "role": "负责验证", "isPrimary": False}])
        dispatch = QSignalSpy(window.dispatch_requested)
        observed = []

        def confirm():
            dialog = self.app.activeModalWidget()
            try:
                descriptions = "\n".join(label.text() for label in dialog.findChildren(QLabel))
                self.assertIn(str(library / "beta"), descriptions)
                self.assertIn("1 个文件", descriptions)
                self.assertIn(".dsh", descriptions)
                observe = next(b for b in dialog.findChildren(QPushButton) if b.text() == "确认移入回收站")
                QTest.keyClick(observe, Qt.Key_Return)
                observed.append(dialog.isVisible() and not observe.autoDefault())
                observe.click()
            except Exception as exc:
                observed.append(exc)
                dialog.reject()

        def click_in_details():
            dialog = self.app.activeModalWidget()
            try:
                def move_action():
                    return next((b for b in dialog.findChildren(QPushButton) if b.text() == "移入桌宠回收站"), None)

                wait_for(move_action, 5)
                QTimer.singleShot(0, confirm)
                move_action().click()
            except Exception as exc:
                observed.append(exc)
                dialog.reject()

        QTimer.singleShot(0, click_in_details)
        window._show_details("beta")
        self.assertEqual(observed, [True])
        wait_for(lambda: not window._trash_busy and "beta" in trash.blocked_ids, 5)
        self.assertEqual(window._selected, ["alpha", "beta"])
        self.assertEqual(window._roles, {"beta": "负责验证"})
        window._dispatch("")
        self.assertEqual(dispatch.count(), 0)
        self.assertEqual(store.presets[0]["roles"], {"beta": "负责验证"})
        self.assertIn("缺 1 项", window._preset_list.itemText(1))
        window._tabs.setCurrentIndex(1)
        row = window._history_model.find(trial["id"]).data(ROW_ROLE)
        self.assertTrue(row.unavailable)
        self.assertIn("回收站中 1 项", row.subtitle)

        def click_restore():
            dialog = self.app.activeModalWidget()
            try:
                button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "原位恢复")
                wait_for(button.isEnabled, 5)
                button.click()
                wait_for(lambda: not window._trash_busy and not trash.blocked_ids, 5)
            except Exception as exc:
                observed.append(exc)
            finally:
                dialog.reject()

        QTimer.singleShot(0, click_restore)
        window._trash_button.click()
        self.assertEqual(observed, [True])
        self.assertTrue((library / "beta" / "SKILL.md").exists())
        self.assertEqual(window._roles["beta"], "负责验证")
        self.assertTrue(window._skills["beta"]["available"])
        self.assertEqual(store.intake_pending, {})


if __name__ == "__main__":
    unittest.main()
