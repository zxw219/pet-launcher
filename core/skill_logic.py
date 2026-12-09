"""分类、推荐、目录筛选与草稿生成。"""

import os
import re
from itertools import islice
from pathlib import Path

STATUSES = ("testing", "keep", "watch", "retired")
STATUS_LABELS = dict(zip(STATUSES, ("测试中", "保留", "观察", "隐藏")))
CATEGORY_LABELS = {
    "image": "图像创作",
    "video": "视频创作",
    "storyboard": "分镜与导演",
    "execution": "生成与工具",
    "knowledge": "影视知识",
    "reverse": "参考解析",
    "writing": "写作",
    "browser": "浏览器与网络",
    "documents": "文档与表格",
    "3d": "三维与预演",
    "coding": "代码与开发",
    "other": "其他技能",
}
DRAFT_MODE_LABELS = {"portable": "路径草稿", "dsh_slash": "DSH 首行斜杠草稿"}

_EXECUTION = re.compile(r"^(mj-browser|gpt-image$|imagegen$)|生成渠道|提交生成")
_CREATIVE = (
    ("storyboard", re.compile(r"分镜|storyboard|cinema-dna", re.I)),
    ("video", re.compile(r"视频.*提示词|video.*prompt|seedance|cinedance", re.I)),
    ("image", re.compile(r"图像.*提示词|图片.*提示词|生图.*提示词|image.*prompt|风格复刻", re.I)),
)
_KNOWLEDGE = re.compile(
    r"^(cinematography-|color-grading-|dialogue-|directing-|msv3-|shot-design-)"
    r"|camera-lens|acting-performance"
)
_GENERAL = (
    ("writing", re.compile(r"小说|novel|故事|剧本|写作|台词|writing", re.I)),
    ("browser", re.compile(r"browser|浏览器|网页|搜索|检索", re.I)),
    ("documents", re.compile(r"office|docx|xlsx|pptx|pdf|文档|表格", re.I)),
    ("3d", re.compile(r"blender|三维|3D", re.I)),
    ("coding", re.compile(r"代码|coding|开发|debug|git", re.I)),
    ("reverse", re.compile(r"反推|逆向|参考解析|reverse", re.I)),
)
_CONCEPTS = (
    ("视频", "video", "seedance", "运镜"),
    ("图片", "图像", "生图", "image", "头像", "人像"),
    ("分镜", "storyboard"),
    ("小说", "novel", "写作"),
    ("剧本", "script", "台词"),
    ("浏览器", "browser", "网页"),
    ("搜索", "search", "检索"),
    ("表格", "excel", "xlsx"),
    ("文档", "word", "docx"),
    ("幻灯", "ppt", "演示"),
    ("pdf",),
    ("blender", "三维", "3d"),
    ("代码", "coding", "debug"),
    ("反推", "逆向", "reverse"),
    ("mj", "midjourney"),
    ("表演", "acting", "动作"),
    ("摄影", "镜头", "camera"),
    ("调色", "grading"),
)
_SEARCH_FIELDS = (
    "id", "title", "description", "whenToUse", "originalTitle",
    "originalDescription", "originalWhenToUse", "familyTitle",
    "familyDescription", "keywords", "platforms",
)
_REFERENCE_EXTENSIONS = {".md", ".json", ".yml", ".yaml", ".txt", ".csv"}
_SLASH_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def classify(name: str, description: str) -> str:
    text = f"{name} {description}"
    if _EXECUTION.search(text):
        return "execution"
    for category, pattern in _CREATIVE:
        if pattern.search(text):
            return category
    if _KNOWLEDGE.search(name):
        return "knowledge"
    return next((category for category, pattern in _GENERAL if pattern.search(text)), "other")


def localize_skill(skill: dict, localizations: dict) -> dict:
    card = localizations.get(skill["id"])
    if not isinstance(card, dict):
        return skill
    description = card.get("description", skill.get("description", ""))
    when = card.get("whenToUse")
    return {
        **skill,
        "originalTitle": skill.get("title", ""),
        "originalDescription": skill.get("description", ""),
        "originalWhenToUse": skill.get("whenToUse", ""),
        "title": card.get("title", skill.get("title", skill["id"])),
        "description": description,
        "whenToUse": description if when is None else when,
        "keywords": card.get("keywords") or [],
    }


def assign_skill_families(skills: list[dict], families: list[dict]) -> list[dict]:
    explicit = {}
    prefixes = []
    for family in families:
        for skill_id in (family.get("rootIds") or []) + (family.get("memberIds") or []):
            explicit.setdefault(skill_id, family)
        prefixes.extend((prefix, family) for prefix in family.get("prefixes") or [])

    result = []
    for skill in skills:
        skill_id = skill["id"]
        family = explicit.get(skill_id)
        if family is None:
            family = next((row for prefix, row in prefixes if skill_id.startswith(prefix)), None)
        if family is None:
            result.append(skill)
            continue
        result.append({
            **skill,
            "familyId": family["id"],
            "familyTitle": family.get("title"),
            "familyDescription": family.get("description"),
            "familyRelation": family.get("relation"),
            "familyRoot": skill_id in (family.get("rootIds") or []),
        })
    return result


def _searchable(value) -> str:
    if isinstance(value, str):
        return value.lower()
    if isinstance(value, dict):
        words = value.values()
    elif isinstance(value, (list, tuple)):
        words = value
    else:
        return ""
    return " ".join(word.lower() for word in words if isinstance(word, str))


def skill_search_text(skill: dict) -> str:
    return " ".join(filter(None, (_searchable(skill.get(key)) for key in _SEARCH_FIELDS)))


def recommend_skills(skills: list[dict], brief: str) -> list[dict]:
    query = brief[:1000].lower()
    concepts = [group for group in _CONCEPTS if any(word in query for word in group)]
    words = [word for word in re.split(r"[\s,，。；;：:！？!?]+", query) if len(word) > 1]
    candidates = [
        (skill, skill_search_text(skill)) for skill in skills
        if skill.get("available") and skill.get("status") != "retired"
    ]

    def rank(terms, *, fallback=False):
        ranked = []
        for skill, haystack in candidates:
            matches = [
                next(word for word in group if word in query) for group in concepts
                if any(word in haystack for word in group)
            ]
            exact = [word for word in terms if word in haystack]
            if not matches and not exact:
                continue
            score = len(matches) * 10 + len(exact) * 3
            score += (2 if skill.get("favorite") else 0) + (1 if skill.get("status") == "keep" else 0)
            tags = list(dict.fromkeys(matches + exact))
            if fallback:
                tags = [tag for tag in tags if not any(tag != other and tag in other for other in tags)]
            tags = tags[:4]
            ranked.append((score, {**skill, "reason": "用途匹配：" + "、".join(tags)}))
        return [skill for _, skill in sorted(ranked, key=lambda row: (-row[0], row[1]["id"]))]

    ranked = rank(words)
    if not ranked:
        # 无空格中文任务可能整句都不在目录里。未命中时再尝试其中的短语。
        phrases = {}
        for phrase in re.findall(r"[\u3400-\u9fff]{4,}", query):
            for width in (4, 3, 2):
                for start in range(len(phrase) - width + 1):
                    phrases[phrase[start:start + width]] = None
        if phrases:
            ranked = rank(phrases, fallback=True)
    return ranked


def filter_and_score_skills(
    skills: list[dict], query: str = "", *, category: str = "",
    status_filter: str = "", favorites_only: bool = False,
    available_only: bool = True, show_children: bool = False,
) -> list[dict]:
    terms = list(dict.fromkeys(query.lower().split()))
    rooted = {skill.get("familyId") for skill in skills if skill.get("familyRoot")} - {None, ""}
    hide_children = not (show_children or terms or favorites_only)
    matches = []
    for skill in skills:
        status = skill.get("status", "testing")
        if (status_filter and status != status_filter) or (not status_filter and status == "retired"):
            continue
        if (available_only and not skill.get("available")) or (favorites_only and not skill.get("favorite")):
            continue
        if category and skill.get("category") != category:
            continue
        if hide_children and skill.get("familyId") in rooted and not skill.get("familyRoot"):
            continue
        if terms:
            haystack = skill_search_text(skill)
            if not all(term in haystack for term in terms):
                continue
        matches.append(skill)

    if terms:
        return sorted(matches, key=lambda skill: (-_search_score(skill, terms), _search_title(skill)))
    return sorted(matches, key=lambda skill: (
        not skill.get("favorite"), not skill.get("familyRoot"),
        STATUSES.index(skill["status"]) if skill.get("status") in STATUSES else 0,
        _search_title(skill),
    ))


def _search_title(skill: dict) -> str:
    return skill.get("title") or skill["id"]


def _search_score(skill: dict, terms: list[str]) -> int:
    title = _search_title(skill).lower()
    skill_id = skill["id"].lower()
    keywords = _searchable(skill.get("keywords"))
    category = CATEGORY_LABELS.get(skill.get("category"), "").lower()
    description = _searchable([skill.get("description"), skill.get("whenToUse")])
    score = 30 if skill.get("familyRoot") else 0
    score += (4 if skill.get("favorite") else 0) + (3 if skill.get("status") == "keep" else 0)
    for term in terms:
        if title == term:
            score += 100
        elif title.startswith(term):
            score += 60
        elif term in title:
            score += 40
        score += 15 * (term in skill_id) + 12 * (term in keywords)
        score += 8 * (term in category) + 4 * (term in description)
    return score


def reference_list(skill_path: str, limit: int = 40) -> list[str]:
    if not skill_path or limit <= 0:
        return []

    def walk(directory, prefix=""):
        try:
            with os.scandir(directory) as entries:
                files = [
                    (entry.name, entry.is_dir(follow_symlinks=False), entry.path)
                    for entry in entries if not entry.name.startswith(".") and not entry.is_symlink()
                ]
        except OSError:
            return
        for name, is_dir, path in sorted(files, key=lambda item: item[0] + ("/" if item[1] else "")):
            relative = prefix + name
            if is_dir:
                if not getattr(os.path, "isjunction", lambda _: False)(path):
                    yield from walk(path, relative + "/")
            elif name.lower() != "skill.md" and Path(name).suffix.lower() in _REFERENCE_EXTENSIONS:
                yield relative

    return list(islice(walk(Path(skill_path).parent), min(limit, 40)))


def _primary_first(skills: list[dict], primary_id: str) -> list[dict]:
    return sorted(skills, key=lambda skill: skill["id"] != primary_id)


def _role(roles: dict[str, str], skill_id: str, default: str) -> str:
    return roles.get(skill_id, "")[:1000] or default


def _absolute_path(skill: dict) -> str:
    return os.path.abspath(skill["path"]) if skill.get("path") else "（路径缺失）"


def build_portable_prompt(
    skills: list[dict], primary_id: str, roles: dict[str, str], brief: str,
) -> str:
    lines = [
        "请按下面给出的技能定义执行任务。这些技能存放在本机磁盘上，先读取文件，再按其中规则执行；不要凭印象改写技能内容。",
        "",
    ]
    for index, skill in enumerate(_primary_first(skills, primary_id), start=1):
        is_primary = skill["id"] == primary_id
        label = "主技能" if is_primary else "辅助技能"
        default = "负责整体方案、最终交付格式和整合结果" if is_primary else "仅补充自己擅长的部分，不接管完整流程"
        lines.extend([
            f"{index}. 【{label}】{skill['title']}（{skill['id']}）",
            f"   职责：{_role(roles, skill['id'], default)}",
            f"   技能入口：{_absolute_path(skill)}",
        ])
        refs = reference_list(skill.get("path"))
        if refs:
            lines.extend([f"   参考文件目录：{Path(_absolute_path(skill)).parent}",
                          f"   参考文件：{', '.join(refs)}"])
        lines.append("")
    lines.extend([
        "读取要求：先完整读取每个“技能入口”文件；其中引用到的 references 文件按需读取，不要跳过规则部分。",
        "", "我的需求：", brief[:6000], "",
        "执行要求：只使用上面列出的技能，缺少素材时先说明，不要编造。",
    ])
    return "\n".join(lines)


def build_dsh_prompt(
    skills: list[dict], primary_id: str, roles: dict[str, str], brief: str,
) -> tuple[str, list[str]]:
    ordered = _primary_first(skills, primary_id)
    if not ordered:
        return "", []
    slash_lines, path_lines = [], []
    for skill in ordered:
        skill_id = skill["id"]
        if _SLASH_ID.fullmatch(skill_id) and skill.get("userInvocable") is not False:
            slash_lines.append(f"/{skill_id}")
        else:
            path_lines.append(f"请完整读取技能入口 {_absolute_path(skill)}，并按需读取其参考文档。")

    primary, *helpers = ordered
    brief = brief[:6000]
    task = f"我的需求：\n{brief}"
    load_paths = "\n".join(path_lines)
    if not helpers:
        body = [
            load_paths, task,
            f"本次主要使用「{primary['title']}」。按我明确要求的交付方式完成；需要素材时说明缺少什么，不编造参考内容。",
        ]
    else:
        duty = _role(roles, primary["id"], "负责整体方案、最终交付格式和整合结果。")
        assignments = ["辅助技能（按以下顺序提供补充）："]
        for index, skill in enumerate(helpers, start=1):
            helper_duty = _role(roles, skill["id"], "仅就本技能擅长的部分补充主任务，不另行接管完整流程。")
            assignments.append(f"{index}. {skill['title']}（{skill['id']}）\n   职责：{helper_duty}")
        body = [
            "组合使用技能 · 一份整合结果",
            task,
            f"主技能：{primary['title']}（{primary['id']}）\n职责：{duty}",
            "\n".join(assignments),
            load_paths,
            "执行方式：先明确任务和所需素材，再按上述辅助顺序吸收相关方法，最后由主技能整合为一份结果。"
            "辅助技能只承担列明的职责，不重复启动各自的整套流程。这是同一对话中的协作说明。",
            "用户本次任务和交付要求优先，主技能负责统一输出格式。方法冲突时说明取舍；"
            "存在影响目标的实质矛盾或缺少素材时先指出，不编造已加载或已执行的结果。"
            "只要求文本时不自动生图、提交网站或使用付费生成；需要外部操作时仍以用户已明确要求的范围为准，"
            "辅助技能的默认步骤不扩大范围。",
            "最终简要注明实际采用的技能及分工。组合整体评价不能直接视为某一个技能的独立质量。",
        ]
    warnings = ["包含资源包或仅路径技能。若 DSH 手动模式拦截，请在 DSH 右栏选择或允许文件读取。"] if path_lines else []
    return "\n\n".join(filter(None, ["\n".join(slash_lines), *body])), warnings


def build_dispatch_prompt(
    agent_mode: str, skills: list[dict], primary_id: str, roles: dict[str, str], brief: str,
) -> tuple[str, list[str]]:
    if agent_mode == "dsh_slash":
        return build_dsh_prompt(skills, primary_id, roles, brief)
    return build_portable_prompt(skills, primary_id, roles, brief), []
