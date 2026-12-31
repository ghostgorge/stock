"""画图标：三根 K 线。只在改图标时运行：python packaging/icon.py（需要 Pillow）"""

from pathlib import Path

from PIL import Image, ImageDraw

N = 1024
im = Image.new("RGBA", (N, N))
d = ImageDraw.Draw(im)
d.rounded_rectangle((32, 32, N - 32, N - 32), 200, fill="#1f5fc4")
for x, top, a, b, bottom, solid in ((270, 440, 520, 760, 840, True), (512, 300, 380, 640, 740, False), (754, 170, 250, 500, 600, False)):
    d.line((x, top, x, bottom), fill="white", width=36)
    d.rounded_rectangle((x - 78, a, x + 78, b), 20, fill="white" if solid else "#1f5fc4", outline="white", width=36)
im.save(Path(__file__).with_name("astock.ico"), sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
