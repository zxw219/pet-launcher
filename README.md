# pet-launcher

桌面宠物形态的软件启动器。桌宠常驻桌面，右键弹出多排智能体图标；点图标把对应程序唤到前台（图标配了 `prompt` 时顺带写入剪贴板，留空则不动剪贴板），末排末尾的放大镜弹出一个居中的搜索框，输入即启动任意软件。

## 功能

- **桌宠**：透明无边框、置顶、可拖拽、滚轮缩放（72–320px）、靠近屏幕边缘 24px 自动吸附
- **右键面板**：按 `panel.rows` 排成多排智能体图标，末排在搜索按钮左侧提供技能选择器；屏幕右侧放不下时自动翻到左侧
- **点击图标**：唤起目标程序（已运行则还原窗口并置前，未运行则启动并等待窗口）→ 该图标的 `prompt` 非空才写入剪贴板（为空则不动剪贴板）→ 面板关闭
- **搜索**：点放大镜弹出屏幕居中的搜索框，输入软件名（支持 `wb` → WorkBuddy 这类缩写）、`↑↓` 选择、`Enter` 运行、`Esc` 关闭；鼠标离开、点了别的窗口、或窗口失去焦点后按 `ui.search_hide_ms` 自动收起，纯键盘打字时不受影响
- **形象**：默认显示首个有头像的智能体，点击其他智能体时切换到对应头像。也可在配置里指定固定 PNG
- **托盘**：可显示或隐藏桌宠、打开技能选择器、刷新技能目录、开关开机自启或退出
- **开机自启**：托盘菜单勾选即可，写入启动目录的 `pet-launcher.vbs`，从托盘菜单取消

## 环境

- Windows 10/11
- Python 3.10+（需要带 tkinter 之外的 GUI 栈，本项目只用 PySide6，但**必须用 python.org 的发行版**，Microsoft Store 版可能缺组件）

## 运行

```powershell
# 首次安装，在仓库根目录创建项目环境
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install PySide6 Pillow

# 有控制台（调试）
.\.venv\Scripts\python.exe app.py

# 无控制台（日常）
.\.venv\Scripts\pythonw.exe app.py
```

安装依赖后，也可以双击仓库根目录的 `启动.vbs`。

## 技能选择器

双击桌宠、点击右键面板的卡片图标，或从托盘选择「技能选择器」打开工作台。

1. 在「技能目录」填写任务并点「帮我挑技能」，也可以搜索关键词。空格分隔的多个词须同时命中。点击影视知识库等家族折叠条或勾选「显示子技能」可浏览专题。
2. 「单独使用」选择一项。「组合使用」选择至少两项，可指定主技能、调整辅助顺序并填写职责。
3. 在「预览目标」切换智能体检查草稿。点击智能体头像会复制草稿并唤起应用，切换后按 `Ctrl+V` 粘贴并自行发送。「仅复制草稿」复制当前预览。再次打开时会保留任务和选择，可用「清空已选」重新选技能。
4. 「使用历史」可重载或复制已保存的草稿，也可给单用和组合记录打分。单用评价可附带修改状态和收藏，组合整体评分与成员评分分开统计。

WorkBuddy、ChatGPT（Codex）和反重力默认使用本机路径草稿。DSH 默认在草稿开头逐行写入 `/技能ID`，资源包和仅路径技能会附入口文件和手动模式提示。可在「草稿格式」手动切换。

目录由 DSH 选择器的 JSON、资源包以及配置的本机技能目录提供。状态、收藏、最近 500 条试用及评价保存到 `data/skill_state.json`。「导入/导出 JSON」使用 DSH 的按 ID 索引格式，也支持导入数组格式，按更新时间合并选择，按记录 ID 去重。

「原版提示词库」可在 Chrome 新窗口打开 Visual Cookbook 和 Prompt Fill。Chrome 缺失时会使用系统默认浏览器。YouMind 的检索使用已有本地分类缓存，最多返回 3 条有样图的原模板。缓存缺失时可先在 DSH 选择器中更新完整库。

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
      "avatar": null,
      "draft_mode": "portable"
    }
  ],
  "panel": {
    "rows": [
      ["workbuddy", "doubao", "workbuddy-ai"],
      ["dsh", "chatgpt", "gemini"]
    ]
  },
  "pet": { "size": 140, "edge_snap": true, "avatar": null },
  "ui": { "panel_hide_ms": 900, "search_hide_ms": 1200 },
  "skills": {
    "selector_repo": "C:/Users/admin/Desktop/dsh-skill-selector",
    "skill_roots": ["~/.dsh/skills", "~/.agents/skills", "~/.codex/skills"],
    "default_draft_mode": "portable",
    "window_width": 980,
    "window_height": 720
  }
}
```

| 字段 | 说明 |
|---|---|
| `kind` | `exe` / `lnk` / `uwp` / `url` |
| `target` | exe 或 lnk 全路径；`uwp` 填 AUMID（`Get-StartApps` 可查）；`url` 填网址 |
| `prompt` | 点击后写入剪贴板的内容，**留空则不覆盖剪贴板**（推荐留空，避免顶掉你刚复制的东西） |
| `avatar` | 图标 PNG 路径；`null` 表示自动从 exe 提取 256px 图标 |
| `draft_mode` | 智能体草稿格式，可选 `portable` 或 `dsh_slash`。旧配置中的 `dsh` 默认采用 `dsh_slash`，其余智能体使用默认格式 |
| `panel.rows` | 面板排布，每个子数组是一排的 id 列表；没列到的 id 按原顺序追加到最后一行；缺省则单排 |
| `pet.avatar` | 桌宠固定形象，`null` 表示跟随当前选中的智能体 |
| `ui.panel_hide_ms` | 右键面板在鼠标移开后多久收起，默认 900 |
| `ui.search_hide_ms` | 搜索框在鼠标移开后多久收起，默认 1200 |
| `skills.selector_repo` | DSH 选择器资产目录，缺省 `~/Desktop/dsh-skill-selector`，只读访问 |
| `skills.skill_roots` | 按顺序查找技能，同 ID 使用第一个已发现入口。支持 `~` 和环境变量，扫描摘要会列出缺失路径 |
| `skills.default_draft_mode` | 草稿的默认格式，缺省 `portable` |
| `skills.window_width` / `skills.window_height` | 工作台期望尺寸，默认 `980 × 720`，两边均限制在屏幕可用区域的 90% 内 |

加一个智能体 = 加一段 JSON，并把它的 id 写进 `panel.rows` 对应那一排；不写则自动排到最后一行。改完重启生效。

## 更换图标

1. 打开 `config/agents.json`，在 `icons` 数组里按 `id` 找到要换图的智能体。
2. 如果要覆盖已有图片，先把原文件复制到 `assets/_backup_YYYYMMDD/`。日期用当天的八位数字。
3. 准备 **256 × 256 或 512 × 512 的透明 PNG**。主体保持原比例并居中，四周留约 6% 透明边距。面板按 32 × 32 显示，保存前缩小预览一次，检查头像和标志是否清楚。如果素材是低清截图，先预览去除背景、按钮和白边后的效果，再覆盖原文件。
4. 把新图放进 `assets/`，将对应智能体的 `avatar` 写成 `"assets/doubao.png"` 这类相对于仓库根目录的路径。也可以填写绝对路径。直接覆盖同名 PNG 时，原配置可以继续使用。若要用程序自带图标，把 `kind` 为 `exe` 的智能体的 `avatar` 设为 `null`，启动器会从 `target` 指向的程序提取 256 像素图标并缓存到 `assets/cache/`。
5. 从托盘菜单退出桌宠启动器，再双击项目根目录的 `启动.vbs`。如果启动脚本报错，可以在仓库根目录运行 `pythonw app.py`。重启后右键桌宠，检查新图标是否显示正常。

`pet.avatar` 可以为常驻桌宠指定一张固定 PNG。保持为 `null` 时，桌宠会跟随最后点击的智能体切换头像。

`assets/desktop-pets/` 保存了七个角色的 320 × 320 透明循环 WebP，可以用浏览器预览。启动器当前使用静态 PNG 作为头像。

鲸鱼娘参考上善无形的「溟月」及 ZipZipPipe 的女仆版。Codex 的龙角和龙尾参考 ZipZipPipe 发布的群友设计。 [鲸鱼娘图集](https://iphsiibl.github.io/deepseek-whale-girl-gallery/) · [Codex 龙娘三视图](https://www.bilibili.com/opus/1238613841710940181)

## 结构

```
app.py                入口：装配、托盘、自启
core/launcher.py      唯一启动管线：找窗口 → 还原 → 前台 / 启动 → 等窗口
core/search.py        索引（开始菜单 + App Paths）与模糊匹配
core/icons.py         从 exe 提取 256px 图标，带缓存
core/skill_logic.py   分类、家族、推荐、检索与草稿拼装
core/skill_catalog.py DSH 资产与本机技能目录的只读快照
core/skill_store.py   技能选择、使用历史、评价与 JSON 互通
core/originals.py     原版网站白名单与 YouMind 本地缓存检索
ui/pet_window.py      桌宠窗口：透明、拖拽、缩放、贴边、alpha 遮罩
ui/panel.py           右键面板：多排图标 + 技能选择和搜索按钮
ui/search_window.py   居中搜索窗
ui/skill_window.py    技能选择器工作台
```

## 实现要点

- **窗口匹配按 exe 全路径**，不按标题（Electron 应用的标题会变），用 `EnumWindows` → `GetWindowThreadProcessId` → `QueryFullProcessImageNameW`
- **抢前台用 `AttachThreadInput`** 借前台线程的输入队列，不用模拟按键（模拟 Alt 会卡住修饰键）
- **桌宠用 `QPixmap.mask()` 做点击遮罩**，透明像素不接收鼠标，不会挡住下层窗口
- **`core/launcher.py` 统一负责外部进程启动和 Win32 前台窗口操作**，包括 Chrome 新窗口

## 验证

在仓库根目录运行以下命令。单元测试会读取配置默认位置的 DSH 源资产，并用 Qt offscreen 平台验证桌宠、面板、工作台和投递流程。

```powershell
.\.venv\Scripts\python.exe -m py_compile app.py core\launcher.py core\skill_logic.py core\skill_catalog.py core\skill_store.py core\originals.py ui\pet_window.py ui\panel.py ui\skill_window.py
$env:QT_QPA_PLATFORM="offscreen"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 许可证

本项目的源代码和文档采用 [MIT 许可证](LICENSE)。`assets/` 下的角色图像和品牌标识按各自权利人的授权条款使用，素材来源见「更换图标」。
