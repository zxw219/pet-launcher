# 技能资料

桌宠和同级的技能中心读取本目录，无需另装 DSH 插件。请把自定义中文文案、分类分别放在桌宠的 `data/custom_localizations.json`、`data/custom_taxonomy.json`。本机技能正文仍在配置的技能库中。

- `curated-skills.json`、`skill-localizations.json` 和 `skill-families.json` 提供基础卡片、中文说明和分组。
- `packs/` 保留图片反推与多模态提示词逆向两个完整资源包。
- `full/youmind/` 提供 YouMind 技能入口。首次使用或刷新时，在桌宠项目根目录运行 `python scripts/update_youmind.py`。重新加载技能目录后即可离线检索。分类缓存不提交到 Git。

## 来源

资料迁自 [选择器历史版本](https://github.com/zxw219/dsh-skill-selector/tree/50c96234d0e61e1045640b7729b2e8bd69bfa204)。第三方资源保留各自的许可。

| 资源 | 来源与版本 | 许可 |
|---|---|---|
| 图片反推与增强 | [luozhilzh/image-prompt-reverse](https://github.com/luozhilzh/image-prompt-reverse/tree/cfbb2d1efe01f75ef31c0c3e68da31ddfea7dd88) | [MIT](packs/licenses/image-prompt-reverse-LICENSE) |
| 多模态提示词逆向 | [niobium617/prompt-reverse-engineer-skill](https://github.com/niobium617/prompt-reverse-engineer-skill/tree/cce932df4bba57f06ae88baae80d117afb85895b) | [MIT](packs/licenses/prompt-reverse-engineer-LICENSE) |
| YouMind 技能说明，已适配桌宠的缓存更新方式 | [YouMind-OpenLab/ai-image-prompts-skill](https://github.com/YouMind-OpenLab/ai-image-prompts-skill/tree/39c0c0033904de9c164df3ec2245d3b44526df04) | [MIT](full/youmind/ai-image-prompts-skill-39c0c0033904de9c164df3ec2245d3b44526df04/LICENSE) |
