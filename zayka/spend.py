"""Сколько токенов ушло: одна строка на день, занятие и модель. Ни текстов, ни номеров просьб здесь нет.
Записывает сам мозг, один раз на запуск. Учёт никогда не мешает работе: не записалось, значит, не записалось."""
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar

from . import config

KEEP = 400              # дней
KINDS = ("input", "cache_write", "cache_read", "output")
_what = ContextVar("spend", default="other")


@contextmanager
def on(what):
    """На что идёт расход внутри этого блока. Своё у каждого потока."""
    mark = _what.set(what)
    try:
        yield
    finally:
        _what.reset(mark)


class Named:
    """Мозг, расход которого идёт на счёт модуля."""
    def __init__(self, brain, what):
        self._brain, self._what = brain, what

    def __getattr__(self, name):
        return getattr(self._brain, name)

    def think(self, *a, **kw):
        with on(self._what):
            return self._brain.think(*a, **kw)


def add(brain, link, used, ok=True):
    """used: {модель: {input, cache_write, cache_read, output, usd}}. Запуск засчитываем модели, которая прочитала больше всех."""
    try:
        clean = {str(m)[:200]: {k: v if isinstance(v := u.get(k), int) and v > 0 else 0 for k in KINDS} | {"usd": u.get("usd")} for m, u in used.items()}
        clean = {m: u for m, u in clean.items() if any(u[k] for k in KINDS)}
        db = config.home() / "zayka.db"
        if not clean or not db.exists():
            return
        main, now = max(clean, key=lambda m: sum(clean[m][k] for k in KINDS)), time.time()
        with closing(sqlite3.connect(db, timeout=2)) as con, con:
            for m, u in clean.items():
                con.execute("INSERT INTO spend(day,what,brain,link,model,runs,failed,input,cache_write,cache_read,output,usd) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                            "ON CONFLICT DO UPDATE SET runs=runs+excluded.runs, failed=failed+excluded.failed, input=input+excluded.input, "
                            "cache_write=cache_write+excluded.cache_write, cache_read=cache_read+excluded.cache_read, output=output+excluded.output, "
                            "usd=CASE WHEN usd IS NULL THEN excluded.usd ELSE usd+coalesce(excluded.usd,0) END",
                            (day(now), _what.get(), brain, link, m, int(m == main), int(m == main and not ok), *(u[k] for k in KINDS), u["usd"]))
            con.execute("DELETE FROM spend WHERE day<?", (day(now - KEEP * 86400),))
    except Exception as e:
        from .telegram import log
        log(f"учёт расхода: {type(e).__name__}")


def day(at):
    return time.strftime("%Y-%m-%d", time.localtime(at))


def report(con, days):
    """Расход за последние days дней, считая сегодняшний. Дни без расхода после начала учёта тоже есть, с нулями."""
    t = time.localtime()
    noon = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 12, 0, 0, 0, 0, -1))
    since = con.execute("SELECT min(day) FROM spend").fetchone()[0]
    all_days = [d for n in range(days - 1, -1, -1) if since and (d := day(noon - n * 86400)) >= since]
    first, sums = all_days[0] if all_days else "9999", ",".join(f"sum({k})" for k in (*KINDS, "runs", "failed"))

    def rows(by):
        return [dict(zip((*by.split(","), *KINDS, "runs", "failed"), r)) for r in con.execute(f"SELECT {by},{sums} FROM spend WHERE day>=? GROUP BY {by}", (first,))]
    got = {r["day"]: r for r in rows("day")}
    blank = dict.fromkeys((*KINDS, "runs", "failed"), 0)
    old = con.execute("SELECT sum(tokens),min(created) FROM inbox WHERE tokens>0 AND created<?",
                      (time.mktime(time.strptime(since, "%Y-%m-%d")) if since else time.time() + 1,)).fetchone()
    return {"since": since or "", "days": [got.get(d) or {"day": d, **blank} for d in all_days], "uses": rows("what"), "models": rows("brain,model"),
            "links": sorted(r[0] for r in con.execute("SELECT DISTINCT link FROM spend WHERE day>=?", (first,))),
            "usd": con.execute("SELECT sum(usd) FROM spend WHERE day>=?", (first,)).fetchone()[0], "old": old[0] or 0, "old_from": old[1] or 0}
