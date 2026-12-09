"""技能选择、试用和评价的本地状态，以及 DSH JSON 互通。"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from uuid import uuid4

from core.skill_logic import STATUSES

MAX_TRIALS = 500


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


def _parse_state(raw_text):
    payload = json.loads(raw_text.lstrip("\ufeff"))
    if not isinstance(payload, dict) or type(payload.get("schemaVersion")) is not int or payload["schemaVersion"] != 1:
        raise ValueError("需要 schemaVersion 为 1 的 DSH 状态 JSON。")
    choices = payload.get("choices", {})
    if not isinstance(choices, dict):
        raise ValueError("技能选择必须是按 ID 索引的对象。")
    for choice in choices.values():
        if not isinstance(choice, dict) or not isinstance(choice.get("updatedAt"), str):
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

    return {"schemaVersion": 1, "exportedAt": payload.get("exportedAt", ""),
            "choices": choices, "trials": trials, "reviews": reviews}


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


class SkillStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.warning = ""
        self._lock = RLock()
        self._state = {"schemaVersion": 1, "exportedAt": "", "choices": {}, "trials": [], "reviews": []}
        try:
            self._state = _retain_history(_parse_state(self.path.read_text(encoding="utf-8-sig")))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            self.warning = f"无法读取技能历史与评价：{exc}"

    @property
    def choices(self) -> dict:
        return self._state["choices"]

    @property
    def trials(self) -> list[dict]:
        return self._state["trials"]

    @property
    def reviews(self) -> list[dict]:
        return self._state["reviews"]

    def _commit(self, **changes):
        state = {**self._state, **changes, "exportedAt": _now()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_name(self.path.name + ".tmp")
        try:
            with temp_path.open("w", encoding="utf-8") as stream:
                json.dump(state, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, self.path)
        except OSError:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        self._state = state
        self.warning = ""

    def save(self):
        with self._lock:
            self._commit()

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
                  kind=None, primary_id=None, members=None) -> dict:
        trial = {
            "id": str(uuid4()), "skillId": skill_id, "skillTitle": skill_title,
            "brief": brief[:6000], "model": target_agent_id, "prompt": prompt,
            "time": _now(), "sessionId": "pet-launcher",
        }
        if kind == "combination":
            trial.update(kind=kind, primaryId=primary_id or skill_id, members=members or [])
        elif kind not in (None, "single"):
            raise ValueError("使用记录的模式无效。")
        with self._lock:
            retained = _retain_history({**self._state, "trials": [trial, *self.trials]})
            self._commit(trials=retained["trials"], reviews=retained["reviews"])
        return trial

    def add_review(self, skill_id, rating, note="", trial_id=None, status=None, favorite=None) -> dict:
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
            choices = self._with_choice(skill_id, status, favorite) if change_choice else self.choices
            self._commit(choices=choices, reviews=[*self.reviews, review])
        return review

    def skill_rating_summary(self, skill_id) -> tuple[int, float | None]:
        with self._lock:
            combos = {trial["id"] for trial in self.trials if trial.get("kind") == "combination"}
            ratings = [
                review["rating"] for review in self.reviews if review["skillId"] == skill_id
                and review.get("trialId") not in combos and review.get("trialKind") != "combination"
            ]
        count = len(ratings)
        if not count:
            return 0, None
        rounded_tenths = (20 * sum(ratings) + count) // (2 * count)
        return count, rounded_tenths / 10

    def export_json(self) -> str:
        with self._lock:
            return json.dumps({
                **self._state, "exportedAt": _now(),
                "trials": {trial["id"]: trial for trial in self.trials},
                "reviews": {review["id"]: review for review in self.reviews},
            }, ensure_ascii=False, indent=2)

    def import_dsh_json(self, raw_text: str) -> dict:
        incoming = _parse_state(raw_text)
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
                    by_id.setdefault(record["id"], record)
                state[table] = list(by_id.values())
                stats[table + "_added"] = len(by_id) - count
            self._commit(**_retain_history(state))
        return stats
