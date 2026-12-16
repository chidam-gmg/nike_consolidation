"""One image preparation for history and targets (from Kathi's visual-search notebook): EXIF orientation, transparency
flattened on white, padded to a square with the corner colour. SP27 line-sheet images are ~95 px, so every image is first
reduced to LOWRES px on its long side: history and targets are then compared at the same detail."""
from PIL import Image, ImageOps

LOWRES = 96


def prepare(im: Image.Image, size: int = 224, lowres: int | None = LOWRES) -> Image.Image:
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        im = bg
    elif im.mode != "RGB":
        im = im.convert("RGB")
    if lowres and max(im.size) > lowres:
        im.thumbnail((lowres, lowres), Image.Resampling.LANCZOS)
    w, h = im.size
    if w != h:
        side = max(w, h)
        sq = Image.new("RGB", (side, side), im.getpixel((0, 0)))
        sq.paste(im, ((side - w) // 2, (side - h) // 2))
        im = sq
    return im.resize((size, size), Image.Resampling.BICUBIC)
