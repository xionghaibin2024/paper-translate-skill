# paper-translate-skill

> 论文双语翻译与插图提取技能（v2.0）—— 默认把论文 PDF 转成**按原 PDF 页 1:1 对照的双语 HTML 阅读器**（支持左栏原页图/可选英文文本切换、KaTeX 公式排版、划词四色高亮、Word 式文字批注与 AI 修订清单导出、以及一键「保存含标注 HTML」），同时支持 Markdown / 双格式输出，并在过程中按图注定位渲染提取每张正文图与补充图截图、归档补充材料。
>
> Bilingual paper translation skill (v2.0): converts academic PDFs into a **1:1 PDF-paged bilingual HTML reader** by default (with original PDF page image / selectable English text toggle, KaTeX math rendering, interactive 4-color highlighting + bold/underline + Word-style inline text comments & AI revision Markdown export, and one-click annotated HTML export), while supporting Markdown / dual output, high-DPI figure & supplementary figure rendering, and supplementary material archival.

适用于 Antigravity / ZCode / Claude Code 等 agent 技能体系（含 `SKILL.md` 状态机契约、`references/*.md` 规范与 `scripts/` 5 个确定性 Python 脚本）。

## 核心特性（v2.0）

1. **按原 PDF 页 1:1 对照双语 HTML（默认主交付）**：
   - **左栏（英文页）**：默认展示 150/200 DPI 原 PDF 整页渲染图（保留原刊排版、公式与行号），支持全局与单页一键切换为可选中英文文本；
   - **右栏（中文页）**：中文译文、重构 GFM 管道表（`.table-wrap` 横向自适应滚动防撑破分栏）、内嵌 300 DPI 高清插图（点击支持灯箱放大）、跨页断句衔接提示（`↖ 接上页…` / `↘ 续下页…`）、以及纯插图页（`figure-only`）与纯参考文献页（`refs-only`）自动识别；
   - **阅读与数学排版**：连续滚动 / 单页翻页（`←`/`→` 快捷键）、目录抽屉、字体缩放、4 套主题（`学术白 light` / `护眼绿字 eyecare` / `暖纸柔光 sepia` / `深色夜间 dark`）、EN 词数与 CN 字数统计、KaTeX 双 CDN 加载及离线等宽公式源码优雅降级。
2. **WPS/Word 风格划词标注、文字批注与三层持久化**：
   - 选中正文或公式弹出浮动工具条（支持 **4 色高亮：浅黄/浅蓝/浅红/浅绿 + 加粗 `B` + 下划线 `U` + `💬 批注` + 清除**，保持 `Ctrl+C` 复制不断链，KaTeX 公式作为原子单元参与标注不破坏 DOM）；
   - **Word 式文字批注与 AI 修订清单导出**：选中文字后点击 `💬 批注`（未高亮时自动附带浅黄底纹）即可输入修改意见并在文本旁生成 **`💬N` 角标**（悬停气泡预览批注、点击定位或编辑/仅删批注保留底纹）；抽屉支持 **`有批注`** 筛选、**`复制 AI 批注`** 与 **`导出 AI 清单 (MD)`**（自动导出论文元数据、页码、章节、上下文定位与批注正文，方便直接交给 AI 修改对应位置）；
   - 顶栏 `标注 (N)` 与侧滑抽屉支持开关自动弹出、按颜色/样式/`有批注` 筛选、跨页与中/英栏自动跳转；
   - **三层持久化**：按 `doc_id` 隔离的 `localStorage` 自动保存 + 一键「保存含标注 HTML」（写入初始未污染快照 `<script id="pts-saved-annotations">` 供跨设备分享与二次编辑）+ JSON 导入/导出 + `@media print` 打印保色。
3. **高精度渲染法截图与投稿稿件增强**：
   - 默认同时提取正文图 `FigNN.png` 与补充图 `FigSNN.png`（`sfig`），支持 `--ed`（`EDFigNN`）与 `--tables`（`TabNN` / `TabSNN`）；
   - 六条版式自适应规则自动处理单栏/通栏、页顶装饰与跨页版式，跳过 Word 导出图注顶部空行（防止紧邻图注的底行图例/子图标签被裁），并自动排除审稿版左侧边栏递增纯数字行号（`x1 < 68`）对 `en_words`、`块NN_原文.md` 及裁剪水平包络的干扰；
   - `refs_only_pages` 排除含 `Acknowledgements` / `Code availability` 等的混合尾页与后置 `Tables` / `Figures` 章节，支持多页换行 APA 作者-年份文献计数。
4. **补充材料归档与九分面验收**：
   - 委托 [paper-fetch-skill](https://github.com/xionghaibin2025/my-agent-skills) 获取补充材料（入口 A 复用归档且以 PDF 分页 + provider markdown 作公式表格校对；入口 B 本地 PDF + `asset_profile=all` 委托补齐）；
   - 九分面验收（`overall` / `identity` / `coverage` / `pagination` / `figure` / `formula` / `refs` / `asset` / `output`），缺页、缺整页图、断链或配对率 <98% 直接打回修复。

## 安装

依赖：Python 3.10+，`pip install pymupdf pillow`（**HTML 引擎 `render_html.py` 仅使用 Python 标准库，零额外第三方包**）；可选上游 `paper-fetch-skill`（未安装时自动降级为仅本地 PDF）。

```bash
# Claude Code / 通用
git clone https://github.com/xionghaibin2025/paper-translate-skill.git ~/.claude/skills/paper-translate-skill

# ZCode / Antigravity
git clone https://github.com/xionghaibin2025/paper-translate-skill.git ~/.zcode/skills/paper-translate-skill
```

## 脚本概览与快速用法

| 脚本 | 功能 | 主要输出 |
|---|---|---|
| `scripts/pdf_structure.py` | 逐页文本、图/表注定位（含 `sfig`/`stable`）、边栏行号检测、DOI 探测、文献与 `refs_only_pages` 估计 | `第NN页.txt`、`结构.json`、`图片盘点.txt` |
| `scripts/render_figures.py` | 300 DPI 渲染法裁图（`FigNN` / `FigSNN` / `EDFig` / `Tab`）+ `--all-pages` 全页参考图 | `FigNN.png`、`FigSNN.png`、`整页/page01..NN.png`、`渲染报告.json` |
| `scripts/chunk_split.py` | 按 PDF 页切分（`--by-page`，含 350 字只读上下文、行号剥离、`figure-only`）或流式兜底（`--input`） | `块NN_原文.md`、`分块清单.json` |
| `scripts/render_html.py` | 零依赖按页双语 HTML 渲染引擎（数学保护、交互式划词标注、KaTeX 双 CDN + 离线降级） | `<论文名>_双语对照.html` |
| `scripts/merge_verify.py` | 合并译文块、调用 `render_html.py`、结构化九分面校验与 `验收.json` 生成 | HTML（及可选 MD）、`验收.json` |

典型命令行流程：

```bash
python scripts/pdf_structure.py paper.pdf --out 工作区/结构
python scripts/render_figures.py paper.pdf --out 图片 --all-pages --preview-dpi 150
python scripts/chunk_split.py --by-page --pages-dir 工作区/结构 --out 工作区/块 --context-chars 350
# （宿主按 块NN_原文.md 逐页生成 块NN_译文.md）
python scripts/merge_verify.py --dir 工作区/块 --out 论文名_双语对照.html \
    --title "论文标题" --doi "10.xxxx/..." --source-pdf paper.pdf
```

常用输出选项：`--format html|md|both`（默认 `html`，`--out *.md` 自动推断 `md`）、`--embed`（Base64 单文件内嵌）、`--theme light|eyecare|sepia|dark`、`--mode bilingual|zh`。更多细节见 [`scripts/代码说明.md`](scripts/代码说明.md) 与 [`references/`](references/)。

## 验证摘要

- **基准零回归（GMD 17p & GROWL 13p）**：v2.0 对全部 11 张既有基准插图实现 `mean_abs_diff == 0.0` 逐像素零回归；`refs_only_pages`（GROWL `[12]` 排除混合尾页 p11/p13，GMD `[14..17]`）、5 项故障注入及公式保护单元测试全通过。
- **真实投稿全流程实测（v5 主文 32p + 补充材料 52p）**：完整跑通 `Fig01..Fig09`、`FigS01..FigS34`（含 Word 空首行图注修正后的 `FigS01`/`FigS34` 完整保留底栏图例）、8 个 `figure-only` 纯图页、多列 `Table 1–5`/`Table S1–S5` 横向滚动、Edge headless KaTeX 排版、4 色高亮 + `B`/`U` + Word 式 `💬 批注` / `💬N` 角标 / `导出 AI 清单 (MD)` 跨公式标注以及三层持久化恢复。完整记录见 [验证记录.md](./验证记录.md)。

## 限制

- 图注位于图上方或侧方的少数老版式需 `--coords` 手工坐标覆盖；
- 纯扫描位图 PDF（无文本层）不支持自动提取流程；
- KaTeX 在线排版需外网访问 CDN，离线阅读自动平滑降级为等宽公式源码框（零报错、正文完整可读）。

## License

MIT
