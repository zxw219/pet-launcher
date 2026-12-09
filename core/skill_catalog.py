"""从选择器资产与本机 SKILL.md 生成只读目录快照。"""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from textwrap import dedent
from time import perf_counter

from core.originals import YOUMIND_SKILL_ID, YOUMIND_SKILL_PATH
from core.skill_logic import assign_skill_families, classify, localize_skill
from core.skill_store import SkillStore

DEFAULT_SELECTOR_REPO = "~/Desktop/dsh-skill-selector"
DEFAULT_SKILL_ROOTS = ("~/.dsh/skills", "~/.agents/skills", "~/.codex/skills")
_SKIP_DIRS = {".system", ".git", "node_modules", "__pycache__", ".venv"}
_FIELD = re.compile(r"^([a-zA-Z][\w-]*):[ \t]*(.*)$")
_BLOCK_STYLES = {"|", ">", "|-", ">-"}
_PACKS = {
    "image-prompt-reverse": ("图片反推与增强", "从参考图还原画面并探索增强方向"),
    "prompt-reverse-engineer": ("多模态提示词逆向", "将图片、文案、视频或剧本拆解为提示词"),
}


@dataclass
class CatalogSnapshot:
    skills: list[dict]
    families: list[dict]
    warnings: list[str]
    stats: dict


def _expand_path(value) -> Path:
    return Path(os.path.abspath(os.path.expanduser(os.path.expandvars(os.fspath(value)))))


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1]
    return re.split(r"\s+#", value, maxsplit=1)[0].rstrip()


def _first_paragraph(lines: list[str]) -> str:
    paragraph = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or line in {"---", "***", "___"}:
            if paragraph:
                break
        else:
            paragraph.append(line)
    return " ".join(paragraph)[:200]


def _parse_skill_md(md_path: Path) -> dict:
    with md_path.open("rb") as stream:
        lines = stream.read(16 * 1024).decode("utf-8-sig", errors="replace").splitlines()
    frontmatter = {}
    end = None
    if lines and lines[0].rstrip() == "---":
        end = next((index for index in range(1, len(lines)) if lines[index].rstrip() == "---"), None)
    if end is not None:
        index = 1
        while index < end:
            match = _FIELD.match(lines[index])
            index += 1
            if not match:
                continue
            key, value = match.groups()
            value = value.strip()
            if value in _BLOCK_STYLES:
                start = index
                while index < end and (not lines[index].strip() or lines[index][0].isspace()):
                    index += 1
                block = dedent("\n".join(lines[start:index])).rstrip("\n")
                if value.startswith(">"):
                    block = re.sub(r"(?<=\S)\n(?=\S)", " ", block)
                if block and not value.endswith("-"):
                    block += "\n"
                value = block
            else:
                value = _unquote(value)
            frontmatter[key] = value
        lines = lines[end + 1:]

    description = frontmatter.get("description") or _first_paragraph(lines)
    return {
        "name": (frontmatter.get("name") or "").strip() or md_path.parent.name,
        "description": description,
        "whenToUse": frontmatter.get("when_to_use") or frontmatter.get("whenToUse") or description,
        "userInvocable": frontmatter.get("user-invocable", frontmatter.get("userInvocable", "")).lower() != "false",
        "modelInvocable": frontmatter.get("disable-model-invocation", "").lower() != "true",
    }


def _live_record(md_path: Path, root: Path) -> dict:
    metadata = _parse_skill_md(md_path)
    name = metadata["name"]
    return {
        **metadata, "id": name, "title": name, "path": str(md_path.resolve()),
        "source_root": str(root), "available": True,
    }


def _scan_skill_roots(roots: list[str], *, stats=None, warnings=None) -> dict[str, dict]:
    stats = stats if stats is not None else {}
    warnings = warnings if warnings is not None else []
    stats.update(scanned_dirs=0, scanned_roots=0, missing_roots=[])
    live = {}

    for value in roots:
        root = _expand_path(value)
        try:
            exists = root.is_dir()
        except OSError as exc:
            warnings.append(f"无法访问技能目录 {root}：{exc}")
            continue
        if not exists:
            stats["missing_roots"].append(str(root))
            continue
        stats["scanned_roots"] += 1
        for directory, subdirs, filenames in os.walk(
            root, onerror=lambda exc: warnings.append(f"无法扫描技能目录：{exc}"),
        ):
            folder = Path(directory)
            stats["scanned_dirs"] += 1
            if len(folder.relative_to(root).parts) >= 4:
                subdirs.clear()
            else:
                subdirs[:] = sorted(
                    (name for name in subdirs if name.lower() not in _SKIP_DIRS),
                    key=str.casefold,
                )
            for name in sorted(filenames, key=str.casefold):
                if name.lower() != "skill.md":
                    continue
                try:
                    record = _live_record(folder / name, root)
                except (OSError, RuntimeError) as exc:
                    warnings.append(f"无法读取 {folder / name}：{exc}")
                    continue
                previous = live.setdefault(record["id"], record)
                if previous is not record and previous["path"] != record["path"]:
                    previous.setdefault("duplicate_paths", []).append(record["path"])
    return live


def _read_asset(path: Path, fallback, warnings: list[str], *, warn_if_missing=False):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if type(value) is not type(fallback):
            raise ValueError("JSON 数据类型不符")
        return value
    except FileNotFoundError:
        if warn_if_missing:
            warnings.append(f"找不到精选目录 {path}，仅显示本机已发现的技能。")
    except (OSError, ValueError) as exc:
        warnings.append(f"无法读取 {path.name}：{exc}")
    return fallback


def apply_skill_state(skill: dict, store: SkillStore) -> dict:
    choice = store.choices.get(skill["id"], {})
    count, rating = store.skill_rating_summary(skill["id"])
    return {
        **skill, "status": choice.get("status", "testing"), "favorite": choice.get("favorite", False),
        "reviewCount": count, "averageRating": rating,
    }


class SkillCatalog:
    def __init__(self, config: dict):
        self.selector_repo = _expand_path(config.get("selector_repo") or DEFAULT_SELECTOR_REPO)
        self.skill_roots = [_expand_path(root) for root in config.get("skill_roots", DEFAULT_SKILL_ROOTS)]

    def load(self, store: SkillStore) -> CatalogSnapshot:
        started = perf_counter()
        warnings, stats = [], {}
        curated = _read_asset(self.selector_repo / "curated-skills.json", [], warnings, warn_if_missing=True)
        localizations = _read_asset(self.selector_repo / "skill-localizations.json", {}, warnings)
        family_asset = _read_asset(self.selector_repo / "skill-families.json", {}, warnings)
        family_rows = family_asset.get("families", [])
        if not isinstance(family_rows, list):
            warnings.append("skill-families.json 中的 families 必须是数组。")
            family_rows = []
        families = [
            row for row in family_rows if isinstance(row, dict) and isinstance(row.get("id"), str)
            and all(isinstance(row.get(field, []), list) for field in ("rootIds", "memberIds", "prefixes"))
        ]

        live = _scan_skill_roots(self.skill_roots, stats=stats, warnings=warnings)
        youmind = self.selector_repo / YOUMIND_SKILL_PATH
        if YOUMIND_SKILL_ID not in live and youmind.is_file():
            try:
                live[YOUMIND_SKILL_ID] = {
                    **_live_record(youmind, youmind.parent.parent), "id": YOUMIND_SKILL_ID,
                }
            except (OSError, RuntimeError) as exc:
                warnings.append(f"无法读取 YouMind 技能入口：{exc}")

        merged = {}
        for card in curated:
            if not isinstance(card, dict) or not isinstance(card.get("id"), str) or not card["id"]:
                continue
            active = live.get(card["id"], {})
            merged[card["id"]] = merged_card = {
                **active, **card, "origin": "existing", "available": bool(active),
                "path": active.get("path"), "source_root": active.get("source_root"),
                "userInvocable": active.get("userInvocable", False),
                "modelInvocable": active.get("modelInvocable", False),
            }
            if active:
                merged_card.update(description=active["description"], whenToUse=active["whenToUse"])
        for skill_id, skill in live.items():
            if skill_id not in merged:
                merged[skill_id] = {
                    **skill, "category": classify(skill["name"], skill["description"]), "origin": "existing",
                    "platforms": [], "sideEffects": "请在试用前查看技能说明。",
                }
        for folder, (title, when) in _PACKS.items():
            entry = self.selector_repo / "packs" / folder / "SKILL.md"
            skill_id = "pack:" + folder
            merged[skill_id] = {
                "id": skill_id, "title": title, "name": folder,
                "description": "新增资源包：独立试用原项目的方法，保留来源与参考文档。",
                "whenToUse": when, "category": "reverse", "platforms": ["Midjourney", "通用模型"],
                "sideEffects": "工作台试用仅输出提示词。视频依赖与抽帧尚未自动执行。",
                "origin": "new", "path": str(entry), "source_root": str(self.selector_repo / "packs"),
                "available": entry.is_file(), "userInvocable": False, "modelInvocable": False,
            }

        skills = [
            apply_skill_state(localize_skill(skill, localizations), store)
            for skill in assign_skill_families(list(merged.values()), families)
        ]
        stats.update(total=len(skills), available=sum(skill["available"] for skill in skills),
                     localizations=len(localizations), load_ms=round((perf_counter() - started) * 1000))
        return CatalogSnapshot(skills, families, warnings, stats)
