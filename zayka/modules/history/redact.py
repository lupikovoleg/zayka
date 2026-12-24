"""Скрытие секретов при выводе. Это сетка, а не гарантия: необычный пароль в обычной фразе она пропустит."""
import re

MARK = "[скрыто]"
WORDS = (r"(?:password|passwd|passphrase|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|authorization|"
         r"credential|cookie|парол|токен|секрет|ключ)")
RULES = [(re.compile(p, f), r) for p, f, r in (
    (r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S, MARK),
    (r"(://[^\s/:@]{1,200}:)[^\s/@]{1,200}@", 0, rf"\1{MARK}@"),
    (r"\b(Bearer|Basic)\s+[\w.~+/=-]{8,}", re.I, rf"\1 {MARK}"),
    (r"\b(?:sk|pk|rk)[-_][\w-]{16,}", 0, MARK),
    (r"\b(?:gh[pousr]_|github_pat_|glpat-|npm_|hf_|ya29\.|AIza|xox[a-z]-|xapp-)[\w.-]{16,}", 0, MARK),
    (r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", 0, MARK),
    (r"\beyJ[\w-]{8,}\.[\w.-]+", 0, MARK),
    (r"\b\d{6,12}:[\w-]{30,}", 0, MARK),  # токен бота Telegram
    # пароль: …, API_KEY=…, "token": "…"
    (rf"({WORDS}[\w-]{{0,20}}\\?[\"']?\s{{0,5}}(?:=>|[:=]|\bэто\b|\bis\b)\s{{0,5}})(\\?[\"'])(?:(?!\2).){{1,500}}\2", re.I,
     rf"\1\2{MARK}\2"),
    (rf"({WORDS}[\w-]{{0,20}}\\?[\"']?\s{{0,5}}(?:=>|[:=]|\bэто\b|\bis\b)\s{{0,5}})(?!\[скрыто|(?:Bearer|Basic) )[^\s\"',;]{{3,}}",
     re.I, rf"\1{MARK}"),
    (rf"(--?{WORDS}[\w-]{{0,20}}\s+)(?!\[скрыто)[^\s-]\S*", re.I, rf"\1{MARK}"),
    (rf"({WORDS}[\w-]{{0,3}}\s+)(?=[^\s\"',;]*\d)[^\s\"',;]{{6,}}", re.I, rf"\1{MARK}"),
    # длинная мешанина из букв обоих регистров и цифр либо длинное шестнадцатеричное число
    (r"(?<![\w+=-])(?=[\w+=-]*\d)(?=[\w+=-]*[a-z])(?=[\w+=-]*[A-Z])[\w+=-]{32,}", re.A, MARK),
    (r"(?<!\w)[0-9a-fA-F]{48,}(?!\w)", 0, MARK),
)]
CONTROL = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")


def redact(text):
    text = CONTROL.sub("", text)
    for rule, repl in RULES:
        text = rule.sub(repl, text)
    return text
