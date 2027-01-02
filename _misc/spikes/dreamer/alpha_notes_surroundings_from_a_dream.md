# 🧊 Notes for the alpha: surroundings from one dream

**Status**: 📝 Draft. Spike findings of 2026-12-30 and 31, one run each, one dream (the misty cartoon forest), one style.
The maintainer called the poke done on 2026-12-31 ("an incredibly promising first start"); proof of work: `results/dreamer_spike_proof_of_work.mp4`.
Next is breadth, not depth: many variations, edits, the artist's own geometry from low to high poly, lighting, atmosphere.
Nothing here is shipped code. It records what to build, what not to build, and why.

## 🌍 Overview

The artist dreams one view. Dreamer grows that single picture into a full sphere around the dream camera, so the
viewport has a world in every direction and the dream itself stays what the dream camera sees. The route that works
today is **cubic outpainting**: six fixed views, painted in an order where each one already sees its neighbours, then
stitched into one all-round picture and used as the world shader. It takes about 30 seconds for the whole sphere on
the test machine. It gives surroundings, not yet depth: there is no parallax in it.

## 🧭 The recipe that worked

| # | Step | Why |
|---|---|---|
| 1 | Take the **clean plate** of the dream (the dream with its props removed) | Props belong to the stage, not to the wall |
| 2 | **Front face, 90°**: lay the plate into a grey canvas, the image model paints the grey | One widening only. Widening twice drew the framing trees three times over |
| 3 | Lay the plate back, then ask the image model to **repaint the face as one picture with no pasted-in look** (an instruction on the whole picture, no grey hole) | This is what removes the window. Trees cut off at the plate's edge grow on into trunks and crowns |
| 4 | Lay the plate back once more, **fading over the outer 10 %** of its width on each side | The dream stays the ground truth in the middle; the fade hides what is left of the edge |
| 5 | **Right, left** (120° each): each sees the front face in its margin | Neighbours are laid in exactly, because all views turn about one point |
| 6 | **Back**: sees right and left in both margins | The ring closes while it is painted, not afterwards |
| 7 | **Up, down**: each sees all four sides around its edge | |
| 8 | Stitch into a 2:1 all-round picture, plate laid in last with the same fade | |
| 9 | Use it as the world: environment picture, rotated by minus the camera's heading | The picture's middle faces +X |

Seven dreams in all (six faces plus the blend pass), 4 steps each.

## 🔬 The plate's edge, six ways

`results/cube_plate_edge_six_ways.jpg` shows the middle of the front face for each.

| # | Way | Looks | Dream kept exact | Verdict |
|---|---|---|---|---|
| 1 | Plate laid back, 5 px feather | A window with a hard edge | 100 % | ❌ |
| 2 | Fade over 20 % | No edge, but the trees dissolve into mist at their tops and the leaves ghost | 39 % | ⚠️ hides the problem, costs most of the dream |
| 3 | Repaint a 70 px band outside the plate | A blurry band, the outline still reads | 100 % | ❌ |
| 4 | Blend by instruction | Trees grow on into crowns; a thin line remains at the top edge | 100 % | ✅ nearly |
| 5 | **Blend by instruction + fade 10 %** | **One picture. No window** | **66 %** (differs from the dream by 1.6 % over the whole plate) | ✅ **best** |
| 6 | Blend + repaint a 50 px band | The band is blurry again and cuts the new trunks | 100 % | ❌ |

- **Why the instruction works and the grey band does not.** Given a grey hole the model fills it with something
  plausible and soft. Given the whole picture and told what is wrong with it, it redraws the surroundings to fit the
  middle: it moved the surroundings by 11 % and the plate by only 4 %. Same lesson as the clean plates: this model is
  better at "change this picture so that…" than at "fill this hole".
- **Why a fade alone is not enough.** The first painting disagrees with the plate about the size of the trees. A fade
  between two pictures that disagree is a ghost. After the blend pass they agree, and a narrow fade is enough.

## 📐 Rules to keep

1. **The dream is the ground truth through the dream camera.** Whatever is built around it, the plate is laid back
   last. The fade is the one place this is traded away, so it is a setting: 0 keeps every pixel, 10 % was enough here.
2. **Widen once.** Each widening is a chance for the model to redraw the scene at its own scale.
3. **Tell the model what the picture is** ("a very wide view to the side", "straight up", "straight down"). Without
   that the up and down faces come out as ordinary views.
4. **Paint in an order where every view sees its neighbours.** Closing a ring afterwards did not work (the walk-out).
5. **One change at a time.** The second walk changed three things and nothing could be learned from its failure.
6. **Keep the layout out of the canvas.** Grey-box hints inside the canvas were painted as a picture on a card.

## ⚠️ Known limits

- **Overlap stays, blend is added on top** (maintainer, 2026-12-30). Outpainting with overlap may still be needed; the blend by instruction
  is the second tool, not a replacement.
- **Blend across the joins between faces: tried, not worth it as done.** Eight more views across the joins, repainted by instruction.
  The joins were already close (overlap did its work), so there was little to gain, and each pass cost something: crowns drifted from
  green towards yellow, contrast dropped, one view got a pale smear over the ground and a faint new line. Rule: use the blend where two
  pieces disagree (the plate against its surroundings), not where they already agree. Every extra pass drifts the picture.

- **No depth, and the estimator is not the way to get it for a picture like this.** On the stitched sphere it gave two soft bubbles
  (r² 0.20, floor 0.67 m off). Per face it read the three side faces as flat walls with noise; only the front face, which holds the
  dream, came out plausible. It worked on a sphere drawn as one clear panorama (r² 0.98) and on the dreams themselves. Pale mist and
  flat cartoon shading give it nothing to hold. Next to try: no estimator. The floor is known (z = 0, eye height known), so ground
  pixels can be put on it exactly, and trees can stand as upright cards where their feet meet that floor.
- **The ground straight below** has a stripe at the very bottom of the picture (the down face's far edge).
- **Paler and less detailed than the dream** away from the plate; the nearest new trees are much larger than the
  dream's own. It reads as depth here; it may not in another scene.
- **The prompts name this forest.** "Mossy trees", "fallen leaves" are written in. The alpha needs the scene
  description to come from the dream prompt, or from a describing model, not from a fixed sentence.
- **My edge measure is not to be trusted.** It scored the best-looking result as the worst, because new trunks and
  crowns cross the old edge and count as "change at the edge". Judged by eye only.
- **One dream, one style, one seed, one run each.** Not tested: interiors, open landscapes, photoreal, night.
- **Licences unread**: the image model (klein 4B) and everything else in the chain.

## 🌿 Things out of the surroundings (first run, 2026-12-31)

Find by word in views of the sphere → where it stands from its foot on the known floor → dream that one thing alone → splat →
fit through the view it was found in. The chain runs with no depth estimate; six things in 2.5 minutes. Rules it taught:

1. **A thing can only be placed if its foot is seen.** Far shapes behind a rise in the ground get a false, near distance. Without a
   visible foot the thing stays on the dome.
2. **A dream per thing must keep the thing.** From a clear cut-out it adds detail and keeps the shape. From a pale blob it invents
   (a bush came back as a tree). Below some size or contrast, do not dream it; leave it on the dome.
3. **What is taken out must be taken off the dome**, or it is there twice as soon as the camera moves.
4. **Haze belongs to the place, not to the thing.** A crisp thing in a misty place needs the mist put back by distance.
5. **Views must follow the things.** A fixed ring of views cut 30 of 39 things at its edges. Find first, then cut a view centred on each.

## 🧱 Build in 3D from the ground plan (maintainer's direction, 2026-12-31)

> "Lean into 3D and build instead of be stuck to the camera position and frustum."

**The world is built in blocks with known places, not recovered from views.** A block is a square of ground (10 m here) with a plan of
what stands on it. Plan → grey-box layout → dreamed as a miniature in the dream's style → one splat → stood on its square by its own
slab. First run: two blocks, about 25 s each, readable at eye height. It needed no depth estimate, no outpainting, no stitching.

How the bands then divide:

| Band | Built as | From |
|---|---|---|
| Stage | props and characters, one splat each | the dream, through the queue |
| Ground around the stage | blocks, one splat each, growing outward | the plan: the artist's blockout, a painted top-down plan, or a plan the model proposes |
| Far | the all-round picture on the world | the dream, grown by cubic outpainting |

Rules it taught:

1. **What is built for a place is not fitted to a picture.** Its place, size and ground level are known; use them.
2. **The layout decides the shapes.** Balls in the layout gave ball trees. The artist's blockout is the layout.
3. **A block alone is an island.** Neighbours have to be dreamed seeing each other, and the slab edge must go.

Second run (a 2×2 grid from the stage, touching, soil cut away) added:

4. **A grid from ground zero.** The stage is tile (0, 0); every tile is a whole step from it. Then edges meet by construction.
5. **The plan must be able to say "nothing here".** The model adds trees of its own; one landed in the dream camera's view.
   Safe zone and camera view are part of the plan.
6. **Showing a neighbour is not the same as the model respecting it.** Painted neighbours in the layout made the model leave
   parts of the new tile grey. Colour agreement improved, the picture got worse. To be redone another way.
7. **Do not trim the ground.** Cutting at ground level cut holes into the ground where the slab was not flat. Kept whole, every
   square has its full floor; the soil edge then shows on the outer sides and wants a gentler answer (fade, or sink the block).

Open, in order: fix the ground trim; neighbours by an edge strip or by words; the plan's "nothing here"; then: join two neighbouring blocks; a block for the stage itself from the real blockout; haze by distance; more detail
per block (smaller blocks near the stage, or more Gaussians); the plan painted from above in the viewport.

Ideas on the UX were taken from reading about World Labs' Martel (layout first, blocks, a top-down plan as input, local edits, growing
outward). Ideas only: no code or text of theirs is used, and their model is not available to us.

## 💡 Light (corrected 2026-12-31, from the maintainer)

**A real splat takes light and casts shadows once it has a material with a diffuse surface.** It is imported with no material.
Add one in a new slot, read the splat's colour attribute, and feed a Diffuse BSDF instead of emission. Shadows show in rendered
mode, not in material preview. Earlier notes in this spike that say splats take no light were about splats with no material, and
the second "lit points" copy made to get around that is not needed.

Consequence for the design: one object per thing, and the look is a choice per splat: emission keeps the dream's painted light
exactly (WYSIWYG with the dream), diffuse lets the scene's lamps relight it.

## 🔦 Usable splats: delight, then relight (maintainer's question, 2026-12-31)

> "Shadows and light are baked in... not usable to relight or move around in a new scene context."

First poke on the gnome. The order is: take the light off the picture → read what the light was → splat → diffuse material → lamps.

1. **Delight before the splat, not after.** The generator copies painted light into 3D and invents a dark side for what it never saw.
2. **The flat-colour picture is also the light meter.** Dream ÷ flat colour is the shading; a lamp fitted to it explained 37 % (6 % without).
3. **A repaint delights fully but redraws; a division keeps the drawing but delights little.** The delight that keeps the drawing is open.
5. **The light in a splat comes from the picture it was made from.** Three gentler ways (lamp only, delight in 3D, division) kept the
   drawing and left the splat as it was, dark back included. The generator invents the back to match how the front is shaded, and
   shifts its hue, so a later fix by colour cannot find it. Open: flat repaint for the broad colour, the dream's fine drawing over it.
4. **The look is a dial, not a switch.** Emission = the dream exactly; diffuse on a delit splat = fully relit; most shots want between.

### Second subject: a marble bust (2026-12-31)

The chain held on a new thing at the first go: blockout → dream → delight → splat → four lamp setups (Rembrandt, outdoors, neon, warm).

6. **Delight = broad colour × fine drawing.** Broad colour from a flat repaint, fine drawing from the dream (each pixel against its
   own surroundings). It took the painted light off (left over right 0.44 → 0.81) and kept the veins and the face.
7. **One-material things are the easy case.** One lamp explained 72 % of the bust's painted light, 37 % of the gnome's.
8. **Lamp setups are data.** A setup is a few lamps, the surrounding light and the backdrop; four of them were a dozen lines.
   Named setups ("Rembrandt", "neon") are an obvious thing to ship.
9. **The dream does not obey size or style reliably.** It outgrew the blockout and ignored "gouache with brush strokes".
   The blockout has to bind harder (as a layout that is checked), and style needs more than a sentence.

### Two dreams of one picture (maintainer's design, 2026-12-31)

> "Dream with flat light, then extract splats, then dream lit based on the seed."

Flat dream → splats (no key light in the 3D). Lit dream → the finished look, and the target the scene's lamps are set to.

10. **The lit dream is an edit of the flat dream, not a second dream.** As an edit it kept the drawing (outline 0.99); from the same seed
    it was another drawing (fine drawing kept 0.20).
11. **A pair gives the lamp's colour and side; its depth needs the 3D.** Read the lamp against the splat's own shape, not against
    normals guessed from the picture.
12. **Scene light goes to the dream as words or as weight, not as a second picture.** "Light it like that other picture" was ignored.

## 🧱 What the alpha needs from this

| Piece | From the spike | Still to design |
|---|---|---|
| A recipe "dream → surroundings" | `comfy/cube_out_round_trip.py --blend --fade 0.1` | As a maintained recipe file, with the scene words filled in from the dream |
| The view maths (turning views about one point) | `rays`, `look_up`, `lay_in` in `comfy/walk_out_round_trip.py` | Written fresh for the add-on, with tests; these are throwaway |
| World set-up | environment picture, heading, `visible_shadow` off on any dome mesh | An operator; undo; what happens to the artist's own world |
| Settings for the artist | fade (0 to 20 %), seed | Whether to show the six faces for repainting one at a time |
| Progress | ~30 s for the sphere | Faces could appear one by one in the viewport as they finish |

Files: `results/cube_plate_edge_six_ways.jpg`, `results/cube_plate_edge_blend_fade_360.jpg`,
`results/cube_plate_edge_blend_fade_faces.jpg`, `results/cube_plate_edge_fade_360.jpg`,
`results/cube_plate_edge_*_results.json`.

**Several things and several sides (2026-12-31).** 13. Ask the unlit dream for soft light from every side at the start; do not edit shadows out afterwards. 14. A second picture of the painted front makes the model repeat the front: a side is dreamt from its own grey view. 15. Side dreams drift from the blockout far more than the front; splats made from them cannot simply be joined. Every side has to start from one shared shape.
16. A photograph of the placed splat from another side, repainted, follows the shape closely (overlap 0.85 to 0.95) where a dream from the grey model did not (0.42 to 0.77). 17. Do not turn that repaint into another splat to be joined: lay its colours back onto the Gaussians the same camera sees.
18. Recolouring the one splat from repainted photographs works and needs no joining (plant: 49,790 Gaussians on the back repainted, front untouched). It fixes colour only; shape faults of the generator remain.
19. The route that held on a whole subject (miniature gnome): soft-light unlit dream, one splat, back recoloured from repainted photographs of it, then lamps. 20. Leftover-shadow measures must work per colour patch; on a many-coloured thing the whole-subject measure says nothing.
21. A set from one dream: things by word, then the same picture with the things removed as the set. Walls and floor should come from the blockout's planes with the dream as colour; the generator drops flat walls. 22. Dream weight = start from the source and run the last part of the steps; per object = the same inside a mask. It holds, but it is steep and differs per thing: the control shown to the artist must be evened out. 23. A small thing is re-dreamt large and alone, then put back; in its own small patch it breaks.
24. Every cut-out is dreamt whole, alone and large, with a sentence saying what it is, before it becomes a splat (gnome's leg, table's top and mug restored). 25. The artist's weight 25/50/75/100 % = 5/6/7/8 of 8 steps from the source picture: near-even steps. 26. The last unlit step removes broad colour variation, so it removes painterly styles: with a style on, skip or soften it.
27. A reference picture as a second picture carries palette and some manner onto the tagged part; it does not carry light. 28. Started from the thing's own finished picture, its strongest colours win over the reference: for a character sheet start lower, or from the thing's grey model.
29. Two uses of one cut-out, never mixed: in a picture (view to dream) the source's mask decides what shows; the cut-out dreamt whole is only for building the thing in 3D.
30. The weight ladder an artist expects: low = the 3D shows, middle = painted on the view's layout, full = a directed dream with room to move (start from nothing, view shown blurred, told outlines may change and things may be added). 31. A thing's mask comes from the scene (everything else held out), not from a segmenter. 32. Finished props hold at low weight; grey boxes are guessed and need their tag in words.
33. A thing's paintable region grows with the weight (9, 31, 61, 81 px of 1024 here); the outline the dream gave it is read back and used to put it back, joined with the old outline. 34. Naming grey boxes in one sentence for the whole picture does not bind a word to a place; tags must act inside their own masks. Hard cast shadows in the source are read as things: render the source without them.
35. Dreaming tag by tag inside scene masks stops invention below 100 % but makes a patchwork; follow it with one low-weight dream of the whole view. 36. A thing's grown region is cut back wherever another prop shows in the view.
37. Two weights, not one: the dream weight of the scene or object, and each tag's own weight (how far that part may be stylised and outgrow its outline). 38. Props are ordered by their distance from the camera, taken from the scene: a part may grow over what stands behind it, never over what stands in front. 39. Switch off every lamp's shadow for the source, not one.
40. Tag dream weight (the maintainer's name): 25 % starts from the picture; from 50 % the part starts from nothing with the picture as guide; 75 and 100 % see the guide blurred. 41. After tag dreams, a light pass: one edit of the whole picture with the picture as guide, for one light on everything in its place (even light by default, dream light on request). Hold it to the tagged area.
42. The scene's lamps reach the dream as a sentence written from their data (colour, main or weak, side and height seen from the camera, the tagged thing each sits in). A lit view as a second picture does not carry light.
43. Every dial is made the same way: make the picture at the dial's zero, then pull it towards the dial's hundred over 5, 6, 7 or all 8 steps (tag bias, scene-light influence, reference weight, world backdrop, world light). 44. Seeds: each tag's seed comes from the scene's seed; an object may carry its own. 45. Strong light and strong references shift an object's own colours (a red hat turned blue three times): protect them.
46. A thing dreamt in a grown region is put back by depth: only its own outline, read from the dream, over what stands behind it; what stands in front was never dreamt. Never paste the whole region. 47. A reference may change the source's colours at full weight (maintainer): that is wanted. 48. Delight weight depends on the look: for strongly painted looks (ink wash, Fauvist colour) the delighting step removes the look with the light, so the default is low or off; the painting relit as it is holds. 49. A thing's splat carries what is inside its outline only: spatter, stained paper and feathered edges are cut with the background, while drips attached to the thing become geometry. 50. Keep tool words out of the subject's sentence (a "palette knife" in the look's words was dreamt as an object). 51. Delighting must never rebuild the picture's colour: take a broad brightness gain only and apply it to the painting, so speckles and hue stay (the first delighting kept 0.72 to 0.95 of the speckle, the gain 1.0 or more). It is gentle; a true delight that keeps a look is still open. 52. Spatter and splashes kept in a thing's outline become a flat sheet in its splat, right from the dream's camera only; they want their own carrier. 53. On a look with real light in it (claymation) the broad-gain delighting keeps the look and leaves most of the light; the flat-repaint delighting removes light and repaints colour. A delight needs the repaint's brightness with the dream's own hue and fine detail: untested. 54. A dream on an existing object has two routes: held inside the outline and thrown onto the object's own mesh from the dream's camera (exact, stays a mesh, one side a dream), or free and rebuilt as a splat (for when the shape should change). 55. Render the existing thing alone with a see-through surround: colour, mask and camera in one go. 56. The same weight steps work on an existing object (start at step 3, 2, 1, 0 of 8); 100 % is a jump in kind, and paint-throwing looks burst the outline from 75 %. 57. A dream as texture becomes an ordinary asset by throwing one dream a side, letting the side that faces a surface paint it, and baking to the object's own UV map. 58. A side dreamt with the front dream as guide copies the front's view, not the object's far side: dream each next side over a render of what the mesh already carries, and leave hidden surfaces out of a throw (both untested). 59. Ask the scene where every pixel of a side is, and where every texel of the UV map is: a picture can then be carried between cameras and onto the UV map knowing what each camera really sees. Dream each next side only where nothing was carried over. 60. A rendered position pass drops negative numbers: write positions as a share of the thing's box. 61. Texels no camera sees (15 % of the chair with four sides) are dreamt on the UV map itself, the rest held. 62. Do not reshape a mesh from the estimated depth of one dream: the estimate is noisier than the change. Height from the finished texture, along the normals, is the route to try. 63. The stencil for writing a dream to a texture: the camera's pixel must show that very texel (a UV pass), not merely a point nearby; against true rays 0.2 % of painted texels are hidden, against 3 to 8 % with a 3 cm rule. Check a stencil against rays before trusting it. 64. Texture as the carrier: capture with the texture so far, dream only the plain part, write each texel once. 65. Capture in ordinary light and from views a person would take; a dark capture gives a dark dream, and steep views give weak dreams whose disagreements stay as hard edges. 66. A later angle must not get an earlier angle's dream as a second picture: it is copied onto the thing, not turned. The capture with the texture so far is guide enough for the look to carry on. 67. Without it the dream can leave plain parts plain: only count a texel as finished if its dream changed it (untested). 68. While the camera moves a dream is not redreamt (0.7 s quick, 4.5 s full): the last dream is pushed to the new camera with the scene's positions (0.09 s), and a dream comes in on stopping. 69. Never chain pushes through dreams: it drifts and ghosts pile up. Push from one finished dream only. 70. A quick dream must be the full dream's own first steps, or the change from quick to full is a jump. 71. While the camera moves, show the last dream as points in the scene (each pixel at its own place), drawn from the moving camera: it sticks to the scene, opens gaps where nothing was seen, and needs no dreaming. 72. On stopping, show the dream's own guess after each step: it is on screen in under a second and sharpens into the finished picture. 73. Several sides on one sheet, dreamt once, give one look on all sides in a quarter of the time and leave nothing plain; they do not put each mark in the same place from every side. Use the sheet for the look, the stencil and the UV map for the seams. 74. Keep the seam between sides as a mask (where the writing side changes) and mend it through cameras that look straight at it; a narrow band dreamt late only softens the line, so give it width and freedom and keep cut shapes whole inside it. 75. In the pixel volume, pixel size can show progress: large for a dream's first guess, finer with each step (maintainer's note, not built). 76. The joined delighting (repaint's brightness at 8 px on the dream's hue) is a small step only: where the repaint can be trusted it changes little. 77. A picture-turning model (Qwen Image Edit 2511, multiple-angles LoRA) gives one object from every side; its pictures are off the mesh's outline, so they guide a dream held to the outline, they are not thrown on the mesh. Match a turned picture to a side by outlines at one common size, never stretched to a box. 78. Tatami gives the maps that make a texture a material, in one step a map, and its base colour removes light from a dream picture while keeping the look (first reading).
