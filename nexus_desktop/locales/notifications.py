"""Localize Nexus engine notices at the GUI boundary. Do not pass chat text or tool input here."""
from __future__ import annotations

import re

from .interface import duration, language, ui
from .interface_en import TEXT

# Engine notices are written in Korean and may be saved. Only complete, recognized
# formats are rendered in the app language.
_FORMATS = (
    (r"메인 AI로 고른 (.+)이\(가\) 꺼져 있습니다\. 서비스를 켜거나 메인 AI를 바꾸세요\.",
     "{0} is your main AI but it is off. Turn it on or choose another main AI."),
    (r"이 역할을 맡은 (.+)이\(가\) 꺼져 있습니다\.", "{0}, which is assigned to this role, is off."),
    (r"(.+) 역할을 맡긴 (.+)이\(가\) 꺼져 있습니다\. 이 일은 메인 AI가 먼저 물어보고 합니다\.",
     "{1} is off, but it is assigned to: {0}. Your main AI asks before doing that work itself."),
    (r"(.+) 역할을 맡긴 (.+)이\(가\) 꺼져 있습니다\. 이 일은 메인 AI가 직접 합니다\.",
     "{1} is off, but it is assigned to: {0}. Your main AI does that work itself."),
    (r"지정한 (.+) 실행 파일이 없습니다", "Couldn’t find the configured {0} executable."),
    (r"(.+) 실행 파일을 찾을 수 없습니다 \(\.cmd만 있음\)", "Couldn’t find {0}. Only a .cmd launcher is available."),
    (r"(.+) CLI가 설치되어 있지 않습니다\. 설치: (.+)", "{0} CLI isn’t installed. {1}"),  # saved before 0.7.0
    (r"(.+) CLI가 설치되어 있지 않습니다", "{0} CLI isn’t installed"),
    (r"설치했습니다 \((.+)\)", "Installed ({0})"),
    (r"설치가 끝나지 않았습니다 \(종료 코드 (.+)\)", "The installation didn’t finish (exit code {0})"),
    (r"(.+) CLI를 실행할 수 없습니다: (.+)", "Couldn’t start {0} CLI. {1}"),
    (r"(.+)에서 지정한 강도 (\S+) 지원을 확인할 수 없습니다\.", "Couldn’t verify that {0} supports {1} reasoning effort."),
    (r"(.+)에서 사용을 허용한 모델을 찾지 못했습니다\. 모델 목록과 허용 설정을 확인하세요\.",
     "{0} has no available models on your list. Check Settings → Nexus → All chats."),
    (r"(.+)에서 허용하지 않았거나 사용할 수 없는 모델입니다: (.+)", "{1} is unavailable or isn’t allowed for {0}."),
    (r"(.+)의 허용 목록에서 모델을 선택할 수 없습니다\.", "No allowed model is available for {0}."),
    (r"Claude 모델 이름이 올바르지 않습니다: (.+)", "Invalid Claude model ID · {0}"),
    (r"(\S+) 모델 목록을 확인하지 못해 '(.+)'을\(를\) 검증할 수 없습니다",
     "Couldn’t load the {0} model list to verify “{1}”."),
    (r"(\S+) 모델 목록에 없습니다: (\S+)",
     "{1} isn’t on the {0} model list. Choose another model or use Auto."),
    (r"'(.+)'은\(는\) 강도 (\S+)와 맞지 않습니다", "{0} doesn’t support {1} reasoning effort."),
    (r"최신 버전입니다 \((.+)\)", "Up to date ({0})"),
    (r"공식 업데이트가 끝나지 않았습니다 \(종료 코드 (.+), 현재 (.+)\)", "Update incomplete (exit code {0}, current version {1})."),
    (r"추가 요청은 1~(\d+)자로 입력하세요\.", "Enter a follow-up between 1 and {0} characters long."),
    (r"원문과 추가 요청을 합쳐 (\d+)자까지 가능합니다\.", "Your request and follow-ups can contain up to {0} characters in total."),
    (r"이름은 1~(\d+)자로 입력하세요\.", "Enter a name between 1 and {0} characters long."),
    (r"세션 저장소 오류\((\w+)\)\. 작업을 다시 보내지 않았습니다\.", "Session storage error ({0}). Nexus didn’t resend your request."),
    (r"요청이 너무 깁니다 \((\d+)자, 최대 (\d+)자\)\. 파일로 저장한 뒤 경로를 알려 주세요\.",
     "Your request is too long ({0} characters, at most {1}). Save it as a file and send its path."),
    (r"(.+) 기본 모델에서 지정한 강도 (\S+) 지원을 확인할 수 없습니다\. 모델 목록에서 지원 강도를 확인하세요\.",
     "Couldn’t verify that the default {0} model supports {1} reasoning effort. Check the model list."),
    (r"(.+) (\S+)에서 지정한 강도 (\S+) 지원을 확인할 수 없습니다\. 모델 목록에서 지원 강도를 확인하세요\.",
     "Couldn’t verify that {0} {1} supports {2} reasoning effort. Check the model list."),
    (r"Antigravity ACP (.+) 요청에 실패했습니다\. \((.+)\)", "The Antigravity ACP request {0} failed. ({1})"),
    (r"(.+) \(버전 미확인\)", "{0} (unknown version)"),
    (r"작업 중… (\d+)초", "Working… {0}s"),
    (r"종료 코드 (-?\d+)", "Exit code {0}"),
    (r"Codex가 현재 작업 중 추가 요청 (\d+)건을 접수했습니다\.", "Codex received your follow-ups · {0}"),
    (r"Claude 입력 대기열에 추가 요청 (\d+)건을 전달했습니다\.", "Follow-ups sent to Claude’s queue · {0}"),
    (r"추가 요청 (\d+)건을 Antigravity의 같은 대화에서 다음 차례에 처리합니다\.", "Follow-ups queued for the next Antigravity turn · {0}"),
    (r"Antigravity가 추가 요청 (\d+)건을 다음 차례에 처리합니다\.", "Follow-ups queued for the next Antigravity turn · {0}"),
)
_PATTERNS = [(re.compile(pattern), template) for pattern, template in _FORMATS]
_PREFIXES = {
    "결과물 폴더 · ": "Output folder · ",
    "설정 파일을 읽을 수 없습니다: ": "Couldn’t read the settings file · ",
    "더 새로운 버전의 설정 파일입니다. 덮어쓰지 않았습니다: ": "Settings were saved by a newer version and were left untouched · ",
    "잘못된 설정 값은 기본값으로 처리합니다: ": "Using defaults for invalid settings · ",
    "설정을 저장하지 못했습니다. 기존 설정은 그대로입니다: ": "Couldn’t save. Your previous settings are unchanged · ",
    "원본을 백업했습니다: ": "Original backed up to ",
    "휴지통으로 이동하지 못했습니다. ": "Couldn’t move this file to the Recycle Bin · ",
    "권한 차단: ": "Access denied · ",
    "명령 실행: ": "Command · ",
    "파일 변경: ": "File changed · ",
    "웹 검색: ": "Web search · ",
    "알림: ": "Notice · ",
    "도구 완료: ": "Tool finished · ",
}


def _line(value):
    if value in TEXT:
        return TEXT[value]
    for prefix, translated in _PREFIXES.items():
        if value.startswith(prefix):
            return translated + value[len(prefix):]
    if value.startswith("작업 폴더를 확인하세요. "):
        return "Check the workspace folder. " + _line(value.removeprefix("작업 폴더를 확인하세요. "))
    if value.startswith("대화는 삭제하지 않았습니다. "):
        reason = value.removeprefix("대화는 삭제하지 않았습니다. ")
        moved = re.search(r" 휴지통으로 이동한 파일 (\d+)개는 휴지통에서 복원할 수 있습니다\.$", reason)
        extra = ""
        if moved:
            reason = reason[:moved.start()]
            files = "1 file" if moved[1] == "1" else f"{moved[1]} files"
            extra = f" You can restore {files} from the Recycle Bin."
        return "The chat wasn’t deleted. " + _line(reason) + extra
    if value.startswith("  내용: "):
        return "  Details · " + _line(value.removeprefix("  내용: "))
    client, sep, detail = value.lstrip().partition(" 제외: ")
    if sep and client in ("Codex", "Claude", "Antigravity"):
        return f"  {client} · {_line(detail)}"
    for pattern, template in _PATTERNS:
        match = pattern.fullmatch(value)
        if match:
            return template.format(*(", ".join(TEXT.get(name, name) for name in part.split(", ")) for part in match.groups()))
    return value


def english(value):
    """The same text for an AI, whatever language the window uses."""
    return "\n".join(_line(line) for line in value.split("\n"))


def notice(value):
    if value and (match := re.fullmatch(r"작업 중… ([0-9]{1,10})초", value)):
        return ui("작업 중… {elapsed}", elapsed=duration(match[1]))
    if language() != "en" or not value or value.isascii():
        return value
    return english(value)
