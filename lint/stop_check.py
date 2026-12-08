"""Stop 훅. 답변을 다 쓴 뒤 4문장 이상인 문단(C29)이 있으면 그 세션의 다음 요청 안내에 붙일 메모를 남긴다.

요청마다 C29 전문을 넣어도 답변 100개당 걸린 수가 34에서 48로 늘어서, 쓰고 난 답변을 검사한다.
처음에는 답변을 막고(decision block) 전체를 다시 쓰게 했는데, 사용자 화면에 같은 답변이 두 번 나왔다.
그래서 막지 않고 메모만 남기고, prompt_hook 이 다음 요청 때 그 메모를 안내에 붙인다.
훅이 사용자 작업을 멈추면 안 되므로 입력이나 기록이 깨졌으면 아무것도 하지 않는다.
"""
import json
import re
import sys
import time

import noai_lint
import prompt_hook

SHOW = 5
NOTES = prompt_hook.CLAUDE / ".no-ai-notes"
# 닫힌 세션의 메모가 쌓이지 않게 하루 지난 메모는 지운다.
KEEP = 24 * 60 * 60


def korean(t):
    hangul = len(re.findall(r"[가-힣]", t))
    return hangul >= 40 and hangul / max(len(t), 1) > 0.2


def last_answer(path):
    """기록 파일에서 마지막 사용자 말 뒤에 나온 마지막 답변 글."""
    answer = ""
    with open(path, encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("isSidechain"):
            continue
        content = (d.get("message") or {}).get("content")
        if d.get("type") == "user" and not d.get("isMeta"):
            # 도구 결과도 user 로 기록된다. 사람이 친 말일 때만 답변을 비운다.
            if isinstance(content, str) or (isinstance(content, list) and any(
                    isinstance(b, dict) and b.get("type") == "text" for b in content)):
                answer = ""
        elif d.get("type") == "assistant" and isinstance(content, list):
            t = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
            if t.strip():
                answer = t
    return answer


def long_paragraphs(text):
    """(문단 앞부분, 문장 수) 목록."""
    out = []
    for _, p in noai_lint.paragraphs(noai_lint.prose_lines(text)):
        c = noai_lint.sentence_count(p)
        if c >= 4:
            out.append((p[:40], c))
    return out


def reason(data):
    """되돌릴 이유. 되돌리지 않으면 None."""
    if prompt_hook.OFF.exists() or not isinstance(data, dict) or data.get("stop_hook_active"):
        return None
    text = data.get("last_assistant_message")
    if not isinstance(text, str) or not text.strip():
        path = data.get("transcript_path")
        if not isinstance(path, str) or not path:
            return None
        text = last_answer(path)
    if not korean(text):
        return None
    hits = long_paragraphs(text)
    if not hits:
        return None
    lines = [f"- \"{head}...\" {c}문장" for head, c in hits[:SHOW]]
    if len(hits) > SHOW:
        lines.append(f"- 그 밖에 {len(hits) - SHOW}문단")
    return ("NO-AI C29: 지난 답변에 4문장 이상인 문단이 있었다.\n" + "\n".join(lines)
            + "\n이번 답변은 문단을 3문장 이하로 나눠 쓴다. 지난 답변을 다시 쓰지 않고, 이 안내도 답변에 적지 않는다.")


def note_path(session):
    """세션 ID 로 메모 파일 경로. 경로를 벗어나는 글자는 뺀다."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session) if isinstance(session, str) else ""
    return NOTES / f"{safe}.txt" if safe else None


def save_note(session, msg):
    path = note_path(session)
    if path is None:
        return
    NOTES.mkdir(parents=True, exist_ok=True)
    path.write_bytes(msg.encode("utf-8"))
    now = time.time()
    for old in NOTES.glob("*.txt"):
        try:
            if now - old.stat().st_mtime > KEEP:
                old.unlink()
        except OSError:
            pass


def take_note(session):
    """남겨 둔 메모를 읽고 지운다. 없으면 빈 글."""
    path = note_path(session)
    if path is None or not path.exists():
        return ""
    try:
        msg = path.read_bytes().decode("utf-8")
        path.unlink()
    except (OSError, UnicodeDecodeError):
        return ""
    return msg


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        msg = reason(data)
    except (UnicodeDecodeError, ValueError, OSError):
        return
    if msg:
        try:
            save_note(data.get("session_id"), msg)
        except OSError:
            pass


if __name__ == "__main__":
    main()
