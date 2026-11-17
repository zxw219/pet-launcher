# pet-launcher

桌面宠物形态的软件启动器。桌宠常驻桌面，右键弹出多排智能体图标；点图标把对应程序唤到前台（图标配了 `prompt` 时顺带写入剪贴板，留空则不动剪贴板），末排末尾的放大镜弹出一个居中的搜索框，输入即启动任意软件。

## 功能

- **桌宠**：透明无边框、置顶、可拖拽、滚轮缩放（72–320px）、靠近屏幕边缘 24px 自动吸附
- **右键面板**：按 `panel.rows` 排成多排智能体图标，末排末尾是搜索按钮；屏幕右侧放不下时自动翻到左侧
- **点击图标**：唤起目标程序（已运行则还原窗口并置前，未运行则启动并等待窗口）→ 该图标的 `prompt` 非空才写入剪贴板（为空则不动剪贴板）→ 面板关闭
- **搜索**：点放大镜弹出屏幕居中的搜索框，输入软件名（支持 `wb` → WorkBuddy 这类缩写）、`↑↓` 选择、`Enter` 运行、`Esc` 关闭；鼠标离开、点了别的窗口、或窗口失去焦点后按 `ui.search_hide_ms` 自动收起，纯键盘打字时不受影响
- **形象**：默认取首个智能体的 exe 图标，点了哪个智能体就换成哪个；也可在配置里指定 PNG
- **托盘**：显示运行状态，右键菜单可显示/隐藏桌宠、开关开机自启、退出
- **开机自启**：托盘菜单勾选即可，写入启动目录的 `pet-launcher.vbs`，从托盘菜单取消

## 环境

- Windows 10/11
- Python 3.10+（需要带 tkinter 之外的 GUI 栈，本项目只用 PySide6，但**必须用 python.org 的发行版**，Microsoft Store 版可能缺组件）
- `pip install PySide6 Pillow`

## 运行

```bash
# 有控制台（调试）
python app.py

# 无控制台（日常）
pythonw app.py
```

或双击仓库根目录的 `启动.vbs`。

## 配置

全部在 `config/agents.json`：

```json
{
  "icons": [
    {
      "id": "workbuddy",
      "name": "WorkBuddy",
      "kind": "exe",
      "target": "C:/Program Files/WorkBuddy/WorkBuddy.exe",
      "prompt": "",
      "avatar": null
    }
  ],
  "panel": {
    "rows": [
      ["workbuddy", "doubao", "workbuddy-ai"],
      ["dsh", "chatgpt", "gemini"]
    ]
  },
  "pet": { "size": 140, "edge_snap": true, "avatar": null },
  "ui": { "panel_hide_ms": 900, "search_hide_ms": 1200 }
}
```

| 字段 | 说明 |
|---|---|
| `kind` | `exe` / `lnk` / `uwp` / `url` |
| `target` | exe 或 lnk 全路径；`uwp` 填 AUMID（`Get-StartApps` 可查）；`url` 填网址 |
| `prompt` | 点击后写入剪贴板的内容，**留空则不覆盖剪贴板**（推荐留空，避免顶掉你刚复制的东西） |
| `avatar` | 图标 PNG 路径；`null` 表示自动从 exe 提取 256px 图标 |
| `panel.rows` | 面板排布，每个子数组是一排的 id 列表；没列到的 id 按原顺序追加到最后一行；缺省则单排 |
| `pet.avatar` | 桌宠固定形象，`null` 表示跟随当前选中的智能体 |
| `ui.panel_hide_ms` | 右键面板在鼠标移开后多久收起，默认 900 |
| `ui.search_hide_ms` | 搜索框在鼠标移开后多久收起，默认 1200 |

加一个智能体 = 加一段 JSON，并把它的 id 写进 `panel.rows` 对应那一排；不写则自动排到最后一行。改完重启生效。

## 结构

```
app.py                入口：装配、托盘、自启
core/launcher.py      唯一启动管线：找窗口 → 还原 → 前台 / 启动 → 等窗口
core/search.py        索引（开始菜单 + App Paths）与模糊匹配
core/icons.py         从 exe 提取 256px 图标，带缓存
ui/pet_window.py      桌宠窗口：透明、拖拽、缩放、贴边、alpha 遮罩
ui/panel.py           右键面板：多排图标 + 末排搜索按钮
ui/search_window.py   居中搜索窗
```

## 实现要点

- **窗口匹配按 exe 全路径**，不按标题（Electron 应用的标题会变），用 `EnumWindows` → `GetWindowThreadProcessId` → `QueryFullProcessImageNameW`
- **抢前台用 `AttachThreadInput`** 借前台线程的输入队列，不用模拟按键（模拟 Alt 会卡住修饰键）
- **桌宠用 `QPixmap.mask()` 做点击遮罩**，透明像素不接收鼠标，不会挡住下层窗口
- **`launch()` 是全项目唯一允许启动进程和改前台的地方**，面板和托盘都只发信号
