# 🧭 Dreamer spike: hand-off

**Status**: 📝 Draft — written 2027-01-01, while the spike is still running. Nothing here is product code.

**Overview.** This folder is a spike for the Dreamer: the artist blocks out a scene in the viewport, a "dream"
(an image model, through ComfyUI) paints it, and the dream is turned back into 3D things that can be lit and moved.
It was run as many small pokes on one machine. This page says where the spike stands today, which route held,
what failed and why, and where every record is. It is for whoever builds the real add-on next. Read this first,
then `alpha_notes_surroundings_from_a_dream.md` (the numbered rules), then the README section of the poke you need.

## 🗺️ Where everything is

| What | Where | Note |
|---|---|---|
| The log, one section per poke, with numbers | `README.md` (about 2,300 lines, in the order things happened) | later sections correct earlier ones; trust the later |
| Rules learned, numbered | `alpha_notes_surroundings_from_a_dream.md` | 26 rules by 2027-01-01 |
| Other people's work read for ideas, and the maintainer's ideas | `research_dream_to_3d.md` | includes: Kiri Engine's add-on is inspiration only |
| Boards (labelled pictures), videos, numbers | `results/` | one board per poke from "the stages" onwards |
| Image-server scripts | `comfy/*.py` | each one throwaway; `*_runner.py` = one whole run on the maintainer's PC |
| The viewport script | `gnome_dream_to_splats_poke.py` (driven by a manifest) | places, splices, recolours, lights, photographs, saves hands-on files |
| Blockouts as data | `manifests/*.json` | couch and lamp, potted plant, gnome room |
| Files to open and try | on the maintainer's PC only: `build/dreamer_spike/hands_on/*.blend` | bust, couch and lamp, potted plant, miniature gnome, gnome room; not in the repository |
| The pull request | #787 (`spike/dreamer`), unreviewed | its description links every board |

## ✅ The route that held (dream to 3D)

1. **Blockout** in the viewport, rendered through the dream camera.
2. **Unlit dream**: the blockout painted with soft light from every side asked for at the start. No "remove the
   shadows" edits afterwards (each one bleaches colour).
3. **Lit dream** as an *edit* of the unlit one (same drawing, new light). The scene's light goes in as words.
4. **Things by word** (the segmenter), each cut out; **each cut-out dreamt whole**, alone and large, with a sentence
   saying what it is, so what stood hidden is restored.
5. **One splat per thing** (TripoSplat, 131,072 Gaussians; about 21 s each with its flat repaint).
6. **Placed by the blockout**: the thing's foot on the known floor, fitted to its own cut-out; a set by the middle
   of the blockout it replaces.
7. **The back**: photograph the placed splat from behind, repaint the photograph, lay the colours back onto the
   same Gaussians. Never a second splat to be joined.
8. **Light**: a diffuse material on the splat (its own colour into a Diffuse BSDF), rendered mode, real lamps.
   Small lamps, 64 viewport samples, 4 shadow rays.

## 🎚️ The route that held (view to dream, pictures)

- **Dream weight** = start from the source picture and run only the last part of the steps. Artist's 25 / 50 / 75 /
  100 % = 5 / 6 / 7 / 8 of 8 steps: near-even steps. From a finished render the low weights are the useful ones.
- **Full weight is a directed dream with room to move**: from nothing, the view shown blurred, outlines may change, things may be added.
  25 to 75 % hold the view. Finished props hold at low weight; grey boxes are guessed and need a tag in words.
- **A thing's mask comes from the 3D scene** (a second render with everything else held out).
- **Per object / per set** = the same inside a mask / its inverse. The mask holds (change outside it 0.003 to 0.006).
- **A small thing is dreamt large and alone, then put back.** In its own small patch it breaks.
  Put back through the source's own mask: what was hidden stays hidden. The cut-out dreamt whole is for 3D only.
- **Styles** (claymation, cartoon, watercolour) hold the layout, in step and out of step.
- **A reference picture** (world reference, character sheet) as a second picture: palette and some manner arrive on the
  tagged part, light does not; a character's strongest own colours resist the sheet.

## ❌ What failed, so nobody repeats it

| Tried | Why it failed |
|---|---|
| Splicing splats made from several sides | the side dreams are different drawings; shells do not line up |
| A second picture of the painted front to guide a side dream | the model repeats the front |
| Repeated "remove every shadow" edits | each edit drifts and bleaches (fine drawing kept 0.93, 0.77, 0.65) |
| One lamp read from a dream | explains 40 to 80 % of the light; side and colour usable, depth not |
| Depth estimates on misty art; blends across cube-face joins | see the cube sections of the README |
| Cutting faint Gaussians, material shadow switches, to fix fuzzy shadows | no visible effect; the speckle is per-Gaussian tilt |
| A room's flat walls as a splat | the generator makes things, not rooms; walls come out thin or missing |

## ⚠️ Open, known

- **Delighting destyles.** The last unlit step evens broad colour variation, which is what a painterly style is.
  With a style on it must be off or softened. Not yet rerun.
- **Fuzzy, speckled splat shadows** where light grazes. Ideas: a smoothed surface direction per Gaussian; a stand-in
  mesh that also shades the splat itself; a shadow distance (maintainer, for another day).
- **Walls and floors** should come from the blockout's planes with the dream as colour. Not built.
- **Tiles**: blocks of world on a grid worked outdoors (see "Blocks on a grid"); the room was one piece.
- **The leftover-shadow measure** is meaningless on many-coloured things; it needs to work per colour patch.
- **Licences** of every model used (klein 4B, SAM 3.1, TripoSplat, MoGe, BiRefNet, Qwen-Image) are unread.
- **Testing**: every poke is one run on one machine (RTX 4090, Bforartists 5.3.1, ComfyUI 0.37.2). Scripts were
  only compiled and checked on small made-up data. No unit tests.

## 📏 The maintainer's standing rules for this work

Viewport still is the truth (full resolution is an upres, not a new dream). Clean room: no code or text from outside
projects. Downloads only to the Z: models folder. Stop only processes the session started. Work in branches, pull
requests only, never merged by the agent.
