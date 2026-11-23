# 截图规范与对照验收

## 基本命令与双轨职责

```bash
python scripts/render_figures.py <PDF> --out <论文产物目录>/图片 --all-pages [--figs 1,2,5] [--ed] [--tables] \
    [--dpi 300] [--names '{"1": "Fig01_描述", "S1": "FigS01_描述"}'] [--coords 坐标覆盖.json] [--preview-dpi 150]
```

- **渲染范围**：默认全渲正文图（`fig` → `FigNN.png`）与补充图（`sfig` → `FigSNN.png`，300 DPI 去白边）；`--ed` 附 `EDFigNN.png`；`--tables` 附表格（`TabNN.png`/`TabSNN.png`，同号拆页自动防覆盖）。`--names`/`--coords` 补充图支持 `"S1"` 或 `"1"` 键。
- **`--all-pages`（HTML 必传）**：渲染全部 `1..N` 页至 `图片/整页/page01..NN.png` 并记录 `page_count`、`all_pages_rendered: true`（不传仅渲涉图页）。`--preview-dpi`：`150` 默认；`200` 适于细小行号/密集标注；`120` 仅 `--embed` 超 15 MB 瘦身；`0` 禁用（HTML 流程禁设 0）。
- **双轨职责**：`整页/page01..NN.png` 兼作验收证据（勿删）与 HTML **左栏默认英文原页图**（保留原排版/行号，可切换英文文本）；右栏内嵌 `FigNN_描述.png`/`FigSNN.png`（附 `*图 N：...*`/`*附图 SN：...*`），两者均支持灯箱放大。

## 渲染法六条版式规则（脚本内置，勿绕过）

1. **图注识别与前导空行修正**：匹配 `Fig. N` / `Figure N` / `Extended Data Fig. N` / `(Supplementary )?Fig(ure). SN` / `Supplementary Fig(ure). N` 且非空白行宽 >150 磅。`find_captions` 基于 `dict` 跳过 Word 图注块顶部空白行重算紧凑 `y0`，防止紧邻图注的底行图例/子图标签被裁。
2. **竖直条带**：上一图注底（或页顶装饰下缘）至本图注顶；`idx == 0` 首个位图上方若有 `"Figures"`/`"Supplementary Figures"` 标题或前页溢出图注残行，自动下移 `top` 避开。
3. **水平范围与边栏行号排除**：条带内位图 + 矢量（去通栏细线/页缘竖线）+ 非正文文字包络外扩 25 磅；检出左侧递增行号（`>= 8` 个、`x1 < 68`、宽 `< 35`）时，`content_bbox` 跳过行号并夹紧左界（无行号页不触发，不误伤刻度）。
4. **单栏约束**：图注旁有正文段落块时约束至图注栏 ±12 磅、外扩 4 磅。
5. **跨页版式**：图注在页顶（`y0 < 150` 且非首页）时仅取上页**末图注底缘以下**图形包络（防粘前图）；纯图上页无页脚时下界放宽至 `min(page_height, gb.y1 + 6)` 保全底栏标尺/图例。
6. **页顶装饰**：自动检测页眉细线/刊头色带/文本页眉下缘。

命令行覆盖（`--caption-min-width`、`--page-top`、`--page-top-caption`、`--x-pad`）自动写入 `渲染报告.json` `overrides`。

## 坐标覆盖、对照验收与边界

- **`--coords` 回退**：`{"3": {"page": 7, "rect": [60, 251, 560, 572]}, "S1": {"page": 6, "rect": [55, 60, 555, 321]}}`（PDF 磅，须量测自整页图并记入报告）。
- **逐图验收（必做）**：对照 `整页/pageNN.png` 核查图号、多面板、轴标/底行图例、无题注/页眉/行号混入与无截断（300 DPI 常规宽 ≥1200 px，<600 px 需回查），回填 `checked`；缺陷图标 `figure_suspect`。
- **表格与已知边界**：`--tables` 定位 `Table N`（`table` → `TabNN`）与 `(Supplementary )?Table SN` / `Supplementary Table N`（`stable` → `TabSNN`）下方条带；图注在上方/侧方直接 `--coords`；横向/旋转页按原坐标系渲染配灯箱核对；扫描件转 `source_unusable`。
