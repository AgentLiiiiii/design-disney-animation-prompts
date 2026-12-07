#!/usr/bin/env python3
"""Unit tests for scripts/validate_prompt.py."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import validate_prompt as vp  # noqa: E402


VALID_PROMPT = """资产参考
- @图片1：锁定主角闹闹的五官、短发蓝挑染与条纹睡衣（不沿用原图六宫格排版与静态站姿）。

情节概括
晨光柔和的卧室里，闹闹大字酣睡，手机闹铃响起后他惊醒、鼻涕泡破掉并开心查看面试提醒。

时间线
00:00-00:01.5
高位俯拍中景，闹闹四肢大张平躺酣睡，鼻尖挂着大鼻涕泡随呼吸起伏。

00:01.5-00:03
切至床头柜近景，手机亮起显示 7:00 并急促响铃震动，水杯水面泛起涟漪。

00:03-00:04.5
切至闹闹近景，他猛然睁眼缩肩，鼻涕泡同步破掉，愣住约 0.5 秒后露出灿烂笑容。

00:04.5-00:06
切回侧面中景，右肩先微沉蓄力再沿大弧线甩向床头柜，拍空后摸到手机点停闹铃。

00:06-00:08
闹闹举起手机接近视线时明显减速稳住，镜头切过肩近景，提醒卡片弹回定格“今日重要事件：面试”。

全局约束
严格保持 @图片1 闹闹的外观与比例连续，动作中保持完整立体体积；不出现六宫格分屏或画面闪烁。
无画面外挂字幕（仅保留手机屏幕内文字）、无背景音乐、无旁白、无对白。
"""


class ValidatePromptTests(unittest.TestCase):
    def test_valid_raw_prompt_passes(self) -> None:
        res = vp.validate_prompt(VALID_PROMPT, expected_duration=Decimal("8"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["segments"], 5)
        self.assertEqual(res["duration"], 8.0)

    def test_valid_fenced_prompt_passes_require_code_block(self) -> None:
        fenced = f"```text\n{VALID_PROMPT.strip()}\n```\n"
        res = vp.validate_prompt(
            fenced, expected_duration=Decimal("8"), require_code_block=True
        )
        self.assertTrue(res["ok"], res)

    def test_catches_shortened_timecodes_like_naonao_v1(self) -> None:
        bad = (
            VALID_PROMPT.replace("00:00-00:01.5", "00:00-01.5")
            .replace("00:01.5-00:03", "01.5-03")
            .replace("00:03-00:04.5", "03-04.5")
            .replace("00:04.5-00:06", "04.5-06")
            .replace("00:06-00:08", "06-08")
        )
        res = vp.validate_prompt(bad, expected_duration=Decimal("8"))
        self.assertFalse(res["ok"])
        joined = "\n".join(res["errors"])
        self.assertIn("00:00-01.5", joined)
        self.assertIn("01.5-03", joined)

    def test_catches_em_dash_and_brackets(self) -> None:
        bad = VALID_PROMPT.replace("00:00-00:01.5", "[00:00—00:01.5]")
        res = vp.validate_prompt(bad, expected_duration=Decimal("8"))
        self.assertFalse(res["ok"])
        self.assertTrue(any("格式错误" in e for e in res["errors"]))

    def test_catches_non_half_second_grid(self) -> None:
        bad = VALID_PROMPT.replace("00:01.5", "00:01.2")
        res = vp.validate_prompt(bad, expected_duration=Decimal("8"))
        self.assertFalse(res["ok"])
        self.assertTrue(any("0.5 秒网格" in e for e in res["errors"]))

    def test_catches_gap_overlap_and_reset(self) -> None:
        gap = VALID_PROMPT.replace("00:01.5-00:03", "00:02-00:03")
        res_gap = vp.validate_prompt(gap)
        self.assertFalse(res_gap["ok"])
        self.assertTrue(any("空档" in e for e in res_gap["errors"]))

        overlap = VALID_PROMPT.replace("00:03-00:04.5", "00:02.5-00:04.5")
        res_ov = vp.validate_prompt(overlap)
        self.assertFalse(res_ov["ok"])
        self.assertTrue(any("重叠" in e for e in res_ov["errors"]))

        reset = VALID_PROMPT.replace("00:03-00:04.5", "00:00-00:04.5")
        res_rs = vp.validate_prompt(reset)
        self.assertFalse(res_rs["ok"])
        self.assertTrue(any("重置" in e for e in res_rs["errors"]))

    def test_catches_duration_mismatch_and_out_of_range(self) -> None:
        res_mismatch = vp.validate_prompt(VALID_PROMPT, expected_duration=Decimal("10"))
        self.assertFalse(res_mismatch["ok"])
        self.assertTrue(any("不一致" in e for e in res_mismatch["errors"]))

        too_short = VALID_PROMPT.replace("00:01.5-00:03", "00:01.5-00:03").split(
            "00:03-00:04.5"
        )[0] + "\n全局约束\n保持一致。\n无字幕、无背景音乐、无旁白。\n"
        res_short = vp.validate_prompt(too_short)
        self.assertFalse(res_short["ok"])
        self.assertTrue(any("4–30 秒" in e for e in res_short["errors"]))

    def test_catches_missing_bans_and_supports_allow_output(self) -> None:
        no_bgm_ban = VALID_PROMPT.replace("无背景音乐、", "")
        res1 = vp.validate_prompt(no_bgm_ban)
        self.assertFalse(res1["ok"])
        self.assertTrue(any("无背景音乐" in e for e in res1["errors"]))

        res2 = vp.validate_prompt(no_bgm_ban, allow_outputs={"background-music"})
        self.assertTrue(res2["ok"], res2)

    def test_catches_wrong_section_order_and_private_params(self) -> None:
        bad_param = VALID_PROMPT + "\n--ar 16:9\n"
        res = vp.validate_prompt(bad_param)
        self.assertFalse(res["ok"])
        self.assertTrue(any("私有参数" in e for e in res["errors"]))

    def test_framework_examples_all_pass(self) -> None:
        fw_path = SKILL_DIR / "references" / "prompt-framework.md"
        fw_text = fw_path.read_text(encoding="utf-8")
        blocks = re.findall(r"```text\r?\n(.*?)\r?\n```", fw_text, re.S)
        self.assertEqual(len(blocks), 4, "Expected 1 template + 3 examples")
        expected = [Decimal("10"), Decimal("6"), Decimal("12"), Decimal("10")]
        for idx, (blk, dur) in enumerate(zip(blocks, expected)):
            res = vp.validate_prompt(blk, expected_duration=dur)
            self.assertTrue(res["ok"], f"Framework block {idx} failed: {res}")

    def test_cli_utf8_bom_file_and_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "prompt_bom.txt"
            p.write_text(VALID_PROMPT, encoding="utf-8-sig")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_DIR / "validate_prompt.py"), str(p), "--duration", "8"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(data["ok"])

        proc_in = subprocess.run(
            [sys.executable, str(SCRIPT_DIR / "validate_prompt.py"), "-", "--duration", "8"],
            input=VALID_PROMPT,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc_in.returncode, 0, proc_in.stdout + proc_in.stderr)


if __name__ == "__main__":
    unittest.main()
