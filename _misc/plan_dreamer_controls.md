# 🎛️ Dreamer controls: what the artist turns, and what each one changes in the picture

**Status**: 📝 Draft — first written 2027-01-01 from the spike in `_misc/spikes/dreamer/`. Not approved. Nothing here is built as product.

**Overview.** The Dreamer turns the viewport into a dream (a painted picture of the scene) and a dream into 3D. The
spike showed that one "strength" slider is not enough: the artist needs to say *how far* the dream may leave the
viewport, *for what* (the whole scene, one tagged part, one object), *towards what* (words, a reference picture),
and *in what light*. This page drafts those controls in four levels, from the whole scene down to a reference
pinned on a tag, and says for each what it changes on screen and what evidence the spike has. It is a draft to argue
with, so that the real add-on starts from agreed controls and not from the spike's scripts.

## 🧭 The levels

| Level | Acts on | Controls |
|---|---|---|
| 1. Scene (top) | the whole view | dream weight, dream direction, variation, dream light, delight weight |
| 2. Tag | every object carrying a tag ("wall", "fireplace", "character") | tag dream weight, tag direction |
| 3. Object / material | one object, or one material on it | object dream weight, object direction, hold ("leave this as it is") |
| 4. Reference | a picture pinned to the scene, a tag or an object | reference, reference weight |

A lower level overrides the level above it for its own part of the picture, and only there. Masks for tags and
objects come from the 3D scene itself (a second render with everything else held out), with the distance of each
from the camera, so a part may grow over what stands behind it and never over what stands in front.

## 1️⃣ Scene level

| Control | What it changes in the picture | Range | Spike evidence |
|---|---|---|---|
| **Dream weight** | how far the whole picture leaves the viewport | 0 %: the viewport. 25 %: the viewport, tinted. 50 %: surfaces painted, props held. 75 %: a full painting on the viewport's layout. 100 %: a directed dream with room to move (outlines change, fitting things are added) | ✅ "dream weight from a half-finished scene" board. Finished props hold at low weight; grey boxes need less weight and are guessed |
| **Dream direction** | what the scene is painted as: subject and look, in words | text | ✅ three looks (claymation, watercolour, gouache/oil) hold the layout |
| **Variation** | another dream of the same settings | seed | 📝 not tested as a control |
| **Dream light** | the light of the finished dream, as one light on everything in its place | words ("night, firelight"), or the scene's own lamps, written as a sentence from their data (✅ "light from scene" board; a lit view as a picture does not work) | ✅ as an edit of the unlit dream (drawing kept 0.97 to 0.99), and as a light pass after tag dreams ("tag dream weight and light" board). ⚠️ repaints untagged background; strong light shifts colours |
| **Delight weight** | how much of the dream's own light is taken out before it becomes 3D | 0 %: the dream as painted (light baked in). 100 %: unlit, ready for lamps | 🚧 the two ends work (baked, and unlit then relit); the dial between them is not built. ⚠️ at 100 % it also removes painterly looks |

Rule: below 100 % dream weight nothing is invented. Invention is what 100 % is for.

## 2️⃣ Tag level

| Control | What it changes in the picture | Range | Spike evidence |
|---|---|---|---|
| **Tag dream weight** | how far that tagged part may be stylised and outgrow its outline, on top of the scene's dream weight | 25 %: keeps its outline. 50 %: outline softens. 75 %: stylised, leans and bulges. 100 %: redrawn with character | ✅ "tag dream weight and light" board: four distinct steps once evened out; layout holds at every step |
| **Tag direction** | what that part is: "the only fireplace", "plastered wall, nothing against it" | text per tag | ✅ inside the tag's mask it binds the word to the place (no second fireplace). ❌ the same words in the scene's one prompt do not |

Cost today: one dream per tag (about 4 s each), then one light pass, so that the parts sit in one light.

## 3️⃣ Object and material level

| Control | What it changes in the picture | Spike evidence |
|---|---|---|
| **Object dream weight** | as the dream weight, for one object: its paintable region grows with the weight (9 to 81 px of 1024), and the outline the dream gave it is read back and used to put it back | ✅ "blockout gnome" board: outside the object the picture changes under 0.01 |
| **Object direction** | what this object is, in words | ✅ the gnome alone |
| **Hold** | this object or material stays exactly as rendered | ✅ by mask (the "set only" and "gnome only" tracks) |
| **Dreamt large** | a small object is dreamt in its own enlarged patch and put back through its mask | ✅ faces break without it |
| **Per material** | the same, for one material slot of an object | 📝 not tested; the mask would come from a material pass |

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
4. **Tag and object dreams**, each inside its region, far to near, each at its own weight and with its own words or reference.
5. **Light pass**: one dream light on everything in its place.
6. Optional: **dream to 3D** (cut-outs dreamt whole, delit by the delight weight, one splat each, placed by the blockout, lit with lamps).

## ❓ Open questions for the maintainer

- Is the tag dream weight an absolute setting, or a multiplier on the scene's dream weight?
- Does "hold" belong at object level only, or also as a tag ("everything tagged prop stays")?
- Should the light pass take its light from the scene's lamps by default, and from words only when asked?
- Where does the delight weight live: at scene level (one setting), or per object?

## 📎 Sources

Every claim above points at a section of `_misc/spikes/dreamer/README.md` and a board in `_misc/spikes/dreamer/results/`;
`_misc/spikes/dreamer/HANDOFF.md` lists them. All spike results are single runs on one machine.
