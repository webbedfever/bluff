"""Player cutouts for 2K Matchups: transparent background, only the main player, consistent framing.
Originals are never modified; output goes to a separate folder."""
import sys
import numpy as np
from PIL import Image, ImageFilter
import pillow_avif, pillow_jxl  # noqa: F401  (decoders)
from rembg import new_session, remove
from scipy import ndimage

MIN_SIDE = 1400          # smaller photos are upscaled to about this before cutting out
OUT_H = 1200             # every cutout is this tall (full player, with a little room)
_sessions = {}


def session(model):
    if model not in _sessions:
        _sessions[model] = new_session(model)
    return _sessions[model]


def load(path):
    im = Image.open(path)
    im.seek(0)
    return im.convert("RGB")


def upscale(im):
    """Lanczos upscaling for small photos, with a light unsharp mask (no heavy sharpening)."""
    long = max(im.size)
    if long >= MIN_SIDE:
        return im, 1.0
    f = min(3.0, MIN_SIDE / long)
    big = im.resize((round(im.width * f), round(im.height * f)), Image.LANCZOS)
    return big.filter(ImageFilter.UnsharpMask(radius=1.4, percent=35, threshold=3)), f


def main_subject(alpha):
    """Keep only the main person: the largest, most central solid shape in the mask."""
    solid = alpha > 128
    labels, n = ndimage.label(solid)
    if n == 0:
        return alpha
    h, w = alpha.shape
    best, best_score = 0, -1
    for i, sl in enumerate(ndimage.find_objects(labels), start=1):
        area = (labels[sl] == i).sum()
        cy, cx = (sl[0].start + sl[0].stop) / 2 / h, (sl[1].start + sl[1].stop) / 2 / w
        score = area * (1.15 - min(1.0, abs(cx - 0.5) * 1.4 + abs(cy - 0.5) * 0.6))
        if score > best_score:
            best, best_score = i, score
    keep = ndimage.binary_dilation(labels == best, iterations=6)
    return np.where(keep, alpha, 0).astype(np.uint8)


def cutout(path, model="birefnet-portrait"):
    im, factor = upscale(load(path))
    rgba = remove(im, session=session(model), post_process_mask=True)
    a = main_subject(np.array(rgba.split()[-1]))
    rgba.putalpha(Image.fromarray(a))
    box = Image.fromarray(a).point(lambda v: 255 if v > 24 else 0).getbbox()
    if not box:
        return None, factor
    l, t, r, b = box
    pad_x, pad_top = int((r - l) * 0.06), int((b - t) * 0.05)
    l, r, t = max(0, l - pad_x), min(rgba.width, r + pad_x), max(0, t - pad_top)
    crop = rgba.crop((l, t, r, b))
    scale = OUT_H / crop.height
    if scale < 1:
        crop = crop.resize((round(crop.width * scale), OUT_H), Image.LANCZOS)
    return crop, factor


if __name__ == "__main__":
    out, f = cutout(sys.argv[1], sys.argv[3] if len(sys.argv) > 3 else "birefnet-portrait")
    out.save(sys.argv[2])
