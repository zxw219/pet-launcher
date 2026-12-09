"""The form, displayed text and generation basis for an independently saved draft."""

from dataclasses import dataclass, field

from core.skill_logic import DRAFT_MODE_LABELS, dsh_commands

USAGE_MODES = ("single", "combination")


def require_member_ids(value):
    if (not isinstance(value, list) or not all(isinstance(item, str) and item for item in value)
            or len(set(value)) != len(value)):
        raise ValueError("技能成员必须是互不重复的 ID 列表")
    return value


def require_roles(value, member_ids):
    if not isinstance(value, dict) or any(key not in member_ids or not isinstance(role, str) or len(role) > 1000
                                          for key, role in value.items()):
        raise ValueError("技能职责必须与成员对应，每项不超过 1000 字")
    return value


def require_paths(value, basis):
    if (not basis or not isinstance(value, dict) or set(value) != set(basis["members_order"])
            or any(not isinstance(path, str) for path in value.values())):
        raise ValueError("草稿的入口路径必须与成员对应")
    return value


def validate_basis(value):
    if not isinstance(value, dict):
        raise ValueError("草稿依据必须为对象")
    ids = require_member_ids(value.get("members_order"))
    if value.get("primary_id") != (ids[0] if ids else ""):
        raise ValueError("主技能必须是第一个成员")
    require_roles(value.get("roles"), ids)
    if not isinstance(value.get("task"), str) or not isinstance(value.get("target_id"), str):
        raise ValueError("草稿任务和目标必须为文本")
    if value.get("effective_mode") not in tuple(DRAFT_MODE_LABELS):
        raise ValueError("草稿格式无效")
    return value


def draft_basis(task, members, roles, mode, target):
    return {"task": task, "members_order": list(members), "primary_id": members[0] if members else "",
            "roles": {key: roles[key] for key in members if roles.get(key)},
            "effective_mode": mode, "target_id": target}


def dsh_envelope_matches(text, skills, primary_id):
    leading = []
    for line in text.splitlines():
        if not line.startswith("/"):
            break
        leading.append(line)
    if text.lstrip().startswith("/") and not leading:
        return False
    return leading == dsh_commands(skills, primary_id)


@dataclass
class Draft:
    form: dict | None = None
    basis: dict | None = None
    manual_text: str | None = None
    generated: str = ""
    format_override: str = ""
    replacement: dict | None = None
    member_paths: dict | None = None
    warnings: list = field(default_factory=list)
    form_paths: dict | None = None

    @property
    def text(self):
        return self.generated if self.manual_text is None else self.manual_text

    @property
    def conflicted(self):
        return self.replacement is not None or (self.manual_text is not None and (
            self.form != self.basis or self.form_paths != self.member_paths))

    def set_form(self, basis, paths, build):
        self.form = basis
        self.form_paths = paths
        if self.replacement and self.replacement["basis"] != self.form:
            self.replacement = None
        if self.manual_text is None:
            self.regenerate(build)
        elif self.member_paths is None and self.basis == self.form:
            self.member_paths = paths

    def regenerate(self, build, *, restore=False):
        self.basis = self.form
        self.member_paths = self.form_paths
        self.generated, self.warnings = build(self.form)
        self.manual_text = self.replacement["text"] if restore and self.replacement else None
        if self.manual_text is not None and self.replacement.get("paths") is not None:
            self.member_paths = self.replacement["paths"]
        self.replacement = None

    def keep_manual(self):
        self.basis = self.form
        self.member_paths = self.form_paths
        self.replacement = None

    def edit(self, text):
        if self.basis is None:
            self.basis = self.form
            self.member_paths = self.form_paths
        self.manual_text = text

    @classmethod
    def read(cls, record):
        if not isinstance(record, dict):
            raise ValueError("独立草稿必须为对象")
        for key in ("form", "basis"):
            if record.get(key) is not None:
                validate_basis(record[key])
        if record.get("manual_text") is not None and (
            not isinstance(record["manual_text"], str) or record.get("basis") is None
        ):
            raise ValueError("手改草稿必须附带生成依据")
        if not isinstance(record.get("generated", ""), str):
            raise ValueError("生成草稿必须为文本")
        if record.get("format_override", "") not in ("", *DRAFT_MODE_LABELS):
            raise ValueError("草稿格式覆盖无效")
        if record.get("member_paths") is not None:
            require_paths(record["member_paths"], record.get("basis"))
        replacement = record.get("replacement")
        if replacement is not None:
            if (not isinstance(replacement, dict) or "text" not in replacement or
                    (replacement["text"] is not None and not isinstance(replacement["text"], str))):
                raise ValueError("待确认历史原稿无效")
            validate_basis(replacement.get("basis"))
            if replacement.get("paths") is not None:
                require_paths(replacement["paths"], replacement["basis"])
        return cls(**{key: record[key] for key in cls.__dataclass_fields__ if key in record and key not in ("warnings", "form_paths")})

    def record(self):
        return {key: getattr(self, key) for key in self.__dataclass_fields__ if key not in ("warnings", "form_paths")}
