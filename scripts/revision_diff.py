# -*- coding: utf-8 -*-
"""revision_diff.py — 零依赖双语对照 HTML 上轮修改位置比对引擎（paper-translate-skill）。

纯 Python 3.10+ 标准库，实现：
1. 统一 DOM 块提取：解析新版已渲染 scope HTML 或旧版 HTML（及旧版合并译文 Markdown / 块目录），
   提取与前端 `collectScopeUnits()` 完全一致的块级坐标、公式 `data-tex`、图片 SHA-256 及表格矩阵；
2. 跨页断句缝合与反投影：比对前自动合并 `has_next` + `has_prev` 跨页段落再做 Diff，
   消除因版面行距/篇幅增减造成的翻页假改动；
3. 双层对齐 + 智能连贯片段桥接：
   - L1 块级指纹锚定 + 局部相似度配对 + 图表 `fig_key` 配对；
   - L2 词元级 `SequenceMatcher(autojunk=False)` + 短间隔自动桥接（防“斑马线”）
     + 句级（≥55%）/段级（≥65%）平滑提升 + 纯删减微标（▾）；
   - 图表图像 SHA-256 重绘检测、GFM 表格单元格/结构变更检测、显示公式 `data-tex` 变更检测；
4. 可选 `--prev-annotations` 未改动位置兜底：复用 `extract_annotations.load_source()` 仅取定位特征，
   彻底丢弃旧批注正文，仅对「上轮曾标注但本轮未变动」的区块生成极简位置锚点。
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import re
import urllib.parse
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import extract_annotations


class RevisionDiffError(ValueError):
    """上一版参照文件或上一轮批注输入无效时抛出的专用异常（fail-closed）。"""


MATH_CHAR = "\uFFFC"
MAX_OLD_SNIPPET = 220
MAX_DEL_SNIPPET = 180

VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})

SKIP_CLASSES = frozenset({
    "cont-cue",
    "cue",
    "figonly-head",
    "refs-head",
    "refs-passthrough-head",
    "empty-note",
    "broken-img-hint",
    "ann-note-chip",
    "ann-replace-chip",
    "ann-strike-badge",
    "ann-math-chips",
    "pts-rev-del",
    "pts-rev-badge",
    "pts-rev-page-badge",
})

CN_PLACEHOLDER_PATTERNS = (
    "（本段起于本页末，完整译文见下页。）",
    "（承上页译文，详见上页完整中文段落。）",
    "（本页无对应中文段落）",
    "（本节无对应中文段落）",
)

CN_TOKEN_RE = re.compile(
    r"\uFFFC"
    r"|[A-Za-z0-9]+(?:[.,:/\-–—%′″°][A-Za-z0-9]+)*%?"
    r"|[\u4e00-\u9fff]"
    r"|\s+"
    r"|."
)

EN_TOKEN_RE = re.compile(
    r"\uFFFC"
    r"|[A-Za-z0-9]+(?:['’\-–—.,:/][A-Za-z0-9]+)*%?"
    r"|\s+"
    r"|."
)

EN_ABBREV_END_RE = re.compile(
    r"(?:^|[\s(])(?:Fig|Figs|Tab|Tabs|Eq|Eqs|No|Nos|Dr|Prof|Mr|Mrs|Ms|St|vs|etc|al|e\.g|i\.e|cf|Ref|Refs|Sec|Vol|Ch|pp|p|ca|approx|max|min)\.$",
    re.IGNORECASE,
)

CN_PUNCT_RE = re.compile(r"^[\s，。、；：！？（）()\[\]【】「」『』《》“”‘’\"'—–\-·,.;:!?/\\|]+$")
CN_CONNECTOR_WORDS = frozenset({"的", "了", "和", "与", "及", "在", "为", "是", "对", "中", "由", "被", "将", "或", "且", "等", "以", "从", "于", "至", "到", "按"})
EN_CONNECTOR_WORDS = frozenset({"the", "a", "an", "of", "in", "to", "for", "and", "or", "with", "by", "on", "at", "from", "as", "is", "are", "was", "were", "be", "that", "which"})


def _truncate(text: str, limit: int = MAX_OLD_SNIPPET) -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 1)].rstrip() + "…"


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _norm_tex(tex: str) -> str:
    return re.sub(r"\s+", "", (tex or "")).strip()


def _norm_fp(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


def _class_set(attrs_dict: dict[str, str]) -> set[str]:
    cls = attrs_dict.get("class") or ""
    return {c for c in cls.split() if c}


def _cp_to_utf16(text: str, pos: int) -> int:
    """将 Python Unicode 码点偏移精确换算为 JS UTF-16 code unit 偏移（兼容非 BMP 符号/emoji）。"""
    pos = max(0, min(pos, len(text)))
    if pos == 0 or text.isascii():
        return pos
    return pos + sum(1 for ch in text[:pos] if ord(ch) > 0xFFFF)


def _hash_image_src(src: str, base_dirs: list[Path]) -> str | None:
    """计算本地相对图片路径或 base64 data URI 的 SHA-256 哈希。"""
    s = (src or "").strip()
    if not s:
        return None
    if s.lower().startswith("data:"):
        comma = s.find(",")
        if comma == -1:
            return None
        header = s[:comma].lower()
        payload = s[comma + 1 :]
        if ";base64" in header:
            try:
                raw = base64.b64decode(payload, validate=False)
                return hashlib.sha256(raw).hexdigest()
            except Exception:
                return hashlib.sha256(payload.encode("utf-8", errors="ignore")).hexdigest()
        return hashlib.sha256(urllib.parse.unquote(payload).encode("utf-8", errors="ignore")).hexdigest()

    if re.match(r"^(?:https?://|blob:)", s, re.IGNORECASE):
        return None

    clean = s.split("#")[0].split("?")[0]
    unquoted = urllib.parse.unquote(clean)

    # 支持 file:/// URI
    if clean.lower().startswith("file://"):
        parsed = urllib.parse.urlparse(clean)
        uri_path = urllib.parse.unquote(parsed.path or "")
        if re.match(r"^/[A-Za-z]:/", uri_path):
            uri_path = uri_path[1:]
        cand = Path(uri_path)
        if cand.is_file():
            try:
                return hashlib.sha256(cand.read_bytes()).hexdigest()
            except Exception:
                return None
        return None

    for base in base_dirs:
        if not base or not base.is_dir():
            continue
        for rel in (unquoted, clean):
            cand = base / rel
            if cand.is_file():
                try:
                    return hashlib.sha256(cand.read_bytes()).hexdigest()
                except Exception:
                    return None
    return None


@dataclass
class DomBlock:
    scope: str
    page: int
    side: str  # "en" | "cn"
    block_idx: int
    tag: str
    pair_id: str
    block_kind: str
    unit_text: str  # 与前端 collectScopeUnits(blockEl) 100% 对齐，公式处为 \uFFFC
    math_texes: list[str] = field(default_factory=list)
    break_offsets: tuple[int, ...] = ()  # <li>/<p> 等子块硬边界在 unit_text 中的位置
    soft_break_offsets: tuple[int, ...] = ()  # <br> 等行内断行软边界（防词元粘连但允许段内桥接）
    readable_text: str = ""
    is_empty_note: bool = False
    # Figure 专用
    fig_key: tuple[str, str] | None = None
    img_src: str = ""
    img_alt: str = ""
    img_hash: str | None = None
    # Table 专用
    table_rows: list[list[str]] = field(default_factory=list)
    # Math display 专用
    display_tex: str = ""


@dataclass
class ScopePageData:
    scope: str
    page: int
    side: str
    has_prev: bool
    has_next: bool
    blocks: list[DomBlock]


@dataclass
class LogicalItem:
    side: str
    block_kind: str
    tag: str
    unit_text: str
    math_texes: list[str]
    readable_text: str
    slices: list[tuple[DomBlock, int, int]]  # (block, stitched_start, stitched_end)
    break_offsets: tuple[int, ...] = ()
    soft_break_offsets: tuple[int, ...] = ()
    fig_key: tuple[str, str] | None = None
    img_hash: str | None = None
    img_alt: str = ""
    table_rows: list[list[str]] = field(default_factory=list)
    display_tex: str = ""


class _ScopeInnerParser(HTMLParser):
    """解析单个 scope 内部 HTML，按 0-based 直接子元素索引提取与 JS collectScopeUnits 完全一致的 DomBlock。"""

    def __init__(
        self,
        *,
        scope: str,
        page: int,
        side: str,
        base_dirs: list[Path],
        extract_fig_key_fn,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self.scope = scope
        self.page = page
        self.side = side
        self.base_dirs = base_dirs
        self.extract_fig_key_fn = extract_fig_key_fn

        self.blocks: list[DomBlock] = []
        self.depth = 0
        self.top_elem_idx = -1

        self._cur_tag = ""
        self._cur_pair_id = ""
        self._cur_kind = ""
        self._cur_is_empty_note = False
        self._cur_chars: list[str] = []
        self._cur_char_len = 0
        self._cur_breaks: set[int] = set()
        self._cur_soft_breaks: set[int] = set()
        self._cur_texes: list[str] = []
        self._cur_img_src = ""
        self._cur_img_alt = ""
        self._cur_display_tex = ""
        self._cur_table_rows: list[list[str]] = []

        self._skip_depth = 0
        self._math_depth = 0
        self._math_fallback_buf: list[str] = []
        self._math_has_attr = False
        self._math_attr_val = ""
        self._figcaption_depth = 0

        self._in_tr = False
        self._cur_row: list[str] = []
        self._cell_depth = 0
        self._cell_buf: list[str] = []

    def _infer_kind(self, tag: str, classes: set[str], explicit_kind: str) -> str:
        if explicit_kind:
            return explicit_kind
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            return "heading"
        if tag == "figure":
            return "figcaption"
        if tag == "table" or "table-wrap" in classes:
            return "table"
        if "math-display" in classes:
            return "math"
        if "ref-entry" in classes:
            return "refs"
        return "body"

    def _begin_top_block(self, tag: str, attrs_dict: dict[str, str], is_void: bool) -> None:
        self.top_elem_idx += 1
        classes = _class_set(attrs_dict)
        self._cur_tag = tag
        self._cur_pair_id = attrs_dict.get("data-pair-id") or ""
        self._cur_kind = self._infer_kind(tag, classes, attrs_dict.get("data-block-kind") or "")
        self._cur_is_empty_note = "empty-note" in classes
        self._cur_chars = []
        self._cur_char_len = 0
        self._cur_breaks = set()
        self._cur_soft_breaks = set()
        self._cur_texes = []
        self._cur_img_src = ""
        self._cur_img_alt = ""
        self._cur_display_tex = ""
        self._cur_table_rows = []
        self._skip_depth = 0
        self._math_depth = 0
        self._figcaption_depth = 0
        self._in_tr = False
        self._cur_row = []
        self._cell_depth = 0
        self._cell_buf = []

        if "math-display" in classes or "math-inline" in classes:
            self._math_depth = 1
            dtex = (attrs_dict.get("data-tex") or "").strip()
            self._math_has_attr = bool(dtex)
            self._math_attr_val = dtex
            self._math_fallback_buf = []
            if "math-display" in classes:
                self._cur_display_tex = dtex
        elif classes & SKIP_CLASSES:
            self._skip_depth = 1

        if is_void:
            self._finish_top_block()

    def _append_char(self, text: str) -> None:
        if text:
            self._cur_chars.append(text)
            self._cur_char_len += len(text)

    def _mark_break(self, *, soft: bool = False) -> None:
        if self._cur_char_len > 0:
            if soft:
                self._cur_soft_breaks.add(self._cur_char_len)
            else:
                self._cur_breaks.add(self._cur_char_len)

    def _finish_top_block(self) -> None:
        if self._math_depth > 0:
            # 顶层本身就是 .math-display
            tex = self._math_attr_val if self._math_has_attr else _norm_ws("".join(self._math_fallback_buf))
            self._append_char(MATH_CHAR)
            self._cur_texes.append(tex)
            if not self._cur_display_tex:
                self._cur_display_tex = tex
            self._math_depth = 0

        unit_text = "".join(self._cur_chars)
        breaks = tuple(sorted(p for p in self._cur_breaks if 0 < p < len(unit_text)))
        soft_breaks = tuple(sorted(p for p in self._cur_soft_breaks if 0 < p < len(unit_text) and p not in self._cur_breaks))
        readable = _expand_unit_text(unit_text, self._cur_texes, breaks + soft_breaks)

        fig_key = None
        img_hash = None
        if self._cur_tag == "figure":
            fig_key = self.extract_fig_key_fn(self._cur_img_alt, self._cur_img_src, readable)
            img_hash = _hash_image_src(self._cur_img_src, self.base_dirs)

        if self._cur_tag == "div" and self._cur_kind == "table" and self._cur_table_rows:
            readable = "\n".join(" | ".join(r) for r in self._cur_table_rows)

        self.blocks.append(
            DomBlock(
                scope=self.scope,
                page=self.page,
                side=self.side,
                block_idx=self.top_elem_idx,
                tag=self._cur_tag,
                pair_id=self._cur_pair_id,
                block_kind=self._cur_kind,
                unit_text=unit_text,
                math_texes=list(self._cur_texes),
                break_offsets=breaks,
                soft_break_offsets=soft_breaks,
                readable_text=readable,
                is_empty_note=self._cur_is_empty_note,
                fig_key=fig_key,
                img_src=self._cur_img_src,
                img_alt=self._cur_img_alt,
                img_hash=img_hash,
                table_rows=list(self._cur_table_rows),
                display_tex=self._cur_display_tex,
            )
        )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        is_void = t in VOID_TAGS
        attrs_dict = {k.lower(): (v or "") for k, v in attrs}
        classes = _class_set(attrs_dict)

        if self.depth == 0:
            if not is_void:
                self.depth = 1
            self._begin_top_block(t, attrs_dict, is_void)
            return

        if not is_void:
            self.depth += 1

        if t == "figcaption" and not is_void:
            self._figcaption_depth += 1

        if self._skip_depth > 0:
            if not is_void:
                self._skip_depth += 1
            return

        if (classes & SKIP_CLASSES) or (t == "button" and self._figcaption_depth > 0):
            if not is_void:
                self._skip_depth = 1
            return

        if self._math_depth > 0:
            if not is_void:
                self._math_depth += 1
            return

        # 抓取 <figure> 内的 <img>（在 skip/math 过滤之后，避免误采被忽略容器内图片）
        if t == "img" and self._cur_tag == "figure" and not self._cur_img_src:
            self._cur_img_src = attrs_dict.get("src") or ""
            self._cur_img_alt = attrs_dict.get("alt") or ""

        if t == "br":
            self._mark_break(soft=True)

        if "math-inline" in classes or "math-display" in classes:
            dtex = (attrs_dict.get("data-tex") or "").strip()
            if is_void:
                self._append_char(MATH_CHAR)
                self._cur_texes.append(dtex)
                if self._cell_depth > 0:
                    self._cell_buf.append(dtex)
            else:
                self._math_depth = 1
                self._math_has_attr = bool(dtex)
                self._math_attr_val = dtex
                self._math_fallback_buf = []
            return

        # 表格单元格采集
        if self._cur_kind == "table":
            if t == "tr" and not is_void:
                self._in_tr = True
                self._cur_row = []
            elif t in ("th", "td") and self._in_tr and not is_void:
                self._cell_depth = 1
                self._cell_buf = []
            elif self._cell_depth > 0 and not is_void:
                self._cell_depth += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attrs_dict = {k.lower(): (v or "") for k, v in attrs}
        if self.depth == 0:
            self._begin_top_block(t, attrs_dict, is_void=True)
            return
        if self._skip_depth > 0 or self._math_depth > 0:
            return
        classes = _class_set(attrs_dict)
        if (classes & SKIP_CLASSES) or (t == "button" and self._figcaption_depth > 0):
            return
        if t == "img" and self._cur_tag == "figure" and not self._cur_img_src:
            self._cur_img_src = attrs_dict.get("src") or ""
            self._cur_img_alt = attrs_dict.get("alt") or ""
        if t == "br":
            self._mark_break(soft=True)
        if "math-inline" in classes or "math-display" in classes:
            dtex = (attrs_dict.get("data-tex") or "").strip()
            self._append_char(MATH_CHAR)
            self._cur_texes.append(dtex)
            if self._cell_depth > 0:
                self._cell_buf.append(dtex)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in VOID_TAGS or self.depth == 0:
            return

        if self.depth == 1:
            self._finish_top_block()
            self.depth = 0
            return

        if t == "figcaption" and self._figcaption_depth > 0:
            self._figcaption_depth -= 1

        if self._skip_depth > 0:
            self._skip_depth -= 1
            self.depth -= 1
            return

        if self._math_depth > 0:
            self._math_depth -= 1
            if self._math_depth == 0:
                tex = (
                    self._math_attr_val
                    if self._math_has_attr
                    else _norm_ws("".join(self._math_fallback_buf))
                )
                self._append_char(MATH_CHAR)
                self._cur_texes.append(tex)
                if self._cell_depth > 0:
                    self._cell_buf.append(tex)
            self.depth -= 1
            return

        if t in ("li", "p", "div", "dt", "dd"):
            self._mark_break()

        if self._cur_kind == "table":
            if self._cell_depth > 0:
                self._cell_depth -= 1
                if self._cell_depth == 0:
                    self._cur_row.append(_norm_ws("".join(self._cell_buf)))
                    self._cell_buf = []
            elif t == "tr" and self._in_tr:
                self._in_tr = False
                if self._cur_row:
                    self._cur_table_rows.append(self._cur_row)
                self._cur_row = []

        self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.depth == 0 or not data:
            return
        norm = data.replace("\r\n", "\n").replace("\r", "\n")
        if self._skip_depth > 0:
            return
        if self._math_depth > 0:
            self._math_fallback_buf.append(norm)
            return
        self._append_char(norm)
        if self._cell_depth > 0:
            self._cell_buf.append(norm)


def _expand_unit_text(
    unit_text: str,
    math_texes: list[str],
    break_offsets: tuple[int, ...] = (),
) -> str:
    if MATH_CHAR not in unit_text and not break_offsets:
        return unit_text
    brk_set = set(break_offsets)
    out: list[str] = []
    mi = 0
    for idx, ch in enumerate(unit_text):
        if idx in brk_set:
            out.append(" ")
        if ch == MATH_CHAR:
            out.append(math_texes[mi] if mi < len(math_texes) else "[公式]")
            mi += 1
        else:
            out.append(ch)
    return "".join(out)


def extract_scope_blocks_from_inner_html(
    inner_html: str,
    *,
    scope: str,
    page: int,
    side: str,
    base_dirs: list[Path],
    extract_fig_key_fn,
) -> list[DomBlock]:
    parser = _ScopeInnerParser(
        scope=scope,
        page=page,
        side=side,
        base_dirs=base_dirs,
        extract_fig_key_fn=extract_fig_key_fn,
    )
    parser.feed(inner_html or "")
    parser.close()
    return parser.blocks


class _FullHtmlPrevParser(HTMLParser):
    """解析上一版 paper-translate-skill 生成的完整 HTML，提取所有 page-spread 的 cue 状态与 scope 内部块。"""

    def __init__(self, base_dirs: list[Path], extract_fig_key_fn) -> None:
        super().__init__(convert_charrefs=False)
        self.base_dirs = base_dirs
        self.extract_fig_key_fn = extract_fig_key_fn
        self.pages_cues: dict[int, tuple[bool, bool]] = {}  # page -> (has_prev, has_next)
        self.scope_pages: list[ScopePageData] = []

        self._cur_spread_page = 0
        self._cur_has_prev = False
        self._cur_has_next = False
        self._spread_depth = 0

        self._in_scope = False
        self._scope_depth = 0
        self._scope_id = ""
        self._scope_page = 0
        self._scope_side = "cn"
        self._scope_buf: list[str] = []

        self._seen_reader_config = False
        self._seen_html_close = False
        self._seen_body_close = False

    def _raw_start_tag(self, tag: str, attrs: list[tuple[str, str | None]], self_close: bool = False) -> str:
        parts = [f"<{tag}"]
        for k, v in attrs:
            if v is None:
                parts.append(f" {k}")
            else:
                esc = v.replace("&", "&amp;").replace('"', "&quot;")
                parts.append(f' {k}="{esc}"')
        parts.append("/>" if self_close else ">")
        return "".join(parts)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        is_void = t in VOID_TAGS
        attrs_dict = {k.lower(): (v or "") for k, v in attrs}
        classes = _class_set(attrs_dict)

        if self._in_scope:
            self._scope_buf.append(self._raw_start_tag(tag, attrs))
            if not is_void:
                self._scope_depth += 1
            return

        if t == "script" and attrs_dict.get("id") == "reader-config":
            self._seen_reader_config = True

        if t == "section" and "page-spread" in classes:
            self._spread_depth = 1
            try:
                self._cur_spread_page = int(attrs_dict.get("data-page") or "0")
            except ValueError:
                self._cur_spread_page = 0
            self._cur_has_prev = False
            self._cur_has_next = False
            return

        if self._spread_depth > 0:
            if not is_void:
                self._spread_depth += 1
            if "cue-prev" in classes:
                self._cur_has_prev = True
            if "cue-next" in classes:
                self._cur_has_next = True

        scope_attr = attrs_dict.get("data-ann-scope")
        if scope_attr and not is_void:
            self._in_scope = True
            self._scope_depth = 1
            self._scope_id = scope_attr
            try:
                self._scope_page = int(attrs_dict.get("data-ann-page") or str(self._cur_spread_page or 0))
            except ValueError:
                self._scope_page = self._cur_spread_page or 0
            side_raw = attrs_dict.get("data-ann-side") or ""
            self._scope_side = side_raw if side_raw in ("en", "cn") else ("en" if scope_attr.endswith("-en") else "cn")
            self._scope_buf = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._in_scope:
            self._scope_buf.append(self._raw_start_tag(tag, attrs, self_close=True))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in VOID_TAGS:
            return
        if self._in_scope:
            self._scope_depth -= 1
            if self._scope_depth == 0:
                inner_html = "".join(self._scope_buf)
                blocks = extract_scope_blocks_from_inner_html(
                    inner_html,
                    scope=self._scope_id,
                    page=self._scope_page,
                    side=self._scope_side,
                    base_dirs=self.base_dirs,
                    extract_fig_key_fn=self.extract_fig_key_fn,
                )
                self.scope_pages.append(
                    ScopePageData(
                        scope=self._scope_id,
                        page=self._scope_page,
                        side=self._scope_side,
                        has_prev=False,
                        has_next=False,
                        blocks=blocks,
                    )
                )
                self._in_scope = False
                self._scope_buf = []
                if self._spread_depth > 0:
                    self._spread_depth -= 1
            else:
                self._scope_buf.append(f"</{tag}>")
            return

        if self._spread_depth > 0:
            self._spread_depth -= 1
            if self._spread_depth == 0 and self._cur_spread_page > 0:
                self.pages_cues[self._cur_spread_page] = (self._cur_has_prev, self._cur_has_next)
                self._cur_spread_page = 0

        if t == "body":
            self._seen_body_close = True
        elif t == "html":
            self._seen_html_close = True

    def handle_data(self, data: str) -> None:
        if self._in_scope:
            self._scope_buf.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._in_scope:
            self._scope_buf.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._in_scope:
            self._scope_buf.append(f"&#{name};")

    def finalize(self) -> list[ScopePageData]:
        for sp in self.scope_pages:
            if sp.page in self.pages_cues:
                hp, hn = self.pages_cues[sp.page]
                sp.has_prev = hp
                sp.has_next = hn
        return self.scope_pages


def _candidate_image_dirs_for_prev(prev_path: Path) -> list[Path]:
    dirs: list[Path] = []
    base = prev_path if prev_path.is_dir() else prev_path.parent
    dirs.append(base)
    if base.parent != base:
        dirs.append(base.parent)
    # 兼容 Swarm 结构：2_过程/翻译工作区/<正文或补充>/合并译文_中间稿.md -> 5_结果/中文审读/<正文或补充>/
    parts = list(base.parts)
    for idx, p in enumerate(parts):
        if p == "2_过程" and idx + 1 < len(parts) and parts[idx + 1] == "翻译工作区":
            tail = parts[idx + 2 :]
            cand = Path(*parts[:idx], "5_结果", "中文审读", *tail)
            if cand.is_dir():
                dirs.append(cand)
            if tail and tail[-1] == "块":
                cand2 = Path(*parts[:idx], "5_结果", "中文审读", *tail[:-1])
                if cand2.is_dir():
                    dirs.append(cand2)
    return dirs


def load_prev_scope_pages(
    prev_path: Path, render_mod, *, title: str = ""
) -> tuple[list[ScopePageData], str]:
    """从上一版 HTML、合并译文 Markdown 或译文块目录加载双轨 ScopePageData（fail-closed）。"""
    p = Path(prev_path)
    if not p.exists():
        raise RevisionDiffError(f"上一版参照文件或目录不存在：{p}")

    base_dirs = _candidate_image_dirs_for_prev(p)
    sfx = p.suffix.lower()
    is_html_ext = (not p.is_dir()) and sfx in (".html", ".htm")

    # 显式 .html/.htm 绝不静默降级为 Markdown，防止损坏 HTML 误放行
    is_md_input = (not is_html_ext) and (p.is_dir() or sfx in (".md", ".markdown", ".txt"))
    if not is_html_ext and not is_md_input:
        with p.open("rb") as f:
            head = f.read(256).lstrip(b"\xef\xbb\xbf \t\r\n")
        if not head.startswith(b"<"):
            is_md_input = True

    if is_md_input:
        try:
            merged_md = render_mod._load_input_markdown(p)
        except (FileNotFoundError, ValueError, OSError) as exc:
            raise RevisionDiffError(f"无法读取上一版 Markdown 或块目录：{exc}") from exc
        if not (merged_md or "").strip():
            raise RevisionDiffError(f"上一版 Markdown 内容为空：{p}")
        scope_pages = _render_md_to_scope_pages(merged_md, base_dirs, render_mod, title=title)
        has_any_block = any(
            (not blk.is_empty_note) and (blk.unit_text.strip() or blk.tag == "figure" or blk.table_rows or blk.display_tex)
            for sp in scope_pages
            for blk in sp.blocks
        )
        if not scope_pages or not has_any_block:
            raise RevisionDiffError(f"无法从上一版 Markdown 中提取任何有效内容：{p}")
        return scope_pages, p.name

    with p.open("rb") as f:
        head_bytes = f.read(512).lstrip(b"\xef\xbb\xbf \t\r\n")
    if not head_bytes.startswith(b"<"):
        raise RevisionDiffError(f"上一版 HTML 文件格式损坏（起始非有效 HTML 标签）：{p}")

    raw_html = p.read_text(encoding="utf-8-sig", errors="replace")
    parser = _FullHtmlPrevParser(base_dirs=base_dirs, extract_fig_key_fn=render_mod._extract_fig_key_from_md)
    parser.feed(raw_html)
    parser.close()
    if parser._in_scope or parser._spread_depth > 0:
        raise RevisionDiffError(f"上一版 HTML 文件疑似中途截断（存在未闭合页卡或内容容器）：{p}")
    if not parser._seen_reader_config or not (parser._seen_html_close or parser._seen_body_close):
        raise RevisionDiffError(
            f"上一版 HTML 文件不完整或非 paper-translate-skill 完整导出（缺少 #reader-config 或文档结束标签）：{p}"
        )
    scope_pages = parser.finalize()
    if not scope_pages:
        raise RevisionDiffError(
            f"未在上一版 HTML 中找到任何 data-ann-scope 内容，可能不是 paper-translate-skill 生成的阅读器文件：{p}"
        )
    return scope_pages, p.name


def _render_md_to_scope_pages(
    merged_md: str, base_dirs: list[Path], render_mod, *, title: str = ""
) -> list[ScopePageData]:
    """复刻 render_html 的分页与左右轨解析流程，在内存中将旧版 Markdown 转为 ScopePageData。"""
    text = (merged_md or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    text = render_mod.CTX_COMMENT_RE.sub("", text)
    page_matches = list(render_mod.PAGE_MARKER_RE.finditer(text))
    paged = len(page_matches) > 0

    s_open, s_close, ih_open, ih_close = render_mod._pick_sentinels(text)
    broken_dummy: list[str] = []
    out_dir = base_dirs[0] if base_dirs else Path(".")
    renderer = render_mod._MarkdownRenderer(
        out_dir=out_dir,
        embed=False,
        broken_links=broken_dummy,
        s_open=s_open,
        s_close=s_close,
        ih_open=ih_open,
        ih_close=ih_close,
    )

    preamble_html = ""
    records: list[dict[str, Any]] = []
    running_in_refs = False
    if paged:
        preamble_raw = text[: page_matches[0].start()]
        preamble_clean = render_mod._strip_leading_title_preamble(preamble_raw, title)
        if preamble_clean:
            preamble_html, _ = renderer.render(
                preamble_clean, page_label="pre", collect_toc=False, pair_id="pre-u001"
            )
        by_page: dict[int, list[str]] = {}
        page_order: list[int] = []
        for idx, m in enumerate(page_matches):
            pno = int(m.group(1))
            end_pos = page_matches[idx + 1].start() if idx + 1 < len(page_matches) else len(text)
            chunk_slice = text[m.end() : end_pos]
            if pno not in by_page:
                by_page[pno] = []
                page_order.append(pno)
            by_page[pno].append(chunk_slice)
        for pno in page_order:
            combined_slice = "\n\n".join(by_page[pno])
            cleaned_md, hint_refs_only, hint_figure_only, has_prev, _, has_next, _ = (
                render_mod._extract_page_markers_and_clean(combined_slice)
            )
            units, en_md, cn_md, en_is_raw, has_quotes, running_in_refs = render_mod._split_tracks_paired(
                cleaned_md,
                scope_prefix=f"p{pno}",
                is_refs_only=hint_refs_only,
                is_figure_only=hint_figure_only,
                initial_in_refs=running_in_refs,
                page_num=pno,
                raw_pages_dir=None,
            )
            records.append({
                "page": pno, "scope_prefix": f"p{pno}", "units": units, "en_md": en_md,
                "en_is_raw": en_is_raw, "has_quotes": has_quotes, "is_refs_only": hint_refs_only,
                "is_figure_only": hint_figure_only, "has_prev": has_prev, "has_next": has_next,
            })
    else:
        sections = render_mod._split_unpaged_sections(text, title=title)
        for idx, (_, sec_md) in enumerate(sections, start=1):
            cleaned_md, hint_refs_only, hint_figure_only, has_prev, _, has_next, _ = (
                render_mod._extract_page_markers_and_clean(sec_md)
            )
            units, en_md, cn_md, en_is_raw, has_quotes, running_in_refs = render_mod._split_tracks_paired(
                cleaned_md,
                scope_prefix=f"sec{idx}",
                is_refs_only=hint_refs_only,
                is_figure_only=hint_figure_only,
                initial_in_refs=running_in_refs,
                page_num=None,
                raw_pages_dir=None,
            )
            records.append({
                "page": idx, "scope_prefix": f"sec{idx}", "units": units, "en_md": en_md,
                "en_is_raw": en_is_raw, "has_quotes": has_quotes, "is_refs_only": hint_refs_only,
                "is_figure_only": hint_figure_only, "has_prev": has_prev, "has_next": has_next,
            })

    scope_pages: list[ScopePageData] = []
    if preamble_html:
        scope_pages.append(
            ScopePageData(
                scope="pre-cn",
                page=0,
                side="cn",
                has_prev=False,
                has_next=False,
                blocks=extract_scope_blocks_from_inner_html(
                    preamble_html,
                    scope="pre-cn",
                    page=0,
                    side="cn",
                    base_dirs=base_dirs,
                    extract_fig_key_fn=render_mod._extract_fig_key_from_md,
                ),
            )
        )
    for rec in records:
        pno = rec["page"]
        sp = rec["scope_prefix"]
        en_parts: list[str] = []
        if not (rec["is_figure_only"] and not rec["has_quotes"]) and not rec["en_is_raw"]:
            for u in rec["units"]:
                for c_md, c_refs in u["en_chunks"]:
                    ph, _ = renderer.render(
                        c_md, page_label=f"en-{pno}", collect_toc=False,
                        pair_id=u["pair_id"], in_refs=c_refs,
                    )
                    if ph:
                        en_parts.append(ph)
        en_html = "\n".join(en_parts)

        cn_parts: list[str] = []
        for u in rec["units"]:
            for c_md, c_refs in u["cn_chunks"]:
                ph, _ = renderer.render(
                    c_md, page_label=pno, collect_toc=False,
                    pair_id=u["pair_id"], in_refs=c_refs,
                )
                if ph:
                    cn_parts.append(ph)
        cn_html = "\n".join(cn_parts)

        for side_name, side_html in (("en", en_html), ("cn", cn_html)):
            blocks = extract_scope_blocks_from_inner_html(
                side_html,
                scope=f"{sp}-{side_name}",
                page=pno,
                side=side_name,
                base_dirs=base_dirs,
                extract_fig_key_fn=render_mod._extract_fig_key_from_md,
            )
            scope_pages.append(
                ScopePageData(
                    scope=f"{sp}-{side_name}",
                    page=pno,
                    side=side_name,
                    has_prev=bool(rec["has_prev"]),
                    has_next=bool(rec["has_next"]),
                    blocks=blocks,
                )
            )
    return scope_pages


# ---------------------------------------------------------------------------
# 跨页断句缝合（消除版面漂移引起的假改动）
# ---------------------------------------------------------------------------


def _is_cn_placeholder_block(blk: DomBlock) -> bool:
    return blk.readable_text.strip() in CN_PLACEHOLDER_PATTERNS


def _build_logical_items(scope_pages: list[ScopePageData], side: str) -> list[LogicalItem]:
    """按页序为单侧（cn/en）构造逻辑块列表，并在 has_next -> has_prev 处自动缝合跨页断句。"""
    pages = sorted(
        [sp for sp in scope_pages if sp.side == side and sp.page > 0],
        key=lambda sp: sp.page,
    )
    # 保留 page==0 的前置说明
    pre_pages = [sp for sp in scope_pages if sp.side == side and sp.page <= 0]
    ordered_pages = pre_pages + pages

    # 识别需要与下一页首段合并的 (page_idx, block_list_idx)
    merge_tail_to_next: dict[tuple[int, int], tuple[int, int]] = {}
    merged_heads: set[tuple[int, int]] = set()

    for pi in range(len(ordered_pages) - 1):
        cur_p = ordered_pages[pi]
        nxt_p = ordered_pages[pi + 1]
        if cur_p.page <= 0 or nxt_p.page != cur_p.page + 1:
            continue
        if not (cur_p.has_next and nxt_p.has_prev):
            continue
        tail_idx = None
        for bi in range(len(cur_p.blocks) - 1, -1, -1):
            b = cur_p.blocks[bi]
            if b.tag != "p" or b.block_kind != "body" or b.is_empty_note or not b.readable_text.strip():
                continue
            # 若页末段落本身是跨页占位声明，说明完整译文已下移至下页，绝不越过占位符误缝前一段
            if _is_cn_placeholder_block(b):
                tail_idx = None
            else:
                tail_idx = bi
            break
        head_idx = None
        for bi in range(len(nxt_p.blocks)):
            b = nxt_p.blocks[bi]
            if b.tag != "p" or b.block_kind != "body" or b.is_empty_note or not b.readable_text.strip():
                continue
            # 若页首段落本身是承上页占位声明，说明完整译文已在上页，绝不越过占位符误缝后一段
            if _is_cn_placeholder_block(b):
                head_idx = None
            else:
                head_idx = bi
            break
        if tail_idx is not None and head_idx is not None:
            merge_tail_to_next[(pi, tail_idx)] = (pi + 1, head_idx)
            merged_heads.add((pi + 1, head_idx))

    items: list[LogicalItem] = []
    for pi, sp in enumerate(ordered_pages):
        for bi, blk in enumerate(sp.blocks):
            if blk.tag == "hr" or blk.is_empty_note or _is_cn_placeholder_block(blk):
                continue
            if not blk.unit_text.strip() and blk.tag != "figure" and not blk.table_rows and not blk.display_tex:
                continue
            if (pi, bi) in merged_heads:
                continue

            # 若本块开启了跨页链，沿链条收集全部碎片
            chain: list[DomBlock] = [blk]
            cur_key = (pi, bi)
            while cur_key in merge_tail_to_next:
                nxt_key = merge_tail_to_next[cur_key]
                chain.append(ordered_pages[nxt_key[0]].blocks[nxt_key[1]])
                cur_key = nxt_key

            if len(chain) == 1:
                items.append(
                    LogicalItem(
                        side=side,
                        block_kind=blk.block_kind,
                        tag=blk.tag,
                        unit_text=blk.unit_text,
                        math_texes=list(blk.math_texes),
                        readable_text=blk.readable_text,
                        slices=[(blk, 0, len(blk.unit_text))],
                        break_offsets=blk.break_offsets,
                        soft_break_offsets=blk.soft_break_offsets,
                        fig_key=blk.fig_key,
                        img_hash=blk.img_hash,
                        img_alt=blk.img_alt,
                        table_rows=blk.table_rows,
                        display_tex=blk.display_tex,
                    )
                )
            else:
                stitched_parts: list[str] = []
                stitched_texes: list[str] = []
                stitched_breaks: list[int] = []
                stitched_soft_breaks: list[int] = []
                slices: list[tuple[DomBlock, int, int]] = []
                cursor = 0
                for idx_c, piece in enumerate(chain):
                    if idx_c > 0:
                        prev_str = stitched_parts[-1]
                        sep = _stitch_separator(prev_str, piece.unit_text, side)
                        if sep:
                            stitched_parts.append(sep)
                            cursor += len(sep)
                    start_c = cursor
                    stitched_parts.append(piece.unit_text)
                    stitched_texes.extend(piece.math_texes)
                    for brk in piece.break_offsets:
                        stitched_breaks.append(start_c + brk)
                    for sbrk in piece.soft_break_offsets:
                        stitched_soft_breaks.append(start_c + sbrk)
                    cursor += len(piece.unit_text)
                    slices.append((piece, start_c, cursor))
                stitched_unit = "".join(stitched_parts)
                stitched_breaks_t = tuple(sorted(p for p in stitched_breaks if 0 < p < len(stitched_unit)))
                stitched_soft_t = tuple(sorted(p for p in stitched_soft_breaks if 0 < p < len(stitched_unit) and p not in stitched_breaks))
                items.append(
                    LogicalItem(
                        side=side,
                        block_kind=blk.block_kind,
                        tag=blk.tag,
                        unit_text=stitched_unit,
                        math_texes=stitched_texes,
                        readable_text=_expand_unit_text(stitched_unit, stitched_texes, stitched_breaks_t + stitched_soft_t),
                        slices=slices,
                        break_offsets=stitched_breaks_t,
                        soft_break_offsets=stitched_soft_t,
                    )
                )
    return items


def _stitch_separator(left: str, right: str, side: str) -> str:
    if not left or not right:
        return ""
    if left[-1].isspace() or right[0].isspace():
        return ""
    if side == "en":
        return " "
    # 中文侧：汉字/中文标点间不插空格，ASCII 词间插空格
    lc, rc = left[-1], right[0]
    if ("\u4e00" <= lc <= "\u9fff" or lc in "，。；：！？、）》」』") or (
        "\u4e00" <= rc <= "\u9fff" or rc in "（《「『"
    ):
        return ""
    return " "


# ---------------------------------------------------------------------------
# L1 块级对齐 + L2 细粒度词元 Diff 与智能桥接
# ---------------------------------------------------------------------------


@dataclass
class _Tok:
    cmp: str
    u_start: int
    u_end: int
    readable: str
    is_ws: bool
    is_punct: bool
    is_break: bool = False


def _tokenize_item(
    unit_text: str,
    math_texes: list[str],
    side: str,
    break_offsets: tuple[int, ...] = (),
    soft_break_offsets: tuple[int, ...] = (),
) -> list[_Tok]:
    pat = CN_TOKEN_RE if side == "cn" else EN_TOKEN_RE
    hard_set = {p for p in (break_offsets or ()) if 0 < p < len(unit_text)}
    all_cuts = sorted(hard_set | {p for p in (soft_break_offsets or ()) if 0 < p < len(unit_text)})
    cut_pts = [0] + all_cuts + [len(unit_text)]
    toks: list[_Tok] = []
    mi = 0
    for seg_idx in range(len(cut_pts) - 1):
        seg_s, seg_e = cut_pts[seg_idx], cut_pts[seg_idx + 1]
        if seg_idx > 0:
            # 列表项 / 子段硬边界设 is_break=True；<br> 软断行设 is_break=False，防粘连又不阻断行内桥接
            is_hard = seg_s in hard_set
            toks.append(_Tok(cmp=" ", u_start=seg_s, u_end=seg_s, readable=" ", is_ws=True, is_punct=False, is_break=is_hard))
        seg_txt = unit_text[seg_s:seg_e]
        for m in pat.finditer(seg_txt):
            raw = m.group(0)
            s, e = seg_s + m.start(), seg_s + m.end()
            if raw == MATH_CHAR:
                tex = math_texes[mi] if mi < len(math_texes) else "[公式]"
                mi += 1
                toks.append(_Tok(cmp="MATH:" + _norm_tex(tex), u_start=s, u_end=e, readable=tex, is_ws=False, is_punct=False))
            elif raw.isspace():
                toks.append(_Tok(cmp=" ", u_start=s, u_end=e, readable=raw, is_ws=True, is_punct=False))
            else:
                is_p = bool(CN_PUNCT_RE.match(raw))
                toks.append(_Tok(cmp=raw, u_start=s, u_end=e, readable=raw, is_ws=False, is_punct=is_p))
    return toks


def _split_sentence_bounds(
    unit_text: str, side: str, break_offsets: tuple[int, ...] = ()
) -> list[tuple[int, int]]:
    """切分句子起止索引（基于 unit_text 精确偏移），并在 <li>/<br> 边界处切分避免跨项提升。"""
    n = len(unit_text)
    if n == 0:
        return []
    brk_set = {p for p in (break_offsets or ()) if 0 < p < n}
    bounds: list[tuple[int, int]] = []
    start = 0
    i = 0
    while i < n:
        if i in brk_set and i > start:
            bounds.append((start, i))
            start = i
            while start < n and unit_text[start].isspace():
                start += 1
            i = start
            continue
        ch = unit_text[i]
        is_end = False
        if side == "cn":
            if ch in "。！？；":
                is_end = True
                while i + 1 < n and unit_text[i + 1] in "”’」』）)》" and (i + 1) not in brk_set:
                    i += 1
        else:
            if ch in ".!?;":
                nxt = unit_text[i + 1] if i + 1 < n else ""
                if (not nxt or nxt.isspace() or (i + 1) in brk_set or nxt in "\"')]}”’") and not (
                    ch == "." and EN_ABBREV_END_RE.search(unit_text[max(0, i - 16) : i + 1])
                ):
                    is_end = True
                    while i + 1 < n and unit_text[i + 1] in "\"')]}”’" and (i + 1) not in brk_set:
                        i += 1
        if is_end:
            bounds.append((start, i + 1))
            start = i + 1
            while start < n and unit_text[start].isspace() and start not in brk_set:
                start += 1
            i = start
            continue
        i += 1
    if start < n:
        bounds.append((start, n))
    return bounds


def _non_ws_len(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _gap_is_bridgeable(gap_toks: list[_Tok], side: str) -> bool:
    """判断两段改动之间的未改间隔是否足够短，适合桥接防“斑马线”（严禁跨句末标点或 <li> 边界桥接）。"""
    if any(t.is_break for t in gap_toks):
        return False
    non_ws = [t for t in gap_toks if not t.is_ws]
    if not non_ws:
        return True
    sent_stops = "。！？；" if side == "cn" else ".!?;"
    if any(t.is_punct and t.readable in sent_stops for t in non_ws):
        return False
    if all(t.is_punct for t in non_ws):
        return True
    if side == "cn":
        total_chars = sum(len(t.readable) for t in non_ws if not t.is_punct)
        if total_chars <= 6:
            return True
        words_only = [t.readable for t in non_ws if not t.is_punct]
        if len(words_only) <= 3 and all(w in CN_CONNECTOR_WORDS for w in words_only):
            return True
        return False
    # en
    words_only = [t.readable for t in non_ws if not t.is_punct]
    if len(words_only) <= 2 and sum(len(w) for w in words_only) <= 14:
        return True
    if len(words_only) <= 3 and all(w.lower() in EN_CONNECTOR_WORDS for w in words_only):
        return True
    return False


def _trim_span(unit_text: str, s: int, e: int) -> tuple[int, int]:
    while s < e and unit_text[s].isspace():
        s += 1
    while e > s and unit_text[e - 1].isspace():
        e -= 1
    return s, e


@dataclass
class _RawSpan:
    kind: str  # "replace" | "insert" | "delete"
    n_start: int  # token idx in new
    n_end: int
    o_start: int  # token idx in old
    o_end: int


def _diff_logical_texts(
    old_item: LogicalItem, new_item: LogicalItem, side: str
) -> list[dict[str, Any]]:
    """对已配对的新旧文本执行 L2 词元级 Diff + 短间隔桥接 + 句/段级平滑，返回 stitched 坐标下的 span 列表。"""
    old_toks = _tokenize_item(
        old_item.unit_text, old_item.math_texes, side, old_item.break_offsets, old_item.soft_break_offsets
    )
    new_toks = _tokenize_item(
        new_item.unit_text, new_item.math_texes, side, new_item.break_offsets, new_item.soft_break_offsets
    )

    old_cmps = [t.cmp for t in old_toks]
    new_cmps = [t.cmp for t in new_toks]
    if old_cmps == new_cmps:
        return []

    # 纯空白差异忽略（按非空白词元序列比对，保留英文 "a part" vs "apart" 等词边界差异）
    if [t.cmp for t in old_toks if not t.is_ws] == [t.cmp for t in new_toks if not t.is_ws]:
        return []

    sm = difflib.SequenceMatcher(None, old_cmps, new_cmps, autojunk=False)
    raw_ops: list[_RawSpan] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        o_nonws = [t.cmp for t in old_toks[i1:i2] if not t.is_ws]
        n_nonws = [t.cmp for t in new_toks[j1:j2] if not t.is_ws]
        if o_nonws == n_nonws:
            continue
        o_seg = "".join(o_nonws)
        n_seg = "".join(n_nonws)
        if not n_nonws and o_nonws:
            raw_ops.append(_RawSpan("delete", j1, j1, i1, i2))
        elif n_nonws and not o_nonws:
            raw_ops.append(_RawSpan("insert", j1, j2, i1, i1))
        elif CN_PUNCT_RE.match(n_seg) and sum(1 for c in o_seg if not CN_PUNCT_RE.match(c)) >= 4:
            # 仅剩孤立标点替换但实际删去较长内容时，转为清晰可见的删减微标（▾），避免 1 字符下划线过小
            raw_ops.append(_RawSpan("delete", j1, j1, i1, i2))
        else:
            raw_ops.append(_RawSpan("replace", j1, j2, i1, i2))

    if not raw_ops:
        return []

    # 1. 短间隔自动桥接
    merged: list[_RawSpan] = [raw_ops[0]]
    for op in raw_ops[1:]:
        prev = merged[-1]
        gap = new_toks[prev.n_end : op.n_start]
        if _gap_is_bridgeable(gap, side):
            n_s = prev.n_start
            n_e = op.n_end
            o_s = prev.o_start
            o_e = op.o_end
            if n_e > n_s:
                kind = "replace" if o_e > o_s else "insert"
            else:
                kind = "delete"
            merged[-1] = _RawSpan(kind, n_s, n_e, o_s, o_e)
        else:
            merged.append(op)

    # 转为 unit_text 字符偏移区间
    def tok_range_to_units(ts: int, te: int) -> tuple[int, int]:
        if te <= ts:
            pos = new_toks[ts].u_start if ts < len(new_toks) else len(new_item.unit_text)
            return pos, pos
        return new_toks[ts].u_start, new_toks[te - 1].u_end

    def old_tok_text(os_: int, oe_: int) -> str:
        if oe_ <= os_:
            return ""
        return "".join(t.readable for t in old_toks[os_:oe_]).strip()

    spans: list[dict[str, Any]] = []
    for m in merged:
        us, ue = tok_range_to_units(m.n_start, m.n_end)
        if m.kind == "delete":
            ot = _truncate(old_tok_text(m.o_start, m.o_end), MAX_DEL_SNIPPET)
            if ot:
                spans.append({
                    "kind": "delete",
                    "start": us,
                    "end": us,
                    "oldText": ot,
                    "o_start": m.o_start,
                    "o_end": m.o_end,
                })
        else:
            us, ue = _trim_span(new_item.unit_text, us, ue)
            if ue > us:
                ot = _truncate(old_tok_text(m.o_start, m.o_end), MAX_OLD_SNIPPET) if m.kind == "replace" else ""
                spans.append({
                    "kind": m.kind,
                    "start": us,
                    "end": ue,
                    "oldText": ot,
                    "o_start": m.o_start,
                    "o_end": m.o_end,
                })

    if not spans:
        return []

    # 2. 句级平滑（单句非空白覆盖率 >= 55% 提升为整句连贯下划线）
    sent_bounds = _split_sentence_bounds(new_item.unit_text, side, new_item.break_offsets)
    if sent_bounds:
        promoted: list[dict[str, Any]] = []
        used_span_idxs: set[int] = set()
        for sb_s, sb_e in sent_bounds:
            sb_s_t, sb_e_t = _trim_span(new_item.unit_text, sb_s, sb_e)
            sent_nws = _non_ws_len(new_item.unit_text[sb_s_t:sb_e_t])
            if sent_nws <= 0:
                continue
            inside_idxs = [
                idx for idx, sp in enumerate(spans)
                if idx not in used_span_idxs
                and (
                    (sp["kind"] != "delete" and sp["start"] >= sb_s and sp["end"] <= sb_e)
                    or (sp["kind"] == "delete" and sb_s <= sp["start"] <= sb_e)
                )
            ]
            if not inside_idxs:
                continue
            cov_nws = sum(
                _non_ws_len(new_item.unit_text[spans[idx]["start"] : spans[idx]["end"]])
                for idx in inside_idxs
                if spans[idx]["kind"] != "delete"
            )
            if cov_nws / sent_nws >= 0.55 and (len(inside_idxs) >= 2 or cov_nws / sent_nws >= 0.72):
                for idx in inside_idxs:
                    used_span_idxs.add(idx)
                o_s_min = min(spans[idx]["o_start"] for idx in inside_idxs)
                o_e_max = max(spans[idx]["o_end"] for idx in inside_idxs)
                ot = _truncate(old_tok_text(o_s_min, o_e_max), MAX_OLD_SNIPPET)
                promoted.append({
                    "kind": "replace" if ot else "insert",
                    "start": sb_s_t,
                    "end": sb_e_t,
                    "oldText": ot,
                    "o_start": o_s_min,
                    "o_end": o_e_max,
                })
        if used_span_idxs:
            for idx, sp in enumerate(spans):
                if idx not in used_span_idxs:
                    promoted.append(sp)
            promoted.sort(key=lambda x: (x["start"], 0 if x["kind"] == "delete" else 1))
            spans = promoted

    # 防御性合并任何重叠的非 delete 区间，保证输出单调严格不重叠
    non_del_raw = sorted(
        [sp for sp in spans if sp["kind"] != "delete"],
        key=lambda x: (x["start"], -x["end"]),
    )
    del_raw = [sp for sp in spans if sp["kind"] == "delete"]
    coalesced_nd: list[dict[str, Any]] = []
    for sp in non_del_raw:
        if coalesced_nd and sp["start"] < coalesced_nd[-1]["end"]:
            prev = coalesced_nd[-1]
            prev["end"] = max(prev["end"], sp["end"])
            prev["o_start"] = min(prev.get("o_start", 0), sp.get("o_start", 0))
            prev["o_end"] = max(prev.get("o_end", 0), sp.get("o_end", 0))
            ot = _truncate(old_tok_text(prev["o_start"], prev["o_end"]), MAX_OLD_SNIPPET)
            prev["oldText"] = ot
            if ot:
                prev["kind"] = "replace"
        else:
            coalesced_nd.append(sp)
    spans = sorted(
        coalesced_nd + del_raw,
        key=lambda x: (x["start"], 0 if x["kind"] == "delete" else 1),
    )

    # 3. 段级平滑（整段非空白覆盖率 >= 65% 合并为整段连贯下划线；<ul>/<ol> 列表保持逐项粒度防误染未改项）
    if new_item.tag not in ("ul", "ol"):
        para_s, para_e = _trim_span(new_item.unit_text, 0, len(new_item.unit_text))
        para_nws = _non_ws_len(new_item.unit_text[para_s:para_e])
        if para_nws > 0:
            total_cov = sum(
                _non_ws_len(new_item.unit_text[sp["start"] : sp["end"]])
                for sp in spans
                if sp["kind"] != "delete"
            )
            if total_cov / para_nws >= 0.65 and (len(spans) >= 2 or total_cov / para_nws >= 0.8):
                ot = _truncate(old_item.readable_text, MAX_OLD_SNIPPET)
                spans = [{
                    "kind": "replace" if ot else "insert",
                    "start": para_s,
                    "end": para_e,
                    "oldText": ot,
                }]

    # 4. 清理落在已有 replace/insert 区间内部或紧邻边界的冗余 delete 符号
    non_del = [sp for sp in spans if sp["kind"] != "delete"]
    cleaned: list[dict[str, Any]] = []
    for sp in spans:
        if sp["kind"] == "delete":
            pos = sp["start"]
            if any(nd["start"] - 1 <= pos <= nd["end"] + 1 for nd in non_del):
                continue
        cleaned.append({
            "kind": sp["kind"],
            "start": sp["start"],
            "end": sp["end"],
            "oldText": sp.get("oldText", ""),
        })
    return cleaned


def _kind_compatible(k1: str, k2: str) -> bool:
    if k1 == k2:
        return True
    prose = {"body", "refs", "figcaption"}
    return k1 in prose and k2 in prose


def _make_ngrams(text: str) -> set[str]:
    if not text:
        return set()
    if len(text) < 4:
        return set(text)
    step = max(1, len(text) // 80)
    return {text[i : i + 3] for i in range(0, len(text) - 2, step)}


def _quick_ngram_overlap(a: str, b: str) -> float:
    sa = _make_ngrams(a)
    sb = _make_ngrams(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / max(1, min(len(sa), len(sb)))


def _align_non_figure_blocks(
    old_items: list[LogicalItem], new_items: list[LogicalItem]
) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """返回 (paired[(old_i, new_j)], added_new_js, deleted_old_is)。"""
    old_fps = [_norm_fp(it.readable_text) for it in old_items]
    new_fps = [_norm_fp(it.readable_text) for it in new_items]

    sm = difflib.SequenceMatcher(None, old_fps, new_fps, autojunk=False)
    paired: list[tuple[int, int]] = []
    added: list[int] = []
    deleted: list[int] = []

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for off in range(i2 - i1):
                paired.append((i1 + off, j1 + off))
            continue
        if tag == "insert":
            added.extend(range(j1, j2))
            continue
        if tag == "delete":
            deleted.extend(range(i1, i2))
            continue

        # replace gap: 局部贪心相似度配对（大 gap 走 3-gram 倒排索引避免 O(N^2) 卡顿）
        o_indices = list(range(i1, i2))
        n_indices = list(range(j1, j2))

        # 1-to-1 同类型直接降阈值配对（如整段重写仍作为修改而非删+增）
        is_one_to_one = (len(o_indices) == 1 and len(n_indices) == 1)

        candidates: list[tuple[float, int, int]] = []
        use_prefilter = (len(o_indices) * len(n_indices) > 400)
        inv_index: dict[str, list[int]] = {}
        n_gram_sizes: dict[int, int] = {}
        if use_prefilter:
            max_df = max(12, len(n_indices) // 2)
            for nj in n_indices:
                grams = _make_ngrams(new_fps[nj])
                n_gram_sizes[nj] = len(grams)
                for g in grams:
                    inv_index.setdefault(g, []).append(nj)
            inv_index = {g: lst for g, lst in inv_index.items() if len(lst) <= max_df}

        for oi in o_indices:
            o_it = old_items[oi]
            o_fp = old_fps[oi]
            if use_prefilter:
                o_grams = _make_ngrams(o_fp)
                o_len = len(o_grams)
                hit_counts: dict[int, int] = {}
                for g in o_grams:
                    for nj in inv_index.get(g, ()):
                        hit_counts[nj] = hit_counts.get(nj, 0) + 1
                scored_cands: list[tuple[float, int]] = []
                for nj, hits in hit_counts.items():
                    if not _kind_compatible(o_it.block_kind, new_items[nj].block_kind):
                        continue
                    denom = max(1, min(o_len, n_gram_sizes.get(nj, 1)))
                    scored_cands.append((hits / denom, nj))
                scored_cands.sort(reverse=True)
                cand_set: list[int] = [nj for _, nj in scored_cands[:8]]
                # 补入相对位置近邻，保证极短块或高频词块不漏配对
                rel_pos = int((oi - i1) * len(n_indices) / max(1, len(o_indices)))
                for delta in (-2, -1, 0, 1, 2):
                    pos_idx = rel_pos + delta
                    if 0 <= pos_idx < len(n_indices):
                        nj = n_indices[pos_idx]
                        if nj not in cand_set and _kind_compatible(o_it.block_kind, new_items[nj].block_kind):
                            cand_set.append(nj)
                cand_njs = cand_set
            else:
                cand_njs = [
                    nj for nj in n_indices
                    if _kind_compatible(o_it.block_kind, new_items[nj].block_kind)
                ]
            for nj in cand_njs:
                n_it = new_items[nj]
                n_fp = new_fps[nj]
                if not o_fp and not n_fp:
                    score = 1.0
                else:
                    # 截断超长块加速比率计算
                    a_s = o_fp[:1200]
                    b_s = n_fp[:1200]
                    score = difflib.SequenceMatcher(None, a_s, b_s, autojunk=False).ratio()
                # 轻微保序加分
                o_pos = (oi - i1) / max(1, len(o_indices))
                n_pos = (nj - j1) / max(1, len(n_indices))
                score_adj = score + 0.04 * (1.0 - abs(o_pos - n_pos))

                min_th = 0.20 if is_one_to_one else (0.25 if o_it.block_kind in ("table", "math") else 0.30)
                if score >= min_th:
                    candidates.append((score_adj, oi, nj))

        candidates.sort(key=lambda x: x[0], reverse=True)
        used_o: set[int] = set()
        used_n: set[int] = set()
        for _, oi, nj in candidates:
            if oi in used_o or nj in used_n:
                continue
            used_o.add(oi)
            used_n.add(nj)
            paired.append((oi, nj))

        for oi in o_indices:
            if oi not in used_o:
                deleted.append(oi)
        for nj in n_indices:
            if nj not in used_n:
                added.append(nj)

    paired.sort(key=lambda x: x[1])
    return paired, added, deleted


# ---------------------------------------------------------------------------
# 表格、图表与显示公式对照
# ---------------------------------------------------------------------------


def _diff_tables(
    old_rows: list[list[str]], new_rows: list[list[str]]
) -> tuple[bool, list[dict[str, Any]]]:
    """比对两个 GFM 表格矩阵，返回 (table_changed, cell_changes)。"""
    norm_old = [[_norm_ws(c) for c in r] for r in old_rows]
    norm_new = [[_norm_ws(c) for c in r] for r in new_rows]
    if norm_old == norm_new:
        return False, []
    if not new_rows:
        return False, []

    cell_changes: list[dict[str, Any]] = []
    struct_changed = False

    o_fps = [" | ".join(r).lower() for r in norm_old]
    n_fps = [" | ".join(r).lower() for r in norm_new]
    sm = difflib.SequenceMatcher(None, o_fps, n_fps, autojunk=False)
    sm_ops = sm.get_opcodes()

    # 若行数相同且 SequenceMatcher 对齐出的相同行并未多于逐行对应（如原地改数或删尾列），走逐行对应；
    # 否则（行数变化，或同增同删导致行错位）走 SequenceMatcher 行对齐，消除未改行的错位假标。
    use_index_zip = False
    if len(old_rows) == len(new_rows):
        zip_exact = sum(1 for a, b in zip(o_fps, n_fps) if a == b)
        sm_exact = sum((i2 - i1) for tag, i1, i2, _, _ in sm_ops if tag == "equal")
        if sm_exact <= zip_exact:
            use_index_zip = True

    if use_index_zip:
        for r_idx, (o_row, n_row) in enumerate(zip(old_rows, new_rows)):
            if len(o_row) != len(n_row):
                struct_changed = True
            for c_idx, nv in enumerate(n_row):
                ov = o_row[c_idx] if c_idx < len(o_row) else ""
                if _norm_ws(ov) != _norm_ws(nv):
                    cell_changes.append({
                        "row": r_idx, "col": c_idx,
                        "oldText": _truncate(ov, 140),
                    })
        return bool(cell_changes) or struct_changed, cell_changes

    for tag, i1, i2, j1, j2 in sm_ops:
        if tag == "equal":
            # 行指纹忽略大小写，equal 行仍需逐格核查大小写差异或列数变化
            for off in range(i2 - i1):
                o_row = old_rows[i1 + off]
                n_row = new_rows[j1 + off]
                if len(o_row) != len(n_row):
                    struct_changed = True
                for c_idx, nv in enumerate(n_row):
                    ov = o_row[c_idx] if c_idx < len(o_row) else ""
                    if _norm_ws(ov) != _norm_ws(nv):
                        cell_changes.append({
                            "row": j1 + off, "col": c_idx,
                            "oldText": _truncate(ov, 140),
                        })
            continue
        if tag == "delete":
            struct_changed = True
            continue
        if tag == "insert":
            struct_changed = True
            for r_idx in range(j1, j2):
                for c_idx in range(len(new_rows[r_idx])):
                    cell_changes.append({"row": r_idx, "col": c_idx, "oldText": ""})
        elif tag == "replace":
            if (i2 - i1) != (j2 - j1):
                struct_changed = True
            for off, r_idx in enumerate(range(j1, j2)):
                o_row = old_rows[i1 + off] if (i1 + off) < i2 else []
                if len(o_row) != len(new_rows[r_idx]):
                    struct_changed = True
                for c_idx, nv in enumerate(new_rows[r_idx]):
                    ov = o_row[c_idx] if c_idx < len(o_row) else ""
                    if _norm_ws(ov) != _norm_ws(nv):
                        cell_changes.append({
                            "row": r_idx, "col": c_idx,
                            "oldText": _truncate(ov, 140),
                        })
    return bool(cell_changes) or struct_changed, cell_changes


def _match_figures(
    old_figs: list[LogicalItem], new_figs: list[LogicalItem]
) -> tuple[list[tuple[LogicalItem, LogicalItem]], list[LogicalItem], list[LogicalItem]]:
    """按 fig_key 优先、其次图注/文件名相似度配对旧图与新图，返回 (paired, added, deleted)。"""
    paired: list[tuple[LogicalItem, LogicalItem]] = []
    used_old: set[int] = set()
    used_new: set[int] = set()

    # 1. fig_key 精确配对（保留同名顺序）
    old_by_key: dict[tuple[str, str], list[int]] = {}
    for oi, it in enumerate(old_figs):
        if it.fig_key is not None:
            old_by_key.setdefault(it.fig_key, []).append(oi)

    for nj, nit in enumerate(new_figs):
        if nit.fig_key is not None and old_by_key.get(nit.fig_key):
            oi = old_by_key[nit.fig_key].pop(0)
            used_old.add(oi)
            used_new.add(nj)
            paired.append((old_figs[oi], nit))

    # 2. 剩余按图注或图像哈希配对
    rem_old = [oi for oi in range(len(old_figs)) if oi not in used_old]
    rem_new = [nj for nj in range(len(new_figs)) if nj not in used_new]
    for nj in list(rem_new):
        nit = new_figs[nj]
        best_oi = None
        best_score = 0.0
        for oi in rem_old:
            if oi in used_old:
                continue
            oit = old_figs[oi]
            if nit.img_hash and oit.img_hash and nit.img_hash == oit.img_hash:
                best_oi = oi
                best_score = 1.0
                break
            if nit.readable_text and oit.readable_text:
                sc = difflib.SequenceMatcher(
                    None, _norm_fp(oit.readable_text)[:500], _norm_fp(nit.readable_text)[:500], autojunk=False
                ).ratio()
                if sc > best_score and sc >= 0.40:
                    best_score = sc
                    best_oi = oi
        if best_oi is not None:
            used_old.add(best_oi)
            used_new.add(nj)
            paired.append((old_figs[best_oi], nit))

    added = [new_figs[nj] for nj in range(len(new_figs)) if nj not in used_new]
    deleted = [old_figs[oi] for oi in range(len(old_figs)) if oi not in used_old]
    return paired, added, deleted


def _find_quote_span(unit_text: str, quote: str) -> tuple[int, int] | None:
    """在 unit_text 中精确查找 quote 的码点起止偏移，兼容大小写与多空白且避免 .lower() 长度漂移。"""
    if not unit_text or not quote:
        return None
    exact = unit_text.find(quote)
    if exact != -1:
        return exact, exact + len(quote)

    q_norm = _norm_ws(quote).lower()
    if not q_norm:
        return None

    norm_chars: list[str] = []
    orig_starts: list[int] = []
    orig_ends: list[int] = []
    in_ws = False
    for idx, ch in enumerate(unit_text):
        if ch.isspace():
            if norm_chars and not in_ws:
                norm_chars.append(" ")
                orig_starts.append(idx)
                orig_ends.append(idx + 1)
                in_ws = True
            elif in_ws and orig_ends:
                orig_ends[-1] = idx + 1
            continue
        in_ws = False
        low = ch.lower()
        for lc in low:
            norm_chars.append(lc)
            orig_starts.append(idx)
            orig_ends.append(idx + 1)
    while norm_chars and norm_chars[-1] == " ":
        norm_chars.pop()
        orig_starts.pop()
        orig_ends.pop()

    norm_str = "".join(norm_chars)
    pos = norm_str.find(q_norm)
    if pos == -1:
        return None
    end_idx = pos + len(q_norm) - 1
    if end_idx >= len(orig_ends):
        return None
    return orig_starts[pos], orig_ends[end_idx]


# ---------------------------------------------------------------------------
# 可选 --prev-annotations 未改动位置兜底锚点（绝不导入旧批注正文）
# ---------------------------------------------------------------------------


def _compute_fallback_anchors(
    prev_annotations_path: Path,
    new_scope_pages: list[ScopePageData],
    changed_block_keys: set[tuple[str, int]],
    changed_pair_ids: set[str],
) -> list[dict[str, Any]]:
    """读取上一轮可执行批注定位线索，仅在对应新版块未发生任何变更时放置极简位置锚点。"""
    try:
        loaded = extract_annotations.load_source(prev_annotations_path)
    except (FileNotFoundError, ValueError, OSError) as exc:
        raise RevisionDiffError(f"无法解析上一轮批注文件：{exc}") from exc
    actionable = [a for a in loaded.get("allAnnotations", []) if a.get("actionable")]
    if not actionable:
        return []

    # 收集新版所有可匹配块
    all_blocks: list[DomBlock] = []
    for sp in new_scope_pages:
        for blk in sp.blocks:
            if blk.tag == "hr" or blk.is_empty_note or _is_cn_placeholder_block(blk):
                continue
            if blk.readable_text.strip():
                all_blocks.append(blk)

    if not all_blocks:
        return []

    anchors: list[dict[str, Any]] = []
    seen_blocks: set[tuple[str, int]] = set()

    for ann in actionable:
        side = ann.get("side") or "cn"
        quote = _norm_ws(ann.get("quote") or "")
        pair_cn = _norm_ws(ann.get("pairCn") or "")
        pair_en = _norm_ws(ann.get("pairEn") or "")
        probe_para = pair_cn if side == "cn" else pair_en
        alt_para = pair_en if side == "cn" else pair_cn

        cand_blocks = [b for b in all_blocks if b.side == side]
        if not cand_blocks:
            cand_blocks = all_blocks

        best_blk: DomBlock | None = None
        best_score = 0.0
        best_span: tuple[int, int] | None = None

        # 优先 quote 精确子串命中（≥6 字符避免短词误命中）
        if len(quote) >= 6:
            for blk in cand_blocks:
                found_span = _find_quote_span(blk.unit_text, quote)
                if found_span is not None:
                    sc = 1.0
                    if probe_para:
                        p_sc = difflib.SequenceMatcher(
                            None, _norm_fp(probe_para)[:400], _norm_fp(blk.readable_text)[:400], autojunk=False
                        ).ratio()
                        sc = 0.7 + 0.3 * p_sc
                    if sc > best_score:
                        best_score = sc
                        best_blk = blk
                        best_span = found_span

        # 退化为整段相似度定位（阈值 0.62，防误报）
        if best_blk is None and (probe_para or quote):
            target_fp = _norm_fp(probe_para or quote)[:500]
            for blk in cand_blocks:
                blk_fp = _norm_fp(blk.readable_text)[:500]
                if not blk_fp:
                    continue
                if _quick_ngram_overlap(target_fp, blk_fp) < 0.25:
                    continue
                sc = difflib.SequenceMatcher(None, target_fp, blk_fp, autojunk=False).ratio()
                if sc > best_score and sc >= 0.62:
                    best_score = sc
                    best_blk = blk
                    best_span = None

        # 若未在本侧命中且存在对侧段落，尝试对侧（兼容流式与分页切换）
        if best_blk is None and alt_para:
            alt_side = "en" if side == "cn" else "cn"
            alt_fp = _norm_fp(alt_para)[:500]
            for blk in all_blocks:
                if blk.side != alt_side:
                    continue
                blk_fp = _norm_fp(blk.readable_text)[:500]
                if _quick_ngram_overlap(alt_fp, blk_fp) < 0.25:
                    continue
                sc = difflib.SequenceMatcher(None, alt_fp, blk_fp, autojunk=False).ratio()
                if sc > best_score and sc >= 0.65:
                    best_score = sc
                    best_blk = blk
                    best_span = None

        if best_blk is None:
            continue

        bkey = (best_blk.scope, best_blk.block_idx)
        # 若该块或同配对块本轮已有实际改动，则无需放未改动兜底锚点
        if bkey in changed_block_keys or (best_blk.pair_id and best_blk.pair_id in changed_pair_ids):
            continue
        if bkey in seen_blocks:
            continue
        seen_blocks.add(bkey)

        if best_span is not None:
            s0, e0 = _trim_span(best_blk.unit_text, best_span[0], min(best_span[1], len(best_blk.unit_text)))
        else:
            s0, e0 = _trim_span(best_blk.unit_text, 0, min(len(best_blk.unit_text), 80))

        if e0 > s0:
            anchors.append({
                "scope": best_blk.scope,
                "page": best_blk.page,
                "side": best_blk.side,
                "blockIdx": best_blk.block_idx,
                "pairId": best_blk.pair_id,
                "kind": "prev_anchor",
                "start": _cp_to_utf16(best_blk.unit_text, s0),
                "end": _cp_to_utf16(best_blk.unit_text, e0),
                "oldText": "",
            })
    return anchors


# ---------------------------------------------------------------------------
# 主入口：compute_revision_diff
# ---------------------------------------------------------------------------


def compute_revision_diff(
    new_scope_pages: list[ScopePageData],
    *,
    prev_path: Path | str | None,
    prev_annotations_path: Path | str | None = None,
    render_mod,
    title: str = "",
) -> dict[str, Any]:
    """计算新版与上一版之间的完整修改痕载荷，供内嵌至 #pts-revision-diff。"""
    prev_scope_pages: list[ScopePageData] = []
    prev_label = ""
    if prev_path is not None and str(prev_path).strip():
        prev_scope_pages, prev_label = load_prev_scope_pages(Path(prev_path), render_mod, title=title)

    prev_ann_p: Path | None = None
    if prev_annotations_path is not None and str(prev_annotations_path).strip():
        prev_ann_p = Path(prev_annotations_path)
        if not prev_ann_p.is_file():
            raise RevisionDiffError(f"上一轮批注文件不存在：{prev_ann_p}")

    scopes_out: dict[str, list[dict[str, Any]]] = {}
    block_badges: list[dict[str, Any]] = []
    table_cells: list[dict[str, Any]] = []

    changed_block_keys: set[tuple[str, int]] = set()
    changed_pair_ids: set[str] = set()
    changed_pages: set[int] = set()

    cn_spans_cnt = 0
    en_spans_cnt = 0
    del_cnt = 0
    updated_figs_cnt = 0
    updated_tables_cnt = 0
    updated_math_cnt = 0

    def add_scope_entry(blk: DomBlock, entry: dict[str, Any]) -> None:
        nonlocal cn_spans_cnt, en_spans_cnt, del_cnt
        # 统一在此处将 Python 码点偏移换算为 JS UTF-16 code-unit 偏移，确保非 BMP 符号/emoji 零偏移
        emitted = dict(entry)
        emitted["start"] = _cp_to_utf16(blk.unit_text, int(emitted.get("start", 0)))
        emitted["end"] = _cp_to_utf16(blk.unit_text, int(emitted.get("end", 0)))
        scopes_out.setdefault(blk.scope, []).append(emitted)
        changed_block_keys.add((blk.scope, blk.block_idx))
        if blk.pair_id:
            changed_pair_ids.add(blk.pair_id)
        if blk.page > 0:
            changed_pages.add(blk.page)
        if emitted["kind"] == "delete":
            del_cnt += 1
        elif blk.side == "cn":
            cn_spans_cnt += 1
        else:
            en_spans_cnt += 1

    def project_spans_to_slices(
        item: LogicalItem, stitched_spans: list[dict[str, Any]]
    ) -> None:
        for sp in stitched_spans:
            if sp["kind"] == "delete":
                pos = sp["start"]
                target_blk = item.slices[-1][0]
                local_pos = len(target_blk.unit_text)
                for blk, ss, se in item.slices:
                    if ss <= pos <= se:
                        target_blk = blk
                        local_pos = max(0, min(pos - ss, len(blk.unit_text)))
                        break
                add_scope_entry(
                    target_blk,
                    {
                        "blockIdx": target_blk.block_idx,
                        "pairId": target_blk.pair_id,
                        "kind": "delete",
                        "start": local_pos,
                        "end": local_pos,
                        "oldText": sp.get("oldText", ""),
                    },
                )
            else:
                ds, de = sp["start"], sp["end"]
                for blk, ss, se in item.slices:
                    ov_s = max(ds, ss)
                    ov_e = min(de, se)
                    if ov_e <= ov_s:
                        continue
                    ls, le = _trim_span(blk.unit_text, ov_s - ss, ov_e - ss)
                    if le <= ls:
                        continue
                    add_scope_entry(
                        blk,
                        {
                            "blockIdx": blk.block_idx,
                            "pairId": blk.pair_id,
                            "kind": sp["kind"],
                            "start": ls,
                            "end": le,
                            "oldText": sp.get("oldText", ""),
                        },
                    )

    if prev_scope_pages:
        for side in ("cn", "en"):
            old_logical = _build_logical_items(prev_scope_pages, side)
            new_logical = _build_logical_items(new_scope_pages, side)
            if not new_logical:
                continue

            old_figs = [it for it in old_logical if it.tag == "figure"]
            new_figs = [it for it in new_logical if it.tag == "figure"]
            old_non_figs = [it for it in old_logical if it.tag != "figure"]
            new_non_figs = [it for it in new_logical if it.tag != "figure"]

            # 1. 处理图表（图像 SHA-256 + 图注文字 Diff + 已删图表微标）
            fig_pairs, fig_added, fig_deleted = _match_figures(old_figs, new_figs)
            for o_fig, n_fig in fig_pairs:
                n_blk = n_fig.slices[0][0]
                img_changed = bool(
                    o_fig.img_hash and n_fig.img_hash and o_fig.img_hash != n_fig.img_hash
                )
                if img_changed:
                    is_table_fig = bool(n_fig.fig_key and n_fig.fig_key[0] == "table")
                    badge_label = "表格已更新" if is_table_fig else "图片已更新"
                    badge_tip = "上轮表格渲染图已更新（图像内容变更）" if is_table_fig else "上轮图表已更新（图像内容变更）"
                    block_badges.append({
                        "scope": n_blk.scope,
                        "page": n_blk.page,
                        "side": n_blk.side,
                        "blockIdx": n_blk.block_idx,
                        "pairId": n_blk.pair_id,
                        "kind": "table_updated" if is_table_fig else "figure_updated",
                        "label": badge_label,
                        "tip": badge_tip,
                    })
                    changed_block_keys.add((n_blk.scope, n_blk.block_idx))
                    if n_blk.pair_id:
                        changed_pair_ids.add(n_blk.pair_id)
                    if n_blk.page > 0:
                        changed_pages.add(n_blk.page)
                    if is_table_fig:
                        updated_tables_cnt += 1
                    else:
                        updated_figs_cnt += 1
                # 图注文字 Diff
                if o_fig.unit_text.strip() or n_fig.unit_text.strip():
                    cap_spans = _diff_logical_texts(o_fig, n_fig, side)
                    if cap_spans:
                        project_spans_to_slices(n_fig, cap_spans)

            for n_fig in fig_added:
                n_blk = n_fig.slices[0][0]
                is_table_fig = bool(n_fig.fig_key and n_fig.fig_key[0] == "table")
                block_badges.append({
                    "scope": n_blk.scope,
                    "page": n_blk.page,
                    "side": n_blk.side,
                    "blockIdx": n_blk.block_idx,
                    "pairId": n_blk.pair_id,
                    "kind": "table_added" if is_table_fig else "figure_added",
                    "label": "新增表格" if is_table_fig else "新增图表",
                    "tip": "上轮新增图表/表格",
                })
                changed_block_keys.add((n_blk.scope, n_blk.block_idx))
                if n_blk.pair_id:
                    changed_pair_ids.add(n_blk.pair_id)
                if n_blk.page > 0:
                    changed_pages.add(n_blk.page)
                if is_table_fig:
                    updated_tables_cnt += 1
                else:
                    updated_figs_cnt += 1
                if n_fig.unit_text.strip():
                    s0, e0 = _trim_span(n_blk.unit_text, 0, len(n_blk.unit_text))
                    if e0 > s0:
                        add_scope_entry(
                            n_blk,
                            {
                                "blockIdx": n_blk.block_idx,
                                "pairId": n_blk.pair_id,
                                "kind": "added",
                                "start": s0,
                                "end": e0,
                                "oldText": "",
                            },
                        )

            # 已删除的图表：在同页或最近邻存活文本块末尾挂靠删除微标（▾），避免删图静默丢失
            surviving_text_blocks = [
                it.slices[-1][0]
                for it in new_non_figs
                if it.block_kind not in ("table", "math") and it.slices
            ]
            for o_fig in fig_deleted:
                if not surviving_text_blocks:
                    break
                o_page = o_fig.slices[0][0].page if o_fig.slices else 0
                best_target = min(
                    surviving_text_blocks,
                    key=lambda b: (abs(b.page - o_page), b.block_idx),
                )
                cap_txt = _norm_ws(o_fig.readable_text) or _norm_ws(o_fig.img_alt) or "未命名图表"
                add_scope_entry(
                    best_target,
                    {
                        "blockIdx": best_target.block_idx,
                        "pairId": best_target.pair_id,
                        "kind": "delete",
                        "start": len(best_target.unit_text),
                        "end": len(best_target.unit_text),
                        "oldText": _truncate(f"已删图表：{cap_txt}", MAX_DEL_SNIPPET),
                    },
                )

            # 2. 处理非图表块（段落 / 标题 / 列表 / GFM 表格 / 块级公式 / 文献）
            paired, added_js, deleted_is = _align_non_figure_blocks(old_non_figs, new_non_figs)

            # 映射每个旧块索引到它后面最近配对的新块索引，用于挂靠整段删除微标
            old_to_new_idx: dict[int, int] = {oi: nj for oi, nj in paired}

            for oi, nj in paired:
                o_it = old_non_figs[oi]
                n_it = new_non_figs[nj]
                n_blk = n_it.slices[0][0]

                # 块级显示公式
                if n_it.block_kind == "math" and n_it.display_tex:
                    if _norm_tex(o_it.display_tex) != _norm_tex(n_it.display_tex):
                        block_badges.append({
                            "scope": n_blk.scope,
                            "page": n_blk.page,
                            "side": n_blk.side,
                            "blockIdx": n_blk.block_idx,
                            "pairId": n_blk.pair_id,
                            "kind": "math_updated",
                            "label": "公式已更新",
                            "tip": f"改前公式：{_truncate(o_it.display_tex, 180)}" if o_it.display_tex else "上轮公式已更新",
                        })
                        changed_block_keys.add((n_blk.scope, n_blk.block_idx))
                        if n_blk.pair_id:
                            changed_pair_ids.add(n_blk.pair_id)
                        if n_blk.page > 0:
                            changed_pages.add(n_blk.page)
                        updated_math_cnt += 1
                    continue

                # GFM 表格
                if n_it.block_kind == "table" and n_it.table_rows:
                    t_changed, cells = _diff_tables(o_it.table_rows, n_it.table_rows)
                    if t_changed:
                        block_badges.append({
                            "scope": n_blk.scope,
                            "page": n_blk.page,
                            "side": n_blk.side,
                            "blockIdx": n_blk.block_idx,
                            "pairId": n_blk.pair_id,
                            "kind": "table_updated",
                            "label": "表格已更新",
                            "tip": f"上轮表格内容已更新（{len(cells)} 处单元格变动）" if cells else "上轮表格结构已更新",
                        })
                        for c in cells:
                            table_cells.append({
                                "scope": n_blk.scope,
                                "page": n_blk.page,
                                "side": n_blk.side,
                                "blockIdx": n_blk.block_idx,
                                "pairId": n_blk.pair_id,
                                "row": c["row"],
                                "col": c["col"],
                                "oldText": c["oldText"],
                            })
                        changed_block_keys.add((n_blk.scope, n_blk.block_idx))
                        if n_blk.pair_id:
                            changed_pair_ids.add(n_blk.pair_id)
                        if n_blk.page > 0:
                            changed_pages.add(n_blk.page)
                        updated_tables_cnt += 1
                    continue

                # 常规文本块（段落/标题/列表/引用/文献）
                sp_list = _diff_logical_texts(o_it, n_it, side)
                if sp_list:
                    project_spans_to_slices(n_it, sp_list)

            # 新增块
            for nj in added_js:
                n_it = new_non_figs[nj]
                n_blk = n_it.slices[0][0]
                if n_it.block_kind == "math" and n_it.display_tex:
                    block_badges.append({
                        "scope": n_blk.scope,
                        "page": n_blk.page,
                        "side": n_blk.side,
                        "blockIdx": n_blk.block_idx,
                        "pairId": n_blk.pair_id,
                        "kind": "math_added",
                        "label": "新增公式",
                        "tip": "上轮新增显示公式",
                    })
                    changed_block_keys.add((n_blk.scope, n_blk.block_idx))
                    if n_blk.pair_id:
                        changed_pair_ids.add(n_blk.pair_id)
                    if n_blk.page > 0:
                        changed_pages.add(n_blk.page)
                    updated_math_cnt += 1
                elif n_it.block_kind == "table" and n_it.table_rows:
                    block_badges.append({
                        "scope": n_blk.scope,
                        "page": n_blk.page,
                        "side": n_blk.side,
                        "blockIdx": n_blk.block_idx,
                        "pairId": n_blk.pair_id,
                        "kind": "table_added",
                        "label": "新增表格",
                        "tip": "上轮新增表格",
                    })
                    changed_block_keys.add((n_blk.scope, n_blk.block_idx))
                    if n_blk.pair_id:
                        changed_pair_ids.add(n_blk.pair_id)
                    if n_blk.page > 0:
                        changed_pages.add(n_blk.page)
                    updated_tables_cnt += 1
                else:
                    for blk, _, _ in n_it.slices:
                        s0, e0 = _trim_span(blk.unit_text, 0, len(blk.unit_text))
                        if e0 > s0:
                            add_scope_entry(
                                blk,
                                {
                                    "blockIdx": blk.block_idx,
                                    "pairId": blk.pair_id,
                                    "kind": "added",
                                    "start": s0,
                                    "end": e0,
                                    "oldText": "",
                                },
                            )

            # 整块删除（挂靠到同侧最近邻存活块的起点或末尾，避免页面失焦与静默丢弃）
            if deleted_is and new_non_figs:
                # 合并连续删除块摘要，防止连删多行堆积一堆三角
                del_groups: list[list[int]] = []
                for oi in sorted(deleted_is):
                    if del_groups and oi == del_groups[-1][-1] + 1:
                        del_groups[-1].append(oi)
                    else:
                        del_groups.append([oi])
                for grp in del_groups:
                    snippets = [
                        _norm_ws(old_non_figs[idx].readable_text)
                        for idx in grp
                        if _norm_ws(old_non_figs[idx].readable_text)
                    ]
                    if not snippets:
                        continue
                    joined_snip = _truncate(" / ".join(snippets), MAX_DEL_SNIPPET)
                    first_oi, last_oi = grp[0], grp[-1]
                    anchor_blk: DomBlock | None = None
                    anchor_pos = 0
                    # 优先找前驱配对块的末尾
                    for probe_oi in range(first_oi - 1, -1, -1):
                        if probe_oi in old_to_new_idx:
                            cand_item = new_non_figs[old_to_new_idx[probe_oi]]
                            if cand_item.block_kind not in ("table", "math"):
                                anchor_blk = cand_item.slices[-1][0]
                                anchor_pos = len(anchor_blk.unit_text)
                                break
                    # 其次找后继配对块的开头
                    if anchor_blk is None:
                        for probe_oi in range(last_oi + 1, len(old_non_figs)):
                            if probe_oi in old_to_new_idx:
                                cand_item = new_non_figs[old_to_new_idx[probe_oi]]
                                if cand_item.block_kind not in ("table", "math"):
                                    anchor_blk = cand_item.slices[0][0]
                                    anchor_pos = 0
                                    break
                    # 兜底：若整页大幅重写导致无配对非表/公式锚块，就近挂靠到任意存活非表/公式块
                    if anchor_blk is None and surviving_text_blocks:
                        o_page = old_non_figs[first_oi].slices[0][0].page if old_non_figs[first_oi].slices else 0
                        anchor_blk = min(
                            surviving_text_blocks,
                            key=lambda b: (abs(b.page - o_page), b.block_idx),
                        )
                        anchor_pos = 0
                    if anchor_blk is not None:
                        add_scope_entry(
                            anchor_blk,
                            {
                                "blockIdx": anchor_blk.block_idx,
                                "pairId": anchor_blk.pair_id,
                                "kind": "delete",
                                "start": anchor_pos,
                                "end": anchor_pos,
                                "oldText": joined_snip,
                            },
                        )

    # 3. 可选 --prev-annotations 未改动兜底锚点
    fallback_anchors: list[dict[str, Any]] = []
    if prev_ann_p is not None:
        fallback_anchors = _compute_fallback_anchors(
            prev_ann_p, new_scope_pages, changed_block_keys, changed_pair_ids
        )
        for fa in fallback_anchors:
            scopes_out.setdefault(fa["scope"], []).append({
                "blockIdx": fa["blockIdx"],
                "pairId": fa["pairId"],
                "kind": "prev_anchor",
                "start": fa["start"],
                "end": fa["end"],
                "oldText": "",
            })
            if fa["page"] > 0:
                changed_pages.add(fa["page"])

    # 对每个 scope 内的条目按 (blockIdx, start, end) 规范排序
    for sc_id, entries in scopes_out.items():
        entries.sort(key=lambda x: (x["blockIdx"], x["start"], 0 if x["kind"] == "delete" else 1, x["end"]))

    # 统计逻辑变动总数（以 cn 侧优先 + 仅 en 侧独有变动 + 图表/公式/兜底锚点）
    has_changes = bool(scopes_out or block_badges or table_cells)
    total_raw_marks = (
        sum(len(v) for v in scopes_out.values())
        + len(block_badges)
    )

    return {
        "version": 1,
        "enabled": True,
        "hasChanges": has_changes,
        "prevLabel": prev_label,
        "hasPrevAnnotations": prev_ann_p is not None,
        "summary": {
            "totalRawMarks": total_raw_marks,
            "changedPages": sorted(changed_pages),
            "cnSpans": cn_spans_cnt,
            "enSpans": en_spans_cnt,
            "deletions": del_cnt,
            "updatedFigures": updated_figs_cnt,
            "updatedTables": updated_tables_cnt,
            "updatedMath": updated_math_cnt,
            "fallbackAnchors": len(fallback_anchors),
        },
        "scopes": scopes_out,
        "blockBadges": block_badges,
        "tableCells": table_cells,
    }
