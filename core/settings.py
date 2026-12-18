"""App-owned settings, recovery copies and guarded writes."""

import json
import logging
import math
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def _object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复字段 {key}")
        result[key] = value
    return result


def _nonfinite(value):
    raise ValueError(f"无效数值 {value}")


def decode_json(text):
    return json.loads(text.removeprefix("\ufeff"), object_pairs_hook=_object_pairs, parse_constant=_nonfinite)


def protected_roots():
    home = Path.home()
    return tuple(home / name for name in ("Desktop/dsh-skill-selector", "Desktop/my-skills", ".dsh"))


def checked_destination(path, extra_roots=()):
    path = Path(path).absolute()
    resolved = path.resolve()
    resolved_parent = path.parent.resolve() / path.name
    for root in (*protected_roots(), *extra_roots):
        declared = Path(os.path.expandvars(os.fspath(root))).expanduser().absolute()
        protected = declared.resolve()
        if (path.is_relative_to(declared) or resolved.is_relative_to(protected)
                or resolved_parent.is_relative_to(protected)):
            raise ValueError(f"目标位于只读目录 {root}")
    return resolved


def atomic_write(path, data):
    path = checked_destination(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp",
                                         delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logging.getLogger(__name__).warning("无法清理临时文件 %s", temporary)


def write_json(path, value):
    atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8"))


@dataclass
class Loaded:
    value: object
    warning: str = ""
    writable: bool = True


def load_checked(path, parse, default):
    """Keep the original in place and preserve its bytes before permitting a later save."""
    path = Path(path)
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return Loaded(default)
    except OSError as exc:
        warning = f"无法读取 {path.name}：{exc}"
        logging.getLogger(__name__).warning(warning)
        return Loaded(default, warning, False)
    try:
        return Loaded(parse(content.decode("utf-8-sig")))
    except (ValueError, RecursionError) as exc:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = path.with_name(f"{path.name}.corrupt.{stamp}.{uuid4().hex[:8]}")
        try:
            atomic_write(backup, content)
        except (OSError, ValueError, RuntimeError) as backup_error:
            warning = f"{path.name} 无效，备份失败，已暂停写入：{backup_error}"
            logging.getLogger(__name__).warning(warning)
            return Loaded(default, warning, False)
        warning = f"{path.name} 无效，已保留原件并备份为 {backup.name}：{exc}"
        logging.getLogger(__name__).warning(warning)
        return Loaded(default, warning)


def require_object(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} 必须为对象")
    return value


def _integer(value, label, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} 必须是 {minimum} 至 {maximum} 的整数")


def _string(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def _strings(value):
    return isinstance(value, list) and all(_string(item) for item in value)


def default_config():
    home = Path.home()
    return {"icons": [], "pet": {}, "panel": {}, "ui": {},
            "skills": {"selector_repo": str(home / "Desktop/dsh-skill-selector"),
                       "skill_roots": [str(home / "Desktop/my-skills")]}}


def _resolve_path(value):
    """Resolve local placeholders only for filesystem fields."""
    return Path(os.path.expandvars(os.path.expanduser(value))).as_posix()


def parse_config(text):
    config = require_object(decode_json(text), "agents.json")
    icons = config.get("icons", [])
    if not isinstance(icons, list):
        raise ValueError("icons 必须是数组")
    ids = set()
    for icon in icons:
        require_object(icon, "icons 条目")
        if not all(_string(icon.get(key)) for key in ("id", "name", "target")):
            raise ValueError("智能体必须有非空 id、name、target")
        if icon["id"] in ids:
            raise ValueError(f"重复的智能体 ID {icon['id']}")
        ids.add(icon["id"])
        if icon.get("kind", "exe") not in ("exe", "lnk", "uwp", "url"):
            raise ValueError("智能体 kind 无效")
        if icon.get("kind", "exe") in ("exe", "lnk"):
            icon["target"] = _resolve_path(icon["target"])
        if not isinstance(icon.get("prompt", ""), str):
            raise ValueError("智能体 prompt 必须是文本")
        if icon.get("avatar") is not None and not _string(icon["avatar"]):
            raise ValueError("智能体 avatar 必须为有效路径或 null")
        if icon.get("pet_animation") is not None and not _string(icon["pet_animation"]):
            raise ValueError("智能体 pet_animation 必须为有效路径或 null")
        if "draft_mode" in icon and icon["draft_mode"] not in ("portable", "dsh_slash"):
            raise ValueError("智能体 draft_mode 无效")
        if "aliases" in icon and not _strings(icon["aliases"]):
            raise ValueError("智能体 aliases 必须为非空文本组成的数组")
    panel = require_object(config.get("panel", {}), "panel")
    rows = panel.get("rows", [])
    if not isinstance(rows, list) or not all(_strings(row) for row in rows):
        raise ValueError("panel.rows 必须是由 ID 数组组成的数组")
    pet = require_object(config.get("pet", {}), "pet")
    _integer(pet.get("size", 140), "pet.size", 72, 320)
    opacity = pet.get("opacity", 1.0)
    if type(opacity) not in (int, float) or not 0 < opacity <= 1 or not math.isfinite(opacity):
        raise ValueError("pet.opacity 必须大于 0 且不超过 1")
    if type(pet.get("edge_snap", True)) is not bool:
        raise ValueError("pet.edge_snap 必须是布尔值")
    if type(pet.get("animated", False)) is not bool:
        raise ValueError("pet.animated 必须是布尔值")
    if pet.get("avatar") is not None and not _string(pet["avatar"]):
        raise ValueError("pet.avatar 必须为有效路径或 null")
    ui = require_object(config.get("ui", {}), "ui")
    for key, fallback in (("panel_hide_ms", 900), ("search_hide_ms", 1200)):
        _integer(ui.get(key, fallback), f"ui.{key}", 0, 60000)
    skills = require_object(config.get("skills", {}), "skills")
    if "selector_repo" in skills and not _string(skills["selector_repo"]):
        raise ValueError("skills.selector_repo 必须是路径")
    for key in ("skill_roots", "youmind_cache_roots"):
        if key in skills and not _strings(skills[key]):
            raise ValueError(f"skills.{key} 必须是路径数组")
    for key, fallback in (("window_width", 980), ("window_height", 720)):
        _integer(skills.get(key, fallback), f"skills.{key}", 1, 32767)
    if skills.get("default_draft_mode", "portable") not in ("portable", "dsh_slash"):
        raise ValueError("skills.default_draft_mode 无效")
    center = config.get("skill_center")
    if isinstance(center, dict) and _string(center.get("entry")):
        center["entry"] = _resolve_path(center["entry"])
    if "selector_repo" in skills:
        skills["selector_repo"] = _resolve_path(skills["selector_repo"])
    for key in ("skill_roots", "youmind_cache_roots"):
        if key in skills:
            skills[key] = [_resolve_path(v) for v in skills[key]]
    return config


def parse_position(text):
    position = require_object(decode_json(text), "pos.json")
    for key in ("x", "y"):
        _integer(position.get(key), f"pos.{key}", -(2 ** 31), 2 ** 31 - 1)
    if "size" in position:
        _integer(position["size"], "pos.size", 72, 320)
    return position
