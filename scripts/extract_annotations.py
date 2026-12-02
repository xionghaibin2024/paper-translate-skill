# -*- coding: utf-8 -*-
"""extract_annotations.py — 零依赖通用批注反向提取与降噪打包脚本（paper-translate-skill）。

从 `*_已标注.html`（兼容 v3.0 尾置 JSON、v2.1 `7_` 模板、v2.0 `4_写作` 模板，含 `--embed` 超大单文件）
或导出的 `*_annotations.json`（v1 / v2）中提取结构化修订指令，输出极简 AI 修订包（Markdown / JSON）。

核心特性：
  1. 尾置优先快速通道：对 HTML 先读最后 256 KB 毫秒级提取 `#reader-config` 与 `#pts-saved-annotations`；
     未命中时自动回退全文扫描，无损兼容旧版中段 JSON 模板与超大批注载荷。
  2. 旧模板元数据自动推断：缺 `cfg.paged` 时从 `hasAnyPageImg` / `scope` / `data-ann-scope="sec1-"` 推断；
     缺 `title` 时从 `<h1 class="paper-title">` / `<title>` 兜底；缺 `sectionLabels` 时从 DOM 节标题兜底。
  3. 默认降噪过滤：默认仅输出可执行修订指令（`strike` / `replace` / `note` / `tags`）与宏观总评（`generalComments`），
     过滤纯阅读高亮；支持 `--include-highlights` 包含纯阅读高亮，支持重复 `--tag` 按标签筛选。

用法：
  python extract_annotations.py <已标注.html 或 annotations.json> \
      [--format md|json|both] [--out <输出路径>] \
      [--only-actionable | --include-highlights] \
      [--tag 改写 --tag 核数] \
      [--section-map <JSON或路径>] [--source-md <源稿路径>] [--stage <阶段>]

退出码约定（非破坏性状态字段同步写入 JSON `status`）：
  0 — `ok`：成功提取至少 1 条修订指令或总评
  2 — 输入文件不存在、无法读取或 JSON/HTML 格式无效
  3 — `empty_source`：文件中批注与总评均为空（常见原因：用户误发未点「保存含标注 HTML」的原 HTML）
  4 — `filtered_empty`：文件含原始标注，但当前降噪/标签筛选后剩余 0 条（可用 `--include-highlights` 或调整 `--tag`）

依赖：Python 3.10+，无第三方依赖。
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

TAIL_BYTES = 256 * 1024

SCRIPT_CFG_RE = re.compile(
    r'<script\b[^>]*\bid=["\']?reader-config["\']?[^>]*>([\s\S]*?)</script>',
    re.IGNORECASE,
)
SCRIPT_ANN_RE = re.compile(
    r'<script\b[^>]*\bid=["\']?pts-saved-annotations["\']?[^>]*>([\s\S]*?)</script>',
    re.IGNORECASE,
)
PAPER_TITLE_H1_RE = re.compile(
    r'<h1\b[^>]*\bclass=["\'][^"\']*\bpaper-title\b[^"\']*["\'][^>]*>([\s\S]*?)</h1>',
    re.IGNORECASE,
)
HTML_TITLE_RE = re.compile(r"<title\b[^>]*>([\s\S]*?)</title>", re.IGNORECASE)
SPREAD_BADGE_RE = re.compile(
    r'<section\b[^>]*\bclass=["\'][^"\']*\bpage-spread\b[^"\']*["\'][^>]*\bdata-page=["\'](\d+)["\'][^>]*>'
    r'[\s\S]{0,600}?<span\b[^>]*\bclass=["\'][^"\']*\bpage-badge\b[^"\']*["\'][^>]*>([\s\S]*?)</span>',
    re.IGNORECASE,
)

COLOR_NAMES = {
    "yellow": "黄色高亮",
    "blue": "蓝色高亮",
    "red": "红色高亮",
    "green": "绿色高亮",
}
BLOCK_KIND_LABELS = {
    "body": "正文",
    "heading": "标题",
    "figcaption": "图注/表注",
    "table": "表格",
    "math": "公式",
    "refs": "参考文献",
}


def _strip_tags(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def _norm_tags(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        t = str(item or "").strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _parse_section_map(raw: Any, *, warn_on_error: bool = False) -> dict[str, str]:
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
            if warn_on_error:
                print(f"警告：无法解析 --section-map，已忽略：{s[:100]}", file=sys.stderr)
            return {}
    if not isinstance(loaded, dict):
        if warn_on_error:
            print("警告：--section-map 必须是 JSON 对象，已忽略。", file=sys.stderr)
        return {}
    return {str(k).strip(): str(v).strip() for k, v in loaded.items() if str(k).strip()}


def is_actionable(a: dict[str, Any]) -> bool:
    if not isinstance(a, dict):
        return False
    return bool(
        a.get("strike")
        or str(a.get("replace") or "").strip()
        or str(a.get("note") or "").strip()
        or len(_norm_tags(a.get("tags"))) > 0
    )


def describe_action_types(a: dict[str, Any]) -> list[str]:
    acts: list[str] = []
    if a.get("strike"):
        acts.append("标删")
    if str(a.get("replace") or "").strip():
        acts.append("替换")
    if str(a.get("note") or "").strip():
        acts.append("批注")
    if _norm_tags(a.get("tags")) and not acts:
        acts.append("标签标记")
    if not acts:
        acts.append("纯阅读高亮")
    return acts


def match_section_file(
    section_map: dict[str, str],
    section: str = "",
    top_section: str = "",
    loc_label: str = "",
) -> str:
    if not section_map:
        return ""
    cands = [str(s or "").strip() for s in (section, top_section, loc_label)]
    cands = [c for c in cands if c]
    if not cands:
        return ""
    keys = list(section_map.keys())
    # 1. 精确匹配
    for c in cands:
        if c in section_map:
            return section_map[c]
        cl = c.lower()
        for k in keys:
            if k.lower() == cl:
                return section_map[k]
    # 2. 前缀匹配（优先长键，避免单字符误匹配）
    sorted_keys = sorted(keys, key=len, reverse=True)
    for c in cands:
        cl = c.lower()
        for k in sorted_keys:
            kl = k.lower()
            if (len(kl) >= 2 and cl.startswith(kl)) or (len(cl) >= 2 and kl.startswith(cl)):
                return section_map[k]
    # 3. 子串匹配（优先长键，双方均须至少 2 字符）
    for c in cands:
        cl = c.lower()
        if len(cl) < 2:
            continue
        for k in sorted_keys:
            kl = k.lower()
            if len(kl) >= 2 and (kl in cl or cl in kl):
                return section_map[k]
    return ""


def _safe_int(val: Any, default: int = 0, fallback_scope: str = "") -> int:
    if isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val) if math.isfinite(val) else default
    s = str(val or "").strip()
    if s:
        try:
            fv = float(s)
            if math.isfinite(fv):
                return int(fv)
        except Exception:
            m = re.search(r"\d+", s)
            if m:
                return int(m.group(0))
    if fallback_scope:
        m = re.search(r"\d+", fallback_scope)
        if m:
            return int(m.group(0))
    return default


def _safe_timestamp(val: Any) -> int:
    """将 createdAt / updatedAt 统一归一化为整数毫秒时间戳，防混合类型排序抛 TypeError。"""
    if isinstance(val, bool) or val is None:
        return 0
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val) if math.isfinite(val) else 0
    s = str(val).strip()
    if not s:
        return 0
    try:
        fv = float(s)
        if math.isfinite(fv):
            return int(fv)
    except Exception:
        pass
    try:
        iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
        return int(dt.datetime.fromisoformat(iso).timestamp() * 1000)
    except Exception:
        return 0


def _find_last_script_json(
    pattern: re.Pattern[str], text: str
) -> tuple[bool, dict[str, Any] | None, str]:
    """返回 (matched_tag, parsed_dict, error_msg)，区分标签缺失与 JSON 损坏。"""
    matches = list(pattern.finditer(text))
    if not matches:
        return False, None, ""
    raw = matches[-1].group(1).strip()
    if not raw:
        return True, None, "标签内容为空"
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return True, data, ""
        return True, None, "JSON 顶层非对象"
    except Exception as exc:
        return True, None, str(exc)


def _read_tail_text(path: Path, tail_bytes: int = TAIL_BYTES) -> tuple[str, bool]:
    """读取文件尾部最多 tail_bytes 字节，返回 (text, is_whole_file)。"""
    size = path.stat().st_size
    if size <= tail_bytes:
        return path.read_text(encoding="utf-8-sig", errors="replace"), True
    with path.open("rb") as f:
        f.seek(size - tail_bytes)
        raw = f.read(tail_bytes)
    return raw.decode("utf-8", errors="ignore"), False


def load_source(
    input_path: Path,
    *,
    override_section_map: str = "",
    override_source_md: str = "",
    override_stage: str = "",
) -> dict[str, Any]:
    """读取 HTML 或 JSON 源文件，返回统一规范化结构。"""
    if not input_path.is_file():
        raise FileNotFoundError(f"输入文件不存在：{input_path}")

    suffix = input_path.suffix.lower()
    is_json_input = suffix == ".json"
    if not is_json_input:
        with input_path.open("rb") as f:
            head = f.read(64).lstrip(b"\xef\xbb\xbf \t\r\n")
        if head.startswith((b"{", b"[")):
            is_json_input = True

    source_filtered_hl = 0
    if is_json_input:
        parsed = json.loads(input_path.read_text(encoding="utf-8-sig"))
        if isinstance(parsed, list):
            cfg: dict[str, Any] = {}
            raw_anns = parsed
            raw_gcs: list[Any] = []
            saved_at = 0
            version = 1
        elif isinstance(parsed, dict):
            cfg = {
                "docId": parsed.get("docId", ""),
                "seriesId": parsed.get("seriesId", ""),
                "contentHash": parsed.get("contentHash", ""),
                "title": parsed.get("title", ""),
                "doi": parsed.get("doi", ""),
                "sourcePdf": parsed.get("sourcePdf", ""),
                "sourceMd": parsed.get("sourceMd", ""),
                "stage": parsed.get("stage", ""),
                "paged": parsed.get("paged"),
                "sectionMap": parsed.get("sectionMap", {}),
                "sectionLabels": parsed.get("sectionLabels", {}),
                "docStem": parsed.get("docStem", input_path.stem),
            }
            raw_anns = parsed.get("annotations") if isinstance(parsed.get("annotations"), list) else []
            raw_gcs = parsed.get("generalComments") if isinstance(parsed.get("generalComments"), list) else []
            saved_at = parsed.get("savedAt", 0) if isinstance(parsed.get("savedAt"), (int, float)) else 0
            version = parsed.get("version", 1)
            source_filtered_hl = max(0, _safe_int(parsed.get("filteredOutHighlightsCount"), 0))
        else:
            raise ValueError("JSON 顶层必须为对象或数组")

        paged_val = cfg.get("paged")
        if paged_val is None:
            if any(isinstance(a, dict) and str(a.get("scope", "")).startswith("sec") for a in raw_anns):
                paged_val = False
            else:
                paged_val = True

        extraction_path = "json_direct"
    else:
        tail_text, is_whole = _read_tail_text(input_path, TAIL_BYTES)
        cfg_found, cfg_obj, cfg_err = _find_last_script_json(SCRIPT_CFG_RE, tail_text)
        ann_found, ann_obj, ann_err = _find_last_script_json(SCRIPT_ANN_RE, tail_text)
        full_text: str | None = tail_text if is_whole else None

        if cfg_obj is not None and ann_obj is not None:
            extraction_path = "tail_256kb"
        else:
            if full_text is None:
                full_text = input_path.read_text(encoding="utf-8-sig", errors="replace")
            if cfg_obj is None:
                cfg_found, cfg_obj, cfg_err = _find_last_script_json(SCRIPT_CFG_RE, full_text)
            if ann_obj is None:
                ann_found, ann_obj, ann_err = _find_last_script_json(SCRIPT_ANN_RE, full_text)
            extraction_path = "full_scan"

        if ann_found and ann_obj is None:
            raise ValueError(f"#pts-saved-annotations 中的 JSON 损坏或无效：{ann_err}")
        if cfg_found and cfg_obj is None:
            raise ValueError(f"#reader-config 中的 JSON 损坏或无效：{cfg_err}")
        if cfg_obj is None and ann_obj is None:
            raise ValueError(
                "未在 HTML 中找到 #reader-config 或 #pts-saved-annotations，可能不是 paper-translate-skill 生成的阅读器文件"
            )

        cfg = dict(cfg_obj or {})
        ann_payload = ann_obj or {}
        raw_anns = ann_payload.get("annotations") if isinstance(ann_payload.get("annotations"), list) else []
        raw_gcs = ann_payload.get("generalComments") if isinstance(ann_payload.get("generalComments"), list) else []
        saved_at = ann_payload.get("savedAt", 0) if isinstance(ann_payload.get("savedAt"), (int, float)) else 0
        version = ann_payload.get("version", 1)

        # 旧版模板元数据兜底推断
        need_html_scan = (
            ("paged" not in cfg)
            or (not str(cfg.get("title") or "").strip())
            or (cfg.get("paged") is False and not cfg.get("sectionLabels"))
        )
        if need_html_scan and full_text is None:
            full_text = input_path.read_text(encoding="utf-8-sig", errors="replace")

        if "paged" in cfg and isinstance(cfg["paged"], bool):
            paged_val = cfg["paged"]
        elif cfg.get("hasAnyPageImg") is True:
            paged_val = True
        elif any(isinstance(a, dict) and str(a.get("scope", "")).startswith("sec") for a in raw_anns):
            paged_val = False
        elif full_text is not None and 'data-ann-scope="sec1-' in full_text:
            paged_val = False
        else:
            paged_val = True

        if not str(cfg.get("title") or "").strip() and full_text is not None:
            m_h1 = PAPER_TITLE_H1_RE.search(full_text)
            if m_h1:
                cfg["title"] = _strip_tags(m_h1.group(1))
            else:
                m_t = HTML_TITLE_RE.search(full_text)
                if m_t:
                    cfg["title"] = re.sub(r"\s*[—–\-]\s*双语对照阅读器\s*$", "", _strip_tags(m_t.group(1)))

        if not paged_val and not cfg.get("sectionLabels") and full_text is not None:
            sec_labels: dict[str, str] = {}
            for sm in SPREAD_BADGE_RE.finditer(full_text):
                sec_labels[sm.group(1)] = _strip_tags(sm.group(2))
            if sec_labels:
                cfg["sectionLabels"] = sec_labels

    # 应用外部 CLI 覆盖参数
    section_map = _parse_section_map(cfg.get("sectionMap"))
    override_map = _parse_section_map(override_section_map, warn_on_error=True) if override_section_map else {}
    if override_map:
        section_map.update(override_map)
    source_md = override_source_md.strip() if override_source_md.strip() else str(cfg.get("sourceMd") or "")
    stage = override_stage.strip() if override_stage.strip() else str(cfg.get("stage") or "")
    section_labels = cfg.get("sectionLabels") if isinstance(cfg.get("sectionLabels"), dict) else {}
    section_labels = {str(k): str(v) for k, v in section_labels.items()}

    title = str(cfg.get("title") or cfg.get("docStem") or input_path.stem).strip()

    def fmt_loc(page_num: int) -> str:
        if not page_num or page_num <= 0:
            return "前置说明"
        if paged_val:
            return f"第 {page_num} 页"
        return section_labels.get(str(page_num), f"第 {page_num} 节")

    norm_anns: list[dict[str, Any]] = []
    for raw_a in raw_anns:
        if not isinstance(raw_a, dict):
            continue
        scope_str = str(raw_a.get("scope") or "")
        pg = _safe_int(raw_a.get("page"), 0, fallback_scope=scope_str)
        loc_label = str(raw_a.get("locationLabel") or "").strip() or fmt_loc(pg)
        sec = str(raw_a.get("section") or "").strip()
        top_sec = str(raw_a.get("topSection") or "").strip() or sec
        existing_matched = str(raw_a.get("matchedSourceSection") or "").strip()
        if override_map:
            matched_src = match_section_file(section_map, sec, top_sec, loc_label) or existing_matched
        else:
            matched_src = existing_matched or match_section_file(section_map, sec, top_sec, loc_label)
        tags = _norm_tags(raw_a.get("tags"))
        side_raw = str(raw_a.get("side") or "").strip()
        side_val = side_raw if side_raw in ("en", "cn") else ("en" if scope_str.endswith("-en") else "cn")
        rec = {
            "id": str(raw_a.get("id") or ""),
            "scope": scope_str,
            "page": pg,
            "locationLabel": loc_label,
            "side": side_val,
            "start": _safe_int(raw_a.get("start"), 0),
            "end": _safe_int(raw_a.get("end"), 0),
            "color": str(raw_a.get("color") or ""),
            "bold": bool(raw_a.get("bold")),
            "underline": bool(raw_a.get("underline")),
            "strike": bool(raw_a.get("strike")),
            "replace": str(raw_a.get("replace") or "").strip(),
            "note": str(raw_a.get("note") or "").strip(),
            "tags": tags,
            "section": sec,
            "topSection": top_sec,
            "matchedSourceSection": matched_src,
            "blockKind": str(raw_a.get("blockKind") or ""),
            "pairId": str(raw_a.get("pairId") or ""),
            "pairIds": raw_a.get("pairIds") if isinstance(raw_a.get("pairIds"), list) else ([raw_a["pairId"]] if raw_a.get("pairId") else []),
            "pairEn": str(raw_a.get("pairEn") or "").strip(),
            "pairCn": str(raw_a.get("pairCn") or "").strip(),
            "quote": str(raw_a.get("quote") or "").strip(),
            "context": str(raw_a.get("context") or "").strip(),
            "createdAt": _safe_timestamp(raw_a.get("createdAt")),
            "updatedAt": _safe_timestamp(raw_a.get("updatedAt")),
        }
        rec["actionable"] = is_actionable(rec)
        rec["actionTypes"] = describe_action_types(rec)
        norm_anns.append(rec)

    norm_anns.sort(
        key=lambda a: (
            a["page"],
            0 if a["side"] == "en" else 1,
            a["start"],
            a["createdAt"],
        )
    )

    norm_gcs: list[dict[str, Any]] = []
    for raw_g in raw_gcs:
        if not isinstance(raw_g, dict):
            continue
        lvl = "section" if raw_g.get("level") == "section" else "doc"
        pg = _safe_int(raw_g.get("page"), 0) if lvl == "section" else 0
        loc_label = str(raw_g.get("locationLabel") or "").strip() or (
            "全文" if lvl == "doc" else fmt_loc(pg)
        )
        sec = str(raw_g.get("section") or "").strip()
        existing_gc_matched = str(raw_g.get("matchedSourceSection") or "").strip()
        if lvl == "section":
            if override_map:
                matched_src = match_section_file(section_map, sec, loc_label, fmt_loc(pg)) or existing_gc_matched
            else:
                matched_src = existing_gc_matched or match_section_file(section_map, sec, loc_label, fmt_loc(pg))
        else:
            matched_src = ""
        norm_gcs.append(
            {
                "id": str(raw_g.get("id") or ""),
                "level": lvl,
                "page": pg,
                "locationLabel": loc_label,
                "section": sec,
                "matchedSourceSection": matched_src,
                "tags": _norm_tags(raw_g.get("tags")),
                "note": str(raw_g.get("note") or "").strip(),
                "createdAt": _safe_timestamp(raw_g.get("createdAt")),
                "updatedAt": _safe_timestamp(raw_g.get("updatedAt")),
            }
        )

    norm_gcs.sort(
        key=lambda g: (0 if g["level"] == "doc" else 1, g["page"], g["createdAt"])
    )

    return {
        "inputFile": str(input_path),
        "extractionPath": extraction_path,
        "schemaVersion": version,
        "docId": str(cfg.get("docId") or ""),
        "seriesId": str(cfg.get("seriesId") or ""),
        "contentHash": str(cfg.get("contentHash") or ""),
        "title": title,
        "doi": str(cfg.get("doi") or ""),
        "sourcePdf": str(cfg.get("sourcePdf") or ""),
        "sourceMd": source_md,
        "stage": stage,
        "paged": bool(paged_val),
        "sectionMap": section_map,
        "sectionLabels": section_labels,
        "savedAt": saved_at,
        "sourceFilteredOutHighlightsCount": source_filtered_hl,
        "allAnnotations": norm_anns,
        "allGeneralComments": norm_gcs,
    }


def filter_and_build_pack(
    loaded: dict[str, Any],
    *,
    include_highlights: bool = False,
    tags: list[str] | None = None,
) -> tuple[dict[str, Any], int]:
    """按降噪与标签参数过滤并组装最终修订包字典，返回 (pack, exit_code)。"""
    all_anns: list[dict[str, Any]] = loaded["allAnnotations"]
    all_gcs: list[dict[str, Any]] = loaded["allGeneralComments"]
    source_filtered_hl = int(loaded.get("sourceFilteredOutHighlightsCount") or 0)
    tag_set = {t.strip().lower() for t in (tags or []) if t and t.strip()}

    raw_total = len(all_anns) + len(all_gcs)
    pure_hl_count = sum(1 for a in all_anns if not a["actionable"])

    if include_highlights:
        sel_anns = list(all_anns)
    else:
        sel_anns = [a for a in all_anns if a["actionable"]]
    filtered_out_hl = (len(all_anns) - len(sel_anns)) + source_filtered_hl

    sel_gcs = list(all_gcs)
    if tag_set:
        sel_anns = [
            a for a in sel_anns if any(t.lower() in tag_set for t in a.get("tags", []))
        ]
        sel_gcs = [
            g for g in sel_gcs if any(t.lower() in tag_set for t in g.get("tags", []))
        ]

    diagnostic = ""
    if raw_total == 0 and source_filtered_hl > 0:
        status = "filtered_empty"
        exit_code = 4
        diagnostic = (
            f"输入 JSON 修订包在浏览器导出时已默认降噪过滤 {source_filtered_hl} 条纯阅读高亮，当前无可执行修订指令。"
            "如需读取纯阅读高亮，请回到浏览器阅读器勾选「AI 导出包含纯阅读高亮」后重新导出，或直接提取 `*_已标注.html` 并加 `--include-highlights`。"
        )
    elif raw_total == 0:
        status = "empty_source"
        exit_code = 3
        diagnostic = (
            "未检测到任何批注、删改或宏观总评（#pts-saved-annotations 为空）。"
            "常见原因：可能发送了未点击「保存含标注 HTML」的原 HTML 文件，或标注仅留在浏览器 localStorage 中未导出。"
            "请回到浏览器阅读器点击「导出 AI 修订包 (MD/JSON)」或「保存含标注 HTML」后再提交。"
        )
    elif len(sel_anns) == 0 and len(sel_gcs) == 0:
        status = "filtered_empty"
        exit_code = 4
        if tag_set:
            diagnostic = (
                f"文件共含 {len(all_anns)} 条行内标注与 {len(all_gcs)} 条总评，"
                f"但按标签 {sorted(tag_set)} 筛选后无匹配条目。"
            )
        else:
            diagnostic = (
                f"文件共含 {len(all_anns)} 条纯阅读高亮（无标删/替换/批注/标签），"
                "已在默认降噪模式下过滤。如需读取纯阅读高亮，请追加 `--include-highlights` 参数。"
            )
    else:
        status = "ok"
        exit_code = 0

    pack = {
        "version": 2,
        "status": status,
        "exitCode": exit_code,
        "diagnostic": diagnostic,
        "inputFile": loaded["inputFile"],
        "extractionPath": loaded["extractionPath"],
        "sourceSchemaVersion": loaded["schemaVersion"],
        "docId": loaded["docId"],
        "seriesId": loaded["seriesId"],
        "contentHash": loaded["contentHash"],
        "title": loaded["title"],
        "doi": loaded["doi"],
        "sourcePdf": loaded["sourcePdf"],
        "sourceMd": loaded["sourceMd"],
        "stage": loaded["stage"],
        "paged": loaded["paged"],
        "sectionMap": loaded["sectionMap"],
        "sectionLabels": loaded["sectionLabels"],
        "includeHighlights": include_highlights,
        "filterTags": sorted(tag_set),
        "rawCounts": {
            "annotations": len(all_anns),
            "generalComments": len(all_gcs),
            "pureHighlights": pure_hl_count,
        },
        "filteredOutHighlightsCount": filtered_out_hl,
        "savedAt": loaded["savedAt"],
        "exportedAt": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "generalComments": sel_gcs,
        "annotations": sel_anns,
    }
    return pack, exit_code


def _md_quote(text: str) -> str:
    return "\n".join(f"> {ln}" for ln in (text or "").splitlines())


def render_markdown(pack: dict[str, Any]) -> str:
    gcs: list[dict[str, Any]] = pack["generalComments"]
    anns: list[dict[str, Any]] = pack["annotations"]
    is_paged = bool(pack["paged"])
    loc_unit = "页码、章节、上下文定位与中英配对段落" if is_paged else "节号、章节、上下文定位与中英配对段落"

    strike_cnt = sum(1 for a in anns if a.get("strike"))
    rep_cnt = sum(1 for a in anns if a.get("replace"))
    note_cnt = sum(1 for a in anns if a.get("note"))
    tag_cnt = sum(1 for a in anns if a.get("tags"))

    scope_desc = (
        "全部标注（含纯阅读高亮）"
        if pack["includeHighlights"]
        else f"仅修订指令（已降噪过滤 {pack['filteredOutHighlightsCount']} 条纯阅读高亮）"
    )
    if pack["filterTags"]:
        scope_desc += f" · 标签筛选：{', '.join(pack['filterTags'])}"

    doc_id_line = f"`{pack['docId'] or '未记录'}`"
    if pack.get("seriesId"):
        doc_id_line += f"（seriesId: `{pack['seriesId']}` / contentHash: `{pack['contentHash']}`）"

    lines = [
        f"# AI 修订包：{pack['title']}",
        "",
        f"- **状态**：`{pack['status']}`（提取路径：`{pack['extractionPath']}`，源模板 schema v{pack['sourceSchemaVersion']}）",
        f"- **docId**：{doc_id_line}",
        f"- **底本 PDF**：{pack['sourcePdf'] or '未提供'}",
        f"- **源稿 MD**：{pack['sourceMd'] or '未提供'}",
        f"- **所属阶段**：{pack['stage'] or '未指定'}",
        f"- **排版模式**：{'按页对照 (paged=true)' if is_paged else '流式分节 (paged=false)'}",
        f"- **DOI**：{pack['doi'] or '无'}",
        f"- **导出范围**：{scope_desc}",
        f"- **修订统计**：宏观总评 {len(gcs)} 条 · 行内条目 {len(anns)} 条（标删 {strike_cnt} / 替换 {rep_cnt} / 批注 {note_cnt} / 标签 {tag_cnt}）",
        f"- **提取时间**：{pack['exportedAt']}",
        "",
    ]

    if pack["diagnostic"]:
        lines.extend([f"> **提示**：{pack['diagnostic']}", ""])
        if not gcs and not anns:
            return "\n".join(lines).rstrip() + "\n"
    else:
        lines.extend(
            [
                f"> 请根据以下每条修订指令的「{loc_unit}、元素类型与分类标签」精确定位源论文对应位置执行修改：",
                "",
            ]
        )

    if gcs:
        lines.extend(["## 宏观总评（文档级 / 章节级）", ""])
        for idx, g in enumerate(gcs, start=1):
            g_title = "全文总评" if g["level"] == "doc" else f"{g['locationLabel']} 总评"
            tag_str = f" · 标签：{' / '.join(g['tags'])}" if g.get("tags") else ""
            lines.append(f"### 总评 #{idx}（{g_title}{tag_str}）")
            if g.get("section"):
                lines.append(f"- **对应章节**：{g['section']}")
            if g.get("matchedSourceSection"):
                lines.append(f"- **匹配源分节**：`{g['matchedSourceSection']}`")
            lines.append(f"- **修订意见**：{g['note'] or '（仅标签）'}")
            lines.append("")

    last_page: int | None = None
    for idx, a in enumerate(anns, start=1):
        if a["page"] != last_page:
            last_page = a["page"]
            lines.extend([f"## {a['locationLabel']}", ""])

        styles: list[str] = []
        if a.get("color") in COLOR_NAMES:
            styles.append(COLOR_NAMES[a["color"]])
        if a.get("bold"):
            styles.append("加粗")
        if a.get("underline"):
            styles.append("下划线")
        side_label = "英文栏" if a.get("side") == "en" else "中文栏"
        act_label = "+".join(a.get("actionTypes") or ["修订"])
        kind_raw = a.get("blockKind") or ""
        kind_label = BLOCK_KIND_LABELS.get(kind_raw, kind_raw or "未标注")
        tag_part = f" · 标签：{'/'.join(a['tags'])}" if a.get("tags") else ""
        lines.append(
            f"### 修订 #{idx}（{a['locationLabel']} · {side_label} · 动作：{act_label}{tag_part} · 元素：{kind_label}）"
        )
        sec_meta: list[str] = []
        if a.get("section"):
            sec_meta.append(f"最近标题：{a['section']}")
        if a.get("topSection") and a["topSection"] != a.get("section"):
            sec_meta.append(f"所属主节：{a['topSection']}")
        if sec_meta:
            lines.append(f"- **章节定位**：{' | '.join(sec_meta)}")
        if a.get("matchedSourceSection"):
            lines.append(f"- **匹配源分节**：`{a['matchedSourceSection']}`")
        pair_ids_list = [str(p) for p in (a.get("pairIds") or []) if p]
        if len(pair_ids_list) > 1:
            joined_pids = "`, `".join(pair_ids_list)
            lines.append(f"- **配对块 ID**：`{joined_pids}`（元素类型：`{kind_raw or 'body'}`）")
        elif a.get("pairId"):
            lines.append(f"- **配对块 ID**：`{a['pairId']}`（元素类型：`{kind_raw or 'body'}`）")
        if styles:
            lines.append(f"- **附带样式**：{'+'.join(styles)}")
        if a.get("strike"):
            lines.append("- **删除指令**：建议删除以下选中片段")
        if a.get("replace"):
            lines.append("- **原文 → 建议改为**：")
            lines.append(f"  - 原文：{a.get('quote') or '[选区]'}")
            lines.append(f"  - 建议改为：{a['replace']}")
        else:
            lines.append(f"- **选中文字**：{a.get('quote') or '[选区]'}")
        if a.get("note"):
            lines.append(f"- **修改批注**：{a['note']}")
        elif not a.get("actionable"):
            lines.append("- **修改批注**：（纯阅读高亮/样式标记）")
        if a.get("pairEn"):
            lines.append("- **完整配对英文原段（pairEn）**：")
            lines.append(_md_quote(a["pairEn"]))
        if a.get("pairCn"):
            lines.append("- **完整配对中文译段（pairCn）**：")
            lines.append(_md_quote(a["pairCn"]))
        if a.get("context"):
            lines.append(f"- **局部上下文**：{a['context']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _derive_out_paths(out_arg: str, fmt: str) -> tuple[Path | None, Path | None]:
    p = Path(out_arg)
    if fmt == "md":
        return p, None
    if fmt == "json":
        return None, p
    sfx = p.suffix.lower()
    if sfx == ".md":
        return p, p.with_suffix(".json")
    if sfx == ".json":
        return p.with_suffix(".md"), p
    return Path(f"{p}.md"), Path(f"{p}.json")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="从 paper-translate-skill 的 *_已标注.html 或 *_annotations.json 反向提取降噪 AI 修订包"
    )
    ap.add_argument("positional_input", nargs="?", help="已标注 HTML 或 annotations JSON 路径")
    ap.add_argument("--input", dest="flag_input", default="", help="输入文件路径（与位置参数二选一）")
    ap.add_argument(
        "--only-actionable",
        action="store_true",
        default=True,
        help="默认开启：仅提取标删/替换/批注/标签与宏观总评，过滤纯阅读高亮",
    )
    ap.add_argument(
        "--include-highlights",
        action="store_true",
        help="包含纯阅读高亮与 B/U 样式标记（覆盖默认降噪）",
    )
    ap.add_argument(
        "--tag",
        action="append",
        default=[],
        help="按快捷标签筛选（可重复，如 --tag 改写 --tag 核数）",
    )
    ap.add_argument(
        "--format",
        choices=["md", "json", "both"],
        default="md",
        help="输出格式：md / json / both（默认 md）",
    )
    ap.add_argument(
        "--out",
        default="",
        help="输出文件路径（省略时打印至 stdout；--format both 时须提供 --out）",
    )
    ap.add_argument("--section-map", default="", help="可选补充/覆盖章节到源分节映射（JSON 路径或内联 JSON）")
    ap.add_argument("--source-md", default="", help="可选补充/覆盖源稿 MD 路径")
    ap.add_argument("--stage", default="", help="可选补充/覆盖工作流阶段")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    in_str = args.flag_input or args.positional_input or ""
    if not in_str:
        print("错误：请提供输入文件（位置参数或 --input）", file=sys.stderr)
        sys.exit(2)
    if args.format == "both" and not args.out:
        print("错误：--format both 必须同时指定 --out <输出路径>", file=sys.stderr)
        sys.exit(2)

    try:
        loaded = load_source(
            Path(in_str),
            override_section_map=args.section_map,
            override_source_md=args.source_md,
            override_stage=args.stage,
        )
    except Exception as exc:
        print(f"提取失败：{exc}", file=sys.stderr)
        sys.exit(2)

    pack, exit_code = filter_and_build_pack(
        loaded,
        include_highlights=bool(args.include_highlights),
        tags=args.tag,
    )

    md_text = render_markdown(pack) if args.format in ("md", "both") else ""
    json_text = (
        json.dumps(pack, ensure_ascii=False, indent=2) + "\n"
        if args.format in ("json", "both")
        else ""
    )

    if args.out:
        md_out, json_out = _derive_out_paths(args.out, args.format)
        if md_out is not None:
            md_out.parent.mkdir(parents=True, exist_ok=True)
            md_out.write_text(md_text, encoding="utf-8")
        if json_out is not None:
            json_out.parent.mkdir(parents=True, exist_ok=True)
            json_out.write_text(json_text, encoding="utf-8")
        written = [str(p) for p in (md_out, json_out) if p is not None]
        print(
            f"status={pack['status']} path={pack['extractionPath']} "
            f"general={len(pack['generalComments'])} inline={len(pack['annotations'])} "
            f"filtered_hl={pack['filteredOutHighlightsCount']} out={','.join(written)}"
        )
        if pack["diagnostic"]:
            print(f"提示：{pack['diagnostic']}", file=sys.stderr)
    else:
        if args.format == "md":
            sys.stdout.write(md_text)
        else:
            sys.stdout.write(json_text)
        if pack["diagnostic"]:
            print(f"提示：{pack['diagnostic']}", file=sys.stderr)

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
