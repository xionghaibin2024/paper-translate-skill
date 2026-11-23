# -*- coding: utf-8 -*-
"""pdf_structure.py — 论文 PDF 结构提取（paper-translate-skill 阶段 3）。

输入一个 PDF，输出：
  <out>/第NN页.txt      逐页全文文本（UTF-8，压缩行尾空白、保留换行）
  <out>/结构.json       页数、字符数、DOI 探测、逐页图注定位（图/ED图/表）、位图盘点、参考文献节估计
  <out>/图片盘点.txt    每页内嵌位图的 xref/尺寸/格式清单（仅作定位参考，不作交付）

用法：
  python pdf_structure.py <PDF> --out <目录>

依赖：Python 3.10+、pymupdf。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import pymupdf

CAPTION_RE = re.compile(
    r"^\s*(?:(Extended\s+Data)\s+|(Supplementary)\s+)?(?:Fig(?:ure)?\.?|Figure)\s*(S?)(\d+)\b"
)
TABLE_RE = re.compile(r"^\s*(Supplementary\s+)?Table\s*(S?)(\d+)\b")
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>\]\),;]+)")
REFS_HEAD_RE = re.compile(r"^\s*(References|REFERENCES|Literature\s+Cited)\s*$")
REF_ENTRY_RE = re.compile(r"^\s*(?:\[\d+\]|\d{1,3}\.\s)")
EN_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")
BACKMATTER_RE = re.compile(
    r"(?im)^[ \t]*(?:"
    r"(?:Acknowledgements?|Acknowledgments?|Author\s+contributions?|"
    r"Competing\s+interests?|Data\s+availability|Code\s+availability|"
    r"Appendix|Supplementary|Additional\s+information|Funding|Ethics|Open\s+Access)\b"
    r"|(?:Tables|Figures|Supplementary\s+Tables|Supplementary\s+Figures)[ \t]*$"
    r")"
)
PAGE_NUM_LINE_RE = re.compile(
    r"^\s*(?:[-–—]\s*)?(?:(?:page|p\.?)\s*)?\d{1,4}(?:\s*(?:/|of)\s*\d{1,4})?(?:\s*[-–—])?\s*$",
    re.I,
)
URL_DOI_LINE_RE = re.compile(
    r"^\s*(?:doi\s*:?\s*)?(?:https?://\S+|www\.\S+|10\.\d{4,9}/\S+)\s*$",
    re.I,
)


def find_captions(page, min_width: float):
    """返回本页 [{kind, num, bbox, text}]，按 y0 升序。kind ∈ {fig, edfig, sfig, table, stable}。"""
    out = []
    for blk in page.get_text("dict")["blocks"]:
        if blk["type"] != 0:
            continue
        lines = [
            ln for ln in blk["lines"]
            if "".join(s.get("text", "") for s in ln["spans"]).strip() != ""
        ]
        if not lines:
            continue
        x0 = min(ln["bbox"][0] for ln in lines)
        y0 = min(ln["bbox"][1] for ln in lines)
        x1 = max(ln["bbox"][2] for ln in lines)
        y1 = max(ln["bbox"][3] for ln in lines)
        if (x1 - x0) <= min_width:
            continue
        text = "\n".join(
            "".join(s.get("text", "") for s in ln["spans"]).strip() for ln in lines
        ).strip()
        m = CAPTION_RE.match(text)
        if m:
            if m.group(1):
                kind = "edfig"
            elif m.group(2) or m.group(3):
                kind = "sfig"
            else:
                kind = "fig"
            out.append({
                "kind": kind,
                "num": int(m.group(4)),
                "bbox": [round(v, 2) for v in (x0, y0, x1, y1)],
                "text": text[:100],
            })
            continue
        t = TABLE_RE.match(text)
        if t:
            kind = "stable" if (t.group(1) or t.group(2)) else "table"
            out.append({
                "kind": kind,
                "num": int(t.group(3)),
                "bbox": [round(v, 2) for v in (x0, y0, x1, y1)],
                "text": text[:100],
            })
    out.sort(key=lambda c: c["bbox"][1])
    return out


def _is_increasing_line_seq(vals: list[int], min_count: int = 8) -> bool:
    """判断数字列表是否构成至少 min_count 项、基本递增的连续行号序列。"""
    if len(vals) < min_count:
        return False
    inc = sum(1 for a, b in zip(vals, vals[1:]) if 0 < b - a <= 5)
    return inc >= max(min_count - 2, int(0.7 * (len(vals) - 1)))


def has_margin_line_numbers(text: str) -> bool:
    """基于纯文本行判断是否存在 >=8 个大致递增的 1-4 位边栏行号。"""
    vals = [int(ln.strip()) for ln in text.splitlines() if re.match(r"^\s*\d{1,4}\s*$", ln)]
    return _is_increasing_line_seq(vals, min_count=8)


def _extract_page_margin_digits(page) -> list[int]:
    """提取页左/右窄边栏（x1<68 或右侧对应窄区，宽<35）中的纯 1-4 位数字行，按 y0 排序。"""
    items: list[tuple[float, int]] = []
    page_w = page.rect.width
    for blk in page.get_text("dict")["blocks"]:
        if blk["type"] != 0:
            continue
        for ln in blk["lines"]:
            lx0, ly0, lx1, _ = ln["bbox"]
            if (lx1 - lx0) >= 35:
                continue
            if not (lx1 < 68 or lx0 > page_w - 68):
                continue
            txt = "".join(sp["text"] for sp in ln["spans"]).strip()
            if re.match(r"^\d{1,4}$", txt):
                items.append((ly0, int(txt)))
    items.sort(key=lambda item: item[0])
    return [val for _, val in items]


def _detect_doc_margin_line_numbers(doc) -> list[list[int]]:
    """逐页返回确认属于边栏行号的数字序列（结合单页 >=8 递增序列与整篇连续性）。"""
    per_page = [_extract_page_margin_digits(doc[idx]) for idx in range(doc.page_count)]
    confirmed_pages = [i for i, vals in enumerate(per_page) if _is_increasing_line_seq(vals, min_count=8)]
    if not confirmed_pages:
        return [[] for _ in range(doc.page_count)]
    doc_has_multi = len(confirmed_pages) >= 2
    result: list[list[int]] = []
    for i, vals in enumerate(per_page):
        if i in confirmed_pages:
            result.append(vals)
        elif doc_has_multi and vals and all(b > a for a, b in zip(vals, vals[1:])):
            result.append(vals)
        else:
            result.append([])
    return result


def _strip_margin_numbers(text: str, margin_nums: list[int]) -> str:
    """仅移除与已识别边栏行号序列一一对应的独立纯数字行。"""
    if not margin_nums:
        return text
    out_lines = []
    idx = 0
    n = len(margin_nums)
    for ln in text.splitlines():
        s = ln.strip()
        if idx < n and s.isdigit() and int(s) == margin_nums[idx]:
            idx += 1
            continue
        out_lines.append(ln)
    return "\n".join(out_lines)


def guess_doi(doc):
    meta = doc.metadata or {}
    for src in [meta.get("subject", ""), meta.get("keywords", ""), meta.get("title", "")]:
        m = DOI_RE.search(src or "")
        if m:
            return m.group(1).rstrip(".")
    for i in range(min(3, doc.page_count)):
        m = DOI_RE.search(doc[i].get_text("text") or "")
        if m:
            return m.group(1).rstrip(".")
    return None


def _has_body_before_refs(doc, start_idx: int, lines: list[str], ref_line_idx: int) -> bool:
    """判断参考文献起始页标题前是否存在实质性非页眉正文。"""
    other_top_headers = set()
    for j in range(doc.page_count):
        if j == start_idx:
            continue
        top_non_empty = [
            ln.strip() for ln in (doc[j].get_text("text") or "").splitlines() if ln.strip()
        ][:5]
        for ln in top_non_empty:
            other_top_headers.add(re.sub(r"\d+", "#", ln))

    non_header_lines = []
    non_empty_rank = 0
    for ln in lines[:ref_line_idx]:
        s = ln.strip()
        if not s:
            continue
        rank = non_empty_rank
        non_empty_rank += 1
        if PAGE_NUM_LINE_RE.match(s) or URL_DOI_LINE_RE.match(s):
            continue
        if rank < 5:
            if re.sub(r"\d+", "#", s) in other_top_headers:
                continue
            if len(s) <= 140 and (
                "|" in s
                or re.search(r"\b(?:ISSN|Vol\.|pp\.)\b", s)
                or re.match(r"^(?:doi\b|https?://|www\.|©|copyright\b)", s, re.I)
            ):
                continue
        non_header_lines.append(s)

    if not non_header_lines:
        return False
    if BACKMATTER_RE.search("\n".join(non_header_lines)):
        return True
    pre_body = " ".join(non_header_lines).strip()
    return (
        len(pre_body) >= 25
        or len(EN_WORD_RE.findall(pre_body)) >= 5
        or bool(re.search(r"[.;:!?]$", pre_body))
    )


def refs_estimate(doc):
    """定位参考文献节起始页、纯参考文献页并按常见条目模式估计条数。估计值仅供核对。"""
    start = None
    start_ref_line_idx = None
    for i in range(doc.page_count - 1, -1, -1):
        lines = (doc[i].get_text("text") or "").splitlines()
        for ln_idx, line in enumerate(lines):
            if REFS_HEAD_RE.match(line):
                start = i + 1
                start_ref_line_idx = ln_idx
                break
        if start is not None:
            break
    if start is None:
        return {
            "start_page": None,
            "estimated_count": None,
            "refs_only_pages": [],
            "note": "未定位到参考文献节标题",
        }
    count = 0
    refs_only_pages = []
    backmatter_started = False
    for i in range(start - 1, doc.page_count):
        p_num = i + 1
        page_text = doc[i].get_text("text") or ""
        lines = page_text.splitlines()
        for line in lines:
            if REF_ENTRY_RE.match(line):
                count += 1
        if backmatter_started:
            continue
        if p_num == start:
            has_pre_body = _has_body_before_refs(doc, i, lines, start_ref_line_idx)
            has_backmatter = bool(BACKMATTER_RE.search(page_text))
            if not has_pre_body and not has_backmatter:
                refs_only_pages.append(p_num)
            after_refs_text = "\n".join(lines[start_ref_line_idx + 1 :])
            if BACKMATTER_RE.search(after_refs_text):
                backmatter_started = True
        else:
            if BACKMATTER_RE.search(page_text):
                backmatter_started = True
            else:
                refs_only_pages.append(p_num)
    if count == 0:
        return {
            "start_page": start,
            "estimated_count": None,
            "refs_only_pages": refs_only_pages,
            "note": "未识别到编号条目（可能为作者-年份格式），需人工计数",
        }
    return {
        "start_page": start,
        "estimated_count": count,
        "refs_only_pages": refs_only_pages,
        "note": "按条目模式估计，交付前由宿主逐条核对",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="论文 PDF 结构提取")
    ap.add_argument("pdf", help="PDF 路径")
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--caption-min-width", type=float, default=150.0,
                    help="图注块最小宽度（磅），默认 150")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    pdf = Path(args.pdf)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    doc = pymupdf.open(pdf)
    margin_nums_per_page = _detect_doc_margin_line_numbers(doc)
    structure = {
        "pdf": str(pdf),
        "page_count": doc.page_count,
        "total_chars": 0,
        "doi": guess_doi(doc),
        "metadata": {k: doc.metadata.get(k) for k in ("title", "author", "producer")},
        "pages": [],
        "references": refs_estimate(doc),
        "note": "caption 定位基于文本块，宽度过窄的图注可能漏检；渲染前与正文最大图号核对",
    }
    inv = []
    for i, page in enumerate(doc, start=1):
        text = page.get_text("text") or ""
        text = "\n".join(ln.rstrip() for ln in text.splitlines())
        (out / f"第{i:02d}页.txt").write_text(text, encoding="utf-8")
        structure["total_chars"] += len(text)
        margin_nums = margin_nums_per_page[i - 1]
        text_for_words = _strip_margin_numbers(text, margin_nums)
        caps = find_captions(page, args.caption_min_width)
        imgs = []
        for im in page.get_images(full=True):
            xref = im[0]
            info = doc.extract_image(xref)
            imgs.append({"xref": xref, "w": info["width"], "h": info["height"],
                         "ext": info["ext"]})
            inv.append(f"page {i:02d}  xref={xref}  {info['width']}x{info['height']}  {info['ext']}")
        structure["pages"].append({
            "page": i,
            "chars": len(text),
            "en_words": len(EN_WORD_RE.findall(text_for_words)),
            "has_margin_line_numbers": bool(margin_nums),
            "margin_line_numbers": margin_nums,
            "page_size": [round(page.rect.width, 1), round(page.rect.height, 1)],
            "captions": caps,
            "raster_images": imgs,
        })
    doc.close()

    (out / "结构.json").write_text(json.dumps(structure, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    (out / "图片盘点.txt").write_text("\n".join(inv) if inv else "(no embedded raster images)",
                                      encoding="utf-8")
    all_caps = [c for p in structure["pages"] for c in p["captions"]]
    print(f"pages={structure['page_count']} total_chars={structure['total_chars']}")
    print(f"doi={structure['doi']}")
    print(
        f"captions: fig={sum(1 for c in all_caps if c['kind'] == 'fig')} "
        f"edfig={sum(1 for c in all_caps if c['kind'] == 'edfig')} "
        f"sfig={sum(1 for c in all_caps if c['kind'] == 'sfig')} "
        f"table={sum(1 for c in all_caps if c['kind'] == 'table')} "
        f"stable={sum(1 for c in all_caps if c['kind'] == 'stable')}"
    )
    print(f"references={structure['references']}")


if __name__ == "__main__":
    main()
