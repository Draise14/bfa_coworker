## 🧰 What's New

**Coworker 1.1.45 finds the best moments of a long edit, and Make Vertical learns to follow what matters.** A new **Highlights** panel looks through a long talking video and picks short pieces, and **Make Short** turns a pick into its own vertical scene, ready to render. **Follow Subject** now finds faces, people and the mouse pointer, a plain **Centre Crop** plays at full speed, each part of a split can be panned and zoomed, and **Zoom To** punches in on a corner. For tutorials, **Make Chapters** writes a chapter list and **Remove Silences** can speed the quiet parts up instead of cutting them. Small Local models get a lighter first message. Several fixes close gaps in the agent's drag guard and in the Ask mode of the wands.

**This is a draft.** 1.1.45 is not released yet. Real-model checks of the new tools are still in progress (hand-test list: #652, 1.1.45 hand tests). What was and was not tried is written under each item and under Known Limits.

---

## ✨ Highlight Features

### 🎬 **Highlights: Find the Best Moments of a Long Edit** (#613, #614)
- **A Highlights panel** is in the Sequencer's **Coworker** tab (sidebar in Blender, the same panel in Bforartists), below Reframe. **Find Highlights...** asks for the longest length (15, 30 or 60 s), how many to look for (3 to 10) and the kind of video (Auto, Podcast or Interview, Tutorial, Talk or Lecture). The dialog also says who reads the transcript: on Local, nothing leaves your computer.
- **How it picks:** Coworker reads the words of the whole edit as numbered sentences. The model names ranges by sentence number, never by time. Coworker's own code checks every range (the numbers exist, whole sentences, 15 s up to your length, no two picks share frames), then the model scores each one and the total is added up in code with the weights of the kind of video. The criteria, weights and prompts are in one text you can edit: `skills/video_highlights.md`. It does not promise "viral".
- **The list stays with your file.** Each pick has a title, a length and a reason, and it is saved in the scene. After you cut the long edit, **Check Picks** finds each pick again from its words: new times, "changed, check it", or "no longer in the edit". Preview and Make Short refuse a pick that is not whole and say why. (#662)
- **Preview** plays a pick inside the long edit and puts your preview range back. **Markers** (off by default) adds a marker pair for each pick and removes only its own in one click. **Dismiss** takes a pick off the list. **Stop** ends a search. Nothing in the long edit is changed.
- **Whole edits are read the same way for every tool:** every speaking strip, two microphones on the same speech counted once, a clip used twice counted twice. What it could not read (muted, retimed or meta strips, clips with no transcript) is named, with the share of the sound it left out. (#659)
- **Not tried on a real model.** The checks use stand-in answers, a made-up one-hour podcast and written transcripts. The target "at least four of six planted moments in the top five" has not been measured on a real model yet, and neither has the time per hour of talk. (#613 stays open for this.)

### 📱 **Make Short: A Pick Becomes a Vertical Scene** (#615)
- **Make Short** on a pick builds a new scene, `Short 01: <title>`: a copy of the long edit with its frame range set to the pick, the borders placed in the pauses. Nothing is deleted from anything, and you can move the range ends afterwards.
- **Four switches** in its dialog: **Remove Silences** (inside the range only), **Make Vertical** (Blur Fill for a tutorial, Centre Crop otherwise), **Auto Captions** (in the style you used last) and **Hook Title** (the hook line over the first 3 seconds). A step that cannot run says why and the rest goes on.
- **The output is preset** to an MP4 (H.264 and AAC) named after the short, next to your .blend. One **Ctrl+Z** removes the whole short.
- **Tried live** on a made-up 37-second talk with a written transcript: it rendered a playable 1080x1920 MP4 of the expected length with sound, on Blender 5.2.4, Blender 5.4 alpha and Bforartists 5.2.3. **Not tried:** real-model picks, Remove Silences on an hour-long strip, split layouts and Follow Subject inside the chain.

### 💬 **Highlights from the Chat** (#616, #656)
- **Four tools for the agent:** `suggest_highlights` starts the search as a background job and answers at once (the job row and `get_job_status` follow it), `read_edit_sentences` shows the numbered sentences, `propose_highlights` adds the agent's own picks to the same list, and `make_short` builds one pick as its own scene. Ask: "find three shorts in this podcast and build the best one".
- **One search, one list.** The Find button and the agent use the same search, progress line and Stop button. While a search runs, a second search, `propose_highlights` and `make_short` are refused, so two things never write the list at once.
- **External Agent and External Harness** cannot be asked directly. The Find button now hands the job to the agent as a ready message (External Harness: it goes to the clipboard), and the agent reads the sentences and sends its own picks. Its picks go through the same checks. Its scores are whole numbers 0 to 3; the value density is counted in code. If the edit changed since it read the sentences, the picks are refused and it reads again.
- **Wands can ask for a checked answer.** A new `ask_json` sends a question with the shape of the answer, checks the reply in Coworker's own code, and asks once more with the error named. Follow Subject and Highlights use it. (#656)
- **Not tried with a real model or a real agent.** The live check used a stand-in model, on Blender 5.2.4 only. Whether the shipped llama.cpp enforces the answer shape, and what a wand request costs the one-slot prompt cache on Local, are still to be measured (#612).

### 🎯 **Make Vertical: Follow Subject Finds Faces, People and the Pointer** (#592)
- **Follow Subject** (Strip → Reframe → **Follow Subject**, or the **Follow Subject** switch in Make Vertical, Centre Crop only) now finds three kinds of subject: **faces and people** (boxes from a vision model, when one is connected), and **what moves on screen** and **the pointer** (found from the pictures themselves: no model, nothing is sent).
- **Choose what to find:** Faces and Screen, Faces Only or Screen Only. **Layout:** Automatic, One Crop or Two Crops. With two subjects apart, you get a top and bottom split, each part following its own subject, the face on top. When nothing is found, the shot keeps its Centre Crop and says so.
- **Track All** in the Reframe buttons is no longer greyed out. It builds the same top and bottom split. Swap is not available for it. A Half and Half or Bias split keeps its fixed crops and is skipped with the reason.
- **A few pictures per shot,** not every frame: about 20 per minute of shot, at most 120 per run. Shots that no longer fit are named; select fewer. Everything is ordinary strips and keyframes in the vertical copy. The 16:9 edit is not touched. **Stop Follow Subject** in the Reframe menu ends a run.
- **Remote:** the Make Vertical dialog says what a Remote engine receives. On Local, the pictures stay on your machine.
- **Tried only on generated footage** with known positions (a typing area, a camera box with a moving blob, a pointer): 21 of 21 checks on Blender 5.2.4, Blender 5.4 alpha and Bforartists 5.2.3. **Not tried:** a real vision model's boxes, real footage, the new dialog and the Stop item on screen, the Ctrl+Z steps.
- **Two undo steps for Follow Subject on purpose:** the keys are applied a moment later by a timer, so the first Ctrl+Z removes the keys and the split, the second removes the vertical copy.

### ⚡ **Centre Crop Without a Compositor Modifier** (#632)
- **Make Vertical's Centre Crop now uses the strip's own Crop and Transform,** not a compositor modifier. Preview playback no longer runs at half speed. In a scripted render of the same two-strip vertical edit on Blender 5.2.4 (background, CPU) it went from about 4 to about 15 frames per second at 100 % and from about 6 to about 45 at 50 %. On Bforartists 5.2.3 the numbers varied more but also went up. These are scripted renders, not playback in the window on a graphics card.
- **The picture is the same** to within a small difference at stripe edges. **Blur Fill** still uses the modifier, because it needs a blur.
- **Files from 1.1.44 keep working.** An unkeyed Centre Crop modifier turns into the plain crop the next time you run Make Vertical or choose Centre Crop on that strip. A strip with keys, or Blur Fill, keeps its modifier. Zoom below 1 counts as 1, so the frame is always covered.

### 🔍 **Zoom To a Region** (#542)
- **Strip → Reframe → Zoom To** zooms the selected shot into the centre or a corner (the entries are named like "Top Left 2x"; 1.5x and 2x). **Zoom To...** opens a dialog with **Punch In**: the shot eases in, holds and eases out. It uses the strip's own Crop and Transform, so there are no black edges and playback stays fast.
- **Reset Framing** brings back the plain crop and leaves no keys. Pan or Zoom In on a shot that has a punch-in is refused with "use Reset Framing". The agent has the same through `reframe_strips` (`zoom_to`, `punch_in`).

### 🪟 **Frame Inside: Pan and Zoom Inside Each Part of a Split** (#625)
- **Frame Inside** in the Reframe box (Sequencer sidebar or toolshelf) has **X**, **Y** and **Zoom** sliders for the selected part of a split, and a **Key** button. The window stays where it is; what shows inside it moves. Zoom runs from 1 to 4 and the picture never leaves its window.
- **The agent can do the same** through `reframe_strips` (the `pan_x`, `pan_y` and `zoom` arguments). Swap and Reset Framing include the framing and its keys. Keys move with the strip when you cut or drag it.
- **It uses crop and scale, no modifier,** so playback stays fast. In keyed moves Coworker adds keys between your two keys so the edges of the picture do not show a thin black line.
- **Tried live** on Blender 5.2.4 in the background only, with an image as the source. **Not tried:** Bforartists and Blender 5.4, the sliders on screen and their one Ctrl+Z per drag, a real movie file. (#625 stays open for these.)

### 📖 **Tutorials: Make Chapters and Speed Up Silences** (#542)
- **Make Chapters...** (Strip menu, the Video panel and the Text Editor's Wands box) reads the edit's transcript and writes a chapter list for the video's description: `0:00 Title` lines, the first at 0:00, copied to the clipboard and kept in a text called "Chapters". It also puts markers named `CH1: Title` on the timeline. The dialog has **Count** (Auto or a number) and **Shortest** (10 s, what video sites ask for), and a privacy line. **Remove Chapters** takes only its own markers off; your own markers stay, and a second run replaces the first.
- **The model answers with sentence numbers and titles, never times.** Coworker's code checks the numbers, puts the first chapter at 0:00, drops chapters that are too short and, with a wanted count, drops the closest ones. A long talk is asked in windows; a window the model cannot answer is skipped and counted. On External Agent or Harness it asks you to switch to Local or Remote, like Highlights.
- **Remove Silences can speed the quiet parts up** instead of cutting them. In its dialog, **What to Do: Cut or Speed Up**, and the speed 2x, 4x or 8x (4x is the default). The preview says, for example, "35 silences, 0:43 plays in 0:11 at 4x". A tutorial keeps the silent screen action without the waiting. The agent's `remove_silences` has `mode` and `speed`.
- **Picture, voice, music and titles stay in step,** the scene end follows, captions that cross a sped piece are trimmed in proportion, and one **Ctrl+Z** undoes it. The sound keeps its pitch (measured on one speech piece). A locked, scene, meta or already retimed strip, or an effect strip, refuses the whole edit before anything changes.
- **Measured on a real 2-minute clip with real pauses** (background, no model): 35 silences, 0:43 of quiet, 0:33 saved at 4x, in step on every track, on Blender 5.2.4 and the Bforartists build used for tests. **Not tried:** the dialogs and menus on screen, Esc during a search on screen, the Ctrl+Z count in the window, chapter quality with a real model (the checks and wiring were tested with a scripted one), Blender 5.4 alpha. Diarization (who speaks) and fillers are not part of it (fillers: Edit by Transcript).

### 🪶 **Local on Small Cards: Skills and Tools on Demand** (#635, #311)
- **The first message is lighter.** It carries only a short list of skills (a name and one line each). The model reads a skill's full text with a new tool, `load_skill`, when the task needs it. The two small Blender-version notes stay in the prompt. The same tool and list reach Remote, External Agent and External Harness.
- **Local sends shorter tool descriptions.** A description with a parameter list keeps its first paragraph, the parameters and the warnings; the `Returns:` text and other long prose go. Remote and the MCP server keep the full text.
- **On the 16K preset, the scene's extra tool groups wait** until the model asks for them with `load_tools`. A light and a mesh in the scene no longer switch two groups on before you type.
- **The numbers, by Coworker's own token count** (characters divided by 3.5, not llama.cpp's count): the first request of a new Local chat goes from 11.7K to 11.0K tokens on 16K (6 % less), from 18.8K to 14.4K on 32K for a request about material and lighting (23 % less) and from 29.8K to 21.4K on Remote (28 % less). The win at 16K is small. The "first message fails" warning now starts at 11.8K (it was 18.4K), so 16K no longer shows it.
- **16K is a real floor.** The biggest skills (3.1K to 3.7K tokens) do not fit after a full tool list on 16K. Then the fit step drops some tool groups for that request and says so in the chat, and the model can ask for them back with `load_tools`. The tool list can change once at that point, so the model reads it again once.
- **Local's prompt cache is kept:** the index is in the fixed system text, `load_skill` is offered from the first request, and a skill arrives as a tool answer after them.
- **Not tried with a real model.** A first message and a 10-step chat on a 4B-class model at 16K, the 27B run, the quick challenges and the benchmarks are still to be compared with 1.1.44, and so is whether shorter descriptions cost accuracy or a model never loads a skill it needs (#311). The live check used a stand-in server only.

### 🏗️ **Under the Hood: One Tool-to-Domain Map** (#651, #655)
- Which tool belongs to which domain (animation, material, Sequencer and so on) was written down twice and a test kept the copies equal. Now it is one file, `mcp/blmcp/tool_domains.py`, and the add-on reads it by path (in the zip: `vendor/blmcp`). A pull request that adds a tool no longer edits `agent_controller.py`. Nothing changes for you: the nine domains and their tools are the same, pinned by a test.

---

## 🎨 What's Changed

- **The wand panels follow one set of rules.** One short written rule set (`_misc/wand_panel_rules.md`): where options and results go, button order, an icon on every button and header, the tooltip line. A test checks the parts a script can check. The Reframe and Make Vertical drop-downs now have an icon on every entry, **Reset Framing** is the last entry of the Reframe menu, and the Text Editor's Wands box reads Make Captions..., Remove Silences, Remove Filler Words.... (#610, #657)
- **Make Vertical says what it does.** Its dialog and result line say it frames every visible shot, not only the selection, and with Centre Crop they point to **Strip → Reframe → Pan Left / Right / Up / Down** or Follow Subject for a subject off to the side. (#541, #676)
- **The Clean caption outline is firmer:** opaque black and wider, readable over busy footage. (#541, #676)
- **A meta strip gets a clear message** from Auto Captions (button and agent): select it, use **Strip → UnMeta Strip**, then caption the strips. Meta strips and strips inside them are still not supported. (#541, #676)

## 🛠️ What's Fixed

- **The drag guard no longer switches itself off.** While you drag a slider, an agent step is meant to wait until the drag is quiet, or be refused after 8 seconds. A step that only waited, or a read from another chat, hid your drag from the guard, so the step could run in the middle of the drag. Now only a step that really changes the scene does that. (#669, #672)
- **Wands no longer leave the chat on Ask.** Translate Captions, Explain This and the editor's spot question use Ask mode for their own request only, and the chat goes back to your mode as soon as the request is sent, also when sending fails and when you press Stop. Before, your next chats ran with no tools and changed nothing. (#670, #673)
- **A keyframed colour or opacity now renders at the frame you ask for** in `render_vse_preview`. Before, frames 1, 30 and 60 all gave the last colour. A preview render also no longer erases a preference change you made while it ran. (#541, #676)
- **A failed `bpy.ops.sequencer.movie_strip_add` on Blender 5.x** ("Context missing sequencer scene") gets a hint on how to set the Sequencer scene or use the data API. Coworker's own tools use the data API and are not hit. (#541, #676)

---

## ⚠️ Known Limits

- **Open bugs that can touch you:**
  - **Blender crashes when a modifier's node group is replaced while one of its fields is in text editing (#671, Blender fault).** Blender, Bforartists and Blender 5.4 alpha all do it, reproduced without any add-on. A draft report for Blender is written (#671, the upstream bug report); it is not sent yet. In real use: a click on a slider, then an agent step that replaces the node group, can hit it. If it happens, keep the crash log.
  - **Crash on save in files with library overrides (#638):** still a fault in Blender itself, as written in the 1.1.44 notes. The quiet-moment autosave and `autosave_trace.txt` stay, but they cannot prevent it.
  - **The drag guard cannot see a slider that is held still (#669):** a held slider sends no update to Python, so a step can run while the button is down. A moving drag is guarded.
  - **Stop cannot cancel a running render or bake (#419):** the **X** on the status bar does. This needs a small Bforartists API.
  - **Restart Coworker does nothing after the Local server died on its own (#670):** press **Start**. **A queued wand request sent with Send** still leaves the chat on Ask (#670).
- **Real-model checks are still in progress** (hand-test list: #652). **Highlights** (find, rank, the chat tools, Make Short's picks) was tried with stand-in models and written transcripts only. **Follow Subject** was tried on generated footage only; faces and people need a vision model and were not tried with one. **Skills and tools on demand** on Local was not tried with a real model; the token numbers above are Coworker's own estimate. None of this is a promise of quality yet.
- **Not tried by hand on screen:** the Highlights panel and its dialogs, Frame Inside's sliders, the Make Vertical dialog with Follow Subject, and the Ctrl+Z steps were checked in the background or by unit tests, mostly on Blender 5.2.4. Please try them on real footage and tell us what looks off.
- **Speed Up leaves some things behind (#542):** chapter markers and the chapter list are not moved by a later Cut or Speed Up. **Cut, Edit by Transcript and Make Short refuse a sped piece.** A second Speed Up or Remove Silences finds nothing more in what was sped up, and Highlights and the scene reader skip retimed strips (they say so in one line). Press **Ctrl+Z** to undo a Speed Up, or use Cut instead.
- **Remaining small findings (#541):** an approval card nobody sees on direct bridge calls is still open.
- **Carried over from 1.1.44:** Codex CLI, Gemini CLI and Copilot CLI are not recorded yet (#646), so with "only Coworker's tools" on their Coworker tools may be refused; Speech set-up is for Windows (64-bit) only; chats side by side and web-page reading were tried with stand-ins only.

---

## 📥 Install or Update

- **Already on 1.1.37 or newer?** Coworker updates itself: open **Preferences → Get Extensions** and press **Update**. This needs Blender / Bforartists 5.2 or newer.
- **New install:**
  1. Download **`bfa_coworker_installer.zip`** below.
  2. Drag it into Bforartists / Blender.
  3. It adds the Coworker update repository and installs Coworker.
- **Manual:** install `bfa_coworker-1.1.45.zip` with *Preferences → Add-ons → Install from Disk*.

> **Try it:** open the Video Sequencer with a long talking clip, set up speech in Preferences → Speech, transcribe it (for example with **Strip → Auto Captions...**). Then open the **Coworker** tab, press **Find Highlights...**, and try **Preview** and **Make Short** on a pick. For a tutorial, try **Make Chapters...** and **Remove Silences...** with Speed Up.

**Requires** Blender / Bforartists 5.2 or newer. Windows is tested; macOS and Linux are untested.

**Full list:** [CHANGELOG](https://github.com/Draise14/bfa_coworker/blob/main/CHANGELOG.md) · **Docs:** [Wiki](https://github.com/Draise14/bfa_coworker/wiki)

## 🔭 Next

**What is left for 1.1.45 is real-model and real-footage testing** (hand-test list #652). Follow along in [#97](https://github.com/Draise14/bfa_coworker/issues/97).
