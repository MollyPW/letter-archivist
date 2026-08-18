"""Generate sample letter images so the app can be tried out before you
have any scans -- and so the test script has something to work on.

    python tools/make_sample_letters.py [output_folder]

Produces a few typed sheets, one deliberately shot at an angle on a dark
tabletop (to exercise page detection), and one written in a wobbly hand
(to exercise the handwriting path).
"""

from __future__ import annotations

import math
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

SERIF = ["/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
         r"C:\Windows\Fonts\times.ttf", "/Library/Fonts/Times New Roman.ttf"]
ITALIC = ["/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
          r"C:\Windows\Fonts\timesi.ttf", "/Library/Fonts/Times New Roman Italic.ttf"]
MONO = ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        r"C:\Windows\Fonts\cour.ttf", "/Library/Fonts/Courier New.ttf"]


def font(candidates, size):
    for path in candidates:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def paper(width=1700, height=2200, tint=(250, 245, 231)):
    image = Image.new("RGB", (width, height), tint)
    noise = Image.effect_noise((width, height), 14).convert("L")
    image = Image.composite(image, Image.new("RGB", (width, height), (238, 231, 214)),
                            noise.point(lambda value: 255 if value > 128 else 0))
    return image


def typed_sheet(lines, seed=1):
    random.seed(seed)
    image = paper()
    draw = ImageDraw.Draw(image)
    typeface = font(MONO, 40)
    y = 190
    for line in lines:
        x = 190
        for character in line:
            draw.text((x + random.uniform(-0.7, 0.7), y + random.uniform(-1.2, 1.2)),
                      character, font=typeface, fill=(38, 34, 30))
            x += typeface.getlength(character)
        y += 62
    return image.filter(ImageFilter.GaussianBlur(0.4))


def handwritten_sheet(lines, seed=7):
    """Wobbly slanted italic -- close enough to cursive to make OCR struggle."""
    random.seed(seed)
    image = paper(tint=(248, 242, 226))
    draw = ImageDraw.Draw(image)
    pen = font(ITALIC, 52)
    y = 200
    for line in lines:
        x = 180 + random.uniform(-8, 8)
        baseline_drift = random.uniform(-0.02, 0.02)
        for index, character in enumerate(line):
            jitter_y = math.sin(index * 0.6) * 5 + index * baseline_drift * 8
            draw.text((x, y + jitter_y + random.uniform(-3, 3)), character,
                      font=pen, fill=(41, 47, 78))
            x += pen.getlength(character) * random.uniform(0.82, 0.94)
        y += 88
    image = image.filter(ImageFilter.GaussianBlur(0.9))
    return ImageEnhance.Contrast(image).enhance(0.85)


def photograph(sheet, angle=-6.5, seed=3):
    """Put the sheet on a dark table, tilted, as a phone photo would."""
    random.seed(seed)
    background = Image.new("RGB", (2200, 2700), (54, 44, 36))
    noise = Image.effect_noise((2200, 2700), 20).convert("RGB")
    background = Image.blend(background, noise, 0.10)
    scaled = sheet.resize((int(sheet.width * 0.82), int(sheet.height * 0.82)))
    rotated = scaled.rotate(angle, expand=True, resample=Image.BICUBIC,
                            fillcolor=(54, 44, 36))
    background.paste(rotated, ((2200 - rotated.width) // 2, (2700 - rotated.height) // 2))
    # Uneven lamplight from the upper left.
    gradient = Image.new("L", background.size)
    gradient_draw = ImageDraw.Draw(gradient)
    for step in range(60):
        gradient_draw.ellipse([-600 + step * 12, -700 + step * 14,
                               1800 + step * 12, 2200 + step * 14],
                              fill=int(120 - step))
    return Image.composite(ImageEnhance.Brightness(background).enhance(1.18),
                           background, gradient)


def envelope_sheet(to_lines, from_lines, postmark_lines, seed=11):
    """An addressed envelope with a cancellation -- the thing that usually
    carries the only reliable date a letter has."""
    random.seed(seed)
    image = paper(width=2000, height=1150, tint=(246, 238, 220))
    draw = ImageDraw.Draw(image)
    hand = font(ITALIC, 46)
    small = font(SERIF, 26)

    y = 470
    for line in to_lines:
        x = 720 + random.uniform(-6, 6)
        for index, character in enumerate(line):
            draw.text((x, y + math.sin(index * 0.5) * 4), character, font=hand,
                      fill=(38, 44, 74))
            x += hand.getlength(character) * 0.9
        y += 74

    y = 120
    for line in from_lines:
        draw.text((150, y), line, font=small, fill=(70, 66, 60))
        y += 36

    # Stamp and a smudged circular cancellation over it.
    draw.rectangle([1560, 110, 1760, 360], fill=(196, 170, 150),
                   outline=(120, 100, 88), width=3)
    draw.text((1590, 300), "3c", font=small, fill=(90, 70, 60))
    centre = (1660, 235)
    for radius in (150, 138):
        draw.ellipse([centre[0] - radius, centre[1] - radius,
                      centre[0] + radius, centre[1] + radius],
                     outline=(58, 54, 52), width=5)
    postmark_font = font(SERIF, 34)
    for offset, line in enumerate(postmark_lines):
        width = postmark_font.getlength(line)
        draw.text((centre[0] - width / 2, centre[1] - 52 + offset * 40), line,
                  font=postmark_font, fill=(58, 54, 52))
    for _ in range(9):
        y_line = random.randint(120, 350)
        draw.line([(1810, y_line), (1960, y_line + random.randint(-8, 8))],
                  fill=(58, 54, 52), width=4)

    return image.filter(ImageFilter.GaussianBlur(0.6))


LETTER_ONE_A = [
    "Camp Shelby, Mississippi", "March 12, 1944", "",
    "My dearest Ruth,", "",
    "Your letter of the second came yesterday and I have",
    "read it four times already. The photograph of the",
    "garden made the whole barracks jealous. Sergeant",
    "Doyle says he has never seen tomatoes like it and I",
    "told him that is because he has never seen you work.",
    "",
    "We are up at five and drilling by six. The heat here",
    "is a thing I cannot describe to you properly. It sits",
    "on a man. But the mail comes at four and that is the",
    "hour the whole camp lives for.",
]
LETTER_ONE_B = [
    "I have put aside eleven dollars this month. Keep it",
    "for the roof if the roof needs it, and if it does not,",
    "buy yourself something foolish. That is an order from",
    "a man who outranks nobody.",
    "",
    "Tell Mother I have not forgotten her birthday. Tell",
    "Jimmy the fishing will keep until I am home.",
    "",
    "All my love, always,",
    "Walter",
]
LETTER_TWO = [
    "Thursday evening",
    "April 3rd, 1944",
    "",
    "Dear Walter,",
    "",
    "The roof held through the storm. I sat up with",
    "the lamp until two in case it did not, and I",
    "thought about you the entire time, which is",
    "not a complaint.",
    "",
    "Yours, Ruth",
]
LETTER_THREE = [
    "Camp Shelby", "May 30, 1944", "",
    "Dear Ruth,", "",
    "A short one tonight. We move Thursday and I",
    "cannot say where. Do not worry when the letters",
    "come slowly. They will come.",
    "",
    "Kiss the children for me.",
    "",
    "Walter",
]


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "sample_letters")
    out.mkdir(parents=True, exist_ok=True)

    typed_sheet(LETTER_ONE_A, seed=1).save(out / "letter01_sheet1.jpg", quality=92)
    typed_sheet(LETTER_ONE_B, seed=2).save(out / "letter01_sheet2.jpg", quality=92)
    photograph(handwritten_sheet(LETTER_TWO)).save(out / "letter02_sheet1.jpg", quality=90)
    photograph(typed_sheet(LETTER_THREE, seed=5), angle=4.0).save(
        out / "letter03_sheet1.jpg", quality=90)
    photograph(envelope_sheet(
        ["Mrs. Ruth Hollis", "418 Chestnut Street", "Marietta, Ohio"],
        ["Pvt. W. Hollis", "Co. B, 313th Inf.", "Camp Shelby, Miss."],
        ["CAMP SHELBY", "MISS.", "MAR 13 1944"]), angle=-2.5).save(
        out / "letter01_envelope.jpg", quality=90)

    print(f"Wrote 5 sample images to {out.resolve()}")


if __name__ == "__main__":
    main()
