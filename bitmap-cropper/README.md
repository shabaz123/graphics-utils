# Bitmap Cropper 1.0

A small, offline GTK 3 image cropper for Linux Mint, Ubuntu and other Debian-based
Linux desktops. This is a crop-only tool, not a full image editor.

## Installation

Extract this archive, open a terminal in the extracted `bitmap-cropper` folder,
and run:

    bash install.sh

Press Enter to accept the default parent directory of `/opt/dev/tools`, or type
another directory. The application will be installed in a `bitmap-cropper`
subdirectory (e.g. `/opt/dev/tools/bitmap-cropper`). The installer lets you use a
user-writable directory if you do not want to use sudo. You can also specify a
parent directory on the command line:

    bash install.sh --prefix "$HOME/.local/opt"

Run the installer as your normal desktop user, not with sudo. If needed it asks
for administrator permission to install files under /opt and offers to install
the GTK 3 Python dependencies with apt. No virtual environment, pip packages,
network service, or browser is required.

The program is registered for the current user in the **Graphics** applications
menu as **Bitmap Cropper**. If your desktop does not refresh immediately, search
for Bitmap Cropper in the menu or log out and back in. To launch directly:

    /opt/dev/tools/bitmap-cropper/bitmap-cropper

You can pass an image filename on the command line. The same installer can be
rerun to update the application. For manual dependency installation:

    sudo apt install python3 python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-3.0

## Workflow

1. **Open** or drag a PNG, BMP or JPEG file into the main image area.
2. The entire original image is visible, outlined by four crop edges. The
   retained region stays bright; the material to be removed is darkened.
3. Drag any edge independently. There is no aspect-ratio lock, and a crop can
   be as thin as one source pixel. The other three edges remain unchanged.
4. Moving the pointer over the overview updates the **Magnifier**. The pixel
   grid and crosshair show precisely where you are. Use the 4×–32× selector to
   choose magnification.
5. To work with the zoomed view, click an area of the overview (away from the
   edge), or press **Space** while pointing at it. This locks the magnifier.
   Then drag an edge directly inside the magnifier. Click **Lock** or press
   Space with an image view focused to resume following the overview cursor.
6. Under **Trim from each edge (pixels)**, type exact numbers of source pixels
   to remove from each edge. Click a side name to select it and centre that
   edge in the magnifier. For example, enter 2 next to Top to remove exactly
   two rows of pixels, or select Top and press Down twice. The active edge is
   cyan; the other edges are amber. The numeric crop dimensions are live.
7. With an image view focused, use Left/Right for the left or right edge and
   Up/Down for the top or bottom edge. Shift moves 10 pixels at a time.
   **Reset crop** restores the four edges to the original image boundary.

All crop coordinates are pixel boundaries, not physical measurements. Right
and bottom are exclusive boundaries; the number of retained pixels is exactly
the difference between the two boundaries. The numeric boxes report *trim
amounts* from the corresponding original edge, not absolute coordinates.

## Saving and copying

- **Save As** (Ctrl+Shift+S) exports the cropped pixels to a new filename. The
  original and the editable selection stay open. The extension determines
  the output format; PNG is the default. Existing files require confirmation.
- **Overwrite** (Ctrl+S) permanently replaces the original with the crop, after
  confirmation. The resulting cropped image is reopened for further editing.
  Files are encoded to a temporary file before replacement, so an encoding
  failure will not truncate the original.
- **Copy** (Ctrl+C outside a number-entry field) puts the actual cropped bitmap
  on the graphical desktop clipboard. Paste it into a compatible application.
  Depending on the clipboard manager and target app, keep Bitmap Cropper open
  until you have pasted; the clipboard manager may or may not retain images
  after the app exits.
- PNG is recommended for transparent or pixel-perfect images. PNG preserves alpha transparency. JPEG is lossy and is saved at quality 95;
  JPEG and BMP save transparent areas onto white after explicit confirmation.
  Metadata such as EXIF is not guaranteed to be retained. Embedded orientation
  is applied on opening.

The program operates only on local files and does not upload any images.

## Uninstalling

For the default installation:

    bash /opt/dev/tools/bitmap-cropper/uninstall.sh

If a different parent directory was chosen, substitute that path. The script
removes the program's known installed files and the user's matching menu
launcher. It does not remove your image files or any unrelated files.

## Source and tests

The complete Python and shell source is included. To run the crop geometry,
pixel, format, and headless rendering tests from the extracted directory:

    /usr/bin/python3 -m unittest -v test_bitmap_cropper

The graphics application itself needs a graphical GTK3 desktop and the
python3-gi-cairo dependency. Clipboard persistence varies by desktop.
