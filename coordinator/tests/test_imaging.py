# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
import colorsys
import unittest

from fakes import cleanup  # noqa: F401  (sets sys.path)
from PIL import Image, ImageDraw

import dither
import imaging

W, B, R, Y = (255, 255, 255), (0, 0, 0), (255, 0, 0), (255, 255, 0)
PALETTES = {"bw": [W, B], "bwr": [W, B, R], "bwy": [W, B, Y], "bwry": [W, B, R, Y]}


def scene(w=200, h=120):
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            if y < h // 3:
                r, g, b = colorsys.hsv_to_rgb(x / w, 1, 1)
            elif y < 2 * h // 3:
                r = g = b = x / (w - 1)
            else:  # dark, warm shadows
                r, g, b = 0.18, 0.12, 0.08
            px[x, y] = (int(r * 255), int(g * 255), int(b * 255))
    return im


class TestDither(unittest.TestCase):
    def test_every_palette_and_method(self):
        src = scene()
        for name, pal in PALETTES.items():
            for m in dither.METHODS:
                q = imaging.render(src, (200, 120, 0), pal, {"dither": m})
                used = {c for _, c in q.convert("RGB").getcolors(1000)}
                self.assertTrue(used <= set(pal), (name, m, used))
                self.assertIn(B, used)
                self.assertIn(W, used)

    def test_no_accent_speckles_in_neutral_and_dark_areas(self):
        src = scene()
        for name in ("bwr", "bwy", "bwry"):
            q = imaging.render(src, (200, 120, 0), PALETTES[name], {"dither": "fs"}).convert("RGB")
            grey = q.crop((0, 40, 200, 80)).getcolors(1000)
            dark = q.crop((0, 80, 200, 120)).getcolors(1000)
            accent = lambda cs: sum(n for n, c in cs if c not in (W, B))
            self.assertEqual(accent(grey), 0, name)
            self.assertLess(accent(dark), 0.01 * 200 * 40, name)

    def test_saturated_colours_use_their_ink(self):
        yellow = Image.new("RGB", (40, 40), (250, 230, 20))
        red = Image.new("RGB", (40, 40), (220, 20, 20))
        q = imaging.render(yellow, (40, 40, 0), PALETTES["bwy"], {}).convert("RGB")
        self.assertGreater(dict((c, n) for n, c in q.getcolors(10)).get(Y, 0), 1200)
        q = imaging.render(red, (40, 40, 0), PALETTES["bwry"], {}).convert("RGB")
        self.assertGreater(dict((c, n) for n, c in q.getcolors(10)).get(R, 0), 1000)
        q = imaging.render(red, (40, 40, 0), PALETTES["bwr"], {"accents": False}).convert("RGB")
        self.assertNotIn(R, dict((c, n) for n, c in q.getcolors(10)))

    def test_grey_level_is_kept(self):
        # linear-light diffusion: the share of white dots matches the grey's linear luminance
        for v in (64, 128, 200):
            q = imaging.render(Image.new("RGB", (64, 64), (v, v, v)), (64, 64, 0), PALETTES["bw"], {}).convert("L")
            share = sum(1 for p in q.tobytes() if p == 255) / 4096
            lin = dither._LIN[v]
            self.assertAlmostEqual(share, lin, delta=0.03)

    def test_hull_projection(self):
        pts = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        self.assertEqual([round(v, 6) for v in dither.hull_project((0.25, 0.25, 0), pts)], [0.25, 0.25, 0])
        self.assertEqual([round(v, 6) for v in dither.hull_project((0.25, 0.25, 5), pts)], [0.25, 0.25, 0])
        self.assertEqual([round(v, 6) for v in dither.hull_project((2, 2, 0), pts)], [0.5, 0.5, 0])


class TestBuffer(unittest.TestCase):
    def test_roundtrip_all_rotations_and_palettes(self):
        img = scene(296, 128)
        for dims in ((296, 128, 1), (152, 152, 0), (264, 176, 1), (400, 300, 0)):
            for pal in PALETTES.values():
                q = imaging.render(img, dims, pal, {"dither": "fs"})
                buf = imaging.to_buffer(q, dims)
                w, h, _ = dims
                self.assertEqual(len(buf), 2 * ((w + 7) // 8 if dims[2] == 0 else (h + 7) // 8) * (h if dims[2] == 0 else w))
                self.assertEqual(imaging.from_buffer(buf, dims, pal).tobytes(), imaging.preview(q).tobytes(), (dims, len(pal)))

    def test_rotated_buffer_orientation(self):
        # a single black pixel at the image's top-left lands at buffer (x=0, y=w-1) for rotation 1
        img = Image.new("RGB", (296, 128), "white")
        ImageDraw.Draw(img).point((0, 0), fill="black")
        q = imaging.render(img, (296, 128, 1), PALETTES["bwr"], {"dither": "none"})
        buf = imaging.to_buffer(q, (296, 128, 1))
        row = 128 // 8
        self.assertEqual(buf[295 * row], 0x80)
        self.assertEqual(sum(buf), 0x80)

    def test_bwry_planes(self):
        q = Image.frombytes("P", (8, 1), bytes([0, 1, 2, 3, 0, 1, 2, 3]))
        buf = imaging.to_buffer(q, (8, 1, 0))
        self.assertEqual(buf, bytes([0b01010101, 0b00110011]))

    def test_options(self):
        o = imaging.options({"fit": "fill", "dither": "1", "rotate": "90", "scale": "9", "brightness": "-500"})
        self.assertEqual((o["fit"], o["dither"], o["rotate"], o["scale"], o["brightness"]), ("cover", "fs", 90, 8.0, -100))
        for bad in ({"fit": "zoom"}, {"dither": "magic"}, {"rotate": 45}, {"scale": "x"}):
            with self.assertRaises(ValueError):
                imaging.options(bad)

    def test_geometry(self):
        tall = Image.new("RGB", (100, 400), (0, 0, 0))
        q = imaging.render(tall, (200, 100, 0), PALETTES["bw"], {"fit": "contain", "dither": "none"}).convert("RGB")
        self.assertEqual(q.getpixel((0, 50)), W)      # letterboxed left/right
        self.assertEqual(q.getpixel((100, 50)), B)
        q = imaging.render(tall, (200, 100, 0), PALETTES["bw"], {"fit": "contain", "offset_x": -1, "dither": "none"}).convert("RGB")
        self.assertEqual(q.getpixel((5, 50)), B)      # moved to the left edge
        q = imaging.render(tall, (200, 100, 0), PALETTES["bw"], {"fit": "stretch", "dither": "none"}).convert("RGB")
        self.assertEqual(q.getcolors(4), [(20000, B)])


if __name__ == "__main__":
    unittest.main()
