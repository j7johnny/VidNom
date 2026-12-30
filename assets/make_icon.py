"""產生 icon.ico（靛藍底、白色地球＋下載箭頭）。只在建置時使用。"""
from pathlib import Path

from PIL import Image, ImageDraw

S = 256
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((8, 8, S - 8, S - 8), radius=56, fill=(79, 70, 229))
d.ellipse((150, 26, 236, 112), outline=(255, 255, 255), width=8)      # 右上小地球＝萬用
d.line((193, 26, 193, 112), fill=(255, 255, 255), width=6)
d.line((150, 69, 236, 69), fill=(255, 255, 255), width=6)
w = (255, 255, 255)
d.rectangle((108, 48, 148, 140), fill=w)                       # 箭身
d.polygon([(64, 120), (192, 120), (128, 190)], fill=w)          # 箭頭
d.rounded_rectangle((56, 200, 200, 218), radius=8, fill=w)      # 底線
out = Path(__file__).with_name("icon.ico")
img.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("icon ->", out)
