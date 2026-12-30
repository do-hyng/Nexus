"""Synthetic transcripts only. A completed page must not pull another archived turn."""
import re
from unittest import TestCase

from nexus_desktop import handover, room
from nexus_terminal import planner, providers


def guarded(*rows):
    yield from rows
    raise AssertionError("read past the page")


class Room(TestCase):
    def test_only_chat_local_selectors_and_strict_types(self):
        for args in (None, [], {"query": None}, {"query": True}, {"query": " \n"}, {"query": "x" * 201},
                     {"turn": True}, {"turn": 0}, {"turn": 2.0}, {"turn": None}, {"offset": -1}, {"offset": False},
                     {"offset": "0"}, {"session": "other"}, {"chat": "other"}, {"query": "x", "path": "."}):
            with self.subTest(args=args):
                self.assertEqual(room.recall(args, guarded()), room.INVALID)

    def test_old_middle_matches_have_context_original_words_and_authors(self):
        body = "시작" * 10_000 + "left [A+]. 안녕 right" + "trailing" * 3000
        row = {"request": body, "answers": [{"provider": "codex", "text": body}],
               "events": [(0, "", "정정 " + body)], "reports": [{"provider": "agy", "text": body}]}
        newer = [(n, {"request": "aaZ 안녕"}) for n in range(203, 3, -1)]
        result = room.recall({"query": "[a+]. 안녕"}, [*newer, (3, row)])
        self.assertEqual(result.count("[Turn 3 | past"), 4)
        self.assertEqual(result.count("left [A+]. 안녕 right"), 4)
        self.assertIn("Codex", result)
        self.assertIn("Antigravity helper report", result)
        self.assertLessEqual(len(result), room.BUDGET)
        self.assertNotIn("aaZ", result)
        self.assertNotIn("left", room.recall({"query": "[a+].", "turn": 4}, guarded(*newer)))
        offset = int(re.findall(r"text position (\d+)", result)[-1])
        page = room.recall({"turn": 3, "offset": offset}, guarded((3, row)))
        self.assertIn("Antigravity helper report", page)
        self.assertIn("left [A+]. 안녕 right", page)

    def test_full_turn_keeps_public_messages_files_and_helper_results_in_order(self):
        added = "second correction"
        row = {"request": "initial\n\n" + planner.ADDED + "\n" + added, "sizes": [len(added)], "added": [1],
               "answers": [{"provider": "claude", "text": "Which?", "asked": True},
                           {"provider": "codex", "text": "Final", "files": ["src/app.py"]}],
               "events": [(0, "claude", "Working"), (0, "", "first correction"), (1, "", "Bold"),
                          (1, "", "third correction"), (1, "helper", {"provider": "agy", "state": "limited",
                           "changed": ["check.py"], "task": "internal task"})],
               "reports": [{"provider": "agy", "text": "Public result"}]}
        text = room.recall({"turn": 2}, guarded((4, {"request": "ignored"}), (2, row)))
        words = ("initial", "Working", "first correction", "Which?", "Bold", added, "third correction",
                 "limited", "check.py", "Final", "src/app.py", "Public result")
        positions = [text.index(word) for word in words]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(room.recent_user(row), ["initial", "first correction", "Bold", added, "third correction"])
        self.assertNotIn("internal task", text)
        self.assertIn("third correction", room.recall({}, [(2, row)]))

    def test_page_boundaries_reassemble_exact_bodies_and_label_continuations(self):
        user = "continue\n" * 750
        answer = "문장 + words\n" * 1_100
        row = {"request": user, "answers": [{"provider": "codex", "text": answer}]}
        offset, bodies = 0, []
        for _ in range(10):
            result = room.recall({"turn": 8, "offset": offset}, guarded((8, row)))
            self.assertLessEqual(len(result), room.BUDGET)
            text, _, footer = result.partition("\n\nContinue with")
            pieces = re.split(r"\n\n\[Turn 8 \| past \| (?:User|Codex) \| text position \d+\]\n", text)
            self.assertEqual(pieces[0], room.HEAD)
            bodies.extend(pieces[1:])
            if not footer:
                break
            offset = int(re.search(r"offset=(\d+)", footer)[1])
            self.assertEqual(offset, sum(map(len, bodies)))
        self.assertEqual("".join(bodies), user + answer)

    def test_search_and_recent_stop_without_probing_the_next_page(self):
        rows = [(n, {"request": "needle " + str(n), "live": n == 20}) for n in range(20, 0, -1)]
        for args in ({}, {"query": "needle"}):
            result = room.recall(args, guarded(*rows[:8]))
            self.assertIn("Turn 20 | live", result)
            self.assertIn("offset=8", result)
            second = room.recall({**args, "offset": 8}, guarded(*rows[:16]))
            self.assertIn("Turn 12 | past", second)
            self.assertNotIn("Turn 13", second)
        matches = {"live": True, "reports": [{"provider": "claude", "text": f"needle {n}"} for n in range(10)]}
        result = room.recall({"query": "needle", "turn": 9, "offset": 8}, guarded((9, matches)))
        self.assertIn("needle 8", result)
        self.assertNotIn("needle 7", result)
        self.assertIn("Turn 9 | live | Claude helper report", result)

    def test_short_recovery_and_private_fields_never_become_messages(self):
        brief = "\n".join((planner.REPLIED, "Which?", "→ blue", planner.ADDED, "use green", planner.RESULT, "private-note"))
        row = {"short": True, "stopped": True, "progress": brief, "request": "Keep original", "prompt": "private-prompt",
               "answers": [{"role": "system", "text": "private-system"}],
               "events": [(0, "step", {"output": "private-output"}), (0, "thought", "private-thought"),
                          (0, "helper", {"task": "private-task", "changed": ["/private-directory/ok.py"]}),
                          None, (0, "codex", {"text": "private-object"})],
               "reports": [{"private": True, "text": "private-report"},
                           {"provider": "claude", "text": "password=private-synthetic-example"}]}
        self.assertEqual(room.recent_user(row), ["Keep original", "blue", "use green"])
        for args in ({}, {"query": "private-"}, {"turn": 4}):
            text = room.recall(args, [(4, row)])
            self.assertNotIn("private-", text)
        self.assertIn("ok.py", room.recall({"turn": 4}, [(4, row)]))

    def test_full_summary_pages_filter_credentials_before_search_and_clipping(self):
        marker = "private" * 4
        text = "x" * 84 + " Bearer " + marker + " " + "first\n" * 200
        row = {"request": text, "events": [(0, "", text)], "stopped": True,
               "reports": [{"provider": "agy", "text": text}]}
        rows = [(2**63 - i, row) for i in range(1, 9)]
        summary = room.recall({}, guarded(*rows))
        self.assertIn("stopped", summary)
        self.assertLessEqual(len(summary), room.BUDGET)
        self.assertNotIn("private", summary)
        self.assertNotIn("Turn ", room.recall({"query": marker}, rows))
        self.assertNotIn("Turn ", room.recall({"turn": 7}, guarded((7, {"private": True}))))

    def test_lookalike_separator_and_summary_replies_keep_their_speakers(self):
        request = "Quote this\n\n" + planner.ADDED + "\nverbatim"
        self.assertEqual(room.recent_user({"request": request, "sizes": []}), [request])
        brief = "\n".join((planner.REPLIED, "Which?", "→ yes", planner.RESULT, "answer text"))
        row = {"request": "question", "short": True, "answers": [{"text": brief}]}
        self.assertEqual(room.recent_user(row), ["question", "yes"])
        text = room.recall({"turn": 5}, guarded((5, row)))
        self.assertLess(text.index("Which?"), text.index("yes"))
        self.assertLess(text.index("yes"), text.index("answer text"))


class SharedHandover(TestCase):
    @staticmethod
    def turn(request, answer="done", correction=""):
        return {"request": request, "answers": [{"provider": "codex", "text": answer}],
                "events": [(0, "", correction)] if correction else []}

    def test_only_main_handover_keeps_literal_credentials_in_the_record(self):
        user = "user=scott, password=Tiger123"
        properties = "db.password=Maple456"
        question = "테스트용으로 password=Test789 을 쓸까요?"
        reply = "아니요, password=Tiger123 으로 연결해 주세요."
        java = 'private String password = "Tiger123";'
        turn = self.turn(user, java, properties)
        turn["answers"].insert(0, {"provider": "codex", "text": question, "asked": True})
        turn["events"].append((1, "", reply))

        plan = planner.Plan(user, "question", "normal", "auto", [])
        planner.add_requests(plan, 0, [properties])
        plan.dialog = [{"question": {"text": question}, "answer": reply}]
        (q, a), = planner.remember_turn([], plan, java)
        recovery = {"short": True, "request": q, "answers": [{"role": "저장된 요약", "text": a}]}
        for row in (turn, recovery):
            with self.subTest(short=bool(row.get("short"))):
                text = handover.recap([row], 1)
                for line in ("User: " + user, "Added during the task: " + properties, "asked: " + question,
                             "The user answered: " + reply, "answered: " + java):
                    self.assertIn(line, text)
                self.assertNotIn("<secret>", text)

        stopped = {"request": user, "stopped": True,
                   "events": [(0, "codex", java), (0, handover.COMPLETE, {"messages": 1})]}
        for row in (stopped, {"request": user, "short": True, "stopped": True, "progress": room.WHOLE + java}):
            with self.subTest(stopped=True, short=bool(row.get("short"))):
                self.assertIn(room.WHOLE + java, handover.recap([row], 1))

        old = self.turn(user, java + "\n\n" + "x" * 300 + "\n\n" + question)
        rows = [old, self.turn(reply)] + [self.turn("Next", "x" * 3000) for _ in range(37)]
        rows.append(self.turn(properties, java + "\n" + "x" * 5000))
        text = handover.recap(rows, len(rows), numbers=range(1, len(rows) + 1), search=True, request="private String")
        for part in ("1: " + user, question + '"] ' + reply, "[Turn 1, AI excerpt]\n" + java,
                     f"[Turn {len(rows)}]\nUser: {properties}\nCodex answered: {java}", "characters left out"):
            with self.subTest(part=part):
                self.assertIn(part, text)
        for filtered in (room.recall({"turn": 1}, [(1, turn)]), handover.snapshot("", {1: turn}, turn)):
            self.assertIn("password=<secret>", filtered)
            self.assertIn("private String password", filtered)
            for literal in ("Tiger123", "Maple456", "Test789"):
                self.assertNotIn(literal, filtered)

    def test_login_code_round_trips_but_only_credential_values_disappear(self):
        code = """username = request.form["username"]
password = request.form["password"]
access_token = create_token(user.id, minutes=30)
def login(password: str = Field(default="")):
    return verify(password=password, actual=user.password)
const accessToken = await signIn(user)
let accessToken = token
const password = process.env.X
password = os.environ["X"]
interface Login { password: string; accessToken: string | null; }
<input type="password" name="password">
password = input("Password: ")
print("password:", password)
<label for="password">Password:</label>
<TextField label="Password:" />
password: String, required: true
password: !!password
password = new_password
password = new_password2
password = credential
refresh_token=refreshToken,
DB_PASSWORD=${X}
API_KEY=$X
API_KEY=get_key()
export DB_PASSWORD="$X"
password = provided if ready else user.password
password: ""
"""
        config = """DB_PASSWORD=private-pass
DB_PASSWORD=secretpass
password=hunter2
password: hunter2
{"password": "private-pass", "accessToken": "private-pass"}
client_secret: 'private-pass'
const password = "private-pass";
The password: hunter2, for this test. Another password: hunter2; test it. Use password: hunter2 if needed."""
        expected = config.replace("private-pass", "<secret>").replace("secretpass", "<secret>").replace("hunter2", "<secret>")
        for request, answer in ((code, config), (config, code)):
            turn = self.turn(request, answer, "password=password")
            handoff = handover.recap([turn], 1)
            recall = room.recall({"turn": 1}, [(1, turn)])
            self.assertIn(code, handoff)
            self.assertIn(config, handoff)
            self.assertIn(code, recall)
            self.assertIn(expected, recall)
            self.assertEqual(room.public_text(code + config), code + expected)
            self.assertEqual(room.public_text(code + expected), code + expected)
            self.assertEqual(room.recent_user(turn), [code if request == code else expected, "password=password"])

    def test_compact_settings_in_login_examples_are_private_to_the_main_ai(self):
        cases = (
            ('print("password=", pw)', None),
            ('url = base + "?password=" + quote(pw)', None),
            ("const q = 'api_key=' + key;", None),
            ('log("password=" + mask(pw))', None),
            ('sb.append("password=").append(pw);', None),
            ('String sql = "where id=? and password=?";', None),
            ('sql = "update member set password=\'" + pw + "\' where id=1"', None),
            ("where password='?' or password=%s or password=:password or password=@password", None),
            ('sql = "WHERE PASSWORD=:password AND old_PASSWORD=%s";', None),
            ('sql = "WHERE PASSWORD=@password";', None),
            ("password = userPassword", None),
            ("int &password = pw;", None),
            ("connect(user=u, password=pw)", None),
            ("const password=userPassword;", None),
            ("this.password=pw;", None),
            ("    db_password=userPassword", None),
            ("    password=userPassword", None),
            ("password=userPassword,", None),
            ("password=password", None),
            ("db_password=db_password", None),
            ("jdbc.password=jdbc.password", None),
            ("export api_key=$X", None),
            ("PASSWORD=${X}", None),
            ('PASSWORD=os.environ["PASSWORD"]', None),
            ("password=AutumnLeaves", "AutumnLeaves"),
            ("export api_key=abcdefgHijkLMN", "abcdefgHijkLMN"),
            ("Server=db;Password=MyPassword123;Database=dev", "MyPassword123"),
            ('{"password":";4e$881"}', ";4e$881"),
            ("password='(abc'", "(abc"),
            ("PASSWORD=Tree.74.sun", "Tree.74.sun"),
            ("spring.datasource.password=AutumnLeaves", "AutumnLeaves"),
            ("jdbc.password=tiger", "tiger"),
            ("db_password=AutumnLeaves", "AutumnLeaves"),
            ("jdbc:mysql://h/db?user=root&password=tiger", "tiger"),
            ("jdbc:mysql://h/db?password=$X&api_key=${X}&user=root", None),
            ('url = "jdbc:mysql://h/db?password=tiger&api_key=tiger&user=root"', "tiger"),
        )
        filtered = []
        for line, secret in cases:
            want = line.replace(secret, "<secret>") if secret else line
            filtered.append(want)
            with self.subTest(line=line):
                drafts = []
                col = providers.Collector("claude", on_draft=lambda p, s: drafts.append(s))
                middle = len(line) // 2
                for piece in (line[:middle], line[middle:] + "\n"):
                    col._drafted = 0
                    col.draft(piece)
                if secret:
                    self.assertNotIn(secret, "".join(drafts))
                self.assertEqual(drafts[-1], want + "\n")
                self.assertEqual(room.public_text(line), want)
        text = "\n".join(line for line, _ in cases)
        expected = "\n".join(filtered)
        turn = self.turn(text)
        self.assertEqual(room.recent_user(turn), [expected])
        self.assertIn(expected, room.recall({"turn": 1}, [(1, turn)]))
        self.assertIn(text, handover.recap([turn], 1))

    def test_leading_bang_and_slash_in_credentials_and_login_code(self):
        text = """password = "!QAZ2wsx"
password: '!QAZ2wsx'
DB_PASSWORD=!QAZ2wsx
password=!QAZ2wsx
password: !QAZ2wsx
"password": "!Secret99",
API_KEY="/abc/example+123456="
client_secret=/abc/example+123456=
hasPassword: !!password,
{ password: !password }
noPassword = !password
{ password: !newPassword }
<input placeholder="Password:"/>
<label>Password:</label>
print("password:", password)"""
        expected = text.replace("!QAZ2wsx", "<secret>").replace("!Secret99", "<secret>").replace("/abc/example+123456=", "<secret>")
        drafts = []
        col = providers.Collector("claude", on_draft=lambda p, s: drafts.append(s))
        col._claude({"type": "stream_event", "event": {"type": "content_block_delta",
                     "delta": {"type": "text_delta", "text": text + "\n"}}})
        with self.subTest(path="live"):
            self.assertEqual(drafts, [expected + "\n"])
        turn = self.turn(text, text)
        with self.subTest(path="recall"):
            self.assertEqual(room.recall({"turn": 1}, [(1, turn)]).count(expected), 2)
        with self.subTest(path="handover"):
            self.assertEqual(handover.recap([turn], 1).count(text), 2)

    def test_filter_before_shortening_helper_context_or_paging_recall(self):
        long = 'password = "' + 'never-show' * 6400 + '"'
        turn = self.turn("Verify login", long + "\naccess_token = create_token(user.id)", "password: hunter2")
        for text in (room.recall({"turn": 1}, [(1, turn)]), handover.snapshot("", {1: turn}, turn)):
            self.assertNotIn("hunter2", text)
            self.assertNotIn("never-show", text)
            self.assertIn("password: <secret>", text)

    def test_the_latest_long_request_stays_whole_beside_many_older_ones(self):
        short = "배포는 내가 말할 때까지 보류"
        latest = "Keep this exactly: " + "한" * 3200 + "end"
        rows = {n: self.turn(short, "a" * 1000) for n in range(1, 61)}
        rows[61] = self.turn(latest, "a" * 1000, "latest correction")
        numbers = sorted(rows)
        text = handover.recap([rows[n] for n in numbers], len(rows), numbers=numbers, search=True)
        self.assertLessEqual(len(text), handover.BUDGET)
        self.assertGreaterEqual(text.count(short), handover.LISTED)
        self.assertLess(text.index("[Turn 60]"), text.index("[Turn 61]"))
        self.assertLess(text.index(latest), text.index("latest correction"))

    def test_reports_with_the_same_words_all_count(self):
        reports = [{"job": job, "provider": "agy", "text": "same result"} for job in ("research-1", "research-2")]
        turns = {2: {"request": "check", "reports": reports}}
        text = room.recall({"turn": 2}, [(2, turns[2])])
        self.assertEqual(text.count("same result"), 2)
        self.assertNotIn("research-", text)

    def test_the_context_of_a_helper_uses_only_public_fields(self):
        turn = self.turn("password=private-token", "password=private-secret", "updated request")
        turn.update(stopped=True, progress="private-recovery",
                    reports=[{"private": True, "text": "private-report"}, {"provider": "agy", "text": "public report"}])
        turn["events"].extend([(0, "step", {"output": "private-output"}), (0, "tool", "private-args"),
                               (0, "helper", {"provider": "claude", "task": "private-task", "reason": "private-reason"})])
        text = handover.snapshot("", {1: turn}, turn)
        self.assertNotIn("private-", text)
        self.assertIn("updated request", text)
        self.assertIn("public report", text)
