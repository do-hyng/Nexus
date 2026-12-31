<div align="center">

<img src="docs/images/prism.svg" width="92" height="92" alt="Nexus" />

<h1 align="center">Nexus</h1>

[English](README.md) · **한국어**

**한 대화에서 Codex, Claude Code, Antigravity를 바꿔 쓰고 일을 나눠 맡기세요.**

<a href="https://github.com/do-hyng/Nexus/releases/download/v0.6.0/Nexus-v0.6.0-Setup.msi"><img src="docs/images/windows.ko.svg" height="50" alt="Windows 설치판" /></a> &nbsp; <a href="https://github.com/do-hyng/Nexus/releases/download/v0.6.0/Nexus-v0.6.0-portable-x64.zip"><img src="docs/images/portable.ko.svg" height="50" alt="무설치 ZIP" /></a>

Windows x64 · 영어·한국어 지원 · 코드 서명 없음 · [SHA-256](https://github.com/do-hyng/Nexus/releases/download/v0.6.0/SHA256SUMS.txt)

[![Nexus v0.6.0](docs/images/version.svg)](https://github.com/do-hyng/Nexus/releases/latest) [![Windows CI](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/do-hyng/Nexus/actions/workflows/ci.yml) [![설치와 사용만 허용](docs/images/usage.svg)](LICENSE.md)

**[주요 기능](#nexus에서-할-수-있는-일) · [처음 시작하기](#처음-시작하기) · [작동 원리](#작동-원리) · [AI 바꿔 쓰기](#ai-바꿔-쓰기) · [사용 가이드](nexus_desktop/README.ko.md) · [출시 안내](docs/releases/v0.6.0.md)**

</div>

Nexus는 PC에 설치한 공식 AI 코딩 도구를 한 창에서 쓰는 Windows 앱입니다. 하나만 연결해도 되고, 여러 서비스를 연결하면 **메인 AI**가 필요할 때 다른 AI에게 일부를 맡기고 결과를 모아 답합니다.

![명령과 파일 변경, 도우미 보고, 입출력 토큰을 보여 주는 Nexus 예시 대화](docs/images/workspace.ko.png)

*예시 대화와 모의 결과를 사용한 화면입니다. 기본 언어는 영어입니다. **Settings → Display and input → App language**에서 **한국어**를 선택하세요.*

## Nexus에서 할 수 있는 일

| 하고 싶은 일 | Nexus에서는 |
| --- | --- |
| [한 번에 여러 AI에게 맡기기](#작동-원리) | 메인 AI가 코드와 문서 작업을 나눠 맡기고 결과를 모아 답합니다. 같은 서비스에서 서로 다른 모델로 일할 수도 있습니다. |
| [다른 AI와 이어서 작업하기](#ai-바꿔-쓰기) | Codex에서 Claude Code로 갔다가 돌아오면 그사이의 대화를 Nexus가 전달합니다. 메인 AI는 이 대화에서 이전에 내린 결정도 찾아볼 수 있습니다. |
| [역할별로 담당 정하기](#역할과-권한) | 역할마다 서비스, 모델, 추론 강도를 직접 고르거나 메인 AI에게 선택을 맡기세요. 조사와 검토는 읽기 전용으로 진행합니다. |
| [도우미와 이어서 작업하기](nexus_desktop/README.ko.md#도우미-세션-이어쓰기) | 기본 설정에서는 메인 AI를 바꿔도 같은 대화를 열어 둔 동안 코드·문서 도우미가 이어서 일할 수 있습니다. 전체 대화를 보관하면 한참 뒤에 담당자를 바꿔도 같은 역할의 이전 작업을 참고할 수 있습니다. |
| [누가 무엇을 했는지 확인하기](#자주-쓰는-기능) | 변경된 줄과 실행한 명령, 메인 AI와 도우미별 시간과 토큰을 확인하세요. 서비스별 남은 한도도 한곳에서 볼 수 있습니다. |

## 처음 시작하기

1. **Nexus를 설치합니다.** Windows 설치판을 실행하거나 무설치 ZIP의 압축을 모두 풀고 `Nexus.exe`를 여세요. Python과 Qt는 포함되어 있습니다.
2. **폴더를 고릅니다.** 새로 만든 빈 폴더로 시작하세요. AI는 그 폴더에서 직접 작업합니다.
3. **서비스를 연결합니다.** 아래 표의 공식 클라이언트를 하나 이상 설치하세요. **설정 → 서비스 연결**에서 켜고 공식 로그인 창에서 로그인합니다.
4. **첫 작업을 시작합니다.** 아래 요청을 보내고 대화에서 진행 과정을 확인하세요.

> 월별 필터가 있는 캘린더 앱을 구현하고 테스트해 줘. 변경 사항을 검토한 뒤 README.md도 작성해 줘.

| 공식 클라이언트 | 명령어 | 로그인 |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/cli/) | `codex` | ChatGPT 계정 |
| [Claude Code](https://code.claude.com/docs/en/setup) | `claude` | Claude 구독 계정 |
| [Antigravity](https://antigravity.google/docs/cli/) | `agy` | Google 계정 |

Nexus는 이 로그인을 그대로 쓰며 API 키는 받지 않습니다. 작업에 참여하는 서비스에는 요청 내용과 관련 파일, 메인 AI의 지시문이 전달될 수 있습니다. 승인을 요청하면 명령이나 수정 내용을 확인하세요. 승인한 변경 사항은 작업 폴더의 파일에 바로 반영됩니다.

<details>
<summary>세 서비스를 모두 켰을 때 초기 설정으로 캘린더를 만드는 예시</summary>

입력창 아래에서 **Nexus**를 고르세요. 설정에서 메인 AI를 **자동**으로 두면 켜져 있는 서비스 중 Codex, Claude Code, Antigravity 순으로 선택합니다. 아래는 메인 AI가 코드와 문서를 각각 맡기는 경우입니다.

```mermaid
flowchart TD
    U["캘린더 구현과 테스트 요청"] --> M["메인 AI · 기본은 Codex"]
    M --> C["코드 · Claude Code"]
    M --> D["문서 · Antigravity"]
    C --> F["메인 AI가 결과 확인"]
    D --> F
```

</details>

## 작동 원리

**Codex, Claude Code, Antigravity 모두 메인 AI가 될 수 있습니다.** 입력창 아래 메뉴에서 작업 방식을 고르세요.

- **Nexus**를 고르면 설정에서 정한 메인 AI와 도우미 역할을 씁니다. 예를 들어 **Nexus · Codex**는 Codex가 메인 AI라는 뜻입니다.
- **Codex, Claude, Antigravity에서 모델을 직접 고르면** 해당 모델로 작업합니다. **항상 맡기기**로 정한 역할도 Nexus 도우미를 부르지 않습니다. 각 CLI의 자체 도구와 하위 에이전트는 계속 쓸 수 있습니다.

어느 쪽을 골라도 대화 기록과 검색, 권한 설정은 유지됩니다. **Nexus**로 돌아오면 저장한 역할을 다시 씁니다.

**같은 서비스에서 모델만 다르게 지정할 수도 있습니다.** 예를 들어 메인과 조사 담당을 모두 Claude Code로 정하고 서로 다른 모델을 선택할 수 있습니다. 같은 모델을 골라도 도우미는 메인과 별도 세션에서 일합니다. 구현은 아래 [파일별 구조](#내부-구조)에서 확인할 수 있습니다.

두 곳에 독립적인 조사를 요청하면 메인 AI가 같은 질문을 서로 다른 서비스나 모델에 맡기고 보고서를 각각 받을 수 있습니다. 같은 조사 담당에게 진행 중인 요청을 그대로 다시 보내면 기존 작업을 함께 사용합니다.

```mermaid
flowchart TD
    U["내 요청"] --> M["선택한 메인 AI<br/>Codex, Claude Code 또는<br/>Antigravity"]
    K["Nexus 대화 기록<br/>사용자 지정 지침과 검색"] -->|놓친 문답| M
    M -->|직접 처리| A["메인의 자체 도구와<br/>하위 에이전트"]
    M -->|Nexus 모드에서 맡기기| N["Nexus가 역할과 권한 확인<br/>코드 · 문서 · 조사 · 검토"]
    N --> S["메인과 같은 서비스<br/>같은 모델 또는 다른 모델"]
    N --> D["다른 서비스<br/>해당 서비스의 모델"]
    S --> H["역할별 도우미<br/>각자 별도 세션에서 작업"]
    D --> H
    K -->|지침과 발췌문| H
    H -->|필요할 때| B["도우미의 자체<br/>하위 에이전트"]
    H --> R["도우미 보고"]
    B --> R
    A --> F["메인 AI가 결과 정리"]
    R --> F
    F --> O["최종 답변과 변경 파일 목록"]
```

아래는 역할별 설정 예시입니다. A와 B는 같은 서비스에서 선택할 수 있는 서로 다른 모델을 뜻합니다. 실제 선택지는 연결된 서비스와 계정에 따라 달라집니다.

| 메인 AI | 코드 작성 | 문서 작성 | 조사 | 검토 |
| --- | --- | --- | --- | --- |
| **Codex A** | Claude Code | Antigravity | Codex B | 자동 |
| **Claude Code A** | Codex | Antigravity | Claude Code B | 자동 |
| **Antigravity A** | Claude Code | Codex | Antigravity A | 자동 |

- **동시에 작업할 수 있습니다.** 도우미들이 서로 다른 파일을 고치는 동안 메인 AI는 테스트를 진행할 수 있습니다. 수정할 파일이 겹치거나 파일을 미리 지정하지 않은 경우에는 도우미들이 차례대로 작업합니다. 검토는 대상 파일의 수정이 끝나면 시작합니다.
- **결과를 확인합니다.** 대화에서 도우미를 펼치면 사용한 모델과 작업 과정이 보입니다. 완료 표시는 도우미가 일을 마치고 보고했다는 뜻입니다. 결과가 맞는지는 메인 AI가 확인해야 합니다.
- **각 AI의 자체 하위 에이전트도 쓸 수 있습니다.** 메인 AI와 도우미 모두 자신의 권한 안에서 하위 에이전트와 일을 나눌 수 있습니다. Nexus 도우미에게 일을 맡길 수 있는 쪽은 메인 AI뿐입니다.

<details>
<summary>공식 클라이언트와 Nexus는 어떻게 연결되나요?</summary>

Nexus는 선택한 서비스의 공식 클라이언트를 PC에서 실행합니다. 메인 AI에는 Codex의 `app-server`, Claude Code의 `stream-json`, Antigravity의 `ACP`를 사용합니다. 서비스마다 로그인과 세션은 각 클라이언트가 관리합니다.

메인 AI가 `delegate`로 역할과 작업 내용을 보내면 Nexus가 모델과 권한을 확인하고 도우미를 별도 세션에서 실행합니다. 결과를 바로 받거나, 다른 일을 하다가 `collect`로 보고를 받을 수 있습니다. 메인 AI는 `recall`로 이 대화의 이전 내용을 찾아볼 수 있습니다.

</details>

## AI 바꿔 쓰기

**Nexus 대화는 하나여도 각 서비스는 자체 세션을 유지합니다.** 각 공식 클라이언트가 한 번에 읽을 수 있는 분량과 자동 요약을 관리합니다. 모델, 추론 강도, 권한이나 도우미 설정을 바꿔도 Nexus는 각 세션이 어디까지 참여했는지 기록합니다. 다른 AI로 바꾸면 놓친 문답을 전달하고, 돌아오면 원래 세션을 이어갑니다. 작업 과정에서 가려진 비밀번호나 토큰도 기록에 남아 있으면 다음 메인 AI에게 전달될 수 있습니다.

서비스에 다른 계정으로 로그인하면 그 계정으로 대화를 이어갑니다. 이전 대화 내용도 새 계정에 전달될 수 있습니다. Nexus는 해당 서비스의 이전 한도 정보를 지우고 새 계정의 한도를 조회합니다. 클라이언트가 해당 대화 기록이 없다고 확인하면 Nexus에 남은 내용을 새 세션에 전달합니다.

이번에는 **Antigravity를 메인 AI로** 골라 캘린더를 설계해 보세요. 다음 두 요청은 Claude Code와 Codex에 차례로 보냅니다. Antigravity로 돌아오면 그사이의 검토 결과를 바탕으로 오류를 수정할 수 있습니다.

```mermaid
flowchart TD
    C["1 · Antigravity<br/>캘린더 설계"] -->|설계 문답| L["2 · Claude Code<br/>월별 필터 구현"]
    L -->|설계와 구현 문답| G["3 · Codex<br/>날짜 오류 발견"]
    G --> H["Nexus · 2~3번 문답 정리"]
    C -->|기존 세션 재개| M["4 · Antigravity<br/>날짜 오류 수정"]
    H -->|변경 사항과 검토 결과| M
    M -->|필요하면 검색| R["이 대화에 저장된 문답"]
    R -->|관련 원문| M
```

직접 해 보려면 메인 AI에게 “주말은 파란색으로 표시하자.”라고 보내세요. 답이 오면 입력창 아래에서 다른 서비스의 모델을 고르고 “주말에 쓰기로 한 색이 뭐였지? 달력에 반영됐는지도 확인해 줘.”라고 요청하세요.

<details>
<summary>어떤 기록을 저장하고, 얼마나 전달하며, 언제 새 세션을 여나요?</summary>

- **대화 기록** — Nexus는 이 PC의 Windows 사용자 계정으로 대화 내용을 암호화해 저장합니다. **설정 → 작업 폴더와 대화 → 앱에서 전체 대화 보관**을 끄면 이전 문답은 최근 최대 4회의 복구용 요약만 사용할 수 있습니다. 이미 저장한 기록은 남습니다.
- **인계 분량** — 놓친 문답은 약 49,500자까지 그대로 전달합니다. 더 길면 그 3분의 1 정도로 요약합니다. 최근 대화에 더 많은 분량을 쓰고 오래된 요청은 목록으로 남깁니다. 나머지는 메인 AI가 기록에서 찾아볼 수 있습니다. 검색한 내용도 토큰을 씁니다.
- **도우미** — 맡은 일과 사용자 지정 지침, 최근 최대 두 차례의 문답, 현재 요청, 완료된 보고에서 발췌한 내용을 받습니다. 전체 대화를 보관하면 새 코드·문서 도우미는 이전 요청과 같은 역할의 보고 일부, 변경된 파일 경로도 받을 수 있습니다. 메인 AI는 특정 차례의 사용자 메시지를 골라 함께 보낼 수도 있습니다. 검색은 메인 AI만 이 대화 안에서 할 수 있습니다.
- **각 CLI의 하위 에이전트** — 전체 대화를 보관하면 CLI가 알려 준 완료 건수와 완료 여부를 확인하지 못한 건수, 변경이 확인된 파일 경로를 전달할 수 있습니다. 하위 에이전트의 세션과 비공개 추론은 공유하지 않습니다.
- **메인 세션** — 일반적으로 서비스마다 대화 하나에 메인 세션 하나를 유지합니다. Codex는 세션을 시작할 때 도우미 도구가 정해지므로, 도우미 역할을 새로 켜면 내용을 전달하고 새 Codex 세션을 열 수 있습니다. 이때 화면에 안내합니다.

[사용 가이드](nexus_desktop/README.ko.md#대화에서-ai-바꿔-쓰기)와 [세부 구조](docs/ARCHITECTURE.md#한국어)도 참고하세요.

</details>

## 역할과 권한

**설정 → 메인 AI와 도우미**에서 Nexus 모드의 **코드 작성**, **문서 작성**, **조사**, **검토** 담당을 정하세요. 역할마다 서비스를 고른 뒤 지원하는 모델과 추론 강도를 지정하세요. 모델이나 강도를 **자동**으로 두면 메인 AI가 허용된 범위에서 선택할 수 있습니다. 작업 중에 바꾼 역할 설정은 다음 요청부터 적용합니다.

- **서비스 직접 지정** — 메인과 같은 서비스도 고를 수 있습니다. 메인 AI를 나중에 바꿔도 역할별로 지정한 서비스는 유지됩니다.
- **서비스 자동 선택** — 코드, 문서, 조사는 메인과 다른 서비스 중에서 고릅니다. 검토는 해당 파일을 수정하지 않은 서비스를 우선하고, 조건에 따라 메인과 같은 서비스가 별도 세션에서 맡을 수 있습니다.

| 역할 설정 | 동작 |
| --- | --- |
| **필요할 때만** (기본) | 메인 AI가 맡길지 판단합니다. 작은 일은 직접 처리할 수 있습니다. |
| **항상 맡기기** | 작은 일도 맡기고 지정한 AI를 쓸 수 없으면 먼저 물어보도록 안내합니다. 실제 호출은 메인 AI가 합니다. |
| **메인 AI가 직접** | 이 역할에는 Nexus 도우미를 쓰지 않습니다. |

도우미는 메인 AI보다 넓은 권한을 가질 수 없습니다. **조사와 검토는 항상 읽기 전용입니다.** 읽기 전용 대화에서는 두 역할만 맡길 수 있습니다.

<details>
<summary>동시에 몇 명이 일할 수 있고, 어떤 권한을 쓰나요?</summary>

Nexus 도우미는 Codex 1개, Claude Code 1개, Antigravity 2개까지 동시에 실행할 수 있습니다. 한 요청에서 검토 최대 한 번을 포함해 도우미에게 총 여섯 번까지 일을 맡길 수 있습니다. **동시에 작업**을 끄면 한 번에 하나씩 실행합니다.

| 권한 | 허용 범위 |
| --- | --- |
| **자동** (기본) | 각 클라이언트가 언제 물어볼지 판단합니다. 파일 삭제도 묻지 않고 진행할 수 있습니다. |
| **직접 승인** | 공식 클라이언트가 확인을 요청하는 작업을 직접 승인하거나 거부합니다. |
| **읽기 전용** | 파일을 읽고 답하거나 계획을 세웁니다. 파일은 수정하지 않습니다. |
| **전체 허용** | 별도 확인을 거쳐 켜면 작업 폴더 밖에서도 추가 승인 없이 명령을 실행하고 파일을 바꿀 수 있습니다. |

서비스별 승인 방식은 [권한 안내](nexus_desktop/README.ko.md#권한)에서 확인하세요.

</details>

## 자주 쓰는 기능

| 하고 싶은 일 | 방법 |
| --- | --- |
| 한도에 도달했을 때 | 입력창 아래에서 다른 서비스의 모델을 고른 뒤 남은 작업을 요청하세요. Nexus가 중단 상태와 그때까지의 진행 내용을 정리해 전달합니다. |
| 작업 중 모델 변경 | 입력창 아래에서 AI, 모델, 추론 강도나 권한을 바꿉니다. 현재 작업은 기존 설정을 유지하고, 설정을 바꾼 뒤 보낸 메시지는 다음 차례를 기다립니다. |
| 추가 지시 | 설정을 그대로 두고 **Enter**를 누릅니다. Codex와 Claude Code는 작업 도중에, Antigravity는 현재 응답이 끝난 뒤에 처리할 수 있습니다. 그 전에 중단하면 전달하지 못한 추가 요청은 다음 메시지와 함께 보냅니다. |
| 질문에 답하기 | 메시지 입력창 위에서 쓰던 글을 그대로 둔 채 질문에 답할 수 있습니다. 숫자로 답을 시작하려면 **↓** 키로 답변 칸까지 내려가거나 답변 칸을 클릭하세요. |
| 명령어 쓰기 | `/`를 입력하면 `/permissions`, `/compact`, `/tokens`, `/model` 중 하나를 고를 수 있습니다. 다른 슬래시 명령은 차단됩니다. 검토를 원하면 “코드를 검토해 줘”처럼 요청하세요. |
| 모델 선택 | `/model`을 입력하고 **Enter**를 누르세요. **Nexus**를 고르면 설정한 메인 AI와 도우미를 쓰는 모드로 바로 전환합니다. **Codex**, **Claude**, **Antigravity**를 고르면 직접 사용할 모델 목록이 열립니다. |
| 실시간 토큰 표시 | 작업 중에도 `/tokens`만 입력하면 표시가 켜지거나 꺼지고 대화에 새 상태가 표시됩니다. 모든 대화에 적용되고 앱을 다시 열어도 유지됩니다. 작업 시간과 완료 후 토큰 수는 계속 보입니다. |
| 중단 후 이어가기 | **중단**을 누르면 도우미도 함께 멈추고 바뀐 파일은 남습니다. **Esc**도 작업을 멈추지만, 권한 요청이 열려 있으면 그 요청만 거부합니다. |
| [중단된 단계 다시 시도](nexus_desktop/README.ko.md#중단된-대화-복구) | 변경된 파일을 확인한 뒤 입력창 위 **중단된 단계 다시 시도**를 선택합니다. 원래 작업 방식과 메인 모델, 추론 강도를 유지합니다. 권한은 현재 설정을 따르고 Nexus 모드에서는 현재 도우미 설정을 씁니다. 저장이 실패해도 AI를 다시 실행하지 않고 저장만 재시도합니다. |
| 모든 대화에 적용할 지침 쓰기 | **설정 → 메인 AI와 도우미 → 사용자 지정 지침**에 적으세요. 모든 메인 AI와 도우미가 따르며, 바꾸면 이미 열린 대화에도 적용됩니다. |
| 긴 대화 줄이기 | `/compact`만 보내면 선택한 AI가 자기 대화를 요약합니다. 중단된 작업은 다시 시도할 수 있습니다. [명령 뒤에 쓴 글은 AI마다 다르게 처리합니다](nexus_desktop/README.ko.md#긴-대화-줄이기). |
| 여러 대화 실행 | 다른 폴더의 대화는 동시에 실행합니다. 같은 폴더의 파일을 바꾸는 대화는 차례대로 실행합니다. |
| 사용량 확인 | 작업 시간 옆에는 토큰 수가 하나씩 표시됩니다. 메시지를 보낼 때는 ↑ ≈1부터, 출력이 도착하면 ↓ ≈1부터 올라갑니다. 추정치는 CLI가 보고한 값으로 바뀌고, 완료되면 입력과 출력이 함께 표시됩니다. **사용량**에 마우스를 올리면 남은 한도와 초기화 시각, 최근 요청의 역할별 내역을 볼 수 있습니다. |

![세 서비스의 남은 한도와 초기화 시각 예시](docs/images/usage-panel.ko.png)

*사용량과 초기화 시각은 예시입니다.*

**대화를 지워도** 휴지통으로 옮길 파일을 직접 고르지 않으면 파일은 남습니다. Nexus를 업데이트하거나 제거해도 설정과 프로젝트 파일은 유지됩니다. Nexus에서 시작한 대화는 Codex, ChatGPT 앱, Claude Code의 대화 목록에서 숨깁니다. 숨기기를 지원하지 않는 이전 Codex에서는 보일 수 있습니다.

단축키, 권한, 문제 해결 등 나머지 내용은 [사용 가이드](nexus_desktop/README.ko.md)에 있습니다.

<details>
<summary>다운로드 파일 확인</summary>

Windows 배포 파일에는 코드 서명이 없습니다. [같은 릴리스](https://github.com/do-hyng/Nexus/releases/latest)에서 설치판 또는 ZIP과 `SHA256SUMS.txt`를 받으세요. 해당 폴더에서 PowerShell을 열고 내려받은 파일의 해시가 목록의 값과 일치하는지 확인하세요.

```powershell
Get-ChildItem -File -Filter 'Nexus-v*' | Get-FileHash -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

</details>

## 내부 구조

Windows 앱에는 [화면과 대화 관리 코드](nexus_desktop/)와 [로컬 실행 엔진](nexus_terminal/)이 함께 들어 있습니다. 아래는 요청 하나가 처리되는 동안 주요 파일이 어떤 정보를 주고받는지 보여 줍니다. 세 클라이언트 중 실제로 실행하는 것은 해당 요청과 역할에 선택된 서비스뿐입니다.

```mermaid
flowchart TD
    subgraph UI["Windows 앱"]
        W["대화창과 설정<br/>window.py · settings.py"] --> E["대화와 작업 관리<br/>engine.py · app.py"]
    end
    subgraph History[" "]
        J["기록 저장과 전송 대기<br/>sessions.py · outbox.py"] --> H["인계 요약과 기록 검색<br/>handover.py · room.py"]
    end
    subgraph Team[" "]
        T["역할과 모델 선택<br/>team.py"] --> D["위임과 보고 수집<br/>lead.py · crew.py"]
    end
    E <-->|저장과 복구| J
    E -->|역할 설정| T
    H -->|필요한 문답| X
    D -->|선택한 서비스| X
    subgraph Clients[" "]
        X["CLI 실행과 승인 처리<br/>workers.py · approvals.py"]
        X --> C["Codex · app-server<br/>codex_rpc.py"]
        X --> L["Claude Code · stream-json<br/>workers.py · lead.py"]
        X --> A["Antigravity · ACP<br/>agy_acp.py · bridge.py"]
    end
    subgraph Output[" "]
        F["응답과 작업 기록<br/>providers.py · steps.py"]
        F --> P["진행 표시와 파일 추적<br/>timeline.py · outputs.py"]
        F --> V["토큰과 시간<br/>engine.py · details.py"]
    end
    C --> F
    L --> F
    A --> F
    style UI fill:#6288c9,fill-opacity:0.08,stroke:#7b95c0
    style History fill:#529a84,fill-opacity:0.1,stroke:#58917f
    style Team fill:#bd7c48,fill-opacity:0.09,stroke:#b68b63
    style Clients fill:#6288c9,fill-opacity:0.08,stroke:#7b95c0
    style Output fill:#529a84,fill-opacity:0.1,stroke:#58917f
```

- **기록과 실행** — [대화 엔진](nexus_desktop/engine.py)이 대화마다 공식 세션과의 연결을 관리합니다. [전송 대기 목록](nexus_terminal/outbox.py)은 아직 전달되지 않은 지시와 보고를 보관합니다.
- **도우미와 권한** — [역할 설정](nexus_terminal/team.py)으로 담당을 정하고 [작업 관리 코드](nexus_terminal/crew.py)가 동시에 실행할 수 있는 일을 구분합니다. 권한 확인이 필요하면 대화창에서 처리합니다.
- **파일과 결과** — 공식 클라이언트가 권한 범위 안에서 프로젝트 파일을 직접 읽고 수정합니다. Nexus는 클라이언트가 알려 준 진행 상황과 변경 내역을 표시하고, 도우미의 보고를 메인 AI에게 돌려줍니다.

그림의 연결 방식은 메인 AI 기준입니다. 일부 Antigravity 도우미는 `stream-json`을 사용합니다. [상세 구조와 권한 처리](docs/ARCHITECTURE.md#한국어)에서 서비스별 차이를 확인하세요.

## 더 알아보기

[상세 구조](docs/ARCHITECTURE.md#한국어) · [변경 내역](CHANGELOG.md) · [기여 안내](CONTRIBUTING.ko.md) · [배포 절차](docs/RELEASING.md) · [보안](SECURITY.md) · [외부 구성 요소](packaging/notices/Qt-Sources.md)

Nexus는 독립 프로젝트입니다. [이용 약관](LICENSE.md)에 따라 원본 설치와 사용만 허용합니다. 약관에 명시된 예외를 제외하고 수정, 재배포, 판매를 금지합니다.
