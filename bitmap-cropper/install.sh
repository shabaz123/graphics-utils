#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'EOF'
Install Bitmap Cropper and add a Graphics menu launcher for your user.

Usage: bash install.sh [--prefix DIRECTORY] [--skip-dependencies]
       bash install.sh [DIRECTORY]

The default parent directory is /opt/dev/tools. The installer creates a
bitmap-cropper subdirectory there. If no directory is supplied, an interactive
terminal prompts for one. Run as yourself, not with sudo; the installer only
uses sudo for the system files or dependencies if necessary.

--skip-dependencies  Register and install files without checking GTK packages.
                     For packaging/testing or if you will install them yourself.
EOF
}

prefix=""
check_deps=1
while (($#)); do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --prefix) shift; [[ $# -gt 0 ]] || { usage >&2; exit 2; }; prefix="$1" ;;
        --skip-dependencies) check_deps=0 ;;
        --) shift; [[ $# -eq 1 ]] || { usage >&2; exit 2; }; prefix="$1"; break ;;
        -*) usage >&2; exit 2 ;;
        *) [[ -z "$prefix" ]] || { usage >&2; exit 2; }; prefix="$1" ;;
    esac
    shift
done

if [[ "$(id -u)" -eq 0 && -n "${SUDO_USER:-}" ]]; then
    echo "Please run this installer as your normal desktop user, without sudo." >&2
    exit 1
fi
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ -z "$prefix" ]]; then
    prefix="/opt/dev/tools"
    if [[ -t 0 ]]; then
        read -r -p "Installation parent directory [$prefix]: " entered
        [[ -z "$entered" ]] || prefix="$entered"
    fi
fi
if [[ "$prefix" == "~" ]]; then
    prefix="$HOME"
elif [[ "$prefix" == "~/"* ]]; then
    prefix="$HOME/${prefix:2}"
fi
prefix="$(realpath -m -- "$prefix")"
if [[ "$prefix" == *$'\n'* || "$prefix" == *$'\r'* || "$prefix" == *$'\t'* ||
      "$prefix" == *'"'* || "$prefix" == *'\'* || "$prefix" == *'%'* ||
      "$prefix" == *'$'* || "$prefix" == *'`'* ]]; then
    echo "Choose a directory without quotes, backslashes, control characters, percent, dollar or backtick characters." >&2
    exit 2
fi
target="$prefix/bitmap-cropper"
for file in bitmap_cropper.py bitmap-cropper bitmap-cropper.png uninstall.sh README.md; do
    [[ -f "$here/$file" ]] || { echo "Missing package file: $file" >&2; exit 1; }
done

deps_ok() {
    /usr/bin/python3 - <<'PY' >/dev/null 2>&1
import gi
gi.require_version("Gtk","3.0")
gi.require_foreign("cairo")
from gi.repository import Gtk, GdkPixbuf
import cairo
PY
}
if ((check_deps)) && ! deps_ok; then
    echo "The GTK3 Python dependencies are not installed."
    echo "Required packages: python3, python3-gi, python3-gi-cairo, python3-cairo, gir1.2-gtk-3.0"
    answer=""
    if [[ -t 0 ]]; then
        read -r -p "Install the required packages now using apt? [Y/n]: " answer
        if [[ -z "$answer" || "$answer" == [Yy] || "$answer" == [Yy][Ee][Ss] ]]; then
            sudo apt-get install python3 python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-3.0
        fi
    fi
    if ! deps_ok; then
        echo "Run this command, then run the installer again:" >&2
        echo "sudo apt install python3 python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-3.0" >&2
        exit 1
    fi
fi

if [[ -e "$target" && ! -d "$target" ]]; then
    echo "Cannot install: $target is not a directory." >&2
    exit 1
fi
if [[ -d "$target" && ! -f "$target/bitmap_cropper.py" && -n "$(ls -A -- "$target")" ]]; then
    echo "Refusing to install over an unrelated non-empty directory: $target" >&2
    exit 1
fi
if [[ -L "$target" ]]; then
    echo "Refusing to install into a symbolic-link application directory." >&2
    exit 1
fi
echo "Installing to $target"
priv=()
if ! mkdir -p -- "$target" 2>/dev/null || [[ ! -w "$target" ]]; then
    echo "Administrator permission is required to write this location."
    priv=(sudo)
    "${priv[@]}" install -d -m 0755 -- "$target"
fi

# When rerunning from an already-installed directory, files are already in place.
if [[ "$here" != "$target" ]]; then
    "${priv[@]}" install -m 0644 -- "$here/bitmap_cropper.py" "$here/bitmap-cropper.png" "$here/README.md" "$target/"
    "${priv[@]}" install -m 0755 -- "$here/bitmap-cropper" "$here/uninstall.sh" "$target/"
fi

data_home="${XDG_DATA_HOME:-$HOME/.local/share}"
desktop_dir="$data_home/applications"
mkdir -p -- "$desktop_dir"
desktop="$desktop_dir/bitmap-cropper.desktop"
tmp="$(mktemp "$desktop_dir/.bitmap-cropper.XXXXXX.desktop")"
trap 'rm -f -- "$tmp"' EXIT
cat > "$tmp" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Bitmap Cropper
Comment=Crop bitmap images with a live pixel magnifier
Exec="$target/bitmap-cropper" %f
Icon=$target/bitmap-cropper.png
Terminal=false
Categories=Graphics;2DGraphics;RasterGraphics;
MimeType=image/png;image/bmp;image/x-ms-bmp;image/jpeg;
StartupNotify=true
EOF
chmod 0644 "$tmp"
if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$tmp"
fi
mv -f -- "$tmp" "$desktop"
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$desktop_dir" 2>/dev/null || true
fi
echo
echo "Installed. Open Bitmap Cropper from the Graphics applications menu,"
echo "or launch it directly:"
printf '  %q\n' "$target/bitmap-cropper"
echo "Uninstall: bash \"$target/uninstall.sh\""
