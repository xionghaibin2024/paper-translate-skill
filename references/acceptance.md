# 统一验收与报告

脚本跑完不等于成功；交付前须核对 `验收.json` 与实际文件，按九个分面如实报告（降级禁升级）。

## 九个分面

| 分面 | 必查事实 | 取值来源 |
|---|---|---|
| `overall` | `complete / degraded / failed / 待用户` | 其余分面汇总（`overall_pre` 仅脚本预判） |
| `identity` | DOI/标题与源 PDF（或 paper-fetch 身份）一致 | `验收.json` + 顶栏 / front matter |
| `coverage` | `>` 块:中文段落配对率（≥98%，`figure-only` 不扣分）、章节覆盖 | `merge_verify` 统计 |
| `pagination` | `expected_pages`、`translated_pages`、`missing_pages=[]`、`missing_page_images=[]`、`html_broken_links=[]`、`total_en_words`（去行号）、`total_cn_chars` | `验收.json` `pagination`（MD-only `enabled: false`） |
| `figure` | 图号对应（`Fig`/`FigS`/`EDFig`）、断链=0、逐图对照记录 | `merge_verify` + `渲染报告.json` |
| `formula` | `$$` / `$...$` 公式数、"待确认"数 | `merge_verify` 统计 |
| `refs` | 文献条数 vs 原文（已按 `Tables`/`Figures`/致谢等截断，支持 APA 计数；混合页未漏译） | `merge_verify` + 宿主计数 |
| `asset` | 补充材料归档状态与缺失清单 | paper-fetch / 入口 A 清单 / 入口 B 状态 |
| `output` | 交付件（HTML/可选 MD）与 `.说明.md` 一一对应且路径有效 | 目录核对 |

**门槛**：`coverage` <98%（双语）、`broken_links` 非空，或 `missing_pages`/`missing_page_images`/`html_broken_links` 非空 → 判 **需修复**（[failure-handling.md](failure-handling.md)），禁交付。待确认公式 >0、缺补充材料、坐标覆盖、`figure_suspect`、文献节选、`paged=false` 或独立补充材料无 References 节 → 标 `degraded`（`overall` 不得报 `complete`）。

## 语义与 HTML 视觉交互核验

1. **语义抽检**：抽 1–2 页对照原文，无串段漏句、无上下文注释误译、混合尾页/图表页正文未漏译、插图位置与底本信息一致。
2. **HTML 抽检（`--format html`/`both` 必查）**：
   - **左栏切换与 `figure-only`**：默认 `整页/pageNN.png`，切换英文文本非空且无行号残余；`figure-only` 左栏显 `(纯插图页，无正文文本)`、右栏显 `独立插图页（图注见下页）`。
   - **公式与离线**：在线 KaTeX 渲染完整；断网降级等宽底纹框并提示"离线公式源码模式"。
   - **跨页与宽表**：跨页处显 `↖ 接上页…`/`↘ 续下页…`；宽表在 `.table-wrap` 内横向滚动不撑破分栏。
   - **插图与灯箱**：`FigNN_*.png`/`FigSNN.png` 清晰附中文图注，原页图与插图均可点击开灯箱。
   - **统计与主题**：页头显 `原文 X 词 · 译文 Y 字`；滚动/翻页与 4 套主题（含 `eyecare`）无截断。
   - **划词标注、批注与持久化**：选正文或跨 KaTeX 公式弹出 4 色高亮 / `B` / `U` / `💬 批注` / 清除（不破坏 `Ctrl+C` 与公式 DOM）；文字批注生成 `💬N` 角标并支持悬停预览与编辑；`标注 (N)` 抽屉「有批注」筛选及跨页/切栏跳转正常；`localStorage`、「保存含标注 HTML」（写入 `<script id="pts-saved-annotations">` 并重开恢复）、JSON 导入导出、「复制 AI 批注」/「导出 AI 清单 (MD)」及打印保色均正常。

## 最终报告模板

```
<论文名>：overall=<结论>
  产物：<双语HTML路径>（附可选 MD 路径）（共 P 页 · 原文 E 词 · 译文 C 字，配对率 x/x，公式 N 处[待确认 M]，文献 N 条）
  分页对齐：期望 P 页 / 已译 P 页，整页图缺失 0，HTML 断链 0 [或降级：paged=false 章节模式]
  截图：N 张全部对照验收通过 / 其中 K 张为坐标覆盖
  补充材料：已归档 M 个文件 / 未获取（原因）
  降级项：<列表，无则省略>
```

批量附 `进度.json` 汇总表；后续局部修复按预设 4 续跑。
