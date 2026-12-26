#!/bin/bash
# Собирает Зайка.app в app/build. release кладёт внутрь и Python, чтобы на чистом Mac ничего не ставить.
# Подпись: ZAYKA_SIGN="Developer ID Application: …", без неё своя, только для этого Mac.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
MODE="${1:-release}"
PY="cpython-3.13.18+20261215-aarch64-apple-darwin-install_only_stripped.tar.gz"
PY_SUM=d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8
swift build -c "$MODE" --arch arm64 2>&1 | grep -E "error:|Build" | grep -v "macro expansion" | sort -u | tail -30
OUT="build/Зайка.app"; RES="$OUT/Contents/Resources"; rm -rf "$OUT"; mkdir -p "$OUT/Contents/MacOS" "$RES/core"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' ../zayka/__init__.py)"
sed "s/VERSION/$VERSION/" Info.plist > "$OUT/Contents/Info.plist"
cp "$(swift build -c "$MODE" --arch arm64 --show-bin-path)/Zayka" "$OUT/Contents/MacOS/Zayka"
# SwiftPM пишет в программу версию SDK по нижней границе (26.0), и новая macOS показывает её в старом виде, без стекла. Ставим настоящую.
vtool -set-build-version macos 26.0 "$(xcrun --sdk macosx --show-sdk-version)" -replace -output "$OUT/Contents/MacOS/Zayka" "$OUT/Contents/MacOS/Zayka" 2>/dev/null
# Отладочные метки хранят путь к папке сборки, а в нём имя пользователя.
if [ "$MODE" = release ]; then strip -S -x "$OUT/Contents/MacOS/Zayka" 2>/dev/null; fi
cp -R Resources/* "$RES/"
xcrun actool Zayka.icon --compile "$RES" --app-icon Zayka --platform macosx --minimum-deployment-target 26.0 --target-device mac --output-partial-info-plist build/icon.plist >/dev/null
for item in zayka tests scripts skills .claude-plugin install.sh DESIGN.md INSTALL.md README.md README.en.md LICENSE; do
  rsync -a --exclude __pycache__ --exclude .DS_Store "../$item" "$RES/core/"
done
SIGN=(codesign --force -s "${ZAYKA_SIGN:--}")
if [ -n "${ZAYKA_SIGN:-}" ]; then SIGN+=(--options runtime --timestamp); fi
sign() {    # сервер меток времени Apple иногда не отвечает: пробуем ещё, а потом говорим, в чём дело
  local n; for n in 1 2 3 4 5; do "${SIGN[@]}" "$@" 2>build/sign.log && return; sleep "$n"; done
  cat build/sign.log >&2; return 1
}
if [ "$MODE" = release ]; then
  mkdir -p build/cache
  if [ ! -f "build/cache/$PY" ]; then
    curl -fsSL -o "build/cache/$PY.part" "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/${PY/+/%2B}"
    mv "build/cache/$PY.part" "build/cache/$PY"
  fi
  echo "$PY_SUM  build/cache/$PY" | shasum -a 256 -c - >/dev/null
  tar -xzf "build/cache/$PY" -C "$RES"
  rm -rf "$RES/python/include" "$RES/python/share" "$RES"/python/lib/{tcl*,tk*,itcl*,thread*,libtcl*,libtk*,pkgconfig} "$RES"/python/lib/python3*/{test,idlelib,tkinter,turtledemo,ensurepip,site-packages} "$RES"/python/lib/python3*/lib-dynload/_tkinter*
  find "$RES/python" -name __pycache__ -type d -prune -exec rm -rf {} +
  # Готовый байт-код: без него каждый запуск компилировал бы всё заново, это лишняя секунда.
  "$RES/python/bin/python3" -m compileall -q -j 4 --invalidation-mode unchecked-hash "$RES"/python/lib/python3.13 >/dev/null || true
  "$RES/python/bin/python3" -m compileall -q --invalidation-mode checked-hash "$RES/core/zayka" >/dev/null    # свой код Зайка умеет править, поэтому сверяем с исходником
  find "$RES/python" -type f \( -name "*.so" -o -name "*.dylib" -o -perm +111 \) -print0 | while IFS= read -r -d '' f; do
    if file -b "$f" | grep -q Mach-O; then sign "$f"; fi
  done
fi
sign --entitlements entitlements.plist "$OUT"
codesign --verify --deep --strict "$OUT"
echo "$PWD/$OUT"
