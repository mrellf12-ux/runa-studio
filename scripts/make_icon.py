"""Рисует favicon.ico для «Руны» (требуется Pillow, только для разработки)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "runa_studio" / "web" / "favicon.ico"

S = 1024


def lerp(a: int, b: int, t: float) -> int:
    return round(a + (b - a) * t)


def main() -> None:
    image = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    background = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(background)
    for y in range(S):
        t = y / (S - 1)
        color = (
            lerp(27, 9, t),
            lerp(39, 14, t),
            lerp(59, 24, t),
            255,
        )
        draw.line([(0, y), (S, y)], fill=color)

    # Тёплое свечение в верхней части.
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([-260, -380, 760, 500], fill=(231, 177, 95, 74))
    gd.ellipse([160, 550, 1150, 1300], fill=(104, 201, 193, 36))
    glow = glow.filter(ImageFilter.GaussianBlur(130))
    background = Image.alpha_composite(background, glow)

    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([26, 26, S - 26, S - 26], radius=230, fill=255)
    image.paste(background, (0, 0), mask)

    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)

    # Тонкий круг и рамка.
    ld.ellipse([142, 142, S - 142, S - 142], outline=(231, 177, 95, 54), width=9)
    ld.rounded_rectangle(
        [26, 26, S - 26, S - 26],
        radius=230,
        outline=(231, 177, 95, 125),
        width=8,
    )

    points = [(286, 720), (286, 300), (738, 724), (738, 304)]
    # Свечение руны.
    rune_glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    rgd = ImageDraw.Draw(rune_glow)
    rgd.line(points, fill=(231, 177, 95, 160), width=76, joint="curve")
    for x, y in points:
        rgd.ellipse([x - 38, y - 38, x + 38, y + 38], fill=(231, 177, 95, 160))
    rune_glow = rune_glow.filter(ImageFilter.GaussianBlur(34))
    layer = Image.alpha_composite(layer, rune_glow)

    ld = ImageDraw.Draw(layer)
    ld.line(points, fill=(245, 207, 143, 255), width=70, joint="curve")
    for x, y in points:
        ld.ellipse([x - 35, y - 35, x + 35, y + 35], fill=(245, 207, 143, 255))

    # Тонкий блик по верхней левой грани.
    ld.line([(286, 330), (286, 555)], fill=(255, 239, 205, 90), width=10)
    ld.line([(738, 340), (738, 555)], fill=(255, 239, 205, 70), width=10)

    image = Image.alpha_composite(image, layer)
    image = image.resize((256, 256), Image.Resampling.LANCZOS)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    image.save(
        OUT,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    print(f"Иконка сохранена: {OUT}")


if __name__ == "__main__":
    main()
