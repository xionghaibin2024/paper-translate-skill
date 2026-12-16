---
name: paper-translate-skill
description: "把论文 PDF 或 Markdown 转成按原 PDF 页 1:1 对照（或流式分节）的双语 HTML（默认，内置 Word 式审阅批注/标删/替换/总评/7项快捷标签、可一键隐藏的上轮修改位置下划线与图表更新标记、降噪 AI 修订包导出与反向提取）或双语 Markdown，渲染提取各 figure 截图并归档补充材料。用户要求翻译论文、生成双语对照 HTML/Markdown、提取论文插图、下载补充材料、提取 HTML 审读批注回流、对比上一版标出修改位置或批量翻译归档时使用。支持本地 PDF、DOI 或 paper-fetch-skill 归档；不做文献发现与保留排版译文 PDF（BabelDOC 域）。"
---

# 论文双语翻译技能

把已有论文转成**按原 PDF 页 1:1 对照的双语 HTML**（默认：左页原 PDF 整页图/可选英文文本切换，右页中文译文含内嵌插图、字词统计、逻辑块级中英配对、Word 式交互审阅导出与可选上轮修改位置下划线标记），并支持 MD（`--format md`）或双格式（`--format both`）。确定性步骤交 `scripts/` 七个脚本（含反向批注提取 `extract_annotations.py` 与上轮修改比对引擎 `revision_diff.py`），翻译由宿主完成；检索核验与补充材料下载委托 `paper-fetch-skill`。

## 核心契约

- **固定 10 阶段**：`身份核验 → 资产准备 → 结构提取 → 图渲染 → 截图对照验收 → 分块 → 翻译 → 合并校验 → 验收 → 报告`。批量任务中各篇独立推进，单篇阻塞不卡其余。
- **BLOCKING 白名单**（仅这五类可暂停问用户）：`identity_mismatch`、`source_unusable`、`figure_layout_unresolved`、`overwrite_existing`、`material_output_choice`。其余自主推进或按降级表处理。
- **双入口分工**：`paper-fetch` 已获取时只复用其归档不再下载——同时含 PDF 与 provider markdown 时，PDF 负责 1:1 分页与整页渲染，markdown 作公式/表格交叉校对（仅无 PDF 时降级为 `paged=false` 章节 HTML）；用户自备本地 PDF 时由本技能委托 `paper-fetch` 补齐补充材料（`asset_profile=all`）。同 DOI 已有合格双语 HTML/MD 直接复用。
- **截图铁律**：一律用渲染法（300 DPI + 去白边，默认同时提取正文图与补充图 `FigSNN`；自动跳过 Word 图注顶部空行与左侧边栏行号），禁交 `extract_image` 位图。默认 HTML 流程传 `--all-pages` 生成全套 `整页/page01..NN.png` 作验收证据与左栏底图；未对照的图不得链接进译文。
- **分页对齐硬规则**：按原 PDF 物理页 1:1 分块译写，译文块首行保留 `<!-- page: N / Total -->`。前后页只读上下文注释（`context-prev-tail` / `context-next-head`）**严禁译入本页**，跨页断句用 `<!-- cont-from-prev: ... -->` / `<!-- cont-to-next: ... -->` 显式衔接。`<!-- page-hint: refs-only -->` 页保留英文（含致谢/代码声明/独立 `Tables` 或 `Figures` 等页面除外）；`<!-- page-hint: figure-only -->` 纯插图页直接贴图与中文引导，不写 `>` 引用块且不扣损配对率。
- **验收门禁**：交付前须通过 `merge_verify.py`（自动调用 `render_html.py`，支持透传 `--source-md`/`--stage`/`--section-map` 与多轮改稿对照 `--prev`/`--prev-annotations`）的九分面核验与 HTML 视觉/交互抽检；降级事实（待确认公式、缺补充材料、坐标覆盖、`paged=false`）须原样报告。
- **人机解耦、批注回流与上轮修改痕**：HTML 阅读器留给人类完整 Word 审阅体验，AI 侧优先读取导出的几 KB 降噪 `AI修订包（.md/.json）`，兜底用 `extract_annotations.py` 从 `*_已标注.html` 秒级反向提取（兼容 v2.0/v2.1/v3.0）。多轮审读重渲 HTML 时传入 `--prev <上一版HTML或中间稿>`（及可选 `--prev-annotations <上轮annotations.json或已标注HTML>`），自动以暖琥珀色连贯下划线、纯删减 `▾`、图表/表格/公式「已更新」角标及未变动兜底锚点标出修改位置（不导入旧批注正文、不污染本轮批注与导出，顶栏一键显示/隐藏并支持 `‹/›` 跨页跳览与悬停改前原文）。
- **翻译与预设纪律**：术语首现附英文、参考文献不译、公式以 LaTeX 重建（含假设处标"待确认"，无法重建保留原文并注明）；用户已指定的路径、格式、主题、内嵌、命名直接沿用。

## 按需参考

- 状态机、BLOCKING 白名单、入口 A/B 决策与批量进度：[`references/workflow.md`](references/workflow.md)
- 四个预设、目录树、落盘矩阵、HTML 选项与交互批注保存规范：[`references/presets.md`](references/presets.md)
- 底本协同、按页切分、边栏行号剥离、纯插图页、参考文献边界与公式表格：[`references/extraction.md`](references/extraction.md)
- 图渲染参数、`sfig`/`stable`、六条版式规则、`--coords` 与对照验收：[`references/figures.md`](references/figures.md)
- 九分面验收、HTML 视觉/批注核验与最终报告模板：[`references/acceptance.md`](references/acceptance.md)
- 异常处置、降级路径与禁止事项：[`references/failure-handling.md`](references/failure-handling.md)

脚本参数与输出契约见 [`scripts/代码说明.md`](scripts/代码说明.md)（首次使用前必读）。
