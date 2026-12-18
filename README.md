# pet-launcher

桌面宠物形态的软件启动器。桌宠常驻桌面，右键弹出多排智能体图标；点图标把对应程序唤到前台（图标配了 `prompt` 时顺带写入剪贴板，留空则不动剪贴板），末排末尾的放大镜弹出一个居中的搜索框，输入即启动任意软件。

## 功能

- **桌宠**：透明无边框、置顶、可拖拽、滚轮缩放（72–320px）、靠近屏幕边缘 24px 自动吸附
- **右键面板**：按 `panel.rows` 排列智能体图标。末排有技能选择器、已配置的蓝色文件夹「技能管理中心」和搜索按钮。点击文件夹可将技能中心网页带到前台。
- **点击图标**：唤起目标程序（已运行则还原窗口并置前，未运行则启动并等待窗口）→ 该图标的 `prompt` 非空才写入剪贴板（为空则不动剪贴板）→ 面板关闭
- **搜索**：点放大镜弹出屏幕居中的搜索框，输入软件名（支持 `wb` → WorkBuddy 这类缩写）、`↑↓` 选择、`Enter` 运行、`Esc` 关闭；鼠标离开、点了别的窗口、或窗口失去焦点后按 `ui.search_hide_ms` 自动收起，纯键盘打字时不受影响
- **形象**：默认显示静态头像。托盘支持试用当前角色的 20 fps 透明 WebP，也可在配置里指定固定 PNG
- **托盘**：可显示或隐藏桌宠、打开技能选择器、刷新技能目录、开关开机自启或退出
- **开机自启**：托盘菜单勾选即可，写入启动目录的 `pet-launcher.vbs`，从托盘菜单取消

## 环境

- Windows 10/11
- Python 3.10+（需要带 tkinter 之外的 GUI 栈，本项目只用 PySide6，但**必须用 python.org 的发行版**，Microsoft Store 版可能缺组件）

## 运行

```powershell
# 首次安装，在仓库根目录创建项目环境
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install PySide6 Pillow pypinyin==0.55.0

# 有控制台（调试）
.\.venv\Scripts\python.exe app.py

# 无控制台（日常）
wscript.exe .\启动.vbs
```

安装依赖后，也可以双击仓库根目录的 `启动.vbs`。

蓝色文件夹会启动独立的技能中心。默认读取当前用户桌面下的 `zwork/skill-center/launch_app.py`。自定义位置请在本机配置里调整 `skill_center.entry`，然后重启桌宠。

### Windows 托盘里找不到图标

桌宠运行时，在主屏幕任务栏及右下角 `^` 折叠区找「桌宠启动器」。

请退出旧桌宠，再从 Windows 桌面双击「桌宠启动器」或 `启动.vbs`。启动脚本调用已安装的 Python，并继续使用原虚拟环境里的依赖。脚本优先选择已经存在的用户目录环境 `%LOCALAPPDATA%\pet-launcher\venv`，其次选择仓库中的 `.venv`。直接执行工作区带低完整性标记的 `pythonw.exe` 时，Windows 可能拒绝注册托盘图标。

桌面启动后，`data/pet-launcher.log` 会记录本次进程 PID、完整性级别和 Windows 返回的托盘图标位置。普通桌面进程通常为 `0x2000`。

## 技能选择器

双击桌宠、点击右键面板的卡片图标，或从托盘选择「技能选择器」打开工作台。

1. 在「技能目录」点「我想干什么」按场景选技能，或填写任务并点「帮我挑技能」。场景的核心入口排在最前，也可按来源、分类、拼音、别名或关键词缩小范围。家族默认收起，搜索会展开命中的成员。点中一行后可用下方按钮选择、收藏或看详情。列表内可用 `↑↓` 移动和 `Space` 勾选，双击家族头可展开。
2. 「单独使用」选择一项。「组合使用」选择至少两项，可指定主技能、填写职责并保存套装。两种模式分别保留任务和手改草稿。
3. 草稿可以直接编辑。切换目标、格式或成员时，先处理草稿版本提示，再点「复制草稿」或「复制并切到」目标智能体。粘贴和发送由用户操作。
4. 「使用历史」可复制或恢复原稿，也可按当前目录重建、编辑评价或删除记录。组合整体评分与成员评分分开统计。
5. 「新技能入库」可为勾选的 1–3 项生成只读检查提示词，并在本地预览和合并返回的中文索引。

WorkBuddy、ChatGPT（Codex）和反重力默认使用本机路径草稿。DSH 默认在草稿开头逐行写入 `/技能ID`，资源包和仅路径技能会附入口文件和手动模式提示。可在「草稿格式」手动切换。

目录读取本机技能库和桌宠内置的[共享资料](resources/skills/README.md)。技能中心也读取这份资料以及桌宠的两份自定义中文和分类数据。选择技能不需要安装 DSH 或额外的选择器插件。状态、收藏、最近 500 条试用及评价保存到 `data/skill_state.json`。「导入/导出 JSON」使用 DSH 的按 ID 索引格式，也支持导入数组格式，按更新时间合并选择，按记录 ID 去重。

「原版提示词库」可在 Chrome 新窗口打开 Visual Cookbook 和 Prompt Fill。Chrome 缺失时会使用系统默认浏览器。YouMind 的检索使用已有本地分类缓存，最多返回 3 条有样图的原模板。缓存缺失时，在桌宠目录运行 `python scripts/update_youmind.py`，重新加载技能目录。缓存只保存在本机。

## 配置

仓库里的 `config/agents.json` 是可迁移的模板。文件路径支持 `~`、`%LOCALAPPDATA%` 和 `%PROGRAMDATA%`。需要使用本机专属路径时，将模板复制为 `config/agents.local.json` 再编辑。后者优先加载，Git 会忽略它。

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
    "skill_roots": ["~/Desktop/my-skills"],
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
| `pet_animation` | 该智能体的 320 × 320 动图路径。现有资产为 60 帧、每帧 50 ms 的透明 WebP |
| `draft_mode` | 智能体草稿格式，可选 `portable` 或 `dsh_slash`。旧配置中的 `dsh` 默认采用 `dsh_slash`，其余智能体使用默认格式 |
| `panel.rows` | 面板排布，每个子数组是一排的 id 列表；没列到的 id 按原顺序追加到最后一行；缺省则单排 |
| `pet.avatar` | 桌宠固定形象，`null` 表示跟随当前选中的智能体 |
| `pet.animated` | 启动时是否试用动图，首版默认 `false`。托盘切换在本次运行内生效 |
| `ui.panel_hide_ms` | 右键面板在鼠标移开后多久收起，默认 900 |
| `ui.search_hide_ms` | 搜索框在鼠标移开后多久收起，默认 1200 |
| `skills.youmind_cache_roots` | 可选的 YouMind 本机缓存目录列表。优先使用有效缓存，缺省使用桌宠自带的资料目录 |
| `skills.skill_roots` | 按顺序查找技能，同 ID 使用第一个已发现入口。支持 `~` 和环境变量，扫描摘要会列出缺失路径 |
| `skills.default_draft_mode` | 草稿的默认格式，缺省 `portable` |
| `skills.window_width` / `skills.window_height` | 工作台期望尺寸，默认 `980 × 720`，两边均限制在屏幕可用区域的 90% 内 |

加一个智能体 = 加一段 JSON，并把它的 id 写进 `panel.rows` 对应那一排；不写则自动排到最后一行。改完重启生效。

## 更换图标

1. 打开当前生效的配置文件，在 `icons` 数组里按 `id` 找到要换图的智能体。
2. 如果要覆盖已有图片，先把原文件复制到 `assets/_backup_YYYYMMDD/`。日期用当天的八位数字。
3. 准备 **256 × 256 或 512 × 512 的透明 PNG**。主体保持原比例并居中，四周留约 6% 透明边距。面板按 32 × 32 显示，保存前缩小预览一次，检查头像和标志是否清楚。如果素材是低清截图，先预览去除背景、按钮和白边后的效果，再覆盖原文件。
4. 把新图放进 `assets/`，将对应智能体的 `avatar` 写成 `"assets/doubao.png"` 这类相对于仓库根目录的路径。也可以填写绝对路径。直接覆盖同名 PNG 时，原配置可以继续使用。若要用程序自带图标，把 `kind` 为 `exe` 的智能体的 `avatar` 设为 `null`，启动器会从 `target` 指向的程序提取 256 像素图标并缓存到 `assets/cache/`。
5. 从托盘菜单退出桌宠启动器，再双击项目根目录的 `启动.vbs`。重启后右键桌宠，检查新图标。启动报错时查看 `data/pet-launcher.log`。

`pet.avatar` 可以为常驻桌宠指定一张固定 PNG。保持为 `null` 时，桌宠会跟随最后点击的智能体切换头像。

`assets/desktop-pets/` 保存了七份透明循环 WebP。当前托盘试用适用于 WorkBuddy、DSH、ChatGPT 和反重力。点「动图桌宠」试用，点「静态省电」切回。隐藏桌宠时暂停播放，缺失或解码失败时回退到静态形象。

鲸鱼娘参考上善无形的「溟月」及 ZipZipPipe 的女仆版。Codex 的龙角和龙尾参考 ZipZipPipe 发布的群友设计。 [鲸鱼娘图集](https://iphsiibl.github.io/deepseek-whale-girl-gallery/) · [Codex 龙娘三视图](https://www.bilibili.com/opus/1238613841710940181)

## 150% 缩放下手工验收动图

1. 在 Windows 显示设置中将测试屏幕设为 **150%**。重开桌宠后，在托盘点「动图桌宠」。首次运行尺寸是 **140 逻辑像素**。若已有其他保存尺寸，可在桌宠退出后临时将 `data/pos.json` 的 `size` 设为 `140`，保留原位置，验收后恢复原值。
2. 把桌宠拖到记事本等普通窗口上方。点击始终透明的四角或空隙，记事本应收到点击。右击角色轮廓内的实心处，应打开桌宠面板。观察角色运动各帧的细线、半透明边缘和肢体末端，确认画面没有被切掉，点击区没有外扩到常态透明处。
3. 在桌宠上向上滚动到上限 **320 逻辑像素**，稍等联合遮罩生成，重复上一步。托盘隐藏再显示，动图应接着播放。最后切回「静态省电」。扫描目录和等待窗口时，可顺手确认桌宠旁气泡出现和消失时仍能在原窗口打字。

## 技能回收站发布状态

源码已实现单项同卷回收和原位恢复。启用后，符合白名单的技能在「详情」里显示移出按钮，确认框列出路径、文件数、Git 跟踪和 DSH 共用影响。回收副本保存在 `data/skill-trash/<uuid>/`，`trash_manifest.json` 负责记录意图和核对中断操作。原位已占用时会保留回收副本，组合、套装和历史仍保留成员及职责。

当前 Windows 测试进程创建真实 NTFS 符号链接时返回 **1314**。回收按钮保持锁定，技能库通过工作台只读访问。真实 Junction、文件占用、原位冲突和进程中断已在隔离库中测试。普通回归在当前主机用重解析属性夹具覆盖符号链接防护，放行需要真实符号链接用例通过。

## 结构

```
app.py                入口：装配、托盘、自启
core/launcher.py      唯一启动管线：找窗口 → 还原 → 前台 / 启动 → 等窗口
core/search.py        索引（开始菜单 + App Paths）与模糊匹配
core/icons.py         从 exe 提取 256px 图标，带缓存
core/skill_logic.py   分类、家族、推荐、检索与草稿拼装
core/skill_catalog.py 内置资料与本机技能目录的只读快照
core/skill_store.py   技能选择、使用历史、评价与 JSON 互通
core/skill_trash.py   回收站白名单、事务清单和中断核对
core/trash_windows.py  Windows 实体句柄与同卷原子重命名
core/originals.py     原版网站白名单与 YouMind 本地缓存检索
ui/pet_window.py      桌宠窗口：拖拽、缩放、贴边、静态与动图切换
ui/pet_animation.py   WebP 流式解码与联合点击遮罩
ui/panel.py           右键面板：多排图标 + 技能选择和搜索按钮
ui/search_window.py   居中搜索窗
ui/skill_window.py    技能选择器工作台
```

## 实现要点

- **窗口匹配按 exe 全路径**，不按标题（Electron 应用的标题会变），用 `EnumWindows` → `GetWindowThreadProcessId` → `QueryFullProcessImageNameW`
- **抢前台用 `AttachThreadInput`** 借前台线程的输入队列，不用模拟按键（模拟 Alt 会卡住修饰键）
- 静态形象用 `QPixmap.mask()` 生成点击区。动图使用原生 `QMovie` 和 `CacheNone`，缩放稳定后生成全帧联合遮罩，播放时复用该遮罩。
- **`core/launcher.py` 统一负责外部进程启动和 Win32 前台窗口操作**，包括 Chrome 新窗口

## 验证

在仓库根目录运行以下命令。单元测试会读取项目内置的技能资料，并用 Qt offscreen 平台验证桌宠、面板、工作台和投递流程。

```powershell
.\.venv\Scripts\python.exe -m compileall -q app.py core ui tests
$env:QT_QPA_PLATFORM="offscreen"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe tests\measure_milestone2.py
.\.venv\Scripts\python.exe tests\measure_milestone3.py
```

M2 脚本使用本机目录和临时历史数据测量绘制耗时。M3 脚本在独立离屏进程内测量四个角色的实际帧率、隐藏后的帧数和 Windows 私有内存。

回收站发布前，在能创建真实 NTFS 符号链接的 Windows 测试环境运行下列强制核验。数据全部位于独立临时目录。

```powershell
$env:PET_LAUNCHER_REQUIRE_NATIVE_SYMLINK = '1'
try {
    .\.venv\Scripts\python.exe -m unittest discover -s tests -p test_milestone3.py -k symbolic -v
} finally {
    Remove-Item Env:PET_LAUNCHER_REQUIRE_NATIVE_SYMLINK
}
```

## 许可证

本项目的源代码和文档采用 [MIT 许可证](LICENSE)。`assets/` 下的角色图像和品牌标识按各自权利人的授权条款使用，素材来源见「更换图标」。
