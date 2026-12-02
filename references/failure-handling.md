# 失败处理与降级决策表

先查表再行动；同问题最多重试一次且须改变输入/参数，禁原样重跑。

| 症状 | 首选处置 | 降级路径 | BLOCKING 条件 |
|---|---|---|---|
| PDF 损坏 / 页数 0 / 无文本层 | 经 paper-fetch 重获（已知 DOI 成功率高） | 失败 → `source_unusable` | 重获失败 |
| 图注定位 < 正文最大图号 | 降 `--caption-min-width` 重跑；仍缺量整页坐标 `--coords` 覆盖（补充图用 `"S1"`） | 坐标覆盖交付并注明 | 坐标无法确定 |
| 缺面板/截断/混题注或底行图例 | 确认新版跳过空白首行的 `find_captions`；调 `--page-top`/`--x-pad` 或 `--coords` 重渲 | 标 `figure_suspect`、暂不链（可注看整页图），记 degraded | 多数图失败 |
| 范围吃进旁栏或左侧行号 | 确认规则 4 与边栏行号排除（`x1 < 68`）；`--coords` 收窄左右边界 | — | — |
| 跨页图粘前图/纯图底被裁 | 调 `--page-top-caption`，确认 Rule 5 截前图注上界并放宽纯图下界 | `--coords` 手工指定坐标 | — |
| 块号缺失 / 多余块 | `merge_verify` 退出码 2 点名；补译或清理重跑 | — | 用户放弃该块 |
| 缺 `<!-- page: N -->` / `missing_pages` | 补齐首行页码标记或补译缺页后重跑 `merge_verify` | 判"需修复"，禁交付 | 用户跳过某页 |
| 缺整页图 `missing_page_images` | 确认 `render_figures.py` 传 `--all-pages` 且 `--preview-dpi > 0`，补渲并核 `--pages-img-dir` | `paged=true` 判"需修复" | PDF 页损坏 |
| `html_broken_links` / 中文路径失效 | 核 `图片/`、`图片/整页/` 相对路径与大小写；用 `render_html.py` 或 `--embed` 重跑 | `--embed` 单文件（>15 MB 用 `--preview-dpi 120`） | — |
| KaTeX CDN 不可达 / 离线 | 检查双 CDN（BootCDN → jsDelivr）是否被拦截 | 内置降级：等宽底纹框 + "离线公式源码模式"，零报错可交付 | — |
| 保存含标注 HTML 异常/丢标注 | 勿用 Ctrl+S 覆盖；观察顶栏琥珀色「未导出」徽标，优先点「导出 AI 修订包 (MD/JSON)」或「保存含标注 HTML」（回写尾置 `#pts-saved-annotations`） | 导出 JSON 在原版抽屉导入或交 `extract_annotations.py` 提取 | — |
| `extract_annotations.py` 返回退出码 `3`（`empty_source`，批注与总评均为空） | 检查用户是否误发未点「保存含标注 HTML」的原 HTML（标注仍留在浏览器 `localStorage`）；请用户回浏览器点击「导出 AI 修订包 (MD/JSON)」或「保存含标注 HTML」再发 | — | 确认用户确无任何批注 |
| `extract_annotations.py` 返回退出码 `4`（`filtered_empty`，原始有高亮但筛选后为 0） | 默认降噪仅提标删/替换/批注/标签/总评；若需读取纯阅读高亮加 `--include-highlights`，或核对 `--tag` 拼写后重跑 | — | — |
| 入口 A 无 PDF（`paged=false`） | 先查是否漏下 PDF，能补则补齐走按页模式 | `chunk_split.py --input 底本.md` 出无分页章节 HTML（`paged=false`），标 degraded | 无 PDF 且无 md → `source_unusable` |
| 横向页或宽表撑破分栏 | 依据 `page_size` 适配；多列表用 GFM 管道表放 `>` 外由 `.table-wrap` 滚动（细节小用 `--preview-dpi 200`） | 灯箱/单页翻页配合缩放并在说明注明横页码 | — |
| `figure-only` 误预警/低配对/断链 | 保留 `<!-- page-hint: figure-only -->` 且无多余 `>`；按 `merge_verify` 孤立/断链清单修正 | — | — |
| 公式重建失败 | 保留原文行 + "公式未重建"计入 `formula` | 对照 `底本.md` 重提；仍败用 BabelDOC 作参考底稿（不交付） | — |
| 补充材料/paper-fetch 失败 | 沿用 `asset_failures[*].reason` 或本地 PDF 继续全流程 | `asset` 记未获取，整体 degraded | 无 PDF 且无 paper-fetch |
| 覆盖冲突 / 磁盘编码异常 | 旧件移 `工作区/旧版/`；中文写失败改用 ASCII 临时目录再移动 | — | 未授权覆盖 / 持续失败 |

## 禁止事项

- 禁以 `extract_image` 位图替代渲染法交付；禁未对照整页图即标 `checked: true`。
- 禁将 `context-prev-tail`/`context-next-head` 译入当前页；禁把含致谢/代码声明/独立 `Tables`/`Figures` 页误标 `refs-only`。
- 禁删英文凑配对率；禁在 `missing_pages`/`missing_page_images`/`html_broken_links` 非空时放行。
- 禁略去降级项；渲染报告、验收 JSON、说明文件三处降级描述须一致。
