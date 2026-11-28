# -*- coding: utf-8 -*-
"""render_html.py — 分页双语对照 HTML 渲染器（paper-translate-skill）。

零第三方依赖（仅 Python 3.10+ 标准库），支持：
1. 按 `<!-- page: N / Total -->` 分页渲染（缺标记时降级按顶层标题分段）；
2. 左侧原文页（整页渲染图 / 可切换可选中英文文本）与右侧中文译文 1:1 并排对照；
3. 数学公式/代码预先占位保护，确保 LaTeX 中的 `<` / `>` / `_` / `*` 不被 Markdown 破坏；
4. Windows 中文路径 `file://` 兼容编码与 `--embed` 单文件 base64 内嵌；
5. KaTeX 0.16.11 双 CDN 自动切换（BootCDN -> jsDelivr）及纯离线公式源码框优雅降级；
6. 四套主题（学术白/护眼绿字/暖纸柔光/深色夜间）、目录抽屉、单页翻页/连续滚动、打印排版与灯箱缩放。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import mimetypes
import os
import re
import sys
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# 正则常量
# ---------------------------------------------------------------------------

CTX_COMMENT_RE = re.compile(
    r"<!--\s*context-(?:prev-tail|next-head)\b[\s\S]*?-->", re.IGNORECASE
)
PAGE_MARKER_RE = re.compile(
    r"<!--\s*page:\s*(\d+)(?:\s*/\s*(\d+))?[^>]*-->", re.IGNORECASE
)
REFS_HINT_RE = re.compile(r"<!--\s*page-hint:\s*refs-only\s*-->", re.IGNORECASE)
FIG_HINT_RE = re.compile(r"<!--\s*page-hint:\s*figure-only\s*-->", re.IGNORECASE)
CONT_PREV_RE = re.compile(
    r"<!--\s*cont-from-prev(?::\s*((?:(?!-->)[\s\S])*?))?\s*-->", re.IGNORECASE
)
CONT_NEXT_RE = re.compile(
    r"<!--\s*cont-to-next(?::\s*((?:(?!-->)[\s\S])*?))?\s*-->", re.IGNORECASE
)
ANY_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")

EN_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")
CN_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
FENCE_START_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})([^\n]*)$")
STANDALONE_IMG_RE = re.compile(r"^\s*!\[([^\]]*)\]\(([^)\n]+)\)\s*$")
FIG_CAPTION_LINE_RE = re.compile(
    r"^\s*(?:\*((?:附图|补充图|附表|补充表|图|Supplementary\s+(?:Fig(?:ure)?\.?|Table)|Extended\s+Data\s+(?:Fig(?:ure)?\.?|Table)|Fig\.?|Figure|表|Table)[^*\n]*)\*|"
    r"_((?:附图|补充图|附表|补充表|图|Supplementary\s+(?:Fig(?:ure)?\.?|Table)|Extended\s+Data\s+(?:Fig(?:ure)?\.?|Table)|Fig\.?|Figure|表|Table)[^_\n]*)_)\s*$",
    re.IGNORECASE,
)
TABLE_SEP_RE = re.compile(
    r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$"
)
LIST_ITEM_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
REF_ENTRY_LINE_RE = re.compile(r"^\s*\[\d+\]\s+\S")

PENDING_RE = re.compile(
    r"（[^）\n]*?(?:假设|重建)[^）\n]*?待确认[^）\n]*?）"
    r"|\([^)\n]*?(?:假设|重建)[^)\n]*?待确认[^)\n]*?\)"
    r"|\[待确认\]"
    r"|待确认"
)

VALID_THEMES = ("light", "eyecare", "sepia", "dark")
VALID_MODES = ("bilingual", "zh")

MIME_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
}


def _safe_print(msg: str) -> None:
    """在控制台编码受限时安全输出信息，不因字符集抛出异常。"""
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", "replace").decode("ascii"))


# ---------------------------------------------------------------------------
# 路径、图片与统计辅助
# ---------------------------------------------------------------------------


def _pick_sentinels(text: str) -> tuple[str, str, str, str]:
    """选择原文中绝对不会冲突的私有区占位符起止标记。"""
    for base in (0xE000, 0xE100, 0xE200, 0xF000):
        a, b, c, d = chr(base), chr(base + 1), chr(base + 2), chr(base + 3)
        if a not in text and b not in text and c not in text and d not in text:
            return a, b, c, d
    return "\x01", "\x02", "\x03", "\x04"


def _quote_rel_posix(rel_posix: str) -> str:
    """对相对 POSIX 路径做 Windows file:// 兼容百分号编码（保留常见安全字符）。"""
    return urllib.parse.quote(rel_posix, safe="/:@!$&'()*+,;=-._~")


def _rel_posix_or_uri(target: Path, base_dir: Path) -> tuple[str, str]:
    """计算 target 相对 base_dir 的 POSIX 路径（跨盘符时退化为 file URI）。

    返回 (display_rel_path, quoted_html_src)。
    """
    t_res = target.resolve()
    b_res = base_dir.resolve()
    try:
        rel = os.path.relpath(t_res, b_res)
        rel_posix = Path(rel).as_posix()
        return rel_posix, _quote_rel_posix(rel_posix)
    except ValueError:
        return t_res.as_posix(), t_res.as_uri()


def _encode_data_uri(img_path: Path) -> str:
    """将本地图片编码为 data:image/...;base64,... 字符串。"""
    suffix = img_path.suffix.lower()
    mime = MIME_MAP.get(suffix) or mimetypes.guess_type(str(img_path))[0] or "image/png"
    b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _parse_md_link_target(raw: str) -> tuple[str, str]:
    """拆分 Markdown `(... "title")` 中的目标路径与可选标题。"""
    s = raw.strip()
    if s.startswith("<"):
        end = s.find(">")
        if end != -1:
            return s[1:end].strip(), s[end + 1 :].strip()
    m = re.match(r'^(\S+?)(?:\s+(".*?"|\'.*?\'))?\s*$', s)
    if m:
        return m.group(1), (m.group(2) or "")
    return s, ""


def _resolve_inline_img(
    raw_src: str,
    out_dir: Path,
    embed: bool,
    broken_links: list[str],
) -> tuple[str, bool]:
    """解析正文内联图片路径，校验本地存在性并按需转为 base64。"""
    if re.match(r"^(?:https?://|data:|blob:)", raw_src, re.IGNORECASE):
        return raw_src, False

    clean = raw_src.split("#")[0].split("?")[0]
    unquoted = urllib.parse.unquote(clean)
    cand_unquoted = out_dir / unquoted
    cand_raw = out_dir / clean

    target_file: Path | None = None
    if cand_unquoted.is_file():
        target_file = cand_unquoted
    elif cand_raw.is_file():
        target_file = cand_raw

    if target_file is None:
        if raw_src not in broken_links:
            broken_links.append(raw_src)
        rel_posix = Path(unquoted).as_posix()
        return _quote_rel_posix(rel_posix), True

    if embed:
        return _encode_data_uri(target_file), False

    _, quoted_src = _rel_posix_or_uri(target_file, out_dir)
    return quoted_src, False


def _load_structure_info(structure_path: Path | None) -> tuple[int | None, dict[int, int], set[int]]:
    """读取结构.json，返回 (page_count, {page: en_words}, refs_only_pages)。"""
    if structure_path is None or not structure_path.is_file():
        return None, {}, set()
    try:
        data = json.loads(structure_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None, {}, set()

    pc = data.get("page_count")
    expected = pc if isinstance(pc, int) and pc > 0 else None

    en_words_map: dict[int, int] = {}
    pages_list = data.get("pages")
    if isinstance(pages_list, list):
        for idx, item in enumerate(pages_list, start=1):
            if not isinstance(item, dict):
                continue
            pno = item.get("page")
            p_idx = pno if isinstance(pno, int) and pno > 0 else idx
            ew = item.get("en_words")
            if isinstance(ew, int) and ew >= 0:
                en_words_map[p_idx] = ew

    refs_only: set[int] = set()
    refs = data.get("references")
    if isinstance(refs, dict):
        rp = refs.get("refs_only_pages")
        if isinstance(rp, list):
            for v in rp:
                if isinstance(v, int) and v > 0:
                    refs_only.add(v)

    return expected, en_words_map, refs_only


def _count_cn_visible_chars(md_text: str) -> int:
    """统计译文中的中文汉字数（剔除图片 URL 等不可见路径部分）。"""
    cleaned = re.sub(r"!\[([^\]]*)\]\([^)\n]+\)", r"\1", md_text)
    cleaned = re.sub(r"\[([^\]]*)\]\([^)\n]+\)", r"\1", cleaned)
    return len(CN_CHAR_RE.findall(cleaned))


def _count_en_words(text: str) -> int:
    """按统一词元规则统计英文单词与数字词数。"""
    cleaned = re.sub(r"!\[([^\]]*)\]\([^)\n]+\)", r"\1", text)
    cleaned = re.sub(r"\[([^\]]*)\]\([^)\n]+\)", r"\1", cleaned)
    return len(EN_WORD_RE.findall(cleaned))


# ---------------------------------------------------------------------------
# 数学公式与代码保护的 Markdown -> HTML 引擎
# ---------------------------------------------------------------------------


@dataclass
class _Token:
    kind: str  # CODE_FENCE | CODE_INLINE | MATH_DISPLAY | MATH_INLINE
    content: str
    lang: str = ""


def _scan_inline_math_end(text: str, start: int) -> int | None:
    """从 opening `$` 之后的下标 `start` 起查找合法的 inline `$` 闭合位置。

    规则：
    - opening `$` 后不得紧跟空白或 `$`；
    - 不跨空行（`\\n\\s*\\n`）；
    - 忽略 `\\$` 转义；
    - 内部不得出现未转义的 `$`（一旦遇到非合法闭合的 `$` 立即中止，防止跨越货币 `$100` 匹配到后续公式）；
    - 闭合 `$` 前不得是空白，后不得紧跟 `$` 或 ASCII 数字；
    - 排除以 `<数字><空白/标点>` 开头且无数学符号的货币片段（如 `费用$100，公式$x$`）。
    """
    n = len(text)
    if start >= n or text[start] in " \t\r\n$":
        return None

    j = start
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "\n":
            k = j + 1
            while k < n and text[k] in " \t\r":
                k += 1
            if k < n and text[k] == "\n":
                return None
            j += 1
            continue
        if ch == "$":
            if j + 1 < n and text[j + 1] == "$":
                return None
            if j == start or text[j - 1] in " \t\r\n":
                return None
            if j + 1 < n and text[j + 1].isdigit():
                return None
            inner = text[start:j]
            if re.match(r"^\d+(?:[.,]\d+)?(?:\s|[,，。；;])", inner) and not re.search(
                r"[\\^_{}=<>+*/|~]", inner
            ):
                return None
            return j
        j += 1
    return None


def _protect_code_tokens(
    md_text: str, add_token
) -> str:
    """第一轮：优先提取围栏代码块与行内代码，使代码内的 `$` 不再参与数学解析。"""
    out: list[str] = []
    n = len(md_text)
    i = 0

    while i < n:
        at_line_start = i == 0 or md_text[i - 1] == "\n"

        if at_line_start:
            nl = md_text.find("\n", i)
            line_end = nl if nl != -1 else n
            line = md_text[i:line_end]
            fm = FENCE_START_RE.match(line)
            if fm:
                fence = fm.group(1)
                fence_char = fence[0]
                fence_len = len(fence)
                lang = fm.group(2).strip().split()[0] if fm.group(2).strip() else ""
                body_lines: list[str] = []
                pos = line_end + 1 if nl != -1 else n
                closed = False
                while pos < n:
                    nxt_nl = md_text.find("\n", pos)
                    cur_end = nxt_nl if nxt_nl != -1 else n
                    cur_line = md_text[pos:cur_end]
                    stripped = cur_line.strip()
                    if (
                        len(stripped) >= fence_len
                        and set(stripped) == {fence_char}
                        and len(cur_line) - len(cur_line.lstrip(" ")) <= 3
                    ):
                        pos = cur_end + 1 if nxt_nl != -1 else n
                        closed = True
                        break
                    body_lines.append(cur_line)
                    pos = cur_end + 1 if nxt_nl != -1 else n
                tok = add_token("CODE_FENCE", "\n".join(body_lines), lang=lang)
                out.append(tok)
                if closed and pos <= n and md_text[pos - 1 : pos] == "\n":
                    out.append("\n")
                i = pos
                continue

        ch = md_text[i]
        if ch == "\\" and i + 1 < n and md_text[i + 1] in ("\\", "`"):
            out.append(md_text[i : i + 2])
            i += 2
            continue

        if ch == "`":
            run = 1
            while i + run < n and md_text[i + run] == "`":
                run += 1
            search_pos = i + run
            matched_end = -1
            while search_pos < n:
                if md_text[search_pos] == "\n":
                    k = search_pos + 1
                    while k < n and md_text[k] in " \t\r":
                        k += 1
                    if k < n and md_text[k] == "\n":
                        break
                if md_text[search_pos] == "`":
                    c_run = 1
                    while search_pos + c_run < n and md_text[search_pos + c_run] == "`":
                        c_run += 1
                    if c_run == run:
                        matched_end = search_pos
                        break
                    search_pos += c_run
                    continue
                search_pos += 1
            if matched_end != -1:
                inner = md_text[i + run : matched_end]
                if len(inner) >= 2 and inner.startswith(" ") and inner.endswith(" ") and inner.strip():
                    inner = inner[1:-1]
                out.append(add_token("CODE_INLINE", inner))
                i = matched_end + run
                continue
            out.append("`" * run)
            i += run
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _protect_math_tokens(code_protected_text: str, add_token) -> str:
    """第二轮：在代码已占位基础上，提取 `$$...$$` 与 `$...$`。"""
    out: list[str] = []
    n = len(code_protected_text)
    i = 0

    while i < n:
        ch = code_protected_text[i]

        if ch == "\\":
            if i + 1 < n and code_protected_text[i + 1] in ("\\", "$"):
                out.append(code_protected_text[i : i + 2])
                i += 2
                continue
            out.append(ch)
            i += 1
            continue

        if ch == "$" and i + 1 < n and code_protected_text[i + 1] == "$":
            j = i + 2
            found_end = -1
            while j < n - 1:
                if code_protected_text[j] == "\\":
                    j += 2
                    continue
                if code_protected_text[j : j + 2] == "$$":
                    found_end = j
                    break
                j += 1
            if found_end != -1:
                out.append(add_token("MATH_DISPLAY", code_protected_text[i : found_end + 2]))
                i = found_end + 2
                continue
            out.append("$$")
            i += 2
            continue

        if ch == "$":
            end_idx = _scan_inline_math_end(code_protected_text, i + 1)
            if end_idx is not None:
                out.append(add_token("MATH_INLINE", code_protected_text[i : end_idx + 1]))
                i = end_idx + 1
                continue
            out.append("$")
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _protect_tokens(
    md_text: str, s_open: str, s_close: str
) -> tuple[str, dict[str, _Token]]:
    """在任何 HTML 转义与 Markdown 解析之前，分两轮提取代码块与数学公式为安全占位符。"""
    tokens: dict[str, _Token] = {}
    counter = 0

    def add_token(kind: str, content: str, lang: str = "") -> str:
        nonlocal counter
        counter += 1
        prefix = {
            "CODE_FENCE": "CF",
            "CODE_INLINE": "CI",
            "MATH_DISPLAY": "MB",
            "MATH_INLINE": "MI",
        }[kind]
        key = f"{s_open}{prefix}{counter:05d}{s_close}"
        tokens[key] = _Token(kind=kind, content=content, lang=lang)
        return key

    step1 = _protect_code_tokens(md_text, add_token)
    step2 = _protect_math_tokens(step1, add_token)
    return step2, tokens


class _MarkdownRenderer:
    """带数学/代码保护的轻量级 GFM Markdown -> HTML 渲染器。"""

    def __init__(
        self,
        out_dir: Path,
        embed: bool,
        broken_links: list[str],
        s_open: str,
        s_close: str,
        ih_open: str,
        ih_close: str,
    ) -> None:
        self.out_dir = out_dir
        self.embed = embed
        self.broken_links = broken_links
        self.s_open = s_open
        self.s_close = s_close
        self.ih_open = ih_open
        self.ih_close = ih_close
        self.token_re = re.compile(
            re.escape(s_open) + r"(CF|CI|MB|MI)\d{5}" + re.escape(s_close)
        )
        self.block_token_re = re.compile(
            re.escape(s_open) + r"(CF|MB)\d{5}" + re.escape(s_close)
        )
        self.ih_re = re.compile(
            re.escape(ih_open) + r"IH\d{5}" + re.escape(ih_close)
        )
        self.heading_seq = 0
        self.toc_items: list[dict] = []

    def _restore_token_html(self, tok: _Token) -> str:
        """恢复单个受保护占位符；数学内部只转义 &, <, >。"""
        escaped = html.escape(tok.content, quote=False)
        if tok.kind == "MATH_DISPLAY":
            return f'<div class="math-display">{escaped}</div>'
        if tok.kind == "MATH_INLINE":
            return f'<span class="math-inline">{escaped}</span>'
        if tok.kind == "CODE_INLINE":
            return f"<code>{escaped}</code>"
        cls = f' class="language-{html.escape(tok.lang, quote=True)}"' if tok.lang else ""
        return f"<pre><code{cls}>{escaped}</code></pre>"

    def _restore_all_tokens(self, text: str, tokens: dict[str, _Token]) -> str:
        return self.token_re.sub(
            lambda m: self._restore_token_html(tokens[m.group(0)]), text
        )

    def _strip_tokens_to_plain(self, text: str, tokens: dict[str, _Token]) -> str:
        """生成目录标题等纯文本表示。"""
        def _rep(m: re.Match) -> str:
            tok = tokens[m.group(0)]
            return tok.content
        plain = self.token_re.sub(_rep, text)
        plain = re.sub(r"!\[([^\]]*)\]\([^)\n]+\)", r"\1", plain)
        plain = re.sub(r"\[([^\]]+)\]\([^)\n]+\)", r"\1", plain)
        plain = re.sub(r"[*_~`]+", "", plain)
        plain = re.sub(r"\\\$", "$", plain)
        return plain.strip()

    def _render_inline(
        self,
        text: str,
        tokens: dict[str, _Token],
        ih_map: dict[str, str] | None = None,
    ) -> str:
        """对占位后的行内文本执行转义、链接/图片、强调、待确认高亮并还原公式。"""
        is_root = ih_map is None
        if ih_map is None:
            ih_map = {}

        def store_ih(html_str: str) -> str:
            k = f"{self.ih_open}IH{len(ih_map) + 1:05d}{self.ih_close}"
            ih_map[k] = html_str
            return k

        # 1. 提取行内图片 ![alt](src) 与链接 [label](href)，防止 URL 中的 _ 和 * 被强调语法破坏
        def _img_sub(m: re.Match) -> str:
            alt_raw = m.group(1)
            raw_src, _ = _parse_md_link_target(m.group(2))
            src_attr, broken = _resolve_inline_img(
                raw_src, self.out_dir, self.embed, self.broken_links
            )
            alt_html = html.escape(self._strip_tokens_to_plain(alt_raw, tokens), quote=True)
            cls = "inline-img is-broken" if broken else "inline-img"
            return store_ih(
                f'<img src="{html.escape(src_attr, quote=True)}" '
                f'alt="{alt_html}" class="{cls}" loading="lazy" data-lightbox="1">'
            )

        s = re.sub(r"!\[([^\]]*)\]\(([^)\n]+)\)", _img_sub, text)

        def _link_sub(m: re.Match) -> str:
            label_raw = m.group(1)
            href_raw, link_title = _parse_md_link_target(m.group(2))
            if re.match(r"^\s*(?:javascript|vbscript):", href_raw, re.IGNORECASE):
                href_safe = "#"
            else:
                href_safe = html.escape(href_raw, quote=True)
            label_html = self._render_inline(label_raw, tokens, ih_map=ih_map)
            title_attr = (
                f' title="{html.escape(link_title.strip(chr(34) + chr(39)), quote=True)}"'
                if link_title
                else ""
            )
            ext_attr = (
                ' target="_blank" rel="noopener noreferrer"'
                if re.match(r"^https?://", href_raw, re.IGNORECASE)
                else ""
            )
            return store_ih(f'<a href="{href_safe}"{title_attr}{ext_attr}>{label_html}</a>')

        s = re.sub(r"(?<!!)\[([^\]]+)\]\(([^)\n]+)\)", _link_sub, s)

        # 2. 对纯文本转义 & < >（保留双空格硬换行哨兵）
        br_sentinel = f"{self.ih_open}BR{self.ih_close}"
        s = s.replace("  \n", br_sentinel)
        s = html.escape(s, quote=False)

        # 3. 还原 \$ -> $ 与 \| -> |
        s = re.sub(r"\\\$", "$", s)
        s = re.sub(r"\\\|", "|", s)

        # 4. 加粗与斜体（注意规避 ASCII 词内下划线如 foo_bar_baz）
        s = re.sub(r"\*\*\*([^\n*]+?)\*\*\*", r"<strong><em>\1</em></strong>", s)
        s = re.sub(r"\*\*([^\n*]+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<!\w)__([^\s_](?:[^\n_]*?[^\s_])?)__(?!\w)", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<!\*)\*([^\s*](?:[^\n*]*?[^\s*])?)\*(?!\*)", r"<em>\1</em>", s)
        s = re.sub(r"(?<!\w)_([^\s_](?:[^\n_]*?[^\s_])?)_(?!\w)", r"<em>\1</em>", s)
        s = re.sub(r"~~([^\n~]+?)~~", r"<del>\1</del>", s)

        # 5. 高亮待确认标记
        s = PENDING_RE.sub(lambda m: f'<span class="badge-pending">{m.group(0)}</span>', s)
        s = s.replace(br_sentinel, "<br>\n")

        # 6. 仅在最外层递归还原行内链接/图片（支持嵌套）及代码/公式占位符
        if is_root and ih_map:
            while self.ih_re.search(s):
                s = self.ih_re.sub(lambda m: ih_map[m.group(0)], s)
        if is_root:
            s = self._restore_all_tokens(s, tokens)
        return s

    def _render_figure(
        self,
        alt_raw: str,
        target_raw: str,
        caption_raw: str | None,
        tokens: dict[str, _Token],
    ) -> str:
        raw_src, _ = _parse_md_link_target(target_raw)
        src_attr, broken = _resolve_inline_img(
            raw_src, self.out_dir, self.embed, self.broken_links
        )
        alt_plain = self._strip_tokens_to_plain(alt_raw, tokens)
        alt_attr = html.escape(alt_plain, quote=True)
        cap_source = caption_raw if caption_raw is not None else alt_raw
        cap_html = self._render_inline(cap_source.strip(), tokens) if cap_source.strip() else ""
        broken_cls = " is-broken" if broken else ""
        broken_note = (
            f'<div class="broken-img-hint">图片缺失：{html.escape(raw_src)}</div>'
            if broken
            else ""
        )
        return (
            f'<figure class="fig-card{broken_cls}">'
            f'<img src="{html.escape(src_attr, quote=True)}" alt="{alt_attr}" '
            f'loading="lazy" data-lightbox="1">'
            f"{broken_note}"
            f"<figcaption>{cap_html}</figcaption>"
            f"</figure>"
        )

    def _split_table_row(self, line: str) -> list[str]:
        s = line.strip()
        if s.startswith("|"):
            s = s[1:]
        if s.endswith("|") and not s.endswith(r"\|"):
            s = s[:-1]
        cells = re.split(r"(?<!\\)\|", s)
        return [c.strip() for c in cells]

    def _render_table(self, rows: list[str], tokens: dict[str, _Token]) -> str:
        headers = self._split_table_row(rows[0])
        sep_cells = self._split_table_row(rows[1])
        aligns: list[str] = []
        for sc in sep_cells:
            sc_s = sc.strip()
            if sc_s.startswith(":") and sc_s.endswith(":"):
                aligns.append("center")
            elif sc_s.endswith(":"):
                aligns.append("right")
            elif sc_s.startswith(":"):
                aligns.append("left")
            else:
                aligns.append("")

        def align_attr(idx: int) -> str:
            a = aligns[idx] if idx < len(aligns) else ""
            return f' style="text-align:{a}"' if a else ""

        ths = "".join(
            f"<th{align_attr(i)}>{self._render_inline(c, tokens)}</th>"
            for i, c in enumerate(headers)
        )
        body_trs: list[str] = []
        for r in rows[2:]:
            cells = self._split_table_row(r)
            tds = "".join(
                f"<td{align_attr(i)}>{self._render_inline(cells[i] if i < len(cells) else '', tokens)}</td>"
                for i in range(max(len(headers), len(cells)))
            )
            body_trs.append(f"<tr>{tds}</tr>")
        tbody = "\n".join(body_trs)
        return f'<div class="table-wrap"><table><thead><tr>{ths}</tr></thead><tbody>{tbody}</tbody></table></div>'

    def _join_prose_lines(self, lines: list[str]) -> str:
        """合理拼接同段落换行（中文间不插多余空格，英文插空格，保留 `  \\n` 硬换行）。"""
        if not lines:
            return ""
        parts: list[str] = []
        for idx, raw in enumerate(lines):
            cur = raw.strip()
            if not cur:
                continue
            if not parts:
                parts.append(cur)
                continue
            if idx > 0 and lines[idx - 1].endswith("  "):
                parts.append("  \n" + cur)
                continue
            prev = parts[-1]
            last_ch = prev[-1]
            first_ch = cur[0]
            if (
                ("\u4e00" <= last_ch <= "\u9fff" or last_ch in "，。；：！？、）》」』")
                and ("\u4e00" <= first_ch <= "\u9fff" or first_ch in "（《「『")
            ):
                parts.append(cur)
            else:
                parts.append(" " + cur)
        return "".join(parts)

    def render(
        self,
        md_text: str,
        *,
        page_label: int | str,
        collect_toc: bool = False,
    ) -> tuple[str, int]:
        """渲染 Markdown 为 HTML，返回 (html_str, figure_count)。"""
        tokenized, tokens = _protect_tokens(md_text, self.s_open, self.s_close)
        lines = tokenized.split("\n")
        n = len(lines)
        i = 0
        blocks: list[str] = []
        fig_count = 0

        while i < n:
            ln = lines[i]
            s = ln.strip()

            # 空行
            if not s:
                i += 1
                continue

            # 纯块级占位符行（独立公式或围栏代码）
            if self.block_token_re.fullmatch(s):
                blocks.append(self._restore_token_html(tokens[s]))
                i += 1
                continue

            # 标题
            hm = HEADING_RE.match(ln)
            if hm:
                lvl = len(hm.group(1))
                raw_title = hm.group(2)
                self.heading_seq += 1
                hid = f"h-{page_label}-{self.heading_seq}"
                rendered_title = self._render_inline(raw_title, tokens)
                blocks.append(f'<h{lvl} id="{hid}">{rendered_title}</h{lvl}>')
                if collect_toc:
                    plain_title = self._strip_tokens_to_plain(raw_title, tokens)
                    self.toc_items.append(
                        {
                            "id": hid,
                            "level": lvl,
                            "text": plain_title,
                            "page": page_label,
                        }
                    )
                i += 1
                continue

            # 分隔线
            if HR_RE.match(ln):
                blocks.append("<hr>")
                i += 1
                continue

            # 独立图片行（尝试吸收紧邻的 *图...* 说明行）
            im = STANDALONE_IMG_RE.match(ln)
            if im:
                cap_raw: str | None = None
                next_idx = i + 1
                if next_idx < n and not lines[next_idx].strip():
                    # 允许图片与 *图...* 间最多隔一个空行
                    if next_idx + 1 < n and FIG_CAPTION_LINE_RE.match(lines[next_idx + 1]):
                        next_idx += 1
                if next_idx < n:
                    cm = FIG_CAPTION_LINE_RE.match(lines[next_idx])
                    if cm:
                        cap_raw = cm.group(1) or cm.group(2)
                        i = next_idx + 1
                    else:
                        i += 1
                else:
                    i += 1
                blocks.append(self._render_figure(im.group(1), im.group(2), cap_raw, tokens))
                fig_count += 1
                continue

            # GFM 管道表格
            if (
                "|" in ln
                and i + 1 < n
                and TABLE_SEP_RE.match(lines[i + 1])
                and len(self._split_table_row(ln)) >= 1
            ):
                t_rows = [ln, lines[i + 1]]
                j = i + 2
                while j < n and lines[j].strip() and "|" in lines[j]:
                    t_rows.append(lines[j])
                    j += 1
                blocks.append(self._render_table(t_rows, tokens))
                i = j
                continue

            # 无序/有序列表（支持嵌套与非 1 起始编号）
            lm = LIST_ITEM_RE.match(ln)
            if lm:
                stack: list[tuple[int, str]] = []  # [(indent_len, "ul"|"ol")]
                list_html: list[str] = []

                def open_list(tag: str, marker: str) -> str:
                    if tag == "ol":
                        num_val = int(re.match(r"(\d+)", marker).group(1))
                        if num_val != 1:
                            return f'<ol start="{num_val}">'
                    return f"<{tag}>"

                def close_top() -> None:
                    _, t = stack.pop()
                    list_html.append(f"</li></{t}>")

                while i < n:
                    cur_ln = lines[i]
                    if not cur_ln.strip():
                        # 空行后若紧跟缩进或列表项可继续，否则结束列表
                        if i + 1 < n and LIST_ITEM_RE.match(lines[i + 1]):
                            i += 1
                            continue
                        break
                    cur_m = LIST_ITEM_RE.match(cur_ln)
                    if cur_m:
                        indent = len(cur_m.group(1).replace("\t", "    "))
                        marker = cur_m.group(2)
                        tag = "ul" if marker in ("-", "*", "+") else "ol"
                        item_body = self._render_inline(cur_m.group(3), tokens)

                        while stack and indent < stack[-1][0]:
                            close_top()
                        if not stack or indent > stack[-1][0]:
                            list_html.append(f"{open_list(tag, marker)}<li>{item_body}")
                            stack.append((indent, tag))
                        elif stack[-1][1] != tag:
                            close_top()
                            list_html.append(f"{open_list(tag, marker)}<li>{item_body}")
                            stack.append((indent, tag))
                        else:
                            list_html.append(f"</li><li>{item_body}")
                        i += 1
                        continue

                    # 检查是否是当前列表项的延续行（非新块语法）
                    if (
                        HEADING_RE.match(cur_ln)
                        or HR_RE.match(cur_ln)
                        or STANDALONE_IMG_RE.match(cur_ln)
                        or self.block_token_re.fullmatch(cur_ln.strip())
                        or cur_ln.lstrip().startswith(">")
                    ):
                        break
                    list_html.append(" " + self._render_inline(cur_ln.strip(), tokens))
                    i += 1

                while stack:
                    close_top()
                blocks.append("".join(list_html))
                continue

            # 残余引用块（例如非分页或嵌套引用）
            if ln.lstrip().startswith(">"):
                q_lines: list[str] = []
                while i < n and lines[i].lstrip().startswith(">"):
                    q_lines.append(re.sub(r"^\s*>\s?", "", lines[i]))
                    i += 1
                q_inner = self._restore_all_tokens("\n".join(q_lines), tokens)
                inner_html, inner_figs = self.render(
                    q_inner, page_label=page_label, collect_toc=False
                )
                fig_count += inner_figs
                blocks.append(f"<blockquote>{inner_html}</blockquote>")
                continue

            # 编号参考文献条目 `[N] ...`（避免相邻行黏连成单一段落）
            if REF_ENTRY_LINE_RE.match(ln):
                ref_lines = [ln]
                i += 1
                while i < n:
                    nxt = lines[i]
                    nxt_s = nxt.strip()
                    if (
                        not nxt_s
                        or REF_ENTRY_LINE_RE.match(nxt)
                        or HEADING_RE.match(nxt)
                        or HR_RE.match(nxt)
                        or STANDALONE_IMG_RE.match(nxt)
                        or self.block_token_re.fullmatch(nxt_s)
                        or LIST_ITEM_RE.match(nxt)
                        or nxt.lstrip().startswith(">")
                    ):
                        break
                    ref_lines.append(nxt)
                    i += 1
                joined_ref = self._join_prose_lines(ref_lines)
                blocks.append(f'<p class="ref-entry">{self._render_inline(joined_ref, tokens)}</p>')
                continue

            # 普通段落（收集至空行或块级语法；拆分内嵌的块级占位符以免 <p> 包裹 <div>/<pre>）
            p_lines: list[str] = []
            while i < n:
                cur_ln = lines[i]
                cur_s = cur_ln.strip()
                if not cur_s:
                    break
                if (
                    HEADING_RE.match(cur_ln)
                    or HR_RE.match(cur_ln)
                    or STANDALONE_IMG_RE.match(cur_ln)
                    or self.block_token_re.fullmatch(cur_s)
                    or LIST_ITEM_RE.match(cur_ln)
                    or REF_ENTRY_LINE_RE.match(cur_ln)
                    or cur_ln.lstrip().startswith(">")
                ):
                    break
                if (
                    "|" in cur_ln
                    and i + 1 < n
                    and TABLE_SEP_RE.match(lines[i + 1])
                ):
                    break
                p_lines.append(cur_ln)
                i += 1

            joined = self._join_prose_lines(p_lines)
            # 切分可能残留的行内块级 token（如单行里的 $$...$$）
            seg_pos = 0
            for bm in self.block_token_re.finditer(joined):
                before = joined[seg_pos : bm.start()].strip()
                if before:
                    blocks.append(f"<p>{self._render_inline(before, tokens)}</p>")
                blocks.append(self._restore_token_html(tokens[bm.group(0)]))
                seg_pos = bm.end()
            tail = joined[seg_pos:].strip()
            if tail:
                blocks.append(f"<p>{self._render_inline(tail, tokens)}</p>")

        return "\n".join(blocks), fig_count


# ---------------------------------------------------------------------------
# 分页与左右轨道拆分
# ---------------------------------------------------------------------------


def _extract_english_heading(heading_line: str) -> str | None:
    """从双语/单语标题行提取英文标题，保留章节编号；纯中文标题返回 None。"""
    m = HEADING_RE.match(heading_line)
    if not m:
        return None
    hashes, body = m.group(1), m.group(2).strip()
    if "|" in body or "｜" in body:
        parts = [p.strip() for p in re.split(r"\s*[|｜]\s*", body) if p.strip()]
        en_parts = [
            p for p in parts
            if len(EN_WORD_RE.findall(p)) > 0 and len(CN_CHAR_RE.findall(p)) == 0
        ]
        if en_parts:
            return f"{hashes} {en_parts[0]}"
        # 若某半边英文占优
        best = max(parts, key=lambda p: len(EN_WORD_RE.findall(p)) - len(CN_CHAR_RE.findall(p)) * 2)
        if re.search(r"[A-Za-z]{2,}", best):
            return f"{hashes} {best}"
        return None
    if re.search(r"[A-Za-z]{2,}", body):
        return f"{hashes} {body}"
    return None


def _join_quote_lines(raw_lines: list[str]) -> str:
    """把连续的 `>` 引用行干净拼接成英文 Markdown 段落，保留公式/围栏/列表换行。"""
    paragraphs: list[str] = []
    cur_buf: list[str] = []
    in_fence = False
    in_math = False

    def flush_buf() -> None:
        if cur_buf:
            paragraphs.append(" ".join(cur_buf))
            cur_buf.clear()

    for raw in raw_lines:
        stripped = raw.strip()
        if FENCE_START_RE.match(raw):
            flush_buf()
            in_fence = not in_fence
            paragraphs.append(raw)
            continue
        if in_fence:
            paragraphs.append(raw)
            continue
        if stripped.startswith("$$"):
            flush_buf()
            if stripped.endswith("$$") and len(stripped) > 4:
                paragraphs.append(raw)
            else:
                in_math = not in_math
                paragraphs.append(raw)
            continue
        if in_math:
            paragraphs.append(raw)
            if stripped.endswith("$$"):
                in_math = False
            continue
        if not stripped:
            flush_buf()
            continue
        if (
            HEADING_RE.match(raw)
            or LIST_ITEM_RE.match(raw)
            or "|" in raw
            or HR_RE.match(raw)
        ):
            flush_buf()
            paragraphs.append(raw)
            continue
        cur_buf.append(stripped)

    flush_buf()
    return "\n\n".join(paragraphs)


def _extract_non_cn_fallback(page_md: str) -> str:
    """当页内无 `>` 引用块时，从本页 Markdown 中提取非中文文本行（如参考文献）。"""
    out: list[str] = []
    for ln in page_md.splitlines():
        s = ln.strip()
        if not s:
            if out and out[-1] != "":
                out.append("")
            continue
        if STANDALONE_IMG_RE.match(ln) or HR_RE.match(ln) or TABLE_SEP_RE.match(ln):
            continue
        if CN_CHAR_RE.search(s):
            continue
        if re.search(r"[A-Za-z0-9]", s):
            out.append(ln)
    text = "\n".join(out).strip()
    if len(EN_WORD_RE.findall(text)) >= 3:
        return text
    return ""


def _read_raw_page_txt(raw_pages_dir: Path | None, page_num: int) -> str:
    """兜底读取 raw_pages_dir/第{p:02d}页.txt（兼容非补零文件名）。"""
    if raw_pages_dir is None or not raw_pages_dir.is_dir():
        return ""
    for name in (f"第{page_num:02d}页.txt", f"第{page_num}页.txt"):
        p = raw_pages_dir / name
        if p.is_file():
            try:
                return p.read_text(encoding="utf-8-sig").strip()
            except Exception:
                return ""
    return ""


def _split_tracks(
    page_md: str,
    *,
    is_refs_only: bool,
    is_figure_only: bool = False,
    page_num: int | None,
    raw_pages_dir: Path | None,
) -> tuple[str, str, bool, bool]:
    """拆分单页/单节 Markdown 为 (en_md, cn_md, en_is_raw_txt, has_quotes)。"""
    lines = page_md.splitlines()
    n = len(lines)
    i = 0
    en_parts: list[str] = []
    cn_parts: list[str] = []
    has_quotes = False

    while i < n:
        ln = lines[i]
        s = ln.strip()
        if not s:
            if cn_parts and cn_parts[-1] != "":
                cn_parts.append("")
            i += 1
            continue

        # 引用块 -> 左轨
        if s.startswith(">"):
            has_quotes = True
            q_raw: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_raw.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            joined_q = _join_quote_lines(q_raw)
            if joined_q:
                en_parts.append(joined_q)
            continue

        # 围栏代码块（保护内部可能的 `>` 或 `#`）
        if FENCE_START_RE.match(ln):
            fence_m = FENCE_START_RE.match(ln)
            fchar = fence_m.group(1)[0]
            flen = len(fence_m.group(1))
            cn_parts.append(ln)
            i += 1
            while i < n:
                cn_parts.append(lines[i])
                st = lines[i].strip()
                if len(st) >= flen and set(st) == {fchar}:
                    i += 1
                    break
                i += 1
            continue

        # 标题 -> 右轨全留，左轨提取英文部分
        if HEADING_RE.match(ln):
            cn_parts.append(ln)
            en_h = _extract_english_heading(ln)
            if en_h:
                en_parts.append(en_h)
            i += 1
            continue

        cn_parts.append(ln)
        i += 1

    cn_md = "\n".join(cn_parts).strip()

    # 若为纯参考文献页且译文全都放在 > 引用块中导致右轨偏空，把原文参考文献透传到右轨展示
    if is_refs_only and len(EN_WORD_RE.findall(cn_md)) < 5 and en_parts:
        cn_md = "\n\n".join(en_parts).strip()

    en_is_raw = False
    if has_quotes:
        en_md = "\n\n".join(en_parts).strip()
    elif is_figure_only:
        en_md = ""
    else:
        fallback_md = _extract_non_cn_fallback(page_md)
        if fallback_md:
            en_md = fallback_md
        elif page_num is not None:
            raw_txt = _read_raw_page_txt(raw_pages_dir, page_num)
            if raw_txt:
                en_md = raw_txt
                en_is_raw = True
            else:
                en_md = "\n\n".join(en_parts).strip()
        else:
            en_md = "\n\n".join(en_parts).strip()

    return en_md, cn_md, en_is_raw, has_quotes


def _extract_page_markers_and_clean(
    raw_slice: str,
) -> tuple[str, bool, bool, bool, str, bool, str]:
    """提取单页内的 refs-only / figure-only / cont-from-prev / cont-to-next 标记并清理注释。"""
    is_refs_only = bool(REFS_HINT_RE.search(raw_slice))
    is_figure_only = bool(FIG_HINT_RE.search(raw_slice))

    prev_notes: list[str] = []
    has_prev = False
    for m in CONT_PREV_RE.finditer(raw_slice):
        has_prev = True
        if m.group(1) and m.group(1).strip():
            prev_notes.append(m.group(1).strip())

    next_notes: list[str] = []
    has_next = False
    for m in CONT_NEXT_RE.finditer(raw_slice):
        has_next = True
        if m.group(1) and m.group(1).strip():
            next_notes.append(m.group(1).strip())

    cleaned = REFS_HINT_RE.sub("", raw_slice)
    cleaned = FIG_HINT_RE.sub("", cleaned)
    cleaned = CONT_PREV_RE.sub("", cleaned)
    cleaned = CONT_NEXT_RE.sub("", cleaned)
    # 移除其余 HTML 注释（如 底本元数据），保留围栏代码块外部干净
    cleaned = _strip_comments_outside_fences(cleaned)
    return (
        cleaned.strip(),
        is_refs_only,
        is_figure_only,
        has_prev,
        "；".join(prev_notes),
        has_next,
        "；".join(next_notes),
    )


def _strip_comments_outside_fences(text: str) -> str:
    """移除围栏代码块外的残余 HTML 注释。"""
    s_open, s_close, _, _ = _pick_sentinels(text)
    lines = text.split("\n")
    out_lines: list[str] = []
    in_fence = False
    fchar, flen = "", 0
    fence_placeholders: dict[str, str] = {}
    cur_fence: list[str] = []
    idx = 0

    for ln in lines:
        if not in_fence:
            fm = FENCE_START_RE.match(ln)
            if fm:
                in_fence = True
                fchar = fm.group(1)[0]
                flen = len(fm.group(1))
                cur_fence = [ln]
                continue
            out_lines.append(ln)
        else:
            cur_fence.append(ln)
            st = ln.strip()
            if len(st) >= flen and set(st) == {fchar}:
                idx += 1
                key = f"{s_open}FENCE{idx:05d}{s_close}"
                fence_placeholders[key] = "\n".join(cur_fence)
                out_lines.append(key)
                in_fence = False

    if in_fence and cur_fence:
        idx += 1
        key = f"{s_open}FENCE{idx:05d}{s_close}"
        fence_placeholders[key] = "\n".join(cur_fence)
        out_lines.append(key)

    stripped = ANY_COMMENT_RE.sub("", "\n".join(out_lines))
    for k, v in fence_placeholders.items():
        stripped = stripped.replace(k, v)
    return stripped


def _strip_leading_title_preamble(preamble: str, title: str) -> str:
    """清理首页标记前与标题重复的一级标题和元信息注释，若有实质前导内容则保留。"""
    cleaned = _strip_comments_outside_fences(preamble).strip()
    if not cleaned:
        return ""
    lines = cleaned.splitlines()
    if lines and re.match(r"^#\s+", lines[0]):
        h1_text = lines[0][1:].strip()
        if not title or h1_text == title.strip() or len(lines) == 1:
            cleaned = "\n".join(lines[1:]).strip()
    return cleaned


def _split_unpaged_sections(text: str) -> list[tuple[str, str]]:
    """无分页标记时，按顶层 `#` / `##` 标题切分为逻辑章节列表 `[(sec_title, body_md)]`。"""
    cleaned = _strip_comments_outside_fences(text).strip()
    if not cleaned:
        return []

    lines = cleaned.splitlines()
    sections: list[tuple[str, list[str]]] = []
    cur_title = ""
    cur_lines: list[str] = []
    in_fence = False
    fchar, flen = "", 0

    for ln in lines:
        if not in_fence:
            fm = FENCE_START_RE.match(ln)
            if fm:
                in_fence = True
                fchar = fm.group(1)[0]
                flen = len(fm.group(1))
                cur_lines.append(ln)
                continue
            hm = re.match(r"^(#{1,2})\s+(.+?)\s*#*\s*$", ln)
            if hm:
                has_body = any(l.strip() for l in cur_lines[1:])
                is_empty_h1_before_h2 = (
                    cur_lines
                    and re.match(r"^#\s+", cur_lines[0])
                    and not has_body
                    and hm.group(1) == "##"
                )
                if cur_lines and not is_empty_h1_before_h2 and any(l.strip() for l in cur_lines):
                    sections.append((cur_title or "正文", cur_lines))
                cur_title = hm.group(2).strip()
                cur_lines = [ln]
                continue
            cur_lines.append(ln)
        else:
            cur_lines.append(ln)
            st = ln.strip()
            if len(st) >= flen and set(st) == {fchar}:
                in_fence = False

    if cur_lines or cur_title:
        sections.append((cur_title or "正文", cur_lines))

    return [(t, "\n".join(ls).strip()) for t, ls in sections if "\n".join(ls).strip()]


# ---------------------------------------------------------------------------
# HTML 模板与前端资产（内联 CSS + Vanilla JS）
# ---------------------------------------------------------------------------

CSS_TEMPLATE = r"""
:root {
  --bg: #f1f5f9;
  --card-bg: #ffffff;
  --toolbar-bg: rgba(255, 255, 255, 0.94);
  --border: #dce3ec;
  --ink: #1e293b;
  --cn-ink: #1e293b;
  --en-ink: #334155;
  --muted: #64748b;
  --accent: #2563eb;
  --accent-soft: #eff6ff;
  --code-bg: #f4f6fa;
  --math-bg: #f8fafc;
  --math-border: #cbd5e1;
  --pending-bg: #fef3c7;
  --pending-ink: #92400e;
  --pending-border: #f59e0b;
  --cue-bg: #f0f9ff;
  --cue-ink: #0369a1;
  --cue-border: #bae6fd;
  --refs-bg: #ecfdf5;
  --refs-ink: #065f46;
  --refs-border: #a7f3d0;
  --shadow: 0 2px 10px rgba(15, 23, 42, 0.06);
  --reader-font-size: 16px;
  --ann-yellow: #fef08a;
  --ann-blue: #bae6fd;
  --ann-red: #fecaca;
  --ann-green: #bbf7d0;
}

[data-theme="eyecare"] {
  --bg: #edf4ee;
  --card-bg: #fbfdfb;
  --toolbar-bg: rgba(251, 253, 251, 0.95);
  --border: #cde0d2;
  --ink: #14532d;
  --cn-ink: #1b6b3a;
  --en-ink: #2b543c;
  --muted: #4b7359;
  --accent: #1b6b3a;
  --accent-soft: #e3f2e8;
  --code-bg: #eef6f0;
  --math-bg: #f2f9f4;
  --math-border: #b9d8c2;
  --pending-bg: #fef3c7;
  --pending-ink: #92400e;
  --pending-border: #f59e0b;
  --cue-bg: #e7f5ec;
  --cue-ink: #166534;
  --cue-border: #a7d7b8;
  --refs-bg: #e3f2e8;
  --refs-ink: #14532d;
  --refs-border: #9bd0ad;
  --shadow: 0 2px 10px rgba(20, 83, 45, 0.06);
  --ann-yellow: #fef08a;
  --ann-blue: #bae6fd;
  --ann-red: #fecaca;
  --ann-green: #ccefd6;
}

[data-theme="sepia"] {
  --bg: #efe7d8;
  --card-bg: #fbf6ec;
  --toolbar-bg: rgba(251, 246, 236, 0.95);
  --border: #dfd1b8;
  --ink: #3d2e1e;
  --cn-ink: #3f3121;
  --en-ink: #5a4632;
  --muted: #7c6750;
  --accent: #8b5a2b;
  --accent-soft: #f2e6d3;
  --code-bg: #f3eadb;
  --math-bg: #f6efe2;
  --math-border: #d8c6a8;
  --pending-bg: #fde68a;
  --pending-ink: #78350f;
  --pending-border: #d97706;
  --cue-bg: #f4ead6;
  --cue-ink: #78481d;
  --cue-border: #dcc6a0;
  --refs-bg: #efe4cf;
  --refs-ink: #5b3d1e;
  --refs-border: #d4bc94;
  --shadow: 0 2px 10px rgba(61, 46, 30, 0.07);
  --ann-yellow: #fde047;
  --ann-blue: #bae6fd;
  --ann-red: #fca5a5;
  --ann-green: #bbf7d0;
}

[data-theme="dark"] {
  --bg: #0d1117;
  --card-bg: #161b22;
  --toolbar-bg: rgba(22, 27, 34, 0.94);
  --border: #30363d;
  --ink: #e6edf3;
  --cn-ink: #dbe6f0;
  --en-ink: #b9c7d6;
  --muted: #8b949e;
  --accent: #58a6ff;
  --accent-soft: #1c2d42;
  --code-bg: #1f2630;
  --math-bg: #1b222c;
  --math-border: #364150;
  --pending-bg: #422b08;
  --pending-ink: #fbbf24;
  --pending-border: #b45309;
  --cue-bg: #13253a;
  --cue-ink: #79c0ff;
  --cue-border: #26486e;
  --refs-bg: #122922;
  --refs-ink: #6ee7b7;
  --refs-border: #1e4d3f;
  --shadow: 0 4px 14px rgba(0, 0, 0, 0.4);
  --ann-yellow: rgba(234, 179, 8, 0.34);
  --ann-blue: rgba(56, 189, 248, 0.32);
  --ann-red: rgba(248, 113, 113, 0.34);
  --ann-green: rgba(74, 222, 128, 0.30);
}

* { box-sizing: border-box; }

body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
  line-height: 1.72;
  transition: background-color 0.2s ease, color 0.2s ease;
}

/* Sticky Toolbar */
.toolbar {
  position: sticky;
  top: 0;
  z-index: 100;
  background: var(--toolbar-bg);
  backdrop-filter: blur(10px);
  border-bottom: 1px solid var(--border);
  box-shadow: var(--shadow);
  padding: 8px 18px;
}

.toolbar-row {
  max-width: 1640px;
  margin: 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 14px;
}

.toolbar-row + .toolbar-row {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px dashed var(--border);
}

.paper-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
  flex: 1 1 420px;
}

.paper-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--ink);
  max-width: 580px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.meta-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
  border: 1px solid var(--border);
  white-space: nowrap;
  text-decoration: none;
}

.meta-pill.stats-pill {
  background: var(--code-bg);
  color: var(--muted);
}

.meta-pill.offline-katex-pill {
  display: none;
  background: var(--pending-bg);
  color: var(--pending-ink);
  border-color: var(--pending-border);
}

body.katex-offline .meta-pill.offline-katex-pill {
  display: inline-flex;
}

.toolbar-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.btn-group {
  display: inline-flex;
  border: 1px solid var(--border);
  border-radius: 7px;
  overflow: hidden;
  background: var(--card-bg);
}

.btn, .tb-select {
  appearance: none;
  border: 1px solid var(--border);
  background: var(--card-bg);
  color: var(--ink);
  font-size: 12.5px;
  padding: 4px 10px;
  cursor: pointer;
  line-height: 1.4;
  border-radius: 7px;
  font-family: inherit;
}

.btn-group .btn {
  border: 0;
  border-radius: 0;
  border-right: 1px solid var(--border);
}

.btn-group .btn:last-child {
  border-right: 0;
}

.btn:hover:not(:disabled), .tb-select:hover {
  background: var(--accent-soft);
  color: var(--accent);
}

.btn.active {
  background: var(--accent);
  color: #ffffff;
  border-color: var(--accent);
}

.btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.flip-nav {
  display: none;
  align-items: center;
  gap: 4px;
}

body[data-browse="flip"] .flip-nav {
  display: inline-flex;
}

.hidden-ctrl {
  display: none !important;
}

/* TOC Drawer */
.toc-backdrop {
  display: none;
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.35);
  z-index: 190;
}

body.toc-open .toc-backdrop {
  display: block;
}

.toc-drawer {
  position: fixed;
  top: 0;
  left: 0;
  bottom: 0;
  width: min(360px, 88vw);
  background: var(--card-bg);
  border-right: 1px solid var(--border);
  box-shadow: 4px 0 24px rgba(0, 0, 0, 0.16);
  z-index: 200;
  transform: translateX(-105%);
  transition: transform 0.22s ease;
  display: flex;
  flex-direction: column;
}

body.toc-open .toc-drawer {
  transform: translateX(0);
}

.toc-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
  font-weight: 700;
}

.toc-list {
  flex: 1;
  overflow-y: auto;
  padding: 10px 12px;
}

.toc-item {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 6px;
  color: var(--ink);
  text-decoration: none;
  font-size: 13.5px;
  line-height: 1.45;
  cursor: pointer;
}

.toc-item:hover {
  background: var(--accent-soft);
  color: var(--accent);
}

.toc-lvl-1 { font-weight: 700; padding-left: 8px; }
.toc-lvl-2 { font-weight: 600; padding-left: 16px; }
.toc-lvl-3 { padding-left: 26px; font-size: 13px; }
.toc-lvl-4, .toc-lvl-5, .toc-lvl-6 { padding-left: 36px; font-size: 12.5px; color: var(--muted); }

.toc-page-tag {
  font-size: 11px;
  color: var(--muted);
  background: var(--code-bg);
  padding: 1px 6px;
  border-radius: 999px;
  flex-shrink: 0;
}

/* Main Reader Container */
.reader-main {
  max-width: 1640px;
  margin: 18px auto 48px;
  padding: 0 18px;
  display: flex;
  flex-direction: column;
  gap: 22px;
}

.preamble-card {
  background: var(--card-bg);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 20px;
  box-shadow: var(--shadow);
  font-size: calc(var(--reader-font-size) * 0.94);
}

.preamble-card summary {
  cursor: pointer;
  font-weight: 600;
  color: var(--accent);
}

.degraded-banner {
  background: var(--pending-bg);
  color: var(--pending-ink);
  border: 1px solid var(--pending-border);
  border-radius: 8px;
  padding: 8px 14px;
  font-size: 13px;
}

/* Page Spread Card */
.page-spread {
  background: var(--card-bg);
  border: 1px solid var(--border);
  border-radius: 12px;
  box-shadow: var(--shadow);
  overflow: hidden;
  scroll-margin-top: 96px;
}

body[data-browse="flip"] .page-spread {
  display: none;
}

body[data-browse="flip"] .page-spread.flip-active {
  display: block;
}

.spread-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 14px;
  padding: 9px 18px;
  background: var(--code-bg);
  border-bottom: 1px solid var(--border);
  font-size: 13px;
}

.spread-title-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.page-badge {
  font-weight: 700;
  color: var(--accent);
}

.stat-chip {
  color: var(--muted);
  font-size: 12.5px;
}

.fig-badge {
  font-size: 11.5px;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
  border: 1px solid var(--border);
}

.refs-badge {
  font-size: 11.5px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--refs-bg);
  color: var(--refs-ink);
  border: 1px solid var(--refs-border);
}

.warn-badge {
  font-size: 11.5px;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--pending-bg);
  color: var(--pending-ink);
  border: 1px solid var(--pending-border);
}

.spread-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 0;
}

.pane-left {
  padding: 18px 20px;
  border-right: 1px solid var(--border);
  background: var(--card-bg);
  color: var(--en-ink);
  font-size: calc(var(--reader-font-size) * 0.96);
  min-width: 0;
}

.pane-right {
  padding: 20px 24px;
  color: var(--cn-ink);
  font-size: var(--reader-font-size);
  min-width: 0;
}

/* View modes */
body[data-view="cn"] .spread-body {
  grid-template-columns: minmax(0, 1fr);
}
body[data-view="cn"] .pane-left {
  display: none;
}
body[data-view="cn"] .pane-right {
  max-width: 900px;
  margin: 0 auto;
  width: 100%;
}

body[data-view="en"] .spread-body {
  grid-template-columns: minmax(0, 1fr);
}
body[data-view="en"] .pane-right {
  display: none;
}
body[data-view="en"] .pane-left {
  border-right: 0;
  max-width: 1020px;
  margin: 0 auto;
  width: 100%;
}

body[data-mode="zh"] .page-spread[data-has-img="0"] .spread-body {
  grid-template-columns: minmax(0, 1fr);
}
body[data-mode="zh"] .page-spread[data-has-img="0"] .pane-left {
  display: none;
}

.ref-entry {
  padding-left: 1.5em;
  text-indent: -1.5em;
  margin: 0 0 0.55em;
}

/* Per-page left subpane toggle (img vs text) */
.left-img-box, .left-text-box {
  display: none;
}

.page-spread[data-left="img"] .left-img-box {
  display: block;
}

.page-spread[data-left="text"] .left-text-box {
  display: block;
}

.page-img {
  width: 100%;
  height: auto;
  display: block;
  border-radius: 6px;
  border: 1px solid var(--border);
  cursor: zoom-in;
  background: #ffffff;
}

[data-theme="dark"] .page-img {
  filter: brightness(0.92);
}

.raw-page-text {
  white-space: pre-wrap;
  word-break: break-word;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "PingFang SC", monospace;
  font-size: calc(var(--reader-font-size) * 0.86);
  line-height: 1.62;
  background: var(--code-bg);
  padding: 12px 14px;
  border-radius: 8px;
  border: 1px solid var(--border);
}

.empty-note {
  color: var(--muted);
  font-style: italic;
  font-size: 13.5px;
}

/* Typography inside Panes */
.pane-content, .left-text-box, .refs-body {
  min-width: 0;
  max-width: 100%;
}

.pane-content > *:first-child { margin-top: 0; }
.pane-content > *:last-child { margin-bottom: 0; }

.pane-content h1, .pane-content h2, .pane-content h3,
.pane-content h4, .pane-content h5, .pane-content h6 {
  color: var(--ink);
  line-height: 1.38;
  margin: 1.15em 0 0.55em;
  scroll-margin-top: 96px;
}

.pane-right .pane-content h1,
.pane-right .pane-content h2,
.pane-right .pane-content h3 {
  color: var(--ink);
}

.pane-content h1 { font-size: 1.45em; border-bottom: 2px solid var(--border); padding-bottom: 0.28em; }
.pane-content h2 { font-size: 1.26em; border-bottom: 1px solid var(--border); padding-bottom: 0.22em; }
.pane-content h3 { font-size: 1.12em; }
.pane-content p { margin: 0 0 0.9em; }
.pane-content ul, .pane-content ol { margin: 0.4em 0 0.9em; padding-left: 1.55em; }
.pane-content li { margin: 0.25em 0; }

.pane-content blockquote {
  margin: 0.8em 0;
  padding: 8px 14px;
  border-left: 3px solid var(--accent);
  background: var(--code-bg);
  border-radius: 0 6px 6px 0;
  color: var(--en-ink);
}

.pane-content code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.88em;
  background: var(--code-bg);
  padding: 1px 5px;
  border-radius: 4px;
  border: 1px solid var(--border);
}

.pane-content pre {
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px 14px;
  overflow-x: auto;
  margin: 0.8em 0;
}

.pane-content pre code {
  background: transparent;
  border: 0;
  padding: 0;
  font-size: 0.86em;
}

.table-wrap {
  overflow-x: auto;
  max-width: 100%;
  margin: 0.9em 0;
  border: 1px solid var(--border);
  border-radius: 8px;
}

table {
  border-collapse: collapse;
  width: 100%;
  font-size: 0.92em;
}

th, td {
  padding: 7px 11px;
  border-bottom: 1px solid var(--border);
  border-right: 1px solid var(--border);
  vertical-align: top;
}

th:last-child, td:last-child { border-right: 0; }
tr:last-child td { border-bottom: 0; }
thead th { background: var(--code-bg); font-weight: 700; color: var(--ink); }

/* Figures & Lightbox Trigger */
.fig-card {
  margin: 1em 0;
  padding: 10px 12px;
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 8px;
  text-align: center;
}

.fig-card img, .inline-img {
  max-width: 100%;
  height: auto;
  border-radius: 4px;
  cursor: zoom-in;
  background: #ffffff;
}

.fig-card figcaption {
  margin-top: 8px;
  font-size: 0.88em;
  color: var(--muted);
  text-align: left;
  line-height: 1.55;
}

.fig-card figcaption:empty {
  display: none;
}

.broken-img-hint {
  color: var(--pending-ink);
  background: var(--pending-bg);
  padding: 4px 8px;
  border-radius: 4px;
  font-size: 12px;
  margin-top: 6px;
}

/* Math boxes & KaTeX graceful offline fallback */
.math-display {
  margin: 0.85em 0;
  padding: 8px 12px;
  overflow-x: auto;
  text-align: center;
  background: var(--math-bg);
  border: 1px solid var(--math-border);
  border-radius: 7px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.9em;
}

.math-inline {
  padding: 0 4px;
  background: var(--math-bg);
  border: 1px solid var(--math-border);
  border-radius: 4px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.9em;
}

.math-display.katex-ok, .math-inline.katex-ok {
  background: transparent;
  border-color: transparent;
  padding: 0 1px;
  font-family: inherit;
  font-size: inherit;
}

.math-display.katex-ok {
  padding: 4px 0;
}

/* Pending confirm & Cross-page cues & Refs passthrough */
.badge-pending {
  display: inline;
  background: var(--pending-bg);
  color: var(--pending-ink);
  border: 1px solid var(--pending-border);
  border-radius: 4px;
  padding: 0 5px;
  font-size: 0.9em;
  font-weight: 600;
}

.cue {
  font-size: 12.5px;
  padding: 5px 10px;
  border-radius: 6px;
  background: var(--cue-bg);
  color: var(--cue-ink);
  border: 1px solid var(--cue-border);
}

.cue-prev { margin-bottom: 12px; }
.cue-next { margin-top: 14px; }

.refs-passthrough-head, .figonly-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  padding-bottom: 8px;
  border-bottom: 1px dashed var(--refs-border);
}

.figonly-head {
  border-bottom-color: var(--border);
}

.figonly-badge {
  font-size: 11.5px;
  font-weight: 600;
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
  border: 1px solid var(--border);
}

.refs-body {
  font-size: calc(var(--reader-font-size) * 0.9);
  line-height: 1.55;
  color: var(--en-ink);
}

/* Lightbox Modal */
.lightbox {
  display: none;
  position: fixed;
  inset: 0;
  z-index: 300;
  background: rgba(10, 14, 22, 0.9);
  align-items: center;
  justify-content: center;
  flex-direction: column;
  padding: 24px;
}

.lightbox.open {
  display: flex;
}

.lightbox-stage {
  max-width: 94vw;
  max-height: 82vh;
  overflow: auto;
  display: flex;
  align-items: center;
  justify-content: center;
}

.lightbox-img {
  max-width: 92vw;
  max-height: 80vh;
  border-radius: 6px;
  background: #ffffff;
  cursor: zoom-in;
  transition: transform 0.15s ease;
}

.lightbox-img.zoomed {
  max-width: none;
  max-height: none;
  cursor: zoom-out;
}

.lightbox-caption {
  color: #e2e8f0;
  font-size: 13.5px;
  margin-top: 10px;
  max-width: 820px;
  text-align: center;
}

.lightbox-bar {
  position: fixed;
  top: 14px;
  right: 18px;
  display: flex;
  gap: 8px;
}

.lightbox-btn {
  background: rgba(255, 255, 255, 0.14);
  color: #ffffff;
  border: 1px solid rgba(255, 255, 255, 0.25);
  border-radius: 6px;
  padding: 5px 12px;
  font-size: 14px;
  cursor: pointer;
}

.lightbox-btn:hover {
  background: rgba(255, 255, 255, 0.26);
}

/* Selection Highlighting, Formatting & Annotation Drawer */
.ann-count-badge {
  display: inline-block;
  min-width: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11px;
  font-weight: 700;
  margin-left: 3px;
}

.btn.active .ann-count-badge {
  background: rgba(255, 255, 255, 0.24);
  color: #ffffff;
}

mark.pts-ann {
  background: transparent;
  color: inherit;
  border-radius: 3px;
  padding: 0 1px;
  cursor: pointer;
}

.pts-ann.ann-bg-yellow { background: var(--ann-yellow); }
.pts-ann.ann-bg-blue { background: var(--ann-blue); }
.pts-ann.ann-bg-red { background: var(--ann-red); }
.pts-ann.ann-bg-green { background: var(--ann-green); }
.pts-ann.ann-bold { font-weight: 700; }
.pts-ann.ann-underline {
  text-decoration: underline;
  text-decoration-thickness: 2px;
  text-underline-offset: 3px;
}

.pts-ann.ann-has-note {
  border-bottom: 1.5px dashed var(--accent);
}

sup.ann-note-chip {
  display: inline-flex;
  align-items: center;
  gap: 1px;
  margin-left: 2px;
  padding: 0 5px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 700;
  line-height: 1.45;
  vertical-align: super;
  background: var(--accent);
  color: #ffffff;
  cursor: pointer;
  user-select: none;
  text-decoration: none !important;
}

sup.ann-note-chip:hover {
  filter: brightness(1.1);
}

.math-inline.pts-ann, .math-display.pts-ann {
  border-radius: 4px;
  cursor: pointer;
}

@keyframes annPulse {
  0% { outline: 3px solid var(--accent); outline-offset: 2px; }
  100% { outline: 3px solid transparent; outline-offset: 6px; }
}

.pts-ann.ann-pulse {
  animation: annPulse 1.3s ease-out;
}

.ann-popover {
  position: fixed;
  z-index: 260;
  display: none;
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
  max-width: min(360px, 92vw);
  padding: 6px 8px;
  background: var(--card-bg);
  border: 1px solid var(--border);
  border-radius: 10px;
  box-shadow: 0 6px 24px rgba(15, 23, 42, 0.18);
  user-select: none;
}

.ann-popover.open {
  display: flex;
}

.ann-pop-row {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}

.ann-pop-note-preview {
  display: none;
  font-size: 12px;
  line-height: 1.45;
  color: var(--ink);
  background: var(--code-bg);
  border-left: 3px solid var(--accent);
  border-radius: 4px;
  padding: 5px 8px;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 76px;
  overflow-y: auto;
}

.ann-popover.has-note-preview:not(.note-editing) .ann-pop-note-preview {
  display: block;
}

.ann-note-editor {
  display: none;
  flex-direction: column;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px solid var(--border);
}

.ann-popover.note-editing .ann-note-editor {
  display: flex;
}

.ann-note-input {
  width: 100%;
  min-width: 260px;
  box-sizing: border-box;
  resize: vertical;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg);
  color: var(--ink);
  font: inherit;
  font-size: 13px;
  line-height: 1.5;
  user-select: text;
}

.ann-note-input:focus {
  outline: none;
  border-color: var(--accent);
}

.ann-note-editor-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
}

.ann-tooltip {
  position: fixed;
  z-index: 270;
  display: none;
  max-width: 320px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--card-bg);
  border: 1px solid var(--border);
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.2);
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--ink);
  pointer-events: none;
  white-space: pre-wrap;
  word-break: break-word;
}

.ann-tooltip.open {
  display: block;
}

.ann-tooltip-head {
  font-weight: 700;
  color: var(--accent);
  margin-bottom: 3px;
  font-size: 11.5px;
}

.ann-swatch {
  width: 20px;
  height: 20px;
  border-radius: 999px;
  border: 1.5px solid rgba(15, 23, 42, 0.2);
  cursor: pointer;
  padding: 0;
}

.ann-swatch[data-ann-color="yellow"] { background: #fde047; }
.ann-swatch[data-ann-color="blue"] { background: #7dd3fc; }
.ann-swatch[data-ann-color="red"] { background: #fca5a5; }
.ann-swatch[data-ann-color="green"] { background: #86efac; }

.ann-swatch.active {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.ann-pop-sep {
  width: 1px;
  height: 18px;
  background: var(--border);
  margin: 0 2px;
}

.ann-pop-btn {
  border: 1px solid var(--border);
  background: var(--code-bg);
  color: var(--ink);
  font-size: 12.5px;
  padding: 2px 8px;
  border-radius: 6px;
  cursor: pointer;
  line-height: 1.4;
}

.ann-pop-btn:hover {
  background: var(--accent-soft);
  color: var(--accent);
}

.ann-pop-btn.active {
  background: var(--accent);
  color: #ffffff;
  border-color: var(--accent);
}

.ann-backdrop {
  display: none;
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.35);
  z-index: 210;
}

body.ann-open .ann-backdrop {
  display: block;
}

.ann-drawer {
  position: fixed;
  top: 0;
  right: 0;
  bottom: 0;
  width: min(400px, 92vw);
  background: var(--card-bg);
  border-left: 1px solid var(--border);
  box-shadow: -4px 0 24px rgba(0, 0, 0, 0.16);
  z-index: 220;
  transform: translateX(105%);
  transition: transform 0.22s ease;
  display: flex;
  flex-direction: column;
}

body.ann-open .ann-drawer {
  transform: translateX(0);
}

.ann-drawer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
  font-weight: 700;
}

.ann-drawer-controls {
  padding: 10px 14px;
  border-bottom: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 8px;
  background: var(--code-bg);
}

.ann-toggle-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  cursor: pointer;
}

.ann-actions-row, .ann-filter-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.ann-list {
  flex: 1;
  overflow-y: auto;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ann-item {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  background: var(--card-bg);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ann-item:hover {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.ann-item-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11.5px;
  color: var(--muted);
}

.ann-item-badges {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.ann-dot {
  width: 10px;
  height: 10px;
  border-radius: 999px;
  border: 1px solid rgba(0, 0, 0, 0.2);
  display: inline-block;
}

.ann-dot-yellow { background: #fde047; }
.ann-dot-blue { background: #7dd3fc; }
.ann-dot-red { background: #fca5a5; }
.ann-dot-green { background: #86efac; }

.ann-style-tag {
  font-size: 10.5px;
  padding: 0 4px;
  border-radius: 3px;
  border: 1px solid var(--border);
  background: var(--code-bg);
  color: var(--ink);
  font-weight: 700;
}

.ann-item-quote {
  font-size: 13px;
  line-height: 1.45;
  color: var(--ink);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}

.ann-item-note {
  margin-top: 4px;
  padding: 6px 8px;
  border-radius: 6px;
  background: var(--code-bg);
  border-left: 3px solid var(--accent);
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--ink);
  white-space: pre-wrap;
  word-break: break-word;
}

.ann-note-badge {
  font-size: 10.5px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 700;
}

.ann-item-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.ann-item-edit {
  border: 1px solid var(--border);
  background: var(--code-bg);
  color: var(--ink);
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  cursor: pointer;
}

.ann-item-edit:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.ann-item-del {
  border: 0;
  background: transparent;
  color: var(--muted);
  font-size: 14px;
  cursor: pointer;
  padding: 0 4px;
  line-height: 1;
}

.ann-item-del:hover {
  color: #dc2626;
}

/* Responsive < 960px */
@media (max-width: 960px) {
  .spread-body {
    grid-template-columns: minmax(0, 1fr);
  }
  .pane-left {
    border-right: 0;
    border-bottom: 1px solid var(--border);
  }
  .toolbar {
    padding: 8px 12px;
  }
  .paper-title {
    max-width: 100%;
  }
}

/* Print / PDF */
@media print {
  .toolbar, .toc-drawer, .toc-backdrop, .ann-drawer, .ann-backdrop, .ann-popover, .ann-tooltip, #btn-ann, .lightbox, .btn-toggle-left {
    display: none !important;
  }
  .pts-ann, sup.ann-note-chip {
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }
  body {
    background: #ffffff !important;
    color: #000000 !important;
  }
  .reader-main {
    margin: 0;
    padding: 0;
    max-width: none;
  }
  .page-spread {
    display: block !important;
    box-shadow: none !important;
    border: 1px solid #cccccc;
    break-inside: avoid-page;
    page-break-after: always;
    break-after: page;
    margin-bottom: 12px;
  }
  .page-spread:last-child {
    page-break-after: auto;
    break-after: auto;
  }
  .spread-body {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  }
}
"""

JS_TEMPLATE = r"""
(function () {
  "use strict";

  // 在任何 DOM 变更（KaTeX 渲染、标注包裹、主题同步）前捕获纯净初始 HTML 快照
  var INITIAL_HTML_SNAPSHOT = "<!DOCTYPE html>\n" + document.documentElement.outerHTML;

  var cfgEl = document.getElementById("reader-config");
  var cfg = cfgEl ? JSON.parse(cfgEl.textContent || "{}") : {};
  var pages = cfg.pages || [];
  var mode = cfg.mode || "bilingual";
  var hasAnyPageImg = !!cfg.hasAnyPageImg;
  var docId = cfg.docId || "default";
  var docStem = cfg.docStem || "document";

  var state = {
    view: cfg.initialView || "both",
    left: cfg.initialLeft || "text",
    browse: "scroll",
    theme: cfg.initialTheme || "light",
    fontSize: 16,
    currentPage: pages.length ? pages[0] : 1,
    pageLeft: {}
  };

  function safeStorageGet(k) {
    try { return window.localStorage.getItem(k); } catch (e) { return null; }
  }
  function safeStorageSet(k, v) {
    try { window.localStorage.setItem(k, v); } catch (e) {}
  }

  // 读取 URL 查询参数（优先级高于本地记忆）
  var qs = new URLSearchParams(window.location.search);
  var savedFont = parseInt(safeStorageGet("pts_font_size") || "", 10);
  if (!isNaN(savedFont) && savedFont >= 13 && savedFont <= 22) {
    state.fontSize = savedFont;
  }

  var qTheme = qs.get("theme");
  if (qTheme && ["light", "eyecare", "sepia", "dark"].indexOf(qTheme) !== -1) {
    state.theme = qTheme;
  }
  var qView = qs.get("view");
  if (qView && ["both", "cn", "en"].indexOf(qView) !== -1) {
    if (mode === "zh" && qView === "en") {
      state.view = hasAnyPageImg ? "both" : "cn";
    } else if (mode === "zh" && !hasAnyPageImg) {
      state.view = "cn";
    } else {
      state.view = qView;
    }
  }
  var qLeft = qs.get("left");
  if (qLeft && ["img", "text"].indexOf(qLeft) !== -1) {
    if (mode === "zh" && hasAnyPageImg) {
      state.left = "img";
    } else if (qLeft === "img" && !hasAnyPageImg) {
      state.left = "text";
    } else {
      state.left = qLeft;
    }
  }
  var qBrowse = qs.get("browse");
  if (qBrowse && ["scroll", "flip"].indexOf(qBrowse) !== -1) {
    state.browse = qBrowse;
  }
  var qPage = parseInt(qs.get("page") || "", 10);
  if (!isNaN(qPage) && pages.indexOf(qPage) !== -1) {
    state.currentPage = qPage;
  }

  function applyTheme(t) {
    state.theme = t;
    document.documentElement.setAttribute("data-theme", t);
    var sel = document.getElementById("theme-select");
    if (sel) sel.value = t;
  }

  function applyFontSize(sz) {
    state.fontSize = Math.max(13, Math.min(22, sz));
    document.documentElement.style.setProperty("--reader-font-size", state.fontSize + "px");
    safeStorageSet("pts_font_size", String(state.fontSize));
  }

  function applyView(v) {
    if (mode === "zh" && !hasAnyPageImg) v = "cn";
    if (mode === "zh" && v === "en") v = hasAnyPageImg ? "both" : "cn";
    state.view = v;
    document.body.setAttribute("data-view", v);
    document.querySelectorAll("[data-act-view]").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-act-view") === v);
    });
  }

  function updateSpreadLeft(card, targetMode) {
    var hasImg = card.getAttribute("data-has-img") === "1";
    var effective = targetMode;
    if (effective === "img" && !hasImg) effective = "text";
    if (mode === "zh" && hasImg) effective = "img";
    card.setAttribute("data-left", effective);
    var btn = card.querySelector(".btn-toggle-left");
    if (btn && hasImg) {
      btn.textContent = effective === "img" ? "切换英文文本" : "切换原页图";
    }
  }

  function applyGlobalLeft(l) {
    if (l === "img" && !hasAnyPageImg) l = "text";
    if (mode === "zh" && hasAnyPageImg) l = "img";
    state.left = l;
    state.pageLeft = {};
    document.querySelectorAll("[data-act-left]").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-act-left") === l);
    });
    document.querySelectorAll(".page-spread").forEach(function (card) {
      updateSpreadLeft(card, l);
    });
  }

  function applyBrowse(b) {
    state.browse = b;
    document.body.setAttribute("data-browse", b);
    document.querySelectorAll("[data-act-browse]").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-act-browse") === b);
    });
    setActivePage(state.currentPage, false);
  }

  function setActivePage(p, doScroll) {
    if (pages.indexOf(p) === -1 && pages.length) p = pages[0];
    state.currentPage = p;
    var sel = document.getElementById("page-select");
    if (sel) sel.value = String(p);

    var idx = pages.indexOf(p);
    var counter = document.getElementById("flip-counter");
    if (counter && pages.length) {
      counter.textContent = (idx + 1) + " / " + pages.length;
    }
    var prevBtn = document.getElementById("btn-prev-page");
    var nextBtn = document.getElementById("btn-next-page");
    if (prevBtn) prevBtn.disabled = idx <= 0;
    if (nextBtn) nextBtn.disabled = idx === -1 || idx >= pages.length - 1;

    document.querySelectorAll(".page-spread").forEach(function (card) {
      var cp = parseInt(card.getAttribute("data-page") || "0", 10);
      card.classList.toggle("flip-active", cp === p);
    });

    if (doScroll) {
      var target = document.getElementById("page-" + p);
      if (target) {
        target.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
  }

  // 事件绑定
  document.querySelectorAll("[data-act-view]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      applyView(btn.getAttribute("data-act-view"));
    });
  });

  document.querySelectorAll("[data-act-left]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      if (!btn.disabled) applyGlobalLeft(btn.getAttribute("data-act-left"));
    });
  });

  document.querySelectorAll("[data-act-browse]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      applyBrowse(btn.getAttribute("data-act-browse"));
    });
  });

  document.querySelectorAll(".btn-toggle-left").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var card = btn.closest(".page-spread");
      if (!card) return;
      var p = parseInt(card.getAttribute("data-page") || "0", 10);
      var cur = card.getAttribute("data-left") || state.left;
      var nxt = cur === "img" ? "text" : "img";
      state.pageLeft[p] = nxt;
      updateSpreadLeft(card, nxt);
    });
  });

  var pageSel = document.getElementById("page-select");
  if (pageSel) {
    pageSel.addEventListener("change", function () {
      var p = parseInt(pageSel.value, 10);
      if (!isNaN(p)) setActivePage(p, true);
    });
  }

  var prevPageBtn = document.getElementById("btn-prev-page");
  var nextPageBtn = document.getElementById("btn-next-page");
  if (prevPageBtn) {
    prevPageBtn.addEventListener("click", function () {
      var idx = pages.indexOf(state.currentPage);
      if (idx > 0) setActivePage(pages[idx - 1], true);
    });
  }
  if (nextPageBtn) {
    nextPageBtn.addEventListener("click", function () {
      var idx = pages.indexOf(state.currentPage);
      if (idx !== -1 && idx < pages.length - 1) setActivePage(pages[idx + 1], true);
    });
  }

  var fontDown = document.getElementById("btn-font-down");
  var fontUp = document.getElementById("btn-font-up");
  if (fontDown) fontDown.addEventListener("click", function () { applyFontSize(state.fontSize - 1); });
  if (fontUp) fontUp.addEventListener("click", function () { applyFontSize(state.fontSize + 1); });

  var themeSel = document.getElementById("theme-select");
  if (themeSel) {
    themeSel.addEventListener("change", function () { applyTheme(themeSel.value); });
  }

  var printBtn = document.getElementById("btn-print");
  if (printBtn) {
    printBtn.addEventListener("click", function () { window.print(); });
  }

  // 目录抽屉
  var tocToggle = document.getElementById("btn-toc");
  var tocClose = document.getElementById("btn-toc-close");
  var tocBackdrop = document.getElementById("toc-backdrop");
  function setTocOpen(open) {
    document.body.classList.toggle("toc-open", open);
  }
  if (tocToggle) tocToggle.addEventListener("click", function () { setTocOpen(!document.body.classList.contains("toc-open")); });
  if (tocClose) tocClose.addEventListener("click", function () { setTocOpen(false); });
  if (tocBackdrop) tocBackdrop.addEventListener("click", function () { setTocOpen(false); });

  document.querySelectorAll(".toc-item").forEach(function (link) {
    link.addEventListener("click", function (e) {
      e.preventDefault();
      var p = parseInt(link.getAttribute("data-page") || "0", 10);
      var hid = link.getAttribute("data-target") || "";
      if (!isNaN(p) && p > 0) {
        setActivePage(p, false);
      }
      var el = hid ? document.getElementById(hid) : null;
      if (el) {
        el.scrollIntoView({ behavior: "smooth", block: "start" });
      }
      if (window.innerWidth < 1100) {
        setTocOpen(false);
      }
    });
  });

  // 滚动同步页码下拉框
  if ("IntersectionObserver" in window && pages.length > 1) {
    var io = new IntersectionObserver(function (entries) {
      if (state.browse !== "scroll") return;
      var best = null;
      entries.forEach(function (ent) {
        if (ent.isIntersecting && (!best || ent.intersectionRatio > best.intersectionRatio)) {
          best = ent;
        }
      });
      if (best) {
        var p = parseInt(best.target.getAttribute("data-page") || "0", 10);
        if (!isNaN(p) && p > 0) {
          state.currentPage = p;
          if (pageSel) pageSel.value = String(p);
        }
      }
    }, { rootMargin: "-20% 0px -65% 0px", threshold: [0.05, 0.25, 0.5] });
    document.querySelectorAll(".page-spread").forEach(function (card) { io.observe(card); });
  }

  // 灯箱逻辑
  var lightbox = document.getElementById("lightbox");
  var lbImg = document.getElementById("lightbox-img");
  var lbCap = document.getElementById("lightbox-caption");
  var lbZoom = document.getElementById("lb-zoom");
  var lbClose = document.getElementById("lb-close");
  var lbPrev = document.getElementById("lb-prev");
  var lbNext = document.getElementById("lb-next");
  var lbList = [];
  var lbIdx = -1;

  function collectVisibleLightboxItems() {
    lbList = [];
    document.querySelectorAll('img[data-lightbox="1"]').forEach(function (im) {
      if (im.offsetParent !== null) lbList.push(im);
    });
  }

  function showLightboxAt(index) {
    if (!lbList.length || !lightbox || !lbImg) return;
    lbIdx = (index + lbList.length) % lbList.length;
    var im = lbList[lbIdx];
    lbImg.src = im.currentSrc || im.src;
    lbImg.classList.remove("zoomed");
    var cap = im.getAttribute("data-caption") || "";
    if (!cap) {
      var fig = im.closest("figure");
      if (fig) {
        var fc = fig.querySelector("figcaption");
        if (fc) cap = fc.textContent || "";
      } else {
        cap = im.alt || "";
      }
    }
    if (lbCap) lbCap.textContent = cap;
    lightbox.classList.add("open");
  }

  document.addEventListener("click", function (e) {
    var target = e.target;
    if (target && target.tagName === "IMG" && target.getAttribute("data-lightbox") === "1") {
      collectVisibleLightboxItems();
      var idx = lbList.indexOf(target);
      if (idx === -1) {
        lbList = [target];
        idx = 0;
      }
      showLightboxAt(idx);
    }
  });

  function closeLightbox() {
    if (lightbox) lightbox.classList.remove("open");
    if (lbImg) lbImg.classList.remove("zoomed");
  }
  if (lbClose) lbClose.addEventListener("click", closeLightbox);
  if (lbZoom && lbImg) lbZoom.addEventListener("click", function () { lbImg.classList.toggle("zoomed"); });
  if (lbImg) lbImg.addEventListener("click", function () { lbImg.classList.toggle("zoomed"); });
  if (lbPrev) lbPrev.addEventListener("click", function () { showLightboxAt(lbIdx - 1); });
  if (lbNext) lbNext.addEventListener("click", function () { showLightboxAt(lbIdx + 1); });
  if (lightbox) {
    lightbox.addEventListener("click", function (e) {
      if (e.target === lightbox) closeLightbox();
    });
  }

  // 键盘快捷键（← / → 翻页或灯箱切图，Esc 关闭灯箱/目录）
  document.addEventListener("keydown", function (e) {
    var tag = (e.target && e.target.tagName) ? e.target.tagName.toUpperCase() : "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (lightbox && lightbox.classList.contains("open")) {
      if (e.key === "Escape") closeLightbox();
      else if (e.key === "ArrowLeft") showLightboxAt(lbIdx - 1);
      else if (e.key === "ArrowRight") showLightboxAt(lbIdx + 1);
      return;
    }
    if (e.key === "Escape" && document.body.classList.contains("toc-open")) {
      setTocOpen(false);
      return;
    }
    if (state.browse === "flip") {
      var idx = pages.indexOf(state.currentPage);
      if (e.key === "ArrowLeft" && idx > 0) {
        e.preventDefault();
        setActivePage(pages[idx - 1], true);
      } else if (e.key === "ArrowRight" && idx !== -1 && idx < pages.length - 1) {
        e.preventDefault();
        setActivePage(pages[idx + 1], true);
      }
    }
  });

  // 应用初始状态
  applyTheme(state.theme);
  applyFontSize(state.fontSize);
  applyGlobalLeft(state.left);
  applyView(state.view);
  applyBrowse(state.browse);
  if (qPage && pages.indexOf(qPage) !== -1) {
    setActivePage(qPage, true);
  }

  // KaTeX 0.16.11 双 CDN 自动切换加载器（BootCDN -> jsDelivr -> 离线源码框降级）
  function loadStylesheet(href) {
    var link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = href;
    link.onerror = function () { /* 静默降级，不抛出未捕获错误 */ };
    document.head.appendChild(link);
    return link;
  }

  function loadScript(src, timeoutMs) {
    return new Promise(function (resolve, reject) {
      var sc = document.createElement("script");
      sc.src = src;
      sc.async = false;
      var done = false;
      var timer = setTimeout(function () {
        if (!done) {
          done = true;
          if (sc.parentNode) sc.parentNode.removeChild(sc);
          reject(new Error("timeout"));
        }
      }, timeoutMs);
      sc.onload = function () {
        if (!done) {
          done = true;
          clearTimeout(timer);
          resolve();
        }
      };
      sc.onerror = function () {
        if (!done) {
          done = true;
          clearTimeout(timer);
          if (sc.parentNode) sc.parentNode.removeChild(sc);
          reject(new Error("load-error"));
        }
      };
      document.head.appendChild(sc);
    });
  }

  function tryCdn(baseUrl) {
    var cssLink = loadStylesheet(baseUrl + "katex.min.css");
    return loadScript(baseUrl + "katex.min.js", 5000)
      .then(function () {
        return loadScript(baseUrl + "contrib/auto-render.min.js", 5000);
      })
      .then(function () {
        if (typeof window.renderMathInElement !== "function") {
          throw new Error("missing-auto-render");
        }
      })
      .catch(function (err) {
        if (cssLink && cssLink.parentNode) cssLink.parentNode.removeChild(cssLink);
        throw err;
      });
  }

  function renderAllMath() {
    var nodes = document.querySelectorAll(".math-display, .math-inline");
    nodes.forEach(function (el) {
      try {
        window.renderMathInElement(el, {
          delimiters: [
            { left: "$$", right: "$$", display: true },
            { left: "$", right: "$", display: false }
          ],
          throwOnError: false,
          strict: false
        });
        el.classList.add("katex-ok");
      } catch (e) {
        // 个别公式解析异常保留源码框，不中断其余公式
      }
    });
  }

  var mathNodes = document.querySelectorAll(".math-display, .math-inline");
  if (mathNodes.length > 0) {
    var bootBase = "https://cdn.bootcdn.net/ajax/libs/KaTeX/0.16.11/";
    var jsdelivrBase = "https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/";
    tryCdn(bootBase)
      .catch(function () { return tryCdn(jsdelivrBase); })
      .then(function () { renderAllMath(); })
      .catch(function () { document.body.classList.add("katex-offline"); });
  }

  // -------------------------------------------------------------------------
  // 划词高亮、格式标注、侧边目录与纯净快照保存引擎
  // -------------------------------------------------------------------------
  var ANN_COLORS = ["yellow", "blue", "red", "green"];
  var ANN_STORAGE_KEY = "pts_ann_v1_" + docId;
  var ANN_POPUP_KEY = "pts_ann_auto_popup";
  var annState = {
    annotations: [],
    savedAt: 0,
    filter: "all",
    autoPopup: safeStorageGet(ANN_POPUP_KEY) !== "0",
    pendingSel: null,
    activeMarkId: null,
    lastAppliedId: null,
    noteEditingId: null
  };

  function makeAnnId() {
    return "ann_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 7);
  }

  function shouldSkipAnnEl(el) {
    if (!el || el.nodeType !== 1) return false;
    if (
      el.classList.contains("cont-cue") ||
      el.classList.contains("cue") ||
      el.classList.contains("figonly-head") ||
      el.classList.contains("refs-head") ||
      el.classList.contains("refs-passthrough-head") ||
      el.classList.contains("empty-note") ||
      el.classList.contains("broken-img-hint") ||
      el.classList.contains("ann-note-chip")
    ) {
      return true;
    }
    if (el.tagName === "BUTTON" && el.closest("figcaption")) return true;
    return false;
  }

  function getMathReadableText(el) {
    var ann = el && el.querySelector ? el.querySelector('annotation[encoding="application/x-tex"]') : null;
    if (ann && ann.textContent) {
      var tex = ann.textContent.trim();
      return el.classList.contains("math-display") ? "$$" + tex + "$$" : "$" + tex + "$";
    }
    var raw = (el && el.textContent ? el.textContent : "").replace(/\s+/g, " ").trim();
    return raw || "[公式]";
  }

  function collectScopeUnits(scopeEl) {
    var units = [];
    var offset = 0;
    function walk(node) {
      if (!node) return;
      if (node.nodeType === 3) {
        var val = node.nodeValue || "";
        if (val.length > 0) {
          units.push({ type: "text", node: node, start: offset, end: offset + val.length });
          offset += val.length;
        }
        return;
      }
      if (node.nodeType !== 1) return;
      if (shouldSkipAnnEl(node)) return;
      if (node.classList.contains("math-inline") || node.classList.contains("math-display")) {
        units.push({ type: "math", el: node, start: offset, end: offset + 1 });
        offset += 1;
        return;
      }
      var children = node.childNodes;
      for (var i = 0; i < children.length; i++) {
        walk(children[i]);
      }
    }
    walk(scopeEl);
    return { units: units, totalLen: offset };
  }

  function buildQuoteFromUnits(units, start, end, maxLen) {
    var limit = maxLen || 260;
    var parts = [];
    for (var i = 0; i < units.length; i++) {
      var u = units[i];
      if (u.end <= start || u.start >= end) continue;
      if (u.type === "math") {
        parts.push(getMathReadableText(u.el));
      } else {
        var s = Math.max(0, start - u.start);
        var e = Math.min(u.end - u.start, end - u.start);
        parts.push((u.node.nodeValue || "").slice(s, e));
      }
    }
    return parts.join("").replace(/\s+/g, " ").trim().slice(0, limit);
  }

  function buildContextFromUnits(units, totalLen, start, end, padChars) {
    var pad = padChars || 45;
    var bStart = Math.max(0, start - pad);
    var aEnd = Math.min(totalLen, end + pad);
    var before = start > bStart ? buildQuoteFromUnits(units, bStart, start, 120) : "";
    var mid = buildQuoteFromUnits(units, start, end, 320);
    var after = aEnd > end ? buildQuoteFromUnits(units, end, aEnd, 120) : "";
    return (bStart > 0 ? "……" : "") + before + "【" + mid + "】" + after + (aEnd < totalLen ? "……" : "");
  }

  function findNearestSectionHeading(scopeEl, startOffset) {
    if (!scopeEl) return "";
    var headings = scopeEl.querySelectorAll("h1, h2, h3, h4");
    var info = collectScopeUnits(scopeEl);
    var found = "";
    for (var i = 0; i < headings.length; i++) {
      var h = headings[i];
      var hOffset = 0;
      for (var j = 0; j < info.units.length; j++) {
        var tgt = info.units[j].node || info.units[j].el;
        if (h.contains(tgt)) {
          hOffset = info.units[j].start;
          break;
        }
      }
      if (hOffset <= startOffset) {
        found = (h.textContent || "").replace(/\s+/g, " ").trim();
      }
    }
    if (found) return found;

    var curPage = parseInt(scopeEl.getAttribute("data-ann-page") || "0", 10);
    var side = scopeEl.getAttribute("data-ann-side") || "cn";
    var allScopes = document.querySelectorAll('[data-ann-scope][data-ann-side="' + side + '"]');
    var lastPrev = "";
    for (var k = 0; k < allScopes.length; k++) {
      var sc = allScopes[k];
      if (sc === scopeEl) break;
      var scPage = parseInt(sc.getAttribute("data-ann-page") || "0", 10);
      if (curPage > 0 && scPage > curPage) break;
      var hs = sc.querySelectorAll("h1, h2, h3, h4");
      if (hs.length) {
        lastPrev = (hs[hs.length - 1].textContent || "").replace(/\s+/g, " ").trim();
      }
    }
    return lastPrev;
  }

  function findMathUnitAncestor(units, node, scopeEl) {
    var cur = node;
    while (cur && cur !== scopeEl) {
      if (cur.nodeType === 1 && (cur.classList.contains("math-inline") || cur.classList.contains("math-display"))) {
        for (var i = 0; i < units.length; i++) {
          if (units[i].type === "math" && units[i].el === cur) return units[i];
        }
      }
      cur = cur.parentNode;
    }
    return null;
  }

  function resolveBoundaryOffset(units, totalLen, scopeEl, container, domOffset, isEnd) {
    var mathUnit = findMathUnitAncestor(units, container, scopeEl);
    if (mathUnit) {
      if (container === mathUnit.el) {
        return domOffset === 0 ? mathUnit.start : mathUnit.end;
      }
      return isEnd ? mathUnit.end : mathUnit.start;
    }
    if (container.nodeType === 3) {
      for (var i = 0; i < units.length; i++) {
        var u = units[i];
        if (u.type === "text" && u.node === container) {
          return u.start + Math.max(0, Math.min(domOffset, u.end - u.start));
        }
      }
      return isEnd ? totalLen : 0;
    }
    if (container.nodeType === 1) {
      if (domOffset < container.childNodes.length) {
        var refNode = container.childNodes[domOffset];
        for (var j = 0; j < units.length; j++) {
          var target = units[j].node || units[j].el;
          if (target === refNode || (refNode.compareDocumentPosition(target) & 20) !== 0) {
            return units[j].start;
          }
        }
        return totalLen;
      }
      for (var k = 0; k < units.length; k++) {
        var tgt = units[k].node || units[k].el;
        if ((container.compareDocumentPosition(tgt) & 4) !== 0 && !container.contains(tgt)) {
          return units[k].start;
        }
      }
      return totalLen;
    }
    return isEnd ? totalLen : 0;
  }

  function rangeToOffsets(scopeEl, range) {
    var info = collectScopeUnits(scopeEl);
    if (!info.units.length) return null;
    var start = resolveBoundaryOffset(info.units, info.totalLen, scopeEl, range.startContainer, range.startOffset, false);
    var end = resolveBoundaryOffset(info.units, info.totalLen, scopeEl, range.endContainer, range.endOffset, true);
    if (start > end) {
      var tmp = start; start = end; end = tmp;
    }
    if (start === end) return null;
    var quote = buildQuoteFromUnits(info.units, start, end);
    if (!quote) return null;
    return { start: start, end: end, quote: quote };
  }

  function getNotedOrderMap() {
    var noted = annState.annotations.filter(function (a) {
      return !!(a.note && a.note.trim());
    }).slice().sort(function (a, b) {
      if (a.page !== b.page) return a.page - b.page;
      if (a.side !== b.side) return a.side === "en" ? -1 : 1;
      if (a.start !== b.start) return a.start - b.start;
      return (a.createdAt || 0) - (b.createdAt || 0);
    });
    var map = {};
    for (var i = 0; i < noted.length; i++) {
      map[noted[i].id] = i + 1;
    }
    return map;
  }

  function unwrapScopeMarks(scopeEl) {
    var chips = scopeEl.querySelectorAll("sup.ann-note-chip");
    for (var c = 0; c < chips.length; c++) {
      if (chips[c].parentNode) chips[c].parentNode.removeChild(chips[c]);
    }
    var marks = scopeEl.querySelectorAll("mark.pts-ann");
    for (var i = 0; i < marks.length; i++) {
      var mk = marks[i];
      var parent = mk.parentNode;
      if (!parent) continue;
      while (mk.firstChild) {
        parent.insertBefore(mk.firstChild, mk);
      }
      parent.removeChild(mk);
    }
    var mathEls = scopeEl.querySelectorAll(".math-inline.pts-ann, .math-display.pts-ann");
    for (var j = 0; j < mathEls.length; j++) {
      var mel = mathEls[j];
      mel.classList.remove("pts-ann", "ann-bold", "ann-underline", "ann-has-note", "ann-pulse");
      ANN_COLORS.forEach(function (col) { mel.classList.remove("ann-bg-" + col); });
      mel.removeAttribute("data-ann-id");
      mel.removeAttribute("data-ann-ids");
    }
    scopeEl.normalize();
  }

  function renderScopeAnnotations(scopeEl, noteMap) {
    if (!scopeEl) return;
    var scopeId = scopeEl.getAttribute("data-ann-scope") || "";
    unwrapScopeMarks(scopeEl);
    var list = annState.annotations.filter(function (a) {
      return a.scope === scopeId && a.end > a.start;
    });
    if (!list.length) return;

    var info = collectScopeUnits(scopeEl);
    var totalLen = info.totalLen;
    if (!totalLen) return;

    var ptsMap = { 0: true };
    ptsMap[totalLen] = true;
    list.forEach(function (a) {
      var s = Math.max(0, Math.min(a.start, totalLen));
      var e = Math.max(0, Math.min(a.end, totalLen));
      if (e > s) {
        ptsMap[s] = true;
        ptsMap[e] = true;
      }
    });
    var pts = Object.keys(ptsMap).map(function (k) { return parseInt(k, 10); }).sort(function (x, y) { return x - y; });

    var segments = [];
    for (var idx = 0; idx < pts.length - 1; idx++) {
      var segStart = pts[idx];
      var segEnd = pts[idx + 1];
      if (segEnd <= segStart) continue;
      var active = [];
      for (var m = 0; m < list.length; m++) {
        if (list[m].start < segEnd && list[m].end > segStart) {
          active.push(list[m]);
        }
      }
      if (!active.length) continue;
      var color = "";
      var bold = false;
      var underline = false;
      var hasNote = false;
      var ids = [];
      for (var n = 0; n < active.length; n++) {
        if (active[n].color) color = active[n].color;
        if (active[n].bold) bold = true;
        if (active[n].underline) underline = true;
        if (active[n].note && active[n].note.trim()) hasNote = true;
        ids.push(active[n].id);
      }
      if (!color && !bold && !underline && !hasNote) continue;
      segments.push({
        start: segStart,
        end: segEnd,
        color: color,
        bold: bold,
        underline: underline,
        hasNote: hasNote,
        ids: ids,
        topId: active[active.length - 1].id
      });
    }
    if (!segments.length) return;

    function applyClasses(el, seg) {
      el.classList.add("pts-ann");
      if (seg.color) el.classList.add("ann-bg-" + seg.color);
      if (seg.bold) el.classList.add("ann-bold");
      if (seg.underline) el.classList.add("ann-underline");
      if (seg.hasNote) el.classList.add("ann-has-note");
      el.setAttribute("data-ann-id", seg.topId);
      el.setAttribute("data-ann-ids", seg.ids.join(","));
    }

    for (var uIdx = 0; uIdx < info.units.length; uIdx++) {
      var u = info.units[uIdx];
      var overlapping = segments.filter(function (sg) {
        return sg.start < u.end && sg.end > u.start;
      });
      if (!overlapping.length) continue;

      if (u.type === "math") {
        applyClasses(u.el, overlapping[overlapping.length - 1]);
        continue;
      }

      var rawText = u.node.nodeValue || "";
      var frag = document.createDocumentFragment();
      var cursor = u.start;
      for (var sIdx = 0; sIdx < overlapping.length; sIdx++) {
        var sg = overlapping[sIdx];
        var ovStart = Math.max(u.start, sg.start);
        var ovEnd = Math.min(u.end, sg.end);
        if (ovStart > cursor) {
          frag.appendChild(document.createTextNode(rawText.slice(cursor - u.start, ovStart - u.start)));
        }
        var mk = document.createElement("mark");
        applyClasses(mk, sg);
        mk.appendChild(document.createTextNode(rawText.slice(ovStart - u.start, ovEnd - u.start)));
        frag.appendChild(mk);
        cursor = ovEnd;
      }
      if (cursor < u.end) {
        frag.appendChild(document.createTextNode(rawText.slice(cursor - u.start, u.end - u.start)));
      }
      if (u.node.parentNode) {
        u.node.parentNode.replaceChild(frag, u.node);
      }
    }

    var nMap = noteMap || getNotedOrderMap();
    var allMarks = scopeEl.querySelectorAll(".pts-ann");
    var notedInScope = list.filter(function (a) { return !!nMap[a.id]; }).sort(function (a, b) {
      return a.end - b.end;
    });
    notedInScope.forEach(function (a) {
      var lastEl = null;
      for (var mi = 0; mi < allMarks.length; mi++) {
        var idsAttr = allMarks[mi].getAttribute("data-ann-ids") || "";
        if (idsAttr.split(",").indexOf(a.id) !== -1) {
          lastEl = allMarks[mi];
        }
      }
      if (!lastEl || !lastEl.parentNode) return;
      var chip = document.createElement("sup");
      chip.className = "ann-note-chip";
      chip.setAttribute("data-ann-id", a.id);
      chip.setAttribute("data-note-num", String(nMap[a.id]));
      chip.title = "点击查看/编辑批注 #" + nMap[a.id];
      chip.textContent = "💬" + nMap[a.id];
      if (lastEl.classList.contains("math-display")) {
        lastEl.appendChild(chip);
      } else {
        lastEl.parentNode.insertBefore(chip, lastEl.nextSibling);
      }
    });
  }

  function restoreLogicalSelection(scopeEl, start, end) {
    if (!scopeEl || !window.getSelection) return;
    var info = collectScopeUnits(scopeEl);
    var startPos = null;
    var endPos = null;
    for (var i = 0; i < info.units.length; i++) {
      var u = info.units[i];
      if (!startPos && u.end > start) {
        if (u.type === "math") {
          var mp = u.el.parentNode;
          var mi = Array.prototype.indexOf.call(mp.childNodes, u.el);
          startPos = { node: mp, offset: Math.max(0, mi) };
        } else {
          startPos = { node: u.node, offset: Math.max(0, start - u.start) };
        }
      }
      if (u.end >= end) {
        if (u.type === "math") {
          var ep = u.el.parentNode;
          var ei = Array.prototype.indexOf.call(ep.childNodes, u.el);
          endPos = { node: ep, offset: ei + 1 };
        } else {
          endPos = { node: u.node, offset: Math.min(u.end - u.start, end - u.start) };
        }
        break;
      }
    }
    if (startPos && endPos) {
      try {
        var r = document.createRange();
        r.setStart(startPos.node, startPos.offset);
        r.setEnd(endPos.node, endPos.offset);
        var sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(r);
      } catch (e) {}
    }
  }

  function persistAnnotations() {
    annState.savedAt = Date.now();
    var payload = {
      version: 1,
      savedAt: annState.savedAt,
      annotations: annState.annotations
    };
    safeStorageSet(ANN_STORAGE_KEY, JSON.stringify(payload));
  }

  function saveHtmlString() {
    var payload = {
      version: 1,
      savedAt: annState.savedAt || Date.now(),
      annotations: annState.annotations
    };
    var safeJson = JSON.stringify(payload).replace(/</g, "\\u003c").replace(/>/g, "\\u003e");
    return INITIAL_HTML_SNAPSHOT.replace(
      /(<script\b[^>]*\bid=["']?pts-saved-annotations["']?[^>]*>)[\s\S]*?(<\/script>)/i,
      function (_, p1, p2) { return p1 + safeJson + p2; }
    );
  }

  function downloadTextFile(filename, content, mime) {
    var blob = new Blob([content], { type: mime });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  function renderAllAnnotations() {
    var noteMap = getNotedOrderMap();
    document.querySelectorAll("[data-ann-scope]").forEach(function (el) {
      renderScopeAnnotations(el, noteMap);
    });
    renderAnnotationDrawer();
  }

  var popoverEl = document.getElementById("ann-popover");
  var popNotePreviewEl = document.getElementById("ann-pop-note-preview");
  var noteInputEl = document.getElementById("ann-note-input");
  var noteSaveBtn = document.getElementById("btn-ann-note-save");
  var noteCancelBtn = document.getElementById("btn-ann-note-cancel");
  var noteDelBtn = document.getElementById("btn-ann-note-del");
  var tooltipEl = document.getElementById("ann-tooltip");
  var annCountEl = document.getElementById("ann-count");
  var annListEl = document.getElementById("ann-list");
  var annDrawerToggle = document.getElementById("btn-ann");
  var annDrawerClose = document.getElementById("btn-ann-close");
  var annBackdrop = document.getElementById("ann-backdrop");
  var annAutoPopupChk = document.getElementById("ann-auto-popup");

  if (annAutoPopupChk) {
    annAutoPopupChk.checked = annState.autoPopup;
    annAutoPopupChk.addEventListener("change", function () {
      annState.autoPopup = !!annAutoPopupChk.checked;
      safeStorageSet(ANN_POPUP_KEY, annState.autoPopup ? "1" : "0");
      if (!annState.autoPopup) hidePopover();
    });
  }

  function setAnnDrawerOpen(open) {
    document.body.classList.toggle("ann-open", open);
    if (annDrawerToggle) annDrawerToggle.classList.toggle("active", open);
  }
  if (annDrawerToggle) annDrawerToggle.addEventListener("click", function () {
    setAnnDrawerOpen(!document.body.classList.contains("ann-open"));
  });
  if (annDrawerClose) annDrawerClose.addEventListener("click", function () { setAnnDrawerOpen(false); });
  if (annBackdrop) annBackdrop.addEventListener("click", function () { setAnnDrawerOpen(false); });

  function updatePopoverButtons(ann) {
    if (!popoverEl) return;
    popoverEl.querySelectorAll(".ann-swatch").forEach(function (btn) {
      btn.classList.toggle("active", !!(ann && ann.color === btn.getAttribute("data-ann-color")));
    });
    var bBtn = popoverEl.querySelector('[data-ann-toggle="bold"]');
    var uBtn = popoverEl.querySelector('[data-ann-toggle="underline"]');
    var nBtn = popoverEl.querySelector('[data-ann-action="note"]');
    if (bBtn) bBtn.classList.toggle("active", !!(ann && ann.bold));
    if (uBtn) uBtn.classList.toggle("active", !!(ann && ann.underline));
    var hasNote = !!(ann && ann.note && ann.note.trim());
    if (nBtn) nBtn.classList.toggle("active", hasNote || !!annState.noteEditingId);
    if (popNotePreviewEl) {
      popNotePreviewEl.textContent = hasNote ? ann.note.trim() : "";
      popoverEl.classList.toggle("has-note-preview", hasNote);
    }
  }

  function positionPopover(rect) {
    if (!popoverEl || !rect) return;
    popoverEl.classList.add("open");
    var popW = popoverEl.offsetWidth || 280;
    var popH = popoverEl.offsetHeight || 42;
    var left = rect.left + (rect.width - popW) / 2;
    left = Math.max(8, Math.min(left, window.innerWidth - popW - 8));
    var top = rect.top - popH - 10;
    if (top < 96) {
      top = Math.min(window.innerHeight - popH - 8, rect.bottom + 10);
    }
    popoverEl.style.left = Math.round(left) + "px";
    popoverEl.style.top = Math.round(top) + "px";
  }

  function closeNoteEditor() {
    annState.noteEditingId = null;
    if (popoverEl) popoverEl.classList.remove("note-editing");
    var cur = annState.activeMarkId ? findAnnById(annState.activeMarkId) : null;
    updatePopoverButtons(cur);
  }

  function hidePopover() {
    annState.noteEditingId = null;
    if (popoverEl) popoverEl.classList.remove("open", "note-editing", "has-note-preview");
    if (popNotePreviewEl) popNotePreviewEl.textContent = "";
    annState.pendingSel = null;
    annState.activeMarkId = null;
    updatePopoverButtons(null);
  }

  function hideTooltip() {
    if (tooltipEl) tooltipEl.classList.remove("open");
  }

  function findAnnById(id) {
    for (var i = 0; i < annState.annotations.length; i++) {
      if (annState.annotations[i].id === id) return annState.annotations[i];
    }
    return null;
  }

  function openNoteEditor(annId, anchorRect) {
    var ann = findAnnById(annId);
    if (!ann || !popoverEl || !noteInputEl) return;
    hideTooltip();
    annState.pendingSel = null;
    annState.activeMarkId = ann.id;
    annState.noteEditingId = ann.id;
    noteInputEl.value = ann.note || "";
    if (noteDelBtn) {
      noteDelBtn.style.display = ann.note && ann.note.trim() ? "" : "none";
    }
    popoverEl.classList.add("note-editing");
    updatePopoverButtons(ann);

    var rect = anchorRect;
    if (!rect) {
      var scopeEl = document.querySelector('[data-ann-scope="' + ann.scope + '"]');
      var markEl = scopeEl ? scopeEl.querySelector('[data-ann-id="' + ann.id + '"]') : null;
      if (!markEl && scopeEl) {
        var allM = scopeEl.querySelectorAll(".pts-ann");
        for (var i = 0; i < allM.length; i++) {
          var ids = (allM[i].getAttribute("data-ann-ids") || "").split(",");
          if (ids.indexOf(ann.id) !== -1) { markEl = allM[i]; break; }
        }
      }
      if (markEl) rect = markEl.getBoundingClientRect();
    }
    if (rect) positionPopover(rect);
    else popoverEl.classList.add("open");
    setTimeout(function () {
      try {
        noteInputEl.focus();
        var len = noteInputEl.value.length;
        noteInputEl.setSelectionRange(len, len);
      } catch (e) {}
    }, 0);
  }

  function removeAnnById(id) {
    var removed = findAnnById(id);
    if (!removed) return;
    annState.annotations = annState.annotations.filter(function (a) { return a.id !== id; });
    persistAnnotations();
    renderAllAnnotations();
  }

  function clearRangeInScope(scope, start, end) {
    var scopeEl = document.querySelector('[data-ann-scope="' + scope + '"]');
    var unitsInfo = scopeEl ? collectScopeUnits(scopeEl) : null;
    var nextList = [];
    var changed = false;
    annState.annotations.forEach(function (a) {
      if (a.scope !== scope || a.end <= start || a.start >= end) {
        nextList.push(a);
        return;
      }
      changed = true;
      if (a.start < start) {
        var leftCopy = Object.assign({}, a, {
          end: start,
          quote: unitsInfo ? buildQuoteFromUnits(unitsInfo.units, a.start, start) : a.quote,
          context: unitsInfo ? buildContextFromUnits(unitsInfo.units, unitsInfo.totalLen, a.start, start) : (a.context || "")
        });
        nextList.push(leftCopy);
      }
      if (a.end > end) {
        var rightCopy = Object.assign({}, a, {
          id: makeAnnId(),
          start: end,
          quote: unitsInfo ? buildQuoteFromUnits(unitsInfo.units, end, a.end) : a.quote,
          context: unitsInfo ? buildContextFromUnits(unitsInfo.units, unitsInfo.totalLen, end, a.end) : (a.context || "")
        });
        nextList.push(rightCopy);
      }
    });
    if (changed) {
      annState.annotations = nextList;
      persistAnnotations();
      renderAllAnnotations();
    }
  }

  function applyAnnotationRange(opts, interactive) {
    var scopeId = opts.scope;
    var scopeEl = document.querySelector('[data-ann-scope="' + scopeId + '"]');
    if (!scopeEl) return null;
    var info = collectScopeUnits(scopeEl);
    var start = Math.max(0, Math.min(opts.start || 0, info.totalLen));
    var end = Math.max(0, Math.min(opts.end || 0, info.totalLen));
    if (end <= start) return null;

    var color = ANN_COLORS.indexOf(opts.color || "") !== -1 ? opts.color : "";
    var bold = !!opts.bold;
    var underline = !!opts.underline;
    var note = typeof opts.note === "string" ? opts.note.trim() : "";
    if (!color && !bold && !underline && !note) return null;

    var pageVal = parseInt(scopeEl.getAttribute("data-ann-page") || "0", 10);
    var sideVal = scopeEl.getAttribute("data-ann-side") || "cn";
    var quote = (opts.quote || "").trim() || buildQuoteFromUnits(info.units, start, end);
    var context = (opts.context || "").trim() || buildContextFromUnits(info.units, info.totalLen, start, end);
    var section = (opts.section || "").trim() || findNearestSectionHeading(scopeEl, start);
    var now = Date.now();
    var item = {
      id: makeAnnId(),
      scope: scopeId,
      page: isNaN(pageVal) ? 0 : pageVal,
      side: sideVal,
      start: start,
      end: end,
      color: color,
      bold: bold,
      underline: underline,
      note: note,
      section: section,
      context: context,
      quote: quote,
      createdAt: now,
      updatedAt: now
    };
    annState.annotations.push(item);
    annState.lastAppliedId = item.id;
    persistAnnotations();
    renderAllAnnotations();
    if (interactive) restoreLogicalSelection(scopeEl, start, end);
    return item;
  }

  function setAnnotationNote(id, noteText) {
    var ann = findAnnById(id);
    if (!ann) return null;
    var clean = typeof noteText === "string" ? noteText.trim() : "";
    ann.note = clean;
    ann.updatedAt = Date.now();
    if (!ann.color && !ann.bold && !ann.underline && !ann.note) {
      removeAnnById(ann.id);
      return null;
    }
    persistAnnotations();
    renderAllAnnotations();
    return ann;
  }

  function saveNoteFromEditor() {
    if (!annState.noteEditingId || !noteInputEl) return;
    var id = annState.noteEditingId;
    var res = setAnnotationNote(id, noteInputEl.value);
    if (!res) {
      hidePopover();
      return;
    }
    closeNoteEditor();
    hidePopover();
  }

  if (noteSaveBtn) {
    noteSaveBtn.addEventListener("click", function () { saveNoteFromEditor(); });
  }
  if (noteCancelBtn) {
    noteCancelBtn.addEventListener("click", function () {
      var cur = annState.noteEditingId ? findAnnById(annState.noteEditingId) : null;
      if (cur && !cur.color && !cur.bold && !cur.underline && !(cur.note && cur.note.trim())) {
        removeAnnById(cur.id);
        hidePopover();
      } else {
        closeNoteEditor();
      }
    });
  }
  if (noteDelBtn) {
    noteDelBtn.addEventListener("click", function () {
      if (!annState.noteEditingId) return;
      var res = setAnnotationNote(annState.noteEditingId, "");
      if (!res) hidePopover();
      else closeNoteEditor();
    });
  }
  if (noteInputEl) {
    noteInputEl.addEventListener("keydown", function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        saveNoteFromEditor();
      } else if (e.key === "Escape") {
        e.preventDefault();
        if (noteCancelBtn) noteCancelBtn.click();
      }
    });
  }

  function handlePopoverAction(kind, val) {
    if (kind === "note") {
      if (annState.activeMarkId) {
        if (annState.noteEditingId === annState.activeMarkId) {
          closeNoteEditor();
        } else {
          openNoteEditor(annState.activeMarkId, popoverEl.getBoundingClientRect());
        }
        return;
      }
      var selForNote = annState.pendingSel;
      if (!selForNote) return;
      var rectNote = null;
      try {
        var sNow = window.getSelection ? window.getSelection() : null;
        if (sNow && sNow.rangeCount) rectNote = sNow.getRangeAt(0).getBoundingClientRect();
      } catch (e) {}
      var lastNoteTarget = annState.lastAppliedId ? findAnnById(annState.lastAppliedId) : null;
      if (lastNoteTarget && lastNoteTarget.scope === selForNote.scope && lastNoteTarget.start === selForNote.start && lastNoteTarget.end === selForNote.end) {
        openNoteEditor(lastNoteTarget.id, rectNote);
        return;
      }
      var createdForNote = applyAnnotationRange({
        scope: selForNote.scope,
        start: selForNote.start,
        end: selForNote.end,
        quote: selForNote.quote,
        color: "yellow",
        bold: false,
        underline: false
      }, false);
      if (createdForNote) {
        openNoteEditor(createdForNote.id, rectNote);
      }
      return;
    }

    if (annState.activeMarkId) {
      var cur = findAnnById(annState.activeMarkId);
      if (!cur) { hidePopover(); return; }
      if (kind === "clear") {
        removeAnnById(cur.id);
        hidePopover();
        return;
      }
      if (kind === "color") {
        cur.color = cur.color === val ? "" : val;
      } else if (kind === "toggle" && val === "bold") {
        cur.bold = !cur.bold;
      } else if (kind === "toggle" && val === "underline") {
        cur.underline = !cur.underline;
      }
      cur.updatedAt = Date.now();
      if (!cur.color && !cur.bold && !cur.underline && !(cur.note && cur.note.trim())) {
        removeAnnById(cur.id);
        hidePopover();
        return;
      }
      persistAnnotations();
      renderAllAnnotations();
      updatePopoverButtons(cur);
      return;
    }

    var selInfo = annState.pendingSel;
    if (!selInfo) return;
    if (kind === "clear") {
      clearRangeInScope(selInfo.scope, selInfo.start, selInfo.end);
      annState.lastAppliedId = null;
      var scClear = document.querySelector('[data-ann-scope="' + selInfo.scope + '"]');
      if (scClear) restoreLogicalSelection(scClear, selInfo.start, selInfo.end);
      updatePopoverButtons(null);
      return;
    }

    // 若同一选区刚刚创建过标注，连续点击颜色 / B / U 时就地更新样式
    var last = annState.lastAppliedId ? findAnnById(annState.lastAppliedId) : null;
    if (last && last.scope === selInfo.scope && last.start === selInfo.start && last.end === selInfo.end) {
      if (kind === "color") last.color = last.color === val ? "" : val;
      else if (kind === "toggle" && val === "bold") last.bold = !last.bold;
      else if (kind === "toggle" && val === "underline") last.underline = !last.underline;
      last.updatedAt = Date.now();
      if (!last.color && !last.bold && !last.underline && !(last.note && last.note.trim())) {
        removeAnnById(last.id);
        annState.lastAppliedId = null;
        updatePopoverButtons(null);
      } else {
        persistAnnotations();
        renderAllAnnotations();
        var scUpd = document.querySelector('[data-ann-scope="' + last.scope + '"]');
        if (scUpd) restoreLogicalSelection(scUpd, last.start, last.end);
        updatePopoverButtons(last);
      }
      return;
    }

    var created = applyAnnotationRange({
      scope: selInfo.scope,
      start: selInfo.start,
      end: selInfo.end,
      quote: selInfo.quote,
      color: kind === "color" ? val : "",
      bold: kind === "toggle" && val === "bold",
      underline: kind === "toggle" && val === "underline"
    }, true);
    updatePopoverButtons(created);
  }

  if (popoverEl) {
    popoverEl.addEventListener("mousedown", function (e) {
      if (e.target && e.target.closest && e.target.closest(".ann-note-editor, textarea, input")) return;
      e.preventDefault();
    });
    popoverEl.addEventListener("click", function (e) {
      var btn = e.target.closest("button");
      if (!btn) return;
      var col = btn.getAttribute("data-ann-color");
      var tog = btn.getAttribute("data-ann-toggle");
      var act = btn.getAttribute("data-ann-action");
      if (col) handlePopoverAction("color", col);
      else if (tog) handlePopoverAction("toggle", tog);
      else if (act === "note" || act === "clear") handlePopoverAction(act, "");
    });
  }

  function inspectSelectionForPopover() {
    if (!annState.autoPopup || !window.getSelection) return;
    if (popoverEl && document.activeElement && popoverEl.contains(document.activeElement)) return;
    var sel = window.getSelection();
    if (!sel || sel.rangeCount === 0 || sel.isCollapsed) return;
    var range = sel.getRangeAt(0);
    var anc = range.commonAncestorContainer;
    var ancEl = anc.nodeType === 1 ? anc : anc.parentNode;
    var scopeEl = ancEl && ancEl.closest ? ancEl.closest("[data-ann-scope]") : null;
    if (!scopeEl) return;

    var startEl = range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentNode;
    var endEl = range.endContainer.nodeType === 1 ? range.endContainer : range.endContainer.parentNode;
    if (!startEl || !endEl || startEl.closest("[data-ann-scope]") !== scopeEl || endEl.closest("[data-ann-scope]") !== scopeEl) {
      return;
    }

    var offsets = rangeToOffsets(scopeEl, range);
    if (!offsets) return;
    var rect = range.getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) return;

    annState.activeMarkId = null;
    annState.noteEditingId = null;
    if (popoverEl) popoverEl.classList.remove("note-editing");
    annState.pendingSel = {
      scope: scopeEl.getAttribute("data-ann-scope"),
      start: offsets.start,
      end: offsets.end,
      quote: offsets.quote
    };
    var existingMatch = annState.annotations.filter(function (a) {
      return a.scope === annState.pendingSel.scope && a.start === offsets.start && a.end === offsets.end;
    });
    var matched = existingMatch.length ? existingMatch[existingMatch.length - 1] : null;
    annState.lastAppliedId = matched ? matched.id : null;
    updatePopoverButtons(matched);
    positionPopover(rect);
  }

  document.addEventListener("mouseup", function (e) {
    if (popoverEl && popoverEl.contains(e.target)) return;
    setTimeout(inspectSelectionForPopover, 10);
  });

  document.addEventListener("keyup", function (e) {
    if (popoverEl && popoverEl.contains(e.target)) return;
    if (e.shiftKey || e.key.indexOf("Arrow") === 0) {
      setTimeout(inspectSelectionForPopover, 10);
    }
  });

  document.addEventListener("mousedown", function (e) {
    if (popoverEl && popoverEl.contains(e.target)) return;
    var mk = e.target.closest ? e.target.closest(".pts-ann, sup.ann-note-chip") : null;
    if (!mk) hidePopover();
  });

  document.addEventListener("click", function (e) {
    if (popoverEl && popoverEl.contains(e.target)) return;
    var chip = e.target.closest ? e.target.closest("sup.ann-note-chip") : null;
    if (chip) {
      var chipId = chip.getAttribute("data-ann-id");
      if (chipId && findAnnById(chipId)) {
        openNoteEditor(chipId, chip.getBoundingClientRect());
      }
      return;
    }
    var sel = window.getSelection ? window.getSelection() : null;
    if (sel && !sel.isCollapsed) return;
    var mk = e.target.closest ? e.target.closest(".pts-ann") : null;
    if (!mk) return;
    var id = mk.getAttribute("data-ann-id");
    var ann = id ? findAnnById(id) : null;
    if (!ann) return;
    annState.pendingSel = null;
    annState.activeMarkId = ann.id;
    annState.noteEditingId = null;
    if (popoverEl) popoverEl.classList.remove("note-editing");
    updatePopoverButtons(ann);
    positionPopover(mk.getBoundingClientRect());
  });

  document.addEventListener("mouseover", function (e) {
    if (!tooltipEl || (popoverEl && popoverEl.classList.contains("open"))) return;
    var target = e.target.closest ? e.target.closest("sup.ann-note-chip, .pts-ann.ann-has-note") : null;
    if (!target) return;
    var ann = null;
    var directId = target.getAttribute("data-ann-id");
    if (target.classList.contains("ann-note-chip")) {
      ann = directId ? findAnnById(directId) : null;
    } else {
      var ids = (target.getAttribute("data-ann-ids") || directId || "").split(",");
      for (var i = ids.length - 1; i >= 0; i--) {
        var cand = findAnnById(ids[i]);
        if (cand && cand.note && cand.note.trim()) { ann = cand; break; }
      }
    }
    if (!ann || !(ann.note && ann.note.trim())) return;
    var noteMap = getNotedOrderMap();
    var num = noteMap[ann.id] || "";
    tooltipEl.innerHTML = "";
    var hd = document.createElement("div");
    hd.className = "ann-tooltip-head";
    hd.textContent = "批注" + (num ? " #" + num : "") + "（点击编辑）";
    var body = document.createElement("div");
    body.textContent = ann.note.trim();
    tooltipEl.appendChild(hd);
    tooltipEl.appendChild(body);
    tooltipEl.classList.add("open");
    var r = target.getBoundingClientRect();
    var tw = tooltipEl.offsetWidth || 260;
    var th = tooltipEl.offsetHeight || 60;
    var lx = Math.max(8, Math.min(r.left, window.innerWidth - tw - 8));
    var ty = r.top - th - 8;
    if (ty < 80) ty = Math.min(window.innerHeight - th - 8, r.bottom + 8);
    tooltipEl.style.left = Math.round(lx) + "px";
    tooltipEl.style.top = Math.round(ty) + "px";
  });

  document.addEventListener("mouseout", function (e) {
    var fromEl = e.target.closest ? e.target.closest("sup.ann-note-chip, .pts-ann.ann-has-note") : null;
    if (!fromEl) return;
    var rel = e.relatedTarget;
    if (rel && fromEl.contains(rel)) return;
    hideTooltip();
  });

  function jumpToAnnotation(ann, openEdit) {
    if (!ann) return;
    if (ann.page > 0) {
      setActivePage(ann.page, false);
    }
    if (ann.side === "en") {
      if (state.view === "cn") applyView("both");
      var card = document.getElementById("page-" + ann.page);
      if (card) updateSpreadLeft(card, "text");
    } else if (ann.side === "cn" && state.view === "en") {
      applyView("both");
    }

    var scopeEl = document.querySelector('[data-ann-scope="' + ann.scope + '"]');
    var targetEl = scopeEl ? scopeEl.querySelector('[data-ann-id="' + ann.id + '"]') : null;
    if (!targetEl && scopeEl) {
      var allM = scopeEl.querySelectorAll(".pts-ann");
      for (var i = 0; i < allM.length; i++) {
        if ((allM[i].getAttribute("data-ann-ids") || "").split(",").indexOf(ann.id) !== -1) {
          targetEl = allM[i];
          break;
        }
      }
    }
    if (!targetEl) targetEl = scopeEl;
    if (targetEl) {
      targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
      if (targetEl.classList.contains("pts-ann")) {
        targetEl.classList.remove("ann-pulse");
        void targetEl.offsetWidth;
        targetEl.classList.add("ann-pulse");
        setTimeout(function () { targetEl.classList.remove("ann-pulse"); }, 1400);
      }
      if (openEdit) {
        setTimeout(function () { openNoteEditor(ann.id); }, 180);
      }
    }
    if (window.innerWidth < 1100) setAnnDrawerOpen(false);
  }

  function renderAnnotationDrawer() {
    if (annCountEl) annCountEl.textContent = String(annState.annotations.length);
    if (!annListEl) return;

    var noteMap = getNotedOrderMap();
    var filtered = annState.annotations.filter(function (a) {
      if (annState.filter === "all") return true;
      if (annState.filter === "noted") return !!(a.note && a.note.trim());
      if (annState.filter === "style") return !a.color && (a.bold || a.underline);
      return a.color === annState.filter;
    }).slice().sort(function (a, b) {
      if (a.page !== b.page) return a.page - b.page;
      if (a.side !== b.side) return a.side === "en" ? -1 : 1;
      return a.start - b.start;
    });

    annListEl.innerHTML = "";
    if (!filtered.length) {
      var empty = document.createElement("p");
      empty.className = "empty-note";
      empty.textContent = annState.annotations.length ? "当前筛选条件下暂无标注。" : "暂无标注，在正文中划词即可高亮或插入批注。";
      annListEl.appendChild(empty);
      return;
    }

    filtered.forEach(function (a) {
      var card = document.createElement("div");
      card.className = "ann-item";

      var meta = document.createElement("div");
      meta.className = "ann-item-meta";

      var badges = document.createElement("span");
      badges.className = "ann-item-badges";
      if (a.color) {
        var dot = document.createElement("span");
        dot.className = "ann-dot ann-dot-" + a.color;
        badges.appendChild(dot);
      }
      if (a.bold) {
        var bTag = document.createElement("span");
        bTag.className = "ann-style-tag";
        bTag.textContent = "B";
        badges.appendChild(bTag);
      }
      if (a.underline) {
        var uTag = document.createElement("span");
        uTag.className = "ann-style-tag";
        uTag.textContent = "U";
        badges.appendChild(uTag);
      }
      if (noteMap[a.id]) {
        var nTag = document.createElement("span");
        nTag.className = "ann-note-badge";
        nTag.textContent = "💬#" + noteMap[a.id];
        badges.appendChild(nTag);
      }
      var loc = document.createElement("span");
      loc.textContent = (a.page > 0 ? "第 " + a.page + " 页" : "前置说明") + " · " + (a.side === "en" ? "英" : "中");
      badges.appendChild(loc);

      var actions = document.createElement("span");
      actions.className = "ann-item-actions";

      var editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "ann-item-edit";
      editBtn.textContent = a.note && a.note.trim() ? "编辑" : "批注";
      editBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        jumpToAnnotation(a, true);
      });

      var delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "ann-item-del";
      delBtn.title = "删除此标注";
      delBtn.textContent = "×";
      delBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        removeAnnById(a.id);
      });

      actions.appendChild(editBtn);
      actions.appendChild(delBtn);
      meta.appendChild(badges);
      meta.appendChild(actions);

      var quoteEl = document.createElement("div");
      quoteEl.className = "ann-item-quote";
      quoteEl.textContent = a.quote || "[选区]";

      card.appendChild(meta);
      card.appendChild(quoteEl);
      if (a.note && a.note.trim()) {
        var noteEl = document.createElement("div");
        noteEl.className = "ann-item-note";
        noteEl.textContent = a.note.trim();
        card.appendChild(noteEl);
      }
      card.addEventListener("click", function () { jumpToAnnotation(a, false); });
      annListEl.appendChild(card);
    });
  }

  function buildAiRevisionMarkdown() {
    var COLOR_NAMES = { yellow: "黄色高亮", blue: "蓝色高亮", red: "红色高亮", green: "绿色高亮" };
    var sorted = annState.annotations.slice().sort(function (a, b) {
      if (a.page !== b.page) return a.page - b.page;
      if (a.side !== b.side) return a.side === "en" ? -1 : 1;
      return a.start - b.start;
    });
    var notedCount = sorted.filter(function (a) { return !!(a.note && a.note.trim()); }).length;
    var lines = [
      "# AI 修改批注清单：" + (cfg.title || docStem),
      "",
      "- **底本**：" + (cfg.sourcePdf || "未记录"),
      "- **DOI**：" + (cfg.doi || "无"),
      "- **导出时间**：" + new Date().toISOString(),
      "- **标注总数**：" + sorted.length + " 条（含文字批注 " + notedCount + " 条）",
      "",
      "> 请根据以下每条标注的「页码、章节、上下文定位」精确定位原文或中文译文，按「修改批注」执行对应修改：",
      ""
    ];
    if (!sorted.length) {
      lines.push("（当前尚无任何标注或批注。）");
      return lines.join("\n");
    }
    var lastPage = null;
    for (var i = 0; i < sorted.length; i++) {
      var a = sorted[i];
      if (a.page !== lastPage) {
        lastPage = a.page;
        lines.push("## " + (a.page > 0 ? "第 " + a.page + " 页" : "前置说明"), "");
      }
      var styles = [];
      if (a.color && COLOR_NAMES[a.color]) styles.push(COLOR_NAMES[a.color]);
      if (a.bold) styles.push("加粗");
      if (a.underline) styles.push("下划线");
      var styleText = styles.length ? styles.join("+") : "仅文字批注";
      var sideLabel = a.side === "en" ? "英文栏" : "中文栏";
      var secText = a.section ? " · 章节：" + a.section : "";
      lines.push("### 标注 #" + (i + 1) + "（" + (a.page > 0 ? "第 " + a.page + " 页" : "前置说明") + " · " + sideLabel + " · " + styleText + secText + "）");
      lines.push("- **选中文字**：" + (a.quote || "[选区]"));
      if (a.context) lines.push("- **上下文定位**：" + a.context);
      lines.push("- **修改批注**：" + (a.note && a.note.trim() ? a.note.trim() : "（仅高亮/样式标记，无文字批注）"));
      lines.push("");
    }
    return lines.join("\n");
  }

  var filterBar = document.getElementById("ann-filters");
  if (filterBar) {
    filterBar.addEventListener("click", function (e) {
      var btn = e.target.closest("[data-ann-filter]");
      if (!btn) return;
      annState.filter = btn.getAttribute("data-ann-filter") || "all";
      filterBar.querySelectorAll("[data-ann-filter]").forEach(function (b) {
        b.classList.toggle("active", b === btn);
      });
      renderAnnotationDrawer();
    });
  }

  var saveHtmlBtn = document.getElementById("btn-ann-save-html");
  if (saveHtmlBtn) {
    saveHtmlBtn.addEventListener("click", function () {
      downloadTextFile(docStem + "_已标注.html", saveHtmlString(), "text/html;charset=utf-8");
    });
  }

  var copyAiBtn = document.getElementById("btn-ann-copy-ai");
  if (copyAiBtn) {
    copyAiBtn.addEventListener("click", function () {
      var md = buildAiRevisionMarkdown();
      function flashCopied() {
        var orig = copyAiBtn.textContent;
        copyAiBtn.textContent = "已复制 ✓";
        setTimeout(function () { copyAiBtn.textContent = orig; }, 1800);
      }
      function fallbackCopy() {
        var ta = document.createElement("textarea");
        ta.value = md;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand("copy"); } catch (e) {}
        document.body.removeChild(ta);
        flashCopied();
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(md).then(flashCopied).catch(fallbackCopy);
      } else {
        fallbackCopy();
      }
    });
  }

  var exportMdBtn = document.getElementById("btn-ann-export-md");
  if (exportMdBtn) {
    exportMdBtn.addEventListener("click", function () {
      downloadTextFile(docStem + "_AI修改批注.md", buildAiRevisionMarkdown(), "text/markdown;charset=utf-8");
    });
  }

  var exportJsonBtn = document.getElementById("btn-ann-export");
  if (exportJsonBtn) {
    exportJsonBtn.addEventListener("click", function () {
      var payload = {
        version: 1,
        docId: docId,
        title: cfg.title || "",
        doi: cfg.doi || "",
        sourcePdf: cfg.sourcePdf || "",
        savedAt: annState.savedAt || Date.now(),
        annotations: annState.annotations
      };
      downloadTextFile(docStem + "_annotations.json", JSON.stringify(payload, null, 2), "application/json;charset=utf-8");
    });
  }

  var importJsonBtn = document.getElementById("btn-ann-import");
  var importFileInput = document.getElementById("ann-import-file");
  if (importJsonBtn && importFileInput) {
    importJsonBtn.addEventListener("click", function () { importFileInput.click(); });
    importFileInput.addEventListener("change", function () {
      var f = importFileInput.files && importFileInput.files[0];
      if (!f) return;
      var reader = new FileReader();
      reader.onload = function () {
        try {
          var parsed = JSON.parse(String(reader.result || "{}"));
          var list = Array.isArray(parsed) ? parsed : (Array.isArray(parsed.annotations) ? parsed.annotations : null);
          if (!list) throw new Error("invalid");
          annState.annotations = list.filter(function (a) {
            return a && typeof a.scope === "string" && typeof a.start === "number" && typeof a.end === "number";
          }).map(function (a) {
            return Object.assign({}, a, {
              note: typeof a.note === "string" ? a.note : "",
              section: typeof a.section === "string" ? a.section : "",
              context: typeof a.context === "string" ? a.context : ""
            });
          });
          persistAnnotations();
          renderAllAnnotations();
        } catch (err) {
          window.alert("导入失败：JSON 格式无效。");
        }
        importFileInput.value = "";
      };
      reader.readAsText(f, "utf-8");
    });
  }

  var clearAllBtn = document.getElementById("btn-ann-clear-all");
  if (clearAllBtn) {
    clearAllBtn.addEventListener("click", function () {
      if (!annState.annotations.length) return;
      if (!window.confirm("确定清空全部 " + annState.annotations.length + " 条标注吗？")) return;
      annState.annotations = [];
      persistAnnotations();
      renderAllAnnotations();
      hidePopover();
    });
  }

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      if (annState.noteEditingId && noteInputEl && document.activeElement === noteInputEl) return;
      hidePopover();
      hideTooltip();
      if (document.body.classList.contains("ann-open")) setAnnDrawerOpen(false);
    }
  });

  // 启动水合：比较内嵌 #pts-saved-annotations 与 localStorage 的 savedAt，取最新
  (function hydrateAnnotations() {
    var embObj = { savedAt: 0, annotations: [] };
    try {
      var embEl = document.getElementById("pts-saved-annotations");
      if (embEl) {
        var p = JSON.parse(embEl.textContent || "{}");
        if (Array.isArray(p.annotations)) {
          embObj.savedAt = typeof p.savedAt === "number" ? p.savedAt : 0;
          embObj.annotations = p.annotations;
        }
      }
    } catch (e) {}

    var locObj = { savedAt: 0, annotations: [] };
    try {
      var rawLoc = safeStorageGet(ANN_STORAGE_KEY);
      if (rawLoc) {
        var pl = JSON.parse(rawLoc);
        if (Array.isArray(pl.annotations)) {
          locObj.savedAt = typeof pl.savedAt === "number" ? pl.savedAt : 0;
          locObj.annotations = pl.annotations;
        }
      }
    } catch (e) {}

    if (locObj.savedAt > embObj.savedAt) {
      annState.savedAt = locObj.savedAt;
      annState.annotations = locObj.annotations;
    } else if (embObj.annotations.length > 0 || embObj.savedAt > 0) {
      annState.savedAt = embObj.savedAt;
      annState.annotations = embObj.annotations;
      safeStorageSet(ANN_STORAGE_KEY, JSON.stringify({
        version: 1,
        savedAt: annState.savedAt,
        annotations: annState.annotations
      }));
    }
    annState.annotations = annState.annotations.map(function (a) {
      return Object.assign({}, a, {
        note: typeof a.note === "string" ? a.note : "",
        section: typeof a.section === "string" ? a.section : "",
        context: typeof a.context === "string" ? a.context : ""
      });
    });
    renderAllAnnotations();
  })();

  window.__ptsAnn = {
    getAll: function () {
      return annState.annotations.map(function (a) { return Object.assign({}, a); });
    },
    applyRange: function (opts) {
      return applyAnnotationRange(opts || {}, false);
    },
    setNote: setAnnotationNote,
    exportAiMarkdown: buildAiRevisionMarkdown,
    saveHtmlString: saveHtmlString,
    clearAll: function () {
      annState.annotations = [];
      persistAnnotations();
      renderAllAnnotations();
      hidePopover();
    }
  };
})();
"""


# ---------------------------------------------------------------------------
# 核心公开接口：build_html
# ---------------------------------------------------------------------------


def build_html(
    merged_md: str,
    out_path: Path,
    *,
    title: str,
    doi: str = "",
    source_pdf: str = "",
    pages_img_dir: Path | None = None,
    structure_path: Path | None = None,
    raw_pages_dir: Path | None = None,
    mode: str = "bilingual",
    embed: bool = False,
    theme: str = "light",
) -> dict:
    """将合并后的双语/中文 Markdown 渲染为分页对照 HTML 并返回校验统计字典。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_dir = out_path.resolve().parent

    pages_img_dir_p = Path(pages_img_dir) if pages_img_dir is not None else None
    structure_path_p = Path(structure_path) if structure_path is not None else None
    raw_pages_dir_p = Path(raw_pages_dir) if raw_pages_dir is not None else None

    norm_mode = mode if mode in VALID_MODES else "bilingual"
    norm_theme = theme if theme in VALID_THEMES else "light"

    # 归一化换行与 BOM，并先行剥离只读跨页上下文提示注释
    text = (merged_md or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    text = CTX_COMMENT_RE.sub("", text)

    expected_from_struct, struct_en_words, struct_refs_only = _load_structure_info(
        structure_path_p
    )

    page_matches = list(PAGE_MARKER_RE.finditer(text))
    paged = len(page_matches) > 0

    broken_links: list[str] = []
    missing_page_images: list[int] = []

    s_open, s_close, ih_open, ih_close = _pick_sentinels(text)
    renderer = _MarkdownRenderer(
        out_dir=out_dir,
        embed=embed,
        broken_links=broken_links,
        s_open=s_open,
        s_close=s_close,
        ih_open=ih_open,
        ih_close=ih_close,
    )

    preamble_html = ""
    records: list[dict] = []  # 统一记录各页或各逻辑节数据
    marker_totals: list[int] = []

    if paged:
        preamble_raw = text[: page_matches[0].start()]
        preamble_clean = _strip_leading_title_preamble(preamble_raw, title)
        if preamble_clean:
            preamble_html, _ = renderer.render(
                preamble_clean, page_label="pre", collect_toc=False
            )

        # 按出现顺序切分并去重合并（避免重复页号造成重复 DOM ID）
        by_page: dict[int, list[str]] = {}
        page_order: list[int] = []
        for idx, m in enumerate(page_matches):
            pno = int(m.group(1))
            if m.group(2):
                marker_totals.append(int(m.group(2)))
            end_pos = page_matches[idx + 1].start() if idx + 1 < len(page_matches) else len(text)
            chunk_slice = text[m.end() : end_pos]
            if pno not in by_page:
                by_page[pno] = []
                page_order.append(pno)
            by_page[pno].append(chunk_slice)

        for pno in page_order:
            combined_slice = "\n\n".join(by_page[pno])
            (
                cleaned_md,
                hint_refs_only,
                hint_figure_only,
                has_prev,
                prev_note,
                has_next,
                next_note,
            ) = _extract_page_markers_and_clean(combined_slice)

            prelim_cn_chars = _count_cn_visible_chars(cleaned_md)
            is_refs_only = hint_refs_only or (
                pno in struct_refs_only and prelim_cn_chars < 15
            )

            en_md, cn_md, en_is_raw, has_quotes = _split_tracks(
                cleaned_md,
                is_refs_only=is_refs_only,
                is_figure_only=hint_figure_only,
                page_num=pno,
                raw_pages_dir=raw_pages_dir_p,
            )

            records.append(
                {
                    "page": pno,
                    "label": f"第 {pno} 页",
                    "en_md": en_md,
                    "cn_md": cn_md,
                    "en_is_raw": en_is_raw,
                    "has_quotes": has_quotes,
                    "has_prev": has_prev,
                    "prev_note": prev_note,
                    "has_next": has_next,
                    "next_note": next_note,
                    "is_refs_only": is_refs_only,
                    "is_figure_only": hint_figure_only,
                }
            )
    else:
        sections = _split_unpaged_sections(text)
        if not sections and text.strip():
            sections = [("正文", _strip_comments_outside_fences(text).strip())]
        for idx, (sec_title, sec_md) in enumerate(sections, start=1):
            (
                cleaned_md,
                hint_refs_only,
                hint_figure_only,
                has_prev,
                prev_note,
                has_next,
                next_note,
            ) = _extract_page_markers_and_clean(sec_md)
            en_md, cn_md, en_is_raw, has_quotes = _split_tracks(
                cleaned_md,
                is_refs_only=hint_refs_only,
                is_figure_only=hint_figure_only,
                page_num=None,
                raw_pages_dir=raw_pages_dir_p,
            )
            records.append(
                {
                    "page": idx,
                    "label": f"第 {idx} 节 · {sec_title}",
                    "en_md": en_md,
                    "cn_md": cn_md,
                    "en_is_raw": en_is_raw,
                    "has_quotes": has_quotes,
                    "has_prev": has_prev,
                    "prev_note": prev_note,
                    "has_next": has_next,
                    "next_note": next_note,
                    "is_refs_only": hint_refs_only,
                    "is_figure_only": hint_figure_only,
                }
            )

    expected_pages: int | None = expected_from_struct
    if expected_pages is None and marker_totals:
        expected_pages = max(marker_totals)

    page_numbers = [r["page"] for r in records] if paged else []
    if expected_pages is not None:
        p_set = set(page_numbers)
        missing_pages = [p for p in range(1, expected_pages + 1) if p not in p_set]
    else:
        missing_pages = []

    # 逐页/逐节渲染左右轨、解析整页图像并汇总统计
    total_display = (
        expected_pages
        if expected_pages is not None
        else (len(records) if records else 0)
    )
    page_stats: list[dict] = []
    cards_html: list[str] = []
    select_options: list[str] = []
    has_any_page_img = False

    for rec in records:
        pno = rec["page"]

        # 1. 解析整页图像（仅 paged=True 且传入 pages_img_dir 时）
        page_img_src = ""
        has_page_img = False
        img_missing_for_page = False
        if paged and pages_img_dir_p is not None:
            cand_img: Path | None = None
            for fname in (f"page{pno:02d}.png", f"page{pno}.png"):
                c = pages_img_dir_p / fname
                if c.is_file():
                    cand_img = c
                    break
            if cand_img is not None:
                has_page_img = True
                has_any_page_img = True
                if embed:
                    page_img_src = _encode_data_uri(cand_img)
                else:
                    _, page_img_src = _rel_posix_or_uri(cand_img, out_dir)
            else:
                img_missing_for_page = True
                missing_page_images.append(pno)
                expected_img = pages_img_dir_p / f"page{pno:02d}.png"
                disp_rel, _ = _rel_posix_or_uri(expected_img, out_dir)
                if disp_rel not in broken_links:
                    broken_links.append(disp_rel)

        # 2. 渲染左轨英文 HTML（zh 模式不渲染英文引用轨）
        if norm_mode == "zh":
            en_html = ""
        elif rec["is_figure_only"] and not rec["has_quotes"]:
            en_html = '<p class="empty-note">(纯插图页，无正文文本)</p>'
        elif rec["en_md"]:
            if rec["en_is_raw"]:
                en_html = f'<div class="raw-page-text">{html.escape(rec["en_md"], quote=False)}</div>'
            else:
                en_html, _ = renderer.render(
                    rec["en_md"], page_label=f"en-{pno}", collect_toc=False
                )
        else:
            en_html = '<p class="empty-note">（本页无独立英文段落文本，可切换「原页图」查看）</p>'

        # 3. 渲染右轨中文（或纯参考文献透传）HTML，并同步收集目录与 <figure> 计数
        toc_before = len(renderer.toc_items)
        if rec["cn_md"]:
            cn_body_html, fig_count = renderer.render(
                rec["cn_md"], page_label=pno, collect_toc=True
            )
        else:
            cn_body_html = '<p class="empty-note">（本页无对应中文段落）</p>'
            fig_count = 0

        first_heading_on_page = ""
        if len(renderer.toc_items) > toc_before:
            first_heading_on_page = renderer.toc_items[toc_before]["text"]

        # 4. 计算统计指标
        en_words = (
            struct_en_words[pno]
            if (paged and pno in struct_en_words)
            else _count_en_words(rec["en_md"])
        )
        cn_chars = _count_cn_visible_chars(rec["cn_md"])

        page_stats.append(
            {
                "page": pno,
                "en_words": en_words,
                "cn_chars": cn_chars,
                "figures": fig_count,
                "cont_from_prev": bool(rec["has_prev"]),
                "cont_to_next": bool(rec["has_next"]),
                "is_refs_only": bool(rec["is_refs_only"]),
                "is_figure_only": bool(rec["is_figure_only"]),
            }
        )

        # 5. 组装页卡 DOM
        if paged:
            header_title = f"第 {pno} / {total_display} 页"
            opt_text = f"第 {pno} 页" + (
                f" · {first_heading_on_page[:24]}" if first_heading_on_page else ""
            )
        else:
            header_title = rec["label"]
            opt_text = rec["label"][:32]
        select_options.append(
            f'<option value="{pno}">{html.escape(opt_text)}</option>'
        )

        badges: list[str] = []
        if fig_count > 0:
            badges.append(f'<span class="fig-badge">含 {fig_count} 图</span>')
        if rec["is_refs_only"]:
            badges.append('<span class="refs-badge">参考文献原样保留（英文）</span>')
        if img_missing_for_page:
            badges.append('<span class="warn-badge">缺整页图</span>')

        toggle_btn_html = ""
        if norm_mode == "bilingual" and has_page_img:
            toggle_btn_html = (
                '<button type="button" class="btn btn-toggle-left">切换英文文本</button>'
            )

        left_img_html = (
            f'<div class="left-img-box"><img src="{html.escape(page_img_src, quote=True)}" '
            f'alt="第 {pno} 页原图" class="page-img" loading="lazy" data-lightbox="1" '
            f'data-caption="第 {pno} 页原文PDF渲染图"></div>'
            if has_page_img
            else '<div class="left-img-box"><p class="empty-note">未提供本页原图。</p></div>'
        )
        scope_prefix = f"p{pno}" if paged else f"sec{pno}"
        left_text_html = (
            f'<div class="left-text-box pane-content" data-ann-scope="{scope_prefix}-en" '
            f'data-ann-page="{pno}" data-ann-side="en">{en_html}</div>'
        )

        cue_prev_html = ""
        if rec["has_prev"]:
            note = rec["prev_note"] or "承接上页未完语句"
            cue_prev_html = f'<div class="cue cue-prev">↖ 接上页：{html.escape(note)}</div>'

        cue_next_html = ""
        if rec["has_next"]:
            note = rec["next_note"] or "本句于下页继续"
            cue_next_html = f'<div class="cue cue-next">↘ 续下页：{html.escape(note)}</div>'

        cn_scope_attrs = (
            f'data-ann-scope="{scope_prefix}-cn" data-ann-page="{pno}" data-ann-side="cn"'
        )
        if rec["is_refs_only"]:
            right_inner_html = (
                '<div class="refs-passthrough-head">'
                '<span class="refs-badge">参考文献原样保留（英文）</span>'
                "</div>"
                f'<div class="refs-body pane-content" {cn_scope_attrs}>{cn_body_html}</div>'
            )
        elif rec["is_figure_only"]:
            right_inner_html = (
                '<div class="figonly-head">'
                '<span class="figonly-badge">独立插图页（图注见下页）</span>'
                "</div>"
                f'<div class="pane-content" {cn_scope_attrs}>{cn_body_html}</div>'
            )
        else:
            right_inner_html = f'<div class="pane-content" {cn_scope_attrs}>{cn_body_html}</div>'

        default_card_left = "img" if has_page_img else "text"
        cards_html.append(
            f'<section class="page-spread" id="page-{pno}" data-page="{pno}" '
            f'data-has-img="{"1" if has_page_img else "0"}" data-left="{default_card_left}">\n'
            f'  <header class="spread-header">\n'
            f'    <div class="spread-title-group">\n'
            f'      <span class="page-badge">{html.escape(header_title)}</span>\n'
            f'      <span class="stat-chip">原文 {en_words:,} 词 · 译文 {cn_chars:,} 字</span>\n'
            f'      {"".join(badges)}\n'
            f'    </div>\n'
            f'    <div class="spread-actions">{toggle_btn_html}</div>\n'
            f'  </header>\n'
            f'  <div class="spread-body">\n'
            f'    <div class="pane-left">{left_img_html}{left_text_html}</div>\n'
            f'    <div class="pane-right">{cue_prev_html}{right_inner_html}{cue_next_html}</div>\n'
            f'  </div>\n'
            f'</section>'
        )

    total_en_words = sum(s["en_words"] for s in page_stats)
    total_cn_chars = sum(s["cn_chars"] for s in page_stats)
    rendered_pages = len(records)

    # 顶栏元数据与初始视图决策
    if paged:
        global_stats_text = (
            f"共 {rendered_pages} 页 · 原文 {total_en_words:,} 词 · 译文 {total_cn_chars:,} 字"
        )
    else:
        global_stats_text = (
            f"共 {rendered_pages} 节（未分页） · 原文 {total_en_words:,} 词 · 译文 {total_cn_chars:,} 字"
        )

    doi_pill_html = ""
    if doi:
        doi_clean = doi.strip()
        doi_href = (
            doi_clean
            if re.match(r"^https?://", doi_clean, re.IGNORECASE)
            else f"https://doi.org/{doi_clean}"
        )
        doi_pill_html = (
            f'<a class="meta-pill" href="{html.escape(doi_href, quote=True)}" '
            f'target="_blank" rel="noopener noreferrer" title="DOI">DOI: {html.escape(doi_clean)}</a>'
        )

    source_pill_html = ""
    if source_pdf:
        pdf_name = Path(source_pdf).name
        source_pill_html = (
            f'<span class="meta-pill stats-pill" title="{html.escape(source_pdf, quote=True)}">'
            f"底本: {html.escape(pdf_name)}</span>"
        )

    # 目录条目 HTML
    if renderer.toc_items:
        toc_links_html = "\n".join(
            f'<a class="toc-item toc-lvl-{item["level"]}" href="#{item["id"]}" '
            f'data-target="{item["id"]}" data-page="{item["page"]}">'
            f'<span>{html.escape(item["text"])}</span>'
            f'<span class="toc-page-tag">{"P." if paged else "S."}{item["page"]}</span></a>'
            for item in renderer.toc_items
        )
    else:
        toc_links_html = '<p class="empty-note">未提取到章节标题。</p>'

    degraded_banner_html = ""
    if not paged:
        degraded_banner_html = (
            '<div class="degraded-banner">'
            "提示：当前输入不含分页标记（<code>&lt;!-- page: N --&gt;</code>），"
            "已按文档一级/二级标题自动分段展示。"
            "</div>"
        )
    elif missing_pages:
        missing_str = ", ".join(str(p) for p in missing_pages)
        degraded_banner_html = (
            f'<div class="degraded-banner">'
            f"警告：共预期 {expected_pages} 页，当前译文缺失第 {html.escape(missing_str)} 页。"
            f"</div>"
        )

    preamble_section_html = (
        f'<details class="preamble-card"><summary>文档前置说明 / 元信息</summary>'
        f'<div class="pane-content" data-ann-scope="pre-cn" data-ann-page="0" data-ann-side="cn">{preamble_html}</div></details>'
        if preamble_html
        else ""
    )

    initial_left = "img" if has_any_page_img else "text"
    if norm_mode == "zh":
        initial_view = "both" if has_any_page_img else "cn"
    else:
        initial_view = "both"

    hide_en_view_cls = " hidden-ctrl" if norm_mode == "zh" else ""
    hide_both_view_cls = " hidden-ctrl" if (norm_mode == "zh" and not has_any_page_img) else ""
    hide_left_group_cls = " hidden-ctrl" if norm_mode == "zh" else ""
    disable_img_btn_attr = "" if has_any_page_img else ' disabled title="未提供整页渲染图"'

    doc_id = hashlib.sha1(
        f"{title}|{source_pdf}|{expected_pages}|{(merged_md or '')[:200]}".encode("utf-8")
    ).hexdigest()[:12]
    clean_stem = re.sub(r"_已标注$", "", out_path.stem) or "document"

    config_json = json.dumps(
        {
            "pages": [r["page"] for r in records],
            "mode": norm_mode,
            "hasAnyPageImg": has_any_page_img,
            "initialView": initial_view,
            "initialLeft": initial_left,
            "initialTheme": norm_theme,
            "docId": doc_id,
            "docStem": clean_stem,
            "title": title,
            "doi": doi,
            "sourcePdf": source_pdf,
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")

    theme_options_html = "\n".join(
        f'<option value="{val}"{" selected" if val == norm_theme else ""}>{label}</option>'
        for val, label in (
            ("light", "学术白"),
            ("eyecare", "护眼绿字"),
            ("sepia", "暖纸柔光"),
            ("dark", "深色夜间"),
        )
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="{norm_theme}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{html.escape(title)} — 双语对照阅读器</title>
  <style>{CSS_TEMPLATE}</style>
</head>
<body data-mode="{norm_mode}" data-view="{initial_view}" data-browse="scroll">
  <header class="toolbar">
    <div class="toolbar-row">
      <div class="paper-meta">
        <h1 class="paper-title" title="{html.escape(title, quote=True)}">{html.escape(title)}</h1>
        {doi_pill_html}
        {source_pill_html}
        <span class="meta-pill stats-pill">{html.escape(global_stats_text)}</span>
        <span class="meta-pill offline-katex-pill" title="未能连接 KaTeX CDN，已自动切换本地等宽公式源码框">离线公式源码模式</span>
      </div>
    </div>
    <div class="toolbar-row">
      <div class="toolbar-controls">
        <div class="btn-group" role="group" aria-label="视图模式">
          <button type="button" class="btn{hide_both_view_cls}" data-act-view="both">双页对照</button>
          <button type="button" class="btn" data-act-view="cn">仅中文</button>
          <button type="button" class="btn{hide_en_view_cls}" data-act-view="en">仅英文</button>
        </div>
        <div class="btn-group{hide_left_group_cls}" role="group" aria-label="左侧内容">
          <button type="button" class="btn" data-act-left="img"{disable_img_btn_attr}>原页图</button>
          <button type="button" class="btn" data-act-left="text">英文文本</button>
        </div>
        <div class="btn-group" role="group" aria-label="浏览方式">
          <button type="button" class="btn" data-act-browse="scroll">连续滚动</button>
          <button type="button" class="btn" data-act-browse="flip">单页翻页</button>
        </div>
        <div class="flip-nav">
          <button type="button" class="btn" id="btn-prev-page">‹ 上一页</button>
          <span class="stat-chip" id="flip-counter">1 / {max(1, rendered_pages)}</span>
          <button type="button" class="btn" id="btn-next-page">下一页 ›</button>
        </div>
        <select id="page-select" class="tb-select" aria-label="页面跳转">
          {"".join(select_options)}
        </select>
      </div>
      <div class="toolbar-controls">
        <button type="button" class="btn" id="btn-toc">目录</button>
        <button type="button" class="btn" id="btn-ann">标注 <span class="ann-count-badge" id="ann-count">0</span></button>
        <div class="btn-group" role="group" aria-label="字号调节">
          <button type="button" class="btn" id="btn-font-down">A-</button>
          <button type="button" class="btn" id="btn-font-up">A+</button>
        </div>
        <select id="theme-select" class="tb-select" aria-label="阅读主题">
          {theme_options_html}
        </select>
        <button type="button" class="btn" id="btn-print">打印/PDF</button>
      </div>
    </div>
  </header>

  <div class="toc-backdrop" id="toc-backdrop"></div>
  <aside class="toc-drawer" id="toc-drawer" aria-label="论文目录">
    <div class="toc-header">
      <span>章节目录</span>
      <button type="button" class="btn" id="btn-toc-close">关闭</button>
    </div>
    <nav class="toc-list">
      {toc_links_html}
    </nav>
  </aside>

  <main class="reader-main">
    {degraded_banner_html}
    {preamble_section_html}
    {"".join(cards_html)}
  </main>

  <div class="lightbox" id="lightbox" role="dialog" aria-modal="true" aria-label="图片放大查看">
    <div class="lightbox-bar">
      <button type="button" class="lightbox-btn" id="lb-prev">‹ 上一张</button>
      <button type="button" class="lightbox-btn" id="lb-next">下一张 ›</button>
      <button type="button" class="lightbox-btn" id="lb-zoom">缩放 1:1</button>
      <button type="button" class="lightbox-btn" id="lb-close">关闭 (Esc)</button>
    </div>
    <div class="lightbox-stage">
      <img id="lightbox-img" class="lightbox-img" src="" alt="">
    </div>
    <div id="lightbox-caption" class="lightbox-caption"></div>
  </div>

  <div class="ann-backdrop" id="ann-backdrop"></div>
  <aside class="ann-drawer" id="ann-drawer" aria-label="标注面板">
    <div class="ann-drawer-head">
      <span>阅读标注</span>
      <button type="button" class="btn" id="btn-ann-close">关闭</button>
    </div>
    <div class="ann-drawer-controls">
      <label class="ann-toggle-row">
        <span>划词弹出工具条</span>
        <input type="checkbox" id="ann-auto-popup" checked>
      </label>
      <div class="ann-actions-row">
        <button type="button" class="btn" id="btn-ann-save-html">保存含标注 HTML</button>
        <button type="button" class="btn" id="btn-ann-copy-ai" title="复制结构化批注，直接粘贴给 AI 修改">复制 AI 批注</button>
        <button type="button" class="btn" id="btn-ann-export-md" title="导出结构化 Markdown 修改清单，方便发给 AI">导出 AI 清单 (MD)</button>
        <button type="button" class="btn" id="btn-ann-export">导出 JSON</button>
        <button type="button" class="btn" id="btn-ann-import">导入 JSON</button>
        <input type="file" id="ann-import-file" accept=".json,application/json" style="display:none">
        <button type="button" class="btn" id="btn-ann-clear-all">清空全部</button>
      </div>
      <div class="ann-filter-row" id="ann-filters">
        <button type="button" class="btn active" data-ann-filter="all">全部</button>
        <button type="button" class="btn" data-ann-filter="noted">有批注</button>
        <button type="button" class="btn" data-ann-filter="yellow">黄</button>
        <button type="button" class="btn" data-ann-filter="blue">蓝</button>
        <button type="button" class="btn" data-ann-filter="red">红</button>
        <button type="button" class="btn" data-ann-filter="green">绿</button>
        <button type="button" class="btn" data-ann-filter="style">仅样式</button>
      </div>
    </div>
    <div class="ann-list" id="ann-list"></div>
  </aside>

  <div class="ann-popover" id="ann-popover" role="toolbar" aria-label="划词标注工具条">
    <div class="ann-pop-row">
      <button type="button" class="ann-swatch" data-ann-color="yellow" title="浅黄高亮" aria-label="浅黄高亮"></button>
      <button type="button" class="ann-swatch" data-ann-color="blue" title="浅蓝高亮" aria-label="浅蓝高亮"></button>
      <button type="button" class="ann-swatch" data-ann-color="red" title="浅红高亮" aria-label="浅红高亮"></button>
      <button type="button" class="ann-swatch" data-ann-color="green" title="浅绿高亮" aria-label="浅绿高亮"></button>
      <span class="ann-pop-sep"></span>
      <button type="button" class="ann-pop-btn" data-ann-toggle="bold" title="加粗"><b>B</b></button>
      <button type="button" class="ann-pop-btn" data-ann-toggle="underline" title="下划线"><u>U</u></button>
      <span class="ann-pop-sep"></span>
      <button type="button" class="ann-pop-btn" data-ann-action="note" title="插入或编辑文字批注">💬 批注</button>
      <button type="button" class="ann-pop-btn" data-ann-action="clear" title="清除标注">清除</button>
    </div>
    <div class="ann-pop-note-preview" id="ann-pop-note-preview"></div>
    <div class="ann-note-editor" id="ann-note-editor">
      <textarea id="ann-note-input" class="ann-note-input" rows="3" placeholder="输入文字批注 / 修改意见（Ctrl+Enter 保存，Esc 取消）..."></textarea>
      <div class="ann-note-editor-actions">
        <button type="button" class="btn" id="btn-ann-note-del" style="display:none">删除批注</button>
        <button type="button" class="btn" id="btn-ann-note-cancel">取消</button>
        <button type="button" class="btn active" id="btn-ann-note-save">保存批注</button>
      </div>
    </div>
  </div>
  <div class="ann-tooltip" id="ann-tooltip" role="tooltip"></div>

  <script id="reader-config" type="application/json">{config_json}</script>
  <script id="pts-saved-annotations" type="application/json">{{"version":1,"savedAt":0,"annotations":[]}}</script>
  <script>{JS_TEMPLATE}</script>
</body>
</html>
"""

    out_path.write_text(html_doc, encoding="utf-8")

    if embed:
        size_bytes = out_path.stat().st_size
        if size_bytes > 15 * 1024 * 1024:
            size_mb = size_bytes / (1024 * 1024)
            _safe_print(
                f"注意：--embed 内嵌后 HTML 体积达 {size_mb:.1f} MB（超过 15 MB），"
                f"建议重跑 render_figures.py 时添加 --preview-dpi 120 以控制单文件体积。"
            )

    return {
        "html_file": str(out_path),
        "paged": paged,
        "expected_pages": expected_pages,
        "rendered_pages": rendered_pages,
        "page_numbers": page_numbers,
        "missing_pages": missing_pages,
        "missing_page_images": missing_page_images,
        "html_broken_links": broken_links,
        "embedded_images": bool(embed),
        "total_en_words": total_en_words,
        "total_cn_chars": total_cn_chars,
        "page_stats": page_stats,
    }


# ---------------------------------------------------------------------------
# CLI 入口
# ---------------------------------------------------------------------------


def _load_input_markdown(input_path: Path) -> str:
    """从单个 Markdown 文件或包含 `块*_译文.md` 的目录读取待渲染文本。"""
    if input_path.is_dir():
        blocks: list[tuple[int, Path]] = []
        for p in input_path.glob("块*_译文.md"):
            m = re.search(r"块(\d+)_", p.name)
            if m:
                blocks.append((int(m.group(1)), p))
        blocks.sort(key=lambda item: item[0])
        if not blocks:
            raise FileNotFoundError(f"目录 {input_path} 中未找到任何 块*_译文.md 文件")
        return "\n\n".join(
            p.read_text(encoding="utf-8-sig").strip() for _, p in blocks
        )
    if not input_path.is_file():
        raise FileNotFoundError(f"输入文件不存在：{input_path}")
    return input_path.read_text(encoding="utf-8-sig")


def main() -> None:
    ap = argparse.ArgumentParser(description="分页双语对照 HTML 渲染器")
    ap.add_argument(
        "--input",
        required=True,
        help="合并译文 Markdown 文件，或包含 块NN_译文.md 的块目录",
    )
    ap.add_argument("--out", required=True, help="输出 HTML 路径")
    ap.add_argument("--title", required=True, help="论文标题")
    ap.add_argument("--doi", default="", help="论文 DOI")
    ap.add_argument("--source-pdf", default="", help="底本 PDF 路径")
    ap.add_argument("--pages-img-dir", default=None, help="整页对照图目录（含 pageNN.png）")
    ap.add_argument("--structure", default=None, help="结构.json 路径")
    ap.add_argument("--raw-pages-dir", default=None, help="逐页文本目录（含 第NN页.txt）")
    ap.add_argument("--mode", choices=list(VALID_MODES), default="bilingual")
    ap.add_argument("--embed", action="store_true", help="将整页图与插图以 base64 内嵌单文件 HTML")
    ap.add_argument("--theme", choices=list(VALID_THEMES), default="light")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    try:
        merged_md = _load_input_markdown(Path(args.input))
    except FileNotFoundError as exc:
        print(f"输入错误：{exc}")
        sys.exit(2)

    result = build_html(
        merged_md,
        Path(args.out),
        title=args.title,
        doi=args.doi,
        source_pdf=args.source_pdf,
        pages_img_dir=Path(args.pages_img_dir) if args.pages_img_dir else None,
        structure_path=Path(args.structure) if args.structure else None,
        raw_pages_dir=Path(args.raw_pages_dir) if args.raw_pages_dir else None,
        mode=args.mode,
        embed=args.embed,
        theme=args.theme,
    )

    print(
        f"html={result['html_file']} paged={result['paged']} "
        f"rendered_pages={result['rendered_pages']} expected={result['expected_pages']}"
    )
    print(
        f"en_words={result['total_en_words']} cn_chars={result['total_cn_chars']} "
        f"missing_pages={result['missing_pages']} "
        f"missing_page_images={result['missing_page_images']} "
        f"broken_links={len(result['html_broken_links'])}"
    )


if __name__ == "__main__":
    main()
