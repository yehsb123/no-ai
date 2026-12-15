"""NO-AI 플라이휠. 관리자 PC에서 매일 밤 돌아 규칙 후보와 규칙의 효과를 모은다.

    python flywheel.py          기록을 읽어 후보와 지표를 갱신하고 보고서를 만든다
    python flywheel.py --done   쌓인 후보를 규칙에 반영했다고 표시한다 (토킹이 끝난 뒤)

토킹을 잊으면 지적이 기록에만 쌓이고, 넣은 규칙이 효과가 있었는지는 아무도 재지 않았다.
그래서 수집과 정리와 측정은 매일 자동으로 하고, 규칙 반영만 사용자가 승인할 때 토킹으로 한다.
저장소가 공개라 잘못 뽑은 후보가 바로 모든 PC로 퍼지지 않게 하려는 것이다.

결과는 ~/.claude/no-ai-flywheel 에 둔다. 기록에 고객사와 동료 이름이 섞여 있어 저장소에 넣지 않는다.
기록 파일마다 고친 시각이 같으면 지난 결과를 다시 쓴다. 기록 전체가 수 GB라 매번 다 읽으면 몇 분이 걸린다.
"""
import argparse
import datetime
import glob
import hashlib
import html
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import engine  # noqa: E402
import noai_lint  # noqa: E402
import stats  # noqa: E402
import talking  # noqa: E402

OUT = pathlib.Path.home() / ".claude" / "no-ai-flywheel"
CACHE = OUT / "cache.json"
STATE = OUT / "state.json"
REPORT = OUT / "보고서.html"
# 수집 서버의 모아 보기 키. 관리자 PC에만 두고 저장소에는 넣지 않는다.
STATS_KEY = OUT / "stats-key"
# 엔진(engine.py)이 요청마다 남기는 기록. prompt_hook 의 ENGINE 과 같은 폴더다.
ENGINE_LOG = pathlib.Path.home() / ".claude" / "no-ai-engine"
# 창 없는 예약 작업에서 git 이나 claude 를 부르면 Windows 에서 콘솔 창이 깜빡인다.
NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
START = "2026-09-29"

# talking.WRITING 은 넓게 거른다. 후보에는 지적과 칭찬이 분명한 말만 남긴다.
# "꼼꼼하게 확실하게 명확하게" 같은 작업 지시는 둘 다 아니라 빠진다.
CRITIC = re.compile(r"슬롭|별론|별로(?=[야얍다네임인같에]|\s|$)|이상하|이상해|싫어|어색|뭔 ?소리|무슨 ?말|이해가? 안|헷갈|딱딱|번역투|장황|"
                    r"너무 ?길|띠꺼|맛없|AI ?(티|같|느낌)|가독성이? ?(떨어|안 ?좋|너무)|하지 ?마")
PRAISE = re.compile(r"좋아|좋네|좋다|굿|최고|오진다|오지네|오지는|맘에 ?들|마음에 ?들|훌륭")
# 위 말만으로는 "기능이 이상해", "좋아 그걸로 하자"처럼 글과 상관없는 말이 후보 7건 중 5건이었다(2026-12-14).
# 글 자체를 두고 한 말로 볼 수 있는 표현은 그대로 받고, 나머지는 글을 가리키는 말이 함께 있을 때만 받는다.
SURE = re.compile(r"슬롭|번역투|어색|장황|딱딱|AI ?(티|같|느낌)|가독성")
TOPIC = re.compile(r"글쓰기|글이|글을|글은|글도|글에|쓴 글|문장|말투|어투|표현|워딩|문구|단어|낱말|설명|톤|제목|머리글|"
                   r"카피|가독|읽히|읽기|답변|번역|요약|슬롭")


def reaction(t):
    """사용자 말이 글에 대한 지적인지 칭찬인지. 둘 다 아니면 빈 글."""
    if CRITIC.search(t) and (SURE.search(t) or TOPIC.search(t)):
        return "지적"
    # "가독성 좋아보여?"처럼 되묻는 말은 칭찬이 아니다.
    if PRAISE.search(t) and "?" not in t and TOPIC.search(t):
        return "칭찬"
    return ""


# 규칙 사본(no-ai-live), 원본 저장소(no-ai), 플러그인 설치본의 적용.md 와 rules/*.md. 경로 구분자는 / 로 바꿔 맞춘다.
# no-ai-live 를 받지 못한 PC 에서는 prompt_hook 이 설치본(plugins/cache/no-ai/no-ai/<판>)의 적용.md 를 가리킨다.
RULE_FILE = re.compile(r"/(?:no-ai-live|no-ai|plugins/cache/no-ai/no-ai/[^/]+)/(?:적용\.md|rules/[^/]+\.md)$", re.I)


def korean(t):
    hangul = len(re.findall(r"[가-힣]", t))
    return hangul >= 40 and hangul / max(len(t), 1) > 0.2


def scan(f, rules):
    """기록 파일 하나의 날짜별 답변 수, 규칙별 걸린 수, 후보."""
    title, events = talking.walk(f, START)
    days = defaultdict(lambda: {"answers": 0, "hits": Counter()})
    cands, last_ai = [], ""
    # 답변 하나(요청과 요청 사이의 글)에서 걸린 규칙과, 그 규칙을 바로 다음 답변에서 또 어겼는지.
    # 엔진이 안내를 붙이기 전의 비교 기준이다.
    follow = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    prev, cur, cur_day = None, set(), ""

    def close_turn():
        nonlocal prev, cur, cur_day
        if cur_day:
            if prev is not None:
                for rid in prev:
                    follow[cur_day][rid][0] += 1
                    follow[cur_day][rid][1] += rid in cur
            prev = set(cur)
        cur, cur_day = set(), ""

    for kind, when, t in events:
        if kind == "ai":
            if when[:10] >= START and korean(t):
                day = days[when[:10]]
                day["answers"] += 1
                found = {rid for _, rid, _, _ in noai_lint.run(t, "대화", rules)}
                day["hits"].update(found)
                cur |= found
                cur_day = when[:10]
            last_ai = t
            continue
        close_turn()
        sort = reaction(t)
        if sort and last_ai and korean(last_ai):
            hit = sorted({rid for _, rid, _, _ in noai_lint.run(last_ai, "대화", rules)})
            key = hashlib.sha1(f"{f}{when}{t[:80]}".encode()).hexdigest()[:12]
            cands.append({"id": key, "when": when, "session": title or pathlib.Path(f).stem[:8],
                          "sort": sort, "user": t[:600], "ai": last_ai[-600:], "hit": hit})
        last_ai = ""
    close_turn()
    return {"days": {d: {"answers": v["answers"], "hits": dict(v["hits"])} for d, v in days.items()},
            "cands": cands, "reads": rule_reads(f),
            "follow": {d: {rid: n for rid, n in v.items()} for d, v in follow.items()}}


def rule_reads(f):
    """기록 파일 하나에서 규칙 파일을 Read 도구로 읽은 날짜들.

    훅이 적용.md 를 가리켜도 실제로 열어 읽었는지는 답변 글만 봐서는 모른다. talking.walk 는 도구 호출을
    버리므로 여기서 따로 읽는다. 하위 에이전트(isSidechain)가 읽은 것은 그 세션의 답변과 무관해 세지 않는다.
    """
    days = set()
    for line in open(f, encoding="utf-8", errors="ignore"):
        # 기록 대부분은 규칙 읽기와 무관하다. JSON 을 풀기 전에 걸러야 수 GB 기록을 다시 읽어도 빨리 끝난다.
        if '"Read"' not in line or "no-ai" not in line.lower():
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        content = (d.get("message") or {}).get("content")
        if d.get("type") != "assistant" or d.get("isSidechain") or not isinstance(content, list):
            continue
        day = d.get("timestamp", "")[:10]
        for b in content:
            if (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Read" and day >= START
                    and RULE_FILE.search(str((b.get("input") or {}).get("file_path", "")).replace("\\", "/"))):
                days.add(day)
    return sorted(days)


def feedback_rows(follow, titles, today):
    """규칙마다 엔진 안내 뒤 반복률과, 엔진이 붙기 전 30일의 다음 답변 반복률."""
    eff = engine.effect(ENGINE_LOG)
    if not eff:
        return []
    try:
        lines = (ENGINE_LOG / "log.jsonl").read_text(encoding="utf-8").splitlines()
        start = json.loads(lines[0])["when"][:10]
    except (OSError, ValueError, IndexError, KeyError):
        start = today
    base = defaultdict(lambda: [0, 0])
    for d, v in follow.items():
        if shift(start, -30) <= d < start:
            for rid, (n, again) in v.items():
                base[rid][0] += n
                base[rid][1] += again
    rows = []
    for rid, (told, again) in sorted(eff.items(), key=lambda x: -x[1][0]):
        n, b = base.get(rid, (0, 0))
        before = f"{round(b * 100 / n)}% ({b}/{n})" if n else ""
        rows.append(f"<tr><td>{rid}</td><td>{html.escape(titles.get(rid, ''))}</td><td>{told}</td>"
                    f"<td>{round(again * 100 / told)}% ({again}/{told})</td><td>{before}</td></tr>")
    return rows


def readers(files):
    """날짜마다 (한국어 답변이 있던 세션 수, 그중 그날 규칙 파일을 읽은 세션 수). 기록 파일 하나를 세션 하나로 센다."""
    out = defaultdict(lambda: [0, 0])
    for v in files.values():
        reads = set(v["reads"])
        for d, x in v["days"].items():
            if x["answers"]:
                out[d][0] += 1
                out[d][1] += d in reads
    return {d: tuple(n) for d, n in out.items()}


def basis(rules, *modules):
    """규칙이나 수집 기준이 바뀌면 같은 기록도 결과가 달라지므로 지난 결과를 버린다. 그 판단에 쓰는 값.

    사용 통계(stats.py)도 scan 을 쓰므로 같은 기준으로 캐시를 버린다.
    """
    b = [(r["id"], r["domain"], r["checks"], sorted(r["except"])) for r in rules]
    code = b"".join(pathlib.Path(m.__file__).read_bytes() for m in modules)
    return hashlib.sha1(json.dumps(b).encode() + code).hexdigest()


def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def added_dates():
    """규칙 번호마다 처음 들어간 날짜. 저장소 기록에서 찾는다."""
    root = noai_lint.ROOT
    r = subprocess.run(["git", "-C", str(root), "log", "--reverse", "--format=날짜 %ad", "--date=short",
                        "-p", "--", "rules"], capture_output=True, text=True, encoding="utf-8", errors="ignore",
                       **NO_WINDOW)
    seen, day = {}, ""
    for line in r.stdout.splitlines():
        if line.startswith("날짜 "):
            day = line[3:]
        m = re.match(r"^\+## ([A-Z]\d{2}) ", line)
        if m and m[1] not in seen:
            seen[m[1]] = day
    return seen


def rate(days, rid, start, end):
    """start 이상 end 미만 날짜의 답변 100개당 걸린 수와 답변 수."""
    ans = sum(v["answers"] for d, v in days.items() if start <= d < end)
    hit = sum(v["hits"].get(rid, 0) for d, v in days.items() if start <= d < end)
    return (round(hit * 100 / ans, 1) if ans else None), ans


def shift(day, n):
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=n)).isoformat()


def rank(pending):
    """반영할 후보부터 위로 올린다. 점수를 매긴 이유도 함께 남겨 사람이 순서를 따져 볼 수 있게 한다.

    같은 세션에서 몇 시간 안에 지적이 되풀이되면 앞 지적을 덜 반영했다는 뜻이라(D02) 가장 크게 올린다.
    여러 지적에서 같은 규칙이 걸리면 그 규칙을 보강할 근거가 쌓인 것이라 함께 올린다.
    """
    def minutes(c):
        return datetime.datetime.fromisoformat(c["when"]).timestamp() / 60

    critics = [c for c in pending if c["sort"] == "지적"]
    for c in pending:
        score, why = (3, []) if c["sort"] == "지적" else (2, ["기준 예 후보"])
        again = sum(1 for o in critics if o is not c and o["session"] == c["session"]
                    and abs(minutes(o) - minutes(c)) <= 180)
        if again:
            score += 2 * min(again, 2)
            why.append(f"같은 세션 3시간 안 지적 {again}건 더")
        shared = Counter(rid for o in critics if o is not c for rid in o["hit"] if rid in c["hit"])
        if shared:
            rid, n = shared.most_common(1)[0]
            score += min(n, 3)
            why.append(f"{rid} 걸린 다른 지적 {n}건")
        c["score"], c["why"] = score, ", ".join(why)
    return sorted(pending, key=lambda c: (c["score"], c["when"]), reverse=True)


def table(head, body, empty):
    if not body:
        return f"<p>{empty}</p>"
    return "<table><tr>" + "".join(f"<th>{h}</th>" for h in head) + "</tr>" + "".join(body) + "</table>"


def everyone():
    """수집 서버에서 모든 사용자의 날짜별 합계를 받는다. (요약, None) 이나 (None, 못 받은 이유)."""
    # urllib 를 불러오는 데만 0.2초 가까이 걸려, 세션을 여는 훅(--catchup)이 기다리지 않게 여기서 불러온다.
    import urllib.error
    import urllib.request
    try:
        key = STATS_KEY.read_text(encoding="utf-8").strip()
    except OSError:
        return None, f"{STATS_KEY} 에 stats-key 파일이 없어 모든 사용자 통계를 받지 못했습니다."
    req = urllib.request.Request(stats.SERVER.rstrip("/") + "/api/summary", headers={"x-stats-key": key})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        return None, f"수집 서버가 HTTP {e.code} 로 답해 모든 사용자 통계를 받지 못했습니다."
    except (urllib.error.URLError, OSError) as e:
        return None, f"수집 서버에 닿지 못해 모든 사용자 통계를 받지 못했습니다: {e}"
    except ValueError:
        return None, "수집 서버의 답이 JSON 이 아니라 모든 사용자 통계를 받지 못했습니다."


def tidy(summary):
    """서버 답을 날짜, 정수, 규칙 번호만 남겨 다시 짠다.

    수집 주소는 누구나 POST 할 수 있어, 서버 검사를 거쳐도 보고서 HTML 에 그대로 넣지 않는다.
    """
    def num(x):
        return x if isinstance(x, int) and not isinstance(x, bool) and x >= 0 else 0

    def date(d):
        return isinstance(d, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)

    raw = summary if isinstance(summary, dict) else {}
    days = {}
    for d, v in (raw.get("days") if isinstance(raw.get("days"), dict) else {}).items():
        if not date(d) or not isinstance(v, dict):
            continue
        hits = v.get("hits") if isinstance(v.get("hits"), dict) else {}
        days[d] = {"answers": num(v.get("answers")), "critic": num(v.get("critic")), "praise": num(v.get("praise")),
                   "hits": {k: num(n) for k, n in hits.items() if isinstance(k, str) and re.fullmatch(r"[A-Z]\d+", k)}}
    weeks = raw.get("weeks") if isinstance(raw.get("weeks"), dict) else {}
    return {"days": days, "weeks": {w: num(n) for w, n in weeks.items() if date(w)}}


def everyone_html(summary, why, rules):
    """모든 사용자 절. 받지 못했으면 이유 한 줄만 둔다."""
    head = "<h2>모든 사용자</h2>"
    if summary is None:
        return head + f"<p>{html.escape(why)}</p>"
    titles = {r["id"]: r["title"] for r in rules}
    summary = tidy(summary)
    days = summary["days"]
    weeks = defaultdict(Counter)
    for d, v in days.items():
        x = datetime.date.fromisoformat(d)
        weeks[(x - datetime.timedelta(days=x.weekday())).isoformat()].update(
            {k: v[k] for k in ("answers", "critic", "praise")})

    def per100(n, ans):
        return f"{n * 100 / ans:.1f}" if ans else "-"

    wrows = []
    for w, v in sorted(weeks.items(), reverse=True)[:8]:
        said = v["critic"] + v["praise"]
        happy = f"{round(v['praise'] * 100 / said)}%" if said else "-"
        wrows.append(f"<tr><td>{w} 주</td><td>{summary.get('weeks', {}).get(w, 0)}</td><td>{v['answers']}</td>"
                     f"<td>{per100(v['critic'], v['answers'])}</td><td>{per100(v['praise'], v['answers'])}</td>"
                     f"<td>{happy}</td></tr>")
    since = shift(datetime.date.today().isoformat(), -28)
    recent = [v for d, v in days.items() if d >= since]
    ans = sum(v["answers"] for v in recent)
    hits = Counter()
    for v in recent:
        hits.update(v["hits"])
    top = [f"<tr><td>{rid}</td><td>{html.escape(titles.get(rid, ''))}</td><td>{per100(n, ans)}</td><td>{n}</td></tr>"
           for rid, n in hits.most_common(5)] if ans else []
    return (head + "<p>설치한 PC마다 하루 한 번 보낸 숫자를 모았습니다. 지적과 칭찬은 답변 100개당 수이고,"
            " 만족도는 칭찬을 지적과 칭찬의 합으로 나눈 값입니다.</p>"
            + table(["주", "보낸 PC 수", "답변 수", "100개당 지적", "100개당 칭찬", "만족도"], wrows, "아직 받은 숫자가 없습니다.")
            + "<h2>모든 사용자가 자주 어기는 규칙</h2><p>최근 28일 동안 답변 100개당 걸린 수입니다.</p>"
            + table(["규칙", "제목", "100개당", "걸린 답변 수"], top, "최근 28일 동안 받은 답변이 없습니다."))


def report(days, cands, state, rules, reads, allusers="", follow=None):
    titles = {r["id"]: r["title"] for r in rules}
    checked = {r["id"] for r in rules if r["checks"]}
    today = datetime.date.today().isoformat()
    week, prev = shift(today, -7), shift(today, -14)
    pending = rank([c for c in cands if c["when"] > state.get("done_until", "")])
    e = html.escape

    rows = []
    for c in pending:
        hit = ", ".join(c["hit"]) if c["hit"] else "검사에 안 걸림"
        rows.append(f"<tr><td>{c['score']}</td><td>{e(c['why'])}</td><td>{e(c['when'])}</td><td>{e(c['session'])}</td>"
                    f"<td>{c['sort']}</td><td>{e(c['user'])}</td><td class=ai>{e(c['ai'])}</td><td>{e(hit)}</td></tr>")

    # 지적받은 답변에서 자주 걸린 규칙은 문장이 약하거나 검사가 늦게 잡는 규칙이다.
    month = shift(today, -30)
    blamed = Counter(rid for c in cands if c["sort"] == "지적" and c["when"][:10] >= month for rid in c["hit"])
    brows = [f"<tr><td>{rid}</td><td>{e(titles.get(rid, ''))}</td><td>{n}</td></tr>" for rid, n in blamed.most_common(10)]

    viol = []
    for rid in sorted(checked):
        now, n_now = rate(days, rid, week, shift(today, 1))
        before, _ = rate(days, rid, prev, week)
        if now:
            viol.append((now, rid, before, n_now))
    viol.sort(reverse=True)
    vrows = [f"<tr><td>{rid}</td><td>{e(titles[rid])}</td><td>{now}</td><td>{'' if b is None else b}</td></tr>"
             for now, rid, b, _ in viol[:20]]

    erows = []
    for rid, day in sorted(added_dates().items(), key=lambda x: x[1], reverse=True):
        if rid not in checked or day < shift(today, -60):
            continue
        b, nb = rate(days, rid, shift(day, -14), day)
        a, na = rate(days, rid, shift(day, 1), shift(day, 15))
        if nb and na:
            erows.append(f"<tr><td>{rid}</td><td>{e(titles.get(rid, ''))}</td><td>{day}</td><td>{b}</td><td>{a}</td></tr>")

    frows = feedback_rows(follow or {}, titles, today)

    rrows = []
    for d in sorted((d for d in reads if d >= shift(today, -13)), reverse=True):
        talked, read = reads[d]
        rrows.append(f"<tr><td>{d}</td><td>{talked}</td><td>{read}</td><td>{round(read * 100 / talked)}%</td></tr>")

    weekly = defaultdict(Counter)
    for c in cands:
        d = datetime.date.fromisoformat(c["when"][:10])
        weekly[(d - datetime.timedelta(days=d.weekday())).isoformat()][c["sort"]] += 1
    wrows = [f"<tr><td>{w} 주</td><td>{v['지적']}</td><td>{v['칭찬']}</td></tr>"
             for w, v in sorted(weekly.items(), reverse=True)[:8]]

    page = f"""<!doctype html><html lang=ko><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>NO-AI 플라이휠</title>
<style>
:root{{--bg:#fff;--fg:#111;--sub:#666;--line:#ddd}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151515;--fg:#eee;--sub:#999;--line:#333}}}}
body{{background:var(--bg);color:var(--fg);font:14px/1.6 system-ui,sans-serif;margin:0 auto;max-width:1200px;padding:24px 16px;
word-break:keep-all;overflow-wrap:break-word}}
h1{{font-size:20px}} h2{{font-size:16px;margin-top:32px}} p{{color:var(--sub)}}
table{{border-collapse:collapse;width:100%}} th,td{{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}}
th{{color:var(--sub);font-weight:500}} td.ai{{color:var(--sub);font-size:12px}}
</style>
<h1>NO-AI 플라이휠</h1>
<p>{today} 갱신. "반영"이라고 하면 아래 후보를 원문과 대조해 규칙에 넣습니다.</p>
<h2>반영 대기 후보 {len(pending)}건</h2>
<p>점수가 높은 순서입니다. 지적은 3점, 칭찬은 2점에서 시작합니다. 같은 세션에서 3시간 안에 지적이 되풀이되면 1건마다 2점(최대 4점)을, 같은 규칙이 걸린 다른 지적이 있으면 1건마다 1점(최대 3점)을 더합니다.</p>
<p>마지막 칸은 그 반응 바로 앞 답변에서 자동 검사에 걸린 규칙입니다. 걸린 규칙이 있으면 규칙이 있는데 지키지 않은 것이고, 안 걸렸으면 새 규칙이나 검사 보강 후보입니다.</p>
{table(["점수", "점수 이유", "시각", "세션", "종류", "사용자 반응", "바로 앞 답변", "걸린 규칙"], rows, "쌓인 후보가 없습니다.")}
<h2>보강할 규칙</h2>
<p>최근 30일 동안 지적받은 답변에서 걸린 횟수입니다. 규칙이 있는데도 지적받았으니 문장이나 검사를 먼저 손볼 규칙입니다.</p>
{table(["규칙", "제목", "지적받은 답변 수"], brows, "최근 30일 동안 지적받은 답변에서 걸린 규칙이 없습니다.")}
<h2>정기 비교 시험</h2>
<p>매주 같은 요청 14개를 그때의 규칙으로 다시 쓰고, NO-AI 없이 쓴 고정 글과 어느 쪽인지 가린 채 비교합니다. 규칙 판정자는 NO-AI 규칙을 읽고, 실무 판정자는 규칙 없이 실무자 눈으로 고릅니다.</p>
<p>판정자마다 같은 글을 {RUNS}번 판정하고 번호마다 2표 이상 받은 쪽을 셉니다. 셋이 모두 다르면 비슷함입니다. 일치율은 {RUNS}번이 모두 같았던 번호의 비율(%)이고, 낮을수록 한두 건 차이는 우연일 수 있습니다. 빈 칸은 한 번만 판정하던 때의 시험입니다.</p>
{table(["날짜", "규칙 버전", "규칙 판정 NO-AI 우세", "없이 우세", "비슷함", "실무 판정 NO-AI 우세", "없이 우세", "비슷함", "자동 검사 NO-AI", "자동 검사 없이", "쓰기 실패", "규칙 판정 일치율", "실무 판정 일치율"], eval_rows(), "아직 돌린 시험이 없습니다.")}
{f"<p>마지막 시험이 끝나지 못했습니다: {e(state['eval_error'])}. 자세한 내용은 eval/오류.txt 에 있습니다.</p>" if state.get("eval_error") else ""}
<h2>자주 어기는 규칙</h2>
<p>답변 100개당 걸린 수입니다. 최근 7일과 그 전 7일을 나란히 둡니다.</p>
{table(["규칙", "제목", "최근 7일", "그 전 7일"], vrows, "최근 7일 동안 걸린 규칙이 없습니다.")}
<h2>바로 전 답변 안내의 효과</h2>
<p>엔진은 새 요청이 오면 바로 전 답변을 검사해 어긴 규칙과 문장을 이번 답변 안내에 붙입니다. 안내한 규칙을 그 답변에서 또 어긴 비율을, 엔진이 붙기 전 30일 동안 같은 규칙을 다음 답변에서 또 어긴 비율과 나란히 둡니다. 뒤 숫자보다 작으면 안내가 효과가 있습니다.</p>
{table(["규칙", "제목", "안내한 횟수", "안내 뒤 또 어긴 비율", "엔진 전 다음 답변에서 또 어긴 비율"], frows, "아직 안내한 기록이 없습니다.")}
<h2>규칙 파일을 읽은 세션</h2>
<p>최근 14일 동안 날마다 한국어 답변을 한 세션 가운데, 그날 적용.md 나 rules 폴더의 규칙 파일을 한 번이라도 직접 열어 읽은 세션의 비율입니다. 날짜는 기록의 시각(UTC) 기준입니다.</p>
{table(["날짜", "한국어 답변 세션", "규칙을 읽은 세션", "비율"], rrows, "최근 14일 동안 한국어 답변이 없습니다.")}
<h2>새 규칙의 효과</h2>
<p>최근 60일 안에 넣은 규칙 가운데 자동 검사가 있는 것만 잽니다. 넣기 전 14일과 넣은 뒤 14일의 답변 100개당 걸린 수입니다.</p>
{table(["규칙", "제목", "넣은 날", "넣기 전", "넣은 뒤"], erows, "아직 잴 만큼 기록이 쌓인 규칙이 없습니다.")}
<h2>주마다 받은 지적과 칭찬</h2>
{table(["주", "지적", "칭찬"], wrows, "기록이 없습니다.")}
{allusers}
</html>
"""
    REPORT.write_text(page, encoding="utf-8")
    return len(pending)


EVAL = OUT / "eval"
EVAL_CSV = EVAL / "결과.csv"
EVAL_LOG = EVAL / "오류.txt"
EVAL_COLS = ["날짜", "규칙버전", "A_noai", "A_plain", "A_tie", "B_noai", "B_plain", "B_tie", "검사_noai", "검사_plain", "실패",
             "A_일치", "B_일치"]
# 판정자마다 같은 글을 몇 번 판정하는지. 한 번씩만 보면 14건 중 1~2건 차이가 우연인지 가릴 수 없었다.
RUNS = 3
LIVE = pathlib.Path.home() / ".claude" / "no-ai-live"


def ask(prompt, tools="Read"):
    """훅, MCP, 스킬, 전역 CLAUDE.md, 메모리를 끄고 Claude 에게 한 번 묻는다. 실패하면 RuntimeError.

    전역 CLAUDE.md 에 NO-AI 요약 규칙이 있어, 켜 두면 실무 판정자도 규칙을 받은 채 고르고
    규칙 버전이 같아도 CLAUDE.md 를 고칠 때마다 점수가 움직인다. 규칙은 프롬프트에서 직접 읽게 한다.
    """
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--strict-mcp-config", "--disable-slash-commands",
           "--tools", tools, "--add-dir", str(LIVE), "--settings", '{"disableAllHooks":true}', "--no-session-persistence"]
    env = {**os.environ, "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore",
                           timeout=900, cwd=str(EVAL), env=env, **NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"claude 실행 실패: {e}") from e
    try:
        d = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError(f"claude 응답이 JSON 이 아님 (종료 코드 {r.returncode}): {r.stdout[:200]} {r.stderr[:200]}")
    if r.returncode != 0 or d.get("is_error") or not str(d.get("result", "")).strip():
        raise RuntimeError(f"claude 오류 (종료 코드 {r.returncode}): {str(d.get('result', ''))[:200]}")
    return d["result"]


def requests():
    """시험지의 (번호, 도메인, 요청 원문) 목록."""
    text = (EVAL / "requests.md").read_text(encoding="utf-8")
    out = []
    for block in re.split(r"(?m)^## ", text)[1:]:
        m = re.match(r"(\d{2}) .*\(도메인: ([^)]+)\)", block)
        if m:
            out.append((m[1], m[2], "## " + block.strip()))
    return out


def verdict(text):
    """판정 JSON 을 {"01": "X" | "Y" | "tie"} 로 맞춘다. 키 "1", 값 "x ", "동점" 같은 변형을 받는다."""
    m = re.search(r"\{[^{}]*\"0?1\"[^{}]*\}", text, re.S)
    try:
        raw = json.loads(m.group(0)) if m else {}
    except ValueError:
        return {}
    out = {}
    for k, v in raw.items():
        v = str(v).strip().upper()
        out[str(k).strip().zfill(2)] = v if v in ("X", "Y") else "tie"
    return out


def majority(votes):
    """한 번호에 대한 여러 번의 판정에서 2표 이상 받은 쪽. 그런 쪽이 없으면 tie."""
    top, n = Counter(votes).most_common(1)[0]
    return top if n >= 2 else "tie"


def combine(runs):
    """같은 판정자의 판정 여러 번을 번호마다 다수결로 합친다. (최종 판정, 모든 판정이 같았던 번호의 비율 %)."""
    final = {k: majority([v[k] for v in runs]) for k in runs[0]}
    same = sum(1 for k in runs[0] if len({v[k] for v in runs}) == 1)
    return final, round(same * 100 / len(final)) if final else 0


def fill(line):
    """칸이 생기기 전에 쓴 결과.csv 행을 지금 칸 수로 맞춘다. 실패 칸은 0, 일치율 칸은 빈 값으로 둔다."""
    cells = line.split(",")
    if len(cells) == EVAL_COLS.index("실패"):
        cells.append("0")
    return ",".join(cells + [""] * (len(EVAL_COLS) - len(cells)))


def run_eval():
    """정기 비교 시험. 고정 글(baseline)은 그대로 두고 NO-AI 쪽만 지금 규칙으로 다시 쓴다.

    비교 대상이 매주 바뀌지 않아야 규칙이 나아졌는지 잴 수 있다.
    """
    import concurrent.futures
    import random
    reqs = requests()
    ver = subprocess.run(["git", "-C", str(LIVE), "rev-parse", "--short", "HEAD"], capture_output=True,
                         text=True, **NO_WINDOW).stdout.strip()
    day = datetime.date.today().isoformat()
    out = EVAL / day
    (out / "noai").mkdir(parents=True, exist_ok=True)
    writer = (f"한국어 글 하나를 쓴다. 먼저 {LIVE / '적용.md'} 를 읽고, 그 파일의 순서대로 규칙 파일을 읽고 따른다. "
              "검사 명령은 돌릴 수 없으니 규칙과 직접 대조한다. 아래 요청을 주어진 사실만으로 쓴다. "
              "사실에 없는 숫자, 이름, 기능, 약속은 지어내지 않는다. 쓴 글만 출력하고 설명은 붙이지 않는다.\n\n")
    def write(r):
        try:
            return ask(writer + r[2]).strip()
        except RuntimeError as e:
            log(f"{r[0]} 쓰기 실패: {e}")
            return None

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        texts = dict(zip([n for n, _, _ in reqs], pool.map(write, reqs)))
    failed = [n for n, t in texts.items() if t is None]
    if len(failed) == len(reqs):
        raise RuntimeError("모든 글 쓰기에 실패했습니다")
    rules = noai_lint.load_rules()
    lint = {"noai": 0, "plain": 0}
    pairs, key = [], {}
    rnd = random.Random(day)
    for n, dom, req in reqs:
        if n in failed:
            continue
        noai, plain = texts[n], (EVAL / "baseline" / f"{n}.md").read_text(encoding="utf-8").strip()
        (out / "noai" / f"{n}.md").write_text(noai, encoding="utf-8")
        lint["noai"] += len(noai_lint.run(noai, dom, rules))
        lint["plain"] += len(noai_lint.run(plain, dom, rules))
        x, y = (noai, plain) if rnd.random() < 0.5 else (plain, noai)
        key[n] = {"X": "noai" if x is noai else "plain", "Y": "noai" if y is noai else "plain"}
        pairs.append(f"{req}\n\n### X\n\n{x}\n\n### Y\n\n{y}\n")
    blind = "\n\n".join(pairs)
    (out / "blind.md").write_text(blind, encoding="utf-8")
    (out / "key.json").write_text(json.dumps(key), encoding="utf-8")
    # 비교할 글은 프롬프트에 넣지 않고 파일로 읽게 한다. Windows 명령 줄 길이 한도를 넘는다.
    form = (f'{out / "blind.md"} 에 요청마다 X, Y 두 글이 있다. 번호마다 더 나은 쪽을 고른다. '
            '답은 {"01": "X", "02": "tie", ...} 형식의 JSON 하나를 먼저 쓴다. 값은 X, Y, tie 가운데 하나다. '
            '그 아래에 "01: 이유"처럼 번호마다 고른 이유를 한 줄씩 쓴다. 이유에는 두 글에서 실제로 다른 문장을 든다.')
    judges = {
        # 판정자는 Read 만 쓸 수 있어 폴더 목록을 못 본다. 폴더만 알려 준 11/1 시험은 규칙을 못 읽고 판정 없이 멈췄다.
        "A": "규칙 파일 " + ", ".join(str(f) for f in sorted((LIVE / "rules").glob("*.md")))
             + " 을 모두 읽고, 그 규칙을 기준으로 두 글을 비교한다. 사실에 없는 내용을 지어낸 글은 진다. " + form,
        "B": "규칙 파일은 읽지 않는다. 그 글을 실제로 받아 쓰는 실무자 입장에서 더 바로 쓸 수 있는 글을 고른다. 사실에 없는 내용을 지어낸 글은 진다. " + form,
    }
    def judge(c):
        j, n = c
        answer = ask(judges[j])
        # 실무 판정자가 NO-AI 글을 고르지 않는 까닭을 보려고 이유가 담긴 답을 늘 남긴다.
        (out / f"answer-{j}-{n}.txt").write_text(answer, encoding="utf-8")
        return answer

    calls = [(j, n) for j in judges for n in range(1, RUNS + 1)]
    with concurrent.futures.ThreadPoolExecutor(RUNS) as pool:
        answers = dict(zip(calls, pool.map(judge, calls)))
    tally, agree = {}, {}
    for j in judges:
        runs = []
        for n in range(1, RUNS + 1):
            v = verdict(answers[(j, n)])
            (out / f"verdict-{j}-{n}.json").write_text(json.dumps(v), encoding="utf-8")
            if set(v) != set(key):
                raise RuntimeError(f"판정자 {j} 의 {n}번째 답이 {len(v)}건이라 비교한 {len(key)}건과 맞지 않습니다. "
                                   f"받은 답은 answer-{j}-{n}.txt 에 있습니다")
            runs.append(v)
        final, agree[j] = combine(runs)
        (out / f"verdict-{j}.json").write_text(json.dumps(final), encoding="utf-8")
        tally[j] = Counter(key[n][w] if w in ("X", "Y") else "tie" for n, w in final.items())
    row = [day, ver, tally["A"]["noai"], tally["A"]["plain"], tally["A"]["tie"],
           tally["B"]["noai"], tally["B"]["plain"], tally["B"]["tie"], lint["noai"], lint["plain"], len(failed),
           agree["A"], agree["B"]]
    lines = EVAL_CSV.read_text(encoding="utf-8").splitlines()[1:] if EVAL_CSV.exists() else []
    lines = [fill(x) for x in lines]
    lines.append(",".join(map(str, row)))
    EVAL_CSV.write_text(",".join(EVAL_COLS) + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return row


def log(msg):
    EVAL.mkdir(parents=True, exist_ok=True)
    with open(EVAL_LOG, "a", encoding="utf-8") as f:
        f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M}] {msg}\n")


def eval_rows():
    try:
        lines = EVAL_CSV.read_text(encoding="utf-8").splitlines()[1:]
    except OSError:
        return []
    return ["<tr>" + "".join(f"<td>{html.escape(v)}</td>" for v in fill(line).split(",")) + "</tr>"
            for line in reversed(lines[-12:])]


CHECKED = OUT / "catchup-checked"
# 보고서를 만드는 전체 실행이 돌고 있다는 표시. 예약 작업이 깨어날 때 늦게 시작한 사이 세션을 열면
# catchup 이 전체 실행을 하나 더 띄워 둘이 cache.json 과 보고서를 함께 덮었다.
LOCK = OUT / "running.lock"
# 이보다 오래된 잠금은 전원이 꺼지거나 강제로 끝난 실행이 남긴 것으로 본다.
# 비교 시험은 claude 호출마다 15분 제한이 있어 글 쓰기 4차례와 판정 2차례를 다 채워도 90분이다.
STALE = 2 * 3600


def locked():
    """다른 전체 실행이 잠금을 쥐고 있으면 True."""
    try:
        return time.time() - LOCK.stat().st_mtime < STALE
    except OSError:
        return False


def take_lock():
    """잠금을 잡으면 True. 다른 실행이 쥐고 있으면 False. 오래된 잠금은 지우고 다시 잡는다."""
    for _ in range(2):
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if locked():
                return False
            LOCK.unlink(missing_ok=True)
            continue
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True
    return False


# 예약 작업 NoAiFlywheel 이 돌리는 원본. 플러그인 사본에는 .git 이 없어 규칙을 넣은 날짜를 찾지 못한다.
ORIGIN = pathlib.Path.home() / "no-ai" / "lint" / "flywheel.py"


def catchup():
    """밤 예약 작업을 놓쳤으면 보고서를 뒤에서 다시 만들고 바로 끝난다.

    예약 작업은 로그인해 있을 때만 돌아 PC가 잠든 밤에는 건너뛴다. 세션을 여는 훅에서 부르므로
    결과 폴더가 없는 PC(관리자 PC가 아님)는 아무것도 하지 않고, 확인은 하루 한 번만 한다.
    """
    if not OUT.is_dir() or locked():
        return
    today = datetime.date.today()
    try:
        if datetime.date.fromtimestamp(CHECKED.stat().st_mtime) == today:
            return
    except OSError:
        pass
    CHECKED.touch()
    if load(STATE, {}).get("updated", "") >= shift(today.isoformat(), -1):
        return
    flags = {}
    if os.name == "nt":
        flags["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        flags["start_new_session"] = True
    script = ORIGIN if ORIGIN.exists() else pathlib.Path(__file__).resolve()
    try:
        subprocess.Popen([sys.executable, str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **flags)
    except OSError:
        CHECKED.unlink(missing_ok=True)


def main():
    # 예약 작업은 창 없는 pythonw 로 돌아 출력 대상이 없다.
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--done", action="store_true")
    ap.add_argument("--eval", action="store_true", help="정기 비교 시험을 돌린 뒤 보고서를 만든다")
    ap.add_argument("--catchup", action="store_true", help="SessionStart 훅. 밀린 보고서를 뒤에서 다시 만든다")
    a = ap.parse_args()
    if a.catchup:
        catchup()
        return
    OUT.mkdir(parents=True, exist_ok=True)
    if a.done:
        save_state(done_until=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M"), pending=0)
        print("쌓인 후보를 반영한 것으로 표시했습니다.")
        return
    if not take_lock():
        print(f"다른 실행이 보고서를 만들고 있어 끝냅니다: {LOCK}")
        return
    try:
        build(a.eval)
    finally:
        LOCK.unlink(missing_ok=True)


def build(evaluate):
    """비교 시험(evaluate 일 때), 기록 검사, 보고서 만들기. 잠금을 쥔 채로 부른다."""
    if evaluate:
        # 시험이 실패해도 그날 보고서는 만든다. 창 없이 돌아 오류를 볼 곳이 파일뿐이다.
        try:
            row = run_eval()
            save_state(eval_error="")
            print("비교 시험:", dict(zip(EVAL_COLS, row)))
        except Exception as e:
            import traceback
            log(traceback.format_exc())
            save_state(eval_error=str(e)[:200])
            print("비교 시험 실패:", e)
    rules = noai_lint.load_rules()
    version = basis(rules, talking, noai_lint, sys.modules[__name__])
    cache = load(CACHE, {})
    if cache.get("version") != version:
        cache = {"version": version, "files": {}}
    since = datetime.datetime.fromisoformat(START).timestamp()
    files = {}
    for f in glob.glob(str(talking.PROJECTS / "*" / "*.jsonl")):
        mtime = os.path.getmtime(f)
        if mtime < since:
            continue
        old = cache["files"].get(f)
        files[f] = old if old and old["mtime"] == mtime else {"mtime": mtime, **scan(f, rules)}
    cache["files"] = files
    CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    days = defaultdict(lambda: {"answers": 0, "hits": Counter()})
    follow = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    cands = []
    for v in files.values():
        for d, x in v["days"].items():
            days[d]["answers"] += x["answers"]
            days[d]["hits"].update(x["hits"])
        for d, x in v.get("follow", {}).items():
            for rid, (n, again) in x.items():
                follow[d][rid][0] += n
                follow[d][rid][1] += again
        cands += v["cands"]
    pending = report(days, cands, load(STATE, {}), rules, readers(files), everyone_html(*everyone(), rules), follow)
    save_state(pending=pending, updated=datetime.date.today().isoformat())
    print(REPORT)
    print(f"반영 대기 후보 {pending}건, 답변 {sum(v['answers'] for v in days.values())}개 검사")


def save_state(**changes):
    """state.json 을 쓰기 직전에 다시 읽어 바뀐 칸만 고친다.

    시험이 길어져 매일 실행과 겹치거나 그사이 --done 이 끼어도 다른 실행이 쓴 값을 덮지 않는다.
    """
    state = load(STATE, {})
    state.update(changes)
    STATE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
