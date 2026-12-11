"""技能选择、试用和评价的本地状态，以及 DSH JSON 互通。"""

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from uuid import uuid4

from core.drafts import Draft, USAGE_MODES, require_member_ids, require_paths, require_roles, validate_basis
from core.intake import next_inventory
from core.settings import decode_json, load_checked, write_json
from core.skill_logic import DRAFT_MODE_LABELS, STATUSES

MAX_TRIALS = 500
DELIVERY_STATES = {"copied", "focused", "launch_accepted", "denied", "timeout", "cancelled", "unknown"}


def _local_defaults():
    return {"schemaVersion": 2, "exportedAt": "", "choices": {}, "trials": [], "reviews": [],
            "presets": [], "drafts": {}, "activeMode": "single", "known_baseline": None,
            "intake_pending": {}, "workbenchSize": None}


def _validate_preset(preset):
    if (not isinstance(preset, dict) or not isinstance(preset.get("id"), str) or not preset["id"]
            or not isinstance(preset.get("name"), str) or not 1 <= len(preset["name"].strip()) <= 80):
        raise ValueError("套装必须包含有效 ID 和 1–80 字名称")
    members = require_member_ids(preset.get("members"))
    if len(members) < 2 or members[0] != preset.get("primaryId"):
        raise ValueError("套装必须包含主技能及至少一个助手")
    require_roles(preset.get("roles"), members)
    if preset.get("preferredMode") not in ("", *DRAFT_MODE_LABELS):
        raise ValueError("套装格式无效")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _time_key(value: str) -> datetime:
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)


def _validate_choice(status, favorite):
    if status is not None and status not in STATUSES:
        raise ValueError("无效的技能状态。")
    if favorite is not None and not isinstance(favorite, bool):
        raise ValueError("收藏状态必须为布尔值。")


def _validate_rating(rating):
    if type(rating) is not int or not 1 <= rating <= 5:
        raise ValueError("评分必须为 1 至 5 的整数。")


def _state_records(value, label):
    if isinstance(value, dict):
        entries = value.items()
    elif isinstance(value, list):
        entries = (("", record) for record in value)
    else:
        raise ValueError(f"{label}必须是数组或按 ID 索引的对象。")
    records = {}
    for key, record in entries:
        if not isinstance(record, dict):
            raise ValueError(f"{label}中包含无效记录。")
        record = dict(record)
        record.setdefault("id", key)
        if not all(isinstance(record.get(field), str) and record[field] for field in ("id", "skillId", "time")):
            raise ValueError(f"{label}记录缺少 ID、技能 ID 或时间。")
        records.setdefault(record["id"], record)
    return list(records.values())


def _parse_state(payload, *, local=False):
    versions = (1, 2) if local else (1,)
    if (not isinstance(payload, dict) or type(payload.get("schemaVersion")) is not int
            or payload["schemaVersion"] not in versions):
        raise ValueError("桌宠备份版本无效。" if local else "需要 schemaVersion 为 1 的 DSH 状态 JSON。")
    choices = payload.get("choices", {})
    if not isinstance(choices, dict):
        raise ValueError("技能选择必须是按 ID 索引的对象。")
    if not isinstance(payload.get("exportedAt", ""), str):
        raise ValueError("导出时间必须是文本。")
    for skill_id, choice in choices.items():
        if not skill_id or not isinstance(choice, dict) or not isinstance(choice.get("updatedAt"), str):
            raise ValueError("技能选择缺少更新时间。")
        _validate_choice(choice.get("status"), choice.get("favorite"))
        if choice.get("status") is None or choice.get("favorite") is None:
            raise ValueError("技能选择缺少状态或收藏字段。")

    trials = _state_records(payload.get("trials", []), "使用记录")
    for trial in trials:
        for field in ("skillTitle", "brief", "model", "prompt", "sessionId", "primaryId"):
            if field in trial and not isinstance(trial[field], str):
                raise ValueError(f"使用记录的 {field} 字段必须是文本。")
        if trial.get("kind") not in (None, "single", "combination"):
            raise ValueError("使用记录的模式无效。")
        if "members" in trial and (
            not isinstance(trial["members"], list) or any(
                not isinstance(member, dict)
                or not isinstance(member.get("skillId"), str)
                or any(field in member and not isinstance(member[field], str) for field in ("title", "role"))
                or ("isPrimary" in member and type(member["isPrimary"]) is not bool)
                for member in trial["members"]
            )
        ):
            raise ValueError("使用记录的成员无效。")

    reviews = _state_records(payload.get("reviews", []), "评价")
    for review in reviews:
        _validate_rating(review.get("rating"))
        if any(field in review and review[field] is not None and not isinstance(review[field], str)
               for field in ("trialId", "note")):
            raise ValueError("评价的记录 ID 和备注必须是文本。")
        if review.get("trialKind") not in (None, "single", "combination"):
            raise ValueError("评价的记录类型无效。")

    base = {"exportedAt": payload.get("exportedAt", ""), "choices": choices, "trials": trials, "reviews": reviews}
    if not local:
        return base
    state = {**_local_defaults(), **base}
    if payload["schemaVersion"] == 1:
        return state
    for trial in trials:
        if trial.get("deliveryStatus", "unknown") not in tuple(DELIVERY_STATES):
            raise ValueError("投递状态无效")
        if trial.get("copyStatus", "unknown") not in ("unknown", "copied", "failed"):
            raise ValueError("复制状态无效")
        if trial.get("draftContext") is not None:
            validate_basis(trial["draftContext"])
        if trial.get("draftPaths") is not None:
            require_paths(trial["draftPaths"], trial.get("draftContext"))
    for key in ("presets", "drafts", "activeMode", "known_baseline", "intake_pending", "workbenchSize"):
        if key in payload:
            state[key] = payload[key]

    presets = state["presets"]
    if not isinstance(presets, list):
        raise ValueError("技能套装必须为数组")
    for preset in presets:
        _validate_preset(preset)
    if len({row["id"] for row in presets}) != len(presets):
        raise ValueError("套装 ID 重复")
    drafts = state["drafts"]
    if not isinstance(drafts, dict) or set(drafts) - set(USAGE_MODES) or state["activeMode"] not in USAGE_MODES:
        raise ValueError("单用与组合草稿格式无效")
    for mode, draft in drafts.items():
        record = Draft.read(draft)
        forms = (record.basis, record.form, record.replacement["basis"] if record.replacement else None)
        if mode == "single" and any(basis and len(basis["members_order"]) > 1 for basis in forms):
            raise ValueError("单用草稿应只包含一个技能")
    inventory = state["known_baseline"]
    if inventory is not None and (not isinstance(inventory, list) or any(
        not isinstance(row, list) or len(row) != 3 or not all(isinstance(item, str) and item for item in row)
        for row in inventory
    )):
        raise ValueError("技能扫描基线无效")
    pending = state["intake_pending"]
    if not isinstance(pending, dict) or any(not key or reason not in ("新增", "迁移", "改名")
                                            for key, reason in pending.items()):
        raise ValueError("待整理技能队列无效")
    size = state["workbenchSize"]
    if size is not None and (not isinstance(size, list) or len(size) != 2 or
                             any(type(value) is not int or not 1 <= value <= 32767 for value in size)):
        raise ValueError("技能工作台尺寸无效")
    return state


def _retain_history(state):
    by_time = sorted(state["trials"], key=lambda trial: _time_key(trial["time"]), reverse=True)
    expired_combinations = {trial["id"] for trial in by_time[MAX_TRIALS:] if trial.get("kind") == "combination"}
    return {
        **state,
        "trials": by_time[:MAX_TRIALS],
        # 组合从历史列表移除后，原评价仍须与单用评分隔离。
        "reviews": [
            {**review, "trialKind": "combination"} if review.get("trialId") in expired_combinations else review
            for review in state["reviews"]
        ],
    }


def _ratings(state):
    combinations = {trial["id"] for trial in state["trials"] if trial.get("kind") == "combination"}
    counts, totals = defaultdict(int), defaultdict(int)
    for review in state["reviews"]:
        if review.get("trialId") not in combinations and review.get("trialKind") != "combination":
            skill_id = review["skillId"]
            counts[skill_id] += 1
            totals[skill_id] += review["rating"]
    return {key: (count, ((20 * totals[key] + count) // (2 * count)) / 10)
            for key, count in counts.items()}


def _dsh_trial(trial):
    projected = {key: trial.get(key, "") for key in (
        "id", "skillId", "skillTitle", "brief", "model", "prompt", "time", "sessionId",
    )}
    if trial.get("kind") == "combination":
        primary = trial.get("primaryId") or trial["skillId"]
        members = {row["skillId"]: row for row in trial.get("members", []) if row["skillId"]}
        members.setdefault(primary, {"skillId": primary, "title": trial.get("skillTitle") or primary})
        projected.update(kind="combination", primaryId=primary, members=[
            {"skillId": key, "title": members[key].get("title") or key, "role": members[key].get("role", ""),
             "isPrimary": key == primary} for key in (primary, *(key for key in members if key != primary))
        ])
    return projected


def _dsh_review(review):
    projected = {key: review[key] for key in ("id", "skillId", "rating", "time")}
    projected["note"] = review.get("note") or ""
    if review.get("trialId"):
        projected["trialId"] = review["trialId"]
    return projected


@dataclass(frozen=True)
class CatalogState:
    choices: dict
    ratings: dict

    def skill_rating_summary(self, skill_id):
        return self.ratings.get(skill_id, (0, None))


class SkillStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = RLock()
        version = None

        def parse(text):
            nonlocal version
            payload = decode_json(text)
            result = _retain_history(_parse_state(payload, local=True))
            version = payload["schemaVersion"]
            return result

        loaded = load_checked(self.path, parse, _local_defaults())
        self._state = loaded.value
        self._ratings = _ratings(self._state)
        self.warning = loaded.warning
        self._writable = loaded.writable
        if version == 1:
            try:
                self.save()
            except (OSError, ValueError, RuntimeError) as exc:
                self.warning = f"暂未写回 V2 状态，原 V1 仍在磁盘：{exc}"

    @property
    def choices(self) -> dict:
        return self._state["choices"]

    @property
    def trials(self) -> list[dict]:
        return self._state["trials"]

    @property
    def reviews(self) -> list[dict]:
        return self._state["reviews"]

    @property
    def presets(self):
        return self._state["presets"]

    @property
    def drafts(self):
        return self._state["drafts"]

    @property
    def active_mode(self):
        return self._state["activeMode"]

    @property
    def workbench_size(self):
        return self._state["workbenchSize"]

    @property
    def intake_pending(self):
        return self._state["intake_pending"]

    def _commit(self, **changes):
        if not self._writable:
            raise OSError(self.warning)
        state = {**self._state, **changes, "exportedAt": _now()}
        write_json(self.path, state)
        self._state = state
        if "reviews" in changes or "trials" in changes:
            self._ratings = _ratings(state)
        self.warning = ""

    def save(self):
        with self._lock:
            self._commit()

    def save_workbench(self, drafts, active_mode, size):
        changes = {"drafts": drafts, "activeMode": active_mode, "workbenchSize": size}
        with self._lock:
            if any(self._state[key] != value for key, value in changes.items()):
                self._commit(**changes)

    def save_preset(self, name, members, roles, preferred_mode):
        preset = {"id": str(uuid4()), "name": name.strip(), "members": list(members), "primaryId": members[0],
                  "roles": {key: roles[key] for key in members if roles.get(key)}, "preferredMode": preferred_mode}
        _validate_preset(preset)
        with self._lock:
            self._commit(presets=[*self.presets, preset])
        return preset

    def register_inventory(self, snapshot, *, retained_ids=()):
        if not snapshot.complete:
            return
        inventory = [list(row) for row in snapshot.inventory]
        with self._lock:
            previous = self._state["known_baseline"]
            if previous and retained_ids:
                present = {row[2] for row in inventory}
                inventory.extend(row for row in previous if row[2] in retained_ids and row[2] not in present)
                inventory.sort()
            pending = next_inventory(previous, self.intake_pending, inventory)
            # An external editor may index a skill after this instance queued it.
            # Movement and renaming are separate review reasons.
            pending = {key: reason for key, reason in pending.items()
                       if reason != "新增" or key not in snapshot.indexed_entries}
            if previous != inventory or pending != self.intake_pending:
                self._commit(known_baseline=inventory, intake_pending=pending)

    def finish_intake(self, ids):
        with self._lock:
            pending = {key: reason for key, reason in self.intake_pending.items() if key not in ids}
            if pending != self.intake_pending:
                self._commit(intake_pending=pending)

    def _with_choice(self, skill_id, status, favorite):
        _validate_choice(status, favorite)
        old = self.choices.get(skill_id, {})
        choice = {
            "status": status if status is not None else old.get("status", "testing"),
            "favorite": favorite if favorite is not None else old.get("favorite", False),
            "updatedAt": _now(),
        }
        return {**self.choices, skill_id: choice}

    def set_choice(self, skill_id, status=None, favorite=None):
        with self._lock:
            self._commit(choices=self._with_choice(skill_id, status, favorite))

    def add_trial(self, skill_id, skill_title, brief, target_agent_id, prompt, *,
                  kind=None, primary_id=None, members=None, copy_status="unknown",
                  delivery_status="unknown", draft_context=None, draft_paths=None) -> dict:
        if delivery_status not in DELIVERY_STATES or copy_status not in ("unknown", "copied", "failed"):
            raise ValueError("投递或复制状态无效")
        trial = {
            "id": str(uuid4()), "skillId": skill_id, "skillTitle": skill_title,
            "brief": brief[:6000], "model": target_agent_id, "prompt": prompt,
            "time": _now(), "sessionId": "pet-launcher",
            "copyStatus": copy_status, "deliveryStatus": delivery_status,
        }
        if draft_context is not None:
            trial["draftContext"] = validate_basis(draft_context)
        if draft_paths is not None:
            trial["draftPaths"] = require_paths(draft_paths, draft_context)
        if kind == "combination":
            trial.update(kind=kind, primaryId=primary_id or skill_id, members=members or [])
        elif kind not in (None, "single"):
            raise ValueError("使用记录的模式无效。")
        with self._lock:
            retained = _retain_history({**self._state, "trials": [trial, *self.trials]})
            self._commit(trials=retained["trials"], reviews=retained["reviews"])
        return trial

    def update_delivery(self, trial_id, status):
        if status not in DELIVERY_STATES:
            raise ValueError("投递状态无效")
        with self._lock:
            trials = [{**trial, "deliveryStatus": status} if trial["id"] == trial_id else trial for trial in self.trials]
            if trials != self.trials:
                self._commit(trials=trials)

    def remove_trial(self, trial_id):
        with self._lock:
            trial = next((item for item in self.trials if item["id"] == trial_id), None)
            if trial is None:
                return
            reviews = self.reviews
            if trial.get("kind") == "combination":
                reviews = [{**row, "trialKind": "combination"} if row.get("trialId") == trial_id else row for row in reviews]
            self._commit(trials=[item for item in self.trials if item["id"] != trial_id], reviews=reviews)

    def add_review(self, skill_id, rating, note="", trial_id=None, status=None, favorite=None, review_id=None) -> dict:
        _validate_rating(rating)
        with self._lock:
            trial = next((trial for trial in self.trials if trial["id"] == trial_id), None)
            if trial_id and (trial is None or trial["skillId"] != skill_id):
                raise ValueError("评价与使用记录中的技能不匹配。")
            change_choice = status is not None or favorite is not None
            if trial and trial.get("kind") == "combination" and change_choice:
                raise ValueError("组合评价只能评价整体。请从技能卡片调整单项状态与收藏。")
            review = {
                "id": str(uuid4()), "skillId": skill_id, "rating": rating,
                "note": note[:2000], "time": _now(),
            }
            if trial_id:
                review["trialId"] = trial_id
                if trial.get("kind") == "combination":
                    review["trialKind"] = "combination"
            reviews = [*self.reviews, review]
            if review_id is not None:
                existing = next((item for item in self.reviews if item["id"] == review_id), None)
                if not existing or existing.get("trialId") != trial_id or existing["skillId"] != skill_id:
                    raise ValueError("找不到对应评价")
                review["id"] = review_id
                reviews = [review if item["id"] == review_id else item for item in self.reviews]
            choices = self._with_choice(skill_id, status, favorite) if change_choice else self.choices
            self._commit(choices=choices, reviews=reviews)
        return review

    def skill_rating_summary(self, skill_id) -> tuple[int, float | None]:
        with self._lock:
            return self._ratings.get(skill_id, (0, None))

    def catalog_state(self):
        with self._lock:
            return CatalogState({key: dict(choice) for key, choice in self.choices.items()},
                                dict(self._ratings))

    def export_json(self) -> str:
        with self._lock:
            combinations = {trial["id"] for trial in self.trials if trial.get("kind") == "combination"}
            return json.dumps({
                "schemaVersion": 1, "exportedAt": _now(),
                "choices": {key: {field: row[field] for field in ("status", "favorite", "updatedAt")}
                            for key, row in self.choices.items()},
                "trials": {trial["id"]: _dsh_trial(trial) for trial in self.trials},
                "reviews": {row["id"]: _dsh_review(row) for row in self.reviews
                            if row.get("trialKind") != "combination" or row.get("trialId") in combinations},
            }, ensure_ascii=False, indent=2)

    def export_backup(self, *, workbench=None):
        with self._lock:
            return json.dumps({**self._state, **(workbench or {}), "exportedAt": _now()}, ensure_ascii=False, indent=2)

    def restore_backup(self, raw_text):
        state = _retain_history(_parse_state(decode_json(raw_text), local=True))
        with self._lock:
            self._commit(**state)

    def import_dsh_json(self, raw_text: str) -> dict:
        incoming = _parse_state(decode_json(raw_text))
        with self._lock:
            stats = {"choices_added": 0, "choices_updated": 0, "trials_added": 0, "reviews_added": 0}
            choices = self.choices.copy()
            for skill_id, choice in incoming["choices"].items():
                old = choices.get(skill_id)
                if old is None:
                    stats["choices_added"] += 1
                elif _time_key(choice["updatedAt"]) > _time_key(old["updatedAt"]):
                    stats["choices_updated"] += 1
                else:
                    continue
                choices[skill_id] = choice

            state = {**self._state, "choices": choices}
            for table in ("trials", "reviews"):
                by_id = {record["id"]: record for record in self._state[table]}
                count = len(by_id)
                for record in incoming[table]:
                    if table == "trials":
                        record = _dsh_trial(record)
                    by_id.setdefault(record["id"], record)
                state[table] = list(by_id.values())
                stats[table + "_added"] = len(by_id) - count
            self._commit(**_retain_history(state))
        return stats
