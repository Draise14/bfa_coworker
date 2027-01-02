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


FORM_AT = [0.9, 1.4, 1.9, 2.4, 2.9, 3.7, 4.0]                      # measured: when the guess after each step could be on screen
CAMS = json.load(open(os.path.join(SRC, "cams.json")))
CAM0, TGT, STEP_DEG = np.array([3.899, -6.593, 3.0]), np.array([0.0, 0.0, 1.55]), 4.0
FL = float(CAMS["o00"]["lens"]) / 36.0


def cloud(kk):
    """Every pixel of stop kk's finished dream as a point in the scene, with its colour."""
    Pm = np.load(os.path.join(SRC, "pos_o%02d.npy" % kk)).astype(np.float32)
    col = np.asarray(Image.open(os.path.join(SRC, "full_o%02d.jpg" % kk)).convert("RGB").resize((Pm.shape[1], Pm.shape[0]), Image.LANCZOS), dtype=np.float32)
    ok = Pm[..., 3] > 0.5
    return Pm[..., :3][ok], col[ok]


def through(points, colours, stop, before):
    """The points seen from anywhere on the orbit (``stop`` may lie between two stops).  Where no point lands, the frame before shows through, fading."""
    a = np.arctan2(CAM0[1], CAM0[0]) + np.radians((stop - (R["stops"] - 1) / 2.0) * STEP_DEG)
    loc = np.array([np.hypot(CAM0[0], CAM0[1]) * np.cos(a), np.hypot(CAM0[0], CAM0[1]) * np.sin(a), CAM0[2]])
    f = (TGT - loc) / np.linalg.norm(TGT - loc)
    r = np.cross(f, [0.0, 0.0, 1.0])
    r /= np.linalg.norm(r)
    u = np.cross(r, f)
    d = points - loc
    z = d @ f
    cx = (0.5 + FL * (d @ r) / np.maximum(z, 1e-6)) * P
    cy = (0.5 - FL * (d @ u) / np.maximum(z, 1e-6)) * P
    order = np.argsort(-z)                                        # far points first: near ones are written over them
    out = before * 0.90 + np.float32(WALL) * 0.10
    for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
        c, rw = (cx + dx).astype(int), (cy + dy).astype(int)
        ok = (z > 0.05) & (c >= 0) & (c < P) & (rw >= 0) & (rw < P)
        o = order[ok[order]]
        out[rw[o], c[o]] = colours[o]
    return out


def scenes():
    yield "title", [card([("Dreamer: view to dream while the camera moves", 40, TEXT, True), ("a spike recording, 2 January 2027", 22, DIM, False), ("", 14, DIM, False),
                          ("Every picture is a real dream and every wait is the measured one.", 24, TEXT, False),
                          ("The interaction is staged: nothing here ran live in a viewport.", 24, ORANGE, False)])] * int(3.2 * FPS)
    # the dream as a volume of pixels: push through it, stop, and watch the new dream form step by step
    fr = []
    for a, b in ((4, 8), (8, 4)):
        pts, cols = cloud(a)
        form = [pic("form_o%02d_s%d.jpg" % (b, jn)) for jn in range(1, 8)] + [FULL[b]]
        at = FORM_AT + [T_FULL]
        cur = FULL[a].copy()
        n = int(2.8 * FPS)
        for i in range(n):
            stop = a + (b - a) * ease(i / (n - 1))
            cur = through(pts, cols, stop, cur)
            fr.append(frame("Move: the dream is a volume of pixels", "each pixel sits where the scene says it is", VIEW[int(round(stop))], cur,
                            labels=("viewport: the plain scene", "the last dream's pixels, pushed by the scene's own geometry"),
                            foot="Gaps open where the new camera sees what the old one did not; the frame before trails behind in them."))
        n = int((T_FULL + 1.6) * FPS)
        held = cur.copy()
        for i in range(n):
            t = i / FPS
            right, lb = held, "stopped: the dream starts"
            for jn, ta in enumerate(at):
                if t >= ta:
                    prev = held if jn == 0 else form[jn - 1]
                    right = mix(prev, form[jn], ease((t - ta) / 0.18))
                    lb = "the dream's own guess after step %d of 7" % (jn + 1) if jn < 7 else "the finished dream, after %.1f s" % T_FULL
            fr.append(frame("Stop: the new dream forms", "the clock runs in real time", VIEW[b], right, labels=("viewport: the plain scene", lb), clock=min(t, T_FULL), bar=t / T_FULL,
                            foot="These are the very pictures the dream passes through: the first is on screen after %.1f s." % FORM_AT[0]))
    yield "volume", fr
    fr, order = [], list(range(R["stops"])) + list(range(R["stops"] - 2, 0, -1))
    ch = R["change_between_stops"]
    for rep in range(2):
        for kk in order:
            f1 = frame("A dream at every stop of the orbit", "played faster than life: one full dream takes %.1f s" % T_FULL, FULL[kk], SET[kk],
                       labels=("each stop dreamt on its own: changes %.1f %% a stop" % (100 * ch["full"]["mean"]), "each stop grown from the last, pushed along: %.1f %%" % (100 * ch["settled"]["mean"])),
                       foot="Growing one stop out of the last was meant to steady the picture. It drifts instead: ghosts at the outlines pile up.")
            fr += [f1] * 6
    yield "every_stop", fr
    yield "end", [card([("What was measured (RTX 4090, klein 4B)", 34, TEXT, True), ("", 10, DIM, False),
                        ("full dream, 1024 px, 8 steps:  %.1f s" % T_FULL, 26, TEXT, False),
                        ("its first guess on screen:  %.1f s, then one about every half second" % FORM_AT[0], 26, TEXT, False),
                        ("last dream pushed to a new camera:  %.2f s, no dreaming" % T_CARRY, 26, TEXT, False), ("", 10, DIM, False),
                        ("Not real time. While moving: the last dream as a volume of pixels.", 24, ORANGE, False),
                        ("On stopping: the new dream forms through its own steps.", 24, ORANGE, False),
                        ("A separate quick dream (512 px, %.1f s) does not agree with the full one." % T_LOW, 24, ORANGE, False)])] * int(6.0 * FPS)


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
