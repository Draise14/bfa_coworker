import os, subprocess, sys, math, glob
from PIL import Image, ImageDraw, ImageFont
W, H, FPS = 1920, 1080, 30
F = "/usr/share/fonts/opentype/inter/"
font = lambda n, s: ImageFont.truetype(F + n + ".otf", s)
WALL, WELL, PANEL, CARD, TXT, MUTE, BLUE, ORANGE = (30, 30, 30), (38, 38, 38), (46, 46, 46), (58, 58, 58), (236, 236, 236), (150, 150, 150), (92, 180, 240), (242, 153, 74)
D = "/tmp/if/"
LOGO = Image.open("/tmp/vid/logo.png").convert("RGBA")
ease = lambda t: 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, t)))
GROUPS = [
 ("Dream weight", "Scene level. How far the picture leaves the viewport. 0% is the viewport itself; 100% is the full dream, direction only.",
  [("if_a_dream_000", "0%"), ("if_a_dream_025", "25%"), ("if_a_dream_050", "50%"), ("if_a_dream_075", "75%"), ("if_a_dream_095", "directed"), ("if_a_dream_100", "100%")]),
 ("Tag bias", "Tag level. Low: the dream goes its own way. High: every tagged part keeps to its tag and its place.",
  [("if_b_tagbias_%03d" % w, "%d%%" % w) for w in (0, 25, 50, 75, 100)]),
 ("Object: own dream weight", "The gnome overrides the scene. 0 = held. He is put back by depth: over the chair behind him, under the table in front.",
  [("if_c_object_%03d" % w, "held" if w == 0 else "%d%%" % w) for w in (0, 25, 50, 75, 100)]),
 ("Object: own seed", "Variations of the gnome alone at full weight. The room does not move.", [("if_d_seed_%d" % n, "seed %d" % n) for n in (1, 2, 3, 4)]),
 ("Scene-light influence", "From the direction's own light (a sunny morning) to the scene's lamps (a fire, cool light from above).",
  [("if_e_light_%03d" % w, "%d%%" % w) for w in (0, 25, 50, 75, 100)]),
 ("Reference weight", "A character sheet pinned to the gnome's tag. At full weight it may change his colours.", [("if_f_ref_%03d" % w, "%d%%" % w) for w in (0, 25, 50, 75, 100)]),
 ("World: backdrop influence", "The world behind the set is a tag too: a starry night over hills.", [("if_g_backdrop_%03d" % w, "%d%%" % w) for w in (25, 50, 75, 100)]),
 ("World: world-light influence", "Decoupled from the backdrop: the light that world gives. Last: both together.",
  [("if_h_worldlight_%03d" % w, "%d%%" % w) for w in (25, 50, 75, 100)] + [("if_h_worldlight_both", "both")]),
]
_c = {}
def shot(n):
    if n not in _c:
        _c[n] = Image.open(D + n + ".jpg").convert("RGB")
    return _c[n]

def frame(pic, title, text, label, k_in=1.0):
    im = Image.new("RGB", (W, H), WALL)
    im.paste(pic, (0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 1000, W, H), fill=WELL)
    d.rectangle((0, 1000, 8, H), fill=BLUE)
    d.text((34, 1012), title, font=font("InterDisplay-Bold", 30), fill=TXT)
    f = font("Inter-SemiBold", 26)
    tw = d.textlength(title, font=font("InterDisplay-Bold", 30))
    lw = d.textlength(label, font=f) + 32
    d.rounded_rectangle((54 + tw, 1010, 54 + tw + lw, 1050), 20, fill=CARD)
    d.text((70 + tw, 1014), label, font=f, fill=ORANGE)
    d.text((34, 1050), text, font=font("Inter-Regular", 19), fill=(200, 200, 200))
    s = "Interface mock-up: a real Bforartists window, dreams made beforehand, panel not wired"
    f2 = font("Inter-Regular", 16)
    d.text((W - 30 - d.textlength(s, font=f2), 1016), s, font=f2, fill=MUTE)
    return im

def card(lines, seconds, small=""):
    for fi in range(int(seconds * FPS)):
        t = fi / FPS
        im = Image.new("RGB", (W, H), WALL)
        d = ImageDraw.Draw(im)
        lg = LOGO.resize((200, 200), Image.LANCZOS)
        im.paste(lg, (W // 2 - 100, 200), lg)
        y = 450
        for j, (txt, fnt, col) in enumerate(lines):
            a = ease((t - 0.25 * j) / 0.5)
            f = font(*fnt)
            c = tuple(int(WALL[q] + (col[q] - WALL[q]) * a) for q in range(3))
            d.text((W / 2 - d.textlength(txt, font=f) / 2, y), txt, font=f, fill=c)
            y += fnt[1] + 24
        if small:
            f = font("Inter-Regular", 20)
            d.text((W / 2 - d.textlength(small, font=f) / 2, H - 90), small, font=f, fill=MUTE)
        yield im

def group(g, hold=1.15, fade=0.3, tail=0.5):
    title, text, steps = g
    prev = None
    for n_s, (name, label) in enumerate(steps):
        cur = frame(shot(name), title, text, label)
        n = int((hold + (tail if n_s == len(steps) - 1 else 0)) * FPS)
        for fi in range(n):
            k = ease(fi / FPS / fade)
            yield Image.blend(prev, cur, k) if (prev is not None and k < 1.0) else cur
        prev = cur

def write(name, frames):
    tmp, out = "/tmp/vid2/_%s.mp4" % name, "/tmp/vid2/%s.mp4" % name
    p = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (W, H), "-r", str(FPS), "-i", "-",
                          "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p", tmp], stdin=subprocess.PIPE)
    n = 0
    for im in frames:
        p.stdin.write(im.tobytes()); n += 1
    p.stdin.close()
    if p.wait() == 0:
        os.replace(tmp, out)
    print(name, n, flush=True)

if sys.argv[1] == "still":
    title, text, steps = GROUPS[2]
    frame(shot(steps[4][0]), title, text, steps[4][1]).save("/tmp/vid2/still.jpg", quality=90)
else:
    write("00_title", card([("Dreamer in the viewport", ("InterDisplay-Bold", 92), TXT), ("Every control, on one watercolour scene", ("Inter-Medium", 36), (200, 200, 200)),
                            ("Spike  ·  1 January 2027", ("Inter-Regular", 24), MUTE)], 3.5, "Designed by Artists, Built for Art"))
    for i, g in enumerate(GROUPS):
        write("%02d_group" % (i + 1), group(g))
    write("99_end", card([("A mock-up on real results", ("InterDisplay-Bold", 64), TXT), ("Real Bforartists window. Real dreams, made beforehand. The panel is not wired yet.", ("Inter-Regular", 28), (200, 200, 200)),
                          ("Every picture is a single run on one machine.", ("Inter-Regular", 24), MUTE)], 5.0, "Bforartists Coworker  ·  spike/dreamer  ·  PR #787"))
