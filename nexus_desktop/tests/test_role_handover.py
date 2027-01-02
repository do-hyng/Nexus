"""A new helper can pick up public work of the same role without inheriting a private task."""
import json
from unittest import TestCase
from unittest.mock import patch

from nexus_desktop import handover, helpers, room
from nexus_terminal.team import HELPERS


def turn(role="code", provider="claude", request="Check the rate.", report="Set rate to 12.", state="done"):
    event = {"helper": "work-1234", "role": HELPERS[role], "provider": provider, "state": state,
             "task": "private-task", "reason": "private-error", "changed": ["fees.py"], "ok": state == "done"}
    return {"request": request, "answers": [], "events": [(0, "helper", event)],
            "reports": [{"provider": provider, "job": "work-1234", "text": report}]}


def data(prompt):
    return json.loads(prompt.strip().splitlines()[-1])


def snapshot(prior, role="code", shorten=None):
    return handover.snapshot("", prior, {"request": "Continue."}, shorten, role=role)


class RoleHandover(TestCase):
    def test_role_survives_reopening_and_cross_service_handoffs_without_repeating_recent_rows(self):
        first = turn(request="a" * 633 + "Preserve ID 42072" + "z" * 637)
        first["events"].append((0, "", "Use rate 14 instead."))
        for role in ("code", "docs"):
            first["events"][0][2]["role"] = HELPERS[role]
            other = "docs" if role == "code" else "code"
            prior = {32: {"request": "Use 29 instead."}, 31: turn(role, "agy", "Apply 27.", "Changed to 27."),
                     20: turn(other, request="Unrelated draft", report="Other work"), 1: first}
            text = snapshot({n: json.loads(json.dumps(t)) for n, t in prior.items()}, role)
            rows = data(text)["previous"]
            self.assertEqual([r["turn"] for r in rows], [1, 31, 32])
            self.assertEqual(rows[0]["user"], first["request"])
            self.assertEqual(rows[0]["later_user"], "Use rate 14 instead.")
            self.assertEqual(rows[-1]["user"], "Use 29 instead.")
            self.assertIn("Some turns are left out", text)
            self.assertEqual(text.count("Apply 27."), 1)
            self.assertIn("Changed to 27.", text)
            self.assertIn("fees.py", text)
            for fragment in ("Unrelated draft", "Other work", "private-", "work-1234"):
                self.assertNotIn(fragment, text)

    def test_reports_are_scoped_to_job_and_provider_and_preserve_status(self):
        for state in ("done", "limited", "stopped", "failed"):
            row = turn(state=state)
            row["reports"][0]["concurrent"] = True
            row["reports"].append({"provider": "agy", "job": "work-1234", "text": "private-other"})
            row["events"].append((0, "helper", {"provider": "claude", "role": HELPERS["docs"],
                                                "helper": "docs-2", "changed": ["private.txt"],
                                                "native": {"completed": 1, "files": ["private.txt"]}}))
            row["reports"].append({"provider": "claude", "job": "docs-2", "text": "private-doc"})
            row["stopped"] = True
            text = snapshot({1: row})
            self.assertNotIn("private", text)
            entry = data(text)["previous"][0]
            self.assertTrue(entry["stopped"])
            work, = entry["same_role"]
            self.assertEqual(work["state"], state)
            self.assertEqual(work["changed"], ["fees.py"])
            if state in ("done", "limited"):
                self.assertEqual(work["report"], "Set rate to 12.")
                self.assertIn(room.RECHECK, text)
            else:
                self.assertNotIn("report", work)

    def test_filter_before_clipping_and_skip_unrelated_or_ambiguous_work(self):
        row = turn(request='--password "private-a private-b"', report="PGPASSWORD=" + "private-h" * 1300)
        job = row["events"][0][2]
        job["changed"] = [r"C:\private-dir\safe.py", "../private-dir/ok.txt", "PGPASSWORD=private-p"]
        row["events"].extend([(0, "step", {"output": "private-log"}), (0, "", "passwd=private-c")])
        prior = {1: row, 4: {"request": "Later"}, 5: {"request": "More"}}
        text = snapshot(prior)
        self.assertNotIn("private", text)
        self.assertIn("<secret>", text)
        self.assertIn("safe.py", text)
        self.assertIn("ok.txt", text)
        for other in ("docs", "research", "review", None):
            self.assertNotIn("safe.py", snapshot(prior, other))
        row["reports"][0].update(text="private-report", hidden=True)
        self.assertNotIn("private", snapshot(prior))
        row["reports"][0]["hidden"] = False
        row["events"].append((0, "helper", {**job, "role": HELPERS["docs"]}))
        self.assertNotIn("private", snapshot(prior))
        job["internal"] = True
        self.assertNotIn("safe.py", snapshot(prior))
        job["internal"] = False
        row["private"] = True
        self.assertNotIn("safe.py", snapshot(prior))

    def test_only_the_fresh_prompt_includes_role_work(self):
        row = turn()
        earlier = helpers.Memory("code", "key", {}, "auto", "", None)
        current = helpers.Memory("code", "key", {}, "auto", "", None)
        snapshot({1: row}, shorten=lambda d: earlier.update(d, None, []))
        full, short = snapshot({1: row}, shorten=lambda d: current.update(d, earlier, ["new.py"]))
        self.assertIn("Set rate to 12.", full)
        self.assertNotIn("Set rate to 12.", short)
        self.assertIn("new.py", short)
        self.assertEqual(data(short)["previous"], [])
        self.assertEqual(data(short)["current_user"], ["Continue."])

    def test_keep_intermediate_corrections_from_the_same_role(self):
        prior = {1: turn(request="Set the rate to 29."),
                 2: turn(request="Correction, use 14 instead.", report="Changed the rate."),
                 3: turn("docs", request="Private draft"),
                 4: turn(request="Update the font."), 5: {"request": "Open the menu."}}
        text = snapshot(prior)
        self.assertIn("Correction, use 14 instead.", text)
        self.assertNotIn("Private draft", text)
        self.assertEqual(text.count("Update the font."), 1)

    def test_extra_history_is_bounded_and_only_includes_relevant_turns(self):
        prior = {n: turn(request="u" * 9000, report="a" * 9000) for n in range(1, 18)}
        for row in prior.values():
            row["events"][0][2]["changed"] = ["z" * 200 + str(i) for i in range(100)]
        prior[1] = turn("docs", request="Unrelated first turn.")
        with patch.object(room, "subwork", return_value="Native work " + "b" * 2000):
            text = snapshot(prior)
        self.assertNotIn("Unrelated", text)
        self.assertIn("Native work", text)
        self.assertLess(len(text), 8200)
        self.assertLessEqual(len(data(text)["previous"]), 4)
