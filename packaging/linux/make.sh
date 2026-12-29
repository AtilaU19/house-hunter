#!/usr/bin/env bash
# From the repository folder, after `pyinstaller packaging/house-hunter.spec`:
# puts dist/House Hunter in one file that runs on most distributions.
set -euo pipefail

fetch() { # url sha256 file
  curl -sSfL -o "$3" "$1"
  echo "$2  $3" | sha256sum -c --quiet
}

mkdir -p build
fetch https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage \
  ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0 build/appimagetool
fetch https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64 \
  2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d build/runtime
chmod +x build/appimagetool

dir=build/AppDir
rm -rf "$dir"
mkdir "$dir"
cp -r "dist/House Hunter" "$dir/program"
cp dist/third-party-licenses.txt "$dir/program/"
cp packaging/house-hunter.png "$dir/house-hunter.png"
cat > "$dir/house-hunter.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=House Hunter
Exec=AppRun
Icon=house-hunter
Categories=Office;
DESKTOP
cat > "$dir/AppRun" <<'RUN'
#!/bin/sh
here=$(dirname "$(readlink -f "$0")")
exec "$here/program/HouseHunter" "$@"
RUN
chmod +x "$dir/AppRun"

ARCH=x86_64 build/appimagetool --appimage-extract-and-run --no-appstream \
  --runtime-file build/runtime "$dir" dist/House-Hunter-x86_64.AppImage
