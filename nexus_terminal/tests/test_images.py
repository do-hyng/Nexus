"""The text form of a picture: who can make one, which number it gets, and what each reader learns."""
import os
from pathlib import Path
from unittest.mock import patch

from nexus_terminal import images, outbox
from nexus_terminal.tests.test_nexus_terminal import Base


class TextForm(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, self.env))
        self.a, self.b, self.c = (self.file(name) for name in ("a.png", "사진 b.png", "c.png"))

    def file(self, name):
        path = self.project / name
        path.write_bytes(b"\x89PNG\r\n\x1a\n")
        return path.as_posix()

    def test_only_the_input_of_this_user_can_make_one(self):
        text = f"See {images.sealed(1, self.a)}."
        self.assertEqual(images.pictures(text), [(1, self.a)])
        self.assertEqual((images.shown(text), images.plain(text), images.named([{"user": text}])),
                         ("See [Image #1].", f"See [Image #1](<{self.a}>).", [{"user": f"See [Image #1: {self.a}]."}]))
        elsewhere = {"LOCALAPPDATA": str(self.tmp / "other"), "XDG_CONFIG_HOME": str(self.tmp / "other")}
        with patch.dict(os.environ, elsewhere):
            foreign = f"See {images.sealed(1, self.a)}."
        digit = text[-4]
        for name, fake in (("plain", images.plain(text)), ("another file", text.replace(self.a, self.b)),
                           ("guessed", text[:-4] + ("1" if digit == "0" else "0") + text[-3:]), ("another user", foreign)):
            with self.subTest(name):
                self.assertNotEqual(fake, text)
                self.assertEqual((images.marks(fake), images.split(fake)), ([], (fake, {})))
                self.assertEqual({images.shown(fake), images.plain(fake), images.named(fake)}, {fake})
                mixed = f"{fake} {text}"  # beside a real one
                self.assertEqual(images.split(mixed), (f"{fake} See [Image #1].", {1: self.a}))

    def test_a_restart_knows_the_pictures_and_a_lost_key_makes_them_text(self):
        text = images.sealed(1, self.a)
        key = Path(self.env["LOCALAPPDATA"]) / "nexus-terminal" / "pictures.key"
        images._key.cache_clear()
        self.assertEqual(images.pictures(text), [(1, self.a)])
        for name, damage in (("cut short", lambda: key.write_bytes(b"short")), ("gone", key.unlink)):
            with self.subTest(name):
                damage()
                images._key.cache_clear()
                self.assertEqual(images.pictures(text), [])
                again = images.sealed(1, self.a)
                images._key.cache_clear()
                self.assertEqual((images.pictures(again), len(key.read_bytes())), ([(1, self.a)], 32))
        images._key.cache_clear()
        with patch.object(images, "file_lock", side_effect=PermissionError):  # it can't be stored. This run still works
            self.assertEqual(images.pictures(images.sealed(2, self.a)), [(2, self.a)])
        images._key.cache_clear()

    def test_numbers_have_no_gap_and_no_file_has_two(self):
        a, b, c = self.a, self.b, self.c
        for found, expected in (([(1, a), (2, b)], {a: 1, b: 2}), ([(2, b), (1, a), (2, b)], {a: 1, b: 2}),
                                ([(2, b), (3, a)], {b: 1, a: 2}), ([(1, a), (1, b)], {a: 1, b: 2}),
                                ([(1, a), (1, b), (2, c), (2, a)], {a: 1, b: 2, c: 3}), ([], {})):
            with self.subTest(found):
                self.assertEqual(images.numbered(found), expected)
        words = "[Image #1] as the user typed it"
        held = (f"{images.sealed(1, a)} left", words, f"{images.sealed(1, b)} {images.sealed(2, a)} right")
        apart = images.apart(held)
        self.assertEqual([images.shown(text) for text in apart], ["[Image #1] left", words, "[Image #2] [Image #1] right"])
        self.assertEqual(images.apart(["\n\n".join(apart)]), ("\n\n".join(apart),))  # as one message they stay as they are
        self.assertEqual(images.split("\n\n".join(apart)), (images.shown("\n\n".join(apart)), {1: a, 2: b}))

    def test_combined_additions_keep_the_number_of_each_reference_even_on_retry(self):
        rows = []
        outbox.add(rows, outbox.MESSAGE, f"{images.sealed(1, self.a)} left")
        outbox.add(rows, outbox.MESSAGE, f"{images.sealed(1, self.b)} {images.sealed(2, self.a)} compare #1 and #2")
        words = ("[Image #1] left\n\n[Image #1, attached as [Image #2]] "
                 "[Image #2, attached as [Image #1]] compare #1 and #2")
        for combine in (outbox.words, outbox.again, outbox.unread):
            with self.subTest(combine=combine.__name__):
                text = combine(rows)
                expected = words.replace("\n\n", "\n\nThe user wrote:\n") if combine == outbox.unread else words
                actual, files = images.split(text, counted=True)
                self.assertIn(expected, actual)
                self.assertEqual(files, {1: self.a, 2: self.b})
                blocks = images.blocks(text, lambda kind, data: {"type": kind})
                self.assertIn(expected, blocks[-1]["text"])
        os.remove(self.b)
        actual, files = images.split(outbox.again(rows))
        self.assertIn(f"[Image #1, not attached: {self.b}]", actual)
        self.assertEqual(files, {1: self.a})

    def test_a_temporary_read_error_does_not_replace_the_key_for_this_run(self):
        original = images.sealed(1, self.a)
        images._key.cache_clear()
        with patch.object(images, "file_lock", side_effect=PermissionError):
            temporary = images.sealed(2, self.b)
            self.assertEqual(images.pictures(temporary), [(2, self.b)])
        new = images.sealed(3, self.c)
        self.assertEqual(images.pictures(f"{original} {temporary} {new}"), [(1, self.a), (2, self.b), (3, self.c)])
        images._key.cache_clear()
        self.assertEqual(images.pictures(f"{original} {new}"), [(1, self.a), (3, self.c)])

    def test_a_transient_lock_error_while_sending_a_later_addition(self):
        text = f"{images.sealed(3, self.c)} use #3"
        images._key.cache_clear()
        key = Path(self.env["LOCALAPPDATA"]) / "nexus-terminal" / "pictures.key"
        with patch.object(images, "file_lock", side_effect=[PermissionError, images.file_lock(key, 2)]):
            self.assertEqual(images.split(text), ("[Image #3] use #3", {3: self.c}))
        self.assertEqual(images.split(text, counted=True), ("[Image #3, attached as [Image #1]] use #3", {1: self.c}))

    def test_a_client_that_counts_by_itself_gets_both_numbers_where_they_differ(self):
        a, b, c = self.a, self.b, self.c
        text = f"{images.sealed(1, a)} {images.sealed(2, b)} {images.sealed(3, c)} {images.sealed(2, b)} like #2"
        for gone, words, files in (
                (None, "[Image #1] [Image #2] [Image #3] [Image #2] like #2", {1: a, 2: b, 3: c}),
                (a, f"[Image #1, not attached: {a}] [Image #2, attached as [Image #1]] [Image #3, attached as [Image #2]] "
                    "[Image #2, attached as [Image #1]] like #2", {1: b, 2: c}),
                (b, f"[Image #1] [Image #2, not attached: {b}] [Image #3, attached as [Image #2]] [Image #2, not attached: {b}] "
                    "like #2", {1: a, 2: c}),
                (c, f"[Image #1] [Image #2] [Image #3: {c}] [Image #2] like #2", {1: a, 2: b})):
            with self.subTest(gone=gone and Path(gone).name):
                if gone:
                    os.rename(gone, f"{gone}.away")
                self.assertEqual(images.split(text, counted=True), (words, files))
                if gone:
                    os.rename(f"{gone}.away", gone)

    def test_a_missing_file_takes_no_label_from_another(self):
        text = f"{images.sealed(1, self.a)} {images.sealed(2, self.b)} {images.sealed(3, self.c)} compare"
        os.remove(self.a)
        self.assertEqual(images.split(text), (f"[Image #1: {self.a}] [Image #2] [Image #3] compare", {2: self.b, 3: self.c}))
        # Codex counts what it gets by itself. The words name both numbers, since "#2" from the user means the second file.
        self.assertEqual(images.split(text, counted=True), (
            f"[Image #1, not attached: {self.a}] [Image #2, attached as [Image #1]] [Image #3, attached as [Image #2]] compare",
            {1: self.b, 2: self.c}))
        Path(self.b).write_text("no picture", encoding="utf-8")
        blocks = images.blocks(text, lambda kind, data: {"type": kind})
        self.assertEqual([block.get("text", block["type"]) for block in blocks], [
            f'<image name=[Image #3] path="{self.c}">', "image/png", "</image>",
            f"[Image #1: {self.a}] [Image #2: {self.b}] [Image #3] compare"])
        os.remove(self.c)
        for counted in (False, True):
            self.assertEqual(images.split(text, counted=counted), (images.named(text), {}))
