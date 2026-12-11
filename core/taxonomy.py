"""Read the shared display taxonomy without changing a skill's invocation settings."""
from core.intake import LocalizationOverlay


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _ids(value):
    return isinstance(value, list) and all(map(_text, value)) and len(value) == len(set(value))


def validate_taxonomy(value):
    if not isinstance(value, dict) or type(value.get("version")) is not int or value["version"] != 1:
        raise ValueError("不支持的分类配置版本")
    origins, skills = value.get("origins"), value.get("skills")
    if not isinstance(origins, dict) or not isinstance(skills, dict):
        raise ValueError("缺少来源或技能配置")
    for key, row in origins.items():
        if not _text(key) or not isinstance(row, dict) or not all(_text(row.get(k)) for k in ("label", "description")):
            raise ValueError(f"无效来源：{key}")
    for key, row in skills.items():
        if (not _text(key) or not isinstance(row, dict) or not _text(row.get("origin"))
                or row["origin"] not in origins or not _text(row.get("source"))
                or any(k in row and not _text(row[k]) for k in ("subtopic", "variant"))):
            raise ValueError(f"技能来源无效：{key}")
    for kind, subset in (("families", "rootIds"), ("scenes", "coreIds")):
        rows = value.get(kind)
        if not isinstance(rows, list):
            raise ValueError(f"缺少 {kind}")
        seen = set()
        for row in rows:
            if (not isinstance(row, dict) or not _text(row.get("id")) or row["id"] in seen
                    or not _text(row.get("title")) or not _ids(row.get("memberIds"))
                    or not _ids(row.get(subset)) or not set(row[subset]) <= set(row["memberIds"])
                    or (kind == "families" and not _text(row.get("relation")))):
                raise ValueError(f"{kind} 分组或成员无效")
            seen.add(row["id"])
    return value


class TaxonomyOverlay(LocalizationOverlay):
    _validate = staticmethod(validate_taxonomy)
