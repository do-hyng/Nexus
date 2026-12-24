"""Localize Nexus engine notices at the GUI boundary. Do not pass chat text or tool input here."""
from __future__ import annotations

import re

from .interface import language
from .interface_en import TEXT

# The shared engine also serves the terminal. Keep its identifiers, data and messages
# intact. Only complete, recognized notice formats are rendered in the app language.
_FORMATS = (
    (r"로그인이 필요합니다 \(login \w+\)", "Sign in to connect this account."),
    (r"지정한 (.+) 실행 파일이 없습니다", "Couldn’t find the configured {0} executable."),
    (r"(.+) 실행 파일을 찾을 수 없습니다 \(\.cmd만 있음\)", "Couldn’t find {0}. Only a .cmd launcher is available."),
    (r"(.+) CLI가 설치되어 있지 않습니다\. 설치: (.+)", "{0} CLI isn’t installed. {1}"),
    (r"(.+) CLI를 실행할 수 없습니다: (.+)", "Couldn’t start {0} CLI. {1}"),
    (r"(.+)이\(가\) 꺼져 있습니다\. 먼저 켜 주세요: enable \w+", "Turn on {0} under Settings → Connections."),
    (r"(.+)에서 지정한 강도 (\S+) 지원을 확인할 수 없습니다\.", "Couldn’t verify that {0} supports {1} reasoning effort."),
    (r"(.+)에서 사용을 허용한 모델을 찾지 못했습니다\. 모델 목록과 허용 설정을 확인하세요\.",
     "{0} has no available models on your list. Check Settings → Models and effort."),
    (r"(.+)에서 허용하지 않았거나 사용할 수 없는 모델입니다: (.+)", "{1} is unavailable or isn’t allowed for {0}."),
    (r"(.+)의 허용 목록에서 모델을 선택할 수 없습니다\.", "No allowed model is available for {0}."),
    (r"(.+)에서 지정한 강도 (\S+) 지원을 확인할 수 없습니다\. 모델 목록에서 지원 강도를 확인하세요\.",
     "Couldn’t verify that {0} supports {1}. Check the available reasoning levels."),
    (r"Claude 모델 이름이 올바르지 않습니다: (.+)", "Invalid Claude model ID · {0}"),
    (r"(\S+) 모델 목록을 확인하지 못해 '(.+)'을\(를\) 검증할 수 없습니다",
     "Couldn’t load the {0} model list to verify “{1}”."),
    (r"(\S+) 모델 목록에 없습니다: (\S+) \(자동 선택으로 바꾸기: model \w+ auto\)",
     "{1} isn’t on the {0} model list. Choose another model or use Auto."),
    (r"'(.+)'은\(는\) 강도 (\S+)와 맞지 않습니다", "{0} doesn’t support {1} reasoning effort."),
    (r"(.+)만 쓰도록 지정해서 '(.+)' 역할을 다른 서비스에 맡길 수 없습니다\.",
     "This request uses {0} only. You can’t assign {1} to another service."),
    (r"'(.+)' 역할을 맡긴 (\S+)을\(를\) 지금 쓸 수 없습니다\. 서비스 연결, 허용 모델과 추론 강도를 확인하거나 담당을 바꾸세요 .+",
     "{1} isn’t available for {0}. Check the connection, allowed models and reasoning effort, or reassign this role."),
    (r"이번 요청은 (\S+)만 사용하므로 저장된 역할 지정을 적용하지 않습니다\.",
     "This request uses {0} only. Saved role assignments won’t apply."),
    (r"이전 (.+) 작업을 이어갑니다\. 요청에 필요한 경우에만 파일을 변경합니다\.",
     "Continuing the previous task ({0}). Files will change only if needed."),
    (r"(\S+) 모델 목록을 확인하지 못해 공식 CLI의 기본 모델을 사용합니다\.",
     "Couldn’t load the {0} model list. Using the default model from the CLI."),
    (r"(\S+)이\(가\) 작성과 검토를 모두 맡아 독립적인 검토는 아닙니다\.",
     "{0} will handle both the work and the review."),
    (r"(\S+) 전략이라 검토를 생략합니다\. 정확도가 중요하면 전략을 자동이나 품질로 바꾸세요\.",
     "{0} skips review. Switch to Auto or Quality if you want a review."),
    (r"직접 고른 (.+) 강도 (\S+)은\(는\) 권장 강도 (\S+)보다 낮습니다\. 그대로 사용합니다\.",
     "Keeping your {0} setting of {1} even though the recommended effort is {2}."),
    (r"직접 고른 (.+)은\(는\) 이 작업에 권장하는 모델보다 작거나 이전 세대입니다\. 그대로 사용합니다\.",
     "Keeping {0}. A larger or newer model is recommended for this task."),
    (r"직접 고른 (.+)은\(는\) 이 작업에 권장하는 모델보다 작거나 이전 세대입니다\. 그대로 사용하되 강도를 (\S+)\(으\)로 높입니다\.",
     "Keeping {0} and increasing reasoning effort to {1} for this task."),
    (r"최신 버전입니다 \((.+)\)", "Up to date ({0})"),
    (r"공식 업데이트가 끝나지 않았습니다 \(종료 코드 (.+), 현재 (.+)\)", "Update incomplete (exit code {0}, current version {1})."),
    (r"추가 요청은 1~(\d+)자로 입력하세요\.", "Enter a follow-up between 1 and {0} characters long."),
    (r"원문과 추가 요청을 합쳐 (\d+)자까지 가능합니다\.", "Your request and follow-ups can contain up to {0} characters in total."),
    (r"이름은 1~(\d+)자로 입력하세요\.", "Enter a name between 1 and {0} characters long."),
    (r"세션 저장소 오류\((\w+)\)\. 작업을 다시 보내지 않았습니다\.", "Session storage error ({0}). Nexus didn’t resend your request."),
    (r"작업 중… (\d+)초", "Working… {0}s"),
    (r"종료 코드 (-?\d+)", "Exit code {0}"),
    (r"Codex가 현재 작업 중 추가 요청 (\d+)건을 접수했습니다\.", "Codex received your follow-ups · {0}"),
    (r"Claude 입력 대기열에 추가 요청 (\d+)건을 전달했습니다\.", "Follow-ups sent to Claude’s queue · {0}"),
    (r"추가 요청 (\d+)건을 Antigravity의 같은 대화에서 다음 차례에 처리합니다\.", "Follow-ups queued for the next Antigravity turn · {0}"),
    (r"Antigravity가 추가 요청 (\d+)건을 다음 차례에 처리합니다\.", "Follow-ups queued for the next Antigravity turn · {0}"),
    (r"미전달 추가 요청 (\d+)건을 이어갈 작업에 보관했습니다\.", "Unsent follow-ups saved for the next run · {0}"),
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
    if value.startswith("  내용: "):
        return "  Details · " + _line(value.removeprefix("  내용: "))
    client, sep, detail = value.lstrip().partition(" 제외: ")
    if sep and client in ("Codex", "Claude", "Antigravity"):
        return f"  {client} · {_line(detail)}"
    for pattern, template in _PATTERNS:
        match = pattern.fullmatch(value)
        if match:
            return template.format(*(TEXT.get(part, part) for part in match.groups()))
    return value


def notice(value):
    if language() != "en" or not value or value.isascii():
        return value
    return "\n".join(_line(line) for line in value.split("\n"))
