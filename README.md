# paper-translate-skill

> 论文双语翻译与插图提取技能（v3.1）—— 默认把论文 PDF 或 Markdown 转成**按原 PDF 页 1:1 对照（或流式自动分节）的双语 HTML 阅读器**（支持左栏原页图/可选英文文本切换、逻辑块级中英配对、KaTeX 公式排版、Word 式审阅三件套与 7 项快捷标签、宏观总评、默认降噪 AI 修订包导出、一键「保存含标注 HTML」、零依赖批注反向提取，以及**可一键隐藏的「上轮修改位置」只读参考层**），同时支持 Markdown / 双格式输出，并在过程中按图注定位渲染提取每张正文图与补充图截图、归档补充材料。
>
> Bilingual paper translation skill (v3.1): converts academic PDFs or Markdown into a **1:1 PDF-paged (or flowing sectioned) bilingual HTML reader** by default (with original PDF page image / selectable English text toggle, logic-block EN-CN pairing, KaTeX math rendering, Word-style review suite with red strikethrough / structured replacement / 7 quick tags / macro comments, noise-filtered AI revision pack export, one-click annotated HTML export, zero-dependency annotation extraction, and a **toggleable read-only "previous revision location" overlay**), while supporting Markdown / dual output, high-DPI figure & supplementary figure rendering, and supplementary material archival.

适用于 Antigravity / ZCode / Claude Code 等 agent 技能体系（含 `SKILL.md` 状态机契约、`references/*.md` 规范与 `scripts/` 7 个确定性 Python 脚本）。

## 核心特性（v3.1）

1. **按原 PDF 页 1:1 对照 + 流式自动分节双模式（默认 HTML 主交付）**：
   - **左栏（英文原页/原文）**：PDF 分页模式下默认展示 150/200 DPI 原 PDF 整页渲染图（保留原刊排版、公式与行号），支持全局与单页一键切换为可选中英文文本；无 PDF 时自动切换为流式分节双语对照模式；
   - **右栏（中文译文）**：中文译文、重构 GFM 管道表（`.table-wrap` 横向自适应滚动防撑破分栏）、四级插图绑定内嵌 300 DPI 高清插图（支持 `FigNN` / `FigSNN` / `EDFig` / `Tab` 多变体文件名，点击支持灯箱放大）、跨页断句衔接提示（`↖ 接上页…` / `↘ 续下页…`）、以及纯插图页（`figure-only`）与纯参考文献页（`refs-only`）自动识别；
   - **逻辑块级中英配对与排版增强**：v3.0 为左右栏同逻辑单元分配一致的 `data-pair-id`、`data-block-kind` 与公式原始 `data-tex` 属性；修复流式无分页模式双 H1 问题（保留真实总标题且零空壳节/零「页」字错标）；`docId = {seriesId}_{contentHash}` 实现跨日稳定隔离与同日防碰撞；支持连续滚动/单页翻页（`←`/`→` 快捷键）、目录抽屉、字体缩放、4 套主题（`学术白 light` / `护眼绿字 eyecare` / `暖纸柔光 sepia` / `深色夜间 dark`）、390px 窄屏响应式、EN/CN 统计与 KaTeX 双 CDN 加载及离线等宽公式源码降级。
2. **Word 式审阅三件套 + 宏观总评 + 7 项快捷标签**：
   - **行内审阅**：选中正文或公式弹出浮动工具条，支持 **4 色高亮（浅黄/浅蓝/浅红/浅绿）+ 加粗 `B` + 下划线 `U` + 红色删除线 `S` + 结构化「替换为」输入框 + 批注 + 清除**，并内置 **7 项快捷标签**（`改写 / 错别字 / 核数 / 图注 / 引文 / 删减 / 译文`）；
   - **草稿态编辑与零污染公式**：草稿态编辑提交彻底根治取消标注时的幽灵高亮，解除导出文本截断限制；KaTeX 公式作为原子单元参与标注，块级公式角标、替换与拟删除徽标外置兄弟容器，在线/离线零污染；
   - **宏观总评与抽屉筛选**：顶栏与各页/节头支持添加**全文 / 本页 / 本节宏观总评**（`generalComments[]`，schema `version: 2` 向下兼容 v1）；侧滑抽屉支持按颜色、样式、标签、`修订指令`与`有批注`筛选及跨栏定位。
3. **人机解耦双轨交接与防丢保护**：
   - **主路径（降噪 AI 修订包）**：一键复制或导出**默认降噪的 AI 修订包**（`.md` / `.json`），默认排除纯阅读高亮，完整保留英文配对原段 `pairEn`、上下文、章节定位与元素类型，直接交付 AI 精准改写；
   - **兜底路径（尾置保存与无头提取）**：一键「保存含标注 HTML」将状态以 JSON 尾置写入 `</body>` 末尾，配合顶栏「未导出」/「未导出（缓存已满）」可见预警、`beforeunload` 离开防丢提示与剪切板受限非阻塞提示；配套新增零依赖脚本 **`scripts/extract_annotations.py`**，支持尾 256 KB 毫秒级快读（自动回退兼容 v2.0/v2.1 旧模板与超大批注），按严格 `0/2/3/4` 退出码无头提取 AI 修订包。
4. **高精度渲染法截图与投稿稿件增强**：
   - 默认同时提取正文图 `FigNN.png` 与补充图 `FigSNN.png`（`sfig`），支持 `--ed`（`EDFigNN`）与 `--tables`（`TabNN` / `TabSNN`）；
   - 六条版式自适应规则自动处理单栏/通栏、页顶装饰与跨页版式，跳过 Word 导出图注顶部空行（防止紧邻图注的底行图例/子图标签被裁），并自动排除审稿版左侧边栏递增纯数字行号（`x1 < 68`）对 `en_words`、`块NN_原文.md` 及裁剪水平包络的干扰；
   - `refs_only_pages` 排除含 `Acknowledgements` / `Code availability` 等的混合尾页与后置 `Tables` / `Figures` 章节，支持多页换行 APA 作者-年份文献计数。
5. **补充材料归档与九分面验收**：
   - 委托 [paper-fetch-skill](https://github.com/xionghaibin2024/my-agent-skills) 获取补充材料（入口 A 复用归档且以 PDF 分页 + provider markdown 作公式表格校对；入口 B 本地 PDF + `asset_profile=all` 委托补齐）；
   - 九分面验收（`overall` / `identity` / `coverage` / `pagination` / `figure` / `formula` / `refs` / `asset` / `output`），缺页、缺整页图、断链或配对率 <98% 直接打回修复。

## 安装

依赖：Python 3.10+，`pip install pymupdf pillow`（**HTML 引擎 `render_html.py` 与批注提取脚本 `extract_annotations.py` 仅使用 Python 标准库，零额外第三方包**）；可选上游 `paper-fetch-skill`（未安装时自动降级为仅本地 PDF）。

```bash
# Claude Code / 通用
git clone https://github.com/xionghaibin2024/paper-translate-skill.git ~/.claude/skills/paper-translate-skill

# ZCode / Antigravity
git clone https://github.com/xionghaibin2024/paper-translate-skill.git ~/.zcode/skills/paper-translate-skill
```

## 脚本概览与快速用法

| 脚本 | 功能 | 主要输出 |
|---|---|---|
| `scripts/pdf_structure.py` | 逐页文本、图/表注定位（含 `sfig`/`stable`）、边栏行号检测、DOI 探测、文献与 `refs_only_pages` 估计 | `第NN页.txt`、`结构.json`、`图片盘点.txt` |
| `scripts/render_figures.py` | 300 DPI 渲染法裁图（`FigNN` / `FigSNN` / `EDFig` / `Tab`）+ `--all-pages` 全页参考图 | `FigNN.png`、`FigSNN.png`、`整页/page01..NN.png`、`渲染报告.json` |
| `scripts/chunk_split.py` | 按 PDF 页切分（`--by-page`，含 350 字只读上下文、行号剥离、`figure-only`）或流式兜底（`--input`） | `块NN_原文.md`、`分块清单.json` |
| `scripts/revision_diff.py` | 零依赖上轮修改位置比对引擎（跨页断句缝合 + 词元短间隔桥接 + UTF-16 偏移对齐 + 图表 SHA-256 / 表格 / 公式 Diff + 可选旧批注未改处锚点） | `#pts-revision-diff` JSON 载荷（内嵌供前端渲染） |
| `scripts/render_html.py` | 零依赖按页/流式双语 HTML 渲染引擎（逻辑块配对、公式保护、Word 式审阅三件套、宏观总评、可隐藏上轮修改痕与降噪 AI 修订包） | `<论文名>_双语对照.html` |
| `scripts/merge_verify.py` | 合并译文块、调用 `render_html.py`（支持透传源稿/阶段/分节元数据及 `--prev`/`--prev-annotations`）、结构化九分面校验与 `验收.json` 生成 | HTML（及可选 MD）、`验收.json` |
| `scripts/extract_annotations.py` | 零依赖批注反向提取（尾 256 KB 毫秒级快读 + 自动回退兼容 v2.0/v2.1 旧模板、默认降噪与 `--tag` 筛选） | 结构化 `AI修订包`（`.md` / `.json` / stdout） |

典型命令行流程：

```bash
python scripts/pdf_structure.py paper.pdf --out 工作区/结构
python scripts/render_figures.py paper.pdf --out 图片 --all-pages --preview-dpi 150
python scripts/chunk_split.py --by-page --pages-dir 工作区/结构 --out 工作区/块 --context-chars 350
# （宿主按 块NN_原文.md 逐页生成 块NN_译文.md）
python scripts/merge_verify.py --dir 工作区/块 --out 论文名_双语对照.html \
    --title "论文标题" --doi "10.xxxx/..." --source-pdf paper.pdf \
    [--source-md paper.md --stage draft --section-map sections.json] \
    [--prev 上一版_双语对照.html --prev-annotations 上轮_annotations.json]

# 人类审读后保存 *_已标注.html 或导出 *_annotations.json，无头提取 AI 修订包：
python scripts/extract_annotations.py 论文名_双语对照_已标注.html --format md --out AI修订包.md
```

`extract_annotations.py` 支持 `--include-highlights`（包含纯阅读高亮）、`--tag <标签>`（可重复筛选）及 `--format md|json|both`，退出码语义：`0` 有修订 / `2` 输入损坏或非法参数 / `3` 源无批注与总评 / `4` 存在高亮但筛选后为空。

常用输出选项：`--format html|md|both`（默认 `html`，`--out *.md` 自动推断 `md`）、`--embed`（Base64 单文件内嵌）、`--theme light|eyecare|sepia|dark`、`--mode bilingual|zh`。更多细节见 [`scripts/代码说明.md`](scripts/代码说明.md) 与 [`references/`](references/)。

## 验证摘要

- **v2.0 基准零回归（GMD 17p & GROWL 13p）**：全部 11 张既有基准插图实现 `mean_abs_diff == 0.0` 逐像素零回归；`refs_only_pages`（GROWL `[12]` 排除混合尾页 p11/p13，GMD `[14..17]`）、5 项故障注入及公式保护单元测试全通过。
- **真实投稿全流程实测（主文 32p + 补充材料 52p）**：完整跑通 `Fig01..Fig09`、`FigS01..FigS34`（保留底栏图例）、8 个 `figure-only` 纯图页、多列与补充表格横向滚动、Edge headless KaTeX 排版及多页交互持久化恢复。
- **v3.0 升级实测**：
  - 全部 6 个脚本通过 `py_compile` 与内嵌前端脚本 `node --check`，零语法错误；
  - 自动化回归 **78 / 78 通过**（覆盖 6 份真实投稿中间稿 101 张真实插图零错绑、流式双 H1 修复、`docId` 跨日稳定性与同日防碰撞、三代模板 `extract_annotations.py` 兼容提取及安全/边界抗毁）；
  - 实机 Microsoft Edge Headless CDP **20 / 20 实机验收通过**，零控制台错误（覆盖在线/离线 KaTeX 双态、Word 审阅三件套、7 项快捷标签、全文/章节总评弹窗、保存重载无损水合、缓存满额预警与复制失败保护、4 套主题与 390px 移动端布局）。
- **v3.1 上轮修改位置参考层升级实测**：
  - 新增零依赖 `scripts/revision_diff.py`，7 个脚本全过 `py_compile` 与 `node --check`；启用 `--prev` / `--prev-annotations` 时静态 `<main>` 字节零污染、`tail_256kb` 尾置快通不变量不变，顶栏提供一键显示/隐藏（`localStorage` 记忆、`?rev=0|1` 支持、打印自动隐藏）与 `‹/›` 可见栏去重导航，悬停仅展示改前原文/已删片段（0 旧批注正文泄露）；
  - 专项单测 **27 / 27 PASS**、存量回归 **78 / 78 PASS**、新版 Edge CDP **12 / 12 PASS**、存量 Edge CDP **20 / 20 PASS**、零上下文独立对抗盲测 **60 / 60 PASS**（Python 39 + 离线 Edge CDP 21，涵盖跨页断句缝合、非 BMP Unicode UTF-16 偏移、`<li>` 边界隔离、GFM 表格增删行列与大小写变更、XSS 转义与坏输入 fail-closed 退出码 `2`）。完整记录见 [验证记录.md](./验证记录.md)。

## 限制

- 图注位于图上方或侧方的少数老版式需 `--coords` 手工坐标覆盖；
- 纯扫描位图 PDF（无文本层）不支持自动提取流程；
- KaTeX 在线排版需外网访问 CDN，离线阅读自动平滑降级为等宽公式源码框（零报错、正文完整可读）。

## License

MIT
