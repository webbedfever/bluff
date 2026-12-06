"""Bluff Sportsroom posters, drawn with Pillow.

Every word and number on a poster is typeset here from the story's verified facts
(never drawn by an image model, which garbles text). Backgrounds are designed in code
from the team's colors; an AI-made abstract background is an optional layer underneath.

Rights: posters don't use ESPN/NBA photos or NBA/team logos (not licensed for Bluff's
social posts). They use team colors, names, numbers and the Bluff mark. An admin can
attach a photo Bluff has a license for; it's then placed on the poster.
"""

import base64
import hashlib
import io
import os
import random
from pathlib import Path

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
except ImportError:  # pragma: no cover - Pillow missing: the server still starts; only posters can't be drawn
    Image = ImageChops = ImageDraw = ImageFilter = ImageFont = None


class PosterUnavailable(RuntimeError):
    """Pillow isn't installed (pip install -r requirements.txt)."""


def _need_pillow():
    if Image is None:
        raise PosterUnavailable("Posters need the Pillow package. Run: pip install -r backend/requirements.txt")

HERE = Path(__file__).parent
FONTS = HERE / "fonts"
ASSETS = HERE / "assets"
SIZES = {"landscape": (1600, 900), "square": (1080, 1080), "portrait": (1080, 1350)}
AMBER = (255, 178, 26)
INK = (10, 10, 12)


def font(name, size):
    files = {"display": "BigShouldersDisplay-Black.ttf", "display-x": "BigShouldersDisplay-ExtraBold.ttf",
             "ui": "Archivo-Medium.ttf", "ui-bold": "Archivo-Bold.ttf", "ui-x": "Archivo-ExtraBold.ttf"}
    return ImageFont.truetype(str(FONTS / files[name]), size)


def hex_rgb(value, fallback=(40, 40, 46)):
    v = str(value or "").lstrip("#")
    if len(v) != 6:
        return fallback
    try:
        return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return fallback


def lum(c):
    def ch(x):
        x /= 255
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(x) for x in c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def team_palette(team):
    """(primary, secondary, bright accent that reads on dark)."""
    p = hex_rgb((team or {}).get("color"), (36, 36, 44))
    s = hex_rgb((team or {}).get("alt_color"), (120, 120, 130))
    bright = max((p, s), key=lum)
    if lum(bright) < 0.12:
        bright = mix(bright, (255, 255, 255), 0.45)
    return p, s, bright


# ---------------------------------------------------------
# Backgrounds
# ---------------------------------------------------------

def designed_background(size, primary, secondary, seed):
    """Dark base, a team-color glow, diagonal light bands, halftone dots and grain."""
    w, h = size
    rnd = random.Random(seed)
    base = Image.new("RGB", size, INK)
    # Color glow from one corner
    glow = Image.new("L", size, 0)
    gd = ImageDraw.Draw(glow)
    cx, cy = (int(w * rnd.uniform(0.62, 0.85)), int(h * rnd.uniform(0.15, 0.45)))
    for r in range(int(max(w, h) * 1.1), 0, -12):
        gd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=int(255 * (1 - r / (max(w, h) * 1.1)) ** 1.6))
    glow = glow.filter(ImageFilter.GaussianBlur(40))
    color = Image.new("RGB", size, mix(primary, (0, 0, 0), 0.05))
    base = Image.composite(color, base, glow.point(lambda v: int(v * 0.85)))
    # Diagonal bands in the secondary color
    bands = Image.new("L", size, 0)
    bd = ImageDraw.Draw(bands)
    x = int(w * rnd.uniform(0.35, 0.55))
    for i in range(3):
        bw = rnd.randint(int(w * 0.03), int(w * 0.09))
        bd.polygon([(x, 0), (x + bw, 0), (x + bw - h * 0.55, h), (x - h * 0.55, h)], fill=rnd.randint(28, 60))
        x += bw + rnd.randint(int(w * 0.03), int(w * 0.08))
    base = Image.composite(Image.new("RGB", size, secondary), base, bands.filter(ImageFilter.GaussianBlur(1)))
    # Halftone dots fading toward the left
    dots = Image.new("L", size, 0)
    dd = ImageDraw.Draw(dots)
    step = max(14, w // 80)
    for yy in range(0, h + step, step):
        for xx in range(int(w * 0.45), w + step, step):
            t = (xx - w * 0.45) / (w * 0.55)
            r = 1 + t * step * 0.32
            dd.ellipse([xx - r, yy - r, xx + r, yy + r], fill=int(40 * t))
    base = Image.composite(Image.new("RGB", size, (255, 255, 255)), base, dots)
    # Left-side darkening so text always reads
    shade = Image.linear_gradient("L").rotate(90, expand=True).resize(size)
    shade = shade.point(lambda v: int(v * 0.78))
    base = Image.composite(Image.new("RGB", size, INK), base, shade)
    # Grain
    grain = Image.effect_noise(size, 18).point(lambda v: max(0, v - 120) // 6)
    base = ImageChops.add(base, Image.merge("RGB", [grain] * 3))
    return base


def ai_background(size, primary, secondary, kind):
    """Optional: an abstract, text-free, logo-free, people-free background from OpenAI's image API.
    Returns PNG bytes or raises. Costs roughly $0.01–0.05 per image (see the report)."""
    import requests

    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("OPENAI_API_KEY isn't set")
    model = os.getenv("SPORTSROOM_IMAGE_MODEL", "gpt-image-2").strip()
    prompt = (f"Abstract dramatic sports poster background for a basketball {kind.replace('_', ' ')} story. "
              f"Moody arena lighting, energetic diagonal light streaks, smoke and texture, colors rgb{primary} and rgb{secondary} "
              "on near-black. Absolutely no text, no letters, no numbers, no logos, no people, no faces, no jerseys, no brand marks.")
    r = requests.post("https://api.openai.com/v1/images/generations", timeout=120,
                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                      json={"model": model, "prompt": prompt, "size": "1536x1024", "quality": "medium", "n": 1})
    r.raise_for_status()
    data = r.json()["data"][0]
    raw = base64.b64decode(data["b64_json"]) if data.get("b64_json") else requests.get(data["url"], timeout=60).content
    Image.open(io.BytesIO(raw)).verify()
    return raw


def _cover(img, size):
    w, h = size
    scale = max(w / img.width, h / img.height)
    img = img.resize((int(img.width * scale + 0.5), int(img.height * scale + 0.5)), Image.LANCZOS)
    left, top = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((left, top, left + w, top + h))


# ---------------------------------------------------------
# Text helpers
# ---------------------------------------------------------

def fit(draw, text, name, max_w, start, minimum):
    size = start
    while size > minimum:
        f = font(name, size)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 4
    return font(name, minimum)


def text(draw, xy, s, f, fill, anchor="ls", spacing=0):
    if spacing:
        x, y = xy
        for ch in s:
            draw.text((x, y), ch, font=f, fill=fill, anchor=anchor)
            x += draw.textlength(ch, font=f) + spacing
        return x
    draw.text(xy, s, font=f, fill=fill, anchor=anchor)
    return xy[0] + draw.textlength(s, font=f)


def tag(draw, xy, label, fill=AMBER, ink=INK, size=30):
    f = font("ui-x", size)
    tw = draw.textlength(label, font=f) + 2 * len(label)
    x, y = xy
    pad = size * 0.55
    draw.rounded_rectangle([x, y, x + tw + pad * 2, y + size * 1.7], radius=6, fill=fill)
    text(draw, (x + pad, y + size * 1.22), label, f, ink, spacing=2)
    return y + size * 1.7


def watermark_number(img, s, color, box, alpha=70):
    """A huge outlined number/letters as a design element."""
    w, h = img.size
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    x0, y0, x1, y1 = box
    f = fit(d, s, "display", x1 - x0, int((y1 - y0) * 1.25), 80)
    d.text(((x0 + x1) / 2, y1), s, font=f, anchor="ms", fill=(*color, 0), stroke_width=max(3, w // 400), stroke_fill=(*color, alpha))
    img.alpha_composite(layer)


def brand(img, scale=1.0):
    mark = Image.open(ASSETS / "bluff_wordmark.png").convert("RGBA")
    w, h = img.size
    target = int(min(w, h) * 0.17 * scale)
    mark = mark.resize((target, int(mark.height * target / mark.width)), Image.LANCZOS)
    img.alpha_composite(mark, (w - target - int(w * 0.045), h - mark.height - int(h * 0.05)))


def footer(draw, img, facts, y):
    w, h = img.size
    f = font("ui-bold", int(h * 0.031))
    parts = []
    if facts.get("team") and facts.get("opponent") and facts.get("score", {}).get("team") is not None:
        s = facts["score"]
        a, b = facts["team"]["abbr"], facts["opponent"]["abbr"]
        parts.append(f"{a} {s['team']}  –  {s['opp']} {b}" + ("  ·  FINAL" if facts.get("final") else "  ·  LIVE"))
    if facts.get("date_label"):
        parts.append(facts["date_label"].upper())
    text(draw, (int(w * 0.06), y), "   ·   ".join(parts), f, (235, 235, 240), spacing=1)


# ---------------------------------------------------------
# Templates
# ---------------------------------------------------------

def _canvas(size, facts, style, bg_bytes, photo_bytes):
    team = facts.get("team") or {}
    primary, secondary, bright = team_palette(team)
    seed = f"{style}:{facts.get('game_id')}:{(facts.get('player') or {}).get('id')}"
    if bg_bytes:
        bg = _cover(Image.open(io.BytesIO(bg_bytes)).convert("RGB"), size)
        shade = Image.linear_gradient("L").rotate(90, expand=True).resize(size).point(lambda v: int(v * 0.8))
        bg = Image.composite(Image.new("RGB", size, INK), bg, shade)
    else:
        bg = designed_background(size, primary, secondary, seed)
    img = bg.convert("RGBA")
    if photo_bytes:
        w, h = size
        photo = Image.open(io.BytesIO(photo_bytes)).convert("RGBA")
        pw = int(w * 0.5)
        photo = _cover(photo, (pw, h))
        fade = Image.linear_gradient("L").rotate(90, expand=True).resize((pw, h)).point(lambda v: min(255, int((255 - v) * 2.2)))
        fade = ImageChops.invert(fade)
        photo.putalpha(ImageChops.multiply(photo.getchannel("A"), fade))
        img.alpha_composite(photo, (w - pw, 0))
    return img, primary, secondary, bright


def player_poster(facts, size, title, style, bg_bytes=None, photo_bytes=None):
    img, primary, secondary, bright = _canvas(size, facts, style, bg_bytes, photo_bytes)
    w, h = size
    d = ImageDraw.Draw(img)
    p, ln = facts["player"], facts["line"]
    if not photo_bytes:
        watermark_number(img, str(p.get("jersey") or facts["team"]["abbr"]), bright, (int(w * 0.52), int(h * 0.05), int(w * 0.97), int(h * 0.86)), 90)
    x = int(w * 0.06)
    y = tag(d, (x, int(h * 0.075)), title.upper(), size=int(h * 0.034))
    first, _, last = p["name"].partition(" ")
    last = last or first
    fn = font("display-x", int(h * 0.085))
    y += int(h * 0.11)
    text(d, (x, y), first.upper() if last != first else "", fn, (230, 230, 236), spacing=2)
    big = fit(d, last.upper(), "display", int(w * (0.86 if photo_bytes is None else 0.5)), int(h * 0.24), int(h * 0.09))
    y += int(big.size * 0.92)
    text(d, (x, y), last.upper(), big, (255, 255, 255))
    y += int(h * 0.05)

    if facts.get("triple_double"):
        cats = [(k, lab) for k, lab in (("pts", "PTS"), ("reb", "REB"), ("ast", "AST"), ("stl", "STL"), ("blk", "BLK")) if (ln.get(k) or 0) >= 10][:3]
        fx = font("display", int(h * 0.25))
        fl = font("ui-x", int(h * 0.036))
        cx = x
        y += int(fx.size * 0.86)
        for k, lab in cats:
            end = text(d, (cx, y), str(ln[k]), fx, (255, 255, 255))
            text(d, (cx + 6, y + int(h * 0.05)), lab, fl, bright, spacing=3)
            cx = end + int(w * 0.05)
        y += int(h * 0.135)
        rest = [f"{ln[k]} {lab}" for k, lab in (("pts", "PTS"), ("reb", "REB"), ("ast", "AST"), ("stl", "STL"), ("blk", "BLK"))
                if (k, lab) not in cats and ln.get(k)]
    else:
        fx = font("display", int(h * 0.30))
        y += int(fx.size * 0.84)
        end = text(d, (x, y), str(ln["pts"]), fx, (255, 255, 255))
        text(d, (end + int(w * 0.018), y - int(fx.size * 0.42)), "POINTS", font("display-x", int(h * 0.075)), bright, spacing=3)
        if facts.get("kind") == "breakout" and (facts.get("season_avg") or {}).get("pts") is not None:
            text(d, (end + int(w * 0.02), y - int(fx.size * 0.42) + int(h * 0.06)), f"SEASON AVERAGE: {facts['season_avg']['pts']}",
                 font("ui-bold", int(h * 0.028)), (200, 200, 208), spacing=2)
        y += int(h * 0.075)
        rest = [f"{ln[k]} {lab}" for k, lab in (("reb", "REB"), ("ast", "AST"), ("stl", "STL"), ("blk", "BLK")) if ln.get(k)]
        if ln.get("fga"):
            rest.append(f"{ln['fgm']}-{ln['fga']} FG")
    sub = font("ui-x", int(h * 0.04))
    text(d, (x, y), "   |   ".join(rest[:4]), sub, (240, 240, 245), spacing=1)
    footer(d, img, facts, int(h * 0.93))
    brand(img)
    return img


def team_poster(facts, size, title, style, bg_bytes=None, photo_bytes=None):
    img, primary, secondary, bright = _canvas(size, facts, style, bg_bytes, photo_bytes)
    w, h = size
    d = ImageDraw.Draw(img)
    t, o, s = facts["team"], facts["opponent"], facts["score"]
    if not photo_bytes:
        watermark_number(img, t["abbr"], bright, (int(w * 0.48), int(h * 0.08), int(w * 0.98), int(h * 0.8)), 85)
    x = int(w * 0.06)
    y = tag(d, (x, int(h * 0.075)), title.upper(), size=int(h * 0.034))
    words = (t.get("name") or t["abbr"]).upper()
    city, _, nick = words.rpartition(" ")
    y += int(h * 0.1)
    text(d, (x, y), city, font("display-x", int(h * 0.075)), (225, 225, 232), spacing=2)
    big = fit(d, nick or words, "display", int(w * 0.8), int(h * 0.22), int(h * 0.1))
    y += int(big.size * 0.92)
    text(d, (x, y), nick or words, big, (255, 255, 255))
    fx = font("display", int(h * 0.22))
    y += int(fx.size * 0.95)
    end = text(d, (x, y), str(s["team"]), fx, (255, 255, 255))
    end = text(d, (end + 20, y), "–", fx, bright)
    end = text(d, (end + 20, y), str(s["opp"]), fx, (160, 160, 170))
    text(d, (end + 30, y - int(fx.size * 0.15)), f"VS {o['abbr']}" if facts.get("home") else f"AT {o['abbr']}", font("display-x", int(h * 0.07)), (220, 220, 228), spacing=2)
    y += int(h * 0.075)
    kind = facts.get("kind")
    detail = {"comeback": f"CAME BACK FROM {facts.get('comeback', {}).get('deficit')} DOWN",
              "streak": f"{facts.get('streak')} STRAIGHT WINS",
              "blowout": f"WON BY {facts.get('margin')}",
              "offense": f"{s['team']} POINTS SCORED",
              "defense": f"HELD THE {o['abbr']} TO {s['opp']}"}.get(kind, "")
    text(d, (x, y), detail, font("ui-x", int(h * 0.042)), bright, spacing=2)
    footer(d, img, facts, int(h * 0.93))
    brand(img)
    return img


def night_poster(facts, size, title, style, bg_bytes=None, photo_bytes=None):
    leaders = facts["leaders"]
    img, primary, secondary, bright = _canvas(size, {"team": {}, **facts}, style, bg_bytes, photo_bytes)
    w, h = size
    d = ImageDraw.Draw(img)
    x = int(w * 0.06)
    y = tag(d, (x, int(h * 0.075)), title.upper(), size=int(h * 0.034))
    y += int(h * 0.13)
    text(d, (x, y), "TONIGHT'S TOP SCORERS", font("display", int(h * 0.11)), (255, 255, 255), spacing=2)
    y += int(h * 0.04)
    row_h = int(h * 0.16)
    for i, r in enumerate(leaders[:5]):
        yy = y + row_h * (i + 1) - int(row_h * 0.25)
        text(d, (x, yy), str(i + 1), font("display", int(h * 0.12)), AMBER)
        nm = fit(d, r["name"].upper(), "display-x", int(w * 0.52), int(h * 0.085), int(h * 0.05))
        text(d, (x + int(w * 0.07), yy - int(h * 0.025)), r["name"].upper(), nm, (255, 255, 255), spacing=1)
        text(d, (x + int(w * 0.07), yy + int(h * 0.03)), f"{r['team']} VS {r['opponent']}", font("ui-bold", int(h * 0.028)), (180, 180, 190), spacing=2)
        end = text(d, (int(w * 0.68), yy), str(r["pts"]), font("display", int(h * 0.12)), (255, 255, 255))
        text(d, (end + 12, yy), "PTS", font("ui-x", int(h * 0.03)), (200, 200, 210), spacing=2)
    text(d, (x, int(h * 0.93)), f"{facts['games']} GAMES  ·  {facts.get('date_label', '').upper()}", font("ui-bold", int(h * 0.031)), (235, 235, 240), spacing=1)
    brand(img)
    return img


DEFAULT_TITLES = {
    "triple_double": "Triple-double", "scoring": "{pts}-point night", "breakout": "Breakout night", "efficient": "Efficiency",
    "big_double": "Double-double", "comeback": "Comeback", "streak": "Win streak", "blowout": "Statement win",
    "offense": "Offensive explosion", "defense": "Lockdown defense", "night": "Nightly leaders", "manual": "Bluff Sportsroom",
    "stretch": "Last {n} games", "injury": "Injury update", "return": "Back in action", "roster_move": "Roster move",
    "news_injury": "Injury news", "news_return": "Return news", "news_transaction": "Breaking: trade", "news_signing": "Signing",
    "news_coaching": "Coaching news", "news_other": "NBA news",
}


def default_title(facts):
    t = DEFAULT_TITLES.get(facts.get("kind"), "Bluff Sportsroom")
    if facts.get("season_high") and facts.get("kind") in ("scoring", "breakout"):
        t = "Season high"
    if facts.get("kind") == "news_transaction" and facts.get("stage") not in ("completed", "agreed"):
        t = "Trade news"
    if facts.get("kind") == "return" and facts.get("stage") != "confirmed":
        t = "Return update"
    return t.format(pts=(facts.get("line") or {}).get("pts", ""), n=facts.get("n", ""))


def template_for(facts):
    if facts.get("kind") == "night":
        return "leaders"
    if facts.get("player"):
        return "player"
    if facts.get("team"):
        return "team"
    return "manual"


def manual_poster(facts, size, title, style, bg_bytes=None, photo_bytes=None):
    img, *_ = _canvas(size, facts, style, bg_bytes, photo_bytes)
    w, h = size
    d = ImageDraw.Draw(img)
    x = int(w * 0.06)
    y = tag(d, (x, int(h * 0.075)), title.upper(), size=int(h * 0.034))
    words = (facts.get("headline") or "").upper().split()
    lines, cur = [], ""
    f = font("display", int(h * 0.13))
    for word in words:
        trial = (cur + " " + word).strip()
        if d.textlength(trial, font=f) > w * 0.84 and cur:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    y += int(h * 0.16)
    for line in lines[:4]:
        text(d, (x, y), line, f, (255, 255, 255))
        y += int(f.size * 0.98)
    brand(img)
    return img


RENDER = {"player": player_poster, "team": team_poster, "leaders": night_poster, "manual": manual_poster}


def render(facts, title=None, style="", fmt="landscape", bg_bytes=None, photo_bytes=None, credit=None):
    """-> (jpeg_bytes, template, version). Raises ValueError if the result looks wrong.
    "portrait" (1080×1350) is the photo-led layout; landscape/square are the original designed posters."""
    _need_pillow()
    size = SIZES.get(fmt, SIZES["landscape"])
    if fmt == "portrait":
        from sportsroom import poster_portrait
        img, kind = poster_portrait.render(facts, title or default_title(facts), style, bg_bytes, photo_bytes, credit)
        img, kind = img.convert("RGB"), f"portrait-{kind}"
    else:
        kind = template_for(facts)
        img = RENDER[kind](facts, size, title or default_title(facts), style or "a", bg_bytes, photo_bytes).convert("RGB")
    if img.size != size or img.getbbox() is None:
        raise ValueError("The poster didn't render correctly.")
    # High-quality JPEG with full-resolution color (no chroma subsampling) keeps type crisp
    # at a fraction of a PNG's size (the film grain defeats PNG compression).
    out = io.BytesIO()
    img.save(out, "JPEG", quality=92, subsampling=0, optimize=True, progressive=True)
    data = out.getvalue()
    if len(data) > 5 * 1024 * 1024:            # X's image limit
        raise ValueError("The poster is over X's 5 MB image limit.")
    return data, kind, hashlib.sha256(data).hexdigest()[:16]
