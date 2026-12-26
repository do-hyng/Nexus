"""What another AI did in this chat, for the main AI that takes over.

Each client only knows its own conversation. When the user picks another main AI,
the new one gets the turns it missed: the newest in detail, older ones in short.
The files themselves are in the folder, so only their names travel.
"""
from __future__ import annotations

from nexus_terminal.config import PROVIDERS
from nexus_terminal.providers import LABELS
from nexus_terminal.steps import PLAN, restored
from nexus_terminal.textutil import clip_middle, one_line

BUDGET = 16_000  # characters for all missed turns together
SIZES = ((2_000, 3_500), *((800, 1_500),) * 3)  # request and answer, newest first
OLDER = (250, 350)
FILES = 40
HEAD = ("[이전 대화 요약 · 참고용]\n이 대화에서 다른 AI가 진행한 내용이다. 처음부터 네가 함께한 대화처럼 이어받는다. 이번 요청은 남은 작업을 잇는 것일 수도, "
        "수정이나 방향 변경, 질문, 전혀 다른 일일 수도 있으니 이 내용에 비추어 뜻을 판단한다. 끝난 일은 반복하지 않고, 필요한 파일은 지금 상태를 다시 읽는다.")
_STATES = {"done": "완료", "active": "진행 중", "failed": "실패"}


def _events(turn, kind):
    """Records of one kind. A turn from another version may hold anything."""
    for event in turn.get("events") or ():
        if len(event) == 3 and event[1] == kind:
            yield event[2]


def _names(files):
    files = list(dict.fromkeys(f for f in files if isinstance(f, str)))
    return ", ".join(files[:FILES]) + (f" 외 {len(files) - FILES}개" if len(files) > FILES else "")


def _helper(data):
    who = f"{LABELS.get(data.get('provider'), '')} · {data.get('role', '')}"
    state = "완료" if data.get("ok") else "시작하지 않음" if data.get("waiting") else "끝내지 못함"
    task = one_line(str(data.get("task") or ""), 200)
    return f"- {who}: {state}" + (f" · {task}" if task else "")


def progress(turn, size=1_800):
    """What a turn left behind, apart from its answer: files, helpers and, if it was cut off, how far it came."""
    helpers = [h for h in _events(turn, "helper") if isinstance(h, dict)]
    files = [f for a in turn.get("answers") or () if isinstance(a, dict) for f in a.get("files") or ()]
    files += [*(turn.get("files") or ()), *(f for h in helpers for f in h.get("changed") or ())]
    lines = []
    if turn.get("stopped"):
        said = [e[2] for e in turn.get("events") or () if len(e) == 3 and e[1] in PROVIDERS and isinstance(e[2], str)]
        if said:
            lines.append("마지막 진행 상황:\n" + clip_middle("\n".join(said[-3:]), size))
        plans = [s for d in _events(turn, "step") if isinstance(d, dict) and not d.get("helper")
                 and (s := restored(d.get("step"))) and s["kind"] == PLAN and s["items"]]
        if plans:
            lines.append("할 일 목록:\n" + "\n".join(f"- [{_STATES.get(state, '남음')}] {one_line(text, 160)}"
                                                 for state, text in plans[-1]["items"][:20]))
    if files:
        lines.append("바뀐 파일: " + _names(files))
    if helpers:
        lines.append("도우미:\n" + "\n".join(_helper(h) for h in helpers[-8:]))
    return "\n".join(lines)


def _turn(turn, sizes):
    ask, reply = sizes
    lines = ["사용자: " + clip_middle(str(turn.get("request", "")), ask)]
    lines += ["작업 중 추가 요청: " + clip_middle(text, ask // 2) for text in _events(turn, "") if isinstance(text, str)]
    answers = [a for a in turn.get("answers") or () if isinstance(a, dict) and a.get("text")]
    who = next((LABELS[p] for p in (turn.get("provider"), *(a.get("provider") for a in reversed(answers))) if p in LABELS), "")
    if answers:
        lines.append(f"{who or 'AI'} 답변: " + clip_middle("\n\n".join(str(a["text"]) for a in answers), reply))
    if turn.get("stopped"):
        reason = one_line(str(turn.get("stop_reason") or ""), 200)
        lines.append(f"상태: {who + ' 작업이 ' if who else ''}끝나기 전에 중단됨" + (f" ({reason})" if reason else ""))
    lines.append(clip_middle(turn.get("progress") or progress(turn, reply // 2), reply))
    return "\n".join(filter(None, lines))


def recap(turns, missed):
    """The turns that were missed, oldest first, within a fixed size. Not all of them may still be on record."""
    parts, left = [], BUDGET
    for n, turn in enumerate(reversed(turns)):
        text = _turn(turn, SIZES[n] if n < len(SIZES) else OLDER)
        if parts and len(text) > left:
            break
        parts.append(text)
        left -= len(text)
    if not parts:
        return ""
    gone = missed - len(parts)
    return "\n\n".join([HEAD, *([f"(더 오래된 대화 {gone}개 생략)"] if gone else []), *reversed(parts), "[이번 요청]\n"])
