"""Draws assets/icon.png and assets/icon.ico (needs Pillow). Run: python tools/make_icon.py"""
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024  # drawn large, scaled down for smooth edges
BG, BG2 = (22, 62, 74), (14, 40, 50)
FOLDER, FOLDER_BACK = (245, 190, 70), (214, 150, 40)
NOTE = (18, 50, 60)
ARROW = (120, 220, 190)


def draw() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # rounded square background with a subtle vertical gradient
    bg = Image.new("RGBA", (S, S))
    bd = ImageDraw.Draw(bg)
    for y in range(S):
        t = y / S
        bd.line([(0, y), (S, y)], fill=tuple(int(BG[i] + (BG2[i] - BG[i]) * t) for i in range(3)) + (255,))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([24, 24, S - 24, S - 24], radius=210, fill=255)
    img.paste(bg, (0, 0), mask)

    # folder: back tab + back + front
    d.rounded_rectangle([130, 300, 470, 420], radius=45, fill=FOLDER_BACK)
    d.rounded_rectangle([130, 350, 894, 800], radius=60, fill=FOLDER_BACK)
    d.rounded_rectangle([130, 440, 894, 800], radius=60, fill=FOLDER)

    # music note on the folder front
    cx, cy = 512, 625
    d.ellipse([cx - 120, cy + 20, cx - 20, cy + 100], fill=NOTE)       # head 1
    d.ellipse([cx + 50, cy - 20, cx + 150, cy + 60], fill=NOTE)        # head 2
    d.rectangle([cx - 38, cy - 130, cx - 18, cy + 60], fill=NOTE)      # stem 1
    d.rectangle([cx + 132, cy - 170, cx + 152, cy + 20], fill=NOTE)    # stem 2
    d.polygon([(cx - 38, cy - 130), (cx + 152, cy - 170), (cx + 152, cy - 110), (cx - 38, cy - 70)], fill=NOTE)  # beam

    # sort arrows (up and down) at the top right, over the background
    ax = 800
    d.polygon([(ax - 55, 215), (ax, 140), (ax + 55, 215)], fill=ARROW)
    d.rectangle([ax - 18, 210, ax + 18, 290], fill=ARROW)
    d.polygon([(ax + 130 - 55, 215), (ax + 130, 290), (ax + 130 + 55, 215)], fill=ARROW)
    d.rectangle([ax + 130 - 18, 140, ax + 130 + 18, 220], fill=ARROW)
    return img


def main() -> None:
    out = Path(__file__).resolve().parent.parent / "assets"
    out.mkdir(exist_ok=True)
    big = draw()
    big.resize((512, 512), Image.LANCZOS).save(out / "icon.png")
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]
    big.resize((256, 256), Image.LANCZOS).save(out / "icon.ico", sizes=sizes)
    print("written", out)


if __name__ == "__main__":
    main()
