"""Small anti-aliased icons drawn in code, so they look the same on every system.

    photo(root, "play", 20, "#ffffff")  ->  tk.PhotoImage (cached)

Each icon is a list of shapes on a 24 x 24 grid.
"""
import base64
import math
import struct
import tkinter as tk
import zlib


def _line(x1, y1, x2, y2, w=2.0):
    dx, dy = x2 - x1, y2 - y1
    n = dx * dx + dy * dy or 1

    def inside(x, y):
        t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / n))
        return (x - x1 - t * dx) ** 2 + (y - y1 - t * dy) ** 2 <= w * w / 4
    return inside


def _path(points, w=2.0):
    return [_line(*a, *b, w) for a, b in zip(points, points[1:])]


def _rect(x0, y0, x1, y1, r=1.0):
    def inside(x, y):
        dx, dy = max(x0 + r - x, x - x1 + r, 0), max(y0 + r - y, y - y1 + r, 0)
        return x0 <= x <= x1 and y0 <= y <= y1 and dx * dx + dy * dy <= r * r
    return inside


def _disc(cx, cy, r):
    return lambda x, y: (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _arc(cx, cy, r, a0, a1, w=2.0):
    """Part of a ring, angles in degrees, clockwise from 3 o'clock."""
    def inside(x, y):
        a = math.degrees(math.atan2(y - cy, x - cx)) % 360
        return abs(math.hypot(x - cx, y - cy) - r) <= w / 2 and (a - a0) % 360 <= a1 - a0
    return inside


def _poly(*pts):
    def inside(x, y):
        hit = False
        for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                hit = not hit
        return hit
    return inside


def _turn(shapes, deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))

    def wrap(f):
        return lambda x, y: f(12 + (x - 12) * c + (y - 12) * s, 12 - (x - 12) * s + (y - 12) * c)
    return [wrap(f) for f in shapes]


_PIN = [_rect(8.5, 3, 15.5, 5.5, 1), _poly((9.5, 5), (14.5, 5), (15, 11), (17.5, 14), (6.5, 14), (9, 11)),
        _line(12, 14, 12, 21, 1.8)]
_STAR = [_poly(*[(12 + r * math.sin(k * math.pi / 5), 12.6 - r * math.cos(k * math.pi / 5))
                 for k in range(10) for r in [9.6 if k % 2 == 0 else 4.2]])]

SHAPES = {
    "play": [_poly((7, 4), (20, 12), (7, 20))],
    "pause": [_rect(6, 4.5, 10, 19.5), _rect(14, 4.5, 18, 19.5)],
    "stop": [_rect(6, 6, 18, 18, 2)],
    "close": [_line(6.5, 6.5, 17.5, 17.5), _line(17.5, 6.5, 6.5, 17.5)],
    "minus": [_line(6, 12, 18, 12)],
    "plus": [_line(6, 12, 18, 12), _line(12, 6, 12, 18)],
    "pin": _turn(_PIN, 40),
    "pinned": _PIN,
    "up": _path([(6, 15), (12, 9), (18, 15)]),
    "down": _path([(6, 9), (12, 15), (18, 9)]),
    "star": _STAR,
    "speaker": [_rect(3, 9, 8, 15), _poly((6, 12), (13, 4.5), (13, 19.5)),
                _arc(12, 12, 4.5, 315, 405, 1.8), _arc(12, 12, 8.5, 315, 405, 1.8)],
    "voice": [_rect(9, 3, 15, 14, 3), _arc(12, 11, 6.5, 0, 180, 1.8), _line(12, 17.5, 12, 21, 1.8),
              _line(8.5, 21, 15.5, 21, 1.8)],
    "keyboard": [*_path([(3, 6), (21, 6), (21, 18), (3, 18), (3, 6)], 1.8), _line(8, 14.5, 16, 14.5, 1.8),
                 *[_disc(x, 10, 1.1) for x in (7, 10.4, 13.7, 17)]],
    "options": [_line(3, 7, 21, 7, 1.6), _line(3, 17, 21, 17, 1.6), _disc(9, 7, 3), _disc(15, 17, 3)],
}
_cache: dict = {}


def png(name: str, size: int, color: str) -> bytes:
    shapes, n = SHAPES[name], 4
    rgb = bytes(int(color[i:i + 2], 16) for i in (1, 3, 5))
    step = 24 / size / n
    rows = bytearray()
    for py in range(size):
        rows.append(0)
        for px in range(size):
            hits = 0
            for sy in range(n):
                y = (py * n + sy + 0.5) * step
                for sx in range(n):
                    x = (px * n + sx + 0.5) * step
                    hits += any(f(x, y) for f in shapes)
            rows += rgb + bytes([hits * 255 // (n * n)])

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b""))


def photo(root, name: str, size: int, color: str) -> tk.PhotoImage:
    key = (str(root.tk), name, size, color)
    if key not in _cache:
        _cache[key] = tk.PhotoImage(master=root, data=base64.b64encode(png(name, size, color)))
    return _cache[key]
