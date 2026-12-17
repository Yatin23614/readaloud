"""Draw the ReadAloud app icon (speaker + sound waves on a rounded tile) -> assets/readaloud.ico"""
from pathlib import Path

from PIL import Image, ImageDraw

S = 256
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((8, 8, S - 8, S - 8), radius=52, fill=(31, 36, 48, 255))
# speaker
d.rectangle((52, 104, 92, 152), fill=(230, 237, 243, 255))
d.polygon([(92, 104), (136, 66), (136, 190), (92, 152)], fill=(230, 237, 243, 255))
# waves (yellow, like the word highlight)
for i, r in enumerate((34, 62, 90)):
    box = (136 - r, 128 - r, 136 + r, 128 + r)
    d.arc(box, start=-48, end=48, fill=(255, 213, 79, 255 - i * 40), width=14)

out = Path(__file__).resolve().parent / "assets"
out.mkdir(exist_ok=True)
img.save(out / "readaloud.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
img.save(out / "readaloud.png")
print("wrote", out / "readaloud.ico")
