# 🧭 Research log: making a dream real 3D, and a coherent moving render

**Status**: 📝 Research notes, 2026-12-29. Reading and one inventory of the maintainer's ComfyUI; nothing in
this file was run unless it says so. Licences are given **as reported by the linked page**; none were
read in full. Clean room: ideas and facts only, no code or text taken from any project named here.

## 🔭 Overview

Workflow 1 (3D to Dream) gives a picture. This log collects what exists for the two steps after it:
**workflow 2**, turning the dreamed look into real scene data (textures, PBR materials, meshes,
Gaussian splats, lights) so EEVEE or Cycles can render it coherently from any angle, and
**workflow 3**, turning dreamed stills into coherent motion with a video model. The main finding is
that we start far ahead of the research pipelines: they spend most of their effort guessing what
Blender already knows (which pixel is which object, the geometry, the camera, the UVs, the lamps).
So for us most objects need **a texture bake, not a new model**, and the heavy generators are only
for what the dream added. The second finding is that ComfyUI now ships most of the building blocks
as core nodes, several of them already on the maintainer's machine, which fits "ComfyUI as backend,
our recipes, artist stays in the viewport".

## 🧩 What and why

### What Blender already gives us for free

| A research pipeline has to estimate | We have it exactly |
|---|---|
| Which pixels belong to which object (segmentation) | Object-ID picture, tested in this spike |
| Depth, normals, camera | Depth buffer and matrices, tested in this spike |
| A mesh for each object | The artist's mesh |
| UV layout to bake into | The mesh's UVs (or an automatic unwrap) |
| Where the lights are | The scene's lamps and world |
| How a surface point moves between frames | Object and camera matrices (see the motion test in `README.md`) |

Segmentation models are therefore only needed for things **the dream invented** that have no object
behind them (moss on a rock, grass, a prop the model added).

### The route per object

```mermaid
flowchart TD
    D[Dreamed still + Blender IDs, depth, camera] --> G{Does this object need more than a texture?}
    G -->|outline and depth agree| T[Bake the look onto the existing mesh]
    G -->|shape changed| M[Regenerate or displace the mesh]
    G -->|fuzz beyond the outline: fur, grass, moss| S[Add a Gaussian-splat or hair layer]
    T --> P[Split into PBR maps, remove baked light]
    M --> P
    P --> L[Match the scene lights to the dream]
    S --> L
    L --> R[EEVEE / Cycles render, coherent from any view]
```

### "Does it really need it?" A check we could build (our own idea, not from a source)

Every test below uses data we already capture. The point is to avoid generating a new model for a
cube that only changed colour.

| Test | How | Says |
|---|---|---|
| Outline agreement | Overlap of the object-ID mask with the outline of the dreamed object (edges inside a slightly grown mask, or a segmenter prompted with the mask's box) | High: geometry is fine. Low: the model redrew the shape |
| Depth agreement | Estimate depth or normals from the dream, fit scale and shift to Blender's depth inside the mask, look at what is left over | Small and noisy: a normal or bump map is enough. Large and structured: real geometry change |
| Fuzz beyond the outline | Is there object-like content in a thin band outside the mask (fur, grass blades)? | Yes: splat, hair or displacement layer |
| Already has UVs and materials? | Mesh data | UVs: bake into them. None: automatic unwrap or vertex colours. Existing PBR material: only replace what changed |
| Light agreement | Compare shading in the capture with shading in the dream (after removing colour) | Different: estimate lighting from the dream, or accept the dream's light as baked look |

Result per object: **keep mesh + bake**, **keep mesh + generated PBR texture**, **replace mesh**,
or **add a splat layer**. Most hard-surface props should land in the first two.

## 🔬 Building blocks found

"On the machine" means: seen on 2026-12-29 in the maintainer's ComfyUI 0.37.2 (node present in
`/object_info`, and whether model files were in the models folder).

### Dream to textures on an existing mesh (cheapest, probably the default)

| Block | What it does | Licence as reported | On the machine |
|---|---|---|---|
| Our own projection | Project the dreamed still from the camera onto the mesh's UVs. One view only; stretches at glancing angles; hidden sides stay empty | Ours | Not written |
| Several dreamed views | Dream from a few cameras, each with the earlier result carried into view as reference (the "anchor" idea from the motion test), then blend in UV space | Ours | Not written |
| [TRELLIS.2](https://github.com/microsoft/TRELLIS.2) texture stage | "Shape-conditioned" texturing: a given mesh plus a reference image gives PBR textures (base colour, roughness, metallic, opacity) | MIT (model card) | Nodes ✅ (`Trellis2TextureStage`, `BakeTextureFromVoxel`, `PaintMesh`, `ApplyTextureToMesh`), model files ✅ |
| [Hunyuan3D 2.1](https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1) Paint | Multi-view PBR texture (albedo, metallic, roughness) for a given mesh | Tencent Hunyuan community licence; the model card is flagged as not available in the EU | Shape model files ✅, paint model not seen |
| [StableGen](https://github.com/sakalond/StableGen) | Blender add-on: textures meshes and whole scenes by generating a view per camera and projecting it, each view using earlier ones as context; sends the work to a ComfyUI server | GPL-3.0 | – (closest existing project to our architecture; read for ideas only) |

### Dream to a new mesh (only when the shape changed)

| Block | What it does | Licence as reported | On the machine |
|---|---|---|---|
| [TRELLIS.2](https://github.com/microsoft/TRELLIS.2) | One image to a mesh with PBR, including transparency; 4B parameters; card asks for 24 GB VRAM | MIT | Core nodes since ComfyUI 0.34 ✅, model files ✅ (an int8 build) |
| [Hunyuan3D 2.0 / 2.1](https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1) | Image to shape, then texture; 10 GB VRAM for shape, 21 GB for texture | As above | Nodes ✅, shape files ✅ |
| [Kandinsky3D](https://github.com/ai-forever/Kandinsky3D) | One image (with alpha mask) to a mesh, then albedo and metallic-roughness textures, exported as GLB. Its texturing step also takes an existing mesh and keeps its topology. Heavy: 8.77B-parameter geometry model, about 30 GB VRAM resident or 13 to 14 GB with offload, one to two minutes per object on an H100. Ships a ComfyUI folder; its texturing uses Blender 4.1.1 | Code Apache-2.0 with third-party parts (NVIDIA code among them); weights have their own licences, not stated on the page; two helper models are gated | – (added 2026-12-30, from the repository page only) |
| Pixal3D | Image to 3D, core in ComfyUI since 0.34 | Not looked up | Nodes ✅ |
| [SAM 3D Objects](https://github.com/facebookresearch/sam-3d-objects) | One image plus object masks to posed, textured objects with their layout, built for cluttered real photos | SAM License (custom, read before use) | Only the Body variant's nodes seen |
| [MIDI](https://huanngzh.github.io/MIDI-Page/), [SceneGen](https://mengmouxu.github.io/SceneGen) | Several objects with spatial relations from one image; SceneGen takes image plus masks, which we have | Not looked up | – |

Scene-level generators matter less for us: our layout is known, so object-by-object with our own
masks and transforms should do.

### Dream to Gaussian splats (the micro detail: moss, fur, grass, brush strokes)

| Block | What it does | Licence as reported | On the machine |
|---|---|---|---|
| [TripoSplat](https://huggingface.co/vast-ai/triposplat) | One image to a 3D Gaussian asset, with a chosen number of Gaussians | MIT | Core nodes since ComfyUI 0.23 ✅, model files not seen |
| ComfyUI splat nodes | A native splat data type with render, transform, merge, save, splat to mesh, export | ComfyUI's own (GPL-3.0) | ✅ `RenderSplat`, `TransformSplat`, `MergeSplat`, `SplatToMesh`, `SaveGaussianSplat`, `SplatToFile3D` |
| [SHARP](https://github.com/apple/ml-sharp) | One photo to a splat of the whole view in under a second; good for nearby views only | Apple research model licence | – |
| [Depth Anything 3](https://github.com/ByteDance-Seed/Depth-Anything-3) | Depth and camera from any number of views, with a head that predicts Gaussians | Varies by model size; at least one is CC BY-NC | Nodes ✅ (`LoadDA3Model`, `DA3Inference`, `DA3GeometryToMesh`) |
| [AnySplat](https://city-super.github.io/anysplat/) | Splats from several unposed views in seconds | Not looked up | – |
| Blender 5.3+ | Point clouds can be of type `GAUSSIAN_SPLAT` | – | Setting the type from Python works on 5.3.1; filling and showing one is untested |

Open design question: a view-level splat (SHARP style) only holds up near the camera it came from.
For "tumble around it later" we want **object-level** splats placed with the object's transform
(TripoSplat style), or splats grown on the mesh surface from dreamed textures. The second is our own
idea and untested.

### Removing baked light, and PBR maps

| Block | What it does | Licence as reported | On the machine |
|---|---|---|---|
| [Comfy Tatami](https://blog.comfy.org/p/comfy-tatami-open-weight-pbr-material) | Texture image to base colour, normal, height, roughness, ambient occlusion. No metallic. Released 2026-12-16 | Apache-2.0 | Not seen |
| [CHORD](https://github.com/ubisoft/ubisoft-laforge-chord) (Ubisoft) | Texture image to base colour, normal, height, roughness, metalness | Research only | – |
| [RGB↔X](https://arxiv.org/abs/2405.00666) | Picture to albedo, normal, roughness, metallic, lighting, and back; aimed at interiors | Not looked up | – |
| [Marigold](https://arxiv.org/abs/2505.09358) intrinsic decomposition | Albedo, shading, roughness, metallic from one picture | Not looked up | Lotus depth model present (different model, same family of idea) |
| Hunyuan3D-Delight 2.0 | Removes lighting from the input picture before texturing | As Hunyuan3D | Model folder ✅ (in the diffusers folder) |
| [IDArb](https://arxiv.org/abs/2412.12083) | Same split but consistent across several views | Not looked up | – |

Tatami and CHORD expect a flat texture, not a perspective picture, so they come **after** the bake
into UV space. The picture-space ones (RGB↔X, Marigold) come before it.

### Lights

| Block | What it does | Licence as reported |
|---|---|---|
| [DiffusionLight / Turbo](https://diffusionlight.github.io/turbo) | Paints a chrome ball into the picture and unwraps it to an HDR environment map; about 30 s in the Turbo form | MIT (LoRA on SDXL) |
| Our side | The dream was made from a capture lit by the scene's lamps, so key direction usually survives. A fitted world HDRI from the dream plus the existing lamps may be enough | – |

### Segmenting what the dream added

[SAM 3 / 3.1](https://github.com/facebookresearch/sam3): masks from a short noun phrase, on pictures and
video, core in ComfyUI (`SAM3_Detect`, `SAM3_VideoTrack` are on the machine). SAM License: a custom
licence that a mirror describes as allowing commercial use with use restrictions. Read before use.

## 🎞️ Workflow 3: dreamed key frames, a video model in between

- **[LTX-2.5](https://huggingface.co/Lightricks/LTX-2.5)** is the current open-weights LTX. ComfyUI has native
  text-to-video, image-to-video and first-and-last-frame workflows for it. The download is gated
  (accept the licence on the model page first). Licence: LTX-2.x Community License, free below a
  revenue limit (reported as 10 million dollars for LTX-2).
- The machine's ComfyUI has the LTX nodes (`LTXVAddGuide`, `LTXVAddGeneratedKeyframes` with an
  `interval_frames` setting, `LTXVGeneratedKeyframesToGuides`) but **no LTX model files**, and the
  model drive had 52 GB free. So this was not run.
- The idea "dream every Nth frame, let the video model fill the rest" maps onto image guides at
  chosen frame indices. One caution from a user report on the LTX-2 model page: first-and-last-frame
  results can ignore the given frames. To be tested, not assumed.
- NVIDIA's [LTX-2 guide](https://www.nvidia.com/en-us/geforce/news/rtx-ai-video-generation-guide/) describes the
  same shape of pipeline from Blender: scene to depth, depth to a first and a last key frame with an
  image model, then LTX between them. Worth reading for the UX, since it is the nearest published
  recipe to workflow 3.
- [Pallaidium](https://github.com/tin2tin/Pallaidium) does video-to-video in the Sequencer. Licence not
  confirmed in this pass.
- What we can add that these do not: **key frames made with per-object prompts and exact object
  masks**, and a geometric in-between (carry key frames along known surface motion, see the motion
  test) as a draft preview or as an extra guide for the video model.

## 🧺 Second pass, 2026-12-30: licence-friendly options and less obvious ones

**What "GPL compatible" has to mean here.** The GPL question is about code we ship in the add-on.
MIT, BSD and Apache-2.0 code can be combined with GPL-3 code. Models are different: they run inside
ComfyUI as a separate program and are downloaded by the artist's choice, so their licences decide
what the artist may do with the results, not whether our add-on stays GPL. A good default model
therefore needs plain terms with no non-commercial clause, **including its helper models**. One
survey notes that "MIT" often covers the 3D model but not every model its script downloads (a
background remover, for instance). We do not need a background remover: Blender gives exact masks.

| Option | Why it is interesting for us | Licence as reported |
|---|---|---|
| UltraShape (repository not looked up) | Refines an **existing** mesh using a reference image. That is "push the artist's own prop toward the dream" rather than replacing it. Custom node and a models folder are on the maintainer's machine | Apache-2.0 |
| [TripoSG](https://github.com/VAST-AI-Research/TripoSG) | Image to mesh without texture, about 8 GB VRAM: a light shape step for small GPUs | MIT (its script's background remover is a separate matter) |
| Direct3D-S2 (repository not looked up) | High-resolution geometry; about 10 GB VRAM at 512, 24 GB at 1024 | MIT |
| [Step1X-3D](https://github.com/stepfun-ai/Step1X-3D) | Geometry plus texture; its texture step generates consistent views guided by the mesh, then maps them to UV. 27 to 29 GB VRAM for both stages | Apache-2.0 |
| [PartCrafter](https://github.com/wgsxm/PartCrafter) | One image to several separate part meshes, also for multi-object scenes, without a segmentation step | MIT |
| [MV-Adapter](https://github.com/huanngzh/MV-Adapter) | An adapter that makes an image model produce several consistent views, guided by camera and geometry; the views are projected back to the UV map. The "several dreamed views as texture" idea as a ready component | Not confirmed in this pass |
| Not for defaults | Hunyuan3D (community licence, regions), PartPacker (NVIDIA, non-commercial), CHORD, SHARP | – |

**Splats bound to a surface (theory for the fuzz layer).** Two papers describe what we would build
with geometry nodes, as ideas only:

- [GaMeS](https://arxiv.org/abs/2402.01459): each Gaussian is defined by the vertices of a mesh face, so
  when the mesh is edited or deformed the Gaussians follow.
- [Gaussian Frosting](https://arxiv.org/abs/2403.14554): a layer of Gaussians around a mesh whose thickness
  varies, thick where the material is fuzzy (fur, grass) and thin on hard surfaces.

Their code builds on the original Gaussian-splatting code, whose licence is commonly non-commercial
(not checked here); we would take the idea, not the code.

**What the paid Blender add-ons do** (Superhive listings, read for the shape of the workflow only):

- Texture Diffusion V2: captures the viewport, sends it to a cloud image model, projects the result
  back onto the mesh's UVs. Its notable trick: **several angles of the object are placed inside one
  camera frame and dreamed as one picture**, so the views agree with each other for free, then each
  is projected back. Cheap to test with klein and our own projection.
- Image to 3D (Local): a sidebar tab driving local engines (TRELLIS.2, Hunyuan 2.1, UltraShape,
  TripoSR), result imported as a mesh.
- GenMesh, AI Image to 3D Mesh, Kretos: image or text to mesh inside Blender, some with a studio
  mode that takes over the viewport, some with HDR world generation.
- None of the listings read describes per-object prompts from the scene, keeping the artist's
  layout, or a splat detail layer.

**Two browser tools the maintainer pointed to** (their own pages, read 2026-12-30; workflow shape only):

- [Unbound Loop](https://loop.unbound.io/): a chain of tools in the browser. Block out with simple
  blended shapes while an AI picture of them updates live (the page says up to 40 frames per
  second), make or bring a concept picture, turn one or more views into a textured model, then
  retopologize, bake and rig, and export GLB. Generation runs on their servers and is paid in
  credits. The nearest thing found to "view to dream, then dream to 3D" as one product, but cloud
  only and starting from its own shapes, not from an artist's scene.
- [Womp](https://womp.com/): browser modelling with clay-like blended shapes, an assistant that builds
  or edits the scene from a description, and a 3D printing service. Its front page does not mention
  an AI render of the view or picture-to-3D.
- What neither does: run locally, work on an existing Blender scene, or keep per-object prompts.

## 🧺 Third pass, 2026-12-30: links from the maintainer (each project's own page, workflow shape only)

| Project | What it is | Why it matters here | Licence as reported |
|---|---|---|---|
| [image-blaster](https://github.com/neilsonnn/image-blaster) | "Image to world" as a set of assistant skills: one image is cleaned into plates and per-object reference pictures, a world model makes the static surroundings as a splat (`.spz`), each moving object becomes a mesh, and sounds are generated. Uses cloud services for every model step | **The split is the idea**: surroundings as one splat, props as separate meshes, decided up front from one picture. It is also built as skills for an assistant, which is how Coworker could drive a chain like this | Code MIT; the services it calls have their own terms |
| [Atlas](https://worldlabs.ai/atlas) (World Labs) | A world model with tools around it: reconstruct a scene from pictures and move a camera through it, grey-box a scene to guide its structure, splats to mesh, relight splats | Their "grey-box to guide the world" is our blockout step; "splats to mesh" and "relight" are the two things our splat layer lacks | Service, terms not read |
| Omnia Splat Builder ([article](https://radiancefields.com/daniel-skaale-shows-omnia-splat-builder-turning-one-still-into-a-360-degree-gaussian-splat)) | One still: prepare the picture, have a video model orbit the subject, reconstruct a splat from those frames. Reported 61 views to about a million Gaussians on under 4 GB of VRAM. Not released | A third way to get the other views: **a video model's orbit** instead of dreaming view by view. We could give such a model our real camera path and depth as guide | Not released |
| [SplatDrop](https://splatdrop.com/) | One photo to a splat `.ply` in about 15 s, in the cloud, using TripoSplat | Shows TripoSplat as a product; same model is MIT and has core nodes in ComfyUI | Service |
| [Splatware](https://splatware.com/) | Web tools for splats: reconstruct from photos or video, edit, convert, animate cameras, host | The editing and conversion tools a splat workflow ends up needing | Service |
| [splat-to-model](https://github.com/hinderling/splat-to-model) | A workflow that turns a room capture into a splat, then has agents **rebuild it as clean Blender geometry** zone by zone, checked against the capture, with collision and lighting audits. Needs Blender 5.3+ | The reverse of our splat layer: use the splat as the reference and model real geometry against it. Its audit idea (compare the build with the source views) fits our "does it need it" check | No licence stated on the page |
| [BvhMesh](https://github.com/sig-pku/BvhMesh) | Generates meshes face by face with clean, artist-like topology from an image or a point cloud, about 15 s each | Every generator tried here returns a dense blob (600 000 faces). Clean topology is what makes a generated prop usable and riggable | Code MIT; weights not stated |
| [PixRenderer](https://github.com/Enderfga/PixRenderer) | A video model that turns a structure video (grey boxes, depth, lines, semantic maps) into finished video while it streams; built on Wan 2.2 5B; needs 24 GB | This is workflow 3 with the 3D scene as director: our viewport capture **is** its input. The nearest open model found to "3D animation directs the video" | Code and weights Apache-2.0 |

**Three ComfyUI routes to splats** (maintainer's links, each project's own page):

| Route | How it gets the splat | Needs | Licence as reported |
|---|---|---|---|
| [TripoSplat](https://docs.comfy.org/tutorials/3d/triposplat), core nodes | One picture straight to Gaussians, with a chosen number of them. Outputs splat (SPZ), optional mesh, renders | Five model files; on the maintainer's machine the FLUX.2 VAE and the background remover are there, the TripoSplat model, its decoder and its vision encoder are not | MIT (per ComfyUI's announcement; the tutorial page names none) |
| [ComfyUI-InfiniSplat](https://github.com/jKaarlehto/ComfyUI-InfiniSplat) | One picture straight to a splat, default 1.5 million Gaussians; optional camera estimate | NVIDIA GPU; tested on 24 GB | Node code MIT. The model has a registration licence: free for personal, research and teaching use, organisations must register |
| [ComfyUI-H3-Splat](https://github.com/tazmannner/ComfyUI-H3-Splat) | A video model orbits the subject, cameras are solved, a splat is trained from the frames, then **the splat's own renders are redrawn and it is trained again** | About 24 GB; a cloud video model for the orbit; tested on Linux only, 30 000 steps in about 8 minutes | Node code MIT; the camera solver's weights are non-commercial |

The third one's refine loop is worth remembering whatever makes the views: render the built thing,
let the image model redraw the render, train on the redrawn views. It is the splat version of the
second gnome poke's "paint so far" reference.

What this adds to the picture: three ways to get "the other views" from one organised view now sit
side by side. (1) Dream them one by one with the paint so far as reference (tested, second gnome
poke). (2) Let a video model orbit and reconstruct a splat (Omnia, untested). (3) Ask a world model
for the surroundings and keep props separate (image-blaster, Atlas; cloud only as found).

## 💡 Ideas from the maintainer, 2026-12-29 (not tested)

- **A render lifted to a splat fitted to the camera.** We know depth and camera exactly, so a
  dreamed render can become one Gaussian per pixel at its true depth. Identical to the dream from
  the camera, real parallax for small moves, holes behind objects.
- **Push to scene with several cameras.** A ring of cameras builds the full 360°, each view dreamed
  with the earlier ones carried in as anchor. Objects are regenerated or re-textured **one by one**
  with the new interpretation; splats fill in the fine detail (fur, moss, grass).
- **Dream to view fixes coherence.** Once the look is scene data, any render is coherent because it
  is an ordinary render. Baked textures follow a deforming mesh through its UVs; a splat layer on a
  deforming mesh would need to be bound to the surface, which is open.
- **3D animation as the director of a video model.** Dreamed start and end frames, plus what the
  scene knows about the motion: a written description made from the keyframes ("the camera orbits
  left 50°, the monkey slides forward and turns"), and possibly a depth or object-mask video as a
  guide. Whether LTX-2.5 takes a guide video was not checked.

- **Push to scene is one operator over everything** (2026-12-30): scope is the whole scene, what
  the camera sees, or the selection, never only a single object. It may run as a chain of steps:
  dream the views, check each object ("does it need it"), then texture, regenerate or add splats
  object by object, then lights. The artist starts it once and watches it work through the scene.

- **Start smaller than a scene** (2026-12-30): per prop first. A ladder: (1) one prop, texture only,
  from a few dreamed views baked to its UVs; (2) one prop rebuilt from a dreamed, tagged element;
  (3) splat detail bound to the surface, possibly with geometry nodes (points generated from the
  mesh each frame follow deformation); (4) only then the chain over a camera view or scene. The
  interface may be a mode with wizards ("texture this", "rebuild this", "add fuzz") rather than
  one button.

- **The goal of dream to 3D, stated** (2026-12-30): from **one view the artist organised**, get the
  other views and apply 2D to 3D. For the surroundings three routes: build each detected prop and
  project onto it; build the world as a splat; or project with depth from several angles. The second
  gnome poke is the third route with a plain dome and shows its limits (holes, ghosting).

- **TRELLIS.2 can be made much lighter** (maintainer, 2026-12-30). The 229 s and the stalled bake
  in the third gnome poke are the stock template at its largest sizes, not a floor: lower sampling
  resolution, fewer steps, a smaller face count before unwrapping and smaller textures are all
  untried.

- **The artist's loop, as the maintainer put it** (2026-12-30): "I model my props, set and
  characters. Dream with them, with light. If the dream adds details, helps me change style or
  makes things more, I can **selectively recast it to 3D** as more detailed props, sets or
  characters." Routes, all valid: only the set with added props; only props or characters; a bit of
  both; everything at once. Then **effects**: water, fire, atmosphere, magic. Splats look like the
  way to turn what was 2D into editable, immersive 3D there, since none of those has a surface to
  texture.

- **A build queue, and "dreamed" against "dreamed on"** (maintainer, 2026-12-30). The tool lists
  what it can detect in the dreamed picture; the artist points and clicks to queue items; each
  queued item is built as a model or as a splat; the rest becomes a 360° scene splat or a model.
  The decider for what gets built: tell apart what the dream **painted onto** existing geometry
  (dreamed on: the hat, the beard) from what the dream **added** (dreamed: mushrooms, arms, trees).
  Dreamed-on things already have a mesh and mostly need paint; dreamed things have nothing behind
  them and are the candidates for a new model or a splat. We can compute this split: Blender's
  object-ID picture says where existing objects are, so anything the dream shows outside or beyond
  them (outline and depth disagreement) is new.

- **Lamps from a dream, and relighting (2026-12-30).** A dream has its light painted in. To relight what is built
  from it, two things are needed: the paint without its light (delight, so colour becomes albedo), and the light as
  real lamps in the scene (direction, colour, softness guessed from the dream). Splats could then carry small
  light-and-shadow detail as texture while the scene's lamps do the large light. Clues already on the PC: a normal
  map of the dream (MoGe) plus the dream's brightness is enough to fit one sun direction per picture; a delight
  model for single objects is already downloaded (Hunyuan3D delight 2.0, unread licence); the blockout's own lamps
  are a second source, because they shaped the dream. First poke: fit a sun from the dream's normals and
  brightness, put it in the scene, and compare the lit props against the dream.

- **Splats first, mesh as a choice (2026-12-30).** Mesh generation is slow (about 4 minutes against 15 seconds)
  and the two do not agree on a surface, so: go all in on splats for dream to 3D, and make them editable instead
  of replacing them. Ways to edit: a mesh cage that moves the splats near it, repainting splats, sticking splats
  to a rigged or existing mesh (the blockout is already such a mesh). A generated mesh stays a user choice per
  thing. The view to world (the set) is splats only. A textured mesh with splat micro detail is kept as a goal
  only if it can be made to feel seamless. Seen so far that supports this: splats made from a mesh follow it when
  it moves (first gnome poke); a native splat casts a shadow by itself in rendered mode; what is missing is light
  on splats. First poke: bind a generated splat to the blockout it replaced, move a blockout part, and see the
  splat follow.

- **A general world builder, not one tuned to this dream (2026-12-30).** Today's set builds leaned on this scene: a
  flat floor to tie depth to, six cameras in a ring around one prop, cartoon mist. What is wanted is a system that
  works for any dream: (1) know the full depth of what is already there, (2) dream a full 360 of the surroundings
  from the clean plates, as an HDRI-like dome or a cylindrical panorama, (3) turn that into Gaussians standing around
  the artist at real-world distances, held either as sections (for example 9 cameras) or as one cylinder or dome
  with the scene inside it. Not tested as a whole. Pieces seen so far: clean plates work; depth can be tied to the
  scene to a few centimetres when there is something known to tie it to; the estimator's panorama mode runs; klein
  did not draw a true panorama when simply asked; mist becomes a wall; six separately dreamed views do not agree.

- **Building sets dynamically: bands by distance, chosen by what the camera does (2026-12-30).** The maintainer's
  layers: a dome world shader from the dream, a safe zone of new props, a mid ground as matte or splat, distance
  splats. A walk needs full splat trees and ground detail in the mid ground. Proposed rule, not tested: give
  everything a distance band from depth, then let the camera's travel decide how each band is built. If a thing
  would slide against what is behind it by more than a few pixels over the shot, it needs real 3D (its own splat);
  if less, a card or a depth-layered shell; if not at all, it belongs on the dome. Sky and mist always go to the
  dome. Things that repeat (trees, rocks) are made a few times and scattered. The ground is its own layer. This is
  the "does it need it" check again, for sets.
- **360 pieces that exist for ComfyUI (found 2026-12-30, pages only, nothing run, licences unread):** ComfyUI's own
  template "Equirectangular HDR Skybox Generator" (one photo of a place to a 360 panorama, Qwen-Image 2.1 edit with a
  pano360 LoRA, upscale, 16-bit EXR out); a 360 LoRA and a seam-fix LoRA for FLUX.2 klein 9B (we have 4B);
  ComfyUI-SpheRoPE (seamless 360 for FLUX.2 by patching the model at run time); ComfyUI_pytorch360convert
  (equirectangular, cubemap and perspective conversions); ComfyUI-DreamCube (cubemap faces with depth).
  Sources: comfy.org/workflows/templates_text_prompt_to_360hdr.app-f5199b5121f3, civitai.com/models/682349,
  comfy.icu/extension/cedarconnor__ComfyUI-SpheRoPE, github.com/ProGamerGov/ComfyUI_pytorch360convert,
  comfy.icu/extension/cedarconnor__ComfyUI-DreamCube.

- **Building a world by walking the frustum out (the maintainer's steps, 2026-12-30, not tested as a whole).**
  Start from the dream camera's frustum. (1) Expand it to a 360. (2) Split what the frustum sees into elements by
  depth. (3) Make a splat in the round of each prop so that this angle is built; the background becomes extracted
  domes or far cylinders. (4) Walk the camera out, or turn it, and dream a new frustum there. (5) Repeat: build the
  props that the new frustum shows, against what is already built. (6) Stitch it all together. The dreamed picture
  of the source view is the ground truth the 360 has to agree with. A safe zone around the stage stays free.
- **Four world-walking products the maintainer linked (their own pages, read 2026-12-30; ideas only, nothing used):**
  - project-genie.ai: explorable worlds from a text prompt and optional reference pictures, shown at 720p and
    24 frames a second; the page does not say whether a world is a kept 3D scene or a stream of pictures.
  - playableworldai.com: a studio on top of another company's world model; takes a sentence, a picture or a 2:1
    panorama, and gives a kept scene: Gaussian splats (SPZ, PLY), a collider mesh, and a 360 panorama. The useful
    shape: a panorama in, splats plus a separate simple collision mesh out.
  - worldlabs.ai/blog/martel: a research prototype. Worlds as splats or as meshes with PBR materials; input one
    picture or a top-down map; built in 10-metre blocks; a coarse layout first, then all blocks refined together so
    neighbours meet without seams; can grow outward block by block; splats keep the light they were made with,
    mesh worlds can be relit. The useful shapes: blocks, coarse-then-fine, a map as the director.
  - meshshift.app/ai-world-generator: a walk streamed as pictures by a real-time model; the page says it draws
    pictures, not geometry, and nothing can be exported as a scene. Useful as the contrast: a walk that cannot
    be kept.
  Sources: project-genie.ai, playableworldai.com, worldlabs.ai/blog/martel, meshshift.app/ai-world-generator.

- **Stitch in paint overlap, drawn top-down by the maintainer (2026-12-30).** One camera. Its frustum holds the
  subject and the dreamed props, with the background as an arc behind them. A new angle from the same camera overlaps
  the first frustum; the overlap is the part that is inpainted to agree; the new angle brings new props and a new
  piece of the background arc, stitched on. The walk-out poke did the overlap part (turn, lay in what the neighbour
  shows, paint the rest). The drawing adds two things not yet done: props are found and built per frustum, and the
  background is its own arc, separate from the props.
- **The panoramic camera for scene awareness (the maintainer, 2026-12-30).** Tested: it renders the blockout all
  round in about 2 s. Use it as the truth a 360 is dreamed against (a grey-box capture for every view of the walk,
  exact depth all round, the safe zone), not as one picture for klein to redraw, which klein turns into an ordinary view.

## ⚖️ Licences at a glance (as reported, unread)

| Looks usable in an opt-in recipe | Restricted, read first | Research only |
|---|---|---|
| TRELLIS.2 (MIT), TripoSplat (MIT), Comfy Tatami (Apache-2.0), DiffusionLight (MIT) | Hunyuan3D (community licence, regions), SAM 3 and SAM 3D (SAM License), LTX-2.x (revenue limit, gated), Depth Anything 3 (varies) | CHORD, SHARP |

The add-on stays GPL either way: models are downloaded by the user's choice and run in ComfyUI.

## ➡️ Pokes this suggests, cheapest first

1. **Bake a dreamed still onto the monkey's UVs** by camera projection in Blender, then render it
   in EEVEE from another angle. No new model. Shows how far "texture, not mesh" goes.
2. **TRELLIS.2 texture stage** on the monkey mesh with the dreamed still as reference. Models are
   already on the machine.
3. **The "does it need it" check** on the three test objects (outline and depth agreement), using
   the depth estimators already installed.
4. **TripoSplat** on the dreamed fur monkey, then into a Blender 5.3 splat point cloud. Needs one
   download.
5. **Tatami** on a baked texture for roughness and normal. Needs one download.
6. **LTX-2.5 key frames**: needs the gated download and disk space; the maintainer has to accept
   the licence.

## 📚 Sources

- TRELLIS.2: <https://github.com/microsoft/TRELLIS.2>, <https://huggingface.co/microsoft/TRELLIS.2-4B>
- ComfyUI native TRELLIS.2 and Pixal3D: <https://blog.comfy.org/p/trellis2-and-pixal3d-are-now-native>
- Hunyuan3D 2.1: <https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1>, <https://arxiv.org/abs/2506.15442>
- SAM 3D Objects: <https://github.com/facebookresearch/sam-3d-objects>, <https://arxiv.org/abs/2511.16624>
- SAM 3: <https://github.com/facebookresearch/sam3>, <https://docs.comfy.org/tutorials/utility/video-segment-sam3>
- MIDI: <https://arxiv.org/abs/2412.03558>; SceneGen: <https://arxiv.org/abs/2508.15769>
- TripoSplat in ComfyUI: <https://blog.comfy.org/p/bringing-native-support-for-3d-gaussian>, <https://docs.comfy.org/tutorials/3d/triposplat>
- SHARP: <https://github.com/apple/ml-sharp>, <https://arxiv.org/abs/2512.10685>
- Depth Anything 3: <https://arxiv.org/abs/2511.10647>; AnySplat: <https://arxiv.org/abs/2505.23716>
- Comfy Tatami: <https://blog.comfy.org/p/comfy-tatami-open-weight-pbr-material>
- CHORD: <https://www.ubisoft.com/en-us/studio/laforge/news/1i3YOvQX2iArLlScBPqBZs>, <https://www.comfy.org/customers/ubisoft-chord>
- RGB↔X: <https://arxiv.org/abs/2405.00666>; Marigold: <https://arxiv.org/abs/2505.09358>; IDArb: <https://arxiv.org/abs/2412.12083>
- DiffusionLight-Turbo: <https://arxiv.org/abs/2507.01305>
- StableGen: <https://github.com/sakalond/StableGen>
- LTX-2.5: <https://huggingface.co/Lightricks/LTX-2.5>, <https://docs.comfy.org/tutorials/video/ltx/ltx-2-5>, <https://docs.comfy.org/built-in-nodes/LTXVAddGeneratedKeyframes>
- NVIDIA LTX-2 guide: <https://www.nvidia.com/en-us/geforce/news/rtx-ai-video-generation-guide/>
- Pallaidium: <https://github.com/tin2tin/Pallaidium>
- Survey of open 3D model licences: <https://www.creativeainews.com/articles/best-open-source-ai-3d-models-2026/>; release timeline: <https://app.cinevva.com/guides/ai-3d-model-generation-timeline-2026>
- PartCrafter: <https://arxiv.org/abs/2506.05573>; MV-Adapter: <https://arxiv.org/abs/2412.03632>; Step1X-3D: <https://arxiv.org/abs/2505.07747>
- GaMeS: <https://arxiv.org/abs/2402.01459>; Gaussian Frosting: <https://arxiv.org/abs/2403.14554>
- Superhive listings: <https://superhivemarket.com/products/textures-diffusion>, <https://superhivemarket.com/products/image-to-3d-local>, <https://superhivemarket.com/products/genmesh>


## 📄 SceneAnything (arXiv 2611.25340), read 2026-12-31: ideas only

NVIDIA with Manchester and UC San Diego. One continuous video in, an editable Blender scene of separate mesh objects, materials and
lights out, built by agents that write Blender generators. Read through a summary of the paper; nothing of theirs is copied or used.
At the time of reading a release was promised, with no licence stated and nothing seen available. Paper: <https://arxiv.org/abs/2611.25340>

It is the slow, precise road (agent hours, model tokens in the tens of dollars per scene, best with commercial models); our splat
blocks are the fast sketch. They chain: dream the world in seconds, then have Coworker rebuild the parts that matter as real meshes.

| Their idea | For Dreamer |
|---|---|
| Agents write parameterised Blender generators per component | Coworker's home ground: hand a splat block or prop to Coworker to rebuild as geometry when meshes are wanted |
| A rule picks how much detail each thing gets (recipe, fitted instance, part by part), from visibility and a silhouette fit | Our bands, as a rule instead of a habit; our outline-overlap score is the same kind of test |
| Lights fitted to observed lit and shaded regions; albedo checked under that light | The better-posed version of the sun fit that failed here; see the delight poke |
| Audits before a change is kept (floating things, interpenetration), then blind pairwise judging against the frames | Would have caught our floating blocks and the tree in the camera's way |
| A library of accepted generators and lessons | Maintained recipes |
| Unseen surfaces completed and marked as inferred | "What is dreamed and what is dreamed on" |

Does not fit: not local-first; no people or characters; one shot per run.


## 💡 Ideas from the maintainer, 2026-12-31 (not tested)

- **Reference sheets.** A user asked for character reference sheets and style sheets. Dreamer should take references that guide the dream
  onto the 3D: a character sheet (who it is, from several sides), a style sheet (how it is painted).
- **Tagging by prompt.** Each object, and each material, carries its own words. The dream is told per thing what it is and what it is made of.
- **Dream weight.** How much the dream may change what is already there. To be proven on an original image. Two cases named:
  a strong base render where only small extra detail is wanted; and an already built character, or a reference and style sheet,
  to be carried onto the 3D.
- **Light in a splat.** A splat does not know PBR, ambient occlusion or the scene's light. It might get away with ambient-occlusion
  light only: soft, directionless shading that sits well under any lamp. Then the splat a dream gives should carry **no key light**,
  whether the dream took its light from the scene's lamps or invented its own. Key light is the scene's job, afterwards.
  (Fits what the bust showed: "broad colour x fine drawing" keeps the small, local shading and takes off the broad, directional light.)

## Kiri Engine's 3DGS add-on: inspiration only (maintainer's decision, 2026-12-31)

**Rule.** The Kiri add-on (github.com/Kiri-Innovation/3dgs-render-blender-addon, GPL-2.0 per its sidebar, moving to
community maintenance) is a source of ideas only. No code or text is taken from it; its source is not read for
implementation. What follows is from its public feature list (a copy of the page from October 2026).

**Ideas worth having, in our own words and our own build**

- **A proxy per splat for shadows.** They answer fuzzy splat shadows with a simple mesh stand-in that casts for the
  splat. Ours would have to keep self-shadowing (the maintainer's worry): the stand-in must also shade the splat
  itself, not only the floor.
- **The proxy as the handle for editing.** A base mesh that carries the Gaussians, deformed with ordinary armatures
  and modifiers. The spike already bound Gaussians to blockout parts and turned the gnome's head that way; the
  blockout the artist built is the natural proxy.
- **Edit mode and render mode kept apart**, and light baked into a splat as an option beside live lamps.
- **Both directions:** edited splats written out again, and mesh data turned into a splat.

**Open on our side, untested:** whether the fuzzy shadows are a lamp setting (softness, shadow resolution) or a
material setting (how transparency is handled in shadows) before any proxy is built.

**For another day (maintainer, 2027-01-01): a shadow distance for self-shadowing.** A splat's own shadows could be
held off until a set distance, so blobs do not shadow their near neighbours. In Eevee that is possible with light
accumulation nodes; whether those work on splats is unknown, since a splat's material takes only emission or diffuse.
