"""Original prompt libraries and the read-only YouMind search worker."""

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from core.settings import decode_json

YOUMIND_SKILL_ID = "ai-image-prompts-skill"
YOUMIND_SKILL_PATH = (
    Path("full") / "youmind" / "ai-image-prompts-skill-39c0c0033904de9c164df3ec2245d3b44526df04" / "SKILL.md"
)
ORIGINALS = (
    {
        "id": "youmind", "kind": "skill", "skillId": YOUMIND_SKILL_ID, "path": YOUMIND_SKILL_PATH,
        "title": "AI Image Prompts · 完整提示词库",
        "description": "从 YouMind 本地完整分类库检索原始模板。",
    },
    {
        "id": "visual-cookbook", "kind": "web", "url": "https://prompts.vigocreativeai.com/site/",
        "title": "AI Visual Prompt Cookbook · 原版画廊",
        "description": "浏览原版样图，复制完整 JSON 并替换模板变量。",
    },
    {
        "id": "promptfill", "kind": "web", "url": "https://www.aipromptfill.com/",
        "title": "Prompt Fill · 原版编辑器",
        "description": "使用原版模板、词库、变量编辑、预览和导入导出。",
    },
)
YOUMIND_ATTRIBUTION = "提示词由 YouMind.com 通过公开社区搜集 ❤️"
_MISSING_CACHE = "本地尚未拉取完整库，找不到可安全读取的入口、清单或分类文件。"
_CATEGORY_FILE = re.compile(r"[a-z0-9-]+\.json")
_DSH_PACKAGE = "dsh-skill-selector-default-manual"


@dataclass(frozen=True)
class YouMindCacheSource:
    entry_path: Path
    manifest_path: Path
    categories_dir: Path
    origin_label: str


def original_web_url(original_id: str) -> str | None:
    return next((item["url"] for item in ORIGINALS if item["id"] == original_id and item["kind"] == "web"), None)


def _within(path, root):
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("缓存文件越出所选目录")
    return resolved


def _source(root, label):
    root = Path(os.path.expandvars(os.path.expanduser(os.fspath(root)))).resolve()
    if root.name.casefold() == "references":
        folder, root = root.parent, root.parent
    elif (root / "SKILL.md").is_file():
        folder = root
    else:
        folder = root / YOUMIND_SKILL_PATH.parent
    entry = _within(folder / "SKILL.md", root)
    categories = _within(folder / "references", root)
    manifest = _within(categories / "manifest.json", categories)
    return YouMindCacheSource(entry, manifest, categories, label)


def discover_youmind(selector_repo, configured=(), *, profile=None):
    if profile is None:
        profile = Path.home() / ".dsh" / "profiles" / "desktop"
    candidates = [(path, "配置目录") for path in configured]
    candidates.extend(((profile / "node_modules" / _DSH_PACKAGE, "DSH 桌面安装缓存"),
                       (selector_repo, "DSH 选择器开发库")))
    first_entry = None
    for root, label in candidates:
        try:
            candidate = _source(root, label)
            if candidate.entry_path.is_file():
                if first_entry is None:
                    first_entry = candidate
                if youmind_cache_status(candidate)["available"]:
                    return candidate
        except (OSError, RuntimeError, ValueError):
            continue
    return first_entry


def _bound_folder(source):
    folder = source.entry_path.parent.resolve()
    entry = _within(source.entry_path, folder)
    categories = _within(source.categories_dir, folder)
    if not entry.is_file() or categories == folder:
        raise ValueError("缓存缺少原版技能入口或独立分类目录")
    return categories


def _category_path(source, name):
    if not isinstance(name, str) or not _CATEGORY_FILE.fullmatch(name):
        raise ValueError("分类文件名无效")
    categories = _bound_folder(source)
    return _within(categories / name, categories)


def _manifest(source):
    if source is None:
        raise ValueError(_MISSING_CACHE)
    categories_dir = _bound_folder(source)
    manifest = _within(source.manifest_path, categories_dir)
    if manifest.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("清单过大")
    data = decode_json(manifest.read_text(encoding="utf-8-sig"))
    rows = data.get("categories") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("清单未列出分类")
    seen_files, seen_slugs = set(), set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("slug"), str) or not row["slug"]:
            raise ValueError("分类标识无效")
        path = _category_path(source, row.get("file"))
        if path in seen_files or row["slug"] in seen_slugs:
            raise ValueError("清单含有重复分类")
        if not path.is_file():
            raise ValueError(f"缺少分类文件 {row['file']}")
        seen_files.add(path)
        seen_slugs.add(row["slug"])
    return rows


def _normalize_source(source):
    return source if source is None or isinstance(source, YouMindCacheSource) else _source(source, "本地缓存")


def youmind_cache_status(source) -> dict:
    updated_at = None
    categories = []
    problem = ""
    try:
        source = _normalize_source(source)
        categories = _manifest(source)
    except (OSError, RuntimeError, ValueError) as exc:
        problem = str(exc)
    if isinstance(source, YouMindCacheSource):
        try:
            stamp = _within(source.categories_dir / ".last-updated", _bound_folder(source))
            value = int(stamp.read_text(encoding="utf-8").strip())
            updated_at = datetime.fromtimestamp(value / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
        except (OSError, RuntimeError, ValueError, OverflowError):
            pass
    return {"available": bool(categories), "category_count": len(categories),
            "updated_at": updated_at, "notice": "" if categories else _MISSING_CACHE,
            "problem": problem}


def _records(path):
    """Decode consecutive objects from one JSON array without retaining its full contents."""
    decoder = json.JSONDecoder()
    with path.open(encoding="utf-8-sig") as stream:
        buffer, offset, eof = "", 0, False

        def more():
            nonlocal buffer, offset, eof
            data = stream.read(64 * 1024)
            buffer = buffer[offset:] + data
            offset = 0
            eof = not data
            if len(buffer) > 4 * 1024 * 1024:
                raise ValueError("分类单条记录超过大小限制")

        def token():
            nonlocal offset
            while True:
                while offset < len(buffer) and buffer[offset] in " \n\r\t":
                    offset += 1
                if offset < len(buffer):
                    return buffer[offset]
                if eof:
                    return ""
                more()

        if token() != "[":
            raise ValueError("分类文件必须是 JSON 数组")
        offset += 1
        if token() == "]":
            offset += 1
        else:
            while True:
                if not token():
                    raise ValueError("分类数组被截断")
                while True:
                    try:
                        item, end = decoder.raw_decode(buffer, offset)
                        # A scalar token can continue across a chunk boundary.
                        if end == len(buffer) and not eof:
                            more()
                            continue
                        break
                    except json.JSONDecodeError:
                        if eof:
                            raise
                        more()
                offset = end
                next_character = token()
                if next_character not in (",", "]"):
                    raise ValueError("分类数组分隔符无效")
                yield item
                offset += 1
                if next_character == "]":
                    break
        if token():
            raise ValueError("分类数组后有多余内容")


def search_youmind_local(source, query: str, category: str = "", limit: int = 3) -> dict:
    result = {"categories": [], "items": [], "notice": "", "scanned_records": 0,
              "scanned_categories": 0, "attribution": YOUMIND_ATTRIBUTION}
    try:
        source = _normalize_source(source)
        categories = _manifest(source)
    except (OSError, RuntimeError, ValueError):
        return {**result, "notice": _MISSING_CACHE}
    result["categories"] = categories
    selected = [row for row in categories if not category or row["slug"] == category]
    if not selected:
        return {**result, "notice": "本地缓存没有这个分类。"}
    terms = tuple(dict.fromkeys(query.lower().split()))
    if not terms:
        return {**result, "notice": "请输入想找的主题或用途。"}
    limit = max(0, min(limit, 3))
    ranked = {}
    problems = []
    for row in selected:
        try:
            count = 0
            # A malformed category cannot publish partial hits into the valid results.
            local = dict(ranked)
            for record in _records(_category_path(source, row["file"])):
                count += 1
                if not isinstance(record, dict) or limit == 0:
                    continue
                media, content, key = record.get("sourceMedia"), record.get("content"), record.get("id")
                if (not isinstance(media, list) or not media or not isinstance(media[0], str) or not media[0]
                        or not isinstance(content, str) or not content or key is None):
                    continue
                title = str(record.get("title") or key)
                haystack = f"{title} {record.get('description', '')} {content}".lower()
                score = sum(term in haystack for term in terms)
                if not score or (str(key) in local and score <= local[str(key)][0]):
                    continue
                if len(local) == limit and str(key) not in local:
                    worst = min(reversed(local), key=lambda item: local[item][0])
                    if score <= local[worst][0]:
                        continue
                    del local[worst]
                local[str(key)] = (score, {
                    "id": key, "title": title, "preview": " ".join(content.split())[:100],
                    "content": content, "category": row["slug"], "sourceMedia": [media[0]],
                    "attribution": record.get("attribution") or YOUMIND_ATTRIBUTION,
                })
            ranked = local
            result["scanned_records"] += count
            result["scanned_categories"] += 1
        except (OSError, RuntimeError, ValueError):
            problems.append(row["slug"])
    result["items"] = [record for _, record in sorted(ranked.values(), key=lambda item: -item[0])]
    if problems:
        result["notice"] = "部分分类文件无法读取：" + "、".join(problems)
    elif not result["items"]:
        result["notice"] = "本地缓存里没有匹配的模板。"
    return result


def search_youmind_isolated(source, query, cancelled):
    if source is None or not query.strip():
        return search_youmind_local(source, query)
    if cancelled.is_set():
        return None
    executable = Path(sys.executable)
    if executable.name.lower() == "pythonw.exe":
        executable = executable.with_name("python.exe")
    data = json.dumps({"entry": str(source.entry_path), "manifest": str(source.manifest_path),
                       "categories": str(source.categories_dir), "origin": source.origin_label, "query": query})
    command = [str(executable), "-B", "-X", "utf8", "-m", "core.originals"]
    process = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[1],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = monotonic() + 30
    pending = data.encode()
    try:
        while not cancelled.is_set() and monotonic() < deadline:
            try:
                stdout, _stderr = process.communicate(pending, timeout=0.1)
            except subprocess.TimeoutExpired:
                pending = None
                continue
            if process.returncode:
                raise OSError("本地缓存解析进程失败")
            return decode_json(stdout.decode("utf-8"))
        if not cancelled.is_set():
            raise TimeoutError("YouMind 本地检索超时")
        return None
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=2)


def _worker_main():
    data = decode_json(sys.stdin.buffer.read().decode("utf-8"))
    source = YouMindCacheSource(Path(data["entry"]), Path(data["manifest"]), Path(data["categories"]), data["origin"])
    result = search_youmind_local(source, data["query"])
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    _worker_main()
