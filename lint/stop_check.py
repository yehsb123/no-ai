"""Stop 훅. 답변을 다 쓴 뒤 4문장 이상인 문단(C29)이 있으면 한 번만 되돌려 나눠 쓰게 한다.

요청마다 C29 전문을 넣어도 답변 100개당 걸린 수가 34에서 48로 늘었다. 규칙 문장을 더 고쳐서는
줄지 않아서, 쓰고 난 답변을 검사해 고치게 한다. 다시 쓴 답변이 또 걸려도 두 번째는 막지 않는다
(stop_hook_active). 훅이 사용자 작업을 멈추면 안 되므로 입력이나 기록이 깨졌으면 아무것도 내보내지 않는다.
"""
import json
import re
import sys

import noai_lint
import prompt_hook

SHOW = 5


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
    return ("NO-AI C29: 방금 답변에 4문장 이상인 문단이 있다.\n" + "\n".join(lines)
            + "\n이 문단들을 3문장 이하로 나눈 답변 전체를 다시 쓴다. 내용은 바꾸지 않고, "
              "검사나 고친 사실은 답변에 적지 않는다.")


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        msg = reason(data)
    except (UnicodeDecodeError, ValueError, OSError):
        return
    if msg:
        # Windows 기본 출력 인코딩(cp949)으로 쓰면 Claude Code 가 UTF-8 로 읽어 한글이 깨진다.
        sys.stdout.buffer.write(json.dumps({"decision": "block", "reason": msg}, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
