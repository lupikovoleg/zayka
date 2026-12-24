import sys
import unittest
from pathlib import Path
from unittest import mock

from zayka.extend import Bench


class Tests(unittest.TestCase):
    def setUp(self):
        self.b = Bench(Path(__file__).parent)
        self.addCleanup(self.b.close)
        self.speak = mock.patch.object(sys.modules["zayka_ext_voice_reply"], "speak", return_value="/v.ogg").start()
        self.addCleanup(mock.patch.stopall)

    def reply(self, text):
        return self.b.m.on_reply(self.b.con, text, "telegram")

    def test_short_answers_are_spoken(self):
        self.assertTrue(self.reply("<b>Готово</b>"))
        self.assertEqual((self.speak.call_args[0][0], self.b.files), ("Готово", [("/v.ogg", "<b>Готово</b>")]))

    def test_long_code_and_links_stay_text(self):
        for text in ("а" * 900, "<pre>ls</pre>", "https://a.b", " "):
            self.assertFalse(self.reply(text))

    def test_switch(self):
        self.b.set("mode", "текст")
        self.assertFalse(self.reply("Готово"))
        self.b.set("mode", "голос")
        self.assertTrue(self.reply("Готово"))
