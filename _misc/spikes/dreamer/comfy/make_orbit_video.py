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


def cam_at(stop):
    a = np.arctan2(CAM0[1], CAM0[0]) + np.radians((stop - (R["stops"] - 1) / 2.0) * STEP_DEG)
    loc = np.array([np.hypot(CAM0[0], CAM0[1]) * np.cos(a), np.hypot(CAM0[0], CAM0[1]) * np.sin(a), CAM0[2]])
    f = (TGT - loc) / np.linalg.norm(TGT - loc)
    r = np.cross(f, [0.0, 0.0, 1.0])
    r /= np.linalg.norm(r)
    return loc, f, r, np.cross(r, f)


BIG = 4                                                           # a sticky pixel is this many screen pixels wide
G = P // BIG
_POS = {}


def points_of(kk, picture):
    """A picture of stop kk as points in the scene: one point for each of its pixels."""
    if kk not in _POS:
        _POS[kk] = np.load(os.path.join(SRC, "pos_o%02d.npy" % kk)).astype(np.float32)
    Pm = _POS[kk]
    col = np.asarray(Image.fromarray(np.clip(picture, 0, 255).astype(np.uint8)).resize((Pm.shape[1], Pm.shape[0]), Image.LANCZOS), dtype=np.float32)
    ok = Pm[..., 3] > 0.5
    return Pm[..., :3][ok], col[ok]


def draw_points(layer, cam):
    """One layer of points as big pixels: colour and where it covers, on the coarse grid."""
    pts, cols = layer
    loc, f, r, u = cam
    d = pts - loc
    z = d @ f
    c = ((0.5 + FL * (d @ r) / np.maximum(z, 1e-6)) * G).astype(int)
    rw = ((0.5 - FL * (d @ u) / np.maximum(z, 1e-6)) * G).astype(int)
    ok = (z > 0.05) & (c >= 0) & (c < G) & (rw >= 0) & (rw < G)
    order = np.argsort(-z)
    o = order[ok[order]]
    img, cov = np.zeros((G, G, 3), np.float32), np.zeros((G, G, 1), np.float32)
    img[rw[o], c[o]] = cols[o]
    cov[rw[o], c[o]] = 1.0
    return img, cov


big = lambda a: np.repeat(np.repeat(a, BIG, axis=0), BIG, axis=1)


def scenes():
    yield "title", [card([("Dreamer: view to dream while the camera moves", 40, TEXT, True), ("a spike recording, 2 January 2027", 22, DIM, False), ("", 14, DIM, False),
                          ("Every picture is a real dream and every wait is the measured one.", 24, TEXT, False),
                          ("The interaction is staged: nothing here ran live in a viewport.", 24, ORANGE, False)])] * int(3.2 * FPS)
    # one take: the dream is a volume of big pixels.  Moving: they stick to the scene; the plain view fills the gaps at once; a new dream starts as soon as the
    # camera rests and each of its guesses is added as new pixels; moving on before it is done leaves the half-made pixels where they were, fading.
    form = {kk: [pic("form_o%02d_s%d.jpg" % (kk, jn)) for jn in range(1, 8)] + [FULL[kk]] for kk in (6, 8, 10)}
    at = FORM_AT + [T_FULL]
    legs = [(4, 6, 1.1, 1.7), (6, 8, 1.1, T_FULL + 2.4), (8, 10, 1.1, 1.2), (10, 6, 1.6, T_FULL + 2.4)]        # from, to, seconds moving, seconds resting
    layers = [{"pts": points_of(4, FULL[4]), "born": -9.0, "dies": None, "stop": 4}]       # each: points, when it appeared, when something newer took its place
    fr, t, FADE_IN, FADE_OUT = [], 0.0, 0.25, 1.4
    for a, b, move, rest in legs:
        n_move, n_rest = int(move * FPS), int(rest * FPS)
        for i in range(n_move + n_rest):
            moving = i < n_move
            stop = a + (b - a) * ease(i / max(n_move - 1, 1)) if moving else float(b)
            tr = (i - n_move) / FPS                                   # seconds since the camera came to rest
            if not moving and b in form:
                for jn, ta in enumerate(at):
                    if abs(tr - ta) < 0.5 / FPS:                      # a new guess is ready: it becomes pixels in the scene, and the layers under it start to fade
                        for L_ in layers:
                            if L_["dies"] is None:
                                L_["dies"] = t
                        layers.append({"pts": points_of(b, form[b][jn]), "born": t, "dies": None, "stop": b, "final": jn == 7})
            cam = cam_at(stop)
            kv = int(round(stop))
            base = np.asarray(Image.fromarray(VIEW[kv].astype(np.uint8)).resize((G, G), Image.BILINEAR), dtype=np.float32)
            out = base * 0.42 + np.float32(WALL) * 0.58                # at once, before any dreaming: the plain view, dim, as big pixels
            layers = [L_ for L_ in layers if L_["dies"] is None or t - L_["dies"] < FADE_OUT]
            for L_ in layers:
                al = ease((t - L_["born"]) / FADE_IN)
                if L_["dies"] is not None:
                    al *= 1.0 - ease((t - L_["dies"]) / FADE_OUT)
                if moving and L_["dies"] is None and L_["stop"] != b:
                    al *= 1.0 - 0.45 * ease(i / max(n_move - 1, 1))    # the pixels of the view being left thin out as the camera goes
                img, cov = draw_points(L_["pts"], cam)
                out = out * (1 - al * cov) + img * (al * cov)
            right = big(out)
            lb = "moving: the last pixels stick to the scene; the plain view fills in at once"
            clock = bar = None
            if not moving:
                top = layers[-1]
                if b in form:
                    done = sum(1 for ta in at if tr >= ta)
                    lb = "resting: dreaming, no guess yet" if done == 0 else ("resting: the dream's guess after step %d of 7, as pixels" % done if done < 8 else "settled: the finished dream")
                    clock, bar = min(tr, T_FULL), tr / T_FULL
                    if top.get("final") and tr > T_FULL:               # settled: the big pixels sharpen into the full picture
                        right = mix(right, FULL[b], ease((tr - T_FULL - 0.25) / 0.8))
            fr.append(frame("The dream as a volume of pixels", "one take: move, rest, move on, settle", VIEW[kv], right, labels=("viewport: the plain scene", lb), clock=clock, bar=bar,
                            foot="Big pixels: the dream in the making. Move on early and they stay where they were, fading."))
            t += 1.0 / FPS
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
                        ("Not real time. While moving: the last dream as a volume of big pixels,", 24, ORANGE, False),
                        ("the plain view under it at once. Resting: each guess joins the volume.", 24, ORANGE, False),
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
