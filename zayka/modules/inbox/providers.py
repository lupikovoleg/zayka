"""Почтовые серверы с готовыми настройками."""

# Сверено с официальной справкой 24.12.2026. spare: запасной адрес, у Яндекса он для входа не из России.
# domains: только названные в справке самого сервиса, по ним setup предлагает сервер. Остальное человек выбирает сам.
# brief и page: то же, что help, но коротко и с одной ссылкой, для приложения.
# login: какие имена пробовать при входе. {user} это часть адреса до @.
PROVIDERS = {
    "yandex": {
        "brief": "Нужен пароль приложения: создай его для почты и разреши доступ по IMAP в настройках Яндекс Почты. Новый пароль может заработать через 2–3 часа.",
        "page": "https://id.yandex.ru/security",
        "title": "Яндекс", "host": "imap.yandex.ru", "spare": "imap.ya.ru", "login": ["{email}"],
        "domains": ("yandex.ru", "ya.ru", "yandex.com", "yandex.by", "yandex.kz"),
        "help": "1. В настройках Яндекс Почты, раздел «Почтовые программы», разреши доступ по IMAP и пароли приложений.\n"
                "2. Создай пароль приложения для почты: https://id.yandex.ru/security, «Доступ к вашим данным», «Пароли приложений».\n"
                "Яндекс предупреждает, что новый пароль начинает действовать через 2–3 часа."},
    "gmail": {
        "brief": "Нужен пароль приложения Google. Он появляется, когда включена двухэтапная аутентификация.",
        "page": "https://myaccount.google.com/apppasswords",
        "title": "Gmail или почта домена в Google", "host": "imap.gmail.com", "login": ["{email}"],
        "domains": ("gmail.com",),
        "help": "1. Включи двухэтапную аутентификацию Google, без неё паролей приложений нет.\n"
                "2. Создай пароль приложения: https://myaccount.google.com/apppasswords"},
    "icloud": {
        "brief": "Нужен пароль приложения Apple: раздел «Вход и безопасность», «Пароли приложений».",
        "page": "https://account.apple.com",
        "title": "iCloud", "host": "imap.mail.me.com", "login": ["{user}", "{email}"],
        "domains": ("icloud.com", "me.com", "mac.com"),
        "help": "Создай пароль для приложения: https://account.apple.com,\n"
                "раздел «Вход в учетную запись и безопасность», «Пароли приложений»."},
    "mailru": {
        "brief": "Нужен пароль для внешнего приложения с полным доступом к почте. К ящику должен быть привязан телефон.",
        "page": "https://account.mail.ru/user/2-step-auth/passwords/",
        "title": "Mail.ru", "host": "imap.mail.ru", "login": ["{email}"],
        "domains": ("mail.ru", "inbox.ru", "list.ru", "bk.ru", "internet.ru"),
        "help": "Создай пароль для внешнего приложения с полным доступом к почте, к ящику должен быть привязан телефон:\n"
                "https://account.mail.ru/user/2-step-auth/passwords/"},
}


def guess(email):
    domain = email.rpartition("@")[2].lower()
    return next((k for k, p in PROVIDERS.items() if domain in p["domains"]), None)


def logins(provider, email):
    names = PROVIDERS[provider]["login"] if provider else ["{email}"]
    return [n.format(email=email, user=email.partition("@")[0]) for n in names]
