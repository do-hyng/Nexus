"""Offline regression checks: fake snapshots only; no providers or product run."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import stage_marker
from scripts.steering_trigger import next_steer

ROOT = Path(__file__).resolve().parent
RUN = "offline-fresh-run"
TURN = "active-native-turn"


def marker(stage, baseline, epoch=10):
    return {"stage": stage, "epoch": epoch, "run_id": RUN,
            "source_baseline": baseline,
            "source_baseline_sha256": stage_marker.baseline_digest(baseline)}


def writer(number, status="SENT", sent_at=11):
    return {"turn_id": f"code-{number}", "task_id": "fresh-task", "kind": "code",
            "role": "claude", "status": status, "sent_at": sent_at}


def completed_initial(finished_at=9):
    return {**writer(1, "COMPLETED", 1), "gate": "PASS", "finished_at": finished_at,
            "error": None}


class SteeringRegression(unittest.TestCase):
    def codex_decision(self, markers, snapshot, attempts=None, turns=None, active=True):
        if attempts is None:
            attempts = [{"number": 1, "delivery_state": "acknowledged", "ack": {"turnId": TURN}}]
        if turns is None:
            turns = [completed_initial()]
        return next_steer(markers, snapshot, attempts, turns, RUN, TURN,
                          writer_mode="codex_additions", native_turn_active=active)

    def test_codex_mode_keeps_initial_request_during_active_claude_write(self):
        markers = [marker("initial_code", {})]
        decision = self.codex_decision(markers, {"app.py": "new"}, [], [writer(1)])
        self.assertEqual(decision["number"], 1)
        self.assertEqual(decision["active_provider_turn"], writer(1))
        for turns in ([], [completed_initial()], [writer(1), writer(2)]):
            with self.subTest(turns=turns):
                self.assertIsNone(self.codex_decision(markers, {"app.py": "new"}, [], turns))

    def test_codex_mode_requires_native_active_not_just_retained_turn_id(self):
        for stage, attempts, turns in (("initial_code", [], [writer(1)]),
                                       ("addition1_code", None, None)):
            for active in (False, None):
                with self.subTest(stage=stage, active=active):
                    self.assertIsNone(self.codex_decision([marker(stage, {})],
                        {"app.py": "new"}, attempts, turns, active))

    def test_codex_addition_requires_successful_handoff_before_marker(self):
        markers, snapshot = [marker("addition1_code", {})], {"app.py": "new"}
        decision = self.codex_decision(markers, snapshot)
        self.assertEqual(decision["number"], 2)
        self.assertEqual(decision["writer_role"], "codex")
        self.assertEqual(decision["native_turn_id"], TURN)
        self.assertIsNone(decision["active_provider_turn"])
        self.assertEqual(decision["completed_provider_turn"], completed_initial())
        changes = ({"status": "SENT"}, {"status": "QUEUED"}, {"status": "OUTCOME_UNKNOWN"},
                   {"status": "FAILED"}, {"gate": "PASS_WITH_DENIALS"}, {"gate": None},
                   {"error": "failure"}, {"finished_at": None}, {"finished_at": 11},
                   {"sent_at": None}, {"sent_at": 12}, {"role": "gemini"}, {"kind": "record"})
        for change in changes:
            with self.subTest(change=change):
                self.assertIsNone(self.codex_decision(markers, snapshot,
                    turns=[{**completed_initial(), **change}]))
        for turns in ([], [completed_initial(), writer(2)],
                      [completed_initial(), writer(2, "QUEUED")]):
            with self.subTest(turns=turns):
                self.assertIsNone(self.codex_decision(markers, snapshot, turns=turns))

    def test_codex_source_mutation_uses_atomic_stage_baseline_not_poll_history(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory); target = work / "product"; logs = work / "logs"
            target.mkdir(); logs.mkdir()
            source = target / "app.py"
            source.write_text("VALUE = 1\n", encoding="utf-8")
            stage_marker.record_stage("initial_code", target, logs, RUN)
            row = stage_marker.record_stage("addition1_code", target, logs, RUN)
            turns = [completed_initial(row["epoch"] - .001)]
            before = stage_marker.source_snapshot(target)
            self.assertIsNone(self.codex_decision(stage_marker.read_markers(logs), before, turns=turns))
            source.write_text("VALUE = 2\n", encoding="utf-8")
            after = stage_marker.source_snapshot(target)
            # The observer may first see the marker only after the sole edit.
            self.assertIsNone(self.codex_decision([], after, turns=turns))
            decision = self.codex_decision(stage_marker.read_markers(logs), after, turns=turns)
            self.assertEqual(decision["marker"]["source_baseline"], before)
            self.assertEqual(decision["number"], 2)

    def test_codex_unknown_delivery_fails_closed_and_second_is_attempted_once(self):
        markers, snapshot = [marker("addition1_code", {})], {"app.py": "new"}
        for status in ("dispatch_attempted", "delivery_unknown", "rejected", "ack_mismatch"):
            with self.subTest(status=status):
                self.assertIsNone(self.codex_decision(markers, snapshot,
                    [{"number": 1, "delivery_state": status, "ack": {"turnId": TURN}}]))
        self.assertIsNone(self.codex_decision(markers, snapshot,
            [{"number": 1, "delivery_state": "acknowledged", "ack": {"turnId": "other"}}]))
        first = {"number": 1, "delivery_state": "acknowledged", "ack": {"turnId": TURN}}
        self.assertIsNone(self.codex_decision(markers, snapshot,
            [first, {"number": 2, "delivery_state": "dispatch_attempted"}]))
        self.assertIsNone(self.codex_decision(markers, None))

    def test_codex_marker_run_and_checksum_are_still_validated(self):
        row = marker("addition1_code", {})
        row["run_id"] = "previous-run"
        with self.assertRaises(ValueError):
            self.codex_decision([row], {"app.py": "new"})
        row = marker("addition1_code", {})
        row["source_baseline_sha256"] = "invalid"
        with self.assertRaises(ValueError):
            self.codex_decision([row], {"app.py": "new"})

    def test_single_fast_edit_after_unobserved_marker_is_not_lost(self):
        before, after = {"app.py": "before"}, {"app.py": "after"}
        attempts = [{"number": 1, "delivery_state": "acknowledged",
                     "ack": {"turnId": TURN}}]
        turns = [writer(1, "COMPLETED", 1), writer(2)]
        # Old interleaving: read no marker; marker is published; one edit happens;
        # read the post-edit snapshot and overwrite previous_snapshot; next poll
        # finally sees the marker, but there are no further edits.
        self.assertIsNone(next_steer([], after, attempts, turns, RUN, TURN))
        previous_snapshot = after
        old_baseline = previous_snapshot
        self.assertFalse(after != old_baseline)  # Reproduces the old missed steer.
        decision = next_steer([marker("addition1_code", before)], after,
                              attempts, turns, RUN, TURN)
        self.assertEqual(decision["number"], 2)
        self.assertEqual(decision["marker"]["source_baseline"], before)

    def test_no_trigger_without_change_or_current_stage_writer(self):
        baseline = {"app.py": "old"}
        markers = [marker("initial_code", baseline)]
        self.assertIsNone(next_steer(markers, baseline, [], [writer(1)], RUN, TURN))
        self.assertIsNone(next_steer(markers, {"app.py": "new"}, [],
                                     [writer(1, "COMPLETED")], RUN, TURN))
        self.assertIsNone(next_steer(markers, {"app.py": "new"}, [],
                                     [writer(1, sent_at=9)], RUN, TURN))
        self.assertIsNone(next_steer(markers, None, [], [writer(1)], RUN, TURN))

    def test_delivery_attempt_is_not_repeated_or_continued_when_unknown(self):
        markers = [marker("initial_code", {}), marker("addition1_code", {})]
        turns = [writer(1, "COMPLETED", 1), writer(2)]
        for state in ("dispatch_attempted", "delivery_unknown", "rejected"):
            with self.subTest(state=state):
                self.assertIsNone(next_steer(markers, {"app.py": "new"},
                    [{"number": 1, "delivery_state": state}], turns, RUN, TURN))
        self.assertIsNone(next_steer(markers, {"app.py": "new"},
            [{"delivery_state": "acknowledged", "ack": {"turnId": "different-turn"}}],
            turns, RUN, TURN))

    def test_two_attempts_never_generate_a_third(self):
        self.assertIsNone(next_steer([], {"app.py": "new"}, [{}, {}], [], RUN, TURN))

    def test_marker_atomically_publishes_baseline_before_a_single_edit(self):
        scratch = ROOT / "offline-test-tmp"
        scratch.mkdir(exist_ok=True)
        self.assertTrue(scratch.resolve().is_relative_to(ROOT.resolve()))
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            work = Path(directory); target = work / "product"; logs = work / "logs"
            target.mkdir(); logs.mkdir()
            source = target / "app.py"; source.write_text("VALUE = 1\n", encoding="utf-8")
            stage_marker.record_stage("initial_code", target, logs, RUN)
            real_replace = stage_marker.os.replace
            observations = []
            def observe_replace(temporary, destination):
                observations.append((stage_marker.read_markers(logs),
                    [json.loads(line) for line in Path(temporary).read_text(encoding="utf-8").splitlines()]))
                real_replace(temporary, destination)
            with patch.object(stage_marker.os, "replace", side_effect=observe_replace):
                stage_marker.record_stage("addition1_code", target, logs, RUN)
            self.assertEqual(len(observations[0][0]), 1)
            self.assertEqual(len(observations[0][1]), 2)
            marker_before_edit = stage_marker.read_markers(logs)[1]
            self.assertEqual(marker_before_edit["source_baseline"], stage_marker.source_snapshot(target))
            source.write_text("VALUE = 2\n", encoding="utf-8")
            attempts = [{"delivery_state": "acknowledged", "ack": {"turnId": TURN}}]
            turns = [writer(1, "COMPLETED", 1), writer(2, sent_at=marker_before_edit["epoch"] + 1)]
            decision = next_steer(stage_marker.read_markers(logs),
                stage_marker.source_snapshot(target), attempts, turns, RUN, TURN)
            self.assertEqual(decision["number"], 2)
            with self.assertRaises(ValueError):
                stage_marker.record_stage("addition1_code", target, logs, RUN)

    def test_rejects_another_run_or_corrupt_baseline(self):
        row = marker("initial_code", {})
        with self.assertRaises(ValueError):
            next_steer([row], {"app.py": "new"}, [], [writer(1)], "other-run", TURN)
        row["source_baseline_sha256"] = "invalid"
        with self.assertRaises(ValueError):
            next_steer([row], {"app.py": "new"}, [], [writer(1)], RUN, TURN)

    def test_transient_destination_lock_does_not_publish_an_incomplete_marker(self):
        scratch = ROOT / "offline-test-tmp"
        scratch.mkdir(exist_ok=True)
        self.assertTrue(scratch.resolve().is_relative_to(ROOT.resolve()))
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            work = Path(directory); target = work / "product"; logs = work / "logs"
            target.mkdir(); logs.mkdir()
            original = stage_marker.os.replace
            calls = []
            def briefly_locked(source, destination):
                calls.append(stage_marker.read_markers(logs))
                if len(calls) == 1:
                    raise PermissionError("simulated reader holds destination")
                original(source, destination)
            with patch.object(stage_marker.os, "replace", side_effect=briefly_locked):
                row = stage_marker.record_stage("initial_code", target, logs, RUN)
            self.assertEqual(calls, [[], []])
            self.assertEqual(stage_marker.read_markers(logs), [row])
            self.assertFalse((logs / "stages.lock").exists())
            self.assertFalse(list(logs.glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
