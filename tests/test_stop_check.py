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
    """요청마다 C29 를 넣어도 4문장 넘는 문단이 늘었다. 쓴 답변을 검사해 다음 요청 안내에 붙일 메모를 남긴다."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = pathlib.Path(d.name)
        p = mock.patch.object(prompt_hook, "OFF", self.dir / ".no-ai-off")
        p.start()
        self.addCleanup(p.stop)
        n = mock.patch.object(stop_check, "NOTES", self.dir / "notes")
        n.start()
        self.addCleanup(n.stop)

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

    def run_stop(self, data):
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(data, ensure_ascii=False).encode("utf-8")))
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="cp949")
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", out):
            stop_check.main()
        out.flush()
        return raw.getvalue()

    def test_main_does_not_block_and_leaves_note(self):
        # 막으면 Claude 가 답변 전체를 다시 써서 사용자 화면에 같은 답이 두 번 나왔다.
        out = self.run_stop({"last_assistant_message": LONG, "session_id": "abc-1"})
        self.assertEqual(out, b"")
        note = stop_check.take_note("abc-1")
        self.assertIn("4문장", note)
        self.assertIn("다시 쓰지 않고", note)
        self.assertEqual(stop_check.take_note("abc-1"), "")

    def test_short_answer_leaves_no_note(self):
        self.run_stop({"last_assistant_message": SHORT, "session_id": "abc-2"})
        self.assertEqual(stop_check.take_note("abc-2"), "")

    def test_session_id_cannot_leave_notes_folder(self):
        self.assertIsNone(stop_check.note_path("../.."))
        self.assertIsNone(stop_check.note_path(None))
        self.assertEqual(stop_check.note_path("a/../b").parent, stop_check.NOTES)

    def test_prompt_hook_adds_note_once(self):
        self.run_stop({"last_assistant_message": LONG, "session_id": "abc-3"})

        def prompt():
            stdin = io.TextIOWrapper(io.BytesIO(json.dumps({"session_id": "abc-3"}).encode("utf-8")))
            out = io.StringIO()
            with mock.patch.object(sys, "argv", ["prompt_hook.py"]), \
                    mock.patch.object(sys, "stdin", stdin), \
                    mock.patch.object(prompt_hook, "refresh", lambda: None), \
                    contextlib.redirect_stdout(out):
                prompt_hook.main()
            return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("지난 답변에 4문장", prompt())
        self.assertNotIn("지난 답변에 4문장", prompt())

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
