<div align="center">

<img src="docs/images/prism.svg" width="92" height="92" alt="Nexus" />

<h1 align="center">Nexus</h1>

[English](README.md) · **한국어**

**AI 하나에게 시키면 Codex, Claude Code, Antigravity가 일을 나눠 합니다.**

<a href="https://github.com/do-hyng/Nexus/releases/download/v0.4.0/Nexus-v0.4.0-Setup.msi"><img src="docs/images/windows.ko.svg" height="50" alt="Windows 설치판" /></a> &nbsp; <a href="https://github.com/do-hyng/Nexus/releases/download/v0.4.0/Nexus-v0.4.0-portable-x64.zip"><img src="docs/images/portable.ko.svg" height="50" alt="무설치 ZIP" /></a>

Windows x64 · 영어·한국어 지원 · 코드 서명 없음 · [SHA-256](https://github.com/do-hyng/Nexus/releases/download/v0.4.0/SHA256SUMS.txt)

[![Nexus v0.4.0](docs/images/version.svg)](https://github.com/do-hyng/Nexus/releases/latest) [![Windows CI](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml) [![설치와 사용만 허용](docs/images/usage.svg)](LICENSE.md)

**[처음 시작하기](#처음-시작하기) · [작동 원리](#작동-원리) · [자주 쓰는 기능](#자주-쓰는-기능) · [사용 가이드](nexus_desktop/README.ko.md) · [출시 안내](docs/releases/v0.4.0.md)**

</div>

Nexus는 AI 코딩 도구 세 가지를 한 대화에서 쓰는 Windows 앱입니다. 그중 하나를 **메인 AI**로 고르고 평소처럼 일을 시키세요. 필요하면 메인 AI가 일부를 다른 AI에게 맡기고, 결과를 모아 답을 하나로 정리합니다. 서비스 하나만 연결해도 쓸 수 있습니다.

![Codex가 메인 AI인 Nexus 대화 화면. 묶인 명령, 바뀐 줄이 보이는 파일, Claude와 Antigravity 도우미 블록, 작업 현황이 보임](docs/images/workspace.ko.png)

*예시 대화와 모의 결과를 사용한 화면입니다. 기본 언어는 영어입니다. **Settings → Display and input → App language**에서 **한국어**를 선택하세요.*

## 처음 시작하기

1. **Nexus를 설치합니다.** Windows 설치판을 실행하거나 무설치 ZIP의 압축을 모두 풀고 `Nexus.exe`를 여세요. Python과 Qt는 포함되어 있습니다.
2. **폴더를 고릅니다.** AI가 작업할 곳입니다. 새로 만든 빈 폴더로 시작하세요.
3. **서비스를 연결합니다.** 아래 표의 공식 클라이언트를 하나 이상 설치하세요. **설정 → 서비스 연결**에서 켜고 공식 로그인 창에서 로그인합니다.
4. **일을 시킵니다.** 예를 들면 이렇게 보내세요.

> 월별 필터가 있는 캘린더 앱을 구현하고 테스트해 줘. 변경 사항을 검토한 뒤 README.md도 작성해 줘.

| 공식 클라이언트 | 명령어 | 로그인 |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/cli/) | `codex` | ChatGPT 계정 |
| [Claude Code](https://code.claude.com/docs/en/setup) | `claude` | Claude 구독 계정 |
| [Antigravity](https://antigravity.google/docs/cli/) | `agy` | Google 계정 |

Nexus는 이 로그인을 그대로 쓰며 API 키는 받지 않습니다. 작업에 참여하는 서비스에는 요청 내용과 관련 파일, 메인 AI의 지시문이 전달될 수 있습니다.

## 작동 원리

```mermaid
flowchart TD
    U["내 메시지"] --> M["메인 AI · 기본은 Codex"]
    M <-->|작게 나눈 일| S["자체 하위 에이전트"]
    M -->|역할에 맞는 일| N["Nexus · 역할, 모델, 권한 확인"]
    N --> C["코드 · Claude Code"]
    N --> D["문서 · Antigravity"]
    N --> R["조사와 검토 · 읽기 전용"]
    C --> B["보고"]
    D --> B
    R --> B
    B --> M
    M --> O["하나로 정리한 답과 바뀐 파일"]
```

1. **메인 AI에게 말합니다.** 메시지는 쓴 그대로 전달되고, 메인 AI는 공식 클라이언트와 그 도구로 일합니다.
2. **무엇을 맡길지 메인 AI가 정합니다.** AI가 늘어날 때마다 파일을 다시 읽어야 하므로 작은 일은 메인 AI가 직접 합니다.
3. **Nexus가 도우미를 실행합니다.** 도우미마다 클라이언트를 따로 실행하고 메인 AI가 맡긴 작업의 지시문을 전달합니다. 서로 다른 파일을 바꾸는 도우미는 동시에 일하고, 그동안 메인 AI도 계속 일할 수 있습니다.
4. **결과가 메인 AI에게 돌아옵니다.** 메인 AI가 결과를 모아 답합니다. 누가 무엇을 했는지는 대화에 표시됩니다.

### 도우미와 하위 에이전트

작업을 돕는 방식은 두 가지입니다.

| | Nexus 도우미 | AI의 자체 하위 에이전트 |
| --- | --- | --- |
| 무엇인가 | Nexus가 코드, 문서, 조사, 검토 역할로 실행하는 AI | Codex, Claude Code, Antigravity가 스스로 실행하는 보조 AI |
| 맡는 일 | 정해 둔 역할에 맞는 일. 주로 다른 서비스가 맡습니다. | 그 밖에 AI가 나눠서 하려는 일 |
| 누가 정하나 | 내 역할 설정과 메인 AI | 하위 에이전트를 실행한 AI |
| 또 맡길 수 있나 | 자체 하위 에이전트는 쓰지만 다른 도우미는 부르지 못합니다. | 클라이언트에 따라 다르며, Nexus 도우미는 부르지 못합니다. |
| 권한 | 메인 AI보다 넓을 수 없고, 조사와 검토는 읽기 전용입니다. | 실행한 AI와 같습니다. |

예를 들어 Codex가 전체를 이끌고, Claude Code가 도우미로 기능을 만들면서 그 일을 다시 자체 하위 에이전트와 나눌 수 있습니다.

**설정 → 메인 AI와 도우미**에서 역할마다 고릅니다.

- **필요할 때만**(기본): 맡길지 메인 AI가 판단합니다.
- **항상 맡기기**: 작은 일도 그 역할의 AI에게 맡깁니다. 그 AI를 쓸 수 없으면 메인 AI가 먼저 묻도록 합니다.
- **메인 AI가 직접**: 그 역할에는 Nexus 도우미를 쓰지 않습니다.

직접 고른 서비스와 모델은 그대로 지킵니다. **자동**이면 메인 AI가 서비스, 모델의 급, 추론 강도를 정하고, 검토는 그 파일을 쓰지 않은 AI가 맡습니다.

### 대화 도중에 메인 AI 바꾸기

입력창 아래에서 다른 AI, 모델, 추론 강도를 고르고 다음 메시지를 보내세요. 새 AI가 못 본 요청과 답변, 바뀐 파일, 중단한 작업이 어디까지 됐는지를 Nexus가 알려 줍니다. 한 서비스의 한도가 찼을 때도 이어서 작업할 수 있습니다.

### 이 대화에서만 내용 공유하기

**공용 대화**는 기본으로 꺼져 있습니다. 작업이 끝나면 입력창 아래 **공용 대화**를 눌러 스위치를 켜고 **저장**하세요. “한 주는 월요일부터 시작해 줘.” 같은 지침을 고정할 수도 있습니다.

선택한 메인 AI만 이 대화에 남아 있는 기록을 검색할 수 있습니다. 도우미는 일을 맡을 때 고정 지침과 짧은 발췌문을 받습니다. 전체 기록을 끄면 이전 대화는 최근 요약만 공유합니다. 서비스를 바꿀 때 전달되는 내용은 [공용 대화 안내](nexus_desktop/README.ko.md#공용-대화)를 참고하세요.

## 자주 쓰는 기능

| 하고 싶은 일 | 방법 |
| --- | --- |
| 작업 중에 지시 추가 | 입력하고 **Enter**를 누릅니다. Codex와 Claude Code는 작업 도중에, Antigravity는 작업이 끝난 직후에 받습니다. |
| 중단 | **Esc**나 네모 모양 **중단** 버튼을 누릅니다. 바뀐 파일은 남고 같은 대화에서 이어갈 수 있습니다. |
| 여러 대화 실행 | 다른 폴더의 대화는 동시에 실행합니다. 같은 폴더의 파일을 바꾸는 대화는 차례대로 실행합니다. |
| 권한 설정 | **자동**(기본), **직접 승인**, **읽기 전용**, **전체 허용** 중에서 대화나 프로젝트마다 고릅니다. 전체 허용은 따로 확인을 거칩니다. |
| 결과물 찾기 | 처음에 고른 폴더에 있습니다. |
| 남은 한도 확인 | 오른쪽 위 **사용량**에 마우스를 올립니다. |

![세 서비스의 남은 한도와 초기화 시각 예시](docs/images/usage-panel.ko.png)

*사용량과 초기화 시각은 예시입니다.*

**내 파일은 그대로 남습니다.** 대화를 지워도 휴지통으로 옮길 파일을 직접 고르지 않으면 파일은 남습니다. Nexus를 업데이트하거나 제거해도 설정과 프로젝트 파일은 유지됩니다. Nexus가 만든 기록은 Codex, ChatGPT 앱, Claude Code의 대화 목록에 보이지 않게 합니다.

단축키, 권한, 문제 해결 등 나머지 내용은 [사용 가이드](nexus_desktop/README.ko.md)에 있습니다.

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
