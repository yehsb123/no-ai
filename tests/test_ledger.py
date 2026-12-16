import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "lint"))
import flywheel  # noqa: E402
import ledger  # noqa: E402


class IdsInTest(unittest.TestCase):
    def test_trailer_ids_and_noise(self):
        body = "제목\n\n본문 설명\n플라이휠: 0a1b2c3d4e5f, RC49-5606db7 EC49-2026W51 아무말 C49\n"
        self.assertEqual(ledger.ids_in(body), ["0a1b2c3d4e5f", "RC49-5606db7", "EC49-2026W51"])

    def test_no_trailer(self):
        self.assertEqual(ledger.ids_in("플라이휠 줄 없음 0a1b2c3d4e5f"), [])


def git(root, *args, date="2026-12-01T10:00:00"):
    env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   check=True, capture_output=True, env=env)


class GitHistoryTest(unittest.TestCase):
    """임시 저장소에서 커밋이 고친 규칙과 플라이휠 줄을 찾는다."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.attrs = self.root / "attrs"
        git(self.root, "init", "-q")
        self.rule = self.root / "rules" / "1-공통.md"
        self.rule.parent.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, text, msg, date):
        self.rule.write_text(text, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", msg, date=date)

    def test_rules_touched_born_and_trailer(self):
        a = "# 공통\n\n## C01 첫 규칙\n\n첫 문장.\n"
        self.commit(a, "C01 넣음", "2026-12-01T10:00:00")
        b = a.replace("첫 문장.", "첫 문장을 고쳤다.")
        self.commit(b, "C01 고침\n\n플라이휠: 0a1b2c3d4e5f", "2026-12-02T10:00:00")
        # 새 규칙 앞의 빈 줄은 바로 앞 규칙(C01)을 고친 것으로 세지 않는다.
        c = b + "\n## C02 둘째 규칙\n\n둘째 문장.\n"
        self.commit(c, "C02 넣음\n\n플라이휠: 111111111111 아무말", "2026-12-03T10:00:00")
        # 제목만 바꾼 규칙은 새 규칙이 아니다.
        d = c.replace("## C01 첫 규칙", "## C01 바뀐 제목")
        self.commit(d, "C01 제목", "2026-12-04T10:00:00")
        (self.root / "other.txt").write_text("x", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "규칙 밖\n\n플라이휠: 222222222222 0a1b2c3d4e5f",
            date="2026-12-05T10:00:00")

        changes = ledger.rule_changes(self.root, "2000-01-01", self.attrs)
        self.assertEqual([(c["day"], c["rules"], c["born"]) for c in changes], [
            ("2026-12-01", ["C01"], ["C01"]),
            ("2026-12-02", ["C01"], []),
            ("2026-12-03", ["C02"], ["C02"]),
            ("2026-12-04", ["C01"], []),
        ])
        done = ledger.applied(self.root, "2000-01-01")
        self.assertEqual(set(done), {"0a1b2c3d4e5f", "111111111111", "222222222222"})
        # 같은 id 가 두 커밋에 있으면 처음 커밋을 남긴다.
        self.assertEqual(done["0a1b2c3d4e5f"][1], "2026-12-02")
        self.assertEqual(done["0a1b2c3d4e5f"][0], changes[1]["commit"])

    def test_not_a_repository(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ledger.applied(d, "2000-01-01"), {})
            self.assertEqual(ledger.rule_changes(d, "2000-01-01", pathlib.Path(d) / "a"), [])


class VerdictTest(unittest.TestCase):
    def test_cases(self):
        day = "2026-11-01"
        self.assertEqual(ledger.verdict(5.0, 1.0, 100, 100, day, "2026-11-15")[0], "측정 중")
        self.assertEqual(ledger.verdict(5.0, 1.0, 10, 100, day, "2026-11-16")[0], "잴 수 없음")
        self.assertEqual(ledger.verdict(0.5, 0.0, 100, 100, day, "2026-11-16")[0], "잴 수 없음")
        self.assertEqual(ledger.verdict(None, 0.0, 100, 100, day, "2026-11-16")[0], "잴 수 없음")
        self.assertEqual(ledger.verdict(5.0, 4.0, 100, 100, day, "2026-11-16")[0], "효과 있음")
        self.assertEqual(ledger.verdict(5.0, 4.1, 100, 100, day, "2026-11-16")[0], "효과 없음")
        self.assertEqual(ledger.verdict(5.0, 9.0, 100, 100, day, "2026-11-16")[0], "효과 없음")


class BookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.tmp.name) / "장부.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_last_line_wins_and_bad_status(self):
        ledger.decide(self.path, ["aaaaaaaaaaaa"], "기각", "겹침", when="2026-12-01T00:00")
        ledger.decide(self.path, ["aaaaaaaaaaaa"], "대기", "", when="2026-12-02T00:00")
        ledger.decide(self.path, ["bbbbbbbbbbbb"], "보류", "원문 없음", when="2026-12-02T00:00")
        book = ledger.decisions(self.path)
        self.assertEqual(book["aaaaaaaaaaaa"]["status"], "대기")
        self.assertEqual(book["bbbbbbbbbbbb"]["why"], "원문 없음")
        with self.assertRaises(ValueError):
            ledger.decide(self.path, ["aaaaaaaaaaaa"], "반영", "")

    def test_status_precedence(self):
        book = {"aaaaaaaaaaaa": {"id": "aaaaaaaaaaaa", "status": "기각", "why": "겹침", "when": "2026-12-01T00:00"},
                "cccccccccccc": {"id": "cccccccccccc", "status": "대기", "why": "", "when": "2026-12-01T00:00"}}
        done = {"aaaaaaaaaaaa": ("abc1234", "2026-12-03")}
        until = "2026-12-10T00:00"
        # 커밋이 장부보다 앞선다.
        self.assertEqual(ledger.status_of("aaaaaaaaaaaa", "2026-12-01T00:00", book, done, until)["status"], "반영")
        # 장부 전 --done 으로 비운 후보는 기각, 다시 대기로 돌린 후보는 대기.
        self.assertEqual(ledger.status_of("dddddddddddd", "2026-12-01T00:00", {}, {}, until)["status"], "기각")
        self.assertEqual(ledger.status_of("cccccccccccc", "2026-12-01T00:00", book, {}, until)["status"], "대기")
        self.assertEqual(ledger.status_of("eeeeeeeeeeee", "2026-12-11T00:00", {}, {}, until)["status"], "대기")


def cand(cid, when="2026-12-10T01:00", sort="지적", hit=()):
    return {"id": cid, "when": when, "session": "s", "sort": sort, "user": "말", "ai": "답", "hit": list(hit)}


class BooksTest(unittest.TestCase):
    """flywheel.books 가 후보 단계, 효과 판정, 보강 대기를 한데 모은다."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.book = pathlib.Path(self.tmp.name) / "장부.jsonl"
        rules = [{"id": "C49", "checks": ["x"]}, {"id": "C05", "checks": ["x"]}, {"id": "C08", "checks": []}]
        self.rules = rules
        # 2026-11-01 에 C49 와 C05 를 고쳤다. C49 는 줄었고 C05 는 그대로다.
        self.days = {}
        for i in range(1, 15):
            self.days[f"2026-10-{17 + i:02d}" if 17 + i <= 31 else f"2026-11-{17 + i - 31:02d}"] = {
                "answers": 10, "hits": {"C49": 5, "C05": 1}}
        for i in range(2, 16):
            self.days[f"2026-11-{i:02d}"] = {"answers": 10, "hits": {"C49": 1, "C05": 1}}
        self.changes = [{"commit": "abc1234", "day": "2026-11-01", "rules": ["C05", "C08", "C49"], "born": []}]

    def tearDown(self):
        self.tmp.cleanup()

    def run_books(self, eff=None, base=None, done=None, recent=None):
        """recent 는 engine.effect 에 since 를 준 값. {since: {규칙: (안내, 또 어김)}}."""
        self.since_seen = []

        def effect(folder, since=""):
            self.since_seen.append(since)
            return (recent or {}).get(since, eff or {})

        with mock.patch.object(flywheel, "BOOK", self.book), \
                mock.patch.object(flywheel.ledger, "applied", return_value=done or {}), \
                mock.patch.object(flywheel.ledger, "rule_changes", return_value=self.changes), \
                mock.patch.object(flywheel.engine, "effect", side_effect=effect), \
                mock.patch.object(flywheel, "engine_base", return_value=(eff or {}, base or {})):
            return flywheel.books([cand("aaaaaaaaaaaa"), cand("bbbbbbbbbbbb")], self.days, {}, self.rules, {},
                                  "2026-12-16")

    def test_effects_items_and_pending(self):
        ledger.decide(self.book, ["bbbbbbbbbbbb"], "기각", "겹침")
        b = self.run_books(eff={"C49": (20, 10)}, base={"C49": [20, 4]},
                           done={"aaaaaaaaaaaa": ("abc1234", "2026-11-01")})
        verdicts = {e["rule"]: e["verdict"] for e in b["effects"]}
        # 자동 검사가 없는 C08 은 재지 않는다.
        self.assertEqual(verdicts, {"C05": "효과 없음", "C49": "효과 있음"})
        self.assertEqual([it["id"] for it in b["items"]], ["RC05-abc1234", "EC49-2026W51"])
        self.assertEqual([c["status"] for c in b["cands"]], ["반영", "기각"])
        self.assertEqual(b["pending"], 2)

    def test_engine_item_needs_enough_guidance(self):
        b = self.run_books(eff={"C49": (9, 9)}, base={"C49": [20, 4]})
        self.assertNotIn("EC49-2026W51", [it["id"] for it in b["items"]])

    def test_no_engine_item_when_never_repeated(self):
        # 엔진 전 기준도 0%, 안내 뒤도 0% 면 0 >= 0 이지만 보강할 까닭이 없다.
        b = self.run_books(eff={"C49": (20, 0)}, base={"C49": [20, 0]})
        self.assertNotIn("EC49-2026W51", [it["id"] for it in b["items"]])

    def test_engine_effect_counts_from_last_fix(self):
        # C49 는 11/01 에 고쳤고 E 보강을 12/10 에 반영했다. 그 뒤 안내만 세면 덜 어기므로 다시 올라오지 않는다.
        done = {"EC49-2026W49": ("def5678", "2026-12-10")}
        b = self.run_books(eff={"C49": (40, 20)}, base={"C49": [20, 4]}, done=done,
                           recent={"2026-12-10": {"C49": (12, 1)}})
        self.assertIn("2026-12-10", self.since_seen)
        self.assertNotIn("EC49-2026W51", [it["id"] for it in b["items"]])

    def test_judged_item_leaves_queue(self):
        ledger.decide(self.book, ["RC05-abc1234"], "보류", "문장 다시 보기")
        b = self.run_books()
        item = [it for it in b["items"] if it["id"] == "RC05-abc1234"][0]
        self.assertEqual(item["status"], "보류")
        self.assertTrue(item["why"].startswith("2026-11-01 수정(abc1234)"))
        self.assertEqual(b["pending"], 2)


class JudgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.tmp.name)
        self.book_path, self.state = d / "장부.jsonl", d / "state.json"
        cands = [dict(cand("aaaaaaaaaaaa"), status="대기"), dict(cand("bbbbbbbbbbbb"), status="반영")]
        items = [{"id": "RC05-abc1234", "rule": "C05", "why": "근거", "status": "대기"}]
        self.fake = {"cands": cands, "items": items, "effects": [], "changes": [], "pending": 2}
        self.patches = [mock.patch.object(flywheel, "BOOK", self.book_path),
                        mock.patch.object(flywheel, "STATE", self.state),
                        mock.patch.object(flywheel, "cached_book", return_value=self.fake)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def quiet(self, fn, *args):
        with mock.patch("builtins.print"):
            return fn(*args)

    def test_unknown_id_writes_nothing(self):
        self.assertEqual(self.quiet(flywheel.judge_ids, ["aaaaaaaaaaaa", "ffffffffffff"], "기각", "겹침"), 1)
        self.assertFalse(self.book_path.exists())

    def test_reason_required(self):
        self.assertEqual(self.quiet(flywheel.judge_ids, ["aaaaaaaaaaaa"], "기각", " "), 1)
        self.assertFalse(self.book_path.exists())

    def test_applied_cannot_be_rejected(self):
        self.assertEqual(self.quiet(flywheel.judge_ids, ["bbbbbbbbbbbb"], "기각", "겹침"), 1)

    def test_reject_writes_book(self):
        self.assertEqual(self.quiet(flywheel.judge_ids, ["aaaaaaaaaaaa"], "기각", "겹침"), 0)
        self.assertEqual(ledger.decisions(self.book_path)["aaaaaaaaaaaa"]["status"], "기각")
        self.assertIn("pending", json.loads(self.state.read_text(encoding="utf-8")))

    def test_done_rejects_rest(self):
        self.assertEqual(self.quiet(flywheel.judge_rest, ""), 0)
        book = ledger.decisions(self.book_path)
        self.assertEqual(set(book), {"aaaaaaaaaaaa", "RC05-abc1234"})
        self.assertEqual(book["aaaaaaaaaaaa"]["why"], "토킹에서 넣지 않음")
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["pending"], 0)


if __name__ == "__main__":
    unittest.main()
