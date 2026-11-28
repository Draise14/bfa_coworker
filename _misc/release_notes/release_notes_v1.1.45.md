## 🧰 What's New

**Coworker 1.1.45 finds the best moments of a long edit, and Make Vertical learns to follow what matters.** A new **Highlights** panel looks through a long talking video and picks short pieces, and **Make Short** turns a pick into its own vertical scene, ready to render. **Follow Subject** now finds faces, people and the mouse pointer, a plain **Centre Crop** no longer needs a compositor modifier, each part of a split can be panned and zoomed, and **Zoom To** punches in on a corner. For tutorials and talks, **Make Chapters** writes a chapter list, **Remove Silences** can speed the quiet parts up instead of cutting them, and **Level Voice** evens out how loud each sentence is. Small Local models get a lighter first message. Several fixes close gaps: long videos no longer read as silent, a script with `exit()` no longer closes Blender, the lighting tool no longer fails, the drag guard holds in 19 of 20 drags and the wands' Ask mode is fixed.

**This is a draft.** 1.1.45 is not released yet. Real-model checks of the new tools are still in progress (hand-test list: #652, 1.1.45 hand tests). Most checks so far were made by agents with simulated input, not by a person. What was and was not tried is written under each item and under Known Limits.

---

## ✨ Highlight Features

### 🎬 **Highlights: Find the Best Moments of a Long Edit** (#613, #614)
- **A Highlights panel** is in the Sequencer's **Coworker** tab (sidebar in Blender, the same panel in Bforartists), below Reframe. **Find Highlights...** asks for the longest length (15, 30 or 60 s), how many to look for (3 to 10) and the kind of video (Auto, Podcast or Interview, Tutorial, Talk or Lecture). The dialog also says who reads the transcript: on Local, nothing leaves your computer.
- **How it picks:** Coworker reads the words of the whole edit as numbered sentences. The model names ranges by sentence number, never by time. Coworker's own code checks every range (the numbers exist, whole sentences, 15 s up to your length, no two picks share frames), then the model scores each one and the total is added up in code with the weights of the kind of video. The criteria, weights and prompts are in one text you can edit: `skills/video_highlights.md`. It does not promise "viral".
- **The list stays with your file.** Each pick has a title, a length and a reason, and it is saved in the scene. After you cut the long edit, **Check Picks** finds each pick again from its words: new times, "changed, check it", or "no longer in the edit". Preview and Make Short refuse a pick that is not whole and say why. (#662)
- **Preview** plays a pick inside the long edit and puts your preview range back. **Markers** (off by default) adds a marker pair for each pick and removes only its own in one click. **Dismiss** takes a pick off the list. **Stop** ends a search. Nothing in the long edit is changed.
- **Highlights and Make Chapters read the whole edit the same way:** every speaking strip, two microphones on the same speech counted once, a clip used twice counted twice. What it could not read (muted, retimed or meta strips, clips with no transcript) is named, with the share of the sound it left out. (#659)
- **What was tried.** The PR checks used stand-in answers, a made-up one-hour podcast and written transcripts. An agent check on Local models (RTX 4090) put 6 of 6 planted moments in the top five on the written test transcripts, with Qwen3.8-27B (about 26 s per one-hour transcript) and Qwen3.5-9B (9 to 13 s). Remote was not run. A run on one real 2-hour video is under "Tried on a Real 2-Hour Video". Nobody has rated the picks on a real video by hand yet (#652).

### 📱 **Make Short: A Pick Becomes a Vertical Scene** (#615)
- **Make Short** on a pick builds a new scene, `Short 01: <title>`: a copy of the long edit with its frame range set to the pick, the borders placed in the pauses. The short's strips are cut to the pick plus 2 s of handle on each side, so you can move the range ends a little afterwards; the long edit is never touched.
- **Four switches** in its dialog: **Remove Silences** (inside the range only), **Make Vertical** (Blur Fill for a tutorial, Centre Crop otherwise), **Auto Captions** (in the style you used last) and **Hook Title** (the hook line over the first 3 seconds). A step that cannot run says why and the rest goes on.
- **The output is preset** to an MP4 (H.264 and AAC) named after the short, next to your .blend. One **Ctrl+Z** removes the whole short.
- **Tried live** on a made-up 37-second talk with a written transcript: it rendered a playable 1080x1920 MP4 of the expected length with sound, on Blender 5.2.4, Blender 5.4 alpha and Bforartists 5.2.3. **Not tried:** split layouts and Follow Subject inside the chain, word-motion captions.

### 💬 **Highlights from the Chat** (#616, #656)
- **Four tools for the agent:** `suggest_highlights` starts the search as a background job and answers at once (the job row and `get_job_status` follow it), `read_edit_sentences` shows the numbered sentences, `propose_highlights` adds the agent's own picks to the same list, and `make_short` builds one pick as its own scene. Ask: "find three shorts in this podcast and build the best one".
- **One search, one list.** The Find button and the agent use the same search, progress line and Stop button. While a search runs, a second search, `propose_highlights` and `make_short` are refused, so two things never write the list at once.
- **External Agent and External Harness** cannot be asked directly. The Find button now hands the job to the agent as a ready message (External Harness: it goes to the clipboard), and the agent reads the sentences and sends its own picks. Its picks go through the same checks. Its scores are whole numbers 0 to 3; the value density is counted in code. If the edit changed since it read the sentences, the picks are refused and it reads again.
- **Wands can ask for a checked answer.** A new `ask_json` sends a question with the shape of the answer, checks the reply in Coworker's own code, and asks once more with the error named. Follow Subject and Highlights use it. (#656)
- **Tried from the chat on Local** (27B, Bforartists 5.2.3, the real 2-hour video, an agent run): "find three shorts ... build the best one" built a 25 s short. External Agent, External Harness and Remote were not tried. The shipped llama.cpp enforces the answer shape (agent probe, 9B and 27B); what a wand request costs the one-slot prompt cache is still to be measured (#612).

### 🎯 **Make Vertical: Follow Subject Finds Faces, People and the Pointer** (#592)
- **Follow Subject** (Strip → Reframe → **Follow Subject**, or the **Follow Subject** switch in Make Vertical, Centre Crop only) now finds three kinds of subject: **faces and people** (boxes from a vision model, when one is connected), and **what moves on screen** and **the pointer** (found from the pictures themselves: no model, nothing is sent).
- **Choose what to find:** Faces and Screen, Faces Only or Screen Only. **Layout:** Automatic, One Crop or Two Crops. With two subjects apart, you get a top and bottom split, each part following its own subject, the face on top. When nothing is found, the shot keeps its Centre Crop and says so.
- **Track All** in the Reframe buttons is no longer greyed out. It builds the same top and bottom split. Swap is not available for it. A Half and Half or Bias split keeps its fixed crops and is skipped with the reason.
- **A few pictures per shot,** not every frame: about 20 per minute of shot, at most 120 per run. Shots that no longer fit are named; select fewer. Everything is ordinary strips and keyframes in the vertical copy. The 16:9 edit is not touched. **Stop Follow Subject** in the Reframe menu ends a run.
- **Remote:** the Make Vertical dialog says what a Remote engine receives. On Local, the pictures stay on your machine.
- **Tried by agents on generated footage** with known positions (21 checks; PR #664 notes its logs do not prove which of the three builds each came from), and once on a real 2-hour video with a real vision model (Qwen3.8-27B): the face stayed in frame in 5 of 5 checked frames. Not tried: other footage and models, the Stop item on screen, the Ctrl+Z steps.
- **Two undo steps for Follow Subject on purpose:** the keys are applied a moment later by a timer, so the first Ctrl+Z removes the keys and the split, the second removes the vertical copy.

### ⚡ **Centre Crop Without a Compositor Modifier** (#632)
- **Make Vertical's Centre Crop now uses the strip's own Crop and Transform,** not a compositor modifier. Preview playback should no longer slow down: in the #632 probe a strip without the modifier played at the scene's rate on one RTX 4090. In a scripted render of the same two-strip vertical edit on Blender 5.2.4 (background, CPU) it went from about 4 to about 15 frames per second at 100 % and from about 6 to about 45 at 50 %. On Bforartists 5.2.3 the numbers varied more but also went up. After the change only these scripted renders were measured, not playback in the window.
- **The picture is the same** to within a small difference at stripe edges. **Blur Fill** still uses the modifier, because it needs a blur.
- **Files from 1.1.44 keep working.** An unkeyed Centre Crop modifier turns into the plain crop the next time you run Make Vertical or choose Centre Crop on that strip. A strip with keys, or Blur Fill, keeps its modifier. Zoom below 1 counts as 1, so the frame is always covered.

### 🔍 **Zoom To a Region** (#542)
- **Strip → Reframe → Zoom To** zooms the selected shot into the centre or a corner (the entries are named like "Top Left 2x"; 1.5x and 2x). **Zoom To...** opens a dialog with **Punch In**: the shot eases in, holds and eases out. It uses the strip's own Crop and Transform, so there are no black edges and playback stays fast.
- **Reset Framing** brings back the plain crop and leaves no keys. Pan or Zoom In on a shot that has a punch-in is refused with "use Reset Framing". The agent has the same through `reframe_strips` (`zoom_to`, `punch_in`).

### 🪟 **Frame Inside: Pan and Zoom Inside Each Part of a Split** (#625)
- **Frame Inside** in the sidebar Reframe box (not in the Bforartists toolshelf) has **X**, **Y** and **Zoom** sliders for the selected part of a split, and a **Key** button. The window stays where it is; what shows inside it moves. Zoom runs from 1 to 4 and the picture never leaves its window.
- **The agent can do the same** through `reframe_strips` (the `pan_x`, `pan_y` and `zoom` arguments). Swap and Reset Framing include the framing and its keys. Keys move with the strip when you cut or drag it.
- **It uses crop and scale, no modifier,** so playback stays fast. In keyed moves Coworker adds keys between your two keys so the edges of the picture do not show a thin black line.
- **Tried live** on Blender 5.2.4 in the background only, with an image as the source. **Not tried:** Bforartists and Blender 5.4, the sliders on screen and their one Ctrl+Z per drag, a real movie file. (#625 stays open for these.)

### 📖 **Tutorials: Make Chapters and Speed Up Silences** (#542)
- **Make Chapters...** (Strip menu, the Video panel and the Text Editor's Wands box) reads the edit's transcript and writes a chapter list for the video's description: `0:00 Title` lines, the first at 0:00, copied to the clipboard and kept in a text called "Chapters". It also puts markers named `CH1: Title` on the timeline. The dialog has **Count** (Auto or a number) and **Shortest** (10 s, what video sites ask for), and a privacy line. **Remove Chapters** takes only its own markers off; your own markers stay, and a second run replaces the first.
- **The model answers with sentence numbers and titles, never times.** Coworker's code checks the numbers, puts the first chapter at 0:00, drops chapters that are too short and, with a wanted count, drops the closest ones. A long talk is asked in windows; a window the model cannot answer is skipped and counted. On External Agent or Harness it asks you to switch to Local or Remote, like Highlights.
- **Remove Silences can speed the quiet parts up** instead of cutting them. In its dialog, **What to Do: Cut or Speed Up**, and the speed 2x, 4x or 8x (4x is the default). The preview says, for example, "35 silences, 0:43 plays in 0:11 at 4x". A tutorial keeps the silent screen action without the waiting. The agent's `remove_silences` has `mode` and `speed`.
- **Picture, voice, music and titles stay in step,** the scene end follows, captions that cross a sped piece are trimmed in proportion, and one **Ctrl+Z** undoes it. The sound keeps its pitch (measured on one speech piece). A locked, scene, meta or already retimed strip, or an effect strip, refuses the whole edit before anything changes.
- **Measured on a real 2-minute clip with real pauses** (background, no model): 35 silences, 0:43 of quiet, 0:33 saved at 4x, in step on every track, on Blender 5.2.4 and the Bforartists build used for tests. **Not tried:** the dialogs and menus on screen, Esc during a search on screen, the Ctrl+Z count in the window, chapter quality beyond one agent run on the real 2-hour video (27B: 7 of 7 checked titles matched what is said), Blender 5.4 alpha. Diarization (who speaks) and fillers are not part of it (fillers: Edit by Transcript).

### 🔊 **Level Voice: Even Out How Loud Each Sentence Is** (#697, #698)
- **Level Voice...** (Strip menu and the Video panel, after Remove Silences) works on a sound strip in two steps. First it raises or lowers the whole strip so the speech reaches a target you pick: **Video sites** (-14), **Podcast** (-16) or **Quiet** (-20). Then it evens out sentence against sentence with volume keys: quiet sentences up, loud ones down, by at most 12 dB (**Largest Change**) around that level. The changes sit beside the words, and a pause takes the lower volume of the sentences next to it. One **Ctrl+Z** undoes it. **Remove Levelling** takes exactly these keys off and restores the volume; keys you made yourself are never touched. The agent has the same as a tool.
- **It is volume riding, not a compressor or limiter.** The Sequencer has none for sound strips, and the loudness inside a sentence is not changed. It does not reduce noise or duck music. **Raising a quiet recording raises its room noise by the same amount;** the dialog says by how much.
- **On a recording with loud peaks it lands below the target,** because the volume dips wherever the strip would clip (also on a laugh or a click between sentences), and the dialog says so. Several strips playing together can still add up past full scale. Level after your cuts: a cut copies the curve to each piece.
- **No model needed.** Without a transcript it works on the phrases it finds in the sound and says so. A strip with volume keys of its own, a locked strip, or a sped-up piece is refused or named.
- **Measured on a real 2-hour episode by agents:** a 5-minute section went from -26.2 to -19.6 LUFS against a target of -16, the spread of sentence loudness from 25.6 dB to 9.2 dB, no sample clipped (background mixdowns, the same keys and numbers on Blender 5.2.4 and Bforartists 5.2.3). In a window on Bforartists the whole 2 hours read in 79 s with a progress line and got 3,806 volume keys, applied in 0.33 s.
- **Nobody has listened to it yet.** An agent run with simulated input saw the dialog, the menu and panel entries, Ctrl+Z and Remove Levelling in a window, and the agent used it from the chat. Pressing Esc during the sound read, two real speakers on two strips and the refusal of a sped-up piece were not tried on real material. Blender 5.4 alpha was not run. Please listen to it (hand-test list #652).

### 🪶 **Local on Small Cards: Skills and Tools on Demand** (#635, #311)
- **The first message is lighter.** It carries only a short list of skills (a name and one line each). The model reads a skill's full text with a new tool, `load_skill`, when the task needs it. The two small Blender-version notes stay in the prompt. The same tool and list reach Remote, External Agent and External Harness.
- **Local sends shorter tool descriptions.** A description with a parameter list keeps its first paragraph, the parameters and the warnings; the `Returns:` text and other long prose go. Remote and the MCP server keep the full text.
- **On the 16K preset, the scene's extra tool groups wait** until the model asks for them with `load_tools`. A light and a mesh in the scene no longer switch two groups on before you type.
- **The numbers, by Coworker's own token count** (characters divided by 3.5, not llama.cpp's count): the first request of a new Local chat goes from 11.7K to 11.0K tokens on 16K (6 % less), from 18.8K to 14.4K on 32K for a request about material and lighting (23 % less) and from 29.8K to 21.4K on Remote (28 % less). The win at 16K is small. The "first message fails" warning now starts at 11.8K (it was 18.4K), so 16K no longer shows it.
- **16K is a real floor.** The biggest skills (3.1K to 3.7K tokens) do not fit after a full tool list on 16K. Then the fit step drops some tool groups for that request and says so in the chat, and the model can ask for them back with `load_tools`. The tool list can change once at that point, so the model reads it again once.
- **Local's prompt cache is kept when a skill loads:** the index is in the fixed system text, `load_skill` is offered from the first request, and a skill arrives as a tool answer after them. On 16K the fit step can still drop the version notes, which costs one full re-read per message (#590).
- **Tried by an agent run on Local with Qwen3.5-9B at 16K:** the first request was 9,594 tokens by llama.cpp's own count (Coworker estimated 11.0K), and 23 requests in one chat were all accepted. Still open: a 4B-class model, the 27B comparison, and whether the shorter descriptions cost accuracy.

### 🖥️ **Tried on a Real 2-Hour Video**
One agent run with simulated input, the numbers of one machine, not a promise: an RTX 4090, Qwen3.8-27B at 32K, the speech model large-v3-turbo on the graphics card, one 2-hour 13-minute talk.
- **Transcribe:** 2 h 13 min in 2.9 minutes, with the file in the disk cache.
- **Find Highlights:** about 1 minute.
- **Make Short:** under a second after the first one. The first of a session takes about 37 s while the sound is read.
- **Make Chapters:** 76 s for 2 hours.
- **Follow Subject:** about 2 s per sampled moment. It kept the face camera in frame in 5 of 5 checked frames where Centre Crop had it in 0 of 5.
- **Render:** a 46.5 s short in 23 s.
- **Not covered:** a slow disk (the first transcription can fail there, see Known Limits), other cards, other models, a Mac. How good the picks and chapters are is for you to judge.

### 🏗️ **Under the Hood: One Tool-to-Domain Map** (#651, #655)
- Which tool belongs to which domain (animation, material, Sequencer and so on) was written down twice and a test kept the copies equal. Now it is one file, `mcp/blmcp/tool_domains.py`, and the add-on reads it by path (in the zip: `vendor/blmcp`). A pull request that adds a tool no longer edits `agent_controller.py`. Nothing changes for you: the nine domains and their tools are the same, pinned by a test.

---

## 🎨 What's Changed

- **The wand panels follow one set of rules.** One short written rule set (`_misc/wand_panel_rules.md`): where options and results go, button order, an icon on every button and header, the tooltip line. A test checks the parts a script can check. The Reframe and Make Vertical drop-downs now have an icon on every entry, **Reset Framing** is the last entry of the Reframe menu, and the Text Editor's Wands box reads Make Captions..., Make Chapters..., Remove Silences, Remove Filler Words.... (#610, #657)
- **Make Vertical says what it does.** Its dialog and result line say it frames every visible shot, not only the selection, and with Centre Crop they point to **Strip → Reframe → Pan Left / Right / Up / Down** or Follow Subject for a subject off to the side. (#541, #676)
- **The Clean caption outline is firmer:** opaque black and wider, readable over busy footage. (#541, #676)
- **A meta strip gets a clear message** from Auto Captions (button and agent): select it, use **Strip → UnMeta Strip**, then caption the strips. Meta strips and strips inside them are still not supported. (#541, #676)

## 🛠️ What's Fixed

- **The drag guard holds far more often.** While you drag a slider, an agent step is meant to wait until the drag is quiet, or be refused after 8 seconds. A step that only waited, or a read from another chat, hid your drag from the guard, so the step could run in the middle of the drag. Now only a step that really changes the scene does that. In an agent check (20 simulated 12 s drags, Blender 5.2.4) it now held in 19 of 20 (it was 0 of 20); one step still ran mid-drag, and the refusal comes after about 10 to 11 s, not 8 (#669 stays open). (#669, #672)
- **Wands no longer leave the chat on Ask.** Translate Captions, Explain This and the editor's spot question use Ask mode for their own request only, and the chat goes back to your mode as soon as the request is sent, also when sending fails and when you press Stop. Before, your next chats ran with no tools and changed nothing. (#670, #673)
- **A long video no longer reads as silent** (#692, #696). On a 2-hour episode, Make Short made a one-frame short for every pick after 34:20, and Remove Silences said "No silences found" where people speak. The cause: Blender's sound library sometimes answers "no sound" for a 20-second piece when the strip starts a fraction of a sample into the sound, and the add-on took that empty answer for the end of the sound. Now each piece is cut first and converted after. An empty piece before the sound's real end is read again in quarters; a quarter that stays empty is never treated as silence, and Remove Silences leaves it alone and says so. Make Short keeps the pick when Remove Silences would take most of it. An agent run with simulated input on the real 2-hour file (Bforartists 5.2.3, Local 27B) then built normal shorts from picks at 0:35:48 and 1:39:41 with all four switches on, from the panel and from the chat. A real 44.1 kHz file and a truly unreadable stretch on a real file were not tried (stand-in only). The Blender fault itself is not fixed (see Known Limits).
- **A script from the model that calls `exit()` no longer closes Blender** (#680, #686). `exit()`, `quit()`, `sys.exit()` and `raise SystemExit` now come back to the model as an ordinary tool error ("The script asked to quit; that is not allowed ... Blender keeps running."), and the next script runs as usual. A Local 9B model had written `exit()` as a way to say "stop here", and an unsaved scene was lost. `os._exit`, `os.abort` and `bpy.ops.wm.quit_blender` cannot be caught, so they are refused before the script runs. The original crash was not reproduced in a window.
- **The three-point lighting tool no longer fails** (#681, #689). `three_point_lighting_rig` failed on every call since it was added, so a small model wrote lighting by hand. Now it makes Key, Fill and Rim lights aimed at the object you name, the active object or the scene's only object, and says what to pass if it finds no target. An agent run found it; every tool's code template is now tested, so a fault like this is caught before a release. Not tried through a running chat with a real model.
- **A queued wand request keeps the chat's mode, and Restart starts a crashed Local server** (#670, #678). Sending a queued Translate, Explain or spot request with the queue's **Send** no longer leaves the chat on Ask. **Restart** starts a Local server that crashed; one you stopped yourself stays off. If a download runs, no model is chosen or the model is not downloaded, it stays off and the status says why. Shown by unit tests only; not run in Blender or Bforartists.
- **The build stops instead of using the wrong Python** (#683, #687; for people who build the add-on). A slow check of Blender's Python made the build quietly use Python 3.11, and the zip then reinstalled its packages from the network at the first Start (about 106 s of a blocked window). Now the build waits longer, asks twice, stops with a plain message, and checks the zip's package tags (Python 3.13). A real cold-disk timeout was not reproduced.
- **On a Mac the Local server starts or says why not** (#684, #690). The pinned llama.cpp build (b10154) was made for macOS 26 only, so on an Apple Silicon Mac with macOS 15 or older Start always failed with a confusing message. macOS now gets llama.cpp b10268 (Windows and Linux keep b10154); after unpacking it is run once, and if it cannot start the panel says why in words. **Nothing in this was run on a Mac.**
- **A keyframed colour or opacity now renders at the frame you ask for** in `render_vse_preview`. Before, frames 1, 30 and 60 all gave the last colour. A preview render also no longer erases a preference change you made while it ran. (#541, #676)
- **A failed `bpy.ops.sequencer.movie_strip_add` on Blender 5.x** ("Context missing sequencer scene") gets a hint on how to set the Sequencer scene or use the data API. Coworker's own tools use the data API and are not hit. (#541, #676)

---

## ⚠️ Known Limits

- **Blender faults, reproduced without the add-on:**
  - **A crash when a modifier's node group is replaced while one of its fields is in text editing (#671, node group replaced during text editing).** Blender, Bforartists and Blender 5.4 alpha all do it. A click on a slider followed by an agent step that replaces the node group can hit it. The report for Blender is still a draft.
  - **The autosave crash (#638, crash on save with library overrides)** is still a Blender fault, as written in the 1.1.44 notes.
  - **Reading a long sound with `resample` and then `limit` returns nothing for parts of it.** Coworker works around it (#696), but the fault is Blender's.
- **Long videos (#693 transcribing a long video, #694 long-video usability, #695 memory per scene copy):**
  - From a slow disk the first transcription can fail after a long read and keep nothing, and the window does not repaint while the sound is read.
  - Find Highlights and Make Chapters show little progress while they work.
  - Auto Captions and Follow Subject inside a short work on the whole long clip. Translate refuses thousands of captions at once.
  - Every scene that holds a 2-hour clip costs 3 to 4.5 GB of memory, so several shorts and vertical copies of one long video need a lot of memory.
  - The first Make Short of a session freezes the window for about 37 s, with no progress and no way to stop. Speed Up on a 10-minute section froze it for 54 s, and Follow Subject pauses it about 15 s at the start (#694).
  - The picks list is copied into every scene copy with wrong times, and Preview and Make Short are still offered there. Ctrl+Z after the chat built a short also removes the picks (#694).
  - On quiet material Make Short often skips Remove Silences with a warning, because the median 47 s window would lose 66 % (#694).
  - Make Chapters on Auto made 67 chapters for 2 hours, with mixed title case. The hook title repeats the first caption, can run five or six lines and can lie over the face (#694).
  - A Translate sent right after a "too big" refusal waited 600 s in silence, and the refusal's advice ("raise to 32K") is wrong (#694).
  - Approval cards appear for read-only steps such as `get_job_status` and `read_edit_sentences` (#694).
- **Mac (#684 Mac start, #685 Mac graphics chip and memory):** the Mac fix was not run on a Mac. Local does not use the Mac's graphics chip yet. The add-on's bundled packages are Windows ones, so on a Mac or Linux the first Start installs packages from the network. Macs older than macOS 13.3 cannot run the bundled build: use Custom with a self-installed llama.cpp (#690). The memory plan assumes nearly all of a Mac's memory is free (#685). On Linux, choosing Vulkan still gives 0 graphics layers (#685).
- **Scripts from the model:** a script can still end Blender or discard the open file by routes the `exit()` fix does not cover: a quit hidden behind `getattr` or strings, one left in a timer or handler, or loading another file (#688, other ways a script can end Blender). Names with quotes can break a few tools (#691, unescaped names in tool code).
- **Small models:** a small model (the 9B) does not load a skill unasked (#311, skills on demand). A small model may repeat a plan step that already worked (#682, empty plan answer).
- **The drag guard holds in 19 of 20 long drags** and cannot see a slider that is held still, because no update reaches Python (#669, drag guard). A step can then run while the button is down.
- **Stop cannot cancel a running render or bake (#419, Stop and renders):** the **X** on the status bar does. This needs a small Bforartists API.
- **Level Voice** is volume riding, not a compressor; it lands below the target on a recording with loud peaks, raises room noise with the recording, and nobody has listened to it yet (see above).
- **Speed Up leaves some things behind (#542, Make Chapters, Speed Up, Zoom To):** chapter markers and the chapter list are not moved by a later Cut or Speed Up. **Cut, Edit by Transcript and Make Short refuse a sped piece.** A second Speed Up or Remove Silences finds nothing more in what was sped up, and Highlights and the scene reader skip retimed strips (they say so in one line). Press **Ctrl+Z** to undo a Speed Up, or use Cut instead.
- **Real-model checks are still in progress** (hand-test list: #652). One real 2-hour run is listed above; the quality of the picks, chapters and Follow Subject on faces and people is not rated yet,. The token numbers in the table above are Coworker's own estimate.
- **Not tried by a person yet:** agent runs with simulated input covered the Highlights panel, Make Short and Level Voice in a window; Frame Inside's sliders, the Make Vertical dialog with Follow Subject and most Ctrl+Z steps were checked only in the background or by unit tests. Please try them on real footage and tell us what looks off.
- **Remaining small findings (#541, video tools findings):** an approval card nobody sees on direct bridge calls is still open.
- **Small ones:** pressing Restart during a Start can start a second server (#678, queued wand and Restart). The lighting tool's second call reports `Key_Light`, not `Key_Light.001` (#691, names in tool code). Level Voice's dialog is about 690 px tall and its title lands over the top bar (#697, Level Voice).
- **Carried over from 1.1.44, still open:** Local checkpoints still re-read the conversation after each one, and the model's extra thinking between steps is off (#545, Local checkpoints). A crash after a timed-out step in unattended Local runs was reported, not reproduced and not confirmed fixed (#591, render and unattended runs). Only Claude Code runs chats at the same time on External Agent. On macOS and Linux use **Use Remote for speech**, because speech set-up is for Windows. Codex CLI, Gemini CLI and Copilot CLI are not recorded yet (#646, agent tool names), so with "only Coworker's tools" on their Coworker tools may be refused;  chats side by side and helper chats were tried by agent runs on External Agent (Claude Code) and Local (9B); Remote is not tried yet. Web-page reading was tried with stand-ins only.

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

**What comes next is the 1.2.0 plan, which closes Tier 4.** The hand tests for 1.1.45 are in #652. Follow along in [#97](https://github.com/Draise14/bfa_coworker/issues/97), the Tier 4 tracker.
