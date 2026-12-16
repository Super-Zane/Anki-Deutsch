from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    from aqt.qt import QApplication, QObject, QProcess, QThread, QTimer, pyqtSignal
except ModuleNotFoundError as error:
    if error.name in {"aqt", "PyQt6"}:
        raise unittest.SkipTest("Use scripts/run to load Anki's Qt runtime.") from None
    raise

from deutsch_studio.audio import Audio


class FakeProcess(QObject):
    started = pyqtSignal()
    finished = pyqtSignal(int, QProcess.ExitStatus)
    errorOccurred = pyqtSignal(QProcess.ProcessError)
    ProcessState = QProcess.ProcessState
    ExitStatus = QProcess.ExitStatus
    ProcessError = QProcess.ProcessError
    nullDevice = staticmethod(lambda: "/dev/null")
    created = []

    def __init__(self, parent):
        super().__init__(parent)
        self.args = []
        self.program = None
        self.incoming = b""
        self.output = b""
        self.killed = False
        self.stdin_closed = False
        self._state = self.ProcessState.NotRunning
        self.created.append(self)

    def start(self, program, args):
        self.program, self.args = program, args
        self._state = self.ProcessState.Running
        self.started.emit()

    def setStandardOutputFile(self, path):
        pass

    def setStandardErrorFile(self, path):
        pass

    def readAllStandardOutput(self):
        return self.output

    def closeWriteChannel(self):
        self.stdin_closed = True

    def write(self, value):
        self.incoming += value
        return len(value)

    def state(self):
        return self._state

    def end(self, code=0, output=b""):
        self._state = self.ProcessState.NotRunning
        self.output = output
        self.finished.emit(code, self.ExitStatus.NormalExit)

    def kill(self):
        self.killed = True
        self.end(-1)


class AudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.processes = FakeProcess.created = []
        patcher = patch("deutsch_studio.audio.QProcess", FakeProcess)
        patcher.start()
        self.addCleanup(patcher.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.parent = QObject()
        self.audio = Audio(self.parent, self.folder)
        self.addCleanup(self.audio.stop)
        self.results = []
        self.unit = {
            "audio": "voice example.ogg", "word": "die Straße",
            "fields": {"lemma": ["Straße", "Strasse"]}, "example": "Die Straße ist länger.",
        }

    def play(self, unit=None, **options):
        self.audio.play(self.unit if unit is None else unit, self.on_played, **options)
        self.app.processEvents()

    def on_played(self, ok, message):
        self.results.append((ok, message, QThread.currentThread() == self.audio.thread()))

    def test_local_ogg_is_probed_and_slow_playback_waits_for_completion(self):
        path = self.folder / self.unit["audio"]
        path.write_bytes(b"mock local Ogg")
        self.play(slow=True)
        probe = self.processes[0]
        self.assertEqual((probe.program, probe.args), ("/usr/bin/afinfo", [str(path.resolve())]))
        probe.end(output=b"audio bytes: 1098\naudio packets: 42\n")
        player = self.processes[1]
        self.assertEqual((player.program, player.args), ("/usr/bin/afplay", ["-r", "0.75", str(path.resolve())]))
        self.assertEqual(self.results, [])
        player.end()
        self.assertEqual(self.results, [(True, "", True)])

    def test_missing_local_media_uses_native_word_voice_and_cleans_file(self):
        self.play()
        synthesis = self.processes[0]
        self.assertEqual(synthesis.program, "/usr/bin/say")
        self.assertEqual(synthesis.args[:6], ["-v", "Anna (Premium)", "-r", "155", "-f", "-"])
        self.assertEqual(synthesis.incoming.decode(), "die Straße\n")
        self.assertTrue(synthesis.stdin_closed)
        output_file = Path(synthesis.args[-1])
        self.assertTrue(output_file.parent.is_dir())
        synthesis.end()
        self.processes[1].end(output=b"audio packets: 100\n")
        self.assertEqual(self.processes[2].args, [str(output_file)])
        self.assertEqual(self.results, [])
        self.processes[2].end()
        self.assertEqual(self.results, [(True, "", True)])
        self.assertFalse(output_file.parent.exists())

    def test_example_uses_text_only_and_removes_say_markup(self):
        (self.folder / self.unit["audio"]).write_bytes(b"mock word clip")
        self.play(dict(self.unit, example="-o [[rate 50]] Die Straße ist länger."), slow=True, example=True)
        synthesis = self.processes[0]
        self.assertEqual(synthesis.program, "/usr/bin/say")
        self.assertIn("115", synthesis.args)
        self.assertNotIn("Straße", " ".join(synthesis.args))
        self.assertEqual(synthesis.incoming.decode(), "-o rate 50 Die Straße ist länger.\n")
        synthesis.end()
        self.processes[1].end(output=b"audio packets: 5\n")
        self.assertNotIn("-r", self.processes[2].args)
        self.processes[2].end()
        self.assertTrue(self.results[0][0])

    def test_zero_packet_speech_never_counts_as_audio(self):
        local = self.folder / self.unit["audio"]
        local.write_bytes(b"not an audio file")
        self.play(dict(self.unit, task="listen"))
        self.processes[0].end(output=b"audio packets: 0\n")
        synthesis = self.processes[1]
        self.assertEqual(synthesis.incoming.decode(), "Straße\n")
        synthesis.end()
        self.processes[2].end(output=b"estimated duration: 0.000000 sec\naudio packets: 0\n")
        self.assertEqual([item.program for item in self.processes], ["/usr/bin/afinfo", "/usr/bin/say", "/usr/bin/afinfo"])
        self.assertEqual(len(self.results), 1)
        self.assertFalse(self.results[0][0])
        self.assertTrue(self.results[0][2])

    def test_path_traversal_and_escaping_symlink_are_ignored(self):
        with tempfile.TemporaryDirectory() as external:
            outside = Path(external) / "external.wav"
            outside.write_bytes(b"mock external audio")
            (self.folder / "escape.wav").symlink_to(outside)
            for filename in ("escape.wav", "../outside.wav", str(outside), "https://example.com/sound.mp3"):
                with self.subTest(filename=filename):
                    self.play(dict(self.unit, audio=filename))
                    self.assertEqual(self.processes[-1].program, "/usr/bin/say")
                    self.audio.stop()
        self.assertEqual(self.results, [])

    def test_local_playback_failure_falls_back_without_marking_success(self):
        (self.folder / self.unit["audio"]).write_bytes(b"mock local Ogg")
        self.play()
        self.processes[0].end(output=b"audio packets: 42\n")
        self.processes[1].end(code=1)
        self.assertEqual(self.results, [])
        self.assertEqual(self.processes[2].program, "/usr/bin/say")
        self.processes[2].errorOccurred.emit(QProcess.ProcessError.FailedToStart)
        self.assertEqual(len(self.results), 1)
        self.assertFalse(self.results[0][0])

    def test_replacement_stop_and_stale_signals_do_not_callback(self):
        self.play()
        old = self.processes[0]
        old_path = Path(old.args[-1]).parent
        self.play(dict(self.unit, example="Das ist mein Beispiel."), example=True)
        self.assertTrue(old.killed)
        self.assertFalse(old_path.exists())
        old.end()
        self.assertEqual(self.results, [])
        current = self.processes[-1]
        self.audio.stop()
        self.assertTrue(current.killed)
        current.end()
        self.assertEqual(self.results, [])

    def test_empty_example_and_timeout_are_reported_once_on_qt_thread(self):
        self.audio.play(dict(self.unit, example=""), self.on_played, example=True)
        self.assertEqual(self.results, [])
        self.app.processEvents()
        self.assertEqual(len(self.results), 1)
        self.assertFalse(self.results[0][0])
        self.assertTrue(self.results[0][2])
        self.assertEqual(self.processes, [])
        self.play()
        current = self.processes[-1]
        current.findChild(QTimer).timeout.emit()
        self.assertTrue(current.killed)
        self.assertEqual(len(self.results), 2)
        self.assertFalse(self.results[1][0])
        current.end()
        self.assertEqual(len(self.results), 2)


if __name__ == "__main__":
    unittest.main()
