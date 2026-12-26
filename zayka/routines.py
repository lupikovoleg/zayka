"""Регулярные дела: просьба владельца, которая выполняется сама по расписанию.

Дело идёт как обычная просьба владельца и с теми же правами, но своей дорожкой (lane='routine') и в новом разговоре: переписке
оно не мешает. Расписание в записи cron, её мозг знает без объяснений; словами для владельца он называет её сам."""
import calendar
import os
import re
import sys
import time

from . import config, permissions, persona, store

LANE = "routine"
MAX = 30                # столько дел
GAP = 15 * 60           # чаще нельзя: каждый запуск тратит подписку
KEEP = 30 * 86_400      # столько удалённое дело можно вернуть
FAILS = 3               # столько неудач подряд, и дело ждёт владельца
QUIET = ("ТИХО", "SILENT")
DAYS = {d: str(n) for n, d in enumerate("sun mon tue wed thu fri sat".split())}
MONTHS = {m: str(n) for n, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
USAGE = """zayka routine add "РАСПИСАНИЕ" "оно же словами" "что делать"    без последнего текст читается из stdin
zayka routine list
zayka routine when НОМЕР "РАСПИСАНИЕ" "оно же словами"
zayka routine text НОМЕР "что делать"
zayka routine now|pause|resume|remove НОМЕР
РАСПИСАНИЕ: пять полей cron (минуты часы день месяц день_недели, L вместо дня: последний день месяца) или один раз "ГГГГ-ММ-ДД ЧЧ:ММ"."""


def field(text, low, high, names=()):
    """Поле cron -> множество чисел. ValueError: не понято."""
    out = set()
    for part in text.lower().split(","):
        m = re.fullmatch(r"(\*|\w+)(?:-(\w+))?(?:/(\d{1,2}))?", part, re.A)
        if not m or m[1] == "*" and m[2]:
            raise ValueError(part)
        a, b = (int(dict(names).get(x, x)) if x and x != "*" else None for x in (m[1], m[2]))
        if a is None:
            a, b = low, high
        elif b is None:
            b = high if m[3] else a
        if not low <= a <= b <= high or m[3] and not int(m[3]):
            raise ValueError(part)
        out |= set(range(a, b + 1, int(m[3] or 1)))
    return out


def after(rule, now):
    """Ближайший запуск после now или None, если его больше не будет. ValueError: расписание не понято."""
    if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", rule):
        try:
            due = time.mktime(time.strptime(rule, "%Y-%m-%d %H:%M"))
        except OverflowError:
            raise ValueError(rule) from None
        return due if due > now else None
    minute, hour, day, month, week = rule.split()
    minutes, hours, months = field(minute, 0, 59), field(hour, 0, 23), field(month, 1, 12, MONTHS)
    last = day.upper() == "L"
    days, weeks = set() if last else field(day, 1, 31), {d % 7 for d in field(week, 0, 7, DAYS)}
    d = time.localtime(now)
    for n in range(366 * 8):        # 29 февраля может не быть восемь лет
        y, m, dom, *_, wday, _, _ = time.localtime(time.mktime((d.tm_year, d.tm_mon, d.tm_mday + n, 12, 0, 0, 0, 0, -1)))
        by_day = dom == calendar.monthrange(y, m)[1] if last else dom in days
        by_week = (wday + 1) % 7 in weeks
        # Как в cron: названы и число, и день недели, значит подходит любое из двух.
        if m not in months or not (by_day or by_week if day[0] != "*" and week[0] != "*" else by_day and by_week):
            continue
        for h in sorted(hours):
            for i in sorted(minutes):
                due = time.mktime((y, m, dom, h, i, 0, 0, 0, -1))
                if due > now and time.localtime(due)[3:5] == (h, i):       # часа, пропавшего при переводе стрелок, нет
                    return due
    return None


def check(rule):
    """Первый запуск. Непонятное, прошедшее и слишком частое не берём."""
    now = time.time()
    try:
        first = due = after(rule, now)
    except ValueError:
        sys.exit(f"расписание не понято\n{USAGE}")
    if not due:
        sys.exit("это время уже прошло или такого дня нет")
    for _ in range(30):
        following = after(rule, due)
        if not following:
            break
        if following - due < GAP:
            sys.exit(f"слишком часто: можно не чаще раза в {GAP // 60} минут")
        due = following
    return first


def clock(at):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))


def number(ext):
    return int(ext.split(":")[1])


# ---------- ядро ----------

def step(con):
    """Подошёл срок: дело встаёт в очередь. Пропущенное, пока Mac спал, выполняется один раз."""
    now = time.time()
    con.execute("BEGIN IMMEDIATE")
    with con:
        for rid, rule, text, due in con.execute("SELECT id,rule,text,next FROM routines WHERE state='on' AND next<=? ORDER BY next", (now,)).fetchall():
            if con.execute("SELECT 1 FROM inbox WHERE lane=? AND status IN ('new','running') AND ext_id LIKE ?", (LANE, f"routine:{rid}:%")).fetchone():
                continue        # прошлый запуск ещё идёт
            iid = store.enqueue(con, "telegram", f"routine:{rid}:{int(due * 1000)}", text)
            if iid:
                con.execute("UPDATE inbox SET lane=? WHERE id=?", (LANE, iid))
            following = after(rule, now)
            con.execute("UPDATE routines SET last=?, next=coalesce(?,next), state=? WHERE id=?", (now, following, "on" if following else "off", rid))


def about(con, ext):
    """(расписание словами, прошлый ответ, читал ли прошлый запуск чужое) для хода по этому делу."""
    words = con.execute("SELECT words FROM routines WHERE id=?", (number(ext),)).fetchone()
    last = con.execute("SELECT result, seen OR mixed FROM inbox WHERE status='done' AND result IS NOT NULL AND ext_id LIKE ? AND ext_id!=? "
                       "ORDER BY id DESC LIMIT 1", (f"routine:{number(ext)}:%", ext)).fetchone() or ("", 0)
    return (words[0] if words else "", *last)


def quiet(text):
    return re.sub(r"[^\w]", "", text).upper() in QUIET


def finished(con, cfg, ext, ok, why=""):
    """Итог запуска. Несколько неудач подряд: больше не повторяем впустую и говорим об этом."""
    rid = number(ext)
    con.execute("UPDATE routines SET fails=CASE WHEN ? THEN 0 ELSE fails+1 END, why=? WHERE id=?", (ok, "" if ok else why[:300], rid))
    row = con.execute("SELECT text FROM routines WHERE id=? AND state='on' AND fails>=?", (rid, FAILS)).fetchone()
    if row:
        con.execute("UPDATE routines SET state='paused' WHERE id=?", (rid,))
        store.notify(con, persona.t(cfg, "routine_failed", n=FAILS, text=permissions.soft(row[0], 200)),
                     [[persona.t(cfg, "routine_on"), f"r:on:{rid}"]], html=True)


def resume(con, rid):
    row = con.execute("SELECT rule FROM routines WHERE id=? AND state='paused'", (rid,)).fetchone()
    due = row and after(row[0], time.time())
    return bool(due) and con.execute("UPDATE routines SET state='on', fails=0, next=? WHERE id=?", (due, rid)).rowcount


def remove(con, rid):
    return con.execute("UPDATE routines SET state='off', gone=? WHERE id=? AND state!='off'", (time.time(), rid)).rowcount


def restore(con, rid):
    """Удалённое возвращается, а разовое, чей срок прошёл, ждёт на паузе нового времени."""
    row = con.execute("SELECT rule FROM routines WHERE id=? AND gone>?", (rid, time.time() - KEEP)).fetchone()
    if not row:
        return 0
    due = after(row[0], time.time())
    return con.execute("UPDATE routines SET state=?, gone=NULL, fails=0, next=coalesce(?,next) WHERE id=?", ("on" if due else "paused", due, rid)).rowcount


def press(con, cfg, arg):
    """Кнопки r:off:НОМЕР и r:on:НОМЕР. None: уже неактуально."""
    verb, _, rid = arg.partition(":")
    if not (rid.isascii() and rid.isdigit()) or verb not in ("on", "off"):
        return None
    done = (resume if verb == "on" else remove)(con, int(rid))
    return persona.t(cfg, "routine_back" if verb == "on" else "routine_gone") if done else None


def status(con, cfg):
    rows = con.execute("SELECT words,text,state FROM routines WHERE state!='off' ORDER BY id").fetchall()
    if not rows:
        return ""
    cut = lambda s, n: permissions.soft(" ".join(s.split()), n)
    return "\n".join([persona.t(cfg, "routine_status"), *(
        f"• {cut(w, 60)}: {cut(t, 80)}" + persona.t(cfg, "routine_paused") * (s == "paused") for w, t, s in rows)])


# ---------- команда ----------

def main(argv):
    con = store.connect()
    try:
        return run(con, argv)
    finally:
        con.close()


def run(con, argv):
    cmd, rest = argv[0] if argv else "", argv[1:]
    if cmd == "list" and not rest:
        rows = con.execute("SELECT id,rule,words,text,state,next,last FROM routines WHERE state!='off' ORDER BY id").fetchall()
        return print("\n".join(f"{i}. {w} [{r}]: {t}\n   " + ("на паузе" if s == "paused" else f"следующий раз {clock(n)}")
                               + (f", прошлый {clock(at)}" if at else "") for i, r, w, t, s, n, at in rows) or "Регулярных дел нет.")
    n = {"add": (2, 3), "when": (3,), "text": (1, 2), "now": (1,), "pause": (1,), "resume": (1,), "remove": (1,)}.get(cmd, ())
    if len(rest) not in n or cmd != "add" and not (rest[0].isascii() and rest[0].isdigit()):
        sys.exit(USAGE)
    owner(con)
    if cmd == "add":
        rule, words = " ".join(rest[0].split()), " ".join(rest[1].split())
        due, text = check(rule), body(rest[2:])
        if con.execute("SELECT count(*) FROM routines WHERE state!='off'").fetchone()[0] >= MAX:
            sys.exit(f"дел уже {MAX}, сначала убери лишнее")
        told = agreed(con, words, text)
        with con:
            rid = con.execute("INSERT INTO routines(rule,words,text,next,made) VALUES(?,?,?,?,?)", (rule, words, text, due, time.time())).lastrowid
            card(con, told, rid)
        return print(f"Дело {rid} записано, первый раз {clock(due)}.{TOLD * told}")
    rid = int(rest[0])
    row = con.execute("SELECT words,text FROM routines WHERE id=? AND state!='off'", (rid,)).fetchone()
    if not row:
        sys.exit("такого дела нет, номера покажет routine list")
    if cmd == "when":
        rule, words = " ".join(rest[1].split()), " ".join(rest[2].split())
        due, told = check(rule), agreed(con, words, row[1])
        with con:
            con.execute("UPDATE routines SET rule=?, words=?, next=? WHERE id=?", (rule, words, due, rid))
            card(con, told, rid)
        return print(f"Перенесено, следующий раз {clock(due)}.{TOLD * told}")
    if cmd == "text":
        text = body(rest[1:])
        told = agreed(con, row[0], text)
        with con:
            con.execute("UPDATE routines SET text=? WHERE id=?", (text, rid))
            card(con, told, rid)
        return print(f"Дело изменено.{TOLD * told}")
    with con:
        done = {"now": lambda: con.execute("UPDATE routines SET next=? WHERE id=? AND state='on'", (time.time(), rid)).rowcount,
                "pause": lambda: con.execute("UPDATE routines SET state='paused' WHERE id=? AND state='on'", (rid,)).rowcount,
                "resume": lambda: resume(con, rid), "remove": lambda: remove(con, rid)}[cmd]()
    if not done:
        sys.exit("дело уже в этом состоянии или на паузе, посмотри routine list")
    print({"now": "Начнётся через несколько секунд отдельно от этого разговора, ответ придёт владельцу сам.", "pause": "На паузе.",
           "resume": "Снова действует.", "remove": "Дело убрано."}[cmd])


TOLD = " Владельцу уже ушло сообщение с кнопкой отмены, не повторяй его."


def body(rest):
    text = (rest[0] if rest else sys.stdin.read()).strip()
    if not 3 <= len(text) <= 4000:
        sys.exit("нужно описание дела, до 4000 знаков")
    return text


def owner(con):
    """Заводит и меняет дела только владелец. Само дело новых не заводит: иначе прочитанное в нём письмо осталось бы навсегда."""
    from .brains import common
    common.owner_only(con)
    if con.execute("SELECT 1 FROM inbox WHERE turn=? AND lane=?", (os.environ.get("ZAYKA_TURN", ""), LANE)).fetchone():
        sys.exit("Из самого регулярного дела список дел не меняют. Предложи это владельцу в ответе.")


def agreed(con, words, text):
    """Нужна ли владельцу карточка с отменой: в разговоре есть чужой текст, и дело мог подсказать он."""
    from .brains import judge
    if judge.alone(con, f"Регулярное дело, {words}: {text}") is False:
        sys.exit(persona.t(config.load(), "alone_no"))
    return store.seen(con, os.environ.get("ZAYKA_TURN", ""))


def card(con, told, rid):
    if told:
        cfg = config.load()
        words, text, due = con.execute("SELECT words,text,next FROM routines WHERE id=?", (rid,)).fetchone()
        store.notify(con, persona.t(cfg, "routine_new", words=permissions.soft(words, 100), text=permissions.soft(text, 600),
                                    due=time.strftime("%d.%m %H:%M", time.localtime(due))),
                     [[persona.t(cfg, "routine_off"), f"r:off:{rid}"]], html=True)
