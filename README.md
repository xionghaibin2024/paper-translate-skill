# paper-translate-skill

> 论文双语翻译与插图提取技能 —— 把论文 PDF 转成双语对照 Markdown，翻译进程中按图注定位渲染提取每张 figure，并归档补充材料。
>
> Bilingual paper translation skill: turn a paper PDF into an English-quote + Chinese bilingual Markdown, render every figure as a high-resolution crop during the process, and archive supplementary materials.

适用于 ZCode / Claude Code 等 agent 技能体系（含 SKILL.md 状态机契约 + 4 个确定性 Python 脚本）。

## 功能

1. **翻译转 Markdown**：分块 → 宿主翻译（英文引用块 + 中文）→ 合并校验；配对率、断链、公式数、文献数结构化验收；
2. **figure 截图**：渲染法（图注文本块定位条带 → 300 DPI 渲染 → 自动去白边），六条版式自适应规则自动处理 Nature 系、Copernicus 等多种版式，每张截图附带整页对照图作为验收证据；
3. **补充材料归档**：委托 [paper-fetch-skill](https://github.com/xionghaibin2025/my-agent-skills) 获取，两种入口分工——
   - 入口 A（paper-fetch 先行获取）：只复用归档，不再触发下载；
   - 入口 B（自备本地 PDF）：由本技能委托 paper-fetch（`asset_profile=all`）补齐补充材料，顺带返回的 provider markdown 可作为文本底本首选（公式损失最小）。

## 工程契约（借鉴 paper-fetch-skill）

- 十阶段状态机：`身份核验 → 资产准备 → 结构提取 → 图渲染 → 截图对照验收 → 分块 → 翻译 → 合并校验 → 验收 → 报告`
- BLOCKING 白名单：仅 5 类情况暂停问用户，其余自主推进或按决策表降级
- 统一验收八分面：overall / identity / coverage / figure / formula / refs / asset / output
- "完成 ≠ 成功"：`待确认`公式 >0、断链 >0、配对率 <98% 都不能报 complete

## 安装

依赖：Python 3.10+，`pip install pymupdf pillow`；可选上游 paper-fetch-skill（未安装时自动降级为"仅本地 PDF"，补充材料功能不可用）。

```bash
# Claude Code / 通用
git clone https://github.com/xionghaibin2025/paper-translate-skill.git ~/.claude/skills/paper-translate-skill

# ZCode
git clone https://github.com/xionghaibin2025/paper-translate-skill.git ~/.zcode/skills/paper-translate-skill
```

## 使用

对 agent 说："把这篇论文翻译成双语对照 Markdown 并提取插图"，或给出 PDF 路径/DOI。技能按 SKILL.md 状态机推进；四个脚本亦可独立使用：

| 脚本 | 功能 | 输出 |
|---|---|---|
| `scripts/pdf_structure.py` | 逐页文本、图注定位、位图盘点、DOI 探测、文献节估计 | `第NN页.txt`、`结构.json`、`图片盘点.txt` |
| `scripts/render_figures.py` | 渲染法截图（六条版式规则 + 坐标覆盖 fallback） | `FigNN.png`、`整页/pageNN.png`、`渲染报告.json` |
| `scripts/chunk_split.py` | 按段落边界分块（~6000 字符） | `块NN_原文.md`、`分块清单.json` |
| `scripts/merge_verify.py` | 合并译文块 + 结构化校验 | `<论文名>_双语对照.md`、`验收.json` |

## 验证

对两份真实论文 PDF（Nature 系 Scientific Data、Copernicus GMD 两种版式）测试：自动模式渲染的 10 张 figure 与人工校准后逐图目视验收的交付图对比，**9 张逐像素一致（diff=0.00）、1 张为内容超集（底部多 6px 边距）**——即自动版式规则完整复现了专家校准结果。完整测试细节见 [验证记录.md](./验证记录.md)。

## 限制

- 图注在图上方/侧方的少数版式需 `--coords` 手工坐标覆盖；
- 扫描件（无文本层 PDF）不支持自动流程；
- 公式 LaTeX 重建依赖宿主模型；provider markdown 底本可显著减少重建量。

## License

MIT
