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

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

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
    r"^\s*(?:\*((?:本页为|此页为|独立插图页|插图|附图|补充图|附表|补充表|图|Supplementary\s+(?:Fig(?:ure)?\.?|Table)|Extended\s+Data\s+(?:Fig(?:ure)?\.?|Table)|ED\s*Fig\.?|Fig\.?|Figure|表|Table)[^*\n]*)\*|"
    r"_((?:本页为|此页为|独立插图页|插图|附图|补充图|附表|补充表|图|Supplementary\s+(?:Fig(?:ure)?\.?|Table)|Extended\s+Data\s+(?:Fig(?:ure)?\.?|Table)|ED\s*Fig\.?|Fig\.?|Figure|表|Table)[^_\n]*)_)\s*$",
    re.IGNORECASE,
)
TABLE_SEP_RE = re.compile(
    r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$"
)
LIST_ITEM_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
REF_ENTRY_LINE_RE = re.compile(r"^\s*\[\d+\]\s+\S")

REFS_HEAD_RE = re.compile(
    r"^(?:#{1,6}\s+(?:\d+(?:\.\d+)*\.?\s+)?\*?\*?(?:References|REFERENCES|参考文献|Literature\s+Cited)"
    r"|\*?\*?(?:References|REFERENCES|参考文献|Literature\s+Cited)\*?\*?"
    r"(?:\s*[（(][^）)\n]{1,30}[）)])?\s*$)"
)
POST_REFS_HEAD_RE = re.compile(
    r"^(?:#{1,6}\s+)?\*?\*?(?:"
    r"Tables?|Figures?|Supplementary\s+(?:Tables|Figures|Information|Materials?)"
    r"|Acknowledgements?|Acknowledgments?|Author\s+contributions?"
    r"|Competing\s+interests?|Data\s+availability|Code\s+availability"
    r"|Appendix(?:\s+[A-Z0-9]+)?|Additional\s+information|Funding|Ethics|Open\s+Access"
    r"|致谢|附录|表格?|插图|补充材料|数据可用性|代码可用性|作者贡献|利益冲突|伦理声明"
    r")\*?\*?(?:\s*[（(][^）)\n]{1,30}[）)])?\s*$",
    re.IGNORECASE,
)
SKILL_HEADER_COMMENT_RE = re.compile(
    r"^\s*<!--[^>]*工具:\s*paper-translate-skill[^>]*-->\s*$"
)
CAPTION_START_KEY_RE = re.compile(
    r"^\s*(?:[（(]\s*(?:接上页|续上页)[^）)\n]{0,24}[）)]\s*)?"
    r"(?:\*\*|\*|_)?\s*"
    r"(?:"
    r"(?:Supplementary\s+|Extended\s+Data\s+)?(?P<en_kind>Fig(?:ure)?\.?|Table)\s*(?P<en_num>S?\d+)"
    r"|(?P<ed_kind>ED\s*Fig\.?)\s*(?P<ed_num>\d+)"
    r"|(?P<cn_kind>附图|补充图|附表|补充表|图|表)\s*(?P<cn_num>S?\d+)"
    r")"
    r"(?=(?:\*\*|\*|_)?\s*(?:[.．:：—–\-|｜]|(?:\(|（)\s*(?:continued|cont\.?|part|续)|\*\*|\*|_|$))",
    re.IGNORECASE,
)
FILENAME_FIG_KEY_RE = re.compile(
    r"(?:(?<![A-Za-z])(?P<ed>(?:Extended[\s._-]*Data[\s._-]*|ED[\s._-]*)Fig(?:ure)?)[\s._-]*(?P<ed_num>\d+)"
    r"|(?<![A-Za-z])(?P<sfig>(?:Supplementary|Supp\.?)[\s._-]*Fig(?:ure)?)[\s._-]*(?P<sfig_num>S?\d+)"
    r"|(?<![A-Za-z])(?P<stab>(?:Supplementary|Supp\.?)[\s._-]*Tab(?:le)?)[\s._-]*(?P<stab_num>S?\d+)"
    r"|(?<![A-Za-z])(?P<fig>Fig(?:ure)?)[\s._-]*(?P<fig_num>S?\d+)"
    r"|(?<![A-Za-z])(?P<tab>Tab(?:le)?)[\s._-]*(?P<tab_num>S?\d+))",
    re.IGNORECASE,
)
P_CAPTION_LEAD_RE = re.compile(
    r"^\s*(?:[（(]\s*(?:接上页|续上页)[^）)\n]{0,24}[）)]\s*)?"
    r"(?:\*\*|\*|_)?\s*"
    r"(?:附图|补充图|附表|补充表|图|表|Supplementary\s+(?:Fig(?:ure)?\.?|Table)|Extended\s+Data\s+(?:Fig(?:ure)?\.?|Table)|ED\s*Fig\.?|Fig(?:ure)?\.?|Table)"
    r"\s*(?:S?\d+|[A-Z]\d+)"
    r"(?:\s*[（(]\s*(?:continued|cont\.?|part[^）)\n]{0,12}|续[^）)\n]{0,12})\s*[）)])?"
    r"(?:\*\*|\*|_)?\s*(?:[.．:：—–\-|｜]|(?=\*\*|$))",
    re.IGNORECASE,
)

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


def _parse_section_map(raw: dict[str, str] | str | Path | None) -> dict[str, str]:
    """解析 --section-map（支持 dict、JSON 文件路径或内联 JSON 字符串）。"""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip()}
    s = str(raw).strip()
    if not s:
        return {}
    loaded = None
    if not s.startswith("{"):
        try:
            p = Path(s)
            if p.is_file():
                loaded = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            loaded = None
    if loaded is None:
        try:
            loaded = json.loads(s)
        except Exception:
            _safe_print(f"警告：无法解析 --section-map，已忽略：{s[:80]}")
            return {}
    if not isinstance(loaded, dict):
        return {}
    return {str(k).strip(): str(v).strip() for k, v in loaded.items() if str(k).strip()}


def _norm_fig_num(num_str: str, is_supp: bool = False) -> str:
    s = num_str.strip().upper()
    if s.startswith("S"):
        return "S" + str(int(s[1:]))
    val = str(int(s))
    return ("S" + val) if is_supp else val


def _extract_caption_start_key(text: str) -> tuple[str, str] | None:
    """从段落开头提取图/表注规范键，如 ('fig', '1') / ('table', 'S1') / ('edfig', '2')。"""
    first_line = ""
    for ln in (text or "").splitlines():
        if ln.strip():
            first_line = ln.strip()
            break
    if not first_line:
        return None
    m = CAPTION_START_KEY_RE.match(first_line)
    if not m:
        return None
    prefix_head = first_line[: m.end()].lower()
    is_supp = "supplementary" in prefix_head or any(
        tok in first_line[: m.end()] for tok in ("附图", "补充图", "附表", "补充表")
    )
    if m.group("ed_kind"):
        return ("edfig", _norm_fig_num(m.group("ed_num"), False))
    if m.group("en_kind"):
        ek = m.group("en_kind").lower()
        kind = "table" if ek.startswith("tab") else ("edfig" if "extended data" in prefix_head else "fig")
        return (kind, _norm_fig_num(m.group("en_num"), is_supp))
    if m.group("cn_kind"):
        ck = m.group("cn_kind")
        kind = "table" if "表" in ck else "fig"
        return (kind, _norm_fig_num(m.group("cn_num"), is_supp))
    return None


def _extract_fig_key_from_md(
    alt_raw: str, target_raw: str, cap_raw: str | None
) -> tuple[str, str] | None:
    """优先从图片文件名，其次从图注与 alt 文本提取规范图/表编号键。"""
    raw_src, _ = _parse_md_link_target(target_raw)
    fname = re.split(r"[/\\]", urllib.parse.unquote(raw_src.split("#")[0].split("?")[0]))[-1]
    fm = FILENAME_FIG_KEY_RE.search(fname)
    if fm:
        if fm.group("ed"):
            return ("edfig", _norm_fig_num(fm.group("ed_num"), False))
        if fm.group("sfig"):
            return ("fig", _norm_fig_num(fm.group("sfig_num"), True))
        if fm.group("stab"):
            return ("table", _norm_fig_num(fm.group("stab_num"), True))
        if fm.group("fig"):
            return ("fig", _norm_fig_num(fm.group("fig_num"), False))
        if fm.group("tab"):
            return ("table", _norm_fig_num(fm.group("tab_num"), False))
    for cand in (cap_raw or "", alt_raw or ""):
        k = _extract_caption_start_key(cand)
        if k is not None:
            return k
        sm = re.search(
            r"(?:(?:Supplementary\s+|Extended\s+Data\s+)?(Fig(?:ure)?\.?|Table)|附图|补充图|附表|补充表|图|表)\s*(S?\d+)",
            cand,
            re.IGNORECASE,
        )
        if sm:
            head = sm.group(0)
            is_supp = "supplementary" in head.lower() or any(t in head for t in ("附图", "补充图", "附表", "补充表"))
            kind = "table" if ("tab" in head.lower() or "表" in head) else ("edfig" if "extended data" in head.lower() else "fig")
            return (kind, _norm_fig_num(sm.group(2), is_supp))
    return None


def _is_p_caption_text(raw_para: str) -> bool:
    """启发式判断普通段落是否为独立 <p> 形式的图注或表注。"""
    return bool(P_CAPTION_LEAD_RE.match((raw_para or "").strip()))


_OPEN_TAG_RE = re.compile(r'^(<[a-zA-Z][a-zA-Z0-9]*\b(?:"[^"]*"|\'[^\']*\'|[^"\'>])*)(>)')


def _inject_block_attrs(tag_html: str, pair_id: str | None, block_kind: str) -> str:
    """在顶层 HTML 块开标签上安全注入 data-pair-id 与 data-block-kind 属性。"""
    if not tag_html or tag_html.startswith("<hr"):
        return tag_html
    attrs = ""
    if pair_id:
        attrs += f' data-pair-id="{html.escape(pair_id, quote=True)}"'
    if block_kind:
        attrs += f' data-block-kind="{html.escape(block_kind, quote=True)}"'
    if not attrs:
        return tag_html
    return _OPEN_TAG_RE.sub(lambda m: m.group(1) + attrs + m.group(2), tag_html, count=1)


def _strip_injected_header_h1(text: str, title: str) -> str:
    """剥离 merge_verify 注入的顶层重复 `# {title}` 行与元信息注释，保留真实论文总标题。"""
    norm = (text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = norm.split("\n")
    # 检查是否以 merge_verify 注入的 `# ...\n\n<!-- ... 工具: paper-translate-skill -->` 开头
    first_non_empty = next((idx for idx, l in enumerate(lines) if l.strip()), None)
    if first_non_empty is not None and re.match(r"^#\s+", lines[first_non_empty]):
        h1_val = re.sub(r"^#\s+", "", lines[first_non_empty]).strip()
        nxt_idx = next(
            (idx for idx in range(first_non_empty + 1, len(lines)) if lines[idx].strip()),
            None,
        )
        is_skill_injected = nxt_idx is not None and bool(
            SKILL_HEADER_COMMENT_RE.match(lines[nxt_idx])
        )
        nxt_is_dup_h1_or_meta = nxt_idx is not None and bool(
            re.match(r"^(?:#\s+|<!--\s*(?:底本:|page:))", lines[nxt_idx].strip())
        )
        matches_title = bool(title and h1_val == title.strip())
        if is_skill_injected or (matches_title and nxt_is_dup_h1_or_meta):
            lines = lines[first_non_empty + 1 :]
    return "\n".join(lines)


def _compute_doc_id(
    text: str, *, title: str, source_pdf: str = "", stage: str = ""
) -> tuple[str, str, str]:
    """计算 (doc_id, series_id, content_hash)。

    - seriesId: sha1(title | basename(source_pdf) | stage)[:8]
    - contentHash: sha1(剥离注释与首行重复 # {title} 后的规范正文)[:8]
    - docId: f"{seriesId}_{contentHash}"
    """
    pdf_base = (
        re.split(r"[/\\]", source_pdf.strip())[-1] if (source_pdf and source_pdf.strip()) else ""
    )
    series_id = hashlib.sha1(
        f"{(title or '').strip()}|{pdf_base}|{(stage or '').strip()}".encode("utf-8")
    ).hexdigest()[:8]

    body = _strip_injected_header_h1(text, title)
    body = _strip_comments_outside_fences(body)
    body = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", body).strip()
    content_hash = hashlib.sha1(body.encode("utf-8")).hexdigest()[:8]
    return f"{series_id}_{content_hash}", series_id, content_hash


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
        """恢复单个受保护占位符；数学内部只转义 &, <, >，并写入原始 data-tex 防污染。"""
        escaped = html.escape(tok.content, quote=False)
        if tok.kind == "MATH_DISPLAY":
            tex_attr = html.escape(tok.content, quote=True)
            return f'<div class="math-display" data-tex="{tex_attr}">{escaped}</div>'
        if tok.kind == "MATH_INLINE":
            tex_attr = html.escape(tok.content, quote=True)
            return f'<span class="math-inline" data-tex="{tex_attr}">{escaped}</span>'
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
            href_probe = re.sub(r"[\x00-\x20\x7f]+", "", href_raw)
            first_seg = re.split(r"[/?#]", href_probe, maxsplit=1)[0]
            is_safe_href = (
                not href_probe
                or href_probe.startswith("#")
                or bool(re.match(r"^(?:https?://|mailto:)", href_probe, re.IGNORECASE))
                or (":" not in first_seg)
            )
            if not is_safe_href:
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
                if is_safe_href and re.match(r"^https?://", href_probe, re.IGNORECASE)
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
        pair_id: str | None = None,
        in_refs: bool = False,
    ) -> tuple[str, int]:
        """渲染 Markdown 为 HTML，返回 (html_str, figure_count)。"""
        tokenized, tokens = _protect_tokens(md_text, self.s_open, self.s_close)
        return self._render_tokenized(
            tokenized.split("\n"),
            tokens,
            page_label=page_label,
            collect_toc=collect_toc,
            pair_id=pair_id,
            in_refs=in_refs,
        )

    def _render_tokenized(
        self,
        lines: list[str],
        tokens: dict[str, _Token],
        *,
        page_label: int | str,
        collect_toc: bool = False,
        pair_id: str | None = None,
        in_refs: bool = False,
    ) -> tuple[str, int]:
        n = len(lines)
        i = 0
        blocks: list[str] = []
        fig_count = 0

        def emit(block_html: str, block_kind: str) -> None:
            blocks.append(_inject_block_attrs(block_html, pair_id, block_kind))

        while i < n:
            ln = lines[i]
            s = ln.strip()

            # 空行
            if not s:
                i += 1
                continue

            # 纯块级占位符行（独立公式或围栏代码）
            if self.block_token_re.fullmatch(s):
                tok = tokens[s]
                bkind = "math" if tok.kind == "MATH_DISPLAY" else ("refs" if in_refs else "body")
                emit(self._restore_token_html(tok), bkind)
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
                emit(f'<h{lvl} id="{hid}">{rendered_title}</h{lvl}>', "heading")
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
                emit(
                    self._render_figure(im.group(1), im.group(2), cap_raw, tokens),
                    "figcaption",
                )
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
                emit(self._render_table(t_rows, tokens), "table")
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
                emit("".join(list_html), "refs" if in_refs else "body")
                continue

            # 残余引用块（例如非分页或嵌套引用；复用已占位 tokens 防公式/代码二次转义）
            if ln.lstrip().startswith(">"):
                q_lines: list[str] = []
                while i < n and lines[i].lstrip().startswith(">"):
                    q_lines.append(re.sub(r"^\s*>\s?", "", lines[i]))
                    i += 1
                inner_html, inner_figs = self._render_tokenized(
                    q_lines,
                    tokens,
                    page_label=page_label,
                    collect_toc=False,
                    pair_id=None,
                    in_refs=in_refs,
                )
                fig_count += inner_figs
                emit(f"<blockquote>{inner_html}</blockquote>", "refs" if in_refs else "body")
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
                emit(
                    f'<p class="ref-entry">{self._render_inline(joined_ref, tokens)}</p>',
                    "refs",
                )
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
            para_kind = (
                "refs"
                if in_refs
                else ("figcaption" if _is_p_caption_text(joined) else "body")
            )
            # 切分可能残留的行内块级 token（如单行里的 $$...$$）
            seg_pos = 0
            for bm in self.block_token_re.finditer(joined):
                before = joined[seg_pos : bm.start()].strip()
                if before:
                    emit(f"<p>{self._render_inline(before, tokens)}</p>", para_kind)
                btok = tokens[bm.group(0)]
                bkind = "math" if btok.kind == "MATH_DISPLAY" else para_kind
                emit(self._restore_token_html(btok), bkind)
                seg_pos = bm.end()
            tail = joined[seg_pos:].strip()
            if tail:
                emit(f"<p>{self._render_inline(tail, tokens)}</p>", para_kind)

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

    for idx, raw in enumerate(raw_lines):
        stripped = raw.strip()
        if FENCE_START_RE.match(raw):
            flush_buf()
            in_fence = not in_fence
            paragraphs.append(raw)
            continue
        if in_fence:
            paragraphs.append(raw)
            continue
        if in_math:
            paragraphs[-1] = paragraphs[-1] + "\n" + raw
            if "$$" in stripped:
                in_math = False
            continue
        if stripped.startswith("$$"):
            flush_buf()
            if stripped.find("$$", 2) != -1:
                paragraphs.append(raw)
            elif any("$$" in rl for rl in raw_lines[idx + 1 :]):
                in_math = True
                paragraphs.append(raw)
            else:
                paragraphs.append(raw)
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


def _tokenize_page_items(page_md: str) -> list[dict]:
    """将单页/单节清理后的 Markdown 拆分为有序块级词元，供逻辑配对引擎使用。"""
    lines = page_md.splitlines()
    n = len(lines)
    i = 0
    items: list[dict] = []

    while i < n:
        ln = lines[i]
        s = ln.strip()
        if not s:
            i += 1
            continue

        # 围栏代码块
        fm = FENCE_START_RE.match(ln)
        if fm:
            fchar = fm.group(1)[0]
            flen = len(fm.group(1))
            f_lines = [ln]
            i += 1
            while i < n:
                f_lines.append(lines[i])
                st = lines[i].strip()
                if len(st) >= flen and set(st) == {fchar}:
                    i += 1
                    break
                i += 1
            items.append({"type": "fence", "md": "\n".join(f_lines)})
            continue

        # 引用块（英文原段）
        if s.startswith(">"):
            q_raw: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_raw.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            joined_q = _join_quote_lines(q_raw)
            if joined_q:
                items.append(
                    {
                        "type": "quote",
                        "md": joined_q,
                        "caption_key": _extract_caption_start_key(joined_q),
                    }
                )
            continue

        # 标题
        hm = HEADING_RE.match(ln)
        if hm:
            items.append(
                {
                    "type": "heading",
                    "md": ln,
                    "level": len(hm.group(1)),
                    "text": hm.group(2).strip(),
                }
            )
            i += 1
            continue

        # 分隔线
        if HR_RE.match(ln):
            items.append({"type": "hr", "md": ln})
            i += 1
            continue

        # 独立图片（吸收紧邻的 0 或 1 空行后的斜体图/表注或独立插图页引导句）
        im = STANDALONE_IMG_RE.match(ln)
        if im:
            cap_raw: str | None = None
            fig_lines = [ln]
            next_idx = i + 1
            if next_idx < n and not lines[next_idx].strip():
                if next_idx + 1 < n and FIG_CAPTION_LINE_RE.match(lines[next_idx + 1]):
                    next_idx += 1
            if next_idx < n:
                cm = FIG_CAPTION_LINE_RE.match(lines[next_idx])
                if cm:
                    cap_raw = cm.group(1) or cm.group(2)
                    fig_lines.append(lines[next_idx])
                    i = next_idx + 1
                else:
                    i += 1
            else:
                i += 1
            items.append(
                {
                    "type": "figure",
                    "md": "\n".join(fig_lines),
                    "fig_key": _extract_fig_key_from_md(im.group(1), im.group(2), cap_raw),
                }
            )
            continue

        # 独立显示公式块 $$...$$（兼容同行尾注如 `$$...$$ (1)`，遇块边界即止防未闭合 `$$` 跨块吞没后文）
        if s.startswith("$$"):
            if s.find("$$", 2) != -1:
                items.append({"type": "math", "md": ln})
                i += 1
                continue
            j = i + 1
            found_close = -1
            while j < n:
                cand_ln = lines[j]
                cand_s = cand_ln.strip()
                if (
                    not cand_s
                    or cand_ln.lstrip().startswith(">")
                    or HEADING_RE.match(cand_ln)
                    or FENCE_START_RE.match(cand_ln)
                    or STANDALONE_IMG_RE.match(cand_ln)
                    or HR_RE.match(cand_ln)
                ):
                    break
                if "$$" in cand_ln:
                    found_close = j
                    break
                j += 1
            if found_close != -1:
                items.append({"type": "math", "md": "\n".join(lines[i : found_close + 1])})
                i = found_close + 1
                continue
            items.append({"type": "para", "md": ln})
            i += 1
            continue

        # GFM 管道表格
        if "|" in ln and i + 1 < n and TABLE_SEP_RE.match(lines[i + 1]):
            t_rows = [ln, lines[i + 1]]
            j = i + 2
            while j < n and lines[j].strip() and "|" in lines[j]:
                t_rows.append(lines[j])
                j += 1
            items.append({"type": "table", "md": "\n".join(t_rows)})
            i = j
            continue

        # 列表
        if LIST_ITEM_RE.match(ln):
            l_lines: list[str] = []
            while i < n:
                cur_ln = lines[i]
                if not cur_ln.strip():
                    if i + 1 < n and LIST_ITEM_RE.match(lines[i + 1]):
                        l_lines.append(cur_ln)
                        i += 1
                        continue
                    break
                if LIST_ITEM_RE.match(cur_ln):
                    l_lines.append(cur_ln)
                    i += 1
                    continue
                if (
                    HEADING_RE.match(cur_ln)
                    or HR_RE.match(cur_ln)
                    or STANDALONE_IMG_RE.match(cur_ln)
                    or FENCE_START_RE.match(cur_ln)
                    or cur_ln.lstrip().startswith(">")
                    or cur_ln.strip().startswith("$$")
                ):
                    break
                l_lines.append(cur_ln)
                i += 1
            items.append({"type": "list", "md": "\n".join(l_lines)})
            continue

        # 编号参考文献 `[N] ...`
        if REF_ENTRY_LINE_RE.match(ln):
            r_lines = [ln]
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
                    or FENCE_START_RE.match(nxt)
                    or LIST_ITEM_RE.match(nxt)
                    or nxt.lstrip().startswith(">")
                    or nxt_s.startswith("$$")
                ):
                    break
                r_lines.append(nxt)
                i += 1
            items.append({"type": "ref_entry", "md": "\n".join(r_lines)})
            continue

        # 普通段落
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
                or FENCE_START_RE.match(cur_ln)
                or LIST_ITEM_RE.match(cur_ln)
                or REF_ENTRY_LINE_RE.match(cur_ln)
                or cur_ln.lstrip().startswith(">")
                or cur_s.startswith("$$")
            ):
                break
            if "|" in cur_ln and i + 1 < n and TABLE_SEP_RE.match(lines[i + 1]):
                break
            p_lines.append(cur_ln)
            i += 1
        items.append({"type": "para", "md": "\n".join(p_lines)})

    return items


def _split_tracks_paired(
    page_md: str,
    *,
    scope_prefix: str,
    is_refs_only: bool,
    is_figure_only: bool = False,
    initial_in_refs: bool = False,
    page_num: int | None,
    raw_pages_dir: Path | None,
) -> tuple[list[dict], str, str, bool, bool, bool]:
    """按逻辑块单元拆分左右轨道并分配一致 data-pair-id 与 refs 状态。

    返回 (units, en_md, cn_md, en_is_raw, has_quotes, final_in_refs)。
    每个 unit 结构：
      {"pair_id": str, "en_chunks": [(md, in_refs)], "cn_chunks": [(md, in_refs)], ...}
    """
    items = _tokenize_page_items(page_md)
    in_refs = bool(is_refs_only or (initial_in_refs and not is_figure_only))
    units: list[dict] = []
    active_quote_unit: dict | None = None
    lookahead_fig_unit: dict | None = None
    has_quotes = False
    seq = 0

    def new_unit() -> dict:
        nonlocal seq
        seq += 1
        u = {
            "pair_id": f"{scope_prefix}-u{seq:03d}",
            "en_chunks": [],
            "cn_chunks": [],
            "en_caption_key": None,
            "has_cn_text": False,
        }
        units.append(u)
        return u

    for idx, item in enumerate(items):
        itype = item["type"]

        if itype == "heading":
            md_s = item["md"].strip()
            if REFS_HEAD_RE.match(md_s):
                in_refs = True
            elif POST_REFS_HEAD_RE.match(md_s) or item["level"] <= 2:
                in_refs = False
            active_quote_unit = None
            lookahead_fig_unit = None
            u = new_unit()
            u["cn_chunks"].append((item["md"], False))
            en_h = _extract_english_heading(item["md"])
            if en_h:
                u["en_chunks"].append((en_h, False))
            continue

        if itype == "hr":
            active_quote_unit = None
            lookahead_fig_unit = None
            u = new_unit()
            u["cn_chunks"].append((item["md"], False))
            continue

        if itype == "quote":
            has_quotes = True
            if in_refs and POST_REFS_HEAD_RE.match(item["md"].strip()):
                in_refs = False
            if lookahead_fig_unit is not None:
                u = lookahead_fig_unit
                lookahead_fig_unit = None
            else:
                u = new_unit()
            u["en_chunks"].append((item["md"], in_refs))
            if item["caption_key"] is not None:
                u["en_caption_key"] = item["caption_key"]
            active_quote_unit = u
            continue

        if itype == "figure":
            fig_key = item["fig_key"]
            nxt = items[idx + 1] if idx + 1 < len(items) else None
            nxt_is_matching_caption_q = (
                not is_figure_only
                and nxt is not None
                and nxt["type"] == "quote"
                and nxt["caption_key"] is not None
                and (fig_key is None or nxt["caption_key"] == fig_key)
            )
            # 规则 ①：未配对前驱 `>`（优先防误绑：若前驱无图注编号且紧邻后继有精确匹配图注，则让位给规则 ③）
            if active_quote_unit is not None and not active_quote_unit["has_cn_text"]:
                prev_key = active_quote_unit["en_caption_key"]
                rule1_ok = (
                    prev_key is not None and (fig_key is None or prev_key == fig_key)
                ) or (
                    not nxt_is_matching_caption_q
                    and (prev_key is None or fig_key is None or prev_key == fig_key)
                )
                if rule1_ok:
                    active_quote_unit["cn_chunks"].append((item["md"], False))
                    active_quote_unit["has_cn_text"] = True
                    continue
            # 规则 ②：前驱 `>` 已配中文但图/表编号精确匹配（如 TabS01 ↔ Table S1）
            if (
                active_quote_unit is not None
                and fig_key is not None
                and active_quote_unit["en_caption_key"] == fig_key
            ):
                active_quote_unit["cn_chunks"].append((item["md"], False))
                active_quote_unit["has_cn_text"] = True
                continue
            # 规则 ③：同页紧邻后继图/表注 `>` 前瞻绑定
            if nxt_is_matching_caption_q:
                active_quote_unit = None
                u = new_unit()
                u["cn_chunks"].append((item["md"], False))
                lookahead_fig_unit = u
                continue
            # 规则 ④：figure-only 页与跨页孤立图留空 en_chunks=[]，绝不错绑
            active_quote_unit = None
            lookahead_fig_unit = None
            u = new_unit()
            u["cn_chunks"].append((item["md"], False))
            continue

        # 其余非引用块（para / table / list / math / fence / ref_entry）
        lookahead_fig_unit = None
        if itype == "para":
            md_s = item["md"].strip()
            if not in_refs and REFS_HEAD_RE.match(md_s):
                in_refs = True
                active_quote_unit = None
                u = new_unit()
                u["cn_chunks"].append((item["md"], False))
                continue
            if in_refs and POST_REFS_HEAD_RE.match(md_s):
                in_refs = False
                active_quote_unit = None
                u = new_unit()
                u["cn_chunks"].append((item["md"], False))
                continue

        if active_quote_unit is not None:
            active_quote_unit["cn_chunks"].append((item["md"], in_refs))
            active_quote_unit["has_cn_text"] = True
        else:
            active_quote_unit = None
            u = new_unit()
            u["cn_chunks"].append((item["md"], in_refs))

    # 纯参考文献页且译文全部放在 `>` 引用块导致右轨偏空时，镜像到右轨保留同 pair_id
    cn_all_text = "\n\n".join(c for u in units for c, _ in u["cn_chunks"]).strip()
    en_all_text = "\n\n".join(c for u in units for c, _ in u["en_chunks"]).strip()
    if is_refs_only and len(EN_WORD_RE.findall(cn_all_text)) < 5 and en_all_text:
        for u in units:
            if u["en_chunks"] and not u["cn_chunks"]:
                u["cn_chunks"] = list(u["en_chunks"])
        cn_all_text = "\n\n".join(c for u in units for c, _ in u["cn_chunks"]).strip()

    en_is_raw = False
    if has_quotes:
        en_md = en_all_text
    elif is_figure_only:
        en_md = ""
        for u in units:
            u["en_chunks"] = []
    else:
        # 页内无 `>` 时：若存在非中文块（如无 `>` 的 APA 参考文献页/节），同步镜像至左轨共享 pair_id
        fallback_md = _extract_non_cn_fallback(page_md)
        if fallback_md:
            for u in units:
                if u["en_chunks"]:
                    continue
                for c_md, c_refs in u["cn_chunks"]:
                    fb_piece = _extract_non_cn_fallback(c_md)
                    if fb_piece:
                        u["en_chunks"].append((fb_piece, c_refs))
            en_md = "\n\n".join(c for u in units for c, _ in u["en_chunks"]).strip() or fallback_md
        elif page_num is not None:
            raw_txt = _read_raw_page_txt(raw_pages_dir, page_num)
            if raw_txt:
                en_md = raw_txt
                en_is_raw = True
            else:
                en_md = en_all_text
        else:
            en_md = en_all_text

    final_in_refs = initial_in_refs if is_figure_only else in_refs
    return units, en_md, cn_all_text, en_is_raw, has_quotes, final_in_refs


def _split_tracks(
    page_md: str,
    *,
    is_refs_only: bool,
    is_figure_only: bool = False,
    page_num: int | None,
    raw_pages_dir: Path | None,
) -> tuple[str, str, bool, bool]:
    """兼容旧接口：拆分单页/单节 Markdown 为 (en_md, cn_md, en_is_raw_txt, has_quotes)。"""
    _, en_md, cn_md, en_is_raw, has_quotes, _ = _split_tracks_paired(
        page_md,
        scope_prefix=f"p{page_num}" if page_num is not None else "sec",
        is_refs_only=is_refs_only,
        is_figure_only=is_figure_only,
        page_num=page_num,
        raw_pages_dir=raw_pages_dir,
    )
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


def _split_unpaged_sections(text: str, title: str = "") -> list[tuple[str, str]]:
    """无分页标记时，剥离 merge_verify 注入的重复 H1 并按顶层 `#` / `##` 切分逻辑章节。

    若论文真实总标题 H1 后紧接 `##`（无正文），保留该真实 H1 于首节头部供审读与批注，
    彻底消除空壳第 1 节、`+1` 错位及真实总标题被吞问题。
    """
    no_injected = _strip_injected_header_h1(text, title)
    cleaned = _strip_comments_outside_fences(no_injected).strip()
    if not cleaned:
        return []

    lines = cleaned.splitlines()
    sections: list[tuple[str, list[str]]] = []
    cur_title = ""
    cur_lines: list[str] = []
    pending_h1_lines: list[str] = []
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
                non_empty_cur = [l for l in cur_lines if l.strip()]
                is_empty_h1 = bool(non_empty_cur) and all(
                    bool(re.match(r"^#\s+", l)) for l in non_empty_cur
                )
                if is_empty_h1:
                    pending_h1_lines.extend(non_empty_cur)
                    cur_lines = []
                elif non_empty_cur:
                    sections.append((cur_title or "正文", cur_lines))
                    cur_lines = []

                cur_title = hm.group(2).strip()
                if pending_h1_lines:
                    cur_lines = pending_h1_lines + ["", ln]
                    pending_h1_lines = []
                else:
                    cur_lines = [ln]
                continue
            cur_lines.append(ln)
        else:
            cur_lines.append(ln)
            st = ln.strip()
            if len(st) >= flen and set(st) == {fchar}:
                in_fence = False

    if pending_h1_lines and not cur_lines:
        cur_lines = pending_h1_lines
        pending_h1_lines = []
    elif pending_h1_lines and cur_lines:
        cur_lines = pending_h1_lines + [""] + cur_lines
        pending_h1_lines = []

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
  --rev-line: #d97706;
  --rev-soft: rgba(245, 158, 11, 0.12);
  --rev-badge-bg: #fffbeb;
  --rev-badge-ink: #b45309;
  --rev-badge-border: #f59e0b;
  --rev-anchor-line: #0d9488;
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
  --rev-line: #c26a0a;
  --rev-soft: rgba(217, 119, 6, 0.11);
  --rev-badge-bg: #fef7e0;
  --rev-badge-ink: #9a4d06;
  --rev-badge-border: #e5a93c;
  --rev-anchor-line: #0f766e;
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
  --rev-line: #c2410c;
  --rev-soft: rgba(234, 88, 12, 0.11);
  --rev-badge-bg: #ffedd5;
  --rev-badge-ink: #9a3412;
  --rev-badge-border: #ea580c;
  --rev-anchor-line: #0f766e;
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
  --rev-line: #f59e0b;
  --rev-soft: rgba(245, 158, 11, 0.20);
  --rev-badge-bg: #3b2608;
  --rev-badge-ink: #fbbf24;
  --rev-badge-border: #d97706;
  --rev-anchor-line: #2dd4bf;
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

.meta-pill.unsaved-pill {
  display: none;
  background: #fef3c7;
  color: #92400e;
  border-color: #f59e0b;
  font-weight: 700;
  cursor: pointer;
}

[data-theme="dark"] .meta-pill.unsaved-pill {
  background: #422b08;
  color: #fbbf24;
  border-color: #d97706;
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

.tb-select {
  max-width: 220px;
  text-overflow: ellipsis;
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
  scroll-margin-top: 124px;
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
  scroll-margin-top: 124px;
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
  text-decoration-line: underline;
  text-decoration-thickness: 2px;
  text-underline-offset: 3px;
}

/* Word 审阅删除线：红色删除线 + 浅红底纹，与 Markdown 原生 <del> 明确区分 */
mark.pts-ann.ann-strike {
  text-decoration-line: line-through;
  text-decoration-color: #dc2626;
  text-decoration-thickness: 2px;
  background: rgba(239, 68, 68, 0.14);
  color: #991b1b;
}

mark.pts-ann.ann-underline.ann-strike {
  text-decoration-line: underline line-through;
}

[data-theme="dark"] mark.pts-ann.ann-strike {
  background: rgba(248, 113, 113, 0.22);
  color: #fca5a5;
  text-decoration-color: #f87171;
}

.pts-ann.ann-has-replace {
  border-bottom: 1.5px solid #10b981;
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

sup.ann-note-chip.ann-tag-chip {
  background: #6366f1;
}

sup.ann-note-chip:hover {
  filter: brightness(1.1);
}

span.ann-replace-chip {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  margin-left: 3px;
  padding: 0 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 600;
  line-height: 1.45;
  background: #ecfdf5;
  color: #065f46;
  border: 1px solid #6ee7b7;
  cursor: pointer;
  user-select: none;
  max-width: 210px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: baseline;
  text-decoration: none !important;
}

[data-theme="dark"] span.ann-replace-chip {
  background: #064e3b;
  color: #6ee7b7;
  border-color: #10b981;
}

span.ann-replace-chip:hover {
  filter: brightness(0.96);
}

span.ann-strike-badge {
  display: inline-flex;
  align-items: center;
  padding: 0 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 700;
  line-height: 1.45;
  background: #fef2f2;
  color: #dc2626;
  border: 1px solid #fca5a5;
  cursor: pointer;
  user-select: none;
}

[data-theme="dark"] span.ann-strike-badge {
  background: #450a0a;
  color: #fca5a5;
  border-color: #dc2626;
}

.ann-math-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  margin: -4px 0 8px;
  user-select: none;
}

.math-inline.pts-ann, .math-display.pts-ann {
  border-radius: 4px;
  cursor: pointer;
}

.math-inline.pts-ann.ann-strike {
  border: 1.5px dashed #dc2626;
  background: rgba(239, 68, 68, 0.12);
  text-decoration: line-through;
  text-decoration-color: #dc2626;
}

.math-display.pts-ann.ann-strike {
  border: 2px dashed #dc2626 !important;
  background: rgba(239, 68, 68, 0.08) !important;
}

.spread-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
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
  max-width: min(440px, 94vw);
  padding: 7px 9px;
  background: var(--card-bg);
  border: 1px solid var(--border);
  border-radius: 10px;
  box-shadow: 0 6px 24px rgba(15, 23, 42, 0.2);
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
  max-height: 110px;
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

.ann-field-label {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--muted);
}

.ann-tag-picker {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.ann-tag-btn {
  border: 1px solid var(--border);
  background: var(--code-bg);
  color: var(--ink);
  font-size: 11.5px;
  padding: 2px 7px;
  border-radius: 999px;
  cursor: pointer;
  line-height: 1.4;
}

.ann-tag-btn:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.ann-tag-btn.active {
  background: var(--accent);
  color: #ffffff;
  border-color: var(--accent);
}

.ann-replace-input, .ann-note-input {
  width: 100%;
  min-width: min(280px, 80vw);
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

.ann-replace-input:focus, .ann-note-input:focus {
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

.ann-strike-pill {
  font-size: 10.5px;
  padding: 0 5px;
  border-radius: 4px;
  background: #fef2f2;
  color: #dc2626;
  border: 1px solid #fca5a5;
  font-weight: 700;
}

.ann-replace-pill {
  font-size: 10.5px;
  padding: 0 5px;
  border-radius: 4px;
  background: #ecfdf5;
  color: #065f46;
  border: 1px solid #6ee7b7;
  font-weight: 700;
}

.ann-kind-pill {
  font-size: 10px;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--code-bg);
  color: var(--muted);
  border: 1px solid var(--border);
}

.ann-tag-pill {
  font-size: 10.5px;
  padding: 0 6px;
  border-radius: 999px;
  background: #eef2ff;
  color: #4338ca;
  border: 1px solid #c7d2fe;
  font-weight: 600;
}

[data-theme="dark"] .ann-strike-pill { background: #450a0a; color: #fca5a5; border-color: #dc2626; }
[data-theme="dark"] .ann-replace-pill { background: #064e3b; color: #6ee7b7; border-color: #10b981; }
[data-theme="dark"] .ann-tag-pill { background: #1e1b4b; color: #c7d2fe; border-color: #4338ca; }

.ann-item-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 2px;
}

.ann-item-diff {
  margin-top: 3px;
  padding: 5px 8px;
  border-radius: 6px;
  background: #ecfdf5;
  border-left: 3px solid #10b981;
  font-size: 12px;
  line-height: 1.45;
  color: #065f46;
  white-space: pre-wrap;
  word-break: break-word;
}

[data-theme="dark"] .ann-item-diff {
  background: #064e3b;
  color: #a7f3d0;
}

.ann-gc-card {
  border-left: 3px solid #f59e0b;
}

.ann-section-divider {
  font-size: 11.5px;
  font-weight: 700;
  color: var(--muted);
  padding: 4px 2px 2px;
  border-bottom: 1px dashed var(--border);
}

/* General Comment Modal */
.gc-backdrop {
  display: none;
  position: fixed;
  inset: 0;
  z-index: 280;
  background: rgba(15, 23, 42, 0.45);
  align-items: center;
  justify-content: center;
  padding: 16px;
}

.gc-backdrop.open {
  display: flex;
}

.gc-modal {
  width: min(540px, 95vw);
  max-height: 85vh;
  background: var(--card-bg);
  color: var(--ink);
  border: 1px solid var(--border);
  border-radius: 12px;
  box-shadow: 0 12px 36px rgba(0, 0, 0, 0.28);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.gc-modal-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
  font-weight: 700;
}

.gc-modal-body {
  padding: 12px 16px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.gc-existing-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.gc-existing-item {
  border: 1px solid var(--border);
  border-left: 3px solid #f59e0b;
  border-radius: 8px;
  padding: 8px 10px;
  background: var(--code-bg);
  color: var(--ink);
  font-size: 13px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.gc-existing-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11.5px;
  color: var(--muted);
}

.gc-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
}

.gc-form-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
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

/* Previous-Revision Diff Layer (Read-Only Visual Overlay) */
.rev-ctrl-group .rev-count-badge {
  display: inline-block;
  min-width: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--rev-badge-bg);
  color: var(--rev-badge-ink);
  border: 1px solid var(--rev-badge-border);
  font-size: 11px;
  font-weight: 700;
  margin-left: 3px;
}

.rev-ctrl-group .btn.active {
  background: var(--rev-line);
  border-color: var(--rev-line);
  color: #ffffff;
}

.rev-ctrl-group .btn.active .rev-count-badge {
  background: rgba(255, 255, 255, 0.24);
  color: #ffffff;
  border-color: transparent;
}

[data-theme="dark"] .rev-ctrl-group .btn.active {
  color: #111827;
}

[data-theme="dark"] .rev-ctrl-group .btn.active .rev-count-badge {
  background: rgba(17, 24, 39, 0.22);
  color: #111827;
}

.rev-nav-pos {
  display: inline-flex;
  align-items: center;
  padding: 0 6px;
  font-size: 11.5px;
  color: var(--muted);
  border-right: 1px solid var(--border);
  background: var(--card-bg);
  white-space: nowrap;
}

.rev-nav-pos:empty {
  display: none;
}

span.pts-rev-mark {
  border-bottom: 2px solid var(--rev-line);
  padding-bottom: 1px;
  border-radius: 1px;
  -webkit-box-decoration-break: clone;
  box-decoration-break: clone;
  transition: background-color 0.16s ease;
}

span.pts-rev-mark:hover {
  background: var(--rev-soft);
}

span.pts-rev-mark.pts-rev-anchor {
  border-bottom: 2px dotted var(--rev-anchor-line);
}

.math-inline.pts-rev-mark {
  border-bottom: 2px solid var(--rev-line);
  padding-bottom: 1px;
}

.math-inline.pts-rev-mark.pts-rev-anchor {
  border-bottom: 2px dotted var(--rev-anchor-line);
}

span.pts-rev-del {
  display: inline-block;
  margin: 0 2px;
  padding: 0 3px;
  font-size: 0.72em;
  line-height: 1.1;
  font-weight: 700;
  color: var(--rev-line);
  background: var(--rev-badge-bg);
  border: 1px solid var(--rev-badge-border);
  border-radius: 3px;
  vertical-align: middle;
  cursor: help;
  user-select: none;
}

@media screen {
  body:not(.rev-marks-hidden) .fig-card.pts-rev-block-changed,
  body:not(.rev-marks-hidden) .table-wrap.pts-rev-block-changed,
  body:not(.rev-marks-hidden) .math-display.pts-rev-block-changed {
    position: relative;
    border: 2px solid var(--rev-line);
    box-shadow: 0 0 0 2px var(--rev-soft);
  }
}

.pts-rev-badge {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  line-height: 1.5;
  background: var(--rev-badge-bg);
  color: var(--rev-badge-ink);
  border: 1px solid var(--rev-badge-border);
  cursor: help;
  user-select: none;
}

.fig-card.pts-rev-block-changed > .pts-rev-badge,
.table-wrap.pts-rev-block-changed > .pts-rev-badge {
  position: absolute;
  top: 6px;
  right: 8px;
  z-index: 3;
}

.pts-rev-math-badge-wrap {
  display: flex;
  justify-content: flex-end;
  margin: -4px 0 8px;
  user-select: none;
}

@media screen {
  body:not(.rev-marks-hidden) th.pts-rev-cell-changed,
  body:not(.rev-marks-hidden) td.pts-rev-cell-changed {
    background: var(--rev-soft);
    box-shadow: inset 0 -2px 0 var(--rev-line);
  }
}

.pts-rev-page-badge {
  font-size: 11px;
  font-weight: 700;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--rev-badge-bg);
  color: var(--rev-badge-ink);
  border: 1px solid var(--rev-badge-border);
}

.toc-item.toc-has-rev::before {
  content: "";
  display: inline-block;
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: var(--rev-line);
  margin-right: 5px;
  flex-shrink: 0;
  align-self: center;
}

@keyframes revPulse {
  0% { background: rgba(245, 158, 11, 0.38); outline: 3px solid var(--rev-line); outline-offset: 2px; }
  100% { background: transparent; outline: 3px solid transparent; outline-offset: 6px; }
}

.pts-rev-pulse {
  animation: revPulse 1.35s ease-out;
}

.rev-tooltip {
  position: fixed;
  z-index: 268;
  display: none;
  max-width: 340px;
  padding: 7px 10px;
  border-radius: 8px;
  background: var(--card-bg);
  border: 1px solid var(--rev-badge-border);
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.2);
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink);
  pointer-events: none;
  white-space: pre-wrap;
  word-break: break-word;
}

.rev-tooltip.open {
  display: block;
}

.rev-tooltip-head {
  font-weight: 700;
  color: var(--rev-badge-ink);
  margin-bottom: 2px;
  font-size: 11.5px;
}

body.rev-marks-hidden span.pts-rev-mark,
body.rev-marks-hidden .math-inline.pts-rev-mark {
  border-bottom-color: transparent !important;
  background: transparent !important;
}

body.rev-marks-hidden span.pts-rev-del,
body.rev-marks-hidden .pts-rev-badge,
body.rev-marks-hidden .pts-rev-math-badge-wrap,
body.rev-marks-hidden .pts-rev-page-badge,
body.rev-marks-hidden .rev-tooltip {
  display: none !important;
}

body.rev-marks-hidden .toc-item.toc-has-rev::before {
  display: none !important;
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
  .toolbar, .toc-drawer, .toc-backdrop, .ann-drawer, .ann-backdrop, .ann-popover, .ann-tooltip, .rev-tooltip, .rev-ctrl-group, .pts-rev-del, .pts-rev-badge, .pts-rev-math-badge-wrap, .pts-rev-page-badge, .gc-backdrop, #btn-ann, #btn-doc-comment, #unsaved-pill, .lightbox, .btn-toggle-left, .btn-sec-comment {
    display: none !important;
  }
  span.pts-rev-mark, .math-inline.pts-rev-mark {
    border-bottom: 0 !important;
    background: transparent !important;
  }
  .pts-ann, sup.ann-note-chip, span.ann-replace-chip, span.ann-strike-badge {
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

  function init() {
  // 在任何 DOM 变更（KaTeX 渲染、标注包裹、主题同步）前捕获纯净初始 HTML 快照
  var INITIAL_HTML_SNAPSHOT = "<!DOCTYPE html>\n" + document.documentElement.outerHTML;

  var cfgEl = document.getElementById("reader-config");
  var cfg = cfgEl ? JSON.parse(cfgEl.textContent || "{}") : {};
  var pages = cfg.pages || [];
  var isPaged = cfg.paged !== false;
  var mode = cfg.mode || "bilingual";
  var hasAnyPageImg = !!cfg.hasAnyPageImg;
  var docId = cfg.docId || "default";
  var seriesId = cfg.seriesId || "";
  var contentHash = cfg.contentHash || "";
  var docStem = cfg.docStem || "document";
  var sectionMap = (cfg.sectionMap && typeof cfg.sectionMap === "object") ? cfg.sectionMap : {};
  var sectionLabels = (cfg.sectionLabels && typeof cfg.sectionLabels === "object") ? cfg.sectionLabels : {};

  function formatLocLabel(page) {
    if (!page || page <= 0) return "前置说明";
    if (isPaged) return "第 " + page + " 页";
    return sectionLabels[String(page)] || ("第 " + page + " 节");
  }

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
    try {
      window.localStorage.setItem(k, v);
      return true;
    } catch (e) {
      return false;
    }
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
    if (typeof refreshRevNavUI === "function") refreshRevNavUI();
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
    if (typeof refreshRevNavUI === "function") refreshRevNavUI();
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
      if (typeof hideRevTooltip === "function") hideRevTooltip();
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
      if (typeof refreshRevNavUI === "function") refreshRevNavUI();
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
          ignoredClasses: ["ann-note-chip", "ann-replace-chip", "ann-strike-badge", "ann-math-chips", "pts-rev-del", "pts-rev-badge", "pts-rev-math-badge-wrap"],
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
  // Word 式审阅标注、章节/全文总评、人机解耦 AI 修订包与纯净快照保存引擎 (v2)
  // -------------------------------------------------------------------------
  var ANN_COLORS = ["yellow", "blue", "red", "green"];
  var QUICK_TAGS = ["改写", "错别字", "核数", "图注", "引文", "删减", "译文"];
  var BLOCK_KIND_LABELS = {
    body: "正文",
    heading: "标题",
    figcaption: "图注/表注",
    table: "表格",
    math: "公式",
    refs: "参考文献"
  };
  var BLOCK_KIND_PRIORITY = {
    figcaption: 6,
    table: 5,
    math: 4,
    refs: 3,
    heading: 2,
    body: 1
  };
  var ANN_STORAGE_KEY = "pts_ann_v2_" + docId;
  var ANN_LEGACY_STORAGE_KEY = "pts_ann_v1_" + docId;
  var ANN_EXPORTED_KEY = "pts_ann_exported_" + docId;
  var ANN_POPUP_KEY = "pts_ann_auto_popup";
  var annState = {
    annotations: [],
    generalComments: [],
    savedAt: 0,
    embeddedSavedAt: 0,
    lastExportedAt: parseInt(safeStorageGet(ANN_EXPORTED_KEY) || "0", 10) || 0,
    storageQuotaError: false,
    filter: "all",
    autoPopup: safeStorageGet(ANN_POPUP_KEY) !== "0",
    includeHighlightsInExport: false,
    pendingSel: null,
    activeMarkId: null,
    lastAppliedId: null,
    noteEditingId: null,
    draftSel: null,
    editorTags: [],
    editorColor: "",
    editorBold: false,
    editorUnderline: false,
    editorStrike: false,
    gcModalLevel: "doc",
    gcModalPage: 0,
    gcEditId: null,
    gcTags: []
  };

  function makeAnnId() {
    return "ann_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 7);
  }

  function makeGcId() {
    return "gc_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 7);
  }

  function escapeAttrVal(v) {
    var s = String(v == null ? "" : v);
    if (window.CSS && typeof window.CSS.escape === "function") {
      return window.CSS.escape(s);
    }
    return s
      .replace(/\\/g, "\\\\")
      .replace(/"/g, '\\"')
      .replace(/\n/g, "\\a ")
      .replace(/\r/g, "\\d ")
      .replace(/\t/g, "\\9 ")
      .replace(/\0/g, "\ufffd");
  }

  function findScopeEl(scopeId) {
    if (!scopeId) return null;
    try {
      return document.querySelector('[data-ann-scope="' + escapeAttrVal(scopeId) + '"]');
    } catch (e) {
      var all = document.querySelectorAll("[data-ann-scope]");
      for (var i = 0; i < all.length; i++) {
        if (all[i].getAttribute("data-ann-scope") === String(scopeId)) return all[i];
      }
      return null;
    }
  }

  function findMarkEl(scopeEl, annId) {
    if (!scopeEl || !annId) return null;
    try {
      var direct = scopeEl.querySelector('[data-ann-id="' + escapeAttrVal(annId) + '"]');
      if (direct) return direct;
    } catch (e) {}
    var allM = scopeEl.querySelectorAll(".pts-ann");
    for (var i = 0; i < allM.length; i++) {
      if (allM[i].getAttribute("data-ann-id") === String(annId)) return allM[i];
      if ((allM[i].getAttribute("data-ann-ids") || "").split(",").indexOf(String(annId)) !== -1) {
        return allM[i];
      }
    }
    return null;
  }

  function normTags(raw) {
    if (!Array.isArray(raw)) return [];
    var seen = {};
    var out = [];
    for (var i = 0; i < raw.length; i++) {
      var t = String(raw[i] || "").trim();
      if (t && !seen[t]) {
        seen[t] = true;
        out.push(t);
      }
    }
    return out;
  }

  function isActionable(a) {
    if (!a) return false;
    return !!(
      a.strike ||
      (a.replace && a.replace.trim()) ||
      (a.note && a.note.trim()) ||
      (Array.isArray(a.tags) && a.tags.length > 0)
    );
  }

  function hasVisualOrAction(a) {
    if (!a) return false;
    return !!(a.color || a.bold || a.underline || isActionable(a));
  }

  function describeActionTypes(a) {
    var acts = [];
    if (a.strike) acts.push("标删");
    if (a.replace && a.replace.trim()) acts.push("替换");
    if (a.note && a.note.trim()) acts.push("批注");
    if (Array.isArray(a.tags) && a.tags.length > 0 && !acts.length) acts.push("标签标记");
    if (!acts.length) acts.push("纯阅读高亮");
    return acts;
  }

  function normalizeAnnRecord(a) {
    var scope = (a && typeof a.scope === "string") ? a.scope : "";
    var parsedPage = parseInt(a && a.page !== undefined && a.page !== null ? String(a.page) : "", 10);
    if (isNaN(parsedPage)) {
      var pm = scope.match(/(\d+)/);
      parsedPage = pm ? parseInt(pm[1], 10) : 0;
    }
    var side = (a && (a.side === "en" || a.side === "cn"))
      ? a.side
      : (/-en$/.test(scope) ? "en" : "cn");
    var recId = (a && a.id && String(a.id).trim()) ? String(a.id).trim() : makeAnnId();
    var startNum = Number(a && a.start);
    var endNum = Number(a && a.end);
    return Object.assign({}, a, {
      id: recId,
      scope: scope,
      page: isNaN(parsedPage) ? 0 : parsedPage,
      side: side,
      start: isNaN(startNum) ? 0 : startNum,
      end: isNaN(endNum) ? 0 : endNum,
      color: ANN_COLORS.indexOf((a && a.color) || "") !== -1 ? a.color : "",
      bold: !!(a && a.bold),
      underline: !!(a && a.underline),
      strike: !!(a && a.strike),
      replace: (a && typeof a.replace === "string") ? a.replace : "",
      note: (a && typeof a.note === "string") ? a.note : "",
      tags: normTags(a && a.tags),
      section: (a && typeof a.section === "string") ? a.section : "",
      topSection: (a && typeof a.topSection === "string") ? a.topSection : "",
      context: (a && typeof a.context === "string") ? a.context : "",
      quote: (a && typeof a.quote === "string") ? a.quote : "",
      blockKind: (a && typeof a.blockKind === "string") ? a.blockKind : "",
      pairId: (a && typeof a.pairId === "string") ? a.pairId : "",
      pairIds: (a && Array.isArray(a.pairIds)) ? a.pairIds.filter(Boolean) : ((a && a.pairId) ? [a.pairId] : []),
      pairEn: (a && typeof a.pairEn === "string") ? a.pairEn : "",
      pairCn: (a && typeof a.pairCn === "string") ? a.pairCn : "",
      createdAt: (a && typeof a.createdAt === "number") ? a.createdAt : Date.now(),
      updatedAt: (a && typeof a.updatedAt === "number") ? a.updatedAt : Date.now()
    });
  }

  function normalizeGcRecord(gc) {
    var lvl = gc && gc.level === "section" ? "section" : "doc";
    var pg = lvl === "section" ? (parseInt(gc.page || "0", 10) || 0) : 0;
    return {
      id: (gc && gc.id) ? String(gc.id) : makeGcId(),
      level: lvl,
      page: pg,
      locationLabel: (gc && typeof gc.locationLabel === "string" && gc.locationLabel.trim())
        ? gc.locationLabel.trim()
        : (lvl === "doc" ? "全文" : formatLocLabel(pg)),
      section: (gc && typeof gc.section === "string") ? gc.section.trim() : "",
      tags: normTags(gc && gc.tags),
      note: (gc && typeof gc.note === "string") ? gc.note.trim() : "",
      createdAt: (gc && typeof gc.createdAt === "number") ? gc.createdAt : Date.now(),
      updatedAt: (gc && typeof gc.updatedAt === "number") ? gc.updatedAt : Date.now()
    };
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
      el.classList.contains("ann-note-chip") ||
      el.classList.contains("ann-replace-chip") ||
      el.classList.contains("ann-strike-badge") ||
      el.classList.contains("ann-math-chips") ||
      el.classList.contains("pts-rev-del") ||
      el.classList.contains("pts-rev-badge") ||
      el.classList.contains("pts-rev-math-badge-wrap") ||
      el.classList.contains("pts-rev-page-badge")
    ) {
      return true;
    }
    if (el.tagName === "BUTTON" && el.closest("figcaption")) return true;
    return false;
  }

  function getMathReadableText(el) {
    if (el && el.getAttribute) {
      var dtex = el.getAttribute("data-tex");
      if (dtex && dtex.trim()) return dtex.trim();
    }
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

  function buildQuoteFromUnits(units, start, end) {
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
    return parts.join("").replace(/\s+/g, " ").trim();
  }

  function buildContextFromUnits(units, totalLen, start, end, padChars) {
    var pad = padChars || 60;
    var bStart = Math.max(0, start - pad);
    var aEnd = Math.min(totalLen, end + pad);
    var before = start > bStart ? buildQuoteFromUnits(units, bStart, start) : "";
    var mid = buildQuoteFromUnits(units, start, end);
    var after = aEnd > end ? buildQuoteFromUnits(units, end, aEnd) : "";
    return (bStart > 0 ? "……" : "") + before + "【" + mid + "】" + after + (aEnd < totalLen ? "……" : "");
  }

  function extractInlineReadable(node) {
    if (!node) return "";
    if (node.nodeType === 3) return node.nodeValue || "";
    if (node.nodeType !== 1) return "";
    if (shouldSkipAnnEl(node)) return "";
    if (node.classList.contains("math-inline") || node.classList.contains("math-display")) {
      return getMathReadableText(node);
    }
    if (node.tagName === "BR") return "\n";
    var out = [];
    for (var i = 0; i < node.childNodes.length; i++) {
      out.push(extractInlineReadable(node.childNodes[i]));
    }
    return out.join("");
  }

  function extractBlockReadableText(blockEl) {
    if (!blockEl || blockEl.nodeType !== 1) return "";
    if (blockEl.classList.contains("math-display") || blockEl.classList.contains("math-inline")) {
      return getMathReadableText(blockEl);
    }
    var tableEl = blockEl.tagName === "TABLE"
      ? blockEl
      : (blockEl.classList.contains("table-wrap") ? blockEl.querySelector("table") : null);
    if (tableEl) {
      var rows = tableEl.querySelectorAll("tr");
      var rowTexts = [];
      for (var r = 0; r < rows.length; r++) {
        var cells = rows[r].querySelectorAll("th, td");
        var cellTexts = [];
        for (var c = 0; c < cells.length; c++) {
          cellTexts.push(extractInlineReadable(cells[c]).replace(/\s+/g, " ").trim());
        }
        if (cellTexts.length) rowTexts.push(cellTexts.join(" | "));
      }
      return rowTexts.join("\n").trim();
    }
    if (blockEl.tagName === "FIGURE") {
      var fc = blockEl.querySelector("figcaption");
      var fcTxt = fc ? extractInlineReadable(fc).replace(/\s+/g, " ").trim() : "";
      if (fcTxt) return fcTxt;
      var im = blockEl.querySelector("img");
      return im && im.alt ? im.alt.trim() : "[插图]";
    }
    if (blockEl.tagName === "UL" || blockEl.tagName === "OL") {
      var lis = blockEl.querySelectorAll("li");
      if (lis.length) {
        var liTexts = [];
        for (var l = 0; l < lis.length; l++) {
          if (lis[l].parentNode === blockEl) {
            liTexts.push("- " + extractInlineReadable(lis[l]).replace(/\s+/g, " ").trim());
          }
        }
        if (liTexts.length) return liTexts.join("\n");
      }
    }
    return extractInlineReadable(blockEl).replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
  }

  function collectPairTexts(pairIds) {
    var enParts = [];
    var cnParts = [];
    for (var i = 0; i < pairIds.length; i++) {
      var safePid = escapeAttrVal(pairIds[i]);
      var nodes = [];
      try {
        nodes = document.querySelectorAll('[data-pair-id="' + safePid + '"]');
      } catch (e) {
        nodes = [];
      }
      var enBlocks = [];
      var cnBlocks = [];
      for (var j = 0; j < nodes.length; j++) {
        var nd = nodes[j];
        var sc = nd.closest ? nd.closest("[data-ann-scope]") : null;
        var side = sc ? sc.getAttribute("data-ann-side") : "";
        var txt = extractBlockReadableText(nd);
        if (!txt) continue;
        if (side === "en") enBlocks.push(txt);
        else if (side === "cn") cnBlocks.push(txt);
      }
      if (enBlocks.length) enParts.push(enBlocks.join("\n\n"));
      if (cnBlocks.length) cnParts.push(cnBlocks.join("\n\n"));
    }
    return {
      pairEn: enParts.join("\n\n").trim(),
      pairCn: cnParts.join("\n\n").trim()
    };
  }

  function inferFallbackKind(el) {
    if (!el || !el.closest) return "body";
    if (el.closest("figcaption, figure")) return "figcaption";
    if (el.closest("table, .table-wrap")) return "table";
    if (el.closest(".math-display, .math-inline")) return "math";
    if (el.closest(".ref-entry, .refs-body")) return "refs";
    if (el.closest("h1, h2, h3, h4, h5, h6")) return "heading";
    return "body";
  }

  function resolvePairAndKind(scopeEl, info, start, end) {
    var pairIds = [];
    var seenPid = {};
    var kinds = [];
    var seenKind = {};
    var units = info ? info.units : [];
    for (var i = 0; i < units.length; i++) {
      var u = units[i];
      if (u.end <= start || u.start >= end) continue;
      var el = u.type === "math" ? u.el : (u.node ? u.node.parentElement : null);
      if (!el) continue;
      var pairEl = el.closest ? el.closest("[data-pair-id]") : null;
      if (pairEl) {
        var pid = pairEl.getAttribute("data-pair-id");
        if (pid && !seenPid[pid]) {
          seenPid[pid] = true;
          pairIds.push(pid);
        }
      }
      var k = "";
      if (u.type === "math" && el.classList.contains("math-display")) {
        k = "math";
      } else {
        var kindEl = el.closest ? el.closest("[data-block-kind]") : null;
        k = kindEl ? (kindEl.getAttribute("data-block-kind") || "") : "";
        if (!k) k = inferFallbackKind(el);
      }
      if (k && !seenKind[k]) {
        seenKind[k] = true;
        kinds.push(k);
      }
    }
    var primaryKind = "body";
    if (kinds.length === 1) {
      primaryKind = kinds[0];
    } else if (kinds.length > 1) {
      var bestScore = -1;
      for (var ki = 0; ki < kinds.length; ki++) {
        var sc = BLOCK_KIND_PRIORITY[kinds[ki]] || 0;
        if (sc > bestScore) {
          bestScore = sc;
          primaryKind = kinds[ki];
        }
      }
    }
    var paired = pairIds.length ? collectPairTexts(pairIds) : { pairEn: "", pairCn: "" };
    return {
      pairId: pairIds.length ? pairIds[0] : "",
      pairIds: pairIds,
      blockKind: primaryKind,
      pairEn: paired.pairEn,
      pairCn: paired.pairCn
    };
  }

  function findNearestSectionHeadings(scopeEl, startOffset) {
    if (!scopeEl) return { section: "", topSection: "" };
    function scanSide(targetScope, useOffsetLimit) {
      var sec = "";
      var topSec = "";
      if (targetScope) {
        var headings = targetScope.querySelectorAll("h1, h2, h3, h4, h5, h6");
        var info = useOffsetLimit ? collectScopeUnits(targetScope) : null;
        for (var i = 0; i < headings.length; i++) {
          var h = headings[i];
          var hText = extractInlineReadable(h).replace(/\s+/g, " ").trim();
          if (!hText) continue;
          if (useOffsetLimit && info) {
            var hOffset = -1;
            for (var j = 0; j < info.units.length; j++) {
              var tgt = info.units[j].node || info.units[j].el;
              if (h.contains(tgt)) {
                hOffset = info.units[j].start;
                break;
              }
            }
            if (hOffset === -1 || hOffset > startOffset) continue;
          }
          sec = hText;
          if (h.tagName === "H1" || h.tagName === "H2") {
            topSec = hText;
          }
        }
      }
      if (sec && topSec) return { section: sec, topSection: topSec };

      var curPage = targetScope ? parseInt(targetScope.getAttribute("data-ann-page") || "0", 10) : 0;
      var side = targetScope ? (targetScope.getAttribute("data-ann-side") || "cn") : "cn";
      var allScopes = document.querySelectorAll('[data-ann-scope][data-ann-side="' + side + '"]');
      var prevSec = "";
      var prevTop = "";
      for (var k = 0; k < allScopes.length; k++) {
        var sc = allScopes[k];
        if (sc === targetScope) break;
        var scPage = parseInt(sc.getAttribute("data-ann-page") || "0", 10);
        if (curPage > 0 && scPage > curPage) break;
        var hs = sc.querySelectorAll("h1, h2, h3, h4, h5, h6");
        for (var hi = 0; hi < hs.length; hi++) {
          var txt = extractInlineReadable(hs[hi]).replace(/\s+/g, " ").trim();
          if (!txt) continue;
          prevSec = txt;
          if (hs[hi].tagName === "H1" || hs[hi].tagName === "H2") {
            prevTop = txt;
          }
        }
      }
      return {
        section: sec || prevSec,
        topSection: topSec || prevTop
      };
    }

    var res = scanSide(scopeEl, true);
    var side = scopeEl.getAttribute("data-ann-side") || "cn";
    if ((!res.section || !res.topSection) && side === "en") {
      var scopeId = scopeEl.getAttribute("data-ann-scope") || "";
      var cnScopeId = scopeId.replace(/-en$/, "-cn");
      var cnScopeEl = cnScopeId ? findScopeEl(cnScopeId) : null;
      if (cnScopeEl) {
        var cnRes = scanSide(cnScopeEl, false);
        if (!res.section) res.section = cnRes.section;
        if (!res.topSection) res.topSection = cnRes.topSection;
      }
    }
    if (!res.topSection && res.section) {
      res.topSection = res.section;
    }
    return res;
  }

  function matchSectionFile(section, topSection, locLabel) {
    var keys = Object.keys(sectionMap || {});
    if (!keys.length) return "";
    var cands = [section, topSection, locLabel].map(function (s) {
      return String(s || "").trim();
    }).filter(Boolean);
    if (!cands.length) return "";

    for (var i = 0; i < cands.length; i++) {
      if (Object.prototype.hasOwnProperty.call(sectionMap, cands[i])) return sectionMap[cands[i]];
      var cl = cands[i].toLowerCase();
      for (var k = 0; k < keys.length; k++) {
        if (keys[k].toLowerCase() === cl) return sectionMap[keys[k]];
      }
    }
    var sortedKeys = keys.slice().sort(function (a, b) { return b.length - a.length; });
    for (var i2 = 0; i2 < cands.length; i2++) {
      var cl2 = cands[i2].toLowerCase();
      for (var k2 = 0; k2 < sortedKeys.length; k2++) {
        var kl2 = sortedKeys[k2].toLowerCase();
        if ((kl2.length >= 2 && cl2.indexOf(kl2) === 0) || (cl2.length >= 2 && kl2.indexOf(cl2) === 0)) {
          return sectionMap[sortedKeys[k2]];
        }
      }
    }
    for (var i3 = 0; i3 < cands.length; i3++) {
      var cl3 = cands[i3].toLowerCase();
      if (cl3.length < 2) continue;
      for (var k3 = 0; k3 < sortedKeys.length; k3++) {
        var kl3 = sortedKeys[k3].toLowerCase();
        if (kl3.length >= 2 && (cl3.indexOf(kl3) !== -1 || kl3.indexOf(cl3) !== -1)) {
          return sectionMap[sortedKeys[k3]];
        }
      }
    }
    return "";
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
    var chips = scopeEl.querySelectorAll("sup.ann-note-chip, span.ann-replace-chip, span.ann-strike-badge, .ann-math-chips");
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
      mel.classList.remove("pts-ann", "ann-bold", "ann-underline", "ann-strike", "ann-has-note", "ann-has-replace", "ann-pulse");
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
      return a.scope === scopeId && a.end > a.start && hasVisualOrAction(a);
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
      var strike = false;
      var hasReplace = false;
      var hasNote = false;
      var hasTags = false;
      var ids = [];
      var topId = active[active.length - 1].id;
      var topActionableId = "";
      for (var n = 0; n < active.length; n++) {
        var an = active[n];
        if (an.color) color = an.color;
        if (an.bold) bold = true;
        if (an.underline) underline = true;
        if (an.strike) strike = true;
        if (an.replace && an.replace.trim()) hasReplace = true;
        if (an.note && an.note.trim()) hasNote = true;
        if (Array.isArray(an.tags) && an.tags.length > 0) hasTags = true;
        if (isActionable(an)) topActionableId = an.id;
        ids.push(an.id);
      }
      if (!color && !bold && !underline && !strike && !hasReplace && !hasNote && !hasTags) continue;
      segments.push({
        start: segStart,
        end: segEnd,
        color: color,
        bold: bold,
        underline: underline,
        strike: strike,
        hasReplace: hasReplace,
        hasNote: hasNote,
        hasTags: hasTags,
        ids: ids,
        topId: topActionableId || topId
      });
    }
    if (!segments.length) return;

    function applyClasses(el, seg) {
      el.classList.add("pts-ann");
      if (seg.color) el.classList.add("ann-bg-" + seg.color);
      if (seg.bold) el.classList.add("ann-bold");
      if (seg.underline) el.classList.add("ann-underline");
      if (seg.strike) el.classList.add("ann-strike");
      if (seg.hasReplace) el.classList.add("ann-has-replace");
      if (seg.hasNote || seg.hasTags) el.classList.add("ann-has-note");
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
      if (u.node.parentNode === scopeEl && !rawText.trim()) {
        continue;
      }
      var frag = document.createDocumentFragment();
      var cursor = u.start;
      for (var sIdx = 0; sIdx < overlapping.length; sIdx++) {
        var sg = overlapping[sIdx];
        var ovStart = Math.max(u.start, sg.start);
        var ovEnd = Math.min(u.end, sg.end);
        if (ovStart > cursor) {
          frag.appendChild(document.createTextNode(rawText.slice(cursor - u.start, ovStart - u.start)));
        }
        var sliceStr = rawText.slice(ovStart - u.start, ovEnd - u.start);
        if (!sliceStr.trim() && u.node.parentNode && u.node.parentNode.tagName === "DIV") {
          frag.appendChild(document.createTextNode(sliceStr));
        } else {
          var mk = document.createElement("mark");
          applyClasses(mk, sg);
          mk.appendChild(document.createTextNode(sliceStr));
          frag.appendChild(mk);
        }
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
    var actionableInScope = list.filter(isActionable).sort(function (a, b) {
      return a.end - b.end;
    });
    actionableInScope.forEach(function (a) {
      var lastEl = null;
      for (var mi = 0; mi < allMarks.length; mi++) {
        var idsAttr = allMarks[mi].getAttribute("data-ann-ids") || "";
        if (idsAttr.split(",").indexOf(a.id) !== -1) {
          lastEl = allMarks[mi];
        }
      }
      if (!lastEl || !lastEl.parentNode) return;

      var isMathDisplay = lastEl.classList.contains("math-display");
      var chipsToInsert = [];

      if (a.strike && isMathDisplay) {
        var sBadge = document.createElement("span");
        sBadge.className = "ann-strike-badge";
        sBadge.setAttribute("data-ann-id", a.id);
        sBadge.title = "点击编辑该公式删除标记";
        sBadge.textContent = "拟删除";
        chipsToInsert.push(sBadge);
      }

      if (a.replace && a.replace.trim()) {
        var repTxt = a.replace.trim();
        var rChip = document.createElement("span");
        rChip.className = "ann-replace-chip";
        rChip.setAttribute("data-ann-id", a.id);
        rChip.title = "建议改为：" + repTxt + "（点击编辑）";
        rChip.textContent = "→ " + (repTxt.length > 26 ? repTxt.slice(0, 26) + "…" : repTxt);
        chipsToInsert.push(rChip);
      }

      if (nMap[a.id]) {
        var chip = document.createElement("sup");
        chip.className = "ann-note-chip";
        chip.setAttribute("data-ann-id", a.id);
        chip.setAttribute("data-note-num", String(nMap[a.id]));
        chip.title = "点击查看/编辑批注 #" + nMap[a.id];
        chip.textContent = "💬" + nMap[a.id];
        chipsToInsert.push(chip);
      } else if (Array.isArray(a.tags) && a.tags.length > 0 && !a.strike && !(a.replace && a.replace.trim())) {
        var tChip = document.createElement("sup");
        tChip.className = "ann-note-chip ann-tag-chip";
        tChip.setAttribute("data-ann-id", a.id);
        tChip.title = "标签：" + a.tags.join(" / ") + "（点击编辑）";
        tChip.textContent = a.tags[0];
        chipsToInsert.push(tChip);
      }

      if (!chipsToInsert.length) return;

      if (isMathDisplay) {
        var sib = lastEl.nextSibling;
        while (sib && sib.nodeType === 3 && !(sib.nodeValue || "").trim()) {
          sib = sib.nextSibling;
        }
        var wrap = (sib && sib.nodeType === 1 && sib.classList.contains("ann-math-chips")) ? sib : null;
        if (!wrap) {
          wrap = document.createElement("div");
          wrap.className = "ann-math-chips";
          lastEl.parentNode.insertBefore(wrap, lastEl.nextSibling);
        }
        chipsToInsert.forEach(function (ch) { wrap.appendChild(ch); });
      } else {
        var anchor = lastEl;
        while (
          anchor.nextSibling &&
          anchor.nextSibling.nodeType === 1 &&
          (anchor.nextSibling.classList.contains("ann-note-chip") ||
            anchor.nextSibling.classList.contains("ann-replace-chip") ||
            anchor.nextSibling.classList.contains("ann-strike-badge"))
        ) {
          anchor = anchor.nextSibling;
        }
        chipsToInsert.forEach(function (ch) {
          anchor.parentNode.insertBefore(ch, anchor.nextSibling);
          anchor = ch;
        });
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

  function hasUnexportedChanges() {
    if (annState.storageQuotaError) return true;
    if (
      annState.annotations.length === 0 &&
      annState.generalComments.length === 0 &&
      (annState.embeddedSavedAt || 0) === 0
    ) {
      return false;
    }
    var baseline = Math.max(annState.embeddedSavedAt || 0, annState.lastExportedAt || 0);
    return annState.savedAt > baseline;
  }

  function updateUnsavedBadge() {
    var pill = document.getElementById("unsaved-pill");
    if (!pill) return;
    if (annState.storageQuotaError) {
      pill.textContent = "未导出（缓存已满）";
      pill.title = "浏览器本地缓存写入失败（可能触及容量上限），请立即导出 AI 修订包或保存含标注 HTML，以免刷新丢失！";
      pill.style.display = "inline-flex";
      return;
    }
    pill.textContent = "未导出";
    pill.title = "存在尚未导出或保存的批注/总评，点击打开标注面板";
    pill.style.display = hasUnexportedChanges() ? "inline-flex" : "none";
  }

  function markExported() {
    var ts = Math.max(Date.now(), annState.savedAt || 0, annState.lastExportedAt || 0);
    annState.lastExportedAt = ts;
    annState.storageQuotaError = false;
    safeStorageSet(ANN_EXPORTED_KEY, String(ts));
    updateUnsavedBadge();
  }

  function persistAnnotations() {
    annState.savedAt = Math.max(
      Date.now(),
      (annState.lastExportedAt || 0) + 1,
      (annState.embeddedSavedAt || 0) + 1,
      (annState.savedAt || 0) + 1
    );
    var payload = {
      version: 2,
      savedAt: annState.savedAt,
      annotations: annState.annotations,
      generalComments: annState.generalComments
    };
    var savedOk = safeStorageSet(ANN_STORAGE_KEY, JSON.stringify(payload));
    annState.storageQuotaError = !savedOk;
    updateUnsavedBadge();
  }

  function saveHtmlString() {
    var payload = {
      version: 2,
      savedAt: annState.savedAt || Date.now(),
      annotations: annState.annotations,
      generalComments: annState.generalComments
    };
    var safeJson = JSON.stringify(payload).replace(/</g, "\\u003c").replace(/>/g, "\\u003e");
    var re = /<script\b[^>]*\bid=["']?pts-saved-annotations["']?[^>]*>[\s\S]*?<\/script>/gi;
    var lastMatch = null;
    var m;
    while ((m = re.exec(INITIAL_HTML_SNAPSHOT)) !== null) {
      lastMatch = m;
    }
    if (!lastMatch) return INITIAL_HTML_SNAPSHOT;
    var fullTag = lastMatch[0];
    var openEnd = fullTag.indexOf(">");
    var closeStart = fullTag.toLowerCase().lastIndexOf("<" + "/script>");
    if (openEnd === -1 || closeStart === -1) return INITIAL_HTML_SNAPSHOT;
    var replaced = fullTag.slice(0, openEnd + 1) + safeJson + fullTag.slice(closeStart);
    return INITIAL_HTML_SNAPSHOT.slice(0, lastMatch.index) + replaced + INITIAL_HTML_SNAPSHOT.slice(lastMatch.index + fullTag.length);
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

  function updateGeneralCommentBadges() {
    var docCount = 0;
    var secCounts = {};
    annState.generalComments.forEach(function (gc) {
      if (gc.level === "doc") docCount += 1;
      else secCounts[String(gc.page)] = (secCounts[String(gc.page)] || 0) + 1;
    });
    var docBadge = document.getElementById("doc-gc-count");
    if (docBadge) {
      docBadge.textContent = String(docCount);
      docBadge.style.display = docCount > 0 ? "inline-block" : "none";
    }
    document.querySelectorAll(".sec-gc-badge").forEach(function (bdg) {
      var pg = bdg.getAttribute("data-gc-badge") || "";
      var cnt = secCounts[pg] || 0;
      bdg.textContent = String(cnt);
      bdg.style.display = cnt > 0 ? "inline-block" : "none";
    });
  }

  function renderAllAnnotations() {
    var noteMap = getNotedOrderMap();
    document.querySelectorAll("[data-ann-scope]").forEach(function (el) {
      renderScopeAnnotations(el, noteMap);
    });
    updateGeneralCommentBadges();
    updateUnsavedBadge();
    renderAnnotationDrawer();
  }

  var popoverEl = document.getElementById("ann-popover");
  var popNotePreviewEl = document.getElementById("ann-pop-note-preview");
  var tagPickerEl = document.getElementById("ann-tag-picker");
  var replaceInputEl = document.getElementById("ann-replace-input");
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
  var annIncludeHlChk = document.getElementById("ann-export-include-hl");
  var unsavedPillEl = document.getElementById("unsaved-pill");

  var gcBackdrop = document.getElementById("gc-backdrop");
  var gcModalTitle = document.getElementById("gc-modal-title");
  var gcCloseBtn = document.getElementById("btn-gc-close");
  var gcExistingList = document.getElementById("gc-existing-list");
  var gcTagPicker = document.getElementById("gc-tag-picker");
  var gcNoteInput = document.getElementById("gc-note-input");
  var gcCancelBtn = document.getElementById("btn-gc-cancel");
  var gcSaveBtn = document.getElementById("btn-gc-save");
  var docCommentBtn = document.getElementById("btn-doc-comment");

  if (annAutoPopupChk) {
    annAutoPopupChk.checked = annState.autoPopup;
    annAutoPopupChk.addEventListener("change", function () {
      annState.autoPopup = !!annAutoPopupChk.checked;
      safeStorageSet(ANN_POPUP_KEY, annState.autoPopup ? "1" : "0");
      if (!annState.autoPopup) hidePopover();
    });
  }

  if (annIncludeHlChk) {
    annIncludeHlChk.checked = annState.includeHighlightsInExport;
    annIncludeHlChk.addEventListener("change", function () {
      annState.includeHighlightsInExport = !!annIncludeHlChk.checked;
    });
  }

  function setAnnDrawerOpen(open) {
    document.body.classList.toggle("ann-open", open);
    if (annDrawerToggle) annDrawerToggle.classList.toggle("active", open);
  }
  if (annDrawerToggle) annDrawerToggle.addEventListener("click", function () {
    setAnnDrawerOpen(!document.body.classList.contains("ann-open"));
  });
  if (unsavedPillEl) unsavedPillEl.addEventListener("click", function () {
    setAnnDrawerOpen(true);
  });
  if (annDrawerClose) annDrawerClose.addEventListener("click", function () { setAnnDrawerOpen(false); });
  if (annBackdrop) annBackdrop.addEventListener("click", function () { setAnnDrawerOpen(false); });

  function syncTagPickerUI(container, activeTags) {
    if (!container) return;
    container.querySelectorAll(".ann-tag-btn").forEach(function (btn) {
      var t = btn.getAttribute("data-ann-tag") || "";
      btn.classList.toggle("active", activeTags.indexOf(t) !== -1);
    });
  }

  if (tagPickerEl) {
    tagPickerEl.addEventListener("click", function (e) {
      var btn = e.target.closest(".ann-tag-btn");
      if (!btn) return;
      var t = btn.getAttribute("data-ann-tag") || "";
      if (!t) return;
      var idx = annState.editorTags.indexOf(t);
      if (idx === -1) annState.editorTags.push(t);
      else annState.editorTags.splice(idx, 1);
      syncTagPickerUI(tagPickerEl, annState.editorTags);
    });
  }

  if (gcTagPicker) {
    gcTagPicker.addEventListener("click", function (e) {
      var btn = e.target.closest(".ann-tag-btn");
      if (!btn) return;
      var t = btn.getAttribute("data-ann-tag") || "";
      if (!t) return;
      var idx = annState.gcTags.indexOf(t);
      if (idx === -1) annState.gcTags.push(t);
      else annState.gcTags.splice(idx, 1);
      syncTagPickerUI(gcTagPicker, annState.gcTags);
    });
  }

  function buildPopoverPreviewText(ann) {
    if (!ann) return "";
    var parts = [];
    if (Array.isArray(ann.tags) && ann.tags.length) parts.push("标签：" + ann.tags.join(" / "));
    if (ann.strike) parts.push("【拟删除】");
    if (ann.replace && ann.replace.trim()) parts.push("建议改为：" + ann.replace.trim());
    if (ann.note && ann.note.trim()) parts.push("批注：" + ann.note.trim());
    return parts.join("\n");
  }

  function updatePopoverButtons(ann) {
    if (!popoverEl) return;
    var isEditing = !!(annState.noteEditingId || annState.draftSel);
    var activeColor = isEditing ? (annState.editorColor || "") : (ann ? (ann.color || "") : "");
    popoverEl.querySelectorAll(".ann-swatch").forEach(function (btn) {
      btn.classList.toggle("active", !!(activeColor && activeColor === btn.getAttribute("data-ann-color")));
    });
    var bBtn = popoverEl.querySelector('[data-ann-toggle="bold"]');
    var uBtn = popoverEl.querySelector('[data-ann-toggle="underline"]');
    var sBtn = popoverEl.querySelector('[data-ann-toggle="strike"]');
    var rBtn = popoverEl.querySelector('[data-ann-action="replace"]');
    var nBtn = popoverEl.querySelector('[data-ann-action="note"]');
    if (bBtn) bBtn.classList.toggle("active", isEditing ? !!annState.editorBold : !!(ann && ann.bold));
    if (uBtn) uBtn.classList.toggle("active", isEditing ? !!annState.editorUnderline : !!(ann && ann.underline));
    var strikeActive = isEditing ? !!annState.editorStrike : !!(ann && ann.strike);
    if (sBtn) sBtn.classList.toggle("active", strikeActive);
    var hasRep = isEditing
      ? !!(replaceInputEl && replaceInputEl.value.trim())
      : !!(ann && ann.replace && ann.replace.trim());
    var hasNote = !!(ann && ann.note && ann.note.trim());
    if (rBtn) rBtn.classList.toggle("active", hasRep);
    if (nBtn) nBtn.classList.toggle("active", hasNote || isEditing);
    if (popNotePreviewEl) {
      var prev = buildPopoverPreviewText(ann);
      popNotePreviewEl.textContent = prev;
      popoverEl.classList.toggle("has-note-preview", !!prev);
    }
  }

  function positionPopover(rect) {
    if (!popoverEl || !rect) return;
    popoverEl.classList.add("open");
    var popW = popoverEl.offsetWidth || 340;
    var popH = popoverEl.offsetHeight || 44;
    var left = rect.left + (rect.width - popW) / 2;
    left = Math.max(8, Math.min(left, window.innerWidth - popW - 8));
    var top = rect.top - popH - 10;
    if (top < 96) {
      top = Math.min(window.innerHeight - popH - 8, rect.bottom + 10);
    }
    if (top < 8) top = 8;
    popoverEl.style.left = Math.round(left) + "px";
    popoverEl.style.top = Math.round(top) + "px";
  }

  function resetEditorDraftState() {
    annState.noteEditingId = null;
    annState.draftSel = null;
    annState.editorTags = [];
    annState.editorColor = "";
    annState.editorBold = false;
    annState.editorUnderline = false;
    annState.editorStrike = false;
  }

  function closeNoteEditor() {
    resetEditorDraftState();
    if (popoverEl) popoverEl.classList.remove("note-editing");
    var cur = annState.activeMarkId ? findAnnById(annState.activeMarkId) : null;
    updatePopoverButtons(cur);
  }

  function hidePopover() {
    resetEditorDraftState();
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

  function openRevisionEditorForDraft(selInfo, anchorRect, focusField) {
    if (!selInfo || !popoverEl || !noteInputEl) return;
    hideTooltip();
    annState.activeMarkId = null;
    annState.noteEditingId = null;
    annState.draftSel = Object.assign({}, selInfo);
    annState.editorTags = [];
    annState.editorColor = "";
    annState.editorBold = false;
    annState.editorUnderline = false;
    annState.editorStrike = false;
    if (replaceInputEl) replaceInputEl.value = "";
    noteInputEl.value = "";
    syncTagPickerUI(tagPickerEl, annState.editorTags);
    if (noteDelBtn) noteDelBtn.style.display = "none";
    popoverEl.classList.add("note-editing");
    updatePopoverButtons(null);
    if (anchorRect) positionPopover(anchorRect);
    else popoverEl.classList.add("open");
    setTimeout(function () {
      try {
        var targetInput = (focusField === "replace" && replaceInputEl) ? replaceInputEl : noteInputEl;
        targetInput.focus();
      } catch (e) {}
    }, 0);
  }

  function openNoteEditor(annId, anchorRect, focusField) {
    var ann = findAnnById(annId);
    if (!ann || !popoverEl || !noteInputEl) return;
    hideTooltip();
    annState.pendingSel = null;
    annState.draftSel = null;
    annState.activeMarkId = ann.id;
    annState.noteEditingId = ann.id;
    annState.editorTags = normTags(ann.tags);
    annState.editorColor = ann.color || "";
    annState.editorBold = !!ann.bold;
    annState.editorUnderline = !!ann.underline;
    annState.editorStrike = !!ann.strike;
    if (replaceInputEl) replaceInputEl.value = ann.replace || "";
    noteInputEl.value = ann.note || "";
    syncTagPickerUI(tagPickerEl, annState.editorTags);
    if (noteDelBtn) {
      noteDelBtn.style.display = isActionable(ann) ? "" : "none";
    }
    popoverEl.classList.add("note-editing");
    updatePopoverButtons(ann);

    var rect = anchorRect;
    if (!rect) {
      var scopeEl = findScopeEl(ann.scope);
      var markEl = findMarkEl(scopeEl, ann.id);
      if (markEl) rect = markEl.getBoundingClientRect();
    }
    if (rect) positionPopover(rect);
    else popoverEl.classList.add("open");
    setTimeout(function () {
      try {
        var targetInput = (focusField === "replace" && replaceInputEl) ? replaceInputEl : noteInputEl;
        targetInput.focus();
        var len = targetInput.value.length;
        if (targetInput.setSelectionRange) targetInput.setSelectionRange(len, len);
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
    var scopeEl = findScopeEl(scope);
    var unitsInfo = scopeEl ? collectScopeUnits(scopeEl) : null;
    var nextList = [];
    var changed = false;
    var nowTs = Date.now();
    annState.annotations.forEach(function (a) {
      if (a.scope !== scope || a.end <= start || a.start >= end) {
        nextList.push(a);
        return;
      }
      changed = true;
      var hasLeft = a.start < start;
      var hasRight = a.end > end;
      if (hasLeft) {
        var leftPair = unitsInfo ? resolvePairAndKind(scopeEl, unitsInfo, a.start, start) : null;
        var leftCopy = Object.assign({}, a, {
          end: start,
          quote: unitsInfo ? buildQuoteFromUnits(unitsInfo.units, a.start, start) : a.quote,
          context: unitsInfo ? buildContextFromUnits(unitsInfo.units, unitsInfo.totalLen, a.start, start) : (a.context || ""),
          pairId: leftPair ? leftPair.pairId : a.pairId,
          pairIds: leftPair ? leftPair.pairIds : a.pairIds,
          blockKind: leftPair ? leftPair.blockKind : a.blockKind,
          pairEn: leftPair ? leftPair.pairEn : a.pairEn,
          pairCn: leftPair ? leftPair.pairCn : a.pairCn,
          updatedAt: nowTs
        });
        if (hasVisualOrAction(leftCopy)) nextList.push(leftCopy);
      }
      if (hasRight) {
        var rightPair = unitsInfo ? resolvePairAndKind(scopeEl, unitsInfo, end, a.end) : null;
        var rightHead = scopeEl ? findNearestSectionHeadings(scopeEl, end) : null;
        // 若发生中间切分（左右两段均存活），右段不复制 note / replace / tags，避免修订指令重复
        var rightCopy = Object.assign({}, a, {
          id: makeAnnId(),
          start: end,
          quote: unitsInfo ? buildQuoteFromUnits(unitsInfo.units, end, a.end) : a.quote,
          context: unitsInfo ? buildContextFromUnits(unitsInfo.units, unitsInfo.totalLen, end, a.end) : (a.context || ""),
          section: rightHead && rightHead.section ? rightHead.section : a.section,
          topSection: rightHead && rightHead.topSection ? rightHead.topSection : a.topSection,
          pairId: rightPair ? rightPair.pairId : a.pairId,
          pairIds: rightPair ? rightPair.pairIds : a.pairIds,
          blockKind: rightPair ? rightPair.blockKind : a.blockKind,
          pairEn: rightPair ? rightPair.pairEn : a.pairEn,
          pairCn: rightPair ? rightPair.pairCn : a.pairCn,
          updatedAt: nowTs
        });
        if (hasLeft) {
          rightCopy.note = "";
          rightCopy.replace = "";
          rightCopy.tags = [];
        }
        if (hasVisualOrAction(rightCopy)) nextList.push(rightCopy);
      }
    });
    if (changed) {
      annState.annotations = nextList;
      persistAnnotations();
      renderAllAnnotations();
    }
  }

  function rangeIoU(s1, e1, s2, e2) {
    var inter = Math.max(0, Math.min(e1, e2) - Math.max(s1, s2));
    var uni = Math.max(e1, e2) - Math.min(s1, s2);
    return uni > 0 ? inter / uni : 0;
  }

  function applyAnnotationRange(opts, interactive) {
    var scopeId = opts.scope;
    var scopeEl = findScopeEl(scopeId);
    if (!scopeEl) return null;
    var info = collectScopeUnits(scopeEl);
    var start = Math.max(0, Math.min(opts.start || 0, info.totalLen));
    var end = Math.max(0, Math.min(opts.end || 0, info.totalLen));
    if (end <= start) return null;

    var color = ANN_COLORS.indexOf(opts.color || "") !== -1 ? opts.color : "";
    var bold = !!opts.bold;
    var underline = !!opts.underline;
    var strike = !!opts.strike;
    var replace = typeof opts.replace === "string" ? opts.replace.trim() : "";
    var note = typeof opts.note === "string" ? opts.note.trim() : "";
    var tags = normTags(opts.tags);
    var candidate = { color: color, bold: bold, underline: underline, strike: strike, replace: replace, note: note, tags: tags };
    if (!hasVisualOrAction(candidate)) return null;

    var pageVal = parseInt(scopeEl.getAttribute("data-ann-page") || "0", 10);
    var sideVal = scopeEl.getAttribute("data-ann-side") || "cn";
    var quote = (opts.quote || "").trim() || buildQuoteFromUnits(info.units, start, end);
    var context = (opts.context || "").trim() || buildContextFromUnits(info.units, info.totalLen, start, end);
    var secInfo = findNearestSectionHeadings(scopeEl, start);
    var section = (opts.section || "").trim() || secInfo.section;
    var topSection = (opts.topSection || "").trim() || secInfo.topSection;
    var pairInfo = resolvePairAndKind(scopeEl, info, start, end);
    var now = Date.now();

    // 重叠去重：完全同起止则就地合并；同类型纯阅读高亮高度重合（IoU>=0.85）则去重，不吞外层高亮或修订项
    var candidateActionable = isActionable(candidate);
    for (var i = annState.annotations.length - 1; i >= 0; i--) {
      var ex = annState.annotations[i];
      if (ex.scope !== scopeId) continue;
      var exact = (ex.start === start && ex.end === end);
      var nearPureHl = (
        !exact &&
        !candidateActionable &&
        !isActionable(ex) &&
        rangeIoU(ex.start, ex.end, start, end) >= 0.85 &&
        ((color && ex.color) || (bold && ex.bold) || (underline && ex.underline))
      );
      if (exact || nearPureHl) {
        if (color) ex.color = color;
        if (bold) ex.bold = true;
        if (underline) ex.underline = true;
        if (strike) ex.strike = true;
        if (replace) ex.replace = replace;
        if (note) ex.note = note;
        if (tags.length) ex.tags = normTags((ex.tags || []).concat(tags));
        if (nearPureHl) {
          ex.start = Math.min(ex.start, start);
          ex.end = Math.max(ex.end, end);
          ex.quote = buildQuoteFromUnits(info.units, ex.start, ex.end);
          ex.context = buildContextFromUnits(info.units, info.totalLen, ex.start, ex.end);
        }
        ex.section = ex.section || section;
        ex.topSection = ex.topSection || topSection;
        ex.pairId = ex.pairId || pairInfo.pairId;
        ex.pairIds = (ex.pairIds && ex.pairIds.length) ? ex.pairIds : pairInfo.pairIds;
        ex.blockKind = ex.blockKind || pairInfo.blockKind;
        ex.pairEn = ex.pairEn || pairInfo.pairEn;
        ex.pairCn = ex.pairCn || pairInfo.pairCn;
        ex.updatedAt = now;
        annState.lastAppliedId = ex.id;
        persistAnnotations();
        renderAllAnnotations();
        if (interactive) restoreLogicalSelection(scopeEl, ex.start, ex.end);
        return ex;
      }
    }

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
      strike: strike,
      replace: replace,
      note: note,
      tags: tags,
      section: section,
      topSection: topSection,
      blockKind: pairInfo.blockKind,
      pairId: pairInfo.pairId,
      pairIds: pairInfo.pairIds,
      pairEn: pairInfo.pairEn,
      pairCn: pairInfo.pairCn,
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

  function setAnnotationRevision(id, patch) {
    var ann = findAnnById(id);
    if (!ann) return null;
    if (patch && typeof patch.color === "string") {
      ann.color = ANN_COLORS.indexOf(patch.color) !== -1 ? patch.color : "";
    }
    if (patch && typeof patch.bold === "boolean") ann.bold = patch.bold;
    if (patch && typeof patch.underline === "boolean") ann.underline = patch.underline;
    if (patch && typeof patch.note === "string") ann.note = patch.note.trim();
    if (patch && typeof patch.replace === "string") ann.replace = patch.replace.trim();
    if (patch && typeof patch.strike === "boolean") ann.strike = patch.strike;
    if (patch && Array.isArray(patch.tags)) ann.tags = normTags(patch.tags);
    ann.updatedAt = Date.now();
    if (!hasVisualOrAction(ann)) {
      removeAnnById(ann.id);
      return null;
    }
    persistAnnotations();
    renderAllAnnotations();
    return ann;
  }

  function setAnnotationNote(id, noteText) {
    return setAnnotationRevision(id, { note: typeof noteText === "string" ? noteText : "" });
  }

  function saveRevisionFromEditor() {
    if (!noteInputEl) return;
    var repVal = replaceInputEl ? replaceInputEl.value.trim() : "";
    var noteVal = noteInputEl.value.trim();
    var tagsVal = normTags(annState.editorTags);
    var colorVal = annState.editorColor || "";
    var boldVal = !!annState.editorBold;
    var underlineVal = !!annState.editorUnderline;
    var strikeVal = !!annState.editorStrike;

    if (annState.noteEditingId) {
      var id = annState.noteEditingId;
      setAnnotationRevision(id, {
        color: colorVal,
        bold: boldVal,
        underline: underlineVal,
        strike: strikeVal,
        replace: repVal,
        note: noteVal,
        tags: tagsVal
      });
      hidePopover();
      return;
    }

    if (annState.draftSel) {
      var ds = annState.draftSel;
      if (!colorVal && !boldVal && !underlineVal && !strikeVal && !repVal && !noteVal && !tagsVal.length) {
        hidePopover();
        return;
      }
      applyAnnotationRange({
        scope: ds.scope,
        start: ds.start,
        end: ds.end,
        quote: ds.quote,
        color: colorVal,
        bold: boldVal,
        underline: underlineVal,
        strike: strikeVal,
        replace: repVal,
        note: noteVal,
        tags: tagsVal
      }, false);
      hidePopover();
    }
  }

  if (noteSaveBtn) {
    noteSaveBtn.addEventListener("click", function () { saveRevisionFromEditor(); });
  }
  if (noteCancelBtn) {
    noteCancelBtn.addEventListener("click", function () {
      if (annState.draftSel) {
        hidePopover();
      } else {
        closeNoteEditor();
      }
    });
  }
  if (noteDelBtn) {
    noteDelBtn.addEventListener("click", function () {
      if (!annState.noteEditingId) return;
      var res = setAnnotationRevision(annState.noteEditingId, {
        strike: false,
        replace: "",
        note: "",
        tags: []
      });
      if (!res) hidePopover();
      else closeNoteEditor();
    });
  }
  function bindEditorKeydown(el) {
    if (!el) return;
    el.addEventListener("keydown", function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        saveRevisionFromEditor();
      } else if (e.key === "Escape") {
        e.preventDefault();
        if (noteCancelBtn) noteCancelBtn.click();
      }
    });
  }
  bindEditorKeydown(noteInputEl);
  bindEditorKeydown(replaceInputEl);

  // 章节/全文总评逻辑
  function findGcById(id) {
    for (var i = 0; i < annState.generalComments.length; i++) {
      if (annState.generalComments[i].id === id) return annState.generalComments[i];
    }
    return null;
  }

  function addGeneralComment(opts) {
    var note = opts && typeof opts.note === "string" ? opts.note.trim() : "";
    var tags = normTags(opts && opts.tags);
    if (!note && !tags.length) return null;
    var lvl = opts && opts.level === "section" ? "section" : "doc";
    var pg = lvl === "section" ? (parseInt(opts.page || "0", 10) || 0) : 0;
    var locLabel = (opts && opts.locationLabel) ? String(opts.locationLabel) : (lvl === "doc" ? "全文" : formatLocLabel(pg));
    var secTxt = (opts && typeof opts.section === "string") ? opts.section.trim() : "";
    if (!secTxt && lvl === "section" && pg > 0) {
      var card = document.getElementById("page-" + pg);
      var firstH = card ? card.querySelector(".pane-right h1, .pane-right h2, .pane-right h3") : null;
      if (firstH) secTxt = extractInlineReadable(firstH).replace(/\s+/g, " ").trim();
    }
    var now = Date.now();
    var rec = {
      id: makeGcId(),
      level: lvl,
      page: pg,
      locationLabel: locLabel,
      section: secTxt,
      tags: tags,
      note: note,
      createdAt: now,
      updatedAt: now
    };
    annState.generalComments.push(rec);
    persistAnnotations();
    renderAllAnnotations();
    return rec;
  }

  function removeGeneralComment(id) {
    var before = annState.generalComments.length;
    annState.generalComments = annState.generalComments.filter(function (g) { return g.id !== id; });
    if (annState.generalComments.length !== before) {
      persistAnnotations();
      renderAllAnnotations();
    }
  }

  function renderGcModalList() {
    if (!gcExistingList) return;
    var items = annState.generalComments.filter(function (g) {
      if (annState.gcModalLevel === "doc") return g.level === "doc";
      return g.level === "section" && g.page === annState.gcModalPage;
    });
    gcExistingList.innerHTML = "";
    if (!items.length) {
      var emp = document.createElement("p");
      emp.className = "empty-note";
      emp.textContent = "暂无已保存总评，可在下方输入宏观修改意见。";
      gcExistingList.appendChild(emp);
      return;
    }
    items.forEach(function (g) {
      var box = document.createElement("div");
      box.className = "gc-existing-item";
      var hd = document.createElement("div");
      hd.className = "gc-existing-head";
      var left = document.createElement("span");
      left.textContent = g.tags.length ? ("标签：" + g.tags.join(" / ")) : "总评";
      var acts = document.createElement("span");
      acts.className = "ann-item-actions";
      var eb = document.createElement("button");
      eb.type = "button";
      eb.className = "ann-item-edit";
      eb.textContent = "编辑";
      eb.addEventListener("click", function () {
        annState.gcEditId = g.id;
        annState.gcTags = normTags(g.tags);
        syncTagPickerUI(gcTagPicker, annState.gcTags);
        if (gcNoteInput) {
          gcNoteInput.value = g.note || "";
          gcNoteInput.focus();
        }
      });
      var db = document.createElement("button");
      db.type = "button";
      db.className = "ann-item-del";
      db.textContent = "×";
      db.title = "删除此总评";
      db.addEventListener("click", function () {
        if (annState.gcEditId === g.id) annState.gcEditId = null;
        removeGeneralComment(g.id);
        renderGcModalList();
      });
      acts.appendChild(eb);
      acts.appendChild(db);
      hd.appendChild(left);
      hd.appendChild(acts);
      var bd = document.createElement("div");
      bd.style.whiteSpace = "pre-wrap";
      bd.textContent = g.note || "（仅标签）";
      box.appendChild(hd);
      box.appendChild(bd);
      gcExistingList.appendChild(box);
    });
  }

  function openGcModal(level, page, editId) {
    if (!gcBackdrop) return;
    hidePopover();
    hideTooltip();
    annState.gcModalLevel = level === "section" ? "section" : "doc";
    annState.gcModalPage = annState.gcModalLevel === "section" ? (parseInt(page || "0", 10) || 0) : 0;
    annState.gcEditId = editId || null;
    if (gcModalTitle) {
      gcModalTitle.textContent = annState.gcModalLevel === "doc"
        ? "全文总评（宏观修改意见）"
        : (formatLocLabel(annState.gcModalPage) + (isPaged ? " · 本页总评" : " · 章节总评"));
    }
    var editObj = editId ? findGcById(editId) : null;
    annState.gcTags = editObj ? normTags(editObj.tags) : [];
    syncTagPickerUI(gcTagPicker, annState.gcTags);
    if (gcNoteInput) gcNoteInput.value = editObj ? (editObj.note || "") : "";
    renderGcModalList();
    gcBackdrop.classList.add("open");
    setTimeout(function () {
      if (gcNoteInput) gcNoteInput.focus();
    }, 0);
  }

  function closeGcModal() {
    if (gcBackdrop) gcBackdrop.classList.remove("open");
    annState.gcEditId = null;
    annState.gcTags = [];
  }

  function saveGcFromModal() {
    if (!gcNoteInput) return;
    var note = gcNoteInput.value.trim();
    var tags = normTags(annState.gcTags);
    if (!note && !tags.length) {
      closeGcModal();
      return;
    }
    if (annState.gcEditId) {
      var ex = findGcById(annState.gcEditId);
      if (ex) {
        ex.note = note;
        ex.tags = tags;
        ex.updatedAt = Date.now();
        persistAnnotations();
        renderAllAnnotations();
      }
      annState.gcEditId = null;
    } else {
      addGeneralComment({
        level: annState.gcModalLevel,
        page: annState.gcModalPage,
        tags: tags,
        note: note
      });
    }
    annState.gcTags = [];
    syncTagPickerUI(gcTagPicker, []);
    gcNoteInput.value = "";
    renderGcModalList();
  }

  if (docCommentBtn) {
    docCommentBtn.addEventListener("click", function () { openGcModal("doc", 0); });
  }
  document.querySelectorAll(".btn-sec-comment").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var pg = parseInt(btn.getAttribute("data-gc-page") || "0", 10);
      openGcModal("section", pg);
    });
  });
  if (gcCloseBtn) gcCloseBtn.addEventListener("click", closeGcModal);
  if (gcCancelBtn) gcCancelBtn.addEventListener("click", closeGcModal);
  if (gcSaveBtn) gcSaveBtn.addEventListener("click", saveGcFromModal);
  if (gcBackdrop) {
    gcBackdrop.addEventListener("click", function (e) {
      if (e.target === gcBackdrop) closeGcModal();
    });
  }
  if (gcNoteInput) {
    gcNoteInput.addEventListener("keydown", function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        saveGcFromModal();
      } else if (e.key === "Escape") {
        e.preventDefault();
        closeGcModal();
      }
    });
  }

  function handlePopoverAction(kind, val) {
    var editorOpen = !!(annState.draftSel || annState.noteEditingId);

    if (kind === "note" || kind === "replace") {
      var focusField = kind === "replace" ? "replace" : "note";
      // 编辑器已处于打开状态（草稿态或编辑已有标注）：直接聚焦目标输入框，绝不清空未保存内容
      if (editorOpen) {
        var targetIn = (focusField === "replace" && replaceInputEl) ? replaceInputEl : noteInputEl;
        if (targetIn) {
          try { targetIn.focus(); } catch (e) {}
        }
        return;
      }
      if (annState.activeMarkId) {
        openNoteEditor(annState.activeMarkId, popoverEl.getBoundingClientRect(), focusField);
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
        openNoteEditor(lastNoteTarget.id, rectNote, focusField);
        return;
      }
      // 草稿态打开编辑器，绝不提前写入 annState（根治取消/点外部/Esc 幽灵高亮）
      openRevisionEditorForDraft(selForNote, rectNote || popoverEl.getBoundingClientRect(), focusField);
      return;
    }

    // 编辑器打开期间（草稿态或修订编辑态）：样式/颜色/删除线均暂存至编辑器草稿态，点「保存修订」统一落库
    if (editorOpen) {
      if (kind === "clear") {
        if (annState.noteEditingId) {
          removeAnnById(annState.noteEditingId);
        }
        hidePopover();
        return;
      }
      if (kind === "color") {
        annState.editorColor = annState.editorColor === val ? "" : val;
      } else if (kind === "toggle" && val === "bold") {
        annState.editorBold = !annState.editorBold;
      } else if (kind === "toggle" && val === "underline") {
        annState.editorUnderline = !annState.editorUnderline;
      } else if (kind === "toggle" && val === "strike") {
        annState.editorStrike = !annState.editorStrike;
      }
      updatePopoverButtons(annState.noteEditingId ? findAnnById(annState.noteEditingId) : null);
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
      } else if (kind === "toggle" && val === "strike") {
        cur.strike = !cur.strike;
      }
      cur.updatedAt = Date.now();
      if (!hasVisualOrAction(cur)) {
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
      var scClear = findScopeEl(selInfo.scope);
      if (scClear) restoreLogicalSelection(scClear, selInfo.start, selInfo.end);
      updatePopoverButtons(null);
      return;
    }

    var last = annState.lastAppliedId ? findAnnById(annState.lastAppliedId) : null;
    if (last && last.scope === selInfo.scope && last.start === selInfo.start && last.end === selInfo.end) {
      if (kind === "color") last.color = last.color === val ? "" : val;
      else if (kind === "toggle" && val === "bold") last.bold = !last.bold;
      else if (kind === "toggle" && val === "underline") last.underline = !last.underline;
      else if (kind === "toggle" && val === "strike") last.strike = !last.strike;
      last.updatedAt = Date.now();
      if (!hasVisualOrAction(last)) {
        removeAnnById(last.id);
        annState.lastAppliedId = null;
        updatePopoverButtons(null);
      } else {
        persistAnnotations();
        renderAllAnnotations();
        var scUpd = findScopeEl(last.scope);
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
      underline: kind === "toggle" && val === "underline",
      strike: kind === "toggle" && val === "strike"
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
      else if (act === "note" || act === "replace" || act === "clear") handlePopoverAction(act, "");
    });
  }

  function inspectSelectionForPopover() {
    if (!annState.autoPopup || !window.getSelection) return;
    if (popoverEl && document.activeElement && popoverEl.contains(document.activeElement)) return;
    if (gcBackdrop && gcBackdrop.classList.contains("open")) return;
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
    annState.draftSel = null;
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
    var mk = e.target.closest ? e.target.closest(".pts-ann, sup.ann-note-chip, span.ann-replace-chip, span.ann-strike-badge") : null;
    if (!mk) hidePopover();
  });

  function pickPreferredAnnFromMark(mk) {
    var ids = (mk.getAttribute("data-ann-ids") || mk.getAttribute("data-ann-id") || "").split(",").filter(Boolean);
    for (var i = ids.length - 1; i >= 0; i--) {
      var cand = findAnnById(ids[i]);
      if (cand && isActionable(cand)) return cand;
    }
    var directId = mk.getAttribute("data-ann-id");
    return directId ? findAnnById(directId) : null;
  }

  document.addEventListener("click", function (e) {
    if (popoverEl && popoverEl.contains(e.target)) return;
    var chip = e.target.closest ? e.target.closest("sup.ann-note-chip, span.ann-replace-chip, span.ann-strike-badge") : null;
    if (chip) {
      var chipId = chip.getAttribute("data-ann-id");
      if (chipId && findAnnById(chipId)) {
        var ff = chip.classList.contains("ann-replace-chip") ? "replace" : "note";
        openNoteEditor(chipId, chip.getBoundingClientRect(), ff);
      }
      return;
    }
    var sel = window.getSelection ? window.getSelection() : null;
    if (sel && !sel.isCollapsed) return;
    var mk = e.target.closest ? e.target.closest(".pts-ann") : null;
    if (!mk) return;
    var ann = pickPreferredAnnFromMark(mk);
    if (!ann) return;
    annState.pendingSel = null;
    annState.draftSel = null;
    annState.activeMarkId = ann.id;
    annState.noteEditingId = null;
    if (popoverEl) popoverEl.classList.remove("note-editing");
    updatePopoverButtons(ann);
    positionPopover(mk.getBoundingClientRect());
  });

  document.addEventListener("mouseover", function (e) {
    if (!tooltipEl || (popoverEl && popoverEl.classList.contains("open"))) return;
    var target = e.target.closest ? e.target.closest(
      "sup.ann-note-chip, span.ann-replace-chip, span.ann-strike-badge, .pts-ann.ann-has-note, .pts-ann.ann-has-replace, .pts-ann.ann-strike"
    ) : null;
    if (!target) return;
    var ann = null;
    var directId = target.getAttribute("data-ann-id");
    if (
      target.classList.contains("ann-note-chip") ||
      target.classList.contains("ann-replace-chip") ||
      target.classList.contains("ann-strike-badge")
    ) {
      ann = directId ? findAnnById(directId) : null;
    } else {
      ann = pickPreferredAnnFromMark(target);
    }
    if (!ann || !isActionable(ann)) return;
    var noteMap = getNotedOrderMap();
    var num = noteMap[ann.id] || "";
    tooltipEl.innerHTML = "";
    var hd = document.createElement("div");
    hd.className = "ann-tooltip-head";
    var actText = describeActionTypes(ann).join("+");
    hd.textContent = actText + (num ? " #" + num : "") + (ann.tags.length ? " · [" + ann.tags.join("/") + "]" : "") + "（点击编辑）";
    var body = document.createElement("div");
    body.textContent = buildPopoverPreviewText(ann) || "点击编辑修订";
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
    var fromEl = e.target.closest ? e.target.closest(
      "sup.ann-note-chip, span.ann-replace-chip, span.ann-strike-badge, .pts-ann.ann-has-note, .pts-ann.ann-has-replace, .pts-ann.ann-strike"
    ) : null;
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

    var scopeEl = findScopeEl(ann.scope);
    var targetEl = findMarkEl(scopeEl, ann.id);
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
    var totalCount = annState.annotations.length + annState.generalComments.length;
    if (annCountEl) annCountEl.textContent = String(totalCount);
    if (!annListEl) return;

    var noteMap = getNotedOrderMap();
    var showGcs = (
      annState.filter === "all" ||
      annState.filter === "actionable" ||
      annState.filter === "general"
    );
    var sortedGcs = showGcs ? annState.generalComments.slice().sort(function (a, b) {
      if (a.level !== b.level) return a.level === "doc" ? -1 : 1;
      if (a.page !== b.page) return a.page - b.page;
      return (a.createdAt || 0) - (b.createdAt || 0);
    }) : [];

    var filtered = annState.filter === "general" ? [] : annState.annotations.filter(function (a) {
      if (annState.filter === "all") return true;
      if (annState.filter === "actionable") return isActionable(a);
      if (annState.filter === "noted") return !!(a.note && a.note.trim());
      if (annState.filter === "edit") return !!(a.strike || (a.replace && a.replace.trim()));
      if (annState.filter === "style") return !isActionable(a) && (a.color || a.bold || a.underline);
      return a.color === annState.filter;
    }).slice().sort(function (a, b) {
      if (a.page !== b.page) return a.page - b.page;
      if (a.side !== b.side) return a.side === "en" ? -1 : 1;
      return a.start - b.start;
    });

    annListEl.innerHTML = "";
    if (!sortedGcs.length && !filtered.length) {
      var empty = document.createElement("p");
      empty.className = "empty-note";
      empty.textContent = totalCount
        ? "当前筛选条件下暂无条目。"
        : ("暂无标注或总评，在正文中划词可高亮/标删/替换/批注，或点击顶栏与" + (isPaged ? "各页" : "各节") + "的「总评」添加宏观意见。");
      annListEl.appendChild(empty);
      return;
    }

    if (sortedGcs.length) {
      var gcDiv = document.createElement("div");
      gcDiv.className = "ann-section-divider";
      gcDiv.textContent = "宏观总评（" + sortedGcs.length + "）";
      annListEl.appendChild(gcDiv);

      sortedGcs.forEach(function (g) {
        var card = document.createElement("div");
        card.className = "ann-item ann-gc-card";

        var meta = document.createElement("div");
        meta.className = "ann-item-meta";
        var badges = document.createElement("span");
        badges.className = "ann-item-badges";
        var gTag = document.createElement("span");
        gTag.className = "ann-note-badge";
        gTag.textContent = g.level === "doc" ? "全文总评" : (isPaged ? "本页总评" : "章节总评");
        badges.appendChild(gTag);
        var loc = document.createElement("span");
        loc.textContent = g.level === "doc" ? "全稿范围" : (g.locationLabel || formatLocLabel(g.page));
        badges.appendChild(loc);

        var actions = document.createElement("span");
        actions.className = "ann-item-actions";
        var editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "ann-item-edit";
        editBtn.textContent = "编辑";
        editBtn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          openGcModal(g.level, g.page, g.id);
        });
        var delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "ann-item-del";
        delBtn.title = "删除此总评";
        delBtn.textContent = "×";
        delBtn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          removeGeneralComment(g.id);
        });
        actions.appendChild(editBtn);
        actions.appendChild(delBtn);
        meta.appendChild(badges);
        meta.appendChild(actions);
        card.appendChild(meta);

        if (g.tags && g.tags.length) {
          var tRow = document.createElement("div");
          tRow.className = "ann-item-tags";
          g.tags.forEach(function (tg) {
            var sp = document.createElement("span");
            sp.className = "ann-tag-pill";
            sp.textContent = tg;
            tRow.appendChild(sp);
          });
          card.appendChild(tRow);
        }

        var noteEl = document.createElement("div");
        noteEl.className = "ann-item-note";
        noteEl.textContent = g.note || "（仅标签）";
        card.appendChild(noteEl);

        card.addEventListener("click", function () {
          if (g.level === "section" && g.page > 0) {
            setActivePage(g.page, true);
          } else {
            openGcModal("doc", 0, g.id);
          }
        });
        annListEl.appendChild(card);
      });
    }

    if (filtered.length) {
      if (sortedGcs.length) {
        var inDiv = document.createElement("div");
        inDiv.className = "ann-section-divider";
        inDiv.textContent = "行内标注与修订（" + filtered.length + "）";
        annListEl.appendChild(inDiv);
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
        if (a.strike) {
          var sTag = document.createElement("span");
          sTag.className = "ann-strike-pill";
          sTag.textContent = "拟删除";
          badges.appendChild(sTag);
        }
        if (a.replace && a.replace.trim()) {
          var rTag = document.createElement("span");
          rTag.className = "ann-replace-pill";
          rTag.textContent = "替换";
          badges.appendChild(rTag);
        }
        if (noteMap[a.id]) {
          var nTag = document.createElement("span");
          nTag.className = "ann-note-badge";
          nTag.textContent = "💬#" + noteMap[a.id];
          badges.appendChild(nTag);
        }
        if (a.blockKind && BLOCK_KIND_LABELS[a.blockKind]) {
          var kTag = document.createElement("span");
          kTag.className = "ann-kind-pill";
          kTag.textContent = BLOCK_KIND_LABELS[a.blockKind];
          badges.appendChild(kTag);
        }
        var loc = document.createElement("span");
        loc.textContent = formatLocLabel(a.page) + " · " + (a.side === "en" ? "英" : "中");
        badges.appendChild(loc);

        var actions = document.createElement("span");
        actions.className = "ann-item-actions";

        var editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "ann-item-edit";
        editBtn.textContent = isActionable(a) ? "编辑" : "修订";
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
        if (Array.isArray(a.tags) && a.tags.length) {
          var tRow2 = document.createElement("div");
          tRow2.className = "ann-item-tags";
          a.tags.forEach(function (tg) {
            var sp = document.createElement("span");
            sp.className = "ann-tag-pill";
            sp.textContent = tg;
            tRow2.appendChild(sp);
          });
          card.appendChild(tRow2);
        }
        card.appendChild(quoteEl);
        if (a.replace && a.replace.trim()) {
          var diffEl = document.createElement("div");
          diffEl.className = "ann-item-diff";
          diffEl.textContent = "建议改为 → " + a.replace.trim();
          card.appendChild(diffEl);
        }
        if (a.note && a.note.trim()) {
          var noteEl2 = document.createElement("div");
          noteEl2.className = "ann-item-note";
          noteEl2.textContent = a.note.trim();
          card.appendChild(noteEl2);
        }
        card.addEventListener("click", function () { jumpToAnnotation(a, false); });
        annListEl.appendChild(card);
      });
    }
  }

  function enrichAnnotationForExport(a) {
    var out = normalizeAnnRecord(a);
    var scopeEl = findScopeEl(out.scope);
    if (scopeEl && (!out.pairEn || !out.pairCn || !out.blockKind || !out.topSection)) {
      var info = collectScopeUnits(scopeEl);
      var pInfo = resolvePairAndKind(scopeEl, info, out.start, out.end);
      if (!out.pairId) out.pairId = pInfo.pairId;
      if (!out.pairIds.length) out.pairIds = pInfo.pairIds;
      if (!out.blockKind) out.blockKind = pInfo.blockKind;
      if (!out.pairEn) out.pairEn = pInfo.pairEn;
      if (!out.pairCn) out.pairCn = pInfo.pairCn;
      if (!out.section || !out.topSection) {
        var sInfo = findNearestSectionHeadings(scopeEl, out.start);
        if (!out.section) out.section = sInfo.section;
        if (!out.topSection) out.topSection = sInfo.topSection;
      }
    }
    var locLabel = formatLocLabel(out.page);
    out.locationLabel = locLabel;
    out.matchedSourceSection = matchSectionFile(out.section, out.topSection, locLabel);
    out.actionable = isActionable(out);
    out.actionTypes = describeActionTypes(out);
    return out;
  }

  function buildAiRevisionJson(includeHighlightsOpt) {
    var incHl = (typeof includeHighlightsOpt === "boolean")
      ? includeHighlightsOpt
      : !!annState.includeHighlightsInExport;
    var allEnriched = annState.annotations.slice().sort(function (a, b) {
      if (a.page !== b.page) return a.page - b.page;
      if (a.side !== b.side) return a.side === "en" ? -1 : 1;
      if (a.start !== b.start) return a.start - b.start;
      return (a.createdAt || 0) - (b.createdAt || 0);
    }).map(enrichAnnotationForExport);

    var selectedAnns = incHl ? allEnriched : allEnriched.filter(function (a) { return a.actionable; });
    var filteredOutCount = allEnriched.length - selectedAnns.length;

    var sortedGcs = annState.generalComments.slice().sort(function (a, b) {
      if (a.level !== b.level) return a.level === "doc" ? -1 : 1;
      if (a.page !== b.page) return a.page - b.page;
      return (a.createdAt || 0) - (b.createdAt || 0);
    }).map(function (g) {
      var rec = normalizeGcRecord(g);
      rec.matchedSourceSection = rec.level === "section"
        ? matchSectionFile(rec.section, rec.locationLabel, formatLocLabel(rec.page))
        : "";
      return rec;
    });

    return {
      version: 2,
      docId: docId,
      seriesId: seriesId,
      contentHash: contentHash,
      title: cfg.title || "",
      doi: cfg.doi || "",
      sourcePdf: cfg.sourcePdf || "",
      sourceMd: cfg.sourceMd || "",
      stage: cfg.stage || "",
      paged: isPaged,
      sectionMap: sectionMap,
      sectionLabels: sectionLabels,
      includeHighlights: incHl,
      filteredOutHighlightsCount: filteredOutCount,
      savedAt: annState.savedAt || Date.now(),
      exportedAt: new Date().toISOString(),
      generalComments: sortedGcs,
      annotations: selectedAnns
    };
  }

  function mdQuoteBlock(txt) {
    return String(txt || "").split("\n").map(function (ln) { return "> " + ln; }).join("\n");
  }

  function buildAiRevisionMarkdown(includeHighlightsOpt) {
    var COLOR_NAMES = { yellow: "黄色高亮", blue: "蓝色高亮", red: "红色高亮", green: "绿色高亮" };
    var pack = buildAiRevisionJson(includeHighlightsOpt);
    var sorted = pack.annotations;
    var gcs = pack.generalComments;
    var strikeCnt = sorted.filter(function (a) { return !!a.strike; }).length;
    var repCnt = sorted.filter(function (a) { return !!(a.replace && a.replace.trim()); }).length;
    var noteCnt = sorted.filter(function (a) { return !!(a.note && a.note.trim()); }).length;
    var tagCnt = sorted.filter(function (a) { return Array.isArray(a.tags) && a.tags.length > 0; }).length;

    var scopeDesc = pack.includeHighlights
      ? "全部标注（含纯阅读高亮）"
      : ("仅修订指令（已降噪过滤 " + pack.filteredOutHighlightsCount + " 条纯阅读高亮）");
    var locUnitWord = isPaged ? "页码、章节、上下文定位与中英配对段落" : "节号、章节、上下文定位与中英配对段落";

    var lines = [
      "# AI 修订包：" + (cfg.title || docStem),
      "",
      "- **docId**：`" + docId + "`" + (seriesId ? "（seriesId: `" + seriesId + "` / contentHash: `" + contentHash + "`）" : ""),
      "- **底本 PDF**：" + (cfg.sourcePdf || "未提供"),
      "- **源稿 MD**：" + (cfg.sourceMd || "未提供"),
      "- **所属阶段**：" + (cfg.stage || "未指定"),
      "- **排版模式**：" + (isPaged ? "按页对照 (paged=true)" : "流式分节 (paged=false)"),
      "- **DOI**：" + (cfg.doi || "无"),
      "- **导出范围**：" + scopeDesc,
      "- **修订统计**：宏观总评 " + gcs.length + " 条 · 行内条目 " + sorted.length + " 条（标删 " + strikeCnt + " / 替换 " + repCnt + " / 批注 " + noteCnt + " / 标签 " + tagCnt + "）",
      "- **导出时间**：" + pack.exportedAt,
      "",
      "> 请根据以下每条修订指令的「" + locUnitWord + "、元素类型与分类标签」精确定位源论文对应位置执行修改：",
      ""
    ];

    if (!gcs.length && !sorted.length) {
      if (pack.filteredOutHighlightsCount > 0) {
        lines.push("（当前无可执行修订指令；另有 " + pack.filteredOutHighlightsCount + " 条纯阅读高亮已被默认降噪过滤，可在标注面板勾选「包含纯阅读高亮」后重导。）");
      } else {
        lines.push("（当前尚无任何修订指令或总评。）");
      }
      return lines.join("\n");
    }

    if (gcs.length) {
      lines.push("## 宏观总评（文档级 / 章节级）", "");
      for (var gi = 0; gi < gcs.length; gi++) {
        var g = gcs[gi];
        var gTitle = g.level === "doc" ? "全文总评" : ((g.locationLabel || formatLocLabel(g.page)) + " 总评");
        var gTagStr = g.tags.length ? " · 标签：" + g.tags.join(" / ") : "";
        lines.push("### 总评 #" + (gi + 1) + "（" + gTitle + gTagStr + "）");
        if (g.section) lines.push("- **对应章节**：" + g.section);
        if (g.matchedSourceSection) lines.push("- **匹配源分节**：`" + g.matchedSourceSection + "`");
        lines.push("- **修订意见**：" + (g.note || "（仅标签）"));
        lines.push("");
      }
    }

    var lastPage = null;
    for (var i = 0; i < sorted.length; i++) {
      var a = sorted[i];
      if (a.page !== lastPage) {
        lastPage = a.page;
        lines.push("## " + (a.locationLabel || formatLocLabel(a.page)), "");
      }
      var styles = [];
      if (a.color && COLOR_NAMES[a.color]) styles.push(COLOR_NAMES[a.color]);
      if (a.bold) styles.push("加粗");
      if (a.underline) styles.push("下划线");
      var sideLabel = a.side === "en" ? "英文栏" : "中文栏";
      var actLabel = a.actionTypes.join("+");
      var kindLabel = BLOCK_KIND_LABELS[a.blockKind] || a.blockKind || "正文";
      var tagPart = (a.tags && a.tags.length) ? (" · 标签：" + a.tags.join("/")) : "";
      lines.push(
        "### 修订 #" + (i + 1) + "（" + (a.locationLabel || formatLocLabel(a.page)) +
        " · " + sideLabel + " · 动作：" + actLabel + tagPart + " · 元素：" + kindLabel + "）"
      );
      var secMeta = [];
      if (a.section) secMeta.push("最近标题：" + a.section);
      if (a.topSection && a.topSection !== a.section) secMeta.push("所属主节：" + a.topSection);
      if (secMeta.length) lines.push("- **章节定位**：" + secMeta.join(" | "));
      if (a.matchedSourceSection) lines.push("- **匹配源分节**：`" + a.matchedSourceSection + "`");
      if (a.pairIds && a.pairIds.length > 1) {
        lines.push("- **配对块 ID**：`" + a.pairIds.join("`, `") + "`（元素类型：`" + (a.blockKind || "body") + "`）");
      } else if (a.pairId) {
        lines.push("- **配对块 ID**：`" + a.pairId + "`（元素类型：`" + (a.blockKind || "body") + "`）");
      }
      if (styles.length) lines.push("- **附带样式**：" + styles.join("+"));
      if (a.strike) lines.push("- **删除指令**：建议删除以下选中片段");
      if (a.replace && a.replace.trim()) {
        lines.push("- **原文 → 建议改为**：");
        lines.push("  - 原文：" + (a.quote || "[选区]"));
        lines.push("  - 建议改为：" + a.replace.trim());
      } else {
        lines.push("- **选中文字**：" + (a.quote || "[选区]"));
      }
      if (a.note && a.note.trim()) {
        lines.push("- **修改批注**：" + a.note.trim());
      } else if (!a.actionable) {
        lines.push("- **修改批注**：（纯阅读高亮/样式标记）");
      }
      if (a.pairEn) {
        lines.push("- **完整配对英文原段（pairEn）**：");
        lines.push(mdQuoteBlock(a.pairEn));
      }
      if (a.pairCn) {
        lines.push("- **完整配对中文译段（pairCn）**：");
        lines.push(mdQuoteBlock(a.pairCn));
      }
      if (a.context) lines.push("- **局部上下文**：" + a.context);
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
      markExported();
    });
  }

  var copyAiBtn = document.getElementById("btn-ann-copy-ai");
  if (copyAiBtn) {
    copyAiBtn.addEventListener("click", function () {
      var md = buildAiRevisionMarkdown();
      function flashCopied() {
        markExported();
        var orig = copyAiBtn.textContent;
        copyAiBtn.textContent = "已复制 ✓";
        setTimeout(function () { copyAiBtn.textContent = orig; }, 1800);
      }
      function flashCopyFailed() {
        var orig = copyAiBtn.textContent;
        copyAiBtn.textContent = "复制受限，请点导出";
        copyAiBtn.title = "当前环境禁止剪贴板写入，请改点「导出 AI 修订包 (MD)」或「保存含标注 HTML」";
        setTimeout(function () { copyAiBtn.textContent = orig; }, 2600);
      }
      function fallbackCopy() {
        var ta = document.createElement("textarea");
        ta.value = md;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        var copiedOk = false;
        try { copiedOk = !!document.execCommand("copy"); } catch (e) { copiedOk = false; }
        document.body.removeChild(ta);
        if (copiedOk) {
          flashCopied();
        } else {
          flashCopyFailed();
        }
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
      downloadTextFile(docStem + "_AI修订包.md", buildAiRevisionMarkdown(), "text/markdown;charset=utf-8");
      markExported();
    });
  }

  var exportJsonBtn = document.getElementById("btn-ann-export");
  if (exportJsonBtn) {
    exportJsonBtn.addEventListener("click", function () {
      var payload = buildAiRevisionJson();
      downloadTextFile(docStem + "_annotations.json", JSON.stringify(payload, null, 2), "application/json;charset=utf-8");
      markExported();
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
          var gcList = Array.isArray(parsed && parsed.generalComments) ? parsed.generalComments : [];
          if (!list && !gcList.length) throw new Error("invalid");
          annState.annotations = (list || []).filter(function (a) {
            return a && typeof a.scope === "string" && typeof a.start === "number" && typeof a.end === "number";
          }).map(normalizeAnnRecord);
          annState.generalComments = gcList.filter(function (g) {
            return g && (typeof g.note === "string" || Array.isArray(g.tags));
          }).map(normalizeGcRecord);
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
      var total = annState.annotations.length + annState.generalComments.length;
      if (!total) return;
      if (!window.confirm("确定清空全部 " + annState.annotations.length + " 条标注与 " + annState.generalComments.length + " 条总评吗？")) return;
      annState.annotations = [];
      annState.generalComments = [];
      persistAnnotations();
      renderAllAnnotations();
      hidePopover();
    });
  }

  window.addEventListener("beforeunload", function (e) {
    if (hasUnexportedChanges()) {
      e.preventDefault();
      e.returnValue = "";
    }
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      if (gcBackdrop && gcBackdrop.classList.contains("open")) {
        closeGcModal();
        return;
      }
      if ((annState.noteEditingId || annState.draftSel) &&
          ((noteInputEl && document.activeElement === noteInputEl) ||
           (replaceInputEl && document.activeElement === replaceInputEl))) {
        return;
      }
      hidePopover();
      hideTooltip();
      if (document.body.classList.contains("ann-open")) setAnnDrawerOpen(false);
    }
  });

  // -------------------------------------------------------------------------
  // 上轮修改位置只读视觉参考层（纯客户端叠加，零污染静态正文与本轮批注）
  // -------------------------------------------------------------------------
  var REV_STORAGE_KEY = "pts_rev_visible_" + docId;
  var revData = null;
  try {
    var revEl = document.getElementById("pts-revision-diff");
    if (revEl && revEl.textContent) {
      revData = JSON.parse(revEl.textContent);
    }
  } catch (e) {
    revData = null;
  }

  var revCtrlGroup = document.getElementById("rev-ctrl-group");
  var revToggleBtn = document.getElementById("btn-rev-toggle");
  var revCountEl = document.getElementById("rev-count");
  var revPrevBtn = document.getElementById("btn-rev-prev");
  var revNextBtn = document.getElementById("btn-rev-next");
  var revNavPosEl = document.getElementById("rev-nav-pos");
  var revTooltipEl = document.getElementById("rev-tooltip");

  var revState = {
    enabled: !!(revData && revData.enabled && revData.hasChanges),
    visible: true,
    navTargets: [],
    navIndex: -1,
    seq: 0
  };

  if (revState.enabled) {
    var qRev = qs.get("rev");
    if (qRev === "0" || qRev === "false") {
      revState.visible = false;
    } else if (qRev === "1" || qRev === "true") {
      revState.visible = true;
    } else {
      var savedRev = safeStorageGet(REV_STORAGE_KEY);
      if (savedRev === "0") revState.visible = false;
    }
  }

  function hideRevTooltip() {
    if (revTooltipEl) revTooltipEl.classList.remove("open");
  }

  function setRevVisible(vis, persistFlag) {
    revState.visible = !!vis;
    document.body.classList.toggle("rev-marks-hidden", !revState.visible);
    if (revToggleBtn) {
      revToggleBtn.classList.toggle("active", revState.visible);
      revToggleBtn.title = revState.visible ? "点击隐藏上一次修改位置标记" : "点击显示上一次修改位置标记";
    }
    if (!revState.visible) hideRevTooltip();
    if (persistFlag !== false) {
      safeStorageSet(REV_STORAGE_KEY, revState.visible ? "1" : "0");
    }
    refreshRevNavUI();
  }

  function makeRevTipMeta(kind, oldText, customTip) {
    if (customTip) {
      var headMap = {
        figure_updated: "图表已更新",
        figure_added: "新增图表",
        table_updated: "表格已更新",
        table_added: "新增表格",
        math_updated: "公式已更新",
        math_added: "新增公式"
      };
      return { head: headMap[kind] || "上轮更新", body: customTip };
    }
    if (kind === "delete") {
      return { head: "改前已删", body: oldText || "（已删减片段）" };
    }
    if (kind === "added" || kind === "insert") {
      return { head: "上轮新增", body: "该内容为上一轮修改后新增" };
    }
    if (kind === "prev_anchor") {
      return {
        head: "上轮标注处",
        body: (revData && revData.prevLabel)
          ? "上轮曾标注此位置（本轮文本未变动）"
          : "上轮曾标注此位置（未提供上一版正文对照）"
      };
    }
    return {
      head: "上轮修改 · 改前原文",
      body: oldText || "该片段相对上一版已改写"
    };
  }

  function appendDelMarkerToBlockEnd(blockEl, delNode) {
    if (!blockEl) return;
    if (blockEl.tagName === "FIGURE") {
      var fc = blockEl.querySelector("figcaption");
      if (fc) { fc.appendChild(delNode); return; }
    }
    if (blockEl.tagName === "UL" || blockEl.tagName === "OL") {
      var lis = blockEl.querySelectorAll("li");
      if (lis.length) { lis[lis.length - 1].appendChild(delNode); return; }
    }
    blockEl.appendChild(delNode);
  }

  function renderBlockRevisionEntries(blockEl, scopeId, blockIdx, pageNum, side, entries) {
    if (!blockEl || !entries || !entries.length) return;
    var blockKey = scopeId + "#" + String(blockIdx);
    var info = collectScopeUnits(blockEl);
    var totalLen = info.totalLen;

    var spans = [];
    var dels = [];
    for (var i = 0; i < entries.length; i++) {
      var e = entries[i];
      revState.seq += 1;
      var rid = "rev_" + revState.seq;
      if (e.kind === "delete") {
        dels.push({
          revId: rid,
          pos: Math.max(0, Math.min(e.start || 0, totalLen)),
          kind: "delete",
          oldText: e.oldText || "",
          pairId: e.pairId || ""
        });
      } else {
        var s = Math.max(0, Math.min(e.start || 0, totalLen));
        var en = Math.max(0, Math.min(e.end || 0, totalLen));
        if (en > s) {
          spans.push({
            revId: rid,
            start: s,
            end: en,
            kind: e.kind || "replace",
            oldText: e.oldText || "",
            pairId: e.pairId || ""
          });
        }
      }
    }

    function createDelEl(d) {
      var sp = document.createElement("span");
      sp.className = "pts-rev-del";
      sp.textContent = "▾";
      sp.setAttribute("data-rev-id", d.revId);
      sp.setAttribute("data-rev-bkey", blockKey);
      sp.setAttribute("data-rev-kind", "delete");
      sp.setAttribute("data-rev-old", d.oldText);
      sp.setAttribute("data-rev-page", String(pageNum));
      sp.setAttribute("data-rev-side", side);
      if (d.pairId) sp.setAttribute("data-rev-pair", d.pairId);
      return sp;
    }

    function setRevAttrs(el, spItem) {
      el.classList.add("pts-rev-mark");
      if (spItem.kind === "prev_anchor") el.classList.add("pts-rev-anchor");
      el.setAttribute("data-rev-id", spItem.revId);
      el.setAttribute("data-rev-bkey", blockKey);
      el.setAttribute("data-rev-kind", spItem.kind);
      if (spItem.oldText) el.setAttribute("data-rev-old", spItem.oldText);
      el.setAttribute("data-rev-page", String(pageNum));
      el.setAttribute("data-rev-side", side);
      if (spItem.pairId) el.setAttribute("data-rev-pair", spItem.pairId);
    }

    var insertedDelIds = {};
    for (var ui = 0; ui < info.units.length; ui++) {
      var u = info.units[ui];
      var ovSpans = spans.filter(function (sg) { return sg.start < u.end && sg.end > u.start; });
      var unitDels = dels.filter(function (d) {
        if (insertedDelIds[d.revId]) return false;
        return d.pos >= u.start && (d.pos < u.end || (ui === info.units.length - 1 && d.pos === u.end));
      });
      if (!ovSpans.length && !unitDels.length) continue;

      if (u.type === "math") {
        if (ovSpans.length) {
          setRevAttrs(u.el, ovSpans[0]);
        }
        for (var md = 0; md < unitDels.length; md++) {
          insertedDelIds[unitDels[md].revId] = true;
          var delElM = createDelEl(unitDels[md]);
          if (unitDels[md].pos <= u.start && u.el.parentNode) {
            u.el.parentNode.insertBefore(delElM, u.el);
          } else if (u.el.parentNode) {
            u.el.parentNode.insertBefore(delElM, u.el.nextSibling);
          }
        }
        continue;
      }

      var rawTxt = u.node.nodeValue || "";
      if (!u.node.parentNode) continue;
      var cutsMap = {};
      cutsMap[u.start] = true;
      cutsMap[u.end] = true;
      ovSpans.forEach(function (sg) {
        cutsMap[Math.max(u.start, sg.start)] = true;
        cutsMap[Math.min(u.end, sg.end)] = true;
      });
      unitDels.forEach(function (d) {
        cutsMap[Math.max(u.start, Math.min(u.end, d.pos))] = true;
      });
      var cuts = Object.keys(cutsMap).map(function (k) { return parseInt(k, 10); }).sort(function (a, b) { return a - b; });

      var frag = document.createDocumentFragment();
      for (var ci = 0; ci < cuts.length; ci++) {
        var cPos = cuts[ci];
        for (var di = 0; di < unitDels.length; di++) {
          if (!insertedDelIds[unitDels[di].revId] && unitDels[di].pos === cPos) {
            insertedDelIds[unitDels[di].revId] = true;
            frag.appendChild(createDelEl(unitDels[di]));
          }
        }
        if (ci >= cuts.length - 1) break;
        var segS = cPos;
        var segE = cuts[ci + 1];
        if (segE <= segS) continue;
        var sliceStr = rawTxt.slice(segS - u.start, segE - u.start);
        var activeSp = null;
        for (var si = 0; si < ovSpans.length; si++) {
          if (ovSpans[si].start <= segS && ovSpans[si].end >= segE) {
            activeSp = ovSpans[si];
            break;
          }
        }
        if (activeSp && sliceStr.length > 0) {
          var mk = document.createElement("span");
          setRevAttrs(mk, activeSp);
          mk.appendChild(document.createTextNode(sliceStr));
          frag.appendChild(mk);
        } else {
          frag.appendChild(document.createTextNode(sliceStr));
        }
      }
      u.node.parentNode.replaceChild(frag, u.node);
    }

    // 兜底：若存在落在块尾或空块内的删除微标
    dels.forEach(function (d) {
      if (!insertedDelIds[d.revId]) {
        insertedDelIds[d.revId] = true;
        appendDelMarkerToBlockEnd(blockEl, createDelEl(d));
      }
    });
  }

  function renderAllRevisionMarks() {
    if (!revState.enabled || !revData) return;

    // 1. 渲染行内下划线与删减微标
    var scopesMap = revData.scopes || {};
    Object.keys(scopesMap).forEach(function (scopeId) {
      var scopeEl = findScopeEl(scopeId);
      if (!scopeEl) return;
      var pageNum = parseInt(scopeEl.getAttribute("data-ann-page") || "0", 10) || 0;
      var side = scopeEl.getAttribute("data-ann-side") || (/-en$/.test(scopeId) ? "en" : "cn");
      var list = scopesMap[scopeId] || [];
      var byBlock = {};
      list.forEach(function (entry) {
        var bi = entry.blockIdx;
        if (typeof bi !== "number" || bi < 0) return;
        if (!byBlock[bi]) byBlock[bi] = [];
        byBlock[bi].push(entry);
      });
      var blockKeys = Object.keys(byBlock).map(function (k) { return parseInt(k, 10); }).sort(function (a, b) { return a - b; });
      blockKeys.forEach(function (bi) {
        var blkEl = scopeEl.children[bi];
        if (!blkEl) return;
        renderBlockRevisionEntries(blkEl, scopeId, bi, pageNum, side, byBlock[bi]);
      });
    });

    // 2. 渲染 GFM 表格单元格级改动标记（先于任何向 scope 插入兄弟节点的操作，保证 blockIdx 精确不变）
    var cells = revData.tableCells || [];
    cells.forEach(function (c) {
      var scopeEl = findScopeEl(c.scope);
      if (!scopeEl) return;
      var blkEl = scopeEl.children[c.blockIdx];
      if (!blkEl) return;
      var tbl = blkEl.tagName === "TABLE" ? blkEl : blkEl.querySelector("table");
      if (!tbl) return;
      var rows = tbl.querySelectorAll("tr");
      var tr = rows[c.row];
      if (!tr) return;
      var tds = tr.querySelectorAll("th, td");
      var cellEl = tds[c.col];
      if (!cellEl) return;
      var cPage = c.page || parseInt(scopeEl.getAttribute("data-ann-page") || "0", 10) || 0;
      var cSide = c.side || scopeEl.getAttribute("data-ann-side") || (/-en$/.test(c.scope || "") ? "en" : "cn");
      cellEl.classList.add("pts-rev-cell-changed");
      cellEl.setAttribute("data-rev-kind", c.oldText ? "replace" : "added");
      cellEl.setAttribute("data-rev-page", String(cPage));
      cellEl.setAttribute("data-rev-side", cSide);
      cellEl.setAttribute("data-rev-bkey", (c.scope || "") + "#badge#" + String(c.blockIdx));
      if (c.pairId) cellEl.setAttribute("data-rev-pair", c.pairId);
      if (c.oldText) cellEl.setAttribute("data-rev-old", c.oldText);
    });

    // 3. 预解析图表/表格/块级公式节点，再统一注入外框与「已更新」角标（避免兄弟插入影响后续 blockIdx）
    var badges = revData.blockBadges || [];
    var resolvedBadges = [];
    badges.forEach(function (bdg) {
      var scopeEl = findScopeEl(bdg.scope);
      if (!scopeEl) return;
      var blkEl = scopeEl.children[bdg.blockIdx];
      if (!blkEl) return;
      resolvedBadges.push({ bdg: bdg, blkEl: blkEl });
    });
    var VOID_BADGE_TAGS = { IMG: 1, HR: 1, BR: 1, INPUT: 1, META: 1, LINK: 1 };
    resolvedBadges.forEach(function (item) {
      var bdg = item.bdg;
      var blkEl = item.blkEl;
      revState.seq += 1;
      var rid = "rev_" + revState.seq;
      blkEl.classList.add("pts-rev-block-changed");

      var pill = document.createElement("span");
      pill.className = "pts-rev-badge";
      pill.textContent = bdg.label || "已更新";
      pill.setAttribute("data-rev-id", rid);
      pill.setAttribute("data-rev-bkey", (bdg.scope || "") + "#badge#" + String(bdg.blockIdx));
      pill.setAttribute("data-rev-kind", bdg.kind || "figure_updated");
      pill.setAttribute("data-rev-tip", bdg.tip || "上轮已更新");
      pill.setAttribute("data-rev-page", String(bdg.page || 0));
      pill.setAttribute("data-rev-side", bdg.side || "cn");
      if (bdg.pairId) pill.setAttribute("data-rev-pair", bdg.pairId);

      if (blkEl.classList.contains("math-display") || blkEl.tagName === "TABLE" || VOID_BADGE_TAGS[blkEl.tagName]) {
        var wrap = document.createElement("div");
        wrap.className = "pts-rev-math-badge-wrap";
        wrap.appendChild(pill);
        if (blkEl.parentNode) {
          var refNode = blkEl.tagName === "TABLE" ? blkEl : blkEl.nextSibling;
          blkEl.parentNode.insertBefore(wrap, refNode);
        }
      } else {
        blkEl.insertBefore(pill, blkEl.firstChild);
      }
    });

    // 4. 在有改动页/节的页眉显示「本页有改 / 本节有改」轻角标，并在目录打圆点
    var changedPages = (revData.summary && Array.isArray(revData.summary.changedPages))
      ? revData.summary.changedPages
      : [];
    var pageBadgeTxt = isPaged ? "本页有改" : "本节有改";
    var pageSet = {};
    changedPages.forEach(function (pno) {
      pageSet[String(pno)] = true;
      var card = document.getElementById("page-" + pno);
      if (!card) return;
      var titleGroup = card.querySelector(".spread-title-group");
      if (titleGroup && !titleGroup.querySelector(".pts-rev-page-badge")) {
        var pb = document.createElement("span");
        pb.className = "pts-rev-page-badge";
        pb.textContent = pageBadgeTxt;
        titleGroup.appendChild(pb);
      }
    });
    document.querySelectorAll(".toc-item").forEach(function (a) {
      var pg = a.getAttribute("data-page") || "";
      if (pageSet[pg]) a.classList.add("toc-has-rev");
    });

    if (revCtrlGroup) revCtrlGroup.classList.remove("hidden-ctrl");
    setRevVisible(revState.visible, false);
  }

  function isRevElLogicallyVisible(el) {
    var side = el.getAttribute("data-rev-side") || "cn";
    if (side === "cn") {
      return state.view !== "en";
    }
    if (state.view === "cn") return false;
    var card = el.closest ? el.closest(".page-spread") : null;
    if (!card) return true;
    var leftMode = card.getAttribute("data-left") || state.left;
    return leftMode === "text";
  }

  function collectVisibleRevTargets() {
    if (!revState || !revState.enabled) return [];
    var all = document.querySelectorAll(".pts-rev-mark, .pts-rev-del, .pts-rev-badge");
    var seenStopKeys = {};
    var visibleList = [];
    var visibleCnPairs = {};

    for (var i = 0; i < all.length; i++) {
      var el = all[i];
      var rid = el.getAttribute("data-rev-id") || "";
      var bkey = el.getAttribute("data-rev-bkey") || rid;
      if (bkey && seenStopKeys[bkey]) continue;
      if (!isRevElLogicallyVisible(el)) continue;
      if (bkey) seenStopKeys[bkey] = true;
      var side = el.getAttribute("data-rev-side") || "cn";
      var pid = el.getAttribute("data-rev-pair") || "";
      if (side === "cn" && pid) visibleCnPairs[pid] = true;
      visibleList.push({
        el: el,
        revId: rid,
        side: side,
        pairId: pid,
        page: parseInt(el.getAttribute("data-rev-page") || "0", 10) || 0
      });
    }

    // 双栏同时可见时，若同配对块中文栏已有修改痕，则英文栏去重不重复停靠
    var deduped = visibleList.filter(function (item) {
      if (item.side === "en" && state.view === "both" && item.pairId && visibleCnPairs[item.pairId]) {
        return false;
      }
      return true;
    });
    return deduped;
  }

  function refreshRevNavUI() {
    if (!revState || !revState.enabled) return;
    revState.navTargets = collectVisibleRevTargets();
    var cnt = revState.navTargets.length;
    if (revCountEl) revCountEl.textContent = String(cnt);
    if (revState.navIndex >= cnt) revState.navIndex = cnt > 0 ? 0 : -1;
    var navDisabled = !revState.visible || cnt === 0;
    if (revPrevBtn) revPrevBtn.disabled = navDisabled;
    if (revNextBtn) revNextBtn.disabled = navDisabled;
    if (revNavPosEl) {
      revNavPosEl.textContent = (revState.visible && revState.navIndex >= 0 && cnt > 0)
        ? ((revState.navIndex + 1) + "/" + cnt)
        : "";
    }
  }

  function jumpToRevIndex(nextIdx) {
    if (!revState || !revState.enabled) return;
    hideRevTooltip();
    if (!revState.visible) setRevVisible(true, true);
    revState.navTargets = collectVisibleRevTargets();
    var cnt = revState.navTargets.length;
    if (!cnt) return;
    var idx = ((nextIdx % cnt) + cnt) % cnt;
    revState.navIndex = idx;
    var item = revState.navTargets[idx];
    if (item.page > 0) {
      setActivePage(item.page, false);
    }
    var targetEl = item.el;
    if (targetEl && targetEl.classList.contains("pts-rev-badge") && targetEl.parentNode) {
      targetEl = targetEl.closest(".pts-rev-block-changed") || targetEl;
    }
    if (targetEl) {
      targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
      targetEl.classList.remove("pts-rev-pulse");
      void targetEl.offsetWidth;
      targetEl.classList.add("pts-rev-pulse");
      setTimeout(function () { targetEl.classList.remove("pts-rev-pulse"); }, 1400);
    }
    refreshRevNavUI();
  }

  if (revToggleBtn) {
    revToggleBtn.addEventListener("click", function () {
      setRevVisible(!revState.visible, true);
    });
  }
  if (revPrevBtn) {
    revPrevBtn.addEventListener("click", function () {
      var cur = revState.navIndex < 0 ? -1 : revState.navIndex - 1;
      jumpToRevIndex(cur);
    });
  }
  if (revNextBtn) {
    revNextBtn.addEventListener("click", function () {
      var cur = revState.navIndex < 0 ? 0 : revState.navIndex + 1;
      jumpToRevIndex(cur);
    });
  }

  document.addEventListener("mouseover", function (e) {
    if (!revState.enabled || !revState.visible || !revTooltipEl) return;
    if (popoverEl && popoverEl.classList.contains("open")) return;
    if (tooltipEl && tooltipEl.classList.contains("open")) return;
    var annHit = e.target.closest ? e.target.closest(
      "sup.ann-note-chip, span.ann-replace-chip, span.ann-strike-badge, .pts-ann.ann-has-note, .pts-ann.ann-has-replace, .pts-ann.ann-strike"
    ) : null;
    if (annHit) { hideRevTooltip(); return; }
    var target = e.target.closest ? e.target.closest(
      ".pts-rev-del, .pts-rev-badge, .pts-rev-cell-changed, .pts-rev-mark"
    ) : null;
    if (!target) return;
    var kind = target.getAttribute("data-rev-kind") || "replace";
    var oldText = target.getAttribute("data-rev-old") || "";
    var customTip = target.getAttribute("data-rev-tip") || "";
    var meta = makeRevTipMeta(kind, oldText, customTip);

    revTooltipEl.innerHTML = "";
    var hd = document.createElement("div");
    hd.className = "rev-tooltip-head";
    hd.textContent = meta.head;
    var bd = document.createElement("div");
    bd.textContent = meta.body;
    revTooltipEl.appendChild(hd);
    revTooltipEl.appendChild(bd);
    revTooltipEl.classList.add("open");

    var r = target.getBoundingClientRect();
    var tw = revTooltipEl.offsetWidth || 260;
    var th = revTooltipEl.offsetHeight || 56;
    var lx = Math.max(8, Math.min(r.left, window.innerWidth - tw - 8));
    var ty = r.top - th - 8;
    if (ty < 80) ty = Math.min(window.innerHeight - th - 8, r.bottom + 8);
    revTooltipEl.style.left = Math.round(lx) + "px";
    revTooltipEl.style.top = Math.round(ty) + "px";
  });

  document.addEventListener("mouseout", function (e) {
    if (!revTooltipEl) return;
    var fromEl = e.target.closest ? e.target.closest(
      ".pts-rev-del, .pts-rev-badge, .pts-rev-cell-changed, .pts-rev-mark"
    ) : null;
    if (!fromEl) return;
    var rel = e.relatedTarget;
    if (rel && fromEl.contains(rel)) return;
    hideRevTooltip();
  });

  window.addEventListener("scroll", hideRevTooltip, { passive: true });

  // 先在纯净 DOM 上叠加只读上轮修改痕，再水合本轮审阅批注（两层零偏移冲突）
  renderAllRevisionMarks();

  window.__ptsRev = {
    isEnabled: function () { return !!revState.enabled; },
    isVisible: function () { return !!revState.visible; },
    setVisible: function (v) { setRevVisible(!!v, true); },
    getSummary: function () { return revData ? Object.assign({}, revData.summary || {}) : null; },
    getVisibleTargetsCount: function () {
      revState.navTargets = collectVisibleRevTargets();
      return revState.navTargets.length;
    },
    getNavIndex: function () { return revState.navIndex; },
    next: function () {
      var cur = revState.navIndex < 0 ? 0 : revState.navIndex + 1;
      jumpToRevIndex(cur);
    },
    prev: function () {
      var cur = revState.navIndex < 0 ? -1 : revState.navIndex - 1;
      jumpToRevIndex(cur);
    }
  };

  // 启动水合：比较内嵌 #pts-saved-annotations 与 localStorage 的 savedAt，向下兼容 v1
  (function hydrateAnnotations() {
    var embObj = { savedAt: 0, annotations: [], generalComments: [] };
    try {
      var embEl = document.getElementById("pts-saved-annotations");
      if (embEl) {
        var p = JSON.parse(embEl.textContent || "{}");
        if (Array.isArray(p.annotations)) embObj.annotations = p.annotations;
        if (Array.isArray(p.generalComments)) embObj.generalComments = p.generalComments;
        embObj.savedAt = typeof p.savedAt === "number" ? p.savedAt : 0;
      }
    } catch (e) {}
    annState.embeddedSavedAt = embObj.savedAt;

    var locObj = { savedAt: 0, annotations: [], generalComments: [] };
    try {
      var rawLoc = safeStorageGet(ANN_STORAGE_KEY) || safeStorageGet(ANN_LEGACY_STORAGE_KEY);
      if (rawLoc) {
        var pl = JSON.parse(rawLoc);
        if (Array.isArray(pl.annotations)) locObj.annotations = pl.annotations;
        if (Array.isArray(pl.generalComments)) locObj.generalComments = pl.generalComments;
        locObj.savedAt = typeof pl.savedAt === "number" ? pl.savedAt : 0;
      }
    } catch (e) {}

    if (locObj.savedAt > embObj.savedAt) {
      annState.savedAt = locObj.savedAt;
      annState.annotations = locObj.annotations;
      annState.generalComments = locObj.generalComments;
    } else if (embObj.annotations.length > 0 || embObj.generalComments.length > 0 || embObj.savedAt > 0) {
      annState.savedAt = embObj.savedAt;
      annState.annotations = embObj.annotations;
      annState.generalComments = embObj.generalComments;
      safeStorageSet(ANN_STORAGE_KEY, JSON.stringify({
        version: 2,
        savedAt: annState.savedAt,
        annotations: annState.annotations,
        generalComments: annState.generalComments
      }));
    }
    annState.annotations = annState.annotations.map(normalizeAnnRecord);
    annState.generalComments = annState.generalComments.map(normalizeGcRecord);
    renderAllAnnotations();
  })();

  window.__ptsAnn = {
    getAll: function () {
      return annState.annotations.map(function (a) { return Object.assign({}, a); });
    },
    getGeneralComments: function () {
      return annState.generalComments.map(function (g) { return Object.assign({}, g); });
    },
    getState: function () {
      return {
        docId: docId,
        seriesId: seriesId,
        contentHash: contentHash,
        paged: isPaged,
        savedAt: annState.savedAt,
        embeddedSavedAt: annState.embeddedSavedAt,
        lastExportedAt: annState.lastExportedAt,
        storageQuotaError: !!annState.storageQuotaError,
        hasUnexported: hasUnexportedChanges(),
        includeHighlights: annState.includeHighlightsInExport
      };
    },
    applyRange: function (opts) {
      return applyAnnotationRange(opts || {}, false);
    },
    setNote: setAnnotationNote,
    setRevision: setAnnotationRevision,
    addGeneralComment: addGeneralComment,
    removeGeneralComment: removeGeneralComment,
    clearRange: clearRangeInScope,
    setIncludeHighlights: function (v) {
      annState.includeHighlightsInExport = !!v;
      if (annIncludeHlChk) annIncludeHlChk.checked = annState.includeHighlightsInExport;
    },
    exportAiMarkdown: buildAiRevisionMarkdown,
    exportAiJson: buildAiRevisionJson,
    saveHtmlString: saveHtmlString,
    markExported: markExported,
    getMathReadableText: getMathReadableText,
    clearAll: function () {
      annState.annotations = [];
      annState.generalComments = [];
      persistAnnotations();
      renderAllAnnotations();
      hidePopover();
    }
  };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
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
    source_md: str = "",
    stage: str = "",
    section_map: dict[str, str] | str | Path | None = None,
    pages_img_dir: Path | None = None,
    structure_path: Path | None = None,
    raw_pages_dir: Path | None = None,
    prev_path: Path | str | None = None,
    prev_annotations_path: Path | str | None = None,
    mode: str = "bilingual",
    embed: bool = False,
    theme: str = "light",
) -> dict:
    """将合并后的双语/中文 Markdown 渲染为分页或流式对照 HTML 并返回校验统计字典。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_dir = out_path.resolve().parent

    pages_img_dir_p = Path(pages_img_dir) if pages_img_dir is not None else None
    structure_path_p = Path(structure_path) if structure_path is not None else None
    raw_pages_dir_p = Path(raw_pages_dir) if raw_pages_dir is not None else None
    section_map_dict = _parse_section_map(section_map)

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
    running_in_refs = False

    if paged:
        preamble_raw = text[: page_matches[0].start()]
        preamble_clean = _strip_leading_title_preamble(preamble_raw, title)
        if preamble_clean:
            preamble_html, _ = renderer.render(
                preamble_clean, page_label="pre", collect_toc=False, pair_id="pre-u001"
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

            units, en_md, cn_md, en_is_raw, has_quotes, running_in_refs = _split_tracks_paired(
                cleaned_md,
                scope_prefix=f"p{pno}",
                is_refs_only=is_refs_only,
                is_figure_only=hint_figure_only,
                initial_in_refs=running_in_refs,
                page_num=pno,
                raw_pages_dir=raw_pages_dir_p,
            )

            records.append(
                {
                    "page": pno,
                    "label": f"第 {pno} 页",
                    "units": units,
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
        sections = _split_unpaged_sections(text, title=title)
        if not sections and text.strip():
            fallback_body = _strip_comments_outside_fences(
                _strip_injected_header_h1(text, title)
            ).strip()
            if fallback_body:
                sections = [("正文", fallback_body)]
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
            units, en_md, cn_md, en_is_raw, has_quotes, running_in_refs = _split_tracks_paired(
                cleaned_md,
                scope_prefix=f"sec{idx}",
                is_refs_only=hint_refs_only,
                is_figure_only=hint_figure_only,
                initial_in_refs=running_in_refs,
                page_num=None,
                raw_pages_dir=raw_pages_dir_p,
            )
            records.append(
                {
                    "page": idx,
                    "label": f"第 {idx} 节 · {sec_title}",
                    "units": units,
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
    sec_comment_btn_text = "本页总评" if paged else "本节总评"
    want_rev_diff = bool(
        (prev_path is not None and str(prev_path).strip())
        or (prev_annotations_path is not None and str(prev_annotations_path).strip())
    )
    rev_diff_mod = None
    new_scope_pages: list = []
    if want_rev_diff:
        import revision_diff as rev_diff_mod
    if want_rev_diff and rev_diff_mod is not None and preamble_html:
        new_scope_pages.append(
            rev_diff_mod.ScopePageData(
                scope="pre-cn",
                page=0,
                side="cn",
                has_prev=False,
                has_next=False,
                blocks=rev_diff_mod.extract_scope_blocks_from_inner_html(
                    preamble_html,
                    scope="pre-cn",
                    page=0,
                    side="cn",
                    base_dirs=[out_dir],
                    extract_fig_key_fn=_extract_fig_key_from_md,
                ),
            )
        )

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

        # 2. 渲染左轨英文 HTML（按逻辑块单元注入 data-pair-id 与 data-block-kind）
        if norm_mode == "zh":
            en_html = ""
        elif rec["is_figure_only"] and not rec["has_quotes"]:
            en_html = '<p class="empty-note">（纯插图页，无正文文本）</p>'
        elif rec["en_is_raw"]:
            en_html = f'<div class="raw-page-text">{html.escape(rec["en_md"], quote=False)}</div>'
        else:
            en_parts_html: list[str] = []
            for u in rec["units"]:
                for c_md, c_refs in u["en_chunks"]:
                    part_h, _ = renderer.render(
                        c_md,
                        page_label=f"en-{pno}",
                        collect_toc=False,
                        pair_id=u["pair_id"],
                        in_refs=c_refs,
                    )
                    if part_h:
                        en_parts_html.append(part_h)
            if en_parts_html:
                en_html = "\n".join(en_parts_html)
            elif rec["en_md"]:
                en_html, _ = renderer.render(
                    rec["en_md"],
                    page_label=f"en-{pno}",
                    collect_toc=False,
                    in_refs=rec["is_refs_only"],
                )
            elif paged and has_page_img:
                en_html = '<p class="empty-note">（本页无独立英文段落文本，可切换「原页图」查看）</p>'
            elif paged:
                en_html = '<p class="empty-note">（本页无独立英文段落文本）</p>'
            else:
                en_html = '<p class="empty-note">（本节无独立英文段落文本）</p>'

        # 3. 渲染右轨中文（或纯参考文献透传）HTML，并同步收集目录与 <figure> 计数
        toc_before = len(renderer.toc_items)
        cn_parts_html: list[str] = []
        fig_count = 0
        for u in rec["units"]:
            for c_md, c_refs in u["cn_chunks"]:
                part_h, fc = renderer.render(
                    c_md,
                    page_label=pno,
                    collect_toc=True,
                    pair_id=u["pair_id"],
                    in_refs=c_refs,
                )
                if part_h:
                    cn_parts_html.append(part_h)
                fig_count += fc
        if cn_parts_html:
            cn_body_html = "\n".join(cn_parts_html)
        else:
            cn_body_html = f'<p class="empty-note">（本{"页" if paged else "节"}无对应中文段落）</p>'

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

        # 5. 组装页/节卡 DOM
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
        sec_gc_btn_html = (
            f'<button type="button" class="btn btn-sec-comment" data-gc-page="{pno}" '
            f'title="添加或查看{sec_comment_btn_text}">📝 {sec_comment_btn_text} '
            f'<span class="ann-count-badge sec-gc-badge" data-gc-badge="{pno}" style="display:none">0</span></button>'
        )

        left_img_html = (
            f'<div class="left-img-box"><img src="{html.escape(page_img_src, quote=True)}" '
            f'alt="第 {pno} 页原图" class="page-img" loading="lazy" data-lightbox="1" '
            f'data-caption="第 {pno} 页原文PDF渲染图"></div>'
            if has_page_img
            else '<div class="left-img-box"><p class="empty-note">未提供原页图。</p></div>'
        )
        scope_prefix = f"p{pno}" if paged else f"sec{pno}"
        if want_rev_diff and rev_diff_mod is not None:
            if en_html and not rec["en_is_raw"]:
                new_scope_pages.append(
                    rev_diff_mod.ScopePageData(
                        scope=f"{scope_prefix}-en",
                        page=pno,
                        side="en",
                        has_prev=bool(rec["has_prev"]),
                        has_next=bool(rec["has_next"]),
                        blocks=rev_diff_mod.extract_scope_blocks_from_inner_html(
                            en_html,
                            scope=f"{scope_prefix}-en",
                            page=pno,
                            side="en",
                            base_dirs=[out_dir],
                            extract_fig_key_fn=_extract_fig_key_from_md,
                        ),
                    )
                )
            new_scope_pages.append(
                rev_diff_mod.ScopePageData(
                    scope=f"{scope_prefix}-cn",
                    page=pno,
                    side="cn",
                    has_prev=bool(rec["has_prev"]),
                    has_next=bool(rec["has_next"]),
                    blocks=rev_diff_mod.extract_scope_blocks_from_inner_html(
                        cn_body_html,
                        scope=f"{scope_prefix}-cn",
                        page=pno,
                        side="cn",
                        base_dirs=[out_dir],
                        extract_fig_key_fn=_extract_fig_key_from_md,
                    ),
                )
            )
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
            f'    <div class="spread-actions">{sec_gc_btn_html}{toggle_btn_html}</div>\n'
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
            f"共 {rendered_pages} 节（流式） · 原文 {total_en_words:,} 词 · 译文 {total_cn_chars:,} 字"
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
    elif source_md:
        md_name = Path(source_md).name
        source_pill_html = (
            f'<span class="meta-pill stats-pill" title="{html.escape(source_md, quote=True)}">'
            f"源稿: {html.escape(md_name)}</span>"
        )

    stage_pill_html = ""
    if stage and stage.strip():
        stage_pill_html = (
            f'<span class="meta-pill stats-pill">阶段: {html.escape(stage.strip())}</span>'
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
            "已按文档一级/二级标题自动分节展示。"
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
    hide_left_group_cls = (
        " hidden-ctrl" if (norm_mode == "zh" or (not paged and not has_any_page_img)) else ""
    )
    disable_img_btn_attr = "" if has_any_page_img else ' disabled title="未提供整页渲染图"'

    both_view_label = "双页对照" if paged else "双栏对照"
    flip_browse_label = "单页翻页" if paged else "单节浏览"
    prev_nav_label = "‹ 上一页" if paged else "‹ 上一节"
    next_nav_label = "下一页 ›" if paged else "下一节 ›"
    select_aria_label = "页面跳转" if paged else "章节跳转"

    rev_diff_payload: dict | None = None
    rev_diff_script_html = ""
    if want_rev_diff and rev_diff_mod is not None:
        rev_diff_payload = rev_diff_mod.compute_revision_diff(
            new_scope_pages,
            prev_path=prev_path,
            prev_annotations_path=prev_annotations_path,
            render_mod=sys.modules[__name__],
            title=title,
        )
        rev_diff_json = (
            json.dumps(rev_diff_payload, ensure_ascii=False, separators=(",", ":"))
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )
        rev_diff_script_html = (
            f'\n  <script id="pts-revision-diff" type="application/json">{rev_diff_json}</script>'
        )

    doc_id, series_id, content_hash = _compute_doc_id(
        text, title=title, source_pdf=source_pdf, stage=stage
    )
    clean_stem = re.sub(r"_已标注$", "", out_path.stem) or "document"
    section_labels = {str(r["page"]): r["label"] for r in records}

    config_json = (
        json.dumps(
            {
                "pages": [r["page"] for r in records],
                "paged": paged,
                "mode": norm_mode,
                "hasAnyPageImg": has_any_page_img,
                "initialView": initial_view,
                "initialLeft": initial_left,
                "initialTheme": norm_theme,
                "docId": doc_id,
                "seriesId": series_id,
                "contentHash": content_hash,
                "docStem": clean_stem,
                "title": title,
                "doi": doi,
                "sourcePdf": source_pdf,
                "sourceMd": source_md,
                "stage": stage,
                "sectionMap": section_map_dict,
                "sectionLabels": section_labels,
            },
            ensure_ascii=False,
        )
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )

    quick_tag_buttons_html = "\n        ".join(
        f'<button type="button" class="ann-tag-btn" data-ann-tag="{t}">{t}</button>'
        for t in ("改写", "错别字", "核数", "图注", "引文", "删减", "译文")
    )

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
        {stage_pill_html}
        <span class="meta-pill stats-pill">{html.escape(global_stats_text)}</span>
        <span class="meta-pill unsaved-pill" id="unsaved-pill" title="存在尚未导出或保存的批注/总评，点击打开标注面板">未导出</span>
        <span class="meta-pill offline-katex-pill" title="未能连接 KaTeX CDN，已自动切换本地等宽公式源码框">离线公式源码模式</span>
      </div>
    </div>
    <div class="toolbar-row">
      <div class="toolbar-controls">
        <div class="btn-group" role="group" aria-label="视图模式">
          <button type="button" class="btn{hide_both_view_cls}" data-act-view="both">{both_view_label}</button>
          <button type="button" class="btn" data-act-view="cn">仅中文</button>
          <button type="button" class="btn{hide_en_view_cls}" data-act-view="en">仅英文</button>
        </div>
        <div class="btn-group{hide_left_group_cls}" role="group" aria-label="左侧内容">
          <button type="button" class="btn" data-act-left="img"{disable_img_btn_attr}>原页图</button>
          <button type="button" class="btn" data-act-left="text">英文文本</button>
        </div>
        <div class="btn-group" role="group" aria-label="浏览方式">
          <button type="button" class="btn" data-act-browse="scroll">连续滚动</button>
          <button type="button" class="btn" data-act-browse="flip">{flip_browse_label}</button>
        </div>
        <div class="flip-nav">
          <button type="button" class="btn" id="btn-prev-page">{prev_nav_label}</button>
          <span class="stat-chip" id="flip-counter">1 / {max(1, rendered_pages)}</span>
          <button type="button" class="btn" id="btn-next-page">{next_nav_label}</button>
        </div>
        <select id="page-select" class="tb-select" aria-label="{select_aria_label}">
          {"".join(select_options)}
        </select>
      </div>
      <div class="toolbar-controls">
        <button type="button" class="btn" id="btn-toc">目录</button>
        <div class="btn-group rev-ctrl-group hidden-ctrl" id="rev-ctrl-group" role="group" aria-label="上轮修改位置标记">
          <button type="button" class="btn active" id="btn-rev-toggle" title="点击隐藏上一次修改位置标记">上轮修改 <span class="rev-count-badge" id="rev-count">0</span></button>
          <button type="button" class="btn" id="btn-rev-prev" title="跳到上一处修改">‹</button>
          <span class="rev-nav-pos" id="rev-nav-pos"></span>
          <button type="button" class="btn" id="btn-rev-next" title="跳到下一处修改">›</button>
        </div>
        <button type="button" class="btn" id="btn-doc-comment" title="添加或查看全文宏观修改意见">📝 全文总评 <span class="ann-count-badge" id="doc-gc-count" style="display:none">0</span></button>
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
  <aside class="ann-drawer" id="ann-drawer" aria-label="审读与标注面板">
    <div class="ann-drawer-head">
      <span>审读标注与 AI 修订包</span>
      <button type="button" class="btn" id="btn-ann-close">关闭</button>
    </div>
    <div class="ann-drawer-controls">
      <label class="ann-toggle-row">
        <span>划词弹出工具条</span>
        <input type="checkbox" id="ann-auto-popup" checked>
      </label>
      <label class="ann-toggle-row" title="默认仅导出标删、替换、批注、标签及总评，过滤纯阅读高亮以减少 AI 噪音">
        <span>AI 导出包含纯阅读高亮</span>
        <input type="checkbox" id="ann-export-include-hl">
      </label>
      <div class="ann-actions-row">
        <button type="button" class="btn active" id="btn-ann-export-md" title="导出降噪结构化 Markdown 修订包给 AI">导出 AI 修订包 (MD)</button>
        <button type="button" class="btn" id="btn-ann-export" title="导出结构化 JSON 修订包（可供脚本提取或二次导入）">导出 AI 修订包 (JSON)</button>
        <button type="button" class="btn" id="btn-ann-copy-ai" title="复制结构化 AI 修订包到剪贴板">复制 AI 修订包</button>
        <button type="button" class="btn" id="btn-ann-save-html" title="将全部高亮与修订完整回写进单个 HTML 归档">保存含标注 HTML</button>
        <button type="button" class="btn" id="btn-ann-import">导入 JSON</button>
        <input type="file" id="ann-import-file" accept=".json,application/json" style="display:none">
        <button type="button" class="btn" id="btn-ann-clear-all">清空全部</button>
      </div>
      <div class="ann-filter-row" id="ann-filters">
        <button type="button" class="btn active" data-ann-filter="all">全部</button>
        <button type="button" class="btn" data-ann-filter="actionable">修订指令</button>
        <button type="button" class="btn" data-ann-filter="general">总评</button>
        <button type="button" class="btn" data-ann-filter="edit">删改</button>
        <button type="button" class="btn" data-ann-filter="noted">有批注</button>
        <button type="button" class="btn" data-ann-filter="yellow">黄</button>
        <button type="button" class="btn" data-ann-filter="blue">蓝</button>
        <button type="button" class="btn" data-ann-filter="red">红</button>
        <button type="button" class="btn" data-ann-filter="green">绿</button>
        <button type="button" class="btn" data-ann-filter="style">仅高亮/样式</button>
      </div>
    </div>
    <div class="ann-list" id="ann-list"></div>
  </aside>

  <div class="ann-popover" id="ann-popover" role="toolbar" aria-label="划词审阅工具条">
    <div class="ann-pop-row">
      <button type="button" class="ann-swatch" data-ann-color="yellow" title="浅黄高亮（默认仅阅读标记）" aria-label="浅黄高亮"></button>
      <button type="button" class="ann-swatch" data-ann-color="blue" title="浅蓝高亮" aria-label="浅蓝高亮"></button>
      <button type="button" class="ann-swatch" data-ann-color="red" title="浅红高亮" aria-label="浅红高亮"></button>
      <button type="button" class="ann-swatch" data-ann-color="green" title="浅绿高亮" aria-label="浅绿高亮"></button>
      <span class="ann-pop-sep"></span>
      <button type="button" class="ann-pop-btn" data-ann-toggle="bold" title="加粗"><b>B</b></button>
      <button type="button" class="ann-pop-btn" data-ann-toggle="underline" title="下划线"><u>U</u></button>
      <button type="button" class="ann-pop-btn" data-ann-toggle="strike" title="删除线（标记拟删除，自动进入 AI 修订包）"><s>S</s></button>
      <span class="ann-pop-sep"></span>
      <button type="button" class="ann-pop-btn" data-ann-action="replace" title="建议替换为新文本">✏️ 替换</button>
      <button type="button" class="ann-pop-btn" data-ann-action="note" title="插入或编辑修改批注与分类标签">💬 批注</button>
      <button type="button" class="ann-pop-btn" data-ann-action="clear" title="清除标注">清除</button>
    </div>
    <div class="ann-pop-note-preview" id="ann-pop-note-preview"></div>
    <div class="ann-note-editor" id="ann-note-editor">
      <div class="ann-field-label">快捷标签（可选，多选，与高亮色解耦）：</div>
      <div class="ann-tag-picker" id="ann-tag-picker">
        {quick_tag_buttons_html}
      </div>
      <div class="ann-field-label">建议替换为（可选）：</div>
      <textarea id="ann-replace-input" class="ann-replace-input" rows="2" placeholder="输入建议替换后的文字（留空表示仅标删/批注，不替换）..."></textarea>
      <div class="ann-field-label">修改批注 / 说明（可选）：</div>
      <textarea id="ann-note-input" class="ann-note-input" rows="3" placeholder="输入修改意见或说明（Ctrl+Enter 保存，Esc 取消）..."></textarea>
      <div class="ann-note-editor-actions">
        <button type="button" class="btn" id="btn-ann-note-del" style="display:none">清除修订</button>
        <button type="button" class="btn" id="btn-ann-note-cancel">取消</button>
        <button type="button" class="btn active" id="btn-ann-note-save">保存修订</button>
      </div>
    </div>
  </div>
  <div class="ann-tooltip" id="ann-tooltip" role="tooltip"></div>
  <div class="rev-tooltip" id="rev-tooltip" role="tooltip"></div>

  <div class="gc-backdrop" id="gc-backdrop" role="dialog" aria-modal="true" aria-label="宏观总评">
    <div class="gc-modal" id="gc-modal">
      <div class="gc-modal-head">
        <span id="gc-modal-title">全文总评</span>
        <button type="button" class="btn" id="btn-gc-close">关闭</button>
      </div>
      <div class="gc-modal-body">
        <div class="gc-existing-list" id="gc-existing-list"></div>
        <div class="gc-form">
          <div class="ann-field-label">快捷标签（可选）：</div>
          <div class="ann-tag-picker" id="gc-tag-picker">
            {quick_tag_buttons_html}
          </div>
          <div class="ann-field-label">总评内容（Ctrl+Enter 保存）：</div>
          <textarea id="gc-note-input" class="ann-note-input" rows="4" placeholder="输入宏观修改意见（如论证结构、章节篇幅、图表联动或术语风格）..."></textarea>
          <div class="gc-form-actions">
            <button type="button" class="btn" id="btn-gc-cancel">取消</button>
            <button type="button" class="btn active" id="btn-gc-save">保存总评</button>
          </div>
        </div>
      </div>
    </div>
  </div>

  <script>{JS_TEMPLATE}</script>{rev_diff_script_html}
  <script id="reader-config" type="application/json">{config_json}</script>
  <script id="pts-saved-annotations" type="application/json">{{"version":2,"savedAt":0,"annotations":[],"generalComments":[]}}</script>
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
        "doc_id": doc_id,
        "series_id": series_id,
        "content_hash": content_hash,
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
        "revision_diff": (
            {
                "enabled": True,
                "has_changes": bool(rev_diff_payload["hasChanges"]),
                "prev_label": rev_diff_payload["prevLabel"],
                "has_prev_annotations": bool(rev_diff_payload["hasPrevAnnotations"]),
                "summary": dict(rev_diff_payload["summary"]),
            }
            if rev_diff_payload is not None
            else {"enabled": False}
        ),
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
    ap = argparse.ArgumentParser(description="分页/流式双语对照 HTML 渲染器")
    ap.add_argument(
        "--input",
        required=True,
        help="合并译文 Markdown 文件，或包含 块NN_译文.md 的块目录",
    )
    ap.add_argument("--out", required=True, help="输出 HTML 路径")
    ap.add_argument("--title", required=True, help="论文标题")
    ap.add_argument("--doi", default="", help="论文 DOI")
    ap.add_argument("--source-pdf", default="", help="底本 PDF 路径")
    ap.add_argument("--source-md", default="", help="源论文 Markdown 路径或分节目录（供批注回流定位）")
    ap.add_argument("--stage", default="", help="所属工作流阶段（如 4_写作 / 7_选刊与投稿）")
    ap.add_argument("--section-map", default="", help="章节到源分节稿映射（JSON 文件路径或内联 JSON 字符串）")
    ap.add_argument("--pages-img-dir", default=None, help="整页对照图目录（含 pageNN.png）")
    ap.add_argument("--structure", default=None, help="结构.json 路径")
    ap.add_argument("--raw-pages-dir", default=None, help="逐页文本目录（含 第NN页.txt）")
    ap.add_argument("--prev", default=None, help="上一版双语对照 HTML、合并译文 Markdown 或译文块目录（启用上轮修改位置标记）")
    ap.add_argument("--prev-annotations", default=None, help="可选：上一轮 annotations.json 或 *_已标注.html（仅对未变动处标极简位置锚点，不导入旧批注正文）")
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

    rev_exc_types: tuple[type[BaseException], ...] = ()
    if (args.prev and args.prev.strip()) or (args.prev_annotations and args.prev_annotations.strip()):
        from revision_diff import RevisionDiffError
        rev_exc_types = (RevisionDiffError,)

    try:
        result = build_html(
            merged_md,
            Path(args.out),
            title=args.title,
            doi=args.doi,
            source_pdf=args.source_pdf,
            source_md=args.source_md,
            stage=args.stage,
            section_map=args.section_map,
            pages_img_dir=Path(args.pages_img_dir) if args.pages_img_dir else None,
            structure_path=Path(args.structure) if args.structure else None,
            raw_pages_dir=Path(args.raw_pages_dir) if args.raw_pages_dir else None,
            prev_path=Path(args.prev.strip()) if (args.prev and args.prev.strip()) else None,
            prev_annotations_path=(
                Path(args.prev_annotations.strip())
                if (args.prev_annotations and args.prev_annotations.strip())
                else None
            ),
            mode=args.mode,
            embed=args.embed,
            theme=args.theme,
        )
    except rev_exc_types as exc:
        print(f"对照输入错误：{exc}")
        sys.exit(2)

    print(
        f"html={result['html_file']} paged={result['paged']} doc_id={result['doc_id']} "
        f"rendered_pages={result['rendered_pages']} expected={result['expected_pages']}"
    )
    print(
        f"en_words={result['total_en_words']} cn_chars={result['total_cn_chars']} "
        f"missing_pages={result['missing_pages']} "
        f"missing_page_images={result['missing_page_images']} "
        f"broken_links={len(result['html_broken_links'])}"
    )
    rd = result.get("revision_diff") or {}
    if rd.get("enabled"):
        s = rd.get("summary") or {}
        print(
            f"revision_diff(has_changes={rd.get('has_changes')} "
            f"changed_pages={len(s.get('changedPages') or [])} "
            f"cn_spans={s.get('cnSpans', 0)} en_spans={s.get('enSpans', 0)} "
            f"deletions={s.get('deletions', 0)} figs={s.get('updatedFigures', 0)} "
            f"tables={s.get('updatedTables', 0)} math={s.get('updatedMath', 0)} "
            f"fallback_anchors={s.get('fallbackAnchors', 0)})"
        )


if __name__ == "__main__":
    main()
