"""Draw the ReadAloud logo -> assets/readaloud.ico (16-256 px) and assets/readaloud.png (512 px).

Design: indigo-to-violet rounded tile, white speaker, and three amber sound waves
(amber matches the word highlight in the reading window).
"""
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024  # draw large, then downscale for smooth edges


def tile(top: str, bottom: str) -> Image.Image:
    grad = Image.linear_gradient("L").resize((S, S))
    img = Image.composite(Image.new("RGBA", (S, S), bottom), Image.new("RGBA", (S, S), top), grad)
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((40, 40, S - 40, S - 40), radius=230, fill=255)
    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    # soft top sheen
    sheen = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).rounded_rectangle((40, 40, S - 40, S // 2), radius=230, fill=(255, 255, 255, 22))
    return Image.alpha_composite(out, Image.composite(sheen, Image.new("RGBA", (S, S), (0, 0, 0, 0)), mask))


def thick_arc(d: ImageDraw.ImageDraw, cx, cy, r, a0, a1, width, color) -> None:
    import math

    d.arc((cx - r, cy - r, cx + r, cy + r), start=a0, end=a1, fill=color, width=width)
    for a in (a0, a1):  # round the ends
        x = cx + (r - width / 2) * math.cos(math.radians(a))
        y = cy + (r - width / 2) * math.sin(math.radians(a))
        d.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=color)


img = tile("#4F46E5", "#7C3AED")
d = ImageDraw.Draw(img)
white, amber = (255, 255, 255, 255), (255, 213, 79, 255)
# speaker
d.rounded_rectangle((200, 405, 340, 619), radius=36, fill=white)
d.polygon([(320, 405), (500, 262), (500, 762), (320, 619)], fill=white)
d.rounded_rectangle((470, 262, 530, 762), radius=30, fill=white)
# waves
for r, alpha in ((150, 255), (265, 235), (380, 205)):
    thick_arc(d, 500, 512, r, -42, 42, 62, (*amber[:3], alpha))

out = Path(__file__).resolve().parent / "assets"
out.mkdir(exist_ok=True)
img.save(out / "readaloud.ico", sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])
img.resize((512, 512), Image.LANCZOS).save(out / "readaloud.png")
img.resize((36, 36), Image.LANCZOS).save(out / "readaloud-36.png")  # settings window sidebar
print("wrote", out / "readaloud.ico")
