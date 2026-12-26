# Architecture

English · [한국어](#한국어) · [How it works](../README.md#how-it-works)

## One main AI

The Windows app runs one main AI per chat. It receives the user's message unchanged and works through its official client. Nexus adds three things: the subscription sign-in check, the saved link to the client's conversation and, for Codex and Claude Code, two tools: `delegate` calls a helper and `collect` reads the reports.

The **local Nexus engine** in `nexus_terminal` runs the clients and keeps the history. It ships inside the Windows package and has no command-line interface of its own.

```mermaid
flowchart TD
    UI["App · Qt"] --> E["Chat engine"]
    E <--> J[("Encrypted journal")]
    E --> M{"Main AI"}
    M --> C["Codex · app-server"]
    M --> L["Claude Code · stream-json"]
    M --> G["Antigravity · ACP"]
    C -->|helper tool| N["Check role, model and access"]
    L -->|helper tool| N
    N --> H["Helpers, each in its own client session"]
    H -->|short report| N
    N -->|tool result| M
```

## A turn

1. **Choose.** A service or model picked below the message box wins. Next come the saved main AI and finally Auto, which uses a standard model at medium effort. The model allowlist applies to every path. Model and status lookups run on a separate pool so Qt stays responsive.
2. **Take the folder.** A writing chat locks its folder. Another writing chat in the same folder waits and can be cancelled before it starts. Read-only chats skip the lock.
3. **Send.** The original message and attachment paths go to the client. Codex and Claude Code continue their native conversation when the model or permission changes. If the user switches services, the new main AI gets the turns it missed, built from the stored chat by `nexus_desktop/handover.py`: requests, answers, changed files and helper results. For a turn that was stopped or failed, it adds the last progress updates and the to-do list. The size is bounded, newest turns first. Without stored chats, the last four turns are available.
4. **Hand over.** The main AI calls the helper tool with up to four parts, each with a role, files and instructions. Saved role settings decide the service, model and effort. For anything on Auto, the main AI can name a service, a model size (small, standard or top) and an effort. Nexus maps the size to a model of that service and has a default for whatever is left out. The tool lists sizes instead of model names, so it stays short and the same when a client gets new models. Each helper runs in its own thread and client process. The tool call is answered when the report is ready, or at once for a background hand-off that `collect` reads later. Meanwhile the main AI's connection stays open, so follow-ups, approvals and further calls get through. Time spent waiting for a helper doesn't count against the main AI's timeout. Antigravity has no such tools and works alone.
5. **Finish.** The journal stores the answer, reported files and token usage. Nothing is reviewed, copied or repeated automatically.

The main AI names a new chat. A standing instruction asks for one `<title>` line at the start of its first message, and Nexus takes the line out before anything is shown or stored. Antigravity accepts no standing instructions, so its first message carries that note. No extra request is sent. A name the user typed stays in front of the automatic one.

Follow-ups reach Codex and Claude Code during the turn and Antigravity after it. If the user picked another model, effort or permission during the turn, the message is held in the window instead and starts the next turn once the running one has ended. Another AI gets the recap with it. Ctrl+Enter ends it early. Esc returns the message to the input. So does a failed session record, because the next turn would then start another chat. A follow-up that the client had not received when the user stopped the turn is part of the recap of that turn. While it waits, Nexus refreshes that service's model list, which uses no tokens. Nothing reads files ahead, because the running AI may still change them. Native questions go to the chat, and the answer returns to the request that asked. They are separate from tool approvals. Codex can also ask inside a message and keep working. Nexus shows the same question card and sends the answer as the next input of that turn, or as a new turn if it has ended. A helper that asks this way is told to decide for itself.

Fixed text for an AI, such as instructions, recaps and tool results, is written in English and never shown. The window has its own text in English and Korean. Text saved by earlier versions is still recognized. The words of the user and the AIs are never translated, and each instruction that starts or resumes work tells the AI which language to answer in.

Stop cancels the current chat's work. The next message continues the conversation and doesn't replay the interrupted command. If Codex reports an archived session before a turn begins, Nexus leaves it archived and starts a new one with a recap. An error after the turn starts never triggers that fallback.

## Showing the work

`nexus_terminal.steps` turns what each client already reports into one kind of record: a read, search, edit, command, web lookup, thought summary, to-do list or other tool. It asks the clients for nothing extra except Claude Code's partial messages, which carry the answer as it is written and use no additional tokens. `nexus_desktop.timeline` draws the records.

- **One layout for three clients.** Everything between two file changes shares a line. A running command adds the last three lines of its output, and only an edit shows its content without being opened. The clients differ in what they group, so this is Nexus's own rule. A search that ends with exit code 1 found nothing, as in Codex's published source. A failed command is red on its own line, and folded lines don't count failures. An edit without a result from the client is never counted as a change.
- **Helpers.** A helper is one block at the place where it started. The journal keeps its steps under its id and one record of how it ended.
- **Privacy.** The text of a file that was read is never shown or stored, only its line count. Everything else passes the same filter as other output, and the word being written is held back until it is complete, so half a key can't slip through.
- **Limits.** The screen keeps 12,000 characters of output and 400 changed lines per step. The encrypted journal keeps 2,000 characters, 80 lines and 200 steps per request. A stored record with an unknown shape is skipped.
- **Separate from the result.** Steps never reach a model, a recap or a helper's report.

## Lookups by Antigravity

A research helper runs without command access, and so does a reviewer. Antigravity lists and searches folders through commands, so its prompt carries up to 400 relative paths instead. Secret files, links and bulky folders are left out. The main AI is told to name the likely files.

## Helpers side by side

`crew.Crew` lives for one turn of the main AI and holds the rules in one place.

- **Limits.** Two Antigravity helpers, one Claude and one Codex. Helpers that change files run together only if each named its files and none overlap. Otherwise the earlier part goes first. A review waits for writing helpers whose files overlap with its own. A queued helper tells the main AI why it waits.
- **Files.** A background helper that changes files must name them, otherwise the main AI waits for it. Claude Code asks Nexus before each edit through a `PreToolUse` hook, and an edit to a file held by a helper is refused. Codex has no such hook. Nexus compares the changes both report and names files changed by both. Changes made through a shell command may be missed by both checks.
- **Cost.** A turn can start six helpers and one review; further calls are refused. No review, test run or document step is added automatically. One call starts every independent part and returns all reports, so parallel work adds one step to the main AI instead of one per helper. Open work with the same role, instructions and files is joined, not repeated. Helpers of the same service continue their conversation within the turn.
- **Outdated readings.** A report names files that someone else changed while the helper was reading or changing them.
- **Changed roles.** Codex reads standing instructions only when a conversation starts. If the roles set to Always change later, Nexus adds one developer message to the open conversation before the next turn. Claude Code gets the current ones each time it starts.
- **Reviewers.** Nexus remembers which service changed which file in a chat, also after reopening it. A review on Auto skips those services, including writers that are still open or part of the same call. The main AI’s service may review in a new session if it wrote none of the files. Without a record, the main AI counts as the author. If everyone took part, the helper with the fewest files reviews, and the chat and the report say so. Changes made only through a shell command are not attributed.
- **Delivery.** Before the turn ends, Nexus waits for every helper and passes on reports the main AI hasn't read. A follow-up from the user ends the wait, not the helper.
- **Stopping.** Stop, a failed main turn or closing the chat stops every helper. An unfinished helper is never started again automatically, and files it already changed stay.
- **Questions.** Approval requests from several clients appear one at a time. If a helper waits 20 seconds for the user, the main AI's open call returns once and says that the helper is waiting, not stuck.
- **Research.** A research helper has read and web access only. Antigravity runs it with fixed rules instead of per-tool approval and may use its own research subagents.

## Records in the official clients

`nexus_terminal.leftovers` notes each conversation that Nexus creates in a client. Only a noted record is ever deleted, and only when no chat in any folder continues it.

- **Codex.** Nexus attaches each new conversation to an empty one with the same settings, because Codex leaves attached conversations out of its lists. An older Codex that refuses this gets a plain, visible conversation. Helpers run in sessions that Codex doesn't save.
- **Claude Code.** Helpers run without saving a session. The files of a deleted chat go to the Recycle Bin.
- **Antigravity.** Its own cleanup command removes a chat's conversation. Helper conversations stay in client folders that belong to Nexus and are cleared from there.
- **When.** Cleanup runs shortly after startup, for records older than six hours, and after the user deletes a chat. It covers services that are turned on and asks no model. If a chat can't be read, nothing is removed.
- **Earlier versions.** Their visible Codex records have no note, so Nexus archives them instead of deleting them.

## Permission boundaries

Nexus saves one default per project. The **Permissions** menu and `/permissions` set the choice for one chat. It is stored encrypted with the chat's model and effort as soon as the user picks it, and returns when the chat is opened again. Full access is sealed together with the folder it was approved for. If that folder was replaced or the record can't be read, the chat opens as read-only. Each window writes only what was picked in it. A failed write is repeated later and when the window closes, unless the stored value is no longer the one this window last saw. A chat opened before that uses the pick that is still waiting. The comparison and the write share one transaction. Every other chat uses the default, which is Auto until the user changes it. A change applies from the next message, which never joins the running turn, and cannot approve an open request.

| Mode | Codex | Claude Code | Antigravity |
| --- | --- | --- | --- |
| Auto (default) | Workspace sandbox, `on-request`, `auto_review` | `auto` | `auto` with sandbox |
| Ask for approval | Workspace sandbox, `on-request`, asks the user | `manual` | Edits in the folder, asks for each command |
| Read-only | Read-only sandbox, never asks | `plan` without the tool that asks for a plan's approval | File reads and web only |
| Full access | No sandbox, never asks | `bypassPermissions` | Approves every request, keeps the deny rules |

Nexus passes the mode to each client at the start, so the user's own client settings don't decide it. Antigravity's ACP server ignores command-line settings and opens every session in a mode that asks each time. Nexus therefore gives it a separate client folder with the deny rules and sets the mode after the session opens. Those rules match exact paths only, so Nexus lists the protected files in the folder before each client starts. The scan has a time and size limit. If Claude Code reports a wider mode than the chosen one, Nexus stops the turn. Full access needs a separate confirmation for the selected scope. It applies to the main AI and to helpers that write. Research and review helpers stay read-only in every mode. A helper can't write when the main AI is read-only. When Claude Code asks before editing, a writing helper needs approval as well.

| Area | Main code | What to preserve |
| --- | --- | --- |
| App and dispatch | [window](../nexus_desktop/window.py), [engine](../nexus_desktop/engine.py) | Keep UI updates on the Qt thread. |
| Main AI and helpers | [team](../nexus_terminal/team.py), [lead](../nexus_terminal/lead.py), [crew](../nexus_terminal/crew.py), [workers](../nexus_terminal/workers.py) | Pass the message unchanged. Never give a helper more access than the main AI. |
| Turn and session | [planner](../nexus_terminal/planner.py), [session](../nexus_terminal/app.py) | Keep chats from earlier versions readable and serialize writes. |
| Permission choice | [modes](../nexus_desktop/modes.py), [lead](../nexus_terminal/lead.py) | Keep the project default and the choice for one chat separate. |
| Client protocols | [providers](../nexus_terminal/providers.py), [Codex RPC](../nexus_terminal/codex_rpc.py), [Antigravity ACP](../nexus_terminal/agy_acp.py), [approvals](../nexus_terminal/approvals.py) | Match replies to a request and reject unsupported grants. |
| Working directory | [workspace](../nexus_terminal/workspace.py), [worker scratch](../nexus_terminal/scratch.py) | Associate history with the opened folder, verify the result folder of older chats and reserve a temporary directory per worker. |
| History | [journal](../nexus_terminal/sessions.py), [library](../nexus_desktop/library.py) | Keep project records separate and recover without implicit replay. |
| Records in the clients | [leftovers](../nexus_terminal/leftovers.py) | Remove only what Nexus noted and no chat continues. |
| Usage | [quota readers](../nexus_desktop/usage.py), [Claude Code](../nexus_desktop/claude_quota.py), [usage panel](../nexus_desktop/usage_panel.py) | Query the three connected clients in the background. Claude Code 2.1.358+ runs its local `/usage` command outside the project. Newer task events take priority over a pending reading. Keep balances separate from token counts. |
| Files | [outputs](../nexus_desktop/outputs.py), [chat deletion](../nexus_desktop/organize.py) | Recheck ownership and content before recycling. |

## 한국어

[작동 원리](../README.ko.md#작동-원리)

Windows 앱은 대화마다 메인 AI 하나를 실행합니다. 메인 AI는 사용자의 메시지를 바꾸지 않고 받아 공식 클라이언트로 작업합니다. Nexus가 더하는 것은 구독 로그인 확인, 클라이언트 대화와의 연결 정보, 그리고 Codex와 Claude Code가 도우미를 부르는 도구와 보고를 받는 도구입니다. `nexus_terminal`에 있는 **로컬 Nexus 엔진**이 클라이언트를 실행하고 기록을 보관합니다. 엔진은 Windows 패키지에 들어 있으며 별도의 터미널 명령은 없습니다.

1. **선택** — 입력창 아래에서 고른 서비스와 모델, 저장한 메인 AI 설정, 자동 순으로 적용합니다. 자동은 보통급 모델에 medium 강도를 씁니다. 모델 허용 목록은 모든 경우에 적용합니다.
2. **폴더 확보** — 파일을 바꿀 수 있는 대화는 폴더를 잠급니다. 같은 폴더의 다른 대화는 차례를 기다리며 시작 전에 취소할 수 있습니다. 읽기 전용 대화는 기다리지 않습니다.
3. **전송** — 원문과 첨부 경로를 전달합니다. 모델이나 권한을 바꿔도 Codex와 Claude Code의 대화는 이어집니다. 서비스를 바꾸면 새 메인 AI에 못 본 대화를 전달합니다. 저장된 대화에서 요청, 답변, 바뀐 파일, 도우미 결과를 모으고, 중단되거나 실패한 작업은 마지막 진행 상황과 할 일 목록을 더합니다. 전체 크기에는 상한이 있습니다.
4. **맡기기** — 메인 AI가 역할, 파일, 지시문을 담아 도구를 호출합니다. 저장한 역할 설정이 서비스, 모델, 추론 강도를 정합니다. 자동인 값은 메인 AI가 서비스, 모델의 급, 추론 강도로 지정하고, 지정하지 않으면 Nexus의 기본값을 씁니다. 파일이 겹치지 않는 도우미는 동시에 파일을 바꿉니다. 검토가 자동이면 그 파일을 바꾼 서비스를 빼고 고릅니다. 도우미의 보고가 도구 결과로 돌아갑니다. 도우미가 일한 시간은 메인 AI의 제한 시간에 넣지 않습니다. Antigravity는 이 도구 없이 혼자 작업합니다.
5. **완료** — 답변, 보고된 파일, 토큰 사용량을 저장합니다. 검토, 파일 복사, 재실행을 자동으로 하지 않습니다.

새 대화의 제목은 메인 AI가 첫 메시지 맨 앞에 `<title>` 한 줄로 적고, Nexus가 표시하거나 저장하기 전에 그 줄을 떼어냅니다. 별도 요청은 보내지 않습니다. 역할 설정이 바뀌면 이미 열린 Codex 대화에는 다음 요청 전에 바뀐 지시를 한 번 전달합니다.

추가 요청은 Codex와 Claude Code에는 작업 도중에, Antigravity에는 응답이 끝난 뒤 전달합니다. 작업 중에 다른 모델, 추론 강도, 권한을 골랐다면 메시지를 창에 두었다가 작업이 끝난 뒤 다음 차례로 시작합니다. 다른 AI에게는 요약도 전달합니다. 작업을 중단할 때 클라이언트가 아직 받지 못한 추가 요청은 그 차례의 요약에 넣습니다. Ctrl+Enter는 작업을 일찍 끝내고, Esc는 메시지를 입력창으로 되돌립니다. 세션 기록이 실패하면 다음 차례가 새 대화로 시작되므로 이때도 입력창으로 되돌립니다. 기다리는 동안에는 토큰을 쓰지 않는 모델 목록 조회만 미리 합니다. 작업 중인 AI가 파일을 더 바꿀 수 있어 미리 읽지는 않습니다. 실행 중 질문의 답은 질문한 요청에 돌려주며 도구 승인과 구분합니다. Codex가 메시지 안에서 질문하면 같은 질문 카드로 보여 주고 답을 그 작업의 다음 입력으로 보냅니다. 도우미가 이렇게 물으면 스스로 정하라고 알립니다. 도우미가 사용자를 20초 넘게 기다리면 메인 AI에 멈춘 것이 아니라고 한 번 알립니다. 중단하면 현재 대화의 작업만 취소하고, 다음 메시지가 중단된 명령을 다시 실행하지 않습니다. 작업 시작 전에 Codex가 보관된 세션이라고 알리면 보관 상태를 유지하고 요약과 함께 새 세션을 엽니다.

지시문, 요약, 도구 결과처럼 AI에게 보내는 고정 문구는 영어로 쓰며 화면에는 보이지 않습니다. 화면 문구는 영어와 한국어로 따로 있습니다. 예전 버전이 저장한 문구도 알아봅니다. 사용자와 AI의 말은 번역하지 않고, 일을 시작하거나 이어가는 지시문에 어떤 언어로 답할지 적습니다.

**작업 과정 표시** — `nexus_terminal.steps`가 세 클라이언트의 보고를 읽기, 검색, 수정, 명령, 웹 확인, 생각 요약, 할 일 같은 한 가지 기록으로 바꾸고 `nexus_desktop.timeline`이 그립니다. 세 클라이언트에 같은 방식을 씁니다. 파일 변경 사이의 작업은 한 줄로 묶고, 실행 중인 명령은 출력의 마지막 세 줄을 보여 주며, 펼치지 않아도 내용이 보이는 것은 파일 변경뿐입니다. 실패한 명령은 그 명령의 줄에만 빨간색으로 표시하고 접힌 줄에서는 세지 않습니다. 읽은 파일은 내용 대신 줄 수만 다루고, 작성 중인 단어는 끝날 때까지 표시하지 않아 키의 일부가 보이지 않게 합니다. 화면에는 단계마다 출력 12,000자와 변경 400줄까지, 저장 기록에는 2,000자와 80줄, 요청마다 200단계까지 남깁니다. 이 기록은 모델이나 도우미 보고에 전달하지 않으며, Claude Code의 작성 중 메시지를 받는 것 외에 추가로 요청하는 것이 없습니다.

**클라이언트에 남는 기록** — `nexus_terminal.leftovers`가 Nexus가 만든 대화를 적어 두고, 적어 둔 기록 중 어느 폴더의 대화에서도 쓰지 않는 것만 지웁니다. Codex는 다른 대화에 붙은 대화를 목록에서 빼므로, 새 대화를 설정이 같은 빈 대화에 붙여 숨깁니다. 이를 지원하지 않는 이전 Codex에서는 목록에 보입니다. Codex와 Claude 도우미는 기록을 저장하지 않고 실행합니다. Claude 기록은 휴지통으로 옮기고, Antigravity 기록은 자체 정리 명령으로 지웁니다. 정리는 앱을 시작한 직후와 대화를 지운 뒤에 켜 둔 서비스만 대상으로 하며 모델을 호출하지 않습니다. 이전 버전이 남긴 Codex 기록은 지우지 않고 보관함으로 옮깁니다.

권한 기본값은 프로젝트별로 저장하며 처음에는 자동입니다. 입력창 아래 메뉴와 `/permissions`는 한 대화의 권한만 바꾸며 그 대화와 함께 암호화해 저장합니다. 각 창은 그 창에서 고른 것만 저장합니다. 저장에 실패하면 나중에, 그리고 창을 닫을 때 다시 저장하되 저장된 값이 이 창에서 마지막으로 확인한 값과 다르면 그대로 둡니다. 그 전에 대화를 다시 열면 아직 저장되지 않은 선택을 씁니다. 비교와 저장은 한 트랜잭션에서 합니다. 저장된 권한을 쓸 수 없으면 읽기 전용으로 엽니다. 변경은 다음 메시지부터 적용하고, 그 메시지는 진행 중인 작업에 들어가지 않으며, 이미 열린 요청을 승인하지 않습니다. 모드별 실행 설정은 위 표와 같습니다. Antigravity는 ACP에서 실행 옵션을 무시하므로 차단 규칙을 담은 전용 폴더로 실행하고, 세션이 열린 뒤 권한을 설정합니다. 규칙은 정확한 경로에만 적용되어 시작 전에 보호할 파일 목록을 만듭니다. Claude Code가 선택한 권한보다 넓게 시작되면 멈춥니다. 전체 허용은 선택한 범위마다 따로 확인합니다. 조사와 검토 도우미는 모든 모드에서 읽기 전용입니다. 메인 AI가 읽기 전용이면 파일을 바꾸는 도우미를 거부합니다. Claude Code가 파일을 고치기 전에 묻는 상태라면 파일을 바꾸는 도우미도 승인을 받습니다.

**사용량**은 연결된 세 서비스의 한도를 백그라운드에서 조회합니다. Claude Code 2.1.358 이상은 프로젝트 밖에서 내장 `/usage` 명령을 실행하며, 앱에서 집계한 토큰으로 계정 잔량을 추정하지 않습니다.
