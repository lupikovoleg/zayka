"""Имя помощника в расшифровке: «Зайка, …», «эй, Сайка …», «Zaika …»."""
import re

GREETING = {"эй", "ей", "хей", "привет", "приветик", "алло", "ну", "так", "слушай", "окей", "ок", "hey", "hi", "hello", "ok", "okay"}
# Русское и латинское написание сводим к одному: распознавание пишет имя то так, то так.
LATIN = {**dict(zip("абвгдеёзийклмнопрстуфхцыэь", "abvgdeeziiklmnoprstufhcie'")),
         "ж": "zh", "ч": "ch", "ш": "sh", "щ": "sh", "ю": "iu", "я": "ia", "ъ": "'", "y": "i"}
ALIKE = [set(x) for x in ("zs", "bp", "dt", "gk", "vf", "ei", "ao")]  # эти звуки в начале слова путаются


def key(word):
    return "".join(LATIN.get(c, c) for c in word.lower()).replace("'", "")


def distance(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return row[-1]


def same(heard, name):
    """Короткое имя должно совпасть точно, в длинном прощаем букву или две. Первую меняем только на похожую по
    звуку: иначе «чайка» и «майка» сошли бы за «Зайку»."""
    a, b = key(heard), key(name)
    if not a or not b:
        return False
    size = len(re.sub(r"\W", "", name))
    slack = 0 if size <= 4 else 1 if size <= 8 else 2
    return a == b or (a[0] == b[0] or {a[0], b[0]} in ALIKE) and distance(a, b) <= slack


def taken(words, names):
    """Сколько первых слов занимает имя. 0: здесь не оно."""
    for name in names:
        parts = re.findall(r"\w+", name)
        if parts and len(words) >= len(parts) and same("".join(words[:len(parts)]), "".join(parts)):
            return len(parts)
    # имя могло распасться на два слова: «зай ка»
    return 2 if len(words) > 1 and len(words[1]) > 1 and any(key(words[0] + words[1]) == key(n) for n in names) else 0


def find(text, names):
    """Все места, где прозвучало имя: [(начало, конец)]."""
    words, out, n = list(re.finditer(r"\w+", text)), [], 0
    size = max([2, *(len(re.findall(r"\w+", name)) for name in names)])
    while n < len(words):
        took = taken([w[0] for w in words[n:n + size]], names)
        if took:
            out.append((words[n].start(), words[n + took - 1].end()))
        n += took or 1
    return out


def strip(text, names):
    """Команда без обращения в начале. None: начинается не с обращения."""
    rest, called = text, False
    for _ in range(6):          # «эй, зайка, зайка, …»
        words = list(re.finditer(r"\w+", rest))
        took = taken([w[0] for w in words], names)
        if took:
            called = True
        elif not called and words and words[0][0].lower() in GREETING:
            took = 1
        else:
            break
        rest = rest[words[took - 1].end():]
    return re.sub(r"^[\W_]+", "", rest).strip() if called else None
