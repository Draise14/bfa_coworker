# 🌙 Dreamer spike: ComfyUI as a render engine in the viewport

**Status**: 🚧 In progress, last updated 2026-12-29. Run so far: the engine and overlay pokes,
real round trips through ComfyUI, a live loop with StreamDiffusion, three stability pokes
(feedback, depth guidance, depth plus edges), per-object prompts, the stills path in the
viewport, a render still at render size, and a first permanence test. Not run: ID masks as true
regional prompts, video models, surface-anchored noise, cached attention, TensorRT.

Plan this belongs to: `_misc/plan_tier6_viewport_diffusion_renderer.md` (section 0, PR #788).
Throwaway code: nothing here is imported by the add-on and nothing in `addon/` or `mcp/` changed.

**How to read this file.** "Where things stand" just below is current. Everything after it is a
log in the order the pokes ran; each section says what was known when it ran, and later sections
correct earlier ones where they say so. The original poke numbers (used in the first sections):
1 round trip through ComfyUI · 2 engine stub with overlays on top · 3 EEVEE's picture under our
Rendered view · 4 keeping objects apart with ID masks · 5 frames through a video model ·
6 preview and final from the same seed · 7 time per frame · 8 stability while the camera moves.
Engine options: A an add-on engine with EEVEE underneath · B render normally, then Dreamer ·
C a native hook in Bforartists.

## 🔭 Where things stand

Dreamer works as an add-on: a custom engine owns the Rendered view, Blender draws its gizmos over
it, and the picture underneath is made from EEVEE's own picture by a diffusion model. As a
**stills renderer** it already does something useful: stop moving and a second later the view is
dreamed, with a prompt per object and a style for the view, or render the camera frame at full HD
in about 7 seconds. As a **live view** it is fast enough but not steady: shape can be pinned with
depth and edge guidance, surface detail still changes every frame.

![Six window screenshots: the plain viewport, then the same scene dreamed](results/paused_six_screenshots.jpg)

*Bforartists 5.3.1. Top left is the plain viewport; the others have the spike engine selected and
show ComfyUI's picture under Blender's outline, gizmo and grid: photo, photo after moving the
monkey, watercolor, then oil and pencil after turning the camera.*

| Question | Answer | Where |
|---|---|---|
| Gizmo, outline, grid, cursor over an add-on engine's picture | ✅ Yes. Wireframe overlay and Edit Mode not tried | "What we learned" |
| EEVEE colour and depth while our engine owns the view | ✅ From a timer. Depth was unreliable with overlays off; a draw with overlays on always gave it, cause unknown | rung 3 section |
| Stills in the viewport (ComfyUI, FLUX.2 klein 4B, 768 px) | ✅ About 1 s per picture | "The stills path in the viewport" |
| Render still at render size (1920 × 1080) | ✅ About 7 s, own image, not yet Blender's render pipeline | "A render still at render size" |
| A prompt per object, a style for the view | ✅ Material lands on the right object, by colour or by name. Not by mask | two object sections |
| Holding while an object or the camera moves (stills) | 🟡 Material and style hold; the monkey's face and pose do not always; overlap can break it | same |
| Permanence of a still under a small change | 🟡 Fixed seed keeps most of it. Carrying the last render only works when the layout is unchanged | "Permanence" |
| A sequence of stills held steady with Blender's depth, IDs and matrices | 🟡 Anchoring every frame to one dreamed frame carried into view holds a scene with a moving object; a camera move needs more. Chaining from the previous frame falls apart | "A sequence of stills" |
| Full-size still that is the viewport picture, not a new dream | 🟡 An upscaling model keeps the picture; the reference recipe used so far re-dreams it | "Making the still larger" |
| Dream back into the scene (first poke, a gnome) | 🟡 Projection matches from the dream camera only; moss as native Gaussian splats bound to the mesh works but is rough; image-to-3D gives a usable untextured mesh in 37 s | "Dream to 3D, first poke" |
| A scene that holds from any side, from a ring of dream cameras | 🟡 Six dreams stay one gnome and the built scene reads from new angles; holes in the backdrop, ghosting where views overlap, shape mismatch remains | "second iteration" |
| One dreamed picture to a coloured 3D model (TRELLIS.2) | ✅ A whole gnome with a plausible back in 229 s, colour per vertex. 🔴 The textured path stalled in the bake | "third poke" |
| One dreamed picture to a Gaussian splat (TripoSplat) | ✅ A whole gnome in 18 s; the whole picture becomes a stage set with a flat backdrop. 🟡 Colour drifts on unseen sides | "fourth poke" |
| Telling what was dreamed on from what was dreamed new | ✅ A per-pixel map and per-object numbers from two pictures match what the eye sees. 🔴 New areas come out as one patch, not a list of things | "a first map" |
| Live view speed (StreamDiffusion, SD-Turbo, 512 px) | ✅ 15.5 per second end to end in one run, rough look | "Both halves joined" |
| Live view steadiness while orbiting | 🟡 Score 5.8 → 4.1 with depth and edge guidance; the capture itself scores 1.5 | three ladder sections |
| Feeding the last picture back in (live) | 🔴 Drifts without guidance; with guidance it stays on the scene but does not beat none | same |

## 🧭 What we learned (first two pokes)


| # | Question | Answer | How sure |
|---|---|---|---|
| 2 | Does an add-on engine keep the gizmo, selection outline, grid and 3D cursor? | ✅ Yes, Blender draws them over the engine's image | Seen on 5.3.1 and 5.2.3; only the 5.3.1 pictures are kept. Wireframe overlay and Edit Mode were **not** tried |
| 3 | Can we get EEVEE's picture while our engine owns the Rendered view? | ✅ Yes, colour and depth, from a timer | Measured, two versions |
| 3 | Can we get it from inside the engine's own draw call? | ❌ No: `Nested off-screen drawing not supported` | Same error on both versions |
| 3 | Do we have to flip the visible view to Material Preview to capture? | ❌ No, a second 3D View can do it (see the catch below) | Measured |
| 7 | Is Blender's side fast enough for a live preview? | 🟡 Likely: capture plus colour read-back took about 4 to 34 ms at 512 px | Still camera, three objects, noisy. See limits under Numbers |
| – | Is the ComfyUI plumbing itself slow? | No: about 4 ms against a stand-in, and about 15 ms against the real server later | See "Real round trip" |
| 1 | Does a captured picture plus depth go through ComfyUI and come back usable? | ✅ Yes, with SDXL Turbo the layout and colours hold | One still, four recipes, see "Real round trip" |
| 7 | How fast is one picture through ComfyUI? | 0.3 to 1.1 s at 512 px depending on model and steps | Later sections; the live path uses a streaming worker instead |
| 8 | Stability in motion | Run later, see the ladder sections | – |
| 4, 5, 6 | True masks, video, preview against final | ⏳ Not run | – |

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
  179 to 165. That is a hint, not a proof. (Later spikes set the Standard view transform and
  convert the returned picture to linear before drawing, which shows it once-transformed; other
  view transforms are open.)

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
  GPU (the card showed load from other programs before and after the run) and nothing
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
- **Part of each job is not sampling.** Going from 2 steps to 1 saved about 130 ms for Turbo, yet
  one step still costs 328 ms. Extending that line suggests very roughly 0.1 to 0.2 s per job of
  work around the sampling (uploads, encoding, decoding, saving a PNG, bookkeeping). Not measured
  directly.
- FLUX.2 klein 4B's licence is reported as Apache-2.0 by its maker; the model card was not read here,
  nor were the licences of its text encoder and VAE files.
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
  support. A maintained fork (Daydream) adds ControlNet and is used in the ladder sections below;
  ComfyUI nodes built on it (ComfyStream) were not tried.
- SD-Turbo's licence was not read; treat it as restricted until it is. Used to measure only.
- Installed outside the repo: a separate Python environment, and the model files (`sd-turbo` and
  `taesd`, the latter's licence not read) in a shared diffusers model folder.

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
- **The picture is behind the gizmo** by at least one step (two-step pipeline), and in this run by
  one more: the script moved the view without refreshing its matrices, so each capture showed the
  previous step's view (fixed in the script afterwards, not rerun). Speed numbers are unaffected.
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
| EEVEE capture itself (reference) | 1.5 | – |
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
- **Getting depth was harder than the first run suggested, and the cause is unknown.** The probe
  in the result file tried six settings: with overlays off, depth came back as all zeros under
  the AgX view transform and as real depth under Standard; reading it through a list instead of a
  buffer gave zeros both times; a draw with overlays on was the only way that worked under both
  transforms, so the poke draws twice (colour without overlays, depth with). With overlays on the
  nearest depth differs very slightly (0.9987192 against 0.9987237), so overlays do touch it.
- Not a speed test: the reprojection runs on the CPU in numpy (about 18 ms) on a machine that was
  already at full CPU load; steps took 150 to 280 ms.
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
| EEVEE capture (reference) | 1.5 | 1.5 |

- **Depth guidance helps: about a quarter lower score**, and the vase keeps one shape from
  step to step (no handle appearing). The painted pattern still changes every step. The unguided
  numbers came from the upstream library and the guided ones from the fork, so the fork was run
  without any ControlNet afterwards as a check: it also gives 5.8 with no feedback
  (`results/stability_results_fork_no_guidance.json`), so that comparison is fair. With
  feedback the unguided fork scores far worse than upstream did (23, 20, 19 against 10, 10, 20):
  feedback runs are chaotic and one run each says little about their exact size.
- **Feedback scores better with guidance but is still no win.** 50 % feedback scores a little
  worse than no feedback. The score cannot see drift from the scene; for that see the strip in
  the next section.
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
| EEVEE capture (reference) | 1.5 | 1.5 | 1.5 |

- **Edges add a little on their own (4.3 → 4.1) and a lot for feedback** (30 % feedback: 6.1 →
  4.2). It still does not beat no feedback. On drift, which the score cannot see:
  `results/stability_feedback50_no_guidance_vs_depth_and_edges.jpg` shows five steps of 50 %
  feedback, unguided on top (rings on the table, the vase leaning) and with both guides below
  (the vase stays a vase on a plain table, though colours wash out towards grey).
- **In the pictures the pattern is now the same kind of pattern from step to step** (wavy bands
  every time, where the unguided run jumped between zigzags, stripes and diamonds), but its
  lines still move. Not yet steady.
- We are at 4.1; the capture itself scores 1.5. That 1.5 is not a strict floor: it is the
  reprojection error of a plain, low-detail picture, and a more detailed picture would score
  higher even if perfectly steady. The score also averages all geometry, of which the vase is
  only a small part (most is table), and it rewards flat pictures. It is a rough yardstick.
- Step time about 110 ms with two ControlNets against 97 ms with one, including two draws and
  a CPU reprojection per step that a real build would not do this way (the kept file shows 109 ms
  for the guided run; the 97 ms run was not kept); the worker reported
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
- **Moving an object holds the material, not always the identity.** Over eight frames the monkey
  stays pink plush fur as it slides and turns. In the photo style it is a faceless fur shape in
  the three move columns and only shows a face later; pencil, oil and watercolor keep the face
  better.
- **Moving the camera holds until objects overlap.** In the last camera frame the monkey is
  mostly hidden behind the block; the photo style then invents a large pink fur ball and turns
  the monkey shiny. The other three styles kept all three objects in that frame.
- **This is not a mask.** Binding by colour will fail when two objects share a colour or the
  wanted look needs the real materials in the capture. Blender can supply true object-ID masks
  (the poke already saves them next to each capture); using them is tried in the section after next (as a
  second reference picture; true regional prompts are still open).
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
- How well the dreamed object stays inside Blender's selection outline varies by shot: close in
  the oil shot, off at one ear in the first photo shot, and in the photo shot after the move the
  fur spills well past the outline and the face is gone. Not measured, one scene only.
- The HTTP call blocks Blender for that second in this spike; a real build does it off the main
  thread and shows EEVEE meanwhile.
- The picture is 768 px stretched over the view. A full-size still is in the last-but-one section.
- "Result into the viewport, about 10 ms" leaves out the redraw, and the first capture took
  173 ms.

Results: `results/paused_results.json` (timings and the prompts as sent).

### Binding object prompts without colour: names and the object-ID picture

![Grey viewport, object IDs, then three ways of binding in two styles](results/object_ids_sheet.jpg)

*All objects share one grey material, so colour cannot tell them apart. Rows: the grey capture,
Blender's object-ID picture, then photo and watercolor, each bound three ways. Columns as before
(three steps of the object move, two of the camera move).*

`object_prompt_poke.py … grey` and `comfy/object_mask_round_trip.py`, klein 4B, 4 steps, 768 × 384
(the window came up a different shape in this run, so its times are not comparable with the
0.95 s of the colour test).

| Way | How the prompt points at an object | Result | Time |
|---|---|---|---|
| `names` | "The monkey head is made of …" on the grey capture | Correct in all 10 pictures, including the overlap frame that failed with colour pointing. Faces keep their detail | 0.8 s |
| `key` | The ID picture as a second reference: "red marks the monkey head" | Correct in 9 of 10. Key colours leak into the result (green plastic, pinker fur; once the block came out blue metal) | 1.2 s |
| `key_only_ids` | The ID picture as the only reference | Right materials on the right objects, but the monkey loses its face: without shading it is a blob | 0.8 s |

- By name the monkey is redrawn as a rounder, somewhat different head: it binds best but follows
  the given shape less closely than the key does.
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
the render resolution, captures that frame as EEVEE draws it (off-screen, with the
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
- The size sent is rounded up to a multiple of 16 (1088 rows) and cropped afterwards. In the
  recorded run the crop took all 8 extra rows from the bottom although the padding sits 4 above
  and 4 below, so the kept stills are 4 pixels off vertically. The script now crops centred;
  not rerun.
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
- The monkey's own score in the moved rows means little (the overlap shows different parts of it),
  and the place it left is not scored. The carry prompt also words the style differently from the
  fresh one, and a low score on the ball in the gold rows would be bad, not good.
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

### A sequence of stills: holding the look with Blender's own motion data

`object_prompt_poke.py … motion` and `comfy/motion_round_trip.py`. FLUX.2 klein 4B, 4 steps, 768 × 496, one
seed, the three objects with their prompts (pink fur, chrome, translucent plastic), photo style.
Two moves of 24 frames: **A** the monkey slides and turns, **B** the camera orbits 50°.

From depth, the camera matrix and each object's matrix, any pixel can be traced to where the same
surface point was in another frame, also on the moving monkey. "Carried" below means moved along
that trace. Six ways to make the sequence:

| Way | What goes into the model for frame N |
|---|---|
| fresh | Only the capture of frame N |
| carry | Capture + the dreamed frame N−1 as it is |
| anchor | Capture + the dreamed frame N−1 carried into view N (grey where nothing could be traced) |
| first | Capture + the dreamed **frame 0** carried straight into view N (one hop) |
| keys | Every 4th frame dreamed fresh (7 of 24); the others are the two neighbouring key frames carried into place and cross-faded. No model runs for them |
| live | StreamDiffusion, SD-Turbo with depth and edge guidance, 512 × 336, the object prompts as one sentence |

![Move A, the monkey moves](results/motion_A_strip.jpg)

![Move B, the camera orbits](results/motion_B_strip.jpg)

*Rows top to bottom: capture, fresh, carry, anchor, keys, first, live. Columns: frames 0, 2, 6, 10,
14, 18, 22, 23 (2 to 22 lie halfway between key frames).*

Score: each frame against the frame before it carried into its view, mean difference over the
traced pixels (76 % of the picture in A, 65 % in B). Lower is steadier. **It cannot see drift or
blur, so read it next to the pictures.**

| Way | A: all | A: monkey | B: all | B: ball | B: block | By eye |
|---|---|---|---|---|---|---|
| capture (reference) | 0.06 | 1.8 | 0.52 | 0.7 | 0.7 | – |
| fresh | 1.77 | 9.6 | 4.12 | 16.0 | 14.7 | Each frame is good; the monkey and the inside of the cube change from frame to frame |
| carry | 2.44 | 8.5 | 6.54 | 11.0 | 23.4 | 🔴 Falls apart within about 8 frames: white floor, melted monkey, the blue key colour comes back |
| anchor | 1.52 | 5.5 | 2.15 | 5.4 | 4.1 | 🔴 Best score in B, but it smears: softer every frame, the ball stretches, the monkey loses its face |
| first | **0.65** | 6.9 | 3.16 | 9.1 | 7.1 | ✅ in A: ball, cube and floor are the same picture in every frame and the monkey stays one toy. 🟡 in B: the look holds, but large flat panels and shadows appear on the floor |
| keys | 0.85 | 5.2 | 2.22 | 10.3 | 6.3 | 🟡 Clean, but between two key frames the monkey is a cross-fade of two different monkeys, and edges ghost a little |
| live | 0.78 | 12.0 | 2.12 | 6.8 | 5.2 | 🔴 Steady, but it is the capture's flat red, blue and green with a little gloss. The object prompts did not take |

- **Chaining from the previous frame piles up mistakes**, with or without carrying it into place.
  The score rewards it (anchor has the best number in B) while the picture gets worse. This is the
  same trap as feedback in the live path.
- **One hop from a fixed frame works**: with frame 0 carried into each view, a still scene with one
  moving object stays the same picture, and nothing piles up.
- **For a camera move one fixed frame is not enough**: by the last frame 56 % of the view could not
  be traced back to frame 0, and the grey filler we put there shows up as panels on the floor.
  Untested fixes: fill with the capture instead of grey, or anchor to the nearest key frame and
  build key frames one from the other.
- **Key frames plus geometry already give a watchable draft** at 7 dreams for 24 frames. The weak
  point is that fresh key frames disagree with each other; key frames made with ``first`` would not.
- **The live model does not follow object prompts at these settings.** It keeps shapes steady
  (that is what depth and edges are for) and mostly returns the capture's colours.
- The carried monkey is traced with its own matrix. Its score is highest everywhere because it also
  turns: the model redraws the face from a new side.
- Time per frame with two reference pictures was 1.8 to 3.3 s in this run, fresh 1.3 to 2.4 s, on a
  machine that was busy; ComfyUI's own log shows single jobs between 1 s and 7 s. Not a speed test.
  The trace on the CPU took about 0.2 s per frame (numpy, not tuned). The live worker took 240 to
  390 ms per picture here because ComfyUI was holding the GPU at the same time.
- One scene, one seed, one style. Judged from the strips, not from playback. Clips exist
  (`motion_A.gif`, `motion_B.gif`, about 3 MB each) but are not in the repository.

Results: `results/motion_results.json` (all scores per object, timings, prompts).

### Making the still larger without dreaming it again

A note from the maintainer, kept as a rule for the design: **the full-size render must be the
picture the artist saw in the viewport, made larger. It must not be a new dream.** The dreamed
view (through the camera) is the source; an enlarging recipe takes it from there.

`comfy/upres_round_trip.py`: one dreamed 768 × 496 frame enlarged 2.5× to 1920 × 1240, three ways. Score:
shrink the result back and compare with the source (0 = the same picture).

| Way | Difference to the source | Time | By eye |
|---|---|---|---|
| Plain resize | 0.04 | – | Same picture, soft |
| Upscaling model (4x-UltraSharp, then resized) | 0.83 | not measured | ✅ Same picture, cleaner edges, a little more fur detail. Adds no content |
| klein at full size with the small picture as its reference, asked to reproduce it exactly | 5.04 | not measured | 🔴 A sharp, good-looking picture of **a different shot**: objects larger and reframed, the cube redrawn |

![Whole picture: source resized, upscaling model, klein](results/upres_whole_source_upscaler_klein.jpg)

![A crop at full size, same order](results/upres_crops_resize_upscaler_klein.jpg)

- **So the rule is not automatic.** Handing the viewport picture to the image model as a
  "reference" gives a new dream. The earlier full HD still in this log was made that way from a
  camera capture, so it was also a new dream, not an enlargement of what the viewport showed.
- **An upscaling model keeps the picture**, but adds little real detail at 2.5×. The times in the
  result file are of repeat jobs that ComfyUI answered from its cache, so they say nothing.
- Untested and the likely answer for more detail: enlarge with the upscaling model first, then
  repaint in tiles at low strength so the model can only sharpen what is there. That needs an
  image-to-image recipe (start from the picture's own latent with partial noise), not a reference
  recipe. One picture, one seed.

Results: `results/upres_results.json`.

### Dream to 3D, first poke: a mossy stone gnome

`gnome_poke.py`, `comfy/image_to_mesh_round_trip.py`, `gnome_mesh_view.py`. Bforartists 5.3.1, FLUX.2 klein 4B
(4 steps, 1024 × 1024), one seed, one run of each.

**1. Blockout to dream.** Seven primitives in flat key colours, one prompt that names each colour.

![Blockout, dream, and the dream projected back, seen from the dream camera and three other places](results/gnome_sheet_1.jpg)

*Top: the blockout, klein's dream of it, the dream projected back onto the blockout seen from the
dream camera. Bottom: the same projection from 40° left, 45° right, and high and close.*

- The dream is a charming cartoon gnome and it keeps the layout, but it **changed shapes**: the
  flat teal disc became a tall boulder, arms and mushrooms appeared. It also kept the key colours
  as paint (red hat, yellow beard, purple boots) although the prompt asked for grey stone.
- **Projection back** is a camera-space lookup in each material, no UVs. From the dream camera the
  blockout shows the dream exactly. From elsewhere it shows what one view cannot give: the dreamed
  boulder is larger than the blockout stone, so its paint lands on the floor and stretches; whatever
  was behind something gets the picture of the thing in front. Hat and face hold up about 40° round.
- So the "does this object need more than a texture" check matters at once: here the stone's
  outline disagrees with the dream and would need a new shape, while hat, face and beard would do
  with paint from a few more views.

**2. Moss as Gaussian splats bound to the surface.** A Geometry Nodes modifier on the gnome parts
scatters points only where the projected dream is green, lifts them a little along the normal,
colours them from the dream, and turns them into Blender's native Gaussian-splat point cloud type.

![With moss splats, from four places; below, the same after tilting the hat](results/gnome_sheet_2.jpg)

![Close: projection only, with moss splats, hat tilted](results/gnome_close_plain_moss_tilted.jpg)

![The Bforartists window with the scene](results/gnome_window.jpg)

- ✅ **It works natively.** The evaluated objects carry point clouds of type `GAUSSIAN_SPLAT`
  (about 25 000 points on the stone, 1 300 on the hat) and EEVEE draws them as soft tufts over the
  mesh, in the viewport, with no add-on renderer.
- ✅ **They are bound to the mesh.** They are generated from the surface on every evaluation, so
  when the hat is tilted its moss goes with it. (The projected picture does not: it is in world
  space, which is why a real bake to UVs is the next step.) A deforming mesh was not tested; a
  first try with a bend modifier did not bend visibly and was replaced by the tilt.
- The attributes a splat point cloud needs were found by importing a small 3DGS file and listing
  what arrived: `radiance:base` (colour and opacity), `scale`, `rotation`. Colour is stored as such
  files store it (shown colour = 0.5 + 0.2821 × value); a first run with plain colours drew pale
  grey tufts.
- 🟡 **It is rough.** The tufts are darker than the dream's moss, there is a dark fuzzy rim along the hat's
  outline (where the projection picks up the green background behind it), and every tuft is the
  same kind of blob. Nothing here reads the dream's depth or texture detail; it only reads "green".

**3. A new mesh from the dreamed element.** The dream, cut out with Blender's own mask of the
blockout (grown by 30 px, white outside), went to an image-to-3D model in ComfyUI.

![The cut-out element and the mesh from four sides](results/gnome_mesh_sheet.jpg)

- ✅ 36.5 s including loading the model: a recognisable gnome statue with face, beard, hat, arms,
  boots and base. 238 000 vertices, 613 000 faces, **no UVs, no texture**.
- 🟡 Thin upright sheets stand behind it: the grown mask let some forest background through and the
  model built it as geometry. A tighter mask (from the dream, not from the blockout) is needed.
- The model used was Hunyuan3D 2.1's shape step, only because its ComfyUI recipe is ten nodes and
  the file was on the machine. Its licence is restricted (see `research_dream_to_3d.md`); TRELLIS.2 is
  the candidate for a default and was not run.
- Not done: placing the new mesh in the scene at the gnome's position and scale, texturing it,
  reducing it.

Results: `results/gnome_results.json`, `results/image_to_mesh_results.json`, `results/gnome_mesh_view.json`.

### Dream to 3D, second iteration: from one camera to a ring of cameras

`gnome_multicam_poke.py`. Same blockout, plus a backdrop dome. Six dream cameras 60° apart, klein 4B,
4 steps, 1024 × 1024, one seed, one run.

What changed against the first poke:

| Step | First poke | This one |
|---|---|---|
| Views | One | Six, dreamed in the order 0, 1, 5, 2, 4, 3 |
| Keeping the views alike | – | Before each new view the scene is captured from that camera showing the paint so far (grey where there is none) and given to klein as a second reference |
| Putting paint on surfaces | Lookup through one camera, goes through objects | One material: for every view a lookup through its camera, kept only where that camera's own depth picture says the point was visible, weighted by how squarely the surface faced it |
| Background | Lost | A dome around the scene is part of the blockout and takes the dreamed forest |
| Moss splats | From one view, with a dark rim | From three views, only on surface facing that view, colour converted to display values first |

![Top: blockout from each dream camera. Middle: what was already painted, as seen from that camera, when it was dreamed. Bottom: the six dreams](results/gnome_multicam_dreams.jpg)

*Columns are cameras 0 to 5. The middle row is the second reference each dream was given (camera 0
had none; its cell repeats camera 1's).*

![The built scene from 12 places that are not dream cameras](results/gnome_multicam_built_turntable.jpg)

![From above without and with moss splats; from the side without and with](results/gnome_multicam_high_and_close.jpg)

- ✅ **The six dreams are one gnome.** Same hat, beard, coat, boots and boulder all the way round,
  including a believable back, and one forest. The "paint so far" reference did that; nothing was
  tuned. 26 s of model time for the six.
- ✅ **The scene holds from places no dream camera stood**: gnome, boulder, floor and a forest
  around it, from seven primitives and a dome. The visibility test works: paint no longer goes
  through the gnome onto what is behind it.
- ✅ **Moss splats are green now** and sit on the boulder and coat without the dark rim.
- 🔴 **Grey gnome-shaped holes on the backdrop.** Each camera has a narrow view, so the piece of
  dome hidden behind the gnome from one camera is in no other camera's frame. The top of the dome is
  not painted either. Needs wider or more cameras for the surroundings, or the surroundings made
  as their own step.
- 🔴 **Ghosting where views overlap**, clearest on the floor and the tree trunks: the dreams agree
  in look but not pixel for pixel, and a weighted average shows both. A blend where the best view
  wins outright should fix most of it. Untested.
- 🔴 **The boulder still spills onto the floor**: the dream draws a bigger boulder than the
  blockout's, so a ring of boulder is painted on the ground. This is the shape question, not a
  paint question.
- 🟡 A small picture-in-picture patch floats near the hat in several views: one dream painted a
  tiny copy of the scene into a grey area and it was projected like everything else.
- 🟡 Face, arms and mushrooms are paint on simple shapes. From the side the nose and beard are right
  because the blockout had them; the arms are flat.
- Still a lookup, not a bake: nothing is written to UV textures, lights do nothing (the material
  emits the dream), and a moved object would slide under its paint.

Results: `results/gnome_multicam_results.json`. A turntable clip exists (1 MB) but is not in the repository.

### Dream to 3D, third poke: one dreamed picture to a coloured model with TRELLIS.2

`comfy/trellis_round_trip.py`, `gnome_mesh_view.py … keep`. The first dream of the second iteration (one
picture, gnome in a forest) went to ComfyUI's own "Pixal3D / TRELLIS.2 image to model" template with
its TRELLIS.2 switch on. The script reads the template from the ComfyUI install at run time and
converts it for the HTTP API; nothing of it is in this repository.

![The dreamed picture, then the model from the front, three-quarter, side and back](results/gnome_trellis_sheet.jpg)

- ✅ **One picture in, a whole coloured gnome out**: hat with moss, face, beard, coat, boots, the
  boulder with its mushrooms, and a sensible back that the picture never showed. The template cut
  the gnome and boulder out of the forest by itself (its background-removal step).
- 229 s including loading the models. 350 000 vertices, 686 000 faces. Colour is **per vertex**;
  the file has no UVs and no texture images.
- 🔴 **The template's textured path did not finish.** Its unwrap ran (16 000 charts) and then the
  texture bake sat at its second of five steps with the GPU's 24 GB full, for more than nine minutes
  at the template's sizes and again at 150 000 faces and 2K textures. Both were stopped. The result
  above is the template's "painted mesh" branch with the unwrap and bake left out. Why the bake
  stalls here was not found; other programs were using the same GPU.
- 🟡 Colours are flatter than the dream (blue coat rather than the dream's teal, less painterly),
  and the mesh is one dense piece: gnome and boulder fused, no parts.
- Not done: putting it into the scene at the blockout's place and scale, reducing it, real
  materials. Two settings of the template did not match this ComfyUI version and were filled in
  (a missing value took the node's default; one node's choice with extra boxes needed special
  handling), noted in `results/trellis_results.json`.

Compared with the first poke's shape-only model (Hunyuan3D 2.1, 37 s, no colour, licence
restricted), this is the stronger route: colour comes with it and the licence is reported as MIT.
It costs about six times the time on this machine.

Results: `results/trellis_results.json`, `results/gnome_trellis_view.json`.

### Dream to 3D, fourth poke: one dreamed picture to a Gaussian splat with TripoSplat

`comfy/triposplat_round_trip.py`. The same dreamed picture as the TRELLIS.2 poke, through ComfyUI's core
TripoSplat nodes, 262 144 Gaussians, renders made by ComfyUI's own splat renderer. Three model files
(3 GB together) were downloaded for this with the maintainer's go-ahead.

**As an object** (background removed first), 17.9 s including loading the models:

![The dream, the cut-out the model saw, then the splat from eight sides](results/gnome_triposplat_object_sheet.jpg)

**As a whole scene** (nothing removed), 15.4 s:

![The dream, what the model saw, then the splat from eight sides](results/gnome_triposplat_scene_sheet.jpg)

- ✅ **A whole gnome in 18 seconds**, with a back, mushrooms and moss, from one picture. Thirteen
  times faster than the TRELLIS.2 run, and softer in a way that suits moss.
- 🟡 Its colours drift on the sides the picture did not show: the hat turns blue and purple from
  behind, the boulder's moss goes pale. The front matches the dream well.
- ✅ **The whole picture becomes a stage set**: the forest as a flat painted backdrop standing
  behind, the ground as a floor with the leaves on it, and the gnome as a real 3D figure on its
  boulder in front. Nobody asked for that split; the model made it.
- 🔴 That stage set is a pop-up book, not a forest: from the side the backdrop is a thin wall, and
  behind it there is nothing. Fine for a camera that stays in front, not for walking round.
- Not done: bringing the .ply files into Blender (they are standard splat files, 17.8 MB each, and
  Bforartists 5.3.1 imported a small one in an earlier probe), placing them at the blockout's
  position and scale, any other number of Gaussians.

Results: `results/triposplat_object_results.json`, `results/triposplat_scene_results.json`.

**Three ways back to 3D, same picture, same machine, one run each**

| Way | Time | What you get | Weak spot |
|---|---|---|---|
| Projection onto the blockout (six dream cameras) | 26 s of dreaming | The artist's own meshes with the dream on them, and a backdrop | Holes, ghosting, shapes do not change |
| TRELLIS.2 | 229 s | A new dense mesh with colour per vertex | Slow as run, textured path stalled, heavy |
| TripoSplat | 18 s | A splat of the subject, or a stage set of the whole picture | Colour drifts on unseen sides; not a surface |

### What was dreamed on, and what was dreamed new: a first map

`comfy/dreamed_map_round_trip.py`. One blockout capture and the dream made from it (camera 0 of the
second iteration). 2.8 s in ComfyUI the first time, then numpy.

How each pixel is decided:

- **Where the artist's objects are**: from the blockout's key colours. (An add-on would use the
  object-ID picture; reading colours back from a lit capture needed its limits tuned once, see below.)
- **Where the dream's subject is**: a background remover (BiRefNet) run on the dream.
- **Whether the surface changed inside an object**: a geometry estimator (MoGe) run on **both**
  pictures, and the angle between its two normal maps. Same estimator, same camera, so no scale to fit.

![Blockout, dream, the map, and the estimated normals of blockout and dream](results/dreamed_map_sheet.jpg)

![The map](results/dreamed_map.jpg)

*Blue: dreamed on (the dream's subject over one of the artist's objects). Yellow: dreamed on, but
the surface direction changed by more than 38°. Orange: new (the dream's subject where the artist
had no object). Boxes are the separate new patches. Grey: surroundings.*

| Kind | Share of the picture |
|---|---|
| Dreamed on | 10.5 % |
| Dreamed on, surface changed | 2.1 % |
| New | 9.3 % |
| Lost (an object the dream dropped) | 0.03 % |

- ✅ **The map says what the eye says.** Blue covers hat, face, nose, beard, coat, boots and the top
  of the boulder. Orange is the boulder growing far below and around the blockout's flat stone, the
  moss widening the hat, the gnome's back and ear, the sleeve on the left, and the mushrooms.
  Yellow picks out the arm laid across the body and the rim of the boulder: real relief the blockout
  did not have.
- ✅ Per object it gives a usable number: a quarter of the stone and of the body changed surface
  (25 % and 24 %), the hat and boots about 5 %, the beard none. That is the "does it need more than
  a texture" answer, per object, from two pictures.
- ✅ A by-product: **the estimator's normal map of the dream** is clean relief (beard strands, arms,
  rock facets). It could go straight onto the blockout as a bump or normal map, with no new mesh.
- 🔴 **The new area is one patch, not a list of things.** Boulder, back, hat moss and mushrooms all
  touch, so they come out as a single 87 000-pixel patch that "touches Stone". To queue the
  mushrooms separately a segmenter has to split it (SAM 3 nodes are in this ComfyUI; not run).
- 🔴 **"New" only means "part of what the background remover calls the subject".** The trees and
  the leaves on the ground are dreamed too, and land in "surroundings". That is the right bucket for
  them, but it is the remover's choice, not ours.
- 🟡 The first run marked the face and nose as new: the lit orange and pink were too pale for the
  colour limits. Loosening them fixed it. With real object IDs this cannot happen.
- One picture, one threshold, nothing validated against a second scene.

Results: `results/dreamed_map_results.json`.

**Where this leaves the speed question.** Fast and good are in two different places today: klein
through ComfyUI looks right at about 3 per second, StreamDiffusion with SD-Turbo runs at 19 to 24
per second (model only) and looks rough. Still worth trying: StreamDiffusion with TensorRT, an SDXL-class model in the fork, and klein
outside ComfyUI's job queue.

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
| `comfy/round_trip_real.py` | plain Python, needs a running ComfyUI | Round trips: SDXL Turbo and Lightning recipes with and without depth, FLUX.2 klein with the capture as reference; timed |
| `comfy/workflows/img2img_depth_sdxl.json` | – | Early draft, never run. The workflows that did run are built in the Python scripts |
| `live_viewport_spike.py` | Bforartists, in a window, with a worker | Live loop: capture, worker, picture in the viewport while the view orbits; timings and screenshots |
| `stability_poke.py` | Bforartists, in a window, with a worker | Unsteadiness score over an orbit, with and without feeding the last result back; can send depth |
| `object_prompt_poke.py` | Bforartists, in a window | Makes the inputs for the object tests: colour and object-ID pictures over an object move and a camera move; with `motion` also depth and matrices for 24 frames |
| `paused_viewport_spike.py` | Bforartists, in a window, with ComfyUI | Stills path in the viewport: capture, prompt from objects and style, ComfyUI, drawn by the engine; window screenshots |
| `still_render_spike.py` | Bforartists, in a window, with ComfyUI | Render still at render size through the camera, to disk and the Image Editor |
| `comfy/object_prompt_round_trip.py`, `comfy/object_mask_round_trip.py`, `comfy/permanence_round_trip.py` | plain Python, with ComfyUI | Dream the object frames: by colour, by name or ID picture, and the permanence test |
| `comfy/motion_round_trip.py` | plain Python with numpy and Pillow, with ComfyUI | The sequence test: six ways to hold the look over 24 frames, scores, strips and clips |
| `gnome_poke.py` | Bforartists, in a window, with ComfyUI | Blockout, dream, projection back, moss as surface-bound Gaussian splats, captures from four places |
| `comfy/trellis_round_trip.py` | plain Python, with ComfyUI | Runs ComfyUI's own TRELLIS.2 template on a picture: reads it from the install, converts it for the HTTP API, saves the model |
| `comfy/triposplat_round_trip.py` | plain Python, with ComfyUI | A picture to a Gaussian splat with ComfyUI's core TripoSplat nodes, as an object or as a whole scene; saves the .ply and renders |
| `comfy/dreamed_map_round_trip.py` | plain Python with numpy and Pillow, with ComfyUI | Marks each pixel of a dream as dreamed on, surface changed, new, lost or surroundings, from the blockout capture and the dream |
| `gnome_multicam_poke.py` | Bforartists, in a window, with ComfyUI | Six dream cameras, each dreamed with the paint so far; all blended on the surfaces with a visibility test; backdrop dome; moss splats; captures from 12 new places |
| `comfy/image_to_mesh_round_trip.py`, `gnome_mesh_view.py` | plain Python with ComfyUI; Bforartists in a window | A dreamed element to a mesh, and captures of that mesh |
| `comfy/upres_round_trip.py` | same | Enlarges one dreamed frame three ways and scores how much the picture changed |
| `research_dream_to_3d.md` | – | Reading notes for the steps after this one: dream to textures, meshes, splats, lights, and video between key frames |
| `comfy/make_object_sheets.py`, `comfy/make_mask_sheet.py` | plain Python with Pillow | Contact sheets and clips from those results |
| `streamdiffusion/stream_worker.py` | upstream StreamDiffusion environment | Socket worker, SD-Turbo |
| `streamdiffusion/stream_worker_dd.py` | Daydream fork environment | Socket worker with depth and edge ControlNets |
| `streamdiffusion/stream_spike.py`, `make_clip.py`, `make_compare_clip.py` | their environments | Stand-alone speed test and clip makers |
| `results/` | – | Result JSON files and the pictures used in this file |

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
- Not looked at: render passes proper (normals, motion vectors). Object IDs are captured in the
  object poke with a second draw in flat Solid shading coloured per object.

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

1. **True regional prompts** from the object-ID pictures, and a way to carry a look across a
   move without overriding the layout.
2. **The engine wiring for stills**: Blender's `render()` callback, render result and passes,
   progress, off the main thread.
3. **Live steadiness**: surface-anchored noise, cached attention and TensorRT, a better fast
   model than SD-Turbo.
4. **Where the capturing view lives**: tiny area, extra window, or flipping, tried with a person
   at the mouse (orbiting, Edit Mode, playback, wireframe overlay).
5. **Colour**: view transforms other than Standard; the depth-buffer puzzle.
6. **Licences** of every model and tool named here that is marked unread, before any default is
   chosen. Not read so far: SD-Turbo, the two SD 2.1 ControlNets (their card says "other"),
   TAESD, SDXL Lightning, the SDXL depth ControlNet, FLUX.2 klein 4B and its text encoder and VAE
   (klein is reported as Apache-2.0 by its maker).
7. Websocket return path for ComfyUI; reproduce or rule out the quit crash on a release build.

## A queue of things, and a splat for each one

🧩 **Overview.** The dream is split into named things by a segmenter (SAM 3.1, asked with plain words), the
things are listed as a numbered queue on the picture, and each queued thing is cut out and turned into its own
Gaussian splat (TripoSplat). This is the first poke of the "point at what you want made real" idea. It works for
things that are whole in the picture and fails in a clear way for things that are partly hidden.

**What happened, and why it matters.**

| Thing | Found by the word | Splat | Verdict |
|---|---|---|---|
| gnome | ✅ one clean mask | 15.6 s | ✅ reads from all eight sides, back is invented but plausible |
| mushroom (50 px wide in the dream) | ✅ one of about six | 14.3 s | ✅ a whole mushroom from a tiny crop; soft, as expected |
| rock | ⚠️ only the bare stone, the moss was left out | 13.9 s | ❌ became a hollow ring |
| mossy boulder | ✅ stone and moss together | 14.9 s | ⚠️ whole, but the place where the gnome sits is a dark hole |
| tree (cut by the picture edge) | ✅ the left one only | 14.6 s | ❌ a flat slab, the missing half is not invented |

- The word decides the mask: "rock" and "mossy boulder" gave two different things. A queue needs either good
  words or a click on the picture.
- Finding everything takes about 4 s for four to six words, model load included. Each splat takes about 15 s.
- What is hidden stays missing. The boulder has a gnome-shaped notch, and the splat keeps it as black blobs.
  The step that is missing is a clean plate: dream the thing again without what stands in front of it, then splat.
- Only one tree, one mushroom, one leaf and one grass tuft were found at threshold 0.5. Repeated small things
  need a lower threshold or a count.

**Details.** `comfy/segment_and_splat_round_trip.py`; dream 1024×1024 from the six-camera poke (view 0);
SAM3_Detect threshold 0.5, 2 refine passes; cut-out on a transparent square with 25 % margin; TripoSplat 131,072
Gaussians, 20 steps, 8.9 MB per .ply; `--fill-holes` closes enclosed gaps (none were enclosed here, 0 % filled).
One run each, on a busy RTX 4090. The tints in the queue pictures are the overlay, not the dream's colours.
Files: `results/seg_queue_1.jpg`, `results/seg_queue_2.jpg`, `results/seg_splats_sheet_1.jpg`,
`results/seg_splats_sheet_2.jpg`, `results/segment_and_splat_results_1.json`, `results/segment_and_splat_results_2.json`.
The SAM 3.1 licence is unread.

## View to dream, then dream to 3D, in the interface

🎬 **Overview.** One pass through the whole idea, shown in the Bforartists window: a grey-box gnome, the dream
made from it, and then the dream brought back as three native Gaussian-splat objects (gnome, boulder, mushroom)
standing where the blockout stood. The splats are ordinary objects: they can be selected, moved and orbited. It is
a proof that the pieces connect, not a finished result.

**What it took, and why.**

1. **Clean plate.** The boulder under the gnome had a hole where he sat. klein drew the dream again without the
   gnome (5.7 s), the boulder was found again on that picture and splatted whole (15 s). This worked on the first try.
2. **Import.** The application's own PLY import brings each file in as a point cloud of type Gaussian splat
   (131,072 points, about 20 ms each). No add-on is needed to show them.
3. **Registration to the dream camera.** A splat arrives with no place, size or facing. Place and size come from
   where its cut-out sits in the dream and from the depth of the blockout it replaces (for the mushroom, which
   replaces nothing, from a ray onto the scene). The facing is searched: turn about the up axis in 5° steps, keep
   the turn whose picture through the dream camera matches the cut-out best.
4. **Swap.** The replaced blockout parts are hidden.

| Splat | Outline overlap with its cut-out | Colour difference | Turn found |
|---|---|---|---|
| gnome | 0.81 | 0.19 | 220° |
| boulder | 0.64 | 0.15 | 235° |
| mushroom | 0.78 | 0.22 | 275° |

**What is wrong in the pictures.**

- The scores are flat near the best turn (gnome 0.620 against 0.615 for the runner-up), so the facing is roughly
  right, not exact. The boulder, being round, is the least certain.
- The boulder is too tall and a little cone-shaped: its size was fitted to an outline whose top the generator
  rounded off differently.
- Two black blobs sit on the boulder. They are the mushrooms that the segmenter left out of the boulder's mask.
- The mushroom splat is placed but barely visible at this size.
- The gnome sinks slightly into the boulder; nothing makes the splats rest on each other.
- The splats are lit by nothing: they show the dream's painted light from every side, and cast no shadows.
- The first two tries failed in useful ways: scoring by outline alone gave a gnome in profile and a boulder upside
  down, and the 24 axis-to-axis turns did not contain the right facing. The files are Y-down, and the generator
  does not put the input view on an axis.

**Details.** `comfy/clean_plate_round_trip.py`, `comfy/segment_and_splat_round_trip.py`,
`gnome_dream_to_splats_poke.py` (reuses the blockout of `gnome_multicam_poke.py`). Window 1280×800, EEVEE material
preview; the dream in the second screenshot is shown as the camera's background picture, not by the render engine.
One run each. Files: `results/dream_to_splats_interface_sheet.jpg` (blockout, dream, splats through the dream
camera, then turned 75°, from behind and from above), the four single screenshots `results/dream_to_splats_ui_*.jpg`,
`results/clean_plate.jpg`, `results/clean_plate_boulder_splat_sheet.jpg`, `results/dream_to_splats_results.json`,
`results/clean_plate_results.json`.

## Second round in the interface: a forest set, lit points, things at rest, and the hybrid

🌲 **Overview.** The same loop, with the four things the maintainer asked for after the first pass: the forest as
a set around the props, splats that take light instead of glowing, props that rest on what is under them, cut-outs
without holes, and the hybrid (a generated mesh for the gnome with moss as splats on it). Three of them work as a
first version; cast shadows could not be shown.

| Asked for | What was done | Verdict |
|---|---|---|
| The forest as a set | klein removed gnome and boulder (6.0 s); the empty clearing became one scene splat (16.7 s, 262,144 points); fitted to the whole frame | ⚠️ reads well through the dream camera; from the side it is a curved stage flat about 6 m wide, not a world |
| No holes or black spots | boulder and mushroom masks cut out together from the clean plate, enclosed gaps filled | ✅ boulder is whole, mushrooms on it; ⚠️ still only one of several mushrooms is found by the word |
| Props placed properly | each thing is lowered or lifted onto the floor or onto the thing under it | ⚠️ gnome and mushroom now sit on the boulder; position along the view is still a guess from the blockout |
| Diffuse instead of emission | a copy of each splat as plain points with a diffuse material that reads the splat's colour, under a sun | ⚠️ they take light and shade themselves; **no cast shadow is visible on the floor**, also not from the mesh, so the sun or shadow setup of this viewport is the suspect, not the points; on a large soft thing (the forest) the points look like pebbles |
| Hybrid | TRELLIS.2 mesh from the gnome's cut-out alone (228 s, 355k vertices, vertex colours), registered like a splat, 32,043 moss splats scattered where the mesh's own colour is green | ✅ a solid, lit gnome with soft moss on top; ⚠️ moss is too bushy, and the mesh sits larger and turned differently from the splat gnome (outline overlap 0.69 against 0.81) |

**Notes that matter for later.**

- A first try at the hybrid used the earlier TRELLIS mesh, which was made from the whole dream: it contains its
  own boulder, so "the gnome" arrived as a small gnome-on-a-rock. A mesh has to be generated from the cut-out of
  the one thing, on a plain background.
- Points that the splat drew as nearly transparent become solid dark balls as lit points. Dropping those below half
  opacity removed most; some dark cubes remain around the boulder's rim.
- Lit points are a stand-in. What is wanted is the splat itself shaded as a diffuse surface, which is a renderer
  matter, not something a script can add.
- The mushroom is there (see the close-up) but is 5 % of the gnome's size in the picture.
- Registration numbers: gnome 0.81 / 220°, boulder 0.67 / 285°, mushroom 0.78 / 275°, forest 0.36 / 280° (overlap is
  not meaningful for a whole frame), mesh 0.69 / 310°.

**Details.** Same scripts as the first round; the manifest gained `whole_picture`, `picture`, `rest_on`,
`"kind": "mesh"` and `moss`, and `--splat "a+b"` cuts two queued things out together. One run each. Files:
`results/dream_to_scene_interface_sheet.jpg` (nine window shots: blockout, dream, splats in the set, from above,
lit points, lit points in the set, hybrid, hybrid turned without the set, mushroom close-up), five single shots
`results/dream_to_scene_ui_*.jpg`, `results/forest_plate.jpg`, `results/boulder_with_mushrooms_splat_sheet.jpg`,
`results/dream_to_scene_results.json`, `results/trellis_gnome_only_results.json`, `results/forest_*_results.json`,
`results/boulder_with_mushrooms_results.json`.

### Correction: cast shadows do work, in rendered mode

💡 The maintainer pointed out that the lit shots above were taken in material preview. In **rendered** viewport mode
the same lit points cast a shadow on the floor and shade themselves; so does the mesh gnome. Two things it showed:

- The first rendered try was black: the sky dome of the blockout is a closed shell and kept the sun out. Hidden
  for the sunlit shots.
- Next to lit things, the real splats (the moss on the hybrid, the forest set) keep glowing at full strength. They
  are emission: they neither take the sun nor the shadow. This is the visible reason why splats need a diffuse path.

Files: `results/dream_to_scene_rendered_mode_shadows.jpg` (lit points; mesh gnome; hybrid in the set; hybrid turned),
`results/dream_to_scene_ui_4_lit_points_rendered_mode.jpg`. The table above is left as first written.

### Who casts the shadow: a check, and the tandem of splat and mesh

🔦 **Overview.** In rendered mode a native splat casts a shadow by itself. It still takes no light. So half of what
the mesh was wanted for is already there, and a mesh partner adds nothing visible to the shadow.

| Shot (sun on, rendered mode) | Shadow on the floor |
|---|---|
| only the gnome splat | ✅ a gnome-shaped shadow |
| only the mesh gnome, hidden from the camera | ✅ the same kind of shadow, nothing seen |
| nothing | none |

- **Tandem** (splat seen, TRELLIS mesh of the same cut-out matched to it in place and height, unseen): looks the
  same as the splat alone, because the splat already casts. With both seen, the mesh pokes through the splat in
  patches: two generators do not agree on the surface (size factor 0.957 after matching, and a different turn).
- **The sky dome** now stays in the picture with its shadow casting turned off in the object's visibility settings
  (the maintainer's fix), instead of being hidden.
- **Still open:** a splat is not lit. In the same sun, the lit boulder has a bright and a dark side and the gnome
  splat does not.

Files: `results/splat_shadow_check.jpg` (only the splat; only the unseen mesh; nothing; the tandem on the boulder),
`results/splat_and_mesh_tandem.jpg` (splat alone; tandem; tandem turned; both seen). One run.

## A generated splat stuck to the blockout, and posed

🧷 **Overview.** The gnome splat made from the dream was bound to the grey-box gnome it replaced, and then the
grey box was posed: hat tilted, head turned. The splat follows, live, and its shadow follows too. This is the
"edit splats through a mesh" route with the mesh the artist already has. It tears where two parts meet.

- **How.** Every one of the 131,072 points is given to the blockout part nearest to it (hat 60,283, body 33,978,
  boots 15,715, beard 10,317, head 8,858, nose 1,921). A Geometry Nodes modifier on the splat reads each part's
  transform and moves and turns that part's points with it (rigid per part; each Gaussian's own orientation turns
  too). Nothing is baked: move the blockout and the splat follows.
- **What works.** Hat tilt of 28° and a head turn of 45° both read correctly from the dream camera and from the
  side; in rendered mode the shadow shows the new pose.
- **What does not.** Half the points sit more than 14 cm from any blockout surface (the furthest 55 cm): the dream
  drew a rounder, bigger gnome than the grey box. So "nearest part" is rough: part of the face went to the hat,
  and white gaps open around the eye and cheek when the head turns. There is no blending between parts.
- **Next for this route.** Blend between the two nearest parts near a seam; bind by the dream's own segmentation
  (hat, face, beard as the segmenter sees them) instead of by distance; a real cage or armature.

Files: `results/splat_bound_to_blockout.jpg` (at rest; hat tilted; head turned; with the blockout shown as a wire
cage; from the side; in the sun), `results/splat_bound_ui_head_turned.jpg`, `results/splat_bound_to_blockout_results.json`.
One run.

## A sun guessed from the dream: did not work as one lamp

☀️ **Overview.** First try at "lamps from a dream": fit one sun from the dream's normal map and its brightness, put
it in the scene and light the props with it. The fit is weak and the result looks wrong. The useful finding is why.

- **How.** Over the subject's pixels: brightness (divided by the usual brightness of that colour) = ambient +
  normal · light. A straight-line fit; no model run, the normal map was already there.
- **Result.** Light "from above, slightly from the right, from behind"; 53° above the horizon. It explains **6 %**
  of the brightness changes. Lit with that sun, the props are dark in front, which the dream is not.
- **Why.** This dream is painted with soft light from everywhere and dark drawn outlines. Almost all brightness
  change is paint (outlines, cracks, moss), not light direction. One hard sun is the wrong shape of answer for a
  picture like this; a sky (soft light from above) plus a weak key would be nearer.
- **Next for this route.** Fit a sky colour and a soft key instead of one sun; take the light from the blockout's
  own lamps when the artist has set any, since those shaped the dream; try a dream with clear directional light
  before judging the method; delight first, so paint and light are separated before fitting.

Files: `comfy/sun_from_dream.py`, `results/sun_from_dream_check.jpg` (the dream; the props under the fitted sun;
below: dream, normals, fitted shading, what the fit leaves over), `results/sun_from_dream_results.json`. One run.

### Soft falloff between the blockout parts (the maintainer's idea)

🎚️ **Overview.** The tears are gone. Instead of each point going with one blockout part, a point near a seam now
follows several parts, each by a weight that fades with distance, like weight painting on vertex groups. The head
turn and hat tilt now bend the splat instead of cutting it.

| Binding | Points that follow more than one part | Head turned 45° |
|---|---|---|
| rigid | 0 | ❌ white gaps around eye and cheek, face split |
| falloff 8 cm | 55 % | ✅ no gaps; face turns as one; some smear at the ear and under the hat brim |
| falloff 20 cm | 85 % | ✅ smoothest; but the pose is damped: the hat tilts less than the blockout's hat does |

- **How.** Weight of a part = e^(−(its distance − the nearest part's distance) / falloff), small weights dropped,
  the rest normalised. The position is the weighted sum of where each part would carry the point. Each Gaussian's
  own orientation still turns with its nearest part only.
- **The trade.** Wider falloff hides seams and washes out the pose; narrower keeps the pose and shows seams. This
  is the same trade as painting weights by hand, and it wants the same tool: weights the artist can see and paint.
- **Not done.** Weights are from distance to overlapping grey boxes, not painted and not from an armature;
  orientations are not blended; stretching smears the paint because nothing fills in.

Files: `results/splat_bound_soft_falloff.jpg` (rows: rigid, 8 cm, 20 cm; columns: hat tilted, head turned, head
turned from the side), `results/splat_bound_soft_08_ui_head_turned.jpg`, `results/splat_bound_soft_*_results.json`. One run each.

## Does it hold in other styles? Four styles, as far as the splat

🎨 **Overview.** The same grey-box gnome was dreamed as a photograph, a clay model, a watercolour and a low-poly
game model, and each dream went through the queue and the splat step. All four were split into the same things and
all four gave a gnome splat. The look of the front survives; the unseen back is where styles differ.

| Style | Dream | Queue (gnome, boulder, tree, mushroom) | Gnome splat |
|---|---|---|---|
| photograph | ✅ | ✅ all four found | ✅ the most convincing of the four, back included |
| clay | ✅ | ✅ | ⚠️ good front; the back of hat and body goes nearly black |
| watercolour | ✅ | ✅ | ⚠️ solid and readable, but it becomes a painted figurine: the paper and loose washes are gone |
| low-poly | ✅ | ✅ | ⚠️ the facets become paint on a smooth shape; dark patches on the back of the hat |

- Dreams took about 1 to 6 s each, splats 14 s each, same settings as the cartoon one.
- **Only tested as far as the splat.** Placing in the scene, binding to the blockout, lit points and the forest set
  were not rerun per style.
- A style that lives in the picture plane (paper, brush, flat facets) does not carry into a splat by itself: the
  generator makes a 3D object that looks painted, not a painting in 3D.

Files: `comfy/style_round_trip.py`, `results/styles_dream_queue_splat_sheet.jpg` (per row: dream, queue, cut-out,
eight views of the splat), `results/styles_results.json`. One run each.

## The background as a set around the props: six dream backgrounds at their depth

🌲 **Overview.** The surroundings are now a real ring of forest around the gnome instead of one flat: trees stand
at different distances on every side and slide past each other when the camera moves. It is built only from pixels
the six dream cameras already painted, each put where a depth estimate says it is. It is full of holes: most of the
ground and everything between the trees is missing. A first version of the right idea, not a set to shoot in yet.

- **How.** Per dream: a depth estimate (MoGe), the gnome and boulder masked out, every remaining pixel placed along
  its camera ray at its depth, coloured from the dream, written as Gaussians straight into scene coordinates
  (496,105 points, reaching 43 m from the centre). No generator, about 1 s per view.
- **Tying depth to the scene.** The depth picture is only relative. The blockout's floor is z = 0 and the dream
  keeps the ground there, so ground pixels give the scale. The fit is good on five views (r² 0.97 to 0.99, floor
  lands within 2 to 5 cm) and weaker on the view from behind (r² 0.81, 18 cm; few ground pixels).
- **What works.** From any angle there is forest behind the gnome, with parallax. The props' splats sit in it at
  the right scale without any fitting. It imports natively like the others.
- **What does not.**
  - Holes. Each view only supplies the slice behind the centre, a depth estimate has nothing behind a tree, and
    jumps in depth were cut. Dark gaps show through everywhere, and the forest floor is mostly absent away from the centre.
  - Trees are flat cut-outs standing in space: right from their own camera, slivers from the side.
  - Even from the dream camera the picture is not the dream's background, because the slice kept from view 0 is
    narrower than its frame. That was a choice to stop six views piling up, and it costs the "what you saw" promise.
  - View 0's depth picture fitted better as plain depth, the other five as one-over-depth. They should agree; unexplained.
  - It takes no light, like every splat so far.
- **Next for this route.** Keep the whole frame of the dream camera and let other views only fill what it cannot
  see; a ground disc from the dreams' ground colour under everything; dream cameras that look outward from the
  centre, or one panorama dream with the estimator's panorama mode (present in ComfyUI, untried); fill behind
  trees by dreaming a clean plate per view.

Files: `comfy/set_from_views_round_trip.py`, `results/forest_set_from_six_views.jpg` (dream camera; between two
cameras; turned 90°; from behind; low and close; from above; the set alone from above; in the sun),
`results/forest_set_ui_between_cameras.jpg`, `results/set_from_views_results.json`. One run.

### The set, second build: whole dream frame, clean plates, a layer behind the trees, a ground disc

🌲 **Overview.** Through the dream camera the set is now a whole forest again: framing trees, mist, and the painted
path with its leaves, with no hole where the gnome stood. From above it is a clearing with trees around it rather
than scattered slivers. Away from the dream camera it still breaks: mist is built as if it were a solid wall, and
from some sides it stands between the camera and the gnome. The panorama try failed.

| Tried | Result |
|---|---|
| Dream camera keeps its whole frame, others only fill what it cannot see | ✅ the dream camera's view is filled; ⚠️ "behind its surfaces" also lets in mist walls from other views |
| A clean plate per view (klein removes gnome and boulder, about 4 s each) | ✅ no gnome-shaped holes; ⚠️ the plates of the six views do not agree with each other on what stands where |
| Shapes read from the dream, colours from the plate | ✅ needed: on the empty plate of view 0 the estimator took the ground for a wall and found no floor at all |
| A second layer behind the trees (klein removes the nearest trunks) | ⚠️ kept for 3 of 6 views (110,902 points, nearly all from the view behind); 3 left out because they could not be tied to the floor |
| Ground disc in the dreams' ground colour | ✅ no dark gaps under the set; first placed 6 cm under the floor it drowned the painted ground, at 45 cm it does not |
| One panorama dream with the estimator's panorama mode | ❌ klein drew a wide forest picture, not a true all-round panorama (no sky overhead, no ground underfoot); the floor fit explains 6 % and the set came out as a small lump at the centre. The panorama mode itself ran (61 s) |

- **Numbers.** 933,112 points; about 8.5 s of plates and 2.5 s of depth per view; floor lands within 2 to 5 cm on the
  views that have a floor fit. One view (from behind) had no usable floor in its first layer and was left out there.
- **The main fault now is mist.** A depth estimator gives fog a surface. From the camera that painted it that is
  harmless; from another camera it is a pale wall. Sky is handled (pushed to a far shell); mist is not.
- **Still true.** Trees are flat cut-outs; long streaks where the ground was seen at a grazing angle; no light on it.
- **Next for this route.** Treat pale low-contrast areas as far, like sky; make the six plates agree by dreaming
  each one with its neighbour as a reference; for an all-round picture use a model or recipe made for panoramas, or
  dream cameras that look outward from the centre.

Files: `comfy/set_v2_round_trip.py`, `comfy/panorama_set_round_trip.py`, `results/forest_set_second_build.jpg`
(dream camera; between cameras; turned 90°; from behind; low and close; from above; the set alone from above; the set
alone through the dream camera), `results/forest_set_second_build_ui_dream_camera.jpg`,
`results/forest_set_plates_and_behind.jpg` (top: the six clean plates; bottom: the same without their nearest
trunks), `results/forest_panorama_and_depth.jpg`, `results/set_v2_results.json`, `results/panorama_set_results.json`.
One run each; the set was built three times (the first two had the faults named above).

## The far band: a real 360 dream, as a world dome and as a set with depth

🌐 **Overview.** A model pairing made for all-round pictures gave a true 360 forest in 23 seconds, and both uses of it
work as a first version. As a **world dome** it puts forest behind the props from every angle, with no holes, and
lights them. Given a depth estimate it becomes a **set with real depth**: trunks standing around the stage, a
leaf-covered ground on the scene's floor, parallax when the camera moves. Neither is tied to the gnome scene: no
ring of cameras, no plates. It is text only for now, so it is a forest like the dream's, not the dream's forest.

| Piece | Result |
|---|---|
| 360 picture (Qwen-Image, 360 LoRA, 8-step LoRA; 2048×1024) | ✅ a real all-round picture: sky overhead, ground underfoot, edges that join; 22.6 s with model load |
| As the world's dome shader | ✅ forest behind the props from every side and from below; no holes, no mist walls. ⚠️ No depth: its ground is not the scene's ground, and its trees look giant or tiny depending on where the camera stands |
| The dome as light | ✅ in rendered mode the lit props take the dome's soft blue-green light. ⚠️ Soft only, no direction, and dark from behind; the splats still take none |
| Depth for the 360 (the estimator's panorama mode, 63 s) | ✅ tied to the floor far better than any single view today: fit r² 0.98, floor lands within 4 cm (viewpoint taken as 1.6 m up) |
| As a set with depth (483,308 points) | ✅ trunks in the round near the centre, ground with leaves at floor level, parallax. ⚠️ A trunk stands in the stage area, right beside the gnome and in front of some cameras; walking 4 m off centre the view is blocked; behind every trunk is a hole; the canopy is a lid seen from above |

**What it says about a general system.**

- One all-round picture plus its depth is the simplest thing that gave a world with a floor in the right place. It
  needed nothing from the scene but an eye height.
- The picture knows nothing of the stage. A safe zone has to be asked for (an empty clearing of a given radius in
  the prompt, or by removing what the depth puts inside it) so that trees do not grow through the props.
- The two uses want to be one thing: near and middle from the depth set, everything beyond a distance left to the
  dome. Here they were shown separately.
- Not from the dream yet. Next is to give the 360 the dream as a reference (ComfyUI's skybox template does this
  with an edit model; a larger download), or to describe the dream in words automatically.

Files: `comfy/dome_round_trip.py`, `comfy/panorama_set_round_trip.py --panorama`, `results/dome_360_forest.jpg`,
`results/dome_world_shader_sheet.jpg` (dream camera; turned 90°; from behind; low looking up; lit points lit by the
dome; the same turned 120°), `results/dome_depth_set_sheet.jpg` (dream camera; turned 90°; low and close; walked 4 m off
centre; from above; the set alone from above), two full-window shots `results/dome_ui_*.jpg`,
`results/dome_results.json`, `results/dome_depth_set_results.json`. One run each. Two LoRA files were downloaded to
the Z models folder (0.38 GB, MIT; 0.85 GB, Apache-2.0, as their pages state); the base model was already there and
its licence is unread.

### The 360 with the dream as ground truth in the source view

🎯 **Overview.** The dream camera's clean plate was laid into an empty 360 exactly where that camera looks, the 360
model painted everything around it, and the plate was laid back on top. Through the dream camera the dome now **is**
the plate, and with the props in front it is the dream again. But the model did not grow the world out of the
plate: it painted its own forest around it, so the plate sits in the 360 like a window, and the dream's forest
stops at the edge of the frame.

| Check | Result |
|---|---|
| Source view = the dreamed plate | ✅ same trees, same path, same mist through the dream camera (`dome_from_dream_ground_truth_check.jpg`: plate left, dome right). ⚠️ Softer: the plate is only 2.4 % of the 360, about 225 pixels across at this size |
| Dome plus props through the dream camera | ✅ reads as the dream: the gnome on his boulder in his own forest |
| The 360 continues the dream beyond the frame | ❌ no. Different trees, a red leaf floor, a different horizon. Turning the camera leaves the dream's forest at once |
| Depth set from this 360 (safe zone 3 m, cut at 25 m, dome beyond) | ⚠️ the safe zone and far cut work as rules (2,911 points cleared from the stage, 114,171 left to the dome), but the floor fit is weak here (r² 0.69, 22 cm off) and the set is rough away from the source view |

- **Why it did not continue.** The model saw a 2.4 % patch and a prompt; that is too little to anchor a world. It
  kept the patch (it moved it by 2 % before it was laid back) and ignored it everywhere else.
- **A first run showed the back of the dome**: an all-round picture's middle faces +X in this application, not −X.
  Fixed; the check above is from the second run.
- **What this says about the maintainer's steps.** Step 1 ("expand 360") cannot be one jump from a narrow frame.
  It wants the walk itself: widen the frustum in steps, each new view dreamed with the last as reference, until
  the views cover the sphere; then stitch. That is steps 3 to 5 used to make step 1.

Files: `comfy/dome_from_dream_round_trip.py`, `results/dome_from_dream_canvas_and_360.jpg` (the plate laid into the
empty 360; the finished 360), `results/dome_from_dream_ground_truth_check.jpg`, `results/dome_from_dream_ui_source_view.jpg`,
`results/dome_from_dream_sheet.jpg` (dome alone; dome and props; set, dome and props; turned 45°; turned 90°; stepped
3 m right; dome and props turned 90°; the set alone from above), `results/dome_from_dream_results.json`,
`results/dome_from_dream_depth_set_results.json`. One run (two for the dome's facing).

## Walking the frustum out: the dream's own forest, all the way round

🚶 **Overview.** This is the first build where the surroundings are the dream's own forest on every side. The dream
camera's plate was widened, then the camera turned in 40° steps, right and left in turn, and each new view was
dreamed only where earlier views showed nothing yet. Stitched into one all-round band and put on the world dome,
the gnome sits in his own forest from the front, the side and behind. Where the two ways round meet at the back
they do not agree, the forest repeats itself, and it is still a dome without depth.

| Step | Result |
|---|---|
| Widen the plate from 40° to 75° | ✅ a believable wider view of the same place. ⚠️ klein redrew the plate itself by 8.5 % while doing it; the plate is laid back afterwards, so the source view stays exact |
| Turn 40° at a time, eight more views | ✅ each continues its neighbour: same trees crossing the join, same ground, same mist. About 4 s a view, 36 s for all nine. klein changed what was already known by 2 to 4 %; grey left unpainted in at most 3 % of a new part |
| Why turning needs no depth | A camera that only turns sees the same world from the same point, so what a neighbour shows can be laid into the new view exactly. That is what makes the overlap a hard fact rather than a hint |
| Closing the ring (+160° meets −160°) | ❌ they were built without seeing each other and they differ by 0.23 where they overlap (neighbours built one from the other: 0.0004). The stitch has a hard seam behind the camera |
| One all-round picture | ⚠️ a band from 48° below to 27° above the horizon (41 % of the sphere); above and below are flat colours |
| On the world dome, with the props | ✅ through the dream camera it is the plate; turned 40°, 90°, 180° and 270° it is still the same forest in the same style |

**What is wrong in the pictures.**

- **It repeats.** Nearly every view got the same big tree with the same forked branch and the same grass tuft: one
  prompt, one seed, and each view copies what it sees. Around the ring that reads as a pattern.
- **The ground rolls.** Each view tilts its ground a little differently, so the stitched floor waves.
- **Soft ghosts at joins.** Where a laid-in part fades into a painted part there is sometimes a faint double edge.
- **No depth, no light.** It is a picture on a dome: no parallax when the camera moves, and splats take no light from it.

**Next for this route.** A last view that sees both ends, to close the ring; a ring looking up and one looking down
for the whole sphere; vary seed and wording per view against the repeats; then the depth estimate on the finished
360, as in the dome poke, with the safe zone and far cut.

Files: `comfy/walk_out_round_trip.py`, `results/walk_out_360.jpg`, `results/walk_out_steps.jpg` (plate in the wide
view; painted; the next view with its neighbour laid in; painted), `results/walk_out_views_strip.jpg` (the nine views,
left to right as you turn), `results/walk_out_closing_pair.jpg`, `results/walk_out_dome_sheet.jpg` (dome alone; with
props; turned 40°, 90°, 180°, 270°), `results/walk_out_ui_turned_40.jpg`, `results/walk_out_results.json`. One run.

## The blockout through a panoramic camera: scene awareness for a 360

🧭 **Overview.** The maintainer pointed out that the application has a panoramic camera. It works here: EEVEE
renders the grey-box scene all round from the dream camera's place in about 2 seconds, with the props and with the
stage empty. That is the layout of the whole surroundings, as the artist built it, in one picture. Handing that
picture to klein as a normal "3D to dream" job did **not** give a 360 dream: klein redrew it as an ordinary picture.

| Piece | Result |
|---|---|
| Panoramic (equirectangular) camera, EEVEE, 2048×1024 | ✅ 2.2 s with props, 1.3 s with the stage empty. The setting lives on the camera itself. Cycles was not offered in this windowless run and is untested |
| What the picture holds | The stage and props where they are (the gnome is 5 % of the width at 7.8 m), the floor, the sky dome. The "hill" is the edge of the finite floor, drawn as an all-round picture draws a flat plane |
| klein dreaming that picture (4 steps, same prompt plus "this is a panorama, keep it") | ❌ it made a nice ordinary forest picture: the gnome blown up to fill the middle, trees upright to the edges, no sky overhead or ground underfoot. Position and size were not kept. 9 s and 6 s |
| Those dreams on the dome | ❌ wrong by construction: through the dream camera one sees a magnified patch of mist, or a beard |

**What it is good for, then.** Not as the picture to dream from in one go, but as the truth to dream against:

- **A blockout capture for every view of the walk.** klein keeps layout well in ordinary views. Each turned view
  of the walk-out can get its own grey-box capture (cut from this one panorama, no extra render), so the walk knows
  where the stage, the props and the floor are instead of inventing a forest blind.
- **Exact depth.** The same camera can give the depth of everything the artist built, all round. That is the tie
  for an estimated depth that does not depend on a flat floor, and it is the safe zone, read rather than guessed.
- **A canvas for the 360 model.** The model that does draw true panoramas can be given this picture to paint over.

Files: `gnome_panorama_blockout.py`, `comfy/pano_dream_round_trip.py`, `results/pano_blockout_and_dream.jpg` (left:
the blockout all round, with props and with the stage empty; right: what klein made of each),
`results/pano_dream_dome_sheet.jpg`, `results/panorama_blockout_results.json`, `results/pano_dream_results.json`. One run.

### The walk, second round: layout under it, varied views, a closing view. Worse than the first

🚶 **Overview.** Three changes were tried on the walk at once, and the result is a step back. The first walk
(`walk_out_360.jpg`) is still the better one. With the grey-box layout laid under each view, klein stopped
continuing the picture and started painting around it: the dream camera's plate sits in the 360 as a framed
rectangle, every view shows as its own tile, and the style drifted paler. Two things did improve: the horizon is
level all the way round, and the forest no longer repeats.

| Change | Result |
|---|---|
| The scene's layout (flat grey floor, flat pale blue surroundings, from the panoramic camera) as the unpainted part of each view | ❌ klein read it as "a picture lying on a grey and blue card". It painted a paler, thinner forest around the laid-in part instead of growing out of it, and left up to 10 % of the flat colour unpainted. ✅ The floor meets the background at one level horizon in every view: the rolling ground of the first walk is gone |
| A different seed and one named feature per view (ferns, birches, a stump, a log…) | ✅ the repeats are gone; the features appear where asked |
| A last view looking back that sees both ends | ❌ it painted the disagreement as folding panels. The two ways round still differ by 0.21 where they meet |
| Depth for the finished 360, safe zone, far cut | ❌ not usable on this picture: floor fit r² 0.25, 0.69 m off. The flat bands above and below and the tiled look leave the estimator little to read |

**What to take from it.**

- The overlap has to be the only thing klein is given to continue from. Anything else in the unpainted part, even
  a helpful layout, reads as a second picture.
- The layout should come in beside the canvas, not inside it: as a second reference picture, or by only fixing
  where the horizon is.
- Closing a ring by asking one view to reconcile two finished ones does not work. Either the last view is dreamed
  before its neighbours are final, or the ring is blended, not repainted.
- One change at a time next round: variety alone on the first walk is the safe gain.

Files: `results/walk_out_2_360.jpg`, `results/walk_out_2_steps.jpg` (plate on the layout; painted; next view; painted;
the closing view's canvas; painted), `results/walk_out_2_sheet.jpg`, `results/walk_out_2_results.json`,
`results/walk_out_2_depth_set_results.json`. One run.

## Cubic outpainting: the dream grown into a whole sphere in seven dreams

🧊 **Overview.** The maintainer's suggestion, and the best surroundings so far. The dream camera's plate was grown
into six cube faces (front, right, left, back, up, down), each a 120° view painted with its finished neighbours
laid into its margin. The result is one forest in the dream's style over the **whole** sphere: crowns and sky
overhead, leaf-covered ground underfoot, and a back that joins, because the back face saw both sides while it was
painted. Seven dreams, about 31 seconds. On the world dome the gnome stands in it from every side, from below and
from above.

| Face | Already known when painted | klein changed the known part by | Notes |
|---|---|---|---|
| wide (plate 40° to 75°) | 22 % | 8.5 % | as in the first walk |
| front (to 120°) | 22 % | 15 % | ⚠️ a second widening: the framing trees are drawn a second and third time, one pair inside the other |
| right, left | 31 % | 3 to 4 % | ✅ continue the front; ferns and a fallen log where asked |
| back | 62 % | 3.5 % | ✅ joins both sides into one forest, with the stones asked for. The ring is closed |
| up | 89 % | 2.9 % | ✅ trunks lean in, crowns meet, pale sky between |
| down | 89 % | 17 % | ⚠️ ground with leaves, but it drew a squarish path patch in the middle and moved its edges most |

- **Why this works where the walk did not close.** The order gives every face its neighbours before it is painted;
  nothing has to be reconciled afterwards. And 120° faces with 15° margins mean far fewer joins than 40° steps.
- **What is wrong in the picture.** The middle of the front shows the widening as nested frames (trees inside
  trees, the ground in steps); soft straight ghosts where a laid-in part fades into a painted one; the new parts
  are a little paler than the plate; trees look alike in build if not in place.
- **As a dome.** ✅ Through the dream camera it is the plate. Turned 90°, 180°, 270°, looking up and looking down it
  holds. ✅ It lights the lit props softly. ⚠️ Still a picture at infinity: no depth, no parallax, and the real
  splats take no light from it.

**Order of building, as the maintainer put it:** the dome or sphere first, then the props near the safe zone.
This poke is the first half done that way.

**Next for this route.** Widen once, not twice (plate straight to the front face, or the widening done as a
zoom so nothing is drawn twice); the depth estimate on this full sphere (a full sphere should tie to the floor much
better than the band did), then safe zone and far cut; then props found per face.

Files: `comfy/cube_out_round_trip.py`, `results/cube_out_360.jpg`, `results/cube_out_faces.jpg` (the six faces as an
unfolded cube), `results/cube_out_steps.jpg` (right, back and up: what each was given, what it painted),
`results/cube_out_dome_sheet.jpg` (dome alone; with props; turned 90°, 180°, 270°; low looking up; high looking down;
lit props lit by the dome), `results/cube_out_ui_turned_90.jpg`, `results/cube_out_results.json`. One run.

### The cube, second round: widened once, then depth. One trade, one failure

🧊 **Overview.** Two of the three next steps were run; the third was not reached. Widening the plate once instead
of twice removed the trees-inside-trees, but now the plate sits in the front face as a small window with a visible
edge. The depth estimate on the finished sphere did not work on this picture, so there is no usable set with
parallax from it yet, and props per face were not attempted because they need that depth.

| Step | Result |
|---|---|
| Widen once (plate straight to a 90° front face) | ⚠️ no more nested frames, and the sphere as a whole reads cleaner. But klein redrew the plate's own area by 22 % (it wanted bigger, nearer trees), so when the plate is laid back it shows as a rectangle. The first round's nested frames and this round's window are the same weakness: the widening step |
| Right, left, back, up, down | ✅ as before: they continue each other, the back closes, the log and ferns appear. klein changed known parts by 2 to 8 % |
| Depth for the whole sphere (the estimator's panorama mode, 60 s) | ❌ the depth picture is two large soft bubbles with trees cut out of them, not a forest floor running to a horizon. Tied to the floor it fits badly (r² 0.20, 0.67 m off) |
| The set built from that depth | ❌ wrong: surfaces stand between the camera and the gnome in most views. Not usable |
| Props per face | not attempted |

- **Why the depth failed here and not on the first dome.** That dome was one picture drawn as a panorama, with an
  open floor. This one is six flat cartoon views stitched, with mist and with large trunks low in the picture; my
  floor fit also takes everything low in the picture for ground, trunks included. Both are likely at fault; which
  one more is not tested.
- **What stands.** As a **dome** this is still the best surroundings of the day: through the dream camera it is
  the plate, and it holds from every side.

**Next for this route.** Depth per face, not for the whole sphere: single ordinary views are where the estimator
tied to the floor within centimetres today, and the six faces are ordinary views. For the widening: let the laid-back
plate fade over a wide band, or dream the front face at the plate's own scale first.

Files: `results/cube_out_2_360.jpg`, `results/cube_out_2_depth.jpg`, `results/cube_out_2_sheet.jpg` (dome alone; dome
and props; then the failed set from five places and from above), `results/cube_out_2_results.json`,
`results/cube_out_2_depth_set_results.json`. One run.

### The plate's edge: fade, heal band, blend by instruction

🪟 **Overview.** The dream's plate showed as a small window in the sphere. Six ways to hide its edge were run. A fade
alone hides the edge but dissolves the trees and gives up most of the dream. Asking the image model to repaint the
whole front face as one picture, then laying the plate back with a narrow fade, removes the window: the dream's two
trees grow on into crowns and the sphere reads as one forest. Full write-up for the alpha, with the recipe, the rules
and the limits: [`alpha_notes_surroundings_from_a_dream.md`](alpha_notes_surroundings_from_a_dream.md).

| Way | Verdict |
|---|---|
| Fade 20 % | ⚠️ no edge, trees dissolve, 39 % of the dream kept exact |
| Repaint a band outside the plate (70 px, 140 px) | ❌ blurry band, outline still reads |
| Blend by instruction | ✅ nearly: a thin line at the top |
| **Blend by instruction + fade 10 %** | ✅ best: one picture, 66 % of the dream exact, 1.6 % different over the whole plate |
| Blend + band | ❌ the band blurs the new trunks |

The first round also had a mistake of mine: the band left a thin rim of the first painting inside the plate's
feather. Fixed before the second round (`heal2`). The edge number in the results files is not a fair measure (it counts
new trunks crossing the edge as edge); judged by eye. Whole sphere: about 30 s. One run each.

Files: `results/cube_plate_edge_six_ways.jpg`, `results/cube_plate_edge_blend_fade_360.jpg`.

### Blend across the face joins, then depth per face: two that did not work

🧵 **Overview.** Two follow-ups to the plate blend, both negative, both useful to know. Blending across the joins
between faces gained little and drifted the colours. Depth per face failed on the side faces: the estimator reads
pale misty cartoon views as flat walls. So the sphere from the round before (blend + fade at the plate, no join
blend) stays the best one, and depth needs a route without the estimator.

| Poke | Result |
|---|---|
| Blend by instruction across the joins (4 level corner views, 4 looking up; each fades out to its edge; ~35 s extra) | ⚠️ the model moved each view by 2 to 5 %. Joins were already close, so little visible gain. Cost: crowns drift from green to yellow, less contrast, a pale smear over the ground in one view, a faint new line in another |
| Depth per face (six 90° faces cut from the sphere, each tied to the floor on its own) | ❌ right, left, back: flat walls with noise. Down: a box. Up: no floor to tie to. Front (holds the dream): plausible, but my floor rule was too strict and found no ground |
| The set from that depth | ❌ only the degenerate down face went in. Not usable; the viewport shots of it show nothing and are not kept |

- **Why the blend helped at the plate and not here.** At the plate two pieces disagreed (tree size); told so, the model
  fixed it. At the face joins the pieces already agreed, because each face was painted seeing its neighbours. A repaint
  there has nothing to fix and still changes things.
- **Why depth fails.** The estimator worked on the dreams (clear ground, solid props) and on a sphere drawn as one clear
  panorama. Mist and flat shading leave it no cues. This is about the picture, not about spheres or faces.
- **A mistake of mine.** The floor rule wanted normals within 32° of straight up; the one plausible face had its
  ground leaning more than that, so even it was thrown out. Not rerun: the three side faces are flat either way.

**Next for depth: no estimator.** The floor is known exactly (z = 0, eye 3 m up). Ground pixels can be laid on it by
geometry alone, and each tree found by word (that worked on this style) can stand as an upright card where its foot
meets the floor. That is the matte-painting way, and it matches the idea of bands: floor and near trees as geometry,
the rest left on the dome.

Files: `results/cube_joins_blend_360.jpg`, `results/cube_joins_blend_before_after.jpg` (before left, after right),
`results/cube_depth_per_face.jpg` (faces over their depth), `results/cube_depth_per_face_normals.jpg`,
`results/cube_joins_blend_results.json`, `results/cube_depth_per_face_results.json`. One run each.

### Props found view by view, dreamed one at a time, splatted, stood on the floor

🌿 **Overview.** The whole chain ran end to end with no depth estimate: look around the sphere in eight views, find
things by word, work out where each stands from where its foot meets the known floor, dream each one alone and crisp,
make a splat of it, and fit it into the scene through the view it was found in. Six things in 2.5 minutes. The splats
themselves are good. In context they do not sit right yet, for three reasons that are each a next poke.

| Step | Result |
|---|---|
| Look around (8 level views, 90° wide, 45° apart) and find by word | ✅ 39 things found in 27 s. ⚠️ 30 of them were cut off by a view's edge and left out: every tree, the fallen log, the large near ferns |
| Where it stands, from its foot on the floor | ✅ for things whose foot is visible (ferns, rocks: 3 to 7 m). ❌ for the two "bushes": they are far shapes in the mist whose feet are hidden by the ground in front, so they were put about 5 m away, much too near |
| Dream per thing (cut-out → alone on white, crisp; 6 s each) | ✅ ferns and rocks keep their shape and gain detail from 60 to 150 pixel cut-outs. ⚠️ the pale bushes came back as small saturated trees with trunks: a blob of mist gives the model nothing to hold |
| Splat per thing (14 s each) | ✅ clean from all four sides |
| Fit through its own view (turn searched, size from outline) | ✅ outline overlap 0.75 to 0.78 for four; 0.38 to 0.55 for the two that changed shape most |
| In the scene with dome and gnome | ⚠️ see below |

- **They stand out of the mist.** The dream per thing removes the fog; the dome keeps it. A crisp green tree in a pale
  forest reads as pasted in. The haze has to come back by distance (a tint, or a fog volume), or the dream per thing
  has to keep the haze it was found with.
- **Each has a twin.** The painted thing is still on the dome behind its splat. From the eye they overlap; one step to
  the side and there are two. The sphere needs a clean plate per taken thing (that worked on the dream).
- **Most things are never taken.** A fixed ring of views cuts things at its edges. Next: after finding, cut a new view
  centred on each thing; and a second ring looking down for what is near.
- **What worked without trouble:** the fern in the walked-in view. Foot visible, shape kept, placed at 3.8 m, reads
  as a plant on that ground.

Seconds: finding 27, then about 20 per thing. A word that finds nothing fails its segmenter job (an empty batch cannot
be saved), so each word runs as its own job; the first run died on that.

Files: `results/props_per_view_found.jpg` (taken in colour, left out in grey), `results/props_per_view_cut_dream_splat.jpg`
(cut-out, dream, splat from four sides), `results/props_per_view_in_scene.jpg`, `results/props_per_view_from_the_eye.jpg`
(dome alone left, props added right), `results/props_per_view_results.json`, `results/props_per_view_in_scene_results.json`. One run.

### A block of world built as 3D from a ground plan (no camera, no depth guess)

🧱 **Overview.** The turn away from the camera. A block is a 10 metre square of ground at a known place, with a small
plan of what stands on it. The plan is drawn as a grey-box model, the image model paints that model as a finished
miniature in the dream's style, and the splat generator turns the miniature into one 3D object: ground, trees, log,
rocks and ferns together, good from every side. It then stands on its square by its own slab. Two blocks, about 25
seconds each. This is the first thing in the spike that gives a place you can walk into, and it needed no depth
estimate, no outpainting and no view stitching.

| Step | Result |
|---|---|
| Layout from a plan (slab, posts with balls, lumps, cones, a beam; drawn in plain Python) | ✅ |
| Dream the layout as a miniature, with the dream as style picture (7 s) | ✅ things stay where the plan put them: outline of dream and layout overlap 0.91 and 0.88. The model added a few things of its own (a second log, extra ferns) |
| Splat of the whole block (262,144 Gaussians, 15 to 17 s, 17 MB) | ✅ a full block from all sides; the generator even sets the slab square to its own axes (turn found: 0°) |
| Stand it on its square | ✅ second way. Turn, size and ground level come from the block's own slab (square within 2 % and 9 %); only "which of four ways round" is picked with the layout picture. Trees come out 10.8 and 11.9 m tall for a plan of about 11 |
| In the scene: dream camera, turned, from above, walked in | ✅ reads as a place at eye height (logs, rocks, ferns, trunks with depth between them) |

- **First placement was wrong, and it was mine.** I reused the fit-through-a-picture routine made for props: it put
  the blocks 2 m in the air, at different sizes, a few degrees off (`results/world_blocks_first_placement_wrong.jpg`).
  A block is built for a place, so nothing about its place should be fitted. Replaced by the slab rule above.
- **What is not right yet.**
  - Each block is an island with a soil edge showing: neighbours were not dreamed together, and nothing joins them to
    the ground between.
  - They are brighter and greener than the misty dome behind them. Same finding as the props: haze belongs to the place.
  - Tree crowns are balls, because my layout drew balls. The layout decides the shapes; a better layout (or the
    artist's own blockout) gives better trees.
  - Soft close up: 262,144 Gaussians for 100 m² is thin at eye height.
  - The ground level is right by construction (the slab's top is put at z = 0); I did not measure it separately.

**Why this matters for the design.** Everything before this started from a view and tried to recover 3D. This starts
from the ground plan and makes 3D directly, in pieces with known places. The blockout the artist already makes is
the layout. The dome stays as the far band only.

Files: `results/world_blocks_layout_dream_splat.jpg` (layout, dream, splat from four sides), `results/world_blocks_in_scene_a.jpg`,
`results/world_blocks_in_scene_b.jpg` (overview, from above, walked into each block), `results/world_blocks_results.json`,
`results/world_blocks_in_scene_results.json`. One run; placement run twice.

### Blocks on a grid from ground zero: touching, soil cut away; and a first try at seeing neighbours

🗺️ **Overview.** Four blocks on a grid whose tile (0, 0) is the stage, each a whole 10 m step from it. They now meet
edge to edge, the soil under them is cut away, and the gnome sits inside a small forest that holds from the dream
camera, from the side, from above and at eye height. Placement moved out of the viewport into plain numbers and was
checked. Run twice to test one change: tiles dreamed on their own, and tiles dreamed while seeing their finished
neighbours. On their own is better today; the way I showed the neighbours made the model leave parts grey.

| | Tiles on their own | Tiles seeing neighbours |
|---|---|---|
| Grid, touching, no soil edge | ✅ | ✅ |
| Slab square within | 0.3 to 3.2 % | 0.1 to 3.6 % |
| Right way round (checked: trunks found against the plan) | ✅ all four, planned trees within 0.4 to 1.0 m | ✅ all four, 0.3 to 0.7 m |
| Which of four ways: how clear the pick was | weak for one tile (0.52 against 0.51) | clear (0.70 to 0.76 against about 0.5) |
| Ground colour differs between tiles by at most | 0.17 | 0.09 |
| How it looks | ✅ a forest (`results/world_grid_alone_in_scene.jpg`) | ❌ trunks, crowns and half the ground left grey in three tiles |
| Ground actually covered per tile | 93, 51, 62, 100 % | 93, 42, 38, 41 % |

- **Why seeing neighbours failed as done.** I drew the finished tiles into the layout as painted points and said "paint
  only the grey piece". The model then treated grey as a colour to keep in places, and repainted the finished part
  anyway (it kept only 15 to 29 % of it). The idea is not dead: the ground colour did come closer. The way of showing
  has to change (for example: the neighbour's edge strip only, or its ground colour given in words).
- **Holes in the ground.** Two tiles on their own have ground over only half their square. My cut "everything below
  the ground" sits 3 cm under a ground level taken from the slab; where the slab came out slightly tilted or dished,
  the cut took ground with it. A mistake of mine in the trimming, not in the blocks.
- **The model adds things.** Tile (0, 0) was planned with two trees and got three; the third stands in the dream
  camera's line of sight. A plan needs to be able to say "nothing here" (the stage's safe zone, the camera's view).
- **Placement in numbers.** The slab rule was rewritten outside the viewport and tested on a made-up block at five
  turns before use (it came back within 5 cm). The splat file is rewritten in the scene's coordinates, with the
  Gaussians' sizes and rotations carried along.

About 23 s per tile (7 dream, 15 splat), 262,144 Gaussians each before trimming.

Files: `results/world_grid_alone_in_scene.jpg` (overview, from above, on the stage tile, along a join),
`results/world_grid_alone_cameras.jpg`, `results/world_grid_joined_in_scene.jpg`, `results/world_grid_joined_cameras.jpg`,
`results/world_grid_*_layout_dream_cut_splat.jpg`, `results/world_grid_*_results.json`. One run each.

### 🎬 Proof of work: one capture from blockout to world

**Overview.** One continuous capture of the Bforartists window, 17 seconds, 202 frames taken one by one through the
viewport script (`"film"` in the manifest). It shows the whole spike in order, with nothing composited: every frame
is a screenshot of the interface.

| # | Step in the capture | What it proves |
|---|---|---|
| 1 | Blockout | the artist's grey shapes are the start |
| 2 | Dream | the image model paints that view |
| 3 | Hero as splats | gnome, boulder and mushroom are each their own 3D thing, registered to the dream camera |
| 4 | Turn the head (blockout shown as a wire cage, then hidden) | the splat is bound to the blockout with a soft falloff (8 cm; 55 % of points follow more than one part) and moves live |
| 5 | Around the hero | it holds from every side |
| 6 | The world appears | four blocks built from a ground plan on a grid from ground zero, and the all-round picture as the far band |
| 7 | Around the world | a place, not a backdrop |
| 8 | Back at the dream camera | |

Honest notes on what is in it:

- One tree was taken out of the stage tile for this capture (26,452 points of a tree the model added in front of the
  dream camera). That is an edit to a result, done by hand in a script.
- The blocks are the "on their own" run, with its holes in the ground in two tiles.
- A few frames of the orbit around the world pass through a tree crown.
- Material preview, no sun: splats still take no light.
- The captions were drawn onto the frames afterwards; the pictures under them are untouched.

Files: `results/dreamer_spike_proof_of_work.mp4` (5.7 MB), `results/dreamer_spike_proof_of_work_sheet.jpg` (eight stills).

### Second pass: whole floors, and real splats that take light (correction)

💡 **Overview.** Three corrections from the maintainer, all applied, and a new capture. The floors are whole because
the blocks are no longer trimmed. The real splats now take light and cast shadows, by giving each one a material whose
surface is a diffuse BSDF; the earlier claim in this file that "native splats take no light" was only ever true of a
splat with no material. And the capture is in rendered mode with the sun on, which is where shadows show.

| Change | Result |
|---|---|
| No ground trim (the same four splats stood on their squares again, every point kept) | ✅ ground covers 100 % of every square (was 93, 51, 62, 100 %). The soil edge is back on the outer sides (0.4 to 0.6 m deep), and a white scrap of the dream's background lies at one corner of the stage tile |
| A diffuse material on each real splat (new slot; Attribute `radiance:base` → colour → Diffuse BSDF) | ✅ splats arrive with 0 materials; with this one they take light: sides away from the sun go dark, trunks and logs shade, the ground receives shadows. Same splat, no second copy |
| Rendered mode with the sun | ✅ cast shadows on the floor and on the blocks |

- **What this retires.** The "lit point copies" made earlier in this spike (a second copy of each splat as plain
  points with a diffuse material) are not needed. The real splat does it.
- **What it costs.** Lit by one sun the blocks are darker and greyer than the dream; trunks on the shadow side go
  near black. Light now has to be designed (sun strength, fill from the world), where before the splat carried the
  dream's own painted light. Not tuned here.
- **Not changed:** the grid still lies on the scene's X and Y, not turned to the dream camera. That needs the blocks
  dreamed again and was not asked for in this pass.

Files: `results/dreamer_spike_proof_of_work_lit.mp4` (the new capture, 17 s), `results/dreamer_spike_proof_of_work_lit_sheet.jpg`,
`results/splats_take_light_hero.jpg` (top left: no material; top right and bottom left: diffuse; bottom right: world, no
material), `results/splats_take_light_world.jpg` (world with the diffuse material), `results/splats_take_light_results.json`. One run.

### Delight, then relight: the gnome without its painted light, under new lamps

🔦 **Overview.** A splat made from a dream carries the dream's light and shadows wherever it goes. This poke takes
the light off before the splat is made, and reads what that light was. The principle works: a gnome repainted in
flat colour becomes a splat that answers cleanly to any lamp, from any side. But the repaint changed the drawing
(a simpler face, no brushwork), and my gentler second way, dividing the dream by its own shading, kept the drawing
and removed too little. The right delight sits between the two and is not found yet. Reading the lamp from the
picture went from useless to usable.

| Step | Result |
|---|---|
| Delight by repaint (the image model: "flat even colour only", 6.5 s) | ✅ light gone: brightness spread within one colour 0.72 → 0.43, outline kept 98 %. ❌ it is another drawing: flat cartoon, new eyes and nose, cracks and brushwork gone |
| What the light was (shading = dream / flat; then ambient + normal · lamp) | ✅ the shading picture looks like a clay render of the gnome. One lamp explains 37 % of it (the first try, with no flat colour, explained 6 %): from the right, above, in front, 50° up, warm (1.00, 0.87, 0.76), shade slightly violet |
| Delight by division (dream ÷ its smoothed shading) | ⚠️ keeps the drawing, but removes little (0.72 → 0.57) and muddies some colours (hat, nose). As a splat it behaves like the undelit one |
| Splats of both (13 to 14 s each), registered like the original | ✅ outline overlap 0.79 and 0.82 (original 0.81) |
| Under new lamps, rendered mode, diffuse material | ✅ repainted flat: lit side bright, shaded side dark, clean colour on the back. As dreamed and divided: the painted light stays and the new light adds on top |

- **The back shows why this matters most.** Seen from behind under one warm lamp, the as-dreamed splat's back is
  near black: the generator invented a shadow side for the part the dream never showed, and that darkness is baked
  in. The delit splat's back is the hat's own red and the coat's own green, lit by the lamp.
- **"Recovered lamp" does not give the dream back.** Lighting the delit gnome with the lamp read from the dream gives
  a correctly lit flat cartoon, not the dream: the painterly detail the repaint threw away is not in the light.
- **My detail measure is misleading** (it scores the flat repaint above the dream, because black outlines count as
  detail). Judged by eye.

**Next for this route.**
1. A delight that keeps the drawing: tell the image model what to keep (brushwork, cracks, the face) as firmly as
   what to remove; or use a model made for delighting (one is on the Z drive, `hunyuan3d-delight-v2-0`, not wired
   up here, licence unread).
2. Lamps from the picture as a rig, not one sun: key from the fit, fill from the shade colour, and a second lamp for
   what one lamp leaves unexplained (63 %).
3. Emission and diffuse mixed per splat: a slider from "exactly the dream" to "fully relit".

Files: `results/delight_three_ways.jpg` (dream, repainted flat, divided), `results/delight_light_found.jpg` (dream, flat,
shading, normals, shading as fitted), `results/delight_relight_in_scene.jpg` (columns: as dreamed, repainted flat, divided;
rows: no material, recovered lamp, warm low sun, one warm lamp seen from behind), `results/delight_results.json`,
`results/delight_in_scene_results.json`. One run (the repaint ran twice with the same seed and gave the same numbers).

### Delight, second round: three gentler ways, none of which moved the splat

🧪 **Overview.** The maintainer found the division more usable than the flat repaint ("total flat missed all
shading"), so this round tried to delight while keeping the drawing: take off only the fitted lamp, take the light
off the finished splat in 3D, and a dial between emission and diffuse. All three keep the drawing. None of them
changes the splat enough to matter, and the dark back stays. That is a result: it says where the light in a splat
comes from, and it is not where these methods act.

| Poke | Result |
|---|---|
| Take off only the lamp (dream ÷ fitted lamp on the estimated normals) | ⚠️ the picture stays the dream, no mud, a little more even (spread 0.72 → 0.63). As a splat it looks like the undelit one from every side |
| Delight the finished splat in 3D (each point against the lit brightness of its own colour family, averaged over its neighbourhood) | ❌ no visible change, at half or full strength. Points in shade got twice as bright in numbers (0.078 → 0.158) and it does not show. On a made-up ball the same code brought a dark back up to the front exactly |
| Emission-to-diffuse dial (0, 50, 100 %) | ✅ works as a material; the difference between the stops is small on this gnome under this lamp |
| Key and fill from the dream (key from the fit, an unshadowed fill in the shade's colour) | ✅ as a rig; brighter and softer than the single sun |

- **Why the 3D delight missed.** The back of the hat is not "the same red, darker". The generator painted it dark
  maroon, a different hue, so it sits in another colour family and is compared only with itself. The made-up ball
  had one hue. A colour-family rule cannot see a shadow that also shifts hue.
- **Where the light in a splat comes from.** Only one thing so far changed the back: the flat repaint, the picture
  the splat was made from. The generator reads how strongly the front is shaded and invents the back to match. So
  the lever is the input picture, and "gentle" there means "dark back stays".
- **A mistake of mine.** For the lamp-only way I refitted the lamp as ambient plus lamp and held the ambient above
  zero by clamping it. The clamped fit explains less than nothing (−0.11); the lamp picture that was divided out
  was too hard-edged as a result. The direction and colour of the lamp come from the first fit and stand.

**What this points to.** The repaint is the tool that works; what was wrong with it is how much else it changed.
Next is one picture built from two: the flat repaint for the broad colour, the dream for the fine drawing
(outlines, cracks, brushwork) laid back over it. Then the generator sees an evenly lit thing and the artist still
sees the dream's hand.

Files: `results/delight_lamp_removed_ways.jpg` (dream, divided, lamp removed, the lamp taken off),
`results/delight_lamp_removed_in_scene.jpg` (columns: as dreamed, divided, lamp removed; last row: the dial at 0, 50, 100 %),
`results/delight_in_3d_in_scene.jpg` (columns: as dreamed, 3D delight half, full), `results/delight_*_results.json`. One run each.

### A second subject from scratch: a marble bust, delit, under four lamp setups

🗿 **Overview.** No more gnome. A bust was blocked out from seven plain shapes, dreamed as marble, delit, made into
splats and lit four ways in the viewport: Rembrandt, outdoors, neon, warm. The whole chain ran on a new subject at
the first go, and the four setups read as four different shots of the same statue. The delight that the gnome
pointed to (broad colour from a flat repaint, fine drawing from the dream) took the painted light off the picture
and kept the veins and the face. Two things did not come out as asked: the dream is smooth marble, not gouache
with brush strokes, and it did not keep the blockout's size.

| Step | Result |
|---|---|
| Blockout (plinth, socle, chest, neck, head, beard, nose) rendered through the dream camera | ✅ |
| Dream (5.8 s) | ⚠️ a convincing marble bust with veins. ❌ not gouache: no visible brush strokes. ❌ larger than the blockout and with a second plinth step (outlines overlap 0.22) |
| The painted light, read from the dream | ✅ one lamp explains 72 % of the shading (the gnome: 37 %). It says "from the right"; the dream was asked for upper left and painted it from the right, so the reading agrees with the picture, not with the prompt |
| Delight: broad colour × fine drawing | ✅ left half over right half brightness 0.44 → 0.81 (flat repaint: 0.86). Fine drawing kept: 7.9 → 8.8 (flat repaint: 1.9, veins and face gone) |
| Three splats (13 to 15 s each), registered to the blockout | ✅ outline overlap 0.65 to 0.69, lower than the gnome's because the dream outgrew the blockout |
| Four lamp setups, rendered mode, diffuse material | ✅ Rembrandt (one warm lamp high to the side, dark room), outdoors (sun, sky fill), neon (magenta and cyan), warm (one low orange lamp). All read correctly on all splats |

- **What the delight buys here.** On the as-dreamed splat the old painted shadow stays on its side whatever the new
  lamp does; under the Rembrandt lamp, which comes from the other side, the face is dim where the dream had shade.
  The delit splat is evenly white marble that the lamp alone shapes. The difference is real but modest in front views.
- **The back is not settled.** Seen from behind under the outdoor sun, as-dreamed and delit are dark at the back and
  the flat repaint is white. But with a lamp behind (neon, last row) every version's back lights up fully. So part
  of that darkness is honest shadow from my sun standing in front, and I cannot separate the two from these shots.
  The 3D delight (which suits a one-colour thing like marble) lifted shaded points from 0.22 to 0.49 in numbers
  and changed the picture little.
- **Flaws to know.** The cut-out took a crescent of the floor's shadow with it: a black ring at the plinth.
  The flat repaint's splat shows grain under a hard lamp. My first outdoor setup was blown out (white marble, sun 5,
  full sky); the second run halves it.

Files: `results/bust_blockout_dream_delight.jpg` (blockout, dream, cut-out; flat repaint, delit, the painted light),
`results/bust_relight_four_lamp_setups.jpg` (columns: as dreamed, delit, delit + 3D; rows: Rembrandt, outdoors, neon, warm,
outdoors from behind, neon from behind), `results/bust_relight_first.jpg` (first run, with the flat repaint as middle column),
`results/bust_results.json`, `results/bust_in_scene_results.json`, `results/bust_delit_3d_results.json`. One run.

### Two dreams of one picture: flat for the splat, lit for the look

🌗 **Overview.** The maintainer's design: a splat should carry no key light, yet the artist wants a finished, lit
picture. So dream twice. A flat dream, which the splat is made from, and a lit dream of the same picture, which is
the look. The first half works: the flat dream is close to flat, it kept the blockout's size this time, and a lit
dream made as an edit of it is the same drawing with new light. The second half does not yet: the lamp read from the
pair has the right colour and the right side but the wrong depth (in front or behind), so the relit splat in the
viewport does not look like the lit dream.

| Step | Result |
|---|---|
| Flat dream ("overcast, from every side, no dark side") | ✅ mostly: soft and even. ⚠️ not fully: left half is 0.59 of the right half, and a soft shadow lies on the ground |
| Does it keep the blockout? (outlines by the background-removal model this time) | ✅ overlap 0.92, size 1.06 of the blockout. The first bust's 0.22 was partly my measure: it compared against a background that was not one colour |
| Lit dream as an edit of the flat one, free light (low warm evening sun) | ✅ the same drawing: outline kept 0.99, fine drawing kept 0.79. A finished-looking picture in 3 s |
| Lit dream as an edit, told to copy the light of the blockout render | ❌ it changed almost nothing (shade 0.82 of lit) |
| Lit dream from the same seed, not as an edit | ❌ another drawing: fine drawing kept 0.20, a different plinth. **Same seed does not give the same picture; an edit does** |
| Lamp read from the free pair | ⚠️ one lamp explains 76 %. Colour right (orange lamp 1.00, 0.43, 0.00; blue shade 0.37, 0.69, 1.00), side right (from the right). Depth wrong: it puts the lamp level and behind; in the dream it is low and in front |
| Lamp read from the scene pair | ❌ 27 % explained, 78° off the scene's own sun: there was no light in that pair to read |
| Flat splat in the viewport, no material, against the flat dream | ✅ they match |
| Flat splat relit with the lamp read from the free pair, against the lit dream | ❌ a dim grey bust, not the golden one |
| The back of a splat made from a flat dream | ✅ grey marble with shading, not the near-black back the lit dreams gave. One view, lit by a poor rig; to be confirmed |

- **Why the lamp's depth is wrong.** The normals come from an estimate of one frontal picture, which knows left and
  right and up and down well and "towards me or away" badly. The splat now exists and has real 3D shape: read the
  lamp against the splat's own surface through the dream camera instead.
- **Why "light it like the blockout" failed.** Two pictures in, and the instruction asked the model to take shape
  from one and light from the other; it took everything from the first. Either give it the lit blockout alone with a
  weight, or describe the scene's lamps in words (their side, height and colour are known numbers).

Seconds: flat 5.9, each lit dream 3 to 5, splat 14.5.

Files: `results/flat_then_lit_dreams.jpg` (top: blockout, flat, lit from scene, lit free, lit same seed; bottom: normals, and the
light of each pair), `results/flat_then_lit_dream_against_viewport.jpg` (left the dream, right the viewport: flat; scene; free; last
row: the scene's own sun, and the splat seen from the side), `results/flat_then_lit_results.json`. One run.

### The stages, on one board

🪜 **Overview.** The maintainer could not tell which picture was which stage, and saw cast shadows left on the unlit
splat's shoulder and neck. So each stage was made once more on the bust, named, and laid out in order on one board:
`results/dreamer_stages_board.jpg`. The unlit dream got one more edit to remove what shadow was left, and the lamp
read from a dream is now taken to stand in front of the thing, which is what made stage 5 line up.

| # | Stage | How it was made | Result |
|---|---|---|---|
| 1 | The dream | an edit of the unlit dream: once with a creative light, once with the scene's sun put into words | ✅ both keep the drawing (outline kept 0.99 and 0.95) |
| 2 | The unlit dream | the blockout dreamed under even light, then a second edit "remove every remaining shadow" | ⚠️ better, not clean: darker-than-half share 12.9 % → 5.4 %, left over right 0.59 → 0.68, outline kept 1.00 |
| 3 | The unlit splat | from the unlit dream; shown with no lights and under flat light | ✅ |
| 4 | Three light setups, hard shadows | Rembrandt, hard sun, neon | ✅ |
| 5 | Splat with 3D lamps against the creative dream | lamp read from lit ÷ unlit (one lamp explains 80 %), taken to stand in front | ✅ same side, same warm colour, dark far side. ⚠️ strengths and backdrop set by hand; the dream's soft glow and its long ground shadow are not there |

- **Putting the scene's light into words worked** where "light it like that other picture" had not: the scene-lit
  dream is lit from the upper left as told, and the lamp read back from it comes from the left.
- **The order of making is not the order of the board.** The unlit dream is made first and the lit dreams are edits
  of it; the board shows them in the order the artist thinks in.
- **I filled the maintainer's C: drive.** The viewport script saved an 80 MB scene file after every run and the
  image server kept every splat; C: reached 0.0 GB free and the last run could not save. Removed: those scene files
  (all but the second capture's) and the server's leftover output, 1,285 files, 2.8 GB, all inside the spike's own
  temp folder. The script no longer saves a scene file unless the manifest asks.

Files: `results/dreamer_stages_board.jpg`, `results/stages_results.json`. One run.

### The unlit dream, another pass; and a file to open and try

🧽 **Overview.** The maintainer found the unlit dream still not usable (cast shadows on shoulder and neck) and asked
for a file kept open in Bforartists, with a scene per light setup. Both done. The shadows are gone from the unlit
splat. The price is that the marble's veins went with them: each "remove every remaining shadow" edit also bleached
the stone. The board is rebuilt with the unlit dream shown in its steps.

| Step of the unlit dream | Left half over right half | Share darker than ¾ of its usual brightness | Fine drawing kept from the first |
|---|---|---|---|
| a. first try | 0.59 | 33.9 % | 1.00 |
| b. one "remove shadows" edit | 0.68 | 29.0 % | 0.93 |
| c. three edits | 0.77 | 17.7 % | 0.65 |
| d. final: broad colour × fine drawing (shading broader than 8 pixels taken off) | 0.99 | 2.4 % | not measured; by eye the veins are nearly gone |

- **What worked.** The last step in plain numbers does what three edits could not: it evens the two halves (0.77 →
  0.99) and takes off the shadow under the beard and on the shoulder. Outline kept through all edits: 0.99.
- **What it cost.** The edits drift: fine drawing kept falls 0.93, 0.77, 0.65 with each one, and "evenly bright
  everywhere" was read as "white". By step c the veins are faint, and the last step can only keep what is still there.
- **What to do instead.** One edit, not three, then the last step. The edit is the lossy part; the last step is not.

**The file.** `build/dreamer_spike/hands_on/dreamer_bust_relight.blend` on the maintainer's D: drive (18 MB, pictures
packed in), left open in Bforartists. Eight scenes, each with the splat, its own lamps, world and backdrop as real
scene data: 1 Unlit splat - no lights, 2 Unlit splat - flat light, 3 Rembrandt, 4 Hard sun, 5 Neon, 6 Warm,
7 Match - creative dream, 8 Match - scene-lit dream. In 7 and 8 the camera carries its dream as a background image,
switched off, to lay over the view. The scenes use a plain white world for the surrounding light where my screenshots
used the viewport's studio light, so they will not look exactly like the board.

Files: `results/dreamer_stages_board.jpg` (replaced), `results/unlit_dream_in_steps.jpg`, `results/stages_results.json` (replaced). One run.

### A couch and a lamp: two things, one light, and a splat spliced from three sides

🛋️ **Overview.** A new scene with two things (a cartoon couch and a floor lamp), the blockout kept as ground truth,
one scene light, and a first try at the maintainer's question: can a splat be made from several sides, so the back
is seen and not guessed? The front pipeline works well on two things. The splice from three sides is not usable yet:
it does put real colour on the back, but the three shells do not line up.

**What was done, and why**

- **Soft light from the start** (the maintainer's idea): the unlit dream is asked for overcast light from every side,
  and gets no "remove shadows" edit afterwards. The last step takes off only shading broader than 24 pixels, so small
  shading in creases stays. Front dream against blockout: outlines overlap 0.97, size 1.03.
- **Two things:** found by word in the unlit dream, each cut out, each its own splat, each stood on the floor.
- **Three sides:** the blockout rendered from the dream camera and from 120 degrees to either side behind. Each side
  dreamt, cut and made into splats of its own (6 splats, about 21 s each with its flat repaint).
- **One light:** a sun read from the lit dream (an edit of the unlit one). One lamp explains only 43 % of that dream's
  light, so the match is loose: warm, from the left, above, in front.

**Three tries at the splice**

| Try | Rule | Result |
|---|---|---|
| 1 | Side dreams given the grey side view and the painted front | The model painted the front again, twice. Useless. |
| 2 | Side dreams from their own grey view and words only; each Gaussian kept from the nearest camera around the middle | Real backs, but the right end of the couch front went to a camera behind it. |
| 3 | Each side keeps only the layer its own camera saw; colours moved to the front's; unseen parts from the front's guess | Front kept, back half real teal and half still the dark guess, torn edges. |

**Why it is not there yet**

- The side dreams do not obey the blockout as the front does: outlines overlap 0.42 and 0.77, drawn 1.46 and 1.28
  times too big, and one grew a third cushion. So the three splats are three slightly different couches.
- Each splat is placed by its own outline. Height and middle are matched to the front's, depth and width are not
  (widths 2.74, 3.31, 2.76 m), so the shells sit a few centimetres apart and show through each other.

**What to try next:** photograph the front splat from behind and repaint that picture, so every side starts from
the same shape; or a generator that takes several views at once (not looked for yet).

**The file.** `build/dreamer_spike/hands_on/dreamer_couch_and_lamp.blend` (about 70 MB), left open in Bforartists.
Scene "1 Front dream only - one sun" and scene "2 Spliced from three sides - one sun"; both hold the blockout as
wires in a collection "Blockout (ground truth)", the one sun, and the lit dream as the camera's background image
(switched off).

Files: `results/dreamer_couch_and_lamp_board.jpg`, `results/couch_and_lamp_splice_try_1.jpg`, `..._try_2.jpg`,
`results/couch_and_lamp_results.json`. Scripts: `comfy/scene_stages_round_trip.py`, `comfy/couch_runner.py`,
`splice()` in the viewport script. Checked only on made-up data (a ball, a rotation); one run per try.

### A detailed potted plant: the back from a photograph of the splat, repainted

🪴 **Overview.** Another scene, a detailed potted plant, with the route proposed after the couch: the front's own
splat is photographed from two sides behind, those photographs are repainted clean, and each becomes a splat of its
own. The repaint half works: the side pictures now follow one shared shape. The join still fails: three splats of one
plant do not sit on each other, so the spliced plant has three stems and a doubled pot.

| What | Front dream | Back right (repainted photograph) | Back left |
|---|---|---|---|
| Outline overlap with what it was painted over | 0.72 (the blockout) | 0.85 (the photograph) | 0.95 |
| Size against it | 1.30 | 1.07 | 1.02 |

- **The front is good and detailed**, but the dream drew its own plant: 1.3 times the blockout's size, leaves where
  it liked. Balls for leaves are too loose a guide for a detailed plant.
- **The generator left a flat green sheet behind the plant.** The repaint kept it and made it a drooping leaf: a
  repaint cleans colour, it does not judge shape.
- **The join:** each side splat is placed by its own outline, then matched to the front's height and middle. Widths
  2.36, 2.78, 2.78 m, middles up to 0.44 m apart. That is the whole fault now.
- **One light:** one lamp explains 41 % of the lit dream's light; from the left, low, warm.

**What this says for the alpha:** do not make a second and third geometry. The photograph was taken by a known
camera of a splat already in place, so the repainted picture can be laid back onto the Gaussians that camera sees
(new colour, same Gaussians). No second shape, nothing to line up.

**The file.** `build/dreamer_spike/hands_on/dreamer_potted_plant.blend` (41 MB), left open in Bforartists; the same
two scenes as the couch file, with the blockout as wires.

Files: `results/dreamer_potted_plant_board.jpg`, `results/potted_plant_results.json`. Scripts:
`comfy/plant_runner.py`, `--phase front|sides` in `comfy/scene_stages_round_trip.py`, `capture_views` in the viewport
script. One run.

### The plant's back, recoloured on the one splat (no second shape)

🎨 **Overview.** The maintainer agreed the splice does not work. This is the route proposed instead: keep the one
front splat and lay the repainted photographs back onto it as colour. It works in the sense that matters: one shape,
nothing doubled, the front untouched, and the back now carries painted colour. The paint is blotchy, and a wrong
shape stays a wrong shape.

| Of 131,072 Gaussians | Count |
|---|---|
| Seen by the dream camera (left as they are) | 54,149 |
| Recoloured from behind right | 29,494 |
| Recoloured from behind left | 20,296 |
| Solid, seen by no camera (left as guessed) | 20,595 |

- **How:** each photograph was taken through a known camera of the splat where it stands. Every Gaussian in that
  camera's nearest layer, not already seen from the front, takes the repainted picture's colour where it falls.
  Pixels the repaint left as plain background are skipped.
- **Good:** the pot's back has its chips and glaze; no seams between front and back on the pot; no second stem.
- **Not good:** the flat sheet the generator left behind the plant is still there, now painted as a dark leaf.
  Colour on thin leaves is mottled: a leaf a few Gaussians thick is "seen" from both sides.
- **Next:** drop Gaussians the repaint painted over as background (the repaint does say "nothing here"); a third
  camera from above for the 20,595 unseen; the last unlit step on the repaints before laying them on.

File: `results/dreamer_potted_plant_recoloured_board.jpg`. `recolour()` in the viewport script. One run, not tested
beyond it. The hands-on file's second scene is now "2 Back recoloured from repainted photographs - one sun".

### A miniature gnome on a mossy rock, with everything learned, under three new lightings

🍄 **Overview.** The gnome again, as a painted tabletop miniature, through the route the last pokes arrived at: an
unlit dream asked for soft light from the start, one splat, its back recoloured from repainted photographs of
itself, then real lamps. It is the cleanest result of the spike so far: the splat holds up from the front, the side
and behind, and takes three very different lightings with its own shadows.

- **Unlit dream:** follows the blockout (outlines overlap 0.90, size 1.03). No key light, soft shading kept in
  creases. One dream, no "remove shadows" edits.
- **One splat, back recoloured:** of 131,072 Gaussians, 46,388 seen from the front are untouched, 55,358 on the
  back took repainted colour, 267 were dropped where the repaint said "nothing here", 28,924 seen by no camera stay
  as guessed.
- **Three lightings:** moonlight (a cool sun from behind left with a weak fill), campfire (one warm lamp low in
  front), spotlight (one white lamp straight above).

**What is not right**

- The repaint adds things: scratches on the hat, and from behind left a beard that shows round the side. A repaint
  of a side is a new small dream of that side.
- Campfire and spotlight are too strong near the lamp (burnt-out moss and floor). That is my lamp power, not the splat.
- The usual measure of leftover shadow (share darker than three quarters of the usual brightness) is useless on a
  thing of many colours: it reads 39 % before and after, because blue coat and dark rock are simply darker paint.
  A measure per colour patch is needed.

**The file.** `build/dreamer_spike/hands_on/dreamer_miniature_gnome.blend`, left open in Bforartists: "1 Unlit
splat - no lights", "2 Moonlight", "3 Campfire", "4 Spotlight", each with the blockout as wires.

Files: `results/dreamer_miniature_gnome_board.jpg`, `results/miniature_gnome_results.json`. Script:
`comfy/gnome_runner.py`. One run.

### Fuzzy splat shadows: lamp, renderer and material settings, one at a time

🔦 **Overview.** The maintainer saw fuzzy, speckled shadows on lit splats and asked whether a lamp or material
setting is behind them. Thirteen close-ups of the miniature gnome under one lamp from above, one setting changed per
picture. Two settings matter, neither cures it: more viewport samples clean the grain, and a bigger lamp makes it
much worse. The speckle on the beard stays in every picture, so it comes from the splat itself.

| # | Changed | By eye |
|---|---|---|
| 1 | Viewport samples 16 to 64 | Cleaner, less grain |
| 2 | Lamp size 0.1 to 0 | Little change |
| 3 | Lamp size 0.1 to 0.3 | Much grainier, the worst picture |
| 4 | Jittered shadows (lamp and viewport) | Softer, smoother; edges lose definition |
| 5 | Shadow rays 1 to 4, steps 6 to 12 | Slightly cleaner |
| 6 | Finer shadow map | No visible change |
| 7 | Shadow filter 3 to 0 | No visible change |
| 8 | Material: transparent shadow off | No visible change |
| 9 | Material: blended in place of dithered | Broken: the splat is drawn as blocks |
| 10 | 5,234 Gaussians under 30 % opacity cut | No visible change |
| 11, 12 | 1+2+5+6 together, without and with 10 | The cleanest; speckle on the beard remains |

- **So:** faint stray Gaussians are not the cause here (4 % of them, no effect), nor is transparency in the material.
  Soft lamps are the expensive case: each Gaussian answers the soft shadow on its own, and it shows as grain.
- **What remains** is the speckle where light grazes a surface (the beard under a lamp from above): every Gaussian is
  lit by how it happens to be tilted. That needs a smoothed surface direction per Gaussian, or the stand-in mesh.
- **For the alpha:** splat lamps small, viewport samples 64, shadow rays 4.

Judged by eye on one subject and one lamp; nothing measured. File: `results/dreamer_splat_shadow_settings.jpg`.

### The cozy gnome room: a whole set built from one dream, relit; and styles and dream weight

🏠 **Overview.** A cartoon gnome in a little hobbit-hole room with a fireplace: blockout, one unlit dream, the things
found by word and made into splats of their own, the emptied room made into one splat, everything stood where the
blockout has it and lit three ways with real lamps. Then, on pictures only, a dream-weight dial (whole scene, the
gnome alone, the set alone) and three styles, in step and out of step. The build works end to end and reads as the
room. The set's walls are thin, and the weight dial is real but steep.

**The build** (`results/dreamer_gnome_room_board.jpg`)

| Piece | How it was placed | Outline overlap with its cut-out |
|---|---|---|
| The set (emptied room, 262,144 Gaussians) | middle of the blockout it replaces | 0.48 |
| Gnome | where its foot meets the floor | 0.80 |
| Armchair | the same | 0.86 |
| Table | the same | 0.78 |

- **Worked:** one dream gave a set and three things, each its own object in the scene; "remove the gnome, the
  armchair and the table" gave a clean empty room to build the set from; firelight, daylight and a lantern each
  light set and things together with shadows between them.
- **Not right:** the set's plastered walls came out thin or missing in places (beams hang in the air, the sky shows
  through); the table was cut with a bite where the gnome stood in front of it; nothing has a back (no recolour
  here); the set is one piece, not tiles.
- **Why the walls:** the generator makes things, not rooms. Flat walls behind everything else are what it drops.
  Walls and floor want to be built from the blockout's own planes with the dream laid on as colour, and only the
  fireplace, beams and window made as things.

**Dream weight** (`results/dreamer_style_and_weight_board.jpg`, rows A to C). The dial: the dream starts from the
source picture and runs only the last part of its 8 steps.

| Weight | Whole scene: change inside the gnome / outside | Gnome only: inside / outside | Set only: inside / outside |
|---|---|---|---|
| 25 % | 0.011 / 0.009 | 0.007 / 0.003 | 0.005 / 0.009 |
| 50 % | 0.111 / 0.015 | 0.089 / 0.003 | 0.007 / 0.014 |
| 62 % | 0.208 / 0.029 | 0.145 / 0.004 | 0.015 / 0.026 |
| 75 % | 0.229 / 0.055 | 0.186 / 0.004 | 0.024 / 0.050 |
| 100 % | 0.272 / 0.203 | 0.188 / 0.004 | 0.045 / 0.197 |

- **It is a dial, and the mask holds:** with the gnome alone, nothing outside him moves (0.003 to 0.004).
- **It is steep and uneven:** nothing at 25 %, the gnome appears at 50 %, the room only between 75 and 100 %. A
  small bright thing answers long before big grey walls do. Five even steps on the dial are not five even looks.
- **From a grey source it cannot add "a little detail":** there is nothing to keep. The case the maintainer asked
  about (a strong base render, small extras) needs a finished render as the source; row F is the nearest test.

**Styles** (rows D to F)

- **In step:** claymation, cartoon and watercolour all hold the layout. Watercolour is clearly its own look;
  claymation and cartoon are close to each other.
- **Out of step:** the mask holds (outside the gnome changes at most 0.006), but the gnome re-dreamt alone in his
  small patch is poor: faces break. He wants dreaming large and alone, then putting back.
- **Style by weight** (cartoon towards watercolour): gradual and usable from 50 to 75 %; at 100 % the drawing loosens.

**The file.** `build/dreamer_spike/hands_on/dreamer_gnome_room.blend`, left open: "1 Unlit splats - no lights",
"2 Firelight", "3 Daylight", "4 Lantern", the blockout as wires in each.

Scripts: `comfy/room_runner.py`, `comfy/style_weight_round_trip.py`, `--shell` in `comfy/scene_stages_round_trip.py`.
One run; styles and weights are pictures only, nothing of them was built in 3D.

### Props dreamt whole, and one style gradient on two tracks, built and lit

🧩 **Overview.** Two things only, as the maintainer asked. First: a prop cut out of the room's picture is missing
whatever stood in front of it, so each cut-out is now dreamt once more, alone and large, before it becomes a splat.
That works outright. Second: one style (watercolour) at 0, 25, 50, 75 and 100 %, once on the gnome alone and once on
the whole scene, starting from the finished cartoon picture and not from grey boxes, every level built in 3D and
shown under firelight and daylight. In the pictures the gradient is clear and now even. In 3D most of it is lost on
the way: the look survives on the set at 75 to 100 %, and hardly at all on the gnome.

**1. Props dreamt whole** (`results/dreamer_full_prop_board.jpg`)

| Prop | Before | After | Size against the cut-out |
|---|---|---|---|
| Gnome | one leg and boot hidden behind the table | both legs, both boots | 1.13 |
| Table | top bitten where the gnome stood, no mug | round top, mug on it | 1.09 |
| Armchair | complete already | unchanged | 1.03 |

- One more dream per prop (about 4 s). It is told what the prop is in a sentence ("a little round wooden table on
  one leg, with a mug standing on it"); the word alone ("table") would not bring the mug back.
- The prop keeps its place in its frame, so it is placed as before (fit to its cut-out 0.82 to 0.87).
- Not tested: a prop more than half hidden; whether the restored part is what the artist meant.

**2. The gradient** (`results/dreamer_gradient_gnome_only_board.jpg`, `results/dreamer_gradient_whole_scene_board.jpg`)

| Artist's weight | Steps run of 8 | Whole scene: picture changed | Gnome alone: picture changed |
|---|---|---|---|
| 25 % | 5 | 0.039 | 0.014 |
| 50 % | 6 | 0.080 | 0.024 |
| 75 % | 7 | 0.138 | 0.035 |
| 100 % | 8 | 0.150 | 0.068 |

- **The dial is evened out:** 25 % already shows, and the steps are near equal (the first poke showed nothing at 25 %).
- **From a finished picture the low weights are useful:** 25 and 50 % are the cartoon room with washes coming in,
  layout untouched. This is the "strong base, small change" case.
- **The gnome alone** is pushed as his own completed cut-out, large and on white, then put back. His face holds at
  every level (in the earlier poke, re-dreamt in his small patch, it broke).
- **In 3D the style fades.** The gnome's five splats are hard to tell apart; the set shows paler, washier walls at
  75 and 100 %. Two causes, both ours: the last unlit step takes broad colour variation for shading and evens it
  out, and a watercolour wash is exactly broad colour variation; and the paper's grain and bleeding edges live in
  the picture's background, which a splat of a thing does not carry.
- **The set differs from level to level for another reason too:** how much wall the generator keeps is luck per run
  (fit 0.48 at 0 to 50 %, 0.39 at 75 and 100 %, where the walls happen to be more complete).

**For the alpha:** dream every cut-out whole before it is built; offer the evened dial; when a style is on, skip or
soften the last unlit step, or the style is delit away with the shadows.

Scripts: `--complete`, `--describe`, `--unlit-from` in `comfy/scene_stages_round_trip.py`; `comfy/restyle_round_trip.py`;
`comfy/gradient_runner.py`. One run (a first start failed on a name used twice in my script). 24 splats, 33 shots.
No hands-on file for this one.

### A reference picture onto tagged parts of the view: a character sheet, a world reference, three looks

🖼️ **Overview.** The last view-to-dream question: can a reference picture, not words, decide how a tagged part of
the view is painted? A character sheet for the gnome and a world reference for the room, in claymation, watercolour
and gouache/oil, each with clothes and wall colours the source does not have. The world reference arrives well:
the room takes its colours and some of its way of painting, and the gnome is left alone. The character sheet
arrives only in part: the coat and boots change, the hat stays red in all three. Pictures only.

| Look | Sheet asked for | Gnome got | World asked for | Room got |
|---|---|---|---|---|
| Claymation | blue hat, mustard coat, red scarf | mustard coat; hat still red | teal walls, dark wood | teal walls, yes |
| Watercolour | purple hat, orange coat, green mittens | orange coat; hat still red | lavender walls, honey wood | lavender walls, washes, yes |
| Gouache / oil | green hat, crimson coat, black boots | crimson coat, black boots; hat still red | deep red walls, firelit night | red walls and a framed painting; not the firelight |

- **How:** references were dreamt here (nothing from elsewhere). The gnome is his completed cut-out, alone and large,
  with the sheet as a second picture, started from himself at 7 of 8 steps. The room is the finished cartoon picture
  with the world reference as a second picture, started from itself at 7 of 8 steps, held to everything but the gnome.
- **The mask holds again:** the room changes 0.04 to 0.07, the gnome inside it 0.02 to 0.04.
- **Why the hat stays:** starting from the gnome himself keeps his strongest colour. The sheet needs a lower start
  (more of the steps), or the gnome's colour taken out first (start from his unlit grey model).
- **Light does not come over** from the world reference; it has to be asked for in words, as before.
- **Out of step** (gnome from one sheet, room from another world) is only putting two results together, and works.
- The model writes nonsense lettering on sheets; harmless here.

File: `results/dreamer_reference_transfer_board.jpg`. Script: `comfy/reference_transfer_round_trip.py`. One run, 12 dreams.

**Correction (maintainer, same day): in a picture the mask decides.** The first board put the gnome's whole,
completed cut-out back into the picture, so he stood in front of the table that should hide his leg. Dreaming a
cut-out whole is for building it in 3D only. In view to dream, a styled thing shows exactly where it showed in the
source and nowhere else. The board is rebuilt that way (no new dreams, the same pictures put together again), with
a close row showing the table and mug in front of him. The "picture" rows of the gnome-only gradient board above
have the same fault and were not rebuilt; its 3D rows are not affected.

### Dream weight from a half-finished scene: grey boxes and finished props, three looks, room to move at full weight

🧪 **Overview.** The maintainer asked for the weight test on a more built source: a scene half blocked out in grey
boxes (room, fireplace, window, rug) and half finished, with three textured CC0 props from Poly Haven (an armchair, a
round table, a garden gnome). Dream weight at 0, 25, 50, 75 and 100 % on the whole view and on the gnome alone, in
claymation, watercolour and gouache/oil. New here: 100 % is a *directed* dream with room to move (outlines may
change, things may be added), and the gnome's mask comes from the 3D scene, not from a segmenter. On the whole view
the ladder now reads as asked: low weights keep the 3D, middle weights paint it, full weight re-imagines it. On the
gnome alone the mask is exact, but his style only really turns at 100 %.

**Whole view** (change from the source: inside the gnome / everywhere else)

| Weight | Claymation | Watercolour | Gouache / oil | What is seen |
|---|---|---|---|---|
| 25 % | 0.038 / 0.029 | 0.043 / 0.025 | 0.042 / 0.028 | the 3D view, tinted; a window appears |
| 50 % | 0.048 / 0.081 | 0.091 / 0.057 | 0.054 / 0.076 | floor, stones, window painted; props held |
| 75 % | 0.098 / 0.204 | 0.135 / 0.178 | 0.106 / 0.199 | a full painting on the view's layout |
| 100 % | 0.224 / 0.246 | 0.251 / 0.262 | 0.225 / 0.239 | re-imagined: walls reshaped, gnome redrawn and moved, lamps and shelves added |

- **Finished props are respected, grey boxes are guessed.** Up to 75 % the chair, table and gnome stay themselves.
  The grey boxes are read loosely: at 50 and 75 % a fireplace is painted where the chair's shadow fell, while the
  real fireplace box stays a grey box. A grey box needs its tag in words ("this box is the fireplace").
- **Room to move at 100 %** comes from three things together: starting from nothing, showing the view only blurred,
  and saying that outlines may change and fitting things may be added. It is one setting; how much room is not yet a dial.

**The gnome alone**

- **Mask from the scene** (everything else held out in a second render): outside him the picture changes 0.000 to 0.001.
- **Dreamt large:** the patch around him (416 pixels) is blown up to 1024, dreamt inside the mask, put back.
- **A finished, textured thing resists low weights:** 25 to 75 % change him 0.02 to 0.09, and the look hardly
  shows. At 100 % claymation redraws him with character (new pose, inside his mask and a margin); watercolour and
  gouache change him less.

**Props:** `ArmChair_01`, `round_wooden_table_01`, `garden_gnome` from Poly Haven (CC0), glTF at 1k, fetched once to
`Z:\AI\StreamDiffusion_spike\polyhaven_cc0` on the maintainer's PC (about 6 MB). Not in the repository.

File: `results/dreamer_half_scene_weight_board.jpg`. Scripts: `comfy/half_scene_weight_round_trip.py`,
`comfy/half_scene_runner.py`; `gltf` parts and `render_mask` in the viewport script. Two runs (the first had the
gnome facing the wall); 24 dreams each. Pictures only.

### Next round: a blockout gnome twice the size, his outline let go with the weight, and grey boxes named in words

🧙 **Overview.** Three things from the maintainer. The gnome is a plain blockout again (cones and balls) and twice
as big in the view. His outline is no longer pinned to the source mask: the region he may be painted in grows with
the weight, the outline the dream gave him is read back from the dream and used to put him back. And the grey boxes
are named in words ("the two planes are walls, this box is the only fireplace, dark patches are shadows") to see
whether that stops a shadow turning into a second fireplace. The outline now breaks step by step as asked. Naming
in words did **not** stop the second fireplace.

**The gnome's outline against his source mask** (the same in all three looks, within 0.03)

| Weight | May paint this far past his mask (of 1024) | Overlap of new outline with the source mask | New outline's size |
|---|---|---|---|
| 25 % | 9 px | 0.98 | 0.98 |
| 50 % | 31 px | 0.92 | 1.07 |
| 75 % | 61 px | 0.81 | 1.20 |
| 100 % | 81 px | 0.61 | 1.62 |

- **The break is gradual now**, and outside him the view still changes at most 0.007.
- **75 % is still nearer 50 % than 100 %** (the maintainer wanted it nearer 100 %): at 75 % he starts from the source
  and cannot move far; at 100 % he starts from nothing. The 75 % step needs a lower start, or the blurred view.
- **A grey blockout takes the look at once**: at 25 % he is already a painted gnome (the textured CC0 gnome barely
  moved below 100 %). The less finished the source, the less weight it needs.
- **The outline is read back by the segmenter** from the dreamt patch and joined with the old one, so nothing of the
  grey gnome is left showing. What stands in front of him is not yet held out of the grown region.

**Grey boxes named in words: no.** With and without the tags, at 50, 75 and 100 % a stone fireplace is painted in
the dark patch beside the chair, and the real fireplace box stays a plain box (at 100 % it becomes a second, grey
fireplace). One sentence for the whole picture does not bind a word to a place. What should: the hard shadow is the
trigger, so render the source without cast shadows; and dream each tagged box inside its own mask with its own
words, as the gnome is (the masks come free from the scene).

File: `results/dreamer_block_gnome_weight_board.jpg`, `results/block_gnome_weight_results.json`. 36 dreams, one run. Pictures only.

### Tags inside their own masks; the gnome kept clear of the table; a 75 % that moves

🏷️ **Overview.** Three fixes asked for after the last round: stop things being invented below 100 %, let 75 % move
nearly as far as 100 % on the gnome, and (seen by the maintainer while this ran) stop the gnome's feet being painted
into the table. Dreaming tag by tag, each inside its own mask from the 3D scene with its own words, does stop the
second fireplace: the fireplace is painted where its box is and nowhere else. It costs the picture its unity. The
gnome's 75 % now moves, and he stays clear of the table. The shadowless source did **not** come out shadowless, so
that half of the idea is still untested.

| Track | Second fireplace invented? | Outside every tag, change at 75 % | Unity of the picture |
|---|---|---|---|
| Whole view, one dream | yes, at 50 and 75 %, in all three looks | 0.16 | one painting |
| Tag by tag (8 dreams) | no, at any weight | 0.03 | patchwork: each part lit and drawn by itself, beams heavy on the walls, rug lost at low weight |

- **Tags must act inside masks** to bind a word to a place; that is now shown both ways (words alone failed last round).
- **The patchwork** comes from eight separate dreams, each seeing the others only as what is already painted. A last
  low-weight dream over the whole view (25 %, which invents nothing) is the obvious thing to try to pull it together.
- **The gnome alone:** his grown region is cut back wherever another prop shows in the view, so the table stays whole.
  75 % now starts from nothing inside his region with the sharp view as guide, and is close to 100 % in how far he is redrawn.
- **Not shadowless:** the second render switched off the shadow of the spike's own sun, but the picture still has
  cast shadows (another lamp of the scene casts them). My mistake; the source used here has shadows.
- 8 dreams a view in place of 1: about 35 s in place of 4 s.

Files: `results/dreamer_tagged_scene_board.jpg`, `results/tagged_scene_results.json`. Scripts:
`comfy/tagged_scene_round_trip.py`, `comfy/tagged_runner.py`; `render_masks` in the viewport script. 36 + 12 dreams.

### A tag's own weight, on top of the scene's dream weight; depth order; a unifying dream

🎚️ **Overview.** The maintainer's model of the controls: the scene (or an object) has a dream weight, and each tag
also has a weight of its own that says how far that part may be stylised and outgrow its outline. This round holds
the scene's dream weight at 75 % and ladders the tag weight at 25, 50, 75, 100 %, for every tag at once and for the
gnome alone, in three looks. Also new: props are ordered by depth from the scene (the gnome may grow over the chair
behind him, never over the table in front), the source really has no cast shadows now, and one light dream runs
over everything after the tags. The tag dial exists and the layout holds at every step, but 25 to 75 % look much
alike: only 100 % clearly restyles.

| Tag weight | Region past the mask (of 1024) | Told | Seen |
|---|---|---|---|
| off | (one dream of the whole view) | | fireplace painted in the wrong place, its real box left plain: still, without shadows |
| 25 % | 5 px | keeps its outline | every part in its place |
| 50 % | 15 px | outline may soften | as 25 % |
| 75 % | 35 px | stylised, may lean and bulge | little more than 50 % |
| 100 % | 71 px, from nothing | redrawn with character | fireplace, rug and gnome visibly restyled |

- **Depth order works:** distances per tag come from the scene (table 5.8, gnome 7.1, chair 8.2 from the camera). At
  100 % the gnome is redrawn, stays behind the table and may cover the chair.
- **Shadows were not the only cause** of the misplaced fireplace: with a truly shadowless source the one-dream
  picture still puts it elsewhere. (The shadows came from a second lamp of the factory scene, now also switched off.)
- **The unifying dream does little** (it changes the picture 0.02): at 25 % of the steps it invents nothing, and
  mends nothing either. The parts still sit in their own light.
- **The rug** (a flat disc) is the weak tag: left nearly white below 100 % in claymation.
- **The gnome alone** (every other tag at 25 %): the same shape of result; outside him 0.006 to 0.009.
- About 36 s a view (8 tag dreams and the unifying one).

**To do to make it a dial:** even it out as the dream weight was (the 25 to 75 % steps need more of the schedule, or
a blurred guide), and give the unifying dream more weight inside the tags' edges only.

Files: `results/dreamer_tag_weight_board.jpg`, `results/tag_weight_results.json`. `--tag-weight` and `--depths` in
`comfy/tagged_scene_round_trip.py`. One run, 39 pictures.

### Tag dream weight, evened out; and the light pass: one dream light on everything in its place

💡 **Overview.** Two follow-ups. The maintainer named the control "tag dream weight" (the name used from here on),
and its first ladder looked the same from 25 to 75 %, so it is evened out. And the unifying dream that did nothing
is replaced by a light pass: one edit of the whole picture that puts one light on everything, each thing staying in
its place, once as even daylight and once as a dream light (night, firelight). Both now work. The ladder has four
different steps, and the light pass turns the patchwork of tag dreams into one lit picture without moving anything.

**Tag dream weight, evened out** (scene dream weight held at 75 %)

| Tag dream weight | The part starts from | Sees as guide | Seen |
|---|---|---|---|
| 25 % | the picture as it is | the picture | tidy, every outline kept |
| 50 % | nothing | the picture | parts redrawn in place, the fireplace grows stones |
| 75 % | nothing | the picture, a little blurred | stylised: shapes lean, stones bulge |
| 100 % | nothing | the picture, blurred | redrawn with character: the gnome's head, eyes and hat change |

**The light pass** (change it makes to the picture: 0.10 to 0.18; the old unifying dream made 0.02)

- **Even daylight:** shadows of the things fall on floor and walls, the parts sit in one light. This is the pass to
  run after tag dreams by default.
- **Dream light (night, firelight):** the fire glows and lights the room, corners go blue, everything stays where it
  is at every tag dream weight.
- **How:** an edit with the picture as guide, starting from nothing (the way the lit dream kept its drawing), not a
  low-weight start from the picture.
- **What it also does:** it repaints what no tag covers (the backdrop becomes paper or a wall; once a window was
  added at the left edge), and strong light shifts colours (the red hat goes dark in the claymation night).
  It should be held to the tags' union, and colour shift is what a delight step would later have to undo.

Files: `results/dreamer_tag_dream_weight_and_light_board.jpg`, `results/tag_dream_weight_and_light_results.json`.
One run, 39 pictures, about 36 s for the tags of one view and 4 s for a light pass.

The controls are drafted in `_misc/plan_dreamer_controls.md` (📝 Draft).

### Light from the scene's own lamps: told in words written from the lamps, and shown as a lit view

🔥 **Overview.** The light pass worked from a description ("night, firelight"). The maintainer asked for the same
from the scene's lamps, with the lit source as a reference column. The scene got two lamps (a warm one in the
fireplace, a weak cool one high from the left), the view was rendered under them as a grey model, and the light pass
ran two ways: with a sentence written by script from the lamps' data, and with the lit grey view as a second picture.
The sentence works: fire in the fireplace, cool light from above left, a dark room, everything in its place. The
picture does not: the dream takes the grey of the model, not its light.

| Light from the scene | What the dream got | Layout |
|---|---|---|
| **In words**, written from each lamp's colour, strength, kind and place ("a strong warm orange lamp burns in the fireplace, low down…; a weak cool blue light falls from the left, high above…") | the right lamps in the right places and colours, in all three looks | held at every tag dream weight |
| **Shown**: the lit grey view as a second picture | a greyed, paler painting with faint hints of the light; not the lamps | held |

- **So lamps reach the dream as words.** The sentence needs the lamp's colour, whether it is the main light, where it
  is seen from the camera (left, right, above, low), and the tagged thing it sits in ("in the fireplace").
- **Not carried:** exact shadow shapes. In the lit view the chair throws a large shadow on the left wall and the wall
  is flooded warm; the dream lights the room its own way around the same lamps.
- **Colour shift again:** under the dark, warm light the red hat goes dull or blue at high tag dream weights.
- The table is moved left, clear of the gnome.

File: `results/dreamer_light_from_scene_board.jpg`. `scene_lamps` and `render_lit_to` in the viewport script; `say()`
in `comfy/tagged_runner.py`. One run, 36 pictures.

### Three dials as ladders: dream weight up to the full dream, tag bias, scene-light influence

🎚️ **Overview.** After the maintainer's decisions, three controls had only their two ends tested. This grid gives each
its steps between, in two looks (claymation, watercolour; the gouache/oil track is dropped). All three now behave as
sliders: each step is visibly between its neighbours, and the layout holds wherever it is supposed to.

| Dial | 0 % | Between | 100 % | How the steps are made |
|---|---|---|---|---|
| **Dream weight** | the viewport | tinted, painted, a full painting on the layout, then a directed dream with room to move | the **full dream**: no picture of the viewport at all, direction only, a composition of its own | 5, 6, 7 of 8 steps from the view; blurred view; no view |
| **Tag bias** (dream weight 75 %) | the dream's own picture: fireplace painted at the back left | the fireplace fades from the wrong place and grows in the right one | every tag in its place | the dream's own picture first; then each tag, inside its mask, pulls it back over 5, 6, 7 or all 8 steps with the grey model as guide |
| **Scene-light influence** (tag bias 100 %) | the direction's own light: a sunny morning | morning fades, the fire's glow and the blue dusk come in | the scene's lamps: night, fire in the fireplace, cool light from above left | the direction-lit picture first; then the lamps' sentence over 5, 6, 7 or all 8 steps |

- **Scene-light influence is an even slider:** change from the morning picture 0.11, 0.19, 0.27, 0.33 (claymation).
- **Tag bias is a real gradient** but uneven in claymation (0.09, 0.09, 0.13, 0.15 inside the tags): 25 and 50 % are close.
- **The full dream** keeps what the direction says (room, fireplace, gnome) and lays it out afresh.
- One dream of about a hundred failed on a dropped connection; its tag kept the picture it had.

Files: `results/dreamer_three_dials_board.jpg`, `results/three_dials_results.json`. `--dials` in `comfy/tagged_scene_round_trip.py`. One run, 30 pictures.

### The other dials: a seed per object, reference weight, and the world tag with two influences

🎲 **Overview.** The rest of the controls that had never been tested as dials, in the two looks. An object can keep or
change its own seed apart from the scene's. A reference picture arrives by weight. And the world tag (what stands
behind the set) works with two separate influences, one for the backdrop and one for the light the world gives.
All four work. The weak spots: strong light and strong references still shift an object's own colours, and the
watercolour references arrive more faintly than the claymation ones.

| Dial | What was done | Result |
|---|---|---|
| **The gnome's own seed** (scene seed kept) | only his dream repeated with 4 seeds | only he changes: inside him 0.13 to 0.25, outside 0.002 |
| **The scene's seed** (he keeps his own) | every other tag re-dreamt with 4 seeds | the room changes each time (0.07 to 0.08); he stays recognisably the same (0.05 to 0.09, against 0.13 to 0.25 when his own seed changes), not pixel for pixel: his surroundings differ |
| **Reference weight, world reference on the set** | 25, 50, 75, 100 % | claymation: walls turn towards the reference's teal step by step; at 100 % parts are redrawn. Watercolour: faint, lavender only in patches |
| **Reference weight, character sheet on the gnome** | the same | coat first (25 to 50 %), and now the hat too (75 to 100 % in claymation): at 100 % he starts from his grey model, so his own red no longer wins. Watercolour: coat arrives, hat only in part |
| **World tag, backdrop influence** | a starry night over hills behind the set | sky, stars, moon and hills come in step by step; the room is untouched |
| **World tag, world-light influence** | moonlight from that world on the room | the room goes blue step by step; the backdrop is untouched; both at 100 % sit together |

- **Decoupled, as asked:** backdrop without world light, world light without backdrop, or both.
- **Colour shift, third time:** under moonlight at 75 and 100 % the claymation gnome's red hat turns blue. Light
  passes need the objects' own colours protected (or a delight step that knows them).
- **The world tag's region** is simply "what no tag covers". It is repainted as a flat backdrop, not as a dome.

Files: `results/dreamer_seeds_and_reference_weight_board.jpg`, `results/dreamer_world_tag_board.jpg`,
`results/seeds_reference_world_results.json`. `--others` in `comfy/tagged_scene_round_trip.py`. One run, 56 pictures.

### The dreams in the viewport, and the gnome put back by depth

🖥️ **Overview.** Two things the maintainer asked for. First, a fault: a gnome dreamt strongly lost his place in depth,
because the whole region he was dreamt in was pasted back, chair and all. He is now put back by depth. Second: what
does all this look like *in the interface*? Every control is shown on one watercolour scene inside a real
Bforartists window, the dream lying in the viewport through the camera and a panel of the drafted controls beside
it, as a grid of frames and as a full-screen video. The panel is a mock-up: the pictures are real spike results made
beforehand, and the sliders are not wired to anything.

**Put back by depth** (`results/dreamer_depth_put_back_before_after.jpg`)

| Own dream weight | New outline against his mask (overlap / size) | Of the region he was dreamt in, left as it was behind him |
|---|---|---|
| 25 % | 0.93 / 0.96 | 2,053 of 41,685 px |
| 50 % | 0.89 / 0.95 | 7,587 of 48,004 |
| 75 % | 0.82 / 1.07 | 16,232 of 60,826 |
| 100 % | 0.68 / 1.48 | 27,157 of 84,810 |

- **The cause:** to let him outgrow his outline he is dreamt in a grown region, which may run over what stands behind
  him (the chair). The dream repaints everything in that region; pasting it all back changed the chair or drew it in
  front of him.
- **The fix:** his outline is read back from the dream; only that outline (and where he stood) is taken, laid over
  what is behind him. What stands in front (the table) is never dreamt and stays on top. The rest of the region
  keeps the picture it had: up to a third of it at 100 %, which the dream had changed by about 0.1.
- **His own seed at 100 %** now gives four different gnomes (size 1.4 to 1.8 of his mask) with the room unmoved.
- Still by segmenter: the outline is found by the word "gnome" in the dreamt picture. A thing the segmenter cannot
  name would need another way.

**In the viewport** (`results/dreamer_in_viewport_grid.jpg`, `results/dreamer_in_the_viewport.mp4`, 57 s)

- A real Bforartists 5.3.1 window at 1920 x 1000: the half-blocked scene, the dream as the camera's background
  image at full strength, and a "Dreamer (mock-up)" tab in the sidebar with the controls in four boxes (Scene, Tag,
  Object, World); the control each frame is about is marked.
- 39 frames: dream weight (6), tag bias (5), the gnome's own dream weight (5) and seed (4), scene-light influence (5),
  reference weight (5), world backdrop (4), world light (5).
- At dream weight 0 % the frame is the viewport itself, with no picture.

`interface` in the viewport script's manifest; `put_back_by_depth()` and `--gnome-fix` in
`comfy/tagged_scene_round_trip.py`; `comfy/make_viewport_video.py`. One run each (a first interface run stopped on
a mistake of mine in the script).

### Test 2c: super-stylised props in 3D, at delight 0, 50 and 100 (ink wash with bleed, Fauvist impasto)

![Test 2c board](results/dreamer_stylised_props_board.jpg)

**What and why.** The maintainer's test 2c: how far does a strong look go into 3D, how is it delit, and how does it
look with and without delighting? Two looks he named: a watercolour ink wash with much bleed, and a Fauvist oil in
scraped impasto with rough expressive strokes. Three props from the half-finished room: the blockout gnome and the
CC0 armchair and round table.

**How.** Each prop is cut from the shadowless view by its scene mask, dreamt alone and whole in the look on white
(outline free to be redrawn), and its outline read back (BiRefNet). Three versions of that painting: as painted
(delight 0), delit (the flat repaint gives the broad colour, the painting keeps its fine drawing; delight 100) and
the linear half-way mix (delight 50). One splat each (131,072 Gaussians), placed where the prop stood, shown with
its own colour and under two lamp setups.

**What came out** (one run, one seed; 18 splats, about 175 s a look for pictures and splats).

| Question | Ink wash with bleed | Fauvist impasto |
|---|---|---|
| Does the look reach 3D? | Partly. Washes, blooms and pooled pigment sit on the surfaces. Drips that hang from the chair and table became geometry. | Yes, strongly. Raw colour patches and stroke direction sit on the surfaces and wrap round the form. |
| What is lost on the way? | The bleed past the outline: spatter, the stained paper and the feathered edge are cut with the background. The thing gets a hard edge. | The ridges: impasto relief is only painted, the surface is smooth. A palette knife was dreamt lying on the table (the words leaked into the subject). |
| Delight 100 | Ink pools fade (table keeps 0.67 of its brightness variation); the chair drifts green (colour variation 1.61 of the painting: a hue shift, not a gain). | The arbitrary colour is "corrected": the gnome's blue and yellow beard turns cream, his green coat red. The look is the casualty. |
| Delight 50 | Softer, still reads as wash. | Reads as a faded print of the painting. |
| Relit at delight 0 | Holds. Real lamps shade it and cast shadows; little painted light fights them. | Holds. Painted white highlights stay put when the lamp moves, but read as paint. |

Placing: outline overlap of the placed splats with their pictures 0.66 to 0.79. The dreamt gnome overlaps the
blockout gnome's outline by 0.67 to 0.72, the finished props by 0.91 to 0.96: a blockout leaves more room to redraw.

**Reading.** For a look this strong, painted light is a small part of what the painting holds, and the delighting
step cannot tell a Fauve's arbitrary colour or an ink pool from light, so it removes the look. Delight 0 relit is
the best of the three here. The delight dial is therefore worth having per look, with a low default for painterly
looks. What bleeds past the outline needs another carrier than the thing's own splat.

Files: `comfy/stylised_props_round_trip.py`, `comfy/stylised_runner.py`, `hide_prefixes` in the viewport script's
manifest; numbers in `results/dreamer_stylised_props_results.json`.

### Test 2c, second round: a refined delighting, and a look taken from a reference picture

![Refined delighting board](results/dreamer_stylised_props_refined_delight_board.jpg)

**What and why.** The maintainer saw that delighting removed the paint speckles and made the splats' self shadows
fuzzier, and asked for the delighting to be matured a little, plus one more look taken from a picture he supplied
(an expressive portrait in flung acrylic, splashes and drips; the picture itself is not kept in this repository).

**How.** The first delighting rebuilt the picture from the flat repaint's broad colour times the painting's fine
*brightness*, so speckles of another hue and the painter's colour were thrown away. The refined one takes only a
broad brightness gain from the flat repaint (48 px, held between 0.5 and 2) and applies it to the painting itself:
every speckle and every hue stays. The new look ("splash") is dreamt with the reference as a second picture, only
its way of painting asked for. A fifth version keeps every non-white pixel as part of the thing (spatter kept).

**What came out** (one run, one seed).

| Measure (inside the thing, against the painting) | First delight 100 | Refined 50 | Refined 100 |
|---|---|---|---|
| Speckle kept (detail finer than about 6 px), nine props | 0.72 to 0.95 | 0.99 to 1.15 | 1.01 to 1.33 |
| Colour moved (mean, linear) | 0.09 to 0.17 | 0.02 to 0.04 | 0.04 to 0.08 |
| Faint Gaussians (opacity under 0.3) in the splash splats | 9.7 to 14.6 % | 5.6 to 6.2 % | 5.3 to 6.7 % (as painted 4.5 to 6.5 %) |

- The refined delighting keeps the look: the Fauve gnome keeps his blue and yellow beard and green coat, the ink
  wash keeps its pools, the splash keeps its colour.
- It removes little: broad shading left is 0.56 to 0.86 on chairs and tables but 1.17 to 1.68 on the gnomes, where
  the flat repaint changed whole regions (so the gain follows a repaint, not light). It is a gentle evening, not a
  true delight.
- The first delighting gives splats with more faint Gaussians in 7 of 9 cases across both runs, which fits the
  fuzzier self shadows the maintainer saw. Not shown to be the cause: an earlier test of removing faint Gaussians
  did not change the shadows.
- On the splash look the first delighting failed outright: the gnome's splat came out wrong and was misplaced.
- The splash look reaches 3D on the surfaces. The spatter round the thing was kept by the outline reader even
  without the extra version; in 3D it becomes a flat sheet behind the thing, right from the dream's camera only.

Hands-on files (on the maintainer's D: drive, `build/dreamer_spike/hands_on/`):
`dreamer_test_2c_ink_wash_and_fauve.blend` (10 scenes) and `dreamer_test_2c_splash_from_reference.blend` (7 scenes),
a scene per look, version and light setup, with the blockout as wires.

Files: `comfy/stylised_props_round_trip.py` (`--reference`, `PLAN`, `ply_stats`), `comfy/stylised_runner.py`,
`comfy/stylised_hands_on_runner.py`.

### Test 2c, third round: claymation, where the dream holds real studio light

![Claymation board](results/dreamer_stylised_props_claymation_board.jpg)

**What and why.** The maintainer asked for the refined delighting on claymation. Unlike the painted looks, a clay
dream is a photograph of a puppet: it holds real soft light and contact shading, so it shows what each delighting
removes.

**What came out** (one run, one seed; gnome, chair, table).

| | First delight 100 | Refined 50 | Refined 100 |
|---|---|---|---|
| Broad shading left (1 = as dreamt) | 1.31 / 0.94 / 0.21 | 1.10 / 0.92 / 0.87 | 1.22 / 0.99 / 0.78 |
| Colour moved | 0.07 | 0.02 | 0.04 to 0.05 |
| Speckle kept | 1.09 to 1.49 | 1.08 to 1.23 | 1.16 to 1.48 |

- The first delighting does remove light where it is plain (the table top, the chair's shaded back) but repaints
  colour on the way: the chair loses its blue patches and turns orange, the table pales.
- The refined delighting keeps the clay's colour and marks, and leaves most of the light in: the chair's back stays
  dark. Under the side lamp the three versions of the gnome are hard to tell apart.
- All twelve clay splats are solid (faint Gaussians 0 to 1.3 %), against 4 to 15 % for the splash look: the faint
  share follows the look more than the delighting.

**Reading.** Two halves exist, not yet one tool: the first takes light and colour together, the refined takes
neither. The next refinement to try is the first delighting's brightness with the dream's own hue and fine detail
(a gain per pixel at a small radius, not 48 px), so shading goes and colour stays.

Hands-on file: `dreamer_test_2c_claymation.blend` (5 scenes) on the maintainer's D: drive.

### Tests 2a and 2b: a dream on an existing 3D object, by weight

![Claymation](results/dreamer_existing_props_clay_board.jpg)
![Splash](results/dreamer_existing_props_splash_board.jpg)

**What and why.** The maintainer's tests 2a (dream onto an existing object: new textures) and 2b (existing object to a
dreamt splat, delit, relit), both by weight. Props: the CC0 armchair and round table, finished models. Looks:
claymation and the splash look from his reference picture.

**How.** Each prop is rendered alone, close, without shadows, with a see-through surround (`prop_views`: colour and
mask in one picture, camera recorded). Weight 25, 50, 75, 100 = the dream starts from that picture at step 3, 2, 1,
0 of 8. **2a:** the dream is held inside the prop's outline, and the picture is thrown back onto a copy of the
prop's own mesh from the same camera (`projections`: a UV Project modifier and an image material). **2b:** the dream
is free to redraw the outline, is delit with the broad brightness gain, and becomes a splat placed where the prop
stood. Weight 0 in 2b is the prop's own picture as a splat.

**What came out** (one run, one seed; 16 textures, 18 splats, about 140 s a prop and look).

| | 2a: texture on the mesh | 2b: dreamt splat |
|---|---|---|
| The weight ladder | Even. Colour change inside the outline rises 0.03-0.10 at 25 % to 0.13-0.16 at 100 %; outside it stays at noise (0.01). | Even to 75 %. At 100 % the claymation dream rephotographs the prop (studio backdrop, the patchwork chair becomes plain leather): a jump in kind. |
| The outline | Held, by construction. | Overlap with the prop 0.95-1.00 at 25 %, 0.85-0.94 at 100 % in clay; the splash look bursts it: 0.72 (chair) and 0.47 (table) at 100 %. |
| In 3D | Sits on the mesh exactly from the dream's side; real geometry, real shadows, stays a mesh. | Relights and casts shadows. Placed overlap 0.61-0.75, falling to 0.41-0.50 for splash at 75-100 % where spatter becomes flat sheets. |
| Oddities | Splash on the table at 25 % did nothing (change 0.008). | The existing prop itself makes a fair splat (weight 0). |

**Not shown.** The second 2a camera was aimed badly by me: the chair is out of frame, so how the thrown texture
smears on the far side is only seen on the table top. Displacement or a remodel (the other half of 2a) was not tried.

**Reading.** 2a is the cheap, exact route while the shape stays: one dream is one side's texture, so a whole prop
needs several sides or a bake. 2b is the route once the shape should change; for looks that throw paint, hold the
weight at or under 75 %, or the outline and the placing go.

Hands-on file: `dreamer_test_2a_2b_existing_props.blend` (18 scenes) on the maintainer's D: drive.
Files: `comfy/existing_object_round_trip.py`, `comfy/existing_object_runner.py`, `prop_views` and `projections` in
the viewport script's manifest; numbers in `results/dreamer_existing_props_results.json`.

### Test 2a from all sides: four dreams thrown onto the mesh, blended by facing, and baked

![Four sides and the bake](results/dreamer_four_sides_bake_board.jpg)

**What and why.** One dream is one side's texture: thrown from the front only, the far side of a prop gets the front
picture pushed through it. The maintainer asked for the far side and a bake.

**How.** Each prop is rendered alone from four sides a quarter turn apart. The front is dreamt at weight 75 %, held
in the outline. Each other side is dreamt the same way with the front dream as a second picture, asked to be the
same remade object seen from that side. On the mesh every picture is thrown from its own camera (one UV Project
modifier and UV layer a side); a surface takes the side that faces it most squarely (facing to the fourth power,
in the material). That material is then baked (Cycles, diffuse colour) into one 1024 texture on the prop's own UV
map, and a clean copy of the prop carries only that texture.

**What came out** (one run, one seed; chair and table, claymation and splash; about 29 s of dreams a prop and look).

- The prop is covered all round, and the look reads as one object: the sides' mean colour sits 0.01 to 0.04 from the
  front's.
- The bake worked on all six meshes and looks the same as the thrown material. The result is an ordinary textured
  mesh: no dream cameras, no modifiers.
- The other sides are not truly that side: with the front dream as a guide, the back's dream painted a front-like
  seat inside the back's outline. On the mesh it reads as patchwork, but patterns do not carry round, and where two
  sides disagree the blend shows a soft double image.
- Facing alone does not know what is hidden: a surface behind another one (the far arm, under the seat) still takes
  the picture of the side it faces.
- The round table is the easy case and is clean all round.

**Reading.** Several sides and a bake turn 2a into a finished, ordinary asset. Still to do for patterns that carry
round: dream each next side over a render of what is already on the mesh, and leave hidden surfaces out of a throw.

Hands-on file: `dreamer_test_2a_four_sides_baked.blend` (7 scenes) on the maintainer's D: drive; the baked textures
are beside the run's work folder (`baked_<prop>_<look>_<n>.png`).
Files: `comfy/multi_side_texture_round_trip.py`, `comfy/multi_side_texture_runner.py`; `projections` with `sides`
and `bake_to` in the viewport script's manifest.

### Test 2a continued: sides that carry on from each other, hidden spots dreamt on the UV map, and a reshaping

![Continued sides, UV fill, reshaping](results/dreamer_continued_sides_uv_fill_reshape_board.jpg)

**What and why.** In the four-side bake each side was dreamt alone and filled its picture its own way. The
maintainer asked for sides that continue each other, for hidden spots dreamt directly on the UV map, and for a try
at reshaping the existing mesh by displacement. One prop (the chair), one look (claymation), weight 75 %.

**How.** The viewport script now also writes, for each side, where every pixel is in the scene (`position_to`), and
for the prop's own UV map where every texel is and which way it faces (`uv_position_to`, `uv_normal_to`). With
those a picture is carried from one camera to another in plain arithmetic, knowing what each camera really sees
(a point counts as seen if that camera's picture shows a point within 3 cm of it).
1. **Sides:** front first; each next side (quarter, three quarters, back) starts from what the finished sides
   already show of it, held, and only the rest is dreamt.
2. **UV map:** every texel takes the side that sees it and faces it best. Texels no camera saw are dreamt on the UV
   map itself, started from nearby seen colour, everything else held.
3. **Reshaping:** the depth of the front dream and of the plain front picture (MoGe, both fitted to the true depth)
   are subtracted; the mesh points the front camera sees move along its line of sight by that much.

**What came out** (one run, one seed; dreams 31 s, UV 12 s, depth 2 s).

| Part | Result |
|---|---|
| Sides carried on | Works. 40 %, 19 % and 48 % of the second, third and last side came over from finished sides, and the patches now continue round the chair. Hidden parts are no longer painted through. |
| UV map | Four cameras see 85 % of the chair's texels; 15 % are seen by none (deep in the seat, between arm and cushion, underside). |
| Unseen texels dreamt on the UV map | Works mechanically and leaves no bare spots. In this run the dream stayed close to the spread colour it started from: no better than spreading neighbours in, no worse. |
| Reshaping by estimated depth | Not usable as it stands. The estimator is 3.5 cm off the true depth (rms) while dream and source differ by 2.5 cm: the signal is under the noise. At its own size the change is barely visible; three times as far it tears the legs. The chair has 3,758 points, too few for relief. |

**Reading.** Carrying pictures between cameras with the scene's own positions is the piece that makes several sides
one texture; it belongs in the design. Dreaming on the UV map is a sound way to close what cameras cannot reach;
its quality wants a flat-texture-aware model or more sides (top, underside). Reshaping should not come from an
estimated depth of one view: a height map made from the finished texture (Comfy's Tatami turns a flat texture into
base colour, normal, height, roughness and ambient occlusion, Apache 2.0; not installed here, not tested on a UV
sheet) applied along the normals of a subdivided mesh is the route to try.

Hands-on file: `dreamer_test_2a_continued_sides_uv_fill_reshape.blend` (5 scenes) on the maintainer's D: drive.
Files: `comfy/continued_sides_round_trip.py`, `comfy/continued_sides_runner.py`; `position_to`, `uv_position_to`,
`uv_normal_to` in `prop_views`, `uv_image` and `displace` in `projections` (viewport script).

### Test 2a with the texture as the carrier: six tilted cameras, a checked stencil, the rest dreamt on the UV map

![Six angles, stencil bake](results/dreamer_six_angles_stencil_bake_board.jpg)

**What and why.** The maintainer's procedure: capture an angle, dream on it, write it to the texture, next angle;
six cameras tilted 45 degrees; then dream what was not written on the UV map, with the stencil's remainder as the
mask. He also saw pictures from other angles showing behind the chair and suspected the occlusion of the stencil.

**The stencil, checked** (`occlusion_check_poke.py`: 12,000 texels against true rays cast at the mesh, per camera).

| Stencil | Painted texels that are really hidden |
|---|---|
| "a point within 3 cm shows in the camera's position picture" (the run before) | 3.1 to 8.3 % |
| the same at 1 cm | 1.2 to 3.0 % |
| "the camera's pixel shows this very texel" (UV pass, within 3 texels) | 0.15 to 0.25 % |

He was right: the 3 cm rule let a band along every edge take the colour of what stood in front. The chair's UV map
itself is clean (no texel is shared by two places). The same-texel stencil is used from here on.

**How.** Three cameras above and three below, 45 degrees, lit by a lamp at the camera (`headlight`). For each:
the capture shows the texture so far (pixel to texel through the UV pass), only the plain part is dreamt, and the
dream is written through the stencil, each texel once, by the first camera that faces it squarely (0.3); texels
seen only at a slant take the camera that faced them best.

**What came out** (one run, one seed; chair, claymation, weight 75 %; angles 45 s, UV 10 s).

- The machinery holds: the texture is 50 % finished after the first camera, 89 % after six, 90 % with slanted
  texels; 10 % is reached by no camera (15 % with four level cameras) and is dreamt on the UV map.
- The picture is worse than the run before, for two reasons of this run's own making. The lamp at the camera left
  the captures very dark, and the dream followed: a dark chair with one orange seat instead of the patchwork. And
  steep views from above and below are unusual pictures of a chair: the dreams there are weak, and since a texel
  is written once and held, a disagreement between two angles stays as a hard edge (the back is half orange,
  half dark).

**Reading.** The stencil and the texture-as-carrier loop are right and measured. The cameras and the capture light
are not: capture in the scene's ordinary light, keep a level ring for the faces people look at, and add one view
from above and one from below only for what the ring cannot reach.

Hands-on file: `dreamer_test_2a_six_angles_stencil_bake.blend` (3 scenes) on the maintainer's D: drive.
Files: `comfy/stencil_bake_round_trip.py`, `comfy/stencil_bake_runner.py`, `occlusion_check_poke.py`; `uv_to` and
`headlight` in `prop_views`.

### The same loop without a second picture: each angle dreams its own side

![Ring, no reference](results/dreamer_ring_no_reference_stencil_bake_board.jpg)

**What and why.** The maintainer found the fault in the later angles: given the first dream as a second picture, the
dream of a new angle copies that picture onto the chair instead of making the look for the new side. Here later
angles get no second picture: only the capture with the texture so far, and words. Cameras: a level ring of four
in ordinary light, then one from above and one from below (its own lamp).

**What came out** (one run, one seed; chair, claymation, weight 75 %; angles 32 s, UV 10 s).

- He was right. Each side now has its own patchwork, made for that view, and it joins the finished parts at their
  edges. The back is no longer a copy of the front.
- The texture is 39 % finished after the front, 73 % after the ring, 89 % with the view from above, 92 % with all
  six and slanted texels; 8 % is reached by no camera and dreamt on the UV map.
- New fault: without the second picture the dream sometimes leaves a plain part plain. Part of the seat and of the
  inner back stayed white or grey through the quarter turn and the view from above, and since a texel is written
  once, that white is in the texture.

**Reading.** No second picture for later angles. What still has to be solved is telling the dream that every plain
part must be remade (a texel should only count as finished if its dream really changed it), or giving it the look
turned to the new angle. A model that turns a picture to a named camera angle (Qwen Image Edit 2511 with its
multiple-angles LoRA; both are already on the maintainer's PC, licences unread) is the candidate for the latter.

Hands-on file: `dreamer_test_2a_ring_no_reference_stencil_bake.blend` (3 scenes) on the maintainer's D: drive.

### For the record, from the maintainer (2027-01-02), on dream to mesh

- **The albedo that gets built needs a delight**, as was done for the splats: the texture written from the dreams
  should hold colour, not the dream's light.
- **Each angle is now its own in the look**, but **blank areas on new camera angles still do not work**: parts stay
  plain.
- **The texture on the areas no camera hit worked out quite nicely** (the dream on the UV map through the
  stencil's remainder).
- His question: a multi-view system or template from ComfyUI instead of one dream an angle?

**Candidate found, not installed, not tested:** ComfyUI's UltraTex template ("UltraTex: Texture a 3D Model").
Per Comfy's documentation it textures an untextured mesh from one reference image: it renders the mesh from six
views, paints albedo in one pass and metallic/roughness in another, bakes both onto the mesh's UVs and saves a PBR
GLB. It runs on FLUX.2 klein base 9B with UltraTex LoRAs and its own VAE, and needs ComfyUI 0.46.0 or newer. It
would replace the angle-by-angle loop with views painted together, and gives an albedo directly. Licences of the
9B model and the LoRAs are unread. Source: https://docs.comfy.org/tutorials/3d/ultratex

**UltraTex, checked on 2027-01-02 (nothing downloaded).** Per Comfy's tutorial the shipped graph needs 13.16 GB of
files (klein base 9B int8 9.44 GB, a distillation LoRA 1.96 GB, two UltraTex LoRAs 478 MB each, its VAE 336 MB, an
empty-prompt file 25 MB, BiRefNet 444 MB), ComfyUI 0.46.0 or newer and template pack 0.11.115 or newer, and a mesh
that already has UVs. The maintainer's ComfyUI is 0.37.2 with template pack 0.11.69, so it would need an update or
a second copy. **The model weights carry the FLUX Non-Commercial License**: usable to learn from, not as a backend
to ship. The klein 4B this spike uses is a different model; its licence is still unread here.

### View to dream while the camera moves: timings, a dream pushed along, and a settling effect

Film: `results/dreamer_orbit_redream.mp4` (every picture real, every wait the measured one; the interaction staged).
Sheet: ![Orbit sheet](results/dreamer_orbit_redream_sheet.jpg) (rows: plain view, quick dream, full dream, last
dream pushed along, dream grown from it; columns: stops 0, 1, 2, 6, 11, 12).

**What and why.** The maintainer asked how the dream could behave while the viewport camera moves: drawn at low
resolution, settling after a move, fast enough to orbit, or with a graceful unsettle and settle made of the
picture's own pixels. The view-to-dream plan is shelved; this is one recorded poke for that record.

**How.** The room (blockout gnome, CC0 chair and table), 13 camera stops 4 degrees apart. Per stop: the plain view
and where each pixel is in the scene (`render_blockout_views` with `position_to`); a quick dream (512 px, 4 steps);
a full dream (1024 px, 8 steps); the last stop's dream pushed into this camera with those positions; a dream
started from the pushed picture at step 3 of 8.

**What came out** (one run, RTX 4090, klein 4B fp8).

| | Time |
|---|---|
| Quick dream, 512 px, 4 steps | 0.71 s (about 1.4 a second) |
| Full dream, 1024 px, 8 steps | 4.49 s |
| Dream grown from the pushed picture | 3.25 s |
| Pushing the last dream to a new camera (plain arithmetic on the CPU) | 0.09 s |

- Not real time. A redream cannot follow an orbit frame by frame.
- Pushing the last dream along is near instant and keeps 94 % of the picture at a 4 degree step (6 % is newly
  seen). It ghosts at outlines: a dream paints a thing a little larger than its geometry, so its paint is carried
  onto the wall behind it.
- Growing each stop out of the last does not steady the picture: it changes 9.3 % a stop against 7.6 % for stops
  dreamt on their own, and it drifts (ghosts pile up, shelves and books appear by the twelfth stop).
- The quick and the full dream do not agree with each other (other colours, other furniture), so going from one to
  the other is a jump, not a sharpening.
- Swirling the picture's own pixels along a curling flow is a picture effect that needs no dreaming; it covers the
  wait and the jump.

**Reading.** What fits these numbers: show the pushed dream while the camera moves, unsettle it with the swirl,
bring in a dream on stopping, settle. Open: a quick dream that is the full dream's first steps (so it sharpens
instead of jumping), pushing only what lies inside each thing's own outline, and never chaining more than one push.

**Second cut, after the maintainer's notes** (the swirl felt generic; he asked for pixels that stick to the scene like
a volume as the camera pushes through, and whether the forming picture can be previewed).

![The dream forming](results/dreamer_orbit_forming_steps.jpg)

- **The dream as a volume of pixels.** Every pixel of the last dream is placed at its own point in the scene and
  the points are drawn from wherever the camera is, between stops too (16 degrees in one push). Gaps open where the
  new camera sees what the old one did not, and the frame before trails in them. No dreaming: it can run every
  frame. This replaces the swirl in the film.
- **The dream forming.** The full dream was run again and stopped after each step, keeping its own guess of the
  finished picture (same seed: the very pictures it passes through). The first guess can be on screen 0.9 s after
  stopping, then one about every half second, the finished dream at 4.5 s. Unlike the separate quick dream, each
  guess agrees with the finished picture and sharpens into it: this answers rule 70.
- ComfyUI can send such previews while a job runs; here they were made by re-running, which gives them in full
  quality but costs extra and is not how a live tool would get them.

**Third cut, after the maintainer's notes** (make the sticky pixels about 4 px and deliberate; marry them with the
part being dreamt, while the camera moves and not only on settling; pixels of a dream left half-made should stay
where they were in 3D and fade).

The film's main take is now one continuous shot, every layer drawn as 4 px pixels placed in the scene:
- moving: the last dream's pixels stick to the scene and thin out; under them the plain view of the current
  camera shows at once, dim (needs no dreaming);
- resting: a dream starts, and each of its guesses (after 0.9 s, then about every half second) is added as a new
  layer of pixels while the layers under it fade;
- moving on before the dream is done: the half-made pixels stay where they were in the scene and fade over 1.4 s;
- settled: the big pixels sharpen into the finished picture.
Staged from real guesses at four stops (4, 6, 8, 10) and the measured arrival times. Not tested: a dream that
keeps running while the camera moves (here a dream belongs to the stop it started at).

Files: `comfy/orbit_redream_round_trip.py` (`stop_after`), `comfy/orbit_redream_runner.py`,
`comfy/forming_steps_runner.py`, `comfy/make_orbit_video.py`.

### Test 2a with the views painted together: four sides on one sheet, one dream (klein 4B, nothing new installed)

![Four sides on one sheet](results/dreamer_four_sides_on_one_sheet_board.jpg)

**What and why.** Multi-view texture tools paint all views together with a trained add-on. The maintainer asked for
the faster local try: the same idea with the model already in use and no add-on. The four ring captures of the
chair go on one 2 x 2 sheet and are dreamt once; compared with each side dreamt on its own. Claymation, weight 75 %.

**What came out** (one run, one seed).

| | Each side on its own | One sheet | Sheet, each side sharpened |
|---|---|---|---|
| Time | 21 s (4 dreams) | 4.6 s (1 dream) | 12 s more |
| The look across sides | four different chairs (patchwork, striped, brick red, red with blobs) | one chair: the same grey-green cloth with coloured clay shapes on every side | the same, crisper |
| Two sides disagree on a texel both see squarely (mean, linear) | 0.164 | 0.154 | 0.166 |
| Blank parts | none | none | none |

- Painted together, the sides agree on **what the chair is made of**: that is the gain, and it is plain to see.
- They do not agree on **where each mark sits**: by the numbers the sheet is hardly better than four separate
  dreams, and a seam shows where two sides meet on the back.
- No part is left plain: the fault of the angle-by-angle loop does not occur.
- Each view is only 512 px on the sheet; sharpening each cell from the sheet's answer keeps the look.
- Four level sides write 81 % of the texture (19 % reached by none; the UV-map dream closes it).

**Reading.** The sheet is the fast way to one look on all sides, and the cheapest step in this direction. Marks
that sit in the same place from every side are what the trained add-ons of the multi-view tools buy; without one,
the way to get them is to write the best-facing side to the texture and dream the seams again on the UV map.

Hands-on file: `dreamer_test_2a_four_sides_on_one_sheet.blend` (5 scenes) on the maintainer's D: drive.
Files: `comfy/grid_views_round_trip.py`, `comfy/grid_views_runner.py`.

### The seams kept as a mask and dreamt again, through cameras that look at them

![Seams dreamt again](results/dreamer_seams_dreamt_again_board.jpg)

**What and why.** The maintainer's idea once the camera system worked and the seam became the problem: keep the
seam as a mask and mend it like the unreached parts, with new dreamt paint. Run on the four-sides-on-one-sheet
texture of the chair.

**How.** The seam is every written texel within 9 texels of a place where the writing side changes (a mask on the
UV map). Four more cameras stand half way between the ring's and look straight at the seams. Each captures the
chair with the texture so far; the seam, seen through that camera, is dreamt again from step 2 of 8 with all else
held; only seam texels are written back, through the stencil. The unreached parts are then dreamt on the UV map.

**What came out** (one run, one seed; 22 s for the four seam dreams).

- The mask is right: it draws the lines one sees on the chair, and 96 % of it could be reached by the four cameras.
  It is 32 % of the texture at this width, because small parts (legs, frame) change side often.
- The colour step across the line halves: 0.130 before, 0.067 after (two neighbouring texels elsewhere differ by
  0.009).
- To the eye the seams are softer but still there. A narrow band dreamt late can smooth a line; it cannot make two
  halves that were painted differently into one: a clay shape cut by the seam stays cut, and the cloth stays
  lighter on one side.

**Reading.** The mask and the cameras-on-the-seam loop work and cost little. What to change next is the dream
inside the mask, not the mechanism: a wider band, an earlier start (more freedom), and leaving whole cut shapes
inside the mask so that they are remade whole.

Hands-on file: `dreamer_test_2a_seams_dreamt_again.blend` (3 scenes) on the maintainer's D: drive.
Files: `comfy/seam_blend_round_trip.py`, `comfy/seam_blend_runner.py`.

**Maintainer's note on the pixel volume (2027-01-02):** the further a dream has progressed, the finer its pixels
could be drawn (large pixels for the first guess, small for the last). Not built; the film's present form is good
enough for now.

### The joined delighting: the repaint's brightness at a small radius, on the dream's own hue

![Joined delighting](results/dreamer_joined_delight_board.jpg)

**What and why.** Two halves of a delight existed: the first takes light and colour together, the refined takes
neither. The joined one takes the flat repaint's brightness at a small radius (8 px, so shading and contact
shadows should go) and applies it to the dream itself, so hue and detail finer than that stay. Where the repaint
changed a colour and not only its light (its hue differs from the dream's), its brightness is not trusted and the
broad gain of the refined delighting is used there.

**What came out** (one run, one seed; claymation and splash; gnome, chair, table).

| Shading between 8 and 48 px left (1 = as dreamt) | Refined 100 | Joined 100 |
|---|---|---|
| Clay chair | 0.96 | 0.86 |
| Clay table | 0.99 | 0.79 |
| Clay gnome | 1.00 | 0.99 |
| Splash, all three | 0.50 to 0.53 | 0.50 to 0.55 |

- Colour moves as little as with the refined delighting (0.05 to 0.09) and the speckle stays (1.0 to 1.4).
- On clay it removes 14 to 21 % more of the mid-scale shading on chair and table, nothing on the gnome. To the eye
  the joined and the refined versions are hard to tell apart, unlit and relit.
- On splash it equals the refined one: the repaint is trusted on only 30 to 43 % of the surface there (60 to 67 %
  on clay), so most of it falls back.

**Reading.** A small step, not the delight. The limit is the repaint itself: where it can be trusted it changes
little, and where it changes much it cannot be trusted. A model made for the job (an albedo estimator) is the next
thing to try; see the Tatami base colour test below.

Files: `comfy/stylised_props_round_trip.py` (`j050`, `j100`, `--versions`, `--small`).

### Another model for sides that agree: the front dream turned by Qwen Image Edit 2511 (multiple-angles LoRA)

![Qwen turn](results/dreamer_qwen_turn_board.jpg)

**What and why.** The angles do not agree on what to paint. The maintainer asked to try another model. Qwen Image
Edit 2511 with its multiple-angles LoRA and a four-step LoRA were already on his PC (licences unread). Only a
camera phrase is sent; no node pack was installed.

**How.** The front dream of the chair (klein, claymation, weight 75 %) is turned to seven named angles (13 to 20 s
each). Two uses were tried: (a) each ring side is dreamt by klein as before, held in the mesh's outline, with the
matching turned picture as its guide; which turned picture belongs to which side is settled by laying outlines on
each other at one common size; (b) Qwen itself remakes each side from the plain capture and the front dream, no
angle names.

**What came out** (one run, one seed).

- **The turned pictures are one object.** The same patchwork chair from seven sides, patches and buttons carried
  round: the agreement every test before lacked.
- They are not on the mesh's outline and their angles sit about 20 degrees off this ring's cameras (the best
  matches were right, back-left and back, at 0.83 to 0.88 outline overlap), so they cannot be thrown onto the mesh
  as they are.
- (a) As guides they help: two sides that see a texel squarely disagree by 0.140, against 0.164 for sides dreamt
  on their own and 0.154 for the one-sheet dream. The best so far, but far from the turned pictures' own agreement:
  klein follows the guide's kind of surface and repaints the layout.
- (b) Does not work for writing to the mesh: Qwen turns and rescales the chair (outline overlap 0.53 to 0.73),
  so its pictures land off the surface (0.252).
- A first run matched the turned pictures to the wrong sides (outlines stretched to the same box all look alike)
  and gave no gain; the matching was redone at one common size.

**Reading.** A model that keeps an object the same from every side exists on this machine. What is missing is the
bridge from its free pictures to the mesh's exact outline. Ways to try: its pictures at the ring's true angles
(finer angle control), or as the start of a dream held to the outline at a low weight rather than as a second
picture.

### Tatami: material maps from a finished texture, and its base colour as a delight

![Tatami](results/dreamer_tatami_board.jpg)

**What and why.** Comfy's Tatami turns a texture into base colour, normal, height, roughness and ambient
occlusion (Apache 2.0 per Comfy). The maintainer asked for it to be installed.

**Installed** (2027-01-02, to the maintainer's Z models folder, 9.3 GB): five LoRAs (1.7 GB each), three Marigold
VAEs (254 MB each), three conditioning files. Comfy's page asks for ComfyUI 0.49; the maintainer's copy (version
file 0.37.2) already has the nodes it needs except the seamless-tiling ones, which a UV sheet does not want. It
runs on the Qwen-Image-Edit-2509 fp8 file already there, so the 20.5 GB int8 file was not fetched. The joining
of the nodes and the settings follow Comfy's published template (one step a map).

**What came out** (one run).

- Five maps in 5 to 9 s each. On the chair, roughness, normal and ambient occlusion give the surface a response
  to light that a colour texture alone does not have. Relief from the height map (mesh divided three times, 2 cm)
  shows, and opens cracks along UV seams.
- The texture it read was the weakest of this run (the one written from Qwen's off-outline sides), by a mistake
  in the run script; the maps show what Tatami does, not a finished chair.
- **As a delight on dream pictures** (six prop dreams, claymation and splash): the base colour map leaves 0.61 to
  0.77 of the broad shading, moves colour by 0.06 to 0.10 and keeps the look's colours; it softens fine detail
  (0.62 to 0.72 of the speckle kept). That is more light removed with the look kept than the refined (about 0.8
  to 1.2 left) or the joined delighting, at 6 s a picture. It was made for flat textures, not for pictures of
  things: a first reading only.

**Reading.** Tatami fills two gaps at once: the maps a texture needs to be a material, and a delight that is a
model's job rather than arithmetic. Next: its base colour as the delight before a splat is made, and its maps on
a texture that is worth it.

Hands-on file: `dreamer_test_2a_qwen_turn_and_tatami.blend` (scenes for each texture and for the maps) on the
maintainer's D: drive. Files: `comfy/qwen_turn_round_trip.py`, `comfy/tatami_round_trip.py`,
`comfy/qwen_turn_tatami_runner.py`; `pbr` in `projections` (viewport script).
