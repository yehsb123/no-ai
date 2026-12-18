"""PostToolUse 훅. 한국어 글을 .md, .txt, .html 파일로 쓰면 바로 공통 규칙 자동 검사를 돌려 걸린 줄을 알린다.
.html, .htm, .css 파일은 한글이 없어도 디자인 규칙의 코드 검사(보라 그라데이션, transition: all 같은 값)를 함께 돌린다.

안내는 요청마다 들어가지만 파일에 쓴 글은 아무도 검사하지 않았다. 막지는 않는다. 쓰는 쪽이 고칠지 정한다.
훅이 사용자 작업을 멈추면 안 되므로 입력이 깨졌거나 파일을 못 읽으면 아무것도 내보내지 않고 끝낸다.
"""
import json
import pathlib
import re
import sys

import guard
import noai_lint
import prompt_hook

SHOW = 10
# 한 쪽짜리 HTML 과 그 CSS 는 화면을 직접 만든 결과물이라 디자인 코드 검사를 함께 받는다. JS, TSX 까지 넓히면 남의 저장소 코드마다 알림이 붙는다.
# 훅 제한 시간이 10초다. 라이선스 목록 HTML(18MB, 34만 줄)은 글 검사만 50초가 걸렸다. 사람이 쓰는 문서는 이보다 훨씬 작다.
MAX_CHARS = 3_000_000
SCREEN = (".html", ".htm", ".css")


def skipped(p):
    """규칙 저장소에는 일부러 나쁜 예가 있고, 받아 온 사본과 설치본은 사용자가 쓴 글이 아니다."""
    if p == guard.LIVE or guard.LIVE in p.parents or guard.PLUGINS in p.parents:
        return True
    return guard.repo_root(p) is not None


def notice(data):
    """알릴 글. 알릴 것이 없으면 None."""
    if prompt_hook.OFF.exists():
        return None
    raw = (data.get("tool_input") or {}).get("file_path") if isinstance(data, dict) else None
    if not isinstance(raw, str) or not raw:
        return None
    p = pathlib.Path(raw).resolve()
    # 설명서와 발표자료는 HTML 로 많이 써서 빼면 검사 없이 나갔다(빈 머리글 사례, 2026-12-11).
    ext = p.suffix.lower()
    if ext not in (".md", ".txt") + SCREEN or skipped(p):
        return None
    try:
        text = p.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    if len(text) > MAX_CHARS:
        return (f"방금 쓴 파일이 {len(text) // 1_000_000}MB 라 NO-AI 자동 검사를 건너뛰었다: {p}\n"
                f"검사하려면 python {pathlib.Path(noai_lint.__file__)} {p} --domain <도메인> 을 직접 돌린다.")
    rules = noai_lint.load_rules()
    code = text if ext in SCREEN else None
    korean = re.search(r"[가-힣]", text)
    if not korean and code is None:
        return None
    if ext == ".css" or not korean:
        text = ""
    elif ext in (".html", ".htm"):
        text = noai_lint.html_prose(text)
    domains = ["공통"] + (noai_lint.code_domains(rules) if code is not None else [])
    hits = noai_lint.run(text, ",".join(domains), rules, code, noai_lint.code_kind(p))
    if not hits:
        return None
    lines = [f"{n}줄  {rid} {title}  [{got}]" for n, rid, title, got in hits[:SHOW]]
    if len(hits) > SHOW:
        lines.append(f"... {len(hits) - SHOW}건 더")
    return (f"방금 쓴 파일에서 걸린 규칙: {p} ({', '.join(domains)} 규칙 자동 검사 {len(hits)}건)\n" + "\n".join(lines)
            + f"\n도메인 규칙까지 보려면 python {pathlib.Path(noai_lint.__file__)} {p} --domain <도메인> 을 돌린다.")


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        msg = notice(data)
    except (UnicodeDecodeError, ValueError, OSError):
        return
    if msg:
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PostToolUse", "additionalContext": msg}}))


if __name__ == "__main__":
    main()
