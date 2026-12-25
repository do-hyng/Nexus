<div align="center">

<img src="docs/images/prism.svg" width="92" height="92" alt="Nexus" />

<h1 align="center">Nexus</h1>

[English](README.md) · **한국어**

**Windows 앱 하나에서 Codex, Claude Code, Antigravity를 함께 사용하세요.**

<a href="https://github.com/do-hyng/Nexus/releases/download/v0.1.1/Nexus-v0.1.1-Setup.msi"><img src="docs/images/windows.ko.svg" height="50" alt="Windows 설치판" /></a> &nbsp; <a href="https://github.com/do-hyng/Nexus/releases/download/v0.1.1/Nexus-v0.1.1-portable-x64.zip"><img src="docs/images/portable.ko.svg" height="50" alt="무설치 ZIP" /></a>

Windows x64 · 영어·한국어 지원 · 코드 서명 없음 · [SHA-256](https://github.com/do-hyng/Nexus/releases/download/v0.1.1/SHA256SUMS.txt)

[![Nexus v0.1.1](docs/images/version.svg)](https://github.com/do-hyng/Nexus/releases/latest) [![Windows CI](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml) [![설치와 사용만 허용](docs/images/usage.svg)](LICENSE.md)

**[처음 시작하기](#처음-시작하기) · [작동 원리](#작동-원리) · [주요 기능](#주요-기능) · [사용 가이드](nexus_desktop/README.ko.md) · [출시 안내](docs/releases/v0.1.1.md)**

</div>

Nexus에서는 한 대화 안에서 여러 AI에게 일을 나눠 맡길 수 있습니다. Claude Code가 기능을 만들고, Codex가 변경 사항을 검토하고, Antigravity가 문서를 작성합니다. 원하는 서비스 하나만 연결해도 됩니다.

![캘린더 앱 요청과 고정 대화, 모델·추론·권한 선택 메뉴가 보이는 Nexus 화면](docs/images/workspace.ko.png)

*예시 대화와 모의 연결을 사용한 화면입니다. 기본 언어는 영어입니다. **Settings → Display and input → App language**에서 **한국어**를 선택하세요.*

## 처음 시작하기

1. **Nexus를 설치합니다.** Windows 설치판을 실행하거나 무설치 ZIP의 압축을 모두 풀고 `Nexus.exe`를 여세요. 두 버전 모두 Python과 Qt가 포함되어 있습니다.
2. **서비스를 연결합니다.** 아래 공식 클라이언트 중 하나 이상을 별도로 설치하세요. **설정 → 서비스 연결**에서 사용할 서비스를 켜고 공식 로그인 창에서 인증합니다.
3. **빈 폴더를 선택합니다.** 아래 요청을 보내고 **작업 현황**에서 단계별 진행 상황과 서비스가 보고한 파일을 확인하세요.

> 월별 필터가 있는 캘린더 앱을 구현하고 테스트해 줘. 변경 사항을 검토한 뒤 README.md도 작성해 줘.

| 공식 클라이언트 | 명령어 | 로그인 |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/cli/) | `codex` | ChatGPT 계정 |
| [Claude Code](https://code.claude.com/docs/en/setup) | `claude` | Claude 구독 계정 |
| [Antigravity](https://antigravity.google/docs/cli/) | `agy` | Google 계정 |

Nexus는 각 클라이언트의 로그인 상태를 사용합니다. API 키를 입력하는 기능은 없습니다. 작업을 맡은 서비스에 요청 내용과 관련 파일, 앞 단계의 결과가 전달될 수 있습니다.

## 작동 원리

Nexus는 PC에서 작업 순서를 정하고 한 단계씩 실행합니다. 간단한 질문은 답변 한 번으로 끝날 수 있습니다. 세 서비스를 모두 연결하면 위 캘린더 예제는 다음과 같이 진행됩니다.

```mermaid
flowchart TD
    N["Nexus · 역할과 모델 선택"] --> W["Claude Code · 구현과 테스트"]
    W --> R["Codex · 읽기 전용 검토"]
    R -->|통과| D["Antigravity · README 작성"]
    R -->|수정 필요| F["Claude Code · 한 차례 수정"]
    F --> V["Codex · 재검토"]
    V -->|통과| D
    R -->|판정 불가| S["중단 후 확인"]
    V -->|미통과 또는 판정 불가| S
    D --> O["Nexus · 결과와 사용량 표시"]
```

작업 도중 **“오늘 날짜로 돌아가는 버튼도 넣어 줘”**라고 보내 보세요. Nexus는 작성자가 입력을 받을 수 있을 때 추가 요청을 전달합니다. 검토 중이었다면 작성자가 수정한 뒤 다시 검토합니다. **중단**을 누르면 현재 작업이 끝나고 이미 바뀐 파일은 남습니다. 같은 대화에 다음 메시지를 보낼 수 있습니다.

## 주요 기능

| 원하는 작업 | 사용 방법 |
| --- | --- |
| 담당 AI 선택 | **역할 배정**에서 단계별 담당을 고릅니다. 입력창 아래에서 대화에 쓸 **모델**과 **추론** 강도를 바꿀 수 있습니다. |
| 사용할 모델 제한 | **설정 → 모델과 추론 강도**에서 허용할 모델을 선택합니다. 자동 선택에도 허용 목록과 모델별 지원 강도가 적용됩니다. |
| 권한 | **설정 → 권한**에서 프로젝트 기본값을 고릅니다. 입력창 아래 **권한**이나 `/permissions`에서 같은 5가지 모드 중 하나를 현재 세션에만 적용할 수 있습니다. 전체 허용은 별도 확인이 필요합니다. |
| 결과물 찾기 | 상단 폴더 메뉴에서 엽니다. 새 작업은 대화별 폴더에서, 기존 프로젝트는 원래 위치에서 작업할 수 있습니다. **요청 옵션**에서 작업 위치와 사본 저장 위치를 고릅니다. |
| 잔여 한도 확인 | **사용량**에서 남은 비율과 PC 기준 초기화 시각을 확인합니다. 한도를 제공하지 않는 서비스는 보고된 토큰 수가 있으면 그 값을 표시합니다. |

![세 서비스의 남은 한도와 초기화 시각 예시](docs/images/usage-panel.ko.png)

*사용량과 초기화 시각은 예시입니다.*

**대화를 지워도 기본적으로 파일은 남습니다.** 함께 정리하려면 목록에서 휴지통으로 옮길 파일을 선택하세요. Nexus가 만든 임시 작업 폴더는 별도로 정리합니다. 앱 업데이트나 제거 후에도 설정과 프로젝트 파일은 유지됩니다.

<details>
<summary>다운로드 파일 확인</summary>

Windows 배포 파일에는 코드 서명이 없습니다. [같은 릴리스](https://github.com/do-hyng/Nexus/releases/latest)에서 설치판 또는 ZIP과 `SHA256SUMS.txt`를 받으세요. 해당 폴더에서 PowerShell을 열고 내려받은 파일의 해시가 목록의 값과 일치하는지 확인하세요.

```powershell
Get-ChildItem -File -Filter 'Nexus-v*' | Get-FileHash -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

</details>

## 더 알아보기

[상세 구조](docs/ARCHITECTURE.md) · [변경 내역](CHANGELOG.md) · [기여 안내](CONTRIBUTING.ko.md) · [배포 절차](docs/RELEASING.md) · [보안](SECURITY.md) · [외부 구성 요소](packaging/notices/Qt-Sources.md)

Nexus는 독립 프로젝트입니다. [이용 약관](LICENSE.md)에 따라 원본 설치와 사용만 허용합니다. 약관에 명시된 예외를 제외하고 수정, 재배포, 판매를 금지합니다.
