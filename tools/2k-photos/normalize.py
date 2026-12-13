"""Step 2 of the photo tool: put every player cutout on one canvas at one scale: the same head size, the head at the same height,
the body centered. Face *location* only (OpenCV's bundled Haar detector); nobody is identified."""
import json, os, sys
import cv2
import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage

CW, CH = 1100, 1200          # canvas
FACE_H = 205                 # target detected-face height (brows to chin), px
FACE_TOP = 130               # where the detected face box starts, px from the top
# Haar face detectors ship with opencv-python (cv2.data). Some builds leave the files out; point
# OCV_DATA at a folder that has them (e.g. unzipped from the opencv-python-headless wheel).
C = os.environ.get("OCV_DATA") or (getattr(getattr(cv2, "data", None), "haarcascades", "") or "")
C = C if C.endswith("/") else C + "/"
CASC = [cv2.CascadeClassifier(C + n) for n in ("haarcascade_frontalface_alt2.xml", "haarcascade_frontalface_default.xml",
                                               "haarcascade_profileface.xml")]


def find_face(im, override=None):
    a = np.array(im)[:, :, 3]
    rows = np.where(a.max(1) > 40)[0]
    top, bottom = int(rows[0]), int(rows[-1])
    if override:
        x, y, w, h = override
        W, H = im.size
        return (int(x * W), int(y * H), int(w * W), int(h * H)), top, bottom
    bg = Image.new("RGB", im.size, (128, 128, 128)); bg.paste(im, mask=im.getchannel("A"))
    g = cv2.cvtColor(np.array(bg), cv2.COLOR_RGB2GRAY)
    H, W = g.shape
    span = bottom - top
    best = None
    for ci, c in enumerate(CASC):
        for flip in ((False, True) if ci == 2 else (False,)):
            gg = cv2.flip(g, 1) if flip else g
            for (x, y, w, h) in c.detectMultiScale(gg, 1.04, 5, minSize=(int(W * 0.05), int(W * 0.05))):
                if flip:
                    x = W - x - w
                if not (top - 0.02 * span <= y <= top + 0.22 * span) or h > 0.30 * span:
                    continue                                   # a face is at the top of the body, not on the jersey
                score = h - abs(y - top) * 0.5 - ci * 5
                if best is None or score > best[0]:
                    best = (score, int(x), int(y), int(w), int(h))
    return (best[1:] if best else None), top, bottom


def normalize(im, face, adj=1.0):
    x, y, w, h = face
    a = np.array(im)[:, :, 3] > 40
    cut = a[-3:].any()                                          # the photo's frame cuts through the player
    s = FACE_H / h * adj
    chin = y + h
    band = a[chin: int(chin + 1.6 * h * 1.5)]
    torso_cx = np.nonzero(band)[1].mean() if band.any() else x + w / 2
    cx = 0.6 * (x + w / 2) + 0.4 * torso_cx
    big = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)
    if s > 1.6:
        big = big.filter(ImageFilter.UnsharpMask(radius=1.2, percent=30, threshold=3))
    ox = round(CW / 2 - cx * s)
    oy = round(FACE_TOP - y * s)
    canvas = Image.new("RGBA", (CW, CH), (0, 0, 0, 0))
    canvas.alpha_composite(big, (max(0, ox), max(0, oy)), (max(0, -ox), max(0, -oy)))
    # A photo that ends above the canvas bottom (a waist-up shot) fades out instead of stopping in a hard line.
    al = np.array(canvas.getchannel("A")).astype(np.float32)
    rows = np.where(al.max(1) > 40)[0]
    last = int(rows[-1]) if len(rows) else CH
    if last < CH - 12:
        if cut:                                                # a cut body, not feet standing on the floor
            fade = int(0.16 * (last - FACE_TOP))
            ramp = np.ones(CH, np.float32)
            ramp[last - fade: last + 1] = np.linspace(1, 0, fade + 1)
            al *= ramp[:, None]
    canvas.putalpha(Image.fromarray(al.clip(0, 255).astype(np.uint8)))
    return canvas, s


if __name__ == "__main__":
    src, out = sys.argv[1], sys.argv[2]
    over = json.loads(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] != "-" else None
    adj = float(sys.argv[4]) if len(sys.argv) > 4 else 1.0
    im = Image.open(src).convert("RGBA")
    face, top, bottom = find_face(im, over)
    if not face:
        print("NOFACE", src); sys.exit(2)
    c, s = normalize(im, face, adj)
    c.save(out, "WEBP", quality=88, alpha_quality=100, method=6)
    print(json.dumps({"src": src, "face": face, "scale": round(s, 2)}))


# Usage: python tools/2k-photos/normalize.py <cutout.webp> <out.webp> [face box x,y,w,h as fractions, or -] [scale adjust]
# Look at the result: if the face box landed on a jersey logo, give it the face box by hand.
