"""软件索引与模糊搜索。

索引来源：开始菜单快捷方式 → 注册表 App Paths → PATH 下的 exe。
查询支持：完全匹配、前缀、子串、单词首字母缩写（wb → WorkBuddy）。
"""

import os
import winreg

from core.matching import normalized, pinyin_terms

START_MENU_DIRS = [
    os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                 r"Microsoft\Windows\Start Menu\Programs"),
    os.path.join(os.environ.get("APPDATA", ""),
                 r"Microsoft\Windows\Start Menu\Programs"),
]

APP_PATHS_KEYS = [
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
]

SKIP_PREFIX = ("uninstall", "卸载", "readme", "帮助", "help", "文档", "website", "官网")


class Entry:
    """索引里的一条可启动目标。priority 决定同名匹配时的偏好。"""

    __slots__ = ("name", "target", "priority", "aliases", "phonetics")

    def __init__(self, name, target, priority=0, aliases=()):
        self.name = name
        self.target = target
        self.priority = priority
        self.aliases = tuple(dict.fromkeys(normalized(alias) for alias in aliases))
        self.phonetics = ()

    def __repr__(self):
        return f"Entry({self.name})"


def _scan_start_menu():
    entries = []
    for root in START_MENU_DIRS:
        if not root or not os.path.isdir(root):
            continue
        for folder, _dirs, files in os.walk(root):
            for filename in files:
                if not filename.lower().endswith(".lnk"):
                    continue
                name = os.path.splitext(filename)[0]
                if name.lower().startswith(SKIP_PREFIX):
                    continue
                full = os.path.join(folder, filename)
                entries.append(Entry(name, ("lnk", full), 60))
    return entries


def _scan_app_paths():
    entries = []
    for hive, subkey in APP_PATHS_KEYS:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                count = winreg.QueryInfoKey(key)[0]
                for index in range(count):
                    try:
                        name = winreg.EnumKey(key, index)
                        with winreg.OpenKey(key, name) as sub:
                            path, _ = winreg.QueryValueEx(sub, "")
                    except OSError:
                        continue
                    if path and os.path.exists(path):
                        entries.append(Entry(os.path.splitext(os.path.basename(path))[0],
                                             ("exe", path), 40))
        except OSError:
            continue
    return entries


def _scan_path_env():
    entries = []
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder or not os.path.isdir(folder):
            continue
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for filename in names:
            if filename.lower().endswith(".exe"):
                entries.append(Entry(os.path.splitext(filename)[0],
                                     ("exe", os.path.join(folder, filename)), 10))
    return entries


def build_index(extra=(), include_path=False):
    """建一次索引。

    默认不含 PATH 里的命令行工具——那几百个 exe 会污染"启动软件"的排序。
    需要时显式传 include_path=True。
    """
    seen = set()
    result = []

    sources = [list(extra), _scan_start_menu(), _scan_app_paths()]
    if include_path:
        sources.append(_scan_path_env())

    for source in sources:
        for entry in source:
            key = entry.name.strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            entry.phonetics = tuple(term for name in (entry.name, *entry.aliases) for term in pinyin_terms(name))
            result.append(entry)
    return result


def _initials(text):
    """取缩写：单词内每个大写字母都算，WorkBuddy → wb，Visual Studio Code → vsc。"""
    letters = []
    for word in text.replace("-", " ").replace("_", " ").split():
        caps = [char for char in word if char.isupper()]
        if caps:
            letters.extend(char.lower() for char in caps)
        elif word:
            letters.append(word[0].lower())
    return "".join(letters)


def _score(query, name):
    q = query.strip().lower()
    n = name.lower()
    if not q:
        return 0
    if n == q:
        return 1000
    if n.startswith(q):
        return 800 - min(len(n), 200)
    position = n.find(q)
    if position >= 0:
        return 600 - position
    initials = _initials(name)
    if initials == q:
        return 860
    if initials.startswith(q):
        return 700 - min(len(initials), 100)
    if q in initials:
        return 300
    return 0


def search(query, index, limit=8):
    """按得分返回前 limit 条。"""
    query = normalized(query)
    if not query:
        return []
    scored = []
    for entry in index:
        if query in entry.aliases:
            score = 1200
        else:
            score = max((_score(query, name) for name in (entry.name, *entry.aliases)), default=0)
            if query in entry.phonetics:
                score = max(score, 880)
            elif len(query) >= 2 and any(query in term for term in entry.phonetics):
                score = max(score, 450)
        if score:
            scored.append((score + entry.priority, entry.name, entry))
    scored.sort(key=lambda item: (-item[0], len(item[1]), item[1].lower()))
    return [item[2] for item in scored[:limit]]
