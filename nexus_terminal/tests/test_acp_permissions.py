"""No credentials, browser, paid turns or client configuration in these transport tests."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nexus_terminal import agy_acp as acp, approvals, providers, workers
from nexus_terminal.transport import Clock, Interrupted


def options(model="gemini-9-pro", level="Extra", mode="default"):
    return {"configOptions": [
        {"id": "model", "currentValue": model, "options": [{"options": [{"value": "gemini-9-pro"}]}]},
        {"id": "mode", "currentValue": mode},
        {"id": "thought_level", "currentValue": level, "options": [{"value": "Extra"}, {"value": "High"}]}
    ]}


class Protocol(TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.data = Path(area.name) / "data"
        self.project = Path(area.name) / "project"
        self.project.mkdir()
        mocked = patch.object(acp, "base_dir", return_value=self.data)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.stage = SimpleNamespace(provider="agy", write=True, web=False, kind="code",
                                     model="gemini-9-pro-xhigh", effort="xhigh")
        self.w = SimpleNamespace(stage=self.stage, remote="a", cwd=".", interactive=True, pipe=Mock(), reads=False)
        self.clock = Mock()
        self.clock.ask.return_value = True
        self.adapter = acp.Antigravity(self.w)
        self.choices = [{"optionId": "never", "kind": "reject_always"},
                        {"optionId": "always", "kind": "allow_always"},
                        {"optionId": "no", "kind": "reject_once"},
                        {"optionId": "yes", "kind": "allow_once"}]
        self.body = {"sessionId": "a", "toolCall": {"toolCallId": "b"}, "options": self.choices}
        self.pending = {"b": {"kind": "execute", "rawInput": {"CommandLine": "Get-Date"}}}

    def decision(self, body=None, pending=None):
        reply, _ = acp._permission(self.w, self.clock, self.body if body is None else body,
                                   self.pending if pending is None else pending)
        outcome = reply["outcome"]
        return outcome.get("optionId", outcome["outcome"])

    def test_only_an_explicit_answer_is_a_decision(self):
        clock = Clock(10, None, None)
        self.assertIsNone(clock.ask(None))
        codex = {"id": "r", "method": approvals.COMMAND, "params": {
            "threadId": "a", "turnId": "t", "itemId": "i", "command": "Get-Date"}}
        claude = {"request_id": "r", "request": {
            "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "Get-Date"}}}
        for answer in (None, True, False, 1, 0, "true"):
            with self.subTest(answer=answer):
                clock.approval = Mock(return_value=answer)
                reply, decision = acp._permission(self.w, clock, self.body, self.pending)
                self.assertIs(decision, answer if isinstance(answer, bool) else None)
                self.assertEqual(reply, acp._outcome("yes" if answer is True else "no"))
                code = approvals.codex_reply(codex, self.w, "t", {}, clock)
                self.assertEqual(code["result"]["decision"], "accept" if answer is True else "decline")
                stream = approvals.claude_reply(claude, self.w, clock)
                self.assertEqual(stream["response"]["response"]["behavior"], "allow" if answer is True else "deny")
                self.assertEqual(clock.approval.call_count, 3)

    def rules_in(self, argv):
        folder = Path(argv[argv.index("--gemini-dir") + 1])
        self.assertTrue(folder.is_relative_to(self.data))  # never the user's own client folder
        return json.loads((folder / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))

    def test_the_sandbox_hint_joins_the_users_own_instructions(self):
        own = Path(self.project) / "own"
        (own / ".gemini").mkdir(parents=True)
        for text in ("", "답은 짧게"):
            (own / ".gemini" / "GEMINI.md").write_text(text, encoding="utf-8")
            for write in (True, False):
                self.stage.write = write
                with patch.object(Path, "home", return_value=own):
                    notes = acp.home(self.stage, self.project) / "GEMINI.md"
                self.assertEqual(notes.read_text(encoding="utf-8") if notes.is_file() else "", "\n\n".join(filter(None, (text, acp.SANDBOX_HINT if write else ""))))

    def test_explicit_command_questions_only_and_no_saved_client_permissions(self):
        for write in (True, False):
            self.stage.write = write
            argv = acp.arguments(["agy"], self.stage, self.project)
            self.assertEqual((argv[1], argv[-1]), ("acp", "--disable-telemetry"))
            # The server accepts these and does nothing with them.
            self.assertFalse({"--settings", "--mode", "--model", "--effort", "--sandbox"} & set(argv))
            settings = self.rules_in(argv)
            self.assertFalse(settings["allowNonWorkspaceAccess"])
            self.assertFalse(settings["useG1Credits"])
            rules = settings["permissions"]
            self.assertEqual("command(*)" in rules["deny"], not write)
            self.assertIn("mcp(*)", rules["deny"])
            self.assertIn("read_url(*)", rules["deny"])
            self.assertNotIn("--dangerously-skip-permissions", argv)
            if not write:
                self.assertIn("write_file(*)", rules["deny"])

    def test_secret_files_are_denied_by_their_exact_path(self):
        for name in (".env", "app/.env.local", "app/keys/site.pem", "app/.env.example", "app/main.py",
                     "lib/.git/config", "node_modules/pkg/.env"):
            file = self.project / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("x", encoding="utf-8")
        root = self.project.as_posix()
        rules = self.rules_in(acp.arguments(["agy"], self.stage, self.project))["permissions"]
        denied = {r[len("read_file("):-1].removeprefix(root + "/") for r in rules["deny"] if r.startswith("read_file(")}
        self.assertEqual(denied, {".git", ".env", "app/.env.local", "app/keys/site.pem", "lib/.git"})
        self.assertFalse([r for r in rules["deny"] if "**" in r])
        self.assertEqual(rules["allow"], [f"read_file({root})", f"write_file({root})"])
        printed = providers.build("agy", ["agy"], model=None, effort=None, write=False, web=True, cwd=str(self.project),
                                  prompt="")[0]
        policy = json.loads(printed[printed.index("--settings") + 1])["permissions"]
        self.assertTrue(set(rules["deny"]) - {"read_url(*)"} <= set(policy["deny"]))
        self.assertLess(sum(map(len, providers.secret_paths(self.project, room=200))), 400)

    def test_the_file_list_leaves_out_secrets_and_bulk(self):
        for name in ("b.py", ".env", ".env.example", "key.pem", "src/a.py", "node_modules/x.js", ".git/config"):
            path = self.project / "listing" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        self.assertEqual(providers.project_files(self.project / "listing"), ([".env.example", "b.py", "src/a.py"], False))
        self.assertEqual(providers.project_files(self.project / "listing", count=2), ([".env.example", "b.py"], True))
        self.assertEqual(providers.project_files(self.project / "listing" / "none"), ([], False))

    def test_a_new_secret_file_is_covered_the_next_time_the_client_starts(self):
        first = acp.arguments(["agy"], self.stage, self.project)
        (self.project / "late.key").write_text("x", encoding="utf-8")
        second = acp.arguments(["agy"], self.stage, self.project)
        self.assertEqual(first, second)
        self.assertIn(f"read_file({self.project.as_posix()}/late.key)", self.rules_in(second)["permissions"]["deny"])
        self.assertEqual(sorted(p.name for p in Path(second[3], "antigravity-cli").iterdir()), ["settings.json"])
        self.stage.web = True
        self.assertNotEqual(acp.arguments(["agy"], self.stage, self.project)[3], first[3])

    def test_the_session_mode_is_set_after_the_session_opens(self):
        def start(native, offered, mode="default"):
            self.w.native_review = native
            sent = []

            def call(clock, method, params):
                sent.append(params["value"])
                return options(mode=params["value"])
            self.adapter.call = call
            opened = options(mode=mode)
            opened["configOptions"][1]["options"] = [{"value": v} for v in offered]
            self.adapter.configure(self.clock, opened)
            return sent
        every = ("default", "accept-edits", "auto", "plan")
        self.assertEqual(start(True, every), ["auto"])
        self.assertEqual(start(False, every), ["accept-edits"])
        self.assertEqual(start(True, every[:2]), ["accept-edits"])  # some accounts have no auto
        self.assertEqual(start(True, ()), [])  # asks more often, never less
        self.assertEqual(start(False, every, mode="auto"), ["accept-edits"])
        self.stage.write = False
        self.assertEqual(start(True, every), [])
        self.assertEqual(start(True, every, mode="auto"), ["default"])

    def test_changed_files_have_usable_paths(self):
        self.assertEqual(acp._local("/C:/work/a.md"), "C:/work/a.md")
        for same in ("C:\\work\\a.md", "a.md", "/srv/a.md", None):
            self.assertEqual(acp._local(same), same)

    def test_single_use_only_and_hash_changes_with_folder_or_input(self):
        self.assertEqual(self.decision(), "yes")
        first = self.clock.ask.call_args[0][0]
        self.assertTrue(first.repeat_id)
        self.assertEqual(first.categories, ("command",))
        self.assertEqual(self.decision(), "yes")
        self.assertEqual(first.repeat_id, self.clock.ask.call_args[0][0].repeat_id)
        self.w.cwd = "other"
        self.decision()
        self.assertNotEqual(first.repeat_id, self.clock.ask.call_args[0][0].repeat_id)
        self.w.cwd = "."
        self.pending["b"]["rawInput"]["CommandLine"] += " -Format d"
        self.decision()
        self.assertNotEqual(first.repeat_id, self.clock.ask.call_args[0][0].repeat_id)
        self.clock.ask.return_value = False
        self.assertEqual(self.decision(), "no")

    def test_auto_mode_requires_a_writer_and_an_enabled_native_reviewer(self):
        self.w.native_review = True
        argv = acp.arguments(["agy"], self.stage, self.project, native=True)
        policy = self.rules_in(argv)
        self.assertIn("--sandbox", argv)
        self.assertFalse(policy["allowNonWorkspaceAccess"] or policy["useG1Credits"])
        self.assertIn("mcp(*)", policy["permissions"]["deny"])
        self.assertIn("read_url(*)", policy["permissions"]["deny"])
        self.assertTrue(all("command(*)" not in rules for rules in policy["permissions"].values()))
        self.adapter.configure(self.clock, options(mode="auto"))
        for mode in ("auto", "default", "accept-edits"):
            self.adapter.update({"sessionUpdate": "current_mode_update", "currentModeId": mode}, None, {})
        with self.assertRaises(Interrupted):
            self.adapter.update({"sessionUpdate": "current_mode_update", "currentModeId": "turbo"}, None, {})
        self.stage.write = False
        with self.assertRaises(Interrupted):
            self.adapter.configure(self.clock, options(mode="auto"))
        self.assertNotIn("--sandbox", acp.arguments(["agy"], self.stage, self.project, native=True))

    def test_reject_bad_options_wrong_chat_stale_call_and_unknown_tool(self):
        for changes in ({"sessionId": "other"}, {"options": 1}, {"options": self.choices[:3]},
                        {"options": self.choices + [{"kind": "allow_once", "optionId": "other"}]},
                        {"options": self.choices + [{"kind": "unknown", "optionId": "yes"}]},
                        {"toolCall": {"toolCallId": "other"}}, {"toolCall": {"toolCallId": "b", "kind": "read"}},
                        {"toolCall": {"toolCallId": "b", "status": "completed"}}):
            self.assertIn(self.decision({**self.body, **changes}), ("no", "cancelled"))
        for change in ({"rawInput": None}, {"status": "completed"}, {"kind": "other"},
                       {"rawInput": {"command": "a", "CommandLine": "b"}}, {"kind": "read"},
                       {"kind": "fetch", "rawInput": {"url": "https://example.test"}}):
            self.assertEqual(self.decision(pending={"b": {**self.pending["b"], **change}}), "no")
        self.clock.ask.assert_not_called()

    def test_read_only_and_review_restrictions(self):
        self.stage.write = False
        self.stage.kind = "question"
        self.assertEqual(self.decision(), "no")
        write = {"b": {"kind": "edit", "rawInput": {"TargetFile": "x"}}}
        read = {"b": {"kind": "read", "rawInput": {"AbsolutePath": "x"}}}
        self.assertEqual(self.decision(pending=write), "no")
        self.assertEqual(self.decision(pending=read), "yes")
        self.stage.kind = "review"
        self.assertEqual(self.decision(pending=read), "no")
        self.clock.ask.assert_called_once()

    def test_free_reading_allows_a_read_and_nothing_else(self):
        self.w.reads, self.stage.write = True, False
        for kind in ("question", "research", "review"):
            self.stage.kind = kind
            for change, expected in (
                    ({"kind": "read", "rawInput": {"AbsolutePath": "D:/other/note.txt"}}, "yes"),
                    ({"kind": "search", "rawInput": {"Query": "word", "SearchPath": "D:/other"}}, "yes"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "D:/other/.env.example"}}, "yes"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "D:/other/.env"}}, "no"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "file:///D:/other/.git/config"}}, "no"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "D:\\other\\.ENV::$DATA"}}, "no"),
                    ({"kind": "read", "rawInput": {"Paths": ["D:/other/note.txt", "D:/other/server.pem"]}}, "no"),
                    ({"kind": "read", "rawInput": {"Files": [{"Path": "D:/other/.env.local"}]}}, "no"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "note.txt"}, "locations": [{"path": "D:/other/.env"}]}, "no"),
                    ({"kind": "read", "rawInput": {"CommandLine": "Get-Content D:/other/note.txt"}}, "no"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "note.txt", "command": "Get-Date"}}, "no"),
                    ({"kind": "edit", "rawInput": {"TargetFile": "D:/other/note.txt"}}, "no"),
                    ({"kind": "execute", "rawInput": {"CommandLine": "Get-Date"}}, "no"),
                    ({"kind": "fetch", "rawInput": {"url": "https://example.test"}}, "no")):
                with self.subTest(role=kind, change=change):
                    self.assertEqual(self.decision(pending={"b": change}), expected)
        self.clock.ask.assert_not_called()

    def outside(self):
        """Real files beside the project. An ordinary one, secret ones and folders."""
        folder = self.project.parent / "other"
        for name in ("manual.md", "second.md", ".env", ".env.example", "site.key", ".git/config", ".ssh/config",
                     "AppData/Roaming/tool/sign-in.json", "AppData/Local/Temp/draft.md", "manual.md:notes"):
            file = folder / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("Put the settings in .env and the key in app.key.", encoding="utf-8")
        (self.project / "inside.md").write_text("x", encoding="utf-8")
        return folder.resolve().as_posix()

    def test_words_to_look_for_in_one_ordinary_file_are_no_path(self):
        self.w.reads, self.stage.write, self.stage.kind = True, False, "chat"
        other = self.outside()
        file = f"{other}/manual.md"

        def search(**raw):
            return {"kind": "search", "rawInput": {"SearchPath": file, "Query": ".env", **raw}}
        cases = [(search(Query=words), "yes") for words in (".env", "app.key", ".git/config", "D:/x/.env.local", "settings")] + [
            (search(CaseInsensitive=True, Limit=20, Includes=[], toolSummary="Settings in the manual"), "yes"),
            (search(SearchPath=file.replace("/", "\\")), "yes"),
            (search(SearchPath=f"{other}/.env.example"), "yes"),
            ({**search(), "locations": [{"path": "/" + file, "line": 3}]}, "yes"),
            # Nexus can't tell, or the words may name a file.
            (search(SearchPath=other), "no"), (search(SearchPath=f"{other}/missing.md"), "no"), (search(SearchPath="manual.md"), "no"),
            (search(SearchPath=""), "no"), (search(SearchPath=None), "no"), (search(SearchPath=[file]), "no"),
            (search(Includes=["**/.env"]), "no"), (search(Includes=["*.md"]), "no"), (search(SearchDirectory=other), "no"),
            (search(Paths=[file, f"{other}/second.md"]), "no"), (search(Query=[".env"]), "no"),
            (search(Query="word", Pattern=".env"), "no"), (search(CommandLine="Get-Content"), "no"), (search(command=""), "no"),
            ({**search(), "locations": [{"path": f"{other}/second.md"}]}, "no"), ({**search(), "locations": [{"path": other}]}, "no"),
            ({**search(), "locations": [{"path": file}, {}]}, "no"), ({**search(), "locations": file}, "no"),
            ({"kind": "search", "rawInput": {"SearchDirectory": other, "Pattern": "**/.env"}}, "no"),
            ({"kind": "read", "rawInput": {"Path": file, "Query": ".env"}}, "no"),
            # The file itself is a secret, also under another name that Windows accepts.
            *((search(SearchPath=f"{other}/{name}", Query=words), "no") for name in (".env", ".git/config", "site.key")
              for words in ("word", ".env")),
            *((search(SearchPath=f"{other}/{name}", Query="app.key"), "no") for name in (".env.", "site.key.")),
            (search(SearchPath=f"{other}/.env::$DATA"), "no"),
            (search(SearchPath=f"{file}:notes"), "no"), (search(SearchPath=f"{other}/.ssh/config", Query="word"), "no"),
            # As before, also without words to look for.
            (search(Query="word"), "yes"), (search(SearchPath=other, Query="word"), "yes"),
            *((search(Query=words), "yes") for words in ("", " ", None)), (search(SearchPath=f"{other}/.env", Query=""), "no")]
        for change, expected in cases:
            with self.subTest(change=change):
                self.assertEqual(self.decision(pending={"b": change}), expected)
        self.clock.ask.assert_not_called()

    def main_ai(self, access, kind="chat", desktop=True):
        """Antigravity as a desktop window starts it with this permission."""
        pool = workers.Pool()
        if desktop:
            pool.free_reading, pool.full_access, pool.native_review = access != "manual", access == "full", access == "auto"
        self.stage.kind, self.stage.write, self.stage.web = kind, access != "read", True
        self.w.reads, self.w.full, self.w.cwd = pool.reads(self.stage), access == "full", str(self.project)

    def test_the_main_ai_reads_one_ordinary_file_without_asking_except_in_manual_mode(self):
        other = self.outside()
        file = f"{other}/manual.md"
        plain = ({"kind": "read", "rawInput": {"Path": file}},
                 {"kind": "read", "rawInput": {"AbsolutePath": file, "StartLine": 1, "EndLine": 40, "toolAction": "Reading the manual"}},
                 {"kind": "read", "rawInput": {"Path": file}, "title": "Read manual.md", "locations": [{"path": file, "line": 1}]},
                 {"kind": "read", "rawInput": {"Path": f"{other}/.env.example"}},
                 {"kind": "read", "rawInput": {"Path": f"{other}/AppData/Local/Temp/draft.md"}},
                 {"kind": "search", "rawInput": {"SearchPath": file, "Query": "settings"}},
                 {"kind": "search", "rawInput": {"SearchPath": file, "Query": ".env"}})
        for access, kind, desktop, asked in (("auto", "chat", True, 0), ("full", "chat", True, 0), ("read", "chat", True, 0),
                                             ("manual", "chat", True, 1), ("auto", "chat", False, 1), ("auto", "code", True, 1),
                                             ("auto", "docs", True, 1)):  # a window, the terminal and helpers that write
            self.main_ai(access, kind, desktop)
            for request in plain:
                for answer in (True, False):
                    with self.subTest(access=access, kind=kind, desktop=desktop, request=request, answer=answer):
                        self.clock.reset_mock()
                        self.clock.ask.return_value = answer
                        self.assertEqual(self.decision(pending={"b": request}), "yes" if answer or not asked else "no")
                        self.assertEqual(self.clock.ask.call_count, asked)

    def test_private_keys_and_logins_require_approval_and_are_denied_in_read_only(self):
        other = self.outside()
        names = ("id_rsa", "id_ed25519", "credentials.json", "tokens.json", "keys.PFX", "client.p12", "vault.kdbx",
                 ".ssh/config", ".aws/credentials", ".codex/auth.json", ".gemini/oauth_creds.json",
                 "AppData/Roaming/tool/sign-in.json", "AppData/Local/Temp/id_dsa", "ProgramData/tool/login")
        for name in names:
            file = Path(other) / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("test only", encoding="utf-8")
        self.clock.ask.return_value = False
        for mode in ("auto", "full", "read"):
            self.main_ai(mode)
            for name in (*names, "CREDENTIALS.JSON. ", ".ssh", ".aws", "AppData/Roaming"):
                for kind, raw in (("read", {"Path": f"{other}/{name}"}),
                                  ("search", {"SearchPath": f"{other}/{name}", "Query": "word"})):
                    with self.subTest(mode=mode, name=name, kind=kind):
                        self.clock.reset_mock()
                        self.assertEqual(self.told_and_asked([{"kind": kind, "rawInput": raw}], {}, {}), "no")
                        self.assertEqual(self.clock.ask.call_count, int(mode != "read"))

    def test_read_only_checks_each_file_and_folder_including_links_and_prior_locations(self):
        other = self.outside()
        self.main_ai("read")
        for name in (".github/workflows/a.yml", ".vscode/settings.json", ".eslintrc", "items.sqlite"):
            file = Path(other) / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("ordinary", encoding="utf-8")
            self.assertEqual(self.decision(pending={"b": {"kind": "read", "rawInput": {"Path": str(file)}}}), "yes")
        manual, alias = f"{other}/manual.md", f"{other}/alias.md"
        read = {"kind": "read", "rawInput": {"Path": manual}}
        resolve = Path.resolve

        def linked(path, strict=False):
            targets = {"alias.md": ".env", "folder": ".ssh", "notes.md": "manual.md"}
            return resolve(path.with_name(targets[path.name]) if path.name in targets else path, strict=strict)

        with patch.object(Path, "resolve", linked):
            for call, replacement in (
                    ({"kind": "read", "rawInput": {"Path": alias}}, {}),
                    ({"kind": "read", "rawInput": {"Files": [{"Path": manual}, {"Path": alias}]}}, {}),
                    ({"kind": "read", "rawInput": {"Paths": [manual, "../other/alias.md"]}}, {}),
                    ({"kind": "search", "rawInput": {"SearchPath": f"{other}/folder", "Query": "word"}}, {}),
                    ({"kind": "search", "rawInput": {"SearchDirectory": f"{other}/folder", "Pattern": "*.txt"}}, {}),
                    ({**read, "locations": [{"path": manual}, {"path": alias}]}, {"locations": [{"path": manual}]}),
                    ({"kind": "read", "rawInput": {"Path": alias}}, read)):
                with self.subTest(call=call, replacement=replacement):
                    self.assertEqual(self.told_and_asked([call], replacement, {}), "no")
            self.assertEqual(self.told_and_asked([{**read, "rawInput": {"Path": f"{other}/notes.md"}}], {}, {}), "yes")
        self.clock.ask.assert_not_called()

    def test_the_main_ai_still_asks_about_everything_else(self):
        other = self.outside()
        file = f"{other}/manual.md"
        ordinary = {"kind": "read", "rawInput": {"Path": file}}

        def read(**raw):
            return {"kind": "read", "rawInput": raw}
        requests = [
            read(Path=other), read(Path=f"{other}/missing.md"), read(Path="manual.md"), read(Path=(self.project / "inside.md").as_posix()),
            *(read(Path=f"{other}/{name}") for name in (".env", ".env.", ".git/config", ".ssh/config", "site.key", "site.key.",
                                                       "manual.md:notes", "AppData/Roaming/tool/sign-in.json")),
            read(Path=file, toolSummary="Reading app.key"),
            read(Path=file, AbsolutePath=f"{other}/second.md"), read(Paths=[file]), read(Files=[{"Path": file}]), read(DirectoryPath=other),
            read(Path=file, Reason="A rule protects this file"), read(Path=file, TargetFile=file), read(Path=file, NeedsApproval=True),
            read(Path=file, Query="word"), read(Url="https://example.test"),
            {**ordinary, "locations": [{"path": f"{other}/second.md"}]}, {**ordinary, "locations": [{"path": file, "access": "write"}]},
            {**ordinary, "content": [{"type": "content", "content": {"type": "text", "text": "A hook wants to know"}}]},
            {"kind": "search", "rawInput": {"SearchPath": other, "Query": "settings"}},
            {"kind": "search", "rawInput": {"SearchDirectory": other, "Pattern": "*.md"}},
            {"kind": "search", "rawInput": {"SearchPath": file}},  # without words to look for, Nexus can't tell what it is
            *({"kind": "search", "rawInput": {"SearchPath": file, "Query": words}} for words in ("", " \t", None, [], ["settings"], {}, 0, False)),
            {"kind": "edit", "rawInput": {"TargetFile": file}}, {"kind": "delete", "rawInput": {"Path": file}},
            {"kind": "execute", "rawInput": {"CommandLine": f"Get-Content {file}"}}, {"kind": "fetch", "rawInput": {"Url": "https://example.test"}}]
        cases = [({}, request) for request in requests] + [  # a request that wants the user's own answer
            ({"options": [o for o in self.choices if o["kind"] != "allow_always"]}, ordinary),
            ({"_meta": {"antigravity": {"reason": "hook"}}}, ordinary),
            ({"toolCall": {"toolCallId": "b", "_meta": {"antigravity": {"reason": "hook"}}}}, ordinary)]
        for access in ("auto", "full", "manual"):
            self.main_ai(access)
            for change, request in cases:
                for answer in (True, False):
                    with self.subTest(access=access, change=change, request=request, answer=answer):
                        self.clock.reset_mock()
                        self.clock.ask.return_value = answer
                        self.assertEqual(self.decision({**self.body, **change}, {"b": request}), "yes" if answer else "no")
                        self.clock.ask.assert_called_once()
            self.clock.reset_mock()
            for field in ("command", "CommandLine", "commandLine"):  # a read that runs something is refused without asking
                for command in ("Get-Date", ""):
                    self.assertEqual(self.decision(pending={"b": read(Path=file, **{field: command})}), "no")
            self.assertEqual(self.decision(pending={"b": {**ordinary, "kind": "other"}}), "no")
            self.clock.ask.assert_not_called()

    def told_and_asked(self, messages, request, pending, **changes):
        """What Nexus answers to a request after these messages. All of them go the way that those of the real client go."""
        col = providers.Collector("agy")
        for n, message in enumerate(messages):
            self.adapter.update({"sessionUpdate": "tool_call_update" if n else "tool_call", "toolCallId": "b", **message}, col, pending)
        body = {**self.body, "toolCall": {"toolCallId": "b", **request}, **changes}
        self.adapter.reply("r", acp.PERMISSION, body, col, pending, set(), self.clock)
        return self.w.pipe.send.call_args.args[0]["result"]["outcome"]["optionId"]

    def test_what_the_client_told_before_its_request_counts_too(self):
        """It tells about a call first and asks later. The request can leave out or replace what was told."""
        other = self.outside()
        file = f"{other}/manual.md"
        hook = {"_meta": {"antigravity": {"reason": "hook"}}}
        text = {"content": [{"type": "content", "content": {"type": "text", "text": "A hook wants to know"}}]}
        empty = {"_meta": {}, "content": [], "rawOutput": None}
        for kind, raw in (("read", {"Path": file}), ("search", {"SearchPath": file, "Query": ".env"})):
            call = {"kind": kind, "name": "a_tool", "title": "The manual", "status": "pending", "rawInput": raw, "locations": [{"path": file}]}
            cases = (  # the messages, the request and whether it needs the user's own answer
                ([call], {}, False), ([{**call, **empty}], {**call, **empty}, False),
                ([{"title": "The manual", "rawInput": {}}, call, {"status": "in_progress"}], {"title": "The manual"}, False),
                ([{**call, **hook}], {}, True), ([call], hook, True),
                ([{**call, **hook}, {"status": "in_progress"}], {**call, **empty}, True), ([{**call, **text}], empty, True),
                ([{**call, "reason": "hook"}], {}, True), ([{**call, "autoApprove": False}], {}, True), ([call], {"autoApprove": False}, True),
                ([{**call, "rawInput": {**raw, "Reason": "A rule protects this file"}}], call, True),
                ([{**call, "rawInput": {**raw, "NeedsApproval": True}}], call, True), ([{**call, "rawInput": "manual.md"}], call, True),
                ([{**call, "locations": [{"path": f"{other}/second.md"}]}], call, True))
            for access in ("auto", "full", "manual", "read"):
                self.main_ai(access)
                for messages, request, special in cases:
                    asked = access == "manual" or special and access != "read"
                    for answer in (True, False):
                        with self.subTest(access=access, messages=messages, request=request, answer=answer):
                            self.clock.reset_mock()
                            self.clock.ask.return_value = answer
                            self.assertEqual(self.told_and_asked(messages, request, {}), "yes" if answer or not asked else "no")
                            self.assertEqual(self.clock.ask.call_count, int(asked))

    def test_a_call_that_the_user_refused_is_not_allowed_by_asking_again(self):
        call = {"kind": "read", "rawInput": {"Path": f"{self.outside()}/manual.md"}}
        once = [o for o in self.choices if o["kind"] != "allow_always"]  # the first request needs the user
        for access in ("auto", "full"):
            self.main_ai(access)
            pending = {}
            for messages, changes, answer in (([call], {"options": once}, False), ([], {}, False), ([{"status": "in_progress"}], {}, True)):
                with self.subTest(access=access, messages=messages, answer=answer):
                    self.clock.reset_mock()
                    self.clock.ask.return_value = answer
                    self.assertEqual(self.told_and_asked(messages, {}, pending, **changes), "yes" if answer else "no")
                    self.clock.ask.assert_called_once()
            self.clock.reset_mock()
            self.assertEqual(self.told_and_asked([call], {}, {}), "yes")  # another call for the same file
            self.clock.ask.assert_not_called()

    def test_a_file_on_another_computer_is_not_even_looked_up(self):
        """Looking for it would already contact that computer, so the user decides first."""
        with patch.object(Path, "resolve", side_effect=AssertionError("looked up")):
            for path in ("//server/share/manual.md", r"\\server\share\manual.md", r"\/server/share/manual.md", "//?/UNC/server/share/manual.md",
                         "D:manual.md", "file:///D:/other/manual.md", None):
                with self.subTest(path=path):
                    self.clock.reset_mock()
                    read = {"b": {"kind": "read", "rawInput": {"Path": path}}}
                    self.main_ai("read")
                    self.assertEqual(self.decision(pending=read), "no")
                    self.clock.ask.assert_not_called()
                    self.main_ai("auto")
                    self.assertEqual(self.decision(pending=read), "yes")
                    self.clock.ask.assert_called_once()

    def test_a_link_counts_as_the_file_it_leads_to(self):
        """The name of a link says nothing about what is behind it."""
        other = self.outside()
        resolve = Path.resolve

        def linked(path, strict=False):
            return resolve(Path(other) / {"to-secret.md": ".env", "to-manual.md": "manual.md"}.get(path.name, path.name), strict=strict)
        self.main_ai("auto")
        with patch.object(Path, "resolve", linked):
            for name, asked in (("to-manual.md", 0), ("to-secret.md", 1)):
                self.clock.reset_mock()
                self.decision(pending={"b": {"kind": "read", "rawInput": {"Path": f"{other}/{name}"}}})
                self.assertEqual(self.clock.ask.call_count, asked, name)

    def test_duplicate_id_and_cancelled_prompt_cannot_approve_a_second_time(self):
        col = providers.Collector("agy")
        seen = set()
        args = ("req", "session/request_permission", self.body, col, self.pending, seen, self.clock)
        self.adapter.reply(*args)
        self.assertEqual(self.w.pipe.send.call_args.args[0]["result"]["outcome"]["optionId"], "yes")
        self.adapter.reply(*args)
        self.assertEqual(self.w.pipe.send.call_args.args[0]["result"], acp._outcome())
        self.clock.ask.assert_called_once()
        self.clock.ask.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.adapter.reply("another", *args[1:])
        self.assertEqual(self.w.pipe.send.call_args.args[0]["result"], acp._outcome())
        self.adapter.reply("unexpected", "fs/write_text_file", {}, col, {}, seen, self.clock)
        self.assertEqual(self.w.pipe.send.call_args.args[0]["error"]["code"], -32601)

    def test_effort_and_model_change_require_verification(self):
        self.adapter.call = Mock(side_effect=[options(level="High"), options()])
        self.adapter.configure(self.clock, options(model="different", level="High"))
        self.assertEqual(self.w.model, self.stage.model)
        self.assertEqual([c.args[2]["configId"] for c in self.adapter.call.call_args_list],
                         ["model", "thought_level"])
        self.adapter.call = Mock(return_value=options(level="High"))
        with self.assertRaises(Interrupted):
            self.adapter.configure(self.clock, options(level="High"))
        with self.assertRaises(Interrupted):
            self.adapter.configure(self.clock, options(mode="auto"))
        duplicate = options()
        duplicate["configOptions"].append(deepcopy(duplicate["configOptions"][0]))
        with self.assertRaises(Interrupted):
            self.adapter.configure(self.clock, duplicate)
        self.stage.write = False
        with self.assertRaises(Interrupted):
            self.adapter.update({"sessionUpdate": "current_mode_update", "currentModeId": "accept-edits"}, None, {})

    def test_usage_prefers_the_turn_and_rejects_bad_values(self):
        self.assertEqual(acp._usage({"_meta": {"antigravity": {"turnUsage": {
            "inputTokens": 30, "outputTokens": 5, "cachedReadTokens": 90}}},
            "usage": {"inputTokens": 1000}}), {"input": 30, "output": 5, "cached": 90})
        self.assertEqual(acp._usage({"usage": {"input_tokens": -1, "outputTokens": True}}), {})

    def test_codex_turn_wide_and_one_shot_only_cannot_be_remembered(self):
        params = {"threadId": "a", "turnId": "t", "itemId": "i", "command": "Get-Date",
                  "availableDecisions": ["accept", "decline"]}
        worker = self.w
        cmd = {"id": "r", "method": approvals.COMMAND, "params": params}
        self.assertEqual(approvals.codex_reply(cmd, worker, "t", {}, self.clock)["result"], {"decision":"accept"})
        self.assertFalse(self.clock.ask.call_args.args[0].repeat_id)
        rights = {"fileSystem": {"read": ["mydir"]}}
        response = approvals.codex_reply({"id":"r2", "method":approvals.RIGHTS,
                                         "params": {**params, "permissions":rights}}, worker, "t", {}, self.clock)
        self.assertEqual(response["result"], {"permissions":rights, "scope":"turn"})
        self.assertFalse(self.clock.ask.call_args.args[0].repeat_id)
