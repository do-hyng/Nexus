# Changelog

[Releases and downloads](https://github.com/do-hyng/Nexus/releases) · [Release procedure](docs/RELEASING.md)

## [v0.7.2](docs/releases/v0.7.2.md) · 2027-01-03

- Nexus attaches only pictures that you drop, paste or copy from a Nexus message. Before, text that looked like a picture reference could attach a file: a number typed again after you removed the picture, pasted text or a quote from another AI. You can still edit a message with pictures and copy it.
- Picture numbers match what you see. Waiting messages that are sent together count on from one to the next, and a picture whose file is missing no longer shifts the others.
- Nexus deletes a pasted screenshot that you never send from the temporary folder, unless you copied it.
- In chats from v0.7.0 and v0.7.1, pictures now appear as text with their path, and **Retry interrupted step** doesn’t attach them. Add them to a new message if the AI needs them.
- **Save full chat history** now applies to each attempt. If you turn it off before a retry, earlier records stay in place. Nexus saves only recovery excerpts of new messages and answers. Retrying again or reopening the chat no longer restores the full text or unselected options to the completed record.
- If you stop a new message with **Esc** while Nexus prepares it and then choose **Retry interrupted step**, the answer from Codex appears right away. Before, it appeared only after you reopened the chat.
- In **Assemble**, the overall result now uses the verdict on the last line of each verification report, the same one shown for each AI. Before, an earlier verdict quoted in a report could turn a pass into a reported problem. A report without a clear verdict at the end counts as inconclusive.
- A helper’s report always appears, even after more than 60 progress messages. Antigravity tool updates no longer repeat earlier progress.
- File names, searches and command previews now stay on the same line as the current step. Progress updates no longer push the text below them up and down. Expand a step to see the details.
- When Codex or Antigravity runs several commands at once, the folded line names one that is still running. PowerShell commands from Claude Code are labeled `PowerShell` instead of `Bash`.
- If Antigravity as the main AI asks to read or search one ordinary file outside the folder, **Auto** and **Full access** now allow it. Nexus still asks about folders, program data, protected files and requests it can’t identify. It checks link targets and recognizes credentials such as `id_rsa` and `credentials.json`. **Read-only** denies requests for these files.
- Antigravity can search a document for words such as `.env` in a **Read-only** chat. Before, Nexus took the words for a file name and the turn ended without an answer. Nexus also recognizes protected files when a request adds dots or spaces to the end of the name.
- **Ask for approval** doesn’t cover every read. Codex in every role, and Antigravity as a research or review helper or in **Assemble**, don’t tell Nexus which file they are about to read, so no request appears. This hasn’t changed, and the guide now explains it. Settings also says that Codex reads outside the folder without asking.
- A message waiting above the message box shows only your text. The guide no longer says that its AI and permission appear there.

<details>
<summary>한국어</summary>

- 창에 끌어다 놓거나 붙여 넣은 그림과 Nexus 메시지에서 복사한 그림만 첨부합니다. 전에는 그림 표기처럼 보이는 글만으로도 파일이 첨부될 수 있었습니다. 그림을 지운 뒤 번호를 다시 입력하거나, 글을 붙여 넣거나, 다른 AI가 인용한 경우입니다. 그림이 든 메시지를 고치고 복사하는 기능은 그대로입니다.
- 그림 번호가 화면에 보이는 번호와 같습니다. 함께 보내는 대기 메시지는 번호를 이어서 매기고, 파일이 없어진 그림이 있어도 나머지 번호가 밀리지 않습니다.
- 붙여 넣고 보내지 않은 캡처는 임시 폴더에서 지웁니다. 복사한 캡처는 지우지 않습니다.
- v0.7.0과 v0.7.1에서 만든 대화의 그림은 이제 경로가 적힌 글로 보이고, **중단된 단계 다시 시도**를 골라도 첨부되지 않습니다. AI에게 필요하면 새 메시지에 다시 넣으세요.
- **앱에서 전체 대화 보관**을 시도마다 따로 적용합니다. 재시도 전에 끄면 기존 기록은 그대로 두고 새 메시지와 답변은 복구용으로 요약합니다. 다시 시도하거나 대화를 다시 열어도 완료된 기록에 긴 메시지 원문이나 선택하지 않은 보기가 되살아나지 않습니다.
- Nexus가 준비 중인 새 메시지를 **Esc**로 멈춘 뒤 **중단된 단계 다시 시도**를 고르면 Codex의 답변이 바로 보입니다. 전에는 대화를 다시 열어야 보였습니다.
- **Assemble**의 종합 결과는 각 검증 보고의 마지막 줄에 적힌 판정을 따릅니다. AI마다 표시되는 판정과 같습니다. 전에는 보고에 인용한 이전 판정 때문에 통과한 결과가 문제 발견으로 바뀔 수 있었습니다. 마지막 줄에 분명한 판정이 없으면 불확실로 처리합니다.
- 도우미가 진행 메시지를 60개 넘게 보내도 최종 보고가 보입니다. Antigravity가 도구 상태를 알릴 때 이전 진행 글이 반복되던 문제도 고쳤습니다.
- 파일명, 검색어, 명령과 출력 미리보기를 현재 작업과 같은 줄에 표시합니다. 진행 상황이 바뀌어도 아래 글이 위아래로 밀리지 않습니다. 작업을 펼치면 자세한 내용을 볼 수 있습니다.
- Codex나 Antigravity가 여러 명령을 동시에 실행하면 접힌 줄에 아직 실행 중인 명령이 나옵니다. Claude Code의 PowerShell 명령은 `Bash`가 아니라 `PowerShell`로 표시합니다.
- 메인 AI로 쓰는 Antigravity가 폴더 밖의 일반 파일 하나를 읽거나 그 안에서 검색하려고 물으면 **자동**과 **전체 허용**에서는 Nexus가 허용합니다. 폴더 전체, 프로그램 자료, 보호된 파일, 내용을 확인할 수 없는 요청은 계속 사용자에게 묻습니다. 링크 대상도 확인하며 `id_rsa`, `credentials.json` 같은 인증 파일은 **읽기 전용**에서 거부합니다.
- **읽기 전용** 대화에서 Antigravity가 문서 안의 `.env` 같은 글자를 검색할 수 있습니다. 전에는 Nexus가 검색어를 파일 이름으로 오해해서 답 없이 끝났습니다. 보호하는 파일은 요청에서 이름 끝에 점이나 공백을 붙여도 알아봅니다.
- **직접 승인**이 모든 읽기를 묻지는 않습니다. Codex는 모든 역할에서, Antigravity는 조사·검토 도우미나 **Assemble**에서 어떤 파일을 읽을지 Nexus에 알리지 않아 승인 요청이 나타나지 않습니다. 이 동작은 전과 같고 이제 가이드에서 설명합니다. 설정에도 Codex가 폴더 밖을 묻지 않고 읽는다고 적었습니다.
- 입력창 위에서 기다리는 메시지에는 입력한 글만 보입니다. AI와 권한도 함께 표시된다는 가이드 문장을 뺐습니다.

</details>

## [v0.7.1](docs/releases/v0.7.1.md) · 2027-01-02

- In **Assemble** and as a review helper, Claude Code can read files outside the chat’s folder, like Codex and a main AI. Before, Nexus refused this without asking, so only some of the AIs saw the folder you named.
- A research helper from Claude Code no longer asks about every file outside the folder. Only **Ask for approval** still asks.
- Antigravity answers in a read-only chat when a file is outside the folder. Before, the turn ended without an answer.
- The text below the message box about **Enter** and **Ctrl+Enter** is gone. The keys work as before.

<details>
<summary>한국어</summary>

- **Assemble**의 Claude Code와 검토 도우미로 일하는 Claude Code가 Codex나 메인 AI처럼 대화 폴더 밖의 파일을 읽습니다. 전에는 Nexus가 묻지 않고 거부해서 요청에 적은 폴더를 일부 AI만 볼 수 있었습니다.
- Claude Code 조사 도우미가 폴더 밖 파일마다 묻지 않습니다. **직접 승인**에서만 묻습니다.
- 읽기 전용 대화에서 Antigravity가 폴더 밖 파일을 읽고 답합니다. 전에는 답 없이 끝났습니다.
- 입력창 아래에 나오던 **Enter**와 **Ctrl+Enter** 안내문을 없앴습니다. 키는 그대로 작동합니다.

</details>

## [v0.7.0](docs/releases/v0.7.0.md) · 2027-01-02

- A chat now looks like the command-line app that is at work. Lines and status use that client’s own words, such as `Ran 2 commands` for Codex, `Searched for 1 pattern, read 2 files` for Claude Code and `Explored 2 files (…)` for Antigravity. Codex folds its work into `Worked for …` when it finishes.
- A dot in the service’s color marks each message and step. The AI’s name appears only when another one takes over. Your own messages are rows that start with `>`, and the chat uses the full width of the window.
- The first screen keeps a single line in the middle. When you send a message, the line slides down and widens into the chat. If animations are off in Windows, it changes at once.
- The two Nexus modes are now called **Auto** and **Assemble**. They were **Default** and **Meeting**. Your saved roles and models stay as they are.
- In **Assemble**, each AI is one folded line that follows its work. Open it at any time to read everything it says and does. Helpers in **Auto** work the same way. The lines keep their order when you reopen the chat.
- **AI setup** at the top right shows who does what in this chat and opens the Nexus settings. Custom instructions, the time limit and the allowed models moved to the **All chats** tab.
- Nexus dropped most of the fixed instructions it used to add. The AI gets your message word for word, and a helper gets the main AI’s assignment word for word, along with excerpts of the chat. Permissions still keep research and review read-only.
- Automatic chat titles stay. The title request is kept apart from your words on all three services.
- `/permissions` and the **Permissions** selector open the same four-line list above the message box. Full access asks once more before it turns on.
- Drop files on the window or paste a picture. A picture appears as `[Image #1]` and any other file as its full path. One **Backspace** removes the whole reference.
- When Codex, Claude Code or Antigravity asks a question, its choices take the place of the message box, with the keys and words of that client. Pick one with the arrow keys and **Enter**, a number or a click, or type an answer of your own where the client allows it. Your draft returns afterwards.
- Questions from Antigravity now arrive as choices. Before, they appeared as plain text and the turn ended.
- **Enter** sends and **Esc** stops. The buttons for adding files, sending and stopping are gone.
- Messages you send during a task wait in faded text right above the message box, in the order you typed them. Each one moves into the chat once the AI has it. The hint below the message box that said **Enter** adds a request is gone.
- The chat no longer shifts up when you start typing Korean, and long text in a narrow window is no longer cut off at the bottom of the message box.
- Install a missing client or update it in **Settings**. All question windows share one design, and the folder menu no longer lists recent folders.
- Start another chat in the same project while the first one runs. Each chat has its own history and approvals, and **Esc** stops only the open one. Edits to the same file can still conflict. Use separate folders or existing Git worktrees to isolate changes.
- Nexus keeps uncertain files out of automatic deletion during parallel work. A nested project or an older private output folder may still have to wait.

<details>
<summary>한국어</summary>

- 대화가 지금 일하는 CLI의 화면처럼 보입니다. 작업 줄과 상태는 그 CLI의 표현을 그대로 씁니다. Codex는 `Ran 2 commands`, Claude Code는 `Searched for 1 pattern, read 2 files`, Antigravity는 `Explored 2 files (…)`처럼 표시합니다. Codex는 작업이 끝나면 과정을 `Worked for …` 한 줄로 접습니다.
- 메시지와 작업마다 서비스 색의 점이 붙습니다. AI 이름은 다른 AI로 바뀔 때만 나옵니다. 내가 보낸 메시지는 `>`로 시작하는 줄로 표시하고, 대화는 창 너비를 모두 씁니다.
- 첫 화면에는 입력 줄 하나만 가운데에 있습니다. 메시지를 보내면 이 줄이 아래로 내려가며 대화 너비로 펼쳐집니다. Windows에서 애니메이션을 꺼 두었다면 바로 바뀝니다.
- Nexus의 두 모드 이름이 **Auto**와 **Assemble**로 바뀌었습니다. 이전 이름은 **기본**과 **회의**입니다. 저장한 역할과 모델은 그대로 유지됩니다.
- **Assemble**에서는 AI마다 한 줄로 접혀 있고 그 줄이 진행 상황을 따라갑니다. 언제든 펼치면 그 AI의 말과 작업을 모두 볼 수 있습니다. **Auto**의 도우미도 같습니다. 대화를 다시 열어도 줄의 순서가 그대로입니다.
- 오른쪽 위 **AI 세팅**에서 이 대화의 역할을 보고 Nexus 설정을 열 수 있습니다. 사용자 지정 지침과 작업 시간, 사용할 모델은 **공통** 탭으로 옮겼습니다.
- Nexus가 덧붙이던 고정 지시문을 대부분 없앴습니다. AI는 사용자가 쓴 메시지를 그대로 받고, 도우미는 메인 AI의 지시문을 대화 발췌와 함께 그대로 받습니다. 조사와 검토가 읽기 전용인 것은 계속 권한으로 지킵니다.
- 제목 자동 생성은 유지합니다. 제목 요청은 세 서비스 모두 사용자의 말과 분리합니다.
- `/permissions`와 입력창 아래 **권한** 버튼이 같은 네 줄 목록을 엽니다. 전체 허용은 켜기 전에 한 번 더 묻습니다.
- 파일은 창에 끌어다 놓고 그림은 붙여 넣으세요. 그림은 `[Image #1]`로, 다른 파일은 전체 경로로 표시되고 **Backspace** 한 번으로 지워집니다.
- Codex, Claude Code, Antigravity가 질문하면 입력창 자리에 선택지가 나옵니다. 키와 문구는 그 CLI와 같습니다. 방향키와 **Enter**, 숫자, 클릭으로 고르고, CLI가 허용하면 답을 직접 쓸 수도 있습니다. 쓰던 글은 답한 뒤 돌아옵니다.
- Antigravity의 질문도 이제 선택지로 나옵니다. 전에는 일반 글로만 보이고 작업이 끝났습니다.
- **Enter**로 보내고 **Esc**로 멈춥니다. 파일 추가, 보내기, 중지 버튼은 없앴습니다.
- 작업 중에 보낸 메시지는 입력창 바로 위에서 보낸 순서대로 흐리게 기다립니다. AI가 받으면 대화로 옮겨집니다. **Enter**로 추가 요청을 보낸다는 입력창 아래 안내문은 없앴습니다.
- 한글을 입력하기 시작할 때 대화가 위로 밀리지 않습니다. 좁은 창에서 긴 글을 쓸 때 입력창 아래쪽이 잘리지도 않습니다.
- 설정에서 CLI를 설치하거나 업데이트할 수 있습니다. 모든 확인 창의 디자인을 통일했고, 폴더 메뉴에서 최근 폴더 목록을 뺐습니다.
- 같은 프로젝트에서 다른 대화를 동시에 진행할 수 있습니다. 기록과 승인은 대화별로 분리하고 **Esc**는 열린 대화의 작업만 멈춥니다. 같은 파일을 동시에 편집하면 충돌할 수 있습니다. 작업을 분리하려면 다른 폴더나 기존 Git 워크트리를 선택하세요.
- 병렬 작업 중 어느 대화에서 만들었는지 불확실한 파일은 삭제 대상으로 자동 선택하지 않습니다. 상위·하위 프로젝트나 이전 방식의 전용 결과물 폴더에서는 대기할 수 있습니다.

</details>

## [v0.6.2](docs/releases/v0.6.2.md) · 2027-01-01

- Open `/model` above the message box. Choose **Nexus → Default** for your usual team or **Nexus → Meeting** for a three-way discussion. Choose **Codex**, **Claude** or **Antigravity** to work directly with a model.
- In **Settings → Nexus → Meeting**, select a lead and a model for each service. All three receive your request and recent chat excerpts. They propose solutions independently, review the other proposals and respond to objections. The lead gives the final answer. Meetings use all three subscriptions.
- When Nexus detects file changes, participants who did not make the changes review the result. If verification stops or fails, the completed action stays in the chat.
- Use **↑** and **↓** to move, **Enter** to select, **←** to go back and **Esc** to cancel. Long lists scroll with the selection. Both pickers use the same allowed models.
- Switching while a task runs applies to the next request. The current task keeps its model. The selector below the message box still opens its usual menu.

<details>
<summary>한국어</summary>

- 입력창 위 `/model` 목록에서 **Nexus → 기본**을 고르면 기존 팀으로, **Nexus → 회의**를 고르면 세 AI의 토론으로 진행합니다. **Codex**, **Claude**, **Antigravity**를 선택하면 해당 모델을 단독으로 씁니다.
- **설정 → Nexus → 회의**에서 회의 메인과 세 서비스의 모델을 지정합니다. 세 AI가 요청과 최근 대화 일부를 받아 각자 해결책을 제안하고 서로 검토합니다. 반론이 있으면 해당 참여자가 답하고 메인이 최종 답변을 정리합니다. 회의는 세 서비스의 구독 한도를 모두 사용합니다.
- Nexus가 파일 변경을 감지하면 작성에 참여하지 않은 AI가 검증합니다. 검증이 중단되거나 실패해도 이미 끝난 작업은 대화에 남습니다.
- **↑**, **↓** 키로 이동하고 **Enter**로 선택합니다. **←** 키로 돌아가거나 **Esc**로 취소할 수 있습니다. 긴 목록은 선택한 항목을 따라 스크롤됩니다. 두 메뉴 모두 같은 모델 허용 설정을 따릅니다.
- 작업 중에 선택한 모델은 다음 요청부터 적용됩니다. 진행 중인 작업은 원래 모델을 유지합니다. 입력창 아래 모델 선택 버튼은 이전과 같이 동작합니다.

</details>

## [v0.6.1](docs/releases/v0.6.1.md) · 2027-01-01

- When you switch back to an AI and ask about a file or setting by name, Nexus can shorten older answers that do not mention it. With full history and search available, a long handover can also include matching lines from up to 200 missed turns. This uses local records without an extra model call.
- With **Reuse helper sessions** and full history on, a code or documentation helper that takes several parts of one request gets shorter follow-up assignments. Nexus leaves out the instructions and chat excerpts the helper already received and repeats the essential rules.
- Each part still includes the complete assignment, excerpts from your current request, new corrections, finished helper reports and any changed paths Nexus found. After a failed part, an uncertain file check, a change of model or settings, or detected context compression, the helper gets the full instructions and excerpts again.
- When a task asks for an exact answer and nothing changed, failed or stayed unclear, a code or documentation helper can report that answer alone. Research and review reports still include their evidence.
- Nexus asks the main AI to give helpers the scope, any missing facts and the answer format without retyping your request. Codex conversations started before this update keep their earlier tool description.
- A single code or documentation helper can answer the whole request directly when the main AI delegates it that way. The chat and handover identify the writer. Required reviews still go through the main AI.
- For other assignments Nexus can include a short, masked excerpt of local edits in the report. A switch of helper service no longer requires restarting a compatible Codex main process.
- A stable local NTFS environment file can now be checked by metadata alone for helper reuse. If it changes, Nexus starts a new session on the next request.
- Nexus handles a finished helper, or a Nexus tool call from Antigravity, as soon as it arrives. Before, it could wait briefly for the next check.
- Your main AI, role settings, permissions and independent read-only reviews stay in effect. Speed and token use still depend on the work and the clients.

<details>
<summary>한국어</summary>

- 이전에 쓰던 AI로 돌아와 파일명이나 설정명을 지정하면, 해당 이름이 없는 오래된 답변 일부를 줄여 전달합니다. 전체 대화 보관과 검색을 사용할 수 있으면 긴 인계문에 최근 놓친 200턴 안에서 찾은 관련 구절도 담을 수 있습니다. 이 과정은 PC에 저장된 기록을 사용하며 AI를 추가로 호출하지 않습니다.
- **도우미 세션 이어쓰기**와 전체 대화 보관이 켜져 있으면, 같은 코드·문서 도우미가 한 요청에서 여러 일을 차례로 맡을 때 두 번째부터 더 짧은 지시를 받습니다. 이미 받은 지침과 대화 발췌는 생략하고 꼭 필요한 규칙은 다시 알립니다.
- 맡은 일 전체와 현재 요청의 발췌, 새로 보낸 정정, 완료된 도우미 보고, Nexus가 찾은 변경 파일 경로는 매번 함께 전달합니다. 앞선 작업이 실패했거나 파일 비교가 불확실할 때, 모델이나 설정이 바뀌었을 때, 대화 압축을 감지했을 때는 전체 지침과 발췌를 다시 보냅니다.
- 정확한 답만 요청한 작업에서 바뀌거나 실패하거나 불분명한 점이 없으면 코드·문서 도우미가 그 답만 보고할 수 있습니다. 조사와 검토 보고에는 계속 근거를 담습니다.
- Nexus는 메인 AI가 도우미에게 일을 맡길 때 사용자의 요청을 다시 옮겨 적지 않고 작업 범위와 빠진 정보, 답변 형식을 적도록 안내합니다. 업데이트 전에 시작한 Codex 대화는 이전 도구 설명을 그대로 씁니다.
- 코드나 문서 도우미 하나가 요청 전체를 맡으면 메인 AI의 선택에 따라 보고서가 바로 답변이 됩니다. 대화와 인계 기록에는 답변을 쓴 도우미를 표시합니다. 검토가 필요하면 메인 AI가 계속 진행합니다.
- 그 밖의 보고에는 인식한 비밀값을 가린 짧은 변경 내역을 붙일 수 있습니다. 도우미 서비스를 바꿔도 호환되는 Codex 메인 연결은 유지합니다.
- 로컬 NTFS에 있는 환경 파일은 내용을 읽지 않고 파일 정보로 변경 여부를 확인합니다. 파일이 바뀌면 다음 요청에서 도우미가 새 세션을 엽니다.
- 도우미가 일을 마치거나 Antigravity가 Nexus 도구를 호출하면 바로 처리합니다. 이전에는 다음 확인 때까지 잠시 기다릴 수 있었습니다.
- 메인 AI와 역할 설정, 권한, 독립적인 읽기 전용 검토는 그대로입니다. 속도와 토큰 사용량은 작업과 CLI에 따라 달라집니다.

</details>

## [v0.6.0](docs/releases/v0.6.0.md) · 2027-01-01

- The main AI can attach your messages from one earlier turn when it assigns work. This needs full history. The reference applies to that assignment only. Helpers still cannot search the chat.
- A returning code or documentation helper can skip a request it received earlier and still see your correction or the new answer. If Nexus detects context compression, the next assignment includes the full role instructions and relevant excerpts again.
- Changing writers after a long gap now brings back the first and latest available work for that role, including reported files and recent corrections. Nexus checks the saved records locally, in small batches.
- Your selected models, permissions, role policies and independent read-only reviews stay in effect. No additional AI call is needed to prepare this context. Token use still depends on the work and the clients.

<details>
<summary>한국어</summary>

- 전체 대화를 보관하면 메인 AI가 작업을 맡길 때 같은 대화의 특정 차례에 사용자가 쓴 메시지를 함께 보낼 수 있습니다. 이 참조는 해당 위임에만 적용됩니다. 도우미에게 대화 검색 권한은 주지 않습니다.
- 코드·문서 도우미가 이어서 일할 때 이미 받은 요청은 생략하고 새 답변과 정정은 전달합니다. CLI의 대화 압축을 감지하면 다음 작업에 원래 역할 지침과 관련 문답을 다시 붙입니다.
- 다른 이야기를 오래 나눈 뒤 담당자를 바꿔도 같은 역할의 첫 작업과 최근 작업, 변경 파일, 중간 정정을 다시 찾습니다. 이 PC에 남아 있는 기록을 조금씩 나눠 확인합니다.
- 사용자가 선택한 모델과 권한, 역할 설정, 독립적인 읽기 전용 검토는 유지됩니다. 인계를 준비하기 위해 AI를 추가 호출하지 않습니다. 실제 토큰 사용량은 작업과 CLI에 따라 달라집니다.

</details>

## [v0.5.5](docs/releases/v0.5.5.md) · 2027-01-01

- Type `/model` to open the chat’s model menu. Choose Nexus in one step or select a model from Codex, Claude or Antigravity. The current task keeps its model.
- **Reuse helper sessions** is now on by default. If you turned it off, it stays off. Nexus no longer resets code and documentation helpers after three assignments, five idle minutes or 96,000 cumulative tokens. Each client’s limits still apply.
- With full history on, a new code or documentation helper can pick up earlier requests, reports and file changes for the same role. Nexus can also pass along completed and unconfirmed subagent counts and changed paths when the client reports them.
- Local file comparisons now cover up to 2,048 entries and 32 MiB within 0.5 seconds, including eligible files under `.githooks`. If the comparison is uncertain, the helper starts fresh.

<details>
<summary>한국어</summary>

- `/model`을 입력하면 대화의 모델 선택 메뉴가 열립니다. Nexus는 바로 선택되고 Codex, Claude, Antigravity는 모델 목록이 열립니다. 진행 중인 작업은 기존 모델로 계속됩니다.
- **도우미 세션 이어쓰기**는 이제 기본으로 켜져 있습니다. 직접 꺼 둔 설정은 유지됩니다. 코드·문서 도우미의 작업 3회, 대기 5분, 누적 96,000토큰 제한을 없앴습니다. 각 CLI의 한도는 그대로 적용됩니다.
- 전체 대화를 보관하면 새 코드·문서 도우미가 같은 역할의 이전 요청과 보고, 파일 변경 기록을 참고할 수 있습니다. CLI가 알려 주는 하위 에이전트의 완료 건수와 완료 여부를 확인하지 못한 건수, 변경된 파일 경로도 전달할 수 있습니다.
- 이 PC에서 파일을 비교하는 범위를 0.5초 안에 최대 2,048개 항목과 32MiB까지로 늘렸습니다. `.githooks` 폴더의 파일도 조건에 맞으면 비교합니다. 비교가 불확실하면 도우미는 새로 시작합니다.

</details>

## [v0.5.4](docs/releases/v0.5.4.md) · 2027-01-01

- The timer shows one count at a time. As Nexus prepares a new request, **↑ ≈1** counts up toward an estimate based on your message alone. **↓ ≈1** starts when the first output arrives.
- The counter may skip numbers to catch up. A short reply can finish before you see any estimates. On completion, the chat and helpers show both reported counts, including cache reads in the input. Nexus saves only reported usage and makes no extra AI calls.
- Live counts are on by default. Type `/tokens` on its own to switch them off or back on, even during a task. Nexus confirms the change in the chat and remembers it across all chats and restarts. Elapsed time, final counts and usage tracking stay available.

<details>
<summary>한국어</summary>

- 작업 시간 옆에는 토큰 수가 하나씩 표시됩니다. 새 요청을 준비할 때 **↑ ≈1**부터 입력한 메시지만으로 추정한 토큰 수까지 올라갑니다. 첫 출력이 도착하면 **↓ ≈1**부터 올라갑니다.
- 한꺼번에 많은 내용이 오면 숫자가 건너뛸 수 있고, 짧은 답변은 중간 수치가 보이기 전에 끝날 수 있습니다. 완료되면 대화와 도우미 항목에 입력(캐시 읽기 포함)과 출력이 함께 표시됩니다. AI를 추가로 호출하지 않으며 CLI가 보고한 사용량만 저장합니다.
- 실시간 토큰 표시는 기본으로 켜져 있습니다. 작업 중에도 `/tokens`만 입력할 때마다 표시가 켜지거나 꺼지고 대화에 새 상태가 표시됩니다. 모든 대화에 적용되고 앱을 다시 열어도 유지됩니다. 표시를 꺼도 작업 시간과 완료 후 토큰 수는 보이고 사용량은 계속 집계합니다.

</details>

## [v0.5.3](docs/releases/v0.5.3.md) · 2026-12-31

- See elapsed time, ↑ input and ↓ output in the chat as each client reports usage. **Usage** shows the latest breakdown by role. Retry is above the input. The right-hand Activity panel and Ctrl+J have been removed.
- You can change the main AI and helper assignments while a request runs. The next request uses the new choices. Picking an individual model still runs without Nexus helpers.
- **Reuse helper sessions** is off by default. In a small project you can keep a compatible code or documentation helper ready in the same chat for up to five minutes. Nexus checks for file changes and skips excerpts the helper has already received. This can use more memory and does not guarantee lower usage. Reviews and research start fresh on every request.

<details>
<summary>한국어</summary>

- 대화에서 작업 시간과 ↑ 입력, ↓ 출력 토큰을 확인할 수 있습니다. 각 CLI가 사용량을 보낼 때마다 갱신합니다. **사용량**에서 최근 요청의 역할별 내역을 볼 수 있습니다. 다시 시도는 입력창 위로 옮겼고 오른쪽 작업 현황과 Ctrl+J는 없앴습니다.
- 작업 중에도 메인 AI와 도우미 설정을 바꿀 수 있습니다. 새 설정은 다음 요청부터 적용합니다. 모델을 직접 고르면 계속 Nexus 도우미 없이 작동합니다.
- **도우미 세션 이어쓰기**는 기본으로 꺼져 있습니다. 작은 프로젝트에서는 같은 대화의 코드·문서 도우미를 조건이 맞을 때 최대 5분간 대기시킬 수 있습니다. 바뀐 파일을 확인하고 이미 받은 대화 발췌는 생략합니다. 메모리를 더 사용하며 토큰이 항상 줄어들지는 않습니다. 검토와 조사는 요청마다 새로 시작합니다.

</details>

## [v0.5.2](docs/releases/v0.5.2.md) · 2026-12-31

- Choose **Nexus** at the top of the model menu to use your main AI and helper settings. This replaces **Auto**.
- Choose a specific Codex, Claude or Antigravity model to work without Nexus helpers, even for roles set to **Always**. This also applies to saved chats with a specific model selected. Choose **Nexus** to use your saved roles again.
- Permissions, chat history, shared chat and the CLI’s own subagents remain available where supported. Retry keeps the original mode and model. Enabling helpers can start a new Codex thread with context from the same Nexus chat.
- Task times now show minutes and seconds, such as **2m 35s**. Tasks under a minute still show seconds.
- If a task finishes while you press **Stop**, your draft stays in the input. If the next task cannot start because the chat is locked, you keep both your draft and the previous retry.
- Reopening a chat after an interruption preserves completed answers, the order of follow-ups and pending questions, even with full history off. Nexus also keeps the notice when a helper stops during shutdown.
- Nexus masks more passwords and access tokens in excerpts sent to helpers, including multiline passwords.

<details>
<summary>한국어</summary>

- 모델 메뉴 맨 위의 **자동**이 **Nexus**로 바뀌었습니다. **Nexus**를 선택하면 설정에 지정한 메인 AI와 도우미가 함께 일합니다.
- Codex, Claude, Antigravity에서 모델을 직접 고르면 **항상 맡기기**로 정한 역할도 Nexus 도우미에게 맡기지 않습니다. 이전에 특정 모델을 골라 둔 대화에도 적용됩니다. **Nexus**를 다시 선택하면 저장해 둔 역할 설정을 그대로 씁니다.
- 권한, 대화 기록, 공용 대화와 각 CLI가 지원하는 자체 하위 에이전트는 유지됩니다. 다시 시도할 때는 처음 요청한 모드와 모델을 씁니다. 도우미를 켤 때 같은 Nexus 대화의 내용을 새 Codex 세션으로 넘겨 이어갈 수 있습니다.
- 작업 시간은 **2분 35초**처럼 표시합니다. 1분 미만은 초만 표시합니다.
- **중단**을 누르는 순간 작업이 끝나도 작성 중인 글이 전송되지 않습니다. 대화가 잠겨 새 작업을 시작할 수 없을 때는 입력한 글과 이전 작업의 다시 시도 버튼이 모두 남습니다.
- 작업이 끊긴 뒤 대화를 다시 열면 전체 기록을 꺼 둔 경우에도 완료된 답변과 추가 요청, 답하지 않은 질문의 순서를 유지합니다. 앱을 닫으면서 도우미가 멈추면 중단 안내도 남깁니다.
- 도우미에게 보내는 대화 발췌문에서 여러 줄로 된 비밀번호를 비롯해 더 많은 형식의 비밀번호와 액세스 토큰을 가립니다.

</details>

## [v0.5.1](docs/releases/v0.5.1.md) · 2026-12-31

- You can keep typing as a chat opens, a task starts or stops, or Nexus saves a follow-up. If the task cannot start or fails before it takes a follow-up, the unsent text returns above your new draft.
- You can keep typing after you click **Send**. Task updates leave you in the field you’re editing.
- Double-clicking **Allow once** approves only the request you see. Double-clicking an answer leaves the next question for you.
- An approval request that doesn’t fit in the window now opens at its first line, so you see what you’re allowing before the buttons.
- Answer questions above the message box without disturbing your draft. Questions stay above their choices even when a long message is waiting. Long options wrap. To start an answer with a number, press **↓** until you reach the answer field or click it.
- With the same settings, a follow-up sent during preparation or while waiting for a folder joins the task as soon as possible. If the task ends first and you’ve changed settings, the follow-up returns to the input.
- Nexus blocks slash commands in messages except `/permissions` and `/compact`, so type “review the code” instead of `/review`.
- If Nexus can’t send a `/compact` command with extra text, the whole command returns to the input. If that text starts with another slash command, neither command runs.
- Nexus tells you when a permission change also applies to a request that has yet to start.
- Closing Nexus stops work in every chat, just like **Esc**.
- Finished answers stay visible when you reopen a chat, even when progress updates are folded.
- If the connection drops before you answer a question, the question and its options stay in the chat, even after a retry.
- A follow-up waits below the chat until the task takes it. Replies the AI already wrote appear above it. With full history off, headings such as “Changed files” in an earlier answer no longer cut it short on retry.
- Codex answers stay in the chat even if you send a follow-up, press **Stop** or lose the connection just as the answer finishes.
- In chat excerpts sent to helpers, Nexus hides more passwords, including those in database addresses. Placeholders in code stay readable.
- When you ask in English on a Korean PC, small Codex models now write files in English.
- Answers from small Codex models no longer start with an extra `<title>` line.

<details>
<summary>한국어</summary>

- 대화를 열거나 작업을 시작하거나 중지할 때, 추가 요청을 저장할 때도 계속 입력할 수 있습니다. 작업을 시작하지 못하거나 추가 요청을 받기 전에 작업이 실패하면 보내지 못한 내용이 새로 입력한 글 앞에 돌아옵니다.
- **보내기**를 클릭한 뒤에도 바로 이어서 쓸 수 있습니다. 작업 상태가 바뀌어도 입력하던 칸에서 계속 쓸 수 있습니다.
- **이번만 허용**을 두 번 클릭해도 화면에 보이는 요청 하나만 승인됩니다. 답을 두 번 클릭해도 다음 질문에까지 답이 전송되지 않습니다.
- 승인 요청이 창보다 길면 이제 첫 줄부터 보이므로 무엇을 허용하는지 먼저 확인할 수 있습니다.
- 쓰던 글을 그대로 둔 채 메시지 입력창 위에서 질문에 답할 수 있습니다. 긴 메시지가 대기 중이어도 질문은 보기 바로 위에 표시됩니다. 긴 보기는 줄을 바꿔 끝까지 보여 줍니다. 숫자로 답을 시작하려면 **↓** 키로 답변 칸까지 내려가거나 답변 칸을 클릭하세요.
- 작업을 준비하거나 폴더를 기다릴 때 같은 설정으로 보낸 추가 요청은 AI가 받을 수 있을 때 바로 전달됩니다. 전달되기 전에 작업이 끝나고 그사이 설정을 바꿨다면 추가 요청은 입력창에 돌아옵니다.
- 메시지 입력창에서는 `/permissions`와 `/compact` 외의 명령어를 보내지 않으니 `/review` 대신 “코드를 검토해 줘”처럼 요청하세요.
- `/compact` 뒤에 글을 붙였는데 명령을 보내지 못하면 명령 전체가 입력창에 돌아옵니다. 뒤에 쓴 글이 다른 슬래시 명령어로 시작하면 두 명령 모두 실행하지 않습니다.
- 아직 시작하지 않은 요청에도 권한 변경이 적용되면 알려 줍니다.
- Nexus를 닫으면 **Esc**를 누른 것처럼 모든 대화에서 진행 중인 작업이 멈춥니다.
- 대화를 다시 열면 진행 상황이 접혀 있어도 완료된 답변은 그대로 보입니다.
- 질문에 답하기 전에 연결이 끊겨도 질문과 보기는 대화에 남습니다. 다시 시도한 뒤에도 볼 수 있습니다.
- 추가 요청은 대화 아래에서 기다리다가 작업에 접수되면 AI가 이미 쓴 답변 뒤에 표시됩니다. 전체 대화 기록을 꺼도 이전 답변에 ‘Changed files’ 같은 제목이 있으면 다시 시도할 때 그 뒤의 내용까지 전달합니다.
- Codex가 답변을 마칠 때 추가 요청을 보내거나 **중단**을 눌러도 답변이 대화에 남습니다. 그 순간 연결이 끊겨도 마찬가지입니다.
- 도우미에게 보내는 대화 발췌문에서 데이터베이스 주소에 들어 있는 비밀번호까지 더 잘 가립니다. 코드의 자리표시자는 그대로 보입니다.
- 한국어 PC에서 영어로 요청하면 이제 작은 Codex 모델도 파일을 영어로 작성합니다.
- 작은 Codex 모델의 답변 앞에 불필요한 `<title>` 줄이 더 이상 붙지 않습니다.

</details>

## [v0.5.0](docs/releases/v0.5.0.md) · 2026-12-30

- Changing accounts keeps the chat open. Nexus shows when your main AI changes accounts and refreshes that service’s balances. If a client has lost its conversation, your next message or retry can continue from the available Nexus history.
- Claude Code waits for your connectors at startup unless you override that setting. Codex applies your model and effort to `/compact` when supported.
- Selecting answers turns Stop into Send. When an AI asks a question, a leading `/` stays in your reply. Command approvals keep their warnings when the command also needs network access.
- Live answers show Chinese and Japanese as they arrive. Package versions and email addresses stay readable in steps and helper reports. Read summaries count distinct files, even when one command reads several. Line counts use the full result of successful reads.
- Linked images open their destination. Links keep Korean path and query names. More folder and chat management errors appear in English when you select English.
- Helper approvals show the files the main AI listed. If you deny any request and immediately press Stop, the next AI knows you declined.
- In Auto and Ask for approval, Codex reviews network access or asks you even if your settings allow it. Nexus checks for new files such as `.env.local` before each Antigravity task.
- When you change both AI and permission, the waiting message shows both. After Stop, undelivered follow-ups stay marked until delivery, even after reopening the chat.
- If **Stop**, a usage limit, or an error cuts off the main AI’s answer, the unfinished text stays in the chat as a progress update.
- Deleting the open chat resets model and effort to Auto. You can choose a startup folder with **Remember the last workspace** off.
- When a read of several files fails, the steps show the failure and any exit code without exposing file contents.
- When you switch AIs in a long chat, the next AI gets more of your original messages, the questions behind short replies and relevant passages from earlier answers. With full history on, it can also see which tasks you stopped.
- Codex keeps helpers and chat history search available when you switch to a model that needs the full tool descriptions. Antigravity receives changes to your instructions and helper settings as you continue the chat.
- Claude Code and Antigravity can change model and effort while keeping their connections open. If the client cannot apply the change, Nexus reopens the conversation before sending your message.
- Nexus can prepare a client and its connectors when you start typing or switch AIs with a draft open. Your draft stays in the editor until you send it.
- Nexus masks recognized passwords and tokens in live and reopened progress, `recall` results, helper excerpts and reports. The next main AI receives the recorded wording, including credentials in answers completed before a stop.
- Turning off a helper also stops its waiting jobs from starting. If Claude Code says your account cannot use a model, you can read its explanation in the chat or on the helper card and choose another model.
- Automatic model selection handles lists made up of new model families. You can select longer model names. Claude replies are kept when the client omits the selected model’s `[1m]` suffix or reports its dated revision.
- **Retry** stays available when Nexus cannot prepare your next request.
- A message sent just as an answer ends now waits and sends automatically. Stop returns it to the editor.
- File names keep non-breaking spaces when you paste them. Images in answers appear as links you can open yourself.
- Permissions you choose during a task stay with that chat, even if the project default changes later.
- Messages and answers keep the indentation on the first line. With full history on, the next AI knows who wrote each answer.
- Claude Code’s answers appear once and in order as it handles queued messages or hears back from background agents.
- If you reopen a chat, retry and switch AIs, the next AI gets earlier completed answers even with history off.
- If Nexus can’t read your groups, it lists your chats without them. A login check that times out no longer clears usage or balances.

<details>
<summary>한국어</summary>

- 다른 계정으로 로그인해도 대화를 이어갑니다. 메인 AI의 계정이 바뀌면 대화에 표시하고 해당 서비스의 한도를 다시 조회합니다. 클라이언트에서 대화 기록이 사라져도 다음 메시지나 다시 시도 때 Nexus에 남은 기록으로 이어갈 수 있습니다.
- 별도로 설정하지 않았다면 Claude Code가 시작할 때 커넥터 연결을 기다립니다. 해당 기능을 지원하는 Codex에서는 선택한 모델과 추론 강도로 `/compact`를 실행합니다.
- 여러 답을 고르는 질문에서 답을 선택하면 중지 버튼이 전송 버튼으로 바뀝니다. 질문에 `/`로 시작하는 답을 쓰면 그대로 전달합니다. 네트워크 권한을 함께 요청해도 명령 실행 경고가 그대로 보입니다.
- 중국어와 일본어 답변도 작성 중에 보입니다. 작업 내역과 도우미 보고서에서 패키지 버전과 이메일 주소를 그대로 읽을 수 있습니다. 한 명령으로 여러 파일을 읽어도 파일마다 한 번씩 셉니다. 읽은 줄 수는 성공한 작업의 전체 결과로 계산합니다.
- 링크가 있는 이미지를 누르면 연결된 페이지가 열립니다. 주소의 경로나 검색어에 한글이 들어가도 링크가 이어집니다. 영어로 설정한 경우 폴더와 대화 관리 중 발생하는 오류도 영어로 표시합니다.
- 도우미에게 일을 맡길지 묻는 카드에 메인 AI가 지정한 파일이 보입니다. 어떤 승인 요청이든 거절하고 바로 중단해도 다음 AI에게 거절 사실을 알립니다.
- 자동과 직접 승인에서는 개인 설정이 네트워크 접근을 허용해도 Codex가 검토하거나 사용자에게 묻습니다. Nexus는 Antigravity로 작업을 시작할 때마다 `.env.local` 같은 새 파일이 있는지 확인합니다.
- AI와 권한을 함께 바꾸면 대기 중인 메시지에 둘 다 표시됩니다. 중단 후 대화를 다시 열어도 아직 전달하지 못한 추가 요청에는 전달될 때까지 표시가 남습니다.
- **중단**을 누르거나 사용 한도나 오류로 메인 AI의 답변이 끊기면 그때까지 쓴 내용이 진행 상황으로 대화에 남습니다.
- 열린 대화를 삭제하면 모델과 추론 강도가 자동으로 돌아갑니다. **마지막 작업 폴더 기억**을 꺼도 시작 폴더를 지정할 수 있습니다.
- 여러 파일을 한꺼번에 읽다가 실패하면 작업 내역에 파일 내용은 숨기고 실패 여부와 전달받은 종료 코드만 표시합니다.
- 긴 대화에서 AI를 바꾸면 새 AI에게 사용자가 쓴 원문을 더 많이 전합니다. 짧은 답을 하기 전에 받은 질문과 이전 답변에서 이번 요청과 관련된 부분도 함께 전합니다. 전체 대화를 보관하면 사용자가 중단한 작업도 알려 줍니다.
- Codex에서 도구 설명이 모두 필요한 모델로 바꿔도 도우미와 대화 기록 검색을 쓸 수 있습니다. Antigravity와 대화하는 중에 지침이나 도우미 설정을 바꾸면 다음 요청 때 변경 사항을 전합니다.
- Claude Code와 Antigravity에서 연결을 유지한 채 모델과 추론 강도를 바꿀 수 있습니다. 클라이언트가 변경을 적용하지 못하면 메시지를 보내기 전에 같은 대화를 다시 엽니다.
- 입력을 시작하거나 작성 중에 AI를 바꾸면 선택한 클라이언트와 커넥터를 미리 준비할 수 있습니다. 전송하기 전까지 작성 중인 내용은 입력창에만 남습니다.
- 실시간으로 보거나 다시 연 작업 과정, `recall` 검색 결과, 도우미에게 보낸 발췌문과 도우미 보고서에서는 비밀번호와 토큰으로 인식한 값을 가립니다. 다음 메인 AI에게는 중단 전에 완성한 답변의 비밀번호와 토큰도 기록된 그대로 전달합니다.
- 도우미를 끄면 대기 중이던 일도 시작하지 않습니다. Claude Code가 현재 계정에서 모델을 쓸 수 없다고 알리면 대화나 도우미 카드에서 이유를 읽고 다른 모델을 고를 수 있습니다.
- 목록에 새 계열의 모델만 있어도 자동으로 모델을 선택합니다. 이름이 더 긴 모델도 고를 수 있습니다. Claude가 선택한 모델 이름에서 `[1m]`을 빼거나 버전 날짜를 붙여 보고해도 답변을 유지합니다.
- Nexus가 다음 요청을 준비하지 못해도 중단된 작업을 **다시 시도**할 수 있습니다.
- 답변이 끝나는 순간 보낸 메시지도 잠시 기다렸다가 자동으로 전송됩니다. 중지하면 입력창으로 돌아옵니다.
- 파일 이름을 붙여넣을 때 줄 바꿈 없는 공백을 그대로 유지합니다. 답변 속 이미지는 직접 열어 볼 수 있는 링크로 표시합니다.
- 작업 중 대화에서 선택한 권한은 나중에 프로젝트 기본값을 바꿔도 유지됩니다.
- 메시지와 답변의 첫 줄 들여쓰기를 유지합니다. 전체 대화를 보관하면 이전 답변을 누가 썼는지 새 AI에게 전합니다.
- Claude Code가 대기 중인 메시지에 차례로 답하거나 하위 에이전트의 보고를 받아도 답변이 순서대로 한 번씩만 보입니다.
- 기록을 꺼도 대화를 다시 열어 재시도한 뒤 AI를 바꾸면 먼저 끝난 답변도 다음 AI에게 전달합니다.
- 그룹 정보를 읽지 못하면 그룹 없이 대화 목록을 표시합니다. 로그인 확인 시간이 초과돼도 사용량과 남은 한도는 유지됩니다.

</details>

## [v0.4.5](docs/releases/v0.4.5.md) · 2026-12-30

- **`/compact`** keeps the interrupted task available for retry. Claude Code accepts a focus for the summary. Codex takes the command on its own. Antigravity can run a request after compaction. If there is a task to retry, use the command alone first. Mentioning the command in a sentence leaves it in your message.
- Reopening an interrupted chat, compacting it and opening it again keeps track of who changed each file. Nexus can still assign an independent reviewer.
- Codex can choose a helper’s service, model and effort when you switch a role to automatic. If an older Codex session lacks those options, Nexus explains the handoff to a new session and defers that upgrade during a retry.
- Small edits to custom instructions no longer tell the AI to discard the rule you just edited. Claude Code gets changes again after a failed attempt. Nexus limits how much older instruction text it sends to Antigravity.
- Nexus retries a failed settings read and warns you to check the model and effort if it still fails. It keeps pending choices together and protects read-only access against a delayed save.
- Antigravity can send a limit or error in several pieces or repeat an old usage count. Nexus now recognizes these interruptions and keeps the retry available.

<details>
<summary>한국어</summary>

- **`/compact`**로 요약해도 중단된 작업을 다시 시도할 수 있습니다. Claude Code에서는 뒤에 요약할 때 집중할 내용을 적을 수 있습니다. Codex에서는 명령만 쓰세요. Antigravity에서는 뒤에 적은 요청을 요약한 다음 실행합니다. 다시 시도할 작업이 남아 있으면 먼저 명령만 쓰세요. 문장 중간에 쓴 명령은 일반 대화로 보냅니다.
- 파일을 고치다 중단한 대화를 다시 열고 요약한 뒤 또 열어도 누가 어떤 파일을 고쳤는지 남습니다. 다른 AI에게 검토를 맡길 때 이 기록을 씁니다.
- 대화 중에 도우미 역할을 자동으로 바꾸면 Codex가 서비스, 모델, 추론 강도를 고를 수 있습니다. 이전 Codex 세션에 선택 항목만 빠져 있으면 다시 시도할 때는 기존 세션을 유지하고 새 요청부터 안내 후 새 세션으로 이어갑니다.
- 사용자 지정 지침을 조금 고쳤을 때 해당 지침을 버리라는 안내가 함께 가지 않습니다. Claude Code에서 요청이 실패하면 다음 요청 때 변경 사항을 다시 전합니다. Antigravity에 전달하는 과거 지침의 분량도 제한합니다.
- 설정 읽기에 실패하면 다시 시도하고, 그래도 읽지 못하면 모델과 추론 강도를 확인하라고 안내합니다. 저장을 기다리는 선택을 함께 유지하고, 늦게 끝난 저장이 읽기 전용 권한을 풀지 않도록 했습니다.
- Antigravity가 한도나 오류 안내를 여러 조각으로 나눠 보내거나 이전 사용량을 다시 보내도 작업이 끊긴 것을 인식하고 다시 시도할 수 있게 합니다.

</details>

## [v0.4.4](docs/releases/v0.4.4.md) · 2026-12-29

- **`/compact`** is no longer treated as a message. An interrupted task keeps its retry, no other AI hears of the command and helpers still see the last two exchanges. If the client can’t compact, for example because of a limit, Nexus shows the reason and changes nothing.
- `/compact` also works right after you reopen a shared chat from v0.4.0 to v0.4.2, and with an empty line below it.
- With **Save full chat history** off, another AI only gets the short record of recent turns. Before, it could still get turns in full that were saved before you turned the setting off.
- Switching to another AI no longer leaves out the oldest turns of a chat with more than 60 short ones.
- If Antigravity breaks off, for example because of a lost connection, a content filter or a limit in a reopened or compacted session, Nexus shows the reason and offers a retry. Before, it showed the task as finished.
- Nexus recognizes Codex limits that only mention credits, a spend cap or a larger plan.
- Claude Code follows your current instructions and permission also when a change was stopped halfway or compacted, and you then took it back.
- When you change or delete **Custom instructions** during a chat, every AI now hears which ones no longer apply. Small models could go on with them. Antigravity also follows your first instructions again when you go back to them.
- Shortcuts such as **Ctrl+N** and closing Nexus ask before they discard unsaved custom instructions.
- The model, effort and permission you choose are saved even if the chat’s settings were damaged or locked when it opened. A permission chosen in another window stays, and confirming read-only is saved. If the last task was cut short, a chat with damaged settings opens with the model and effort of that task.
- If a model list can’t be read while a message waits for its turn, the chat keeps the list it had.
- A helper that stops because the main AI’s task ended no longer says that you canceled it.

<details>
<summary>한국어</summary>

- `/compact`를 더 이상 메시지로 다루지 않습니다. 중단된 작업의 다시 시도가 그대로 남고, 다른 AI에게 이 명령을 전하지 않으며, 도우미도 마지막 두 문답을 그대로 참고합니다. 한도 등으로 압축하지 못하면 이유를 보여 주고 아무것도 바꾸지 않습니다.
- v0.4.0~v0.4.2의 공용 대화를 다시 열고 바로 `/compact`를 쓸 수 있습니다. 명령 아래에 빈 줄이 있어도 됩니다.
- **앱에서 전체 대화 보관**을 끄면 다른 AI에는 최근 문답의 짧은 기록만 전달합니다. 이전에는 끄기 전에 저장한 문답이 통째로 전달될 수 있었습니다.
- 짧은 문답이 60회를 넘는 대화에서 다른 AI로 바꿔도 오래된 문답이 빠지지 않습니다.
- Antigravity의 작업이 연결 끊김, 콘텐츠 필터, 다시 열거나 압축한 세션의 한도 등으로 멈추면 이유를 보여 주고 다시 시도할 수 있습니다. 이전에는 완료로 표시했습니다.
- 크레딧 부족, 지출 한도, 요금제 안내만 표시하는 Codex의 한도도 한도로 인식합니다.
- 지침이나 권한을 바꾼 뒤 작업을 중단하거나 압축하고 다시 원래대로 돌려도 Claude Code가 현재 설정을 따릅니다.
- 대화 도중 **사용자 지정 지침**을 바꾸거나 지우면 더는 적용하지 않는 지침을 각 AI에 알려 줍니다. 이전에는 작은 모델이 지운 지침을 계속 따를 수 있었습니다. 처음 지침으로 되돌리면 Antigravity도 처음 지침을 다시 따릅니다.
- 저장하지 않은 사용자 지정 지침이 있으면 **Ctrl+N** 같은 단축키를 쓰거나 Nexus를 닫기 전에 묻습니다.
- 대화를 열 때 설정 기록이 손상됐거나 잠겨 있었어도 그 뒤에 고른 모델, 추론 강도, 권한을 저장합니다. 다른 창에서 고른 권한은 유지하고, 읽기 전용을 그대로 고른 것도 저장합니다. 마지막 작업이 중단된 대화는 설정이 손상돼도 그 작업의 모델과 추론 강도로 엽니다.
- 메시지가 차례를 기다리는 동안 모델 목록을 읽지 못하면 대화가 쓰던 목록을 유지합니다.
- 메인 AI의 작업이 끝나 멈춘 도우미를 사용자가 취소한 것으로 표시하지 않습니다.

</details>

## [v0.4.3](docs/releases/v0.4.3.md) · 2026-12-29

- Every chat now keeps one session per AI, whatever model, effort, permission or helper settings you change. Before, Antigravity could start over after such a change. Turns an AI missed reach it in full up to about 49,500 characters. Longer gaps are summarized, and it can look up the rest.
- The **Shared chat** switch is gone. Its history lookup is always available. Write **Custom instructions** for every chat under **Settings → Main AI and helpers**. They replace the pinned instruction of single chats, which is no longer used.
- Type **`/compact`** to let the selected AI shorten its own conversation. The chat also shows when Codex or Claude Code does this by itself.
- Changed rules now reach Claude Code and Antigravity in a running chat. Both kept the ones a conversation had started with, such as an earlier helper assignment or a read-only note.
- If a model list can’t be read, Nexus keeps the last one and asks again within a minute. Retry, helpers and waiting messages go on with it.
- Damaged settings of a chat no longer block it. It opens read-only with a notice, and your next choice replaces the damaged entry.
- A limit that Antigravity reaches during its work now ends the task as interrupted, with its progress and a retry.
- Codex can use a helper role that you turn on during a chat.
- With code, documents and review all set to **Always**, the review is no longer forgotten once the work is done.

<details>
<summary>한국어</summary>

- 모델, 추론 강도, 권한이나 도우미 설정을 바꿔도 대화마다 AI당 세션 하나를 유지합니다. 이전에는 Antigravity가 새로 시작할 때가 있었습니다. AI가 놓친 문답은 약 49,500자까지 그대로 전달합니다. 더 길면 요약하고 나머지는 AI가 찾아볼 수 있습니다.
- **공용 대화** 스위치를 없앴습니다. 대화 기록 검색은 항상 쓸 수 있습니다. 모든 대화에 적용할 **사용자 지정 지침**은 **설정 → 메인 AI와 도우미**에 적으세요. 대화마다 적던 고정 지침은 더 이상 쓰지 않습니다.
- `/compact`를 입력하면 고른 AI가 자기 대화를 요약해 줄입니다. Codex나 Claude Code가 스스로 줄일 때도 대화에 표시합니다.
- 바뀐 규칙이 진행 중인 대화의 Claude Code와 Antigravity에도 전달됩니다. 이전에는 처음의 도우미 지정이나 읽기 전용 안내가 계속 남았습니다.
- 모델 목록을 읽지 못하면 마지막 목록을 유지하고 1분 안에 다시 조회합니다. 다시 시도, 도우미, 대기 중인 메시지도 이 목록으로 이어갑니다.
- 대화 설정이 손상되어도 대화를 쓸 수 있습니다. 읽기 전용으로 열어 알려 주고, 다음에 고르는 값이 손상된 기록을 대신합니다.
- Antigravity가 작업 도중 한도에 도달하면 완료가 아니라 중단으로 표시하고, 진행 내용과 다시 시도를 남깁니다.
- 대화 도중 켠 도우미 역할을 Codex도 쓸 수 있습니다.
- 코드, 문서, 검토를 모두 **항상 맡기기**로 정해도 작업이 끝난 뒤의 검토를 빠뜨리지 않습니다.

</details>

## [v0.4.2](docs/releases/v0.4.2.md) · 2026-12-29

- Retry keeps the original main AI. If the default changes, a new message sent during the retry goes to the AI shown in the composer. Enter queues it and Ctrl+Enter hands it over immediately with the default shortcuts.
- Research helpers can check identical instructions and files independently when their service, model or reasoning level differs. Repeated requests to the same researcher still share one open job.
- With full history enabled, Nexus keeps the files the main AI reported before an interruption and remembers which service edited them. A later review can take that into account.
- If saved settings cannot be read, a pending model choice no longer hides the warning. Nexus asks before replacing an unreadable shared chat instruction.
- Deleting a chat schedules cleanup of verified Antigravity profiles dedicated to that chat. Cleanup runs with Antigravity enabled after a grace period of at least six hours. Profiles in use, shared across chats or of uncertain ownership stay in place.

<details>
<summary>한국어</summary>

- 다시 시도할 때는 원래 메인 AI를 유지합니다. 기본 AI를 바꾼 뒤 재시도 중 새 요청을 보내면 입력창에 표시된 AI가 받습니다. 기본 단축키에서 Enter는 다음 차례에 예약하고 Ctrl+Enter는 바로 넘깁니다.
- 같은 질문과 파일도 조사 담당의 서비스, 모델 또는 추론 강도가 다르면 각각 조사합니다. 같은 담당에게 진행 중인 요청을 반복하면 기존 작업을 함께 사용합니다.
- 전체 대화를 보관하면 중단 전에 메인 AI가 보고한 변경 파일과 수정한 서비스를 기록합니다. 대화를 다시 열고 검토를 맡길 때도 이 기록을 참고합니다.
- 모델 설정을 저장하는 중에도 이전 설정을 읽지 못하면 경고를 표시합니다. 확인할 수 없는 공용 대화 고정 지침을 덮어쓰기 전에 사용자에게 묻습니다.
- 대화를 삭제하면 해당 대화 전용으로 확인된 Antigravity 폴더를 정리 대상으로 등록합니다. 최소 6시간이 지나고 Antigravity가 켜져 있을 때 정리합니다. 사용 중이거나 여러 대화가 함께 쓰거나 소유를 확인할 수 없는 폴더는 남겨 둡니다.

</details>

## [v0.4.1](docs/releases/v0.4.1.md) · 2026-12-28

- Retry carries interrupted work into a different client session and lets earlier sessions catch up. It retries failed model discovery once.
- Preserve pending chat settings across failed reads. Keep unstarted helpers distinct from failed ones.
- Recover readable search results, distinguish completed answers from progress and keep the first request alongside later corrections in helper excerpts.
- Handle early Codex subagent status changes, isolate Antigravity shared chat settings and recognize more quota notices.

<details>
<summary>한국어</summary>

- 다시 시도할 때 다른 세션에도 끊긴 작업의 진행 상황을 전달합니다. 모델 목록 조회에 실패하면 한 번 더 확인합니다.
- 설정을 읽지 못해도 저장 대기 중인 선택을 유지하고, 시작 전에 중단한 도우미를 실행 오류와 구분합니다.
- 일부 기록이 손상돼도 읽을 수 있는 내용을 검색합니다. 완료 답변과 진행 메모를 구분하고 도우미에게 첫 요청과 최신 정정을 함께 전달합니다.
- Codex 하위 에이전트의 초기 상태 변화를 처리하고, Antigravity 공용 대화별 설정을 분리하며 더 다양한 사용 한도 안내를 인식합니다.

</details>

## [v0.4.0](docs/releases/v0.4.0.md) · 2026-12-28

- Shared chat starts disabled. Turn it on for one chat to pin instructions, let the main AI search that chat and give helpers short excerpts with their assignments.
- Switching services carries over selected exchanges and helper results. Without full history, only recent recovery summaries are available for earlier turns.
- Codex uses a separate session for shared chat. Antigravity can keep the shared session ID across model and effort changes with the same access.
- If you stop while waiting for a helper, shared chat distinguishes completed answers from progress notes. Pending Antigravity tool requests that Nexus has not taken when the turn ends expire with that turn.
- When Antigravity returns only its individual quota notice, Nexus keeps pending messages and reports for retry and marks the task as unfinished.

<details>
<summary>한국어</summary>

- 공용 대화는 기본으로 꺼져 있습니다. 원하는 대화에서 켜면 지침을 고정할 수 있습니다. 메인 AI는 그 대화의 기록을 검색하고 도우미는 맡은 일과 함께 짧은 발췌문을 받습니다.
- 서비스를 바꾸면 관련 문답과 도우미 결과를 이어받습니다. 전체 기록을 끄면 이전 문답은 최근 복구용 요약만 전달합니다.
- Codex는 공용 대화에 별도 세션을 씁니다. Antigravity는 권한이 같으면 모델이나 추론 강도를 바꿔도 공용 대화의 세션 번호를 유지할 수 있습니다.
- 도우미를 기다리다 중지한 경우 공용 대화는 완성된 답과 진행 메모를 구분합니다. Antigravity에서 작업이 끝날 때까지 접수되지 않은 도우미 요청은 다음 작업으로 넘어가지 않습니다.
- Antigravity가 개인 사용 한도 안내만 보내면 작업을 끝내지 못한 것으로 표시합니다. 전달되지 않은 메시지와 보고서는 다시 시도할 때까지 보관합니다.

</details>

## [v0.3.7](docs/releases/v0.3.7.md) · 2026-12-28

- An unrelated status arriving while a Codex subagent starts can no longer make Nexus miss its approval request or file report.
- An open edit preview follows the latest proposal. An old path or withdrawn diff disappears from the expanded row.
- The Claude Code status test now waits for the window to show the action before the mock client continues.

<details>
<summary>한국어</summary>

- Codex 하위 에이전트가 시작할 때 다른 작업의 종료 신호가 끼어들어도 해당 에이전트의 승인 요청과 파일 보고를 계속 받습니다.
- 승인 전에 수정안이 바뀌면 작업 내역의 미리보기도 최신 내용으로 바뀝니다. 이전 경로와 철회한 변경 내용은 지웁니다.
- Claude Code 상태 표시 시험은 창에서 해당 동작을 확인한 뒤에 모의 클라이언트가 다음 단계를 진행하도록 바꿨습니다.

</details>

## [v0.3.6](docs/releases/v0.3.6.md) · 2026-12-28

- Repeated usage reports from a running Codex subagent no longer inflate the displayed total when the same snapshot returns after a larger one.
- Codex tracks approvals, file changes and usage separately for each subagent turn. Offline tests replay synthetic events based on the three supported clients.

<details>
<summary>한국어</summary>

- 실행 중인 Codex 하위 에이전트의 사용량이 늘어난 뒤 앞서 받은 수치가 그대로 다시 와도 중복으로 더하지 않습니다.
- Codex 하위 에이전트가 수행한 작업별로 승인, 파일 변경, 사용량을 따로 처리합니다. 세 클라이언트의 신호 형태를 본뜬 모의 시험을 추가했습니다.

</details>

## [v0.3.5](docs/releases/v0.3.5.md) · 2026-12-28

- Retry keeps the original main service, model and reasoning level. Messages sent before a question keep their place after a failed read. Saved follow-up answers survive a restart and an AI switch.
- A client update can no longer silently change a waiting assignment. Refreshing a connection updates other open chats and checks the client behind a launcher.
- Closing settings during a refresh no longer leaves callbacks pointing at deleted controls. Closing the app checks for unsaved permission selections.
- Late Codex subagent activity stays out of the next turn. Nexus keeps a completed parent answer when a child stops, identifies policy blocks in Antigravity, and marks missing Claude usage.
- Cancelling a close after a save error lets the chat finish opening with its saved model and reasoning level. Usage refresh remains available. Reopened chats show follow-ups in their original order.
- Retry checks Claude Code again if its last model lookup returned temporary aliases. Codex keeps file results reported after the parent stops waiting and ignores replayed usage from earlier tasks. A PowerShell access error can mark a helper as limited.
- Within one request, Codex can finish an earlier edit after its subagent starts another turn. Repeated parent notifications leave the new turn open.

## [v0.3.4](docs/releases/v0.3.4.md) · 2026-12-28

- Settings shows the connected CLI version and which launch options Nexus could verify locally.
- A request queued for a folder returns to the editor if the client changes. A late usage reading cannot replace newer account information.
- When a client changes, the next request checks the new executable and refreshes its models. A missing option stops the affected task before dispatch. Nexus keeps the permission you chose.

## [v0.3.3](docs/releases/v0.3.3.md) · 2026-12-28

- Each attempt keeps its own answers, token counts and file tracking. A delayed update from a helper cannot appear on the next task's activity panel.
- Saving the result again does not count the answer twice. A retry includes messages that arrived while the earlier attempt was stopping, even after a save error.
- If the permission check fails before the AI starts, the unsent request stays available in the editor.

## [v0.3.2](docs/releases/v0.3.2.md) · 2026-12-28

- If you stop a task while a helper works, the AI that goes on is told so once. Before, Claude and Codex didn't know, and could hand the same work over again.
- A helper result that was ready at the very moment you stopped is passed on.
- Stopping while Nexus asks whether a helper may start no longer counts as declining it.
- If saving fails during a task, the answer, tokens, changed files and the real reason for the end stay. A task you stopped no longer offers a retry.
- An answer that was already complete stays when you stop while its helpers still work or while the AI goes on with a message you added. Before, Codex and Antigravity could lose it.
- A message that arrives just as an answer ends goes out before your next request, also when the chat file is locked at that moment and after a restart.
- A helper that ends late no longer reaches into the next task, and a stop waits about 12 seconds at most instead of 24.
- **Retry** tells the AI to take up a stopped helper's work as well.
- A timeout closes the old client. Different questions can have identical answers, and a reply marked for another Claude request is discarded.
- If a chat is busy before the first save, your unsent request goes back into the editor. Unread instructions survive another failed save and an AI switch with full history off.
- A task stopped before it starts no longer lists the previous task’s files. Moving the progress bar now releases its previous layout item to avoid a window error.

## [v0.3.1](docs/releases/v0.3.1.md) · 2026-12-27

- Claude can hand over research and reviews in a read-only chat. Before, every attempt was refused without asking you.
- An AI that missed something you said when a task was stopped still gets it when you return to it, also if another AI worked in between.
- What an AI has not received goes out in the order you said it. An older instruction no longer comes after its correction, also when you try a task again.
- Nexus tells by a number, not by the text, whether an added message or a helper’s report has arrived. A task that fails counts as no proof.
- Each report that Antigravity takes is confirmed on its own, once it has shown both ends of it. A report that was read isn’t sent again.
- Words that a v0.3.0 chat still holds for an AI go out once after the update.
- A notice names a role that is newly affected after you change the permission.
- **Not reported** also appears if a subagent of Codex works twice and gives its tokens only once, and an empty, late or repeated token message no longer raises the total.

## [v0.3.0](docs/releases/v0.3.0.md) · 2026-12-27

- Antigravity can hand work to helpers when it is the main AI, with every permission.
- In a read-only chat, only research and reviews are handed over. One request gets one review.
- Helper reports, your answers and added messages count as received only when the AI’s client shows that it has them. Until then they are kept in the chat, and your own words are passed on in full.
- A helper ends as done, partly blocked, not finished or stopped, going by what its client reports.
- Work that fits a role goes to the AI you set for it. Every AI keeps its own subagents for the rest, and their files and tokens are now counted.
- When Claude Code answers while its own subagents are still working, Nexus waits for them. Before, their work was cut off.
- **Always** covers small tasks too. If the assigned AI can’t do the work or you decline the hand-off, the main AI is told to ask you first.
- Antigravity loses less time when its sandbox refuses a command.
- Nexus runs in one window. Starting it again brings the open window forward. Several chats still work at the same time in it.
- Instructions you add during a task reach the next AI one by one and in the order you gave them, even after a long request. In v0.2.7 they could be left out when the task failed or the full chat record was turned off.
- If a stopped task or a full answer can’t be saved, Nexus keeps it and saves it again by itself, also while you use another chat. If that still fails when you close Nexus, it asks first.
- With the full chat record turned off, the next AI can tell your answers to questions from the AI’s own.
- Older read-only chats set to Haiku work again.
- The start page shows the version and useful links. Single icons, such as the send arrow, are centered.

<details>
<summary>한국어</summary>

Nexus가 창 하나로 실행됩니다. 다시 실행하면 열려 있던 창이 앞으로 나오고, 그 안에서 여러 대화가 전처럼 동시에 작업합니다. Antigravity가 메인 AI일 때도 전체 허용을 포함한 모든 권한에서 도우미에게 일을 맡길 수 있습니다. 읽기 전용 대화에서는 조사와 검토만 맡기고, 검토는 요청마다 한 번입니다. 도우미의 보고, 질문의 답, 추가한 메시지는 AI의 클라이언트가 받았다고 보여 줄 때까지 대화에 보관하고, 사용자가 쓴 말은 줄이지 않고 전달합니다. 도우미의 결과는 완료, 일부 제한, 끝내지 못함, 중지됨으로 나누어 표시합니다. 역할에 맞는 일은 그 역할에 지정한 AI에게 맡기고, 나머지에는 각 AI가 자체 하위 에이전트를 그대로 씁니다. 하위 에이전트가 바꾼 파일과 쓴 토큰도 집계합니다. Claude Code가 먼저 답해도 자체 하위 에이전트가 끝날 때까지 기다립니다. 전에는 그 일이 중간에 끊겼습니다. **항상 맡기기**는 작은 일에도 적용되며, 지정한 AI가 할 수 없거나 맡기기를 거부하면 메인 AI가 먼저 묻도록 합니다. Antigravity는 샌드박스가 명령을 거부해도 시간을 덜 낭비합니다. 긴 요청이라도 작업 중에 추가한 지시가 하나씩, 말한 순서대로 다음 AI에게 전달됩니다. v0.2.7에서는 작업이 실패했거나 전체 대화 기록을 껐을 때 빠질 수 있었습니다. 중단한 작업이나 전체 답변을 저장하지 못하면 보관했다가 자동으로 다시 저장하며, 다른 대화를 쓰는 동안에도 계속합니다. Nexus를 닫을 때도 저장하지 못하면 닫기 전에 묻습니다. 전체 대화 기록을 꺼도 다음 AI가 질문에 대한 내 답과 AI의 답을 구분합니다. Haiku로 설정된 예전 읽기 전용 대화가 다시 작동합니다. 시작 화면에 버전과 유용한 링크를 표시하고, 전송 화살표 같은 단독 아이콘을 가운데에 맞췄습니다.

</details>

## [v0.2.7](docs/releases/v0.2.7.md) · 2026-12-26

- The permission you picked last is kept even if saving fails several times, you reopen the chat or you close Nexus. In v0.2.6 a chat could go back to an earlier permission, including full access.
- A long answer stays complete if the end of the task can’t be saved.
- If an AI only leaves a progress update, the next AI gets it. Messages added to a failed task are passed on once.
- What an AI did before a task failed is still there after you restart Nexus.
- Antigravity and repeated tasks also say **Finished without an answer**.
- Nexus closes right away while a very long chat is opening.

<details>
<summary>한국어</summary>

저장이 여러 번 실패하거나 대화를 다시 열거나 Nexus를 닫아도 마지막에 고른 권한이 유지됩니다. v0.2.6에서는 전체 허용을 포함한 이전 권한으로 돌아갈 수 있었습니다. 작업 완료를 저장하지 못해도 긴 답변이 모두 남습니다. AI가 중간 메시지만 남기면 다음 AI가 그 내용을 전달받고, 실패한 작업에 추가한 메시지는 한 번만 전달됩니다. 작업이 실패하기 전까지 한 일은 Nexus를 다시 켜도 보입니다. Antigravity와 재시도한 작업도 답이 없으면 **답변 없이 끝남**으로 표시합니다. 아주 긴 대화를 여는 중에도 Nexus가 바로 닫힙니다.

</details>

## [v0.2.6](docs/releases/v0.2.6.md) · 2026-12-26

- A permission you change during a task applies to your next message. That message now waits for the task to end instead of joining it with the old permission.
- Permissions are saved reliably with two windows open and after a failed save.
- In read-only chats Claude answers directly instead of asking for a plan to be approved. It still can’t change files.
- A message you send right before **Stop** goes along with your next one. Failed attempts and long answers stay in the chat record.
- If an AI ends without a word, the chat says **Finished without an answer** instead of **Task complete**.
- Nexus closes while a long chat is still opening.

<details>
<summary>한국어</summary>

작업 중에 바꾼 권한은 다음 메시지에 적용됩니다. 그 메시지는 이전 권한으로 진행 중인 작업에 들어가지 않고 작업이 끝날 때까지 기다립니다. 창을 두 개 열거나 저장에 한 번 실패해도 권한이 제대로 저장됩니다. 읽기 전용 대화에서 Claude는 계획 승인을 요청하지 않고 바로 답하며, 파일은 여전히 바꿀 수 없습니다. **중단** 직전에 보낸 메시지는 다음 메시지와 함께 전달됩니다. 실패한 작업의 과정과 긴 답변도 대화 기록에 남습니다. AI가 아무 말 없이 끝내면 **작업 완료** 대신 **답변 없이 끝남**으로 표시합니다. 긴 대화를 여는 중에도 Nexus를 닫을 수 있습니다.

</details>

## [v0.2.5](docs/releases/v0.2.5.md) · 2026-12-26

- A waiting message always keeps the permission you picked. If Nexus can’t save its record during a task, the message goes back to the input box instead of starting with the project’s default permission.
- A permission that couldn’t be saved is saved again, two windows no longer overwrite each other’s choices, and a chat with a damaged record opens as read-only.
- **Ctrl+Enter** no longer stops the task while the AI asks a question or needs an approval. After a retry with another model picked, your next message goes to the model you picked.
- Stopping a message that waits for the folder returns it to the input box. Text you type meanwhile stays there.
- The next AI reads questions and answers in the right order, learns that you stopped the task, and gets a summary with a fixed maximum size.
- The fixed instructions Nexus sends to the AIs are now in English. The app and the answers stay in your language.

<details>
<summary>한국어</summary>

기다리던 메시지는 항상 고른 권한으로 실행됩니다. 작업 중 기록을 저장하지 못하면 프로젝트 기본 권한으로 시작하지 않고 입력창으로 되돌립니다. 저장하지 못한 권한은 다시 저장하고, 두 창이 서로의 선택을 덮어쓰지 않으며, 기록이 손상된 대화는 읽기 전용으로 엽니다. AI가 질문하거나 승인을 기다릴 때 **Ctrl+Enter**를 눌러도 작업이 멈추지 않습니다. 다른 모델을 고르고 다시 시도한 뒤 보내는 메시지는 고른 모델로 갑니다. 폴더 차례를 기다리던 메시지를 멈추면 입력창으로 돌아오고, 그동안 쓴 글도 남습니다. 다음 AI는 질문과 답변을 올바른 순서로 받고, 사용자가 멈춘 작업인지도 알며, 요약은 정해진 길이를 넘지 않습니다. Nexus가 AI에게 보내는 고정 지시문은 영어로 바꿨습니다. 앱 화면과 답변은 쓰던 언어 그대로입니다.

</details>

## [v0.2.4](docs/releases/v0.2.4.md) · 2026-12-26

- A helper that finished has a green check, and one that stopped early has a red cross. Commands are green or red in the same way.
- Each chat keeps its own model, effort and permission when you switch chats or restart Nexus. Before, the permission went back to the default, and a model or effort was only kept once you sent a message.
- You can pick another model or effort while a task runs. The message you send then waits and starts when the task ends. **Ctrl+Enter** hands it over at once, and **↑** brings it back.
- Changing the model, effort or permission leaves a short line in the chat.
- Links in answers are now blue, and a click on a file offers to open it or show it in its folder. Before, links looked like plain text.
- Folded lines no longer count failed commands. Open the line to see which one failed.

<details>
<summary>한국어</summary>

일을 마친 도우미는 초록색 체크, 도중에 멈춘 도우미는 빨간색 X로 표시합니다. 명령도 성공은 초록색, 실패는 빨간색입니다. 모델, 추론 강도, 권한은 대화마다 따로 저장되어 다른 대화로 옮기거나 앱을 다시 켜도 유지됩니다. 전에는 권한이 기본값으로 돌아갔고, 모델과 추론 강도는 메시지를 보내야 저장됐습니다. 작업 중에도 모델과 추론 강도를 고를 수 있습니다. 바꾸고 보낸 메시지는 기다렸다가 작업이 끝나면 자동으로 시작합니다. **Ctrl+Enter**를 누르면 바로 넘어가고, ↑ 키를 누르면 입력창으로 돌아옵니다. 모델, 추론 강도, 권한을 바꾸면 대화에 짧은 줄이 남습니다. 답변의 링크는 파란색으로 보이고, 파일을 누르면 열거나 폴더에서 볼 수 있습니다. 전에는 링크가 보통 글자처럼 보였습니다. 접힌 줄에는 실패한 명령의 개수를 더 이상 적지 않습니다. 줄을 펼치면 어떤 명령이 실패했는지 볼 수 있습니다.

</details>

## [v0.2.3](docs/releases/v0.2.3.md) · 2026-12-26

- You can switch between Codex, Claude Code and Antigravity in one chat without losing the thread. The next AI gets every turn it missed, including how far a stopped or failed task came. Before, it got at most four short summaries and nothing about unfinished work.
- The main AI gives each new chat a short title.
- A role you change during a chat now also applies to a Codex chat that is already open. Before, Codex kept the setting it started with.

<details>
<summary>한국어</summary>

한 대화에서 Codex, Claude Code, Antigravity를 바꿔 가며 작업해도 내용이 이어집니다. 다음 AI가 못 본 대화를 모두 요약으로 받고, 중단되거나 실패한 작업은 어디까지 했는지도 받습니다. 전에는 짧은 요약을 최대 4개만 받았고 끝나지 않은 작업의 내용은 빠졌습니다. 새 대화의 제목은 메인 AI가 짧게 정합니다. 대화 중에 역할 설정을 바꾸면 이미 열려 있던 Codex 대화에도 적용됩니다. 전에는 Codex가 시작할 때의 설정을 계속 썼습니다.

</details>

## [v0.2.2](docs/releases/v0.2.2.md) · 2026-12-26

- For a role on **Auto**, the main AI now picks the service, the size of the model and the effort for each part. Before, the service followed a fixed order. Choices you made yourself stay as they are.
- A review on **Auto** no longer goes to an AI that wrote the files in question while another one is free.
- Helpers can change different files at the same time. They take turns if the files overlap or weren’t named.
- **Main AI** shows which roles are left to the main AI, and a helper’s block shows the model it used.
- An Antigravity reviewer gets the list of files in the folder, as a research helper already did.

<details>
<summary>한국어</summary>

역할을 **자동**으로 두면 메인 AI가 일마다 맡길 AI, 모델의 급, 추론 강도를 정합니다. 전에는 맡을 AI가 정해진 순서로 결정됐습니다. 직접 고른 값은 그대로 지킵니다. 검토가 **자동**이면 맡을 수 있는 다른 AI가 있는 한 그 파일을 쓴 AI에게 맡기지 않습니다. 서로 다른 파일을 바꾸는 도우미는 동시에 일하고, 파일이 겹치거나 정해지지 않았으면 차례대로 일합니다. **메인 AI**에 자동인 역할이 표시되고, 도우미 블록을 펼치면 사용한 모델이 보입니다. Antigravity가 검토할 때도 조사할 때처럼 폴더의 파일 목록을 받습니다.

</details>

## [v0.2.1](docs/releases/v0.2.1.md) · 2026-12-26

- Chats that you start in Nexus no longer fill the chat lists of Codex and the ChatGPT app. Nexus also cleans up conversations it created in each AI once no chat uses them.
- Long chats open without freezing the window. More than three progress updates in a row share one line that you can open.
- In the chat list, **⋯** takes the place of the colored dot while you point at a chat. Long titles slide by instead of opening a tooltip, and tooltips are gone.
- Point at **Usage** or **Main AI** to see limits and who does what. Neither needs a click.
- **Activity** no longer opens by itself when a task starts, unless you turn that on in **Settings**.
- The first launch explains the choice of a folder inside the app instead of opening a file dialog at once.
- After a failed turn, a file that something else may have replaced is no longer preselected for deletion.
- A message that a client already received is not sent again if Nexus itself is cut off.
- Chats in a folder and in one of its subfolders no longer change files at the same time.
- A Claude helper that reports wider permissions than it was given is stopped.
- Updated Qt to 6.11.3.

<details>
<summary>한국어</summary>

Nexus에서 시작한 대화는 더 이상 Codex와 ChatGPT 앱의 목록에 쌓이지 않으며, Nexus가 각 AI에 만든 기록은 쓰는 대화가 없으면 자동으로 정리합니다. 긴 대화를 열 때 화면이 멈추지 않으며, 네 개 이상 이어지는 진행 상황은 펼쳐 볼 수 있는 한 줄로 묶습니다. 대화에 마우스를 올리면 색 점 자리에 **⋯**가 나타나고 긴 제목은 옆으로 움직입니다. 마우스를 올릴 때 뜨던 설명은 없앴습니다. **사용량**과 **메인 AI**는 누르지 않고 마우스만 올려 봅니다. 작업을 시작할 때 **작업 현황**이 저절로 열리지 않으며, 설정에서 다시 켤 수 있습니다. 처음 실행하면 파일 탐색기 창이 바로 뜨지 않고 앱 안에서 폴더 선택을 안내합니다. 실패한 작업 뒤 다른 프로그램이 바꿨을 수 있는 파일은 삭제 대상으로 미리 선택하지 않습니다. Nexus가 갑자기 꺼져도 AI가 이미 받은 메시지는 다시 보내지 않습니다. 상위 폴더와 하위 폴더의 대화가 동시에 파일을 바꾸지 않습니다. 허용한 것보다 넓은 권한을 보고하는 Claude 도우미는 중단합니다. Qt를 6.11.3으로 업데이트했습니다.

</details>

## [v0.2.0](docs/releases/v0.2.0.md) · 2026-12-26

- Choose one main AI. It receives your message as written and works with its own client’s tools and connections. Codex leads by default.
- Let the main AI hand code, documents, research or a review to another service. Set each role to **When needed**, **Always** or **Never**, with its own model and effort. Research and review helpers are read-only.
- Run independent parts side by side. The main AI keeps working while helpers run, and every report reaches it before the turn ends. One helper changes files at a time. **Work side by side** turns this off.
- Pick from four permission modes: **Auto** (default), **Ask for approval**, **Read-only** and **Full access**. Settings shows what each one means for each AI. Changing the mode or model keeps the conversation.
- Run several chats. Green means running, amber means a task needs your answer or approval, and blue marks an unread result. Chats in the same folder take turns.
- See the work in the chat as it happens: commands with their results, files read and searched, changed lines, to-do lists, thought summaries and the answer as it is written. Steps in a row share one line that you can open, and each helper has a block of its own in the chat. The running status is part of the chat as well.
- See when a helper is waiting for your approval and why one stopped. The main AI is told as well, so it doesn’t treat a waiting helper as stuck.
- Answer questions in chat with the arrow keys and Enter or type a reply. Stop a task and carry on with your next message. **Stop** also ends programs that Windows keeps apart from the task, such as Python from the Microsoft Store.
- Tell the services apart by color in chats, **Usage** and **Settings**: green for Codex, orange for Claude, blue for Antigravity.
- Work directly in the folder you open. Chats from earlier versions keep their own result folders.
- Open settings and the user guide inside the main window. The main AI, helpers and allowed models share one page.
- Removed the fixed plan, automatic review steps, per-message task options, strategies, default models per service, copying files from the app and the command-line interface.

<details>
<summary>한국어</summary>

메인 AI를 하나 고르면 메시지를 쓴 그대로 받아 해당 공식 클라이언트의 도구와 연결로 작업합니다. 기본은 Codex입니다. 메인 AI는 코드, 문서, 조사, 검토를 다른 서비스에 맡길 수 있고 역할마다 맡기는 방식, 모델과 추론 강도를 정할 수 있습니다. 조사와 검토 도우미는 읽기 전용입니다. 서로 영향을 주지 않는 일은 메인 AI와 도우미가 동시에 진행하며, 파일을 바꾸는 도우미는 한 번에 하나만 일합니다. **동시에 작업**을 끄면 차례대로 실행합니다. 도우미가 승인을 기다리는지, 왜 멈췄는지 대화에서 볼 수 있습니다. 명령과 결과, 읽고 검색한 파일, 바뀐 줄, 할 일 목록, 생각 요약, 작성 중인 답변이 대화에 실시간으로 표시되고 대화와 함께 저장됩니다. 이어지는 작업은 펼쳐 볼 수 있는 한 줄로 묶입니다. 도우미가 하는 일은 도우미마다 대화 안의 블록 하나로 보이며, 작업 중 표시도 대화 안에 있습니다. 권한은 자동(기본), 직접 승인, 읽기 전용, 전체 허용 네 가지이며 설정에서 AI별 동작을 볼 수 있습니다. 모델이나 권한을 바꿔도 대화는 이어집니다. 여러 대화를 열 수 있고 같은 폴더의 대화는 차례대로 실행합니다. 선택한 폴더에서 바로 작업하며 이전 버전 대화의 전용 폴더는 그대로 씁니다. 설정과 사용 가이드는 앱 화면 안에서 열리며 메인 AI, 도우미, 사용할 모델을 한 페이지에서 정합니다. 고정된 작업 단계, 자동 검토 단계, 요청 옵션, 실행 전략, 서비스별 기본 모델, 앱의 파일 복사 기능과 터미널 명령은 없앴습니다. Codex는 초록, Claude는 주황, Antigravity는 파랑으로 대화와 사용량, 설정에서 구분합니다.

</details>

## [v0.1.1](docs/releases/v0.1.1.md) · 2026-12-25

- Use **Settings → Permissions** to save a project default, or use **Permissions** below the message box or `/permissions` to change the current session. All five modes are available in each menu. Click the confirmation button or press Enter to enable full access. Press Esc to cancel.

<details>
<summary>한국어</summary>

설정에서는 프로젝트 기본 권한을, 입력창 아래 **권한**과 `/permissions`에서는 현재 세션 권한을 선택합니다. 모두 같은 5가지 모드를 제공합니다. 전체 허용 경고창에서 확인 버튼이나 Enter로 승인하고 Esc로 취소합니다.

</details>

## [v0.1.0](docs/releases/v0.1.0.md) · 2026-12-25

First Windows release of Nexus in this repository.

- Connect Codex, Claude Code and Antigravity. Assign roles automatically or choose the clients, models and reasoning levels to use.
- Send follow-ups in the same chat, stop work without replaying it and recover interrupted sessions after checking the files.
- Use native permission review for file tasks and handle remaining requests in the conversation. Keep reviews read-only.
- Create a folder for a chat or work in an existing project. Manage saved copies and tracked files when deleting a chat.
- Check reported limits, reset times and token use. Switch the app and built-in guide between English and Korean.

<details>
<summary>한국어</summary>

이 저장소에서 배포하는 첫 Windows 버전입니다. 한 대화에서 세 서비스를 연결하고 역할·모델·추론 강도를 선택할 수 있습니다. 작업 중 요청 추가, 대화 중단과 복구, 서비스별 권한 검토, 대화별 폴더, 저장 사본과 사용량 관리를 지원합니다. 화면과 사용 가이드는 영어와 한국어로 제공됩니다.

</details>
