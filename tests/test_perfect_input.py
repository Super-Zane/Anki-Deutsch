import unittest
from deutsch_studio.entry import split_perfect

class PerfectInput(unittest.TestCase):
    def test_aliases(self):
        for value in ("h gekonnt","haben gekonnt","H  gekonnt","hat + gekonnt"):
            self.assertEqual(split_perfect(value),("haben","gekonnt"))
        self.assertEqual(split_perfect("s gekommen"),("sein","gekommen"))
        self.assertEqual(split_perfect("sein gekommen"),("sein","gekommen"))

    def test_incomplete(self):
        self.assertEqual(split_perfect("gekonnt"),("","gekonnt"))
        self.assertEqual(split_perfect("h"),("haben",""))
        self.assertEqual(split_perfect(""),("",""))
        self.assertEqual(split_perfect("s falsch extra"),("sein","falsch extra"))
