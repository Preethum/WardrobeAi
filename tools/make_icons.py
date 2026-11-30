"""Generate PWA PNG icons into wardrobe/static (run once: python tools/make_icons.py)."""
from pathlib import Path
from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "wardrobe" / "static"
BG, FG = (47, 93, 80), (255, 255, 255)


def icon(size: int, maskable: bool = False) -> Image.Image:
    S = size * 4  # supersample
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if maskable:
        d.rectangle([0, 0, S, S], fill=BG)
        pad = 0.2
    else:
        d.rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * .22), fill=BG)
        pad = 0.12
    # hanger: hook + triangle body, drawn in a box inset by pad
    x0, y0, w = S * pad, S * pad, S * (1 - 2 * pad)
    def p(u, v): return (x0 + u * w, y0 + v * w)
    lw = int(S * .045)
    d.arc([*p(.4, .0), *p(.62, .24)], start=180, end=420, fill=FG, width=lw)       # hook
    d.line([p(.51, .22), p(.51, .38)], fill=FG, width=lw)
    d.line([p(.51, .38), p(.04, .72), p(.04, .78), p(.96, .78), p(.96, .72), p(.51, .38)], fill=FG, width=lw, joint="curve")
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    icon(192).save(OUT / "icon-192.png")
    icon(512).save(OUT / "icon-512.png")
    icon(512, maskable=True).save(OUT / "icon-maskable-512.png")
    icon(180, maskable=True).save(OUT / "apple-touch-icon.png")  # iOS applies its own rounding
    print("icons written to", OUT)
