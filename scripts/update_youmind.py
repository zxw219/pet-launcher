"""Refresh the optional YouMind cache without installing a plugin or running downloaded code."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.originals import YOUMIND_SKILL_PATH, youmind_cache_status
from core.settings import SKILL_RESOURCES

FOLDER = SKILL_RESOURCES / YOUMIND_SKILL_PATH.parent
BASE = "https://raw.githubusercontent.com/YouMind-OpenLab/ai-image-prompts-skill/main/references/"
NAME = re.compile(r"[a-z0-9-]+\.json")


def download(name):
    limit = (2 if name == "manifest.json" else 96) * 1024 * 1024
    for attempt in range(3):
        try:
            with urlopen(BASE + name, timeout=60) as response:
                raw = response.read(limit + 1)
            break
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    if len(raw) > limit:
        raise ValueError(f"文件过大 {name}")
    return raw


def refresh(folder=FOLDER, fetch=download):
    cache = folder / "references"
    if not (folder / "SKILL.md").is_file() or folder.resolve() != folder.absolute():
        raise ValueError("技能目录缺失或为链接")
    if os.path.lexists(cache):
        if not cache.is_dir() or cache.is_symlink() or cache.resolve() != cache:
            raise ValueError("缓存目录指向其他位置")
        allowed = {".gitkeep", ".last-updated", "manifest.json"}
        if (cache / "manifest.json").is_file():
            original = json.loads((cache / "manifest.json").read_bytes())
            allowed.update(row["file"] for row in original["categories"])
        for file in cache.iterdir():
            if (not file.is_file() or file.is_symlink() or
                    file.name not in allowed):
                raise ValueError("缓存目录包含额外文件，请先核对")
    # Build a complete set next to the live cache. Failed downloads leave it intact.
    with tempfile.TemporaryDirectory(dir=folder, prefix=".refresh-") as tmp:
        stage = Path(tmp)
        ready = stage / "references"
        ready.mkdir()
        (stage / "SKILL.md").write_bytes((folder / "SKILL.md").read_bytes())
        manifest = fetch("manifest.json")
        categories = json.loads(manifest)["categories"]
        if not isinstance(categories, list) or not 1 <= len(categories) <= 128:
            raise ValueError("分类清单无效")
        (ready / "manifest.json").write_bytes(manifest)
        for category in categories:
            name = category["file"]
            if (not NAME.fullmatch(name) or (ready / name).exists()
                    or re.fullmatch(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])\.json", name)):
                raise ValueError("分类文件名重复或无效")
            raw = fetch(name)
            rows = json.loads(raw)
            if not isinstance(rows, list) or not rows or len(rows) != category.get("count", len(rows)):
                raise ValueError(f"分类记录不完整 {name}")
            if not all(isinstance(row, dict) and isinstance(row.get("content"), str) for row in rows):
                raise ValueError(f"无效提示词 {name}")
            (ready / name).write_bytes(raw)
        if not youmind_cache_status(stage)["available"]:
            raise ValueError("分类清单校验失败")
        (ready / ".last-updated").write_text(str(int(time.time() * 1000)), encoding="ascii")
        previous = folder / (stage.name + "-previous")
        if cache.exists():
            cache.rename(previous)
        try:
            ready.rename(cache)
        except OSError:
            if previous.exists() and not cache.exists():
                previous.rename(cache)
            raise
        if previous.exists():
            # Only the verified prior cache can be cleaned up with this staging area.
            previous.rename(stage / "previous")
    return len(categories)


if __name__ == "__main__":
    try:
        print(f"已更新 {refresh()} 个 YouMind 分类，请重新加载技能目录。")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"更新未完成，请检查网络和缓存目录。{exc}")
