"""原版提示词库的固定入口与 YouMind 本地缓存检索。"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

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
_MISSING_CACHE = "本地尚未拉取完整库，请先在 DSH 选择器中点击更新完整库。"
_CATEGORY_FILE = re.compile(r"[a-z0-9-]+\.json")


def original_web_url(original_id: str) -> str | None:
    return next((item["url"] for item in ORIGINALS if item["id"] == original_id and item["kind"] == "web"), None)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _references(selector_repo: Path) -> Path:
    return (selector_repo / YOUMIND_SKILL_PATH).parent / "references"


def _categories(manifest) -> list[dict]:
    if not isinstance(manifest, dict) or not isinstance(manifest.get("categories"), list):
        return []
    return [
        row for row in manifest["categories"]
        if isinstance(row, dict) and isinstance(row.get("slug"), str)
        and isinstance(row.get("file"), str) and _CATEGORY_FILE.fullmatch(row["file"])
    ]


def youmind_cache_status(selector_repo: Path) -> dict:
    references = _references(selector_repo)
    manifest = _read_json(references / "manifest.json")
    categories = _categories(manifest)
    updated_at = None
    try:
        stamp = int((references / ".last-updated").read_text(encoding="utf-8").strip())
        updated_at = datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
        complete = bool(categories) and len(categories) == len(manifest["categories"]) and all(
            (references / row["file"]).is_file() for row in categories
        )
    except (OSError, ValueError, OverflowError):
        complete = False
    return {
        "available": complete,
        "category_count": len(categories),
        "total_prompts": manifest.get("totalPrompts", 0) if isinstance(manifest, dict) else 0,
        "updated_at": updated_at,
        "notice": "" if complete else _MISSING_CACHE,
    }


def search_youmind_local(selector_repo: Path, query: str, category: str = "", limit: int = 3) -> dict:
    references = _references(selector_repo)
    manifest = _read_json(references / "manifest.json")
    categories = _categories(manifest)
    result = {"categories": categories, "items": [], "notice": "", "attribution": YOUMIND_ATTRIBUTION}
    if not categories:
        return {**result, "notice": _MISSING_CACHE}
    selected = [row for row in categories if not category or row["slug"] == category]
    if not selected:
        return {**result, "notice": "本地缓存没有这个分类。"}
    terms = list(dict.fromkeys(query.lower().split()))
    if not terms:
        return {**result, "notice": "请输入想找的主题或用途。"}

    ranked = {}
    missing = False
    for row in selected:
        records = _read_json(references / row["file"])
        if not isinstance(records, list):
            missing = True
            continue
        for record in records:
            if not isinstance(record, dict):
                continue
            media, content, key = record.get("sourceMedia"), record.get("content"), record.get("id")
            if (not isinstance(media, list) or not media or not isinstance(media[0], str) or not media[0]
                    or not isinstance(content, str) or not content or key is None):
                continue
            title = record.get("title") or str(key)
            haystack = f"{title} {record.get('description', '')} {content}".lower()
            score = sum(term in haystack for term in terms)
            if not score or (str(key) in ranked and score <= ranked[str(key)][0]):
                continue
            ranked[str(key)] = (score, {
                "id": key, "title": title, "preview": " ".join(content.split())[:100],
                "content": content, "category": row["slug"], "sourceMedia": [media[0]],
                "attribution": record.get("attribution") or YOUMIND_ATTRIBUTION,
            })
    result["items"] = [record for _, record in sorted(ranked.values(), key=lambda row: -row[0])[:max(0, min(limit, 3))]]
    if missing:
        result["notice"] = _MISSING_CACHE
    elif not result["items"]:
        result["notice"] = "本地缓存里没有匹配的模板。"
    return result
