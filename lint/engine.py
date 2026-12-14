"""답변마다 도는 규칙 반영 엔진.

새 요청이 들어오면 바로 전 답변을 검사해, 어긴 규칙과 그 문장을 이번 답변 안내에 붙인다.
다음 요청 때는 안내한 규칙을 그 답변에서 또 어겼는지 기록해 안내의 효과를 잰다.

규칙 파일에 문장을 더해도 답변은 거의 달라지지 않았다. 규칙을 넣기 전 2주와 넣은 뒤 2주의
답변 100개당 걸린 수가 개수 표기(C49) 27.0에서 24.5, 지어낸 비유(C50) 4.9에서 4.8이었다
(2026-12-10 플라이휠 보고서). 훅이 요청마다 보여 주는 규칙 요약에는 그 세션이 실제로 어긴 규칙이
따로 드러나지 않는다. 이미 나간 답을 다시 쓰게 하면 같은 답이 두 번 나와서(예전 Stop 훅)
다음 답변 안내에만 붙인다.

검사 함수와 기록 폴더를 인자로 받아 NO-AI 가 아닌 다른 규칙 묶음에도 붙일 수 있다.
NO-AI 는 prompt_hook 이 noai_lint 검사를 넣어 부른다. 기록에는 규칙 번호만 남기고 답변 글은 남기지 않는다.
"""
import datetime
import json
import os
import pathlib
import re

# 기록 파일 하나가 수십 MB 까지 커져 끝부분만 읽는다. 바로 전 답변은 이 안에 있다.
TAIL = 2 * 1024 * 1024
LIMIT = 3
KEEP_SESSIONS = 200


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _is_prompt(d):
    """사용자가 직접 보낸 요청 줄. 도구 결과와 시스템이 넣은 줄도 type 이 user 라 걸러야 한다."""
    if d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain"):
        return False
    content = (d.get("message") or {}).get("content")
    if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return False
    return bool(_text(content).strip())


def last_answer(transcript, after=""):
    """기록 파일에서 마지막 사용자 요청 뒤에 Claude 가 쓴 글과 그중 마지막 줄의 uuid. 없으면 ("", "").

    after 는 지난번에 검사한 마지막 줄의 uuid 다. 답하는 도중에 보낸 요청과 작업 알림은 user 줄로
    남지 않아 요청 경계로 잡히지 않는다. 그때 같은 답변 앞부분을 두 번 검사하지 않도록 그 줄에서 멈춘다.
    """
    try:
        with open(transcript, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - TAIL))
            raw = f.read().decode("utf-8", errors="ignore")
    except (OSError, TypeError, ValueError):
        return "", ""
    parts, newest = [], ""
    for line in reversed(raw.splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("isSidechain"):
            continue
        if _is_prompt(d) or (after and d.get("uuid") == after):
            break
        if d.get("type") == "assistant":
            t = _text((d.get("message") or {}).get("content"))
            if t.strip():
                parts.append(t)
                newest = newest or d.get("uuid", "")
    return "\n\n".join(reversed(parts)), newest


def hits(answer, check, limit=LIMIT):
    """check(answer) 가 돌려준 (규칙 번호, 제목, 걸린 글) 을 규칙마다 하나씩, 앞에서부터 limit 개."""
    seen, out = set(), []
    for rid, title, found in check(answer):
        if rid in seen:
            continue
        seen.add(rid)
        out.append((rid, title, found.strip()[:40]))
        if len(out) == limit:
            break
    return out


def note(found):
    """이번 답변 안내에 붙일 문장. 걸린 글을 함께 보여 줘야 무엇을 고칠지 바로 안다."""
    if not found:
        return ""
    items = " / ".join(f'{rid} {title}: "{text}"' for rid, title, text in found)
    return f" 바로 전 답변에서 어긴 규칙: {items}. 이번 답변에서는 같은 규칙을 어기지 않는다."


def _load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record(folder, session, hit_ids, told_ids, seen="", when=None):
    """지난번 안내한 규칙을 이번 답변에서 또 어겼는지 기록하고, 이번에 안내할 규칙을 남긴다.

    기록 한 줄: {"when", "session", "told": 지난번 안내한 번호, "again": 그중 또 어긴 번호, "hit": 이번에 걸린 번호}.
    안내에는 앞에서부터 몇 개만 넣으므로 다음에 비교할 번호(told_ids)와 이번에 걸린 번호(hit_ids)를 따로 받는다.
    """
    if not session:
        return
    folder = pathlib.Path(folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    state_path = folder / "state.json"
    state = _load(state_path)
    told = state.get(session, {}).get("told", [])
    hit = sorted(set(hit_ids))
    when = when or datetime.datetime.now().isoformat(timespec="minutes")
    line = {"when": when, "session": session[:8], "told": told,
            "again": sorted(set(told) & set(hit)), "hit": hit}
    state[session] = {"told": sorted(set(told_ids)), "when": when, "seen": seen}
    if len(state) > KEEP_SESSIONS:
        for k in sorted(state, key=lambda k: state[k].get("when", ""))[:len(state) - KEEP_SESSIONS]:
            del state[k]
    try:
        with open(folder / "log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def forget(folder, session):
    """검사할 답변이 없던 차례. 지난번 안내를 지워 다음 답변을 안내하지 않은 답변과 비교하지 않게 한다."""
    path = pathlib.Path(folder) / "state.json"
    state = _load(path)
    if session in state and state[session].get("told"):
        state[session]["told"] = []
        try:
            path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


def effect(folder, since=""):
    """규칙마다 (안내한 횟수, 안내한 다음 답변에서 또 어긴 횟수). 안내가 효과가 있으면 뒤 숫자가 앞보다 작다."""
    out = {}
    try:
        lines = (pathlib.Path(folder) / "log.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if d.get("when", "") < since:
            continue
        for rid in d.get("told", []):
            told, again = out.get(rid, (0, 0))
            out[rid] = (told + 1, again + (rid in d.get("again", [])))
    return out


def run(transcript, session, check, folder):
    """훅에서 부르는 입구. 바로 전 답변을 검사해 안내 문장을 돌려주고 효과 기록을 남긴다."""
    seen = _load(pathlib.Path(folder) / "state.json").get(session, {}).get("seen", "") if session else ""
    answer, newest = last_answer(transcript, seen)
    if not answer or not re.search(r"[가-힣]", answer):
        forget(folder, session)
        return ""
    checked = list(check(answer))
    found = hits(answer, lambda _: checked)
    record(folder, session, [rid for rid, _, _ in checked], [rid for rid, _, _ in found], newest)
    return note(found)
