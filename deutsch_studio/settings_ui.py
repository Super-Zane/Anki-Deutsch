"""Native settings for the current Deutsch Studio profile."""

from copy import deepcopy
from datetime import date
import re
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from PyQt6.QtCore import QDate, QSignalBlocker, Qt
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QSpinBox, QTabWidget,
    QVBoxLayout, QWidget,
)

from . import provider, vault
from .engine import DEFAULT
from .notion import API_ROOT as NOTION_ENDPOINT


_WEIGHTS = {
    "weak": "薄弱字段", "check": "到期抽查", "due": "FSRS 到期",
    "new": "新卡目标", "exam": "考试临近", "source": "Notion 新知识",
    "cross": "跨日巩固", "priority": "手动优先级",
    "recent": "刚练过", "cost": "题目负担", "stable": "稳定字段",
}
_TOKEN = re.compile(r"[!-~]{1,4096}")
_STORAGE_ERRORS = (OSError, ValueError, sqlite3.Error)


class SettingsValidation(ValueError):
    """A fixed, display-safe validation message and the field that needs attention."""

    def __init__(self, message, field):
        super().__init__(message)
        self.field = field


def _number(value, default):
    return value if type(value) in (int, float) and float("-inf") < value < float("inf") else default


def _date(value):
    try:
        parsed = date.fromisoformat(value)
        return QDate(parsed.year, parsed.month, parsed.day)
    except (ValueError, TypeError):
        return QDate.fromString(DEFAULT["exam"], "yyyy-MM-dd")


def _note(text):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _check(text, value=False):
    field = QCheckBox(text)
    field.setChecked(value is True)
    return field


def _combo(items, value):
    field = QComboBox()
    for label, key in items:
        field.addItem(label, key)
    field.setCurrentIndex(max(0, field.findData(value)))
    return field


def _integer(value, default, lower, upper, *, suffix="", automatic=""):
    field = QSpinBox()
    field.setRange(lower, upper)
    field.setSuffix(suffix)
    if automatic:
        field.setSpecialValueText(automatic)
    field.setValue(int(_number(value, default)))
    return field


def _decimal(value, default, lower, upper, *, digits=2, suffix=""):
    field = QDoubleSpinBox()
    field.setRange(lower, upper)
    field.setDecimals(digits)
    field.setSuffix(suffix)
    field.setSingleStep(1 if not suffix else 0.25)
    field.setValue(float(_number(value, default)))
    return field


def _form(title):
    group = QGroupBox(title)
    layout = QFormLayout(group)
    layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    return group, layout


def _paired_form(title):
    group = QGroupBox(title)
    columns = QHBoxLayout(group)
    first, second = QFormLayout(), QFormLayout()
    columns.addLayout(first, 1)
    columns.addLayout(second, 1)
    return group, first, second


def _secret(placeholder):
    field = QLineEdit()
    field.setEchoMode(QLineEdit.EchoMode.Password)
    field.setMaxLength(4096)
    field.setInputMethodHints(Qt.InputMethodHint.ImhHiddenText
                              | Qt.InputMethodHint.ImhSensitiveData
                              | Qt.InputMethodHint.ImhNoPredictiveText
                              | Qt.InputMethodHint.ImhNoAutoUppercase)
    field.setPlaceholderText(placeholder)
    return field


class SettingsDialog(QDialog):
    def __init__(self, parent, db, profile: str, deadline: dict):
        super().__init__(parent)
        self._db = db
        self._profile = profile
        self._deadline = deadline or {}
        stored = db.get("settings", {})
        stored = stored if isinstance(stored, dict) else {}
        # Keep only settings supported by the engine or provider. Credentials are resolved separately.
        self._initial = {
            key: deepcopy(stored.get(key, value)) for key, value in DEFAULT.items()
        }
        weights = stored.get("weights")
        self._initial["weights"] = {
            key: weights.get(key, value) if isinstance(weights, dict) else value
            for key, value in DEFAULT["weights"].items()
        }
        stored_ai = stored.get("ai")
        self._ai = {
            key: stored_ai.get(key, value) if isinstance(stored_ai, dict) else value
            for key, value in provider.DEFAULTS.items()
        }
        self._initial_ai_endpoint = self._endpoint(self._ai["base_url"])
        self._edited_ai_endpoint = self._initial_ai_endpoint
        self.setWindowTitle("Deutsch Studio 设置")
        self.setMinimumWidth(680)
        self.resize(760, 682)
        self.setObjectName("StudioSettings")
        # Stay readable with both the native macOS controls and Studio's larger input style.
        self.setStyleSheet("""
            QDialog#StudioSettings QGroupBox { margin-top: 12px; padding-top: 13px; }
            QDialog#StudioSettings QGroupBox::title { subcontrol-origin: margin; left: 10px; }
            QDialog#StudioSettings QDoubleSpinBox, QDialog#StudioSettings QSpinBox,
            QDialog#StudioSettings QComboBox, QDialog#StudioSettings QLineEdit {
                font-size: 14px; padding: 5px 8px; min-height: 18px;
            }
            QDialog#StudioSettings QLabel { font-size: 13px; }
        """)

        self.tabs = QTabWidget()
        self._training, layout = self._add_tab("冲刺与考试")
        self._build_training(layout)
        self._ranking, layout = self._add_tab("排序权重")
        self._build_ranking(layout)
        self._notion, layout = self._add_tab("Notion")
        self._build_notion(layout)
        self._ai_tab, layout = self._add_tab("AI")
        self._build_ai(layout)

        self.status = _note("")
        self.status.setAccessibleName("设置状态")
        self.status.hide()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存设置")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root = QVBoxLayout(self)
        root.addWidget(self.tabs, 1)
        root.addWidget(self.status)
        root.addWidget(buttons)

    def _add_tab(self, label):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(10)
        self.tabs.addTab(page, label)
        return page, layout

    def _build_training(self, layout):
        first = self._initial
        calendar, form = _form("学习日历")
        self.zone = QComboBox()
        self.zone.setEditable(True)
        self.zone.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.zone.addItems(sorted(available_timezones()))
        self.zone.setEditText(first["zone"] if isinstance(first["zone"], str) else DEFAULT["zone"])
        form.addRow("冲刺时区", self.zone)
        self.rollover = _integer(first["rollover"], DEFAULT["rollover"], 0, 23, suffix=" 时")
        form.addRow("学习日切换", self.rollover)
        self.exam = QDateEdit(_date(first["exam"]), self._training)
        self.exam.setCalendarPopup(True)
        self.exam.setDisplayFormat("yyyy-MM-dd")
        self.exam.setDateRange(QDate(2000, 1, 1), QDate(9999, 12, 31))
        if self._deadline.get("connected") is True:
            self.exam.hide()
            connected_exam = QDate.fromString(str(self._deadline.get("exam", "")), "yyyy-MM-dd")
            status = (f"{connected_exam.toString('yyyy-MM-dd')} · 在 Deckline 中修改"
                      if connected_exam.isValid() else "在 Deckline 中查看和修改")
            link_status=_note(status)
            link_status.setWordWrap(False)
            form.addRow("考试日期",link_status)
        else:
            form.addRow("备用考试日期", self.exam)

        practice, form = _form("每轮训练")
        self.count = _integer(first["count"], DEFAULT["count"], 1, 1000, suffix=" 题")
        self.minutes = _integer(first["minutes"], DEFAULT["minutes"], 0, 720,
                                suffix=" 分钟", automatic="不限时")
        self.slow_audio = _check("慢速播放德语语音", first["slow_audio"])
        form.addRow("题数上限", self.count)
        form.addRow("时长上限", self.minutes)
        form.addRow(self.slow_audio)
        upper = QHBoxLayout()
        upper.addWidget(calendar, 1)
        upper.addWidget(practice, 1)
        layout.addLayout(upper)

        review, form, thresholds = _paired_form("反馈与巩固")
        self.feedback_ms = _decimal(_number(first["feedback_ms"], DEFAULT["feedback_ms"]) / 1000,
                                    DEFAULT["feedback_ms"] / 1000, 0, 60, digits=3, suffix=" 秒")
        self.wrong_ms = _decimal(_number(first["wrong_ms"], DEFAULT["wrong_ms"]) / 1000,
                                 DEFAULT["wrong_ms"] / 1000, 0, 60, digits=3, suffix=" 秒")
        self.gap = _integer(first["gap"], DEFAULT["gap"], 0, 100, suffix=" 题")
        self.max_errors = _integer(first["max_errors"], DEFAULT["max_errors"], 1, 100, suffix=" 次")
        self.wins = _integer(first["wins"], DEFAULT["wins"], 1, 100, suffix=" 次")
        self.stable_days = _integer(first["stable_days"], DEFAULT["stable_days"], 1, 365, suffix=" 天")
        checks = first["checks"]
        checks = checks if isinstance(checks, list) else DEFAULT["checks"]
        self.checks = QLineEdit("、".join(str(item) for item in checks))
        self.checks.setPlaceholderText("3、7、14")
        self.auto_advance = _check("按下方时长自动翻到下一题", first.get("auto_advance",False))
        form.addRow("自动前进", self.auto_advance)
        form.addRow("答对停留", self.feedback_ms)
        form.addRow("答错停留", self.wrong_ms)
        form.addRow("错题重现间隔", self.gap)
        form.addRow("本轮错误次数上限", self.max_errors)
        thresholds.addRow("解除薄弱所需连对", self.wins)
        thresholds.addRow("稳定所需作答天数", self.stable_days)
        thresholds.addRow("抽查间隔（天）", self.checks)
        layout.addWidget(review)
        layout.addStretch()

    def _build_ranking(self, layout):
        layout.addWidget(_note("分值越大，对冲刺出题顺序的影响越大。"))
        promote, higher = _form("提高出题优先级")
        reduce, lower = _form("降低出题优先级")
        self.weights = {}
        for key, label in _WEIGHTS.items():
            field = _decimal(self._initial["weights"][key], DEFAULT["weights"][key], 0, 1000)
            self.weights[key] = field
            form = lower if key in {"recent", "cost", "stable"} else higher
            form.addRow(label, field)
        layout.addWidget(promote)
        layout.addWidget(reduce)
        layout.addStretch()

    def _build_notion(self, layout):
        first = self._initial
        group, form = _form("复习卡和学习档案")
        self.sync = _check("定期读取 Notion 复习卡", first["sync"])
        self.auto_import = _check("授权自动将已验证的卡片写入 Anki",
                                  first["sync"] is True and first["auto_import"] is True)
        self.push = _check("授权回传已核实的学习证据", first["push"])
        self.sync_minutes = _integer(first["sync_minutes"], DEFAULT["sync_minutes"], 1, 1440, suffix=" 分钟")
        form.addRow(self.sync)
        form.addRow("读取间隔", self.sync_minutes)
        form.addRow(self.auto_import)
        form.addRow(self.push)
        layout.addWidget(group)
        layout.addWidget(_note("建议先手动同步并预览。开启回传会处理积存的错题、独立复测、造句结果和每日耗时词摘要。原生 A2、B1 词卡和冲刺错题可含实际错答、参考答案及错误类型。没有对应复习卡的词汇只记入学习档案。"))
        self.sync.toggled.connect(self._toggle_pull)
        self._toggle_pull(self.sync.isChecked())

        credentials, form = _form("macOS 钥匙串")
        self.notion_token = _secret("留空保留已保存的令牌")
        self.notion_remove = _check("保存时移除 Notion 令牌")
        form.addRow("Notion 集成令牌", self.notion_token)
        form.addRow(self.notion_remove)
        layout.addWidget(credentials)
        self.notion_remove.toggled.connect(self._toggle_notion_remove)
        layout.addStretch()

    def _build_ai(self, layout):
        initial = self._ai
        group, form = _form("AI 批改与出题")
        self.ai_enabled = _check("启用 AI", initial["enabled"] is True and initial["free_confirmed"] is True)
        self.ai_provider = _combo((("OpenAI", "openai"), ("OpenAI 兼容 API", "compatible")),
                                  initial["provider"])
        openai = self.ai_provider.currentData() == "openai"
        self.ai_url = QLineEdit(provider.DEFAULTS["base_url"] if openai else self._initial_ai_endpoint)
        self._edited_ai_endpoint = self._endpoint(self.ai_url.text())
        self.ai_url.setMaxLength(2048)
        self.ai_url.setPlaceholderText("https://…/v1")
        self.ai_url.setReadOnly(self.ai_provider.currentData() == "openai")
        self.ai_model = QLineEdit(initial["model"] if isinstance(initial["model"], str) else "")
        self.ai_model.setMaxLength(128)
        self.ai_key = _secret("留空保留此端点已保存的密钥")
        self.ai_remove = _check("保存时移除此端点的 API 密钥")
        self.ai_free = _check("我已确认此端点、模型和账户使用免费额度",
                              initial["free_confirmed"] is True
                              and self._edited_ai_endpoint == self._initial_ai_endpoint)
        form.addRow(self.ai_enabled)
        form.addRow("服务接口", self.ai_provider)
        form.addRow("API 基础地址", self.ai_url)
        form.addRow("模型 ID", self.ai_model)
        form.addRow("API 密钥", self.ai_key)
        form.addRow(self.ai_remove)
        form.addRow(self.ai_free)
        self.task_routes=_check("复用 B1 已确认免费密钥 · Groq 批改 / Gemini 出题 / 智谱复盘",self._initial["task_routes"])
        self.task_routes.setToolTip("仅限相同 Groq 账户。缺少授权时使用主接口，网络失败不转发。共用下方调用上限。")
        form.addRow(self.task_routes)
        layout.addWidget(group)

        limits, form, advanced = _paired_form("调用上限与兼容选项")
        self.ai_daily = _integer(initial["daily_limit"], provider.DEFAULTS["daily_limit"], 0, 10000, suffix=" 次")
        self.ai_monthly = _integer(initial["monthly_limit"], provider.DEFAULTS["monthly_limit"], 0, 300000, suffix=" 次")
        self.ai_timeout = _decimal(initial["timeout_seconds"], provider.DEFAULTS["timeout_seconds"], 1, 60,
                                    suffix=" 秒")
        self.ai_retries = _integer(initial["retries"], provider.DEFAULTS["retries"], 0, 3, suffix=" 次")
        self.ai_concurrency = _integer(initial["max_concurrency"], provider.DEFAULTS["max_concurrency"], 1, 4, suffix=" 路")
        self.ai_cache = _check("重用本地缓存的结果", initial["cache_enabled"])
        self.ai_format = _combo((("JSON 对象", "json_object"), ("JSON Schema", "json_schema")),
                                initial["compatible_format"])
        self.ai_tokens = _combo((("max_completion_tokens", "max_completion_tokens"), ("max_tokens", "max_tokens")),
                                initial["compatible_token_parameter"])
        form.addRow("每日上限", self.ai_daily)
        form.addRow("每月上限", self.ai_monthly)
        form.addRow("请求超时", self.ai_timeout)
        form.addRow("重试上限", self.ai_retries)
        advanced.addRow("并发上限", self.ai_concurrency)
        advanced.addRow("兼容响应格式", self.ai_format)
        advanced.addRow("兼容输出上限参数", self.ai_tokens)
        advanced.addRow(self.ai_cache)
        layout.addWidget(limits)
        layout.addStretch()

        self.ai_provider.currentIndexChanged.connect(self._change_ai_provider)
        self.ai_url.textChanged.connect(self._change_ai_endpoint)
        self.ai_model.textChanged.connect(self._clear_free_confirmation)
        self.ai_key.textChanged.connect(self._clear_free_confirmation)
        self.ai_remove.toggled.connect(self._toggle_ai_remove)
        self._set_compatible_options(self.ai_provider.currentData() == "compatible")

    @staticmethod
    def _endpoint(value):
        return value.strip().rstrip("/") if isinstance(value, str) else ""

    def _toggle_pull(self, enabled):
        if not enabled:
            self.auto_import.setChecked(False)
        self.auto_import.setEnabled(enabled)
        self.sync_minutes.setEnabled(enabled)

    def _toggle_notion_remove(self, removing):
        if removing:
            self.notion_token.clear()
            self.sync.setChecked(False)
            self.push.setChecked(False)
        self.notion_token.setEnabled(not removing)
        self.sync.setEnabled(not removing)
        self.push.setEnabled(not removing)

    def _toggle_ai_remove(self, removing):
        if removing:
            self.ai_key.clear()
            self.ai_enabled.setChecked(False)
            self.ai_free.setChecked(False)
        self.ai_key.setEnabled(not removing)
        self.ai_enabled.setEnabled(not removing)
        self.ai_free.setEnabled(not removing)

    def _clear_free_confirmation(self):
        self.ai_free.setChecked(False)

    def _set_compatible_options(self, enabled):
        self.ai_format.setEnabled(enabled)
        self.ai_tokens.setEnabled(enabled)

    def _change_ai_provider(self):
        compatible = self.ai_provider.currentData() == "compatible"
        self.ai_url.setReadOnly(not compatible)
        self.ai_url.setText("" if compatible else provider.DEFAULTS["base_url"])
        if not compatible:
            self.ai_model.setText(provider.DEFAULTS["model"])
        self._clear_free_confirmation()
        self._set_compatible_options(compatible)

    def _change_ai_endpoint(self, value):
        endpoint = self._endpoint(value)
        if endpoint != self._edited_ai_endpoint:
            self._edited_ai_endpoint = endpoint
            self._clear_free_confirmation()
            self.ai_key.clear()
            self.ai_remove.setChecked(False)

    def validate_settings(self) -> dict:
        """Build the candidate settings without reading the Keychain or writing storage."""
        zone = self.zone.currentText().strip()
        try:
            ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError):
            raise SettingsValidation("请选择有效的时区，例如 Asia/Shanghai。", self.zone) from None

        values = re.split(r"[,，、\s]+", self.checks.text().strip())
        if not 1 <= len(values) <= 12 or any(not re.fullmatch(r"[0-9]{1,3}", value) for value in values):
            raise SettingsValidation("抽查间隔请输入 1 至 12 个天数，例如 3、7、14。", self.checks)
        checks = [int(value) for value in values]
        if checks[0] < 1 or checks != sorted(set(checks)):
            raise SettingsValidation("抽查间隔应从小到大排列，且每个间隔至少 1 天。", self.checks)

        ai = {
            **self._ai,
            "enabled": self.ai_enabled.isChecked(),
            "provider": self.ai_provider.currentData(),
            "base_url": self._endpoint(self.ai_url.text()),
            "model": self.ai_model.text().strip(),
            "free_confirmed": self.ai_free.isChecked(),
            "paid_authorized": False,
            "timeout_seconds": self.ai_timeout.value(),
            "retries": self.ai_retries.value(),
            "max_concurrency": self.ai_concurrency.value(),
            "daily_limit": self.ai_daily.value(),
            "monthly_limit": self.ai_monthly.value(),
            "cache_enabled": self.ai_cache.isChecked(),
            "compatible_format": self.ai_format.currentData(),
            "compatible_token_parameter": self.ai_tokens.currentData(),
        }
        try:
            ai = provider._configuration(ai)
        except (ValueError, OverflowError):
            raise SettingsValidation("请检查 AI 的 HTTPS 地址、模型 ID 和调用上限。", self.ai_url) from None
        if ai["base_url"].casefold() == NOTION_ENDPOINT.casefold():
            raise SettingsValidation("请填写独立的 AI 服务地址。", self.ai_url)
        if ai["enabled"] and not ai["free_confirmed"]:
            raise SettingsValidation("启用 AI 前，请确认当前服务、模型和账户的免费额度。", self.ai_free)

        return {
            **deepcopy(self._initial), "zone": zone, "rollover": self.rollover.value(),
            "exam": (self._initial["exam"] if self._deadline.get("connected") is True
                     else self.exam.date().toString("yyyy-MM-dd")),
            "count": self.count.value(), "minutes": self.minutes.value(),
            "slow_audio": self.slow_audio.isChecked(), "gap": self.gap.value(),
            "max_errors": self.max_errors.value(), "wins": self.wins.value(),
            "stable_days": self.stable_days.value(), "checks": checks,
            "auto_advance": self.auto_advance.isChecked(),
            "feedback_ms": round(self.feedback_ms.value() * 1000),
            "wrong_ms": round(self.wrong_ms.value() * 1000),
            "weights": {key: field.value() for key, field in self.weights.items()},
            "sync": self.sync.isChecked(),
            "auto_import": self.sync.isChecked() and self.auto_import.isChecked(),
            "push": self.push.isChecked(), "sync_minutes": self.sync_minutes.value(),
            "task_routes": self.task_routes.isChecked(),
            "ai": ai,
        }

    def _credential_changes(self, settings):
        ai = settings["ai"]
        requests = (
            (ai["base_url"], self.ai_key, self.ai_remove.isChecked(), ai["enabled"],
             ai["base_url"] != self._initial_ai_endpoint),
            (NOTION_ENDPOINT, self.notion_token, self.notion_remove.isChecked(),
             settings["sync"] or settings["push"], False),
        )
        changes = []
        for endpoint, field, remove, required, changed_endpoint in requests:
            key = field.text().strip()
            if key and not _TOKEN.fullmatch(key):
                raise SettingsValidation("凭证应为 API 提供的单行密钥或令牌。", field)
            if required and not key and changed_endpoint:
                raise SettingsValidation("更换 AI 地址后，请输入该地址的密钥。", field)
            if remove or key or required:
                label = vault.account(self._profile, endpoint)
                previous = vault.read(label)
                if required and (remove or not (key or _TOKEN.fullmatch(previous))):
                    raise SettingsValidation("启用此服务前，请输入其密钥或令牌。", field)
                replacement = "" if remove else key
                if (remove or key) and previous != replacement:
                    changes.append((label, previous, replacement))
        return changes

    def _show_validation(self, error):
        self.status.setText(str(error))
        self.status.show()
        page = error.field
        while page is not None:
            index = self.tabs.indexOf(page)
            if index >= 0:
                self.tabs.setCurrentIndex(index)
                break
            page = page.parentWidget()
        error.field.setFocus(Qt.FocusReason.OtherFocusReason)

    def save_settings(self) -> bool:
        """Persist a valid settings submission and any explicitly requested credential change."""
        try:
            settings = self.validate_settings()
            changes = self._credential_changes(settings)
        except SettingsValidation as error:
            self._show_validation(error)
            return False
        except _STORAGE_ERRORS:
            self.status.setText("macOS 钥匙串暂不可用，请检查访问权限后重试。")
            self.status.show()
            return False

        applied = []
        try:
            for label, previous, replacement in changes:
                applied.append((label, previous))
                if replacement:
                    vault.save(label, replacement)
                else:
                    vault.remove(label)
            self._db.set("settings", settings)
        except _STORAGE_ERRORS:
            restored = True
            for label, previous in reversed(applied):
                try:
                    if previous:
                        vault.save(label, previous)
                    else:
                        vault.remove(label)
                except _STORAGE_ERRORS:
                    restored = False
            self.status.setText("保存失败，请重试。" if restored
                                else "保存失败。请重新打开设置并核对钥匙串中的凭证状态。")
            self.status.show()
            return False
        self.status.hide()
        self._initial_ai_endpoint = settings["ai"]["base_url"]
        with QSignalBlocker(self.ai_key):
            self.ai_key.clear()
        self.notion_token.clear()
        return True

    def accept(self):
        if self.save_settings():
            super().accept()

    def reject(self):
        self.ai_key.clear()
        self.notion_token.clear()
        super().reject()
