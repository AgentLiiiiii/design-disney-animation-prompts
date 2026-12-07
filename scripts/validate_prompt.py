#!/usr/bin/env python3
"""Validate Seedance 2.5 4-section Disney animation prompts.

Checks structural and formatting rules using Python 3 standard library only:
- Exact 4-section structure & order: 资产参考 -> 情节概括 -> 时间线 -> 全局约束
- At least one valid asset tag (@图片N / @视频N / @音频N or English equivalents)
- Strict MM:SS-MM:SS(.5) timecode format, 0.5s grid, starting at 00:00, continuous
  with no gaps/overlaps/resets, total duration 4-30s and matching --duration
- Default global audio/subtitle bans unless explicitly exempted via --allow-output
- Absence of unsupported platform private flags (--ar, --seed, weight syntax, etc.)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REQUIRED_SECTIONS = ["资产参考", "情节概括", "时间线", "全局约束"]
FORBIDDEN_HEADINGS = {
    "音效设计",
    "声音设计",
    "配乐设计",
    "建议生成设置",
    "生成设置建议",
    "设计摘要",
    "画面内容",
}

STRICT_TC_RE = re.compile(
    r"^(?P<sm>\d{2}):(?P<ss>\d{2}(?:\.\d+)?)-(?P<em>\d{2}):(?P<es>\d{2}(?:\.\d+)?)$"
)
LOOSE_TC_LIKE_RE = re.compile(
    r"^(?:[\[\(【]?\s*\d{1,2}(?::\d{1,2})?(?:\.\d+)?\s*[sS秒]?\s*[-—–~至到]\s*\d{1,2}(?::\d{1,2})?(?:\.\d+)?\s*[sS秒]?\s*[\]\)】]?)$"
)
ASSET_TAG_RE = re.compile(
    r"@(?:图片|视频|音频)\s*\d+|@(?:Image|Video|Audio)\s+\d+"
)
PRIVATE_PARAM_RE = re.compile(
    r"(?:^|\s)--(?:ar|seed|fps|cfg|ratio|duration|resolution|model|style|v)\b|\([^()]+:\s*\d+(?:\.\d+)?\)",
    re.IGNORECASE,
)
FENCE_RE = re.compile(r"^```[A-Za-z0-9_-]*\s*$")


def _parse_mmss(minutes_str: str, seconds_str: str) -> Optional[Decimal]:
    try:
        minutes = int(minutes_str)
        seconds = Decimal(seconds_str)
    except (ValueError, InvalidOperation):
        return None
    if minutes < 0 or seconds < 0 or seconds >= 60:
        return None
    return Decimal(minutes * 60) + seconds


def _is_half_second_grid(val: Decimal) -> bool:
    return (val * Decimal("2")) % Decimal("1") == Decimal("0")


def _extract_body_lines(
    raw_text: str, require_code_block: bool
) -> Tuple[List[Tuple[int, str]], List[str]]:
    """Return list of (1-based line_no, text) inside prompt body, plus any wrapper errors."""
    errors: List[str] = []
    raw_lines = raw_text.splitlines()
    fence_indices = [i for i, ln in enumerate(raw_lines) if FENCE_RE.match(ln.strip())]

    if not fence_indices:
        if require_code_block:
            errors.append("缺少单个 Markdown 代码块包装（使用了 --require-code-block）。")
            return [], errors
        return [(i + 1, ln) for i, ln in enumerate(raw_lines)], errors

    if len(fence_indices) != 2:
        errors.append(
            f"代码块围栏数量异常（找到 {len(fence_indices)} 个 ``` 行），提示词必须放在单个完整代码块中。"
        )
        return [], errors

    start_idx, end_idx = fence_indices
    before_stray = [
        i + 1 for i in range(0, start_idx) if raw_lines[i].strip()
    ]
    after_stray = [
        i + 1 for i in range(end_idx + 1, len(raw_lines)) if raw_lines[i].strip()
    ]
    if before_stray or after_stray:
        bad_lines = before_stray + after_stray
        errors.append(
            f"代码块外存在多余非空文本（行 {', '.join(map(str, bad_lines))}），请只传入提示词代码块正文。"
        )

    inner = [
        (i + 1, raw_lines[i]) for i in range(start_idx + 1, end_idx)
    ]
    return inner, errors


def _format_duration(val: Optional[Decimal]) -> Optional[float]:
    if val is None:
        return None
    return float(val)


def validate_prompt(
    text: str,
    expected_duration: Optional[Decimal] = None,
    require_code_block: bool = False,
    allow_outputs: Optional[set] = None,
) -> Dict[str, object]:
    allow = allow_outputs or set()
    errors: List[str] = []

    if not text.strip():
        return {
            "ok": False,
            "segments": 0,
            "duration": None,
            "errors": ["输入内容为空。"],
        }

    lines, wrapper_errors = _extract_body_lines(text, require_code_block)
    errors.extend(wrapper_errors)
    if not lines:
        return {
            "ok": False,
            "segments": 0,
            "duration": None,
            "errors": errors or ["提示词正文为空。"],
        }

    # Check private parameters anywhere in body
    for line_no, raw_ln in lines:
        m = PRIVATE_PARAM_RE.search(raw_ln)
        if m:
            errors.append(
                f"第 {line_no} 行包含疑似平台私有参数或权重语法“{m.group(0).strip()}”，请移至正文外。"
            )

    # Locate section headings
    found_headings: List[Tuple[str, int, int]] = []  # (heading, idx_in_lines, line_no)
    for idx, (line_no, raw_ln) in enumerate(lines):
        stripped = raw_ln.strip()
        if not stripped:
            continue

        # Detect decorated required headings like "## 资产参考" or "【时间线】" or "时间线（8秒）"
        decorated_match = None
        for sec in REQUIRED_SECTIONS:
            if stripped == sec:
                found_headings.append((sec, idx, line_no))
                decorated_match = None
                break
            cleaned = re.sub(r"^[#\s【\[\*]+|[】\]\*：:\s]+$", "", stripped)
            if cleaned == sec and stripped != sec:
                decorated_match = (sec, stripped)
                break
            if stripped.startswith(sec) and re.match(
                rf"^{sec}[\s（(].*$", stripped
            ):
                decorated_match = (sec, stripped)
                break
        if decorated_match:
            sec, actual = decorated_match
            errors.append(
                f"第 {line_no} 行标题格式不规范：“{actual}”，应纯写为“{sec}”（不带井号、括号或总时长）。"
            )
            found_headings.append((sec, idx, line_no))
            continue

        cleaned_other = re.sub(r"^[#\s【\[\*]+|[】\]\*：:\s]+$", "", stripped)
        if cleaned_other in FORBIDDEN_HEADINGS and len(stripped) <= 12:
            errors.append(
                f"第 {line_no} 行出现不允许的独立栏目“{stripped}”，代码块内只能包含四段：资产参考、情节概括、时间线、全局约束。"
            )

    # Verify required headings count and order
    counts = {sec: 0 for sec in REQUIRED_SECTIONS}
    for sec, _, _ in found_headings:
        counts[sec] += 1

    for sec in REQUIRED_SECTIONS:
        if counts[sec] == 0:
            errors.append(f"缺少必需段落标题：“{sec}”。")
        elif counts[sec] > 1:
            dup_lines = [str(ln) for s, _, ln in found_headings if s == sec]
            errors.append(
                f"段落标题“{sec}”重复出现（行 {', '.join(dup_lines)}），每段只能出现一次。"
            )

    if len(found_headings) == 4 and [h[0] for h in found_headings] != REQUIRED_SECTIONS:
        actual_order = " -> ".join(h[0] for h in found_headings)
        errors.append(
            f"四段顺序错误：当前为 {actual_order}，必须严格按 资产参考 -> 情节概括 -> 时间线 -> 全局约束 排列。"
        )

    if found_headings:
        first_idx = found_headings[0][1]
        for idx in range(0, first_idx):
            if lines[idx][1].strip():
                errors.append(
                    f"第 {lines[idx][0]} 行在首个段落标题“{found_headings[0][0]}”前存在多余正文。"
                )
                break

    # Extract each section's slice when present uniquely
    sections: Dict[str, List[Tuple[int, str]]] = {}
    if all(counts[sec] == 1 for sec in REQUIRED_SECTIONS):
        ordered = sorted(found_headings, key=lambda x: x[1])
        for i, (sec, start_idx, _) in enumerate(ordered):
            end_idx = ordered[i + 1][1] if i + 1 < len(ordered) else len(lines)
            sections[sec] = lines[start_idx + 1 : end_idx]

    # Non-empty check for all 4 sections
    for sec, sec_lines in sections.items():
        if not any(ln.strip() for _, ln in sec_lines):
            errors.append(f"段落“{sec}”正文为空。")

    # 1. Asset reference check
    if "资产参考" in sections:
        asset_text = "\n".join(ln for _, ln in sections["资产参考"])
        if not ASSET_TAG_RE.search(asset_text):
            errors.append(
                "“资产参考”中未检测到规范素材标签（如 @图片1、@视频1、@音频1）。"
            )

    # 2. Timeline check
    segment_count = 0
    final_end: Optional[Decimal] = None

    if "时间线" in sections:
        tl_lines = sections["时间线"]
        non_empty_tl = [(ln_no, ln.strip()) for ln_no, ln in tl_lines if ln.strip()]
        if non_empty_tl:
            first_ln_no, first_text = non_empty_tl[0]
            if not STRICT_TC_RE.match(first_text):
                if LOOSE_TC_LIKE_RE.match(first_text):
                    errors.append(
                        f"第 {first_ln_no} 行时间码格式错误：“{first_text}”，必须使用标准分秒格式如 00:00-00:03（起止两端均写完整分:秒，半角短横连接，无方括号）。"
                    )
                else:
                    errors.append(
                        f"第 {first_ln_no} 行：“时间线”标题后应直接接首个时间码，不能插入说明段落。"
                    )

        parsed_segments: List[Tuple[int, Decimal, Decimal, List[str]]] = []
        current_seg: Optional[Tuple[int, Decimal, Decimal, List[str]]] = None

        for ln_no, raw_ln in tl_lines:
            stripped = raw_ln.strip()
            if not stripped:
                continue

            m = STRICT_TC_RE.match(stripped)
            if m:
                start_val = _parse_mmss(m.group("sm"), m.group("ss"))
                end_val = _parse_mmss(m.group("em"), m.group("es"))
                if start_val is None or end_val is None:
                    errors.append(
                        f"第 {ln_no} 行时间码数值无效：“{stripped}”（秒数须小于 60）。"
                    )
                    current_seg = None
                    continue
                if not _is_half_second_grid(start_val) or not _is_half_second_grid(end_val):
                    errors.append(
                        f"第 {ln_no} 行时间码“{stripped}”不在 0.5 秒网格上（只允许整秒或 .5 秒）。"
                    )
                if end_val <= start_val:
                    errors.append(
                        f"第 {ln_no} 行时间码区间无效：“{stripped}”（结束时刻必须大于开始时刻）。"
                    )
                current_seg = (ln_no, start_val, end_val, [])
                parsed_segments.append(current_seg)
                continue

            if LOOSE_TC_LIKE_RE.match(stripped):
                # Avoid duplicating error if it was already flagged as the first line
                if not (non_empty_tl and ln_no == non_empty_tl[0][0]):
                    errors.append(
                        f"第 {ln_no} 行时间码格式错误：“{stripped}”，必须使用标准分秒格式如 00:00-00:03（起止两端均写完整分:秒，半角短横连接，无方括号）。"
                    )
                current_seg = None
                continue

            if current_seg is not None:
                current_seg[3].append(stripped)

        segment_count = len(parsed_segments)
        if segment_count == 0:
            errors.append("“时间线”中未解析到任何有效时间码区间。")
        else:
            first_seg_ln, first_start, _, _ = parsed_segments[0]
            if first_start != Decimal("0"):
                errors.append(
                    f"第 {first_seg_ln} 行首个时间码未从 00:00 开始（当前起点为 {first_start} 秒）。"
                )

            prev_end: Optional[Decimal] = None
            for seg_ln, s_val, e_val, body in parsed_segments:
                if not body:
                    errors.append(f"第 {seg_ln} 行时间码下缺少动作与镜头描述正文。")
                if prev_end is not None:
                    if s_val == Decimal("0"):
                        errors.append(
                            f"第 {seg_ln} 行时间码重置回了 00:00（上一段结束于 {prev_end} 秒），切镜后时间必须连续累加。"
                        )
                    elif s_val > prev_end:
                        errors.append(
                            f"第 {seg_ln} 行存在时间空档：上一段结束于 {prev_end} 秒，本段从 {s_val} 秒开始。"
                        )
                    elif s_val < prev_end:
                        errors.append(
                            f"第 {seg_ln} 行存在时间重叠：上一段结束于 {prev_end} 秒，本段从 {s_val} 秒开始。"
                        )
                prev_end = e_val

            final_end = parsed_segments[-1][2]
            if final_end < Decimal("4") or final_end > Decimal("30"):
                errors.append(
                    f"总时长为 {final_end} 秒，超出 Seedance 2.5 规范范围（4–30 秒）。"
                )
            if expected_duration is not None and final_end != expected_duration:
                errors.append(
                    f"时间线终点为 {final_end} 秒，与指定时长 {expected_duration} 秒不一致。"
                )

    # 3. Global constraints check
    if "全局约束" in sections:
        gc_text = "\n".join(ln for _, ln in sections["全局约束"])
        if "subtitles" not in allow:
            if not any(
                kw in gc_text for kw in ("无字幕", "无画面外挂字幕", "无外挂字幕")
            ):
                errors.append(
                    "“全局约束”缺少默认字幕禁令（应包含“无字幕”或道具文字场景下的“无画面外挂字幕”）。"
                )
        if "background-music" not in allow:
            if "无背景音乐" not in gc_text:
                errors.append("“全局约束”缺少默认的“无背景音乐”。")
        if "narration" not in allow:
            if "无旁白" not in gc_text:
                errors.append("“全局约束”缺少默认的“无旁白”。")

    return {
        "ok": len(errors) == 0,
        "segments": segment_count,
        "duration": _format_duration(final_end),
        "errors": errors,
    }


def _parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="校验 Seedance 2.5 迪士尼动画四段式提示词的结构、时间码与默认约束。"
    )
    parser.add_argument(
        "file",
        nargs="?",
        default="-",
        help="UTF-8 提示词文件路径；省略或传 '-' 时从标准输入读取。",
    )
    parser.add_argument(
        "--duration",
        type=str,
        default=None,
        help="用户确认的目标总时长（秒，4-30，须在 0.5 秒网格上）。",
    )
    parser.add_argument(
        "--require-code-block",
        action="store_true",
        help="要求输入必须被单个 Markdown 代码块完整包裹。",
    )
    parser.add_argument(
        "--allow-output",
        action="append",
        choices=["subtitles", "background-music", "narration"],
        default=[],
        help="仅当用户明确要求时豁免对应默认禁令，可重复传入。",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    try:
        args = _parse_args(argv if argv is not None else sys.argv[1:])
    except SystemExit as exc:
        return 2 if exc.code != 0 else 0

    expected_duration: Optional[Decimal] = None
    if args.duration is not None:
        try:
            expected_duration = Decimal(args.duration)
        except InvalidOperation:
            print(
                json.dumps(
                    {"ok": False, "errors": [f"--duration 参数无效：{args.duration}"]},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 2
        if (
            expected_duration < Decimal("4")
            or expected_duration > Decimal("30")
            or not _is_half_second_grid(expected_duration)
        ):
            print(
                json.dumps(
                    {
                        "ok": False,
                        "errors": [
                            f"--duration 必须位于 4–30 秒且在 0.5 秒网格上：{args.duration}"
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 2

    try:
        if args.file == "-":
            if hasattr(sys.stdin, "reconfigure"):
                sys.stdin.reconfigure(encoding="utf-8-sig")
            raw_text = sys.stdin.read()
        else:
            raw_text = Path(args.file).read_text(encoding="utf-8-sig")
    except OSError as exc:
        print(
            json.dumps(
                {"ok": False, "errors": [f"读取输入失败：{exc}"]},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2

    result = validate_prompt(
        raw_text,
        expected_duration=expected_duration,
        require_code_block=args.require_code_block,
        allow_outputs=set(args.allow_output),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
