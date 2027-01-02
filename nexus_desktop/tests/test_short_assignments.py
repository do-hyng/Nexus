"""What a helper gets besides its part, and how its answer goes back."""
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
                for promise in ("an excerpt of this request", "the last two turns", "finished reports"):
                    self.assertIn(promise, tool["description"])
                task = tool["inputSchema"]["properties"]["parts"]["items"]["properties"]["task"]["description"]
                self.assertIn("gets these words as they are", task)
        prior = {n: {"request": f"Request {n}", "answers": [{"text": f"Answer {n}"}]} for n in (1, 2, 3)}
        whole = (f"Reply with exactly `{ANSWER}`.\n" * 60)[:1599] + "!"
        data = supplied(prior, {"request": whole, "reports": [{"provider": "claude", "text": "Part one is done."}]})
        self.assertEqual(data["current_user"], [whole])
        self.assertEqual([(row["user"], row["answer"]) for row in data["previous"]],
                         [("Request 2", "Answer 2"), ("Request 3", "Answer 3")])
        self.assertEqual(data["completed_helpers"], [{"provider": "claude", "report": "Part one is done."}])
        # One more character is cut, and the helper sees that.
        data = supplied(prior, {"request": whole + "!"})
        self.assertIn("characters left out", data["current_user"][0])
        self.assertNotIn("completed_helpers", data)

    def test_an_answer_alone_arrives_unchanged_with_what_the_client_reported(self):
        plain = team.report(stage("code"), Result(True, text=ANSWER), 2)
        noted = team.report(stage("code"), Result(True, text=ANSWER, files=["fees.py"], denials=["npm test"]), 2)
        for text in (plain, noted):
            self.assertEqual(text.split("\n\n", 1)[1], ANSWER)
        for line in ("Changed files: fees.py", "Blocked by permissions: npm test"):
            self.assertIn(line, noted)
            self.assertNotIn(line, plain)
