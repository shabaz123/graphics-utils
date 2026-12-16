import os
import tempfile
import unittest
from pathlib import Path

import cairo
from bitmap_cropper import (
    Crop, Transform, atomic_save, fit_transform, hit_edge, load_image,
    paint_view, surface_from_pixbuf, zoom_transform, WRITABLE,
)
from gi.repository import GdkPixbuf, GLib

def make_bitmap(w=13, h=11, alpha=True):
    channels = 4 if alpha else 3
    pixels = bytearray()
    for y in range(h):
        for x in range(w):
            pixels.extend((x*17 % 256,y*23 % 256,(x*3+y*7) % 256))
            if alpha:
                pixels.append((x*11+y*19) % 256)
    return GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(bytes(pixels)),GdkPixbuf.Colorspace.RGB,
                                         alpha,8,w,h,w*channels)

def pixel(p, x, y):
    n = p.get_n_channels()
    off = y*p.get_rowstride()+x*n
    return tuple(p.get_pixels()[off:off+n])

class CropTests(unittest.TestCase):
    def test_edges_are_independent(self):
        c = Crop(100,90)
        c.set_margin("left",17); c.set_margin("right",23)
        c.set_margin("top",9); c.set_margin("bottom",80)
        self.assertEqual((c.left,c.top,c.right,c.bottom),(17,9,77,10))
        self.assertEqual(c.size,(60,1))
        c.set_edge("top",10**6)
        self.assertEqual((c.top,c.bottom),(9,10))
        c.set_edge("bottom",-1000)
        self.assertEqual((c.top,c.bottom),(9,10))
        c.set_margin("top",1)
        self.assertEqual((c.top,c.bottom),(1,10))
        self.assertEqual(c.size,(60,9))

    def test_each_edge_can_move_to_one_pixel(self):
        for side, value in [("left",999),("right",-999),("top",999),("bottom",-999)]:
            c = Crop(25,39)
            before = {s:getattr(c,s) for s in ("left","right","top","bottom")}
            c.set_edge(side,value)
            for other, result in before.items():
                if other != side:
                    self.assertEqual(getattr(c,other),result)
            self.assertEqual(c.size[0 if side in ("left","right") else 1],1)

    def test_margin_limits(self):
        c=Crop(8,12,2,3,6,10)
        self.assertEqual([c.max_margin(s) for s in ("left","top","right","bottom")],[5,9,5,8])
        self.assertEqual([c.margin(s) for s in ("left","top","right","bottom")],[2,3,2,2])

    def test_tiny_original(self):
        c=Crop(1,1)
        for s in ("left","top","right","bottom"):
            c.set_margin(s,500)
        self.assertEqual(c.size,(1,1))

    def test_pixel_perfect_alpha_crop(self):
        p=make_bitmap()
        c=Crop(13,11,3,7,12,8)
        q=c.cropped_pixbuf(p)
        self.assertEqual((q.get_width(),q.get_height()),(9,1))
        self.assertTrue(q.get_has_alpha())
        for x in range(9):
            self.assertEqual(pixel(q,x,0),pixel(p,x+3,7))
        c=Crop(13,11,12,10,13,11)
        q=c.cropped_pixbuf(p)
        self.assertEqual(pixel(q,0,0),pixel(p,12,10))

    def test_fit_transform(self):
        tr=fit_transform(600,400,1000,500)
        self.assertLess(tr.scale,1)
        self.assertEqual(tr.image(*tr.screen(79,43)), (79,43))
        self.assertGreaterEqual(tr.x,0)
        self.assertGreaterEqual(tr.y,0)

    def test_zoom_and_edge_hit_testing(self):
        c=Crop(101,101,10,20,70,80)
        tr=zoom_transform(300,300,(10,50),12)
        self.assertEqual(tr.scale,12)
        x,y=tr.screen(10,50)
        self.assertEqual(hit_edge(c,tr,x,y),"left")
        self.assertEqual(tr.image(x+12,y),(11,50))
        x,y=tr.screen(70,50)
        self.assertEqual(hit_edge(c,tr,x,y),"right")
        x,y=tr.screen(30,20)
        self.assertEqual(hit_edge(c,tr,x,y),"top")
        x,y=tr.screen(30,80)
        self.assertEqual(hit_edge(c,tr,x,y),"bottom")
        self.assertIsNone(hit_edge(c,tr,*tr.screen(50,50)))

    def test_png_roundtrip_and_atomic_replacement(self):
        p=make_bitmap()
        c=Crop(13,11,2,5,12,6)
        q=c.cropped_pixbuf(p)
        with tempfile.TemporaryDirectory() as temp:
            path=os.path.join(temp,"test.png")
            atomic_save(p,path,"png")
            old=Path(path).read_bytes()
            self.assertRaises(ValueError,atomic_save,q,path,"invalid-format")
            self.assertEqual(Path(path).read_bytes(),old)
            atomic_save(q,path,"png")
            r,fmt=load_image(path)
            self.assertEqual(fmt,"png")
            self.assertEqual((r.get_width(),r.get_height()),(10,1))
            for x in range(10):
                self.assertEqual(pixel(q,x,0),pixel(r,x,0))
            self.assertEqual(os.listdir(temp),["test.png"])

    def test_save_other_formats(self):
        p=make_bitmap()
        q=Crop(13,11,2,4,12,6).cropped_pixbuf(p)
        with tempfile.TemporaryDirectory() as temp:
            for fmt,ext in (("bmp","bmp"),("jpeg","jpg")):
                if fmt not in WRITABLE:
                    continue
                path=os.path.join(temp,"test."+ext)
                atomic_save(q,path,fmt)
                r,detected=load_image(path)
                self.assertEqual(detected,fmt)
                self.assertEqual((r.get_width(),r.get_height()),(10,2))
                if fmt in ("bmp","jpeg"):
                    self.assertFalse(r.get_has_alpha())

    def test_headless_render_both_views(self):
        p=make_bitmap(13,11)
        c=Crop(13,11,3,4,12,5)
        bitmap=surface_from_pixbuf(p)
        for grid in (False,True):
            surface=cairo.ImageSurface(cairo.FORMAT_ARGB32,300,300)
            tr=zoom_transform(300,300,(6,4),12) if grid else fit_transform(300,300,13,11)
            paint_view(cairo.Context(surface),300,300,bitmap,c,tr,"top",grid,(6,4),not grid)
            self.assertEqual(surface.get_width(),300)

if __name__=="__main__":
    unittest.main()
