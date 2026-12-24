"""Время событий: разобрать, показать, сравнить. Без базы и календаря.

«Когда» это {"day": "2026-12-25", "last": "2026-12-26"} для целых дней или {"start": сек, "end": сек, "zone": "Europe/London"}.
Пустая zone: пояс этого Mac."""
import re
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from ...api import ZaykaError

FORMAT = "Время нужно в виде ГГГГ-ММ-ДД ЧЧ:ММ, целый день: ГГГГ-ММ-ДД."
WEEK = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
CODES = {"SU": 1, "MO": 2, "TU": 3, "WE": 4, "TH": 5, "FR": 6, "SA": 7}     # как в EventKit
FREQ = ("DAILY", "WEEKLY", "MONTHLY", "YEARLY")
RULES = "day, week, month, year, workdays или правило iCalendar: 'FREQ=WEEKLY;BYDAY=TU,TH;UNTIL=20270131'"
DAY = 86_400


def zone(name):
    try:
        return ZoneInfo(name) if name else None
    except (ValueError, OSError, LookupError):
        raise ZaykaError("Такого часового пояса нет. Нужно имя вроде Europe/London.") from None


def at(stamp, name=""):
    """Местные дата и время, без пояса внутри."""
    return datetime.fromtimestamp(stamp, zone(name)).replace(tzinfo=None)


def stamp(moment, name=""):
    """Секунды. Час, который пропал при переводе часов, не сдвигаем молча."""
    tz = zone(name)
    try:
        got = moment.replace(tzinfo=tz).timestamp()
        same = at(got, name) == moment
    except (OverflowError, OSError, ValueError):
        raise ZaykaError(FORMAT) from None
    if not same:
        raise ZaykaError(f"В этот день часы переводят, времени {moment:%H:%M} не будет. Выбери другое.")
    return got


def read(text):
    """date или datetime."""
    text = " ".join(text.replace("T", " ").split())
    for form, kind in (("%Y-%m-%d", "date"), ("%Y-%m-%d %H:%M", "time")):
        try:
            got = datetime.strptime(text, form)
        except ValueError:
            continue
        if not 2000 <= got.year <= 2100:
            break
        return got.date() if kind == "date" else got
    raise ZaykaError(FORMAT)


def span(start, end=None, name=""):
    a = read(start)
    if not isinstance(a, datetime):
        b = read(end) if end else a
        if isinstance(b, datetime):
            raise ZaykaError("Начало целым днём, а конец со временем. Дай обоим время или обоим только дату.")
        if b < a:
            raise ZaykaError("Конец раньше начала.")
        return {"day": a.isoformat(), "last": b.isoformat()}
    first = stamp(a, name)
    if not end:
        return {"start": first, "end": first + 3600, "zone": name}
    if re.fullmatch(r"\d{1,2}:\d\d", end.strip()):      # только время: тот же день, а если уже прошло, следующий
        b = read(f"{a:%Y-%m-%d} {end.strip()}")
        b += timedelta(days=b <= a)
    else:
        b = read(end)
        if not isinstance(b, datetime):
            raise ZaykaError("У начала есть время, нужно и у конца.")
    last = stamp(b, name)
    if last <= first:
        raise ZaykaError("Конец раньше начала.")
    return {"start": first, "end": last, "zone": name}


def bounds(when):
    """(начало, конец) в секундах по часам этого Mac."""
    if "day" in when:
        a, b = date.fromisoformat(when["day"]), date.fromisoformat(when["last"]) + timedelta(days=1)
        return tuple(time.mktime((d.year, d.month, d.day, 0, 0, 0, 0, 0, -1)) for d in (a, b))
    return when["start"], when["end"]


def window(start, end, back, ahead):
    """Промежуток поиска: конец включительно, без дат от сегодня."""
    today = date.today()
    day = lambda text: (lambda d: d.date() if isinstance(d, datetime) else d)(read(text))
    a = day(start) if start else today - timedelta(days=back)
    b = day(end) if end else (a if start else today) + timedelta(days=ahead)
    if b < a or (b - a).days > 1100:
        raise ZaykaError("Промежуток от ранней даты к поздней и не длиннее трёх лет.")
    return bounds({"day": a.isoformat(), "last": b.isoformat()})


def equal(a, b):
    """То же время. Пояс не важен: 12:00 в Лондоне и 15:00 в Москве одно и то же."""
    if ("day" in a) != ("day" in b):
        return False
    return (a["day"], a["last"]) == (b["day"], b["last"]) if "day" in a else abs(a["start"] - b["start"]) < 60 and abs(a["end"] - b["end"]) < 60


def begins(a, b):
    return ("day" in a) == ("day" in b) and (a["day"] == b["day"] if "day" in a else abs(a["start"] - b["start"]) < 60)


def shift(whole, shown, new):
    """Время всей серии, если показанный день передвинули на new. Сдвигаем по часам на стене, а не по секундам."""
    if ("day" in shown) != ("day" in new):
        raise ZaykaError("Серию нельзя превратить из целых дней во время и обратно. Удали её и поставь новую.")
    if "day" in new:
        d = date.fromisoformat
        move, size = d(new["day"]) - d(shown["day"]), d(new["last"]) - d(new["day"])
        first = d(whole["day"]) + move
        return {"day": first.isoformat(), "last": (first + size).isoformat()}, move.days
    name = new["zone"]
    was, now = at(shown["start"], name), at(new["start"], name)
    first = stamp(at(whole["start"], name) + (now - was), name)
    return {"start": first, "end": first + new["end"] - new["start"], "zone": name}, (now.date() - was.date()).days


# ---------- повторы ----------

def rule(text, when):
    text = text.strip().upper().removeprefix("RRULE:")
    text = {"DAY": "FREQ=DAILY", "WEEK": "FREQ=WEEKLY", "MONTH": "FREQ=MONTHLY", "YEAR": "FREQ=YEARLY",
            "WORKDAYS": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"}.get(text, text)
    wrong = ZaykaError(f"Повтор не понят. Можно так: {RULES}")
    try:
        got = dict(x.split("=", 1) for x in text.split(";") if x)
        out = {"freq": FREQ.index(got.pop("FREQ")), "interval": int(got.pop("INTERVAL", 1)), "days": [], "month_days": []}
        for d in filter(None, got.pop("BYDAY", "").split(",")):
            m = re.fullmatch(r"([+-]?[1-5])?(\w\w)", d)
            out["days"].append([CODES[m[2]], int(m[1] or 0)])
        out["month_days"] = [int(d) for d in got.pop("BYMONTHDAY", "").split(",") if d]
        if "COUNT" in got:
            out["count"] = int(got.pop("COUNT"))
        if "UNTIL" in got:
            d = datetime.strptime(got.pop("UNTIL").replace("-", "")[:8], "%Y%m%d").date()
            out["until"] = bounds({"day": d.isoformat(), "last": d.isoformat()})[1] - 1
        got.pop("WKST", None)
    except (ValueError, KeyError, TypeError):
        raise wrong from None
    if got or not 1 <= out["interval"] <= 99 or not 1 <= out.get("count", 1) <= 999 or "count" in out and "until" in out \
            or any(not 1 <= abs(d) <= 31 for d in out["month_days"]) or out["month_days"] and out["freq"] != 2 \
            or out["days"] and out["freq"] not in (1, 2) or out["freq"] == 1 and any(n for _, n in out["days"]):
        raise wrong
    first = first_day(when)
    if out["freq"] == 1 and out["days"] and first.isoweekday() % 7 + 1 not in [d for d, _ in out["days"]]:
        raise ZaykaError(f"Начало приходится на {WEEK[first.weekday()]}, а в повторе этого дня нет. Начни с первого подходящего дня.")
    if out.get("until", float("inf")) < bounds(when)[0]:
        raise ZaykaError("Повторы кончаются раньше первого события.")
    return out


def first_day(when):
    return date.fromisoformat(when["day"]) if "day" in when else at(when["start"], when["zone"]).date()


def often(r):
    if not r:
        return "повторяется"
    names = {n: WEEK[(n + 5) % 7] for n in CODES.values()}
    unit = ("день", "неделю", "месяц", "год")[r["freq"]] if r["interval"] == 1 else ("дн.", "нед.", "мес.", "г.")[r["freq"]]
    out = ("каждую " if r["freq"] == 1 and r["interval"] == 1 else "каждый " if r["interval"] == 1 else f"раз в {r['interval']} ") + unit
    out += "".join([": " + ", ".join((f"{n}-й " if n > 0 else "последний " if n == -1 else f"{n}-й с конца " if n else "") + names[d] for d, n in r["days"])] * bool(r["days"]))
    out += f", числа: {', '.join(map(str, r['month_days']))}" if r["month_days"] else ""
    return out + (f", всего {r['count']}" if "count" in r else f", до {plain(at(r['until']).date())}" if "until" in r else "")


# ---------- показ ----------

def plain(d):
    return f"{WEEK[d.weekday()]} {d.day} {MONTHS[d.month - 1]}" + (f" {d.year}" if d.year != date.today().year else "")


def words(when):
    """«пт 25 декабря, 14:00–15:00»."""
    if "day" in when:
        a, b = date.fromisoformat(when["day"]), date.fromisoformat(when["last"])
        return f"{plain(a)}{f' – {plain(b)}' if b > a else ''}, весь день"
    a, b = at(when["start"]), at(when["end"])
    out = f"{plain(a)}, {a:%H:%M}–" + (f"{b:%H:%M}" if a.date() == b.date() else f"{plain(b)}, {b:%H:%M}")
    if when["zone"]:
        try:
            c, d = at(when["start"], when["zone"]), at(when["end"], when["zone"])
        except ZaykaError:      # пояс чужого события, которого мы не знаем
            return out
        if c != a:
            out += f" (по времени {when['zone']}: {f'{plain(c)}, ' if c.date() != a.date() else ''}{c:%H:%M}–{d:%H:%M})"
    return out
