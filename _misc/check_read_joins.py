"""Check of the sliced sound read (#693): run it in Blender, not as a unit test.

    blender --background --factory-startup --python _misc/check_read_joins.py -- WORKDIR [SECONDS] [RATE]

Generates a known sound (noise, a 440 Hz tone and a 4 ms 3 kHz click at every k + 0.25 s), renders it into an
MP4 with H.264 + AAC (as real footage is) in WORKDIR, then reads it twice with the add-on's reader
(``speech._write_wav``): in slices of 5 s with the 0.1 s pre-roll, and without the pre-roll; and once whole in
one call.  Prints, around the joins (every 5 s): the level of each read against the whole read in 1 ms bins
from -10 to +10 ms (a dip means the decoder is quieter right after a seek), the sample counts, and where the
clicks fall against true time and against the whole read (the block shift, in 16 kHz samples).
"""
import importlib
import os
import sys
import types
import wave

import numpy as np
import aud
import bpy

argv = sys.argv[sys.argv.index("--") + 1:]
work = argv[0]
secs = float(argv[1]) if len(argv) > 1 else 300.0
rate = int(argv[2]) if len(argv) > 2 else 48000
os.makedirs(work, exist_ok=True)
mp4 = os.path.join(work, "joins_{:d}.mp4".format(rate))
R = 16000

if not os.path.isfile(mp4):
    P, n = 7, rate * 7
    t = np.arange(n) / rate
    sig = np.random.default_rng(1).standard_normal(n) * 0.03 + 0.15 * np.sin(2 * np.pi * 440.0 * t)
    L = int(round(0.004 * rate))
    burst = np.hanning(L) * np.sin(2 * np.pi * 3000.0 * np.arange(L) / rate)
    for k in range(P):
        c = int(round((k + 0.25) * rate))
        sig[c:c + L] += 0.7 * burst
    pcm = np.round(np.clip(sig, -1, 1) * 32767).astype("<i2")
    stereo = np.ascontiguousarray(np.stack([pcm, pcm], axis=1)).tobytes()
    src = mp4[:-4] + ".src.wav"
    with wave.open(src, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        left = int(round(secs * rate))
        while left > 0:
            k = min(left, n)
            wf.writeframes(stereo[:k * 4])
            left -= k
    sc = bpy.context.scene
    ed = sc.sequence_editor_create()
    coll = ed.strips if hasattr(ed, "strips") else ed.sequences
    sc.render.fps, sc.render.fps_base = 1, 10.0
    frames = int(np.ceil(secs / 10.0))
    coll.new_sound("snd", src, 1, 1)
    coll.new_effect("col", 'COLOR', 2, frame_start=1, length=frames)
    sc.frame_start, sc.frame_end = 1, frames
    r = sc.render
    r.resolution_x = r.resolution_y = 64
    r.image_settings.media_type = 'VIDEO'
    r.image_settings.file_format = 'FFMPEG'
    r.ffmpeg.format, r.ffmpeg.codec, r.ffmpeg.audio_codec = 'MPEG4', 'H264', 'AAC'
    r.ffmpeg.audio_bitrate, r.ffmpeg.audio_mixrate, r.ffmpeg.audio_channels = 192, rate, 'STEREO'
    r.filepath, r.use_file_extension = mp4, False
    bpy.ops.render.render(animation=True)

repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pkg = types.ModuleType("bfacw_check")
pkg.__path__ = [os.path.join(repo, "addon", "bfa_coworker")]
sys.modules["bfacw_check"] = pkg
speech = importlib.import_module("bfacw_check.speech")

SLICE = 5.0
speech.SLICE_START_S = speech.SLICE_MIN_S = speech.SLICE_MAX_S = SLICE
speech.PIECE_S = 30.0
whole = aud.Sound.file(mp4)
total = whole.length / whole.specs[0]
ref = np.asarray(whole.rechannel(aud.CHANNELS_MONO).resample(R, 2).data(), dtype=np.float32).reshape(-1)
ref = (np.clip(ref, -1, 1) * 32767).astype("<i2")
print("MP4 {:s}: {:d} Hz, {:.3f} s; whole read {:d} samples".format(os.path.basename(mp4), int(whole.specs[0]), total, len(ref)))


def read(preroll):
    speech.PREROLL_S = preroll
    out = os.path.join(work, "sliced_{:.1f}.wav".format(preroll))
    speech._write_wav(mp4, out)
    with wave.open(out, "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")


W, B = 160, 16
L = int(round(0.004 * R))
tmpl = np.hanning(L) * np.sin(2 * np.pi * 3000.0 * np.arange(L) / R)


def clicks(y):
    out = []
    for k in range(int(len(y) / R) - 1):
        exp = (k + 0.25) * R
        a, b = int(exp) - 320, int(exp) + 320 + L
        c = np.correlate(y[a:b].astype(np.float64), tmpl, mode="valid")
        i = int(np.argmax(c))
        y0, y1, y2 = c[i - 1], c[i], c[i + 1]
        out.append(a + i + 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2) - exp)
    return np.array(out)


cr = clicks(ref)
for preroll in (0.1, 0.0):
    x = read(preroll)
    acc_x = np.zeros(2 * W // B)
    acc_r = np.zeros(2 * W // B)
    joins = [int(round(SLICE * k * R)) for k in range(1, int(total // SLICE))]
    for i in joins:
        acc_x += np.sqrt((x[i - W:i + W].astype(np.float64).reshape(-1, B) ** 2).mean(axis=1))
        acc_r += np.sqrt((ref[i - W:i + W].astype(np.float64).reshape(-1, B) ** 2).mean(axis=1))
    db = 20 * np.log10(acc_x / acc_r)
    cx = clicks(x)
    print("PRE-ROLL {:.1f} s: samples {:d} (whole {:d}, difference {:d}); {:d} joins".format(
        preroll, len(x), len(ref), len(x) - len(ref), len(joins)))
    print("  level at the joins against the whole read, dB per 1 ms from -10 to +10 ms:")
    print("  " + " ".join("{:+.1f}".format(v) for v in db))
    print("  first 1 ms after a join {:+.2f} dB, 1 to 10 ms {:+.2f} dB; clicks against the whole read: shift min {:+.2f} "
          "max {:+.2f} samples ({:.2f} ms); against true time: {:+.2f} to {:+.2f}".format(
              db[10], float(db[10:20].mean()), float((cx - cr).min()), float((cx - cr).max()),
              float(np.abs(cx - cr).max()) / R * 1000.0, float(cx.min()), float(cx.max())))
