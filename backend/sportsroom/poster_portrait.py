"""Photo-led portrait posters (1080×1350, X's tallest timeline crop): the player photo fills the
frame and a stat card sits over the bottom, in the spirit of the references (Real App's card,
Hoop Central's full photo). Without a licensed photo the same layout is drawn on Bluff's
designed team-color background, so every story still gets a consistent, branded graphic.

Every word and number is typeset from the story's verified facts.
"""

import io

from sportsroom import poster as P

W, H = 1080, 1350
WHITE = (255, 255, 255)
SOFT = (214, 214, 222)
MUTED = (150, 150, 162)
CARD = (13, 13, 17)


def _photo_layer(photo_bytes, focus_y=0.32):
    """Cover-crop to the full frame without stretching; keep the upper body (faces sit high) in view."""
    img = P.Image.open(io.BytesIO(photo_bytes)).convert("RGB")
    scale = max(W / img.width, H / img.height)
    img = img.resize((int(img.width * scale + 0.5), int(img.height * scale + 0.5)), P.Image.LANCZOS)
    left = (img.width - W) // 2
    top = int(max(0, min(img.height - H, img.height * focus_y - H * 0.32)))
    return img.crop((left, top, left + W, top + H)).convert("RGBA")


def _canvas(facts, style, bg_bytes, photo_bytes, mark=None):
    team = facts.get("to_team") or facts.get("team") or {}
    primary, secondary, bright = P.team_palette(team)
    if photo_bytes:
        img = _photo_layer(photo_bytes)
    elif bg_bytes:
        img = P._cover(P.Image.open(io.BytesIO(bg_bytes)).convert("RGB"), (W, H)).convert("RGBA")
    else:
        seed = f"{style}:{facts.get('game_id')}:{(facts.get('player') or {}).get('id')}:{facts.get('kind')}"
        img = P.designed_background((W, H), primary, secondary, seed).convert("RGBA")
        if mark:
            P.watermark_number(img, mark, bright, (int(W * 0.18), int(H * 0.04), int(W * 0.98), int(H * 0.56)), 95)
    # Darken the bottom so the card and type always read; a light top shade for the tag.
    shade = P.Image.linear_gradient("L").resize((W, H)).point(lambda v: int(min(255, max(0, (v - 95) * 1.55))))
    img.alpha_composite(P.Image.merge("RGBA", [P.Image.new("L", (W, H), 0)] * 3 + [shade]))
    top = P.Image.linear_gradient("L").rotate(180).resize((W, int(H * 0.22))).point(lambda v: int(v * 0.55))
    img.alpha_composite(P.Image.merge("RGBA", [P.Image.new("L", top.size, 0)] * 3 + [top]), (0, 0))
    return img, primary, secondary, bright


def _card(img, box, radius=34, alpha=226):
    layer = P.Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = P.ImageDraw.Draw(layer)
    d.rounded_rectangle(box, radius=radius, fill=(*CARD, alpha), outline=(255, 255, 255, 34), width=2)
    img.alpha_composite(layer)


def _mark(img, x, y, height=34):
    mark = P.Image.open(P.ASSETS / "bluff_wordmark.png").convert("RGBA")
    mark = mark.resize((int(mark.width * height / mark.height), height), P.Image.LANCZOS)
    img.alpha_composite(mark, (int(x - mark.width), int(y)))


def _credit(d, credit, y):
    if credit:
        f = P.font("ui", 20)
        label = f"Photo: {credit}"[:70]
        d.text((W - 40, y), label, font=f, fill=(224, 224, 230), anchor="rs")


def _header(img, d, facts, title, bright, y=64):
    P.tag(d, (56, y), title.upper(), size=34)


def _name_block(d, p, y, sub, bright, max_w=W - 112):
    first, _, last = (p.get("name") or "").partition(" ")
    last = last or first
    if last != first:
        P.text(d, (56, y), first.upper(), P.font("display-x", 52), SOFT, spacing=2)
        y += 8
    big = P.fit(d, last.upper(), "display", max_w, 150, 70)
    y += int(big.size * 0.92)
    P.text(d, (56, y), last.upper(), big, WHITE)
    if sub:
        y += 46
        P.text(d, (58, y), sub, P.font("ui-x", 28), bright, spacing=2)
    return y


def _stat_strip(d, items, x0, x1, y, big=92, small=26, color=WHITE, label=MUTED):
    """'45 PTS  12 REB  11 AST' as evenly spaced big numbers with small labels under them."""
    if not items:
        return y
    col = (x1 - x0) / len(items)
    fb, fs = P.font("display", big), P.font("ui-x", small)
    for i, (value, lab) in enumerate(items):
        cx = x0 + col * i + col / 2
        d.text((cx, y), str(value), font=fb, fill=color, anchor="ms")
        d.text((cx, y + small + 14), lab, font=fs, fill=label, anchor="ms")
    return y + small + 14


def _grid(d, cols, x0, x1, y, size=30):
    """A Real App-style detail row: small values with labels underneath."""
    col = (x1 - x0) / len(cols)
    fv, fl = P.font("ui-x", size), P.font("ui-bold", 19)
    for i, (value, lab) in enumerate(cols):
        cx = x0 + col * i + col / 2
        d.text((cx, y), str(value), font=fv, fill=WHITE, anchor="ms")
        d.text((cx, y + 28), lab, font=fl, fill=MUTED, anchor="ms")


def _score_line(facts):
    s = facts.get("score") or {}
    if not facts.get("opponent") or s.get("team") is None:
        return ""
    a, b = (facts.get("team") or {}).get("abbr", ""), facts["opponent"].get("abbr", "")
    return f"{a} {s['team']}–{s['opp']} {b}  ·  {'FINAL' if facts.get('final') else 'LIVE'}"


def _foot(img, d, facts, y, left=""):
    bits = [b for b in (left, (facts.get("date_label") or "").upper()) if b]
    P.text(d, (88, y), "   ·   ".join(bits), P.font("ui-bold", 24), SOFT, spacing=1)
    _mark(img, W - 88, y - 30, 34)


# ---------------------------------------------------------
# Templates
# ---------------------------------------------------------

def game_card(facts, title, style, bg, photo, credit):
    p, ln = facts["player"], facts["line"]
    img, primary, secondary, bright = _canvas(facts, style, bg, photo, str(p.get("jersey") or ""))
    d = P.ImageDraw.Draw(img)
    _header(img, d, facts, title, bright)
    top = 842
    _card(img, (40, top, W - 40, H - 40))
    _credit(d, credit, top - 16)
    d2 = P.ImageDraw.Draw(img)
    first, _, last = (p.get("name") or "").partition(" ")
    short = f"{first[:1]}. {last}" if last else first
    P.text(d2, (88, top + 66), short.upper(), P.fit(d2, short.upper(), "display", 560, 62, 40), WHITE, spacing=1)
    team = (facts.get("team") or {}).get("abbr", "")
    P.text(d2, (88, top + 104), f"{team}{'  ·  #' + str(p['jersey']) if p.get('jersey') else ''}  ·  {'W' if facts.get('result') == 'W' else 'L'} vs {facts['opponent']['abbr']}" if facts.get("opponent") else team,
           P.font("ui-bold", 24), MUTED, spacing=1)
    main = [(ln["pts"], "PTS")]
    for k, lab in (("reb", "REB"), ("ast", "AST"), ("stl", "STL"), ("blk", "BLK")):
        if ln.get(k) is not None and (ln[k] >= 10 or k in ("reb", "ast")):
            main.append((ln[k], lab))
    _stat_strip(d2, main[:4], 600, W - 70, top + 118, big=78, small=22, label=bright)
    d2.line((88, top + 168, W - 88, top + 168), fill=(58, 58, 66), width=2)
    cols = [(ln.get("min") if ln.get("min") is not None else "–", "MIN")]
    for a, b, lab in (("fgm", "fga", "FG"), ("fg3m", "fg3a", "3PT"), ("ftm", "fta", "FT")):
        if ln.get(b):
            cols.append((f"{ln[a]}/{ln[b]}", lab))
    if facts.get("fg_pct") is not None:
        cols.append((f"{facts['fg_pct']}%", "FG%"))
    for k, lab in (("stl", "STL"), ("blk", "BLK"), ("to", "TO")):
        if ln.get(k) is not None:
            cols.append((ln[k], lab))
    _grid(d2, cols[:7], 70, W - 70, top + 232)
    _foot(img, d2, facts, H - 92, _score_line(facts))
    return img


def stretch_card(facts, title, style, bg, photo, credit):
    p = facts["player"]
    games = facts["games"]
    img, primary, secondary, bright = _canvas(facts, style, bg, photo, str(p.get("jersey") or ""))
    d = P.ImageDraw.Draw(img)
    _header(img, d, facts, title, bright)
    rows = len(games)
    row_h = 54
    top = H - 40 - (190 + row_h * rows + 104)
    _card(img, (40, top, W - 40, H - 40))
    _credit(d, credit, top - 16)
    d2 = P.ImageDraw.Draw(img)
    name = (p.get("name") or "").upper()
    P.text(d2, (88, top + 70), name, P.fit(d2, name, "display", W - 176, 64, 40), WHITE, spacing=1)
    av = facts.get("averages") or {}
    P.text(d2, (88, top + 112), f"LAST {facts['n']} GAMES  ·  {av.get('pts')} PPG  ·  {av.get('reb')} RPG  ·  {av.get('ast')} APG",
           P.font("ui-x", 24), bright, spacing=2)
    heads = [("DATE", 88, "ls"), ("OPP", 250, "ls"), ("PTS", 520, "ms"), ("REB", 650, "ms"), ("AST", 780, "ms"), ("FG%", W - 92, "rs")]
    y = top + 170
    fh = P.font("ui-bold", 20)
    for label, x, anchor in heads:
        d2.text((x, y), label, font=fh, fill=MUTED, anchor=anchor)
    fv, fb = P.font("ui-bold", 28), P.font("display", 44)
    for g in games:
        y += row_h
        d2.line((88, y - 40, W - 88, y - 40), fill=(44, 44, 52), width=1)
        d2.text((88, y), g.get("date_short") or "", font=fv, fill=SOFT, anchor="ls")
        d2.text((250, y), f"{'@' if g.get('at_vs') == '@' else 'vs'} {g.get('opponent') or ''}", font=fv, fill=SOFT, anchor="ls")
        hot = (g.get("pts") or 0) >= 30
        d2.text((520, y + 4), str(g.get("pts") if g.get("pts") is not None else "–"), font=fb, fill=bright if hot else WHITE, anchor="ms")
        d2.text((650, y), str(g.get("reb") if g.get("reb") is not None else "–"), font=fv, fill=WHITE, anchor="ms")
        d2.text((780, y), str(g.get("ast") if g.get("ast") is not None else "–"), font=fv, fill=WHITE, anchor="ms")
        d2.text((W - 92, y), f"{g['fg_pct']}%" if g.get("fg_pct") is not None else "–", font=fv, fill=WHITE, anchor="rs")
    _foot(img, d2, facts, H - 92, (facts.get("team") or {}).get("abbr", ""))
    return img


STATUS_COLORS = {"out": (255, 90, 82), "doubtful": (255, 120, 70), "questionable": (255, 178, 26), "day-to-day": (255, 178, 26),
                 "probable": (69, 212, 131), "available": (69, 212, 131), "returns": (69, 212, 131)}


def _pill(d, x, y, label, color):
    f = P.font("ui-x", 30)
    tw = d.textlength(label, font=f) + len(label) * 2
    d.rounded_rectangle((x, y, x + tw + 44, y + 56), radius=28, fill=color)
    P.text(d, (x + 22, y + 40), label, f, P.INK, spacing=2)
    return x + tw + 44


def status_card(facts, title, style, bg, photo, credit):
    """Injury and return updates: status pill, what the data says, and the game line if there is one."""
    p = facts["player"]
    img, primary, secondary, bright = _canvas(facts, style, bg, photo, str(p.get("jersey") or ""))
    d = P.ImageDraw.Draw(img)
    _header(img, d, facts, title, bright)
    ln = facts.get("line") or (facts.get("last_game") or {}).get("line")
    top = 900 if ln else 1010
    _card(img, (40, top, W - 40, H - 40))
    _credit(d, credit, top - 16)
    d2 = P.ImageDraw.Draw(img)
    name = (p.get("name") or "").upper()
    P.text(d2, (88, top + 72), name, P.fit(d2, name, "display", 640, 66, 40), WHITE, spacing=1)
    if facts["kind"] == "return":
        label = "PLAYED" if facts.get("stage") == "confirmed" else "OFF INJURY REPORT"
        color = STATUS_COLORS["returns"]
    else:
        label = str(facts.get("status") or "Status").upper()
        color = STATUS_COLORS.get(label.lower(), (255, 178, 26))
    _pill(d2, W - 88 - (d2.textlength(label, font=P.font("ui-x", 30)) + len(label) * 2 + 44), top + 28, label, color)
    team = (facts.get("team") or {}).get("abbr", "")
    sub = [team]
    if facts.get("detail"):
        sub.append(str(facts["detail"]).upper())
    if facts.get("missed_games"):
        sub.append(f"MISSED {facts['missed_games']} GAMES")
    P.text(d2, (88, top + 116), "  ·  ".join(sub), P.font("ui-x", 24), bright, spacing=2)
    if ln:
        g = facts.get("last_game") or facts
        opp = (g.get("opponent") or {}).get("abbr", "")
        P.text(d2, (88, top + 176), (f"IN HIS RETURN VS {opp}" if facts["kind"] == "return" else f"LAST GAME VS {opp}").upper(),
               P.font("ui-bold", 22), MUTED, spacing=2)
        items = [(ln.get(k), lab) for k, lab in (("pts", "PTS"), ("reb", "REB"), ("ast", "AST"), ("min", "MIN")) if ln.get(k) is not None]
        _stat_strip(d2, items, 70, W - 70, top + 282, big=84, small=22, label=bright)
    _foot(img, d2, facts, H - 92, facts.get("source_line") or "")
    return img


def move_card(facts, title, style, bg, photo, credit):
    """Transactions: player, the team he left and the team he joined (team colors), and the source."""
    p = facts["player"]
    to, frm = facts.get("to_team") or {}, facts.get("from_team") or {}
    img, primary, secondary, bright = _canvas(facts, style, bg, photo, to.get("abbr") or "")
    d = P.ImageDraw.Draw(img)
    _header(img, d, facts, title, bright)
    top = 930
    _card(img, (40, top, W - 40, H - 40))
    _credit(d, credit, top - 16)
    d2 = P.ImageDraw.Draw(img)
    name = (p.get("name") or "").upper()
    P.text(d2, (88, top + 74), name, P.fit(d2, name, "display", W - 176, 70, 40), WHITE, spacing=1)
    y = top + 120
    x = 88
    for team, label in ((frm, "FROM"), (to, "TO")):
        if not team.get("abbr"):
            continue
        tp, ts, tb = P.team_palette(team)
        P.text(d2, (x, y + 30), label, P.font("ui-bold", 20), MUTED, spacing=2)
        d2.rounded_rectangle((x, y + 44, x + 380, y + 140), radius=20, fill=tp, outline=tb, width=3)
        nm = (team.get("short") or team.get("name") or team["abbr"]).upper()
        P.text(d2, (x + 24, y + 116), nm, P.fit(d2, nm, "display", 332, 64, 34), WHITE if P.lum(tp) < 0.5 else P.INK, spacing=1)
        x += 492
    if frm.get("abbr") and to.get("abbr"):
        d2.text((88 + 380 + 56, y + 114), "→", font=P.font("display", 64), fill=bright, anchor="ms")
    _foot(img, d2, facts, H - 92, facts.get("source_line") or "")
    return img


def news_card(facts, title, style, bg, photo, credit):
    """Any other news item: the headline set large, with the source underneath."""
    p = facts.get("player") or {}
    img, primary, secondary, bright = _canvas(facts, style, bg, photo, str(p.get("jersey") or (facts.get("team") or {}).get("abbr") or ""))
    d = P.ImageDraw.Draw(img)
    _header(img, d, facts, title, bright)
    words = (facts.get("headline") or "").upper().split()
    f = P.font("display", 84)
    lines, cur = [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if d.textlength(trial, font=f) > W - 176 and cur:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    lines = lines[:4]
    top = H - 40 - (120 + 86 * len(lines) + 60)
    _card(img, (40, top, W - 40, H - 40))
    _credit(d, credit, top - 16)
    d2 = P.ImageDraw.Draw(img)
    y = top + 110
    for line in lines:
        P.text(d2, (88, y), line, f, WHITE)
        y += 86
    _foot(img, d2, facts, H - 92, facts.get("source_line") or "")
    return img


def team_card(facts, title, style, bg, photo, credit):
    t, o, s = facts["team"], facts["opponent"], facts["score"]
    img, primary, secondary, bright = _canvas(facts, style, bg, photo, t["abbr"])
    d = P.ImageDraw.Draw(img)
    _header(img, d, facts, title, bright)
    top = 960
    _card(img, (40, top, W - 40, H - 40))
    _credit(d, credit, top - 16)
    d2 = P.ImageDraw.Draw(img)
    nm = (t.get("name") or t["abbr"]).upper()
    P.text(d2, (88, top + 72), nm, P.fit(d2, nm, "display", W - 176, 66, 40), WHITE, spacing=1)
    fb = P.font("display", 120)
    end = P.text(d2, (88, top + 210), str(s["team"]), fb, WHITE)
    end = P.text(d2, (end + 18, top + 210), "–", fb, bright)
    end = P.text(d2, (end + 18, top + 210), str(s["opp"]), fb, MUTED)
    P.text(d2, (end + 28, top + 180), ("VS " if facts.get("home") else "AT ") + o["abbr"], P.font("display-x", 52), SOFT, spacing=2)
    detail = {"comeback": f"CAME BACK FROM {facts.get('comeback', {}).get('deficit')} DOWN", "streak": f"{facts.get('streak')} STRAIGHT WINS",
              "blowout": f"WON BY {facts.get('margin')}", "offense": f"{s['team']} POINTS", "defense": f"HELD {o['abbr']} TO {s['opp']}"}.get(facts.get("kind"), "")
    P.text(d2, (88, top + 262), detail, P.font("ui-x", 26), bright, spacing=2)
    _foot(img, d2, facts, H - 92, "FINAL" if facts.get("final") else "LIVE")
    return img


def leaders_card(facts, title, style, bg, photo, credit):
    img, primary, secondary, bright = _canvas({"team": {}, **facts}, style, bg, photo)
    d = P.ImageDraw.Draw(img)
    _header(img, d, facts, title, bright)
    leaders = facts["leaders"][:5]
    top = H - 40 - (130 + 120 * len(leaders) + 40)
    _card(img, (40, top, W - 40, H - 40))
    d2 = P.ImageDraw.Draw(img)
    P.text(d2, (88, top + 80), "TOP SCORERS", P.font("display", 66), WHITE, spacing=2)
    y = top + 120
    for i, r in enumerate(leaders):
        y += 120
        P.text(d2, (88, y), str(i + 1), P.font("display", 84), P.AMBER)
        nm = r["name"].upper()
        P.text(d2, (160, y - 34), nm, P.fit(d2, nm, "display-x", 560, 54, 34), WHITE, spacing=1)
        P.text(d2, (162, y + 4), f"{r['team']} VS {r['opponent']}", P.font("ui-bold", 22), MUTED, spacing=2)
        d2.text((W - 150, y), str(r["pts"]), font=P.font("display", 84), fill=WHITE, anchor="rs")
        d2.text((W - 88, y), "PTS", font=P.font("ui-x", 22), fill=SOFT, anchor="rs")
    _foot(img, d2, facts, H - 92, f"{facts['games']} GAMES")
    return img


TEMPLATES = {"player": game_card, "stretch": stretch_card, "status": status_card, "move": move_card, "news": news_card,
             "team": team_card, "leaders": leaders_card, "manual": news_card}


def template_for(facts):
    k = facts.get("kind") or ""
    if k == "stretch":
        return "stretch"
    if k in ("injury", "return", "news_injury", "news_return") and facts.get("player"):
        return "status"
    if k in ("roster_move", "news_transaction") and facts.get("player") and facts.get("to_team"):
        return "move"
    if k.startswith("news_") or k == "manual":
        return "news"
    if k == "night":
        return "leaders"
    if facts.get("player") and facts.get("line"):
        return "player"
    if facts.get("team") and facts.get("score"):
        return "team"
    return "news"


def render(facts, title, style, bg_bytes, photo_bytes, credit):
    kind = template_for(facts)
    return TEMPLATES[kind](facts, title, style or "a", bg_bytes, photo_bytes, credit if photo_bytes else None), kind
