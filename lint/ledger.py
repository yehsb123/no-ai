"""플라이휠 장부. 후보가 모이고, 판정받고, 규칙 수정으로 이어지고, 그 수정의 효과를 재는 단계를 기록한다.

후보를 한꺼번에 비우는 --done 만 있던 때는 어느 지적이 어느 규칙 수정이 됐는지, 그 수정이 위반을 줄였는지
이을 수 없었다(2026-12-16). 그래서 단계마다 남는 기록을 하나로 정한다.

- 후보: flywheel.scan 이 대화 기록에서 뽑은 지적과 칭찬, 그리고 효과가 없던 규칙 수정에서 나온 보강 대기.
- 판정: 사람이 내린 기각과 보류. ~/.claude/no-ai-flywheel/장부.jsonl 에 한 줄씩 덧붙이고, 같은 id 는 마지막 줄을 따른다.
- 반영: 규칙을 고친 커밋 본문의 `플라이휠: <id> <id>` 줄. 저장소 기록이 곧 반영 기록이라 장부에 따로 적지 않는다.
- 효과: 커밋이 고친 규칙마다 고치기 전 14일과 고친 뒤 14일의 위반율.

장부에는 판정 이유가 들어가 저장소에 넣지 않는다. 커밋에는 해시 id 만 들어가 공개 저장소에 대화 내용이 드러나지 않는다.
"""
import datetime
import json
import os
import pathlib
import re
import subprocess

NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}

TRAILER = re.compile(r"^플라이휠:[ \t]*(.+)$", re.M)
# 대화 후보는 sha1 앞 12자리, 보강 대기는 R<규칙>-<커밋>(위반율)과 E<규칙>-<연도>W<주>(바로 전 답변 안내)다.
ID = re.compile(r"^(?:[0-9a-f]{12}|R[A-Z]\d{2}-[0-9a-f]{7,12}|E[A-Z]\d{2}-\d{4}W\d{2})$")
# 커밋 해시는 7자리로 자른다. git 의 %h 는 객체가 늘면 길어져 장부와 커밋 줄에 남긴 R id 와 어긋난다.
SHORT = 7
HEADING = re.compile(r"^## ([A-Z]\d{2}) ")
HUNK = re.compile(r"^@@ -\S+ \+\S+ @@ ## ([A-Z]\d{2}) ")
DECIDED = ("기각", "보류")
# 효과를 잴 때 고친 날 앞뒤로 보는 날 수와, 한쪽 기간에 있어야 하는 최소 답변 수.
WINDOW = 14
MIN_ANSWERS = 30
# 고친 뒤 위반율이 고치기 전의 이 비율 이하로 내려가야 효과가 있다고 본다. 하루 이틀 흔들림을 효과로 잡지 않으려는 값이다.
DROP = 0.8
# 고치기 전 위반율이 답변 100개당 이보다 낮으면 몇 건 차이로 비율이 크게 흔들려 판정하지 않는다.
MIN_RATE = 1.0


def shift(day, n):
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=n)).isoformat()


def _git(root, *args):
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="ignore", **NO_WINDOW)
    except OSError:
        return ""
    return r.stdout if r.returncode == 0 else ""


def ids_in(text):
    """커밋 본문의 플라이휠 줄에서 id 만 뽑는다. 형식이 맞지 않는 낱말은 버린다."""
    out = []
    for m in TRAILER.finditer(text):
        out += [t for t in re.split(r"[\s,]+", m[1].strip()) if ID.match(t)]
    return out


def applied(root, since):
    """{후보 id: (커밋 짧은 해시, 커밋 날짜)}. 같은 id 가 여러 커밋에 있으면 처음 커밋을 남긴다."""
    out = {}
    raw = _git(root, "log", "--reverse", f"--since={since}", "--format=%x1e%H%x1f%ad%x1f%B", "--date=short")
    for rec in raw.split("\x1e")[1:]:
        parts = rec.split("\x1f", 2)
        if len(parts) == 3:
            for cid in ids_in(parts[2]):
                out.setdefault(cid, (parts[0][:SHORT], parts[1]))
    return out


def rule_changes(root, since, attrs):
    """규칙 파일을 고친 커밋마다 {"commit", "day", "rules": 고친 규칙, "born": 처음 생긴 규칙}. 오래된 커밋부터.

    고친 줄이 어느 규칙에 속하는지는 git 이 hunk 머리에 붙이는 앞쪽 제목 줄로 안다. 마크다운에는 그 기준이
    없어 attrs 파일로 rules/*.md 에 `## C15 제목` 꼴 줄을 기준으로 쓰게 한다. 빈 줄만 바뀐 곳은 세지 않는다.
    """
    try:
        pathlib.Path(attrs).write_text("rules/*.md diff=noairule\n", encoding="utf-8")
    except OSError:
        return []
    raw = _git(root, "-c", f"core.attributesFile={attrs}", "-c", "diff.noairule.xfuncname=^## [A-Z][0-9]{2} .*$",
               "log", "--reverse", f"--since={since}", "--format=%x1e%H%x1f%ad", "--date=short", "-U0", "-p",
               "--", "rules")
    out, seen = [], set()
    for rec in raw.split("\x1e")[1:]:
        head, _, diff = rec.partition("\n")
        commit, _, day = head.partition("\x1f")
        touched, plus, minus, cur = set(), set(), set(), None
        for line in diff.splitlines():
            if line.startswith("diff "):
                cur = None
            elif line.startswith("@@"):
                m = HUNK.match(line)
                cur = m[1] if m else None
            elif line.startswith(("+++", "---")):
                continue
            elif line[:1] in ("+", "-") and line[1:].strip():
                m = HEADING.match(line[1:])
                if m:
                    cur = m[1]
                    (plus if line[0] == "+" else minus).add(cur)
                if cur:
                    touched.add(cur)
        if touched:
            born = plus - minus - seen
            out.append({"commit": commit[:SHORT], "day": day.strip(), "rules": sorted(touched), "born": sorted(born)})
            seen |= plus | touched
    return out


def verdict(before, after, n_before, n_after, day, today):
    """규칙 수정 하나의 효과. (판정, 이유). 판정은 측정 중, 잴 수 없음, 효과 있음, 효과 없음 가운데 하나다."""
    if today < shift(day, WINDOW + 1):
        return "측정 중", f"{shift(day, WINDOW + 1)}부터 잽니다"
    if n_before < MIN_ANSWERS or n_after < MIN_ANSWERS:
        return "잴 수 없음", f"앞뒤 기간 답변이 {MIN_ANSWERS}개보다 적습니다"
    if not before or before < MIN_RATE:
        return "잴 수 없음", f"고치기 전 위반이 답변 100개당 {MIN_RATE:g}건보다 적었습니다"
    if after <= before * DROP:
        return "효과 있음", f"{before}에서 {after}로 줄었습니다"
    return "효과 없음", f"{before}에서 {after}로 {round((1 - DROP) * 100)}% 넘게 줄지 않았습니다"


def decisions(path):
    """{id: 마지막 판정 줄}. 판정 줄은 {"id", "status", "why", "when"} 이다."""
    out = {}
    try:
        lines = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("id"):
            out[d["id"]] = d
    return out


def decide(path, ids, status, why, when=None):
    """판정을 장부에 덧붙인다. status 가 "대기"면 앞 판정을 거두고 다시 대기열에 올린다."""
    if status not in DECIDED + ("대기",):
        raise ValueError(f"판정은 {', '.join(DECIDED)}, 대기 가운데 하나입니다: {status}")
    when = when or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M")
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for cid in ids:
            f.write(json.dumps({"id": cid, "status": status, "why": why, "when": when}, ensure_ascii=False) + "\n")


def status_of(cid, when, book, done, done_until=""):
    """후보 하나의 단계. {"status", "note": 판정 이유, "commit", "day"}.

    커밋이 가장 확실한 기록이라 반영이 판정보다 앞선다. 장부가 생기기 전 --done 으로 비운 후보는
    done_until 보다 이르면 기각으로 본다. 다시 대기로 돌린 판정이 있으면 그 판정을 따른다.
    """
    if cid in done:
        commit, day = done[cid]
        return {"status": "반영", "note": "", "commit": commit, "day": day}
    d = book.get(cid)
    if d:
        return {"status": d["status"], "note": d.get("why", ""), "commit": "", "day": d.get("when", "")[:10]}
    if when and done_until and when <= done_until:
        return {"status": "기각", "note": "장부 전 --done 일괄 정리", "commit": "", "day": done_until[:10]}
    return {"status": "대기", "note": "", "commit": "", "day": ""}
