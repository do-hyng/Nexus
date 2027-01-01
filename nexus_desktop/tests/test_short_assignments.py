"""The main AI may leave out what Nexus supplies itself, and a helper may give an exact answer without a report."""
import json
from unittest import TestCase

from nexus_desktop import handover
from nexus_terminal import team
from nexus_terminal.config import PROVIDERS, defaults
from nexus_terminal.planner import Stage
from nexus_terminal.providers import Result

ANSWER = "fee | 41.50 | OK"
CALL = {"task": f"Reply with exactly `{ANSWER}`.", "files": ["fees.py"]}


def supplied(prior, live):
    return json.loads(handover.snapshot("", prior, live).strip().splitlines()[-1])


def stage(role):
    return Stage(team.HELPERS[role], role, "claude", "m", "low", write=role not in team.READ_ONLY)


class ShortAssignments(TestCase):
    def test_a_helper_gets_what_the_main_ai_is_told_to_leave_out(self):
        cfg = defaults()
        for name in PROVIDERS:
            cfg["providers"][name]["enabled"] = True
        for main in PROVIDERS:
            with self.subTest(main):
                tool = team.tools(cfg, PROVIDERS, main)[0]
                for promise in ("excerpts of this request (up to 1600 characters)", "the last two turns",
                                "finished reports when available", "Do not retype them."):
                    self.assertIn(promise, tool["description"])
                task = tool["inputSchema"]["properties"]["parts"]["items"]["properties"]["task"]["description"]
                for word in ("Scope", "constraints", "completion criteria", "answer format", "missing from the excerpts"):
                    self.assertIn(word, task)
        prior = {n: {"request": f"Request {n}", "answers": [{"text": f"Answer {n}"}]} for n in (1, 2, 3)}
        whole = (f"Reply with exactly `{ANSWER}`.\n" * 60)[:1599] + "!"
        data = supplied(prior, {"request": whole, "reports": [{"provider": "claude", "text": "Part one is done."}]})
        self.assertEqual(data["current_user"], [whole])
        self.assertEqual([(row["user"], row["answer"]) for row in data["previous"]],
                         [("Request 2", "Answer 2"), ("Request 3", "Answer 3")])
        self.assertEqual(data["completed_helpers"], [{"provider": "claude", "report": "Part one is done."}])
        # One more character is cut, so the main AI has to know where the excerpt ends.
        data = supplied(prior, {"request": whole + "!"})
        self.assertIn("characters left out", data["current_user"][0])
        self.assertNotIn("completed_helpers", data)

    def rules(self, role, continued):
        """What Nexus writes before the job. The job itself has to arrive unchanged."""
        rules, job = team.helper_prompt(stage(role), CALL, ".", continued=continued).split("[Your part]\n")
        self.assertEqual(job, f"{CALL['task']}\n\n[Related files]\nfees.py\n")
        return rules

    def test_only_a_plain_success_of_code_or_docs_may_skip_the_report(self):
        guard = "If the requested exact answer suffices and nothing changed, failed or remains uncertain,"
        for role in team.HELPERS:
            for continued in (False, True):
                with self.subTest(role=role, continued=continued):
                    rules = self.rules(role, continued)
                    before, _, otherwise = rules.partition(" give it alone. Otherwise ")
                    if role in team.READ_ONLY:
                        self.assertFalse(otherwise)
                        self.assertIn("evidence", rules)
                    elif continued:
                        # The first assignment gave the condition in full, so a warm helper is only pointed back to it.
                        self.assertNotIn("alone", rules)
                        self.assertIn("Report in the task language. Same reporting and exact-answer rules.", rules)
                    else:
                        self.assertTrue(before.endswith(guard), before)
                        report = otherwise.partition(".")[0]
                        for word in ("report", "changes", "files", "checks", "results", "gaps"):
                            self.assertIn(word, report)

    def test_shorter_instructions_keep_every_limit(self):
        first = ("do not revert or fix changes that are not yours.", "If a permission blocks you, do not work around it.",
                 "Do not call other AI services, and do not commit, push or deploy.")
        again = ("Keep changes to your part in this folder.", "Check once.",
                 "Preserve others' work. Do not commit, push, deploy, bypass permissions or call other AI services.")
        for role in team.HELPERS:
            for continued in (False, True):
                with self.subTest(role=role, continued=continued):
                    if role in team.READ_ONLY:
                        limits = ("You are read-only. Do not change files.", *first)
                    elif continued:
                        limits = again
                    else:
                        limits = ("Change only files in the working folder that belong to your part.", *first)
                    rules = self.rules(role, continued)
                    self.assertTrue(rules.startswith("You are taking one part"), rules)
                    for limit in limits:
                        self.assertIn(limit, rules)

    def test_research_and_review_get_their_full_directions_every_time(self):
        directions = {
            "research": ("Give the file path and line number or the source address for each finding",
                         "set apart what you could not confirm", "Call a guess a guess."),
            "review": ("find the problems that matter, with evidence.", "Briefly report only problems you actually confirmed",
                       "If there are none, say so.")}
        for role, wanted in directions.items():
            with self.subTest(role):
                rules = self.rules(role, False)
                for direction in wanted:
                    self.assertIn(direction, rules)
                self.assertEqual(self.rules(role, True), rules)

    def test_a_warm_helper_is_instructed_in_under_284_characters(self):
        for role in ("code", "docs"):
            with self.subTest(role):
                prompt = team.helper_prompt(stage(role), CALL, ".", continued=True)
                self.assertLess(prompt.index(CALL["task"]), 284, prompt)

    def test_an_answer_alone_arrives_unchanged_with_what_the_client_reported(self):
        plain = team.report(stage("code"), Result(True, text=ANSWER), 2)
        noted = team.report(stage("code"), Result(True, text=ANSWER, files=["fees.py"], denials=["npm test"]), 2)
        for text in (plain, noted):
            self.assertEqual(text.split("\n\n", 1)[1], ANSWER)
        for line in ("Changed files: fees.py", "Blocked by permissions: npm test"):
            self.assertIn(line, noted)
            self.assertNotIn(line, plain)
