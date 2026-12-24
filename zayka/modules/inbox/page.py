"""Видимый текст HTML-письма. Скрытое от глаз не должен читать и мозг: там прячут указания для него."""
import re
from html.parser import HTMLParser

MAX_HTML = 2_000_000
VOID = set("area base br col embed hr img input link meta source track wbr".split())
QUIET = {"script", "style", "title", "template", "noscript"}    # это не текст письма, говорить о нём незачем
BLOCK = set("address article blockquote body center dd div dl dt fieldset footer form h1 h2 h3 h4 h5 h6 header hr html li "
            "main ol p pre section table tbody td tfoot th thead tr ul".split())
# Незакрытые теги, которые браузер закрывает сам при появлении таких.
CLOSES = {"li": {"li"}, "td": {"td", "th"}, "th": {"td", "th"}, "tr": {"td", "th", "tr"}, "dd": {"dd", "dt"},
          "dt": {"dd", "dt"}, "option": {"option"}}
ZERO = {"px": 2, "pt": 2, "": .01, "em": .1, "rem": .1, "%": 5}  # мельче этого не видно


def declared(style):
    out = {}
    for part in re.sub(r"/\*.*?\*/", "", style or "", flags=re.S).split(";"):
        key, _, value = part.partition(":")
        out[key.strip().lower()] = value.replace("!important", "").strip().lower()
    return out


def number(value):
    m = re.fullmatch(r"(-?\d*\.?\d+)\s*([a-z%]*)", value or "")
    return (float(m[1]), m[2]) if m else (None, "")


def tiny(value):
    n, unit = number(value)
    return n is not None and n < ZERO.get(unit, .1)


def gone(css):
    """Элемент не виден вместе со всем содержимым."""
    opacity = number(css.get("opacity"))[0]
    clipped = css.get("overflow", "").startswith("hidden") and any(
        number(css.get(k))[0] == 0 for k in ("height", "max-height", "width", "max-width"))
    away = any((number(css.get(k))[0] or 0) <= -500 for k in ("text-indent", "left", "top", "margin-left", "margin-top"))
    return (css.get("display") == "none" or css.get("visibility") in ("hidden", "collapse") or clipped or away
            or opacity is not None and opacity < .05)


def rules(page):
    """Простые правила из <style>: тег, .класс, #имя. Содержимое @media пропускаем: оно для других экранов."""
    out = []
    for sheet in re.findall(r"(?is)<style\b[^>]*>(.*?)</style", page):
        depth, flat, skip = 0, [], 0
        for piece in re.split(r"([{}])", re.sub(r"/\*.*?\*/", "", sheet, flags=re.S)):
            if piece == "{":
                depth += 1
                if not skip and flat and flat[-1].strip().startswith("@"):
                    flat.pop()
                    skip = depth
            if not skip:
                flat.append(piece)
            if piece == "}":
                if skip == depth:
                    skip = 0
                depth = max(0, depth - 1)
        for names, body in re.findall(r"([^{}]+)\{([^{}]*)\}", "".join(flat)):
            css = declared(body)
            for name in names.split(","):
                m = re.fullmatch(r"([\w-]*)(?:([.#])([\w-]+))?", name.strip())
                if m and m[0]:
                    out.append((m[1].lower(), m[2], m[3], css))
    return out


class Page(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.rules, self.stack, self.out, self.hidden = rules(page), [], [], False
        self.feed(page)
        self.close()

    def css(self, tag, attrs):
        classes, out = (attrs.get("class") or "").split(), {}
        for name, kind, value, body in self.rules:
            if name in ("", tag) and (not kind or (value in classes if kind == "." else value == attrs.get("id"))):
                out.update(body)
        return {**out, **declared(attrs.get("style"))}

    def handle_starttag(self, tag, attrs):
        self.out.append(" ")
        if tag in VOID:
            return
        closes = CLOSES.get(tag, set()) | ({"p"} if tag in BLOCK else set())
        while self.stack and self.stack[-1][0] in closes:
            self.stack.pop()
        attrs = dict(attrs)
        css = self.css(tag, attrs)
        _, quiet, off, small, faint = self.stack[-1] if self.stack else ("", False, False, False, False)
        if "font-size" in css:                      # вложенный элемент может вернуть обычный размер и цвет
            small = tiny(css["font-size"])
        if "color" in css:
            back = css.get("background-color") or css.get("background")
            faint = css["color"] in ("transparent", back) or bool(re.fullmatch(r"rgba\(.*,\s*0?\.?0+\)", css["color"]))
        self.stack.append((tag, quiet or tag in QUIET, off or "hidden" in attrs or gone(css), small, faint))

    def handle_startendtag(self, tag, attrs):       # <div/> в HTML это открытый <div>
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        self.out.append(" ")
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return
            if self.stack[i][0] in BLOCK and tag not in BLOCK:
                return                              # </b> не закрывает блок, внутри которого стоит

    def handle_data(self, data):
        _, quiet, *bad = self.stack[-1] if self.stack else ("", False)
        if quiet:
            return
        if any(bad):
            self.hidden = self.hidden or bool(re.search(r"\w", data))
        else:
            self.out.append(data)


def visible(page):
    """(текст, был ли скрытый)."""
    p = Page(page[:MAX_HTML])
    return "".join(p.out), p.hidden
