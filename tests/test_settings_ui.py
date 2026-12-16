from copy import deepcopy
import os
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLineEdit

from deutsch_studio import provider, vault
from deutsch_studio.engine import DEFAULT
from deutsch_studio.notion import API_ROOT
from deutsch_studio.settings_ui import SettingsDialog, SettingsValidation
from deutsch_studio.state import State


PROFILE = "isolated-test-profile"
OLD_AI = "https://one.example/v1"
NEW_AI = "https://two.example/v1"


class FakeVault:
    def __init__(self):
        self.values = {}
        self.operations = []

    def read(self, account):
        self.operations.append(("read", account))
        return self.values.get(account, "")

    def save(self, account, value):
        self.operations.append(("save", account))
        self.values[account] = value

    def remove(self, account):
        self.operations.append(("remove", account))
        self.values.pop(account, None)


class SettingsDialogTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = State(folder.name)
        self.vault = FakeVault()
        for name in ("read", "save", "remove"):
            patched = patch.object(vault, name, getattr(self.vault, name))
            patched.start()
            self.addCleanup(patched.stop)

    def dialog(self, current=None, *, deadline=None):
        if current is not None:
            self.db.set("settings", current)
        ui = SettingsDialog(None, self.db, PROFILE, deadline or {})
        self.addCleanup(ui.close)
        return ui

    def test_default_validation_is_pure_and_keeps_password_fields_blank(self):
        ui = self.dialog()
        config = ui.validate_settings()
        self.assertEqual(config["checks"], DEFAULT["checks"])
        self.assertEqual(config["weights"], DEFAULT["weights"])
        self.assertEqual(config["ai"], provider.DEFAULTS)
        self.assertEqual(ui.tabs.count(), 4)
        for widget in (ui.notion_token, ui.ai_key):
            self.assertEqual(widget.echoMode(), QLineEdit.EchoMode.Password)
            self.assertEqual(widget.text(), "")
        self.assertEqual(self.vault.operations, [])
        self.assertIsNone(self.db.get("settings"))

    def test_exec_writes_accepted_changes_into_state_and_merges_nested_defaults(self):
        ui = self.dialog({
            "weights": {"due": 55},
            "disabled": True,
            "variants": {"lernen": ["lerne"]},
            "ai": {"daily_limit": 7, "paid_authorized": True},
        })
        ui.count.setValue(42)
        ui.feedback_ms.setValue(1.375)
        ui.checks.setText("2， 6、12")
        button = ui.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save)
        QTimer.singleShot(0, button.click)
        self.assertEqual(ui.exec(), QDialog.DialogCode.Accepted)
        config = self.db.get("settings")
        self.assertEqual(config["count"], 42)
        self.assertEqual(config["feedback_ms"], 1375)
        self.assertEqual(config["checks"], [2, 6, 12])
        self.assertEqual(config["weights"]["due"], 55)
        self.assertEqual(config["weights"]["weak"], DEFAULT["weights"]["weak"])
        self.assertTrue(config["disabled"])
        self.assertEqual(config["variants"], {"lernen": ["lerne"]})
        self.assertEqual(config["ai"]["daily_limit"], 7)
        self.assertEqual(config["ai"]["monthly_limit"], provider.DEFAULTS["monthly_limit"])
        self.assertFalse(config["ai"]["paid_authorized"])
        self.assertEqual(self.vault.operations, [])

    def test_cancel_discards_drafted_credentials_and_settings(self):
        ui = self.dialog({"count": 20})
        ui.count.setValue(62)
        ui.notion_token.setText("test-notion-draft")
        ui.ai_key.setText("test-ai-draft")
        ui.notion_remove.setChecked(True)
        ui.reject()
        self.assertEqual(ui.result(), QDialog.DialogCode.Rejected)
        self.assertEqual(self.db.get("settings"), {"count": 20})
        self.assertEqual(self.vault.operations, [])
        self.assertEqual(ui.ai_key.text(), "")
        self.assertEqual(ui.notion_token.text(), "")

    def test_invalid_zone_intervals_and_endpoint_block_save(self):
        ui = self.dialog({"count": 31, "ai": {"provider": "compatible", "base_url": OLD_AI}})
        ui.zone.setEditText("../invalid")
        with self.assertRaisesRegex(SettingsValidation, "时区"):
            ui.validate_settings()
        ui.zone.setEditText("Asia/Shanghai")
        ui.checks.setText("3、7、3")
        self.assertFalse(ui.save_settings())
        self.assertIn("排列", ui.status.text())
        self.assertIs(ui.tabs.currentWidget(), ui._training)
        ui.checks.setText("1、3、7")
        ui.ai_url.setText("http://bad.example/v1")
        self.assertFalse(ui.save_settings())
        self.assertIn("HTTPS", ui.status.text())
        self.assertIs(ui.tabs.currentWidget(), ui._ai_tab)
        self.assertEqual(self.db.get("settings")["count"], 31)
        self.assertEqual(self.vault.operations, [])

    def test_connected_deckline_keeps_local_fallback(self):
        ui = self.dialog({"exam": "2027-02-08"}, deadline={"connected": True, "exam": "2027-03-27"})
        self.assertTrue(ui.exam.isHidden())
        self.assertEqual(ui.validate_settings()["exam"], "2027-02-08")
        fallback = self.dialog({"exam": "2027-02-08"})
        fallback.exam.setDate(fallback.exam.date().addDays(1))
        self.assertEqual(fallback.validate_settings()["exam"], "2027-02-09")

    def test_active_notion_uses_saved_key_and_import_requires_pull(self):
        account = vault.account(PROFILE, API_ROOT)
        self.vault.values[account] = "test-saved-notion"
        ui = self.dialog()
        ui.sync.setChecked(True)
        ui.auto_import.setChecked(True)
        ui.push.setChecked(True)
        self.assertTrue(ui.save_settings())
        config = self.db.get("settings")
        self.assertTrue(config["sync"] and config["auto_import"] and config["push"])
        self.assertEqual(self.vault.operations, [("read", account)])
        ui.sync.setChecked(False)
        self.assertFalse(ui.auto_import.isEnabled())
        self.assertTrue(ui.save_settings())
        config = self.db.get("settings")
        self.assertFalse(config["sync"] or config["auto_import"])
        self.assertTrue(config["push"])

    def test_altered_ai_endpoint_requires_local_reentry_and_confirmation(self):
        old = vault.account(PROFILE, OLD_AI)
        new = vault.account(PROFILE, NEW_AI)
        self.vault.values.update({old: "test-saved-old", new: "test-saved-destination"})
        ui = self.dialog({"ai": {
            "provider": "compatible", "base_url": OLD_AI, "model": "openai/gpt-oss-20b",
            "enabled": True, "free_confirmed": True,
        }})
        self.assertTrue(ui.ai_free.isChecked())
        ui.ai_key.setText("test-drafted-old")
        ui.ai_free.setChecked(True)
        ui.ai_url.setText(NEW_AI + "/")
        self.assertEqual(ui.ai_key.text(), "")
        self.assertFalse(ui.ai_free.isChecked())
        self.assertFalse(ui.save_settings())
        self.assertIn("免费额度", ui.status.text())
        ui.ai_free.setChecked(True)
        self.assertFalse(ui.save_settings())
        self.assertIn("更换 AI 地址", ui.status.text())
        self.assertEqual(self.vault.operations, [])
        ui.ai_key.setText("test-entered-destination")
        self.assertFalse(ui.ai_free.isChecked())
        ui.ai_free.setChecked(True)
        self.assertTrue(ui.save_settings())
        self.assertEqual(self.vault.values[old], "test-saved-old")
        self.assertEqual(self.vault.values[new], "test-entered-destination")
        self.assertEqual(self.vault.operations, [("read", new), ("save", new)])
        self.assertEqual(ui.ai_key.text(), "")
        config = self.db.get("settings")
        self.assertEqual(config["ai"]["base_url"], NEW_AI)
        self.assertNotIn("test-entered-destination", repr(config))

    def test_changing_model_resets_free_confirmation(self):
        ui = self.dialog({"ai": {"enabled": True, "free_confirmed": True}})
        ui.ai_model.setText("different-model")
        self.assertFalse(ui.ai_free.isChecked())
        self.assertFalse(ui.save_settings())
        self.assertEqual(self.vault.operations, [])

    def test_explicit_removal_only_deletes_selected_credentials(self):
        notion = vault.account(PROFILE, API_ROOT)
        ai = vault.account(PROFILE, provider.DEFAULTS["base_url"])
        self.vault.values.update({notion: "test-saved-notion", ai: "test-saved-ai"})
        ui = self.dialog({"sync": True, "auto_import": True, "push": True})
        ui.notion_remove.setChecked(True)
        self.assertEqual(self.vault.operations, [])
        self.assertTrue(ui.save_settings())
        self.assertEqual(self.vault.operations, [("read", notion), ("remove", notion)])
        self.assertNotIn(notion, self.vault.values)
        self.assertIn(ai, self.vault.values)
        config = self.db.get("settings")
        self.assertFalse(config["sync"] or config["auto_import"] or config["push"])

    def test_missing_key_blocks_and_database_failure_restores_old_value(self):
        account = vault.account(PROFILE, API_ROOT)
        ui = self.dialog({"count": 20})
        ui.sync.setChecked(True)
        self.assertFalse(ui.save_settings())
        self.assertIn("请输入", ui.status.text())
        self.assertEqual(self.db.get("settings"), {"count": 20})
        self.vault.values[account] = "test-previous-value"
        ui.notion_token.setText("test-replacement-value")
        with patch.object(self.db, "set", side_effect=sqlite3.OperationalError("test storage detail")):
            self.assertFalse(ui.save_settings())
        self.assertEqual(self.vault.values[account], "test-previous-value")
        self.assertEqual(self.db.get("settings"), {"count": 20})
        self.assertEqual(ui.status.text(), "保存失败，请重试。")
