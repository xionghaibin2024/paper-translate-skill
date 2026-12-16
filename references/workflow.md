# 工作流：状态机与推进规则

每篇论文为独立状态项，整批共享意图、输出与并发策略。阶段固定：`身份核验 → 资产准备 → 结构提取 → 图渲染 → 截图对照验收 → 分块 → 翻译 → 合并校验 → 验收 → 报告`。批量中身份明确的论文独立推进（除非用户要求整批原子完成）。

## BLOCKING 白名单

仅以下五类情况可暂停问用户，其余一律自主推进并沿用本次任务已定选项：

- `identity_mismatch`：本地 PDF 的 DOI/标题与用户声称论文不符。
- `source_unusable`：PDF 损坏或不可解析且自动重获失败（含 paper-fetch 不可用）。
- `figure_layout_unresolved`：图注漏检或定位失败且无法确定 `--coords`。
- `overwrite_existing`：将覆盖已有可用双语 HTML/MD 且未获授权。
- `material_output_choice`：输出目录、格式（HTML/MD/双格式、双语/纯中文）或图命名存在实质分歧且无法推断。

## 阶段细则

### 1. 身份核验
- 本地 PDF：运行 `pdf_structure.py` 探测 DOI/标题并与用户描述核对，不符转 `identity_mismatch`。
- 仅提供 DOI/标题：直接入阶段 2 由 paper-fetch 解析。

### 2. 资产准备（判定入口 A / B）

**入口 A：paper-fetch-skill 先行获取**（只复用归档，不再下载）：
1. 定位归档并核对 PDF、provider markdown、资产清单。
2. 双源协同与降级：PDF 与 markdown 共存时，PDF 承担 1:1 分页与整页渲染，markdown 存为 `工作区/结构/底本.md` 作公式/表格交叉校对；**仅确无 PDF** 时降级为无分页章节 HTML（`paged=false`，`chunk_split.py --input`）。
3. 补充材料：默认复制进 `<论文产物目录>/补充材料/`（用户要求原位引用除外）；归档缺失记"归档未含"，仅用户明确要求补全时委托补下一次。

**入口 B：用户自备本地 PDF**：
1. PDF 可读且非扫描件 → 用作底本与渲染源；损坏则委托重获，失败走 `source_unusable`。
2. 补充材料：委托 `paper-fetch-skill`（单篇本地归档，`asset_profile=all`）；若顺带返回主文 markdown 可留作 `底本.md` 校对。获取失败记 `asset` 未获取（degraded）继续；用户说"不要补充材料"则跳过。

共用规则：同 DOI 已有合格双语 HTML/MD 直接复用；paper-fetch 的 acceptance 原样沿用。

### 3. 结构提取
运行 `pdf_structure.py <pdf> --out <工作区>/结构`，生成 `第NN页.txt`、`结构.json`（含 `fig`/`edfig`/`sfig`/`table`/`stable` 定位、`en_words`、`has_margin_line_numbers`/`margin_line_numbers`、`page_size` 与 `references.refs_only_pages`）及 `图片盘点.txt`。详见 [extraction.md](extraction.md)。

### 4. 图渲染
默认 HTML/双格式流程传 `--all-pages` 运行 `render_figures.py <pdf> --out <图片目录> --all-pages [...]`，产 300 DPI 裁剪图（正文 `FigNN` + 补充 `FigSNN`，`--tables` 附表）、全套 `整页/page01..NN.png` 及 `渲染报告.json`（`page_count`、`all_pages_rendered`）。详见 [figures.md](figures.md)。

### 5. 截图对照验收
对照 `整页/pageNN.png` 核对每图面板、轴标、图例与边界，回填 `渲染报告.json` 的 `checked`；可疑图标 `figure_suspect` 并按 [failure-handling.md](failure-handling.md) 处理。**未验收的图不得链接入译文。**

### 6. 分块
- **按页模式（默认）**：`chunk_split.py --by-page --pages-dir <工作区>/结构 --out <工作区>/块 [--context-chars 350]`，1 页 1 块 `块NN_原文.md`（剥离边栏行号但保留 `第NN页.txt`，纯图页标 `figure-only`）+ `分块清单.json`。
- **流式兜底**（无 PDF 或仅流式 MD）：`chunk_split.py --input <清理后全文.txt或底本.md> --out <工作区>/块 [--size 6000]`。

### 7. 翻译（宿主）
逐块读 `块NN_原文.md` 写同号 `块NN_译文.md`（规范见 [extraction.md](extraction.md)）：
1. 首行保留 `<!-- page: N / Total -->`，有 `refs-only` / `figure-only` 提示行时紧跟保留。
2. 借 `context-prev-tail`/`context-next-head` 理解跨页断句，**严禁将上下文译入本页**；跨页处标 `<!-- cont-from-prev: ... -->` / `<!-- cont-to-next: ... -->`。
3. 常规页英文写 `> ` 引用块紧接中文译文，去页眉页脚；插图贴于所属页 `![](图片/FigNN_描述.png)`（或 `FigSNN.png`）+ `*图 N：...*`。`figure-only` 页仅贴图与简短中文引导，**不写 `>` 引用块**。
4. `refs-only` 页保留英文；**严禁跳过**含 `Acknowledgements`、`Code/Data availability`、`Open Access`、`Appendix`、`Tables`、`Figures` 等正文的混合尾页或后置图表页。
5. 公式以 `$...$`/`$$...$$` 重建（对照 `底本.md`），含假设标"待确认"；复杂表看 `整页/pageNN.png` 重建为 GFM 管道表（置 `>` 外）。

### 8. 合并校验
运行 `merge_verify.py --dir <工作区>/块 --out <论文名>_双语对照.html --title ... [--doi ...] [--source-pdf ...] [--source-md <源稿路径>] [--stage <阶段>] [--section-map <分节映射JSON或路径>] [--prev <上一版HTML或中间稿>] [--prev-annotations <上轮annotations.json或已标注HTML>] [--format html|md|both] [--pages-img-dir <图片/整页>] [--structure <结构.json>] [--raw-pages-dir <结构目录>] [--embed] [--theme light|eyecare|sepia|dark]`：
- 默认 `--format html` 调用 `render_html.py` 出 HTML（中间稿入 `工作区/合并译文_中间稿.md`）；`both` 出 `.html`+`.md`；`.md` 结尾且省 `--format` 推断 `md`（选项见 [presets.md](presets.md)）。
- 传入 `--source-md`/`--stage`/`--section-map` 时会透传写入 `#reader-config`，供审读批注自动匹配源论文与分节稿；多轮修订传入 `--prev`（推荐上一版 HTML）与可选 `--prev-annotations` 时，自动生成可一键隐藏的上轮修改下划线、图表/表格更新角标与 `‹/›` 跳览（不导入旧批注正文）。
- 核对 `验收.json` 九分面，触发 `需修复` 则按 [failure-handling.md](failure-handling.md) 修复重跑。

### 9. 验收与 10. 报告
按 [acceptance.md](acceptance.md) 核对九分面并抽检 HTML 视觉与交互批注（补充材料沿用 paper-fetch 结论）；按报告模板输出路径、页数/字词数、分面结论及降级项，批量附 `进度.json` 汇总表。

## 审读批注回流与反向提取
人类在双语 HTML 中完成标删/替换/批注/总评后回传给 AI 修订时，按「AI 修订包优先、HTML 反向提取兜底」执行：
1. **直接读取 AI 修订包（推荐）**：用户导出的 `*_AI修订包.md` 或 `*_annotations.json` 仅几 KB 且已默认降噪过滤纯阅读高亮，含完整 `pairEn`/`pairCn`、元素类型、7 项快捷标签与源分节映射，AI 可直接按条回溯原稿修改。
2. **从 `*_已标注.html` 反向提取（兜底）**：运行 `python scripts/extract_annotations.py <已标注.html> [--format md|json|both] [--out <输出>] [--include-highlights] [--tag <标签>]`（v3.0 读尾 256 KB 毫秒级提取，兼容 v2.0/v2.1 旧模板）。退出码 `3`（`empty_source`）或 `4`（`filtered_empty`）的排查见 [failure-handling.md](failure-handling.md)。

## 批量进度
根目录维护 `进度.json`：`{"papers": [{"index": 1, "id": "Smith2022", "doi": "10.1038/...", "stage": "翻译", "status": "进行中"}]}`。`index` 1-based 不变，同 DOI 去重留别名，每阶段更新 `stage`，终态 `完成 / 降级完成 / 失败 / 待用户`；续跑跳过已完成阶段。
