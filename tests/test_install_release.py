"""Проверка перед выпуском: находит секреты в файлах и в истории git."""
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_release as check  # noqa: E402
from zayka.modules.scout import repo  # noqa: E402

KEY = "sk-" + "a1B2" * 8
MAIL = "ivan" + "@" + "firma.ru"


class Scan(unittest.TestCase):
    def kinds(self, text, words=()):
        return [k for _, k, _ in check.scan(text, check.own_words(words), set())]

    def test_finds(self):
        self.assertEqual(self.kinds(KEY), ["ключ"])
        self.assertEqual(self.kinds("123456789:" + "a" * 35), ["ключ"])
        self.assertEqual(self.kinds("cd /Users/" + "ivan/x"), ["личный путь"])
        self.assertEqual(self.kinds(MAIL), ["почта"])
        self.assertEqual(self.kinds("Привет от Ромашки", ["ромашки"]), ["личное слово"])

    def test_quiet(self):
        self.assertEqual(self.kinds("a@example.com git@github.com 1+x@users.noreply.github.com ~/.config/zayka https://x.io/a"), [])

    def test_does_not_show_what_it_found(self):
        self.assertNotIn(KEY, str(check.scan(KEY, check.own_words(), set())))
        self.assertEqual(check.scan(KEY, check.own_words(), {check.mark(KEY)}), [])


@unittest.skipUnless(repo.exe(), "нужен git")
class History(unittest.TestCase):
    def test_deleted_secret_and_author(self):
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "x",
                   "GIT_COMMITTER_NAME": "x", "GIT_AUTHOR_EMAIL": MAIL, "GIT_COMMITTER_EMAIL": "x@example.com"}

            def git(*a):
                subprocess.run(["git", "-C", d, *a], check=True, env=env, capture_output=True)
            git("init", "-q")
            (Path(d) / "a.txt").write_text(KEY)
            git("add", ".")
            git("commit", "-qm", "один")
            (Path(d) / "a.txt").write_text("чисто")
            git("commit", "-qam", "два")
            with mock.patch.object(check, "ROOT", Path(d)):
                self.assertEqual([check.scan(t, check.own_words(), set()) for _, t in check.files()], [[]])
                found = {k for _, t in check.history() for _, k, _ in check.scan(t, check.own_words(), set())}
        self.assertEqual(found, {"ключ", "почта"})


class Ready(unittest.TestCase):
    """Готов ли сам репозиторий. При выпуске: ZAYKA_RELEASE=1."""

    def test_release(self):
        left = check.placeholders()
        if not os.environ.get("ZAYKA_RELEASE"):
            self.skipTest(f"к выпуску не готов, заглушка вместо владельца: {', '.join(left)}" if left else
                          "проверка выпуска включается переменной ZAYKA_RELEASE=1")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = check.main([])
        self.assertEqual(code, 0, out.getvalue())

    def test_placeholder_is_not_a_real_address(self):
        for name in check.PLACES:
            self.assertNotRegex((ROOT / name).read_text(), re.compile(r"\bOWNER/zayka"))
