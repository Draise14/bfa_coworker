import os, subprocess, sys, math
from PIL import Image, ImageDraw, ImageFont
W, H, FPS = 1280, 720, 30
F = "/usr/share/fonts/opentype/inter/"
font = lambda n, s: ImageFont.truetype(F + n + ".otf", s)
BG, PANEL, ACC, ACC2, TXT, MUTE, WARM = (30, 30, 30), (46, 46, 46), (92, 180, 240), (200, 200, 200), (236, 236, 236), (150, 150, 150), (242, 153, 74)
WELL, CARD, SELECTED, TIP = (38, 38, 38), (58, 58, 58), (79, 127, 192), (152, 204, 152)
T6, T7, TG, H3 = "/tmp/t6/", "/tmp/t7/", "/tmp/tg/", "/tmp/h3/"
_cache = {}
def img(path, size):
    k = (path, size)
    if k not in _cache:
        _cache[k] = Image.open(path).convert("RGB").resize((size, size), Image.LANCZOS)
    return _cache[k]
LOGO = Image.open("/tmp/vid/logo.png").convert("RGBA")
ease = lambda t: 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, t)))

def base(section, n, total=10):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W, 54), fill=WELL)
    lg = LOGO.resize((34, 34), Image.LANCZOS)
    im.paste(lg, (22, 10), lg)
    d.text((66, 16), "Bforartists", font=font("Inter-SemiBold", 20), fill=TXT)
    d.text((176, 18), "Dreamer  ·  view to dream  ·  spike, 1 Jan 2027", font=font("Inter-Regular", 16), fill=MUTE)
    for i in range(total):                                       # progress dots
        x = W - 40 - (total - 1 - i) * 18
        d.ellipse((x - 4, 23, x + 4, 31), fill=ACC if i == n else CARD)
    return im, d

def rounded(im, box, pic, r=14):
    m = Image.new("L", pic.size, 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, pic.size[0] - 1, pic.size[1] - 1), r, fill=255)
    im.paste(pic, box, m)

def slider(d, x, y, w, labels, pos, name):
    d.text((x, y - 34), name, font=font("Inter-Medium", 17), fill=MUTE)
    d.rounded_rectangle((x, y, x + w, y + 8), 4, fill=CARD)
    kx = x + w * pos
    d.rounded_rectangle((x, y, kx, y + 8), 4, fill=ACC)
    for i, lab in enumerate(labels):
        tx = x + w * i / (len(labels) - 1)
        d.line((tx, y + 14, tx, y + 20), fill=MUTE, width=2)
        f = font("Inter-Medium", 14)
        d.text((tx - d.textlength(lab, font=f) / 2, y + 24), lab, font=f, fill=TXT if abs(tx - kx) < 6 else MUTE)
    d.ellipse((kx - 11, y - 7, kx + 11, y + 15), fill=TXT, outline=ACC, width=4)

def wrap(d, text, f, width):
    out, line = [], ""
    for word in text.split():
        t = (line + " " + word).strip()
        if d.textlength(t, font=f) > width and line:
            out.append(line); line = word
        else:
            line = t
    return out + [line]

def ladder(n, kicker, title, text, labels, a_paths, b_paths, dial, inset=None, note="", hold=1.25, fade=0.4, tail=0.8):
    """One dial: the big picture steps through its ladder as the knob slides; a second look follows on the right."""
    steps = len(labels)
    total = steps * hold + tail
    for fi in range(int(total * FPS)):
        t = fi / FPS
        i = min(int(t / hold), steps - 1)
        into = t - i * hold
        k = ease(into / fade) if i > 0 else 1.0                   # fade in from the step before
        im, d = base(kicker, n)
        A = img(a_paths[i], 600)
        if i > 0 and k < 1.0:
            A = Image.blend(img(a_paths[i - 1], 600), A, k)
        rounded(im, (40, 86), A)
        d.rounded_rectangle((52, 642, 156, 672), 15, fill=WELL)
        d.text((66, 648), "claymation", font=font("Inter-Medium", 15), fill=TXT)
        x0 = 690
        d.text((x0, 86), kicker.upper(), font=font("Inter-SemiBold", 15), fill=ACC)
        d.text((x0, 110), title, font=font("InterDisplay-Bold", 38), fill=TXT)
        y = 168
        for line in wrap(d, text, font("Inter-Regular", 19), 540):
            d.text((x0, y), line, font=font("Inter-Regular", 19), fill=ACC2); y += 27
        pos = ((i - 1) + k) / (steps - 1) if i > 0 else 0.0
        slider(d, x0 + 6, 306, 520, labels, pos, dial)
        B = img(b_paths[i], 250)
        if i > 0 and k < 1.0:
            B = Image.blend(img(b_paths[i - 1], 250), B, k)
        rounded(im, (x0, 396), B, 10)
        d.text((x0, 652), "watercolour, same setting", font=font("Inter-Medium", 15), fill=MUTE)
        if inset:
            rounded(im, (x0 + 280, 396), img(inset[0], 250), 10)
            d.text((x0 + 280, 652), inset[1], font=font("Inter-Medium", 15), fill=MUTE)
        if note and i == steps - 1:
            f = font("Inter-SemiBold", 17)
            wN = d.textlength(note, font=f) + 28
            d.rounded_rectangle((52, 100, 52 + wN, 136), 18, fill=WELL)
            d.text((66, 108), note, font=f, fill=WARM)
        yield im

def card(n, lines, seconds, logo=False, small=""):
    for fi in range(int(seconds * FPS)):
        t = fi / FPS
        im, d = base("", n)
        y = 210 if not logo else 330
        if logo:
            lg = LOGO.resize((150, 150), Image.LANCZOS)
            im.paste(lg, (W // 2 - 75, 140), lg)
        for j, (txt, fnt, col) in enumerate(lines):
            a = ease((t - 0.25 * j) / 0.5)
            f = font(*fnt)
            c = tuple(int(BG[q] + (col[q] - BG[q]) * a) for q in range(3))
            d.text((W / 2 - d.textlength(txt, font=f) / 2, y + (1 - a) * 10), txt, font=f, fill=c)
            y += fnt[1] + 18
        if small:
            f = font("Inter-Regular", 16)
            d.text((W / 2 - d.textlength(small, font=f) / 2, H - 60), small, font=f, fill=MUTE)
        yield im

def levels(n, seconds):
    rows = [("1  SCENE", "dream weight · direction · seed · scene-light influence · delight weight", ACC),
            ("2  TAG", "direction in words · tag bias · reference + weight  (also on the world)", SELECTED),
            ("3  OBJECT / MATERIAL", "use the scene's dream weight, or its own · off = held", WARM),
            ("4  REFERENCE", "a picture pinned to the scene or to a tag, by weight", TIP)]
    for fi in range(int(seconds * FPS)):
        t = fi / FPS
        im, d = base("", n)
        d.text((80, 90), "THE CONTROLS, DRAFTED", font=font("Inter-SemiBold", 15), fill=ACC)
        d.text((80, 114), "From the whole scene down to one object", font=font("InterDisplay-Bold", 38), fill=TXT)
        for j, (a_, b_, col) in enumerate(rows):
            a = ease((t - 0.45 * j - 0.3) / 0.5)
            y = 200 + j * 112
            x = 80 + j * 46 + (1 - a) * 30
            c = lambda cc: tuple(int(BG[q] + (cc[q] - BG[q]) * a) for q in range(3))
            d.rounded_rectangle((x, y, W - 80, y + 92), 14, fill=c(PANEL))
            d.rounded_rectangle((x, y, x + 8, y + 92), 4, fill=c(col))
            d.text((x + 30, y + 14), a_, font=font("Inter-Bold", 24), fill=c(TXT))
            d.text((x + 30, y + 52), b_, font=font("Inter-Regular", 19), fill=c(MUTE))
        f = font("Inter-Regular", 16)
        s = "A lower level overrides the one above, for its own part of the picture only. Masks and depth order come from the 3D scene."
        d.text((80, H - 52), s, font=f, fill=MUTE)
        yield im

def write(name, frames):
    tmp, out = "/tmp/vid/scenes/_%s.mp4" % name, "/tmp/vid/scenes/%s.mp4" % name
    p = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (W, H), "-r", str(FPS), "-i", "-",
                          "-c:v", "libx264", "-crf", "19", "-preset", "veryfast", "-pix_fmt", "yuv420p", tmp], stdin=subprocess.PIPE)
    n = 0
    for im in frames:
        p.stdin.write(im.tobytes()); n += 1
    p.stdin.close()
    if p.wait() == 0:
        os.replace(tmp, out)
    print(name, n, "frames", flush=True)

P = lambda d, pat, ks: [d + pat % k for k in ks]
SCENES = {
 "01_title": lambda: card(0, [("Dreamer", ("InterDisplay-Bold", 84), TXT), ("View to dream, with granular control", ("Inter-Medium", 30), ACC2),
                               ("Where the spike stands  ·  1 January 2027", ("Inter-Regular", 20), MUTE)], 4.0, logo=True, small="Designed by Artists, Built for Art"),
 "02_weight": lambda: ladder(1, "Scene level", "Dream weight", "How far the picture may leave the viewport. Low keeps the 3D. High paints it. 100% is the full dream: only the direction is taken.",
        ["0", "25", "50", "75", "directed", "100"], [T6 + "source.jpg"] + P(T6, "dw_claymation_%03d.jpg", (25, 50, 75, 95, 100)),
        [T6 + "source.jpg"] + P(T6, "dw_watercolor_%03d.jpg", (25, 50, 75, 95, 100)), "dream weight  %", note="100% · full dream, direction only"),
 "03_bias": lambda: ladder(2, "Tag level", "Tag bias", "Each tagged part carries words: wall, fireplace, rug. Low bias lets the dream go its own way. High bias keeps every tag in its place.",
        ["0", "25", "50", "75", "100"], P(T6, "bias_claymation_%03d.jpg", (0, 25, 50, 75, 100)), P(T6, "bias_watercolor_%03d.jpg", (0, 25, 50, 75, 100)), "tag bias  %",
        inset=(T6 + "source.jpg", "the tagged viewport"), note="fireplace back where its box is"),
 "04_object": lambda: ladder(3, "Object / material level", "Its own dream weight", "One object overrides the scene. More weight: it is stylised and may outgrow its outline. Off: it is held. The mask and depth order come from the scene.",
        ["held", "25", "50", "75", "100"], [TG + "source.jpg"] + P(TG, "thing_kept_clear_claymation_%03d.jpg", (25, 50, 75, 100)),
        [TG + "source.jpg"] + P(TG, "thing_kept_clear_watercolor_%03d.jpg", (25, 50, 75, 100)), "the gnome's dream weight  %", note="behind the table, never through it"),
 "05_light": lambda: ladder(4, "Scene level", "Scene-light influence", "Do we listen to the scene's lamps? At 0 the direction lights the dream: a sunny morning. At 100 the lamps decide: a fire, and cool light from above.",
        ["0", "25", "50", "75", "100"], P(T6, "light_claymation_%03d.jpg", (0, 25, 50, 75, 100)), P(T6, "light_watercolor_%03d.jpg", (0, 25, 50, 75, 100)), "scene-light influence  %",
        inset=(T6 + "view_lit.jpg", "the scene's own lamps")),
 "06_seed": lambda: ladder(5, "Object level", "A seed of its own", "Re-dream one thing and keep the rest. The gnome changes with his seed; nothing else moves. Without his own seed he follows the scene's.",
        ["base", "seed 1", "seed 2", "seed 3", "seed 4"], [T7 + "seed_claymation_base.jpg"] + P(T7, "seed_gnome_claymation_%d.jpg", (1, 2, 3, 4)),
        [T7 + "seed_watercolor_base.jpg"] + P(T7, "seed_gnome_watercolor_%d.jpg", (1, 2, 3, 4)), "the gnome's seed", hold=1.0),
 "07_ref": lambda: ladder(6, "Reference", "A reference, by weight", "Pin a picture to a tag. A character sheet on the gnome: the coat arrives first, then the hat.",
        ["0", "25", "50", "75", "100"], [T7 + "seed_claymation_base.jpg"] + P(T7, "ref_sheet_claymation_%03d.jpg", (25, 50, 75, 100)),
        [T7 + "seed_watercolor_base.jpg"] + P(T7, "ref_sheet_watercolor_%03d.jpg", (25, 50, 75, 100)), "reference weight  %",
        inset=(T7 + "ref_sheet_claymation_picture.jpg", "the character sheet")),
 "08_world": lambda: ladder(7, "Tag on the world", "Backdrop influence", "The world behind the set is a tag too. Here its backdrop comes in: a starry night over hills. The room is untouched.",
        ["0", "25", "50", "75", "100"], [T7 + "seed_claymation_base.jpg"] + P(T7, "world_backdrop_claymation_%03d.jpg", (25, 50, 75, 100)),
        [T7 + "seed_watercolor_base.jpg"] + P(T7, "world_backdrop_watercolor_%03d.jpg", (25, 50, 75, 100)), "backdrop influence  %", hold=1.0),
 "09_worldlight": lambda: ladder(8, "Tag on the world", "World-light influence", "Decoupled from the backdrop: the light the world gives. Moonlight comes over the room, then both together.",
        ["0", "25", "50", "75", "100", "both"], [T7 + "seed_claymation_base.jpg"] + P(T7, "world_light_claymation_%03d.jpg", (25, 50, 75, 100)) + [T7 + "world_both_claymation.jpg"],
        [T7 + "seed_watercolor_base.jpg"] + P(T7, "world_light_watercolor_%03d.jpg", (25, 50, 75, 100)) + [T7 + "world_both_watercolor.jpg"], "world-light influence  %", hold=1.0),
 "10_levels": lambda: levels(9, 7.0),
 "11_end": lambda: card(9, [("A spike, not a product", ("InterDisplay-Bold", 52), TXT), ("Every picture is a single run on one machine.", ("Inter-Regular", 24), ACC2),
                            ("Known weak spots: strong light shifts an object's colours; tag-by-tag dreams need a light pass.", ("Inter-Regular", 19), MUTE),
                            ("Next: dream to 3D, by the same controls.", ("Inter-Medium", 22), WARM)], 5.5, small="Bforartists Coworker  ·  spike/dreamer  ·  PR #787"),
}
if __name__ == "__main__":
    if sys.argv[1] == "stills":
        for name, t in (("02_weight", 3.0), ("03_bias", 5.5), ("10_levels", 5.0), ("01_title", 3.0)):
            fr = list(SCENES[name]())
            fr[min(int(t * FPS), len(fr) - 1)].save("/tmp/vid/still_%s.jpg" % name, quality=90)
    else:
        for name in sorted(SCENES):
            if len(sys.argv) > 2 and name not in sys.argv[2:]:
                continue
            write(name, SCENES[name]())
