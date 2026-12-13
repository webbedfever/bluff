"""
Turn raw player photos into 2K Matchups cutouts (developer tool; not part of the website or the API).

    pip install "rembg[cpu]" pillow-avif-plugin pillow-jxl-plugin scipy opencv-python-headless
    python tools/2k-photos/process.py ~/Desktop/2k-photos

The source folder has one folder per team, named like the team ("Boston Celtics" or
"boston-celtics"), with photos named after the player ("jayson-tatum.jpg"). For each photo this
removes the background, keeps only the main player, upscales small photos (Lanczos, light
sharpening), puts the player on the shared canvas (normalize.py: same head size and height, body
centered) and writes a transparent WebP to backend/feature_files/2k_matchups/photos/<team>/.
New photos are added to manifest.json with faces "front"; edit it to "left" or "right" if the
player clearly looks one way (the matchup prefers players who face the middle).
The source photos are never changed. Look at every result before committing it: when another
player overlaps the main one, the cutout can keep part of them.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from cutout import cutout  # noqa: E402
from normalize import find_face, normalize  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEST = os.path.join(ROOT, "backend", "feature_files", "2k_matchups", "photos")
ALIASES = {"la-clippers": "los-angeles-clippers", "portland-trailblazers": "portland-trail-blazers"}


def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return ALIASES.get(s, s)


def main(src):
    teams = set(f[:-4] for f in os.listdir(os.path.join(ROOT, "frontend", "assets", "logos")) if f.endswith(".svg"))
    path = os.path.join(DEST, "manifest.json")
    manifest = json.load(open(path))
    for folder in sorted(os.listdir(src)):
        team = slug(folder)
        if team not in teams or not os.path.isdir(os.path.join(src, folder)):
            print("skipped (not a team folder):", folder)
            continue
        for name in sorted(os.listdir(os.path.join(src, folder))):
            if name.startswith("."):
                continue
            player = slug(os.path.splitext(name)[0])
            img, _ = cutout(os.path.join(src, folder, name), "isnet-general-use")
            if img is None:
                print("no person found:", folder, name)
                continue
            face, _, _ = find_face(img)
            if face is None:
                print("no face found, check by hand (normalize.py):", folder, name)
            else:
                img, _ = normalize(img, face)
            os.makedirs(os.path.join(DEST, team), exist_ok=True)
            img.save(os.path.join(DEST, team, player + ".webp"), "WEBP", quality=88, method=6, alpha_quality=100)
            entries = manifest["teams"].setdefault(team, [])
            if not any(e["file"] == player + ".webp" for e in entries):
                entries.append({"file": player + ".webp", "player": " ".join(w.capitalize() for w in player.split("-")), "faces": "front"})
            print("ok:", team, player)
    manifest["version"] = manifest.get("version", 1) + 1          # browsers fetch the new photos
    json.dump(manifest, open(path, "w"), indent=1)


if __name__ == "__main__":
    main(sys.argv[1])
