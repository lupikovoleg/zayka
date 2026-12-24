"""Общее для тестов модулей: своя папка настроек, своя база, понарошечный мозг. Без сети."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zayka import persona, store  # noqa: E402
from zayka.api import Context  # noqa: E402


class Base(unittest.TestCase):
    package = None
    config, gender = {}, "f"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"ZAYKA_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.brain, self.logs = mock.Mock(), []
        self.m = self.package.create(Context(self.home, dict(self.config), self.brain, store.enqueue, store.notify, self.logs.append,
                                             lambda text: persona.say({"gender": self.gender, "language": "ru"}, text)))
        self.con = store.connect(self.m.schema)
        self.addCleanup(self.con.close)

    def inbox(self):
        return self.con.execute("SELECT source, text, status FROM inbox ORDER BY id").fetchall()

    def notices(self):
        return [r[0] for r in self.con.execute("SELECT text FROM outbox ORDER BY id")]

    def get(self, k):
        return store.get(self.con, k)

    def put(self, k, v):
        with self.con:
            store.put(self.con, k, v)
