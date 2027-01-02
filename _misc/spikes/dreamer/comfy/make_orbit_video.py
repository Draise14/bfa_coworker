"""Dreamer spike: a short film of view to dream while the camera moves, cut from one orbit run.  Throwaway (not shipped).

Every picture in it is real (plain views, quick and full dreams, dreams pushed to the next camera) and every waiting time is the measured one.
The interaction itself is staged: nothing here ran live in a viewport.

    python make_orbit_video.py <folder with the run's pictures and orbit_results.json> <out.mp4> [--frames-only]
"""
import json
import os
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

SRC, OUT = sys.argv[1], sys.argv[2]
W, H, FPS, P = 1280, 720, 30, 540
WALL, PANEL, TEXT, DIM, BLUE, ORANGE, TIP = (30, 30, 30), (46, 46, 46), (236, 236, 236), (160, 160, 160), (92, 180, 240), (242, 153, 74), (152, 204, 152)
FD = "/usr/share/fonts/opentype/inter/"
font = lambda n, s: ImageFont.truetype(FD + n + ".otf", s)
R = json.load(open(os.path.join(SRC, "orbit_results.json")))
T_LOW, T_FULL, T_SET, T_CARRY = (R["mean_seconds"][k] for k in ("low_512_4_steps", "full_1024_8_steps", "settled_1024_from_step_3", "carry"))
pic = lambda name: np.asarray(Image.open(os.path.join(SRC, name)).convert("RGB").resize((P, P), Image.LANCZOS), dtype=np.float32)
VIEW = [pic("view_o%02d.jpg" % k) for k in range(R["stops"])]
LOW = [pic("low_o%02d.jpg" % k) for k in range(R["stops"])]
FULL = [pic("full_o%02d.jpg" % k) for k in range(R["stops"])]
SET = [pic("settled_o%02d.jpg" % k) for k in range(R["stops"])]
CAR = [None] + [pic("carried_o%02d.jpg" % k) for k in range(1, R["stops"])]
SEEN = [None] + [np.asarray(Image.open(os.path.join(SRC, "carried_o%02d_seen.png" % k)).convert("L").resize((P, P), Image.BILINEAR), dtype=np.float32)[..., None] / 255.0
                 for k in range(1, R["stops"])]

# swirls made of the picture's own pixels: each pixel looks up its colour a little way along a curling flow
rng = np.random.default_rng(7)
psi = np.asarray(Image.fromarray((rng.random((7, 7)) * 255).astype(np.uint8)).resize((P, P), Image.BICUBIC), dtype=np.float32)
vy, vx = np.gradient(psi)
vx, vy = vy, -vx                                                  # the flow turns round the hills of psi: it curls and never piles up
k = 1.5 / max(float(np.hypot(vx, vy).mean()), 1e-6)
vx, vy = vx * k, vy * k
yy, xx = np.mgrid[0:P, 0:P].astype(np.float32)
SW = [(yy.copy(), xx.copy())]
for _ in range(30):
    y, x = SW[-1]
    yi, xi = np.clip(y.astype(int), 0, P - 1), np.clip(x.astype(int), 0, P - 1)
    SW.append((y + vy[yi, xi], x + vx[yi, xi]))


def swirl(img, amount):
    """amount 0..1: how far along the flow each pixel reaches for its colour."""
    s = float(np.clip(amount, 0.0, 1.0)) * (len(SW) - 1)
    a, f = int(s), s - int(s)
    b = min(a + 1, len(SW) - 1)
    y = SW[a][0] * (1 - f) + SW[b][0] * f
    x = SW[a][1] * (1 - f) + SW[b][1] * f
    return img[np.clip(y.astype(int), 0, P - 1), np.clip(x.astype(int), 0, P - 1)]


mix = lambda a, b, t: a * (1 - t) + b * t
ease = lambda t: float(np.clip(t, 0, 1)) ** 2 * (3 - 2 * float(np.clip(t, 0, 1)))


def pushed(kk, t):
    """The last dream pushed to stop kk's camera; where it has nothing, the plain view's own pixels swirl."""
    hole = swirl(mix(VIEW[kk], np.float32([236, 228, 214]), 0.45), 0.5 + 0.3 * np.sin(t * 2.2))
    return CAR[kk] * SEEN[kk] + hole * (1 - SEEN[kk])


def frame(title, note, left=None, right=None, single=None, labels=("", ""), clock=None, bar=None, foot=""):
    im = Image.new("RGB", (W, H), WALL)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W, 64), fill=PANEL)
    d.rectangle((0, 0, 8, 64), fill=BLUE)
    d.text((28, 16), title, font=font("Inter-Bold", 26), fill=TEXT)
    d.text((W - 28 - d.textlength(note, font=font("Inter-Regular", 16)), 24), note, font=font("Inter-Regular", 16), fill=DIM)
    y0 = 84
    if single is not None:
        im.paste(Image.fromarray(np.clip(single, 0, 255).astype(np.uint8)), ((W - P) // 2, y0))
        d.text(((W - P) // 2, y0 + P + 8), labels[0], font=font("Inter-SemiBold", 18), fill=ORANGE)
    else:
        for x0, a, lb in ((70, left, labels[0]), (W - 70 - P, right, labels[1])):
            im.paste(Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)), (x0, y0))
            d.text((x0, y0 + P + 8), lb, font=font("Inter-SemiBold", 18), fill=ORANGE)
    if clock is not None:
        d.text((W - 70 - 84, H - 46), "%.1f s" % clock, font=font("Inter-Bold", 28), fill=TEXT)
    if bar is not None:                                           # bar: (fraction, [(at fraction, label)])
        x0, x1, yb = W - 70 - 330, W - 70 - 100, H - 30
        d.rectangle((x0, yb, x1, yb + 6), fill=(74, 74, 74))
        d.rectangle((x0, yb, x0 + int((x1 - x0) * min(bar, 1.0)), yb + 6), fill=BLUE)
    if foot:
        d.text((70, H - 34), foot, font=font("Inter-Regular", 16), fill=TIP)
    return np.asarray(im)


def card(lines):
    im = Image.new("RGB", (W, H), WALL)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, 10, H), fill=BLUE)
    y = 150
    for text, size, col, bold in lines:
        d.text((90, y), text, font=font("Inter-Bold" if bold else "Inter-Regular", size), fill=col)
        y += int(size * 1.7)
    return np.asarray(im)


def scenes():
    # 1
    yield "title", [card([("Dreamer: view to dream while the camera moves", 40, TEXT, True), ("a spike recording, 2 January 2027", 22, DIM, False), ("", 14, DIM, False),
                          ("Every picture is a real dream and every wait is the measured one.", 24, TEXT, False),
                          ("The interaction is staged: nothing here ran live in a viewport.", 24, ORANGE, False)])] * int(3.2 * FPS)
    # 2: orbit a little, stop, wait for the quick dream and the full dream in real time
    fr, hold, last = [], int(0.4 * FPS), 4
    for kk in range(1, last + 1):
        for i in range(hold):
            t = (kk * hold + i) / FPS
            fr.append(frame("Orbit, then stop", "as it could feel today", VIEW[kk], pushed(kk, t), labels=("viewport: the plain scene", "while moving: the last dream, pushed along (%.2f s)" % T_CARRY),
                            foot="Where the new camera sees something the last dream did not, the plain view's own pixels swirl."))
    n = int((T_FULL + 2.2) * FPS)
    for i in range(n):
        t = i / FPS
        base = pushed(last, hold * last / FPS + t)
        if t < T_LOW:
            right, lb = base, "stopped: waiting for the quick dream"
        elif t < T_FULL:
            right, lb = mix(base, LOW[last], ease((t - T_LOW) / 0.25)), "quick dream: 512 px, 4 steps, after %.1f s" % T_LOW
            right = swirl(right, 0.10 * (1 - ease((t - T_LOW) / 0.6)))
        else:
            u = (t - T_FULL) / 0.7
            right, lb = swirl(mix(LOW[last], FULL[last], ease(u)), 0.22 * np.sin(np.pi * min(u, 1.0))), "full dream: 1024 px, 8 steps, after %.1f s" % T_FULL
        fr.append(frame("Orbit, then stop", "as it could feel today", VIEW[last], right, labels=("viewport: the plain scene", lb), clock=min(t, T_FULL), bar=t / T_FULL,
                        foot="The clock runs in real time."))
    yield "stop", fr
    # 3: redreaming at every stop, two ways
    fr, order = [], list(range(R["stops"])) + list(range(R["stops"] - 2, 0, -1))
    ch = R["change_between_stops"]
    for rep in range(2):
        for kk in order:
            f1 = frame("A dream at every stop of the orbit", "played faster than life: one full dream takes %.1f s" % T_FULL, FULL[kk], SET[kk],
                       labels=("each stop dreamt on its own: changes %.1f %% a stop" % (100 * ch["full"]["mean"]), "each stop grown from the last, pushed along: %.1f %%" % (100 * ch["settled"]["mean"])),
                       foot="Growing one stop out of the last was meant to steady the picture. It drifts instead: ghosts at the outlines pile up.")
            fr += [f1] * 6
    yield "every_stop", fr
    # 4: unsettle and settle as an effect
    fr = []
    for a, b in ((4, 5), (5, 6), (6, 7)):
        n = int(2.6 * FPS)
        for i in range(n):
            u = i / (n - 1)
            amt = 0.75 * np.sin(np.pi * ease(u)) ** 1.2
            img = swirl(mix(FULL[a], FULL[b], ease((u - 0.35) / 0.3)), amt)
            fr.append(frame("Unsettle and settle", "an effect to cover the wait", single=img, labels=("the dream's own pixels swirl as the camera moves, and come to rest as the new dream",),
                            foot="A picture effect only, cheap enough to run every frame: it needs no dreaming."))
    yield "swirl", fr
    # 5
    yield "end", [card([("What was measured (RTX 4090, klein 4B)", 34, TEXT, True), ("", 10, DIM, False),
                        ("quick dream, 512 px, 4 steps:  %.1f s   (about %.1f a second)" % (T_LOW, 1 / T_LOW), 26, TEXT, False),
                        ("full dream, 1024 px, 8 steps:  %.1f s" % T_FULL, 26, TEXT, False),
                        ("last dream pushed to a new camera:  %.2f s, no dreaming" % T_CARRY, 26, TEXT, False), ("", 10, DIM, False),
                        ("Not real time. Interactive with a pushed picture while moving,", 24, ORANGE, False), ("a quick dream on stopping and a full dream to settle.", 24, ORANGE, False),
                        ("The quick and the full dream do not yet agree with each other.", 24, ORANGE, False)])] * int(6.0 * FPS)


def main():
    if "--frames-only" in sys.argv:
        for name, fr in scenes():
            for tag, i in (("a", len(fr) // 5), ("b", (4 * len(fr)) // 5)):
                Image.fromarray(fr[i]).save(os.path.join(os.path.dirname(OUT), "frame_%s_%s.jpg" % (name, tag)), quality=88)
        return
    parts = []
    for name, fr in scenes():
        tmp, fin = OUT + ".%s.part.mp4" % name, OUT + ".%s.mp4" % name
        p = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (W, H), "-r", str(FPS), "-i", "-",
                              "-c:v", "libx264", "-crf", "19", "-preset", "veryfast", "-pix_fmt", "yuv420p", tmp], stdin=subprocess.PIPE)
        for f in fr:
            p.stdin.write(f.tobytes())
        p.stdin.close()
        if p.wait() != 0:
            raise SystemExit("ffmpeg failed on " + name)
        os.replace(tmp, fin)
        parts.append(fin)
    lst = OUT + ".txt"
    open(lst, "w").write("".join("file '%s'\n" % p for p in parts))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", OUT], check=True)
    for p in parts + [lst]:
        os.remove(p)


if __name__ == "__main__":
    main()
