# 🎛️ Dreamer controls: what the artist turns, and what each one changes in the picture

**Status**: ⏸️ Paused — shelved by the maintainer on 2027-01-02: the project is at tier 0 (spike stage), so view to dream is not built yet. This page, with `_misc/spikes/dreamer/HANDOFF.md`, is the record to build from later. Drafted 2027-01-01 from the spike and revised with the maintainer's decisions (see "Decided"). Nothing here is built as product.

**Overview.** The Dreamer turns the viewport into a dream (a painted picture of the scene) and a dream into 3D. The
spike showed that one "strength" slider is not enough: the artist needs to say *how far* the dream may leave the
viewport, *for what* (the whole scene, one tagged part, one object), *towards what* (words, a reference picture),
and *in what light*. This page drafts those controls in four levels, from the whole scene down to a reference
pinned on a tag, and says for each what it changes on screen and what evidence the spike has. It is a draft to argue
with, so that the real add-on starts from agreed controls and not from the spike's scripts.

## ✅ Decided by the maintainer (2027-01-01)

1. **The dream weight is global**, set at scene level. An object or a material may override it. Nothing else is a dream weight.
2. **A tag carries a bias, not a weight.** At whatever dream weight applies, the tag bias says whether the dream works its own way (low bias) or
   respects the tag even while it dreams (high bias). A tag can also sit on the world shader.
3. **Where there is a tag there can be a reference picture, with a reference weight.**
4. **There is no separate "hold".** The override is the mask: an object or material first has "use scene dream weight" (the default); switched to
   its own dream weight, more means it dreams more, and off means it is held, masked out of the dream.
5. **Light: "do we listen to the scene's lights or not"**, as an influence weight. When the scene's lights are not listened to, the scene's dream
   direction is enough to light the dream. A separate light direction that overrides the scene direction is an opt-in, not the default.
6. **Delight weight lives at scene level, with object and material overrides**, exactly like the dream weight.

7. **Tag bias replaces "tag dream weight"** as the tag-level control (confirmed).
8. **100 % dream weight is the full dream**: no respect for the viewport's shapes, only its direction, and something new. Everything below 100 %
   behaves as the spike's ladder does now (the spike's present "100 %, a directed dream with room to move" becomes the step just under it).
   The maintainer wants to be able to simply dream sometimes.
9. **A tag on the world shader affects the backdrop and the light the world gives, each with its own influence weight**, so background and world
   light can be decoupled.
10. **Tag bias still applies inside an object that has its own dream weight.** Less bias gives the dream more room there.
11. **Scene-light influence is a slider**, not a switch.
12. **Variation: an object may keep its own seed** while the rest is re-dreamt; without one it falls back to the scene's seed.
13. **Test tracks from here on: claymation and watercolour.** The gouache/oil track is dropped to make room for more tests. Boards keep the layout
    of the "light from scene" grid (reference columns first, then the ladder).

14. **A reference may change the colours of the source 3D at full reference weight** (2027-01-01, late). That is wanted, not a fault: the "colour
    shift" warnings in this page apply to light passes, not to references.

## 🧭 The levels

| Level | Acts on | Controls |
|---|---|---|
| 1. Scene (top) | the whole view, and the world shader | dream weight, dream direction, variation, scene-light influence, (opt-in) light direction, delight weight |
| 2. Tag | every object carrying a tag ("wall", "fireplace", "character"), or the world | tag direction (words), tag bias, tag reference and its weight |
| 3. Object / material | one object, or one material on it | "use scene dream weight" or its own dream weight (off = held); the same for delight weight |
| 4. Reference | a picture pinned to the scene or to a tag | reference, reference weight |

A lower level overrides the level above it for its own part of the picture, and only there. Masks for tags, objects and materials come from the 3D
scene itself (a second render with everything else held out), with the distance of each from the camera, so a part may grow over what stands behind
it and never over what stands in front.

## 1️⃣ Scene level

| Control | What it changes in the picture | Range | Spike evidence |
|---|---|---|---|
| **Dream weight** | how far the whole picture leaves the viewport | 0 %: the viewport. 25 %: the viewport, tinted. 50 %: surfaces painted, props held. 75 %: a full painting on the viewport's layout. just under 100 %: a directed dream with room to move (outlines change, fitting things are added). 100 %: the full dream, taking only direction from the viewport (decided; not yet tested) | ✅ "dream weight from a half-finished scene" board. Finished props hold at low weight; grey boxes need less weight and are guessed |
| **Dream direction** | what the scene is painted as: subject and look, in words | text | ✅ three looks (claymation, watercolour, gouache/oil) hold the layout |
| **Variation** | another dream of the same settings | seed | 📝 not tested as a control |
| **Scene-light influence** | whether, and how much, the dream listens to the scene's own lamps | 0 %: not listened to; the dream direction lights the picture. 100 %: the lamps decide | ✅ the two ends: direction alone lights the dream ("night, firelight"); the lamps written as a sentence from their data light it as the scene is lit ("light from scene" board). A lit view as a picture does not work. The dial between is not built |
| **Light direction** (opt-in) | a light asked for in words that overrides the scene direction's light | text | ✅ as the light pass. ⚠️ repaints untagged background; strong light shifts colours |
| **Delight weight** | how much of the dream's own light is taken out before it becomes 3D; object and material may override | 0 %: the dream as painted (light baked in). 100 %: unlit, ready for lamps | 🚧 the two ends work (baked, and unlit then relit); the dial between them is not built. ⚠️ at 100 % it also removes painterly looks |

Rule: below 100 % dream weight nothing is invented. Invention is what 100 % is for.

## 2️⃣ Tag level

| Control | What it changes in the picture | Range | Spike evidence |
|---|---|---|---|
| **Tag direction** | what that part is: "the only fireplace", "plastered wall, nothing against it" | text per tag | ✅ inside the tag's mask it binds the word to the place (no second fireplace). ❌ the same words in the scene's one prompt do not |
| **Tag bias** | how much the dream, at the dream weight that applies there, keeps to the tag or goes its own way | 0 %: the tag is ignored, the dream decides. 100 %: the dream respects the tag even while it dreams | 🚧 only the two ends are tested: tags off (one dream; a fireplace invented elsewhere) and tags held to their masks (every part in its place). The dial between them is not built |
| **Tag reference, and its weight** | a picture pinned to the tag: palette and manner of painting for that part | picture + 0 to 100 % | 🚧 world reference onto the room ✅; character sheet in part; the weight is not built |

⚠️ What the spike called "tag dream weight" (boards "a tag's own weight" and "tag dream weight and light") is not this bias. It laddered how far a
tagged part may be stylised and outgrow its outline. Under the decisions above that is an **object or material dream weight override**; the boards
are evidence for level 3.

Cost today: one dream per tag (about 4 s each), then one light pass, so that the parts sit in one light.

## 3️⃣ Object and material level

| Control | What it changes in the picture | Spike evidence |
|---|---|---|
| **Use scene dream weight** (default) | the object or material dreams as the scene does | ✅ the whole-view tracks |
| **Own dream weight** (override) | how far this object or material leaves the viewport: its paintable region grows with the weight (9 to 81 px of 1024), it is stylised and may outgrow its outline, and the outline the dream gave it is read back and used to put it back | ✅ "blockout gnome" and "tag dream weight" boards: outside the object the picture changes under 0.01 |
| **Own dream weight off** | held: masked out of the dream, stays exactly as rendered | ✅ the "set only" and "gnome only" tracks |
| **Delight weight override** | as the scene's delight weight, for this object or material | 📝 not built |
| **Dreamt large** (automatic, not a control) | a small object is dreamt in its own enlarged patch and put back through its mask | ✅ faces break without it |
| **Per material** | all of the above for one material slot | 📝 not tested; the mask would come from a material pass |

In a picture the source's mask decides what shows (what was hidden stays hidden). The cut-out dreamt whole, with its
hidden parts restored, is only for building the object in 3D.

## 4️⃣ References

| Reference pinned to | What arrives | What does not | Spike evidence |
|---|---|---|---|
| the scene or the set (a world reference) | palette, some of the way of painting | its light (ask in words) | ✅ "reference pictures onto tagged parts" board |
| a character tag (a character sheet) | clothes and colours, in part | the thing's own strongest colours resist (a red hat stayed red) | 🚧 start from the object's grey model, not its finished picture: untested |
| **Reference weight** | how much of the reference arrives | | 📝 not built |

## 🔁 Order of work, as the spike ran it

1. Render the viewport through the dream camera with **no cast shadows** (every lamp's shadow off).
2. Render a **mask per tag and per object**, and note each one's distance from the camera.
3. **Scene dream** at the scene's dream weight (skipped when tags are on).
4. **Tag and object dreams**, each inside its region, far to near: the tag's words, bias and reference; the object's or material's own dream weight where it has one; held parts left out.
5. **Light pass**: one light on everything in its place, from the scene's lamps by their influence, else from the dream direction.
6. Optional: **dream to 3D** (cut-outs dreamt whole, delit by the delight weight, one splat each, placed by the blockout, lit with lamps).

## ❓ Open questions for the maintainer

- None open from the second round. To be found by building: how the two world influences (backdrop, world light) are shown to the artist, and
  whether per-object seeds survive a change of the scene's dream weight.

## 🧷 Left open when shelved

- **A limit on how far an object may outgrow its outline** (maintainer, 2027-01-02): at high weight the gnome sometimes grows well beyond the region
  he is allowed (up to 1.8 times his mask in the seed test). He should be free to change his outline, within a limit the artist can trust.
  Today the only limit is the grown region in pixels.
- The outline of a dreamt object is read back by asking the segmenter for a word; an object it cannot name needs another way.
- Light passes shift an object's own colours.
- Per material (not per object) masks, and the delight weight as a dial, were never tested.
- The panel in the interface mock-up is not wired to anything.
- **While the camera moves** (poked once on 2027-01-02, after shelving): a redream is not real time (0.7 s quick, 4.5 s full). What fits: the last dream pushed to the new camera while moving, an unsettle and settle effect made of the picture's own pixels, a dream on stopping. Open: the quick dream must be the full dream's first steps; pushes must not be chained. See the spike README, "View to dream while the camera moves".

## 🧪 Dials: what is tested (2027-01-01)

| Dial | Status | Board |
|---|---|---|
| Dream weight, 0 to a true 100 % (full dream) | ✅ a ladder | "three dials" |
| Tag bias, 0 to 100 % | ✅ a ladder (uneven between 25 and 50 % in one look) | "three dials" |
| Scene-light influence, 0 to 100 % | ✅ an even ladder | "three dials" |
| Object or material dream weight override | ✅ a ladder; off = held | "tag dream weight and light", "blockout gnome" |
| Seed per object, falling back to the scene's | ✅ only the object changes; with the scene re-dreamt it stays recognisably itself | "seeds and reference weight" |
| Reference weight (world reference, character sheet) | ✅ a ladder; weaker in watercolour | "seeds and reference weight" |
| World tag: backdrop influence and world-light influence | ✅ each alone, and both | "world tag" |
| Delight weight, with overrides | 📝 only its two ends, in 3D | (test 2) |
| Per material (not per object) | 📝 not tested | |

How every dial is made today: the picture at the dial's zero first, then pulled towards the dial's hundred over 5, 6, 7 or all 8 steps.
Known weakness across dials: strong light and strong references shift an object's own colours.

## 📎 Sources

Every claim above points at a section of `_misc/spikes/dreamer/README.md` and a board in `_misc/spikes/dreamer/results/`;
`_misc/spikes/dreamer/HANDOFF.md` lists them. All spike results are single runs on one machine.
