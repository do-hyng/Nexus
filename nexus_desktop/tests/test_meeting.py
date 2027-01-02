"""Exercise the same chat and three CLI protocols as a desktop meeting."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nexus_desktop import meeting
from nexus_desktop.timeline import meeting_text
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.engine import Archive
from nexus_desktop.locales.interface import activate, language
from nexus_terminal.config import PROVIDERS
from nexus_terminal import team


class Meeting(DesktopFixture):
    def checked(self, **said):
        """One request with a change. A check runs in a new process and ends the way it is asked to, like every other step."""
        verify = meeting.Conference.verify

        def check(panel, result):
            self.state(**{p: {"text": text} for p, text in said.items()})
            return verify(panel, result)

        self.state(**{p: {"text": "fixed\nREPLY: none"} for p in PROVIDERS})
        w = self.launch(*PROVIDERS)
        w.save(lambda d: team.set_meeting(d, lead="claude"))
        w.composer.provider.select_choice(team.MEETING)
        with patch.object(meeting.Conference, "verify", check):
            self.send("repair app.py")
            self.idle()
        return w, Archive.read(w.session)[0][-1]

    def test_three_independent_proposals_exchange_and_selected_lead(self):
        self.state(**{p: {"text": f"idea-{p}\nREPLY: none"} for p in PROVIDERS})
        w = self.launch(*PROVIDERS)
        w.save(lambda d: team.set_meeting(d, lead="claude"))
        w.composer.provider.select_choice(team.MEETING)
        w.session.access.select("read", w.session.cwd)
        self.send("a new issue")
        self.idle()
        calls = self.turns()
        self.assertEqual(len(calls), 7, (w.notice_label.text(), w.activity.log, [c["name"] for c in calls]))
        for p in PROVIDERS:
            first, second = self.turns(p)[:2]
            # The user's own words come last, after everything that Nexus or the other AIs say.
            self.assertTrue(first["prompt"].endswith("\n\n[User request]\na new issue"), first["prompt"])
            self.assertIn(meeting.PROPOSE, first["prompt"])
            self.assertIn(meeting.REVIEW, second["prompt"])
            self.assertNotIn("another project", first["prompt"])
            self.assertNotIn("a new issue", second["prompt"])
            self.assertNotIn("idea-", first["prompt"])
            for q in PROVIDERS:
                if p != q:
                    self.assertIn("idea-" + q, second["prompt"])
        self.assertEqual(calls[-1]["name"], "claude")
        self.assertIn("[Nexus meeting · final]", calls[-1]["prompt"])
        self.assertEqual(w.session.journal.rounds, 1)
        saved = Archive.read(w.session)[0][-1]
        self.assertEqual(len(saved["helpers"]), 6)
        self.assertEqual(sum(t == "helper" and bool(d.get("speech")) for _, t, d in saved["events"]), 6)
        self.assertEqual(saved["answers"][-1]["provider"], "claude")
        reviews = [row for _, kind, row in saved["events"]
                   if kind == "helper" and row.get("role") == meeting.LABELS["review"]]
        self.assertEqual(len(reviews), 3)
        for review in reviews:
            self.assertEqual(meeting_text(review), "idea-" + review["provider"])
            self.assertTrue(review["speech"].endswith("REPLY: none"))

    def test_only_a_challenged_participant_replies_and_a_new_process_gets_the_context(self):
        self.state(codex={"text": "claim A\nREPLY: none"}, agy={"text": "claim B\nREPLY: none"},
                   claude={"text": "check claim A\nREPLY: codex"})
        w = self.launch(*PROVIDERS)
        w.save(lambda cfg: team.set_meeting(cfg, lead="agy"))
        w.composer.provider.select_choice(team.MEETING)
        w.session.access.select("read", w.session.cwd)
        original = meeting.Conference.round

        def expire(panel, phase, prompts):
            if phase == "response":
                panel.seats["codex"].pool.close(force=True)
            return original(panel, phase, prompts)

        with patch.object(meeting.Conference, "round", expire):
            self.send("investigate the mismatch")
            self.idle()
        responses = [c for c in self.turns() if "[Nexus meeting · response]" in c["prompt"]]
        self.assertEqual([c["name"] for c in responses], ["codex"])
        for text in (meeting.RESPOND, "claim A", "check claim A"):
            self.assertIn(text, responses[0]["prompt"])
        self.assertTrue(responses[0]["prompt"].endswith("[User request]\ninvestigate the mismatch"))
        self.assertEqual(len(self.turns()), 8)
        self.assertEqual(self.turns()[-1]["name"], "agy")
        self.assertIn("Codex", meeting_text({"role": meeting.LABELS["review"], "speech": "REPLY: codex"}))
        self.assertEqual(meeting.requested("objection without an address", "agy"), {"codex", "claude"})
        self.assertEqual(meeting.requested("REPLY: unknown", "codex"), {"agy", "claude"})

    def test_missing_read_only_cli_option_blocks_every_send(self):
        w = self.launch(*PROVIDERS)
        w.composer.provider.select_choice(team.MEETING)
        probe = w.session._probe

        def limited(name, folder):
            status = probe(name, folder)
            return replace(status, compatibility="limited", missing=("--tools",)) if name == "claude" else status

        with patch.object(w.session, "_probe", limited):
            self.send("nothing may leave")
            self.idle()
        self.assertEqual(self.turns(), [])
        self.assertTrue(w.session.retryable)

    def test_prior_public_text_is_masked_before_clipping_for_every_participant(self):
        self.state(**{p: {"text": "noted\nREPLY: none"} for p in PROVIDERS})
        w = self.launch(*PROVIDERS)
        w.session.access.select("read", w.session.cwd)
        self.send("Preserve the blue heading. password=ExampleOnly")
        self.idle()
        w.composer.provider.select_choice(team.MEETING)
        self.send("Which heading?")
        self.idle()
        proposals = [c["prompt"] for c in self.turns() if "[Nexus meeting · proposal]" in c["prompt"]]
        self.assertEqual(len(proposals), 3)
        for text in proposals:
            self.assertIn("blue heading", text)
            self.assertNotIn("ExampleOnly", text)

    def test_writer_is_excluded_and_issue_does_not_repeat_an_edit(self):
        # Writable mock Claude reports an edit to app.py. Both peers use fresh read-only seats.
        w, saved = self.checked(agy="The total is still wrong.\nVERDICT: ISSUE", codex="Looks right.\nVERDICT: PASS")
        checks = [c for c in self.turns() if "[Nexus meeting · verify]" in c["prompt"]]
        self.assertCountEqual([c["name"] for c in checks], ["codex", "agy"])
        self.assertTrue(all("app.py" in c["prompt"] and c["prompt"].endswith("[User request]\nrepair app.py") for c in checks))
        self.assertEqual(len(self.turns("claude")), 3)
        self.assertFalse(w.session.pending)
        self.assertEqual(len(saved["helpers"]), 8)
        self.assertIn([1, "verification", meeting.ISSUE], saved["events"])
        self.assertEqual(saved["answers"][-1]["provider"], "claude")

    def test_an_earlier_verdict_that_a_check_quotes_is_not_its_own(self):
        """Each check said that it had passed, and the line below them that a problem was reported."""
        w, saved = self.checked(agy="VERDICT: ISSUE was the old result. Fixed and tested again.\nVERDICT: PASS", codex="VERDICT: PASS")
        cards = [meeting_text(row).split("\n")[-1] for _, kind, row in saved["events"]
                 if kind == "helper" and row["role"] == meeting.LABELS["verify"]]
        self.assertEqual(cards, ["검증 통과"] * 2)
        self.assertIn([1, "verification", meeting.PASSED], saved["events"])
        self.assertFalse(w.session.pending)

    def test_stop_during_verification_keeps_the_completed_action(self):
        self.state(**{p: {"text": "done\nREPLY: none"} for p in PROVIDERS})
        w = self.launch(*PROVIDERS)
        w.save(lambda d: team.set_meeting(d, lead="claude"))
        w.composer.provider.select_choice(team.MEETING)
        with patch.object(meeting.Conference, "verify", side_effect=KeyboardInterrupt):
            self.send("do the work")
            self.idle()
        self.assertEqual(len(self.turns()), 7)
        self.assertEqual(w.session.journal.rounds, 1)
        self.assertFalse(w.session.pending)
        saved = Archive.read(w.session)[0][-1]
        self.assertIn([1, "verification", meeting.INCOMPLETE], saved["events"])

    def test_antigravity_gets_the_names_of_the_files_because_it_cannot_list_a_folder(self):
        """It guessed names and tried commands that are not allowed here. A check then counted as uncertain."""
        (self.project / "가격 계산.py").write_text("x = 1\n", encoding="utf-8")
        (self.project / ".env").write_text("A=1", encoding="utf-8")
        self.state(**{p: {"text": "REPLY: none\nVERDICT: PASS"} for p in PROVIDERS})
        w = self.launch(*PROVIDERS)
        w.save(lambda d: team.set_meeting(d, lead="claude"))
        w.composer.provider.select_choice(team.MEETING)
        self.send("repair app.py")
        self.idle()
        for p in PROVIDERS:
            fresh = [c["prompt"] for c in self.turns(p) if "[User request]" in c["prompt"]]
            self.assertTrue(fresh)
            for text in fresh:
                self.assertEqual("\n가격 계산.py\n" in text, p == "agy", text)
                self.assertNotIn(".env", text)
        again = [c["prompt"] for c in self.turns("agy") if "[Nexus meeting · review]" in c["prompt"]]
        self.assertNotIn("가격 계산.py", again[0])  # the same client already has it
        self.assertIn([1, "verification", meeting.PASSED], Archive.read(w.session)[0][-1]["events"])

    def test_long_statements_and_a_long_answer_before_arrive_whole(self):
        """Everything was cut to 2,200 characters once, so the others judged an opinion without its middle."""
        said = {p: f"{p} begins. " + "detail " * 800 + f"KEY-{p} " + "detail " * 60 + "\nREPLY: none" for p in PROVIDERS}
        self.state(codex={"text": "earlier " * 700 + "KEY-BEFORE " + "earlier " * 100}, claude={"text": said["claude"]}, agy={"text": said["agy"]})
        w = self.launch(*PROVIDERS)
        w.session.access.select("read", w.session.cwd)
        self.send("Explain the plan.", provider="codex")
        self.idle()
        self.state(**{p: {"text": said[p]} for p in PROVIDERS})
        w.save(lambda d: team.set_meeting(d, lead="claude"))
        w.composer.provider.select_choice(team.MEETING)
        self.send("Is it right?")
        self.idle()
        for p in PROVIDERS:
            first, second = [c["prompt"] for c in self.turns(p) if "[Nexus meeting · " in c["prompt"]][:2]
            self.assertIn("KEY-BEFORE", first)
            for q in set(PROVIDERS) - {p}:
                self.assertIn(f"KEY-{q}", second)
        final = self.turns("claude")[-1]["prompt"]
        for p in PROVIDERS:  # the opinion and the check of each, a fair share of them where it gets long
            self.assertEqual(final.count(f"{p} begins."), 2)
        self.assertLess(len(final), meeting.SPOKEN + 4_000)


class Verdict(TestCase):
    """One reading of a check, for its own card and for the result of all."""
    SHOWN = {"pass": "검증 통과", "issue": "문제 발견", "unknown": "검증 불확실"}
    ENDED = {
        "VERDICT: PASS": "pass", "Fine.\n\nVERDICT: PASS \n\n": "pass", "Fine.\r\nverdict:  pass\r\n": "pass",
        "VERDICT: ISSUE\nwas the old result.\nVERDICT: PASS": "pass", "> VERDICT: ISSUE\nVERDICT: UNKNOWN": "unknown",
        "It said VERDICT: PASS before.\nVERDICT: ISSUE": "issue",
        # Anything but that line at the very end is no verdict, whichever way it leans.
        "": None, "Looks fine.": None, "VERDICT: PASS\nREPLY: none": None, "VERDICT: ISSUE\nREPLY: none": None,
        "VERDICT: PASS, but nothing ran.": None, "VERDICT: ISSUE remains": None, "So VERDICT: PASS": None, "**VERDICT: PASS**": None,
        "VERDICT: PASSED": None, "VERDICT: PASS or ISSUE": None, "```\nVERDICT: PASS\n```": None, "VERDICT:\nPASS": None,
        "VERDICT: ISSUE.": None, "VERDICT: İSSUE": None, "VERDICT: ıSSUE": None, "VERDICT: IſSUE": None, "VERDICT: PAſſ": None}

    def setUp(self):
        self.addCleanup(activate, language())
        activate("ko")

    def outcome(self, *checks, error=None, paths=("app.py",), states=()):
        """What the user is told when the two that did not write end like this."""
        rows = [(1, "helper", {"role": meeting.LABELS["verify"], "state": state}) for state in states]
        panel = object.__new__(meeting.Conference)
        panel.turn = SimpleNamespace(interrupted_files=[], files=[], unsure=[], events=rows)
        panel.session = SimpleNamespace(meeting_instructions="", restated=lambda plan: "Fix it")
        panel.lead, panel.plan, panel.seats, panel.record = "claude", None, {}, {}

        def asked(phase, prompts):
            self.assertEqual(list(prompts), ["codex", "agy"])
            panel.record[phase] = {p: text for p, text in zip(prompts, checks) if text is not None}
            return error

        with patch.object(panel, "ready", lambda names: None, create=True), patch.object(panel, "round", asked, create=True):
            return panel.verify(SimpleNamespace(files=list(paths), text="Done"))

    def test_the_card_and_the_result_read_the_same_line(self):
        for text, found in self.ENDED.items():
            with self.subTest(text=text):
                self.assertEqual(meeting.verdict(text), found)
                shown = str(meeting_text({"role": meeting.LABELS["verify"], "speech": text})).split("\n")[-1]
                self.assertEqual(shown, self.SHOWN[found] if found else text.rstrip().split("\n")[-1])
                if text:  # an empty answer never gets this far
                    want = {"pass": meeting.PASSED, "issue": meeting.ISSUE}.get(found, meeting.UNKNOWN)
                    self.assertEqual([self.outcome(text, "VERDICT: PASS"), self.outcome("VERDICT: PASS", text)], [want] * 2)

    def test_a_reported_problem_comes_before_everything_else(self):
        issue, passed = "The sum is wrong.\nVERDICT: ISSUE", "VERDICT: PASS"
        for other, more in ((passed, {}), ("No verdict", {}), ("VERDICT: UNKNOWN", {}), (None, {"error": "Codex · limit"}),
                            (passed, {"paths": [f"{n}.py" for n in range(81)]}), (passed, {"states": ["limited"]})):
            with self.subTest(other=other, **more):
                self.assertEqual(self.outcome(other, issue, **more), meeting.ISSUE)

    def test_nothing_short_of_two_clean_checks_passes(self):
        passed = "VERDICT: PASS"
        self.assertEqual(self.outcome(passed, passed, states=["done", "done"]), meeting.PASSED)
        self.assertEqual(self.outcome(passed, "VERDICT: UNKNOWN"), meeting.UNKNOWN)
        self.assertEqual(self.outcome(passed, None, error="Codex · limit"), meeting.INCOMPLETE)
        self.assertEqual(self.outcome(passed, passed, paths=[f"{n}.py" for n in range(81)]), meeting.UNKNOWN)
        self.assertEqual(self.outcome(passed, passed, states=["done", "limited"]), meeting.UNKNOWN)
