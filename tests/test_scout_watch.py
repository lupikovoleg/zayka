"""Наблюдения за сайтами: поддельный DNS и сервер на этом компьютере, наружу тесты не ходят."""
import contextlib
import http.server
import io
import json
import socket
import ssl
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_scout  # noqa: E402
from test_scout import ScoutBase, codex_said, meta, said, tool  # noqa: E402

from zayka import config  # noqa: E402
from zayka.modules import scout  # noqa: E402
from zayka.modules.scout import net, watch  # noqa: E402

del test_scout
PUBLIC, OTHER = "93.184.216.34", "93.184.216.35"
SITE = "https://shop-demo.ru/"


class AddressTests(unittest.TestCase):
    def test_only_plain_public_addresses(self):
        t = net.CHECKS["site"].target
        for raw, want in (("shop-demo.ru", SITE), ("HTTPS://Shop-Demo.ru:443", SITE), ("http://a.shop-demo.ru/health", "http://a.shop-demo.ru/health"),
                          ("https://магазин.рф/", "https://xn--80aairftm.xn--p1ai/")):
            self.assertEqual(t(raw), want)
        for raw in ("https://u:p@site.ru/", "https://site.ru/?a=1", "https://site.ru/#x", "https://site.ru/admin", "https://site.ru:8443/",
                    "ftp://site.ru/", "https://localhost/", "https://127.0.0.1/", "http://2130706433/", "http://0x7f.1/", "http://[::1]/",
                    "https://nas.local/", "https://x.internal/", "https://site.ru/health/../admin", "https://site.ru\\@evil.ru/", "https://a b.ru/",
                    "https://site.ru/\r\nX: 1", "file:///etc/passwd", "", "https://", "https://site/"):
            with self.subTest(raw), self.assertRaises(net.Bad):
                t(raw)

    def test_public_ip(self):
        self.assertTrue(net.public(PUBLIC) and net.public("2606:2800:220:1:248:1893:25c8:1946"))
        for ip in ("127.0.0.1", "10.0.0.1", "192.168.1.1", "172.16.0.1", "169.254.169.254", "100.64.0.1", "198.18.0.5", "0.0.0.0", "224.0.0.1",
                   "255.255.255.255", "::1", "fe80::1%en0", "fd00::1", "::ffff:10.0.0.1", "::ffff:93.184.216.34", "64:ff9b::a00:1", "2002:a00:1::"):
            self.assertFalse(net.public(ip), ip)

    def test_candidates_from_text(self):
        got = net.addresses("смотри https://shop-demo.ru/cart?id=5, https://u:p@secret.ru/, http://localhost:3000 и https://docs.lib.com/x "
                            "https://github.com/a/b https://long-na… https://me.vercel.app.", bare=True)
        self.assertEqual(got, {SITE, "https://me.vercel.app/"})
        self.assertEqual(net.addresses("проверь shop-demo.ru, bot.py и anna@mail-demo.ru", bare=True), {SITE})
        self.assertEqual(net.addresses("проверь shop-demo.ru"), set())

    def test_who_named_it(self):
        self.assertEqual(net.mentions("human", "упал shop-demo.ru")[0], {SITE})
        for pasted in ("От: Анна\nshop-demo.ru", "> shop-demo.ru", "Переслано: shop-demo.ru", "x" * 1600 + " shop-demo.ru"):
            self.assertEqual(net.mentions("human", pasted)[0], set(), pasted[:20])
        self.assertTrue(net.mentions("work", f"Bash: curl {SITE}")[2])
        self.assertFalse(net.mentions("work", f"WebFetch: {SITE}")[2])


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.log.append((self.path, dict(self.headers)))
        code, location = self.server.answer
        if callable(location):
            location = location(self.path)
        self.send_response(code)
        if location:
            self.send_header("Location", location)
        self.end_headers()

    def log_message(self, *a):
        pass


class ProbeTests(unittest.TestCase):
    """Настоящий HTTP к серверу на этом компьютере. Соединения с «проверенным» адресом заворачиваются на него."""
    def setUp(self):
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.srv.answer, self.srv.log = (200, ""), []
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.dns, self.connected = {"shop-demo.ru": [PUBLIC]}, []
        self.port = self.srv.server_address[1]
        for name, fake in (("getaddrinfo", self.lookup), ("create_connection", self.connect)):
            p = mock.patch.object(net.socket, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def lookup(self, host, port, **k):
        got = self.dns.get(host)
        if callable(got):
            got = got()
        if not got:
            raise socket.gaierror(8, "нет имени")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in got]

    def connect(self, address, timeout=None):
        self.connected.append(address[0])
        s = socket.socket()
        s.settimeout(timeout)
        s.connect(("127.0.0.1", self.port))
        return s

    def probe(self, url="http://shop-demo.ru/"):
        return net.CHECKS["site"].probe(url)

    def test_alive_and_broken_codes(self):
        for code, ok in ((200, True), (401, True), (403, True), (404, True), (429, True), (500, False), (503, False)):
            self.srv.answer = (code, "")
            self.assertEqual(self.probe().ok, ok, code)
        self.assertIn("503", self.probe().text)
        path, headers = self.srv.log[0]
        self.assertEqual((path, headers["Host"], headers["User-Agent"]), ("/", "shop-demo.ru", net.AGENT))
        self.assertFalse({"Authorization", "Cookie", "Referer"} & set(headers))

    def test_inner_address_is_never_connected(self):
        for ips in (["127.0.0.1"], [PUBLIC, "10.0.0.5"], ["169.254.169.254"]):
            self.dns["shop-demo.ru"] = ips
            self.assertIsNone(self.probe().ok)
        self.assertEqual(self.connected, [])

    def test_address_swapped_between_redirects(self):
        answers = iter([[PUBLIC], ["192.168.0.1"]])
        self.dns["shop-demo.ru"] = lambda: next(answers)
        self.srv.answer = (302, "/login")
        self.assertIsNone(self.probe().ok)
        self.assertEqual(self.connected, [PUBLIC])

    def test_connects_to_checked_address_only(self):
        answers = iter([[PUBLIC]])  # второй раз имя не спрашиваем
        self.dns["shop-demo.ru"] = lambda: next(answers)
        self.assertTrue(self.probe().ok)
        self.assertEqual(self.connected, [PUBLIC])

    def test_redirects(self):
        for location in ("http://127.0.0.1/", "http://nas.local/", "https://other-demo.ru/", "//evil-demo.ru/", "/x?token=1", "ftp://shop-demo.ru/"):
            self.connected.clear()
            self.srv.answer = (302, location)
            self.assertTrue(self.probe().ok, location)  # сайт ответил, а дальше не идём
            self.assertEqual(self.connected, [PUBLIC], location)
        self.dns["www.shop-demo.ru"] = [OTHER]
        self.connected.clear()
        self.srv.answer = (301, lambda path: "http://www.shop-demo.ru/ru/" if path == "/" else "")
        self.assertTrue(self.probe().ok)
        self.assertEqual(self.connected, [PUBLIC, OTHER])
        self.srv.answer = (302, lambda path: path + "a")
        self.assertIn("бесконечные", self.probe().text)

    def test_failures_are_named(self):
        self.dns.clear()
        self.assertEqual(self.probe(), net.Outcome(False, "адрес сайта не находится", 0))
        self.dns["shop-demo.ru"] = [PUBLIC]
        expired = ssl.SSLCertVerificationError(1, "x")
        expired.verify_code = 10
        for error, words in ((ConnectionRefusedError(), "отклоняет"), (TimeoutError(), "вовремя"), (ConnectionResetError(), "обрывается"),
                             (expired, "истёк")):
            with mock.patch.object(net, "connect", side_effect=error):
                got = self.probe()
            self.assertIs(got.ok, False)
            self.assertIn(words, got.text)

    def test_slow_server_is_cut_off(self):
        slow = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(slow.close)
        self.port, stop = slow.getsockname()[1], threading.Event()
        self.addCleanup(stop.set)

        def drip():
            c, _ = slow.accept()
            with c, contextlib.suppress(OSError):
                while not stop.wait(.05):
                    c.send(b"H")
        threading.Thread(target=drip, daemon=True).start()
        began = time.time()
        with mock.patch.object(net, "TOTAL", .5):
            self.assertIs(self.probe().ok, False)
        self.assertLess(time.time() - began, 5)

    def test_internet_needs_two_known_sites(self):
        names = ["a-demo.ru", "b-demo.ru", "c-demo.ru"]
        urls = [f"http://{n}/" for n in names]
        self.dns = {names[0]: [PUBLIC]}
        self.assertFalse(net.online(urls))
        self.dns[names[2]] = [OTHER]
        self.assertTrue(net.online(urls))


class WatchBase(ScoutBase):
    def setUp(self):
        super().setUp()
        self.up, self.internet, self.now, self.expires = {}, True, time.time(), 0
        self.probed = []
        for target, name, fake in ((net.CHECKS["site"], "probe", self.fake_probe), (net, "online", lambda: self.internet),
                                   (watch.time, "time", lambda: self.now)):
            p = mock.patch.object(target, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.out = []

    def fake_probe(self, target):
        self.probed.append(target)
        up = self.up.get(target, True)
        up = up and self.internet
        return net.Outcome(up, "ответ 200" if up else "сервер отвечает ошибкой 503" if up is False else "адрес ведёт во внутреннюю сеть", self.expires)

    def flush(self):
        with self.con:
            rows = self.con.execute("SELECT text, buttons FROM outbox ORDER BY id").fetchall()
            self.con.execute("DELETE FROM outbox")
        return [(t, json.loads(b) if b else []) for t, b in rows]

    def add(self, target=SITE, origin="owner"):
        with self.con:
            wid = watch.insert(self.con, "site", target, "магазин", origin, self.now)
        self.put("scout_tick", self.now)
        return wid

    def go(self, minutes, step=30):
        """Время идёт, служба проверяет каждые 30 секунд."""
        for _ in range(int(minutes * 60 / step)):
            self.now += step
            self.m.watch_step(self.con)
        got = self.flush()
        self.out += got
        return [t for t, _ in got]


class OutageTests(WatchBase):
    def test_one_message_down_and_one_back(self):
        self.add()
        self.assertEqual(self.go(30), [])
        self.up[SITE] = False
        text, = self.go(60)
        self.assertIn("С твоего Mac не открывается shop-demo.ru</b>\nПричина: сервер отвечает ошибкой 503", text)
        self.assertEqual([b[1] for b in self.out[-1][1]], ["m:scout:fix:1", "m:scout:unwatch:1"])
        self.assertIn("не открываются: shop-demo.ru", self.m.status(self.con))
        self.up[SITE] = True
        text, = self.go(30)
        self.assertRegex(text, r"^shop-demo.ru снова открывается. Не работал примерно (5\d|6\d) мин")
        self.assertEqual(self.go(60), [])

    def test_check_is_rare(self):
        self.add()
        self.go(60)
        self.assertLessEqual(len(self.probed), 7)

    def test_blinking_is_not_reported(self):
        self.add()
        for _ in range(5):
            self.up[SITE] = False
            self.now += 600
            self.put("scout_tick", self.now)
            self.go(1)
            self.up[SITE] = True
            self.assertEqual(self.go(5), [])
        self.assertEqual(self.out, [])

    def test_no_internet_is_not_an_outage(self):
        self.add()
        self.internet = False
        self.assertEqual(self.go(120), [])
        self.internet = True
        self.assertEqual(self.go(30), [])

    def test_single_good_answer_does_not_end_outage(self):
        self.add()
        self.up[SITE] = False
        self.go(20)
        answers = iter([True])
        with mock.patch.object(net.CHECKS["site"], "probe", lambda t: net.Outcome(next(answers, False), "x")):
            self.assertEqual(self.go(20), [])

    def test_sleep_starts_counting_again(self):
        self.add()
        self.go(9.5)
        self.up[SITE] = False
        self.go(2)
        self.assertGreater(self.con.execute("SELECT fails FROM scout_watch").fetchone()[0], 0)
        self.now += 8 * 3600
        self.m.watch_step(self.con)
        self.assertEqual(self.con.execute("SELECT fails, first FROM scout_watch").fetchone(), (0, 0))
        self.assertEqual((self.go(2), len(self.go(10))), ([], 1))

    def test_probe_interrupted_by_sleep_does_not_count(self):
        self.add()

        def probe(target):
            self.now += 3600
            return net.Outcome(False, "x")
        with mock.patch.object(net.CHECKS["site"], "probe", probe):
            self.assertEqual(self.go(10), [])

    def test_quiet_hours(self):
        self.add()
        self.up[SITE] = False
        with mock.patch.object(self.m, "quiet", lambda now=None: True):
            self.assertEqual(self.go(30), [])
            self.up[SITE] = True
            self.go(20)
        self.assertEqual(self.go(5), [])  # прошло само до утра
        self.up[SITE] = False
        with mock.patch.object(self.m, "quiet", lambda now=None: True):
            self.go(30)
            self.m.cfg["watch_always"] = True
            self.assertEqual(len(self.go(1)), 1)

    def test_inner_address_is_silent(self):
        self.add()
        self.up[SITE] = None
        self.assertEqual(self.go(60), [])
        self.assertIn("внутреннюю", self.con.execute("SELECT text FROM scout_watch").fetchone()[0])

    def test_certificate_is_mentioned_once(self):
        self.expires = int(self.now + 5 * 86_400)
        self.add()
        text, = self.go(60)
        self.assertIn("сертификат годен до", text)
        self.expires += 90 * 86_400
        self.assertEqual(self.go(60), [])


class StartTests(WatchBase):
    def owner_named(self, name="aaaaaaaa", site="shop-demo.ru"):
        self.write(name, [said("user", f"поправь корзину на {site}"), said("assistant", "Готово.")])

    def round(self):
        self.scan(), self.triage()
        return self.flush()

    def test_starts_itself_and_refusal_is_forever(self):
        self.owner_named()
        self.watch = [{"id": 1, "why": "магазин владельца"}, {"id": 2, "why": "выдумка"}]
        (text, buttons), = self.round()
        self.assertTrue(text.startswith("<b>Начала следить за сайтом shop-demo.ru</b>\nПочему: магазин владельца"))
        self.assertIn("раз в 10 мин", text)
        self.assertEqual(buttons, [["Не следи", "m:scout:unwatch:1"]])
        self.assertEqual(self.asks[0]["адреса"][0]["address"], SITE)
        self.assertIn("корзину на", self.asks[0]["адреса"][0]["context"][0])
        self.assertEqual(self.press("unwatch"), "Поняла, больше не слежу")
        self.assertEqual(self.press("unwatch"), "Уже неактуально")
        with self.con:
            self.con.execute("DELETE FROM scout_sites")
        for i, site in enumerate(("https://shop-demo.ru/health", "http://www.shop-demo.ru")):
            self.owner_named(f"again00{i}", site)
        self.assertEqual((self.round(), len(self.asks)), ([], 1))
        self.assertEqual(self.go(60), [])
        self.assertIsNone(self.add(origin="self"))
        self.assertIsNotNone(self.add(origin="owner"))  # сам попросил: отказ снят

    def test_only_own_words_or_repeated_work(self):
        curl = tool("Bash", command=f"curl {SITE}")
        self.write("once0000", [said("user", "а"), curl, said("assistant", f"Открыла {SITE}, готово.")])
        self.write("search00", [meta(), codex_said("user", "найди"), *[codex_said("assistant", "https://found-demo.ru/ готово")] * 5], source="codex")
        self.write("result00", [said("user", "а"), said("user", [{"type": "tool_result", "content": "https://letter-demo.ru"}] * 5),
                                said("assistant", "Готово.")])
        self.scan()
        self.assertEqual(self.m.site_rows(self.con, self.now), [])
        self.write("twice000", [said("user", "а"), curl, curl, said("assistant", "Готово.")])
        self.scan()
        self.assertEqual([r[0] for r in self.m.site_rows(self.con, self.now)], [SITE])

    def test_limits_and_no_second_payment(self):
        for i in range(4):
            self.owner_named(f"dialog0{i}", f"shop{i}-demo.ru")
        self.watch = [{"id": i, "why": "x"} for i in range(1, 5)]
        self.assertEqual(len(self.round()), watch.NEW_DAY)
        self.assertEqual((self.round(), len(self.asks)), ([], 1))
        for i in range(20):
            self.add(f"https://many{i}-demo.ru/")
        self.assertEqual(self.con.execute("SELECT count(*) FROM scout_watch WHERE state='on'").fetchone()[0], watch.MAX)

    def test_dead_site_is_not_promised(self):
        self.up[SITE] = False
        self.owner_named()
        self.watch = [{"id": 1, "why": "x"}]
        self.assertEqual(self.round(), [])

    def test_can_be_switched_off(self):
        self.m.cfg["watch"] = False
        self.owner_named()
        self.assertEqual((self.round(), self.asks), ([], []))

    def test_unused_is_retired_with_a_message_but_not_owners(self):
        self.add(SITE, "self"), self.add("https://asked-demo.ru/", "owner")
        self.now += watch.UNUSED + 60
        with self.con:
            self.m.retire(self.con, self.now)
        (text, _), = self.flush()
        self.assertIn("Больше не слежу за сайтом shop-demo.ru", text)
        self.assertIsNotNone(self.add(SITE, "self"))  # снова понадобится: можно вернуть

    def test_fix_button(self):
        self.add()
        self.assertEqual((self.press("fix"), self.press("fix"), self.press("fix", 9)), ("Берусь", "Уже делаю", "Уже неактуально"))
        (source, text, _), = self.inbox()
        self.assertEqual(source, "button")
        self.assertIn("module scout watch show 1", text)
        self.assertNotIn("shop-demo", text)

    def test_commands(self):
        config.save({"modules": {"scout": {"enabled": True}}})

        def run(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                try:
                    scout.cli(["watch", *argv])
                except SystemExit as e:
                    return str(e)
            return out.getvalue()
        self.assertIn("Наблюдений нет", run("list"))
        self.assertIn("Слежу", run("add", "shop-demo.ru"))
        (text, buttons), = self.flush()
        self.assertIn("По твоей просьбе", text)
        self.assertEqual(buttons[0][0], "Не следи")
        self.assertIn("уже слежу", run("add", "https://www.shop-demo.ru"))
        self.assertIn(SITE, run("list"))
        self.assertEqual(json.loads(run("show", "1"))["адрес"], SITE)
        self.assertIn("внутренний", run("add", "nas.local"))
        self.assertIn("watch add", run("add", "a.ru", "; rm"))
        self.assertRegex(run("remove", "shop-demo.ru"), "Больше не слежу: shop-demo.ru.*назови в ответе")
        self.assertIn("нет", run("remove", "1"))
        self.assertEqual(self.probed, [])  # команда сама в сеть не ходит


del ScoutBase, WatchBase

if __name__ == "__main__":
    unittest.main()
