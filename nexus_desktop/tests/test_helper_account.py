"""A later part of one request stays with its Codex client only while that client names the same account."""
import os
from pathlib import Path
from unittest import mock

from nexus_desktop.engine import DesktopSession, edit_preferences
from nexus_terminal import team
from nexus_terminal.codex_rpc import Codex
from nexus_terminal.config import ConfigStore
from nexus_terminal.tests.test_nexus_terminal import Base


class HelperAccount(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, self.env))
        # The login file never changes here. Only the running client can name another account.
        self.enterContext(mock.patch("nexus_terminal.workers._codex_login", return_value=(1, 2, 3)))

        def configure(cfg):
            for entry in cfg["providers"].values():
                entry["enabled"] = True
            edit_preferences(cfg, history=True, instructions="Stand by the green fee table.")
            team.set_main(cfg, provider="claude")
            team.set_helper(cfg, "code", provider="codex", policy="always")

        ConfigStore(self.config).update(configure)

    def compare_accounts(self, *, receipts):
        """Three parts of one request. Without receipts each gets everything, also in the same conversation."""
        s = DesktopSession(ConfigStore(self.config), str(self.project), lambda *_: None)
        self.addCleanup(s.close)
        tasks = [{"role": "code", "files": [name], "task": f"Check the fee in {name}."} for name in ("one.py", "two.py", "three.py")]
        for account in ("first", "second"):
            with self.subTest(account=account):
                s.reset()
                s.access.select("auto", str(self.project))
                # The live client names this account from its second prompt on, so the third part is the first to hear it.
                self.state(claude={"handoffs": tasks}, codex={"user": "first", "then": {"user": account}})
                before = len(self.turns("codex"))
                with mock.patch.object(Codex, "identify", autospec=True, side_effect=Codex.identify) as asked:
                    self.assertEqual(s.execute_gui(s.prepare("Compare all three.", {}), {}, approved_mode="auto"), 0)
                first, second, third = self.turns("codex")[before:]
                same = account == "first"
                for row, kept in ((second, True), (third, same)):
                    for name in ("pid", "sid"):
                        self.assertEqual(row[name] == first[name], kept, name)
                    short = kept and receipts
                    self.assertEqual("Same chat." in row["prompt"], short)
                    for text in ("Stand by the green", "Implement your part"):
                        self.assertEqual(text in row["prompt"], not short)
                self.assertEqual(asked.call_count, 3 if same else 4)  # once per part, and once for a new client

    def test_another_account_between_parts_of_one_request_replaces_the_client_and_repeats_everything(self):
        self.compare_accounts(receipts=True)

    def test_another_account_also_replaces_the_client_in_a_folder_with_a_secret_file(self):
        # A regular .env can now be compared by version on NTFS. A key still prevents comparison.
        Path(self.project, "test.pem").write_text("EXAMPLE=1\n", encoding="utf-8")
        self.compare_accounts(receipts=False)

    def test_another_account_replaces_the_client_even_with_a_stable_environment_file(self):
        from nexus_terminal import changes
        Path(self.project, ".env").write_text("EXAMPLE=1\n", encoding="utf-8")
        self.compare_accounts(receipts=bool(changes.capture(self.project, guarded=True)))

    def test_another_account_also_replaces_the_client_while_reuse_is_off(self):
        ConfigStore(self.config).update(lambda cfg: cfg.update(reuse_helpers=False))
        self.compare_accounts(receipts=False)
