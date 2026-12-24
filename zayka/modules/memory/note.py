"""Заметка: файл Markdown с заголовком, как в памяти Claude Code."""
import json
import re
import unicodedata
from dataclasses import dataclass

TYPES = ("user", "feedback", "project", "reference")    # как в памяти Claude Code


@dataclass
class Note:
    name: str
    about: str
    body: str
    type: str = "project"
    origin: str = ""        # откуда импортирована: чтобы не показывать ещё и источник

    def full(self):
        return self.body if self.body.startswith(self.about) else f"{self.about}\n{self.body}"

    def dump(self):
        return (f"---\nname: {json.dumps(self.name, ensure_ascii=False)}\n"
                f"description: {json.dumps(self.about, ensure_ascii=False)}\n"
                f"metadata:\n  type: {self.type}\n"
                + (f"  origin: {json.dumps(self.origin, ensure_ascii=False)}\n" if self.origin else "")
                + f"---\n\n{self.body}\n")


def plain(text):
    """Без знаков, которых не видно: ими прячут указания. Больше одной пустой строки подряд тоже не нужно."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    text = "".join(c for c in text if c == "\n" or unicodedata.category(c)[0] != "C"
                   and c not in "\u115f\u1160\u2800\u3164\uffa0\u034f" and not 0xFE00 <= ord(c) <= 0xFE0F
                   and not 0xE0100 <= ord(c) <= 0xE01EF)
    return re.sub(r"\n[^\S\n]*(?:\n[^\S\n]*)+\n", "\n\n", text)


def one_line(text, limit=200):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def scalar(value):
    value = value.strip()
    if value[:1] == '"':
        try:
            return str(json.loads(value))
        except ValueError:
            pass
    return value[1:-1].replace("''", "'") if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"" else value


def parse(text, name):
    """Заметка с заголовком YAML, как в Claude Code, или простой Markdown. Полный YAML здесь не нужен."""
    head = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", text := plain(text), re.S)
    meta, key, depth = {}, None, 0
    for line in head[1].split("\n") if head else ():
        indent = len(line) - len(line.lstrip())
        if key and indent > depth and meta[key]:        # продолжение длинного значения
            meta[key] += " " + line.strip()
        elif m := re.match(r"\s*([\w-]+):\s*(.*)$", line):
            key, depth = m[1], indent
            meta[key] = m[2].strip()
    meta = {k: scalar(re.sub(r"^[>|][+-]?\s+", "", v)) for k, v in meta.items()}
    body = (text[head.end():] if head else text).strip()
    first = next((x.strip("#*- \t") for x in body.split("\n") if x.strip("#*- \t")), "")
    return Note(meta.get("name") or name, one_line(meta.get("description") or first), body,
                meta["type"] if meta.get("type") in TYPES else "project", meta.get("origin", ""))
