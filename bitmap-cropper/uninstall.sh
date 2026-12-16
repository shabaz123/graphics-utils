#!/usr/bin/env bash
set -euo pipefail
target="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
[[ "$(basename -- "$target")" == "bitmap-cropper" && -f "$target/bitmap_cropper.py" ]] ||
    { echo "Run this from the installed bitmap-cropper directory." >&2; exit 1; }
if [[ "$(id -u)" -eq 0 && -n "${SUDO_USER:-}" ]]; then
    echo "Run as your usual desktop user, not with sudo." >&2; exit 1
fi
if [[ "${1:-}" != "--yes" ]]; then
    read -r -p "Remove Bitmap Cropper from $target? [y/N]: " answer
    [[ "$answer" == [Yy] || "$answer" == [Yy][Ee][Ss] ]] || exit 0
fi
priv=()
[[ -w "$target" ]] || priv=(sudo)
"${priv[@]}" rm -f -- "$target/bitmap_cropper.py" "$target/bitmap-cropper" \
    "$target/bitmap-cropper.png" "$target/README.md" "$target/uninstall.sh"
if ! "${priv[@]}" rmdir -- "$target" 2>/dev/null; then
    echo "The installation directory contains other files; it has been left in place."
fi
desktop_dir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
desktop="$desktop_dir/bitmap-cropper.desktop"
if [[ -f "$desktop" ]] && grep -Fxq "Exec=\"$target/bitmap-cropper\" %f" "$desktop"; then
    rm -f -- "$desktop"
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$desktop_dir" 2>/dev/null || true
    fi
fi
echo "Bitmap Cropper removed."
