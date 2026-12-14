import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "lint"))
import engine  # noqa: E402
import prompt_hook  # noqa: E402


def line(kind, content, **extra):
    return json.dumps({"type": kind, "message": {"content": content}, **extra}, ensure_ascii=False)


def fake_check(text):
    out = []
    if "3 가지" in text:
        out.append(("C49", "개수 표기", "3 가지"))
    if "—" in text:
        out += [("C01", "em dash", "—"), ("C01", "em dash", "—")]
    return out


class EngineTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = pathlib.Path(d.name)
        self.log = self.dir / "engine"

    def transcript(self, *lines):
        f = self.dir / "t.jsonl"
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f

    def test_last_answer_is_text_after_the_last_user_request(self):
        f = self.transcript(
            line("user", "첫 요청"),
            line("assistant", [{"type": "text", "text": "옛 답변입니다."}]),
            line("user", "둘째 요청"),
            line("assistant", [{"type": "text", "text": "앞부분입니다."}]),
            line("user", [{"type": "tool_result", "tool_use_id": "x", "content": "결과"}]),
            line("assistant", [{"type": "text", "text": "서브에이전트 글"}], isSidechain=True),
            line("assistant", [{"type": "tool_use", "name": "Bash", "input": {}}]),
            line("assistant", [{"type": "text", "text": "뒷부분입니다."}]),
        )
        self.assertEqual(engine.last_answer(f)[0], "앞부분입니다.\n\n뒷부분입니다.")

    def test_missing_transcript_gives_empty(self):
        self.assertEqual(engine.last_answer(self.dir / "없음.jsonl"), ("", ""))

    def test_hits_keep_one_per_rule(self):
        self.assertEqual(engine.hits("3 가지 — 끝", fake_check),
                         [("C49", "개수 표기", "3 가지"), ("C01", "em dash", "—")])

    def test_note_shows_rule_and_text(self):
        self.assertIn('C49 개수 표기: "3 가지"', engine.note([("C49", "개수 표기", "3 가지")]))
        self.assertEqual(engine.note([]), "")

    def test_run_tells_rule_and_measures_repeat(self):
        f = self.transcript(line("user", "요청"), line("assistant", [{"type": "text", "text": "방법은 3 가지입니다."}]))
        self.assertIn("C49", engine.run(f, "s1", fake_check, self.log))
        # 다음 답변에서 같은 규칙을 또 어겼다.
        f = self.transcript(line("user", "요청"), line("assistant", [{"type": "text", "text": "또 3 가지입니다."}]))
        engine.run(f, "s1", fake_check, self.log)
        # 그다음 답변은 지켰다.
        f = self.transcript(line("user", "요청"), line("assistant", [{"type": "text", "text": "세 번째 답은 깨끗합니다."}]))
        self.assertEqual(engine.run(f, "s1", fake_check, self.log), "")
        self.assertEqual(engine.effect(self.log), {"C49": (2, 1)})
        logged = (self.log / "log.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("3 가지", logged)

    def test_sessions_are_measured_separately(self):
        f = self.transcript(line("user", "요청"), line("assistant", [{"type": "text", "text": "방법은 3 가지입니다."}]))
        engine.run(f, "s1", fake_check, self.log)
        engine.run(f, "s2", fake_check, self.log)
        self.assertEqual(engine.effect(self.log), {})

    def test_queued_request_does_not_check_same_text_twice(self):
        """답하는 도중에 보낸 요청은 user 줄로 남지 않아, 지난번 검사한 줄에서 멈춰야 한다."""
        first = [line("user", "요청"), line("assistant", [{"type": "text", "text": "방법은 3 가지입니다."}], uuid="a1")]
        f = self.transcript(*first)
        self.assertIn("C49", engine.run(f, "s1", fake_check, self.log))
        queued = json.dumps({"type": "attachment", "attachment": {"type": "queued_command"}})
        f = self.transcript(*first, queued, line("assistant", [{"type": "text", "text": "이어서 깨끗한 답입니다."}], uuid="a2"))
        self.assertEqual(engine.run(f, "s1", fake_check, self.log), "")
        self.assertEqual(engine.effect(self.log), {"C49": (1, 0)})

    def test_skipped_turn_clears_last_notice(self):
        f = self.transcript(line("user", "요청"), line("assistant", [{"type": "text", "text": "방법은 3 가지입니다."}], uuid="a1"))
        engine.run(f, "s1", fake_check, self.log)
        f = self.transcript(line("user", "요청"), line("assistant", [{"type": "text", "text": "done"}], uuid="a2"))
        engine.run(f, "s1", fake_check, self.log)
        f = self.transcript(line("user", "요청"), line("assistant", [{"type": "text", "text": "또 3 가지입니다."}], uuid="a3"))
        engine.run(f, "s1", fake_check, self.log)
        # 영어 답변 차례에서 안내가 지워져, 셋째 답변은 안내받지 않은 답변으로 본다.
        self.assertEqual(engine.effect(self.log), {})

    def test_english_answer_is_skipped(self):
        f = self.transcript(line("user", "req"), line("assistant", [{"type": "text", "text": "3 items"}]))
        self.assertEqual(engine.run(f, "s1", fake_check, self.log), "")


class PromptHookTest(unittest.TestCase):
    def test_note_about_last_answer_comes_first_in_context(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        base = pathlib.Path(d.name)
        f = base / "t.jsonl"
        f.write_text(line("user", "요청") + "\n" + line("assistant", [{"type": "text", "text": "방법은 3 가지가 있습니다."}]) + "\n", encoding="utf-8")
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["prompt_hook.py"]), \
                mock.patch.object(prompt_hook, "OFF", base / ".no-ai-off"), \
                mock.patch.object(prompt_hook, "refresh", lambda: None), \
                mock.patch.object(prompt_hook, "ENGINE", base / "engine"), \
                mock.patch.object(prompt_hook, "LIVE", base / "no-ai-live"), \
                mock.patch.object(prompt_hook, "hook_input", lambda: {"transcript_path": str(f), "session_id": "s1"}), \
                contextlib.redirect_stdout(out):
            prompt_hook.main()
        ctx = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertIn('바로 전 답변에서 어긴 규칙: C49 개수 표기: "3 가지"', ctx)
        self.assertLess(ctx.index("바로 전 답변"), ctx.index("공통 규칙"))


if __name__ == "__main__":
    unittest.main()
