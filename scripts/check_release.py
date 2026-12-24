#!/usr/bin/env python3
"""Проверка перед публикацией: ключи, личные пути и почта в файлах, во всей истории git и в подписях commit.

  python3 scripts/check_release.py [--words ФАЙЛ]

--words: файл вне репозитория, по слову на строку (имя, домен, название компании): их тоже быть не должно.
Имя пользователя этого Mac и имя компьютера проверяются всегда. Найденное печатается скрытым.
Нужен только git. Выдуманный пример в тесте можно разрешить: его отпечаток вписать в scripts/release_allow.txt.
Код выхода 0: можно выпускать. Поиск по образцам ловит не всё, просмотра глазами он не заменяет."""
import argparse
import getpass
import hashlib
import json
import platform
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KINDS = {
    "ключ": re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY|\b(?:sk|pk|rk)[-_][\w-]{16,}|\bgh[a-z]_\w{20,}|github_pat_\w{20,}|glpat-[\w-]{15,}"
        r"|\bxox[a-z]-[\w-]{10,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bAIza[\w-]{30,}|\beyJ[\w-]{10,}\.[\w-]{10,}"
        r"|\b\d{6,12}:[\w-]{35}\b|://[^/\s:@{}]+:[^/\s@{}]{3,}@"
        r"|(?i:password|passwd|secret|token|api_?(?:key|hash))[\"']?\s*[:=]\s*[\"'][!-&(-~]{12,}[\"']"),
    "личный путь": re.compile(r"/(?:Users|home)/(?!Shared\b)[A-Za-z][\w.-]*|-Users-[A-Za-z]\w*"),
    "почта": re.compile(r"[A-Za-z0-9][\w.+-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"),
}
SAFE_MAIL = re.compile(r".*@(?:[\w-]+\.)*(?:example\.(?:com|org|net)|example|test|invalid)|noreply@anthropic\.com"
                       r"|(?:[\w.+\[\]-]+@users\.)?noreply@?\.?github\.com|[\w.+\[\]-]+@users\.noreply\.github\.com|git@github\.com")
PLACEHOLDER = re.compile(r"github\.com/(?:<[^>]*>|OWNER)/|marketplace add '?(?:<[^>]*>|OWNER)/")
PLACES = ("README.md", "README.en.md", "INSTALL.md", ".claude-plugin/plugin.json", ".claude-plugin/marketplace.json")


def git(*args, stdin=None):
    return subprocess.run(["git", "-C", str(ROOT), *args], input=stdin, capture_output=True, check=True).stdout


def mark(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def allowed():
    path = ROOT / "scripts/release_allow.txt"
    return {line.split()[0] for line in path.read_text().splitlines() if line.strip() and line[0] != "#"} if path.exists() else set()


def own_words(extra=()):
    words = {getpass.getuser(), platform.node().split(".")[0], *extra}
    return re.compile("|".join(re.escape(w) for w in words if len(w) >= 4) or r"(?!)", re.I)


def scan(text, words, ok):
    """[(строка, вид, показ)]. Само найденное не печатаем."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        for kind, rule in [*KINDS.items(), ("личное слово", words)]:
            for m in rule.finditer(line):
                got = m[0]
                if mark(got) in ok or kind == "почта" and SAFE_MAIL.fullmatch(got):
                    continue
                out.append((n, kind, f"{got[:3]}… ({len(got)} знаков), отпечаток {mark(got)}"))
    return out


def files():
    """Всё, что попадёт в commit: уже учтённое и новое, кроме .gitignore."""
    for name in sorted(set(git("ls-files", "-co", "--exclude-standard", "-z").decode().split("\0"))):
        p = ROOT / name
        if name and p.is_file():
            yield name, p.read_text("utf-8", "replace")


def history():
    """Содержимое всех версий всех файлов, их имена, подписи и сообщения commit и тегов."""
    seen = {}
    for line in git("rev-list", "--all", "--objects").decode("utf-8", "replace").splitlines():
        sha, _, name = line.partition(" ")
        seen.setdefault(sha, name)
    for line in git("for-each-ref", "--format=%(objectname)", "refs/tags").decode().split():
        seen.setdefault(line, "тег")
    data, at = git("cat-file", "--batch", stdin="".join(f"{s}\n" for s in seen).encode()), 0
    while at < len(data):
        end = data.index(b"\n", at)
        sha, kind, size = data[at:end].decode().split()
        body, at = data[end + 1:end + 1 + int(size)], end + int(size) + 2
        if kind == "tree":  # двоичный: имена проверяем отдельно
            yield f"история {sha[:10]}, имя", seen[sha]
        else:  # у commit и тега внутри автор, почта и сообщение
            yield f"история {sha[:10]} {seen[sha] or kind}", body.decode("utf-8", "replace")


def placeholders():
    return [n for n in PLACES if (ROOT / n).exists() and PLACEHOLDER.search((ROOT / n).read_text())]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--words", type=Path)
    a = p.parse_args(argv)
    extra = [w.strip() for w in a.words.read_text().splitlines() if w.strip()] if a.words else ()
    words, ok, bad = own_words(extra), allowed(), 0
    for source in (files(), history()):
        for name, text in source:
            for n, kind, show in scan(f"{name}\n{text}" if name.startswith("история") else text, words, ok):
                bad += 1
                print(f"{name}:{n}: {kind}: {show}")
    who = sorted(set(git("log", "--all", "--format=%an <%ae>%n%cn <%ce>").decode("utf-8", "replace").splitlines())) \
        if git("rev-list", "--all", "--max-count=1") else []
    print("Авторы commit, их увидят все:", ", ".join(who) or "commit пока нет")
    for name in placeholders():
        bad += 1
        print(f"{name}: заглушка вместо владельца репозитория")
    if not any(ROOT.glob("LICENSE*")):
        bad += 1
        print("нет файла LICENSE")
    code = re.search(r'"([^"]+)"', (ROOT / "zayka/__init__.py").read_text().split("__version__")[1])[1]
    if json.loads((ROOT / ".claude-plugin/plugin.json").read_text())["version"] != code:
        bad += 1
        print("версии в plugin.json и zayka/__init__.py различаются")
    print("Можно выпускать." if not bad else f"Выпускать нельзя, находок: {bad}.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
