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
| Rules learned, numbered | `alpha_notes_surroundings_from_a_dream.md` | 41 rules by 2027-01-01 |
| The controls, drafted | `_misc/plan_dreamer_controls.md` (📝 Draft) | scene, tag, object and reference levels |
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

⏸️ **Shelved on 2027-01-02** (maintainer): view to dream is documented and not built; the project is at spike stage. Build from
`_misc/plan_dreamer_controls.md`. The spike goes on with dream to 3D (test 2).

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

## 🎛️ The dream controls the maintainer wants (2027-01-01)

| # | Control | Where the spike stands |
|---|---|---|
| 1 | Dream weight on the whole scene | ✅ works: 25 / 50 / 75 % hold the view, 100 % is a directed dream with room to move |
| 2 | Dream weight per object | ✅ works: mask from the 3D scene; the paintable region grows with the weight; outline read back from the dream |
| 3 | Dream direction per scene | 🚧 words and a world reference picture work for palette and manner; light only by words |
| 4 | Dream direction per prop | 🚧 words per tag inside the tag's own mask bind a word to a place (no invented fireplace) but give a patchwork; a character sheet arrives only in part |
| 5 | Dream variation by seed | 📝 not tested as a control (every poke used fixed seeds) |
| 6 | Dream light, or delight, by weight | 📝 not built: the splat material has a dial between "as painted" and "takes lamps"; delighting is on or off |

| 7 | Object or material dream weight override (the spike's "tag dream weight" ladder; renamed by the maintainer's decisions of 2027-01-01, see `_misc/plan_dreamer_controls.md`) | ✅ four distinct steps after evening out; layout holds; depth order between props works |
| 8 | Light pass after tag dreams (even light, or dream light) | ✅ one light on everything in its place; 🚧 also repaints untagged background, shifts colours under strong light |

| 9 | Tag bias: keep to the tag, or let the dream go its own way | 🚧 two ends tested (tags off, tags held to masks); no dial |
| 10 | Scene-light influence: listen to the scene's lamps or not | 🚧 two ends tested (direction alone; lamps as a sentence); no dial |

Rule for all of them: nothing is invented below 100 %.

## 🧪 Test 2, as the maintainer set it (all three run once on 2027-01-02)

Three looks (claymation, watercolour, gouache/oil); subject a chair or table (finished model) or the gnome (blockout).

- **2a. Dream onto an existing 3D object, by weight.** For instance new textures on the chair; perhaps displacement, or a remodel towards a new shape.
- **2b. Existing object to dreamt splat, by weight**, delit, then relit.
  **2a and 2b run once** (chair and table; claymation and a look from a reference; weights 25 to 100): the texture route
  is exact and even by weight; the splat route is even to 75 %. Displacement and remodel not tried. Boards
  `results/dreamer_existing_props_*_board.jpg`, README section "Tests 2a and 2b".
  **2a from all sides:** four dreams thrown onto the mesh, blended by facing, baked into one texture: works, patterns do
  not carry round yet. Board `results/dreamer_four_sides_bake_board.jpg`.
  **2a continued:** sides carried on from each other through the scene's own positions (patterns now carry round), unseen
  texels dreamt on the UV map, reshaping by estimated depth (not usable). Board
  `results/dreamer_continued_sides_uv_fill_reshape_board.jpg`. Candidates noted, not installed: Comfy Tatami (texture to PBR
  maps, Apache 2.0) and TRELLIS.2 (image to PBR mesh, native in ComfyUI).
  **Maintainer, for the record:** the albedo needs a delight like the splats got; each angle is now its own but blank areas
  on new angles still fail; the UV-map dream of unreached areas worked nicely. Candidate for views painted together:
  ComfyUI's UltraTex template (mesh plus one reference picture to baked albedo and metallic/roughness; not installed).
  **Where dream to mesh stands (2027-01-02, maintainer's reading):** the camera system works (capture, stencil checked against
  rays, write to texture, UV-map dream of unreached parts, seam mask). What does not: the angles do not agree on what to
  paint. One sheet of four sides gives one look but not the same marks; mending seams only softens them. **Deferred by the
  maintainer: try other models and LoRAs later.** Candidates: Qwen Image Edit 2511 with its multiple-angles LoRA (already on
  his PC), MV-Adapter (SDXL), UltraTex (klein 9B, non-commercial weights: to learn from only). Licences unread.
  **Tried the same day:** Qwen's turned pictures are one object from seven sides (the agreement that was missing) but sit off
  the mesh's outline; as guides they give the best agreement so far (0.140 against 0.164), still far from enough. **Tatami
  is installed** on the maintainer's PC (Z models folder, 9.3 GB, runs on his present ComfyUI with the 2509 fp8 base): five
  material maps from a texture in about 6 s each, and its base colour works as a delight on dream pictures (first reading).
  The joined delighting is a small step only.
- **2c. A super-stylised dream of the props, in 3D.** Broad strokes, strong stylised outlines (scraped brushes, bleeding ink wash). How far does a
  look go into 3D? How is it delit? How does it look with and without delighting?
  **Run once** (ink wash with bleed, Fauvist impasto; gnome, chair, table; delight 0, 50, 100): the looks reach 3D on
  the surfaces, delighting removes the look (arbitrary colour and ink pools are taken for light), delight 0 relit
  holds, and what bleeds past the outline is lost. Board `results/dreamer_stylised_props_board.jpg`, README section
  "Test 2c".
  **Second round:** a refined delighting (a broad brightness gain on the painting; speckles and hue kept, little light
  removed) and a third look taken from a reference picture. Board `results/dreamer_stylised_props_refined_delight_board.jpg`;
  hands-on files `dreamer_test_2c_*.blend` on the maintainer's D: drive.

## 🧱 Dream to 3D: what the spike explored, in short

| Area | What was tried | Verdict |
|---|---|---|
| **A thing from a dream** | dream to mesh (first pokes), then dream to Gaussian splat (TripoSplat), placed by its own outline on the blockout | ✅ splat route holds; about 21 s a thing |
| **Delight** | flat repaint, division by a light fit, lamp-only removal, 3D by colour family, repeated "remove shadows" edits, then: unlit dream asked for from the start, plus broad colour x fine drawing | ✅ the last; the others redrew, bleached or did nothing. ⚠️ it also removes painterly looks |
| **Relight** | a diffuse material on the splat, real lamps, rendered mode; many setups on bust, couch, plant, gnome, room | ✅ works with shadows. ⚠️ speckle where light grazes; small lamps and 64 samples help |
| **Dream light baked or not** | two dreams of one picture (unlit for the splat, lit as an edit of it); a material dial between painted and lit | ✅ the pair works; the dial is not yet a tested control |
| **The back of a thing** | splats from several sides spliced (failed three ways); photograph the splat from behind, repaint, recolour the same Gaussians | ✅ recolour; ❌ splice |
| **Hidden parts of a prop** | each cut-out dreamt whole, alone and large, before it is built | ✅ (leg, table top, mug restored) |
| **Props from a picture** | things found by word, cut, built, stood on the known floor; view by view around a dome | ✅ on a set; around a dome props lacked haze and had twins |
| **A set from a dream** | the picture with the things removed, as one splat | 🚧 reads as the room; flat walls thin or missing. Walls and floor should come from the blockout's planes |
| **Environment in blocks** | a block of world from a ground plan, dreamt as a miniature, one splat, placed by its own slab; a 2 x 2 grid from ground zero | ✅ promising first spike. Open: overlap, seeing neighbours, and the maintainer's idea of cubes growing with distance from the hero |
| **World and far background** | 360 dream as a dome; cubic outpainting with the plate blended in by instruction and a 10 % fade; depth per face (failed on misty art) | ✅ good enough as a world shader and backdrop; no usable depth |
| **Lamps from a dream** | one lamp read from lit over unlit on estimated normals | 🚧 side and colour usable (40 to 80 % explained); depth not. A proof of concept |
| **Binding and posing** | Gaussians bound to blockout parts, a head turned, soft falloff between parts | ✅ as a proof; the blockout is the natural handle (see the Kiri note) |
| **Shadows of splats** | lamp, renderer and material settings one at a time; a mesh casting for the splat | 🚧 see "Open, known" |

The maintainer's own reading (2027-01-01): dream to splat with delight or baked light works, with shadow and splat-quality artefacts that may not be
ours to fix; dream to environment (rough tiles) is promising and wants maturing, perhaps as cubes that grow with distance; world shader and background
good enough; lamps from a dream a curious proof, not yet good; prop segmentation, full-prop re-dream and delit splat good, and view tagging to dream
to segmentation to splat works as a way of working, also on a full set.
