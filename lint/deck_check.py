"""발표 장표 검사기.

장표를 브라우저(HTML)나 python-pptx(PPTX)로 열어 장마다 글 묶음 목록으로 바꾸고, 그 목록만 보고
검사한다. 읽어 오는 쪽과 검사하는 쪽을 나눠 두어야 검사를 더할 때 읽어 오는 코드를 건드리지 않고,
검사를 브라우저 없이 시험할 수 있다.

    python lint/deck_check.py 장표.html                     문제 0건이면 종료 코드 0, 있으면 1
    python lint/deck_check.py 장표.pptx --json
    python lint/deck_check.py 새판.html --prev 이전판.html   이전 판에만 있는 문장을 확인 목록으로
    python lint/deck_check.py 장표.html --terms "AS-IS=지금 상태" --ignore 12:source_footer

읽기에 필요한 Playwright, python-pptx 가 없으면 설치 명령을 알리고 종료 코드 2로 끝난다.
HTML 요소에 data-deck-check="ignore" 를 달면 그 안의 글은 읽지 않는다.
"""
import argparse
import json
import pathlib
import re
import sys

import noai_lint

# 검사 목록. 출력과 --ignore 는 첫 칸의 ID 를 쓴다. 셋째 칸은 검사의 근거가 된 규칙이다.
CHECKS = [
    ("source_footer", "화면 아래쪽 작은 글씨로 남은 출처 줄", "P07"),
    ("english_ratio", "화면 글자 가운데 영문자 비율이 기준을 넘음", "P05"),
    ("small_text", "1920 폭으로 환산해 기준보다 작은 글자", "P09"),
    ("overflow", "장이나 칸 밖으로 넘치거나 잘린 글자", "U02"),
    ("overlap", "글 묶음끼리 겹침", "U03"),
    ("orphan_line", "자동 줄바꿈으로 마지막 줄에 한 어절만 남은 글", "U01"),
    ("mixed_terms", "--terms 로 받은 짝 이름이 한 장표에 함께 나옴", "C37"),
    ("noai", "화면 글자와 발표자 노트의 NO-AI 자동 검사", "rules/*.md"),
    ("unreached_slide", "키보드로 넘겨 보지 못해 재지 못한 장", "P14"),
    ("removed_text", "--prev 이전 판 화면에만 있는 문장(확인 목록, 문제 수에 넣지 않음)", "P13"),
]
CHECK_IDS = {c[0] for c in CHECKS}

# 기준값. 장 크기 대비 비율이거나 가로 1920px 로 환산한 값이다.
# 앞서 쓰던 발표 검사의 기준을 그대로 쓴다. 16:9 PowerPoint(가로 13.33인치)로 옮기면 11pt 이다.
MIN_PX = 22
# 영어가 너무 많다는 말을 들은 판이 0.48(영문자 3,587자, 한글 3,889자)이었고, 영어를 줄여 다시 낸
# 판은 0.07(영문자 503자, 한글 6,898자)이었다. 지적받은 판의 절반을 넘으면 알린다.
ENGLISH_MAX = 0.25
# 장 높이의 아래 20% 안에서 시작하는 글만 출처 줄 후보로 본다. 꼬리말이 놓이는 곳이다.
BOTTOM_ZONE = 0.80
# 28px 를 넘는 글은 본문으로 보고 출처 줄 후보에서 뺀다. 아래쪽 본문 문장에 "출처"가 들어가도 걸리지 않게 한다.
SOURCE_MAX_PX = 28
# 인용 아래 말한 사람 줄은 인용 상자 바로 밑(장 높이의 5% 안)에 붙는다.
QUOTE_GAP = 0.05
# 두 글 묶음이 작은 쪽 넓이의 30% 넘게 겹치면 겹침으로 본다. 줄 간격 차이로 닿는 정도는 넘긴다.
OVERLAP_MIN = 0.3
# 장 높이의 4분의 1(1920 폭에서 270px)보다 큰 글자는 배경에 깐 장식 숫자다. 일부러 장 밖으로 내보내고
# 다른 글 뒤에 깔기 때문에 넘침과 겹침에서 뺀다.
DECOR_PX = 270
# 이보다 짧은 문장(공백 빼고)은 쪽 번호나 칸 이름이라 빠진 문장 대조에서 뺀다.
MIN_SENTENCE = 6


class DependencyMissing(Exception):
    """읽는 데 필요한 패키지가 없다. 메시지는 설치 명령 한 줄이다."""


class BrowserMissing(DependencyMissing):
    pass


class ExtractError(Exception):
    pass


def new_block(text, **kw):
    """공통 모델의 글 묶음. 위치(x, y, w, h)는 장 크기 대비 비율, px 는 1920 폭 환산 글자 크기다.

    None 은 재지 못한 값(미판정)이다. overflow 는 넘침 이유이고 빈 글이면 넘치지 않은 것이다.
    steps 는 클릭 단계 가운데 이 글이 보인 단계 번호 목록이고, None 이면 단계를 나누지 않은 장이다.
    boxes 는 [단계, x, y, w, h] 목록으로, 한 줄에서 붙어 있는 글자끼리 묶은 테두리다.
    """
    b = {"text": text, "x": 0.1, "y": 0.1, "w": 0.5, "h": 0.05, "px": 32.0,
         "lines": 1, "last_line": text, "last_wrapped": False, "overflow": "",
         "note": False, "heading": False, "steps": None, "boxes": None}
    b.update(kw)
    return b


def screen(blocks):
    return [b for b in blocks if not b["note"]]


# 출처 줄 판별 ----------------------------------------------------------------

SOURCE_WORD = re.compile(r"출처|(?<![A-Za-z])[Ss]ources?(?![A-Za-z])|조회일|참고\s*자료|^\s*(자료|참고)\s*[:：]")
# 금액과 개수(2000만, 2024건)는 연도로 보지 않는다.
YEAR = r"(?<![\d,.])(?:19|20)\d{2}(?![\d,])(?!\s*(?:만|억|원|개|건|명|%|px|pt))"
DATE = re.compile(YEAR)
DOC_WORD = re.compile(r"보고서|리포트|백서|자료|통계|조사|공시|논문|기사|문서|인터뷰|기록|[Rr]eport|[Ss]urvey|[Pp]aper")
QUOTE = re.compile(r"[“”\"「」『』‘’]")


def is_source_line(text):
    """출처를 적은 줄로 읽히는지. "출처", "Source" 가 있거나, 날짜에 조회나 문서 이름이 붙은 줄이다."""
    if SOURCE_WORD.search(text):
        return True
    return bool(DATE.search(text) and (re.search(r"조회", text) or DOC_WORD.search(text)))


def under_quote(b, blocks):
    """인용 바로 아래에 붙은 줄인지. 말한 사람 이름과 소속은 인용의 일부라 화면에 둬도 된다(P07).

    인용 상자 아래 가장자리에서 QUOTE_GAP 안에 시작하고 가로로 겹쳐야 한다. 떨어진 곳의 같은 글은
    인용과 상관없는 출처 줄로 본다.
    """
    for q in blocks:
        if q is b or not QUOTE.search(q["text"]):
            continue
        gap = b["y"] - (q["y"] + q["h"])
        side = min(b["x"] + b["w"], q["x"] + q["w"]) - max(b["x"], q["x"])
        if -0.01 <= gap <= QUOTE_GAP and side > 0:
            return True
    return False


def source_footer(blocks):
    shown = [b for b in screen(blocks) if b["y"] is not None]
    hits = []
    for b in shown:
        if b["y"] < BOTTOM_ZONE or (b["px"] is not None and b["px"] > SOURCE_MAX_PX):
            continue
        t = b["text"]
        if SOURCE_WORD.search(t):
            hits.append(b)
        elif is_source_line(t) and not under_quote(b, shown):
            hits.append(b)
    return hits


# 영문자 비율 ----------------------------------------------------------------

def count_letters(text):
    return len(re.findall(r"[A-Za-z]", text)), len(re.findall(r"[가-힣]", text))


def english(deck):
    per = []
    for s in deck["slides"]:
        lat = han = 0
        for b in screen(s["blocks"]):
            a, h = count_letters(b["text"])
            lat, han = lat + a, han + h
        per.append((s["no"], lat, han))
    lat, han = sum(p[1] for p in per), sum(p[2] for p in per)
    top = sorted((p for p in per if p[1]), key=lambda p: -p[1] / (p[1] + p[2]))[:5]
    return {"latin": lat, "hangul": han, "ratio": round(lat / (lat + han), 2) if lat + han else 0.0,
            "top_slides": [{"slide": n, "latin": a, "hangul": h, "ratio": round(a / (a + h), 2)} for n, a, h in top]}


# 같은 대상의 다른 이름 -------------------------------------------------------

def parse_terms(specs):
    pairs = []
    for spec in specs:
        a, sep, b = spec.partition("=")
        a, b = a.strip(), b.strip()
        if not sep or not a or not b:
            raise ValueError(f"--terms 는 '이름=다른 이름' 형식입니다: {spec}")
        pairs.append((a, b))
    return pairs


def mixed_terms(deck, pairs):
    out = []
    for a, b in pairs:
        where = {a: [], b: []}
        for s in deck["slides"]:
            text = " ".join(x["text"] for x in screen(s["blocks"])).lower()
            for name in (a, b):
                if name.lower() in text:
                    where[name].append(s["no"])
        if where[a] and where[b]:
            out.append({"a": a, "a_slides": where[a], "b": b, "b_slides": where[b]})
    return out


# 이전 판에서 빠진 문장 --------------------------------------------------------

def norm(text):
    return re.sub(r"\s+", " ", text).strip()


def sentence_units(text):
    units = [u.strip() for u in re.split(r"(?<=[.!?。])\s+", norm(text))]
    return [u for u in units if len(re.sub(r"\s", "", u)) >= MIN_SENTENCE]


def removed_sentences(prev, deck):
    new_text = " ".join(norm(b["text"]) for s in deck["slides"] for b in screen(s["blocks"]))
    out = []
    for s in prev["slides"]:
        for b in screen(s["blocks"]):
            for u in sentence_units(b["text"]):
                if u not in new_text and (s["no"], u) not in out:
                    out.append((s["no"], u))
    return out


# 줄바꿈과 겹침 ---------------------------------------------------------------

def is_orphan(block):
    """자동 줄바꿈으로 생긴 마지막 줄에 어절이 하나뿐인지. 재지 못한 글은 None.

    <br> 로 직접 나눈 줄은 쓴 사람이 정한 것이라 보지 않는다. 마지막 줄이 들어 있는 구간이
    저절로 두 줄 이상이 되었을 때만 본다.
    """
    if block["lines"] is None:
        return None
    if block["lines"] < 2 or not block["last_wrapped"]:
        return False
    return len((block["last_line"] or "").split()) == 1


def decor(b):
    return b["px"] is not None and b["px"] > DECOR_PX


def together(a, b):
    """한 화면에 함께 보인 적이 있는지. 클릭마다 같은 곳의 글을 바꿔 보여 주는 장이 있다."""
    return a["steps"] is None or b["steps"] is None or bool(set(a["steps"]) & set(b["steps"]))


def hit(a, b):
    """(x, y, w, h) 두 상자가 작은 쪽 넓이의 OVERLAP_MIN 넘게 겹치는지."""
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return w > 0 and h > 0 and w * h > OVERLAP_MIN * min(a[2] * a[3], b[2] * b[3])


def overlaps(blocks):
    shown = [b for b in screen(blocks) if b["overflow"] is not None and b["w"] and b["h"] and not decor(b)]
    out = []
    for i, a in enumerate(shown):
        for b in shown[i + 1:]:
            if not together(a, b):
                continue
            if a["boxes"] is not None and b["boxes"] is not None:
                # 글자 테두리로 본다. 글 묶음 전체 테두리는 줄 끝 빈 곳과 사이에 낀 다른 칸까지 덮는다.
                found = any(ra[0] == rb[0] and hit(ra[1:], rb[1:]) for ra in a["boxes"] for rb in b["boxes"])
            else:
                found = hit((a["x"], a["y"], a["w"], a["h"]), (b["x"], b["y"], b["w"], b["h"]))
            if found:
                out.append((a, b))
    return out


# 검사 실행 -------------------------------------------------------------------

def parse_ignores(specs):
    out = set()
    for spec in specs:
        for one in spec.split(","):
            slide, sep, check = one.strip().partition(":")
            if not sep or check not in CHECK_IDS or not (slide == "*" or slide.isdigit()):
                raise ValueError(f"--ignore 는 '장 번호:검사 ID' 형식입니다(장 번호 대신 * 가능): {one}")
            out.add((slide if slide == "*" else int(slide), check))
    return out


def ignored(item, ignores):
    return (item["slide"], item["check"]) in ignores or ("*", item["check"]) in ignores


def noai_problems(deck, domain, rules):
    out = []
    for s in deck["slides"]:
        for where, blocks in (("화면", screen(s["blocks"])), ("노트", [b for b in s["blocks"] if b["note"]])):
            if not blocks:
                continue
            # 글 묶음마다 한 줄로 두고 목록 기호를 붙여 묶음끼리 한 문단으로 합쳐지지 않게 한다.
            text = "\n".join(("# " if b["heading"] else "- ") + norm(b["text"]) for b in blocks)
            for n, rid, title, got in noai_lint.run(text, domain, rules):
                out.append({"slide": s["no"], "check": "noai", "where": where, "rule": rid,
                            "text": blocks[n - 1]["text"], "msg": f"NO-AI {rid} {title} ({where}) [{got}]"})
    return out


def run_checks(deck, terms=(), prev=None, english_max=ENGLISH_MAX, domain="발표", ignores=(), rules=None):
    problems, undetermined = [], set()
    for s in deck["slides"]:
        no = s["no"]
        for b in source_footer(s["blocks"]):
            problems.append({"slide": no, "check": "source_footer", "text": b["text"], "msg": "출처 줄"})
        for b in screen(s["blocks"]):
            if b["px"] is None:
                undetermined.add("small_text")
            elif b["px"] < MIN_PX:
                problems.append({"slide": no, "check": "small_text", "text": b["text"],
                                 "msg": f"작은 글자 {b['px']:.0f}px"})
            if b["overflow"] is None:
                undetermined.update({"overflow", "overlap"})
            elif b["overflow"] and not decor(b):
                problems.append({"slide": no, "check": "overflow", "text": b["text"], "msg": f"넘침({b['overflow']})"})
            orphan = is_orphan(b)
            if orphan is None:
                undetermined.add("orphan_line")
            elif orphan:
                problems.append({"slide": no, "check": "orphan_line", "text": b["text"],
                                 "msg": f"외톨이 줄 '{b['last_line']}'"})
        for a, b in overlaps(s["blocks"]):
            problems.append({"slide": no, "check": "overlap", "text": b["text"], "msg": f"겹침('{short(a['text'])}'와)"})
    for no in deck.get("unreached", []):
        problems.append({"slide": no, "check": "unreached_slide", "text": "",
                         "msg": "넘겨 보지 못한 장(--slide-selector 로 장을 지정)"})
    eng = english(deck)
    if eng["ratio"] > english_max:
        problems.append({"slide": 0, "check": "english_ratio", "text": "",
                         "msg": f"영문자 비율 {eng['ratio']:.2f} (영문자 {eng['latin']:,}자, 한글 {eng['hangul']:,}자, 기준 {english_max:.2f})"})
    for m in mixed_terms(deck, terms):
        problems.append({"slide": 0, "check": "mixed_terms", "text": "",
                         "msg": f"'{m['a']}'({slides(m['a_slides'])})와 '{m['b']}'({slides(m['b_slides'])})가 함께 나옴"})
    problems += noai_problems(deck, domain, rules if rules is not None else noai_lint.load_rules())
    review = [{"slide": n, "text": t} for n, t in removed_sentences(prev, deck)] if prev else []
    ign = set(ignores)
    problems = sorted((p for p in problems if not ignored(p, ign)), key=lambda p: p["slide"])
    review = [r for r in review if not ignored(dict(r, check="removed_text"), ign)]
    return {"source": deck.get("source"), "kind": deck.get("kind"), "slides": len(deck["slides"]),
            "problems": problems, "review": review, "undetermined": sorted(undetermined),
            "info": {"english": eng}}


def short(text, n=60):
    text = norm(text)
    return text if len(text) <= n else text[:n - 1] + "…"


def slides(nos):
    return ", ".join(map(str, nos)) + "장"


def format_text(result):
    names = {c[0]: c[1] for c in CHECKS}
    out = []
    for p in result["problems"]:
        where = f"{p['slide']}장" if p["slide"] else "전체"
        tail = f": '{short(p['text'])}'" if p["text"] else ""
        out.append(f"{where} [{p['check']}] {p['msg']}{tail}")
    eng = result["info"]["english"]
    out.append(f"영문자 {eng['latin']:,}자, 한글 {eng['hangul']:,}자, 비율 {eng['ratio']:.2f} (발표자 노트 제외)")
    if eng["top_slides"]:
        out.append("영문자 비율이 높은 장: " + ", ".join(f"{t['slide']}장 {t['ratio']:.2f}" for t in eng["top_slides"]))
    if result["review"]:
        out.append(f"이전 판에만 있는 문장 {len(result['review'])}개 (빠져도 되는지 확인):")
        out += [f"  {r['slide']}장 '{short(r['text'], 80)}'" for r in result["review"]]
    if result["undetermined"]:
        out.append("미판정: " + ", ".join(f"{c}({names[c]})" for c in result["undetermined"]))
    out.append(f"장 {result['slides']}개, 문제 {len(result['problems'])}건")
    return "\n".join(out)


# HTML 읽기 -------------------------------------------------------------------

# 장, 단계, 글 묶음을 찾는 브라우저 쪽 코드. 글 묶음은 글자 노드를 가장 가까운 inline 아닌 조상으로 묶은 것이다.
PAGE_JS = r"""
(() => {
const NOTE = 'aside.notes, .notes, .speaker-notes';
const CANDS = ['section.slide', '.slide', '.reveal .slides section', '[data-slide]', '.remark-slide-content', 'body > section'];
const SKIP = 'script, style, noscript, template, title';
const IGNORE = '[data-deck-check="ignore"]';
let S = [], uid = 0;
const leaves = l => l.filter(e => !l.some(o => o !== e && e.contains(o)));
const outer = l => l.filter(e => !l.some(o => o !== e && o.contains(e)));
function init(sel) {
  let used = sel;
  if (sel) S = leaves([...document.querySelectorAll(sel)]);
  else for (const c of CANDS) { const l = [...document.querySelectorAll(c)]; if (l.length) { S = leaves(l); used = c; break; } }
  return {count: S.length, selector: used};
}
function opacity(e) { let o = 1; for (; e; e = e.parentElement) o *= +getComputedStyle(e).opacity; return o; }
function shown(s) {
  const cs = getComputedStyle(s), r = s.getBoundingClientRect();
  return cs.display !== 'none' && cs.visibility === 'visible' && r.width > 0 && r.height > 0 && opacity(s) > 0.05;
}
function state() {
  const on = S.map((s, i) => shown(s) ? i : -1).filter(i => i >= 0);
  const rs = on.map(i => S[i].getBoundingClientRect());
  const apart = rs.length > 1 && rs.every((r, k) => rs.every((q, j) => j === k
    || Math.abs(r.top - q.top) > r.height / 2 || Math.abs(r.left - q.left) > r.width / 2));
  return {on, stacked: apart};
}
function sig(i) {
  const s = S[i]; let h = 0;
  const t = (s.getAttribute('class') || '') + [...s.querySelectorAll('*')].map(e =>
    (e.getAttribute('class') || '') + '/' + (e.getAttribute('style') || '') + '/' + e.hidden).join('|');
  for (let k = 0; k < t.length; k++) h = (h * 31 + t.charCodeAt(k)) | 0;
  return i + ':' + h;
}
const inline = e => { const d = getComputedStyle(e).display; return d === 'inline' || d === 'contents'; };
function owner(p, s) {
  const t = p.closest('text');
  if (t && t.ownerSVGElement) return t;
  if (p.ownerSVGElement) return p;
  let b = p; while (b !== s && inline(b)) b = b.parentElement; return b;
}
function fontPx(e, s, sr) {
  const fs = parseFloat(getComputedStyle(e).fontSize);
  let k;
  if (e instanceof SVGElement) { const m = e.getScreenCTM(); k = m ? Math.hypot(m.a, m.b) : 1; }
  else k = sr.width / (s.offsetWidth || sr.width);
  return fs * k * 1920 / sr.width;
}
function measure(i) {
  const s = S[i], sr = s.getBoundingClientRect();
  const groups = new Map(), brk = new Set();
  const tw = document.createTreeWalker(s, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {acceptNode(n) {
    const e = n.nodeType === 1 ? n : n.parentElement;
    return e.closest(SKIP) || e.closest(IGNORE) || e.closest(NOTE) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
  }});
  let n;
  while ((n = tw.nextNode())) {
    if (n.nodeType === 1) { if (n.tagName === 'BR') brk.add(owner(n.parentElement, s)); continue; }
    const b = owner(n.parentElement, s);
    if (!groups.has(b)) groups.set(b, []);
    groups.get(b).push({n, br: brk.delete(b)});
  }
  const out = [], rg = document.createRange();
  for (const [b, items] of groups) {
    const raw = items.map(t => (t.br ? '\n' : '') + t.n.textContent).join('');
    if (!raw.trim() || getComputedStyle(b).visibility !== 'visible' || opacity(b) < 0.05) continue;
    const chars = []; let seg = 0, px = Infinity, L = Infinity, T = Infinity, R = -Infinity, B = -Infinity;
    for (const t of items) {
      if (t.br) seg++;
      const pe = t.n.parentElement, pcs = getComputedStyle(pe);
      if (pcs.visibility !== 'visible') continue;
      const pre = pcs.whiteSpace.startsWith('pre') || pcs.whiteSpace === 'break-spaces';
      const txt = t.n.textContent; let any = false;
      for (let j = 0; j < txt.length; j++) {
        const ch = txt[j];
        if (ch === '\n' && pre) { seg++; chars.push({ch: ' '}); continue; }
        if (/\s/.test(ch)) { chars.push({ch: ' '}); continue; }
        const len = (ch.charCodeAt(0) & 0xFC00) === 0xD800 ? 2 : 1;
        rg.setStart(t.n, j); rg.setEnd(t.n, Math.min(txt.length, j + len));
        const r = rg.getClientRects()[0];
        const c = txt.substr(j, len); j += len - 1;
        if (!r || (!r.width && !r.height)) continue;
        chars.push({ch: c, top: r.top, bottom: r.bottom, left: r.left, right: r.right, seg});
        L = Math.min(L, r.left); T = Math.min(T, r.top); R = Math.max(R, r.right); B = Math.max(B, r.bottom);
        any = true;
      }
      if (any) px = Math.min(px, fontPx(pe, s, sr));
    }
    if (!isFinite(L)) continue;
    const lines = [], runs = []; let cur = null, prev = null, run = null;
    for (const c of chars) {
      if (c.top === undefined) { if (cur) cur.text += ' '; continue; }
      const nl = !prev || c.seg !== prev.seg || c.top >= prev.bottom - 1 || (c.left < prev.left - 1 && c.top > prev.top + 1);
      if (nl) { cur = {text: '', seg: c.seg}; lines.push(cur); }
      // 한 줄 안에서도 글자 높이의 0.6배보다 넓게 떨어지면 따로 묶는다. 사이에 다른 칸이 끼어 있다.
      if (nl || c.left - prev.right > 0.6 * (c.bottom - c.top)) { run = {l: c.left, t: c.top, r: c.right, b: c.bottom}; runs.push(run); }
      else { run.l = Math.min(run.l, c.left); run.t = Math.min(run.t, c.top); run.r = Math.max(run.r, c.right); run.b = Math.max(run.b, c.bottom); }
      cur.text += c.ch; prev = c;
    }
    const last = lines[lines.length - 1];
    let over = '';
    if (L < sr.left - 2 || T < sr.top - 2 || R > sr.right + 2 || B > sr.bottom + 2) over = '장 밖으로 나감';
    else for (let a = b; a && a !== s; a = a.parentElement) {
      const acs = getComputedStyle(a);
      if (acs.overflowX === 'visible' && acs.overflowY === 'visible') continue;
      const ar = a.getBoundingClientRect();
      if (L < ar.left - 2 || T < ar.top - 2 || R > ar.right + 2 || B > ar.bottom + 2) { over = '칸에 잘림'; break; }
    }
    if (!b.__deckCheck) b.__deckCheck = ++uid;
    out.push({key: b.__deckCheck, text: raw.replace(/\s+/g, ' ').trim(),
      x: (L - sr.left) / sr.width, y: (T - sr.top) / sr.height, w: (R - L) / sr.width, h: (B - T) / sr.height,
      px: Math.round(px * 10) / 10, lines: lines.length, last_line: last.text.replace(/\s+/g, ' ').trim(),
      last_wrapped: lines.filter(l => l.seg === last.seg).length >= 2, overflow: over,
      boxes: runs.map(u => [(u.l - sr.left) / sr.width, (u.t - sr.top) / sr.height, (u.r - u.l) / sr.width, (u.b - u.t) / sr.height]),
      note: false, heading: !!b.closest('h1, h2, h3, h4, h5, h6')});
  }
  return out;
}
function notes(i) {
  const s = S[i], out = [];
  for (const e of outer([...s.querySelectorAll(NOTE)])) {
    if (e.closest(IGNORE)) continue;
    const parts = [...e.querySelectorAll('p, li')];
    (parts.length ? parts : [e]).map(p => p.textContent.replace(/\s+/g, ' ').trim()).filter(Boolean).forEach(t => out.push(t));
  }
  const dn = s.getAttribute('data-notes');
  if (dn && dn.trim()) out.push(dn.replace(/\s+/g, ' ').trim());
  return out;
}
window.__deckCheck = {init, state, sig, measure, notes};
})();
"""

# 장 넘김 효과가 끝나기를 기다리지 않도록 효과를 끈다. 효과 중간에 재면 글자가 움직이는 중이라 위치가 틀린다.
NO_MOTION = ("*,*::before,*::after{transition:none!important;animation:none!important}"
             "::view-transition-group(*),::view-transition-old(*),::view-transition-new(*){animation:none!important}")


def launch(p):
    """설치된 Chrome 을 먼저 쓰고, 없으면 Playwright 가 내려받은 Chromium 을 쓴다.

    Chrome 이 있는 PC 는 브라우저를 따로 내려받지 않아도 되게 한다.
    """
    errors = []
    for kw in ({"channel": "chrome"}, {}):
        try:
            return p.chromium.launch(**kw)
        except Exception as e:  # Playwright 는 실행 파일이 없을 때 일반 Error 를 낸다.
            errors.append(str(e).splitlines()[0])
    raise BrowserMissing("브라우저를 띄우지 못했습니다. python -m playwright install chromium 을 실행합니다. (" + "; ".join(errors) + ")")


def settle(page, wait=60, tries=20):
    """장 상태가 두 번 연속 같을 때까지 기다린 뒤 (보이는 장, 상태 서명)을 돌려준다."""
    last = None
    for _ in range(tries):
        page.wait_for_timeout(wait)
        st = page.evaluate("() => __deckCheck.state()")
        now = (st["on"][0], page.evaluate("i => __deckCheck.sig(i)", st["on"][0])) if st["on"] else None
        if now is not None and now == last:
            return now
        last = now
    return last


class HtmlReader:
    """브라우저를 한 번 띄워 여러 장표를 읽는다.

    Chrome 을 닫는 데 수십 초 걸리는 PC 가 있어서, 새 판과 이전 판을 읽을 때 브라우저를 한 번만 닫는다.
    """

    def __enter__(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise DependencyMissing("Playwright 가 없습니다. pip install playwright 후 python -m playwright install chromium 을 실행합니다.")
        self.pw = sync_playwright().start()
        try:
            self.browser = launch(self.pw)
        except BrowserMissing:
            self.pw.stop()
            raise
        return self

    def __exit__(self, *exc):
        try:
            self.browser.close()
        finally:
            self.pw.stop()

    def read(self, path, slide_selector=None):
        seen, steps = {}, {}

        def merge(i, blocks):
            # 단계마다 다시 잰다. 마지막에 잰 값이 마지막 단계 화면이고, 중간 단계에만 보인 글도 남는다.
            d = seen.setdefault(i, {})
            step = steps[i] = steps.get(i, -1) + 1
            for b in blocks:
                key = b.pop("key")
                old = d.get(key, {"steps": [], "boxes": []})
                b["steps"] = old["steps"] + [step]
                b["boxes"] = old["boxes"] + [[step] + box for box in b["boxes"]]
                d[key] = b

        page = self.browser.new_page(viewport={"width": 1920, "height": 1080})
        try:
            # 넘김 효과(View Transition)가 있으면 화면이 바뀌는 시점이 늦어진다. 없는 브라우저처럼 바로 바뀌게 한다.
            page.add_init_script("try { delete Document.prototype.startViewTransition; } catch (e) {}")
            page.goto(pathlib.Path(path).resolve().as_uri())
            page.evaluate("document.fonts.ready.then(() => 1)")
            page.add_style_tag(content=NO_MOTION)
            page.evaluate(PAGE_JS)
            info = page.evaluate("s => __deckCheck.init(s)", slide_selector)
            n = info["count"]
            if not n:
                raise ExtractError(f"{path}: 장을 찾지 못했습니다. --slide-selector 로 장 하나를 가리키는 선택자를 줍니다.")
            st = page.evaluate("() => __deckCheck.state()")
            if st["stacked"]:
                for i in range(n):
                    merge(i, page.evaluate("i => __deckCheck.measure(i)", i))
            elif not st["on"]:
                raise ExtractError(f"{path}: '{info['selector']}' 로 찾은 장 {n}개 가운데 보이는 장이 없습니다. --slide-selector 를 확인합니다.")
            else:
                now = settle(page)
                if now is None:
                    raise ExtractError(f"{path}: 처음 연 화면에서 보이는 장이 멈춰 있지 않습니다. --slide-selector 를 확인합니다.")
                for _ in range(n * 40 + 50):
                    merge(now[0], page.evaluate("i => __deckCheck.measure(i)", now[0]))
                    page.keyboard.press("ArrowRight")
                    nxt = settle(page)
                    if nxt is None or nxt == now:
                        break
                    now = nxt
            notes = [page.evaluate("i => __deckCheck.notes(i)", i) for i in range(n)]
        finally:
            page.close()
        out = []
        for i in range(n):
            blocks = list(seen.get(i, {}).values())
            blocks += [new_block(t, x=None, y=None, w=None, h=None, px=None, lines=None, last_line=None,
                                 last_wrapped=None, overflow=None, note=True) for t in notes[i]]
            out.append({"no": i + 1, "blocks": blocks})
        return {"source": str(path), "kind": "html", "selector": info["selector"], "slides": out,
                "unreached": [i + 1 for i in range(n) if i not in seen]}


def extract_html(path, slide_selector=None):
    with HtmlReader() as r:
        return r.read(path, slide_selector)


# PPTX 읽기 -------------------------------------------------------------------

A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def _lvl_size(container, level):
    """lstStyle, txStyles 처럼 단계별 글자 스타일을 담은 요소에서 그 단계의 글자 크기(pt)."""
    if container is None:
        return None
    lvl = container.find(f"{A}lvl{level + 1}pPr")
    rpr = lvl.find(f"{A}defRPr") if lvl is not None else None
    sz = rpr.get("sz") if rpr is not None else None
    return int(sz) / 100 if sz else None


def _inherited_size(shape, para, slide, prs):
    """글자 크기가 런에 없으면 문단, 도형, 레이아웃과 마스터 자리 표시자, 마스터 스타일 순으로 찾는다."""
    if para.font.size is not None:
        return para.font.size.pt
    body = shape.text_frame._txBody
    size = _lvl_size(body.find(f"{A}lstStyle"), para.level)
    if size:
        return size
    master = slide.slide_layout.slide_master
    if shape.is_placeholder:
        idx = shape.placeholder_format.idx
        kind = str(shape.placeholder_format.type)
        for owner in (slide.slide_layout, master):
            ph = next((x for x in owner.placeholders if x.placeholder_format.idx == idx), None)
            if ph is None:
                ph = next((x for x in owner.placeholders if str(x.placeholder_format.type) == kind), None)
            if ph is not None and ph.has_text_frame:
                size = _lvl_size(ph.text_frame._txBody.find(f"{A}lstStyle"), para.level)
                if size:
                    return size
        style = "titleStyle" if "TITLE" in kind else "bodyStyle"
    else:
        style = "otherStyle"
    tx = master._element.find("{http://schemas.openxmlformats.org/presentationml/2006/main}txStyles")
    size = _lvl_size(tx.find("{http://schemas.openxmlformats.org/presentationml/2006/main}" + style) if tx is not None else None, para.level)
    if size:
        return size
    if not shape.is_placeholder:
        return _lvl_size(prs.part._element.find("{http://schemas.openxmlformats.org/presentationml/2006/main}defaultTextStyle"), para.level)
    return None


def _font_scale(shape):
    """'자동 맞춤'으로 줄어든 비율. PowerPoint 는 줄인 크기를 런이 아니라 bodyPr 에 적는다."""
    fit = shape.text_frame._txBody.find(f"{A}bodyPr/{A}normAutofit")
    scale = fit.get("fontScale") if fit is not None else None
    return int(scale) / 100000 if scale else 1.0


def _shapes(shapes, box):
    """(도형, 장 기준 x, y, 폭, 높이 EMU). 그룹 안 도형은 그룹의 좌표 변환을 거친다."""
    for sh in shapes:
        x, y, w, h = box(sh)
        if sh.shape_type == 6:  # MSO_SHAPE_TYPE.GROUP
            xfrm = sh._element.grpSpPr.find(f"{A}xfrm")
            off, ext = xfrm.find(f"{A}chOff"), xfrm.find(f"{A}chExt")
            cx, cy = int(off.get("x")), int(off.get("y"))
            sx = w / int(ext.get("cx")) if int(ext.get("cx")) else 1
            sy = h / int(ext.get("cy")) if int(ext.get("cy")) else 1

            def inner(c, x=x, y=y, cx=cx, cy=cy, sx=sx, sy=sy):
                return (x + ((c.left or 0) - cx) * sx, y + ((c.top or 0) - cy) * sy, (c.width or 0) * sx, (c.height or 0) * sy)
            yield from _shapes(sh.shapes, inner)
        else:
            yield sh, x, y, w, h


def extract_pptx(path):
    try:
        from pptx import Presentation
    except ImportError:
        raise DependencyMissing("python-pptx 가 없습니다. pip install python-pptx 를 실행합니다.")
    prs = Presentation(path)
    W, H = prs.slide_width, prs.slide_height
    if not W or not H:
        raise ExtractError(f"{path}: 장 크기가 적혀 있지 않아 위치를 잴 수 없습니다.")
    px_per_pt = 1920 / (W / 12700)  # 1pt = 12700 EMU
    out = []
    for no, slide in enumerate(prs.slides, 1):
        blocks = []
        for sh, x, y, w, h in _shapes(slide.shapes, lambda c: (c.left or 0, c.top or 0, c.width or 0, c.height or 0)):
            frames = []
            if sh.has_text_frame:
                frames.append((sh, sh.text_frame, x, y, w, h))
            if getattr(sh, "has_table", False) and sh.has_table:
                top = y
                for row in sh.table.rows:
                    left = x
                    for ci, cell in enumerate(row.cells):
                        cw = sh.table.columns[ci].width
                        frames.append((sh, cell.text_frame, left, top, cw, row.height))
                        left += cw
                    top += row.height
            for owner, tf, fx, fy, fw, fh in frames:
                scale = _font_scale(owner) if tf is getattr(owner, "text_frame", None) else 1.0
                for para in tf.paragraphs:
                    text = norm("".join(r.text for r in para.runs) or para.text)
                    if not text:
                        continue
                    sizes = [r.font.size.pt if r.font.size is not None else _inherited_size(owner, para, slide, prs)
                             for r in para.runs if r.text.strip()] or [_inherited_size(owner, para, slide, prs)]
                    known = [x for x in sizes if x is not None]
                    # 상속을 따라가도 크기를 못 찾은 런이 하나라도 있으면 가장 작은 글자를 모르므로 미판정이다.
                    px = round(min(known) * scale * px_per_pt, 1) if len(known) == len(sizes) else None
                    heading = owner.is_placeholder and "TITLE" in str(owner.placeholder_format.type)
                    blocks.append(new_block(text, x=fx / W, y=fy / H, w=fw / W, h=fh / H, px=px, lines=None,
                                            last_line=None, last_wrapped=None, overflow=None, heading=heading))
        # 본문 자리 표시자를 지운 노트 쪽은 notes_text_frame 이 None 이다.
        notes_tf = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        if notes_tf is not None:
            for para in notes_tf.paragraphs:
                if norm(para.text):
                    blocks.append(new_block(norm(para.text), x=None, y=None, w=None, h=None, px=None, lines=None,
                                            last_line=None, last_wrapped=None, overflow=None, note=True))
        out.append({"no": no, "blocks": blocks})
    return {"source": str(path), "kind": "pptx", "slides": out}


def is_html(path):
    return pathlib.Path(path).suffix.lower() in (".html", ".htm")


def extract_all(paths, slide_selector=None):
    """장표 여러 개를 읽는다. HTML 이 있으면 브라우저는 한 번만 띄운다."""
    for p in paths:
        if not is_html(p) and pathlib.Path(p).suffix.lower() != ".pptx":
            raise ExtractError(f"HTML(.html) 이나 PowerPoint(.pptx) 장표만 읽습니다: {p}")
    if not any(is_html(p) for p in paths):
        return [extract_pptx(p) for p in paths]
    with HtmlReader() as r:
        return [r.read(p, slide_selector) if is_html(p) else extract_pptx(p) for p in paths]


def main(argv=None):
    # 시험에서 출력을 StringIO 로 받으면 reconfigure 가 없다.
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure:
        reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="발표 장표 검사. 검사 목록은 이 파일 맨 위 CHECKS 에 있다.")
    ap.add_argument("path")
    ap.add_argument("--slide-selector", help="장 하나를 가리키는 CSS 선택자(자동으로 못 찾을 때)")
    ap.add_argument("--terms", action="append", default=[], help="'AS-IS=지금 상태' 처럼 섞이면 안 되는 이름 짝")
    ap.add_argument("--prev", help="이전 판 장표. 이전 판에만 있는 문장을 확인 목록으로 낸다")
    ap.add_argument("--english-max", type=float, default=ENGLISH_MAX, help=f"영문자 비율 기준(기본 {ENGLISH_MAX})")
    ap.add_argument("--domain", default="발표", help="NO-AI 검사 도메인(기본 발표)")
    ap.add_argument("--ignore", action="append", default=[], help="'12:source_footer' 처럼 장 번호와 검사 ID 로 끄기")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rules = noai_lint.load_rules()
    if noai_lint.wrong_domains(a.domain, rules):
        return 2
    try:
        terms, ignores = parse_terms(a.terms), parse_ignores(a.ignore)
    except ValueError as e:
        print(e)
        return 2
    for p in [a.path] + ([a.prev] if a.prev else []):
        if not pathlib.Path(p).is_file():
            print(f"파일을 열 수 없습니다: {p}")
            return 2
    try:
        decks = extract_all([a.path] + ([a.prev] if a.prev else []), a.slide_selector)
        deck, prev = decks[0], (decks[1] if a.prev else None)
    except (DependencyMissing, ExtractError) as e:
        print(e)
        return 2
    result = run_checks(deck, terms, prev, a.english_max, a.domain, ignores, rules)
    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(format_text(result))
    return 1 if result["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
