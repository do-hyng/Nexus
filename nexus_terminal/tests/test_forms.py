"""Antigravity asks with a form. Each answer has to come back in the field and with the value that the form names."""
import time
from types import SimpleNamespace
import unittest

from nexus_terminal import inquiries, outbox


def options(*names):
    return [{"const": f"value of {name}", "title": name} for name in names]


def one(title, *names):
    return {"type": "string", "title": title, **({"oneOf": options(*names)} if names else {})}


def several(title, *names):
    return {"type": "array", "title": title, "items": {"anyOf": options(*names)}}


OTHER = {"type": "string", "title": "Other"}


class Forms(unittest.TestCase):
    def ask(self, fields, *answers, **more):
        """(the reply, the questions the user saw, the clock)"""
        said, seen = iter(answers), []

        def on_input(provider, question, number, count):
            seen.append(question)
            return next(said)
        clock = SimpleNamespace(on_input=on_input, owed=[], replied={}, last=time.monotonic(), deadline=time.monotonic() + 60,
                                check_cancel=lambda: None)
        params = {"mode": "form", "toolCallId": "call-1", "requestedSchema": {"type": "object", "properties": fields}, **more}
        return inquiries.agy_reply(params, clock), seen, clock

    def test_each_answer_goes_into_its_own_field(self):
        both = {"q0": one("Style?", "Plain", "Bold"), "q0_other": OTHER, "q1": several("Pages?", "About", "Home"), "q1_other": OTHER}
        for answers, content in (
                ((["Bold"], ["About", "Home"]), {"q0": "value of Bold", "q1": ["value of About", "value of Home"]}),
                ((["Pastel"], ["Home", "Shop"]), {"q0_other": "Pastel", "q1": ["value of Home"], "q1_other": "Shop"}),
                ((["Pastel"], ["Shop"]), {"q0_other": "Pastel", "q1_other": "Shop"}),
                (([], ["Home"]), {"q1": ["value of Home"]}),  # left out
                ((["Plain"], []), {"q0": "value of Plain"})):
            with self.subTest(answers=answers):
                reply, seen, clock = self.ask(both, *answers)
                self.assertEqual(reply, {"action": "accept", "content": content})
                self.assertEqual([(q.text, q.labels, q.multiple, q.custom) for q in seen],
                                 [("Style?", ("Plain", "Bold"), False, True), ("Pages?", ("About", "Home"), True, True)])
                self.assertEqual([row["kind"] for row in clock.replied["call-1"]], [outbox.ANSWER] * 2)

    def test_leaving_out_every_question_declines_the_form(self):
        self.assertEqual(self.ask({"q0": one("Style?", "Plain"), "q0_other": OTHER}, [])[0], {"action": "decline"})

    def test_questions_without_options_or_without_other_words(self):
        reply, seen, _ = self.ask({"name": one("Name?"), "q1": one("Size?", "S", "L")}, ["Gallery"], ["L"])
        self.assertEqual(reply["content"], {"name": "Gallery", "q1": "value of L"})
        self.assertEqual([(q.labels, q.custom) for q in seen], [((), True), (("S", "L"), False)])

    def test_a_form_nexus_cannot_show_is_declined_without_asking(self):
        """Half of a form would be an answer that the user never gave."""
        known = one("Style?", "Plain", "Bold")
        for name, fields, more in (
                ("number", {"q0": known, "q1": {"type": "integer", "title": "How many?"}}, {}),
                ("no title", {"q0": known, "q1": {"type": "string"}}, {}),
                ("enum", {"q0": {"type": "string", "title": "Style?", "enum": ["a", "b"]}}, {}),
                ("list without options", {"q0": several("Pages?")}, {}),
                ("the same name twice", {"q0": one("Style?", "Plain", "Plain")}, {}),
                ("broken option", {"q0": {"type": "string", "title": "Style?", "oneOf": ["Plain"]}}, {}),
                ("hidden characters", {"q0": one("Style\u202e?", "Plain")}, {}),
                ("broken field", {"q0": known, "q1": None}, {}),
                ("nothing", {}, {}),
                ("too many", {f"q{n}": known for n in range(41)}, {}),
                ("not a form", {"q0": known}, {"mode": "url"}),
                ("no call", {"q0": known}, {"toolCallId": None}),
                ("no schema", {}, {"requestedSchema": None})):
            with self.subTest(name):
                reply, seen, clock = self.ask(fields, **more)
                self.assertEqual((reply, seen, clock.owed, clock.replied), ({"action": "decline"}, [], [], {}))

    def test_a_form_of_forty_fields_is_asked_to_the_end(self):
        reply, seen, _ = self.ask({f"q{n}": one(f"Question {n}?", "Yes", "No") for n in range(40)}, *([["No"]] * 40))
        self.assertEqual((len(seen), reply["content"]), (40, {f"q{n}": "value of No" for n in range(40)}))

    def test_nobody_to_ask_declines(self):
        """A helper works without the user."""
        clock = SimpleNamespace(on_input=None, owed=[], replied={})
        params = {"mode": "form", "toolCallId": "call-1", "requestedSchema": {"properties": {"q0": one("Style?", "Plain")}}}
        self.assertEqual(inquiries.agy_reply(params, clock), {"action": "decline"})
        self.assertEqual((clock.owed, clock.replied), ([], {}))


if __name__ == "__main__":
    unittest.main()
