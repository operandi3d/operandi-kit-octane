# Octane Live Bridge (kit)

Renders the Operandi scene live in Octane Standalone (Octane X on the Mac).
Operandi stays the source of the scene; Octane keeps a live copy, renders
it and writes the picture back, and packs an ORBX on request.

Port of the Modo kit **qkLiveBridge 0.8.9** by Leonard Billeke
(MIT). The Octane side is the same Lua service; the Operandi side is the
engine rewritten against plain scene data.

## Getting started

You need Octane Standalone (Octane X on the Mac) with your own licence,
and an Operandi with kit API 3.

1. **Install:** download `octane_bridge-<version>.opkit` from the
   [Releases](https://github.com/operandi3d/operandi-kit-octane/releases)
   page and double-click it (or drop it on Operandi's window), then
   choose **Install and Turn On**.
2. **Start:** open the Octane render view and click the play symbol on
   its picture, then **Open Octane Standalone** when the kit asks. The kit
   finds Octane in the usual places and starts it with the bridge; nothing
   to set in Octane's preferences. The first time,
   Octane opens with its window so you can sign in to your OTOY account;
   later starts have no window. If Octane isn't found, give its program
   in the panel's Octane Program.
3. **Render:** the scene goes over once Octane answers. If it doesn't
   answer within two minutes, the kit says so with Octane's last log lines
   (usually a sign-in or licence question in Octane's window).

Already running Octane yourself? Quit it and let the kit start it, or see
[Octane setup](#octane-setup) to start the bridge from Octane's Script
menu. The panel's Self Test checks the whole chain.

From the source instead: `./package.sh` writes the `.opkit` to `dist/`,
or install this folder with System > Install Kit... Tests:
`cd python && python3 -m unittest discover -s tests`. Licence: GNU
GPL version 3 or later (`LICENSE`), with an additional permission to run the
Lua scripts inside Octane (`LICENSE-EXCEPTION`); see also `DEPENDENCIES.md`.

**Status: stage 2 (kit API 2).** The kit runs inside Operandi: turn it
on, start the service in Octane, then `octane_bridge.live on:true`. Every
0.1 s the live link reads `operandi.scene_snapshot()` (render camera,
materials, environment, meshes with their revision) and sends what changed.
Octane renders through the scene's render camera; navigating in Camera
view through it reaches Octane while you move (the view's eye stands in
for the camera until Operandi moves it on release). With
`octane_bridge.camera source:view` (the panel's "Camera Follows 3D View")
it follows the 3D view (`operandi.view_camera()`) while you navigate, at
the render's width and the view's aspect.
The same navigation drags (Alt+drag and the rest of your preset) also work
on the picture in the Render View: they move the 3D view, and Octane follows
it under the same conditions.

Replicators become Octane scatters (the source mesh once, a matrix per
copy), Mesh Instances share one Octane mesh, and a shader's Visible to
Camera and Cast Shadows off become an object layer. Mesh stacks,
deformers and animation are rendered as they evaluate at the current
frame; subdivision is baked at its render level. A mesh that keeps its
polygons and only moves its points (a deformer, a simulation, sculpting)
goes over as a binary points file after its first OBJ, about five times
faster per frame (service 0.8.40).

**The live frame.** The service hands Octane's render buffer to the view
as a BMP, the bytes as Octane holds them behind a small header: 1 to 2 ms
a frame at HD and about 10 ms at 4K, where a PNG took 80 ms at 960 x 540
and about a second at 4K (measured on an M1 Max with Octane 2027.1). It
needs the `ffi` module of Octane's Lua; without it, and while the
before / after split is on, the service writes a PNG as before (service
0.8.46).

**Starting Octane.** Kits > Octane > Start Octane (`octane_bridge.launch`)
starts Octane Standalone with the kit's own `OperandiLiveBridge_start.lua`, so
the service runs without the Script menu, headless by default (the render
view shows the picture); Start Octane With Window opens Octane's own
window too, and Quit Octane ends a headless one. A headless Octane also
quits by itself about a minute after Operandi is closed (the kit writes
`host` into the bridge folder every 10 s; an Octane with a window stays
open). An Octane already
running without the service can't be reached: the question then names
Script > OperandiLiveBridge_start. The newest Octane in the usual places is used, or
the panel's Octane Program. The kit declares this under `[permissions]
programs`.

**Rendering an animation.** The panel's Render Animation
(`octane_bridge.renderAnimation path:<files> start: end: step: samples:`)
renders the time range frame by frame at full size to the panel's
Animation Files (a run of # takes the frame number; png, exr, tif or
jpg), through the render camera; each frame is saved once it has all its
samples. EXR frames and passes are linear sRGB with nothing cut off at
white, before the imager (exposure, response curve); the other formats
hold the picture as shown. The live link pauses meanwhile and the status line counts the
frames; Stop Render ends it.

**Passes and colour.** The Shader Tree's Render Outputs become Octane
render passes (Depth, normals, diffuse, reflection, refraction, emitters,
AO, motion vectors, UVs, Cryptomatte and more; material-value outputs
have no Octane pass). The Octane Render Passes panel turns on more of
Octane's passes besides them: beauty passes, light passes 1-8, info
passes, Cryptomatte and render layer passes (service 0.8.36). The
render view's Pass list, or
`octane_bridge.showPass name:<pass>`, picks the pass it shows. The panel's
OCIO View ("Display: View" as in Octane's preferences), OCIO Look and LUT
File apply with Apply Colour (`octane_bridge.color`).

**Animation.** `octane_bridge.animation on:true` (Kits > Octane >
Animation Live On) samples the scene's time range into Octane's
animators: scrubbing and playing then send only the time. An edit clears
the animators, Octane follows it live, and the range is sampled again
once the edits rest for a second. Material values (base colour,
roughness, metallic, specular, opacity; not the ones an image or OSL
shader drives), light colours and visibility go along: a mesh hidden for
part of the range stays in Octane behind a visibility switch, and a time
change then only flips the switch. `octane_bridge.motionblur shutter:0.5
alignment:center` turns on motion blur; without Animation Live the
moments around the current frame are sampled for it. A mesh that bends
(a deformer, a simulation) blurs too: each sample carries its points'
speeds, worked out from the next sample, which Octane takes as vertex
speeds. A mesh with its own speeds blurs with those instead, even when it
holds still: a MeshOp writes them as a morph map named `velocity`
(`m.morphs["velocity"] = {point: (vx, vy, vz)}`, metres per second in the
item's own space). This needs an Operandi whose scene snapshot passes
`velocities`.
`octane_bridge.export path:<file.orbx> animation:true` packs an animated
ORBX of the time range. Sampling reads `operandi.scene_snapshot(time=…)`,
one snapshot per frame on Operandi's turn, so a long range takes a
moment.

Lights and environment go along: area, point, spot, directional,
cylinder and photometric lights become Octane lights (an area light an
analytic quad or disk, a spot a sphere light with a cone, a directional light
Octane's directional light), portals portals. A mesh light is its mesh on an
Octane emitter of its own, so the mesh shows as the light, as in Operandi's
renders, and copies of the mesh elsewhere keep their material. A dome light
is added to the environment that lights the scene, and the camera sees the
environment without it; Octane can't add it to an image or to the
daylight, and the status line says so then. An Intensity means in Octane what it means in Operandi (W/sr for
points, spots and photometric lights, W/sr/m² for areas and cylinders,
W/m² for directional lights): measured in Octane 2027.1 against a grey
floor. Kits before 0.8.3 sent the bare number, so lights of older scenes
change: a point is 1.8 times as bright, a directional light a third, an
area light goes by its size. Scenes made with Octane's plug-in keep
theirs. An area light shines all round its front (before: a 60° beam). A
spot is a sphere light with a cone; Throw Distance or Barn Doors in the
light's panel make it Octane's volumetric spotlight. A photometric light's
IES file turns with the light; a Cone Angle on it isn't sent. A point,
spot or photometric light that the camera doesn't see has General
Visibility 0 in Octane (kit 0.8.3), or its sphere leaves a dark spot on the
housing around it; General Visibility in the light's panel overrides it.
Polygons with more than four corners and concave quads go as Operandi's own
triangles (kit 0.8.3, an Operandi whose snapshot has `cuts`): Octane alone
fills a concave polygon over its openings. The environment is its image when it has one;
Physically-based Daylight becomes Octane's daylight with the sun light's
direction, the haze as turbidity, the sun disc's size and the ground's
colour, and its sun light isn't sent a second time. A Constant
environment is one colour all round; the gradients (2 and 4 Color,
Overcast) go as an OSL texture with Operandi's own gradient, or as their
mean colour should Octane not compile it (provisional: the gradient's
orientation in Octane is still to be checked). Needs the service 0.8.15.

A material's Transparent Amount, Transparent Color, Refractive Index and
Refraction Roughness become the transmission, index and roughness of
Octane's Universal material, with Fake Shadows so that direct light passes
(needs the service 0.8.56 and an Operandi whose
scene snapshot has `transmission`). Octane has one roughness, specular and
index for a surface, so a partly transparent one is an in-between.
Absorption Distance, dispersion and scattering inside the glass aren't sent.
Luminous Intensity and Luminous Color make the surface glow (service 0.8.58,
an Operandi whose snapshot has `emission_strength`); a baked animation keeps
the glow of its first frame.

Operandi's own procedural textures (Checker, Grid, Dots, Noise, Cellular,
Wood, Ripples, Weave, Gabor, Poisson Cells), layer blends, gradients and
images through a Texture Locator go to Octane as an OSL texture node in
the base colour and roughness: Operandi writes the shader from the same
evaluated shader tree the viewport draws (`shader_osl.rs`). Graph layers'
node sums aren't written yet; those inputs keep their plain colour.
Needs the service 0.8.12.
Octane reads a shader's images from the bottom up and without turning
sRGB files into light, so the kit adapts the shader (kit 0.8.3; before,
such an image stood on its head and was too bright).

**Compositor** (Kits > Octane > Compositor): comps made of layers over
Octane's render passes, built in Octane as output AOVs, so changing a
layer composites again without rendering again. A layer is a render pass
(by its name in Octane's pass list), a light mixer, a solid colour, an
image or a Cryptomatte matte, each with a blend mode and opacity; or an
adjustment of everything below: every output AOV layer Octane 2027 has
(colour, bloom, glare, lens flare, vignette, chromatic aberration, blur,
sharpen, denoise, map range, clamp, the display transforms AgX, ACES,
Smooth and Basic, and the camera's imager and post processing). Layer 1
is the bottom.

As in After Effects, a layer that blends can carry **effects** that change
only it (Effects and Matte: Add Effect adds the Kind chosen above), a
**track matte** (another layer of the comp, by alpha or luma, inverted or
not; the matte layer is hidden) and **masks** (Masks section): Cryptomatte
by material or object names, rectangle and ellipse as a box from 0 to 1,
each with mode add, subtract, intersect or difference, inverted, feather,
expand and opacity. `octane_bridge.compMask action:pick pickName:<name>
how:add` picks like a click in AE. Any Octane pin of a layer or effect can
be set by name (Octane Pin, Pin Value); once `comp action:types` has run,
the kit checks the names and offers Octane's own blend modes as well. Show Comp
puts a comp in the Octane Render view. The comps are kept with the scene,
in a tag of the render camera. `octane_bridge.comp action:types` has
Octane list the layer nodes and blend modes it has
(`out/comp_layers.json`); the adjustment layers' and blend modes' names
are provisional until checked against it. Needs the service 0.8.13.

**Panels apply themselves**: a change in a kit panel (light, light
linking, kernel, imager, passes, environment, colour, motion blur) goes
to Octane as soon as you let go of the mouse; there is no Apply button
(needs an Operandi whose panel buttons take `auto`).

**Real-time** (the lightning button of the Octane Render view): Octane
2027's real-time mode for the live view, an AI denoiser and upscaler over
few samples (`octane_bridge.realtime on:toggle`). An animation render
turns it off first. Needs the service 0.8.38 or later.

**Octane's version**: the kit needs Octane 2027.1 or newer and the
service script it ships; an older one is named in the render view's
status line and in the log, with what to do.

**Compositor view** (a view's content arrow, Octane Compositor): the comps
as a layer stack like After Effects, one tab per comp, top layer first,
with eye, solo, name, mode, opacity and track matte, the effects and masks
folded under their layer, and on the right a timeline with each layer's
bar and keys, which follows Operandi's time while scrubbing. Add Layer and
Add Adjustment Layer above the stack list every layer kind and every
Octane pass by group; drag a pass from the Octane Render view's pass row
into the stack to make it a layer there. A pass Octane doesn't render yet
is turned on in the render passes settings. Right-click a layer, effect
or mask for all its settings (from qkLiveBridge's comp schema, with
Octane's defaults and ranges) and its commands: add an effect or a mask,
change the pass, duplicate, delete. Each number and the on switch has a
stopwatch: click it to key the value now, click again to remove its keys;
a value that has keys is keyed again when it changes. Press U over the
stack to show only the values with keys of the chosen layer (or of every
layer), and U again to fold them away, as in After Effects. Drag a
number to scrub it: Octane shows the value while you drag, and letting
go keeps it as one undo step. Drag a layer's @ in the Track Matte column
onto another layer to make that layer its matte (the pick whip); the
matte's mode is in the layer's menu. For Cryptomatte, add a Cryptomatte
layer or mask (or a layer's New Cryptomatte Matte), keep it chosen, click
Pick Cryptomatte matte above the render and click the render: the
material (or, with an object type, the object) under the pointer becomes
the matte; Shift adds, Cmd removes, Esc ends. Octane's nodes are named
after the items, so the picked names match. Solo a matte layer to look
at it, or choose Show Cryptomatte Pass in its menu. An adjustment layer
takes masks and a track matte too and then works only inside them, as
in After Effects (Octane composites the layers below it twice). Drag a layer's
name to restack it, its bar's ends or middle to change its frames, and a
key to move it. To draw a mask, choose a layer (or a rectangle or ellipse mask) in
the compositor, press Draw Mask above the render, turn on Region and
drag a rectangle over the picture: the layer gets a new rectangle mask,
a chosen mask takes the rectangle as its new box. Press Draw Mask again
to drag render regions. A rectangle or ellipse mask's Left, Top, Right
and Bottom are values with stopwatches, so the shape can move and grow
over time; the Graph Editor icon under the layers shows their keys in
Operandi's graph editor. Add Layer > Image… adds an image file (PNG, JPEG, EXR, TIFF) at its own
pixel size; its Position X and Y (percent of the frame from its centre),
Scale and Rotation are in its menu and its value rows, with stopwatches
(service 0.8.41: a texture layer with a UV transform). Its Follow Item
pins it to a locator of the scene: the layer sits where the render camera
sees the locator, frame by frame, as a 3D tracker does (needs an Operandi
whose scene snapshot lists locators). A comp can be a layer of another (a pre-comp, Octane's layer group):
drag it from the render view's pass row into the stack, or Add Layer >
Pre-comp; it has its own mode, opacity, effects, masks and track matte,
and a comp never goes into itself. The icons under the layers make a new comp, show the
comp in the render view, open the graph editor for the comp's keys, and
duplicate or delete the chosen layer; a comp tab's right-click menu
renames or deletes it. The render view keeps showing the comp (or pass)
it showed when the kit is reloaded. Needs the stack view of Operandi's
kit API (PR #1030); the icons under the layers and the striped rows need
operandi3d/operandi#1081 and its follow-up.

**Building a look.** Curves, LUT and OCIO Look are effects and adjustment
layers like the others. Curves moves five points of the curve for all
channels and three each for red, green and blue, every one with a
stopwatch; there is no curve to draw. The points for red, green and blue
need the Curve Mode "Each RGB channel". Choose LUT File… in the LUT's menu
takes a .cube file. OCIO Look lists the looks of the scene's OCIO config.
Looks > Keep This Comp as a Look writes the comp to Documents/Octane
Renders/Looks, without keys, bars and pre-comps. Use on This Comp puts its
adjustment layers on top, in place of those of the look before; Open as New
Comp brings all its layers. Copy Effects
and Paste Effects are in a layer's right-click menu. Before / After, in the
menus of a comp, takes effects and adjustments out of the live picture and
puts them back; F9 and animation renders always have them, Save Image saves
what is on the screen. Curves and OCIO Look need the
service 0.8.60.

**Compositor over time.** A layer's opacity, amount and on/off can hold
keys: pick the value in the panel's Timeline section and press Key Value
Now. The keys are ordinary Operandi keys on user channels of the render
camera, where the comps are kept too (`c1l2_opacity` is comp 1, layer 2),
so Operandi's timeline, dope sheet and graph editor show, move and undo
them and they save with the scene; Show Keys selects the camera and opens
the graph editor. Keys on the "Octane Compositor" item of a kit before
0.8.6 aren't read. Changing a keyed value in the panel keys it
at the current time; Remove Value's Keys drops them and keeps the value
of the moment. From Frame / To Frame (Set Layer Range) give a layer its
bar: outside it the layer is off. The live link sends the comps again as
the time changes, and an animation render sends them for every frame.
The Pass drop-down lists Octane's passes.
Geometry is only read again for meshes whose revision changed, and an
Instancer's copies (scatters) only when their revision changed: with an
Operandi that gives scatters a `revision`, the live link reads the scene
with `matrices:none` and asks for the rows of changed scatters alone.
The picture
is `out/frame.png` in the bridge folder (`octane_bridge.status` names it);
the Octane Render view shows it (see below).

## ORBX proxies

A mesh can stand in for an ORBX: the 3D view shows the light mesh, Octane
renders the file. Select the mesh, then *Properties > Octane > Choose
ORBX...*. Its instances and the copies of a Replicator render the ORBX too, with the
same values. A duplicate starts with the values of its original and can then
have its own.

What the ORBX's author left open can be changed per mesh, for example the
paint of a lamp. In Octane, before saving the ORBX:

1. Put an input node (*Texture In*, *Material In*, *Float In* ...) where the
   value should come from: a *Texture In* on the paint's Albedo pin, or a
   *Material In* on the mesh's material pin.
2. Give it a clear name (*Paint*): best that of the material on the light
   mesh. The channel in Operandi shows that name.
3. Give it its usual value: what it has in the file is what renders until
   someone changes it.

Leave the inputs at the top of the file, or on a node graph at the top that
holds the whole model. Deeper ones aren't found.

Choosing the file (and *Read Inputs*, after it changed) makes **user
channels** on the mesh for each input, under *Properties > User Channels*:

| in the ORBX | in Operandi |
|---|---|
| Texture In | a colour; a number when the file has a grey value there. *<name> from* takes it from elsewhere, see below |
| Float In, Int In | a number |
| Bool In | on or off |
| Material In | the name of an Operandi material; empty: the file's own |
| Medium In, Emission In | the name of the material whose medium or emission it takes |
| Transform In | position, rotation and scale, on top of the file's own |
| Projection In | 0 the file's own, 1 mesh UV, 2 box, 3 spherical, 4 cylindrical, 5 XYZ to UVW, 6 triplanar; and a size, which 2, 4 and 5 use. 6 is for the images of Octane's *Triplanar* texture, any other image shows one flat colour with it |
| Geometry In | the name of an Operandi mesh, which may be hidden |

**A colour from a material.** A *Texture In* that is named like a material of
the light mesh (*Paint*, or *Paint Color*, *Paint Roughness*) starts linked to
it: *Paint from* holds the material's name, and the ORBX has the material's
colour, with its image or texture layers. So the paint is changed in the
Shader Tree, with the colour picker, and the 3D view shows it too. The field
takes any material's name, `Paint:roughness` for another of its values, or
the path of an image. Empty, the numbers above it count. *Link Materials by
Name* links again, and puts whole materials on the *Material In* inputs.

**Names go from the whole to the part**, with `_` or a space between the
words. *body* takes the material *body*, or else one whose name starts
with it (*body_white*). *body_trim*, when the file has that input
too, takes *body_trim_red*: the name that fits best wins. *body_trim*
without a material of its own takes the one named *body*.

**An input can follow another.** `=body` in *handle from* (or in a
*Material In*) gives it what *body* has: a material, an image or the
numbers. Without an input *body* it follows the first colour whose name
starts so, such as *body_trim*. A *Material In* can follow a colour
only while that comes from a material. A kit or a script can say it once per
mesh, also before Octane has read the file:
`octane_bridge.proxy action:follow input:handle,hinge value:body`. Any
value of its own ends it for that input, *Link Materials by Name* brings it
back.

They are channels like any other: key them, wire them in the Schematic,
undo them. Keys and wires also go into rendered animations, *Animation Live*
and an animated ORBX. A channel left at the value it started with sends
nothing, so Octane keeps what the file has there, also an image.

- *Edit ORBX* opens the file in a second Octane. Once saved there, the live
  link loads it again.
- *Save as ORBX...* writes the selected meshes with their materials as an
  ORBX and uses it in place of the first of them, whose place is the ORBX's
  origin. The colour of every material becomes a *Texture In* of its name.
  Octane has to be connected.
- Scenes of Octane's plug-in keep the materials linked with *Add Material
  Pins*.
- A material that no shown mesh uses comes with its plain values; its images
  and texture layers only from a shown mesh.
- An input that names something missing keeps the file's own, and the
  status line says so.
- Octane holds one copy of the ORBX per set of values: twenty lamps in two
  colours are two copies.
- For scripts: `octane_bridge.proxy action:file file:<orbx> item:<id>`,
  `action:set input:Paint value:0.8,0.1,0.1` (or `value:Lacquer`),
  `action:save file:<orbx>`, `action:reset`.

## Render passes in one ORBX

For a render farm that renders animations and bills by file size.
`octane_bridge.exportPasses path:<file.orbx>` packs Operandi's render
passes into one ORBX in which every frame is a pass:

- `groups:` names the pass groups, comma separated; left out, it is the
  one the pass table shows. Several groups give every combination of
  their passes, the last group changing fastest. `passes:` keeps only
  the passes named.
- Everything the passes share is stored once. What differs (materials,
  textures, lights, visibility, camera, environment) hangs on Octane
  switches. Each group has one selector, *Render pass Finish (1 Red, 2 Wood)*,
  so the passes can be switched by hand in Octane too: remove the
  selector's animation and set its number.
- The selectors are keyed: frame 0 is the first pass. The farm renders
  frames 0 to n - 1 at the scene's frame rate, which the ORBX carries.
  `<file>_passes.txt` beside the ORBX lists which frame is which pass.
- An ORBX stores its files as they are, so meshes go in as compressed
  binary FBX instead of OBJ text (a third or less of the size). Meshes
  Octane subdivides, with extra vertex maps, or deformed since the live
  link started are stored in the scene itself as before. Textures go in
  unchanged: the report names the largest files.

Limits: every pass is a still at the current time, without motion blur.
The Render ticks of the pass table and its combinations aren't read
(Operandi has no query for them): name the passes, or turn combinations
into a group with *Combinations to Group*. Operandi's own renders ignore
Visible, which is for its 3D view; here an item whose Visible is in one
of the groups is shown and hidden by it.

## Shots in one ORBX

`octane_bridge.exportShots path:<file.orbx>` packs the shots ticked in
*Render > Shots* into one ORBX, each as a render target of its own.
`shots:SH010,SH020` takes these shots instead.

- A render target has the shot's camera, passes and actions, animated
  over the shot's own frames: order SH010's frames 1 to 24 from the render
  target `SH010_Red_Day` and you get what Operandi renders for them.
  `<file>_shots.txt` beside the ORBX lists the render targets and their
  frames. Before the first and after the last frame a shot holds still.
- A shot that picks several passes in a group gives a render target per
  combination, named `code_passes`.
- What several shots share is stored once: meshes, images, materials and
  objects that are the same. What moves or looks different in a shot gets
  nodes of its own, which are small, over the same mesh and image files.
- Every shot starts from the scene as it is: a pass group it leaves
  *(as is)* shows its own pass, whichever shot came before.

Limits: Operandi's CSV of the shot list, which this reads, has neither
the combinations left out with *Skip* nor the *Names* template: skipped
combinations are packed too, and names are always `code_passes`. A mesh
that changes its shape is stored once per frame, compressed like the
others; Octane's log may say "Unsupported geometry file format for mesh
nodes" when the time changes, the shape is right all the same.

## Commands

| Command | Does |
|---|---|
| `octane_bridge.live on:true\|false\|toggle` | starts or stops the live link |
| `octane_bridge.sync` | sends the whole scene again (another Octane project) |
| `octane_bridge.render action:pause\|resume\|restart\|toggle` | render control |
| `octane_bridge.export path:<file.orbx> animation:true\|false` | packs an ORBX in Octane, animated over the time range |
| `octane_bridge.exportPasses path:<file.orbx> groups:<names> passes:<names> targets:true\|false` | packs the render passes into one ORBX, a frame per pass ([below](#render-passes-in-one-orbx)) |
| `octane_bridge.exportShots path:<file.orbx> shots:<codes>` | packs shots of the shot list into one ORBX, a render target per shot ([below](#shots-in-one-orbx)) |
| `octane_bridge.animation on:true\|false` | Animation Live |
| `octane_bridge.launch [headless:false]` / `octane_bridge.quitOctane` | start Octane with the service (without its window unless headless:false) / quit a headless one |
| `octane_bridge.renderAnimation path: start: end: step: samples:` / `octane_bridge.stopRender` | renders the animation to files |
| `octane_bridge.showPass name:next\|previous\|beauty\|<pass>` | the pass the render view shows |
| `octane_bridge.color view: look: lut: strength:` | OCIO view and look, LUT file |
| `octane_bridge.motionblur shutter:<frames> alignment:before\|center\|after` | motion blur (shutter 0 = off), kept with the scene on its render camera and given back when the live link starts |
| `octane_bridge.camera source:view\|render` | camera follows the 3D view or is the render camera (default); also the panel's "Camera Follows 3D View" |
| `octane_bridge.region x0: y0: x1: y1:` | render region (0..1); no values renders all |
| `octane_bridge.pick mode:object\|material\|focus\|whitebalance x: y:` | the render view's pickers (0..1 from the top left) |
| `octane_bridge.scale value:-1280\|0.5\|...` | preview size: -n fits the longer side into n pixels, a fraction scales the render size |
| `octane_bridge.clay value:normal\|clay\|color` | Octane's clay mode (also the Kernel page's Clay Mode) |
| `octane_bridge.kernel type:pathtracing\|directlighting\|photontracing\|pmc\|info samples:<n>` | Octane's kernel and its sample limit (also the Kernel page's Kernel choice) |
| `octane_bridge.saveImage path: when:now\|done fmt:` | saves Octane's picture (the panel's Image File when no path) |
| `octane_bridge.snapshot name:` | keeps Octane's picture to compare with (Snapshot 1, 2 ... without a name) |
| `octane_bridge.compare on:true\|false\|toggle value:<snapshot>\|Newest` | the snapshot over Octane's picture up to a line |
| `octane_bridge.compareLine x: y:` | moves the line (0..1 from the top left) |
| `octane_bridge.deleteSnapshot name:` | deletes a snapshot (the one chosen in Compare With when no name) |
| `octane_bridge.light action:apply\|reset <setting>:<value>` | Octane's settings of the selected lights (see Octane Light) |
| `octane_bridge.lightLink action:apply\|reset\|open sun: environment: pass1..pass20:` | light linking of the selected objects (see Light Linking) |
| `octane_bridge.selftest` | checks in Octane that what the live link sent arrived; the answer comes as lines and in the status |
| `octane_bridge.status` | service, link state, picture path |
| `octane_bridge.panel name:<panel>` | opens a kit panel (live, linking, kernel, imager, passes, environment, animation, batch, comp, compare) as a floating popover near the pointer; the circle in its title strip pins it, and pinned ones stay when another opens (needs an Operandi whose popovers take kit panels; an older one says "no panel" in the status line) |

## Octane Light

Select a light and open the Octane tab in Properties. It has what the
light's kind has in Octane: Analytic Light (on by default; off, an area
light becomes Octane's Quad Light and a point light its Sphere Light),
Toon Light (point, directional), the visibility switches (shadow,
general, specular, scattering, transparent emission, post volume),
surface brightness, double sided, light pass ID, sampling rate, the
analytic spread, normalize and falloff, and the spot's throw distance and
barn doors. Whether the camera sees the light and whether it casts
shadows are the light's own settings in Operandi.

Each row is a channel of the light (`octane.lightPassId` and so on),
which the first change adds. It is saved with the scene, and takes keys
and links like the light's other channels. A light without the channel
keeps Operandi's own or Octane's default. "Operandi's Values" takes all of
them off the selected lights.

Keyed values go into animations and the ORBX as keys on Octane's nodes.
Analytic Light and Toon Light can't: they make it another light, so an
animation keeps the first frame's. A single frame, and the live link while
you scrub, always have the value of their time.

Up to kit 0.8.6 a panel kept these in a tag of the light (`octaneLight`).
When the live link starts, or the scene is opened with it on, they move to
channels in one undo step. Visible to Camera and Cast Shadows set there
stay in the tag and still count, until "Operandi's Values" removes them.

## Light Linking

Octane links lights by their light pass ID. Give a light its ID in
Properties > Octane (Light Pass ID, 1-20), then select objects and open
Octane > Light Linking (or the linking button in the view): its switches
say which lights light them (Sunlight, Environment, Light Pass 1-20).
"Apply to Selected" keeps the mask in each object (tag `octaneLightLink`,
saved with the scene) and sends it as the object layer's light pass mask;
"Every Light" takes it off. The kernel page's Light ID Mask Action can
turn the masks around for the whole render.

A light's own Light Linking in Operandi (Control Light Linking with an
Item Group, Include or Exclude) goes along by itself, also for the
daylight's sun and for a Replicator's copies, which follow the mesh they
copy. Octane knows lights only by their pass ID, so lights with the same
links get an ID that no other light has, from 20 down. An ID set by hand
stays if no light with other links has it; the status line says when a
light got another one, and when there are more different links than IDs.
Both work together: an object is lit by a light when the links and the
panel's switch for the light's own ID allow it. The environment can't be
linked, so neither can a dome light. As in Operandi, an object that a
light doesn't light doesn't cast that light's shadow either (Octane's trace
sets); what the panel's switches turn off still does.

## Textures

Only image files that exist and are not empty go to Octane: Octane stops
at a dialog for a missing file and crashes on an empty one (cloud storage
keeps 0-byte placeholders for online-only files). A path that doesn't
work is looked for again: replacements from `path_map.json` in the bridge
folder (`{"D:/Textures": "/Volumes/Data/Textures"}`, the longest prefix
wins), the part from "Dropbox/" on under the home folder, and the file
name in the folders listed under `"search"` in `path_map.json`. What
isn't found is named in the panel's status line; the material goes
without it.

## Render view

Any view area's content arrow (top right) lists **Octane Render**, and
Kits > Octane > Render View puts it in the active view. It shows Octane's
frame as it renders, with zoom (wheel), pan (middle button or drag), Fit
(F, double-click) and 100%, the samples and times under it, a render
region dragged in Region mode, and To Render Window to keep a frame for
saving. Its tool row follows qkLiveBridge's render view, with its icons:
Live, Pause and Animation Live (drawn pressed while on), Sync, the
preview size (Fit 960/1280/1920, 25/50/100 %), Octane's passes as a row
of buttons under the picture (as in Octane Standalone; click one to show
it), the four pickers (object selects the item, material names its material,
focus sets the focus distance, white balance makes the clicked pixel
neutral), Export ORBX, Save Image, Self Test and Status. The pickers cast a ray through the
camera the bridge sent against the scene's meshes, as qkLiveBridge's
picker.py does (Replicator copies are not picked yet). The view reads
`ui/view.json` in the bridge folder: the service's status with the kit's
state on top.

**Snapshots and Compare.** Keep Snapshot saves Octane's picture as it is
now as a PNG in `Documents/Octane Renders/Snapshots`. Compare lays a
snapshot over the live picture: the snapshot left of (or above) a line,
Octane's picture beyond it, also while it renders. Compare With, under the
picture, chooses the snapshot; Newest follows the last one kept. The line
follows Position in the panel Octane Compare (Kits > Octane > Compare
Renders) while you drag it, and Place Compare Line puts it where you click
the picture. A snapshot of another preview size is fitted to the live one.
A kit can't take a drag on the picture or write text on it, so the line
itself can't be dragged and the names are in the panel's status. Compare
starts switched off; snapshots, position and direction are kept.

The panel "Octane Live Bridge" groups its buttons and fields by Octane,
Live, Render, Animation and Colour, with the same icons.

The picture is Octane's frame only while it belongs to the scene: with the
live link off, the Octane service gone, or before the first frame of this
session's scene has arrived, the view is black with a play symbol instead
of Octane's last picture (perhaps of another scene). A click on the
picture (or Live in the tool row) starts the live link, or Octane when
the link waits for it (needs an Operandi whose views take `click`). The kit keeps that picture in `ui/frame.png`, a copy of
`out/frame.png` while it is current.

The line under the picture reads like Octane's own: what is shown, how far
the frame is (Complete (256) once it has all its samples), mega-samples
per second, time and time left, graphics memory used and in all, meshes,
triangles and the size Octane renders at.

**Octane settings.** Buttons in the tool row open a panel each for
Octane's own settings that Operandi's scene has no place for:

- **Kernel:** the kernel type, diffuse, specular and scatter depth, GI
  clamp, ray epsilon, filter size, AO distance, alpha shadows, alpha
  channel, keep environment, adaptive sampling (with pixel grouping and
  expected exposure); path tracing (path termination power, coherent
  ratio, static noise, caustic blur, irradiance, nested dielectrics,
  overlapping volumes, white light spectrum); direct lighting (GI mode,
  specular depth); PMC; photon tracing; info channels; light (light
  sampler, direct light rays, neural radiance cache, AI light update,
  light ID mask action); deep image; performance (parallel and tile
  samples, net traffic, subdivision level, LOD bias).
- **Camera Imager:** exposure, hotpixel removal, vignetting, saturation,
  ACES tone mapping, highlight compression, clip to white, neutral
  response, gamma, response/gamma/LUT order, the denoiser (Octane AI or
  Open Image Denoise as the imager's denoiser node, quality, volumes,
  prefilter, on completion, sample limits, blend), the upsampler (linear
  or MetalFX, source size), and post processing (cutoff, bloom, glare with rays, angle
  and blur, spectral intensity and shift, chromatic aberration, lens
  flare). White balance comes from the picker; OCIO and the LUT from the
  Colour section of the main panel.
- **Passes:** render layer, cryptomatte bins, info pass samples,
  and which pass the view shows.
- **Environment:** importance sampling, cast photons, medium radius, and
  the daylight's sky model, turbidity, power, sun intensity and size and
  north offset.

**Octane as Operandi's renderer.** *Kits > Octane > Render with Octane*
(or Octane as the Renderer on the Render item) makes Octane the scene's
renderer and opens its settings. Needs an Operandi built from main on
30 December 2026 or later (3afba09a2; older ones refuse this kit) and
Octane restarted once for the service 0.8.53.

- **Render (F9) and Render Range** go through Octane: the full picture in
  its full size, up to Kernel > Max Samples, with a preview while it
  renders. The scene is the one from the start of the frame, so work can
  go on. Finish early keeps the samples so far. If Octane isn't running,
  it is started. The render's notes give the samples Octane took; the
  `samples` of Operandi's own render result is the scene's number.
- **The Render item** holds every value of the four pages in the tabs
  Kernel, Imager, Passes and Environment. Rows the chosen kernel doesn't
  have are greyed. Each change is one undo step, is saved with the scene
  and goes to the live picture. The panels show the same values.
- **OCIO and LUT** are in the Imager tab, saved with the scene: the
  config and LUT files, and the config's own views and looks. A scene that
  sets none leaves Octane's as they are. Each tab has a Defaults button.
- **Preview window and 3D views:** with Octane as the renderer the Preview
  (F8) shows Octane's picture, and a 3D view does with Octane picked in
  its Display menu. The live link turns on if it was off, looks through
  that view and follows the camera, edits and settings. Octane draws one
  picture, so the newest view has it and an older one says so; the kit's
  own render view shows the same picture meanwhile. Live Preview Size
  sets the share of the view's pixels Octane renders.
- **Without a window** `operandi-mcp --kits` renders with Octane too.
- **The live link rests** during a render and catches up two seconds
  after the last frame.
- **Apply Imager** (on): the picture has the Imager's exposure and tone
  mapping, stored as linear light. Off: the light as Octane renders it.
- **Older scenes:** settings on the render camera or on the test versions'
  Octane Settings item count for a render at once. They move to the Render
  item with *Render with Octane*, when the live link starts or when a
  settings panel changes something.

Limits: one picture (no Render Outputs from Octane's passes yet); a render
region renders the full picture; the comps are the open scene's, not the
frozen ones. In a view: no distances, so handles hide behind Operandi's
own surfaces; the Preview's filters don't reach Octane; a view through the
render camera has its depth of field but not its film offset.

Choices are drop-downs. Options whose Octane default differs between
kernels (or environments) are only sent once you set them, so the other
kernels keep their own values. The Kernel page shows only the values
the chosen kernel has (read from Octane 2027.1's kernel nodes; needs an
Operandi with `operandi.panel_hide`, an older one shows them all). The pin names were checked against
Octane 2027's nodes (service 0.8.34 wires the denoiser and upsampler
nodes into the imager).

Apply sends the page and keeps it with the scene (on the Render item); Octane Defaults goes back. The defaults are Octane's
own: a node is only touched once one of its values differs, so a kernel
keeps its own depths until you change them. The kernel type, the clay
mode and the preview size are kept with the scene too, and come back
when it is opened again. Kernel type and samples stay in the tool row.

The Kernel page has every value pin of Standalone's five kernels, except
Direct Lighting's AO ambient texture, which takes a texture node. Light IDs
and Light Linking Invert are text: `s` (sunlight), `e` (environment) and the
light pass IDs 1 to 20, for example `s e 1 3-5`. Toon Shadow Ambient is one
grey value (a panel field has no colour). Needs the service 0.8.16, which also gives the render
target its camera imager (before, OCIO, the LUT and the white balance
picker had no imager to work on).

## Folder

| Path | What |
|---|---|
| `kit.toml` | manifest (API 2: Python part, commands, bridge folder permission) |
| `python/octane_bridge/__init__.py` | the kit module: start/stop and the commands |
| `python/octane_bridge/textures.py` | finding image files (`path_map.json`), what's missing |
| `python/octane_bridge/checkup.py` | the self test's report |
| `python/octane_bridge/viewtools.py` | the render view's pickers, preview sizes, clay modes, status line and the files it reads |
| `python/octane_bridge/snapshots.py` | render snapshots and the picture Compare shows |
| `python/octane_bridge/pages.py` | Octane's own settings pages (kernel, imager, passes, environment) and where they are kept |
| `python/octane_bridge/compositor.py` | the comps: layer kinds, effects, pins, the service's `comps` op |
| `python/octane_bridge/comp_masks.py` | masks (Cryptomatte, rectangle, ellipse, drawn as PNG) and track mattes |
| `python/octane_bridge/comp_time.py` | the compositor over time: keyed layer values on user channels, layer ranges |
| `python/octane_bridge/versions.py` | whether Octane (2027.1 or newer) and its bridge script fit the kit; a note in the status line when not |
| `python/octane_bridge/comp_stack.py` | the Compositor view's layer stack (ui/comp_stack.json) and its edits |
| `python/octane_bridge/renderer_settings.py` | the same settings as rows of the Render item; writes the `[[renderer]]` tables in kit.toml |
| `python/octane_bridge/render_frame.py` | one frame for Operandi's Render (F9) and Render Range; the live link rests meanwhile |
| `python/octane_bridge/live_view.py` | Octane's picture in Operandi's Preview window or a 3D view |
| `python/octane_bridge/comp_menu.py` | the Compositor view's right-click menus: settings with stopwatches, commands |
| `python/octane_bridge/comp_schema.py` | each layer kind's Octane pins (labels, defaults, ranges) and the AOVs a pass layer reads, from qkLiveBridge's comp schema |
| `icons/*.svg` | the toolbar and panel icons, from qkLiveBridge's icons.py (realtime.svg and matte.svg are the kit's own) |
| `python/octane_bridge/live.py` | the live tick: snapshot, geometry for changed meshes, one batch at a time |
| `octane/OperandiLiveBridge_service.lua` | the Octane side: reads batches, keeps the "Operandi ..." nodes in step, saves frames, exports ORBX (qkLiveBridge's, 0.8.11 adds the colour environment and the daylight's sun direction, 0.8.12 OSL textures, 0.8.13 the compositor's layer checks, 0.8.14 the white balance picker, 0.8.15 the kernel type, 0.8.16 the camera imager and the settings pages, 0.8.17 nodes named "Operandi ..." instead of "qkLB ...", 0.8.18 the name Operandi LiveBridge: files, service graph and the bridge folder `OperandiLiveBridge`, 0.8.19 bit-mask pins, the render layer node and render AOV and geometry node types by name, 0.8.20 a reset keeps the render target's settings nodes (imager, post processing, render layer, LUT), 0.8.21 a reset no longer destroys the service's own graph, 0.8.22 the visible environment survives a reset, 0.8.40 points-only updates of deforming meshes, 0.8.41 image layers that move, 0.8.42 the first frame of an animation render waits for its own image, 0.8.43 and 0.8.44 the shutter alignment takes on a new node, 0.8.45 files replaced on Windows too: heartbeat, status and frames, 0.8.46 the live frame as a BMP straight from Octane's render buffer instead of a PNG, 0.8.47 the node catalog for the Schematic, 0.8.48 Octane's constants and enum pin details in it, 0.8.50 moves paced by finished frames, and no BMP while the view shows the shared frame, 0.8.51 a waiting save can be taken early or dropped, 0.8.52 a selector per pass group and smaller mesh files in the ORBX, 0.8.53 shots as render targets in one ORBX, 0.8.55 glass and the index of refraction on Operandi's own materials, 0.8.56 spots as sphere lights, IES files that turn with the light and light through glass, 0.8.57 a constant environment after a gradient or an image, 0.8.58 glowing materials, 0.8.59 inputs of ORBX proxies, and proxies on copies, 0.8.60 curves and OCIO looks in comps) |
| `octane/OperandiLiveBridge_start.lua` | starts the service in the open Octane project |
| `octane/OperandiBatch.lua` | the batch Octane: a second Octane without a window that renders the queued jobs one after another |
| `python/octane_bridge/pass_export.py` | the render passes as one ORBX: the frames, switching the scene through them and back |
| `python/octane_bridge/shot_export.py` | shots of the shot list as one ORBX, a render target per shot |
| `python/octane_bridge/fbxfile.py` | meshes as small binary FBX files, for ORBX exports |
| `python/octane_bridge/batch_queue.py` | the render batch's queue, jobs and states (`batch/` in the bridge folder) |
| `python/octane_bridge/ocio.py` | an OCIO config's views and looks for the panel's drop-downs |
| `python/octane_bridge/picking.py` | the pickers' kept shapes and the search off Operandi's turn |
| `python/octane_bridge/exchange.py` | the bridge folder: batches, status, heartbeat, mesh files |
| `python/octane_bridge/objfile.py` | meshes as content-named OBJ files |
| `python/octane_bridge/ops.py` | camera, film, material, environment ops from a snapshot |
| `python/octane_bridge/sync.py` | what changed since the last batch |
| `python/tests/` | `python3 -m unittest discover -s tests` from `python/` |
| `PROTOCOL.md` | the published protocol (KIT-3) |

## Octane setup

Not needed when the kit starts Octane (Getting started, step 2). Only to
start the bridge in an Octane you opened yourself:

1. In Octane, Preferences: set the Scripts path to the kit's `octane`
   folder (the installed kit's folder: `operandi.kit.openFolder`). Restart
   Octane once.
2. **Script > OperandiLiveBridge_start**. It places a hidden service node in the
   project and starts rendering "Operandi Render Target". Run it again after
   opening another Octane project.

Each user needs their own Octane licence. The kit uses only Octane's Lua
scripting API in Octane's own process; it contains no OTOY SDK code.

## Snapshot

`operandi.scene_snapshot()` (the core query `operandi.scene.snapshot`)
answers render size, the render camera (`world` rows with row 2 the
camera's back, horizontal `fov`, `lens_shift`, `focus_distance`, `dof`,
`aperture_radius`), materials by tag (albedo, roughness, metallic,
specular, opacity and image files), the first environment image, and every
mesh with `id`, `visible`, `world` and `revision`.
`scene_snapshot(geometry=[ids])` adds points, polygons, tags, UVs and
normals per polygon corner for those meshes. It also carries the
lights, Replicators (`scatters`), Render Outputs and the time range;
`scene_snapshot(time=…)` reads another moment. `Sync` also takes the
physical camera form (`focal_length`, `aperture`, `film_fit`), which
`tools/push_test_scene.py` uses.

## Octane nodes for the Schematic (groundwork)

**Solo Node** (Kits > Octane > Solo Node, or its button on the Render
View; `octane_bridge.solo`) shows only the Octane texture node selected in
the Schematic. Octane gets the material with that texture as its colour and
renders the info channel Diffuse Filter: no light, shading, noise or tone
mapping, so other objects show their plain colours too. The scene isn't
changed and nothing is saved with it. Again on the same node turns it off,
on another node moves it there. A node that isn't wired yet shows on its
group's material. Files (animation, batch, export) wait until it is off.

Kits > Octane > Read Node Types (`octane_bridge.nodeCatalog`) asks the
running Octane for every node type it makes, with its output type and its
input pins, types and defaults, and Octane's number constants (service
0.8.48, `out/node_catalog.json`), so the list always matches the Octane in
use. (The texture nodes under Add Node are a fixed pick from such a list.) `node_catalog.py` turns it into node kinds with typed ports in the
node graph's terms (value pins as `number`, `integer`, `boolean`,
`vector3`, `color3`, `text`; other pins as kit types `octane.texture`,
`octane.material` ...) and a header family.

An Octane Node Tree layer now also takes **format 2** (`node_graph.py`):
flat nodes with ids and positions plus a wire list, so a node can feed
several pins and the graph keeps its layout. Format 1 (the nested tree the
plug-in converter writes) is still read and sent as before; format 2 is
checked (missing nodes, two wires on a pin, loops, and with a catalog
unknown pins and wrong types) and sent as format 1.

## Octane's materials as Shading Models

With an Operandi that has renderer Shading Models (operandi3d/operandi#3138)
and Octane as the renderer, a Material's **Shading Model** also lists Octane
Universal, Diffuse, Glossy, Specular, Metallic and Toon. The Material keeps
its rows, textures and masks; what Octane has beyond them (BRDF Model,
Coating, Film Width ...) appears as more rows, and rows Octane has no use
for are hidden. Transparent Amount makes glass of Octane Universal only;
Octane Specular is glass already, in the Diffuse Color. Octane Toon starts with
Toon Light Mode at Camera light; at Toon lights it is black unless the scene
has a Toon Light. Luminous Intensity
reaches Universal and Diffuse, the two with an emission pin. The fields of a
model take no textures or node wires; the layers under Add Layer > Octane do.

Where two Materials are blended, Octane gets Operandi's own material for the
blend. It needs an Operandi whose scene snapshot has `shader` per material;
without it the models show as Octane Universal with the Material's values.

Other renderers draw such a Material as Principled. `materials.py`
(`MODELS`) makes them from the same list as the layers.

## Transparent Background

**Transparent Background** in Operandi's render settings turns on the
kernel's Alpha Channel, in the preview and in renders. Off, the kernel's own
Alpha Channel setting counts. It needs an Operandi whose scene snapshot has
`render.transparent_film`; with an older one the checkbox does nothing and
the kernel's setting still works.

## Octane nodes on the material board

With an Operandi that has kit nodes (operandi3d/operandi#1412; older
builds refuse this kit), Kits > Octane > Add Node adds Octane texture
nodes to the Shader Tree: Image Texture, RGB Color, Float, Mix Texture,
Multiply Texture and Invert Texture, and 96 more in submenus: Noise,
Pattern, Field, Geometry (dirt, curvature, falloff ...), Image, Mapping,
Colour and Math. Each is a Shader Tree item that
doesn't shade on its own; sort them into Folders inside the Material
Group if there are many.

On the Material Group's board, drag from a node's output onto a texture
pin of an Octane material (Albedo/Diffuse, Roughness, Metallic, Specular,
Opacity, Transmission, Sheen, Coating) or of another node (Mix, Multiply,
Invert). Pins only take Octane textures (`octane_bridge.texture`). A
material with wired pins goes to Octane as a node tree: the wired pins
use the nodes, the others keep the material's values. Texture layers
above it in the Shader Tree don't reach those trees.

A node's transform is Position, Rotation and Scale Factor per axis, as an
item's (metres where the texture lies in the scene, plain numbers in UV
space); its projection is a drop-down. Options have Octane's own names.
Only values that differ from Octane's defaults are sent.

`materials.py` (`NODE_KINDS`) holds the first six nodes; the others come
from Octane's own list: `node_kinds.py` picks them from the
`node_catalog.json` Read Node Types writes and keeps their pins in
`octane_textures.json`. `kit.toml` is made from both. To add nodes, list
them in `GROUPS`, then run `python3 python/octane_bridge/node_kinds.py
<node_catalog.json>` and `python3 -m octane_bridge.materials` in python/.
Not included: MaterialX nodes, OSL, UV tiles and tile grids, Composite, Decal,
baking, light fields, AOV capture and nodes that need a VDB or an SDF.

## Scenes from Octane's plug-in

A `.lxo` made with Octane's own plug-in for the reference opens in
Operandi with what the plug-in stored in it: Operandi's LXO import keeps
the records it has no item for, and `scene_snapshot(lxo=True)` hands them
to the kit (a snapshot carries only a short `lxo_kept` summary, so the
live link reads them once per scene). `plugin.py` turns them into the
same ops qkLiveBridge built from the plug-in inside the reference:

- **Materials:** a tag's topmost Octane material in the Shader Tree
  (`material.octaneRenderer` under a mask for that tag, or for all tags)
  becomes the Octane node tree linked into it, node by node with its
  values (the service's `buildTree`, as for qkLiveBridge). Tags without
  one keep Operandi's own material.
- **Kernel:** its type (`oc_kernel`) and values, the light ID masks.
- **Camera:** its type (thin lens, panoramic, baking, OSL, universal,
  realistic lens) with the lens, imager and post-processing values; the
  f-stop, focus, clipping and film offset stay Operandi's while the
  plug-in's "use Modo ..." switches are on. Node trees linked into the
  camera (post volume, distortion, aperture) and the custom LUT.
- **Environment:** daylight, texture or planetary with its values and
  light pass mask, node trees linked into it; a texture environment
  without a linked texture takes its image map, else the mean of its
  environment material's colours (as qkLiveBridge did).
- **Render passes:** the plug-in's pass switches (over Operandi's Render
  Outputs).
- **Meshes and instances:** Octane subdivision level and the object
  layer (visibility switches, layer and baking group, random seed, custom
  AOV, light pass mask).

Enum channels are stored by name in the file; `plugin_channels.json`
(written by `tools/make_plugin_channels.py` from a dump of the plug-in's
channel definitions) gives their numbers.

Also translated: the plug-in's lights (Octane light switch, analytic and
toon lights, emission and spot pins, light pass ids, the Octane tree on a
light material's colour), ORBX proxies on meshes (delay, speed, custom
time range), the render layer (`RL_*`), the info passes' settings
(`RP_*`), the clay mode, a visible environment (`oc_environmentUse`
Visible) and the camera's own aperture, focus and lens shift when its
"use Modo's ..." switches are off.

Not translated yet: part and selection-set masks, item masks and Shader
Tree layer stacks, Modo materials under a mask beside an Octane one, keyed
(animated) plug-in values and gradients' tangents (keys are read as
straight lines), values driven by non-Octane nodes (math, rigs: the saved
value is used), render pass groups' values, AOV output graphs (the AOV
node types are found, but no graph is built from them), volumes, the
mesh's smoothing angle and vertex welding (Operandi's normals are used),
motion blur switches of meshes and Replicators, and the plug-in's own XML
channels (node graph, OSL projection XML).

## Not ported

- **plugin_compat** (qkOctaneCompat, which stands in for the plug-in in
  the reference) and YT Bridge: the kit reads the plug-in's data from the
  scene file instead (above).
- **The Modo procedural OSL shaders**: their patterns come from a third-party
  re-creation of Modo's textures; Operandi writes OSL from its own
  procedural textures instead (`shader_osl`).
- **Shader Tree stacks** (a prototype in qkLiveBridge, off by default) and
  frames with their own time (made for another Modo kit).
- **The compositor's remaining parts**: mask handles in the render view,
  offline compositing, path masks, colour pins (tints, the solid's colour)
  in the menus, and masks or track mattes on adjustment layers.

## Needs Operandi

What the kit can't do yet because Operandi doesn't give it the data or
the UI (each would be an addition to Operandi's kit API):

- **More vertex maps**: only the first UV map and the normals are in the
  snapshot; further UV sets, colour and weight maps (Octane's colour and
  float attributes) need them in `scene_snapshot(geometry=…)`.
- **Deformed meshes as Alembic with subframes**: today a bending mesh is an
  OBJ per sample; an Alembic writer for kits (or a query that writes one
  through `operandi-alembic`) would make long ranges far smaller.
- **Textures next to the scene**: the snapshot doesn't name the scene's
  file or project folder, so the search can't look beside it.
- **Visible to Camera off** for the environment and a **visible
  environment** separate from the lighting one: Operandi's environments
  have no such settings yet.
- **Light linking in a Shader** (the lights a surface takes): the scene
  snapshot doesn't say it; a light's own linking goes along.
- **The render view's overlays**: Lock, a compare line dragged on the
  picture itself, the stats over the picture and the big play button need
  kit views to draw over the picture.
- **Animated image sequences and OSL parameters over time**: the snapshot
  names a texture's file, not its frame, and OSL textures have no
  animated inputs yet.
