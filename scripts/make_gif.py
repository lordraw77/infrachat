#!/usr/bin/env python3
"""Assemble the frames written by record_demo.mjs into a GIF, squeezing idle stretches (model latency).

    python3 scripts/make_gif.py /tmp/infrachat-demo docs/assets/demo.gif [--width 960] [--idle 0.6] [--fps 10] [--tail 3]
        [--fast 3.6:59:6]   # play raw seconds 3.6-59 (e.g. a long run of tool calls) 6x faster
"""
import argparse
import json
from pathlib import Path

from PIL import Image, ImageChops

ap = argparse.ArgumentParser()
ap.add_argument("frames")
ap.add_argument("out")
ap.add_argument("--width", type=int, default=960)
ap.add_argument("--idle", type=float, default=0.6, help="max seconds a single frame may stay on screen")
ap.add_argument("--fps", type=float, default=10, help="max frame rate")
ap.add_argument("--tail", type=float, default=3.0, help="seconds to hold the last screen")
ap.add_argument("--fast", action="append", default=[], help="START:END:FACTOR in raw seconds, may repeat")
a = ap.parse_args()
FAST = [tuple(map(float, x.split(":"))) for x in a.fast]


def factor(t: float) -> float:
    return next((k for s, e, k in FAST if s <= t < e), 1.0)

src = Path(a.frames)
raw = json.loads((src / "frames.json").read_text())["frames"]

kept: list[tuple[float, Image.Image]] = []  # (timestamp, image) of each frame that differs from the previous one
for f in raw:
    t = f["t"] / 1000
    if kept and t - kept[-1][0] < factor(t) / a.fps:
        continue
    im = Image.open(src / f["file"]).convert("RGB")
    im = im.resize((a.width, round(im.height * a.width / im.width)), Image.LANCZOS)
    if kept and ImageChops.difference(im, kept[-1][1]).getbbox() is None:
        continue
    kept.append((t, im))

durs = [min((kept[i + 1][0] - kept[i][0]) / factor(kept[i][0]), a.idle) for i in range(len(kept) - 1)] + [a.tail]
print(f"{len(kept)} frames, {sum(durs):.1f}s")
pal = [im.quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE) for _, im in kept]
pal[0].save(a.out, save_all=True, append_images=pal[1:], duration=[max(20, round(d * 1000)) for d in durs],
            loop=0, optimize=True, disposal=1)
print("wrote", a.out, f"{Path(a.out).stat().st_size / 1e6:.1f} MB")
