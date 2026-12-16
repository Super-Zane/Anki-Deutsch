"""Offline macOS audio for the Qt study window."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from aqt.qt import QObject, QProcess, QTimer


_AUDIO_EXTENSIONS = {
    ".aac", ".aif", ".aifc", ".aiff", ".caf", ".flac", ".m4a",
    ".mp3", ".oga", ".ogg", ".opus", ".wav",
}
_AUDIO_SIZE_LIMIT = 64 * 1024 * 1024
_PACKETS = re.compile(rb"^audio packets:\s*([1-9][0-9]*)\s*$", re.MULTILINE)
_SPEECH_MARKUP = re.compile(r"[\[\]\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_UNAVAILABLE = "无法播放有效的德语音频。"


def _text(value):
    if not isinstance(value, str) or len(value) > 1400:
        return ""
    cleaned = " ".join(_SPEECH_MARKUP.sub(" ", value).split())
    return cleaned if any(char.isalnum() for char in cleaned) else ""


def _speech_text(unit, example):
    if example:
        return _text(unit.get("example"))
    fields = unit.get("fields")
    lemmas = fields.get("lemma", []) if isinstance(fields, dict) else []
    lemma = _text(lemmas[0]) if isinstance(lemmas, (tuple, list)) and lemmas else ""
    word = _text(unit.get("word"))
    return (lemma or word) if unit.get("task") == "listen" else (word or lemma)


def _media_file(media, name):
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 255
        or any(char in name for char in "/\\:\0")
        or Path(name).suffix.lower() not in _AUDIO_EXTENSIONS
    ):
        return None
    try:
        path = (media / name).resolve(strict=True)
        if path.parent == media and path.is_file() and 0 < path.stat().st_size <= _AUDIO_SIZE_LIMIT:
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    return None


@dataclass
class _Playback:
    callback: Callable[[bool, str], None]
    speech: str
    slow: bool
    media_file: Path | None
    process: QProcess | None = None
    temporary: TemporaryDirectory | None = None


class Audio(QObject):
    """Call play and stop on the owning Qt thread."""

    def __init__(self, parent: QObject, media: Path):
        super().__init__(parent)
        self._media = Path(media).resolve()
        self._current = None
        self._begin_timer = QTimer(self)
        self._begin_timer.setSingleShot(True)
        self._begin_timer.timeout.connect(self._begin)

    def play(self, unit: dict, callback: Callable[[bool, str], None], *, slow=False, example=False) -> None:
        self.stop()
        unit = unit if isinstance(unit, dict) else {}
        local = None if example else _media_file(self._media, unit.get("audio"))
        self._current = _Playback(callback, _speech_text(unit, example), slow, local)
        self._begin_timer.start(0)

    def stop(self) -> None:
        self._begin_timer.stop()
        playback = self._current
        self._current = None
        if playback is not None:
            if playback.process is not None:
                self._retire_process(playback.process)
                playback.process = None
            self._remove_temp(playback)

    def _begin(self):
        playback = self._current
        if playback is None:
            return
        if playback.media_file is None:
            self._speak(playback)
        else:
            self._probe(playback, playback.media_file, fallback=True)

    def _speak(self, playback):
        if not playback.speech:
            self._complete(playback, False)
            return
        try:
            playback.temporary = TemporaryDirectory(prefix="deutsch-studio-audio-")
        except OSError:
            self._complete(playback, False)
            return
        path = Path(playback.temporary.name) / "speech.aiff"
        rate = "115" if playback.slow else "155"
        arguments = ["-v", "Anna (Premium)", "-r", rate, "-f", "-", "-o", str(path)]
        self._run_process(
            playback, "/usr/bin/say", arguments,
            lambda ok, output: self._probe(playback, path, fallback=False) if ok else self._complete(playback, False),
            timeout=30_000, incoming=(playback.speech + "\n").encode("utf-8"),
        )

    def _probe(self, playback, path, *, fallback):
        def checked(ok, output):
            if ok and _PACKETS.search(output):
                self._play_file(playback, path, fallback=fallback)
            elif fallback:
                self._speak(playback)
            else:
                self._complete(playback, False)

        self._run_process(playback, "/usr/bin/afinfo", [str(path)], checked, timeout=8_000, capture=True)

    def _play_file(self, playback, path, *, fallback):
        arguments = ["-r", "0.75"] if playback.slow and fallback else []
        arguments.append(str(path))

        def played(ok, output):
            if not ok and fallback:
                self._speak(playback)
            else:
                self._complete(playback, ok)

        self._run_process(playback, "/usr/bin/afplay", arguments, played, timeout=120_000)

    def _run_process(self, playback, program, arguments, complete, *, timeout, incoming=None, capture=False):
        if self._current is not playback:
            return
        process = QProcess(self)
        playback.process = process
        process.setStandardErrorFile(QProcess.nullDevice())
        if not capture:
            process.setStandardOutputFile(QProcess.nullDevice())

        def finished(ok):
            if self._current is not playback or playback.process is not process:
                return
            output = bytes(process.readAllStandardOutput()) if ok and capture else b""
            playback.process = None
            self._retire_process(process)
            complete(ok, output)

        process.finished.connect(lambda code, status: finished(
            code == 0 and status == QProcess.ExitStatus.NormalExit
        ))
        process.errorOccurred.connect(lambda error: finished(False))

        if incoming is not None:
            def send_text():
                if process.write(incoming) != len(incoming):
                    finished(False)
                else:
                    process.closeWriteChannel()

            process.started.connect(send_text)

        timer = QTimer(process)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: finished(False))
        timer.start(timeout)
        process.start(program, arguments)

    @staticmethod
    def _retire_process(process):
        if process.state() == QProcess.ProcessState.NotRunning:
            process.deleteLater()
        else:
            process.finished.connect(process.deleteLater)
            process.kill()

    @staticmethod
    def _remove_temp(playback):
        if playback.temporary is not None:
            try:
                playback.temporary.cleanup()
            except OSError:
                pass
            playback.temporary = None

    def _complete(self, playback, ok):
        if self._current is not playback:
            return
        self._current = None
        self._remove_temp(playback)
        playback.callback(ok, "" if ok else _UNAVAILABLE)
