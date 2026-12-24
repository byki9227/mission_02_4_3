"""Generate OmniPost install icons for Android, iOS, and desktop."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ICONS_DIR = ROOT / "icons"
MASTER_SIZE = 1024
RENDER_SIZE = 2048


def _lerp(a: int, b: int, t: float) -> int:
    return int(round(a + (b - a) * t))


def _gradient_background(size: int) -> Image.Image:
    img = Image.new("RGB", (size, size), (11, 17, 32))
    pixels = img.load()
    for y in range(size):
        for x in range(size):
            nx = x / (size - 1)
            ny = y / (size - 1)
            t = (nx * 0.35) + (ny * 0.65)
            r = _lerp(11, 30, t)
            g = _lerp(17, 27, t)
            b = _lerp(32, 75, t)
            pixels[x, y] = (r, g, b)
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(glow)
    cx = cy = size // 2
    radius = int(size * 0.42)
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(99, 102, 241, 70))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=size * 0.08))
    return Image.alpha_composite(img.convert("RGBA"), glow)


def _draw_brand_mark(base: Image.Image, inset_ratio: float) -> Image.Image:
    size = base.size[0]
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    inset = size * inset_ratio
    box = size - (inset * 2)
    scale = box / 24.0

    def pt(x: float, y: float) -> tuple[float, float]:
        return (inset + (x * scale), inset + (y * scale))

    triangle = [pt(12, 2.4), pt(3.3, 18.8), pt(20.7, 18.8)]
    stroke = max(10, int(size * 0.028))
    draw.line(triangle + [triangle[0]], fill=(129, 140, 248, 255), width=stroke, joint="curve")
    for point in triangle:
        r = stroke / 2
        draw.ellipse((point[0] - r, point[1] - r, point[0] + r, point[1] + r), fill=(129, 140, 248, 255))

    stem_w = max(8, int(size * 0.02))
    top = pt(12, 3.4)
    bottom = pt(12, 18.2)
    draw.line([top, bottom], fill=(52, 211, 153, 255), width=stem_w)
    for point in (top, bottom):
        r = stem_w / 2
        draw.ellipse((point[0] - r, point[1] - r, point[0] + r, point[1] + r), fill=(52, 211, 153, 255))

    ticks = [
        (pt(18.1, 7.4), pt(22.1, 5.3)),
        (pt(19.3, 11.2), pt(22.6, 11.2)),
        (pt(18.1, 15.0), pt(22.1, 17.1)),
    ]
    tick_w = max(8, int(size * 0.018))
    for start, end in ticks:
        draw.line([start, end], fill=(56, 189, 248, 255), width=tick_w)
        for point in (start, end):
            r = tick_w / 2
            draw.ellipse((point[0] - r, point[1] - r, point[0] + r, point[1] + r), fill=(56, 189, 248, 255))

    glow = overlay.filter(ImageFilter.GaussianBlur(radius=size * 0.012))
    composed = Image.alpha_composite(base, glow)
    return Image.alpha_composite(composed, overlay)


def render_master(*, maskable: bool = False) -> Image.Image:
    canvas = _gradient_background(RENDER_SIZE)
    inset = 0.26 if maskable else 0.16
    canvas = _draw_brand_mark(canvas, inset)
    return canvas.resize((MASTER_SIZE, MASTER_SIZE), Image.Resampling.LANCZOS).convert("RGB")


def _save_png(image: Image.Image, path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    resized = image.resize((size, size), Image.Resampling.LANCZOS)
    resized.save(path, format="PNG", optimize=True)


def main() -> None:
    standard = render_master(maskable=False)
    maskable = render_master(maskable=True)

    master_dir = ICONS_DIR / "master"
    android_dir = ICONS_DIR / "android"
    ios_dir = ICONS_DIR / "ios"
    desktop_dir = ICONS_DIR / "desktop"

    _save_png(standard, master_dir / "omnipost-icon-1024.png", 1024)
    _save_png(maskable, master_dir / "omnipost-icon-maskable-1024.png", 1024)

    for size in (48, 72, 96, 144, 192, 512):
        _save_png(standard, android_dir / f"android-launcher-{size}.png", size)
    for size in (192, 512):
        _save_png(maskable, android_dir / f"android-maskable-{size}.png", size)

    ios_sizes = {
        "apple-touch-icon-120.png": 120,
        "apple-touch-icon-152.png": 152,
        "apple-touch-icon-167.png": 167,
        "apple-touch-icon-180.png": 180,
        "apple-touch-icon.png": 180,
    }
    for name, size in ios_sizes.items():
        _save_png(standard, ios_dir / name, size)

    desktop_sizes = {
        "favicon-16.png": 16,
        "favicon-32.png": 32,
        "favicon-48.png": 48,
        "desktop-icon-128.png": 128,
        "desktop-icon-192.png": 192,
        "desktop-icon-256.png": 256,
        "desktop-icon-512.png": 512,
    }
    for name, size in desktop_sizes.items():
        _save_png(standard, desktop_dir / name, size)

    ico_images = [
        standard.resize((size, size), Image.Resampling.LANCZOS)
        for size in (16, 32, 48, 64, 128, 256)
    ]
    desktop_dir.mkdir(parents=True, exist_ok=True)
    ico_images[-1].save(
        desktop_dir / "favicon.ico",
        format="ICO",
        sizes=[(im.width, im.height) for im in ico_images],
        append_images=ico_images[:-1],
    )
    print(f"Wrote install icons under {ICONS_DIR}")


if __name__ == "__main__":
    main()
