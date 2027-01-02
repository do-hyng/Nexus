"""A message that is taken back before it starts leaves nothing behind that a retry of the request before it could trip over."""
from threading import Event
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent

from nexus_desktop.tests import test_finished_answers as cases, test_retry_identity
from nexus_desktop.timeline import TurnFold
from nexus_desktop.widgets import Request

DRAFT = "Something unrelated"


class RetryAfterDraft(cases.Answers):
    failed = test_retry_identity.RetryIdentity.failed
    retry = test_retry_identity.RetryIdentity.retry

    def take_back(self, w):
        """Esc while Nexus still prepares the message. Nothing of it reaches an AI."""
        asked, go, prepare = Event(), Event(), w.session.prepare

        def held(*args, **more):
            asked.set()
            go.wait(60)
            return prepare(*args, **more)

        with mock.patch.object(w.session, "prepare", held):
            self.send(DRAFT)
            self.wait(asked.is_set)
            self.assertEqual(self.shown(DRAFT), 1)
            self.escape()
            go.set()
            self.idle()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # its place in the conversation is really gone
        self.assertEqual(w.composer.editor.toPlainText(), DRAFT)
        w.composer.editor.clear()

    def test_the_answer_appears_below_the_original_request(self):
        w = self.failed()
        for reopened in (False, True):  # a reopened chat builds the places of its requests anew
            with self.subTest(reopened=reopened):
                if reopened:
                    w.session.close()  # the next client reads the new state
                    self.state(codex={"mode": "quota"})
                    self.send("Another request")
                    self.idle()
                    w = self.reopen()
                self.assertTrue(w.session.retryable)
                self.take_back(w)
                self.take_back(w)
                sent, answer = len(self.turns("codex")), f"ANSWER-{reopened}"
                self.state(codex={"update": f"PROGRESS-{reopened}", "text": answer})
                self.retry(w)  # the fixture reports every exception that Qt would only print
                self.assertEqual(len(self.turns("codex")), sent + 1)
                self.assertNotIn(DRAFT, self.turns("codex")[-1]["prompt"])
                self.assertEqual([self.shown(text) for text in (answer, DRAFT)], [1, 0])
                # The fold of this turn stands between its own request and its answer.
                body = w.chat.thread_body
                panels = [body.itemAt(i).widget() for i in range(body.count() - 2)]
                request = max(i for i, panel in enumerate(panels) if isinstance(panel, Request))
                folds = [i for i, panel in enumerate(panels) if panel.findChildren(TurnFold)]
                self.assertTrue(folds and folds[-1] > request, (request, folds))
        self.reopen()
        self.assertEqual([self.shown(text) for text in ("ANSWER-False", "ANSWER-True", DRAFT)], [1, 1, 0])
