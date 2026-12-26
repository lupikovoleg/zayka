"""Приложение для Mac: предложить, скачать, проверить. Без сети и без настоящих «Программ»."""
import io
import os
import plistlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zayka import app, config, news, store  # noqa: E402
from zayka.api import ZaykaError  # noqa: E402
from zayka.install import mac, paths, update  # noqa: E402

SOURCE = "https://github.com/someone/zayka"


def bundle(folder, version, name=mac.ID):
    (folder / "Contents").mkdir(parents=True)
    (folder / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": name, "CFBundleShortVersionString": version}))
    return folder


class Mac(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = Path(d.name)
        self.apps, self.root = self.d / "Applications", self.d / "core"
        self.apps.mkdir()
        self.calls, self.signed, self.inside = [], True, "0.3.0"
        self.core("0.3.0")
        for p in (mock.patch.dict(os.environ, {"ZAYKA_HOME": str(self.d / "home"), "ZAYKA_PREFIX": str(self.d / "prefix")}),
                  mock.patch.object(mac, "PLACES", (self.apps,)), mock.patch.object(mac, "fits", return_value=True), mock.patch.object(mac, "run", self.run_),
                  mock.patch.object(news, "running", return_value=self.root), mock.patch.object(news, "quiet", return_value=False),
                  mock.patch.object(update, "source", return_value=SOURCE), mock.patch.object(news, "told", lambda url: self.calls.append("github") or self.said),
                  mock.patch("urllib.request.urlopen", lambda *a, **k: self.calls.append("dmg") or io.BytesIO(b"dmg"))):
            p.start()
            self.addCleanup(p.stop)
        self.said = [self.release("0.3.0")]
        self.con = store.connect()
        self.addCleanup(self.con.close)
        self.cfg = config.load()

    def core(self, version):
        (self.root / "zayka").mkdir(parents=True, exist_ok=True)
        (self.root / "zayka/__init__.py").write_text(f'__version__ = "{version}"\n')

    def release(self, version, url=None):
        return {"tag_name": f"v{version}", "body": "x", "assets": [{"name": "Z.dmg", "browser_download_url": url or f"{SOURCE}/releases/download/v{version}/Z.dmg"}]}

    def run_(self, *args):
        name = Path(args[0]).name
        self.calls.append(name if name != "hdiutil" else args[1])
        if args[1:2] == ("attach",):
            bundle(Path(args[args.index("-mountpoint") + 1]) / mac.NAME, self.inside)
        if name == "ditto":
            shutil.copytree(args[1], args[2])
        return SimpleNamespace(returncode=int(name == "codesign" and not self.signed))

    def step(self, press=None):
        if press:
            with self.con:
                self.said_back = news.press(self.con, self.cfg, f"app:{press}")
        mac.step(self.con, self.cfg)

    def texts(self):
        return [r[0] for r in self.con.execute("SELECT text FROM outbox ORDER BY id")]

    def test_offered_once_and_installed_by_button(self):
        self.step(), self.step()
        self.assertEqual(len(self.texts()), 1)
        self.assertIn("появилось приложение для Mac", self.texts()[0])
        self.assertEqual(self.calls, ["github"])        # без нажатия ничего не качаем
        self.step("yes")
        self.assertEqual(self.said_back, ("Скачиваю", None))
        self.assertEqual(mac.about(self.apps / mac.NAME), "0.3.0")
        self.assertIn("open", self.calls)
        self.assertIn("Приложение готово", self.texts()[1])
        self.assertFalse(mac.ready().exists())
        self.assertEqual([p.name for p in self.apps.iterdir()], [mac.NAME])
        self.step()
        self.assertEqual(len(self.texts()), 2)

    def test_refused_or_not_yet(self):
        with mock.patch.object(news, "quiet", return_value=True):
            self.step()
        with self.con:
            store.put(self.con, "hello", True)
        self.step()
        self.assertEqual(self.texts(), [])              # ночью и во время знакомства молчим
        with self.con:
            store.put(self.con, "hello", False)
        self.step(), self.step("no"), self.step()
        self.assertEqual((len(self.texts()), "dmg" in self.calls), (1, False))

    def test_old_mac_and_dev_folder(self):
        with mock.patch.object(mac, "fits", return_value=False):
            self.step()
        with mock.patch.object(news, "running", return_value=None):
            self.step()
        self.assertEqual((self.calls, self.texts()), ([], []))

    def test_app_follows_the_core_silently(self):
        bundle(self.apps / mac.NAME, "0.3.0")
        self.said, self.inside = [self.release("0.3.1")], "0.3.1"
        self.step()
        self.assertFalse(mac.ready().exists())          # ядро ещё прежнее
        self.core("0.3.1-local.5")
        self.step(), self.step()                        # ядро обновилось: сразу, не дожидаясь завтра
        self.assertEqual((mac.about(mac.ready()), self.calls.count("dmg"), self.texts()), ("0.3.1", 1, []))
        self.assertEqual(app.state(self.con, app="0.3.0")["fresh"], {"version": "0.3.1", "path": str(mac.ready())})
        self.assertIsNone(app.state(self.con)["fresh"])
        shutil.rmtree(self.apps / mac.NAME)
        bundle(self.apps / mac.NAME, "0.3.1")
        self.step()
        self.assertFalse(mac.ready().exists())          # поставлено, место освобождаем

    def test_wrong_signature_version_or_place(self):
        bundle(self.apps / mac.NAME, "0.2.0")
        for change in ({"signed": False}, {"inside": "0.2.9"}, {"said": [self.release("0.3.0", "https://github.com/evil/zayka/releases/download/v0.3.0/Z.dmg")]}):
            with self.subTest(change), mock.patch.multiple(self, **change):
                with self.con:
                    self.con.execute("DELETE FROM kv")
                with self.assertRaises(ZaykaError):
                    self.step()
                self.assertFalse(mac.ready().exists())
                self.assertEqual(list(mac.ready().parent.glob(".new-*")) if mac.ready().parent.exists() else [], [])
                self.step()                             # сразу второй раз не качаем
        self.assertEqual(mac.about(self.apps / mac.NAME), "0.2.0")

    def test_failure_is_told_with_a_button(self):
        self.signed = False
        self.step("yes")
        self.assertIn("Подпись приложения не сошлась", self.texts()[-1])
        self.assertIn("u:app:yes", self.con.execute("SELECT buttons FROM outbox ORDER BY id DESC").fetchone()[0])
        self.signed = True
        (self.apps / mac.NAME).mkdir()                  # чужое с тем же именем не трогаем
        self.step("yes")
        self.assertIn("уже лежит", self.texts()[-1])
        self.assertEqual(list((self.apps / mac.NAME).iterdir()), [])

    def test_only_our_signature(self):
        self.assertIn(mac.TEAM, mac.SIGNED)
        self.assertIn("notarized", mac.SIGNED)
        if sys.platform == "darwin":                    # требование написано верно: чужая программа его не проходит
            got = mac.subprocess.run(["/usr/bin/codesign", "--verify", "-R", mac.SIGNED, "/bin/ls"], capture_output=True, text=True)
            self.assertIn("requirement", got.stderr)
            self.assertNotIn("invalid", got.stderr.lower())


if __name__ == "__main__":
    unittest.main()
