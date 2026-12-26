#!/bin/bash
# Собирает Зайка-X.Y.Z.dmg для выпуска: сборка, подпись, проверка Apple. Ничего не публикует.
# ZAYKA_SIGN="Developer ID Application: …"   ZAYKA_NOTARY=имя профиля notarytool (xcrun notarytool store-credentials)
# Без ZAYKA_NOTARY получится файл для проверки у себя: у других он не откроется, и обновление его не возьмёт.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
: "${ZAYKA_SIGN:?нужна подпись Developer ID}"
bash build.sh release >/dev/null
APP="build/Зайка.app"
if /usr/bin/grep -rqF "$HOME/" "$APP"; then echo "внутри приложения остался путь к твоей папке" >&2; exit 1; fi
VERSION="$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$APP/Contents/Info.plist")"
OUT="build/Zayka-$VERSION.dmg"
notarize() {    # сервер Apple иногда не отвечает: пробуем ещё
  local n; for n in 1 2 3 4; do xcrun notarytool submit "$1" --keychain-profile "$ZAYKA_NOTARY" --wait && return; sleep $((n * 10)); done; return 1
}
if [ -n "${ZAYKA_NOTARY:-}" ]; then
  ditto -c -k --keepParent "$APP" build/app.zip
  notarize build/app.zip; xcrun stapler staple "$APP"; rm build/app.zip
fi
STAGE="$(mktemp -d)"; trap 'rm -rf "$STAGE"' EXIT
ditto "$APP" "$STAGE/Зайка.app"; ln -s /Applications "$STAGE/Программы"
rm -f "$OUT"; hdiutil create -quiet -volname "Зайка" -srcfolder "$STAGE" -format ULFO "$OUT"
for n in 1 2 3 4 5 6; do codesign --force --timestamp -s "$ZAYKA_SIGN" "$OUT" && break; [ "$n" = 6 ] && exit 1; sleep $((n * 3)); done    # сервер меток времени тоже иногда молчит
if [ -n "${ZAYKA_NOTARY:-}" ]; then notarize "$OUT"; xcrun stapler staple "$OUT"; spctl -a -t open --context context:primary-signature -v "$OUT"; fi
echo "$PWD/$OUT"
