# Nexus v0.7.2

Use Codex, Claude Code and Antigravity in one workspace. Pick a model directly, give your main AI helpers or let all three work on one question together.

## Get started

1. Open Nexus and select **Choose folder** on the first screen. You can switch folders from the top of the window or press **Ctrl+O**.
2. Open **Settings → Connections** and turn on a service. Sign in through its official command-line app if prompted. Nexus uses your existing subscription. The installer doesn’t include the services or their command-line apps. If an app is missing, select **Install** to run its provider’s official installer.
3. Start a **New chat**, describe what you want to do and press **Enter**. **Shift+Enter** starts a new line. Drop files on the window to refer to them, or paste a picture with **Ctrl+V**. A picture appears as `[Image #1]` and any other file as its full path, both in blue. One **Backspace** removes the whole reference. The AI opens a file you named by its path when it needs the contents.
4. Send your message. The main AI gets it exactly as you wrote it and starts right away. If it needs approval, you’ll see a request in the chat.
5. Follow progress in the chat. The timer shows one token count at a time, ↑ for input or ↓ for output. When the task finishes, both reported counts appear together. A dash means the count is unavailable. Choose **Details** below a reply for file changes and blocked tools.

≈ marks an estimate. As Nexus prepares a new request, ↑ ≈1 counts up based on your message alone. The client’s input count includes cache reads and replaces this estimate. ↓ ≈1 counts up as parts of a thought summary or reply arrive. Nexus doesn’t estimate hidden reasoning. The display may skip numbers to catch up, and short replies can finish before you see any estimates.

The timer combines the main AI and its helpers. Open a helper’s block to see its own counts. Reported counts can be lower than the estimates. Displaying counts makes no extra AI calls. Nexus saves only reported usage.

Live token counts are on by default. Type `/tokens` on its own to hide counts beside the timer and in running helpers. Type it again to show them. This works during a task, and the chat confirms each change. Nexus handles the command locally and remembers the setting for all chats across restarts. Elapsed time, final counts and usage tracking stay available.

Type `/` to choose `/permissions`, `/compact`, `/tokens` or `/model`. Press **Enter** on a row marked `›` to see more choices. On any other row, **Enter** runs the command or confirms your choice. Nexus blocks other slash commands. For a review, type “review the code”.

Type `/model` on its own and press **Enter** to open a list above the message box. You can also select `/model` from the slash menu. Open **Nexus** and select **Auto** or **Assemble**. Choose **Codex**, **Claude** or **Antigravity** to see that service’s models, then pick one to use directly. Use **↑** and **↓** to move, **Enter** to select and **←** to go back. Press **Esc** to close the list without changing your choice. A task already in progress keeps its model.

**Language** — Nexus starts in English. Go to **Settings → Display and input → App language** to choose English, 한국어 or **Use system language**. The interface, permission requests and this guide change together. Messages, filenames and the original text supplied by a service stay as written. Press **Ctrl+,** to open settings, **Esc** or **Back to app** to leave them and **F1** to open this guide, the last page in settings.

## Main AI and helpers

Select **Nexus → Auto** below the message box to use your saved roles. Set them in **Settings → Nexus → Auto**. Point at **AI setup** at the top right to see who does what in this chat, or select it to open these settings. The button isn’t there while you use a model directly.

- **Main AI** handles every message. It reads your files, edits, runs commands and answers. Set it to Codex, Claude Code or Antigravity. **Auto** uses the first connected service, starting with Codex.
- **Helpers** take a part of the work when the main AI hands it over. There are four roles: writing code, writing documents, research and review. Nexus starts with Claude for code and Antigravity for documents and research, if those services are on. Research helpers can check identical instructions and files independently when their service, model or reasoning level differs. Repeated requests to the same researcher still share one open job.
- Set a role’s service to **Auto** and the main AI picks the service, the size of the model and the effort for each part. Anything you choose yourself stays as you set it.
- On **Auto**, a review goes to an AI that didn’t write the files in question. That can be the main AI’s service in a new conversation. If all of them changed those files, the helper that changed the fewest reviews them, and its line says **Also an author**.
- For each role, choose **When needed**, **Always** or **Never**. With **When needed**, the main AI decides. Short tasks are usually faster and use less of your allowance when it does them itself. **Always** tells it to hand over that kind of work every time, also when it is small, and to ask you first if that AI isn’t available.
- Any main AI can call helpers, with every permission. In a read-only chat it hands over research and reviews only.
- Each AI also keeps its own subagents. Work that fits a role goes to the AI you set for that role.

A helper gets the main AI’s instructions word for word and works in the same folder. Its final answer goes back to the main AI as the report. A helper never has more access than the main AI. Research and review helpers are always read-only. If a helper can’t run, the main AI is told. It continues by itself, or asks you first if the role is set to **Always**.

### Working side by side

The main AI can start a helper and keep working, or start several for independent parts. Each helper stays folded in one line that shows its current step and the time so far. Select the line to see the model and the helper’s messages, commands and file changes in full, even while it works.

- **Limits per request.** Most requests stay with the main AI. One request can use at most six helpers and one review.
- Up to two Antigravity helpers run at once, and one each for Claude and Codex. The rest wait their turn.
- Helpers can change different files at the same time. If their files overlap, or a helper wasn’t told which files to change, they take turns. A review waits until the files it needs are finished.
- Independent parts go out in one request and their reports come back together. The same open task is never started twice.
- If a file changes while a helper is reading or changing it, the report says so.
- Claude Code can’t edit a file that a helper is changing. With Codex, Nexus reports files that both changed so that the main AI checks them again. Changes made through a command may not be noticed.
- For a broad search, Antigravity may split the work among its own research agents.
- When a helper needs your approval, its line says so and the main AI is told to wait. If a helper stops early, the chat shows why.
- In **Auto**, a follow-up reaches the main AI even while it waits for a helper. **Esc** stops the main AI and every helper. Files that were already changed stay as they are.

A broad search handed to a helper keeps those files out of the main AI’s conversation. Splitting small tasks costs more, because every helper reads files for itself. For that reason, Nexus offers helpers to the main AI as a tool for independent work with several steps and for broad searches. To run one helper at a time, turn off **Work side by side** on the same page.

When a single code or documentation helper can finish your entire request, the main AI can let that helper answer you directly. The reply shows who wrote it. This works with any of the three services in either role, even when both use the same service. The main AI still handles requests with multiple parts, follow-ups during the work or required review.

Direct replies require full history and a short, self-contained request. The main AI does not independently verify such a reply. If it still has work to do, the report can include a short excerpt of local changes. Nexus masks recognized secrets and marks excerpts as partial.

### Reuse helper sessions

**Reuse helper sessions** is on by default in **Settings → Nexus → Auto**. If you previously turned it off, it stays off. Code and documentation helpers can continue in the same open chat even if you switch the main AI. The helper needs the same account, client, role, model, effort, permissions, folder and instructions. Changing assignments affects the next request. The running task keeps its original assignments.

Nexus keeps up to two idle helpers across all chats. They use memory while waiting. When a third helper needs a place, the one that has waited longest closes. Nexus sets no expiry based on idle time, assignment count or cumulative tokens. Each client’s own context and usage limits still apply.

Reuse can reduce repeated input, but longer context can also increase token use. A returning helper gets the current assignment, new excerpts and paths that changed, including manual edits Nexus detected.

Nexus compares files locally. A scan can cover up to 8,192 entries and 32 MiB in half a second. For up to 64 local NTFS files such as `.env` and certain large media files, Nexus compares file identity and change times without reading their contents. A change or an inconclusive comparison prevents reuse across requests. It can include the `.githooks` folder and skips repository metadata and dependency caches. If the scan exceeds a limit or the comparison is uncertain, a helper kept from an earlier request starts a fresh session. Within the same request, it gets your custom instructions and the excerpts again. Nexus also starts fresh when you reopen a chat, the helper is unavailable or incompatible, you retry, use full access or turn off full history. Stopping a request or encountering a failure ends reuse. Research and review start fresh on each request.

With full history on, the main AI can refer to a specific earlier turn. Nexus attaches your messages from that turn after masking recognized secrets. If the record is missing or too long, Nexus asks the main AI for the essential details before it starts a helper. Only the main AI can search the chat.

A returning helper can skip an earlier request it already received while still getting the new answer or correction. The same applies when one helper takes several parts of a single request in a row. Each part still includes the complete assignment, excerpts from your current request, finished reports and any changed paths Nexus found. When Nexus detects that the client compressed its context, or can’t confirm that the session still fits, the next assignment includes your custom instructions and the relevant excerpts again.

**When you change helpers.** With full history on, Nexus can give a new code or documentation helper short excerpts from the first and latest relevant requests and reports for the same role, plus recorded file changes. For example, if you move coding from Claude to Codex, Codex can see an earlier coding report even after many unrelated messages or after you reopen the chat. The handover uses available records and may omit details. Include any must-keep requirement in your request. Nexus makes no extra AI call and grants no additional permissions for this handover.

## Let all three AIs work together

1. Connect **Codex**, **Claude Code** and **Antigravity** in **Settings → Connections**. Nexus needs all three before it can send the request.
2. Open **Settings → Nexus → Assemble**. Select one service under **Lead** and set a model and effort for each participant. Nexus saves your choices separately from **Auto**.
3. Choose **Nexus → Assemble** below the message box or through `/model`. Check for **Nexus · Assemble** before sending. Try “Compare two ways to store calendar events. Recommend one and explain the trade-offs.”

**All three services receive your request and relevant chat history.** The AIs draft their proposals independently and in parallel. They then review each other’s ideas and respond to objections. The discussion is read-only. The lead summarizes the result and, if you ask for changes, can make them using the chat’s permissions and your usual helper assignments. Assemble uses more of each service’s allowance and can take longer.

Each AI stays folded in one line that shows what it’s doing. Select the line to see its messages and work in full, even while it works. What an AI says along the way is saved with this chat only and isn’t passed to the other AIs. If Nexus detects file changes, participants who did not edit the files review them independently. Expand the verification reports to see any concerns. An incomplete review does not repeat the action.

New messages wait for the next turn. **Esc** stops the task. If an approval is open, the first **Esc** declines it and a second one stops the task. After stopping, send a new message to continue. If a service fails, check any changed files and choose **Retry interrupted step**. With **Save full chat history** on, Nexus can reuse completed contributions if the request and context still match.

## Pick a model

New chats start in **Nexus → Auto**. Open the model menu below the message box to switch at any time.

- **Nexus → Auto** follows the main AI and helper settings in **Settings → Nexus → Auto**. The menu shows the main AI, for example **Nexus · Codex**.
- **Nexus → Assemble** uses the lead and participant models in **Settings → Nexus → Assemble**. The menu shows **Nexus · Assemble**.
- **Pick a model under Codex, Claude or Antigravity** to use that model directly. Nexus helpers stay off, including roles set to **Always**. The client’s own tools and subagents remain available. Choose **Nexus → Auto** again to use your saved roles.

All modes keep your chat history, search and permissions. The chat remembers your selection, effort and permissions when you switch chats or restart Nexus.

In **Nexus → Auto**, these settings determine which models run.

1. **Main AI** uses your saved model and effort. With both on Auto, Nexus picks a standard model at medium effort.
2. **Helpers** use the model and effort saved for the role. On Auto, the main AI decides for each part. It asks for a small, standard or top model and an effort, and Nexus uses the matching model of that service. If it doesn’t say, Nexus uses a standard model at medium effort. A Codex chat started before v0.2.2 keeps the earlier choice of light, normal or hard until you start a new chat.

- Changes to a role apply from your next message. If you switch a helper to **Auto**, Codex can choose the service, model size and effort you leave open. If an older Codex session lacks a role or option you now need, Nexus tells you and carries the conversation over to a new Codex session in the same chat. If only the optional helper choices are missing, a retry keeps its original session until the next new request.
- **Effort** only offers levels available for your selection. If a saved choice becomes unavailable, pick another level or switch to Auto.
- **Settings → Nexus → All chats → Available models** limits which models Nexus may use for each service. Automatic choices, helpers and the AIs in Assemble follow this list too. If no allowed model is available, Nexus stops before sending a request. **Allow all models, including new ones** also covers future releases.
- A Claude model listed under **Antigravity** runs through your Google account. A Claude model under **Claude Code** uses your Claude account. Google manages how Antigravity assigns work inside its own agent.
- You can switch the main AI in the middle of a chat as often as you like. Each one remembers its own part. Nexus tells it what it missed: your requests, the answers, the files that changed and what helpers did. See [Switching AIs in a chat](#switching-ais-in-a-chat).
- This also works after you press **Esc** or when a service reaches its limit. The next AI gets the last progress updates, the to-do list and the unfinished parts, so your next message can be anything you would say to the same AI: carry on, change something or do something else. It doesn’t get the other AI’s thoughts or the contents of files it read, and reads what it needs again.
- You can change the mode, model, effort, main AI, helper assignments or permission during a task. The running task keeps its settings. A message sent with new settings waits for its own turn. When the task ends or fails, the message starts automatically with the settings shown then.
- To stop the running task and hand over a message with new settings right away, press **Ctrl+Enter**. For a message that already waits, press it with an empty input box. If you send with Ctrl+Enter, the first press queues the message and a second one hands it over.
- **↑** in an empty input box brings a waiting message back so you can edit or drop it. **Esc** stops the task and brings the message back too, so nothing starts. Closing Nexus stops work in every chat, just like **Esc**. Drafts and messages still being prepared or waiting to start are discarded.
- While an approval is open, **Ctrl+Enter** doesn’t hand anything over. Once a message waits, the next one joins it, even if you go back to the first model.
- Each change leaves a short line in the chat, such as “**Nexus** Switched to High effort”. The lines are saved with your next message and aren’t sent to the AI.

### Open links and files from an answer

Links in answers are blue, and a dashed underline appears below the pointer. An address on this PC, such as `http://localhost:3000`, opens right away. For any other website Nexus shows the address and asks first. Click a file to choose **Open**, **Show in folder** or **Copy path**. Programs and scripts have no **Open**, so a click can’t start them.

## Switching AIs in a chat

Pick another main AI at any time. Nexus passes along the turns it missed. When you go back, the earlier AI normally resumes its own session and hears what happened meanwhile. Changing the model, effort, permissions or helpers usually keeps that AI’s session.

When you start typing or choose another AI with a draft open, Nexus can open the selected client and its connectors. The client may connect to its services even if you discard the draft. Nexus waits for Send before passing on your message.

If you sign in with another account for a service, the chat continues with that account. Earlier messages may be shared with it. Nexus clears that service’s old balances and checks the new account. If the client confirms that its copy of the conversation is gone, Nexus starts a new session with the history it still has. A line in the chat tells you when the main AI changes accounts. If the session is missing, send a message or use **Retry**. The `/compact` command alone won’t start a new session.

Nexus normally passes on missed turns in full up to about 49,500 characters. When you name a file or setting and history search is available, Nexus can use the returning model’s last context estimate to shorten older answers that do not mention it. It keeps your messages and the latest two exchanges intact in this step. A longer gap is summarized, with more room for recent turns and a list of your older requests. For anything else the **main AI** can list turns, search for words or read a particular turn in this chat. Ask it to find an earlier decision, or let it decide when to look. It cannot open another chat.

A handover can include passwords or tokens from recorded messages, even when Nexus masked them in the progress view. Nexus masks recognized credentials in progress updates, chat searches, helper excerpts and helper reports.

**Helpers** receive their assignment, your custom instructions and short excerpts from recent exchanges, the current request and completed helper reports. Only the main AI has the search tool. None of this changes file permissions or approvals.

**The client’s own subagents.** With full history on, the main AI can receive or look up counts of completed and unconfirmed subagent tasks and the paths of files the client confirms were changed. Code and documentation helpers can receive these details in a handover. The details depend on what the client reports. An unconfirmed task might already have changed files. Nexus does not transfer a subagent’s process, session or private reasoning to another AI.

If you turn off **Settings → Workspace and chats → Save full chat history**, only recovery summaries of up to four recent exchanges are available for past turns, and helper reports can’t be looked up later. Turning off history leaves existing records in place.

## Custom instructions

Open **Settings → Nexus → All chats** and choose **Edit** next to **Custom instructions**. Write what should apply to every chat, such as “Keep answers short” or “Use tabs in every project”, up to 4,000 characters, and select **Save**.

Nexus sends these instructions to each main AI and helper. Clients also read their own files, such as `AGENTS.md` or `CLAUDE.md`. Edits reach open chats with your next message. If that request fails in Claude Code, Nexus sends the current instructions again. Clear the field and save to stop using them.

Pinned instructions of single chats from v0.4.0 to v0.4.2 are no longer used. Add what you still need here.

## Shorten a long chat

Each client summarizes its conversation when it gets too long. To do this sooner, send `/compact` on its own while the chat is idle. Only the selected AI shortens its conversation. Messages you send meanwhile wait. Your visible history and any retry stay in place. Mentioning `/compact` in the middle of a sentence just sends the sentence.

If the text after `/compact` starts with another slash command, Nexus runs neither command and leaves the message in the input. Otherwise, the selected AI determines how the text is used.

- **Codex** accepts only `/compact`. It uses the model and effort you selected. Older clients that cannot switch for this command use the previous settings. Nexus leaves any longer command in the input so you can edit it.
- **Claude Code** uses the text to guide the summary. Try `/compact Keep the test results`.
- **Antigravity** treats the text as a new request. For example, `/compact Run the tests` can run commands. Nexus sends the request after a successful summary, so the text does not guide the summary. If Antigravity has no conversation yet, it receives the request directly. If a retry is pending, use `/compact` alone.

Summaries use tokens and may omit details. If Nexus can’t send a `/compact` command with extra text, the whole command returns to the input. If the client receives it but can’t summarize, Nexus shows the reason. Any unsent Antigravity follow-up stays in the input.

## Work in several chats

Choose **New chat** or press **Ctrl+N** while a task runs. Open any chat to follow its progress, send a message or stop that task. A **green** dot means work is in progress. **Amber** means work is paused for your answer or approval. A **blue** dot means a result arrived while you were away. It clears when you open the chat.

Nexus runs in one window. If you start it again, the open window comes forward and your tasks keep running.

You can run Auto, Assemble and a single model in separate chats at the same time in one folder. Each chat has its own history and approvals, and **Esc** stops only the task in the open chat. Every task uses your computer and your account’s allowance.

**The files are shared.** Two chats editing the same file can overwrite each other. The header shows when multiple chats can write here. For independent edits, click the folder name and choose another folder or an existing Git worktree outside this folder. Nexus protects files reported during overlapping edits from deletion with the chat.

If one project is inside another, or an older chat has a private output folder inside the project, conflicting tasks still take turns. **Waiting for the folder** means the task will start automatically. Press **Esc** to cancel it. Read-only chats skip the wait.

## Continue a task

You can type while a chat opens or a task stops. Wait until it’s ready to send. If Nexus cannot start your request, the text returns to the editor ahead of anything you’ve typed since.

You can send a follow-up while Nexus prepares a task or waits for a folder. Outside **Assemble**, a follow-up sent with the same settings joins that task as soon as the AI can take it. If the task ends first and you’ve changed settings, the follow-up returns to the input. If you add another message with different settings to the waiting line, both wait for the next turn.

The chat looks like the screen of each command-line app. Work and status lines keep that app’s own English wording, and the dot in front of a line has the service’s color. The answer appears as it is written. The last line, marked with a star, shows what’s running and how much time has passed.

- **Commands, files read and searches** in a row share one line. Claude Code writes `Searched for 1 pattern, read 2 files`, Codex `Ran 2 commands` and Antigravity `Explored 2 files (…)`. File names, search terms and the last three lines of a running command’s output appear on that same line. Hover over a long preview to read the rest.
- **File changes** keep a line of their own with the changed lines and how many were added and removed.
- **Codex** folds its work into one line such as `Worked for 35s` when it finishes. Claude Code and Antigravity leave their lines in place.
- **To-do lists** and **thought summaries** appear when a service shares them. Nexus can’t show reasoning that a service keeps to itself.

Select a line to see its steps, and a step to see the full command and output. A command that failed has a red dot and its exit code, and one that was refused reads `denied`. AIs often hit an error and try another way, so a folded line doesn’t count failures. A helper’s line ends with `Done` when it finished and reported back, `Failed` when something went wrong and `Interrupted` when it was stopped. `Done` doesn’t mean that Nexus checked the result. You can open all of it again after reopening the chat. Stored steps keep a shorter part of long output and long changes. The summary counts each file read once. Nexus shows how many lines the AI read, keeps the contents out of the step view, and masks recognizable keys and passwords in steps. Email addresses, IDs and package versions remain visible in chat. Diagnostic messages also mask email addresses and IDs. Point at **Usage** and choose **Latest request · Token usage by role** to see the run log and reported counts. None of this calls a model or uses extra tokens.

Press **Enter** to send a follow-up while work continues. **Shift+Enter** starts a new line. If you changed the send shortcut, use that shortcut instead. Your follow-ups wait in faded text right above the message box, in the order you sent them. Each one moves into the chat once the AI has it. In Assemble, follow-ups wait for the next turn. In other modes, Codex and Claude Code can accept changes during a turn. Antigravity handles follow-ups in the next turn of the same chat.

Press **Esc** to end the task. You can send another message in the same chat. Changes already made to your files stay in place. If you stop the task, or a usage limit or an error cuts off the main AI’s answer, the unfinished text stays in the chat as a progress update. Follow-ups the AI hasn’t confirmed stay faded and go along with your next message, even if you reopen the chat. If a permission request is open, the first **Esc** declines it. Press it again to end the whole task.

A stop leaves a note in the chat. Each retry gets a separate activity record. If saving the result fails, Nexus retries the save without running the AI again. If an AI ends its work without a word, the chat says **Finished without an answer**. Files may have changed, so nothing is repeated on its own. If a helper was still working, the AI you go on with is told that it was stopped. If a service disconnects, you can send a new message straight away. To repeat the interrupted step, check your files and choose **Retry interrupted step** above the input. If Codex reports that a session is archived before it starts the turn, Nexus leaves it archived and opens a new session with the relevant context. With full history enabled, Nexus keeps the files the main AI reported before an interruption and remembers which service edited them. A later review can take that into account.

Retry keeps the original mode, main service, model and reasoning level. It uses current permissions and, in Nexus mode, current helper settings. If the original model cannot be verified, check the connection and model list before trying again. You can also start a new request with another model. If the CLI originally used a model alias or its own default, Nexus keeps that choice. The service can change the underlying model.

If the default changes, a new message sent during the retry goes to the AI shown in the composer. With the default shortcuts, Enter queues it and Ctrl+Enter hands it over right away.

If Retry opens a different client session, Nexus supplies available progress, changed files and the number of successful main commands it recorded. Check external effects before retrying. The record may be incomplete. If a model list can’t be read, Nexus keeps the last one from the same client and asks again within a minute.

If Nexus can’t read the saved settings, it opens the chat read-only and warns you. Check the model, effort and permission before sending. Nexus keeps pending model and effort changes together. If the saved entry is damaged, your next choice or message replaces it. A temporary read failure leaves the entry intact.

### Answer a question

When an AI asks a question, its choices take the place of the message box. They look and work like the list in that AI’s own app. If you are typing at that moment, the message box stays until you pause for a second. Your draft is kept and returns after the answer. Messages that wait for the AI stay below the choices.

Click an option, press its number, or move with **↑** and **↓** and press **Enter**. If you can write your own answer, just start typing or go to the last line. To start an answer with a number, go to that line first. When several answers are allowed, **Space**, a number or a click ticks one. Claude Code then sends them from its **Submit** line, and Antigravity with **Enter**. **Ctrl+Enter** sends the answer in all three. **Esc** stops the task in Codex and Claude Code. In Antigravity it skips the question, and the work goes on.

The AI that asked gets your answer and carries on. Keep the app open until you reply. If a reply simply ends with a question, answer it with your next message. Answering never changes your permission settings.

## Permissions

Use **Settings → Permissions → Project default** to set a default for this project. Select **Permissions** next to **Effort** below the message box, or type `/` and choose **`/permissions`**, to change only the current chat. A check mark shows the active mode and **Default** marks what new chats start with. A chat keeps the mode you picked for it, and one without its own choice follows the default. Choose with the mouse or with the arrow keys and Enter. The command stays on your PC.

| Mode | What it does |
| --- | --- |
| **Auto** (default) | Goes ahead without asking. Each AI checks risky actions itself first and asks only when it has to. It can allow actions such as deleting a file without a prompt. |
| **Ask for approval** | You decide on the actions each AI normally asks about. |
| **Read-only** | Reads, answers and plans. Doesn’t change files. |
| **Full access** | Runs commands and changes files anywhere, mostly without asking. Needs a separate confirmation to turn on. |

The three services have different rules, so the same mode isn’t identical everywhere. **Settings → Permissions** shows the details for the mode you pick.

| Mode | Codex | Claude Code | Antigravity |
| --- | --- | --- | --- |
| **Auto** | Works freely in the folder and reads outside it without asking. Its automatic review decides on changes outside the folder and on network access. | Uses its own auto mode, which checks commands and network requests for risk. | Edits in the folder. Commands go through a sandbox and an automatic check. |
| **Ask for approval** | Works freely in the folder and reads outside it without asking. Asks you before it changes anything outside the folder or uses the network. | Asks before file edits and most commands. | Edits in the folder. Asks before each command. |
| **Read-only** | Read-only sandbox. | Plan mode, but answers directly instead of asking you to approve a plan. | Reads files and searches the web. |
| **Full access** | No sandbox, no questions. | Skips permission checks. Claude can still ask about a few actions. | Approves most requests without asking. Antigravity can still ask about a few actions. Direct access to files such as `.git` and `.env` in the folder stays blocked. |

**Reading files outside the folder** is open to the main AI, its helpers and the AIs in Assemble. You can name another folder in your request and they can read it. Whether you’re asked first depends on what each client tells Nexus:

- **Claude Code** asks in **Ask for approval**, in every role.
- **Antigravity as the main AI** asks in **Ask for approval** too. In **Auto** or **Full access**, Nexus allows requests to read or search one ordinary file. It still asks about folders, missing files, hidden files, program data and requests it can’t identify. Nexus checks both the requested path and the link target. For sensitive files such as `.env`, `id_rsa`, `credentials.json`, `.pem`, `.key` and `.pfx` files, Nexus asks for approval in those modes and refuses access in **Read-only**. As a helper that can change files, Antigravity asks in **Auto** and **Ask for approval**.
- **Codex** in every role, and **Antigravity as a research or review helper or in Assemble**, don’t tell Nexus which file they are about to read. They can read outside the folder in every mode, and no request appears, not even in **Ask for approval**.

Helpers for research and review and the AIs in an Assemble discussion still can’t change files.

In every mode, Nexus asks Antigravity to block direct reads of `.git`, `.env`, `.pem` and `.key` files it finds in your folder. Before reusing a running client, Nexus briefly checks for new paths such as `.env.local`. The scan skips some folders and sample files and can miss files in large projects. Commands can still reach these files.

A permission change applies to requests still being prepared or waiting to start, even if you’ve picked a different AI for your next message. Once a task is running, it keeps its permissions. A message sent with a new mode waits until that task ends. Press **Ctrl+Enter** to stop the task and start your message right away. The conversation continues with what the AI already knows. A new choice never approves a request that is already open. The mode you pick here applies even if your own CLI is set up differently.

When a request appears, check the action and the files it may affect. Open **Details** to see the original request. You can draft your next message while deciding.

- Choose **Allow once** or **Allow this turn** for the scope shown. Double-clicking **Allow once** approves only the request you see. Choose **Deny** or press **Esc** to decline.
- **Always allow in this chat**, when available, covers matching requests from the same service in the same folder. A repeated command can have different effects if files change. Select **Revoke** to stop allowing it. The approval can stay active while the chat works in the background. Changing models, closing the chat or quitting Nexus clears it.
- When Claude Code is your main AI and it asks before editing files, Nexus also asks before a helper that can write starts. **Details** shows the helper’s instructions.
- **Full access** can read, change and delete files outside your folder. When you choose it for a chat, a warning appears above the message box with **Yes, continue** and **Cancel**. **Cancel** or Esc keeps your current permissions. Nexus also asks again before it saves full access as the default. Full access for a chat stays with it, also after a restart, until you pick another mode. If the folder has been replaced since, the chat opens as read-only and says so. To remove a full-access default, change it in Settings. A red warning triangle next to Permissions means full access is on. Windows and service restrictions still apply, and Claude or Antigravity can still ask about a single action.

If Codex revises a file change before requesting approval, the expanded edit row updates to match. Open **Details** in the approval card to review the full request before deciding.

## Find your files

Files are created and changed in the folder you opened, or wherever you ask the AI to put them if your permissions allow it. If you name another folder such as your desktop, the AI handles that itself and asks when it needs approval.

Chats made with an earlier version may have their own folder, such as `Nexus-YYYYMMDD-xxxxxxxx/output`. They keep working there. Open the folder menu to find it. Moving or replacing that folder can prevent the chat from continuing.

## Usage and limits

Point at **Usage** at the top right. It closes when the pointer leaves. With the keyboard, Tab opens it and Esc closes it. The percentage shows how much of your limit is **left**. Reset times use your PC’s time zone. Each service has its own color here and wherever its name appears: green for Codex, orange for Claude and blue for Antigravity. A bar turns red at 10% or less. Nexus checks connected services at startup and about every five minutes. Use the refresh button to check sooner.

When available, Claude Code’s built-in usage command supplies a local reading. Nexus accepts it only if the client reports no model calls, tokens or charges. An asterisk marks an earlier reading retained briefly after a failed refresh. If the service doesn’t provide a limit, you’ll see the tokens it reported during this app session or **No usage yet**.

During a Codex subagent turn, Nexus counts a repeated usage report once. It compares both the running totals and the latest increment. The displayed count can differ from the service’s own records when the client omits information or resets its counters.

## Chats and storage

Use **Ctrl+K** to search and **Ctrl+N** for a new chat. The folder button creates a group. Point at a chat to see **⋯** in place of its colored dot. A long title slides to the left so you can read the rest. The main AI gives each new chat a short title in its first reply. Until then, the list shows your message. Use **⋯** to rename, pin, move or delete a chat. Your own name always wins, and clearing it brings the automatic title back. Deleting the open chat restores **Nexus → Auto** and sets effort to **Auto**.

Choose a **Startup folder** under **Settings → Workspace and chats**. Turn off **Remember the last workspace** to keep that choice when you switch folders.

### Records Nexus creates

Chats that you start in Nexus stay out of the chat lists of Codex, the ChatGPT app and Claude Code. An older Codex that can’t hide them still lists them. Codex and Claude helpers leave no chat behind. When you delete a chat in Nexus, Nexus also schedules cleanup of the conversation it created in the client. On startup, Nexus also clears conversations it created more than six hours ago that no chat uses, and archives visible Codex records left by earlier versions. Chats you started in an AI yourself are never part of this, and Nexus doesn’t list them.

Deleting a chat schedules cleanup of verified Antigravity profiles dedicated to that chat. Cleanup runs with Antigravity enabled after a grace period of at least six hours. Profiles in use, shared across chats or of uncertain ownership stay in place. This applies to chats deleted with this version.

If the chat comes from an earlier version, its Codex record moves to the archive instead, where you can restore it. Claude’s files always go to the Recycle Bin.

### Deleting a chat

Deleting a chat keeps your files by default. To move outputs to the Recycle Bin, choose the file removal option, then review paths and sizes. **Select all** includes eligible external copies and files that may need confirmation. **Verified only** narrows the selection. You can’t select protected files or crossed-out items. Nexus removes only tracked folders that are empty. Files in the Recycle Bin still take up space.

Nexus keeps temporary worker files in separate `Temp/NexusWork/runs` folders. It retries cleanup on startup. Each service manages its own data.

Open **Settings → Connections** to see the version and launch options Nexus checked for a connected client. Refresh the connection after an update if an option is missing or the check is incomplete. A task that needs an unavailable option stops before Nexus sends the request. Nexus never changes your permission mode to get around this. An update during a task takes effect on the next request. If the client changes while the request is still waiting for its folder, check the model and send the draft again. These local checks use no model tokens and do not test every client behavior.

A waiting helper stops before it starts if its client has changed. The main AI receives the reason and follows your role settings. A manual connection refresh also checks the reported version when the launcher file stays the same.

Settings and local recovery records live in `%LOCALAPPDATA%\nexus-terminal`. Uninstalling Nexus leaves the local profile and project files in place. To install or update a client, open **Settings → Updates and about**.
