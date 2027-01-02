# Octane bridge protocol 1

The kit and Octane Standalone never share a process (KIT-3). They exchange
files in one folder, the **bridge folder**: Octane's temp directory plus
`/OperandiLiveBridge` (on macOS `~/Library/Caches/OctaneRender/OperandiLiveBridge`;
`OPERANDI_OCTANE_DIR` overrides it on the Operandi side). The format is the
Modo kit qkLiveBridge's; the folder has its own name since service 0.8.18,
so the Modo kit (`/qkLiveBridge`) and Operandi don't share one.

```
<bridge folder>/
  inbox/<gen>.json     batches from the host, 12-digit gen, read in name order
  meshes/<key>.obj     meshes, named after their content
  out/frame.png        the current render (the service rewrites it)
  out/status.json      {"gen": <last batch done>, ...}, after every batch and frame
  out/heartbeat        touched once a second while the service runs
  out/busy             present while a long batch runs
  out/export.json      report of the last ORBX export
  out/journal.txt      one line per op, for crash reports
```

## Batches

```json
{"gen": 1764337000001, "ops": [{"op": "reset"}, {"op": "camera", "...": "..."}]}
```

Written atomically (temp file, then rename). The service acknowledges a
batch by writing its gen into `status.json`. Send at most one batch at a
time: when the last one isn't acknowledged yet, keep collecting changes
and send the newest state afterwards.

## Ops the Operandi kit sends

| op | fields | effect |
|---|---|---|
| `reset` | | removes the bridge's objects, meshes and materials; render target, camera, film, kernel, environment stay |
| `hello` | | the host is live again |
| `settings` | `res` [w, h], `maxSamples`, `kernel` (`pathtracing`, `directlighting`, `photontracing`, `pmc`, `info`; service 0.8.15) | film resolution, kernel sample limit, kernel type (the kernel node is replaced when the type changes) |
| `nodepins` | `node` (`Kernel`, `Environment`, `Imager`, `Postproc`), `pins` {name: value}, a name `a\|b` for the first the node has; with `nt` (an Octane node type name) and `rtPin` the node is made and wired to the render target (service 0.8.16); with `owner` and `ownerPin` instead, to that pin of another bridge node, as `Denoiser` and `Upsampler` into the imager (0.8.34) | pins of the settings pages (pages.py); pins the node lacks are skipped |
| `camera` | `pos`, `target`, `up` (world, metres), `fov` (horizontal, degrees), `orthographic`, `lensShift` [x, y] (fraction of the film), `aperture` (radius, cm; 0 = no depth of field), `focalDepth`, `autofocus` | thin lens camera |
| `material` | `tag`, `kind: "universal"`, `albedo` [r, g, b], `roughness`, `metallic`, `specular`, `opacity`, `albedoTex`, `roughnessTex`, `bumpTex`, `normalTex` (absolute image paths), `albedoOsl`, `roughnessOsl` (OSL texture shader code, before the image; service 0.8.12) | Universal material, wired to every mesh pin named `tag` |
| `nodecatalog` | `gen` | writes `out/node_catalog.json`: `{gen, service, octane, nodes: [{nt, name, output, linker, pins: [{name, label, description, type, node, group, dims, default, info}]}], failed, constants}`, every node type this Octane makes with its output pin type and input pins, read from Octane itself (service 0.8.47; 0.8.48 adds `constants`, Octane's other number constants, and `info` on enum pins; node_catalog.py) |
| `environment` | `kind: "texture"`, `file`, `power`; `kind: "color"`, `color` [r, g, b], `power` (service 0.8.11), `osl` (a gradient as OSL texture code, the colour if it doesn't compile; 0.8.15); or `kind: "daylight"`, `sundir`, `power`, `turbidity`, `sunSize`, `groundColor` (0.8.15), `sunShadowsExclude` (a trace set, 0.8.64) | environment; with `node: "VisibleEnvironment"` the one only the camera sees (0.8.64) |
| `lights` | `items`: [{`id`, `kind`, `matrix`, `emission` {`power`, `castShadows`}, `color`, `layer`, and per kind `size`, `radius`, `length`, `sundir`, `spot`, `cone`, `ies`, `pins`}] | the **full** list of lights; `shadowSet` the trace set its shadow rays leave out, "-name" all but it (0.8.64; an `objects` item with `emitter` has it too); lights not listed are removed. Kinds the kit sends: `QUAD`, `DISK`, `SPHERE`, `TUBE` (analytic), `DIRLIGHT`, `VOLSPOT`, `SPOT` (a sphere light with `cone`), `PORTAL`, `MESHLIGHT` (an emitter material for the `objects` whose `emitter` is this light; `layer` comes with those objects) |
| `objects` | `items`: [{`id`, `key`, `file`, `matrix`, `subd`, `layer`, `vis`, `proxy`, `emitter`}] | the **full** list of placed objects; `proxy` {`file`, `mtime`, `delay`, `speed`, `range`, `variant`} renders an ORBX in place of the mesh, one copy of it in Octane per `variant` (objects with other input values); objects not listed are removed; an item with `vis` (shown or not) sits behind a visibility switch, for visibility that is animated; `emitter` (the id of a `MESHLIGHT`) puts that light's emitter material on the whole mesh, whose `key` ends in `@ml<light id>`. `file` is relative to the bridge folder, `key` names the mesh node (same key, one node), `matrix` is 3x4 column-vector (translation in column 4) |
| `proxyinputs` | `items`: [{`proxy` (as in `objects`), `inputs`: [{`name`, and one of `value` (a number, true/false, [r, g, b]), `material` (a tag), `of` (a tag) with `pin` (`color`, `roughness`, `emission` ...: what that material has there), `image` (a path), `matrix` (3 x 4, on top of the file's own), `projection` (1 to 6) with `size`, `geometry` ({`key`, `file`})}]}] | the values on the open inputs of ORBX proxies; an input not named goes back to what the file has (service 0.8.59) |
| `proxysave` | `gen`, `path`, `items`: [object ids] | the objects as an ORBX for a proxy, the colour of every material behind a Texture In; answers in `out/proxy_saved.json` ({gen, path, inputs, error}) (service 0.8.59) |
| `proxyinfo` | `gen`, `file` | reads the open inputs of an ORBX without placing it: `out/proxy_inputs.json` {`gen`, `file`, `service`, `inputs` [{`name`, `kind` (`material`, `texture`, `float`, `int`, `bool`, `other`), `default`}], `error`} (service 0.8.59) |
| `scatters` | `items`: [{`id`, `key`, `file`, `subd`, `matrices`, `proxy`, `layer`}] | the **full** list of scatters: one mesh, a 3x4 matrix per copy (Replicators), `layer` the object layer of all its copies (service 0.8.64); scatters not listed are removed |
| `xform` | `items`: [{`id`, `matrix`}] | moves placed objects |
| `visibility` | `items`: [{`kind`: `obj`, `id`, `on`}] | flips the switch of items sent with `vis` |
| `animate` | `file` (an animation file in the bridge folder), `t`; none: clears the animators | Octane's animators from the samples (format in the service, "animation"): moving objects, camera pins, lights, bending meshes (an OBJ per sample), Replicator copies, material values (`materials` {tag: {`@root`: {pin: {`type`, `values`}}}}), light colours and settings (`lights` {id: {`pins`: {`light`, `em` or `layer`: {pin: [values]}}}}, switches as 0 and 1), visibility (`visibility` {`obj`: {id: [shown per sample]}}) |
| `time` | `t` (seconds) | Octane's time: with the animators, the frame shown |
| `motionblur` | `shutter` (frames, 0 = off), `alignment` (1 before, 2 centred, 3 after), `fps` | Octane's animation settings on the render target |
| `aovs` | `on`, `values` {`renderPass<Name>`: true, `Z_depth_max`, `aodist`} | Octane render AOVs (`renderPassZDepth` is `NT_AOV_Z_DEPTH`, and so on); the service lists them in `out/aovs.json` |
| `display` | `id` (0 = beauty) | the pass shown and saved as `out/frame.png` |
| `whitebalance` | `rgb` [r, g, b], largest part 1 | the imager's white balance, picked in the render view (service 0.8.14) |
| `comps` | `comps` [{`id`, `name`, `on`, `layers` [{`id`, `name`, `nt` (an `NT_OUTPUT_AOV_LAYER_*` node), `on`, `pins` {pin: value; a render pass layer's `input` is the pass id}, `blendName`, `opacity`}]}], layer 1 at the bottom | the compositor: an output AOV per comp on the render target; the n-th comp is pass 10000 + n − 1 for `display`; a layer whose node this Octane lacks is left out (service 0.8.13) |
| `complayertypes` | | writes `out/comp_layers.json` {`nodes` [{`nt`, `pins`}], `blends` [{`name`, `value`}]}: the output AOV layers and blend modes this Octane has (service 0.8.13) |
| `ocio` | `view` ("Display: View"), `look`, `force` | Octane's imager OCIO view and look |
| `lut` | `file` (empty: none), `strength` | a custom LUT on the imager |
| `saveimage` | `path`, `fmt` (png8, png16, exr16, exr32, tiff8, tiff16, jpeg), `id`, `when: "done"` (once the frame has all its samples), `"now"` or `"never"` | saves the shown picture; writes `out/saved.json` {`id`, `path`, `ok`, `error`}. Since service 0.8.51, `now` with the `id` of a save that still waits takes its place, and `never` only drops it (Operandi's Render finished early or cancelled, render_frame.py) |
| `render` | `action`: `pause`, `resume`, `restart` | render control |
| `selftest` | `gen`, `expect` {`objects` [{`id`, `key`}], `lights` [id], `scatters` [{`id`, `count`}]} | checks what arrived; writes `out/selftest.json` |
| `passclear` | | drops the kept pass states |
| `passsnap` | `index` (from 1), `name` | keeps a copy of the scene as it is now, as one render pass of the next `export` with `passes`; `animation` (an animation file, service 0.8.53): its own animation, for `shots` |
| `export` | `path`, `optimize`, `animation` (an animation file: an animated ORBX); `compact` {OBJ: FBX} (service 0.8.52): smaller files for meshes, both in the bridge folder; with `passes: true` the kept pass states: `passKeys` (keyed, a frame per pass), `fps`, `passTargets` (a render target per pass too), `passGroups` [{`name`, `passes` [names]}] and `passPicks` (per pass: which one of each group, from 1; both 0.8.52) | packs an ORBX (identical meshes and textures merged) and writes `out/export.json`. With passes, what they share is stored once and the rest hangs on switches, one selector per group; `<path>_passes.txt` says which frame is which pass. With `shots: true` too (0.8.53) every state is a render target of its own, named as it, with its own animation and no switches |

Material pins: a mesh's materials are its OBJ `usemtl` names; tags have
spaces replaced by `_`.

## Meshes

OBJ text with `v`, `vt`, `vn`, then faces grouped by material
(`usemtl <pin>`). The file name is the first 16 hex digits of the SHA-1
of the text: identical shapes share a file and a mesh node. Points are in
the item's own space; the `objects` matrix places them. Units are metres,
Y up, as in Operandi.

## Further ops

The service knows more ops that the Modo kit sends (lights, scatters,
animation, motion blur, G-buffer, offline compositing,
plugin node trees). They're documented in the service script itself and
come into this table as the Operandi side learns to send them. Ops that
read the official Modo Octane plugin's data (`nodetrees`, `kind: "ocs"`
materials, `pins`) have no Operandi equivalent and won't be sent.
