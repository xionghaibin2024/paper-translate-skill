# -*- coding: utf-8 -*-
"""chunk_split.py — 翻译分块（paper-translate-skill 阶段 6）。

支持两种分块模式：
1. 流式分块（默认）：把清理后的全文按段落边界切成 ~6000 字符的原文块；
2. 逐页分块（--by-page）：读取 pdf_structure.py 输出的 第NN页.txt（及可选 结构.json），
   每页输出 块NN_原文.md，附带页码标记、纯参考文献页提示与前后页只读上下文边界。

宿主翻译时写同号译文块 块NN_译文.md（英文引用块 + 中文），再交 merge_verify.py 合并。

用法：
  python chunk_split.py --input <全文.txt 或 底本.md> --out <块目录> [--size 6000]
  python chunk_split.py --by-page --pages-dir <结构目录> --out <块目录> [--context-chars 350]

输出：
  <out>/块01_原文.md …    原文块（UTF-8）
  <out>/分块清单.json      分块元数据与覆盖范围

规则：流式模式按空行分段，累计不超过 --size，单超长段不截断；逐页模式每页一块并保留边界上下文。
依赖：Python 3.10+，无第三方依赖。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

EN_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")


def _escape_html_comment(text: str) -> str:
    """防止文本内的 `-->` 提前闭合 HTML 注释。"""
    return text.replace("-->", "- ->")


def _strip_exact_margin_lines(text: str, margin_nums: list[int]) -> str:
    """按结构文件记录的边栏行号序列，逐行精确剔除独立数字行。"""
    if not margin_nums:
        return text
    out_lines: list[str] = []
    idx = 0
    n = len(margin_nums)
    for ln in text.splitlines():
        s = ln.strip()
        if idx < n and s.isdigit() and int(s) == margin_nums[idx]:
            idx += 1
            continue
        out_lines.append(ln)
    return "\n".join(out_lines)


def _strip_sequential_margin_lines_text(text: str) -> str:
    """无结构文件时的纯文本兜底：仅当存在 >=8 个大致递增的独立 1-4 位数字行时剔除。"""
    lines = text.splitlines()
    digit_indices: list[tuple[int, int]] = []
    for li, ln in enumerate(lines):
        s = ln.strip()
        if re.match(r"^\d{1,4}$", s):
            digit_indices.append((li, int(s)))
    if len(digit_indices) < 8:
        return text
    vals = [v for _, v in digit_indices]
    inc = sum(1 for a, b in zip(vals, vals[1:]) if 0 < b - a <= 5)
    if inc < max(6, int(0.7 * (len(vals) - 1))):
        return text
    drop_set = {li for li, _ in digit_indices}
    return "\n".join(ln for li, ln in enumerate(lines) if li not in drop_set)


def _split_streaming(args: argparse.Namespace) -> None:
    text = Path(args.input).read_text(encoding="utf-8-sig")
    paras = [p.strip() for p in re_split(text) if p.strip()]
    oversized = [len(p) for p in paras if len(p) > 2000]
    if oversized:
        print(f"警告：{len(oversized)} 个段落超过 2000 字符（最长 {max(oversized)}），"
              f"输入很可能未按空行分段（如 get_text 逐页原文直拼）。"
              f"请先按 references/extraction.md 清理段落结构，否则翻译块边界会切在页/段中间。")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    chunks, cur, cur_chars = [], [], 0
    for p in paras:
        if cur and cur_chars + len(p) + 2 > args.size:
            chunks.append(cur)
            cur, cur_chars = [], 0
        cur.append(p)
        cur_chars += len(p) + 2
    if cur:
        chunks.append(cur)

    manifest = []
    offset = 0
    for i, paras_ in enumerate(chunks, start=1):
        body = "\n\n".join(paras_)
        f = out / f"块{i:02d}_原文.md"
        f.write_text(body, encoding="utf-8")
        manifest.append({"chunk": i, "file": f.name, "chars": len(body),
                         "paragraphs": len(paras_),
                         "char_range": [offset, offset + len(body)]})
        offset += len(body)
        print(f"{f.name}  {len(body)} chars  {len(paras_)} paras")

    joined_len = len("\n\n".join("\n\n".join(c) for c in chunks))
    (out / "分块清单.json").write_text(json.dumps(
        {"input": str(Path(args.input)), "size_target": args.size,
         "total_chars": joined_len, "chunks": manifest},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"chunks={len(chunks)} total_chars={joined_len}")


def _split_by_page(args: argparse.Namespace, ap: argparse.ArgumentParser) -> None:
    if not args.pages_dir:
        ap.error("启用 --by-page 时必须提供 --pages-dir")
    pages_dir = Path(args.pages_dir)
    if not pages_dir.is_dir():
        ap.error(f"--pages-dir 不存在或不是目录: {pages_dir}")

    page_entries: list[tuple[int, Path]] = []
    for p_path in pages_dir.glob("第*页.txt"):
        m = re.search(r"第(\d+)页\.txt", p_path.name)
        if m:
            page_entries.append((int(m.group(1)), p_path))
    page_entries.sort(key=lambda item: item[0])
    if not page_entries:
        ap.error(f"目录中未找到 第NN页.txt: {pages_dir}")

    refs_only_pages: set[int] = set()
    en_words_by_page: dict[int, int] = {}
    raster_images_count: dict[int, int] = {}
    margin_nums_by_page: dict[int, list[int]] = {}
    struct_path = pages_dir / "结构.json"
    if struct_path.is_file():
        struct_data = json.loads(struct_path.read_text(encoding="utf-8-sig"))
        refs_only_pages = set(
            int(p) for p in (struct_data.get("references", {}).get("refs_only_pages") or [])
        )
        for entry in struct_data.get("pages", []):
            if "page" not in entry:
                continue
            p_id = int(entry["page"])
            if entry.get("en_words") is not None:
                en_words_by_page[p_id] = int(entry["en_words"])
            raster_images_count[p_id] = len(entry.get("raster_images") or [])
            if "margin_line_numbers" in entry:
                margin_nums_by_page[p_id] = [int(v) for v in (entry.get("margin_line_numbers") or [])]

    raw_texts = {p_num: p_path.read_text(encoding="utf-8-sig") for p_num, p_path in page_entries}
    page_texts: dict[int, str] = {}
    for p_num, raw_text in raw_texts.items():
        if p_num in margin_nums_by_page:
            page_texts[p_num] = _strip_exact_margin_lines(raw_text, margin_nums_by_page[p_num])
        else:
            page_texts[p_num] = _strip_sequential_margin_lines_text(raw_text)

    total = len(page_entries)
    ctx_chars = max(0, args.context_chars)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    manifest = []
    total_chars = 0
    for p_num, _ in page_entries:
        page_text = page_texts[p_num]
        is_refs_only = p_num in refs_only_pages
        is_figure_only = (len(page_text.strip()) <= 10) and (raster_images_count.get(p_num, 0) > 0)
        parts = [f"<!-- page: {p_num} / {total} -->"]
        if is_refs_only:
            parts.append("<!-- page-hint: refs-only -->")
        elif is_figure_only:
            parts.append("<!-- page-hint: figure-only -->")
        if p_num > 1 and ctx_chars > 0 and (p_num - 1) in page_texts:
            tail_escaped = _escape_html_comment(page_texts[p_num - 1][-ctx_chars:])
            parts.append(f"<!-- context-prev-tail (只读参考，勿译入本页):\n{tail_escaped}\n-->")
        parts.append("")
        parts.append(page_text)
        if p_num < total and ctx_chars > 0 and (p_num + 1) in page_texts:
            head_escaped = _escape_html_comment(page_texts[p_num + 1][:ctx_chars])
            parts.append(f"\n<!-- context-next-head (只读参考，勿译入本页):\n{head_escaped}\n-->")

        f = out / f"块{p_num:02d}_原文.md"
        f.write_text("\n".join(parts) + "\n", encoding="utf-8")

        en_words = en_words_by_page.get(p_num)
        if en_words is None:
            en_words = len(EN_WORD_RE.findall(page_text))
        chars = len(page_text)
        total_chars += chars
        manifest.append({
            "chunk": p_num,
            "page": p_num,
            "file": f.name,
            "chars": chars,
            "en_words": en_words,
            "is_refs_only_hint": is_refs_only,
            "is_figure_only_hint": is_figure_only,
        })
        tags = ""
        if is_refs_only:
            tags += "  [refs-only]"
        if is_figure_only:
            tags += "  [figure-only]"
        print(f"{f.name}  {chars} chars  {en_words} en_words{tags}")

    (out / "分块清单.json").write_text(
        json.dumps(
            {
                "mode": "by-page",
                "pages_dir": str(pages_dir),
                "total_pages": total,
                "total_chars": total_chars,
                "chunks": manifest,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"mode=by-page pages={total} total_chars={total_chars}")


def main() -> None:
    ap = argparse.ArgumentParser(description="翻译分块")
    ap.add_argument("--input", help="全文 txt 或 markdown 底本")
    ap.add_argument("--out", required=True, help="块输出目录")
    ap.add_argument("--size", type=int, default=6000, help="每块目标字符数")
    ap.add_argument("--by-page", action="store_true", help="按 PDF 逐页原文切分为 块NN_原文.md")
    ap.add_argument("--pages-dir", help="包含 第NN页.txt（及可选 结构.json）的目录")
    ap.add_argument("--context-chars", type=int, default=350, help="前后页边界上下文参考字符数，0 关闭")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if args.by_page:
        if args.input:
            ap.error("--by-page 与 --input 不能同时指定")
        _split_by_page(args, ap)
    elif args.input:
        _split_streaming(args)
    else:
        ap.error("必须提供 --input（流式分块）或 --by-page --pages-dir（逐页分块）")


def re_split(text: str):
    """按空行分段；也把只有一个换行的短行组视为同段（PDF 提取文本常见）。"""
    raw = re.split(r"\n\s*\n", text)
    return raw


if __name__ == "__main__":
    main()
