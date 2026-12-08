import contextlib
import importlib.util
import io
import pathlib
import sys
import tempfile
import unittest

LINT = pathlib.Path(__file__).resolve().parent.parent / "lint"
FIX = pathlib.Path(__file__).resolve().parent / "deck_fixtures"
sys.path.insert(0, str(LINT))
import deck_check  # noqa: E402

B = deck_check.new_block


def deck(*slides, kind="html"):
    return {"source": "시험.html", "kind": kind,
            "slides": [{"no": i, "blocks": list(bs)} for i, bs in enumerate(slides, 1)]}


def ids(result, slide=None):
    return [(p["slide"], p["check"]) for p in result["problems"] if slide is None or p["slide"] == slide]


class SourceFooterTest(unittest.TestCase):
    """화면 아래 출처 줄은 발표자 노트로 가야 한다(P07)."""

    def test_keyword_lines_are_source_lines(self):
        for t in ["출처: 사내 설문 결과", "Source: annual survey", "2025.11.03 조회", "자료: 품질팀 월간 집계"]:
            self.assertTrue(deck_check.is_source_line(t), t)

    def test_date_with_document_name_is_source_line(self):
        self.assertTrue(deck_check.is_source_line("2024.06 물류 현황 보고서"))
        self.assertTrue(deck_check.is_source_line("고객 만족 조사 리포트, 2025-03"))

    def test_plain_footer_text_is_not_source_line(self):
        for t in ["3 / 24", "고객 불만 처리 과제", "2026년 1월 확정", "보고서 초안을 함께 고칩니다"]:
            self.assertFalse(deck_check.is_source_line(t), t)

    def test_small_bottom_source_line_is_reported(self):
        foot = B("출처: 사내 설문 2025.11", y=0.93, h=0.02, px=18)
        self.assertEqual(deck_check.source_footer([B("제목", y=0.1, px=56), foot]), [foot])

    def test_same_text_high_on_slide_or_large_is_not_footer(self):
        self.assertEqual(deck_check.source_footer([B("출처: 사내 설문 2025.11", y=0.3, px=18)]), [])
        self.assertEqual(deck_check.source_footer([B("출처 문서를 먼저 찾습니다", y=0.9, px=40)]), [])

    def test_speaker_note_is_not_footer(self):
        self.assertEqual(deck_check.source_footer([B("출처: 사내 설문 2025.11", note=True)]), [])

    def test_attribution_right_under_quote_is_allowed(self):
        quote = B("“한 화면에서 끝나야 다시 씁니다”", x=0.2, y=0.70, w=0.6, h=0.08, px=40)
        who = B("품질팀 과장, 2025 인터뷰 기록", x=0.2, y=0.80, w=0.3, h=0.03, px=20)
        self.assertEqual(deck_check.source_footer([quote, who]), [])

    def test_keyword_under_quote_is_still_source_line(self):
        quote = B("“한 화면에서 끝나야 다시 씁니다”", x=0.2, y=0.70, w=0.6, h=0.08, px=40)
        src = B("출처: 2025 인터뷰 기록", x=0.2, y=0.80, w=0.3, h=0.03, px=20)
        self.assertEqual(deck_check.source_footer([quote, src]), [src])

    def test_attribution_far_from_quote_is_source_line(self):
        quote = B("“한 화면에서 끝나야 다시 씁니다”", x=0.2, y=0.30, w=0.6, h=0.08, px=40)
        who = B("품질팀 과장, 2025 인터뷰 기록", x=0.2, y=0.92, w=0.3, h=0.03, px=20)
        self.assertEqual(deck_check.source_footer([quote, who]), [who])


class EnglishRatioTest(unittest.TestCase):
    """영어가 많은 판이 "영어가 너무 많고"라는 말을 들었다(P05)."""

    def test_counts_latin_and_hangul_letters(self):
        self.assertEqual(deck_check.count_letters("AS-IS 지금, KPI 3개"), (7, 3))
        self.assertEqual(deck_check.count_letters(""), (0, 0))

    def test_ratio_over_limit_is_problem_and_notes_are_excluded(self):
        d = deck([B("Pipeline overview and setup"), B("흐름"),
                  B("노트는 한글만 길게 적어 비율을 낮추려 해도 세지 않습니다", note=True)])
        r = deck_check.run_checks(d)
        self.assertIn((0, "english_ratio"), ids(r))
        self.assertEqual(r["info"]["english"]["latin"], 24)
        self.assertEqual(r["info"]["english"]["hangul"], 2)

    def test_ratio_under_limit_passes(self):
        r = deck_check.run_checks(deck([B("고객 불만 처리 흐름과 회신 순서를 AS-IS 와 비교")]))
        self.assertNotIn((0, "english_ratio"), ids(r))

    def test_limit_is_an_option(self):
        d = deck([B("고객 불만 처리 흐름과 회신 순서를 AS-IS 와 비교")])
        self.assertIn((0, "english_ratio"), ids(deck_check.run_checks(d, english_max=0.1)))

    def test_slide_without_letters_does_not_divide_by_zero(self):
        r = deck_check.run_checks(deck([B("12 / 24")]))
        self.assertEqual(r["info"]["english"]["ratio"], 0.0)


class TermsTest(unittest.TestCase):
    """AS-IS 를 "지금 상태"로 바꿔 쓴 판이 "as-is to-be 어디 갔누"라는 말을 들었다(C37)."""

    def test_parse_pairs(self):
        self.assertEqual(deck_check.parse_terms(["AS-IS=지금 상태", " TO-BE = 바뀐 모습 "]),
                         [("AS-IS", "지금 상태"), ("TO-BE", "바뀐 모습")])

    def test_bad_pair_is_rejected(self):
        for bad in ["AS-IS", "=지금", "AS-IS="]:
            with self.assertRaises(ValueError):
                deck_check.parse_terms([bad])

    def test_both_names_in_deck_is_problem_with_slides(self):
        d = deck([B("AS-IS 흐름")], [B("지금 상태의 처리 순서")], [B("as-is 다시")])
        got = deck_check.mixed_terms(d, [("AS-IS", "지금 상태")])
        self.assertEqual(got, [{"a": "AS-IS", "a_slides": [1, 3], "b": "지금 상태", "b_slides": [2]}])

    def test_one_name_only_passes_and_notes_do_not_count(self):
        d = deck([B("AS-IS 흐름")], [B("지금 상태를 말로 풀어 줍니다", note=True)])
        self.assertEqual(deck_check.mixed_terms(d, [("AS-IS", "지금 상태")]), [])


class RemovedSentencesTest(unittest.TestCase):
    """덜어 낸 판에서 사용자가 쓴 문장이 빠진 일이 있었다(P13, C40)."""

    def test_units_split_on_sentence_end_and_drop_short_pieces(self):
        self.assertEqual(deck_check.sentence_units("현장 기록을 먼저 모읍니다. 그다음 묶습니다.  01"),
                         ["현장 기록을 먼저 모읍니다.", "그다음 묶습니다."])

    def test_lists_sentences_missing_from_new_deck(self):
        old = deck([B("현장 기록을 먼저 모읍니다."), B("고객이 쓰는 말을 그대로 적습니다")], [B("두괄식으로 결론부터 말합니다")])
        new = deck([B("현장 기록을   먼저 모읍니다.")], [B("고객이 쓰는 말을 그대로 적습니다 (예시)")])
        self.assertEqual(deck_check.removed_sentences(old, new), [(2, "두괄식으로 결론부터 말합니다")])

    def test_notes_are_not_compared(self):
        old = deck([B("노트에만 있던 긴 설명 문장입니다", note=True)])
        self.assertEqual(deck_check.removed_sentences(old, deck([B("새 제목")])), [])

    def test_removed_sentences_do_not_change_problem_count(self):
        old = deck([B("두괄식으로 결론부터 말합니다")])
        r = deck_check.run_checks(deck([B("새 제목")]), prev=old)
        self.assertEqual(r["review"], [{"slide": 1, "text": "두괄식으로 결론부터 말합니다"}])
        self.assertEqual(r["problems"], [])


class OrphanLineTest(unittest.TestCase):
    """자동 줄바꿈으로 마지막 줄에 한 어절만 남은 글(U01)."""

    def test_one_word_on_wrapped_last_line(self):
        self.assertTrue(deck_check.is_orphan(B("고객과 함께 확인합니다", lines=2, last_line="확인합니다", last_wrapped=True)))

    def test_two_words_or_single_line_pass(self):
        self.assertFalse(deck_check.is_orphan(B("고객과 함께 확인합니다", lines=2, last_line="함께 확인합니다", last_wrapped=True)))
        self.assertFalse(deck_check.is_orphan(B("확인합니다", lines=1, last_line="확인합니다", last_wrapped=False)))

    def test_forced_break_is_not_orphan(self):
        self.assertFalse(deck_check.is_orphan(B("고객과<br>확인", lines=2, last_line="확인", last_wrapped=False)))

    def test_unmeasured_block_is_undetermined(self):
        self.assertIsNone(deck_check.is_orphan(B("파워포인트 글", lines=None)))


class SlideChecksTest(unittest.TestCase):
    def test_small_text_and_overflow_are_reported_with_slide(self):
        r = deck_check.run_checks(deck([B("제목", px=56)], [B("작은 설명", px=16), B("넘친 글", y=0.5, overflow="장 밖으로 나감")]))
        self.assertEqual(sorted(ids(r, 2)), [(2, "overflow"), (2, "small_text")])
        self.assertEqual(ids(r, 1), [])

    def test_small_note_is_not_small_text(self):
        r = deck_check.run_checks(deck([B("노트 글", px=12, note=True)]))
        self.assertNotIn("small_text", [c for _, c in ids(r)])

    def test_unmeasured_items_are_listed_as_undetermined_not_problems(self):
        r = deck_check.run_checks(deck([B("파워포인트 글", lines=None, overflow=None, px=None)], kind="pptx"))
        self.assertEqual(r["problems"], [])
        self.assertEqual(sorted(r["undetermined"]), ["orphan_line", "overflow", "overlap", "small_text"])


class OverlapTest(unittest.TestCase):
    """문장과 범례 상자가 겹친 판이 "글씨 짤리는 거 있는데"라는 말을 들었다."""

    def test_overlapping_text_boxes_are_reported_once(self):
        a = B("범례 상자 글", x=0.10, y=0.50, w=0.30, h=0.10)
        b = B("겹친 설명 문장", x=0.20, y=0.52, w=0.30, h=0.10)
        r = deck_check.run_checks(deck([a, b, B("떨어진 글", x=0.6, y=0.1, w=0.2, h=0.05)]))
        self.assertEqual(ids(r), [(1, "overlap")])

    def test_blocks_from_different_click_steps_do_not_overlap(self):
        a = B("첫 단계 글", x=0.1, y=0.5, w=0.3, h=0.1, steps=[0, 1])
        b = B("같은 곳에 바뀌어 나온 글", x=0.1, y=0.5, w=0.3, h=0.1, steps=[2])
        self.assertEqual(ids(deck_check.run_checks(deck([a, b]))), [])
        b["steps"] = [1, 2]
        self.assertEqual(ids(deck_check.run_checks(deck([a, b]))), [(1, "overlap")])

    def test_glyph_boxes_decide_overlap_when_measured(self):
        # "+ = 합계" 처럼 사이에 다른 칸을 끼운 글은 전체 테두리가 그 칸을 덮지만 글자끼리는 닿지 않는다.
        eq = B("+ = 합계", x=0.40, y=0.80, w=0.25, h=0.05, steps=[0],
               boxes=[[0, 0.40, 0.80, 0.02, 0.05], [0, 0.55, 0.80, 0.10, 0.05]])
        chip = B("개발자", x=0.45, y=0.80, w=0.08, h=0.05, steps=[0], boxes=[[0, 0.45, 0.80, 0.08, 0.05]])
        self.assertEqual(ids(deck_check.run_checks(deck([eq, chip]))), [])
        chip["boxes"] = [[0, 0.41, 0.80, 0.08, 0.05]]
        self.assertEqual(ids(deck_check.run_checks(deck([eq, chip]))), [(1, "overlap")])

    def test_boxes_are_compared_within_the_same_step(self):
        # 단계마다 자리를 옮기는 글은 그 단계에서 잰 자리끼리만 비교한다.
        label = B("품질팀", steps=[0, 1], boxes=[[0, 0.1, 0.3, 0.1, 0.05], [1, 0.8, 0.3, 0.1, 0.05]])
        quote = B("인용 글", steps=[0, 1], boxes=[[0, 0.1, 0.4, 0.3, 0.05], [1, 0.1, 0.3, 0.3, 0.05]])
        self.assertEqual(ids(deck_check.run_checks(deck([label, quote]))), [])

    def test_huge_decoration_text_is_not_overflow_or_overlap(self):
        ghost = B("01", x=-0.05, y=0.2, w=0.4, h=0.7, px=690, overflow="장 밖으로 나감")
        title = B("문제 정의", x=0.1, y=0.4, w=0.3, h=0.08, px=72)
        self.assertEqual(ids(deck_check.run_checks(deck([ghost, title]))), [])

    def test_touching_edges_and_unrendered_blocks_pass(self):
        a = B("윗줄", x=0.1, y=0.10, w=0.3, h=0.05)
        b = B("아랫줄", x=0.1, y=0.149, w=0.3, h=0.05)
        self.assertEqual(ids(deck_check.run_checks(deck([a, b]))), [])
        c = B("파워포인트 글", x=0.1, y=0.1, w=0.3, h=0.1, overflow=None, lines=None)
        d = B("파워포인트 글 둘", x=0.1, y=0.1, w=0.3, h=0.1, overflow=None, lines=None)
        self.assertNotIn("overlap", [x for _, x in ids(deck_check.run_checks(deck([c, d])))])


class UnreachedTest(unittest.TestCase):
    def test_slides_never_shown_are_problems(self):
        d = deck([B("첫 장")], [B("둘째 장")])
        d["unreached"] = [2]
        self.assertEqual(ids(deck_check.run_checks(d)), [(2, "unreached_slide")])


class IgnoreTest(unittest.TestCase):
    def test_ignore_by_slide_and_check(self):
        d = deck([B("작은 설명", px=16)], [B("작은 설명", px=16)])
        r = deck_check.run_checks(d, ignores=deck_check.parse_ignores(["1:small_text"]))
        self.assertEqual(ids(r), [(2, "small_text")])

    def test_star_ignores_check_on_every_slide(self):
        d = deck([B("작은 설명", px=16)], [B("작은 설명", px=16)])
        self.assertEqual(ids(deck_check.run_checks(d, ignores=deck_check.parse_ignores(["*:small_text"]))), [])

    def test_unknown_check_id_is_rejected(self):
        for bad in ["1:없는검사", "small_text", "가:small_text"]:
            with self.assertRaises(ValueError):
                deck_check.parse_ignores([bad])


class NoaiTest(unittest.TestCase):
    """장마다 화면 글자와 노트를 NO-AI 규칙으로 검사하고, 노트에서 걸린 것은 따로 표시한다."""

    def test_screen_and_note_hits_are_split(self):
        d = deck([B("빠르게 — 그리고 정확하게"), B("노트에서도 — 를 씁니다", note=True), B("문제없는 제목")])
        noai = [p for p in deck_check.run_checks(d)["problems"] if p["check"] == "noai"]
        self.assertEqual(sorted((p["slide"], p["where"], p["rule"]) for p in noai),
                         [(1, "노트", "C01"), (1, "화면", "C01")])


class CheckTableTest(unittest.TestCase):
    def test_every_problem_id_is_declared_in_table(self):
        declared = {c[0] for c in deck_check.CHECKS}
        self.assertEqual(len(declared), len(deck_check.CHECKS))
        self.assertTrue({"source_footer", "english_ratio", "small_text", "overflow", "orphan_line",
                         "mixed_terms", "removed_text", "noai", "overlap", "unreached_slide"} <= declared)


class OutputTest(unittest.TestCase):
    def run_main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = deck_check.main(list(argv))
        return code, out.getvalue()

    def test_missing_file_exits_2(self):
        code, out = self.run_main(str(FIX / "없는파일.html"))
        self.assertEqual(code, 2)
        self.assertIn("열 수 없습니다", out)

    def test_human_output_names_slide_and_check(self):
        r = deck_check.run_checks(deck([B("제목")], [B("출처: 사내 설문 2025.11", y=0.93, px=24)]))
        text = deck_check.format_text(r)
        self.assertIn("2장 [source_footer] 출처 줄: '출처: 사내 설문 2025.11'", text)
        self.assertIn("문제 1건", text)


def has_module(name):
    return importlib.util.find_spec(name) is not None


@unittest.skipUnless(has_module("playwright"), "Playwright 가 없으면 브라우저 시험을 건너뜁니다")
class HtmlExtractTest(unittest.TestCase):
    """브라우저로 연 장표를 공통 모델로 바꾸는지 본다."""

    @classmethod
    def setUpClass(cls):
        try:
            # 브라우저를 닫는 데 오래 걸리는 PC 가 있어 한 번만 띄운다.
            cls.stacked, cls.stepped = deck_check.extract_all([str(FIX / "stacked.html"), str(FIX / "stepped.html")])
        except deck_check.BrowserMissing as e:
            raise unittest.SkipTest(str(e))

    def blocks(self, d, no):
        return d["slides"][no - 1]["blocks"]

    def find(self, d, no, word):
        return next(b for b in self.blocks(d, no) if word in b["text"])

    def test_finds_slides_and_notes(self):
        self.assertEqual(len(self.stacked["slides"]), 3)
        notes = [b for b in self.blocks(self.stacked, 1) if b["note"]]
        self.assertEqual([b["text"] for b in notes], ["첫 장에서 말할 내용입니다. 출처는 2025년 사내 설문입니다."])

    def test_position_and_size_are_relative_to_1920(self):
        foot = self.find(self.stacked, 1, "출처")
        self.assertAlmostEqual(foot["y"], 1000 / 1080, places=2)
        self.assertAlmostEqual(foot["px"], 18, places=0)

    def test_ignored_element_is_not_extracted(self):
        self.assertFalse(any("장식 글자" in b["text"] for b in self.blocks(self.stacked, 1)))

    def test_orphan_line_is_measured(self):
        b = self.find(self.stacked, 2, "외톨이")
        self.assertGreaterEqual(b["lines"], 2)
        self.assertTrue(b["last_wrapped"])
        self.assertTrue(deck_check.is_orphan(b), b)
        fine = self.find(self.stacked, 2, "줄을 강제로")
        self.assertFalse(deck_check.is_orphan(fine), fine)

    def test_overflow_is_measured(self):
        self.assertTrue(self.find(self.stacked, 3, "넘치는").get("overflow"))
        self.assertEqual(self.find(self.stacked, 3, "제자리").get("overflow"), "")

    def test_stepped_deck_is_measured_at_every_step(self):
        self.assertEqual(len(self.stepped["slides"]), 2)
        late = self.find(self.stepped, 1, "마지막 단계")
        self.assertLess(late["px"], 22)
        self.assertEqual(late["steps"], [2])
        self.assertEqual(self.find(self.stepped, 1, "첫 장 제목")["steps"], [0, 1, 2])
        self.assertTrue(any("둘째 장" in b["text"] for b in self.blocks(self.stepped, 2)))

    def test_checks_on_extracted_fixture(self):
        found = set(ids(deck_check.run_checks(self.stacked)))
        self.assertTrue({(1, "source_footer"), (2, "orphan_line"), (3, "overflow")} <= found, found)
        self.assertNotIn((2, "orphan_line"), set(ids(deck_check.run_checks(self.stepped))))


@unittest.skipUnless(has_module("pptx"), "python-pptx 가 없으면 PowerPoint 시험을 건너뜁니다")
class PptxExtractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from pptx import Presentation
        from pptx.util import Emu, Pt
        prs = Presentation()
        prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)
        s = prs.slides.add_slide(prs.slide_layouts[6])
        box = s.shapes.add_textbox(Emu(0), Emu(6400000), Emu(6000000), Emu(300000))
        run = box.text_frame.paragraphs[0].add_run()
        run.text = "출처: 사내 설문 2025.11"
        run.font.size = Pt(9)
        big = s.shapes.add_textbox(Emu(600000), Emu(600000), Emu(9000000), Emu(900000))
        r2 = big.text_frame.paragraphs[0].add_run()
        r2.text = "고객 불만 처리 흐름"
        r2.font.size = Pt(28)
        s.notes_slide.notes_text_frame.text = "출처 문서는 노트에 적습니다"
        # 노트 쪽에서 본문 자리 표시자를 지운 장도 읽혀야 한다.
        s2 = prs.slides.add_slide(prs.slide_layouts[6])
        s2.shapes.add_textbox(Emu(600000), Emu(600000), Emu(9000000), Emu(900000)).text_frame.text = "둘째 장"
        ph = s2.notes_slide.notes_placeholder
        ph._element.getparent().remove(ph._element)
        d = tempfile.TemporaryDirectory()
        cls.addClassCleanup(d.cleanup)
        cls.path = pathlib.Path(d.name) / "시험.pptx"
        prs.save(str(cls.path))
        cls.deck = deck_check.extract_pptx(str(cls.path))

    def test_blocks_positions_sizes_and_notes(self):
        blocks = self.deck["slides"][0]["blocks"]
        foot = next(b for b in blocks if b["text"].startswith("출처:"))
        self.assertAlmostEqual(foot["y"], 6400000 / 6858000, places=3)
        self.assertAlmostEqual(foot["px"], 18, places=1)
        self.assertIsNone(foot["overflow"])
        self.assertIsNone(foot["lines"])
        self.assertEqual([b["text"] for b in blocks if b["note"]], ["출처 문서는 노트에 적습니다"])

    def test_notes_page_without_body_is_read(self):
        self.assertEqual([b["text"] for b in self.deck["slides"][1]["blocks"]], ["둘째 장"])

    def test_checks_run_and_render_only_items_are_undetermined(self):
        r = deck_check.run_checks(self.deck)
        self.assertIn((1, "source_footer"), ids(r))
        self.assertIn((1, "small_text"), ids(r))
        self.assertEqual(sorted(r["undetermined"]), ["orphan_line", "overflow", "overlap"])


if __name__ == "__main__":
    unittest.main()
