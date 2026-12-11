"""Read-only search fields prepared with the catalogue, and task recommendation."""

import re
import unicodedata
from collections import Counter
from functools import lru_cache

_HAN = re.compile(r"[\u3400-\u9fff]+")
_WORD = re.compile(r"[a-z0-9]+(?:[+#]+)?")
_TOKENS = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+(?:[+#]+)?")
_STOP = frozenset("""
    and are can find for from get have how into make my need of on our please show some that the this to use want what with
    一个 一下 一份 一些 上面 下列 主要 任务 使用 内容 出来 分析 制作 功能 可以 可能 完成 帮忙 帮我 怎么 想要 我想 我需要
    提供 推荐 支持 是否 根据 用于 生成 版本 相关 给我 而且 能够 过程 进行 适合 需要 完整 说明 操作 告诉 做一 做个 我的
    它的 这些 这个 这里 对于 用来 还是 两个 每个 以及 其中 的用 的方 的一 有哪些 帮我把 我想要 我需要 请帮我 的方法
    如何 为什么 问题 定位 这份 完成后 画面中
""".split())
_JOINS = re.compile(r"[的了和把与及给在中对用其可需请我想做从将](?=[\u3400-\u9fff])")
_CONCEPTS = (
    ("视频提示词", "video prompt", "video prompting"),
    ("视频", "video"), ("图像", "图片", "image"),
    ("图片提示词", "图像提示词", "生图提示词", "image prompt"),
    ("分镜", "storyboard"), ("调色", "color grading", "colour grading"),
    ("浏览器自动化", "browser automation", "playwright"),
    ("几何节点", "geometry nodes"), ("镜头", "camera"),
    ("配音", "voiceover", "voice over"), ("访谈", "interview"),
    ("表格", "spreadsheet", "excel", "xlsx"), ("幻灯片", "slides", "pptx"),
    ("中式美学", "国风", "chinese aesthetic"), ("人物一致性", "角色连续性", "character continuity"),
    ("轮廓光", "逆光", "背光", "后场打光", "back lighting", "backlight", "rim light"),
    ("越轴", "轴线", "180度法则", "180 度法则", "180 degree rule"),
    ("匹配颜色", "匹配色彩", "色彩匹配", "镜头匹配", "shot matching"),
    ("示波器", "矢量示波器", "vectorscope", "waveform monitor"), ("肤色", "skin tone", "skin tones"),
)


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def words(value):
    if isinstance(value, str):
        return (value,) if value.strip() else ()
    if isinstance(value, (list, tuple)):
        return tuple(item for item in value if isinstance(item, str) and item.strip())
    return ()


@lru_cache(maxsize=8192)
def pinyin_terms(value):
    if not _HAN.search(value):
        return ()
    from pypinyin import lazy_pinyin

    # Keep mixed titles searchable both as a whole and by their Chinese words.
    parts = _TOKENS.findall(normalized(value))
    full, initials, terms = [], [], []
    for part in parts:
        if _HAN.fullmatch(part):
            syllables = lazy_pinyin(part, errors="ignore")
            if not syllables:
                continue
            full.append("".join(syllables))
            initials.append("".join(syllable[0] for syllable in syllables))
            terms.extend((*syllables, full[-1], initials[-1]))
        else:
            full.append(part)
            initials.append(part)
    return tuple(dict.fromkeys((*terms, "".join(full), "".join(initials)))) if full else ()


def _fields(values):
    return tuple(dict.fromkeys(normalized(word) for value in values
                               for word in words(tuple(value.values()) if isinstance(value, dict) else value)))


CATEGORY_ALIASES = {"knowledge": ("影视知识",)}


def prepare_search(skill, category_labels, *, phonetics=True):
    titles = _fields((skill.get("title"), skill.get("originalTitle")))
    aliases = _fields(words(skill.get("aliases")))
    keywords = _fields((*words(skill.get("keywords")), skill.get("variant"), skill.get("subtopic")))
    category = category_labels.get(skill.get("category"), "")

    def family_fields(*keys):
        return tuple(skill.get(key) for key in keys) if skill.get("familyRoot") else ()

    descriptions = _fields(tuple(skill.get(key) for key in (
        "description", "whenToUse", "originalDescription", "originalWhenToUse",
    )) + family_fields("familyDescription") + (category,))
    skill_id = normalized(skill["id"])
    higher_fields = _fields((skill_id, *aliases, *titles, *family_fields("familyTitle")))
    return {
        "exact": (skill_id, aliases, titles),
        "direct": "\n".join((*higher_fields, *_fields((skill.get("familyTitle"),)), *keywords, *descriptions, normalized(category),
                             *CATEGORY_ALIASES.get(skill.get("category"), ()),
                             normalized(skill.get("category") or ""), *_fields(words(skill.get("platforms"))))),
        "pinyin": tuple(dict.fromkeys(p for value in (*titles, *aliases, *keywords) for p in pinyin_terms(value)))
        if phonetics else (),
        # Within a layer, score the strongest field only. These fields use English word boundaries.
        "layers": tuple(tuple((value, " " + " ".join(_WORD.findall(value)) + " ") for value in layer)
                        for layer in (higher_fields, keywords, descriptions)),
    }


def search_rank(index, query, terms):
    skill_id, aliases, titles = index["exact"]
    if query == skill_id or query in aliases or query in titles:
        return 1000 + 100 * (query == skill_id) + 50 * (query in aliases)
    if any(not (term in index["direct"] or _matches_pinyin(term, index["pinyin"])) for term in terms):
        return 0
    return sum(85 if term in titles else 60 if any(title.startswith(term) for title in titles)
               else 40 if any(term in value for value in (skill_id, *aliases, *titles))
               else 22 if term in index["pinyin"] else 10 for term in terms)


def _matches_pinyin(term, phonetics):
    return len(term) >= 2 and term.isascii() and term.isalpha() and any(term in value for value in phonetics)


def _query_terms(query):
    terms = set()
    for run in _HAN.findall(query):
        for chunk in (run, *_JOINS.split(run)):
            for size in range(2, min(6, len(chunk)) + 1):
                terms.update(chunk[start:start + size] for start in range(len(chunk) - size + 1))
    for run in re.findall(r"[a-z0-9+#]+(?:[\s._/-]+[a-z0-9+#]+)*", query):
        tokens = _WORD.findall(run)
        for size in range(1, min(3, len(tokens)) + 1):
            terms.update(" ".join(tokens[start:start + size]) for start in range(len(tokens) - size + 1)
                         if all(token not in _STOP for token in tokens[start:start + size]))
    return {term for term in terms - _STOP if len(term) >= 2 and not term.isdecimal()}


def _contains(field, term):
    return term in field[0] if _HAN.search(term) else f" {term} " in field[1]


def _best_terms(field, terms):
    return {term for term in terms if _contains(field, term)}


def task_recommendations(skills, brief, category_labels):
    query = normalized(brief[:1000]).strip("。！？!?")
    candidates = [(skill, skill.get("_search") or prepare_search(skill, category_labels, phonetics=False))
                  for skill in skills if skill.get("available") and skill.get("status") != "retired"]
    exact = []
    for skill, index in candidates:
        skill_id, aliases, titles = index["exact"]
        if query and (query == skill_id or query in aliases or query in titles):
            priority = 0 if query == skill_id else 1 if query in aliases else 2
            exact.append((priority, skill["id"], {**skill, "reason": "精确匹配"}))
    if exact:
        return [row[2] for row in sorted(exact)[:6]]

    terms = _query_terms(query)
    concept_terms = {term: group for group in _CONCEPTS for term in group if term in terms}
    lookups = terms | {variant for group in concept_terms.values() for variant in group}
    if not lookups:
        return []
    fields = [(skill, tuple(tuple(_best_terms(field, lookups) for field in layer) for layer in index["layers"]))
              for skill, index in candidates]
    frequency = Counter(term for _, layers in fields for term in set().union(
        *(matches for layer in layers for matches in layer)))
    useful = {term for term in terms if 0 < frequency[term] <= max(6, len(fields) * .38)} | set(concept_terms)
    if not useful:
        return []

    def evidence(matches):
        direct = matches & useful
        for term, variants in concept_terms.items():
            if term not in direct and matches.intersection(variants):
                direct.add(term)
        # Nested fragments describe the same evidence; keep the more specific phrase.
        return sorted((term for term in direct if not any(term != other and term in other for other in direct)),
                      key=lambda term: (-len(term), frequency[term], term))[:3]

    def weight(term):
        length = min(6, len(term)) if _HAN.search(term) else 2 + 2 * term.count(" ")
        rarity = 1.35 if frequency[term] <= max(2, len(fields) * .035) else 1
        return (2 + length) * rarity

    ranked = []
    for skill, layers in fields:
        explained = {}
        for layer, factor in zip(layers, (3.4, 2.4, 1.0)):
            best = max((evidence(matches) for matches in layer),
                       key=lambda group: sum(map(weight, group)), default=[])
            for term in best:
                explained[term] = max(explained.get(term, 0), factor * weight(term))
        explained = {term: merit for term, merit in explained.items() if not any(
            term != other and term in other and other_merit >= merit * .7
            for other, other_merit in explained.items())}
        strongest = sorted(explained, key=lambda term: (-explained[term], term))[:4]
        score = sum(explained[term] for term in strongest)
        if score < 9 and not (query in strongest or (len(terms) == 1 and strongest)):
            continue
        ranked.append((score + .65 * bool(skill.get("favorite")), skill["id"],
                       {**skill, "reason": "用途匹配：" + "、".join(strongest)}))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    if not ranked:
        return []
    threshold = max(5.0, ranked[0][0] * .42)
    return [skill for score, _, skill in ranked[:6] if score >= threshold]
