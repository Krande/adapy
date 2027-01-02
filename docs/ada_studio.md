# Ada Studio

adapy is a library first. Everything on this page (reading and converting models, meshing,
clash and joint checks, baking FE results) is adapy code, and the same functions are
yours to call from a Python script, a Jupyter notebook or your own application.

Ada Studio is the web application built on top of it, with adapy as its engine. You can open
CAD, BIM and FE models in the browser, look through them, run checks on them and walk
through FE results, with no installation on the client. A server stores your files and its
workers run adapy to convert, bake and check them.

Its viewer is not limited to the hosted application. Calling `.show()` on a model, a part or
an FE result opens the same viewer from any script: in a browser tab served by a local
viewer server, or inline when the call runs in Jupyter.

!!! note "The websocket viewer was removed"
    `show()` used to be able to start a separate WebSocket server (`ada.comms.wsock`, opt-in with
    `runtime="wsock"`, `ADA_VIEWER_RUNTIME=wsock`, `ada view --runtime wsock` or
    `ada viewer --via wsock`; deprecated since 0.208). It is gone. `runtime="wsock"` now raises a
    `ValueError`: use the default local viewer, or `runtime="static"` for a page with the model
    inlined. The arguments that only the websocket viewer used (`host`, `ws_port`/`port`,
    `server_exe`, `server_args`, `run_ws_in_thread`, `unique_viewer_id`/`unique_id`,
    `liveness_timeout`/`ping_timeout`, `force_ws`, `add_ifc_backend`) are still accepted by `show()`
    but ignored, with a `DeprecationWarning`. `ada view --host/--ws-port` and
    `ada viewer --ws-host/--ws-port` are removed. `RendererManager.start_server()` and
    `send_glb_file_to_viewer()` remain and use the local viewer. In a notebook, `show()` keeps
    showing the inlined page; a two-way notebook viewer is planned.

The screenshots on this page are generated, not taken by hand: each one is a **user story**
in [`scripts/docs/ui_stories.py`](https://github.com/Krande/adapy/blob/main/scripts/docs/ui_stories.py)
that drives the real application (see [Regenerating the screenshots](#regenerating-the-screenshots)).

## Open a model

A model in your storage opens in the 3D view together with its object tree. Here it is an IFC
file of the [topology engine's](architecture/topology_engine.md) demo structure: columns, girders,
stiffeners and decks, organised the way the model's parts are.

![An IFC model opened from storage, with its object tree](screenshots/ada-studio/model.png)

The view is in perspective. **Orthographic view**, in the Desktop UI's **View → Camera** menu and
the classic UI's **Settings → Scene config**, draws it with parallel edges instead: the model is
as tall at the orbit target as it was, zoom and the named views work as before, and labels keep
their size on screen. A fit (**Fit all**, **Fit selection**, a named view) frames the model by its
outline as seen from the camera, so it fills the view with a small margin. The choice is
remembered in this browser, and applies on every viewport, the three.js-free one included.

**Ground grid**, in **View → Display** and **Settings → Scene config**, shows or hides the grid on
the ground plane, also remembered in this browser. Section planes do not cut the grid, so turn it
off for a clean plan cut. A UI shell may also put both toggles on its own toolbar.

A load that replaces the model on screen keeps the camera where you had it: a compile showing
its result again, for one. The camera goes back to its starting view only when the scene is
left empty.

## Select and inspect

Click a member in the tree or in the 3D view to select it. **Object info** shows its
name and where it sits in the hierarchy. **Properties** reads its attributes from the source
file on demand, so the model you load stays lean. From the panel you can hide the member or
everything else, and download the selection as its own file.

![Selecting a member and reading its properties](screenshots/ada-studio/select.png)

## Weight on each side of a section plane

A section plane can also tell what the model weighs on either side of it. Add a plane (**Scene → Clip**, or
**Section** in the Minimal layout), then tick **Weight on each side of Z** (or whatever the plane is called). For each side
the table shows the mass per category the model has and in total, the weight (mass × 9.81 m/s²) and the centre of gravity
(COG), in the model's own coordinates. In the view a marker stands at the centre of gravity of each side, also of the side
that is cut away: **COG above** and **COG below**, or over and under, upper and lower, as the sides are named. The numbers follow the plane while you drag it.

The sides are named by where they are, the upper one first:

| Plane | Sides |
|---|---|
| across Z | **Above Z 12.400** and **Below Z 12.400** |
| across X or Y | **Over X 4.000** (towards +X) and **Under X 4.000** |
| sloped | **Upper side** and **Lower side**, with the normal beneath |

The upper side is the one towards +Z, for a vertical plane +Y, then +X. Beneath the names stands which side is **shown** and
which is **cut away**. Flipping the plane changes only that, no number, and a plane that is turned off has neither. With
several planes the active one counts, on or off, and the others are ignored.

What is counted is what the mass overview counts: the same categories with the same ticks, and only the selection while
something is selected. The masses are the ones stored in the model. **Objects cut by the plane** decides about the objects it
passes through, and no object is ever counted on both sides:

| Choice | An object the plane cuts |
|---|---|
| **Precise** | is split at the plane: each side gets the mass and the centre of gravity of the part that lies there |
| **Fully within** | is on neither side; the line "Cut by the plane, not counted" says how many there are and their mass |
| **Partially within** | counts whole on the side you pick, by where it is |

With each choice both sides, and what is not counted, add up to the mass overview.

A point mass is never split. One that lies exactly in the plane is on the upper side. An object that only touches the plane
is not cut: it is on the side it lies on. Closer than half a millionth of the model's size (its largest distance from the
scene's origin along an axis), and at least 0.001 mm and at most 1 mm, counts as touching. The switch and the choice
start anew in each session: off, and **Precise**. The ticks are remembered in the browser.

An object is split by the volume of its drawn shape. When that shape is not closed, or there is none to read, it is split by
its length or its box, and the notes below the table say how many objects are **split roughly**. A flat sheet, or an object
of which no shape is known, cannot be split: it **counts whole** on the side of its centre of gravity, which the notes say
too. Where nothing is split, they say how many objects are placed by their box or their length, their shape not being
readable. The last note is how many drawn objects have no mass in the model; those are in none of the numbers. **Copy
table** copies both sides as rows for a spreadsheet, with how they were counted, the plane and what is not in them.

## Your files

**Storage** lists the files in the current scope: your personal one, a project, or the
shared scope. Tick a file to load it, and the eye icon marks what is in the scene. A source
such as an IFC, STEP or Genie XML file is converted to a viewable model the first time you
open it. **+** uploads files (or drop them on the panel), creates folders, and starts a new
procedural model, from scratch, from a template or from Excel. The **⋯** on each row holds
that file's own actions.

![Files in your storage scope](screenshots/ada-studio/storage.png)

## FE results

Result files open in the streaming FE viewer: a Code_Aster `.rmed` here, and Sesam
`.SIN`/`.SIF`, OpenCourant `.radanim` and FE meshes the same way. Pick the **field**, the
**component** and the **step** (for an eigenvalue analysis, the mode and its frequency), scale
the deformation, or let the mode oscillate. A time history, such as an
[OpenCourant](fea/software.md#opencourant) explicit run, opens on its last frame, and the
step slider becomes a timeline that **Play** steps through at true time scale. Either kind can
be exported as an MP4 or GIF animation. Each step is fetched on its own, so a result with
hundreds of steps opens as fast as one with a single step.
[FEA → Viewer bake](architecture/fea.md#viewer-bake) explains how.

![Eigenmodes of a Code_Aster result](screenshots/ada-studio/fea-modes.png)

### Sets and properties

The result's named sets and model properties appear in the Scene tree after the loaded
models, in every user interface. **Sets** lists the element sets and the node sets with their
member counts. **Properties** lists each model property the bake carries, such as plate
thickness, material and beam section, with every value and how many elements have it. Which
element has which value is read from the result the first time the tree, or a picked
element, needs it. Node sets are listed for information only, because nodes carry no faces
to isolate. **Colour by** paints the mesh by one of
these properties, also when it has no results.

Select one or more element sets or property values to **isolate** them, together. The
isolated elements keep their result colours and their deformation, the colour legend
measures only what is drawn, and the rest of the model is hidden or shown as its element
edges (**Show the rest as wireframe**). The rest cannot be shown that way when the result
has no element edges. The row menu (right-click) adds rows to the isolation, removes them,
clears it, toggles the wireframe, and hides or shows a set's elements without isolating it
(beams drawn as lines are reached only by an isolation).
Every change is one step in the undo history (Ctrl+Z).

The **Object info** panel lists a picked element's property values and the sets it is
in, each with an **Isolate** button. The same actions are commands in the palette (Ctrl+K),
in the Desktop UI's **View → FEA sets** menu, and work from a panel opened in a window of its
own: **Isolate FEA sets…** (by part of a set's name), **Isolate the picked element's FEA
sets**, **Clear FEA isolation** and **Show the rest as wireframe**.

## Clash and joint check

**Connections → Clashes → Run clash check** finds every place members meet. By default it runs
the **Convex contact** engine: adacpp's compiled clash module, in the browser (WebAssembly),
measures the solids the viewer shows and reports the members that touch or overlap, each with its
contact normal, penetration depth and contact patch. The run is saved beside the model. Where this
viewer's clash module does not load and no worker offers convex contact, or the target cannot be
measured (a node delivered as a provider's mesh), the run falls back to the built-in
**Member connectivity** check and the panel says so.

Member connectivity reads the member model instead of the solids: beam axes that meet at a shared
node, beams whose mid-span lies in a plate's padded bounding box, and plates meeting edge-on. It
finds which members are meant to connect, not where steel overlaps. Pick it from the **checker** list
when that is the question; the choice is kept for the session.

Either way the joints are grouped by type (member kinds, section families, column or girder, the
angle between them) and marked in 3D. Filter the groups, isolate one, and see which
[connection rules](architecture/platform.md#clash-and-joints-adaclash) apply. Here, 12 joints match
the built-in girder-gusset rule, and **generate detail model** builds those details.

![A clash check: every joint in the model, grouped by type](screenshots/ada-studio/clash.png)

## Navigate with a 3D mouse

A 3Dconnexion SpaceMouse (or an older SpaceNavigator, SpacePilot or SpaceExplorer) can fly
the 3D view alongside the mouse. The viewer reads the device in the browser, with no driver
needed, in one of two ways. The status line in **Options → 3D mouse** says which is in use:

- **Gamepad API (no prompt).** Chrome and Edge list a SpaceMouse as a joystick-class gamepad,
  and the viewer reads its six axes from that. Nothing is asked of you and no permission is
  stored. The browser only shows a gamepad to a page once it has been moved there, so
  **push the cap once** after opening the page. The first push may zoom a little before the
  viewer sees the device, if the vendor's driver is running (it can also turn the cap into
  mouse-wheel zoom; while the cap is moving the viewer ignores the wheel and reads the cap
  itself, and an ordinary wheel is untouched). If the status reads **Device found, but no
  axes are exposed**, the browser lists the device but gives the page nothing to read; use
  the next route. Firefox does not list these devices as gamepads and Safari is untested.
- **[WebHID](https://developer.mozilla.org/en-US/docs/Web/API/WebHID_API).** Reads the device
  directly (Chrome, Edge or Opera). The first time, click **Connect SpaceMouse…** and pick the
  device in the browser's chooser; the browser remembers the choice, so later visits
  reconnect on their own, and unplugging and replugging is picked up while the page is open.
  A device opened this way is used instead of the gamepad one.

In the desktop app the device is read natively and none of this is needed.

1. Open **Options → 3D mouse** and tick **Enable 3D mouse**. It is off by default, and while it
   is off the viewer never asks the browser for the device. Until you choose, a device the
   browser already lists (a gamepad you have pushed, or a WebHID device granted before) turns
   it on by itself; switching it off in Options is remembered and stops that.
2. Push the cap once, or click **Connect SpaceMouse…** for WebHID.

The model follows the cap: push it sideways or lift it to pan, pull it toward you to zoom in,
twist or tilt it to turn the model about the orbit target. The view stays level, so a sideways
roll does nothing. The two side buttons fit the whole model and fit the selection (the same
as Shift+A and Shift+F), and **Shift+F** is also how you move the point the view turns about
onto the selection. In the same section you can set the speed, the dead zone around rest, invert
any axis, keep only the strongest axis, lock rotation or panning, and remap the buttons.

On Windows, the vendor's 3DxWare driver may hold the device, which WebHID cannot open. The
gamepad route is not affected by that, so push the cap once and it keeps working. To use
WebHID anyway, quit the driver (the 3DxService process) and connect again.

The gamepad route assumes the browser lists the axes in the device's own order and signs. This
has not been checked on every model: if the view turns the wrong way, use the **Invert**
switches in the same section.

## Marking menu and tool rail

The **marking menu** is a wheel of commands at the pointer. Hold the right mouse button still
over the 3D view for a moment and it opens: move towards a command and let go to run it. Fit
all is up, hiding is to the left with Show all above it, selection is to the right, and the
camera views are below, in a second wheel that opens as you move past **Views**. A list under
the wheel holds Undo and Redo, and, while an FE result is loaded, the set isolation. Let go
without moving and the menu stays open, so you can click a command, or choose one with the
arrow keys and Enter. **Shift+E** opens it from the keyboard, and Escape closes it. A command
that cannot run now stays in its place, greyed, and its tooltip says why. A quick right-click
still opens the object's menu, and a right-drag still pans. The menu is on in the Desktop UI.
In the classic UI, turn it on in **Options → Theme → Marking menu**. Either UI can turn it off
there or in the Desktop UI's **View → Display** menu.

The Desktop UI also has a **tool rail** down its left edge: one button per command, with its
shortcut in the tooltip. A toggle, such as Geometry edges, shows as pressed while it is on.
Right-click a tool to remove it. The button at the foot of the rail (also **Window → Customise
tool rail…**) adds any command, reorders the tools, adds separators and resets the rail to
the default. Your rail is saved with your layout.

## Playback timeline

A replay or an animation shows a transport at the foot of the view, with play, a scrub bar and
the time. It is built for stopping at a precise moment, such as the instant of an impact:

- **Steps.** The **|◀** and **▶|** buttons beside play, and **←** / **→**, step back and forward by
  the size chosen next to them: **1 frame**, 10 ms, 100 ms, 1 s or 10 s. A frame is the next
  sample the replay recorded, so a quick event between two display frames is not skipped. A
  source with no recorded samples steps by one display frame. **Shift** makes a step ten times
  longer and **Alt** makes it ten times shorter. A step pauses playback.
- **Fine scrubbing.** Hold **Shift** while you drag the handle, or pull the pointer up or down off
  the bar, and the drag slows to 1/10. Pull further, or do both, and it slows to 1/100. On a
  touch screen, press and hold before you drag. The speed shows above the handle.
- **Zoom.** Scroll or pinch over the bar to zoom in around the pointer. You can also drag along
  the thin strip above the bar to zoom into that range. The handle then covers the zoomed range
  at full resolution, and the window moves along as playback leaves it. **⤢** shows the whole
  timeline again.
- **Time.** The time reads `mm:ss.mmm`. Click it to type a time to go to, for example `1:23.456`,
  `83.456`, `1500ms`, or `+0.1` / `-250ms` relative to now.
- **Markers.** A replay can put labelled markers on the bar, such as mission stages, weld passes,
  warnings or errors. Hover over a tick to see its label, and click it to go there. **[** and
  **]** (and the ◆ buttons) go to the previous and next marker.
- **Capture frame.** The camera button pauses and saves the view at the exact time on screen as
  `frame_t<mm>m<ss.mmm>s.png`, from either viewport.

![The playback transport: step buttons, step size, the time to the millisecond, markers on the bar, and the same timeline zoomed into 2.5 s](screenshots/ada-studio/playback-transport-precise.png)

The keys work while the transport is on screen. A text field, tree or list with focus keeps its
own arrow keys, and a gallery walk keeps its plain ← / →. While the transport is shown, **Shift+←** / **→** step through the timeline. At other times they
select the tree's siblings. The shortcuts dialog lists all of these keys under **Playback**.

## Cameras and the animation timeline

The **Timeline** panel (**Alt+T**, or "Timeline" in the command palette) holds the scene cameras
and an animation timeline editor. A camera is an object in the scene that you can animate along
the playback clock, look through, and record into. It is drawn as a frustum in the view.

- **Add a camera.** **+ Camera** (or **Alt+C**) adds a camera where the view is, looking where it
  looks. Click a camera in the view or in the list to select it. Double-click its name to rename
  it, untick it to hide it, and **✕** deletes it.
- **Step into a camera.** **View** (or **Alt+V**) makes the view look through the camera, with its
  field of view. **Exit** (or **Alt+V** again) steps out to the free view you had. While you look
  through a camera, its animation plays through the view.
- **Lock to view.** With **Lock to view** on, navigating while you look through a camera moves
  the camera. A camera without keys simply moves. A camera with a key at the playhead has that
  key updated. Elsewhere, the move is held until the time changes, as in other animation tools,
  and **K** keys it. With **Auto-key** on, every move is keyed. With **Lock to view** off,
  navigating steps out of the camera.
- **Move the camera in the view.** **Move** shows the camera's gizmo: **G** moves it, **R** turns
  it, **X** / **Y** / **Z** lock an axis, and **Enter** or **Escape** finishes.
- **Keys.** **K** (or **◆+ Key**) keys the camera at the playhead: the camera you look through,
  else the selected one. With no camera, one is made from the view first. **Alt+K** deletes the
  selected keys, or the key at the playhead. The interpolation list sets how the selected keys go
  on to the next one: *Constant* (a cut), *Linear*, *Ease in/out*, or *Smooth*, a spline through
  the keys. With no keys selected, it sets what new keys get. **Alt+↑** / **Alt+↓** go to the
  next and previous key of any track.
- **Record.** **● Rec** (or **Alt+R**) plays the clock from the start of the play range and
  records the view's camera into the camera at **Rec Hz** samples a second. Navigate as it plays.
  When the clock stops, or you press **Alt+R** again, the take is simplified to keys within
  **Simplify** scene units of what was recorded and replaces the keys in the time it covered. A
  take is one undo step.
- **The timeline editor.** It shows one row per camera, other tracks that panels and plugins put
  on it, and each replay or timed layer on the playback clock as a read-only row. Click a key to
  select it. **Shift**-click adds to the selection, **Ctrl**-click toggles, and a drag over empty
  space selects what the box covers. Drag selected keys to retime them. They snap to other keys,
  the playhead, markers and the **Snap** step. Hold **Alt** to drag without snapping.
  Double-click a key to go to it. Click or drag on the ruler to move the playhead. The wheel zooms
  about the pointer, **Shift**+wheel pans, and **⤢** shows it all. With the editor focused,
  **Delete** removes the selected keys, **Ctrl+C** / **Ctrl+V** copy them and paste them at the
  playhead, and **Ctrl+A** selects all.
- **Play range.** **In** and **Out** set where playing starts and stops (and loops) at the
  playhead. **✕ Range** plays all of it again. **Length** sets how long the camera animation is,
  so there is time to animate in with nothing else on the clock.
- **Save and open a path.** **⤓** saves a camera's path as `<name>.camera.json`, and **Open
  path…** opens one as a new camera.
- **Export a video.** The export button in the panel renders the play range, or all of it, as an
  MP4 or a GIF, through the camera you look through. The FE result export in the Simulation panel
  is filmed through that camera too.
- **Smooth recordings.** A take is smoothed before it becomes keys, so the jitter of a 3D mouse
  does not turn into hundreds of keys. **Smooth** sets how much, in seconds (0 keeps the motion as
  it was sampled). **Simplify** is how far the played-back path may stray from the smoothed motion,
  in scene units. The keys are fitted to the curve that playback draws, so the path stays within
  that distance and has no corners or overshoot.
- **Animated sequences.** **● Record sequence** records everything you do from then on, until
  **■ Stop**: every modelling step in the builder (sheet rows, spaces placed and resized, renames,
  sides left out, doors, equipment, a P&ID applied, a compile and the result it showed, the side by
  side view, the mode) and the camera you fly. The sequence then goes on the timeline. Scrub back
  to 0 and the model is as it was at the start. Play it and the model is built again, step by step
  at the times they were made, while the camera flies as it did. A compiled result is loaded from
  where the compile stored it, and the clock waits for it, so it appears at its time. **Save**
  stores the sequence in your scope under `animated-sequences/`. **Open stored…** puts one back on
  the timeline, and **⤓** / **Open file…** save and open it as a file. Export it as a video like any
  other animation. Text typed into a field (a name, a position, a size) is recorded as it is typed,
  so the replay shows it filling up before it is entered. While a sequence is open, the model on
  screen is its recording: the builder is read-only (the toolbar says **replaying, read-only**),
  edits and **Commit** are refused with the reason, and **Close** closes the sequence and gives you
  your own model back. A saved sequence keeps each step as what changed since the step before, with
  the whole model every 20 steps, so it is a small part of the size it would be with the whole
  model at every step. Sequences saved before this format still open. A sequence recorded on a
  stored procedural model names it (its scope, id and revision), and opening the sequence opens
  that model from storage: the replay shows it under its own name, read-only. A sequence recorded
  across several models opens each of them. One that has been deleted, or that you may not read, is
  listed as such under the open sequence, and the replay shows it as it was recorded.
- **The Sequences tab.** The Scene panel's **Sequences** tab (in every mode, whatever is open or
  loaded; the command palette's **Sequences** opens it) lists the animated sequences of the
  scope you are working in, with each one's length, steps, camera keys and when it was saved. **▶**
  on a row plays it from its start: the model goes back to how it was then and is built again step
  by step while the camera flies as it did. Press it again to pause. Double-click a row, or press
  **✎**, to open it on the timeline editor. **Aa** renames it in place (Enter saves, Escape
  cancels), **⤓** downloads it, and **✕** deletes it with the results kept beside it. **● Record**
  starts a new one, with the camera's **Hz**, **Smooth** and **Tolerance** under **Settings**, and
  **Import…** opens one from a file. The sequence that is open is summed up below the list: **⏮**
  back to its start, play, **Save** (in this scope), **Save as…**, download, close (your own model
  comes back), and each track's steps. Click a step to go to its time, and **✕** deletes it (undo
  with **Ctrl+Z**).

The cameras and their keys are saved in your browser, and every edit can be undone with
**Ctrl+Z**. The camera animation and both video exports work on both viewports: the three.js one,
and the WebGPU viewport without three.js, where the frames are drawn by the WebGPU renderer. Cameras do not roll, and they use the same
perspective or orthographic setting as the free view. A time history in the Simulation panel can also show its steps on a timeline with the
**◆** button beside the export button.

## What else is in it

- **Assets and sources:** project trees that providers publish into a scope, with a
  **Sources** tab next to the scene tree, attributes per object, and geometry roll-ups. The tab
  also lists a project whose tree is published but that has no geometry yet.
- **Groups:** named selections that are saved with the scope and shared with everyone who can
  read it.
- **Procedural models:** cell-model documents compiled into structures, equipment and routed
  systems by the [topology engine](architecture/topology_engine.md), with equipment and system catalogs.
  While the cell builder's resize gizmo (**S**) is on, the selected cell shows its three
  dimensions on the edges facing you, updated as you drag. While moving (**G**), a distance typed
  with an axis locked (**X** / **Y** / **Z**, then **Enter**) moves the whole selection, as one
  undo step.
- **Plugins:** UI shells, panels and URL handlers on the frontend side, and plugin backends,
  artefact contributors and job kinds on the worker side.
- **Comparing the renderers:** **Options > Performance > Measure both views** measures what the open
  model costs to draw with three.js and with WebGPU on your own machine, then puts your view back.
  [Measuring both renderers](architecture/threejs_free_viewport.md#measuring-both-renderers) says
  what is measured and when it ends early.
- **Administration:** users, projects, storage, workers, scheduled audits of conversions,
  and the issue bot that turns failures into tracked issues.
- **Reporting an issue:** **Help > Report an issue** asks what happened, what you expected and
  how to get there (or uses the undo history as the action trail, or the sequence on the
  timeline), and adds versions, console errors, the open models and a screenshot. The report is
  kept in the server's admin-only log (**Admin > Reports**), where an administrator replays the
  sequence and downloads the attachments; the configured issue tracker gets only a short summary
  and a link to that entry. Set the instance's public URL in **Admin > Issues** (or
  `ADA_VIEWER_PUBLIC_URL`) for the link; attachments are stored in the `issue-reports` corpus
  (`ADA_VIEWER_ISSUE_REPORT_CORPUS_SLUG`).
- **Sharing a model with a report:** a user who sends feedback can share copies of the models it
  names with the server's administrators, for that one report. It is off until an administrator
  switches it on (`feedback.share.enabled`, by `PUT /api/admin/feedback/share-settings`), which
  also sets how large the files of one report may be together (`feedback.share.max_bytes`, 2 GiB)
  and all copies with what was converted from them (`feedback.share.total_bytes`, 50 GiB). Only
  the reporter and the administrators can read a copy, and every opening is recorded. A copy is
  deleted when the reporter or an administrator ends the sharing, 30 days after the report's issue
  was closed, and at the latest 180 days after the report. It needs a database. The issue tracker
  gets only the words "A model is shared with the developers".
- **Attaching console lines and the trace to the issue:** a feedback report's console lines and
  recorded trace stay on the server. An administrator can have them attached to the report's issue as
  a zip (**Admin > Issues**, `feedback.attach_logs`, off by default). That happens only when the
  feedback panel said so before the report was sent, and the tracker says, asked just before the
  upload, that its repository is private. The zip is redacted again and leaves out the reporter's
  name and mail addresses. Of the models it says only how many there were and of which kind: their
  names, ids, sizes, dates, checksums and versions are left out, in the console lines too. A short
  number, such as a revision, can stay in a console line. Forgejo attaches it to the
  issue. On GitHub it goes on a draft release named "Feedback logs" and the issue links it: only
  people with write access to the repository can open it, and the token needs the right to write
  contents beside issues. **Admin > Reports** says for each report whether it was attached, or
  why not.

[Viewer platform](architecture/platform.md) and [Frontend](architecture/frontend.md) describe
how it is built.

## Run it yourself

Run the API from any environment that has ada-py, and serve the built frontend from it:

```bash
pixi run -e frontend wbuild-serve                  # builds src/frontend/dist
ADA_VIEWER_STATIC_PATH=src/frontend/dist \
ADA_VIEWER_LOCAL_PATH=./viewer-data \
pixi run -e viewer-api viewer-api                  # http://localhost:8080
```

Without a job queue (`ADA_VIEWER_NATS_URL` unset) everything runs in the environment the API
was started from: file conversions (IFC, STEP, SAT, FEM, ... to GLB and the other targets), FE
result bakes, utilities and component builds, the clash check, asset builds and exports. The
heavy jobs (conversions and bakes) each run in a child process of the same interpreter, through
the same pipeline a worker runs, so a crash or an out-of-memory in a CAD reader fails that job
and not the viewer. Plugins on `ADA_WORKER_PRELOAD` or the `ada.plugins` entry points are loaded
there too, so a tool that starts the viewer from its own environment
(`python -m ada.comms.rest`) offers exactly the conversions and job kinds that environment can
run.

Every local job, of every kind, waits its turn in one queue: first in, first out, with a cap on
how many run at once, and a CPU budget the running jobs share (each job process gets its share as
its thread count, and on Linux its own CPUs). A waiting job shows `queued (n ahead)`. Cancelling it
removes it before it starts. Jobs that take a moment (reading a result deck's inventory,
detailing a few joints, a publish) get one extra lane so they never wait behind conversions. Set
the limits under Settings > Local jobs, at launch (`ada serve api --max-jobs 2 --cpu-budget 50%`,
the same flags on `ada desktop`), or with `ADA_LOCAL_JOB_PROCESSES` / `ADA_LOCAL_JOB_CPU_BUDGET`.
The budget is a core count (`4`), a fraction (`0.5`) or a percentage (`50%`). Defaults: half the
cores, at most 4 jobs, and every core. The settings are kept in the server's storage (or its
database). A launch value wins for that run and is saved. A change applies to the next job that
starts. What still needs a queue: admin audit sweeps (they measure worker pools), and job
kinds that write back to a database or chain onto another pool.

The development stack, with NATS, the API and one worker in Docker, is for working on the
queue and worker path itself:

```bash
pixi run up            # docker compose: deploy/docker-compose.dev.yml
```

### As a desktop app

`ada desktop` runs the same local viewer and opens it in a native window instead of a
browser tab (Windows first). It needs the `ada-desktop` window shell next to ada-py:

```bash
conda install -c conda-forge ada-py-desktop   # once published; until then build it from a checkout:
pixi run -e desktop-shell build-desktop       #   then ada desktop --binary src/desktop/target/release/ada-desktop.exe
ada desktop                                   # optionally: ada desktop model.ifc
```

Pop-outs and dashboard windows become native windows that remember their size and position,
and a 3D mouse works without the browser's device chooser. The viewer listens on a fixed
per-user port so layouts and settings saved in the page carry over between launches; it
stops when the last window closes. See [the CLI reference](cli.md#ada-desktop) for the
options and `src/desktop/README.md` for how the shell is built and what it lets the page do.

## Regenerating the screenshots

```bash
pixi run -e frontend wbuild-serve                   # once: the SPA the server serves
pixi run -e tests ui-stories                        # every story, into docs/screenshots/ada-studio/
pixi run -e tests ui-stories --list
pixi run -e tests ui-stories --story fea-modes      # just one; repeatable
pixi run -e tests ui-stories --theme light          # <story>-light.png
```

The script starts a throwaway Ada Studio of its own: local storage under `.pixi/ui-stories/`,
wiped on every run, with no login, no database and no job queue. It seeds a model and an FE
result, converting and baking them in-process with the same code a worker runs. A story is a
function decorated with `@story("name", "summary")`: it opens one screen in the state a user
would see it, and waits for it to settle. Add a story, then embed
`screenshots/ada-studio/<name>.png` where this page describes it.
