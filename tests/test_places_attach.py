"""Чужие вложения: вид по содержимому, пределы и граница песочницы. Без моделей: голос подменён."""
import importlib.util
import io
import json
import os
import socket
import struct
import subprocess
import tempfile
import time
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("zayka.modules.places.attach", ROOT / "zayka/modules/places/attach.py")
A = importlib.util.module_from_spec(spec)
spec.loader.exec_module(A)

CFG = {"language": "ru", "voice": {"hint": "Личное, Фамилия", "other": 1}}
SAY = "Привет, договор № 5"
# Тесты гоняет и обновление у людей. Чего-то не умеет их macOS: человеку скажет сам attach, а обновление это запирать не должно.
STRICT = bool(os.environ.get("ZAYKA_RELEASE"))


def png(w, h, body=None):
    part = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    body = zlib.compress((b"\0" + b"\x20\x40\x90" * w) * h) if body is None else body
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + part(b"IDAT", body) + part(b"IEND", b"")


def pdf(text):
    body = b"BT /F1 24 Tf 50 700 Td (" + text + b") Tj ET"
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>stream\n%s\nendstream" % (len(body), body), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        at.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (i, o)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % a for a in at) \
        + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out)


def zipped(**files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name.replace("__", "/").replace("_xml", ".xml"), body)
    return out.getvalue()


class AttachTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def read(self, data, kind="file", name="имя"):
        got = A.read(kind, name, data, CFG)
        self.assertEqual(len(got.keys() - {"cut"}), 1)
        return got

    def problem(self, data, part, kind="file", name="имя"):
        self.assertIn(part, self.read(data, kind, name).get("problem", ""))

    def able(self, got):
        if "problem" in got and not STRICT:
            self.skipTest("на этой macOS не открывается")
        return got

    def made(self, *cmd):
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            if STRICT:
                raise
            self.skipTest("на этой macOS так не сделать")

    # виды

    def test_text(self):
        for code in "utf-8", "utf-8-sig", "utf-16", "cp1251":
            with self.subTest(code):
                self.assertEqual(self.read(f"{SAY}\r\nдва".encode(code)), {"text": f"{SAY}\nдва"})
        self.assertEqual(self.read(b'{"a": 1}', name="x.docx"), {"text": '{"a": 1}'})
        self.assertEqual(self.read("я".encode() * 12_000), {"text": "я" * 12_000})
        self.assertEqual(self.read("я".encode() * 12_001), {"text": "я" * 12_000, "cut": True})
        self.assertEqual(self.read(b"a\x1b[0m\x07b" + b" " * 900 + b"c")["text"][:5], "a[0mb")
        self.problem(b" \n", "нет текста")
        self.problem(b"", "пустой")
        self.problem(b"x" * (A.MAX + 1), "20 МБ")

    def test_foreign_kinds(self):
        ole = b"\xd0\xcf\x11\xe0" + bytes(500)
        for data, part in ((zipped(a_xml="x"), "Архив"), (b"Rar!\x1a\x07", "Архив"), (b"\x1f\x8b\x08", "Архив"),
                           (zipped(xl__workbook_xml="x"), "Excel"), (zipped(ppt__presentation_xml="x"), "Презент"),
                           (b"\0\0\0\x18ftypisom" + bytes(99), "Видео"), (b"\x1aE\xdf\xa3" + bytes(99), "Видео"),
                           (ole + "Workbook".encode("utf-16-le"), "Excel"), (ole + "EncryptedPackage".encode("utf-16-le"), "парол"),
                           (ole, "не открыть"), (Path("/bin/ls").read_bytes(), "не открыть"), (bytes(range(256)) * 9, "не открыть"),
                           (b"PK\x03\x04junk", "поврежд"), (b"%PDF-1.4 junk", "поврежд")):
            with self.subTest(data[:12]):
                self.problem(data, part, name="отчёт.txt")

    def test_word_and_pdf(self):
        src = self.dir / "a.txt"
        src.write_text(SAY)
        for kind in "docx", "doc", "rtf", "odt":
            with self.subTest(kind):
                self.made(A.TEXTUTIL, "-convert", kind, "-inputencoding", "UTF-8", str(src), "-output", str(self.dir / "out"))
                self.assertEqual(self.able(self.read((self.dir / "out").read_bytes(), name="'; touch x; '.exe")), {"text": SAY})
        self.assertEqual(self.able(self.read(pdf(b"Hello 42"), name="../../x")), {"text": "Hello 42"})
        self.problem(pdf(b""), "скан")

    def test_documents_are_bounded(self):
        bomb = zipped(word__document_xml=bytes(A.UNPACKED + 1))
        self.assertLess(len(bomb), 100_000)
        lie = bomb.replace(struct.pack("<I", A.UNPACKED + 1), struct.pack("<I", 1000))
        with mock.patch.object(A, "run") as run:
            self.problem(bomb, "слишком много")
            self.problem(lie, "поврежд")        # размер в оглавлении занижен
            self.problem(zipped(word__document_xml="x", **{f"f{i}": "" for i in range(A.ENTRIES)}), "слишком много")
        run.assert_not_called()

    def test_images(self):
        small = png(60, 40)
        self.assertEqual(self.read(small, "photo"), {"image": small})
        self.assertTrue(self.able(self.read(small))["image"].startswith(b"\x89PNG"))
        size = lambda d: struct.unpack(">II", d[16:24])
        self.assertEqual(size(self.read(png(3000, 1500))["image"]), (1568, 784))
        self.assertEqual(size(self.read(png(3000, 1500), "photo")["image"]), (1568, 784))
        (self.dir / "a.png").write_bytes(small)
        for form in "heic", "gif", "jpeg":
            with self.subTest(form):
                self.made(A.SIPS, "-s", "format", form, str(self.dir / "a.png"), "--out", str(self.dir / "o"))
                got = self.able(self.read((self.dir / "o").read_bytes(), name="x.txt"))["image"]
                self.assertTrue(got.startswith(b"\x89PNG" if form == "gif" else b"\xff\xd8\xff"))
                (self.dir / "got").write_bytes(got)     # не чёрная ли: без службы HEIC sips молча отдаёт пустоту
                self.made(A.SIPS, "-s", "format", "bmp", str(self.dir / "got"), "--out", str(self.dir / "bmp"))
                blue, green, red = (self.dir / "bmp").read_bytes()[-4 * 60 * 20:][:3]
                self.assertTrue(blue > green > red, (blue, green, red))
        self.problem(png(9000, 9000), "слишком большая")
        self.problem(small[:50], "не открылась")
        self.problem(b"<svg/>", "не открылась", "photo")

    def test_turned_photo_loses_hidden_data(self):
        (self.dir / "a.png").write_bytes(png(60, 40))
        self.made(A.SIPS, "-s", "format", "jpeg", str(self.dir / "a.png"), "--out", str(self.dir / "o"))
        d = (self.dir / "o").read_bytes()
        at = d.find(b"\xff\xe1")            # своё описание sips убираем, ставим наше: снимок лежит на боку
        d = d[:at] + d[at + 2 + int.from_bytes(d[at + 2:at + 4], "big"):] if at > 0 else d
        exif = b"Exif\0\0MM\0*\0\0\0\x08\0\x01\x01\x12\0\x03\0\0\0\x01\0\x06\0\0\0\0\0\0PLACE"
        got = self.read(d[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + d[2:])
        got = self.able(got)["image"]
        self.assertNotIn(b"PLACE", got)
        (self.dir / "r").write_bytes(got)
        out = subprocess.run([A.SIPS, "-g", "pixelWidth", str(self.dir / "r")], capture_output=True, text=True).stdout
        self.assertIn("pixelWidth: 40", out)

    def test_voice(self):
        with mock.patch.object(A.voice, "transcribe", return_value="слова") as t:
            self.assertEqual(self.read(b"any", "voice"), {"text": "слова"})
            self.assertEqual(self.read(b"OggS123"), {"text": "слова"})
            self.assertEqual(t.call_args[0][1], {"language": "ru", "voice": {"hint": "", "other": 1}})
            t.return_value = ""
            self.problem(b"x", "не слышно", "voice")
            for e, part in ((A.voice.ZaykaError("нет ffmpeg"), "текстом"), (subprocess.TimeoutExpired("whisper", 1), "длинная"),
                            (subprocess.CalledProcessError(1, "ffmpeg"), "текстом")):
                t.side_effect = e
                self.problem(b"x", part, "voice")
        self.assertEqual(CFG["voice"]["hint"], "Личное, Фамилия")

    # песочница

    def js(self, code, **kw):
        """Как если бы документ захватил программу разбора."""
        box = self.dir / "box"
        box.mkdir(exist_ok=True)
        (box / "own").write_text("СВОЙ")
        if not STRICT:
            try:
                A.run(A.OSASCRIPT, ["-l", "JavaScript", "-e", "1"], box)
            except A.Problem:
                self.skipTest("на этой macOS программа разбора не запускается")
        return A.run(A.OSASCRIPT, ["-l", "JavaScript", "-e", "ObjC.import('Foundation'); ObjC.import('stdlib');" + code], box, **kw)

    def test_sandbox_files(self):
        look = "var s=$.NSString.stringWithContentsOfFileEncodingError(%s, 4, $()); s.isNil() ? 'НЕТ' : ObjC.unwrap(s)"
        outside = self.dir / "outside"
        outside.write_text("ЧУЖОЙ")
        self.assertIn("СВОЙ", self.js(look % json.dumps(str(self.dir / "box/own"))))
        for p in __file__, outside, "/etc/passwd", f"/System/Volumes/Data{os.path.realpath(__file__)}":
            with self.subTest(p):
                self.assertTrue(Path(p).read_text())
                self.assertEqual(self.js(look % json.dumps(str(p))).strip(), "НЕТ")
        listing = "var s=$.NSFileManager.defaultManager.contentsOfDirectoryAtPathError(%s, $()); s.isNil() ? 'НЕТ' : 'ДА'"
        self.assertEqual([self.js(listing % json.dumps(str(p))).strip() for p in (self.dir / "box", Path.home())], ["ДА", "НЕТ"])
        write = "$('x').writeToFileAtomicallyEncodingError(%s, false, 4, $())"
        self.assertEqual([self.js(write % json.dumps(str(p))).strip() for p in (self.dir / "box/new", self.dir / "new")], ["true", "false"])
        self.assertFalse((self.dir / "new").exists())
        self.js(f"$.system('/usr/bin/touch {self.dir}/box/ran')")
        self.assertFalse((self.dir / "box/ran").exists())

    def test_sandbox_network(self):
        with socket.create_server(("127.0.0.1", 0)) as s:
            s.settimeout(10)
            code = f"ObjC.import('Foundation'); var u=$.NSURL.URLWithString('http://127.0.0.1:{s.getsockname()[1]}/');" \
                   "$.NSData.dataWithContentsOfURL(u).isNil()"
            p = subprocess.Popen([A.OSASCRIPT, "-l", "JavaScript", "-e", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                s.accept()[0].close()           # без песочницы тот же код соединяется
            except TimeoutError:
                if STRICT:
                    raise
                self.skipTest("на этой macOS сравнить не с чем")
            finally:
                p.kill()
                p.wait()
            s.settimeout(.2)
            while True:                         # могла быть и вторая попытка
                try:
                    s.accept()[0].close()
                except TimeoutError:
                    break
            self.assertEqual(self.js(code).strip(), "true")
            with self.assertRaises(TimeoutError):
                s.accept()

    def test_sandbox_limits(self):
        start = time.monotonic()
        with self.assertRaisesRegex(A.Problem, "тяжёлый"):
            self.js("while (true) {}", seconds=1)
        with self.assertRaisesRegex(A.Problem, "тяжёлый"):
            self.js("var a=[]; while (true) a.push($.NSMutableData.dataWithLength(1e6), new Array(1e5).fill(1.5))", memory=300_000_000)
        self.assertLess(time.monotonic() - start, 40)
        self.assertGreater(A.footprint(os.getpid()), 1_000_000)

    def test_result_is_not_a_link(self):
        (self.dir / "secret").write_text("x")
        (self.dir / "soft").symlink_to(self.dir / "secret")
        os.link(self.dir / "secret", self.dir / "hard")
        os.mkfifo(self.dir / "pipe")
        for name in "soft", "hard", "pipe":
            with self.subTest(name), self.assertRaises((OSError, A.Problem)):
                A.take(self.dir / name)


if __name__ == "__main__":
    unittest.main()
