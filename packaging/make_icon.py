"""Draws the app icon (1024x1024 PNG). Used by the build workflow."""

import sys

from PIL import Image, ImageDraw

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
# Rounded square background, blue gradient.
bg = Image.new("RGBA", (S, S))
bd = ImageDraw.Draw(bg)
for y in range(S):
    t = y / S
    bd.line([(0, y), (S, y)], fill=(int(40 + 30 * t), int(140 - 60 * t), int(255 - 40 * t), 255))
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle([40, 40, S - 40, S - 40], radius=220, fill=255)
img.paste(bg, (0, 0), mask)
# A 2x2 grid of photo tiles, one with a check mark.
pad, gap, tile = 230, 44, 260
for r in range(2):
    for c in range(2):
        x, y = pad + c * (tile + gap), pad + r * (tile + gap)
        d.rounded_rectangle([x, y, x + tile, y + tile], radius=48,
                            fill=(255, 255, 255, 235 if (r, c) != (1, 1) else 255))
x, y = pad + tile + gap, pad + tile + gap
d.line([(x + 60, y + 135), (x + 115, y + 190), (x + 205, y + 85)],
       fill=(30, 110, 240, 255), width=38, joint="curve")
img.save(sys.argv[1] if len(sys.argv) > 1 else "icon.png")
