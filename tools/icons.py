"""做四个软件的图标，每个软件一个头像和底色。消费端是鹦鹉，其余是雀魂官方 Q 版表情。需要 Pillow、numpy、opencv。

    python icons.py          写到消费端、控制台、公告台、管理页
    python icons.py 预览.png  只拼一张预览图
素材在 tools/art（鹦鹉是群主给的表情图，雀魂表情版权归游戏方）。换角色就换素材，再改下面 APPS。
"""
import os
import base64
import io
import re
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CONSOLE = Path(os.environ.get("MAHJONGTECH_CONSOLE_ROOT") or ROOT.parent / "riichi-app").resolve()
DOTS = {"ok": "#34d399", "partial": "#fbbf24", "down": "#7c809a", "busy": "#818cf8"}
# 素材、底色上下、头像取景（中心 x、y、边长，按原图像素算）、小尺寸取景
APPS = {
    "consumer": ("parrot.png", "#9aa2ff", "#4f46e5", (120, 120, 250), (112, 130, 222)),
    "console": ("erjietang-12.png", "#2dd4bf", "#155e75", (60, 60, 122), (58, 60, 92)),
    "admin": ("yiji-0.png", "#fb7185", "#9d174d", (60, 60, 122), (50, 64, 92)),
    "studio": ("yiji-11.png", "#fbbf24", "#c2410c", (60, 60, 122), (60, 62, 96)),
}


def big(name):
    """放大到 8 倍：透明度和颜色分开处理，边缘不发黑"""
    a = np.asarray(Image.open(HERE / "art" / name).convert("RGBA")).astype(np.float32) / 255
    rgb, al = a[..., :3] * a[..., 3:], a[..., 3]
    for _ in range(3):
        size = (rgb.shape[1] * 2, rgb.shape[0] * 2)
        rgb, al = (cv2.resize(x, size, interpolation=cv2.INTER_CUBIC) for x in (rgb, al))
        rgb = rgb + .55 * (rgb - cv2.GaussianBlur(rgb, (0, 0), 1.6))
        rgb, al = rgb.clip(0, 1), al.clip(0, 1)
    al = ((al - .5) * 2.2 + .5).clip(0, 1)
    rgb = np.minimum(rgb / np.maximum(al, .05)[..., None], 1)
    return Image.fromarray((np.dstack([rgb, al]) * 255).astype(np.uint8), "RGBA")


ART = {k: big(v[0]) for k, v in APPS.items()}


def draw(app, size, dot=None):
    n = 1024
    _, top, low, wide, close = APPS[app]
    cx, cy, side = close if size <= 40 or dot else wide
    mask = Image.new("L", (n, n)); ImageDraw.Draw(mask).rounded_rectangle((0, 0, n - 1, n - 1), 236, 255)
    grad = Image.linear_gradient("L").resize((n, n))
    img = Image.composite(Image.new("RGBA", (n, n), low), Image.new("RGBA", (n, n), top), grad)
    if size > 40:  # 大图标背后加一圈柔光
        glow = Image.new("RGBA", (n, n)); ImageDraw.Draw(glow).ellipse((170, 90, 854, 774), "#ffffff48")
        img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(90)))
    k = 8
    face = ART[app].crop([int(v * k) for v in (cx - side / 2, cy - side / 2, cx + side / 2, cy + side / 2)]).resize((n, n), Image.LANCZOS)
    shade = Image.new("RGBA", (n, n), "#140f3c"); shade.putalpha(face.getchannel("A").filter(ImageFilter.GaussianBlur(26)).point(lambda v: v * 3 // 5))
    img.alpha_composite(shade); img.alpha_composite(face)
    img.putalpha(mask)
    if dot:
        d = ImageDraw.Draw(img); d.ellipse((560, 560, 1024, 1024), "#151823"); d.ellipse((625, 625, 975, 975), DOTS[dot])
    out = img.resize((size, size), Image.LANCZOS)
    return out.filter(ImageFilter.UnsharpMask(.6, 60, 0)) if size <= 48 else out


SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def ico(app, path):
    pics = [draw(app, x) for x in SIZES]
    pics[-1].save(path, sizes=[(x, x) for x in SIZES], append_images=pics[:-1])


def tauri(app, out):
    for name, size in (("icon.png", 1024), ("128x128.png", 128), ("128x128@2x.png", 256), ("32x32.png", 32)):
        draw(app, size).save(out / name)
    ico(app, out / "icon.ico")
    for k in DOTS:
        draw(app, 64, k).save(out / f"tray-{k}.png")
        for x in (16, 20, 24, 28, 32, 40, 48):
            draw(app, x, k).save(out / "tray" / f"{k}-{x}.png")


def web_mark(app, page):
    """管理页里的头像直接写进网页，登录服务不用另外放图片"""
    b = io.BytesIO(); draw(app, 112).save(b, "WEBP", quality=88)
    url = "data:image/webp;base64," + base64.b64encode(b.getvalue()).decode()
    text = page.read_text("utf-8")
    page.write_text(re.sub(r"data:image/webp;base64,[A-Za-z0-9+/=]+", lambda _: url, text), "utf-8", newline="\n")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sheet = Image.new("RGB", (1000, 4 * 270), "#20232f")
        for r, app in enumerate(APPS):
            x = 10
            for s in (256, 128, 64, 48, 32, 24, 16):
                p = draw(app, s); sheet.paste(p, (x, r * 270 + 7), p); x += s + 14
            for i, k in enumerate(DOTS):
                for j, s in enumerate((32, 16)):
                    p = draw(app, s, k); sheet.paste(p, (660 + i * 44, r * 270 + 90 + j * 44), p)
        sheet.save(sys.argv[1]); raise SystemExit
    if not all((CONSOLE / d).is_dir() for d in ("public", "src-tauri", "studio")):
        raise SystemExit("请将 MAHJONGTECH_CONSOLE_ROOT 指向控制台源码。未修改图标。")
    tauri("consumer", ROOT / "desktop/src-tauri/icons")
    draw("consumer", 256).save(ROOT / "desktop/src/icon.png", optimize=True)
    tauri("console", CONSOLE / "src-tauri/icons")
    draw("console", 256).save(CONSOLE / "public/app-icon.png", optimize=True)
    ico("admin", ROOT / "admin/icons/icon.ico")
    draw("admin", 256).save(ROOT / "admin/icons/icon.png", optimize=True)
    web_mark("admin", ROOT / "cloud/src/admin.html")
    ico("studio", CONSOLE / "studio/studio.ico")
    print("ok")
