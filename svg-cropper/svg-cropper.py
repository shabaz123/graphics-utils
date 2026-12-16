#!/usr/bin/python3
"""SVG Cropper — a small, native GTK utility for exporting selected SVG regions."""
import ctypes as C
import ctypes.util
import json
import math
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET

MAX_EXPORT = 2000
MAX_PREVIEW = 1400
MAX_FILE = 32 * 1024 * 1024
MAX_ZOOM = 64
APP_NAME = "SVG Cropper"


def fit_size(width, height, limit):
    if not (math.isfinite(width) and math.isfinite(height) and width > 0 and height > 0):
        raise ValueError("Invalid SVG dimensions or crop.")
    s = limit / max(width, height)
    return max(1, round(width*s)), max(1, round(height*s))


def output_size(crop, value, axis):
    w, h = crop[2:]
    value = max(1, min(MAX_EXPORT, int(value)))
    if axis == 0:
        width = min(value, MAX_EXPORT, max(1, math.floor(MAX_EXPORT*w/h)))
        return width, max(1, min(MAX_EXPORT, round(width*h/w)))
    height = min(value, MAX_EXPORT, max(1, math.floor(MAX_EXPORT*h/w)))
    return max(1, min(MAX_EXPORT, round(height*w/h))), height


def within(rect, doc):
    x, y, w, h = rect
    dw, dh = doc
    w = max(min(w, dw), dw/MAX_ZOOM/1000)
    h = max(min(h, dh), dh/MAX_ZOOM/1000)
    return max(0, min(x, dw-w)), max(0, min(y, dh-h)), w, h


def svg_worker(src, dst, request):
    # Set process-wide limits BEFORE loading or rendering SVG. GTK is not imported
    # in this separate process. A failed/expensive render cannot freeze the UI.
    resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (15, 16))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64*1024**2, 64*1024**2))
    if Path(src).stat().st_size > MAX_FILE:
        raise ValueError("SVG exceeds the 32 MiB input limit.")
    rsvg = C.CDLL(ctypes.util.find_library("rsvg-2") or "librsvg-2.so.2")
    cairo = C.CDLL(ctypes.util.find_library("cairo") or "libcairo.so.2")
    gobj = C.CDLL(ctypes.util.find_library("gobject-2.0") or "libgobject-2.0.so.0")
    glib = C.CDLL(ctypes.util.find_library("glib-2.0") or "libglib-2.0.so.0")
    ptr, dbl, integer = C.c_void_p, C.c_double, C.c_int

    class Rectangle(C.Structure):
        _fields_ = [(k, dbl) for k in ("x", "y", "width", "height")]

    class GError(C.Structure):
        _fields_ = [("domain", C.c_uint), ("code", integer), ("message", C.c_char_p)]

    def bind(lib, name, restype, *argtypes):
        f = getattr(lib, name)
        f.restype, f.argtypes = restype, argtypes
        return f

    def err_text(err, fallback):
        if not err.value:
            return fallback
        result = C.cast(err, C.POINTER(GError)).contents.message.decode("utf-8", "replace")
        bind(glib, "g_error_free", None, ptr)(err)
        return result

    err = ptr()
    new = bind(rsvg, "rsvg_handle_new_from_file", ptr, C.c_char_p, C.POINTER(ptr))
    h = new(os.fsencode(src), C.byref(err))
    if not h:
        raise ValueError(err_text(err, "Cannot open SVG."))
    unref = bind(gobj, "g_object_unref", None, ptr)
    surface = cr = None
    try:
        dwidth, dheight = dbl(), dbl()
        intrinsic = bind(rsvg, "rsvg_handle_get_intrinsic_size_in_pixels", integer,
                         ptr, C.POINTER(dbl), C.POINTER(dbl))
        bind(rsvg, "rsvg_handle_set_dpi", None, ptr, dbl)(h, 96.0)
        if intrinsic(h, C.byref(dwidth), C.byref(dheight)):
            doc = (dwidth.value, dheight.value)
        else:
            # ViewBox-only SVG files have no intrinsic CSS-pixel size.
            root = next(ET.iterparse(src, events=("start",)))[1]
            vals = root.get("viewBox", "").replace(",", " ").split()
            if len(vals) != 4:
                raise ValueError("SVG has no usable dimensions or viewBox.")
            doc = tuple(map(float, vals[2:]))
        if not all(math.isfinite(x) and 0 < x <= 10_000_000 for x in doc):
            raise ValueError("SVG dimensions are invalid or too large.")
        rect = tuple(request.get("rect") or (0, 0, *doc))
        if len(rect) != 4 or not all(math.isfinite(x) for x in rect):
            raise ValueError("Invalid crop.")
        x, y, w, height = rect
        if x < 0 or y < 0 or w <= 0 or height <= 0 or x+w > doc[0]+1e-6 or y+height > doc[1]+1e-6:
            raise ValueError("Crop is outside the SVG.")
        if request.get("preview"):
            ow, oh = fit_size(w, height, MAX_PREVIEW)
        else:
            ow, oh = request["size"]
            if not all(type(n) is int and 1 <= n <= MAX_EXPORT for n in (ow, oh)):
                raise ValueError("Output must be between 1 and 2000 pixels per side.")
        surface = bind(cairo, "cairo_image_surface_create", ptr, integer, integer, integer)(0, ow, oh)
        status = bind(cairo, "cairo_surface_status", integer, ptr)
        if status(surface):
            raise RuntimeError("Cannot allocate output image.")
        cr = bind(cairo, "cairo_create", ptr, ptr)(surface)
        if request.get("white", True):
            bind(cairo, "cairo_set_source_rgb", None, ptr, dbl, dbl, dbl)(cr, 1, 1, 1)
            bind(cairo, "cairo_paint", None, ptr)(cr)
        # Render the original vector document directly into the bounded crop surface.
        # No full-size raster, no bitmap enlargement, no unbounded zoom cache.
        bind(cairo, "cairo_scale", None, ptr, dbl, dbl)(cr, ow/w, oh/height)
        bind(cairo, "cairo_translate", None, ptr, dbl, dbl)(cr, -x, -y)
        viewport = Rectangle(0, 0, *doc)
        render = bind(rsvg, "rsvg_handle_render_document", integer, ptr, ptr,
                      C.POINTER(Rectangle), C.POINTER(ptr))
        err = ptr()
        if not render(h, cr, C.byref(viewport), C.byref(err)):
            raise RuntimeError(err_text(err, "SVG render failed."))
        if bind(cairo, "cairo_status", integer, ptr)(cr):
            raise RuntimeError("Cairo encountered a rendering error.")
        if bind(cairo, "cairo_surface_write_to_png", integer, ptr, C.c_char_p)(surface, os.fsencode(dst)):
            raise RuntimeError("PNG could not be written.")
        print(json.dumps({"doc": doc, "rect": rect, "size": [ow, oh]}))
    finally:
        if cr:
            bind(cairo, "cairo_destroy", None, ptr)(cr)
        if surface:
            bind(cairo, "cairo_surface_destroy", None, ptr)(surface)
        unref(h)


def install():
    if os.geteuid() == 0:
        raise OSError("Run the installer as your normal desktop user, not sudo.")
    root = Path("/opt/dev/tools/svg-cropper")
    root.mkdir(parents=True, exist_ok=True)
    target = root / "svg-cropper.py"
    if Path(__file__).resolve() != target.resolve():
        shutil.copyfile(__file__, target)
    target.chmod(0o755)
    bin_dir = root.parent / "bin"
    bin_dir.mkdir(exist_ok=True)
    launcher = bin_dir / "svg-cropper"
    if not launcher.exists() and not launcher.is_symlink():
        launcher.symlink_to(target)
    elif launcher.resolve() != target.resolve():
        print(f"Existing {launcher} left unchanged.")
    desktop_dir = Path.home() / ".local/share/applications"
    desktop_dir.mkdir(parents=True, exist_ok=True)
    desktop = desktop_dir / "svg-cropper.desktop"
    desktop.write_text(
        "[Desktop Entry]\nType=Application\nName=SVG Cropper\n"
        "Comment=Crop SVG schematics and export PNG images\n"
        f"Exec=/usr/bin/python3 {target} %f\n"
        "Icon=applications-graphics\nTerminal=false\n"
        "Categories=Graphics;2DGraphics;\nMimeType=image/svg+xml;\nStartupNotify=true\n"
    )
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", str(desktop_dir)], check=False)
    print(f"Installed {target}\nMenu entry: SVG Cropper (Graphics).\n"
          "In Thunar: right-click an SVG > Open With > SVG Cropper.")


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--worker":
    try:
        svg_worker(sys.argv[2], sys.argv[3], json.loads(sys.argv[4]))
    except Exception as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
if __name__ == "__main__" and sys.argv[1:] == ["--install"]:
    try:
        install()
    except OSError as e:
        sys.exit(f"Install failed: {e}. Run as your normal user; ensure /opt/dev is writable.")
    sys.exit(0)

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gtk, Gdk, GdkPixbuf, GLib, Pango
import cairo
try:
    gi.require_foreign("cairo")
except ImportError:
    sys.exit("Install the GTK Cairo bridge: sudo apt install python3-gi-cairo")


class Cropper(Gtk.Window):
    def __init__(self):
        super().__init__(title=APP_NAME)
        self.set_default_size(1120, 730)
        self.set_size_request(720, 460)
        self.file = self.doc = self.view = self.crop = self.pixbuf = None
        self.drag = self.pan = None
        self.busy = False
        self.updating = False
        self.worker = None
        self.closed = False
        self.temp = tempfile.TemporaryDirectory(prefix="svg-cropper-")
        self.connect("delete-event", self.on_close)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(outer)
        toolbar = Gtk.Box(spacing=6, margin=10)
        outer.pack_start(toolbar, False, False, 0)
        self.open_button = self.button(toolbar, "Open SVG…", self.open_dialog, "document-open")
        self.fit_button = self.button(toolbar, "Fit page", lambda *_: self.fit())
        self.minus_button = self.button(toolbar, "−", lambda *_: self.zoom(1.5))
        self.plus_button = self.button(toolbar, "+", lambda *_: self.zoom(1/1.5))
        self.zoom_button = self.button(toolbar, "Zoom to selection", lambda *_: self.zoom_selection())
        self.clear_button = self.button(toolbar, "Reset crop", lambda *_: self.reset_crop())
        self.file_label = Gtk.Label(label="No SVG open", xalign=0)
        self.file_label.set_ellipsize(Pango.EllipsizeMode.END)
        toolbar.pack_start(self.file_label, True, True, 8)

        body = Gtk.Box(spacing=0)
        outer.pack_start(body, True, True, 0)
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_hexpand(True)
        self.canvas.set_vexpand(True)
        self.canvas.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                               Gdk.EventMask.POINTER_MOTION_MASK)
        self.canvas.connect("draw", self.draw)
        self.canvas.connect("button-press-event", self.press)
        self.canvas.connect("motion-notify-event", self.motion)
        self.canvas.connect("button-release-event", self.release)
        body.pack_start(self.canvas, True, True, 0)
        body.pack_start(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), False, False, 0)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=13, margin=16)
        side.set_size_request(255, -1)
        body.pack_start(side, False, False, 0)
        heading = Gtk.Label(xalign=0)
        heading.set_markup("<b>PNG export</b>")
        side.pack_start(heading, False, False, 0)
        self.crop_label = Gtk.Label(label="Open an SVG to begin.", xalign=0)
        self.crop_label.set_line_wrap(True)
        side.pack_start(self.crop_label, False, False, 0)
        grid = Gtk.Grid(column_spacing=10, row_spacing=10)
        side.pack_start(grid, False, False, 0)
        self.width = Gtk.SpinButton.new_with_range(1, MAX_EXPORT, 1)
        self.height = Gtk.SpinButton.new_with_range(1, MAX_EXPORT, 1)
        for i, (name, spinner) in enumerate((("Width (px)", self.width), ("Height (px)", self.height))):
            grid.attach(Gtk.Label(label=name, xalign=0), 0, i, 1, 1)
            grid.attach(spinner, 1, i, 1, 1)
            spinner.set_numeric(True)
            spinner.connect("value-changed", self.resize_output, i)
        tip = Gtk.Label(label="Aspect ratio preserved\nMaximum 2000 × 2000 px", xalign=0)
        tip.get_style_context().add_class("dim-label")
        side.pack_start(tip, False, False, 0)
        self.transparent = Gtk.CheckButton(label="Transparent background")
        side.pack_start(self.transparent, False, False, 0)
        self.export_button = Gtk.Button(label="Export PNG…")
        self.export_button.get_style_context().add_class("suggested-action")
        self.export_button.connect("clicked", self.export_dialog)
        side.pack_start(self.export_button, False, False, 4)
        side.pack_start(Gtk.Separator(), False, False, 4)
        guide = Gtk.Label(label="Drag across the schematic to select a region.\n\n"
                                "Right-drag or middle-drag to pan when zoomed.\n\n"
                                "Export renders the selected vector area directly, not a screenshot.",
                          xalign=0)
        guide.set_line_wrap(True)
        guide.get_style_context().add_class("dim-label")
        side.pack_start(guide, False, False, 0)
        self.status = Gtk.Label(label="Open an SVG.", xalign=0, margin=10)
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        outer.pack_start(Gtk.Separator(), False, False, 0)
        outer.pack_start(self.status, False, False, 0)
        self.controls()

    @staticmethod
    def button(parent, label, cb, icon=None):
        b = Gtk.Button(label=label)
        if icon:
            b.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
            b.set_always_show_image(True)
        b.connect("clicked", cb)
        parent.pack_start(b, False, False, 0)
        return b

    def controls(self):
        ready = bool(self.doc) and not self.busy
        for button in (self.fit_button, self.minus_button, self.plus_button, self.zoom_button,
                       self.clear_button, self.export_button, self.width, self.height, self.transparent):
            button.set_sensitive(ready)
        self.open_button.set_sensitive(not self.busy)

    def on_close(self, *_):
        self.closed = True
        if self.worker:
            try:
                self.worker.kill()
            except OSError:
                pass
        Gtk.main_quit()
        return False

    def set_status(self, message):
        self.status.set_text(message)

    def error(self, title, details):
        self.set_status(title)
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.ERROR,
                                buttons=Gtk.ButtonsType.CLOSE, text=title)
        dlg.format_secondary_text(details)
        dlg.run()
        dlg.destroy()

    def render_async(self, file, req, callback, output=None):
        if self.busy:
            return
        self.busy = True
        self.controls()
        self.set_status("Rendering SVG…")
        tmp = str(Path(self.temp.name) / "render.png")
        def job():
            try:
                proc = subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), "--worker", str(file), tmp, json.dumps(req)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self.worker = proc
                try:
                    out, err = proc.communicate(timeout=22)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    raise RuntimeError("SVG rendering timed out. Try a simpler file or smaller region.")
                if proc.returncode:
                    raise RuntimeError(err.strip()[-1200:] or
                                       "Render stopped (memory, CPU or file-size limit may have been reached).")
                meta = json.loads(out)
                if output is not None:
                    # Stage next to destination before replacing it atomically.
                    fd, staged = tempfile.mkstemp(prefix=".svg-crop-", suffix=".png", dir=str(Path(output).parent))
                    os.close(fd)
                    try:
                        shutil.copyfile(tmp, staged)
                        os.replace(staged, output)
                    finally:
                        if os.path.exists(staged):
                            os.unlink(staged)
                self.worker = None
                GLib.idle_add(finish, meta, None)
            except Exception as e:
                self.worker = None
                GLib.idle_add(finish, None, str(e))
        def finish(meta, failure):
            if self.closed:
                return False
            self.busy = False
            try:
                if failure:
                    self.error("Could not render SVG", failure)
                else:
                    callback(meta, tmp)
            except Exception as e:
                self.error("Could not finish rendering", str(e))
            finally:
                self.controls()
            return False
        threading.Thread(target=job, daemon=True).start()

    def open_dialog(self, *_):
        dlg = Gtk.FileChooserDialog(title="Open SVG", parent=self, action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Open", Gtk.ResponseType.OK)
        filt = Gtk.FileFilter()
        filt.set_name("SVG images")
        filt.add_pattern("*.svg")
        filt.add_pattern("*.SVG")
        dlg.add_filter(filt)
        if self.file:
            dlg.set_current_folder(str(Path(self.file).parent))
        path = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        if path:
            self.open_file(path)

    def open_file(self, path):
        path = Path(path).resolve()
        def done(meta, png):
            self.pixbuf = GdkPixbuf.Pixbuf.new_from_file(png)
            self.file, self.doc = path, tuple(meta["doc"])
            self.view = tuple(meta["rect"])
            self.crop = (0, 0, *self.doc)
            self.file_label.set_text(path.name)
            self.file_label.set_tooltip_text(str(path))
            self.set_title(f"{path.name} — {APP_NAME}")
            self.update_crop()
            self.set_status("Drag to select the area to export.")
            self.canvas.queue_draw()
        self.render_async(path, {"preview": True}, done)

    def set_view(self, view):
        if not self.doc or self.busy:
            return
        view = within(view, self.doc)
        # Strictly limit the preview's zoom in both axes.
        if view[2] < self.doc[0]/MAX_ZOOM or view[3] < self.doc[1]/MAX_ZOOM:
            self.set_status(f"Maximum preview zoom is {MAX_ZOOM}×.")
            return
        def done(meta, png):
            self.pixbuf = GdkPixbuf.Pixbuf.new_from_file(png)
            self.view = tuple(meta["rect"])
            self.set_status("Drag to select; right-drag to pan.")
            self.canvas.queue_draw()
        self.render_async(self.file, {"preview": True, "rect": view}, done)

    def fit(self):
        self.set_view((0, 0, *self.doc))

    def zoom(self, factor):
        x, y, w, h = self.view
        nw, nh = min(self.doc[0], w*factor), min(self.doc[1], h*factor)
        self.set_view((x+(w-nw)/2, y+(h-nh)/2, nw, nh))

    def zoom_selection(self):
        x, y, w, h = self.crop
        nw = max(self.doc[0]/MAX_ZOOM, w*1.12)
        nh = max(self.doc[1]/MAX_ZOOM, h*1.12)
        self.set_view((x+(w-nw)/2, y+(h-nh)/2, nw, nh))

    def reset_crop(self):
        self.crop = (0, 0, *self.doc)
        self.update_crop()
        self.canvas.queue_draw()

    def update_crop(self):
        self.crop_label.set_text("Entire SVG selected" if self.crop == (0, 0, *self.doc)
                                 else f"Selected area: {100*self.crop[2]/self.doc[0]:.1f}% × "
                                      f"{100*self.crop[3]/self.doc[1]:.1f}% of page")
        # Initial resolution is a useful, safe longest edge of 1600 pixels.
        self.set_dims(*fit_size(*self.crop[2:], 1600))

    def set_dims(self, w, h):
        self.updating = True
        self.width.set_value(w)
        self.height.set_value(h)
        self.updating = False

    def resize_output(self, spinner, axis):
        if not self.updating and self.crop:
            self.set_dims(*output_size(self.crop, spinner.get_value_as_int(), axis))

    def geometry(self):
        a = self.canvas.get_allocation()
        _, _, w, h = self.view
        ratio = min(max(1, a.width-32)/w, max(1, a.height-32)/h)
        return (a.width-w*ratio)/2, (a.height-h*ratio)/2, ratio

    def doc_point(self, x, y):
        ox, oy, ratio = self.geometry()
        vx, vy, w, h = self.view
        return vx+max(0, min(w, (x-ox)/ratio)), vy+max(0, min(h, (y-oy)/ratio))

    def draw(self, widget, cr):
        a = widget.get_allocation()
        cr.set_source_rgb(.16, .17, .18)
        cr.paint()
        if not self.pixbuf:
            cr.set_source_rgb(.78, .78, .78)
            cr.select_font_face("Sans")
            cr.set_font_size(16)
            msg = "Open an SVG schematic"
            ext = cr.text_extents(msg)
            cr.move_to((a.width-ext.width)/2, a.height/2)
            cr.show_text(msg)
            return False
        ox, oy, s = self.geometry()
        vx, vy, vw, vh = self.view
        aw, ah = vw*s, vh*s
        cr.save()
        cr.rectangle(ox, oy, aw, ah)
        cr.clip()
        cr.translate(ox, oy)
        cr.scale(aw/self.pixbuf.get_width(), ah/self.pixbuf.get_height())
        Gdk.cairo_set_source_pixbuf(cr, self.pixbuf, 0, 0)
        cr.paint()
        cr.restore()
        crop = self.crop
        if self.drag:
            x1, y1, x2, y2 = self.drag
            crop = (min(x1, x2), min(y1, y2), abs(x2-x1), abs(y2-y1))
        x, y, w, h = crop
        cx, cy, cw, ch = ox+(x-vx)*s, oy+(y-vy)*s, w*s, h*s
        cr.save()
        cr.rectangle(ox, oy, aw, ah)
        cr.clip()
        cr.rectangle(ox, oy, aw, ah)
        cr.rectangle(cx, cy, cw, ch)
        cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
        cr.set_source_rgba(.05, .08, .11, .48)
        cr.fill()
        cr.set_source_rgb(.20, .55, .90)
        cr.set_line_width(2)
        cr.rectangle(cx, cy, cw, ch)
        cr.stroke()
        # Corner markers for an unmistakable selection outline.
        cr.set_source_rgb(.20, .55, .90)
        for xx, yy in ((cx,cy), (cx+cw,cy), (cx,cy+ch), (cx+cw,cy+ch)):
            cr.rectangle(xx-3, yy-3, 6, 6)
            cr.fill()
        cr.restore()
        return False

    def press(self, widget, event):
        if not self.doc or self.busy:
            return False
        if event.button == 1:
            x, y = self.doc_point(event.x, event.y)
            self.drag = (x, y, x, y)
            widget.queue_draw()
            return True
        if event.button in (2, 3):
            self.pan = (event.x, event.y, self.view)
            return True
        return False

    def motion(self, widget, event):
        if self.drag:
            x, y = self.doc_point(event.x, event.y)
            self.drag = (*self.drag[:2], x, y)
            widget.queue_draw()
            return True
        return False

    def release(self, widget, event):
        if event.button == 1 and self.drag:
            x1, y1 = self.drag[:2]
            x2, y2 = self.doc_point(event.x, event.y)
            self.drag = None
            _, _, s = self.geometry()
            if abs(x2-x1)*s >= 3 and abs(y2-y1)*s >= 3:
                self.crop = (min(x1,x2), min(y1,y2), abs(x2-x1), abs(y2-y1))
                self.update_crop()
            widget.queue_draw()
            return True
        if event.button in (2, 3) and self.pan:
            px, py, old = self.pan
            self.pan = None
            _, _, s = self.geometry()
            x,y,w,h = old
            self.set_view((x-(event.x-px)/s,y-(event.y-py)/s,w,h))
            return True
        return False

    def export_dialog(self, *_):
        self.width.update()
        self.height.update()
        dims = (self.width.get_value_as_int(), self.height.get_value_as_int())
        dlg = Gtk.FileChooserDialog(title="Export cropped PNG", parent=self, action=Gtk.FileChooserAction.SAVE)
        dlg.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Export", Gtk.ResponseType.OK)
        dlg.set_do_overwrite_confirmation(True)
        dlg.set_current_folder(str(self.file.parent))
        dlg.set_current_name(self.file.stem + "-crop.png")
        path = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        if not path:
            return
        if not path.lower().endswith(".png"):
            self.error("Please use a .png filename", "Choose a filename ending in .png.")
            return
        def done(meta, png):
            self.set_status(f"Saved {Path(path).name} — {dims[0]} × {dims[1]} px.")
        self.render_async(self.file, {"rect": self.crop, "size": dims,
                                    "white": not self.transparent.get_active()}, done, path)


if __name__ == "__main__":
    win = Cropper()
    win.show_all()
    if len(sys.argv) == 2:
        GLib.idle_add(win.open_file, sys.argv[1])
    Gtk.main()
