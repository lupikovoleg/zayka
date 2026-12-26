#!/bin/bash
# Ставит код Зайки в ~/.local/share/zayka. Без sudo. Настройку и секреты не трогает.
#   bash install.sh           поставить
#   bash install.sh --check   только показать, чего не хватает
#   bash install.sh --force   заменить другую установленную версию без проверок zayka update
# Код выхода 3: не хватает нужной программы.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PREFIX="${ZAYKA_PREFIX:-$HOME/.local/share/zayka}"
BIN="${ZAYKA_BIN:-$HOME/.local/bin}"
CHECK="" FORCE=""
for arg in "$@"; do
  case "$arg" in
    --check) CHECK=1 ;;
    --force) FORCE=1 ;;
    *) sed -n '2,6p' "${BASH_SOURCE[0]}"; exit 2 ;;
  esac
done

say() { printf '%s\n' "$*"; }

find_python() {
  local p
  # Сначала имена без номера версии: они переживают обновление Python в Homebrew.
  for p in /opt/homebrew/bin/python3 /usr/local/bin/python3 python3 \
           python3.15 python3.14 python3.13 python3.12 python3.11; do
    p="$(command -v "$p" 2>/dev/null)" || continue
    # Без инструментов Apple /usr/bin/python3 это заглушка, которая открывает окно установки.
    if [ "$p" = /usr/bin/python3 ] && ! xcode-select -p >/dev/null 2>&1; then continue; fi
    if "$p" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
      printf '%s' "$p"; return 0
    fi
  done
  return 1
}

if [ "$(uname -s)" != Darwin ]; then say "Зайка работает только на macOS."; exit 1; fi
if [ "$(uname -m)" != arm64 ]; then say "Внимание: проверялась только на Apple Silicon."; fi

PY="${ZAYKA_PYTHON:-$(find_python || true)}"   # приложение приносит Python с собой
if [ -z "$PY" ] && [ -z "$CHECK" ]; then
  say "Нужен Python 3.11 или новее."
  if command -v brew >/dev/null 2>&1 && [ -t 0 ]; then
    read -r -p "Выполнить «brew install python»? [д/Н]: " answer
    case "$answer" in
      д|да|Д|Да|y|yes|Y) brew install python; PY="$(find_python || true)" ;;
    esac
  fi
fi

have() { if command -v "$1" >/dev/null 2>&1; then say "[есть] $2"; else say "[нет]  $2: $3"; fi; }
if [ -n "$PY" ]; then say "[есть] Python: $PY"; else say "[нет]  Python 3.11+: brew install python"; fi
if xcode-select -p >/dev/null 2>&1 || [ "$(command -v git)" != /usr/bin/git ]; then
  have git "git" "нужен, чтобы Зайка могла править свой код, xcode-select --install"
else say "[нет]  git: нужен, чтобы Зайка могла править свой код, xcode-select --install"; fi
have claude "Claude Code" "нужен, если выберешь Claude"
if command -v codex >/dev/null 2>&1 || [ -d /Applications/ChatGPT.app ] || [ -d /Applications/Codex.app ]; then
  say "[есть] Codex или приложение ChatGPT"
else say "[нет]  Codex: нужен, если выберешь его"; fi
have ffmpeg "ffmpeg" "для голосовых, brew install ffmpeg"
have whisper-cli "whisper-cli" "для голосовых, brew install whisper-cpp"
have plaud "plaud" "для диктофона Plaud, npm install -g @plaud-ai/cli"

if [ -n "$CHECK" ]; then [ -n "$PY" ] || exit 3; exit 0; fi
if [ -z "$PY" ]; then say "Поставь Python и запусти install.sh ещё раз."; exit 3; fi

VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$SRC/zayka/__init__.py")"
case "$VERSION" in ''|*[!0-9A-Za-z.-]*) say "Не удалось узнать версию."; exit 1 ;; esac

# Откуда брать обновления: адрес GitHub, из которого сделан этот клон.
URL="${ZAYKA_REPO:-$(git -C "$SRC" remote get-url origin 2>/dev/null || true)}"
URL="${URL/#git@github.com:/https://github.com/}"
case "$URL" in *'<'*|*'>'*|*OWNER*)
  say "В адресе репозитория заглушка вместо владельца: $URL"; exit 1 ;;
esac

mkdir -p "$PREFIX/versions" "$PREFIX/bin" "$BIN"
NEW="$(mktemp -d "$PREFIX/versions/.new-XXXXXX")"
trap 'rm -rf "$NEW"' EXIT
# Только код: чужие файлы, которые могли лежать рядом, не берём.
for item in zayka tests scripts skills .claude-plugin install.sh DESIGN.md INSTALL.md README.md README.en.md LICENSE; do
  if [ -e "$SRC/$item" ]; then cp -R "$SRC/$item" "$NEW/"; fi
done
find "$NEW" \( -name __pycache__ -o -name .DS_Store \) -prune -exec rm -rf {} +
PYTHONDONTWRITEBYTECODE=1 "$PY" "$NEW/zayka" help >/dev/null

TARGET="$PREFIX/versions/$VERSION"
if [ -e "$PREFIX/current/zayka/__init__.py" ]; then
  NOW="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$PREFIX/current/zayka/__init__.py")"
  case "$(readlink "$PREFIX/current")" in *+local.*)
    if [ -z "$FORCE" ]; then say "Стоит версия с местными правками. Обновляй командой zayka update: она их сохранит."; exit 1; fi ;;
  esac
  if [ "$NOW" != "$VERSION" ] && [ -z "$FORCE" ]; then
    say "Уже стоит версия $NOW. Обновляй командой zayka update: она проверит новую версию и сделает копию базы."
    exit 1
  fi
fi
if [ -e "$TARGET" ]; then
  if diff -rq -x __pycache__ "$NEW" "$TARGET" >/dev/null; then
    rm -rf "$NEW"
  else  # работающую версию на ходу не меняем, кладём рядом
    TARGET="$TARGET-local.$(date +%Y%m%d%H%M%S)"
    mv "$NEW" "$TARGET"
  fi
else
  mv "$NEW" "$TARGET"
fi
if [ -d "$TARGET" ]; then chmod 755 "$TARGET"; fi

printf '%s\n' "$PY" > "$PREFIX/python"
case "$URL" in
  https://*@*) say "В адресе репозитория есть пароль или токен, поэтому для обновлений его не беру." ;;
  https://*) printf '%s\n' "$URL" > "$PREFIX/source" ;;
  *) [ -e "$PREFIX/source" ] || say "Папка не из GitHub, поэтому обновления пока не настроены." ;;
esac

ZAYKA_PREFIX="$PREFIX" PYTHONPATH="$TARGET" "$PY" -P -c \
  'import sys; from pathlib import Path; from zayka.install import paths; paths.link(Path(sys.argv[1]))' "$TARGET"

cat > "$PREFIX/bin/zayka.tmp" <<EOF
#!/bin/bash
export ZAYKA_PREFIX=$(printf '%q' "$PREFIX")
CODE="\$ZAYKA_PREFIX/current"
# self работает кодом официальной версии: вернуться можно, даже если правленая не запускается.
if [ "\$1" = self ]; then CODE="\$(cd "\$CODE" && pwd -P)"; CODE="\${CODE%%+local.*}"; fi
exec "\$(cat "\$ZAYKA_PREFIX/python")" "\$CODE/zayka" "\$@"
EOF
chmod 755 "$PREFIX/bin/zayka.tmp"
mv -f "$PREFIX/bin/zayka.tmp" "$PREFIX/bin/zayka"

RUN="$PREFIX/bin/zayka"
if [ -L "$BIN/zayka" ] || [ ! -e "$BIN/zayka" ]; then
  ln -sfn "$PREFIX/bin/zayka" "$BIN/zayka"
  case ":$PATH:" in *":$BIN:"*) RUN=zayka ;; esac
else
  say "Файл $BIN/zayka уже занят, его не трогаю."
fi

say ""
say "Код версии $VERSION стоит в $TARGET"
say "Дальше человек сам, в обычном окне Терминала, запускает:"
say ""
say "  $RUN setup"
say ""
say "Там понадобятся секреты. В чат с ИИ их вставлять нельзя."
