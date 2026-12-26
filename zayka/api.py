"""Общие интерфейсы ядра, мозгов и модулей. Менять только вместе с DESIGN.md."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol


API = 1      # версия договора с расширениями: растёт, только когда старые перестают работать


class ZaykaError(Exception):
    """Ошибка с текстом, который можно показать владельцу: без секретов и чужих писем."""


class NotLoggedIn(ZaykaError):
    pass


class Limit(ZaykaError):
    """Поставщик ИИ просит подождать: лимит подписки кончился или запросов слишком много."""


class Done(str):
    """Ответ on_button, после которого вопрос закрыт: вместо кнопок останется этот текст и, если нужна, ещё одна кнопка [подпись, data]."""
    def __new__(cls, text, button=None):
        self = super().__new__(cls, text)
        self.button = button
        return self


@dataclass
class PermissionAsk:
    tool: str            # «Bash», «Изменение файлов»
    body: str            # ровно то, что будет сделано
    why: str = ""        # слова самого мозга: им верим меньше
    cwd: str = ""
    key: str = ""        # одинаковый ключ в одном ходе означает то же действие: второй раз не спрашивать
    what: str = ""       # слова судьи простым языком: что произойдёт
    doubt: str = ""      # и почему об этом спрашиваем
    act: tuple = ()      # (вид, что): понятное zayka/grants.py действие. Пусто: только отдельный вопрос
    risk: str = ""       # оценка судьи, если такие действия можно разрешить до конца дела, иначе пусто
    facts: tuple = ()    # [(название, значение)]: кому, какой текст, какой файл. Берёт код, а не модель


# Возвращает "yes", "no" или "expired". Блокирует до ответа владельца.
AskPermission = Callable[[PermissionAsk], str]


@dataclass
class Result:
    text: str
    session_id: str | None
    tokens: int = 0      # потрачено за весь ход
    context: int = 0     # сколько занимает разговор сейчас. 0: неизвестно


class Brain(Protocol):
    name: str

    def run(self, text: str, session_id: str | None, *, system: str, workdir: Path,
            ask: AskPermission, cancelled: Callable[[], bool], turn: str = "", progress=None) -> Result:
        """Один ход разговора с инструментами. turn мозг передаёт своему процессу как ZAYKA_TURN, а не через os.environ:
        ходов бывает несколько сразу.
        progress(tool, note, text), если дан: чем мозг занят сейчас или уже написанная часть ответа. Бросает ZaykaError или NotLoggedIn."""

    def think(self, text: str, *, system: str, timeout: int = 180, images: list[bytes] = ()) -> Result:
        """Один ответ без инструментов, истории и доступа к файлам: для чужих текстов.
        images: сами картинки, PNG, JPEG, WEBP или GIF. Пути сюда не передают."""

    # Необязательно: compact(session_id, *, system, workdir, cancelled, keep) -> Result. Копия разговора, где прошлое заменено
    # выжимкой, под новым session_id. Прежний разговор остаётся целым.

    def check(self) -> str:
        """Короткое описание состояния входа. Бросает NotLoggedIn. Токены не тратит."""


@dataclass
class Step:
    """Повторяющаяся работа в своём потоке. run(con) получает собственное соединение с базой."""
    name: str
    run: Callable[[Any], None]
    pause: float
    alert_after: int | None = None   # после стольких сбоев подряд предупредить владельца
    alert_text: str = ""


@dataclass
class Context:
    """То, что ядро даёт модулю. Токена бота здесь нет намеренно."""
    home: Path
    config: dict                     # раздел config["modules"][имя]
    brain: Brain
    enqueue: Callable[..., int | None]   # (con, source, ext_id, text) -> id или None, если уже было
    # (con, text, buttons=None, html=False, about=None). about: внутри есть слова посторонних, а сама строка подскажет мозгу, где
    # подробности. Ответ владельца на такое сообщение не делает эти слова его словами.
    notify: Callable[..., None]
    log: Callable[[str], None]
    # Выбирает род в своих текстах: «Услышал{а|}». Чужой текст подставлять только после вызова.
    say: Callable[[str], str] = lambda text: text
    workdir: Path | None = None
    send_file: Callable[..., None] | None = None    # (con, path, photo=False): файл из рабочей папки
    # (con, path, instead=""): ogg/opus, mp3 или m4a. После отправки файл удаляется. Голосовые запрещены: ядро само
    # пришлёт то же звуковым файлом. Не ушло совсем: владелец получит текст instead.
    send_voice: Callable[..., None] | None = None
    # (con, имя) -> значение настройки из extension.json. Мозг меняет её в любой момент, поэтому читай перед каждым делом.
    setting: Callable[[Any, str], str] | None = None
    # (con, ext_id, text) -> id или None, если не взято. Тихое задание мозгу: свой новый разговор, только чтение, владелец о нём
    # ничего не видит. Итог приходит в on_result модуля.
    background: Callable[..., int | None] | None = None
    # telegram.Groups: send(chat, text, reply_to, thread), fetch(file_id), me(), typing(chat, thread), leave(chat)
    groups: Any = None
    bot_id: int = 0                  # номер самой Зайки в Telegram: по нему узнают её сообщения в группах


class Module(Protocol):
    """Модуль: пакет с функцией create(ctx: Context) -> Module."""
    name: str
    title: str
    schema: str                      # CREATE TABLE IF NOT EXISTS ..., таблицы с префиксом имени модуля

    def steps(self) -> list[Step]: ...
    def on_command(self, con, text: str) -> bool:
        """Сообщение владельца до мозга. True: обработано, мозг не нужен. Расширению обычно не нужен: слова понимает мозг, а он
        меняет настройки."""
    def on_button(self, con, verb: str, arg: str) -> str:       # или Done
        """Кнопка с callback_data «m:<имя модуля>:<verb>:<arg>». Возвращает всплывающий ответ."""
    def prompt(self) -> str:
        """Что мозг должен знать об этом модуле. Пустая строка: ничего."""
    def setup(self) -> None:
        """Настройка в терминале. Секреты вводит человек, через getpass."""
    def doctor(self) -> list[tuple[bool, str]]: ...
    # Необязательно: on_reply(con, text, source) -> bool. Перед отправкой ответа мозга (text это HTML), вне транзакции ядра и без commit.
    # True: модуль доставит сам. Всё прочее, сбой и дольше минуты: уйдёт обычный текст.
    # Необязательно: replies(con) -> bool, вместе с on_reply. True: ответ уйдёт не текстом, поэтому по мере написания его не показываем.
    # Необязательно: on_result(con, ext_id, text, tokens), внутри транзакции ядра и без commit. Итог background, ровно один раз.
    # text None: сбой, /stop, перезапуск или пролежало больше 6 часов. Писать ли владельцу, решает модуль.
    # Необязательно: on_outside(con, upd). Сообщение из группы, где сидит Зайка, или перемена её места там. Пишет посторонний, поэтому
    # в inbox эти слова не попадают. Внутри транзакции ядра, быстро и без сети. on_stop(con): владелец велел остановить всё.
    # Необязательно: status(con) -> str, строки модуля для /status. Ядро проверяет через getattr.
