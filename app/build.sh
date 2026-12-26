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
# Распознавание голосовых: одна программа без зависимостей, чтобы человеку не понадобился Homebrew.
whisper() {
  local v=1.9.2 sum=a6abd064fcca8b85e794d205abf328c522e9451db43a3eadc178b883b7d0e9cd dir; dir="$PWD/build/cache/whisper-$v"
  if [ ! -x "$dir/bin/whisper-cli" ]; then
    rm -rf "$dir"; mkdir -p "$dir/src"
    curl -fsSL --retry 5 --retry-all-errors -o "$dir/src.tgz" "https://github.com/ggml-org/whisper.cpp/archive/refs/tags/v$v.tar.gz"
    echo "$sum  $dir/src.tgz" | shasum -a 256 -c - >/dev/null
    tar -xzf "$dir/src.tgz" -C "$dir/src" --strip-components 1
    local map="-ffile-prefix-map=$dir/src=."
    cmake -S "$dir/src" -B "$dir/make" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DCMAKE_OSX_ARCHITECTURES=arm64 -DCMAKE_OSX_DEPLOYMENT_TARGET=26.0 \
      -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DGGML_METAL_EMBED_LIBRARY=ON -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF -DWHISPER_SDL2=OFF \
      -DCMAKE_C_FLAGS="$map" -DCMAKE_CXX_FLAGS="$map" >"$dir/log" 2>&1
    cmake --build "$dir/make" --target whisper-cli -j 6 >>"$dir/log" 2>&1 || { tail -20 "$dir/log" >&2; return 1; }
    mkdir -p "$dir/bin"; cp "$dir/make/bin/whisper-cli" "$dir/bin/"; strip -S -x "$dir/bin/whisper-cli" 2>/dev/null
  fi
  cp "$dir/bin/whisper-cli" "$1/bin/"; cp "$dir/src/LICENSE" "$1/bin/whisper-LICENSE.txt"
}
if [ "$MODE" = release ]; then
  mkdir -p build/cache
  if [ ! -f "build/cache/$PY" ]; then
    curl -fsSL -o "build/cache/$PY.part" "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/${PY/+/%2B}"
    mv "build/cache/$PY.part" "build/cache/$PY"
  fi
  echo "$PY_SUM  build/cache/$PY" | shasum -a 256 -c - >/dev/null
  tar -xzf "build/cache/$PY" -C "$RES"
  rm -rf "$RES/python/include" "$RES/python/share" "$RES"/python/lib/{tcl*,tk*,itcl*,thread*,libtcl*,libtk*,pkgconfig} "$RES"/python/lib/python3*/{test,idlelib,tkinter,turtledemo,site-packages} "$RES"/python/lib/python3*/lib-dynload/_tkinter*
  find "$RES/python" -name __pycache__ -type d -prune -exec rm -rf {} +
  whisper "$RES/python"
  # Программа для Календаря: на чистом Mac собрать её нечем. Лежит рядом с Python и уходит в ту же папку, что и он.
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$RES/core" "$RES/python/bin/python3" - "$RES/python/calendar" <<'EOF'
import sys
from pathlib import Path
from zayka.modules.calendar import app
box = Path(sys.argv[1])
app.make(box / app.bundle().name, "-target", "arm64-apple-macos26.0")
(box / "source").write_text(app.fingerprint())
EOF
  # Готовый байт-код: без него каждый запуск компилировал бы всё заново, это лишняя секунда.
  "$RES/python/bin/python3" -m compileall -q -j 4 --invalidation-mode unchecked-hash "$RES"/python/lib/python3.13 >/dev/null || true
  "$RES/python/bin/python3" -m compileall -q --invalidation-mode checked-hash "$RES/core/zayka" >/dev/null    # свой код Зайка умеет править, поэтому сверяем с исходником
  find "$RES/python" -type f \( -name "*.so" -o -name "*.dylib" -o -perm +111 \) -print0 | while IFS= read -r -d '' f; do
    if [[ "$f" != */calendar/* ]] && file -b "$f" | grep -q Mach-O; then sign "$f"; fi
  done
  # Та же строка, что и у собранной на месте: на ней держится доступ, который человек уже дал.
  sign --identifier zayka.calendar '-r=designated => identifier "zayka.calendar"' --entitlements calendar.plist "$RES"/python/calendar/*.app
fi
sign --entitlements entitlements.plist "$OUT"
codesign --verify --deep --strict "$OUT"
echo "$PWD/$OUT"
