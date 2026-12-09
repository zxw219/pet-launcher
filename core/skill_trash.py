"""Journaled, same-volume moves between the physical skill library and app storage."""

import hashlib
import json
import os
import re
import subprocess
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from uuid import uuid4

from core.originals import YOUMIND_SKILL_ID
from core.settings import checked_destination, decode_json
from core.trash_windows import WindowsTrash

_MANIFEST = "trash_manifest.json"
_PHASES = ("moving", "stored", "restoring")
_UUID = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}")
_HEX32 = re.compile(r"[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_FRONT_NAME = re.compile(r"^name:[ \t]*(.+)$")
_IS_RESERVED = getattr(os.path, "isreserved", None)


def _component(value):
    if (not isinstance(value, str) or not value or value.startswith(".") or value.endswith((" ", "."))
            or any(c in '\\/:*?"<>|' or ord(c) < 32 for c in value)
            or (_IS_RESERVED(value) if _IS_RESERVED else Path(value).is_reserved())):
        raise ValueError("目录名不是可回收的一级实体技能名称")
    return value


def _skill_id(entry):
    lines = entry.decode("utf-8-sig").splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("SKILL.md 需要带有明确 name 的文件头")
    values = []
    for line in lines[1:]:
        if line.strip() == "---":
            break
        match = _FRONT_NAME.fullmatch(line)
        if match:
            value = match[1].strip()
            if len(value) >= 2 and value[0] == value[-1] == "'":
                value = value[1:-1].replace("''", "'")
            elif value.startswith('"'):
                quoted, end = json.JSONDecoder().raw_decode(value)
                rest = value[end:].strip()
                if rest and not rest.startswith("#"):
                    raise ValueError("SKILL.md 的 name 值无效")
                value = quoted
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
            values.append(value)
    else:
        raise ValueError("SKILL.md 文件头没有结束")
    if len(values) != 1:
        raise ValueError("SKILL.md 必须且只能声明一个 name")
    return _component(values[0])


def _header_name(block):
    block = block.removeprefix(b"\xef\xbb\xbf")
    opening = re.match(rb"---[ \t\r]*\n", block)
    closing = re.compile(rb"^---[ \t\r]*(?:\n|$)", re.M).search(block, opening.end()) if opening else None
    if not closing:
        raise ValueError("无法识别 SKILL.md 文件头")
    return _skill_id(block[:closing.end()])


def _identity(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 3 or type(value[0]) is not int or value[0] <= 0
            or not isinstance(value[1], str) or not _HEX32.fullmatch(value[1])
            or type(value[2]) is not int or value[2] <= 0):
        raise ValueError("回收清单中存在无效的文件身份")
    return tuple(value)


def _parse_manifest(raw):
    manifest = decode_json(raw)
    if (not isinstance(manifest, dict) or set(manifest) != {"version", "records"}
            or type(manifest["version"]) is not int or manifest["version"] != 1
            or not isinstance(manifest["records"], dict)):
        raise ValueError("回收清单格式无效，已保留现有目录")
    records = manifest["records"]
    for token, row in records.items():
        if not _UUID.fullmatch(token) or not isinstance(row, dict) or set(row) != {
            "phase", "folder", "skillId", "title", "time", "identity", "library", "trash", "seal", "fileCount",
        }:
            raise ValueError("回收清单含非法条目，已保留现有目录")
        if (row["phase"] not in _PHASES or _component(row["folder"]) != row["skillId"]
                or not isinstance(row["title"], str) or not isinstance(row["time"], str)
                or not isinstance(row["seal"], str) or not _HEX64.fullmatch(row["seal"])
                or type(row["fileCount"]) is not int or row["fileCount"] < 1):
            raise ValueError("回收清单中的技能资料无效")
        for field in ("identity", "library", "trash"):
            row[field] = _identity(row[field])
    return records


@dataclass(frozen=True)
class TrashTicket:
    folder: str
    title: str
    library: tuple
    trash: tuple
    identity: tuple
    seal: str
    file_count: int
    git: str
    dsh_shared: bool


@dataclass(frozen=True)
class _Roots:
    library: int
    trash: int
    library_id: tuple
    trash_id: tuple


class SkillTrash:
    def __init__(self, library, data, *, dsh_alias=None, backend=None):
        self.library = Path(library)
        self.data = Path(data)
        self.bin = self.data / "skill-trash"
        self.dsh_alias = Path(dsh_alias) if dsh_alias else None
        self._native = backend or WindowsTrash()
        self._lock = RLock()
        self._mutex = "pet-launcher-trash-" + hashlib.sha256(os.path.normcase(str(self.bin)).encode()).hexdigest()[:32]
        self.ready = False
        self.blocked_ids = frozenset()

    def _pin(self, stack, path):
        if (not path.is_absolute() or not re.fullmatch(r"[a-zA-Z]:", path.drive)
                or path.resolve(strict=True) != path):
            raise ValueError(f"只接受实体本地目录：{path}")
        handle = stack.enter_context(self._native.drive(Path(path.anchor)))
        for name in path.parts[1:]:
            handle = stack.enter_context(self._native.child(handle, name, directory=True))
            if self._native.info(handle).reparse:
                raise ValueError(f"目录沿途存在重解析点：{path}")
        self._native.verify_path(handle, path)
        return handle

    @contextmanager
    def _transaction(self, *, create=False):
        with self._lock, self._native.exclusive(self._mutex), ExitStack() as stack:
            if checked_destination(self.bin, (self.library,)) != self.bin:
                raise ValueError("回收站路径指向别名，已停止操作")
            library, data = self._pin(stack, self.library), self._pin(stack, self.data)
            try:
                trash = stack.enter_context(self._native.child(data, self.bin.name, directory=True))
            except FileNotFoundError:
                if not create:
                    raise
                trash = stack.enter_context(self._native.child(data, self.bin.name, directory=True, creating=True))
            self._native.verify_path(trash, self.bin)
            library_id, trash_id = self._native.info(library).identity, self._native.info(trash).identity
            if library_id[0] != trash_id[0]:
                raise ValueError("技能库和回收站不在同一卷，未执行移动")
            yield _Roots(library, trash, library_id, trash_id)

    def _state(self, roots):
        try:
            with self._native.stream(roots.trash, _MANIFEST) as (stream, _):
                data = stream.read(8 * 1024 * 1024 + 1)
        except FileNotFoundError:
            return {}
        if len(data) > 8 * 1024 * 1024:
            raise ValueError("回收清单过大，已停止操作")
        return _parse_manifest(data.decode("utf-8-sig"))

    def _write_manifest(self, roots, records):
        self._native.verify_path(roots.trash, self.bin)
        # Read the last component without following it. The replacement is
        # also relative to the held directory handle, never to a resolved name.
        if self._info(roots.trash, _MANIFEST) is not None:
            with self._native.stream(roots.trash, _MANIFEST):
                pass
        data = (json.dumps({"version": 1, "records": records}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        self._native.write_manifest(roots.trash, data)

    def _info(self, parent, name):
        try:
            with self._native.child(parent, name) as item:
                return self._native.info(item)
        except FileNotFoundError:
            return None

    @staticmethod
    def _matches(info, identity):
        return info is not None and info.directory and not info.reparse and info.identity == identity

    def _reconcile(self, roots, records):
        changes = {}
        for name in os.listdir(self.bin):
            if name != _MANIFEST and name not in records and not re.fullmatch(r"\.trash_manifest-[a-zA-Z0-9_]+\.tmp", name):
                raise ValueError(f"回收站中有未登记的项目 {name}，已保留现状")
        for token, row in records.items():
            if (row["library"], row["trash"]) != (roots.library_id, roots.trash_id):
                raise ValueError("回收清单所记录的根目录身份已变化，已保留现状")
            trash = self._info(roots.trash, token)
            if self._matches(trash, row["identity"]):
                changes[token] = {**row, "phase": "stored"}
            elif row["phase"] != "stored" and trash is None and self._matches(
                self._info(roots.library, row["folder"]), row["identity"],
            ):
                # A move never happened, or a restore reached its original name.
                continue
            else:
                raise ValueError(f"无法核对 {row['skillId']} 的中断事务或回收副本，已保留现状")
        if changes != records:
            self._write_manifest(roots, changes)
        self.blocked_ids = frozenset(row["skillId"] for row in changes.values())
        return changes

    def recover(self):
        """Verify or settle unfinished intents without moving any directory."""
        try:
            with self._transaction(create=True) as roots:
                records = self._reconcile(roots, self._state(roots))
        except (OSError, ValueError, RuntimeError):
            self.ready = False
            raise
        self.ready = True
        return records

    def candidate(self, skill):
        if not self.ready or not skill or not skill.get("available") or not skill.get("path"):
            return None
        if skill["id"] in ("youmind", YOUMIND_SKILL_ID) or skill["id"].startswith("pack:"):
            return None
        try:
            entry = Path(skill["path"])
            folder = _component(entry.parent.name)
            if (Path(skill.get("declared_root") or "") != self.library or Path(skill.get("source_root") or "") != self.library
                    or entry.parent.parent != self.library or entry.name.casefold() != "skill.md" or skill["id"] != folder):
                return None
        except (TypeError, ValueError):
            return None
        return folder

    def _audit(self, directory, handle, expected_id):
        start = self._native.info(handle)
        if not start.directory or start.reparse:
            raise ValueError("回收对象必须为普通实体目录")
        seal = hashlib.sha256()
        count = 0
        entry_name = None

        def add(value):
            seal.update(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")

        def visit(path, parent, prefix):
            nonlocal count, entry_name
            with os.scandir(path) as entries:
                contents = sorted((entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries)
            for name, is_dir in contents:
                if name.casefold() == ".git":
                    raise ValueError("技能目录包含嵌套 Git 仓库或工作树")
                relative = prefix + name
                if is_dir:
                    with self._native.child(parent, name, directory=True) as child:
                        info = self._native.info(child)
                        if info.reparse or info.identity[0] != start.identity[0]:
                            raise ValueError(f"技能子目录含有重解析点或跨卷：{relative}")
                        add(("dir", relative, info.identity, info.attributes))
                        visit(path / name, child, relative + "/")
                else:
                    with self._native.stream(parent, name) as (stream, info):
                        if info.identity[0] != start.identity[0]:
                            raise ValueError(f"技能文件位于其他卷：{relative}")
                        digest = hashlib.sha256()
                        if name.casefold() == "skill.md":
                            if prefix or entry_name is not None:
                                raise ValueError("技能目录内发现多个或嵌套的 SKILL.md")
                            header = stream.read(16 * 1024)
                            # Decode only the header lines. A read limit can split a UTF-8
                            # character in the body, which does not affect the skill ID.
                            entry_name = _header_name(header)
                            digest.update(header)
                        while block := stream.read(1024 * 1024):
                            digest.update(block)
                        add(("file", relative, info.identity, info.attributes, info.write_time, info.size, digest.hexdigest()))
                        count += 1

        add((start.identity, start.attributes))
        visit(directory, handle, "")
        if entry_name != expected_id:
            raise ValueError("SKILL.md 的 name 必须与原位一级目录名一致")
        return start.identity, seal.hexdigest(), count

    def _git_status(self, folder):
        try:
            result = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(self.library),
                                     "ls-files", "-z", "--", f":(literal){folder}/"], capture_output=True, timeout=5,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return "未能读取 Git 跟踪状态"
        if result.returncode:
            return "未能读取 Git 跟踪状态"
        count = result.stdout.count(b"\0")
        return f"Git 已跟踪 {count} 个路径" if count else "Git 未跟踪目录内文件"

    def _shared_with_dsh(self):
        try:
            return bool(self.dsh_alias and self.dsh_alias != self.library
                        and self.dsh_alias.resolve(strict=True) == self.library)
        except (OSError, RuntimeError):
            return False

    def inspect(self, skill):
        folder = self.candidate(skill)
        if folder is None:
            raise ValueError("该条目不在主库的回收白名单中")
        path = self.library / folder
        with self._transaction() as roots:
            with self._native.child(roots.library, folder, directory=True) as source:
                self._native.verify_path(source, path)
                identity, seal, count = self._audit(path, source, folder)
                self._native.verify_path(source, path)
            git = self._git_status(folder)
            return TrashTicket(folder, skill.get("title") or folder, roots.library_id, roots.trash_id,
                               identity, seal, count, git, self._shared_with_dsh())

    def move(self, ticket):
        if not self.ready or not isinstance(ticket, TrashTicket):
            raise ValueError("回收站尚未就绪或缺少确认资料")
        folder = _component(ticket.folder)
        token = str(uuid4())
        with self._transaction() as roots:
            if (ticket.library, ticket.trash) != (roots.library_id, roots.trash_id):
                raise ValueError("确认后根目录身份已变化")
            records = self._reconcile(roots, self._state(roots))
            if token in records:
                raise ValueError("回收站 UUID 已存在，未移动任何目录")
            row = {"phase": "moving", "folder": folder, "skillId": folder, "title": ticket.title,
                   "time": datetime.now(timezone.utc).isoformat(), "identity": ticket.identity,
                   "library": ticket.library, "trash": ticket.trash, "seal": ticket.seal, "fileCount": ticket.file_count}
            self._relocate(roots, records, token, row, restoring=False)
            self.blocked_ids |= {folder}
        return token

    def restore(self, token):
        if not self.ready or not isinstance(token, str) or not _UUID.fullmatch(token):
            raise ValueError("无法恢复未登记的回收站记录")
        with self._transaction() as roots:
            records = self._reconcile(roots, self._state(roots))
            if token not in records:
                raise ValueError("回收记录已经恢复或不存在")
            row = {**records[token], "phase": "restoring"}
            self._relocate(roots, records, token, row, restoring=True)
            self.blocked_ids = frozenset(item["skillId"] for item in records.values())
            return row["skillId"]

    def _relocate(self, roots, records, token, row, *, restoring):
        origin, destination = (roots.trash, roots.library) if restoring else (roots.library, roots.trash)
        original, target = (token, row["folder"]) if restoring else (row["folder"], token)
        path = (self.bin if restoring else self.library) / original
        if self._info(destination, target) is not None:
            raise FileExistsError("原位已占用，保留回收站副本" if restoring else "回收目标已占用，原位保留")
        with self._native.child(origin, original, directory=True, moving=True) as source, self._native.watch(path) as watch:
            self._native.verify_path(source, path)
            if self._audit(path, source, row["skillId"]) != (row["identity"], row["seal"], row["fileCount"]):
                raise ValueError("候选目录的身份或内容发生变化，未移动")
            records[token] = row
            self._write_manifest(roots, records)
            self._native.verify_path(source, path)
            self._native.verify_path(destination, self.library if restoring else self.bin)
            if self._native.info(source).identity != row["identity"]:
                raise ValueError("执行前技能目录身份变化，未移动")
            if self._native.info(destination).identity != (roots.library_id if restoring else roots.trash_id):
                raise ValueError("执行前目标目录身份变化，未移动")
            self._native.unchanged(watch)
            try:
                self._native.rename(source, destination, target)
            except FileExistsError as exc:
                raise FileExistsError("原位已占用，保留回收站副本" if restoring else "回收目标已占用，原位保留") from exc
            except OSError as exc:
                raise OSError(f"Windows 拒绝目录移动，可能有文件占用或权限不足，原位保留。{exc}") from exc
            try:
                self._native.unchanged(watch)
            except ValueError as exc:
                try:
                    self._native.rename(source, origin, original)
                except OSError as rollback:
                    raise OSError("检测到移动期间目录有变动，原位回退受阻。已保留现场和事务记录。") from rollback
                raise ValueError("检测到移动期间目录有变动，已原位回退") from exc
            if restoring:
                del records[token]
            else:
                records[token] = {**row, "phase": "stored"}
            self._write_manifest(roots, records)
