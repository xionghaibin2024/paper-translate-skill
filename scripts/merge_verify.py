# -*- coding: utf-8 -*-
"""merge_verify.py — 译文块合并、HTML 渲染与结构化校验（paper-translate-skill 阶段 8）。

按块号合并 块NN_译文.md 为双语对照 HTML（默认）或 Markdown，注入 front matter，
剥离只读跨页上下文注释，调用 render_html 生成按页对照视图，并输出验收 JSON
（分面数据，overall_pre 由本脚本预判、宿主按 acceptance.md 终判）。

译文块格式约定：顶部可含 <!-- page: N / Total --> 等结构标记；英文原段为 "> " 引用块，
紧接中文译文段落；图片以相对路径 ![](...) 插入；公式 $...$ / $$...$$；重建假设处标"待确认"。

用法：
  python merge_verify.py --dir <块目录> --out <双语对照.html> \
      --title "Smith2022_植被韧性全球转变" --doi "10.1038/xxx" \
      --source-pdf <底本PDF路径> [--source-md <源稿MD路径>] \
      [--stage <阶段名>] [--section-map <分节映射JSON或路径>] \
      [--format html|md|both] [--pages-img-dir <图片/整页>] \
      [--structure <结构.json>] [--raw-pages-dir <结构目录>] \
      [--embed] [--theme light|eyecare|sepia|dark]

输出：
  <out>（默认 HTML；--format md 时为 MD；--format both 时同时输出 .html 与 .md）
  <src.parent>/合并译文_中间稿.md（仅 --format html 时保存中间合并稿，保持交付目录整洁）
  <out 同目录>/验收.json

依赖：Python 3.10+，无第三方依赖。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import render_html

IMG_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
REFS_HEAD_RE = re.compile(
    r"^(?:#{1,6}\s+\*?\*?(?:References|REFERENCES|参考文献|Literature\s+Cited)"
    r"|\*?\*?(?:References|REFERENCES|参考文献|Literature\s+Cited)\*?\*?"
    r"(?:\s*[（(][^）)\n]{1,30}[）)])?\s*$)"
)
POST_REFS_HEAD_RE = re.compile(
    r"^(?:>\s*)?\*?\*?(?:"
    r"Tables?|Figures?|Supplementary\s+(?:Tables|Figures|Information|Materials?)"
    r"|Acknowledgements?|Acknowledgments?|Author\s+contributions?"
    r"|Competing\s+interests?|Data\s+availability|Code\s+availability"
    r"|Appendix(?:\s+[A-Z0-9]+)?|Additional\s+information|Funding|Ethics|Open\s+Access"
    r"|致谢|附录|表格?|插图|补充材料|数据可用性|代码可用性|作者贡献|利益冲突|伦理声明"
    r")\*?\*?(?:\s*[（(][^）)\n]{1,30}[）)])?\s*$",
    re.IGNORECASE,
)
NUMBERED_REF_RE = re.compile(
    r"^\s*(?:>\s*)?(?:[-*]\s+)?(?:\[\d{1,4}\]|\d{1,3}\.\s+(?=\S))"
)
_YEAR_TOKEN = r"(?:(?:18|19|20)\d{2}[a-z]?(?:,\s*[A-Za-z]+\s*\d{0,2})?|n\.d\.)"
APA_YEAR_DOT_RE = re.compile(rf"(?:^|\s)\({_YEAR_TOKEN}\)\.(?:\s|$)")
AUTHOR_YEAR_RE = re.compile(rf"^\s*(?:>\s*)?[^\W\d_].*\({_YEAR_TOKEN}\)")
COMMA_YEAR_END_RE = re.compile(r",\s*(?:18|19|20)\d{2}[a-z]?\.\s*$")
PAGE_MARKER_RE = re.compile(r"<!--\s*page:\s*(\d+)(?:\s*/\s*\d+)?[^>]*-->")
CONTEXT_COMMENT_RE = re.compile(r"<!--\s*context-(?:prev-tail|next-head)\b.*?-->", re.DOTALL)
PAIR_RATE_MIN = 0.98


def parse_units(text: str):
    """把译文拆成单元序列：('en', block) / ('cn', para) / ('other', line_or_block)。"""
    units = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if not s:
            i += 1
            continue
        if s.startswith("<!--"):
            comment_lines = [ln]
            open_idx = ln.find("<!--")
            if "-->" not in ln[open_idx + 4:]:
                i += 1
                while i < len(lines):
                    comment_lines.append(lines[i])
                    if "-->" in lines[i]:
                        i += 1
                        break
                    i += 1
            else:
                i += 1
            units.append(("other", "\n".join(comment_lines)))
        elif s.startswith(">"):
            block = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                block.append(lines[i])
                i += 1
            units.append(("en", "\n".join(block)))
        elif s.startswith(("#", "!", "|", "-")):
            units.append(("other", ln))
            i += 1
        else:
            para = [ln]
            i += 1
            while i < len(lines):
                t = lines[i].strip()
                if not t or t.startswith((">", "#", "!", "|", "<!--")):
                    break
                para.append(lines[i])
                i += 1
            units.append(("cn", "\n".join(para)))
    return units


def _extract_refs_section(lines: list[str]) -> str | None:
    """定位参考文献节正文，遇到后续独立后置章节标题时截断。"""
    start_idx = None
    for i, ln in enumerate(lines):
        if REFS_HEAD_RE.match(ln.strip()):
            start_idx = i + 1
            break
    if start_idx is None:
        return None
    sec_lines: list[str] = []
    for ln in lines[start_idx:]:
        s = ln.strip()
        if not s:
            sec_lines.append(ln)
            continue
        if s.startswith("#") and not REFS_HEAD_RE.match(s):
            break
        if POST_REFS_HEAD_RE.match(s):
            break
        sec_lines.append(ln)
    return "\n".join(sec_lines)


def _estimate_refs_count(refs_section: str) -> int:
    """估计参考文献条目数，兼容编号条目、APA 换行条目及作者-年份格式。"""
    cleaned = re.sub(r"<!--[\s\S]*?-->", "", refs_section)
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    numbered = sum(1 for ln in lines if NUMBERED_REF_RE.match(ln))
    apa_dot = sum(1 for ln in lines if APA_YEAR_DOT_RE.search(ln))
    if numbered >= 3 or (numbered > 0 and numbered >= apa_dot):
        return numbered
    if apa_dot > 0:
        return apa_dot
    author_year = sum(1 for ln in lines if AUTHOR_YEAR_RE.match(ln))
    if author_year > 0:
        return author_year
    return sum(1 for ln in lines if COMMA_YEAR_END_RE.search(ln))


def analyze(text: str, md_dir: Path):
    """统计英文引用块与中文段落配对、相对图片链接、公式与参考文献节。"""
    units = parse_units(text)
    en_total = sum(1 for k, _ in units if k == "en")
    cn_total = sum(1 for k, _ in units if k == "cn")
    orphan = 0
    for j, (k, _) in enumerate(units):
        if k != "en":
            continue
        nxt = next((kk for kk, _ in units[j + 1:] if kk in ("en", "cn")), None)
        if nxt != "cn":
            orphan += 1

    links, broken = [], []
    for m in IMG_RE.finditer(text):
        raw_target = m.group(1).strip()
        if raw_target.startswith("<") and raw_target.endswith(">"):
            raw_target = raw_target[1:-1].strip()
        else:
            title_m = re.match(r'^(.+?)\s+["\'].*["\']$', raw_target)
            if title_m:
                raw_target = title_m.group(1).strip()
        target = raw_target.split("#")[0].split("?")[0]
        if not target:
            continue
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", target) or target.startswith("data:"):
            continue
        p = (md_dir / target).resolve()
        if not p.exists() and "%" in target:
            p_unq = (md_dir / unquote(target)).resolve()
            if p_unq.exists():
                p = p_unq
        (links if p.exists() else broken).append(target)

    refs_section = _extract_refs_section(text.splitlines())
    ref_count = _estimate_refs_count(refs_section) if refs_section is not None else None

    pair_rate = (en_total - orphan) / en_total if en_total else 1.0
    return {
        "en_blocks": en_total,
        "cn_paragraphs": cn_total,
        "orphan_en": orphan,
        "pairing_rate": round(pair_rate, 4),
        "image_links": len(links),
        "broken_links": broken,
        "formulas_display": text.count("$$") // 2,
        "formulas_inline": len(re.findall(r"(?<!\$)\$(?!\$)[^$\n]+(?<!\$)\$(?!\$)", text)),
        "pending_confirm": text.count("待确认"),
        "refs_count_estimated": ref_count,
        "has_refs_section": refs_section is not None,
    }


def _chunk_num(p: Path) -> int:
    m = re.search(r"块(\d+)_", p.name)
    if not m:
        raise ValueError(f"无法解析块号: {p.name}")
    return int(m.group(1))


def _derive_outputs(out: Path, fmt: str) -> tuple[Path | None, Path | None]:
    """根据 --out 与 --format 推导 html_out 与 md_out 路径。"""
    if fmt == "html":
        html_out = out if out.suffix else Path(f"{out}.html")
        return html_out, None
    if fmt == "md":
        return None, out
    sfx = out.suffix.lower()
    if sfx == ".md":
        return out.with_suffix(".html"), out
    if sfx == ".html":
        return out, out.with_suffix(".md")
    return Path(f"{out}.html"), Path(f"{out}.md")


def main() -> None:
    ap = argparse.ArgumentParser(description="译文块合并、HTML 渲染与校验")
    ap.add_argument("--dir", required=True, help="译文块目录")
    ap.add_argument("--out", required=True, help="输出路径（默认 HTML；.md 后缀且未指定 --format 时推断为 md）")
    ap.add_argument("--title", required=True)
    ap.add_argument("--doi", default="")
    ap.add_argument("--source-pdf", default="")
    ap.add_argument("--source-md", default="", help="源论文 Markdown 路径或分节目录（供批注回流定位）")
    ap.add_argument("--stage", default="", help="所属工作流阶段（如 4_写作 / 7_选刊与投稿）")
    ap.add_argument("--section-map", default="", help="章节到源分节稿映射（JSON 文件路径或内联 JSON 字符串）")
    ap.add_argument("--mode", choices=["bilingual", "zh"], default="bilingual")
    ap.add_argument("--format", choices=["html", "md", "both"], default=None,
                    help="输出格式：html / md / both（省略时 .md 后缀推断为 md，其余默认 html）")
    ap.add_argument("--pages-img-dir", default=None,
                    help="整页对照图目录（html/both 省略时默认 <out目录>/图片/整页）")
    ap.add_argument("--structure", default=None,
                    help="结构.json 路径（省略时自动探测 <块目录上级>/结构/结构.json）")
    ap.add_argument("--raw-pages-dir", default=None,
                    help="第NN页.txt 目录（省略时自动探测 <块目录上级>/结构）")
    ap.add_argument("--prev", default=None,
                    help="上一版双语对照 HTML、合并译文 Markdown 或译文块目录（启用上轮修改位置标记）")
    ap.add_argument("--prev-annotations", default=None,
                    help="可选：上一轮 annotations.json 或 *_已标注.html（仅对未变动处标极简位置锚点）")
    ap.add_argument("--embed", action="store_true",
                    help="将整页图与插图以 base64 内嵌进单个 HTML 文件")
    ap.add_argument("--theme", choices=["light", "eyecare", "sepia", "dark"], default="light",
                    help="HTML 阅读器默认主题")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    fmt = args.format
    if fmt is None:
        fmt = "md" if args.out.lower().endswith(".md") else "html"

    src = Path(args.dir)
    src_parent = src.resolve().parent
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    html_out, md_out = _derive_outputs(out, fmt)

    if args.pages_img_dir is not None:
        pages_img_dir = Path(args.pages_img_dir) if args.pages_img_dir.strip() else None
    elif fmt in ("html", "both"):
        pages_img_dir = out.parent / "图片" / "整页"
    else:
        pages_img_dir = None

    if args.structure is not None:
        structure_path = Path(args.structure) if args.structure.strip() else None
    else:
        cand_struct = src_parent / "结构" / "结构.json"
        structure_path = cand_struct if cand_struct.is_file() else None

    if args.raw_pages_dir is not None:
        raw_pages_dir = Path(args.raw_pages_dir) if args.raw_pages_dir.strip() else None
    else:
        cand_raw = src_parent / "结构"
        raw_pages_dir = cand_raw if cand_raw.is_dir() else None

    src_blocks = sorted(
        [p for p in src.glob("块*_原文.md") if re.search(r"块(\d+)_", p.name)],
        key=_chunk_num,
    )
    tr_blocks = {
        _chunk_num(p): p
        for p in src.glob("块*_译文.md")
        if re.search(r"块(\d+)_", p.name)
    }
    nums = [_chunk_num(p) for p in src_blocks]
    missing = [n for n in nums if n not in tr_blocks]
    extra = sorted(set(tr_blocks) - set(nums))
    if missing or extra:
        print(f"块配对错误：缺译文块 {missing}；多余译文块 {extra}")
        sys.exit(2)

    parts = [
        f"# {args.title}\n\n"
        f"<!-- 底本: {args.source_pdf or args.source_md or '未提供'} | DOI: {args.doi or '未探测'} "
        f"| 生成: {dt.date.today().isoformat()} | 模式: {args.mode} "
        f"| 工具: paper-translate-skill -->\n"
    ]
    for n in nums:
        chunk_text = tr_blocks[n].read_text(encoding="utf-8-sig")
        chunk_text = CONTEXT_COMMENT_RE.sub("", chunk_text)
        chunk_text = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", chunk_text).strip()
        if chunk_text:
            parts.append(chunk_text)
    text = "\n\n".join(parts) + "\n"

    a = analyze(text, out.parent)

    rev_diff_info: dict | None = None
    if fmt in ("html", "both"):
        assert html_out is not None
        prev_arg = args.prev.strip() if (args.prev and args.prev.strip()) else None
        prev_ann_arg = (
            args.prev_annotations.strip()
            if (args.prev_annotations and args.prev_annotations.strip())
            else None
        )
        rev_exc_types: tuple[type[BaseException], ...] = ()
        if prev_arg or prev_ann_arg:
            from revision_diff import RevisionDiffError
            rev_exc_types = (RevisionDiffError,)
        # 先执行 build_html（内部先读取 --prev 再写 html_out），随后再落盘合并译文_中间稿.md / md_out，
        # 彻底避免同目录迭代传入 --prev <同目录>/合并译文_中间稿.md 时先被覆写导致空比对！
        try:
            html_res = render_html.build_html(
                text,
                html_out,
                title=args.title,
                doi=args.doi,
                source_pdf=args.source_pdf,
                source_md=args.source_md,
                stage=args.stage,
                section_map=args.section_map,
                pages_img_dir=pages_img_dir,
                structure_path=structure_path,
                raw_pages_dir=raw_pages_dir,
                prev_path=Path(prev_arg) if prev_arg else None,
                prev_annotations_path=Path(prev_ann_arg) if prev_ann_arg else None,
                mode=args.mode,
                embed=args.embed,
                theme=args.theme,
            )
        except rev_exc_types as exc:
            print(f"对照输入错误：{exc}")
            sys.exit(2)
        if fmt == "html":
            intermediate_md = src_parent / "合并译文_中间稿.md"
            intermediate_md.parent.mkdir(parents=True, exist_ok=True)
            intermediate_md.write_text(text, encoding="utf-8")
        elif md_out is not None:
            md_out.write_text(text, encoding="utf-8")
        rev_diff_info = html_res.get("revision_diff")
        pag = {
            "enabled": True,
            "paged": bool(html_res["paged"]),
            "expected_pages": html_res["expected_pages"],
            "translated_pages": html_res["rendered_pages"],
            "missing_pages": list(html_res["missing_pages"]),
            "missing_page_images": list(html_res["missing_page_images"]),
            "html_file": str(html_res["html_file"]),
            "html_broken_links": list(html_res["html_broken_links"]),
            "embedded_images": bool(html_res["embedded_images"]),
            "total_en_words": int(html_res["total_en_words"]),
            "total_cn_chars": int(html_res["total_cn_chars"]),
        }
    else:
        if md_out is not None:
            md_out.write_text(text, encoding="utf-8")
        page_markers = PAGE_MARKER_RE.findall(text)
        pag = {"enabled": False}
        if page_markers:
            pag["paged_markers_found"] = len(page_markers)

    broken_html = False
    degraded_html = False
    if fmt in ("html", "both"):
        broken_html = bool(
            pag["html_broken_links"]
            or pag["missing_pages"]
            or (pag["paged"] and pag["missing_page_images"])
        )
        degraded_html = not pag["paged"]

    broken_pair = args.mode == "bilingual" and a["pairing_rate"] < PAIR_RATE_MIN

    if a["broken_links"] or broken_pair or broken_html:
        overall = "需修复"
    elif a["pending_confirm"] > 0 or not a["has_refs_section"] or degraded_html:
        overall = "degraded"
    else:
        overall = "complete"

    primary_out = html_out if html_out is not None else md_out
    assert primary_out is not None
    verdict = {
        "file": str(primary_out),
        "title": args.title,
        "doi": args.doi,
        "source_pdf": args.source_pdf,
        "source_md": args.source_md,
        "stage": args.stage,
        "mode": args.mode,
        "format": fmt,
        "chunks_total": len(nums),
        "overall_pre": overall,
        "coverage": {
            "pairing_rate": a["pairing_rate"],
            "en_blocks": a["en_blocks"],
            "cn_paragraphs": a["cn_paragraphs"],
            "orphan_en": a["orphan_en"],
        },
        "figure": {
            "image_links": a["image_links"],
            "broken_links": a["broken_links"],
            "note": "对照验收记录见 图片/渲染报告.json 的 checked 字段",
        },
        "formula": {
            "display": a["formulas_display"],
            "inline": a["formulas_inline"],
            "pending_confirm": a["pending_confirm"],
        },
        "refs": {
            "count_estimated": a["refs_count_estimated"],
            "has_section": a["has_refs_section"],
        },
        "pagination": pag,
        "asset": None,
        "output": None,
        "note": "asset/output 分面由宿主按 acceptance.md 回填；overall_pre 仅为脚本预判",
    }
    if md_out is not None:
        verdict["md_file"] = str(md_out)
    if rev_diff_info and rev_diff_info.get("enabled"):
        verdict["revision_diff"] = rev_diff_info

    report_path = out.parent / "验收.json"
    report_path.write_text(
        json.dumps(verdict, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if html_out is not None and md_out is not None:
        print(f"merged={html_out.name},{md_out.name} format={fmt} chunks={len(nums)}")
    else:
        print(f"merged={primary_out.name} format={fmt} chunks={len(nums)}")
    print(
        f"pairing_rate={a['pairing_rate']} orphan={a['orphan_en']} "
        f"broken_links={len(a['broken_links'])}"
    )
    print(
        f"formulas(display/inline/pending)={a['formulas_display']}/"
        f"{a['formulas_inline']}/{a['pending_confirm']} "
        f"refs~{a['refs_count_estimated']}"
    )
    if pag.get("enabled"):
        print(
            f"pagination(paged={pag['paged']} expected={pag['expected_pages']} "
            f"translated={pag['translated_pages']} missing={len(pag['missing_pages'])} "
            f"missing_imgs={len(pag['missing_page_images'])} "
            f"html_broken={len(pag['html_broken_links'])}) "
            f"en_words={pag['total_en_words']} cn_chars={pag['total_cn_chars']}"
        )
    if rev_diff_info and rev_diff_info.get("enabled"):
        rs = rev_diff_info.get("summary") or {}
        print(
            f"revision_diff(has_changes={rev_diff_info.get('has_changes')} "
            f"changed_pages={len(rs.get('changedPages') or [])} "
            f"cn_spans={rs.get('cnSpans', 0)} en_spans={rs.get('enSpans', 0)} "
            f"deletions={rs.get('deletions', 0)} figs={rs.get('updatedFigures', 0)} "
            f"tables={rs.get('updatedTables', 0)} math={rs.get('updatedMath', 0)} "
            f"fallback_anchors={rs.get('fallbackAnchors', 0)})"
        )
    print(f"overall_pre={overall} report={report_path}")


if __name__ == "__main__":
    main()
