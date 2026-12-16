#!/usr/bin/python3
"""Bitmap Cropper — a small, local GTK3 raster cropping utility."""
import argparse
import math
import io
import os
import stat
import sys
import tempfile
from dataclasses import dataclass

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango
import cairo

VERSION = "1.0"
SIDES = ("left", "top", "right", "bottom")
EXTENSIONS = {
    ".png": "png", ".bmp": "bmp", ".jpg": "jpeg", ".jpeg": "jpeg",
    ".jpe": "jpeg",
}
READ_FORMATS = set(EXTENSIONS.values())
WRITABLE = {f.get_name() for f in GdkPixbuf.Pixbuf.get_formats() if f.is_writable()}

def clamp(value, lower, upper):
    return max(lower, min(upper, value))

def nearest_boundary(value):
    return math.floor(value + 0.5)

@dataclass
class Crop:
    """Coordinates are image-pixel boundaries, right/bottom exclusive."""
    width: int
    height: int
    left: int = 0
    top: int = 0
    right: int = None
    bottom: int = None

    def __post_init__(self):
        if self.width < 1 or self.height < 1:
            raise ValueError("Empty image")
        if self.right is None:
            self.right = self.width
        if self.bottom is None:
            self.bottom = self.height
        if not (0 <= self.left < self.right <= self.width and
                0 <= self.top < self.bottom <= self.height):
            raise ValueError("Invalid crop")

    @property
    def size(self):
        return self.right - self.left, self.bottom - self.top

    def set_edge(self, side, value):
        value = nearest_boundary(value)
        limits = {
            "left": (0, self.right - 1),
            "right": (self.left + 1, self.width),
            "top": (0, self.bottom - 1),
            "bottom": (self.top + 1, self.height),
        }
        setattr(self, side, clamp(value, *limits[side]))

    def margin(self, side):
        value = getattr(self, side)
        return {"right": self.width - value, "bottom": self.height - value}.get(side, value)

    def max_margin(self, side):
        return {
            "left": self.right - 1, "top": self.bottom - 1,
            "right": self.width - self.left - 1, "bottom": self.height - self.top - 1,
        }[side]

    def set_margin(self, side, value):
        value = {"right": self.width - value, "bottom": self.height - value}.get(side, value)
        self.set_edge(side, value)

    def cropped_pixbuf(self, pixbuf):
        w, h = self.size
        return GdkPixbuf.Pixbuf.new_subpixbuf(pixbuf, self.left, self.top, w, h).copy()

@dataclass(frozen=True)
class Transform:
    x: float
    y: float
    scale: float

    def image(self, x, y):
        return (x - self.x) / self.scale, (y - self.y) / self.scale

    def screen(self, x, y):
        return self.x + x * self.scale, self.y + y * self.scale

def fit_transform(width, height, iw, ih, padding=22):
    scale = min(max(1, width - 2 * padding) / iw,
                max(1, height - 2 * padding) / ih, 4)
    return Transform((width - iw * scale) / 2,
                     (height - ih * scale) / 2, scale)

def zoom_transform(width, height, center, factor):
    return Transform(round(width / 2 - center[0] * factor),
                     round(height / 2 - center[1] * factor), factor)

def hit_edge(crop, tr, x, y, active=None, tolerance=12):
    l, t = tr.screen(crop.left, crop.top)
    r, b = tr.screen(crop.right, crop.bottom)
    hits = []
    if t - tolerance <= y <= b + tolerance:
        hits.extend([(abs(x-l), "left"), (abs(x-r), "right")])
    if l - tolerance <= x <= r + tolerance:
        hits.extend([(abs(y-t), "top"), (abs(y-b), "bottom")])
    hits = [(distance, side) for distance, side in hits if distance <= tolerance]
    if not hits:
        return None
    # At coincident / near-coincident edges, the selected side is a tiebreaker.
    return min(hits, key=lambda item: (round(item[0], 4), item[1] != active, SIDES.index(item[1])))[1]

def load_image(path):
    info = GdkPixbuf.Pixbuf.get_file_info(path)
    fmt = info[0].get_name() if info and info[0] is not None else None
    if fmt not in READ_FORMATS:
        raise ValueError("Please choose a PNG, BMP or JPEG image.")
    pixbuf = GdkPixbuf.Pixbuf.new_from_file(path)
    oriented = pixbuf.apply_embedded_orientation()
    return (oriented if oriented is not None else pixbuf), fmt

def flatten_white(pixbuf):
    dest = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8,
                               pixbuf.get_width(), pixbuf.get_height())
    dest.fill(0xffffffff)
    pixbuf.composite(dest, 0, 0, dest.get_width(), dest.get_height(), 0, 0,
                     1, 1, GdkPixbuf.InterpType.NEAREST, 255)
    return dest

def atomic_save(pixbuf, path, fmt):
    """Encode to a sibling temporary file before replacing the destination."""
    if fmt not in WRITABLE or fmt not in READ_FORMATS:
        raise ValueError("This format cannot be saved by the installed image library.")
    path = os.path.realpath(path)
    parent = os.path.dirname(path)
    mode = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else None
    fd, temp = tempfile.mkstemp(prefix=".bitmap-cropper-", dir=parent)
    os.close(fd)
    try:
        opts = {"jpeg": (["quality"], ["95"])}.get(fmt, ([], []))
        if fmt in ("bmp", "jpeg") and pixbuf.get_has_alpha():
            pixbuf = flatten_white(pixbuf)
        if not pixbuf.savev(temp, fmt, *opts):
            raise OSError("Image encoder failed")
        if mode is not None:
            os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def checkerboard(cr, x, y, width, height, tile=12):
    cr.save()
    cr.rectangle(x, y, width, height)
    cr.clip()
    cr.set_source_rgb(.82, .84, .86)
    cr.paint()
    cr.set_source_rgb(.68, .71, .74)
    # Use only the visible region (essential for a magnifier on a huge bitmap).
    x0, y0, x1, y1 = cr.clip_extents()
    first_row = math.floor((y0-y)/tile)
    first_col = math.floor((x0-x)/tile)
    for row in range(first_row, math.ceil((y1-y)/tile)):
        for col in range(first_col, math.ceil((x1-x)/tile)):
            if (row + col) % 2 == 0:
                cr.rectangle(x + col * tile, y + row * tile, tile, tile)
    cr.fill()
    cr.restore()

def surface_from_pixbuf(pixbuf):
    """Convert once per loaded bitmap, rather than on every pointer movement."""
    try:
        gi.require_foreign("cairo")
        return Gdk.cairo_surface_create_from_pixbuf(pixbuf, 1, None)
    except (ImportError, KeyError):
        # Also permits headless testing on systems without the GI Cairo bridge.
        ok, data = pixbuf.save_to_bufferv("png", ["compression"], ["1"])
        if not ok:
            raise OSError("Unable to prepare image for display")
        return cairo.ImageSurface.create_from_png(io.BytesIO(data))

def paint_view(cr, width, height, bitmap, crop, tr, active=None, grid=False,
               cursor=None, handles=False):
    cr.set_source_rgb(.115, .13, .15)
    cr.paint()
    if bitmap is None:
        return
    iw, ih = crop.width, crop.height
    ix, iy = tr.screen(0, 0)
    ir, ib = tr.screen(iw, ih)
    l, t = tr.screen(crop.left, crop.top)
    r, b = tr.screen(crop.right, crop.bottom)
    checkerboard(cr, ix, iy, ir-ix, ib-iy)
    cr.save()
    cr.rectangle(ix, iy, ir-ix, ib-iy)
    cr.clip()
    cr.translate(ix, iy)
    cr.scale(tr.scale, tr.scale)
    cr.set_source_surface(bitmap, 0, 0)
    cr.get_source().set_filter(cairo.FILTER_NEAREST if grid or tr.scale >= 1 else cairo.FILTER_GOOD)
    cr.paint()
    cr.restore()
    if grid and tr.scale >= 8:
        cr.save()
        cr.rectangle(ix, iy, ir-ix, ib-iy)
        cr.clip()
        cr.set_line_width(1)
        cr.set_source_rgba(.12, .14, .16, .18)
        x0, y0, x1, y1 = cr.clip_extents()
        for col in range(max(0, math.ceil((x0-ix)/tr.scale)), min(iw, math.floor((x1-ix)/tr.scale))+1):
            x = ix + col * tr.scale + .5
            cr.move_to(x, y0); cr.line_to(x, y1)
        for row in range(max(0, math.ceil((y0-iy)/tr.scale)), min(ih, math.floor((y1-iy)/tr.scale))+1):
            y = iy + row * tr.scale + .5
            cr.move_to(x0, y); cr.line_to(x1, y)
        cr.stroke()
        cr.restore()
    cr.set_source_rgba(.025, .035, .05, .60)
    for rect in [(ix,iy,ir-ix,t-iy),(ix,b,ir-ix,ib-b),
                 (ix,t,l-ix,b-t),(r,t,ir-r,b-t)]:
        if rect[2] > 0 and rect[3] > 0:
            cr.rectangle(*rect)
    cr.fill()

    edges = {"left": (l,t,l,b), "top": (l,t,r,t),
             "right": (r,t,r,b), "bottom": (l,b,r,b)}
    for side in [s for s in SIDES if s != active] + ([active] if active else []):
        x0,y0,x1,y1 = edges[side]
        cr.move_to(x0,y0); cr.line_to(x1,y1)
        cr.set_source_rgba(0,0,0,.85); cr.set_line_width(4); cr.stroke_preserve()
        cr.set_source_rgb(*( (.35,.88,1) if side == active else (1,.76,.30) ))
        cr.set_line_width(2); cr.stroke()
        if handles:
            cx,cy = (x0+x1)/2, (y0+y1)/2
            ww,hh = (8,22) if side in ("left","right") else (22,8)
            cr.rectangle(cx-ww/2,cy-hh/2,ww,hh)
            cr.fill_preserve()
            cr.set_source_rgb(.10,.12,.15); cr.set_line_width(1); cr.stroke()
    if cursor is not None:
        cx, cy = tr.screen(*cursor)
        cr.set_line_width(1)
        # A broken crosshair leaves the exact pixel/boundary visible.
        for color, line_width in [((0,0,0,.9), 3), ((1,1,1,.9), 1)]:
            cr.set_source_rgba(*color); cr.set_line_width(line_width)
            cr.move_to(cx-15,cy); cr.line_to(cx-5,cy)
            cr.move_to(cx+5,cy); cr.line_to(cx+15,cy)
            cr.move_to(cx,cy-15); cr.line_to(cx,cy-5)
            cr.move_to(cx,cy+5); cr.line_to(cx,cy+15)
            cr.stroke()


class CropWindow(Gtk.Window):
    def __init__(self, filename=None):
        super().__init__(title="Bitmap Cropper")
        self.set_default_size(1050, 710)
        self.set_size_request(690, 570)
        icon = os.path.join(os.path.dirname(os.path.realpath(__file__)), "bitmap-cropper.png")
        if os.path.isfile(icon):
            self.set_icon_from_file(icon)
        self.connect("destroy", Gtk.main_quit)
        self.connect("key-press-event", self.on_key)
        self.pixbuf = None
        self.bitmap = None
        self.crop = None
        self.path = None
        self.source_format = None
        self.active = "left"
        self.cursor = None
        self.zoom_center = (0.0, 0.0)
        self.zoom_factor = 12
        self.zoom_locked = False
        self.drag = None
        self.syncing = False
        self.spins, self.edge_buttons, self.actions = {}, {}, []
        self.build_ui()
        self.refresh()
        self.show_all()
        if filename:
            self.open_path(filename)

    def button(self, label, icon_name, callback, tip=None, action=False):
        button = Gtk.Button.new_with_label(label)
        if icon_name:
            button.set_image(Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.BUTTON))
            button.set_always_show_image(True)
        button.connect("clicked", callback)
        if tip:
            button.set_tooltip_text(tip)
        if action:
            self.actions.append(button)
        return button

    def build_ui(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(outer)
        tools = Gtk.Box(spacing=6)
        tools.set_margin_start(12); tools.set_margin_end(12)
        tools.set_margin_top(10); tools.set_margin_bottom(10)
        outer.pack_start(tools, False, False, 0)
        tools.pack_start(self.button("Open…", "document-open-symbolic", self.choose_open,
                                    "Open an image  (Ctrl+O)"), False, False, 0)
        save = self.button("Save As…", "document-save-as-symbolic", self.save_as,
                           "Export the crop  (Ctrl+Shift+S)", True)
        save.get_style_context().add_class("suggested-action")
        tools.pack_start(save, False, False, 0)
        tools.pack_start(self.button("Overwrite…", "document-save-symbolic", self.overwrite,
                                    "Replace the original after confirming  (Ctrl+S)", True), False, False, 0)
        tools.pack_start(self.button("Copy", "edit-copy-symbolic", self.copy_crop,
                                    "Copy the cropped bitmap  (Ctrl+C)", True), False, False, 0)
        tools.pack_end(self.button("Reset crop", "edit-undo-symbolic", self.reset,
                                    "Restore all four crop edges", True), False, False, 0)
        outer.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        outer.pack_start(body, True, True, 0)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        left.set_margin_start(12); left.set_margin_end(12)
        left.set_margin_top(12); left.set_margin_bottom(10)
        body.pack_start(left, True, True, 0)
        head = Gtk.Box(spacing=8)
        left.pack_start(head, False, False, 0)
        self.file_label = Gtk.Label(label="No image open", xalign=0)
        self.file_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.file_label.set_max_width_chars(50)
        head.pack_start(self.file_label, True, True, 0)
        self.source_size = Gtk.Label(label="")
        head.pack_end(self.source_size, False, False, 0)
        self.overview = self.area("overview")
        self.overview.set_size_request(325, 250)
        left.pack_start(self.overview, True, True, 0)
        self.hint = Gtk.Label(label="Drag any edge or adjust its trim in pixels.", xalign=0)
        self.hint.set_line_wrap(True)
        left.pack_start(self.hint, False, False, 0)
        self.overview.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        self.overview.drag_dest_add_uri_targets()
        self.overview.connect("drag-data-received", self.drop_image)

        body.pack_start(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), False, False, 0)
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        panel.set_margin_start(12); panel.set_margin_end(12)
        panel.set_margin_top(12); panel.set_margin_bottom(10)
        panel.set_size_request(285, -1)
        body.pack_start(panel, False, False, 0)

        zhead = Gtk.Box(spacing=6)
        panel.pack_start(zhead, False, False, 0)
        title = Gtk.Label()
        title.set_markup("<b>Magnifier</b>")
        zhead.pack_start(title, True, True, 0)
        self.zoom_select = Gtk.ComboBoxText()
        for factor in (4, 8, 12, 16, 24, 32):
            self.zoom_select.append(str(factor), f"{factor}×")
        self.zoom_select.set_active_id("12")
        self.zoom_select.connect("changed", self.change_zoom)
        zhead.pack_end(self.zoom_select, False, False, 0)
        self.lock_button = Gtk.ToggleButton(label="Lock")
        self.lock_button.set_tooltip_text("Freeze the magnifier at its current position (Space)")
        self.lock_button.connect("toggled", self.toggle_lock)
        zhead.pack_end(self.lock_button, False, False, 0)
        self.zoom = self.area("zoom")
        self.zoom.set_size_request(285, 220)
        self.zoom.set_vexpand(True)
        panel.pack_start(self.zoom, True, True, 0)
        self.coord_label = Gtk.Label(label="Cursor —", xalign=0)
        panel.pack_start(self.coord_label, False, False, 0)
        desc = Gtk.Label(label="Hover to inspect; click the image or press Space to lock the view. Drag an edge here for precision.", xalign=0)
        desc.set_line_wrap(True); desc.set_max_width_chars(38)
        panel.pack_start(desc, False, False, 0)
        panel.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 2)
        crop_title = Gtk.Label(xalign=0)
        crop_title.set_markup("<b>Trim from each edge (pixels)</b>")
        panel.pack_start(crop_title, False, False, 0)
        controls = Gtk.Grid(column_spacing=8, row_spacing=5)
        panel.pack_start(controls, False, False, 0)
        for row, side in enumerate(SIDES):
            button = Gtk.Button(label=side.capitalize())
            button.set_hexpand(True)
            button.set_tooltip_text("Select this edge and focus it in the magnifier")
            button.connect("clicked", self.focus_edge, side)
            self.edge_buttons[side] = button
            controls.attach(button, 0, row, 1, 1)
            spin = Gtk.SpinButton.new_with_range(0, 1, 1)
            spin.set_width_chars(8)
            spin.set_numeric(True)
            spin.set_digits(0)
            spin.set_update_policy(Gtk.SpinButtonUpdatePolicy.IF_VALID)
            spin.set_tooltip_text(f"Pixels removed from the {side} of the original image")
            spin.connect("value-changed", self.margin_changed, side)
            spin.connect("focus-in-event", self.margin_focus, side)
            self.spins[side] = spin
            controls.attach(spin, 1, row, 1, 1)
            unit = Gtk.Label(label="px")
            controls.attach(unit, 2, row, 1, 1)
        self.output_size = Gtk.Label(label="Crop: —", xalign=0)
        panel.pack_start(self.output_size, False, False, 0)
        keyboard = Gtk.Label(label="Arrow keys move the selected edge by 1 px; Shift by 10 px.", xalign=0)
        keyboard.set_line_wrap(True); keyboard.set_max_width_chars(38)
        panel.pack_start(keyboard, False, False, 0)
        outer.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)
        self.status = Gtk.Label(label="Open or drop an image to begin.", xalign=0)
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.status.set_margin_start(12); self.status.set_margin_end(12)
        self.status.set_margin_top(8); self.status.set_margin_bottom(8)
        outer.pack_start(self.status, False, False, 0)

    def area(self, kind):
        area = Gtk.DrawingArea()
        area.set_can_focus(True)
        area.add_events(Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.BUTTON_PRESS_MASK |
                        Gdk.EventMask.BUTTON_RELEASE_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        area.connect("draw", self.draw, kind)
        area.connect("motion-notify-event", self.motion, kind)
        area.connect("button-press-event", self.press, kind)
        area.connect("button-release-event", self.release, kind)
        area.connect("grab-broken-event", self.grab_broken)
        area.connect("leave-notify-event", self.leave)
        return area

    def transform(self, area, kind):
        w, h = area.get_allocated_width(), area.get_allocated_height()
        if kind == "overview":
            return fit_transform(w, h, self.crop.width, self.crop.height)
        return zoom_transform(w, h, self.zoom_center, self.zoom_factor)

    def draw(self, area, cr, kind):
        w, h = area.get_allocated_width(), area.get_allocated_height()
        if self.crop:
            tr = self.transform(area, kind)
            paint_view(cr, w, h, self.bitmap, self.crop, tr, self.active,
                       grid=(kind == "zoom"), cursor=self.cursor if kind == "zoom" else None,
                       handles=(kind == "overview"))
        else:
            paint_view(cr, w, h, None, None, None)
            if kind == "overview":
                cr.set_source_rgb(.8,.83,.87)
                cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
                cr.set_font_size(17)
                text = "Open or drop an image here"
                extent = cr.text_extents(text)
                cr.move_to((w-extent.width)/2-extent.x_bearing, h/2)
                cr.show_text(text)
        return False

    def refresh(self):
        enabled = self.crop is not None
        self.syncing = True
        try:
            for button in self.actions:
                button.set_sensitive(enabled)
            self.zoom_select.set_sensitive(enabled)
            self.lock_button.set_sensitive(enabled)
            for side in SIDES:
                spin, button = self.spins[side], self.edge_buttons[side]
                spin.set_sensitive(enabled); button.set_sensitive(enabled)
                if enabled:
                    spin.set_range(0, self.crop.max_margin(side))
                    spin.set_value(self.crop.margin(side))
                context = button.get_style_context()
                if enabled and side == self.active:
                    context.add_class("suggested-action")
                else:
                    context.remove_class("suggested-action")
            if enabled:
                w,h = self.crop.size
                self.output_size.set_markup(f"<b>Crop: {w:,} × {h:,} px</b>")
            else:
                self.output_size.set_text("Crop: —")
        finally:
            self.syncing = False
        self.update_coords()
        self.overview.queue_draw(); self.zoom.queue_draw()

    def update_coords(self):
        if self.cursor is None or self.crop is None:
            self.coord_label.set_text("Cursor —")
            return
        x,y = self.cursor
        px = math.floor(x)
        py = math.floor(y)
        location = f"Pixel: {px:,}, {py:,}" if 0 <= px < self.crop.width and 0 <= py < self.crop.height else "Pixel: outside"
        self.coord_label.set_text(f"{location}  •  Edge: {getattr(self.crop,self.active):,}")

    def set_cursor(self, point, follow=False):
        self.cursor = point
        if follow:
            self.zoom_center = (clamp(point[0], 0, self.crop.width),
                                clamp(point[1], 0, self.crop.height))
        self.update_coords()
        self.zoom.queue_draw()

    def set_mouse_cursor(self, area, side):
        if area.get_window() is None:
            return
        name = ("ew-resize" if side in ("left","right") else
                "ns-resize" if side in ("top","bottom") else "crosshair")
        cursor = Gdk.Cursor.new_from_name(area.get_display(), name)
        if cursor is None and side:
            cursor = Gdk.Cursor.new_for_display(area.get_display(),
                Gdk.CursorType.SB_H_DOUBLE_ARROW if side in ("left","right") else Gdk.CursorType.SB_V_DOUBLE_ARROW)
        area.get_window().set_cursor(cursor)

    def press(self, area, event, kind):
        if not self.crop or event.button != 1:
            return False
        area.grab_focus()
        tr = self.transform(area, kind)
        point = tr.image(event.x, event.y)
        side = hit_edge(self.crop, tr, event.x, event.y, self.active)
        self.set_cursor(point, follow=kind == "overview")
        if side:
            if kind == "zoom":
                self.lock_button.set_active(True)
            self.active = side
            axis = 0 if side in ("left","right") else 1
            # Keep the initial pointer-to-edge offset: no jump when grabbed.
            self.drag = (kind, side, getattr(self.crop,side) - point[axis], tr)
            area.grab_add()
            self.set_mouse_cursor(area, side)
            self.refresh()
        elif kind == "overview":
            # Clicking the bitmap is a quick way to pin any inspection point.
            self.lock_button.set_active(True)
        return True

    def motion(self, area, event, kind):
        if not self.crop:
            return False
        if self.drag and self.drag[0] == kind:
            _, side, offset, tr = self.drag
            point = tr.image(event.x, event.y)
            axis = 0 if side in ("left","right") else 1
            self.crop.set_edge(side, point[axis] + offset)
            self.set_cursor(point, follow=kind == "overview")
            self.refresh()
        else:
            tr = self.transform(area, kind)
            side = hit_edge(self.crop, tr, event.x,event.y,self.active)
            self.set_mouse_cursor(area, side)
            if kind == "zoom" or not self.zoom_locked:
                self.set_cursor(tr.image(event.x,event.y), follow=kind == "overview")
        return True

    def release(self, area, event, kind):
        if event.button == 1 and self.drag and self.drag[0] == kind:
            self.motion(area, event, kind)
            self.drag = None
            if area.has_grab():
                area.grab_remove()
            return True
        return False

    def grab_broken(self, area, _event):
        self.drag = None
        if area.has_grab():
            area.grab_remove()
        return False

    def leave(self, area, _event):
        if not self.drag and area.get_window():
            area.get_window().set_cursor(None)
        return False

    def toggle_lock(self, button):
        self.zoom_locked = button.get_active()
        if self.crop:
            self.status.set_text("Magnifier locked. Drag an edge in the zoomed view or press Space to unlock."
                                 if self.zoom_locked else "Magnifier follows the overview cursor.")

    def change_zoom(self, combo):
        if combo.get_active_id():
            self.zoom_factor = int(combo.get_active_id())
            self.zoom.queue_draw()

    def center_on_edge(self, side):
        if side in ("left","right"):
            self.zoom_center = (getattr(self.crop,side), (self.crop.top+self.crop.bottom)/2)
        else:
            self.zoom_center = ((self.crop.left+self.crop.right)/2, getattr(self.crop,side))
        self.cursor = self.zoom_center
        self.lock_button.set_active(True)

    def focus_edge(self, _button, side):
        if not self.crop:
            return
        self.active = side
        self.center_on_edge(side)
        self.overview.grab_focus()
        self.refresh()

    def margin_focus(self, _spin, _event, side):
        if not self.syncing and self.crop:
            self.active = side
            self.center_on_edge(side)
            # Avoid rewriting a spin entry just as the user begins typing.
            for candidate, button in self.edge_buttons.items():
                context = button.get_style_context()
                if candidate == side:
                    context.add_class("suggested-action")
                else:
                    context.remove_class("suggested-action")
            self.update_coords()
            self.overview.queue_draw(); self.zoom.queue_draw()
        return False

    def margin_changed(self, spin, side):
        if self.syncing or not self.crop:
            return
        self.active = side
        self.crop.set_margin(side, spin.get_value_as_int())
        self.center_on_edge(side)
        self.refresh()

    def commit_spins(self):
        for spin in self.spins.values():
            if spin.is_focus():
                spin.update()

    def reset(self, *_args):
        if self.crop:
            self.crop = Crop(self.crop.width,self.crop.height)
            self.center_on_edge(self.active)
            self.refresh()
            self.status.set_text("Crop reset to the entire image.")

    def on_key(self, _window, event):
        state = event.state
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        key = Gdk.keyval_name(event.keyval).lower()
        if ctrl and key == "o":
            self.choose_open()
            return True
        if self.crop and ctrl and key == "s":
            (self.save_as if shift else self.overwrite)()
            return True
        if self.crop and ctrl and key == "c" and not isinstance(self.get_focus(), Gtk.Entry):
            self.copy_crop()
            return True
        # Let numeric text fields and other widgets handle their own editing keys.
        if self.crop and self.get_focus() in (self.overview,self.zoom):
            if key == "space":
                self.lock_button.set_active(not self.zoom_locked)
                return True
            delta = {"left":-1, "right":1, "up":-1, "down":1}.get(key)
            axis_matches = ((self.active in ("left","right") and key in ("left","right")) or
                            (self.active in ("top","bottom") and key in ("up","down")))
            if delta and axis_matches:
                self.crop.set_edge(self.active, getattr(self.crop,self.active) + delta*(10 if shift else 1))
                self.center_on_edge(self.active)
                self.refresh()
                return True
        return False

    def error(self, title, detail):
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.ERROR,
                                   buttons=Gtk.ButtonsType.CLOSE, text=title)
        dialog.format_secondary_text(str(detail))
        dialog.run(); dialog.destroy()

    def confirm(self, title, detail, label):
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
                                   buttons=Gtk.ButtonsType.NONE, text=title)
        dialog.format_secondary_text(detail)
        dialog.add_button("Cancel",Gtk.ResponseType.CANCEL)
        dialog.add_button(label,Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        answer = dialog.run()
        dialog.destroy()
        return answer == Gtk.ResponseType.OK

    def open_path(self, path):
        try:
            path = os.path.abspath(os.path.expanduser(path))
            pixbuf,fmt = load_image(path)
            bitmap = surface_from_pixbuf(pixbuf)
        except (GLib.Error, OSError, ValueError, cairo.Error) as exc:
            self.error("Could not open image", exc)
            return False
        self.adopt_image(pixbuf, path, fmt, bitmap)
        self.status.set_text("Image opened. Drag any of the four crop edges.")
        return True

    def adopt_image(self, pixbuf, path, fmt, bitmap=None):
        self.bitmap = bitmap if bitmap is not None else surface_from_pixbuf(pixbuf)
        self.pixbuf, self.path, self.source_format = pixbuf, path, fmt
        self.crop = Crop(pixbuf.get_width(),pixbuf.get_height())
        self.active = "left"
        self.center_on_edge("left")
        self.lock_button.set_active(False)
        self.file_label.set_text(os.path.basename(path))
        self.file_label.set_tooltip_text(path)
        self.source_size.set_text(f"{self.crop.width:,} × {self.crop.height:,} px")
        self.set_title(f"{os.path.basename(path)} — Bitmap Cropper")
        self.refresh()
        self.overview.grab_focus()

    def choose_open(self, *_args):
        dialog = Gtk.FileChooserDialog(title="Open image", transient_for=self,
                                       action=Gtk.FileChooserAction.OPEN)
        dialog.add_buttons("Cancel",Gtk.ResponseType.CANCEL,"Open",Gtk.ResponseType.OK)
        filt = Gtk.FileFilter()
        filt.set_name("Bitmap images (PNG, BMP, JPEG)")
        for ext in EXTENSIONS:
            filt.add_pattern("*"+ext)
            filt.add_pattern("*"+ext.upper())
        dialog.add_filter(filt)
        other = Gtk.FileFilter(); other.set_name("All files"); other.add_pattern("*"); dialog.add_filter(other)
        if self.path:
            dialog.set_current_folder(os.path.dirname(self.path))
        path = dialog.get_filename() if dialog.run() == Gtk.ResponseType.OK else None
        dialog.destroy()
        if path:
            self.open_path(path)

    def drop_image(self, _area, context, _x, _y, data, _info, time):
        ok = False
        for uri in data.get_uris() or []:
            try:
                path, _host = GLib.filename_from_uri(uri)
            except GLib.Error:
                continue
            ok = self.open_path(path)
            break
        Gtk.drag_finish(context, ok, False, time)

    def export(self, path, fmt, replacing_source=False):
        if not self.crop:
            return False
        self.commit_spins()
        cropped = self.crop.cropped_pixbuf(self.pixbuf)
        if fmt in ("bmp","jpeg") and cropped.get_has_alpha():
            if not self.confirm("Save without transparency?",
                                "Transparent pixels will be composited onto white. Choose PNG to keep transparency.",
                                "Save"):
                return False
        try:
            atomic_save(cropped,path,fmt)
        except (GLib.Error, OSError, ValueError) as exc:
            self.error("Could not save crop",exc)
            return False
        w,h = cropped.get_width(),cropped.get_height()
        if replacing_source:
            # Reopen from disk so lossy formats and flattened alpha are represented faithfully.
            try:
                saved, actual_fmt = load_image(path)
                self.adopt_image(saved,path,actual_fmt)
            except (GLib.Error, OSError, ValueError):
                self.adopt_image(cropped,path,fmt)
        self.status.set_text(f"Saved {w:,} × {h:,} px → {path}")
        return True

    def overwrite(self, *_args):
        if not self.crop:
            return
        self.commit_spins()
        w,h = self.crop.size
        if self.confirm("Overwrite the original image?",
                        f"{self.path}\n\nThe original file will be replaced by the {w:,} × {h:,} px crop.",
                        "Overwrite"):
            self.export(self.path,self.source_format,True)

    def save_as(self, *_args):
        if not self.crop:
            return
        self.commit_spins()
        dialog = Gtk.FileChooserDialog(title="Save cropped image as", transient_for=self,
                                       action=Gtk.FileChooserAction.SAVE)
        dialog.add_buttons("Cancel",Gtk.ResponseType.CANCEL,"Save",Gtk.ResponseType.OK)
        dialog.set_current_folder(os.path.dirname(self.path))
        dialog.set_current_name(os.path.splitext(os.path.basename(self.path))[0]+"-cropped.png")
        dialog.set_do_overwrite_confirmation(False)
        dialog.set_extra_widget(Gtk.Label(label="Choose a filename ending in .png, .bmp or .jpg."))
        path = dialog.get_filename() if dialog.run() == Gtk.ResponseType.OK else None
        dialog.destroy()
        if not path:
            return
        root,ext = os.path.splitext(path)
        if not ext:
            path += ".png"; ext = ".png"
        fmt = EXTENSIONS.get(ext.lower())
        if fmt is None or fmt not in WRITABLE:
            self.error("Unsupported output format","Use .png, .bmp or .jpg.")
            return
        same = os.path.realpath(path) == os.path.realpath(self.path)
        if os.path.exists(path):
            try:
                same = same or os.path.samefile(path,self.path)
            except OSError:
                pass
            w,h = self.crop.size
            if not self.confirm("Replace existing file?",
                                f"{path}\n\nSave the {w:,} × {h:,} px crop in its place?", "Replace"):
                return
        self.export(path,fmt,same)

    def copy_crop(self, *_args):
        if not self.crop:
            return
        self.commit_spins()
        try:
            pixbuf = self.crop.cropped_pixbuf(self.pixbuf)
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            clipboard.set_image(pixbuf)
            clipboard.store()
            self.status.set_text(f"Copied {pixbuf.get_width():,} × {pixbuf.get_height():,} px to the clipboard.")
        except (GLib.Error, RuntimeError) as exc:
            self.error("Could not copy image",exc)

def main():
    parser = argparse.ArgumentParser(description="Crop bitmap images one edge at a time.")
    parser.add_argument("image", nargs="?", help="image to open")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args()
    try:
        gi.require_foreign("cairo")
    except ImportError:
        print("Install python3-gi-cairo to run Bitmap Cropper.", file=sys.stderr)
        return 1
    if not Gtk.init_check()[0]:
        print("Bitmap Cropper requires a graphical Linux desktop session.",file=sys.stderr)
        return 1
    GLib.set_prgname("bitmap-cropper")
    icon = os.path.join(os.path.dirname(os.path.realpath(__file__)),"bitmap-cropper.png")
    if os.path.isfile(icon):
        Gtk.Window.set_default_icon_from_file(icon)
    window = CropWindow(args.image)
    Gtk.main()
    return 0

if __name__ == "__main__":
    sys.exit(main())
