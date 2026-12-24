"""Знакомство, /settings, /help и кнопки обновления."""
import time
from types import SimpleNamespace
from unittest import mock

from zayka import config, news, settings, store
from zayka.install import service, setup

from test_core import OTHER, Base


class Screens(Base):
    def greet(self):
        with self.con:
            settings.greet(self.con, self.app.cfg)

    def screen(self, data, **kw):
        """Нажать и вернуть (текст, кнопки) изменённого сообщения."""
        self.tg.quiets.clear()
        self.push(data, **kw)
        got = [p for m, p in self.tg.quiets if m == "editMessageText"]
        return (got[0]["text"], [b["callback_data"] for r in got[0]["reply_markup"]["inline_keyboard"] for b in r]) if got else None

    def test_greeting_from_start_to_end(self):
        self.greet(), self.greet()
        self.assertEqual(len(self.notices()), 1)
        self.assertIn("Я Зайка, помощница", self.notices()[0])
        self.assertEqual(self.buttons(), ["s:hello", "s:name"])
        self.screen("s:name")
        self.say("Тимофей.")
        self.assertEqual(self.buttons(), ["s:gender:f", "s:gender:m", "s:name"])
        self.assertEqual(self.screen("s:gender:m")[1], ["s:level:ask", "s:level:normal", "s:level:trust"])
        text, buttons = self.screen("s:level:trust")
        self.assertIn("можно начинать", text)
        self.assertEqual(buttons, [])
        cfg = config.load()
        self.assertEqual((cfg["name"], cfg["gender"], cfg["permissions"]["level"]), ("Тимофей", "m", "trust"))
        self.assertEqual((self.app.cfg["name"], self.inbox()), ("Тимофей", []))
        self.assertIsNone(self.screen("s:hello"))           # старая кнопка знакомства
        self.assertIn("s:home", self.screen("s:level")[1])  # теперь это обычные настройки

    def test_known_owner_is_not_greeted(self):
        self.say("привет")
        self.greet()
        self.assertEqual((self.notices(), store.get(self.con, "met")), ([], True))
        with self.con:
            store.put(self.con, "met", False)               # подключили нового владельца
        self.greet()
        self.assertEqual(len(self.notices()), 1)

    def test_work_does_not_wait_for_greeting(self):
        self.greet()
        self.say("проверь диск")
        self.assertEqual(self.inbox(), [("telegram", "проверь диск", "new")])

    def test_name_is_taken_only_when_asked(self):
        self.screen("s:name"), self.screen("s:home")
        self.say("Маша")
        self.screen("s:name")
        self.say("Глаша", forward_origin={"type": "user"})
        self.say("<b>")
        self.assertIn("не поменяла", self.notices()[-1])
        self.screen("s:name")
        with self.con:
            store.put(self.con, "naming", time.time() - settings.NAMING - 1)
        self.say("Даша")
        self.assertEqual((config.load()["name"], len(self.inbox())), ("Зайка", 3))

    def test_settings_and_help(self):
        for text in ("/settings", "Настройки.", "/help", "помощь"):
            self.say(text)
        n = self.notices()
        self.assertEqual((n[0], n[2], self.inbox()), (n[1], n[3], []))
        self.assertIn("Спрашивать разрешение: <b>обычно</b>", n[0])
        self.assertIn("Напомни завтра", n[2])

    def test_only_owner_presses(self):
        self.assertIsNone(self.screen("s:level:trust", sender=OTHER))
        self.assertEqual(config.load()["permissions"]["level"], "normal")
        for bad in ("s:level:all", "s:model:x", "s:on:../x", "s:module:zzz", "s:", "s:gender:x"):
            self.assertIsNone(self.screen(bad), bad)

    def test_model(self):
        self.screen("s:model:opus")
        self.assertEqual((config.load()["brains"]["claude"]["model"], self.app.cfg["brains"]["claude"]["model"]), ("opus", "opus"))
        self.screen("s:model:")
        self.assertEqual(config.load()["brains"]["claude"]["model"], "")
        self.app.cfg["brain"] = "codex"
        self.assertIn("недоступны", self.screen("s:model")[0])
        self.assertIsNone(self.screen("s:model:opus"))

    def test_modules(self):
        self.assertEqual(self.screen("s:module:memory")[1], ["s:on:memory", "s:modules"])
        self.assertIn("Подействует", self.screen("s:on:memory")[0])
        self.assertTrue(config.load()["modules"]["memory"]["enabled"])
        self.assertTrue(store.get(self.con, "ext:restart"))
        self.assertIsNone(self.screen("s:on:memory"))
        self.screen("s:on:scout")
        self.assertEqual(config.load()["modules"]["scout"], {"level": "calm", "enabled": True})
        text, buttons = self.screen("s:on:inbox")           # нужен вход: только на компьютере
        self.assertIn("Терминал", text)
        self.assertEqual((buttons, "inbox" in config.load()["modules"]), (["s:modules"], False))
        settings.change(self.app.cfg, "modules", "inbox", "enabled", value=True)
        self.screen("s:off:inbox"), self.screen("s:on:inbox")   # вход уже был, возвращаем кнопкой
        self.assertTrue(config.load()["modules"]["inbox"]["enabled"])

    def test_every_screen_fits_telegram(self):
        for lang in ("ru", "en"):
            self.app.cfg["language"] = lang
            screens = [settings.home(self.con, self.app.cfg), settings.model_screen(self.app.cfg), settings.modules_screen(self.app.cfg),
                       settings.gender_screen(self.app.cfg), *(settings.module_screen(self.app.cfg, n) for n in settings.packages())]
            for text, buttons in screens:
                self.assertLess(len(text), 3000)
                self.assertTrue(all(len(d.encode()) <= 64 for _, d in buttons))
        self.assertLessEqual({m[0] for m in setup.MODULES}, set(settings.MODULES))

    def test_menu_is_sent_once(self):
        self.tg.quiet = mock.Mock(return_value=True)
        settings.menu_step(self.con, self.app.cfg, self.tg), settings.menu_step(self.con, self.app.cfg, self.tg)
        self.tg.quiet.assert_called_once()

    def test_update_buttons(self):
        with mock.patch.object(news, "waiting", return_value="0.2.0"), mock.patch.object(self.app, "update") as go:
            self.assertEqual(self.push("u:later:0.2.0"), None)
            self.push("u:go:0.3.0")
            go.assert_not_called()
            self.assertIn("u:go:0.2.0", self.screen("s:home")[1])
            self.push("u:go:0.2.0")
            self.until(lambda: go.called)
            go.assert_called_once_with("0.2.0")
        self.push("u:go:0.2.0")
        self.assertEqual(self.tg.quiets[-1][1]["text"], "Уже неактуально")

    def test_update_that_did_not_start_is_reported(self):
        with mock.patch.object(news, "launch", side_effect=SystemExit("нет")):
            self.app.update("0.2.0")
        self.assertIn("не началось", self.notices()[0])
        with mock.patch.multiple(service, state=lambda *a: 5, write_plist=mock.DEFAULT) as m:
            news.launch("0.2.0")                            # уже идёт
        m["write_plist"].assert_not_called()

    def test_status_is_safe_html(self):
        self.app.modules = [SimpleNamespace(name="a", title="<x>", status=lambda con: "Сторож, тихий. Проверка: 5 мин.\nсайты: a<b")]
        text = self.app.status(self.con, "вход <есть>")
        self.assertIn("вход &lt;есть&gt;", text)
        self.assertTrue(text.endswith("<b>Сторож</b>\n• Тихий. Проверка: 5 мин.\n• Сайты: a&lt;b"))
