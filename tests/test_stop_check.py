import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

LINT = pathlib.Path(__file__).resolve().parent.parent / "lint"
sys.path.insert(0, str(LINT))
import prompt_hook  # noqa: E402
import stop_check  # noqa: E402

LONG = ("규칙 파일을 고쳐도 답변의 문단 길이는 줄지 않았습니다. 요청마다 전문을 넣고 있기 때문입니다. "
        "그래서 답변을 쓴 뒤 검사하는 훅을 붙입니다. 이 훅은 한 번만 되돌립니다.")
SHORT = ("규칙 파일을 고쳐도 답변의 문단 길이는 줄지 않았습니다. 요청마다 전문을 넣고 있기 때문입니다.\n\n"
         "그래서 답변을 쓴 뒤 검사하는 훅을 붙입니다. 이 훅은 한 번만 되돌립니다.")


class StopCheckTest(unittest.TestCase):
    """요청마다 C29 를 넣어도 4문장 넘는 문단이 늘었다. 쓴 답변을 검사해 한 번 되돌린다."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = pathlib.Path(d.name)
        p = mock.patch.object(prompt_hook, "OFF", self.dir / ".no-ai-off")
        p.start()
        self.addCleanup(p.stop)

    def transcript(self, *rows):
        f = self.dir / "t.jsonl"
        f.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
        return str(f)

    def test_long_paragraph_blocks_once(self):
        r = stop_check.reason({"last_assistant_message": LONG})
        self.assertIn("4문장", r)
        self.assertIsNone(stop_check.reason({"last_assistant_message": LONG, "stop_hook_active": True}))

    def test_short_paragraphs_pass(self):
        self.assertIsNone(stop_check.reason({"last_assistant_message": SHORT}))

    def test_quotes_and_code_not_counted(self):
        text = SHORT + '\n\n```\n가. 나. 다. 라. 마.\n```\n\n주인님 말은 "가. 나. 다. 라."였습니다. 그대로 적었습니다.'
        self.assertIsNone(stop_check.reason({"last_assistant_message": text}))

    def test_english_answer_and_off_pass(self):
        self.assertIsNone(stop_check.reason({"last_assistant_message": "One. Two. Three. Four. Five."}))
        prompt_hook.OFF.touch()
        self.assertIsNone(stop_check.reason({"last_assistant_message": LONG}))

    def test_reads_last_answer_from_transcript(self):
        path = self.transcript(
            {"type": "user", "message": {"content": "질문"}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": SHORT}]}},
            {"type": "user", "message": {"content": "다음 질문"}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": LONG}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
            {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": SHORT}]}},
        )
        self.assertIn("4문장", stop_check.reason({"transcript_path": path}))

    def test_new_user_turn_clears_old_answer(self):
        path = self.transcript(
            {"type": "assistant", "message": {"content": [{"type": "text", "text": LONG}]}},
            {"type": "user", "message": {"content": "다음 질문"}},
        )
        self.assertIsNone(stop_check.reason({"transcript_path": path}))

    def test_main_prints_block_json(self):
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps({"last_assistant_message": LONG}).encode("utf-8")))
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="cp949")
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", out):
            stop_check.main()
        out.flush()
        got = json.loads(raw.getvalue().decode("utf-8"))
        self.assertEqual(got["decision"], "block")
        self.assertIn("4문장", got["reason"])

    def test_broken_input_prints_nothing(self):
        stdin = io.TextIOWrapper(io.BytesIO(b"{broken"))
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw)
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", out):
            stop_check.main()
        out.flush()
        self.assertEqual(raw.getvalue(), b"")


if __name__ == "__main__":
    unittest.main()
