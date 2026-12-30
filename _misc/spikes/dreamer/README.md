# 🌙 Dreamer spike: ComfyUI as a render engine in the viewport

**Status**: 🚧 In progress. Done and measured on 2026-12-29: pokes 2 and 3 (Blender side), poke 1
(a real round trip through ComfyUI), poke 7 (speed, three backends) and both halves joined into
one live loop in the viewport. Not run yet: pokes 4, 5, 6 and 8 (stability was only looked at).

Plan this belongs to: `_misc/plan_tier6_viewport_diffusion_renderer.md`. That file does not yet
hold the poke list or the engine options (they were worked out on the planning whiteboard), so
they are repeated here. Throwaway code: nothing here is imported by the add-on and nothing in
`addon/` or `mcp/` changed.

**The pokes**: 1 round trip of one EEVEE picture plus depth through ComfyUI · 2 engine stub with
overlays on top · 3 EEVEE's picture under our Rendered view · 4 keeping objects apart with ID masks ·
5 48 frames through a video model · 6 preview and final from the same seed · 7 time per frame at
512 px · 8 stability with a fixed seed while the camera moves.
**Engine options**: A an add-on engine with EEVEE underneath · B render normally, then Dreamer ·
C a native hook in Bforartists.

## 🔭 Overview

The idea is a render engine called Dreamer: Blender supplies the picture and depth of the scene,
a ComfyUI workflow turns that into the final look, and the result is shown in the 3D View with
gizmos, outlines and the grid still on top. The biggest unknown on the Blender side was whether an
add-on can do this at all without a C++ change. **It can.** An add-on engine draws its own image
in the Rendered view, Blender draws its overlays over it, and the same add-on can grab the scene as
EEVEE draws it (colour and depth) in a few milliseconds for a small still scene. What is still unproven is
speed and stability: one real round trip through ComfyUI worked, but took half a second or more
per picture on a busy GPU, and nothing has been tried with a moving camera.

![The spike engine's test pattern with Blender's overlays on top](results/poke2_checker_under_overlays.jpg)

*The pink and teal pattern is drawn by the spike engine. The selection outline, move gizmo, grid
lines, 3D cursor, navigation gizmo and text are Blender's, drawn on top without any work from us.*

![EEVEE's picture, captured at 512 px and drawn back by the spike engine](results/poke3_eevee_capture_drawn_by_engine.jpg)

*Here the engine draws a 512 × 336 capture of the scene as EEVEE (Material Preview) shows it. In
Dreamer the diffusion result takes the place of this picture. Outline and gizmo line up with it.*

## 🧭 What we learned

| # | Question | Answer | How sure |
|---|---|---|---|
| 2 | Does an add-on engine keep the gizmo, selection outline, grid and 3D cursor? | ✅ Yes, Blender draws them over the engine's image | Seen on 5.3.1 and 5.2.3; only the 5.3.1 pictures are kept. Wireframe overlay and Edit Mode were **not** tried |
| 3 | Can we get EEVEE's picture while our engine owns the Rendered view? | ✅ Yes, colour and depth, from a timer | Measured, two versions |
| 3 | Can we get it from inside the engine's own draw call? | ❌ No: `Nested off-screen drawing not supported` | Same error on both versions |
| 3 | Do we have to flip the visible view to Material Preview to capture? | ❌ No, a second 3D View can do it (see the catch below) | Measured |
| 7 | Is Blender's side fast enough for a live preview? | 🟡 Likely: capture plus colour read-back took about 4 to 34 ms at 512 px | Still camera, three objects, noisy. See limits under Numbers |
| – | Is the ComfyUI plumbing itself slow? | Probably not: about 4 ms on loopback against a stand-in server | **Not** a real ComfyUI |
| 1 | Does a captured picture plus depth go through ComfyUI and come back usable? | ✅ Yes, with SDXL Turbo the layout and colours hold | One still, four recipes, see "Real round trip" |
| 7 | How fast is one picture? | 🔴 0.5 to 1.1 s here, well short of the 5 to 10 per second target | Untuned, GPU shared with other programs |
| 4, 5, 6, 8 | Masks, video, preview against final, stability in motion | ⏳ Not run | – |

So **engine option A** from the plan (an add-on engine with EEVEE underneath) works on Bforartists
5.2.3 and 5.3.1. Option C (a native hook in Bforartists) is not needed to get started.

### ⚠️ Catches found on the way

- **Capturing has to happen outside the draw call.** The engine's `view_draw` can only draw. A
  timer does the capture and hands the picture over. That fits the design anyway (capture, send,
  wait, show), but it means the picture under the gizmos is always at least one step behind.
- **The second 3D View is a real editor on screen.** In the spike another editor (the Properties
  editor) was turned into a 3D View to capture through. A shipping version needs somewhere to put
  it that the artist does not see or lose: a tiny area, a separate small window, or going back to
  flipping the visible view. Not solved here.
- **Flipping the visible view works but restarts our engine every time.** 20 capture loops created
  40 engine instances. Anything the engine keeps (connection, last picture) must live outside it.
- **Overlays follow the real geometry, not the picture.** In both screenshots the axis line and
  grid are hidden behind the cube and floor, so Blender covers overlays with the scene's own
  geometry without help from us. Good for a picture that matches the scene. Untested: a diffusion
  result whose shapes drift away from the geometry, where outlines would no longer sit on what
  the artist sees.
- **A crash at quit, twice.** The first two runs ended with an access violation while quitting
  (EEVEE freeing its Material Preview world, `MEM_CacheLimiter_unmanage`). After the script was
  changed to free its off-screen buffer, textures and images before quitting, three runs quit
  cleanly. This was watched by hand (run log and process list); the kept JSON cannot show it,
  since it is written before the quit call. The cause is not pinned down: it may be our clean-up order or a bug in these alpha
  builds. Worth watching, because a crash at quit is the kind of thing that loses trust.
- **`draw_view3d` does not call our engine.** Capturing the view while it is in Rendered mode
  gives a black picture and empty depth, and our `view_draw` is never asked. Fine for Dreamer, it
  never needs its own output back.
- **Colour is unchecked.** The capture is 8-bit and already has the view transform applied
  (`do_color_management=True`), which is what an image model wants. The engine then draws its
  texture through `bind_display_space_shader`, which expects scene-linear input, so a returned
  picture may get the view transform a second time. The kept pictures fit that: the cube is about
  (221, 76, 59) in the capture and about (200, 85, 64) once drawn back, the floor goes from about
  179 to 165. That is a hint, not a proof.

## 🔬 Numbers

Machine: RTX 4090, Windows, Vulkan backend. Window 1280 × 800, 3D View 1063 × 693, capture
512 × 336. Ranges are over three windowed runs with the test scene on Bforartists 5.3.1 (Blender
5.4.0 alpha) and one on 5.2.3 (Blender 5.3.0 alpha). In one of them both versions were open at
once, so treat the ranges as rough. Only the last 5.3.1 run and the 5.2.3 run are kept as JSON.

| Step | Time | Note |
|---|---|---|
| Engine draws its texture, per redraw of the window | 13 to 24 ms | Whole window redraw, likely held by the display's refresh |
| First timed EEVEE capture in a view | 84 to 261 ms | Not the true cold cost (one untimed capture runs before it), and not one-off: the second view paid it again |
| EEVEE capture after that | 2.6 to 12.7 ms | `GPUOffScreen.draw_view3d`, overlays off |
| Solid (Workbench) capture | 0.4 to 1.5 ms | Cheap fallback source |
| Read colour back to memory | 1.1 to 21 ms | `read_color`, 8-bit; very noisy between runs |
| Read depth back to memory | 0.8 to 9.6 ms | `read_depth`, float |
| Saving the passes through `bpy.data.images` | 16 to 45 ms | Covers two PNGs (colour and depth) plus preparing the depth picture, so it overstates one encode. A real build should encode in memory |
| Loop: flip view, capture, flip back, redraw | 40 to 57 ms (18 to 25 per second) | Restarts the engine twice per loop. No read-back in this loop |
| Loop: capture through second view, read colour, redraw | 27 to 55 ms (18 to 37 per second) | Engine is not restarted. Includes read-back, so not like for like with the row above |

**Limits of these numbers**

- The scene is three objects and the camera never moves. Nothing changes between captures.
- Neither loop uploads a new picture to the GPU; both redraw the old one. The cost of putting a
  returned picture on screen is missing.
- Capture and read-back may not split cleanly (drawing can finish during the read), so trust the
  sum more than the parts.
- The second view is itself a visible EEVEE view, and its own redraw may be inside the loop time.
  It was faster than flipping on 5.3.1 (26.8 against 48.9 ms) and slower on 5.2.3 (49.6 against
  40.2 ms).
- The outer ends of the ranges come from runs whose JSON was not kept and cannot be re-checked.

The maintainer's own measurement of a fast image model at 512 px is 5 to 10 pictures per second,
so 100 to 200 ms each. Against that, Blender's side looks like the smaller part. This is an
estimate from separate measurements, not a measured end-to-end frame.

Stand-in server (`comfy/results/overhead_fake_server.json`, loopback, no image generation, 30 runs):
upload, submit, wait and fetch add up to about 4 ms. This ran in the cloud workspace, not on the
RTX 4090 machine. It leaves out the 50 ms polling wait a real job would hit and a second upload
for depth. The test picture (239 KB at 512 px) was larger than the real capture (145 KB).

### Real round trip (pokes 1 and 7)

![Source capture, then four results](results/poke1_round_trip_sheet.jpg)

*Top row: the EEVEE capture, SDXL Turbo 2 steps, the same with depth guidance. Bottom row: Turbo
4 steps with stronger change and depth, then SDXL Lightning 2 steps with depth (broken: the
sampler settings in that recipe are most likely wrong for Lightning, not tuned).*

`comfy/round_trip_real.py` against ComfyUI 0.37.2 on the same RTX 4090, started on its own port
with its own input and output folders. Picture 512 × 336, one warm-up job, then 8 timed jobs with
a new seed each. Colour and depth go up as PNG files, the result is fetched after polling.

| Recipe | Median per picture | Range | Per second |
|---|---|---|---|
| Turbo, 2 steps, no depth | 503 ms | 472 to 881 | 2.0 |
| Turbo, 2 steps, depth ControlNet | 684 ms | 655 to 1348 | 1.5 |
| Turbo, 4 steps, depth, denoise 0.75 | 1121 ms | 1080 to 1482 | 0.9 |
| Lightning, 2 steps, depth | 691 ms | 662 to 1020 | 1.4 |

- **The plumbing is not the cost.** Upload 4 to 8 ms, submit 2 ms, fetch 6 ms. Nearly all the time
  is ComfyUI working.
- **This is slower than it should be, and the reason is not found.** ComfyUI's log showed about
  5.5 sampling steps per second, low for this card at this size. Other programs were using the
  GPU (about 6 GB in use before the start, and activity after the server was stopped) and nothing
  was tuned. The maintainer has seen 5 to 10 pictures per second with SDXL at 512 px, so treat
  these numbers as a first reading on a busy machine, not as the limit.
- **Same seed and same inputs give the same bytes back**, in 19 to 65 ms, because ComfyUI answers
  from its cache. Useful for the paused state; it says nothing about a moving camera.
- **First job after start** took 7.7 s (model load); the first job of each later recipe 1 to 5 s.
- **Side effect on the install:** starting ComfyUI this way ran its database upgrade once
  ("upgraded from None"). Inputs and outputs went to a temp folder, not the install's folders.
- Model files used were already on the machine. SDXL Turbo's licence limits commercial use (see
  Models and licences); it is used here to measure, not proposed as a default.

Results: `results/round_trip_results.json`.

### Second run: FLUX.2 klein 4B and one-step Turbo

![Source capture, Turbo one step, then FLUX.2 klein](results/poke1_round_trip_sheet_klein.jpg)

*Top row: the EEVEE capture, SDXL Turbo 1 step, the same with depth. Bottom row: FLUX.2 klein 4B
(fp8) 2 steps, fp8 4 steps, full precision 4 steps. klein gets the capture as a reference picture
and no depth map.*

Same script, same machine, about an hour later (GPU still shared with desktop programs).

| Recipe | Median per picture | Fastest | Per second |
|---|---|---|---|
| SDXL Turbo, 1 step | 328 ms | 321 | 3.0 |
| SDXL Turbo, 1 step, depth | 471 ms | 440 | 2.1 |
| SDXL Turbo, 2 steps | 459 ms | 448 | 2.2 |
| FLUX.2 klein 4B fp8, 2 steps, reference | 307 ms | 296 | 3.3 |
| FLUX.2 klein 4B fp8, 4 steps, reference | 671 ms | 475 | 1.5 |
| FLUX.2 klein 4B, 4 steps, reference | 579 ms | 555 | 1.7 |

- **klein is the better fit so far.** In 2 steps it turns the flat capture into a believable
  studio picture and keeps the cube and ball where they are, without a depth map and without a
  ControlNet. It is Apache-2.0. One still picture only; nothing here says how steady it is from
  frame to frame.
- **One-step Turbo barely changes the picture** at this setting, so its speed is not worth much.
- **ComfyUI has a floor of roughly 0.3 s per job here.** Going from 2 steps to 1 saved about
  130 ms for Turbo, yet one step still costs 328 ms. The rest is per-job work around the sampling
  (reading the uploads, encoding, decoding, saving a PNG, bookkeeping). That floor, more than the
  model, is what keeps this path from 5 to 10 pictures per second. Not broken down further.
- klein needs much more memory: about 19 GB of video memory was in use after the run (several
  models were loaded by then), against 1.5 GB at the start.

Results: `results/round_trip_results_run2.json`.

### StreamDiffusion (second backend, speed only)

![Source capture, then four StreamDiffusion settings](results/stream_sheet.jpg)

*Top row: the EEVEE capture, 1 step light, 1 step medium. Bottom row: 2 steps, 1 step strong.*

`streamdiffusion/stream_spike.py`: StreamDiffusion (Apache-2.0 code) with SD-Turbo and the tiny
VAE, image to image on the same capture, 100 pictures per setting, 512 × 336. Own Python 3.10
environment with torch 2.1 (cu121). **No TensorRT and no xformers**, so this is the slow way to
run it. No Blender and no transport in the loop: picture in memory to picture in memory.

| Setting | Whole picture | Model only | Picture → GPU | GPU → picture | Per second (whole / model) |
|---|---|---|---|---|---|
| 1 step, light (t 35) | 185 ms | 53 ms | 110 ms | 20 ms | 5.4 / 18.9 |
| 1 step, medium (t 25) | 160 ms | 46 ms | 94 ms | 16 ms | 6.2 / 21.9 |
| 2 steps (t 22, 32) | 113 ms | 44 ms | 58 ms | 11 ms | 8.9 / 22.9 |
| 1 step, strong (t 15) | 112 ms | 42 ms | 53 ms | 10 ms | 8.9 / 23.8 |

- **The model runs at about 19 to 24 pictures per second here**, five to seven times the best
  ComfyUI number above, and uses 2.6 GB of video memory.
- **The machine was not idle, so these are low readings.** The CPU showed 100 % load from other
  programs during the run, and the graphics card sat near 10 % use at low clock speed: the model
  was waiting for the CPU. The two CPU-side steps (turning the picture into a tensor and back)
  cost more than the model itself and shrank as the run went on, which fits a busy CPU rather
  than a fixed cost. In Dreamer those steps would be done differently anyway.
- **Quality is clearly below FLUX.2 klein.** The ball turns lumpy, small artefacts appear, and at
  the strong setting the floor becomes a slab. This is an SD 2.1-class model at one step.
- **No depth or other guidance was used.** Upstream StreamDiffusion does not list ControlNet
  support. A maintained fork (Daydream) and ComfyUI nodes built on it (ComfyStream) add SDXL and
  ControlNet; neither was tried.
- SD-Turbo's licence was not read; treat it as restricted until it is. Used to measure only.
- Installed outside the repo: environment in `Z:\AI\StreamDiffusion_spike`, model files in the
  maintainer's shared `models\diffusers` folder (`sd-turbo`, `taesd`).

Results: `results/stream_results.json` (second run; a first run without the stage split gave
7.8, 8.7, 8.8 and 6.9 whole pictures per second).

### Both halves joined: a live picture in the viewport

![StreamDiffusion's picture in the Rendered view, with Blender's overlays](results/live_stream_in_viewport.jpg)

*The vase is painted by StreamDiffusion from the EEVEE capture; the outline, move gizmo, grid,
cursor and all of the interface are Blender's. For comparison, the capture it was made from:
`results/live_source_in_viewport.jpg`. Six steps of the orbit: `results/live_orbit_six_frames.jpg`.*

`live_viewport_spike.py` with `streamdiffusion/stream_worker.py`: the spike engine owns the
Rendered view, a timer orbits the view around a patterned vase and for each step captures EEVEE
at 512 × 336, sends the pixels over a local socket to the worker (SD-Turbo, 2 steps, no TensorRT),
and shows the answer. One full turn in 60 steps, Bforartists 5.3.1, same machine, CPU still busy.

| Stage | Median |
|---|---|
| Capture (flip to Material Preview, draw, read back) | 10.2 ms |
| Worker (send, model, receive) | 38.1 ms |
| Picture to GPU texture | 4.5 ms |
| Redraw | 9.5 ms |
| **Whole step** | **64.4 ms, 15.5 per second** (slowest step 88 ms) |
| Same loop without the model | 25.6 ms, 39 per second |

- **This is the first end-to-end number, and it is above the 5 to 10 per second target.**
- **It is not steady.** The pattern on the vase changes from step to step, and once a handle
  appears. Same start noise every picture, no other measure against flicker.
- **The shape drifts from the geometry.** The painted vase is squatter than the real one, so the
  selection outline no longer sits on it. No depth or edge guidance was used.
- **The picture is behind the gizmo** by at least one step (two-step pipeline), more while orbiting fast.
- Colour: the scene was set to the Standard view transform and the returned picture converted to
  linear before drawing, so it is shown once-transformed. With other view transforms this needs
  real handling.
- A 60-frame clip was made from the screenshots (`streamdiffusion/make_clip.py`); at 5 MB it is
  not kept in the repo.

Results: `results/live_results.json`.

### Stability ladder, rung 3: feeding the last result back in

![Top: no feedback. Bottom: 50 % of the last result mixed in](results/stability_baseline_vs_feedback50.jpg)

*Five consecutive steps of the orbit. Top row: every picture made from the EEVEE capture alone.
Bottom row: the previous result, moved into the new view, mixed 50 % into the capture first.
The same at 70 %: `results/stability_baseline_vs_feedback70.jpg`.*

`stability_poke.py`: same vase and orbit, StreamDiffusion with SD-Turbo at **one** step. The
previous result is reprojected with the depth buffer and the two camera matrices (numpy), and
mixed into the capture where the same surface point was visible before. Score: mean difference
between each result and the reprojected previous result, 0 to 255, lower is steadier, over the
58 % of pixels that have geometry and were visible in both.

| Run | Unsteadiness (mean) | Worst step |
|---|---|---|
| EEVEE capture itself (the floor) | 1.5 | – |
| No feedback | 5.8 | 8.8 |
| 30 % feedback | 10.3 | 18.9 |
| 50 % feedback | 9.9 | 15.8 |
| 70 % feedback | 20.1 | 25.7 |
| Camera still, no feedback | 0.0 | 0.0 |

- **With the camera still the picture is perfectly steady** (same input, same start noise, same
  result). All the flicker comes from the input changing.
- **Naive feedback makes it worse by this score, and the pictures show why.** Neighbouring
  pictures do keep their pattern (bottom row), which is what we wanted. But the model re-dreams
  its own dream every step, so the whole scene walks away from the 3D scene: rings appear on the
  table, the vase leans, and at 70 % it is a different picture altogether within a second.
- **So feedback needs an anchor.** Something has to keep pulling the picture back to the
  geometry: shape guidance (rung 1), a much smaller dose, or feeding back in a way that does not
  compound. Rung 1 goes first.
- **The reprojection itself works.** On the raw captures it leaves an error of 1.5 out of 255.
- **Getting depth was harder than the first run suggested.** With overlays switched off, the
  off-screen draw returned a depth buffer of all zeros. Depth only came back from a draw with
  overlays on, so the poke draws twice (colour without overlays, depth with). The earlier
  "colour and depth in one capture" result only held because an overlays-on draw had happened
  just before. Whether overlays can change the depth they leave behind is not checked.
- Not a speed test: the reprojection runs on the CPU in numpy (18 ms a time, twice per step) on
  a machine that was already at full CPU load; steps took 150 to 280 ms.
- The view matrices only refresh on redraw; after moving the view from a script,
  `RegionView3D.update()` is needed before capturing.

Results: `results/stability_results.json`.

### Stability ladder, rung 1: depth guidance from Blender

![Top: no guidance. Bottom: Blender's depth as guidance](results/stability_no_guidance_vs_depth.jpg)

*Five consecutive steps of the orbit. Top: SD-Turbo from the capture alone. Bottom: the same with
Blender's depth buffer fed to a depth ControlNet.*

`streamdiffusion/stream_worker_dd.py` on the Daydream fork of StreamDiffusion (Apache-2.0), which
adds ControlNet. Blender sends its own depth as the guidance picture (the fork's "passthrough"
option), so no model has to guess depth. ControlNet: `thibaud/controlnet-sd21-depth-diffusers` at
strength 0.6. Same poke, same score as above.

| Run | No guidance (earlier run) | With depth guidance |
|---|---|---|
| No feedback | 5.8 (worst 8.8) | **4.3** (worst 6.1) |
| 30 % feedback | 10.3 | 6.1 |
| 50 % feedback | 9.9 | 5.0 |
| 70 % feedback | 20.1 | 8.1 |
| Camera still | 0.0 | 0.0 |
| Floor (EEVEE capture) | 1.5 | 1.5 |

- **Depth guidance helps: about a quarter less unsteadiness**, and the vase keeps one shape from
  step to step (no handle appearing). The painted pattern still changes every step.
- **It tames feedback but does not make it a win.** With guidance, 50 % feedback no longer runs
  away the way it did, yet it still scores a little worse than no feedback.
- Whether the guided shape matches the mesh outline was not checked; in the strip the vase looks
  somewhat squatter than the model.
- Step time about 110 ms here against 150 ms in the unguided run, on the same busy machine, so
  no speed conclusion; the worker reported about 56 ms per picture with the ControlNet.
- The ControlNet's model card gives its licence as "other", pointing at the preprocessors'
  licences. Unclear; measuring only.

Three things had to be worked around to run the fork without TensorRT (state of 2026-12-29):
the ControlNet was left on the CPU and every call then failed quietly, giving unguided pictures
that looked like a result; the model folder needs files without the `.fp16` name part; and the
"cached attention" option (the StreamV2V feature bank, rung 5) imports the TensorRT and
IP-Adapter extras even when TensorRT is off. After installing the IP-Adapter extra and
`polygraphy` and pinning `onnx` to 1.17, it still stops at `import tensorrt`. **Rung 5 is
therefore not tested: in this fork it needs the TensorRT install**, which was not done unasked.

Results: `results/stability_results_depth.json`.

### Stability ladder, rung 1 continued: depth plus edges

![Top: no guidance. Bottom: depth and edges](results/stability_no_guidance_vs_depth_and_edges.jpg)

*Five consecutive steps of the orbit. Top: no guidance. Bottom: Blender's depth plus edges found
in the EEVEE capture (canny), each through its own ControlNet.*

Same worker with a second ControlNet (`thibaud/controlnet-sd21-canny-diffusers`, strength 0.5,
edges detected in the colour capture by the fork's canny step). The idea: the painted pattern is
texture, not shape, so depth cannot hold it, but its lines show up as edges. Run on an idle
machine this time (CPU load 3 %); the depth-only run was repeated first and gave the same scores
as before.

| Run | No guidance | Depth | Depth + edges |
|---|---|---|---|
| No feedback | 5.8 (worst 8.8) | 4.3 (worst 6.1) | **4.1** (worst 5.7) |
| 30 % feedback | 10.3 | 6.1 | **4.2** (worst 5.6) |
| 50 % feedback | 9.9 | 5.0 | 4.7 |
| 70 % feedback | 20.1 | 8.1 | 5.4 |
| Floor (EEVEE capture) | 1.5 | 1.5 | 1.5 |

- **Edges add a little on their own (4.3 → 4.1) and a lot for feedback** (30 % feedback: 6.1 →
  4.2). With both guides, feeding the last picture back no longer drifts, though it still does
  not beat no feedback.
- **In the pictures the pattern is now the same kind of pattern from step to step** (wavy bands
  every time, where the unguided run jumped between zigzags, stripes and diamonds), but its
  lines still move. Not yet steady.
- We are at 4.1 with a floor of 1.5. The remaining gap is the model re-rolling fine detail.
- Step time about 110 ms with two ControlNets against 97 ms with one, including two draws and
  two CPU reprojections per step that a real build would not do this way; the worker reported
  about 65 ms per picture. No TensorRT.
- Canny thresholds and strengths are first guesses, not tuned. Edges from Blender itself
  (outlines, creases, material borders) were not tried.

Results: `results/stability_results_depth_edges.json`.

### Per-object prompts and view styles (the stills path)

![Viewport on top, then four styles; three steps of an object move, two of a camera move](results/object_prompts_sheet.jpg)

*Top row: what the viewport shows. Below: the same frames as photo, pencil, oil and watercolor.
Columns 1 to 3: the monkey head slides and turns with the camera still. Columns 4 and 5: the
camera orbits 50°.*

`object_prompt_poke.py` and `comfy/object_prompt_round_trip.py`. Three plainly coloured objects
each carry a prompt in a custom property ("fluffy pink fur, soft plush toy", "polished chrome
metal, mirror reflections", "glossy translucent plastic") and the view carries a style. The
prompt is put together from those: style first, then "The red object is made of …" per object.
FLUX.2 klein 4B (fp8, 4 steps) through ComfyUI takes the EEVEE capture as its reference; no
masks, no ControlNet, the same seed for every frame. 768 × 496, about 0.95 s per picture.

- **Per-object prompts work by pointing at the viewport colour.** Fur lands on the monkey,
  chrome on the ball, translucent plastic on the block, in all four styles. Without the object
  sentences the same picture stays flat red, blue and green
  (`results/object_prompts_with_and_without.jpg`).
- **The view style holds across the whole sequence**: paper, brush strokes and wash stay the
  same kind from frame to frame, though they are re-drawn each time, not locked.
- **Moving an object holds well.** Over eight frames the monkey stays the same pink plush toy as
  it slides and turns; only its face changes a little.
- **Moving the camera holds until objects overlap.** In the last camera frame the monkey is
  mostly hidden behind the block; the photo style then invents a large pink fur ball and turns
  the monkey shiny. The other three styles kept all three objects in that frame.
- **This is not a mask.** Binding by colour will fail when two objects share a colour or the
  wanted look needs the real materials in the capture. Blender can supply true object-ID masks
  (the poke already saves them next to each capture); using them for regional prompts is the
  next step and was not tried.
- Where the object's prompt comes from is open: typed by the artist, taken from the object or
  material name, or suggested by Coworker from a look at the viewport. Only the first was used.

Results: `results/object_prompts_results.json` (prompts as sent, timings).

### The stills path in the viewport ("paused" state)

| Plain viewport (EEVEE) | Dreamer, photo | Dreamer, watercolor |
|---|---|---|
| ![viewport](results/paused_1_viewport.jpg) | ![photo](results/paused_2_photo.jpg) | ![watercolor](results/paused_4_watercolor.jpg) |

*Window screenshots of Bforartists 5.3.1. Same scene, same selection, same move gizmo. In the
second and third the render engine is the spike's "Dreamer" (see the Render Engine field on the
right) and the picture in the 3D View came from ComfyUI. Camera turned, oil style:
`results/paused_5_oil_camera_turned.jpg`.*

`paused_viewport_spike.py` joins the pieces inside Blender: the add-on side captures the view
as EEVEE draws it, builds the prompt from the objects' own prompts and the view style, sends both
to ComfyUI (FLUX.2 klein 4B, 4 steps, 768 × 496) with the standard-library client, and the
custom engine draws the answer in the Rendered view. Blender adds outline, gizmo, grid, cursor.

| Stage | Time |
|---|---|
| Capture (includes saving a PNG) | about 37 ms |
| ComfyUI | 0.9 to 1.1 s (4.4 s the first time, model load) |
| Result into the viewport | about 10 ms |

- **This is the stills renderer in its smallest form**: stop moving, wait about a second, see
  the dreamed scene with your gizmos on it.
- The selection outline sits on the dreamed monkey in these shots, so klein kept the silhouette
  closely enough here. Not measured, and one scene only.
- The HTTP call blocks Blender for that second in this spike; a real build does it off the main
  thread and shows EEVEE meanwhile.
- The picture is 768 px stretched over the view. Full-size and upscaled stills are not done.

Results: `results/paused_results.json` (timings and the prompts as sent).

### Binding object prompts without colour: names and the object-ID picture

![Grey viewport, object IDs, then three ways of binding in two styles](results/object_ids_sheet.jpg)

*All objects share one grey material, so colour cannot tell them apart. Rows: the grey capture,
Blender's object-ID picture, then photo and watercolor, each bound three ways. Columns as before
(three steps of the object move, two of the camera move).*

`object_prompt_poke.py … grey` and `comfy/object_mask_round_trip.py`, klein 4B, 4 steps, 768 × 496.

| Way | How the prompt points at an object | Result | Time |
|---|---|---|---|
| `names` | "The monkey head is made of …" on the grey capture | Correct in all 10 pictures, including the overlap frame that failed with colour pointing. Faces keep their detail | 0.8 s |
| `key` | The ID picture as a second reference: "red marks the monkey head" | Correct in 9 of 10. Key colours leak into the result (green plastic, pinker fur; once the block came out blue metal) | 1.2 s |
| `key_only_ids` | The ID picture as the only reference | Right materials on the right objects, but the monkey loses its face: without shading it is a blob | 0.8 s |

- **The model recognises shapes well enough to bind by name**, at least for a monkey head, a
  ball and a cube. That is the cheapest route and it held best here. It will not help when two
  objects are the same kind of thing, or the shape has no name.
- **The ID picture as a second reference works as a pointer** and is the fallback for those
  cases, with colour leaking as its price.
- **Shading in the capture matters.** The model needs the lit picture for form.
- This is still pointing by words. True regional prompts, where a mask limits where a prompt
  applies, are not tried; with klein there is no obvious core-node way to do it.
- An object's prompt can therefore start from its name or type ("Suzanne", "Sphere"), which
  Blender has for free, with the artist's own words on top.

Results: `results/object_ids_results.json`.

### A render still at render size

![Dreamer still, 1920 × 1080](results/still_photo_1920x1080.jpg)

*1920 × 1080, FLUX.2 klein 4B, 4 steps, from the camera capture `results/still_capture_camera.jpg`.
Oil version: `results/still_oil_1920x1080.jpg`.*

`still_render_spike.py`: what F12 would do in its smallest form. It takes the scene camera and
the render resolution, captures exactly that frame as EEVEE draws it (off-screen, with the
camera's own matrices, so the viewport's shape does not matter), sends it at full size, crops the
answer to the render size, saves a PNG, loads it as an image data-block ("Dreamer Result") and
shows it in an Image Editor (`results/still_window_with_image_editor.jpg`).

| Stage | Time |
|---|---|
| Camera capture at 1920 × 1088 | 0.2 to 0.5 s |
| ComfyUI, 4 steps at 1920 × 1088 | 6.6 to 7.0 s |
| Crop, save PNG, load into Blender | 0.2 s |

- **Full HD directly, no upscaler needed**: fur strands, the monkey mirrored in the chrome ball,
  refraction in the block. About 7 seconds.
- The size sent is rounded up to a multiple of 16 and cropped afterwards (8 rows here), so the
  framing matches the camera frame.
- Not through Blender's render pipeline yet: no `render()` callback, no render result or passes,
  no progress, and it blocks. It writes its own image. That wiring is the engine work.
- Larger than about 4 megapixels, tiles or an upscaler would be needed; not tried.

Results: `results/still_results.json`.

### Permanence of a still under small changes

![Rows: one prompt changed, the monkey moved, the camera turned. "fresh" and "carry" columns](results/permanence_sheet.jpg)

*Row 1: the base still, the same with only the seed changed, then the ball's prompt changed to
brushed gold, rendered fresh and with the last render carried along. Row 2: the monkey moved.
Row 3: the camera turned 7°.*

`comfy/permanence_round_trip.py`, klein 4B, 4 steps, 768 × 496, the coloured frames of the object
poke. Each change is rendered `fresh` (new capture, same seed) and `carry` (new capture plus the
previous render as a second reference, told to keep its look). Score: mean difference to the
previous render per object region, 0 to 255, over pixels that show the same thing in both.

| Change | Way | Monkey | Ball | Block | Floor |
|---|---|---|---|---|---|
| Seed only (nothing else) | – | 17.2 | 65.2 | 39.7 | 6.5 |
| Ball's prompt → gold | fresh | 5.9 | 27.7 (meant to change) | 13.6 | 4.9 |
| Ball's prompt → gold | carry | 3.4 | 16.0 (meant to change) | 13.7 | 1.9 |
| Monkey moved | fresh | 10.1 | 7.7 | 4.3 | 2.3 |
| Monkey moved | carry | 4.0 | 5.8 | 4.4 | 1.4 |

- **The seed matters most.** With only the seed changed the picture is a different picture
  (ball 65, block 40; the monkey even changes pose). Keeping the seed is the first rule of
  permanence, and it is free.
- **With the seed kept, a small change stays fairly local.** Moving the monkey left the ball,
  block and floor close to the previous render (8, 4, 2). Changing the ball's prompt moved the
  untouched block by 14, though: its green shifts.
- **Carrying the last render is not a fix as tried here: it wins the score by ignoring the
  change.** In the sheet, `move_carry` shows the monkey where it was before, and `camera_carry`
  is the old camera angle. The model copied picture 2 and dropped the new layout from picture 1.
  Its low scores in those rows are therefore meaningless, and the camera rows are left out of the
  table for the same reason (and because pixels do not line up after a camera turn).
- **Carrying did work where the layout was unchanged**: for the prompt change it kept monkey,
  floor and background closer (3.4, 1.9 against 5.9, 4.9) while the ball turned gold, less
  strongly than fresh.
- So for stills: fixed seed by default, and "keep the last render" only for look changes, not
  for moves. A way to carry the look across a move without overriding the layout (other wording,
  reference order, a mask from the object IDs) is open.
- One base picture, one seed, one wording per case.

Results: `results/permanence_results.json` (all scores including the camera rows, timings, prompts).

**Where this leaves the speed question.** Fast and good are in two different places today: klein
through ComfyUI looks right at about 3 per second, StreamDiffusion with SD-Turbo runs at 19 to 24
per second (model only) and looks rough. Worth trying next: StreamDiffusion with TensorRT and an
idle machine, the SDXL and ControlNet fork, and klein outside ComfyUI's job queue.

Viewport results: `results/viewport_results_bfa531.json`, `results/viewport_results_bfa523.json` (local
folder paths trimmed after the run; the 5.2.3 file is from the script one commit before the
splash fix, same measurements).
Captured passes: `results/poke3_eevee_capture_512.png`, `results/poke3_depth_capture_512.png`.

## 🧰 What is in this folder

| Path | Runs in | What it is |
|---|---|---|
| `viewport_engine_spike.py` | Bforartists, in a window | Pokes 2 and 3 plus Blender-side timing. Builds its own small scene, writes JSON and screenshots, quits itself |
| `comfy/comfy_client.py` | plain Python, standard library only | Upload, submit, poll, fetch, interrupt, "which nodes are missing" check, timed round trip. Known gaps: connection errors are not wrapped, interrupt is global, the server's upload name is ignored, a timed-out job keeps running |
| `comfy/fake_comfy_server.py` | plain Python | Stand-in for ComfyUI's HTTP routes, echoes the uploaded picture back |
| `comfy/test_comfy_spike.py` | plain Python | 5 tests of the client against the stand-in |
| `comfy/measure_overhead.py` | plain Python | Times the plumbing against the stand-in |
| `comfy/round_trip_real.py` | plain Python, needs a running ComfyUI | Pokes 1 and 7: four recipes, timed, results as JSON and pictures |
| `comfy/workflows/img2img_depth_sdxl.json` | – | Early draft, never run. The workflow that did run is built in `round_trip_real.py` (it adds the `vae` input the ControlNet node takes) |

### Rerun

```sh
# Viewport pokes (use absolute paths; output goes outside the repo). About 15 seconds.
bforartists --factory-startup --enable-event-simulate \
  --python _misc/spikes/dreamer/viewport_engine_spike.py -- <out_dir>

# ComfyUI plumbing against the stand-in server
python -B -m unittest discover -s _misc/spikes/dreamer/comfy -p "test_*.py"
python -B _misc/spikes/dreamer/comfy/measure_overhead.py
```

Run the viewport script with a clean profile (`BLENDER_USER_RESOURCES` pointing at an empty folder
and no inherited `OCIO` or `BLENDER_*` variables) so it cannot touch a working setup.

## 📚 Research notes

**Blender**

- `RenderEngine.view_update` and `view_draw` are the two calls an add-on engine gets for the
  viewport. Blender composites the engine's image first and its overlays after, which is why
  gizmos and outlines come for free.
- `bl_use_eevee_viewport = True` keeps Material Preview as EEVEE while our engine is selected.
  That is what makes "EEVEE underneath" possible without touching the scene's engine setting.
- `gpu.types.GPUOffScreen.draw_view3d(scene, view_layer, space, region, view_matrix,
  projection_matrix, do_color_management=True)` draws a 3D View into a buffer with the shading of
  the `space` it is given, and any camera matrices. Colour and depth are then read from the bound
  framebuffer.
- Not looked at yet: render passes proper (normals, object IDs, motion vectors). The viewport
  capture gives colour and depth only. IDs for per-object prompts (poke 4) probably need a second
  capture with flat ID colours, or a real render.

**ComfyUI** (from its server documentation)

- A workflow in "API format" is a plain dictionary of nodes. `POST /prompt` queues it and answers
  with an id, or with `node_errors` when a node or model is missing.
- Results can be fetched after the fact (`/history/{id}` then `/view`) or pushed over the
  websocket. A built-in node, `SaveImageWebsocket`, sends the finished picture straight over the
  websocket without writing it to disk, which is the better fit for a live preview. The spike
  client only does the fetch-after way, because Python's standard library has no websocket client.
  A real build needs a small websocket client of our own or a vendored one (licence to check).
- `/system_stats` reports free video memory, `/object_info` lists installed node classes (used by
  the "missing nodes" check), `/interrupt` stops the running job, `/queue` shows what is waiting.
- Comfy Cloud takes the same workflow format with an API key and needs a paid subscription.
- Open: interrupt stops the running job only. Jobs already queued behind it need removing
  separately. For a live view we should never queue more than one job ahead.

**Models and licences** (weights are licensed separately from code)

Read on 2026-12-29 from the model pages on Hugging Face and stability.ai; check again before
anything ships.

- SDXL base 1.0: CreativeML Open RAIL++-M, commercial use allowed with use restrictions.
- SDXL Turbo: Stability's own licence. Free for research and non-commercial use, and under the
  Community Licence for people and organizations below 1 M USD yearly revenue. Above that it needs
  a paid licence. We could point to it but should not make it the default Look without saying so.
- Not checked yet: licences of the fast distillations for SDXL (few-step LoRAs and checkpoints),
  of depth ControlNets for SDXL, and of the newer fast image models. This has to be done before
  any model is named as a default.

## 🧪 State of the machine used

ComfyUI 0.37.2 (desktop install) with its models under its base folder: SDXL base, Turbo and
Lightning checkpoints, an SDXL depth ControlNet, FLUX.2 klein 4B, Qwen Image Edit. It was not
running; the spike started the server itself on a spare port and stopped it afterwards.

## ➡️ Next

1. **Find the speed** (poke 7): rerun on an idle GPU, try 1 step, compare FLUX.2 klein 4B, and
   find what the maintainer's 5 to 10 per second setup does differently. Then join both halves:
   capture → ComfyUI → picture in the viewport, timed as one loop.
2. **Websocket return path**: replace polling with `SaveImageWebsocket` and measure the difference.
3. **Where the capturing view lives**: tiny area, extra window, or flipping. Pick one by trying
   them with a person at the mouse (orbiting, Edit Mode, playback).
4. **Colour and drift**: draw the returned picture without a second view transform, and look at
   how outlines sit on a picture whose shapes differ from the geometry. Also try the wireframe
   overlay and Edit Mode.
5. **Poke 8** (stability while orbiting with a fixed seed), then 4, 6 and 5.
6. Reproduce or rule out the quit crash on a release build.
