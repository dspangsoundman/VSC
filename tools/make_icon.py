"""Draw the VSC icon (tools/icon.png, 1024 px, and tools/VSC.icns). Needs Pillow.

A dark glass tile, seven tracks as level bars, and a record light.
"""
import os
from PIL import Image, ImageDraw, ImageFilter

S = 4                                   # supersample
N = 1024 * S
HERE = os.path.dirname(os.path.abspath(__file__))


def grad(size, top, bottom):
    g = Image.new("RGB", (1, 256))
    for y in range(256):
        t = y / 255
        g.putpixel((0, y), tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return g.resize(size)


def rounded(box, r, fill_img=None, fill=None):
    m = Image.new("L", (N, N), 0)
    ImageDraw.Draw(m).rounded_rectangle(box, r, fill=255)
    layer = fill_img if fill_img else Image.new("RGB", (N, N), fill)
    return layer, m


img = Image.new("RGBA", (N, N), (0, 0, 0, 0))

# soft shadow under the tile
sh = Image.new("RGBA", (N, N), (0, 0, 0, 0))
ImageDraw.Draw(sh).rounded_rectangle((100 * S, 112 * S, 924 * S, 936 * S), 186 * S, fill=(0, 0, 0, 120))
img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(14 * S)))

# the tile: graphite, lighter at the top, with a thin bright rim
tile = (100 * S, 100 * S, 924 * S, 924 * S)
layer, m = rounded(tile, 186 * S, grad((N, N), (58, 62, 70), (16, 17, 20)))
img.paste(layer, (0, 0), m)
rim = Image.new("RGBA", (N, N), (0, 0, 0, 0))
ImageDraw.Draw(rim).rounded_rectangle(tile, 186 * S, outline=(255, 255, 255, 46), width=3 * S)
img.alpha_composite(rim)

# a sunk well for the bars
well = (188 * S, 250 * S, 836 * S, 774 * S)
layer, m = rounded(well, 70 * S, grad((N, N), (7, 8, 10), (20, 21, 25)))
img.paste(layer, (0, 0), m)
edge = Image.new("RGBA", (N, N), (0, 0, 0, 0))
ImageDraw.Draw(edge).rounded_rectangle(well, 70 * S, outline=(255, 255, 255, 22), width=2 * S)
img.alpha_composite(edge)

# seven tracks
heights = [0.42, 0.70, 0.93, 0.58, 0.82, 0.50, 0.30]
bw, gap = 54 * S, 30 * S
x0 = (N - (7 * bw + 6 * gap)) // 2
base, top = 716 * S, 308 * S
bars = grad((N, N), (255, 176, 96), (255, 106, 40))
bm = Image.new("L", (N, N), 0)
d = ImageDraw.Draw(bm)
for i, h in enumerate(heights):
    x = x0 + i * (bw + gap)
    d.rounded_rectangle((x, base - int((base - top) * h), x + bw, base), bw // 2, fill=255)
glow = Image.new("RGBA", (N, N), (255, 120, 50, 0))
glow.putalpha(bm.filter(ImageFilter.GaussianBlur(16 * S)).point(lambda v: v // 3))
img.alpha_composite(glow)
img.paste(bars, (0, 0), bm)

# the record light
cx, cy, r = 800 * S, 224 * S, 40 * S
g2 = Image.new("RGBA", (N, N), (229, 72, 77, 0))
gm = Image.new("L", (N, N), 0)
ImageDraw.Draw(gm).ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
g2.putalpha(gm.filter(ImageFilter.GaussianBlur(18 * S)).point(lambda v: v // 2))
img.alpha_composite(g2)
ImageDraw.Draw(img).ellipse((cx - r, cy - r, cx + r, cy + r), fill=(236, 78, 82, 255))
ImageDraw.Draw(img).ellipse((cx - r * 0.55, cy - r * 0.7, cx + r * 0.1, cy - r * 0.2), fill=(255, 150, 150, 120))

out = img.resize((1024, 1024), Image.LANCZOS)
out.save(os.path.join(HERE, "icon.png"))
out.save(os.path.join(HERE, "VSC.icns"), sizes=[(s, s) for s in (16, 32, 64, 128, 256, 512, 1024)])
print("wrote icon.png and VSC.icns")
