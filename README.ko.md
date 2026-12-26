<div align="center">

<img src="docs/images/prism.svg" width="92" height="92" alt="Nexus" />

<h1 align="center">Nexus</h1>

[English](README.md) · **한국어**

**메인 AI를 직접 고르고, Windows 앱 하나에서 Codex, Claude Code, Antigravity를 함께 사용하세요.**

<a href="https://github.com/do-hyng/Nexus/releases/download/v0.2.7/Nexus-v0.2.7-Setup.msi"><img src="docs/images/windows.ko.svg" height="50" alt="Windows 설치판" /></a> &nbsp; <a href="https://github.com/do-hyng/Nexus/releases/download/v0.2.7/Nexus-v0.2.7-portable-x64.zip"><img src="docs/images/portable.ko.svg" height="50" alt="무설치 ZIP" /></a>

Windows x64 · 영어·한국어 지원 · 코드 서명 없음 · [SHA-256](https://github.com/do-hyng/Nexus/releases/download/v0.2.7/SHA256SUMS.txt)

[![Nexus v0.2.7](docs/images/version.svg)](https://github.com/do-hyng/Nexus/releases/latest) [![Windows CI](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml) [![설치와 사용만 허용](docs/images/usage.svg)](LICENSE.md)

**[처음 시작하기](#처음-시작하기) · [작동 원리](#작동-원리) · [주요 기능](#주요-기능) · [사용 가이드](nexus_desktop/README.ko.md) · [출시 안내](docs/releases/v0.2.7.md)**

</div>

메인 AI에게 원래 앱에서 하던 대로 일을 시키세요. 도구, 설정, 권한 확인 방식이 같습니다. 필요하면 메인 AI가 일부를 다른 서비스에 맡깁니다. 예를 들어 Codex가 작업을 이끌면서 Claude Code에 기능 구현을, Antigravity에 문서 작성을 넘길 수 있습니다. 서비스 하나만 연결해도 됩니다.

![Codex가 메인 AI인 Nexus 대화 화면. 묶인 명령, 바뀐 줄이 보이는 파일, Claude와 Antigravity 도우미 블록, 작업 현황이 보임](docs/images/workspace.ko.png)

*예시 대화와 모의 결과를 사용한 화면입니다. 기본 언어는 영어입니다. **Settings → Display and input → App language**에서 **한국어**를 선택하세요.*

## 처음 시작하기

1. **Nexus를 설치합니다.** Windows 설치판을 실행하거나 무설치 ZIP의 압축을 모두 풀고 `Nexus.exe`를 여세요. 두 버전 모두 Python과 Qt가 포함되어 있습니다.
2. **작업할 폴더를 고릅니다.** 처음 실행하면 AI가 작업할 폴더를 묻습니다. 새로 만든 빈 폴더로 시작하세요.
3. **서비스를 연결합니다.** 아래 공식 클라이언트 중 하나 이상을 별도로 설치하세요. **설정 → 서비스 연결**에서 사용할 서비스를 켜고 공식 로그인 창에서 인증합니다. 하나만 있어도 됩니다.
4. **아래 요청을 보냅니다.** 작업 과정은 대화에 표시됩니다. **작업 현황**을 열면 누가 일하고 있는지와 서비스가 보고한 파일을 볼 수 있습니다.

> 월별 필터가 있는 캘린더 앱을 구현하고 테스트해 줘. 변경 사항을 검토한 뒤 README.md도 작성해 줘.

| 공식 클라이언트 | 명령어 | 로그인 |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/cli/) | `codex` | ChatGPT 계정 |
| [Claude Code](https://code.claude.com/docs/en/setup) | `claude` | Claude 구독 계정 |
| [Antigravity](https://antigravity.google/docs/cli/) | `agy` | Google 계정 |

Nexus는 각 클라이언트의 로그인 상태를 사용합니다. API 키를 입력하는 기능은 없습니다. 작업을 맡은 서비스에 요청 내용과 관련 파일, 메인 AI의 지시문이 전달될 수 있습니다.

## 작동 원리

메시지는 쓴 그대로 메인 AI에 전달됩니다. Codex와 Claude Code는 이미 해 둔 클라이언트 설정으로 실행되며 권한만 Nexus에서 고른 값을 씁니다. 여기에 도우미를 부르는 도구와 결과를 받는 도구가 더해집니다. 첫 답변에서 대화 제목도 정하도록 요청합니다. 역할을 **항상 맡기기**나 **메인 AI가 직접**으로 정하지 않았다면 도우미를 부를지는 메인 AI가 판단합니다.

```mermaid
flowchart TD
    U["내 메시지"] --> M["메인 AI · 기본은 Codex"]
    M -->|직접 처리| O["답변과 변경된 파일"]
    M -->|일부를 맡김| N["Nexus · 역할, 모델, 권한 확인"]
    N --> C["코드 · Claude Code"]
    N --> D["문서 · Antigravity"]
    N --> R["검토 · 읽기 전용"]
    C --> B["짧은 보고"]
    D --> B
    R --> B
    B --> M
```

서로 영향을 주지 않는 일은 동시에 진행합니다. 도우미가 코드를 쓰거나 자료를 찾는 동안 메인 AI도 계속 일하고, 서로 다른 파일을 바꾸는 도우미는 동시에 일합니다. 넓은 조사를 도우미에게 맡기면 그 파일들이 메인 AI의 대화에 쌓이지 않습니다. 작은 일까지 나누면 도우미마다 파일을 읽어 사용량이 늘기 때문에, 그런 일은 메인 AI가 직접 하도록 안내합니다. 짧은 일은 보통 메인 AI가 직접 합니다. 역할을 **자동**으로 두면 메인 AI가 일마다 맡길 AI, 모델의 급, 추론 강도를 정합니다. 검토가 **자동**이면 그 파일을 쓰지 않은 AI가 맡습니다. 직접 고른 값은 그대로 지킵니다.

작업 도중 “**오늘 날짜로 돌아가는 버튼도 넣어 줘**”라고 보내 보세요. Codex와 Claude Code는 진행 중인 작업에 바로 반영할 수 있습니다. **Enter**로 추가 요청을 보냅니다. **중단**을 누르면 작업이 끝나고 이미 바뀐 파일은 남습니다. 같은 대화에서 다음 메시지를 보내면 AI가 하던 일을 기억한 채 이어갑니다.

### 한 대화에서 AI를 바꿔 가며 작업하기

Codex로 시작한 일을 Claude Code에 넘겼다가 다시 돌아와도 같은 대화에서 이어집니다. 입력창 아래에서 메인 AI, 모델, 추론 강도, 권한을 바꾸고 다음 메시지를 보내세요. 작업이 진행 중이면 끝난 뒤 자동으로 넘어가고, **Ctrl+Enter**를 누르면 바로 넘어갑니다. AI마다 자기가 한 부분은 기억하고, 못 본 부분은 Nexus가 알려 줍니다. 요청과 답변, 바뀐 파일, 중단한 작업이 어디까지 됐는지를 전달합니다. 한 서비스의 한도가 찼을 때도 다른 AI로 이어갈 수 있습니다.

AI가 질문하면 ↑ 또는 ↓로 고른 뒤 Enter를 누르거나 직접 답하세요.

### 다른 앱의 대화 목록을 어지럽히지 않습니다

AI마다 대화 기록을 따로 남깁니다. Nexus는 자신이 만든 기록을 Codex, ChatGPT 앱, Claude Code의 대화 목록에 보이지 않게 합니다. Nexus에서 대화를 지우면 AI에 남은 기록도 함께 정리하고, 쓰지 않는 기록은 앱을 시작할 때 정리합니다. AI에서 직접 시작한 대화는 건드리지 않습니다. 자세한 내용은 [사용 가이드](nexus_desktop/README.ko.md#nexus가-만드는-기록)에 있습니다.

## 주요 기능

| 원하는 작업 | 사용 방법 |
| --- | --- |
| 담당 AI 선택 | **설정 → 메인 AI와 도우미**에서 고릅니다. 입력창 아래에서 현재 대화에 쓸 **모델**과 **추론** 강도를 바꿀 수 있습니다. 위쪽 **메인 AI**에 마우스를 올리면 역할 분담이 보입니다. |
| 작업 과정 보기 | 명령과 결과, 읽은 파일, 바뀐 줄, 할 일 목록, 생각 요약이 진행되는 대로 대화에 표시됩니다. 이어지는 작업은 한 줄로 묶이고 눌러서 펼칠 수 있으며, 도우미마다 블록이 따로 있습니다. 표시되는 내용은 서비스가 알려 주는 정보에 따라 다릅니다. |
| 사용할 모델 제한 | **설정 → 메인 AI와 도우미 → 사용할 모델**에서 고릅니다. 자동 선택에도 허용 목록과 모델별 지원 강도가 적용됩니다. |
| 여러 대화 | 작업 중에도 새 대화를 열 수 있습니다. 초록 점은 실행 중, 주황 점은 답변·승인 대기, 파란 점은 미확인 결과입니다. 같은 폴더의 대화는 차례대로, 다른 폴더의 대화는 동시에 실행합니다. 새 대화의 제목은 메인 AI가 정합니다. 대화에 마우스를 올리면 **⋯** 메뉴가 나타납니다. |
| 권한 | **자동**(기본), **직접 승인**, **읽기 전용**, **전체 허용** 네 가지입니다. **설정 → 권한**에서 프로젝트 기본값을, 입력창 아래 **권한**이나 `/permissions`에서 현재 대화의 권한을 바꿉니다. 변경은 다음 메시지부터 적용합니다. 전체 허용은 별도 확인이 필요합니다. |
| 결과물 찾기 | 선택한 폴더에 저장됩니다. 다른 곳에 저장하려면 AI에게 위치를 말하세요. |
| 잔여 한도 확인 | **사용량**에 마우스를 올려 남은 비율과 PC 기준 초기화 시각을 확인합니다. 한도를 제공하지 않는 서비스는 보고된 토큰 수가 있으면 그 값을 표시합니다. |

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
