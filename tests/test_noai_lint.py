import io
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "lint"))
import noai_lint  # noqa: E402

FENCE = "`" * 3


def paras(text):
    return [p for _, p in noai_lint.paragraphs(noai_lint.prose_lines(text))]


def hit_ids(text, domain="공통"):
    return {h[1] for h in noai_lint.run(text, domain, noai_lint.load_rules())}


class ParagraphsTest(unittest.TestCase):
    def test_blank_line_heading_table_and_list_split_paragraphs(self):
        text = "\n".join([
            "# 제목",
            "첫 줄입니다.",
            "이어지는 줄입니다.",
            "",
            "둘째 문단입니다.",
            "| 칸 | 값 |",
            "- 목록 항목입니다.",
            "1. 번호 항목입니다.",
            "마지막 문단입니다.",
        ])
        self.assertEqual(paras(text), [
            "첫 줄입니다. 이어지는 줄입니다.",
            "둘째 문단입니다.",
            "목록 항목입니다.",
            "번호 항목입니다.",
            "마지막 문단입니다.",
        ])

    def test_paragraph_keeps_its_first_line_number(self):
        lines = noai_lint.prose_lines("\n\n셋째 줄에서 시작합니다.\n넷째 줄입니다.")
        self.assertEqual(noai_lint.paragraphs(lines), [(3, "셋째 줄에서 시작합니다. 넷째 줄입니다.")])

    def test_code_block_and_indented_lines_are_not_prose(self):
        text = "\n".join([
            "본문입니다.",
            FENCE,
            "코드 안의 글입니다.",
            FENCE,
            "    들여쓴 줄입니다.",
            "다시 본문입니다.",
        ])
        self.assertEqual(paras(text), ["본문입니다.", "다시 본문입니다."])

    def test_empty_text_has_no_paragraph(self):
        self.assertEqual(paras(""), [])


class SentenceCountTest(unittest.TestCase):
    def test_counts_sentence_endings(self):
        self.assertEqual(noai_lint.sentence_count("하나입니다. 둘입니다! 셋인가요? 넷입니다."), 4)

    def test_period_inside_number_is_not_an_ending(self):
        self.assertEqual(noai_lint.sentence_count("속도가 1.5배 빨라졌습니다."), 1)

    def test_quoted_sentences_are_not_counted(self):
        p = '그는 "괜찮습니다. 금방 끝납니다."라고 했습니다. 회의는 “다음 주에 합니다. 확정입니다.” 로 끝났습니다.'
        self.assertEqual(noai_lint.sentence_count(p), 2)

    def test_four_sentences_trigger_paragraph_length_check(self):
        self.assertIn("C29", hit_ids("하나입니다. 둘입니다. 셋입니다. 넷입니다."))
        self.assertNotIn("C29", hit_ids("하나입니다. 둘입니다. 셋입니다."))


class LoadRulesTest(unittest.TestCase):
    def test_repository_rules_load_with_checks_and_exceptions(self):
        by_id = {r["id"]: r for r in noai_lint.load_rules()}
        self.assertEqual(by_id["C29"]["domain"], "공통")
        self.assertEqual(by_id["C29"]["checks"], [("내장", "문단길이")])
        self.assertEqual(by_id["C29"]["except"], {"메신저", "대화"})
        self.assertEqual(by_id["C49"]["except"], {"메신저", "발표", "에세이"})
        self.assertEqual(by_id["G03"]["domain"], "고객")

    def test_parses_temporary_rule_folder_and_skips_fenced_headings(self):
        rule = "\n".join([
            "# 시험 규칙",
            "",
            "## X01 첫 규칙",
            "",
            "설명 문장입니다.",
            "",
            FENCE,
            "## X99 코드 블록 안의 제목",
            "검사: 줄 `무시`",
            FENCE,
            "",
            "검사: 줄 `금지어`",
            "검사: 제목 `요약$`",
            "제외: 메신저, 발표",
            "",
            "## X02 검사 없는 규칙",
            "",
            "검사 없이 읽기만 합니다.",
        ])
        with tempfile.TemporaryDirectory() as d:
            folder = pathlib.Path(d)
            (folder / "3-시험.md").write_text(rule, encoding="utf-8")
            old = noai_lint.RULES
            noai_lint.RULES = folder
            try:
                rules = noai_lint.load_rules()
            finally:
                noai_lint.RULES = old
        self.assertEqual([r["id"] for r in rules], ["X01", "X02"])
        self.assertEqual(rules[0]["domain"], "시험")
        self.assertEqual(rules[0]["checks"], [("줄", "금지어"), ("제목", "요약$")])
        self.assertEqual(rules[0]["except"], {"메신저", "발표"})
        self.assertEqual(rules[1]["checks"], [])
        self.assertEqual(rules[1]["except"], set())


class CodeCheckTest(unittest.TestCase):
    """`검사: 코드` 는 본문이 아니라 화면 소스를 본다. 색과 움직임 값은 본문을 뽑을 때 지워진다."""

    RULE = "\n".join([
        "# 시험 규칙",
        "",
        "## X01 보라 그라데이션",
        "",
        "검사: 코드 `linear-gradient\\([^)]*#7c3aed`",
        "",
        "## X02 글 속 금지어",
        "",
        "검사: 줄 `금지어`",
    ])

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        folder = pathlib.Path(d.name)
        (folder / "3-시험.md").write_text(self.RULE, encoding="utf-8")
        (folder / "1-공통.md").write_text("# 공통\n\n## X00 검사 없는 공통 규칙\n", encoding="utf-8")
        old = noai_lint.RULES
        noai_lint.RULES = folder
        self.addCleanup(setattr, noai_lint, "RULES", old)
        self.rules = noai_lint.load_rules()

    def ids(self, text, code=None):
        return {h[1] for h in noai_lint.run(text, "시험", self.rules, code)}

    def test_code_check_loads_as_its_own_kind(self):
        self.assertEqual(self.rules[1]["checks"], [("코드", "linear-gradient\\([^)]*#7c3aed")])
        self.assertEqual(noai_lint.code_domains(self.rules), ["시험"])

    def test_code_check_reads_source_and_skips_prose_only_input(self):
        css = ".hero { background: linear-gradient(135deg, #7c3aed, #db2777); }"
        self.assertEqual(self.ids(css), set())
        self.assertEqual(self.ids("", css), {"X01"})

    def test_prose_checks_do_not_read_source(self):
        self.assertEqual(self.ids("", "/* 금지어 */ a { color: red; }"), set())

    def test_comments_in_source_are_ignored_but_urls_stay(self):
        css = "\n".join([
            "/* 예전 값: linear-gradient(90deg, #7c3aed, #000) */",
            "a { background: url(https://x.test/a.png); }",
        ])
        page = "<!-- linear-gradient(90deg, #7c3aed, #000) -->\n<script>// linear-gradient(1deg, #7c3aed, #000)\nvar u = 'http://x.test';</script>"
        self.assertEqual(noai_lint.code_lines(css, "css")[1][1], "a { background: url(https://x.test/a.png); }")
        self.assertEqual({h[1] for h in noai_lint.run("", "시험", self.rules, css, "css")}, set())
        self.assertEqual({h[1] for h in noai_lint.run("", "시험", self.rules, page)}, set())
        self.assertIn("'http://x.test'", noai_lint.code_lines(page)[2][1])

    def test_comment_markers_inside_values_do_not_hide_later_source(self):
        # accept="image/*" 의 /* 를 주석으로 읽어 파일 뒤쪽이 통째로 검사에서 빠졌다.
        page = '<input type="file" accept="image/*">\n<p>it\'s</p>\n<div style="background: linear-gradient(1deg, #7c3aed, #fff)"></div>\n<style>/* x */</style>'
        self.assertEqual(self.ids("", page), {"X01"})
        # CSS 에는 // 주석이 없다. url(//cdn) 뒤를 지우면 같은 줄의 다음 규칙이 빠진다.
        css = "body{background:url(//cdn.x/bg.png)}.a{background:linear-gradient(1deg,#7c3aed,#fff)}"
        self.assertEqual({h[1] for h in noai_lint.run("", "시험", self.rules, css, "css")}, {"X01"})
        # HTML 속성의 //cdn 도 주석이 아니다.
        self.assertIn("controls", noai_lint.code_lines("<video src=//cdn.x/v.mp4 controls></video>")[0][1])

    def test_js_line_comments_skip_strings(self):
        js = "const a = 'http://x.test/*not*/'; // linear-gradient(1deg, #7c3aed, #fff)"
        self.assertEqual(noai_lint.code_lines(js, "js")[0][1].rstrip(), "const a = 'http://x.test/*not*/';")
        self.assertEqual(noai_lint.code_kind("a.tsx"), "js")
        self.assertEqual(noai_lint.code_kind("a.css"), "css")
        self.assertEqual(noai_lint.code_kind("a.vue"), "html")

    def test_overlong_minified_lines_are_skipped(self):
        line = "a{}" * (noai_lint.CODE_LINE_MAX // 3 + 1) + ".a{background:linear-gradient(1deg,#7c3aed,#fff)}"
        self.assertEqual(self.ids("", line), set())

    def test_source_line_numbers_survive_block_comments(self):
        code = "/* 한 줄\n둘째 줄 */\n.a { background: linear-gradient(0deg, #7c3aed, #fff); }"
        hits = noai_lint.run("", "시험", self.rules, code)
        self.assertEqual([(h[0], h[1]) for h in hits], [(3, "X01")])

    def test_cli_reads_html_and_css_files_as_source(self):
        page = "<style>.a{background:linear-gradient(1deg,#7c3aed,#fff)}</style>\n<p>금지어</p>\n"
        css = ".a{background:linear-gradient(1deg,#7c3aed,#fff)}\n"
        self.assertEqual({h[1] for h in noai_lint.run(noai_lint.html_prose(page), "시험", self.rules, page)}, {"X01", "X02"})
        with tempfile.TemporaryDirectory() as d:
            for name, body, want in (("a.html", page, 1), ("a.css", css, 1), ("a.md", css, 0)):
                f = pathlib.Path(d) / name
                f.write_text(body, encoding="utf-8")
                with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                    code = noai_lint.cmd_lint(f.read_text(encoding="utf-8"), f, "시험", self.rules)
                self.assertEqual(code, want, out.getvalue())

    def test_example_blocks_carry_their_format(self):
        ex = "\n".join([
            "# 예99 시험", "", "도메인: 시험", "걸린 규칙: X01", "",
            "## 고치기 전", "", FENCE + "css", ".a{background:linear-gradient(1deg,#7c3aed,#fff)}", FENCE, "",
            "## 고친 뒤", "", FENCE + "css", ".a{background:#1f2937}", FENCE,
        ])
        dom, named, before, after, kind = noai_lint.parse_example(ex)
        self.assertEqual((dom, named, kind), ("시험", {"X01"}, "css"))
        self.assertEqual({h[1] for h in noai_lint.run_example(before, kind, dom, self.rules)}, {"X01"})
        self.assertEqual(noai_lint.run_example(after, kind, dom, self.rules), [])

    def test_example_with_mixed_formats_is_rejected(self):
        ex = "\n".join([
            "도메인: 시험", "걸린 규칙: X01",
            "## 고치기 전", "", FENCE + "css", "a{}", FENCE,
            "## 고친 뒤", "", FENCE + "text", "글", FENCE,
        ])
        self.assertIsNone(noai_lint.parse_example(ex))


class RepositoryCodeCheckTest(unittest.TestCase):
    """저장소의 실제 코드 검사식. 훅이 화면 파일마다 돌리므로 흔한 정상 코드에서 걸리면 안 된다."""

    def ids(self, code, kind="html"):
        return {h[1] for h in noai_lint.run("", "디자인,움직임,효과,사용성,차트", noai_lint.load_rules(), code, kind)}

    def test_tooltip_arrow_and_spinner_are_not_card_stripes(self):
        self.assertNotIn("V19", self.ids(".tip::after{border-left: 8px solid transparent;border-right:8px solid transparent}", "css"))
        self.assertNotIn("V19", self.ids(".spin{border:4px solid #eee;border-top: 4px solid #3498db;border-radius:50%}", "css"))
        self.assertIn("V19", self.ids(".card{border-left: 4px solid #2563eb}", "css"))

    def test_black_and_grey_shadows_are_not_color_glow(self):
        for css in ("box-shadow: 0 0 20px rgb(0 0 0 / 0.1)", "box-shadow: 0 0 16px #0000001a",
                    "box-shadow: 0 0 12px #ccc", "box-shadow: 0 0 24px rgba(17,17,17,.2)"):
            self.assertNotIn("V20", self.ids(".a{" + css + "}", "css"), css)
        self.assertIn("V20", self.ids(".a{box-shadow: 0 0 40px #7c3aed}", "css"))

    def test_icon_button_check_stops_at_first_svg(self):
        two = '<button><svg viewBox="0 0 1 1"></svg> 저장</button><button aria-label="닫기"><svg viewBox="0 0 1 1"></svg></button>'
        self.assertNotIn("Y02", self.ids(two))
        self.assertIn("Y02", self.ids('<button class="x"><svg viewBox="0 0 1 1"></svg></button>'))

    def test_inline_image_data_does_not_hide_missing_alt(self):
        # 그림 데이터를 넣은 img 는 속성이 수천 자라 길이 상한을 둔 검사식이 alt 누락을 놓쳤다.
        self.assertIn("Y02", self.ids('<img class="i" src="data:image/png;base64,' + "A" * 5000 + '">'))
        self.assertNotIn("Y02", self.ids('<img src="data:image/png;base64,' + "A" * 5000 + '" alt="회계 프로그램 로고">'))

    def test_minified_transition_list_finishes_quickly(self):
        # 선언 하나에 transition 이 이어진 압축 CSS 에서 곡선 검사식 하나가 86초 걸렸다.
        import time
        line = "transition: opacity 200ms, " * 700
        t = time.time()
        self.ids(line, "css")
        self.assertLess(time.time() - t, 3)

    def test_long_single_line_page_finishes_quickly(self):
        import time
        line = '<button class=a><svg></svg> Save</button>' * 4000
        t = time.time()
        self.ids(line)
        self.assertLess(time.time() - t, 3)


class AppliesTest(unittest.TestCase):
    def rule(self, domain, exc=()):
        return {"id": "X01", "domain": domain, "except": set(exc), "checks": []}

    def test_common_rule_applies_to_every_domain(self):
        self.assertTrue(noai_lint.applies(self.rule("공통"), "고객"))
        self.assertTrue(noai_lint.applies(self.rule("공통"), "공통"))

    def test_domain_rule_applies_only_to_its_domain(self):
        self.assertTrue(noai_lint.applies(self.rule("고객"), "고객"))
        self.assertTrue(noai_lint.applies(self.rule("고객"), "화면, 고객"))
        self.assertFalse(noai_lint.applies(self.rule("고객"), "공통"))

    def test_excluded_domain_turns_rule_off_even_with_other_domains(self):
        r = self.rule("공통", ["메신저"])
        self.assertFalse(noai_lint.applies(r, "메신저"))
        self.assertFalse(noai_lint.applies(r, "고객,메신저"))
        self.assertTrue(noai_lint.applies(r, "고객"))

    def test_excluded_domain_skips_real_check(self):
        text = "하나입니다. 둘입니다. 셋입니다. 넷입니다."
        self.assertIn("C29", hit_ids(text, "공통"))
        self.assertNotIn("C29", hit_ids(text, "메신저"))
        self.assertNotIn("C29", hit_ids(text, "대화"))


class ChecksTest(unittest.TestCase):
    def test_c02_allows_one_letter_abbreviations(self):
        self.assertNotIn("C02", hit_ids("초·중·고 학생 모두 신청할 수 있습니다."))

    def test_c02_catches_middle_dot_list(self):
        self.assertIn("C02", hit_ids("참고한 디자인 시스템은 Toss · Ant 입니다."))

    def test_c50_ignores_dama_followed_by_tomorrow(self):
        self.assertNotIn("C50", hit_ids("회의 내용을 메일에 담아 내일까지 보내겠습니다."))

    def test_c50_catches_damanaetda(self):
        self.assertIn("C50", hit_ids("고객 의견을 이번 판에 모두 담아냈다."))

    def test_c51_ignores_maturity_date(self):
        self.assertNotIn("C51", hit_ids("예금 만기가 도래했습니다."))

    def test_c52_ignores_plain_sentence_with_geugeotdo(self):
        self.assertNotIn("C52", hit_ids("일정이 빠듯하다는 의견이 있었습니다. 그것도 검토해 보겠습니다."))

    def test_c52_catches_inverted_tail(self):
        self.assertIn("C52", hit_ids("작업이 다 끝났습니다. 그것도 하루 만에."))

    def test_c09_catches_guess_ending(self):
        self.assertIn("C09", hit_ids("응답 속도가 개선될 것으로 보입니다."))
        self.assertIn("C09", hit_ids("새 대안을 찾고 있었던 것입니다."))
        self.assertNotIn("C09", hit_ids("응답 속도가 개선된다고 봅니다."))

    def test_c30_catches_gak_with_mada(self):
        self.assertIn("C30", hit_ids("각 단계마다 로그를 남깁니다."))
        self.assertNotIn("C30", hit_ids("각 팀이 일주일마다 보고합니다."))

    def test_c26_catches_anio_answer_word(self):
        self.assertIn("C26", hit_ids("예, 아니오로 답해 주세요."))
        self.assertNotIn("C26", hit_ids("예, 아니요로 답해 주세요."))
        self.assertNotIn("C26", hit_ids("그것은 내 책이 아니오.", "에세이"))

    def test_c08_catches_make_a_difference(self):
        self.assertIn("C08", hit_ids("작은 설정 하나가 큰 차이를 만듭니다."))
        self.assertNotIn("C08", hit_ids("설정에 따라 결과가 달라집니다."))

    def test_d04_catches_bold_only_line(self):
        self.assertIn("D04", hit_ids("**지금 상태**\n배포가 끝났습니다.", "대화"))
        self.assertNotIn("D04", hit_ids("**지금 상태**는 배포 완료입니다.", "대화"))

    def test_c58_catches_vague_label_headers(self):
        self.assertIn("C58", hit_ids("| 누를 곳 | 할 말 | 가리킬 숫자 |\n|---|---|---|"))
        self.assertIn("C58", hit_ids("## 확인할 것"))
        self.assertIn("C58", hit_ids("6. 옮길 때 지킬 것: 무엇을 가장 크게"))
        html = noai_lint.html_prose("<tr><th>할 말</th><td>설계자는 말로 요청합니다.</td></tr>")
        self.assertIn("C58", {h[1] for h in noai_lint.run(html, "공통", noai_lint.load_rules())})

    def test_aphorism_preview_and_bare_noun_phrase(self):
        self.assertIn("C15", hit_ids("# 바뀔 곳을 한 곳에 모아야 빨라진다"))
        self.assertNotIn("C15", hit_ids("# 주인님이 해야 합니다"))
        for h in ("# 바꿔야 빨라진다", "# 봐야 안다", "# 지켜야 산다"):
            self.assertIn("C15", hit_ids(h))
        for h in ("# 다시 설치해야 했습니다", "# 먹어야 했다", "# 이건 하람이야"):
            self.assertNotIn("C15", hit_ids(h))
        self.assertIn("C19", hit_ids("아래 내용은 모두 이 두 가지에서 나왔습니다."))
        self.assertNotIn("C19", hit_ids("아래 내용은 모두 선택 사항입니다."))
        self.assertIn("C21", hit_ids("버그라기보다는 설정 문제였습니다."))
        self.assertIn("C19", hit_ids("하나로 줄이면 이렇습니다. 속도는 두 가지로 정해진다."))
        self.assertIn("C21", hit_ids("해 보니 이건 일정이라기보다 생각의 순서였습니다."))
        self.assertIn("C59", hit_ids("시연에서 절차, 장비 단계, 번호 매기는 시점이 바뀌었다."))
        self.assertNotIn("C59", hit_ids("작업 지시서 번호를 받는 단계가 바뀌었다."))

    def test_c58_leaves_prose_and_plain_headers(self):
        self.assertNotIn("C58", hit_ids("표를 쓸지는 붙여 넣을 곳을 보고 정한다."))
        self.assertNotIn("C58", hit_ids("| 파일 | 내용 |\n|---|---|"))
        self.assertNotIn("C58", hit_ids("## 주인님이 할 일"))
        self.assertNotIn("C58", hit_ids("| 누르는 단추 | 소리 내 읽는 문장 | 가리키는 값 |"))

    def test_d04_bold_label_list_needs_three_lines_in_a_row(self):
        two = "- **성능:** 빨라졌습니다.\n- **비용:** 줄었습니다."
        three = two + "\n- **안정성:** 오류가 없습니다."
        broken = two + "\n\n- **안정성:** 오류가 없습니다."
        self.assertNotIn("D04", hit_ids(two, "대화"))
        self.assertNotIn("D04", hit_ids(broken, "대화"))
        hits = noai_lint.run(three, "대화", noai_lint.load_rules())
        self.assertIn((1, "D04", "답변의 겉치레", "굵은 라벨 목록 3줄"), hits)
        self.assertNotIn("D04", hit_ids(three, "공통"))


if __name__ == "__main__":
    unittest.main()
