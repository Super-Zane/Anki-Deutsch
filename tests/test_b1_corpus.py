from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unicodedata
from unittest import TestCase

from scripts.b1_corpus import DESTINATION, SOURCES, build, forms, serialize


ROOT = DESTINATION.parents[1]
PDFS = (ROOT / ".local/b1-corpus/modell.pdf", ROOT / ".local/b1-corpus/uebung.pdf")


class B1CorpusTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = json.loads(DESTINATION.read_text(encoding="utf-8"))

    def test_surface_forms_preserve_case_german_letters_and_compounds(self):
        self.assertEqual(forms(["Fuß fuß Fuß Füße Fu\u0308ße groß Gross",
                                "Er weiß vom E-Mail-Konto. Aussprache 40-Jährigen."]),
                         Counter({"Fuß": 2, "fuß": 1, "Füße": 2, "groß": 1, "Gross": 1,
                                  "Er": 1, "weiß": 1, "vom": 1, "E-Mail-Konto": 1,
                                  "Aussprache": 1}))

    def test_repairs_layout_wraps_and_drops_web_metadata(self):
        self.assertEqual(forms(["Brief-", "tasche", "Bio-", "Gasanlage", "häuﬁg",
                                "www.example.de wetter.", "com info@example.de"]),
                         Counter({"Brieftasche": 1, "Bio-Gasanlage": 1, "häufig": 1}))

    def test_index_has_two_verified_source_columns_and_no_serial_text(self):
        self.assertEqual(set(self.result), {"sources", "counts"})
        source_info = self.result["sources"]
        self.assertEqual(len(source_info), 2)
        for item, source in zip(source_info, SOURCES):
            self.assertEqual(item["title"], source.title)
            self.assertEqual(item["sha256"], source.checksum)
            self.assertTrue(item["url"].endswith(source.filename))
            self.assertEqual(item["pdf_pages"], source.page_count)
            self.assertEqual(item["reading_pages"], list(source.reading))
            self.assertEqual(item["listening_pages"], list(source.listening))
        values = self.result["counts"]
        self.assertEqual(list(values), sorted(values))
        for form, counts in values.items():
            self.assertEqual(unicodedata.normalize("NFC", form), form)
            self.assertFalse(any(char.isspace() for char in form))
            self.assertEqual(len(counts), 2)
            self.assertTrue(all(type(count) is int and count >= 0 for count in counts))
            self.assertGreater(sum(counts), 0)
        for index, source in enumerate(source_info):
            self.assertEqual(source["tokens"], sum(value[index] for value in values.values()))
            self.assertEqual(source["distinct_forms"], sum(value[index] > 0 for value in values.values()))
            self.assertEqual(source["tokens"], source["reading_tokens"] + source["listening_tokens"])

    def test_audited_forms_and_exclusions(self):
        counts = self.result["counts"]
        expected = {
            "Unfall": [1, 0], "Unfälle": [0, 2], "machen": [5, 8], "weiß": [1, 1],
            "Wissenschaftler": [1, 0], "Raumbedarf": [1, 0], "Brieftasche": [7, 0],
            "Krankenpflege": [0, 1], "Pflichten": [0, 1], "Zahltag": [0, 1],
        }
        for word, frequency in expected.items():
            self.assertEqual(counts[word], frequency)
        excluded = {
            "MODELLSATZ", "ÜBUNGSSATZ", "KANDIDATENBLÄTTER", "PRÜFERBLÄTTER",
            "Transkriptionen", "Anrufbeantworter", "Arbeitszeit", "weiss", "Silvester",
        }
        self.assertFalse(excluded & counts.keys())

    def test_wrong_pdf_fails_before_extraction(self):
        with TemporaryDirectory() as folder:
            wrong = Path(folder) / "wrong.pdf"
            wrong.write_bytes(b"not an audited Goethe PDF")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                build(wrong, wrong)

    def test_regeneration_matches_committed_bytes_when_pdfs_are_available(self):
        if not all(pdf.is_file() for pdf in PDFS):
            self.skipTest("The two source PDFs are optional local inputs")
        self.assertEqual(serialize(build(*PDFS)), DESTINATION.read_text(encoding="utf-8"))
