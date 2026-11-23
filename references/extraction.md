# 文本、公式与参考文献提取

## 文本底本选择与双源协同

1. **PDF + provider markdown（入口 A 双源 / 入口 B 顺带返回）**：**PDF 为 1:1 分页边界与整页渲染权威**（`pdf_structure.py` + `chunk_split.py --by-page`）；markdown 存为 `工作区/结构/底本.md` 作**复杂公式与跨栏表格交叉校对底本**。
2. **仅本地 PDF**：用 `pdf_structure.py` 逐页 `第NN页.txt`（`get_text("text")`）按 `--by-page` 切分，缺失数学排版结合上下文与整页图重建。
3. **仅 provider markdown（入口 A 无 PDF 降级）**：存为 `底本.md` 走 `chunk_split.py --input 工作区/结构/底本.md` 流式切分，产出无分页章节 HTML（`paged=false`）并标降级。
4. 禁以 `extract_image` 位图充当文本来源。

## 逐页清理与按页切分

- **默认 `--by-page`**：宿主译每块时顺手去该页页眉/页脚/页码与版权广告行，**严禁拼整段打乱 PDF 页边界**。仅 `--input` 兜底模式先合并全文清理再切块。
- **`chunk_split.py --by-page --pages-dir <工作区>/结构 --out <工作区>/块 [--context-chars 350]`**：1 页 1 块 `块NN_原文.md`，含首行 `<!-- page: N / Total -->`、互斥提示行（`<!-- page-hint: refs-only -->` 或 `<!-- page-hint: figure-only -->`）及前后 350 字符只读边界注释 `<!-- context-prev-tail ... -->` / `<!-- context-next-head ... -->`（勿译入本页，`merge_verify.py`/`render_html.py` 会剥离）。
- **边栏行号检测与剥离**：`pdf_structure.py` 检出窄边栏（`x1 < 68` 或右侧窄区、宽 `< 35` 磅）内 `>= 8` 个递增 1–4 位纯数字行，记入 `结构.json`（`has_margin_line_numbers` / `margin_line_numbers`）并从 `en_words` 排除（**不改 `第NN页.txt`**）；`chunk_split.py` 据此从 `块NN_原文.md` 及上下文中剥离（无 `结构.json` 时启用纯文本兜底），`分块清单.json` 记录 `en_words`、`is_refs_only_hint`、`is_figure_only_hint`。

## 页边界衔接、纯插图页与参考文献识别

- **跨页衔接**：句首承接或句末跨页时，在 `块NN_译文.md` 写入 `<!-- cont-from-prev: 简述 -->` / `<!-- cont-to-next: 简述 -->`，HTML 右栏渲染 `↖ 接上页…` / `↘ 续下页…`。
- **`figure-only` 纯插图页**：剥离行号后文本 ≤10 字符且 `raster_images > 0`。译文保留 `<!-- page-hint: figure-only -->`，仅贴 `![](图片/FigSNN.png)` 与简短引导（如 `*本页为 Figure SXX 独立插图页，完整英文图注与中文译文见第 N+1 页。*`），**不写 `>` 引用块**。HTML 左栏英文文本显示 `(纯插图页，无正文文本)`、右栏顶显 `独立插图页（图注见下页）`；`merge_verify.py` 视其为 `"other"` 不扣 `pairing_rate`。其余无 `>` 页左栏自动回退非中文行或 `第NN页.txt`。
- **`refs_only_pages` 排除规则**：`pdf_structure.py` 从文末反扫 `References`/`Literature Cited` 起始页 `start_page`，页 `p` 仅当 (1) `p > start_page` 或标题前无实质正文（忽略页眉/页码/DOI 短行），且 (2) 全页不含 `Acknowledgements`/`Author contributions`/`Competing interests`/`Data/Code availability`/`Appendix`/`Supplementary`/`Additional information`/`Funding`/`Ethics`/`Open Access` 或独立 `Tables`/`Figures`/`Supplementary Tables`/`Supplementary Figures` 标题时才入列（遇后置标题即停止向后标记）。混合尾页与后置图表页正文照译，仅文献条目留英文。
- **`merge_verify.py` 文献计数**：提取参考文献节时在独立 `Tables`/`Figures`/致谢/附录等处截断（防图表引文虚增），支持 `[N]`、`N.` 与多页跨行 APA 作者-年份 `(YYYY).` 计数。

## 公式、参考文献与图表

- **公式**：行内 `$...$`、独立 `$$...$$`（`render_html.py` 先保护代码与数学块防 `_`/`*`/`<`/`>` 误解析）；PDF 碎片须重建，含假设附 `（此处重建含假设：…，待确认）`（>0 最多 `degraded`），禁粘碎片行。
- **参考文献**：原样保留英文；>100 条且未要求全录可节选并写明"节选，原文 N 条"；正文引用标号原样留存。
- **图注与表格**：所属页贴图 + `*图 N：...*`/`*附图 SN：...*`（自动入 `<figcaption>`）。多列复杂表看 `整页/pageNN.png` 重建为 GFM 管道表置 `>` 外（HTML 由 `.table-wrap` 横向滚动）；大表可用 `--tables` 截图（见 [figures.md](figures.md)）。
