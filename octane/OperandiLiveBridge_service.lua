-- SPDX-License-Identifier: GPL-3.0-or-later
-- Copyright (c) 2026 Leonard Billeke
-- Additional permission (GPL section 7): see LICENSE-EXCEPTION.
-- Operandi LiveBridge service for Octane Standalone (from qkLiveBridge)
-- Lives inside a scripted node graph ("Operandi LiveBridge Service") so that its Lua
-- state and timer survive between script calls. Reads command files written by
-- the Modo kit from <bridge dir>/inbox, keeps the "Operandi ..." nodes in the scene
-- graph in step, saves the current render to <bridge dir>/out/frame.png and
-- packs ORBX files on request.
--
-- Protocol (all JSON, one file per batch, named <gen>.json, processed in name order):
--   {"gen": 12, "ops": [ {"op": "...", ...}, ... ]}
-- Status written to out/status.json after every batch and every saved frame.

local SVC = {}
SVC.VERSION = "0.8.64"

-- The prefix of every node the bridge makes. It was "qkLB " up to 0.8.16;
-- migrateOldPrefix() renames such nodes when the service starts.
local PFX = "Operandi "
local OLD_PFX = "qkLB "
-- the service's own graphs ("Operandi LiveBridge Service", "... loader")
-- share the prefix since 0.8.18 but are not scene nodes: a reset that took
-- them for ours destroyed the running service and Octane with it
local function isOurs(name)
  return name:sub(1, #PFX) == PFX and name:sub(1, 20) ~= "Operandi LiveBridge "
end
local TICK = 0.0125                -- seconds between timer callbacks; idle, every second one works

local S = {
  gen = 0, frame = 0, lastSave = 0, lastSpp = -1, lastSaveSpp = -1,
  started = false, errors = {}, objects = {}, lastExport = nil,
  checksums = {}, busy = false, live = true,
}

-- ---------------------------------------------------------------- helpers

local function now() return octane.util.getCurrentMillis() end

-- The bridge folder, the same one the kit picks (exchange.default_dir):
-- OPERANDI_OCTANE_DIR when set; on Windows %LOCALAPPDATA%\OctaneRender
-- (Octane's temp folder there is %TEMP%, which the kit doesn't look in);
-- elsewhere Octane's temp folder (~/Library/Caches/OctaneRender on macOS).
local function operandiBridgeDir()
  local getenv = os.getenv or function() return nil end
  local env = getenv("OPERANDI_OCTANE_DIR")
  if env and env ~= "" then return env end
  local temp = octane.file.getSpecialDirectories().tempDirectory
  local windows = (package and package.config or "/"):sub(1, 1) == "\\" or temp:match("^%a:") ~= nil
  local appdata = windows and getenv("LOCALAPPDATA")
  if appdata and appdata ~= "" then return appdata .. "/OctaneRender/OperandiLiveBridge" end
  return temp .. "/OperandiLiveBridge"
end

local function bridgeDir() return operandiBridgeDir() end

local DIR = bridgeDir()
local INBOX, OUT = DIR .. "/inbox", DIR .. "/out"

local function readFile(p)
  local f = io.open(p, "rb"); if not f then return nil end
  local s = f:read("*a"); f:close(); return s
end

-- Moves a finished temp file over its target. On Windows rename() fails
-- when the target exists, so the target is removed first there (a reader may
-- miss the file for a moment, never see half of it).
local function replaceFile(t, p)
  local ok, err = os.rename(t, p)
  if ok then return ok end
  os.remove(p)
  ok, err = os.rename(t, p)
  if not ok then os.remove(t) end
  return ok, err
end

local function writeAtomic(p, s)
  local t = p .. ".tmp"
  local f = io.open(t, "wb"); if not f then return false end
  f:write(s); f:close()
  return replaceFile(t, p)
end

-- One line per operation, flushed at once: after a crash the last line names
-- the operation Octane died in.
local function journal(line)
  local f = io.open(DIR .. "/out/journal.txt", "a")
  if f then f:write(os.date("%H:%M:%S ") .. line .. "\n"); f:close() end
end

local function logError(msg)
  table.insert(S.errors, 1, os.date("%H:%M:%S ") .. tostring(msg))
  while #S.errors > 8 do table.remove(S.errors) end
end

local function root() return octane.project.getSceneGraph() end

-- Readable graph: every node of ours has a fixed internal name ("Operandi obj
-- mesh283"), which all of this service uses to find it. In the readable mode
-- the node itself carries a name from Modo ("Bein_links"); the registry maps
-- internal names to nodes and back. After every batch applyNames() registers
-- new nodes and renames them.
-- The registry lives in _G, so a restarted service (same Octane) still knows
-- the nodes it renamed.
_G.__qkLiveBridgeNames = _G.__qkLiveBridgeNames or {
  known = {}, intOf = {}, display = {}, shown = {}, labels = { ids = {}, meshes = {}, parents = {} }, readable = false }
local NM = _G.__qkLiveBridgeNames
NM.known = NM.known or {}
-- No node handles are kept between batches: a handle of a node that has been
-- deleted meanwhile (by us or in Octane's editor) must never be touched. Nodes
-- are always looked up again by name.
S.known = NM.known           -- internal names of our registered nodes
S.intOf = NM.intOf           -- node id -> internal name
S.display = NM.display       -- internal name -> name shown
S.shown = NM.shown           -- name shown -> internal name
S.labels = NM.labels
S.readable = NM.readable

-- Nodes and registry entries from a service before 0.8.17 carry the old
-- prefix "qkLB ": give them the new one, so a running project keeps its
-- nodes instead of getting a second set.
local function renamed(name)
  if type(name) == "string" and name:sub(1, #OLD_PFX) == OLD_PFX then
    return PFX .. name:sub(#OLD_PFX + 1)
  end
  return name
end

local function migrateOldPrefix()
  local function rekey(t)
    local moved = {}
    for k, v in pairs(t) do
      if renamed(k) ~= k then moved[k] = v end
    end
    for k, v in pairs(moved) do t[k] = nil; t[renamed(k)] = v end
  end
  rekey(S.known); rekey(S.display)
  for id, internal in pairs(S.intOf) do S.intOf[id] = renamed(internal) end
  for shown, internal in pairs(S.shown) do S.shown[shown] = renamed(internal) end
  local ok, items = pcall(function() return root():getOwnedItems() end)
  for _, it in ipairs(ok and items or {}) do
    local name = it.name
    if renamed(name) ~= name then pcall(it.updateProperties, it, { name = renamed(name) }) end
  end
end
pcall(migrateOldPrefix)

-- true if node n is ours with this internal name (whatever it shows)
function NAMED(n, internal)
  if not n then return false end
  return n.name == internal or INAME(n) == internal
end

local function nodeId(n)
  local ok, pr = pcall(n.getProperties, n)
  return ok and pr and pr.id or nil
end

-- the internal name of one of our nodes (its own name in the flat mode)
function INAME(n)
  local id = nodeId(n)
  return (id and S.intOf[id]) or n.name
end

local function byName(name)
  local r = root():findItemsByName(name)
  if r then for _, it in ipairs(r) do if it.name == name then return it end end end
  return nil
end

local function find(name)
  local n = byName(name)
  if n then return n end
  local shown = S.display[name]
  if shown then
    -- the shown name, but only on the node registered under this internal
    -- name (a node of the user's own could carry the same name)
    local r = root():findItemsByName(shown)
    if r then
      for _, it in ipairs(r) do
        if it.name == shown then
          local id = nodeId(it)
          if id and S.intOf[id] == name then return it end
        end
      end
    end
  end
  if S.known[name] then
    -- registered but not under its expected name (renamed meanwhile): look
    -- through the scene once rather than make a second one
    for _, it in ipairs(root():getOwnedItems()) do
      local id = nodeId(it)
      if id and S.intOf[id] == name then return it end
    end
  end
  return nil
end

-- Our nodes whose internal name starts with prefix: from the registry and
-- from the nodes made in this batch (not registered yet). No scan of the
-- whole scene, which costs with thousands of nodes.
local function ownedWithPrefix(prefix)
  local out, seen = {}, {}
  local function add(internal)
    if seen[internal] or internal:sub(1, #prefix) ~= prefix then return end
    seen[internal] = true
    local n = find(internal)
    if n then out[#out + 1] = n else S.known[internal] = nil end
  end
  for k, _ in pairs(S.known) do add(k) end
  for _, k in ipairs(S.newNames or {}) do add(k) end
  return out
end

local function destroyPrefix(prefix)
  for _, n in ipairs(ownedWithPrefix(prefix)) do
    S.known[INAME(n)] = nil
    n:destroy()
  end
end
-- the G-buffer AOV group of the live view (a node of its own; the plugin's
-- render passes are an owned pin value), never part of a pass or the ORBX
function IS_GBUFFER(n)
  if not n then return false end
  local ok, pr = pcall(n.getProperties, n)
  return ok and pr and not pr.pinOwned and pr.type == octane.NT_RENDER_AOV_GROUP or false
end

S.newNames = {}
-- a node of ours made in this batch: it gets its name after the batch
function NEWNODE(n) S.newNames[#S.newNames + 1] = n.name end

local function ensure(nt, name)
  local n = find(name)
  if n then local pr = n:getProperties(); if pr.isGraph or pr.type ~= nt then n:destroy(); n = nil end end
  if not n then n = octane.node.create{ type = nt, name = name, graphOwner = root() }; NEWNODE(n) end
  return n
end

local function pinIndex(node, pinName)
  for i = 1, node:getPinCount() do
    if node:getPinInfoIx(i).name == pinName then return i end
  end
  return nil
end

local function setPin(node, pinName, value)
  local ix = pinIndex(node, pinName)
  if ix then node:setPinValueIx(ix, value) end
  return ix ~= nil
end

local function connect(node, pinName, src)
  if src == nil then return false end
  local ix = pinIndex(node, pinName)
  if ix then node:connectToIx(ix, src) end
  return ix ~= nil
end

local function checksum(path)
  local mt = octane.file.getModifiedTime and octane.file.getModifiedTime(path) or 0
  local c = S.checksums[path]
  if c and c.mt == mt then return c.sum end
  local ok, sum = pcall(octane.file.checksum, path)
  if not ok then return nil end
  S.checksums[path] = { mt = mt, sum = tostring(sum) }
  return tostring(sum)
end

-- ---------------------------------------------------------------- scene nodes

local function renderTarget()
  local rt = ensure(octane.NT_RENDERTARGET, PFX .. "Render Target")
  local cam = find(PFX .. "Camera") or ensure(octane.NT_CAM_THINLENS, PFX .. "Camera")
  local geo = find(PFX .. "Geometry") or ensure(octane.NT_GEO_GROUP, PFX .. "Geometry")
  local film = find(PFX .. "Film") or ensure(octane.NT_FILM_SETTINGS, PFX .. "Film")
  local env = find(PFX .. "Environment")
  if not env then env = ensure(octane.NT_ENV_DAYLIGHT, PFX .. "Environment") end
  local kern = find(PFX .. "Kernel")
  if not kern then
    kern = ensure(octane.NT_KERN_PATHTRACING, PFX .. "Kernel")
    setPin(kern, "maxsamples", 2048)
  end
  connect(rt, "camera", cam)
  connect(rt, "mesh", geo)
  connect(rt, "filmSettings", film)
  connect(rt, "environment", env)
  connect(rt, "kernel", kern)
  -- the camera imager: OCIO, LUT, white balance and the Imager page set its
  -- pins (OPS.ocio, OPS.lut, OPS.whitebalance, OPS.nodepins)
  connect(rt, "imager", ensure(octane.NT_IMAGER_CAMERA, PFX .. "Imager"))
  -- offline compositing: the comps read EXR files, the render target renders
  -- an empty scene with one sample (OFFLINE_WIRE)
  if S.offline and OFFLINE_WIRE then OFFLINE_WIRE(rt) end
  if GBUFFER_NODES and (S.gbufferOn or (S.aovPlugin and S.aovPlugin.on)) then
    local g = GBUFFER_NODES()
    if g then connect(rt, "renderPasses", g) end
  end
  return rt
end

local function defaultMaterial(tag)
  -- ein Slot aus einer Part-/Selection-Set-Maske ("<tag>::…"): sein Material aus dem Shader-Tree-Stapel,
  -- sonst das Material des Tags
  local base = tag:match("^(.-)::")
  if base then
    local sm = S.slotMat and S.slotMat[tag]
    local m = sm and find(PFX .. "mat " .. sm)
    if m then return m end
    tag = base
  end
  local name = PFX .. "mat " .. tag
  local m = find(name)
  if not m then
    m = ensure(octane.NT_MAT_UNIVERSAL, name)
    setPin(m, "albedo", { 0.6, 0.6, 0.6 })
    setPin(m, "roughness", 0.4)
  end
  return m
end

local function wireMeshMaterials(mesh)
  for i = 1, mesh:getPinCount() do
    local pin = mesh:getPinInfoIx(i)
    if pin.type == octane.PT_MATERIAL then
      mesh:connectToIx(i, defaultMaterial(pin.name))
    end
  end
end

-- The shape of a Modo Mesh Light: every material slot of its own mesh node
-- on the light's emitter material ("lightmat <light id>", filled by the
-- "lights" op; whichever op comes first makes it).
function EMITTER_MATERIAL(lightId)
  local name = PFX .. "lightmat " .. lightId
  local m = find(name)
  if not m then
    m = ensure(octane.NT_MAT_DIFFUSE, name)
    setPin(m, "diffuse", { 0, 0, 0 })
  end
  return m
end

function WIRE_EMITTER(mesh, mat)
  for i = 1, mesh:getPinCount() do
    local pin = mesh:getPinInfoIx(i)
    if pin.type == octane.PT_MATERIAL then
      local cur = mesh:getInputNodeIx(i)
      if not cur or nodeId(cur) ~= nodeId(mat) then mesh:connectToIx(i, mat) end
    end
  end
end

-- Subdivision surfaces arrive as their cage; Modo writes the settings into
-- the OBJ's first line ("# qklb-subd {level, bound, fvar, creases, sharp}").
-- Octane subdivides on load (OpenSubdiv, Catmull-Clark). Crease indices are
-- 0-based indices into the OBJ's vertex list. Call after the file is loaded.
local SUBD_ATTRS = { "subdLevel", "subdBoundInterp", "subdFaceVaryingBoundInterp",
                     "subdCreaseLength", "subdCreaseIndices", "subdCreaseSharpness" }

local function subdHeader(path)
  local f = io.open(path, "rb")
  if not f then return nil end
  local line = f:read("*l")
  f:close()
  local text = line and line:match("^# qklb%-subd (.*)$")
  if not text then return nil end
  local ok, info = pcall(octane.json.decode, text)
  return ok and info or nil
end

-- A mesh node that loads a file resets its subdivision attributes whenever it
-- is evaluated (tested 17.11.2026: level, boundary rule and creases fall back
-- to the defaults). A subdivided mesh is therefore loaded once by a temporary
-- node and its data copied into an inline mesh, which keeps them; the ORBX
-- carries that mesh inline.
local MESH_DATA = { "verticesPerPoly", "vertices", "polyVertexIndices", "normals", "polyNormalIndices",
                    "uvws", "polyUvwIndices", "materialNames", "polyMaterialIndices", "objectNames",
                    "polyObjectIndices", "smoothGroups" }

-- Vertex maps besides the first UV map (UV sets 2.., colour and float
-- attributes): Modo writes them as a JSON line "# qklb-attrs [...]" at the top
-- of the OBJ, in the order of the polygon corners as written.
local function attrHeader(path)
  local f = io.open(path, "rb")
  if not f then return nil end
  local found = nil
  for _ = 1, 2 do
    local line = f:read("*l")
    if not line then break end
    local text = line:match("^# qklb%-attrs (.*)$")
    if text then found = text; break end
  end
  f:close()
  if not found then return nil end
  local ok, attrs = pcall(octane.json.decode, found)
  return ok and attrs or nil
end

local function applyAttrs(mesh, attrs)
  local nu, nc, nf = 1, 0, 0
  for _, a in ipairs(attrs or {}) do
    local vals, idx = a.values or {}, a.indices or {}
    local okA, err = true, nil
    if a.kind == "uv" and nu < 10 then
      nu = nu + 1
      okA, err = pcall(function()
        mesh:setAttribute(octane["A_UVWS_" .. nu], vals, false)
        mesh:setAttribute(octane["A_POLY_UVW_INDICES_" .. nu], idx, false)
        mesh:setAttribute(octane["A_UVW_ATTRIBUTE_NAME" .. nu], a.name or "", false)
      end)
    elseif a.kind == "color" and nc < 10 then
      nc = nc + 1
      okA, err = pcall(function()
        mesh:setAttribute(octane["A_COLOR_ATTRIBUTE" .. nc], vals, false)
        mesh:setAttribute(octane["A_COLOR_ATTRIBUTE_INDICES" .. nc], idx, false)
        mesh:setAttribute(octane["A_COLOR_ATTRIBUTE_NAME" .. nc], a.name or "", false)
      end)
    elseif a.kind == "float" and nf < 10 then
      nf = nf + 1
      okA, err = pcall(function()
        mesh:setAttribute(octane["A_FLOAT_ATTRIBUTE" .. nf], vals, false)
        mesh:setAttribute(octane["A_FLOAT_ATTRIBUTE_INDICES" .. nf], idx, false)
        mesh:setAttribute(octane["A_FLOAT_ATTRIBUTE_NAME" .. nf], a.name or "", false)
      end)
    end
    if not okA then logError("vertex map " .. tostring(a.name) .. ": " .. tostring(err)) end
  end
end

local function loadInline(mesh, path)
  local tmp = octane.nodegraph.createRootGraph("Operandi LiveBridge mesh load")
  local ok, err = pcall(function()
    local src = octane.node.create{ type = octane.NT_GEO_MESH, name = "load", graphOwner = tmp }
    src:setAttribute(octane.A_FILENAME, path, true)
    pcall(mesh.setAttribute, mesh, octane.A_FILENAME, "", false)
    for _, a in ipairs(MESH_DATA) do
      local okA, v = pcall(src.getAttribute, src, a)
      if okA then pcall(mesh.setAttribute, mesh, a, v, false) end
    end
  end)
  tmp:destroy()
  if not ok then error("mesh " .. path .. ": " .. tostring(err)) end
  local attrs = attrHeader(path)
  if attrs then applyAttrs(mesh, attrs); pcall(mesh.evaluate, mesh) end
end

local function applySubd(mesh, path, level)
  local info = subdHeader(path)
  level = (level and level > 0) and level or (info and info.level) or 0
  pcall(mesh.setAttribute, mesh, "subdLevel", level, false)
  if info then
    if info.bound then pcall(mesh.setAttribute, mesh, "subdBoundInterp", info.bound, false) end
    if info.fvar then pcall(mesh.setAttribute, mesh, "subdFaceVaryingBoundInterp", info.fvar, false) end
    pcall(mesh.setAttribute, mesh, "subdCreaseLength", {}, false)
    pcall(mesh.setAttribute, mesh, "subdCreaseIndices", info.creases or {}, false)
    pcall(mesh.setAttribute, mesh, "subdCreaseSharpness", info.sharp or {}, false)
  end
  pcall(mesh.evaluate, mesh)
end

-- A points-only file (the kit's objfile.float_bytes): little-endian float32
-- x y z after each other, as Octane's {x, y, z} list. Unpacked in runs, as
-- one string.unpack call per value costs most of the time.
-- An image texture's border mode "Black color" (Octane 2027.1, read in
-- Octane): an image layer is clear outside the image.
local IMAGE_BORDER_BLACK = 1
local UNPACK_RUN = 255   -- vectors per string.unpack call (3 floats each)
local function readVectors(path)
  local f = io.open(path, "rb")
  if not f then error("can't read " .. path) end
  local data = f:read("a"); f:close()
  local n = #data // 12
  local out, pos, i = {}, 1, 0
  local fmt = "<" .. string.rep("fff", UNPACK_RUN)
  while i + UNPACK_RUN <= n do
    local v = table.pack(string.unpack(fmt, data, pos))
    for k = 0, UNPACK_RUN - 1 do
      out[i + k + 1] = { v[3 * k + 1], v[3 * k + 2], v[3 * k + 3] }
    end
    i, pos = i + UNPACK_RUN, v[v.n]
  end
  while i < n do
    local x, y, z, nxt = string.unpack("<fff", data, pos)
    i, pos = i + 1, nxt
    out[i] = { x, y, z }
  end
  return out
end

local SEQUENCE = {}      -- count -> {0, 1, ..., count - 1}, kept: corners stay the same
local function sequence(n)
  local s = SEQUENCE[n]
  if s then return s end
  s = {}
  for i = 1, n do s[i] = i - 1 end
  SEQUENCE = { [n] = s }
  return s
end

-- A mesh that only moved its points (a deforming mesh, kit 0.5.1): the
-- polygons, UVs and materials come from the mesh sent before (op.base),
-- else from the OBJ of its shape (op.obj); the points (and per-corner
-- normals) from the points files. A fifth of an OBJ's cost per frame.
local function pointsMesh(m, op)
  local base = op.base and find(PFX .. "mesh " .. op.base)
  if base then
    for _, a in ipairs(MESH_DATA) do
      if a ~= "vertices" and a ~= "normals" and a ~= "polyNormalIndices" then
        local okA, v = pcall(base.getAttribute, base, a)
        if okA then pcall(m.setAttribute, m, a, v, false) end
      end
    end
    if not op.nrm then
      for _, a in ipairs({ "normals", "polyNormalIndices" }) do
        local okA, v = pcall(base.getAttribute, base, a)
        if okA then pcall(m.setAttribute, m, a, v, false) end
      end
    end
  else
    loadInline(m, DIR .. "/" .. op.obj)
  end
  local verts = readVectors(DIR .. "/" .. op.file)
  if op.count and #verts ~= op.count then error("points file: " .. #verts .. " points for " .. op.count) end
  m:setAttribute("vertices", verts, false)
  if op.nrm then
    local nrm = readVectors(DIR .. "/" .. op.nrm)
    m:setAttribute("normals", nrm, false)
    m:setAttribute("polyNormalIndices", sequence(#nrm), false)
  end
  local attrs = attrHeader(DIR .. "/" .. op.obj)
  if attrs then applyAttrs(m, attrs) end
  if op.subd and op.subd > 0 then applySubd(m, DIR .. "/" .. op.obj, op.subd) end
  m:evaluate()
end

local function meshNode(op)
  local name = PFX .. "mesh " .. op.key
  local m = find(name)
  if not m and op.obj and op.file and op.file:match("%.pts$") then
    m = ensure(octane.NT_GEO_MESH, name)
    local ok, err = pcall(pointsMesh, m, op)
    if not ok then
      logError("points-only mesh " .. tostring(op.id) .. ": " .. tostring(err) .. "; its shape as sent first")
      pcall(loadInline, m, DIR .. "/" .. op.obj)
    end
    wireMeshMaterials(m)
    if op.emitter then WIRE_EMITTER(m, EMITTER_MATERIAL(op.emitter)) end
    return m
  end
  if m then
    -- the same cage with another level (the plugin's oc_octaneSubd)
    local okL, cur = pcall(m.getAttribute, m, "subdLevel")
    if okL and (op.subd or 0) > 0 and cur ~= op.subd then
      pcall(m.setAttribute, m, "subdLevel", op.subd, true)
    end
    return m
  end
  m = ensure(octane.NT_GEO_MESH, name)
  if op.subd and op.subd > 0 then
    loadInline(m, DIR .. "/" .. op.file)
    applySubd(m, DIR .. "/" .. op.file, op.subd)
  elseif attrHeader(DIR .. "/" .. op.file) then
    -- extra vertex maps: attributes set on a file-loaded mesh would be lost
    -- when it evaluates again, so the data lives in the node
    loadInline(m, DIR .. "/" .. op.file)
    pcall(m.evaluate, m)
  else
    m:setAttribute(octane.A_FILENAME, DIR .. "/" .. op.file)
    m:evaluate()
  end
  wireMeshMaterials(m)
  if op.emitter then WIRE_EMITTER(m, EMITTER_MATERIAL(op.emitter)) end
  return m
end

local function placement(id)
  return ensure(octane.NT_GEO_PLACEMENT, PFX .. "obj " .. id)
end

-- Animated visibility: an object or light whose visibility is keyed in Modo
-- sits behind a geometry switch, option 1 = the item, option 2 = nothing. The
-- switch's index is set live, and keyed in "Animation live" and the ORBX.
local function visName(kind, id) return PFX .. "vis" .. kind .. " " .. id end

local function visSwitch(kind, id, node, on)
  S.vis = S.vis or {}
  local name = visName(kind, id)
  local sw = find(name)
  if not sw then
    sw = ensure(octane.NT_SWITCH_GEOMETRY, name)
    sw:setAttribute(octane.A_OPTION_COUNT or "optionCount", 2)
    sw:evaluate()
  end
  local cur = sw:getInputNodeIx(2)
  if not cur or nodeId(cur) ~= nodeId(node) then sw:connectToIx(2, node) end
  local idx = sw:getInputNodeIx(1)
  if idx and on ~= nil then pcall(idx.setAttribute, idx, octane.A_VALUE, on and 1 or 2) end
  S.vis[kind .. " " .. id] = true
end

local function dropVis(kind, id)
  if not (S.vis and S.vis[kind .. " " .. id]) then return end
  local sw = find(visName(kind, id)); if sw then sw:destroy() end
  S.known[visName(kind, id)] = nil
  S.vis[kind .. " " .. id] = nil
end

-- the node that goes into the geometry tree for an object or light
local function treeNode(kind, id)
  if S.vis and S.vis[kind .. " " .. id] then return visName(kind, id) end
  return PFX .. kind .. " " .. id
end

-- The geometry tree. Flat: all objects, lights and scatters in one group.
-- Readable: objects sit in groups named after their Modo parents (Stuhl >
-- Bein_links), as in Modo's item list; groups carry no transform (the
-- placements keep their world matrices), so live updates cost the same.
local labelFor     -- below

local function fillGroup(g, names)
  local key = {}
  for _, n in ipairs(names) do key[n] = S.display[n] or labelFor(n) end
  table.sort(names, function(a, b)
    local da, db = key[a], key[b]
    if da ~= db then return da < db end
    return a < b
  end)
  if g:getAttribute(octane.A_PIN_COUNT) ~= #names then
    g:setAttribute(octane.A_PIN_COUNT, #names)
    g:evaluate()
  end
  for i, name in ipairs(names) do
    local n = find(name)
    if n then
      local cur = g:getInputNodeIx(i)
      if not cur or nodeId(cur) ~= nodeId(n) then g:connectToIx(i, n) end
    end
  end
end

local function groupSignature()
  local parts = { S.readable and "r" or "f", tostring(S.labelsGen or 0) }
  local ids = {}
  for id, _ in pairs(S.objects) do ids[#ids + 1] = "o" .. id end
  for id, _ in pairs(S.lights or {}) do ids[#ids + 1] = "l" .. id end
  for id, _ in pairs(S.scatters or {}) do ids[#ids + 1] = "s" .. id end
  for k, _ in pairs(S.vis or {}) do ids[#ids + 1] = "v" .. k end
  table.sort(ids)
  parts[#parts + 1] = table.concat(ids, ",")
  return table.concat(parts, "|")
end

local function rebuildGroup()
  local geo = find(PFX .. "Geometry") or ensure(octane.NT_GEO_GROUP, PFX .. "Geometry")
  -- most ops that call this (a light edited, a material) change nothing in
  -- the tree; then it is left as it is
  local sig = groupSignature()
  if sig == S.groupSig and nodeId(geo) == S.groupGeoId then return end
  S.groupSig, S.groupGeoId = sig, nodeId(geo)
  local top, children, used = {}, {}, {}
  local parents = S.readable and S.labels.parents or {}
  for id, _ in pairs(S.objects) do
    local chain = parents[id]
    if chain and #chain > 0 then
      local parentKey = nil
      for _, pid in ipairs(chain) do
        local key = PFX .. "grp " .. pid
        if not used[key] then
          used[key] = true
          children[key] = children[key] or {}
          if parentKey then table.insert(children[parentKey], key) else top[#top + 1] = key end
        end
        parentKey = key
      end
      table.insert(children[parentKey], treeNode("obj", id))
    else
      top[#top + 1] = treeNode("obj", id)
    end
  end
  for id, _ in pairs(S.lights or {}) do
    -- (a mesh light has no node here: its glowing meshes are objects)
    if find(PFX .. "light " .. id) then top[#top + 1] = treeNode("light", id) end
  end
  for id, _ in pairs(S.scatters or {}) do top[#top + 1] = PFX .. "scatter " .. id end
  local groups = {}
  for key, _ in pairs(children) do groups[key] = find(key) or ensure(octane.NT_GEO_GROUP, key) end
  for key, list in pairs(children) do fillGroup(groups[key], list) end
  fillGroup(geo, top)
  -- groups of locators that no longer hold anything
  for _, n in ipairs(ownedWithPrefix(PFX .. "grp ")) do
    local k = INAME(n)
    if not used[k] then S.known[k] = nil; n:destroy() end
  end
end

-- The name shown for an internal name: from the labels Modo sends, else the
-- internal name without the prefix. Unique, so ORBX copies and pass variants
-- can be told apart by name.
local FIXED = { ["Render Target"] = "Render target", Geometry = "Scene", ["Render AOVs"] = "Render AOVs" }

function labelFor(internal)
  local L = S.labels
  local rest = internal:sub(#PFX + 1)
  local kind, id, more = rest:match("^(%S+) (%S+)%s*(.*)$")
  local function lid(x) return (L.ids and L.ids[x]) or x end
  if FIXED[rest] then return FIXED[rest] end
  if rest == "Camera" and L.camera then return L.camera end
  if kind == "obj" or kind == "light" or kind == "scatter" or kind == "grp" then return lid(id) end
  if kind == "mesh" then return ((L.meshes and L.meshes[id]) or id) .. " (mesh)" end
  if kind == "proxy" then
    local f = S.proxyFiles and S.proxyFiles[id]
    return ((f and L.meshes and L.meshes["proxy:" .. f]) or (f and f:match("([^/]+)%.orbx$")) or id) .. " (proxy)"
  end
  if kind == "visobj" or kind == "vislight" then return lid(id) .. " visibility" end
  if kind == "aov" then return (rest:gsub("^aov pass ", ""):gsub("^aov ", "")) .. " AOV" end
  if kind == "lightem" then return lid(id) .. " emission" end
  if kind == "lightnode" then return lid(id) .. " toon light" end
  if kind == "lightmat" then return lid(id) .. " emitter material" end
  if kind == "lightdist" then return lid(id) .. " distribution" end
  if kind == "lightgeo" then return lid(id) .. " portal" end
  if kind == "lighttree" then return lid(id) .. " · " .. (more:gsub("^%S+ %d+ ", "")) end
  if id == "scatter" and (kind == "ol" or kind == "olmap") then id = more end
  if kind == "shadowrules" or kind == "shadowrule" then return lid((id:gsub("^ol", ""))) .. " shadow rule" end
  if kind == "lightlayer" or kind == "ol" then return lid(id) .. " object layer" end
  if kind == "olmap" then return lid(id) .. " layer map" end
  if kind == "ctex" then
    local base = id:match("^(.-)#") or id
    return ((S.comps and S.comps.names[base]) or id) .. " mask image"
  end
  if kind == "cl" or kind == "cb" or kind == "cfx" or kind == "comp" then
    local base, op = id:match("^(.-)(#op)$")
    local nm = (S.comps and S.comps.names[base or id]) or id
    if op then return nm .. " opacity" end
    if kind == "cb" then return nm .. " blending" end
    if kind == "cfx" then return nm .. " effects" end
    return nm
  end
  if rest == "comps" then return "Comps" end
  if kind == "lighttex" then return lid(id) .. " · " .. (more:gsub("^%d+ ", "")) end
  if kind == "mat" then return id .. ((more ~= "") and (" " .. more) or "") end
  if kind == "matnode" then return id .. " · " .. (more:gsub("^%d+ ", "")) end
  if kind == "animmesh" and more ~= "" then return lid(id) .. " (animmesh " .. more .. ")" end
  if kind == "animmesh" or kind == "velmesh" or kind == "seqmesh" then return lid(id) .. " (" .. kind .. ")" end
  return rest
end

local function displayFor(internal)
  local d = S.display[internal]
  if d then return d end
  local base = labelFor(internal)
  d = base
  local i = 2
  while S.shown[d] and S.shown[d] ~= internal do d = base .. " (" .. i .. ")"; i = i + 1 end
  S.display[internal] = d
  S.shown[d] = internal
  return d
end

-- ops that never create or rename nodes: no naming pass after them (a drag
-- sends xforms many times a second)
QUIET_OPS = { xform = true, time = true, render = true, region = true, saveimage = true, selftest = true,
              export = true, nodetest = true, clay = true, hello = true, passsnap = true, passclear = true,
              visibility = true, display = true, abview = true, comppin = true,
              thumbs = true, complayertypes = true }

-- The registry on disk (node id -> internal name), for a service that starts
-- in a fresh Lua state while the renamed nodes are still in the scene.
local function saveNames()
  local t = {}
  for id, internal in pairs(S.intOf) do t[tostring(id)] = internal end
  writeAtomic(OUT .. "/names.json", octane.json.encode(t))
end

local function loadNames()
  if next(S.intOf) ~= nil then return end
  local okD, t = pcall(octane.json.decode, readFile(OUT .. "/names.json") or "")
  if not okD or type(t) ~= "table" then return end
  for _, it in ipairs(root():getOwnedItems()) do
    local ok, pr = pcall(it.getProperties, it)
    local internal = ok and pr and t[tostring(pr.id)]
    if internal then
      S.intOf[pr.id] = internal
      S.known[internal] = true
      if pr.name ~= internal then S.display[internal] = pr.name; S.shown[pr.name] = internal end
    end
  end
end

-- Registers our nodes (by their internal name) and gives them the name to show.
local function nameOne(it)
  local ok, pr = pcall(it.getProperties, it)
  if not ok or not pr then return end
  local internal = S.intOf[pr.id]
  if not internal and isOurs(pr.name) then
    internal = pr.name
    S.intOf[pr.id] = internal
  end
  if internal then
    S.known[internal] = true
    local want = S.readable and displayFor(internal) or internal
    if pr.name ~= want then it:updateProperties{ name = want } end
  end
end

-- After a batch: the nodes made in it get their names; after new labels (or
-- the live animation, which makes nodes in many places) every node is looked at.
local function applyNames()
  if S.namesFull then
    S.namesFull, S.newNames = false, {}
    if S.relabel then
      S.relabel = false
      S.display, S.shown = {}, {}
      NM.display, NM.shown = S.display, S.shown
    end
    for _, it in ipairs(root():getOwnedItems()) do nameOne(it) end
  elseif S.newNames and #S.newNames > 0 then
    local list = S.newNames
    S.newNames = {}
    for _, internal in ipairs(list) do
      local n = byName(internal)      -- still under its internal name
      if n then nameOne(n) end
    end
  else
    return
  end
  saveNames()
end

-- ---------------------------------------------------------------- ops

local OPS = {}

function OPS.labels(op)
  S.labels = { ids = op.ids or {}, meshes = op.meshes or {}, parents = op.parents or {}, camera = op.camera }
  if op.structure then S.labelsGen = (S.labelsGen or 0) + 1 end
  local was = S.readable
  S.readable = op.readable ~= false
  -- the shown names are worked out again after the batch (applyNames); until
  -- then the old ones stay, so that ops later in this batch still find nodes
  NM.labels, NM.readable = S.labels, S.readable
  S.namesFull = true
  S.relabel = true
  if was ~= S.readable or op.structure then rebuildGroup() end
end

function OPS.hello(op) S.live = true end

-- Removes objects, meshes and materials; render target, camera, film, kernel
-- and environment stay, so Octane keeps rendering our target.
local KEEP = { ["Render Target"] = true, Camera = true, Geometry = true, Film = true,
               Environment = true, Kernel = true, Animation = true, ["Render AOVs"] = true,
               ["aov position"] = true, ["aov normal"] = true, ["aov smooth normal"] = true,
               ["aov depth"] = true,
               -- settings nodes on the render target's pins (0.8.16 the
               -- camera imager, 0.8.19 the render layer): destroying them
               -- while Octane renders the target took Octane down (soak,
               -- 3.12., every reset); they are set again by their ops
               Imager = true, Postproc = true, RenderLayer = true, lut = true,
               VisibleEnvironment = true }
function OPS.reset(op)
  -- the comps go too and come again in a later batch: the one shown is
  -- shown again then (COMP.showWanted)
  if (S.displayPass or 0) >= 10000 then S.displayWanted = { id = S.displayPass, until_ = now() + 8000 } end
  -- the render target's own nodes are kept, each once (a second copy of one
  -- of them, from an older run, is removed)
  local rt = find(PFX .. "Render Target")
  local wired = {}
  if rt then
    for i = 1, rt:getPinCount() do
      local ok, c = pcall(rt.getConnectedNodeIx, rt, i)
      if ok and c then wired[nodeId(c) or 0] = true end
    end
    wired[nodeId(rt) or 0] = true
  end
  local kept = {}       -- internal name -> list of copies
  for _, it in ipairs(root():getOwnedItems()) do
    local n = INAME(it)
    if isOurs(n) then
      if not KEEP[n:sub(#PFX + 1)] then
        it:destroy()
      else
        kept[n] = kept[n] or {}
        table.insert(kept[n], it)
      end
    end
  end
  for _, list in pairs(kept) do
    if #list > 1 then
      local keep = list[1]
      for _, it in ipairs(list) do if wired[nodeId(it) or 0] then keep = it end end
      local keepId = nodeId(keep)
      for _, it in ipairs(list) do if nodeId(it) ~= keepId then it:destroy() end end
    end
  end
  for k, _ in pairs(S.known) do if not KEEP[k:sub(#PFX + 1)] then S.known[k] = nil end end
  S.newNames = {}
  S.objects = {}
  S.objSig, S.objMat = {}, {}
  S.lights = {}
  S.scatters = {}
  renderTarget()
  rebuildGroup()
end

-- Kernel types the settings op's `kernel` names (0.8.15). A type this Octane
-- doesn't have is left as it is and named in the journal.
local KERNELS = {
  pathtracing = "NT_KERN_PATHTRACING", directlighting = "NT_KERN_DIRECTLIGHTING",
  photontracing = "NT_KERN_PHOTONTRACING", pmc = "NT_KERN_PMC", info = "NT_KERN_INFO",
}

function OPS.settings(op)
  local film = find(PFX .. "Film") or renderTarget() and find(PFX .. "Film")
  if op.res then setPin(film, "resolution", { op.res[1], op.res[2] }) end
  if op.kernel then
    local nt = KERNELS[op.kernel] and octane[KERNELS[op.kernel]]
    local kern = find(PFX .. "Kernel")
    if not nt then
      logError("kernel " .. tostring(op.kernel) .. " not in this Octane")
    elseif not kern or kern:getProperties().type ~= nt then
      if kern then kern:destroy() end
      kern = ensure(nt, PFX .. "Kernel")
      if not op.maxSamples then setPin(kern, "maxsamples", 2048) end
      connect(renderTarget(), "kernel", kern)
    end
  end
  if op.maxSamples then setPin(find(PFX .. "Kernel"), "maxsamples", op.maxSamples) end
  -- the kit's view shows out/frame.shm: the BMP is then only its stand-in
  if op.sharedView ~= nil then S.sharedView = op.sharedView end
end

function OPS.camera(op)
  local cam = find(PFX .. "Camera") or ensure(octane.NT_CAM_THINLENS, PFX .. "Camera")
  setPin(cam, "pos", op.pos)
  setPin(cam, "target", op.target)
  setPin(cam, "up", op.up)
  if op.fov then setPin(cam, "fov", op.fov) end
  if op.orthographic ~= nil then setPin(cam, "orthographic", op.orthographic) end
  if op.scale then setPin(cam, "scale", op.scale) end
  if op.lensShift then setPin(cam, "lensShift", op.lensShift) end
  if op.aperture then setPin(cam, "aperture", op.aperture) end
  if op.focalDepth then setPin(cam, "focalDepth", op.focalDepth) end
  if op.autofocus ~= nil then setPin(cam, "autofocus", op.autofocus) end
end

-- full list of objects; removes objects that are no longer listed

-- ---------------------------------------------------------------- ORBX proxies
-- A mesh item with the plugin's oc_proxyFilename renders an ORBX in place of
-- its mesh. The file is imported once into a nodegraph of its own ("Operandi proxy
-- <key>", key from file, date and timing); what a scene file brings besides
-- geometry (render target, camera, settings) is dropped; an output linker hands
-- the geometry to the placements. Delay, speed and the custom time range of
-- the plugin go onto the graph as its time transformation.

local function strHash(s)
  local h = 5381
  for i = 1, #s do h = (h * 33 + s:byte(i)) % 4294967296 end
  return string.format("%08x", h)
end

local SCENE_TYPES = { [octane.PT_CAMERA] = true, [octane.PT_FILM_SETTINGS] = true, [octane.PT_KERNEL] = true,
                      [octane.PT_ENVIRONMENT] = true, [octane.PT_IMAGER] = true, [octane.PT_POSTPROCESSING] = true,
                      [octane.PT_RENDER_PASSES] = true, [octane.PT_RENDER_LAYER] = true,
                      [octane.PT_ANIMATION_SETTINGS] = true, [octane.PT_RENDERTARGET] = true,
                      [octane.PT_OUTPUT_AOV_GROUP or -1] = true }

local function proxyOutput(g)
  for _, it in ipairs(g:getOwnedItems()) do
    local pr = it:getProperties()
    if pr.type == octane.NT_OUT_GEOMETRY then return it end
  end
  return nil
end

local function proxyKey(px)
  return strHash(table.concat({ px.file, tostring(px.mtime or ""), tostring(px.delay or 0), tostring(px.speed or 1),
                                px.range and (px.range[1] .. ":" .. px.range[2]) or "",
                                px.variant and px.variant ~= 0 and ("v" .. px.variant) or "" }, "|"))
end

-- An ORBX as a node graph in `owner`: imported into a root graph of its own
-- first, then copied (importing straight into a scene that renders isn't safe).
SVC.proxyKey = proxyKey

function SVC.importProxy(file, owner, name)
  local okS, size = pcall(octane.file.getFileSize, file)
  if not okS or not size or size <= 0 then error("proxy file missing or empty: " .. file) end
  local tmp = octane.nodegraph.createRootGraph("Operandi LiveBridge proxy")
  local okI, err = pcall(octane.nodegraph.importFromFile, tmp, file)
  if not okI then tmp:destroy(); error("proxy " .. file .. ": " .. tostring(err)) end
  local g = octane.nodegraph.create{ type = octane.GT_STANDARD, name = name, graphOwner = owner }
  g:copyFrom(tmp:getOwnedItems())
  tmp:destroy()
  return g
end

-- A proxy's inputs (0.8.59): the input linkers its author left open
-- (Material In, Texture In, Float In, ...), at the top of the file or on a
-- node graph there. Each can be given a value or a material from Operandi;
-- without one it keeps what the file has.
SVC.PROXY_KINDS = { [octane.PT_MATERIAL or -1] = "material", [octane.PT_TEXTURE or -2] = "texture",
                    [octane.PT_FLOAT or -3] = "float", [octane.PT_INT or -4] = "int",
                    [octane.PT_BOOL or -5] = "bool", [octane.PT_TRANSFORM or -6] = "transform",
                    [octane.PT_PROJECTION or -7] = "projection", [octane.PT_MEDIUM or -8] = "medium",
                    [octane.PT_EMISSION or -9] = "emission", [octane.PT_GEOMETRY or -10] = "geometry" }
SVC.PROXY_VALUES = { texture = true, float = true, int = true, bool = true }

function SVC.linkerSource(lk)
  local ok, src = pcall(lk.getInputNode, lk, "input")
  return ok and src or nil
end

function SVC.proxyInputs(g)
  local list, taken, outer = {}, {}, {}
  local function add(lk, inside)
    local pr = lk:getProperties()
    local base = (pr.name and pr.name ~= "") and pr.name or "Input"
    local name, i = base, 2
    while taken[name] do name = base .. " " .. i; i = i + 1 end
    taken[name] = true
    list[#list + 1] = { name = name, kind = SVC.PROXY_KINDS[pr.outputType] or "other", node = lk,
                        inside = inside, nt = pr.type }
  end
  local okT, top = pcall(g.getInputNodes, g)
  for _, lk in ipairs(okT and top or {}) do
    outer[nodeId(lk) or 0] = true
    add(lk, false)
  end
  for _, it in ipairs(g:getOwnedItems()) do
    local pr = it:getProperties()
    if pr.isGraph and pr.type ~= octane.GT_GEOMETRYARCHIVE then
      local okN, nodes = pcall(it.getInputNodes, it)
      for _, lk in ipairs(okN and nodes or {}) do
        -- one fed by a linker at the top is that linker's
        local src = SVC.linkerSource(lk)
        if not (src and outer[nodeId(src) or -1]) then add(lk, true) end
      end
    end
  end
  return list
end

-- What the file has on an input, when it is a plain value or colour.
function SVC.inputDefault(e)
  local src = SVC.linkerSource(e.node)
  if not src then return nil end
  local t = src:getProperties().type
  if e.kind == "texture" and t ~= octane.NT_TEX_RGB and t ~= octane.NT_TEX_FLOAT then return nil end
  if not SVC.PROXY_VALUES[e.kind] then return nil end
  local ok, v = pcall(src.getAttribute, src, octane.A_VALUE)
  if not ok then return nil end
  if t == octane.NT_TEX_RGB then return type(v) == "table" and { v[1], v[2], v[3] } or nil end
  if type(v) == "table" then v = v[1] end
  return v
end

function SVC.dropProxy(key, g)
  destroyPrefix(PFX .. "proxydef " .. key .. " ")
  if S.proxyIn then S.proxyIn[key] = nil end
  S.known[INAME(g)] = nil
  g:destroy()
end

function SVC.unlink(node)
  local ix = pinIndex(node, "input") or 1
  if not pcall(node.disconnectIx, node, ix) then pcall(node.connectToIx, node, ix, nil) end
end

-- A value on a linker: a value node its pin owns.
function SVC.linkerValue(lk, kind, v)
  local nt = (kind == "float" and octane.NT_FLOAT) or (kind == "int" and octane.NT_INT)
    or (kind == "bool" and octane.NT_BOOL) or (type(v) == "table" and octane.NT_TEX_RGB) or octane.NT_TEX_FLOAT
  local n = SVC.linkerSource(lk)
  local pr = n and n:getProperties()
  if not (pr and pr.pinOwned and pr.type == nt) then
    if n then SVC.unlink(lk) end
    n = octane.node.create{ type = nt, name = "value", pinOwnerNode = lk, pinOwnerIx = pinIndex(lk, "input") or 1 }
  end
  local tries = { v }
  if kind == "bool" then tries = { v and v ~= 0 }
  elseif type(v) == "number" then tries = { { v, v, v }, v } end
  for _, x in ipairs(tries) do
    if pcall(n.setAttribute, n, octane.A_VALUE, x, true) then return end
  end
  error("value not taken")
end

-- A node of the scene for input `index` of proxy `key`, which a linker can
-- take (what a pin owns can't be connected twice).
function SVC.proxyNode(key, index, make)
  local name = PFX .. "proxydef " .. key .. " " .. index .. " set"
  local old = find(name)
  if old then S.known[name] = nil; old:destroy() end
  local n = make()
  if n then n:updateProperties{ name = name }; NEWNODE(n) end
  return n
end

SVC.COLOR_PINS = { "albedo", "diffuse", "reflection", "transmission", "specular" }

-- What a material has on a pin ("color": its colour, whatever its type
-- calls it): the connected node, or a copy of the value the pin owns.
function SVC.materialInput(key, index, e, want)
  local m = defaultMaterial(want.of)
  local ix
  for _, p in ipairs(want.pin == "color" and SVC.COLOR_PINS or { want.pin }) do ix = ix or pinIndex(m, p) end
  local src = ix and m:getInputNodeIx(ix)
  if not src then return nil end
  local out = src:getProperties().outputType
  if out ~= e.node:getProperties().outputType then error(want.of .. " has no " .. e.kind .. " on " .. want.pin) end
  if not src:getProperties().pinOwned then return src end
  return SVC.proxyNode(key, index, function() return root():copyItemTree(src) end)
end

-- a * b for rows of 3 x 4 matrices (column vectors, the last column the place)
function SVC.matMul(a, b)
  local r = {}
  for i = 1, 3 do
    r[i] = {}
    for j = 1, 4 do
      r[i][j] = a[i][1] * b[1][j] + a[i][2] * b[2][j] + a[i][3] * b[3][j] + (j == 4 and a[i][4] or 0)
    end
  end
  return r
end

function SVC.inverse(m)
  local a, b, c = m[1], m[2], m[3]
  local d = a[1] * (b[2] * c[3] - b[3] * c[2]) - a[2] * (b[1] * c[3] - b[3] * c[1]) + a[3] * (b[1] * c[2] - b[2] * c[1])
  if math.abs(d) < 1e-18 then return nil end
  local r = {
    { (b[2] * c[3] - b[3] * c[2]) / d, (a[3] * c[2] - a[2] * c[3]) / d, (a[2] * b[3] - a[3] * b[2]) / d },
    { (b[3] * c[1] - b[1] * c[3]) / d, (a[1] * c[3] - a[3] * c[1]) / d, (a[3] * b[1] - a[1] * b[3]) / d },
    { (b[1] * c[2] - b[2] * c[1]) / d, (a[2] * c[1] - a[1] * c[2]) / d, (a[1] * b[2] - a[2] * b[1]) / d } }
  for i = 1, 3 do r[i][4] = -(r[i][1] * a[4] + r[i][2] * b[4] + r[i][3] * c[4]) end
  return r
end

-- The matrix a transform node stands for; nil when there is none.
function SVC.transformOf(node)
  if not node then return nil end
  local ok, m = pcall(node.getAttribute, node, octane.A_TRANSFORM)
  if ok and type(m) == "table" and type(m[1]) == "table" then return m end
  local function three(pin, def)
    local okP, v = pcall(node.getPinValue, node, pin)
    if okP and type(v) == "number" then return { v, v, v } end
    return okP and type(v) == "table" and { v[1], v[2] or def, v[3] or def } or { def, def, def }
  end
  local t, r, sc = three("translation", 0), three("rotation", 0), three("scale", 1)
  local function turn(axis, deg)
    local c, sn = math.cos(math.rad(deg)), math.sin(math.rad(deg))
    if axis == "X" then return { { 1, 0, 0, 0 }, { 0, c, -sn, 0 }, { 0, sn, c, 0 } } end
    if axis == "Y" then return { { c, 0, sn, 0 }, { 0, 1, 0, 0 }, { -sn, 0, c, 0 } } end
    return { { c, -sn, 0, 0 }, { sn, c, 0, 0 }, { 0, 0, 1, 0 } }
  end
  local okO, o = pcall(node.getPinValue, node, "rotationOrder")
  local order = ({ [0] = "XYZ", "XZY", "YXZ", "YZX", "ZXY", "ZYX" })[okO and tonumber(o) or 2] or "YXZ"
  local deg = { X = r[1], Y = r[2], Z = r[3] }
  local out = { { 1, 0, 0, t[1] }, { 0, 1, 0, t[2] }, { 0, 0, 1, t[3] } }
  for i = 1, 3 do local a = order:sub(i, i); out = SVC.matMul(out, turn(a, deg[a])) end
  return SVC.matMul(out, { { sc[1], 0, 0, 0 }, { 0, sc[2], 0, 0 }, { 0, 0, sc[3], 0 } })
end

SVC.PROJECTIONS = { "NT_PROJ_UVW", "NT_PROJ_BOX", "NT_PROJ_SPHERICAL", "NT_PROJ_CYLINDRICAL", "NT_PROJ_LINEAR",
                    "NT_PROJ_TRIPLANAR" }

-- The node for an input that takes more than a value; nil: none.
function SVC.proxySource(key, index, e, want)
  if want.material then return defaultMaterial(want.material) end
  if want.of then return SVC.materialInput(key, index, e, want) end
  if want.image then return SVC.imageNode(want.image, want.grey) end
  if want.geometry then return meshNode(want.geometry) end
  if want.matrix then
    local own = e.kept and e.kept.matrix
    return SVC.proxyNode(key, index, function()
      local n = octane.node.create{ type = octane.NT_TRANSFORM_VALUE, name = "transform", graphOwner = root() }
      n:setAttribute(octane.A_TRANSFORM, own and SVC.matMul(own, want.matrix) or want.matrix, true)
      return n
    end)
  end
  if want.projection then
    local nt = octane[SVC.PROJECTIONS[want.projection] or ""]
    if not nt then error("projection " .. tostring(want.projection)) end
    return SVC.proxyNode(key, index, function()
      local n = octane.node.create{ type = nt, name = "projection", graphOwner = root() }
      local ix, sz = pinIndex(n, "transform") or pinIndex(n, "boxTransform"), want.size or 1
      if ix and sz ~= 1 then
        local tr = octane.node.create{ type = octane.NT_TRANSFORM_VALUE, name = "size", pinOwnerNode = n, pinOwnerIx = ix }
        tr:setAttribute(octane.A_TRANSFORM, { { sz, 0, 0, 0 }, { 0, sz, 0, 0 }, { 0, 0, sz, 0 } }, true)
      end
      return n
    end)
  end
  return nil
end

-- Gives input `e` of proxy `key` what Operandi wants (nil: the file's own).
function SVC.setProxyInput(key, g, index, e, want)
  if want and not e.kept then
    -- the file's own, for later: a linker's pin destroys what it owns
    local src = SVC.linkerSource(e.node)
    if src and src:getProperties().pinOwned then
      local owner = e.inside and g or root()
      src = owner:copyItemTree(src)
      src:updateProperties{ name = e.inside and (e.name .. " (file)") or (PFX .. "proxydef " .. key .. " " .. index) }
      if not e.inside then NEWNODE(src) end
    end
    e.kept = { src = src, matrix = e.kind == "transform" and SVC.transformOf(src) or nil }
  end
  local function clean(using)     -- the node an earlier value needed
    local name = PFX .. "proxydef " .. key .. " " .. index .. " set"
    local n = find(name)
    if n and not (using and nodeId(using) == nodeId(n)) then S.known[name] = nil; n:destroy() end
  end
  if not want then
    if not e.kept then return end
    if e.kept.src then e.node:connectTo("input", e.kept.src) else SVC.unlink(e.node) end
    if e.through then e.through:destroy(); e.through = nil end
    clean()
    return
  end
  local lk = e.node
  if e.inside then
    -- nodes connect within one graph only: a linker of the proxy's graph
    -- hands the value to the graph inside it
    if not e.through then
      e.through = octane.node.create{ type = e.nt, name = e.name, graphOwner = g }
      e.node:connectTo("input", e.through)
    end
    lk = e.through
  end
  if want.value ~= nil then
    SVC.linkerValue(lk, e.kind, want.value)
    clean()
    return
  end
  local src = SVC.proxySource(key, index, e, want)
  if src then lk:connectTo("input", src)
  elseif want.of then
    -- the material has nothing there (no emission, no medium)
    SVC.unlink(lk)
  else error("nothing to connect") end
  clean(src)
end

-- A material that changed: on the inputs that use it, or a value of it.
function SVC.proxyMaterial(tag, m)
  for key, list in pairs(S.proxyIn or {}) do
    local g = find(PFX .. "proxy " .. key)
    for index, e in ipairs(g and list or {}) do
      local w = e.want
      if w and w.material == tag then
        local lk = e.through or e.node
        local cur = SVC.linkerSource(lk)
        if not cur or nodeId(cur) ~= nodeId(m) then lk:connectTo("input", m) end
      elseif w and w.of == tag then
        local ok, err = pcall(SVC.setProxyInput, key, g, index, e, w)
        if not ok then logError("proxy input " .. e.name .. ": " .. tostring(err)) end
      end
    end
  end
end

-- The meshes on Geometry In inputs stay while a proxy uses them.
function SVC.proxyMeshes(used)
  for key, list in pairs(S.proxyIn or {}) do
    if used[PFX .. "proxy " .. key] then
      for _, e in ipairs(list) do
        if e.want and e.want.geometry then used[PFX .. "mesh " .. e.want.geometry.key] = true end
      end
    end
  end
end

-- Keys on the inputs of a proxy in `graph` (the scene, or its copy for an
-- ORBX): anim.proxies of the animation file.
function SVC.animateProxies(graph, anim, times, r, fail)
  for _, a in ipairs(anim.proxies or {}) do
    local key = SVC.proxyKey(a.proxy)
    local g = SVC.firstNamed(graph, PFX .. "proxy " .. key)
    local node, own
    for _, e in ipairs(g and SVC.proxyInputs(g) or {}) do
      if e.name == a.input then node = SVC.linkerSource(e.node) end
    end
    for _, e in ipairs(S.proxyIn and S.proxyIn[key] or {}) do
      if e.name == a.input and e.kept then own = e.kept.matrix end
    end
    local values, attr = a.values, octane.A_VALUE
    if a.kind == "matrix" then
      attr = octane.A_TRANSFORM
      if own then
        values = {}
        for i, m in ipairs(a.values) do values[i] = SVC.matMul(own, m) end
      end
    end
    if node and SVC.animate(node, attr, times, values) then r.proxies = (r.proxies or 0) + 1
    else fail("proxy input " .. tostring(a.input)) end
  end
end

local function proxyGeometry(px)
  local key = proxyKey(px)
  S.proxyFiles = S.proxyFiles or {}
  S.proxyFiles[key] = px.file
  local name = PFX .. "proxy " .. key
  local g = find(name)
  S.proxyIn = S.proxyIn or {}
  if g and S.proxyIn[key] then return proxyOutput(g), key end
  -- a graph from before this service started: what its inputs were in the
  -- file is no longer known, so it is read again
  if g then SVC.dropProxy(key, g) end
  g = SVC.importProxy(px.file, root(), name)
  NEWNODE(g)
  S.proxyIn[key] = SVC.proxyInputs(g)
  -- where the geometry comes from: the render target's mesh input, else an
  -- output linker of the file, else its top geometry node(s)
  local out = nil
  local rts, geos, used = {}, {}, {}
  for _, it in ipairs(g:getOwnedItems()) do
    local pr = it:getProperties()
    if pr.type == octane.NT_RENDERTARGET then rts[#rts + 1] = it
    elseif pr.type == octane.NT_OUT_GEOMETRY then out = out or it
    elseif pr.isNode and pr.outputType == octane.PT_GEOMETRY and not pr.isLinker then geos[#geos + 1] = it
    elseif pr.isGraph then
      -- the whole model in one node graph (0.8.59): its geometry output
      local okO, outs = pcall(it.getOutputNodes, it)
      for _, o in ipairs(okO and outs or {}) do
        if o:getProperties().type == octane.NT_OUT_GEOMETRY then geos[#geos + 1] = o end
      end
    end
  end
  if rts[1] then
    local ix = pinIndex(rts[1], "mesh")
    local src = ix and rts[1]:getConnectedNodeIx(ix)
    if src then
      out = octane.node.create{ type = octane.NT_OUT_GEOMETRY, name = "Proxy geometry", graphOwner = g }
      out:connectTo("input", src)
    end
  end
  if not out and #geos > 0 then
    -- the geometry nodes nobody else uses
    for _, n in ipairs(geos) do
      for i = 1, n:getPinCount() do
        local ok, c = pcall(n.getConnectedNodeIx, n, i)
        if ok and c then used[nodeId(c) or 0] = true end
      end
    end
    local tops = {}
    for _, n in ipairs(geos) do if not used[nodeId(n)] then tops[#tops + 1] = n end end
    local src = tops[1]
    if #tops > 1 then
      src = octane.node.create{ type = octane.NT_GEO_GROUP, name = "Proxy group", graphOwner = g }
      src:setAttribute(octane.A_PIN_COUNT, #tops); src:evaluate()
      for i, n in ipairs(tops) do src:connectToIx(i, n) end
    end
    if src then
      out = octane.node.create{ type = octane.NT_OUT_GEOMETRY, name = "Proxy geometry", graphOwner = g }
      out:connectTo("input", src)
    end
  end
  if not out then error("no geometry in proxy " .. px.file) end
  -- a scene file's render target, camera and settings are not part of a proxy
  for _, it in ipairs(g:getOwnedItems()) do
    local pr = it:getProperties()
    if pr.isNode and not pr.isLinker and (pr.type == octane.NT_RENDERTARGET or SCENE_TYPES[pr.outputType]) then
      it:destroy()
    end
  end
  local delay, speed = px.delay or 0, px.speed or 1
  if delay ~= 0 or speed ~= 1 or px.range then
    local okT, errT = pcall(octane.nodegraph.setLinearTimeTransform, g, delay, speed, px.range)
    if not okT then logError("proxy time: " .. tostring(errT)) end
  end
  return out, key
end

-- Object layer of an object (the plugin's oc_ channels on meshes and
-- instances): an object layer map between placement and geometry, so that
-- instances of one mesh can differ. Objects at Octane's defaults have none.
local OL_DEFAULTS = { general_visibility = 1.0, camera_visibility = true, shadow_visibility = true,
                      dirtVisibility = true, curvatureVisibility = true, roundEdgesVisibility = true,
                      layerId = 1, bakingGroupId = 1, randomSeed = 0, customAov = 4096, customAovChannel = 0,
                      lightPassMask = 4194303, traceSets = "", objectColor = { 0, 0, 0 } }

-- What a light's shadow rays leave out (0.8.64): `set` is the name of a trace
-- set (the objects in it cast no shadow of this light), "-name" all but it.
-- The rule goes on the light's object layer `layer`; nil takes it away.
function SVC.shadowRule(key, layer, set)
  local groupName, ruleName = PFX .. "shadowrules " .. key, PFX .. "shadowrule " .. key
  if not (layer and set and pinIndex(layer, "traceSetVisibilityRules")) then
    for _, nm in ipairs({ groupName, ruleName }) do
      local n = find(nm); if n then n:destroy(); S.known[nm] = nil end
    end
    return
  end
  local ok, err = pcall(function()
    local rule = ensure(octane.NT_TRACE_SET_VISIBILITY_RULE, ruleName)
    setPin(rule, "exclude", set)
    setPin(rule, "applyToBounceTypes", 8)        -- shadow rays only
    local group = ensure(octane.NT_TRACE_SET_VISIBILITY_RULE_GROUP, groupName)
    if group:getPinCount() < 1 then group:setAttribute(octane.A_RULE_COUNT, 1); group:evaluate() end
    group:connectToIx(1, rule)
    connect(layer, "traceSetVisibilityRules", group)
  end)
  if not ok then logError("shadow rule " .. key .. ": " .. tostring(err)) end
end

local function objectLayer(id, geo, layer, shadowSet)
  local mapName, olName = PFX .. "olmap " .. id, PFX .. "ol " .. id
  if not layer then
    for _, nm in ipairs({ mapName, olName }) do
      local n = find(nm); if n then n:destroy(); S.known[nm] = nil end
    end
    SVC.shadowRule("ol" .. id, nil, nil)
    return geo
  end
  local l = ensure(octane.NT_OBJECTLAYER, olName)
  for pin, def in pairs(OL_DEFAULTS) do
    local v = layer[pin]
    if v == nil then v = def end
    if not pcall(setPin, l, pin, v) then logError("object layer " .. id .. ": " .. pin) end
  end
  SVC.shadowRule("ol" .. id, l, shadowSet)
  local m = ensure(octane.NT_OBJECTLAYER_MAP, mapName)
  local cur = m:getInputNodeIx(1)
  if not cur or nodeId(cur) ~= nodeId(geo) then
    m:connectToIx(1, geo)
    m:evaluate()
  end
  -- one pin per object layer of the input (one for a mesh, more in a proxy)
  for i = 2, m:getPinCount() do
    local c = m:getInputNodeIx(i)
    if not c or nodeId(c) ~= nodeId(l) then m:connectToIx(i, l) end
  end
  return m
end
SVC.objectLayer = objectLayer      -- (the scatters' too; no local more)

-- What decides an object's nodes (not its matrix): unchanged, the object is
-- left as it is. Modo sends the whole list whenever one object changes, and
-- while it writes the meshes of a scene in steps after every step; handling
-- every object each time took ~16 ms per object (305 objects: 5 s per list).
function SVC.inputSig(w)
  local out = {}
  local function add(v)
    if type(v) ~= "table" then out[#out + 1] = tostring(v); return end
    for _, x in ipairs(v) do add(x) end
    out[#out + 1] = ";"
  end
  for _, k in ipairs({ "value", "material", "of", "pin", "image", "grey", "matrix", "projection", "size" }) do
    out[#out + 1] = k; add(w[k])
  end
  add(w.geometry and w.geometry.key)
  return table.concat(out, " ")
end

-- The values on the proxies' inputs: `items` {`proxy` as in the objects op,
-- `inputs` [{`name`, and one of `value`, `material`, `of` with `pin`,
-- `image`, `matrix`, `projection` with `size`, `geometry`}]}. An input not
-- named goes back to what the file has.
function OPS.proxyinputs(op)
  for _, it in ipairs(op.items or {}) do
    local key = proxyKey(it.proxy)
    local g, list = find(PFX .. "proxy " .. key), S.proxyIn and S.proxyIn[key]
    if g and list then
      local want = {}
      for _, i in ipairs(it.inputs or {}) do want[i.name] = i end
      for index, e in ipairs(list) do
        -- the plug-in's channels have no spaces in their names
        local n = want[e.name] and e.name or (e.name:gsub(" ", "_"))
        local w = want[n]
        want[n] = nil
        local sig = w and SVC.inputSig(w) or ""
        if sig ~= (e.sig or "") then
          local ok, err = pcall(SVC.setProxyInput, key, g, index, e, w)
          if ok then e.sig, e.want = sig, w
          else logError("proxy input " .. e.name .. ": " .. tostring(err)) end
        end
      end
      for name, _ in pairs(want) do logError("proxy without input " .. name .. ": " .. tostring(it.proxy.file)) end
    end
  end
end

-- Reads the inputs of an ORBX without placing it: out/proxy_inputs.json.
function OPS.proxyinfo(op)
  local out = { gen = op.gen, file = op.file, service = SVC.VERSION, inputs = {} }
  local holder = octane.nodegraph.createRootGraph("Operandi LiveBridge proxy inputs")
  local ok, err = pcall(function()
    local g = SVC.importProxy(op.file, holder, "proxy")
    for i, e in ipairs(SVC.proxyInputs(g)) do
      out.inputs[i] = { name = e.name, kind = e.kind, default = SVC.inputDefault(e) }
    end
  end)
  holder:destroy()
  if not ok then out.error = tostring(err) end
  writeAtomic(OUT .. "/proxy_inputs.json", octane.json.encode(out))
end

-- Meshes of the scene as an ORBX for a proxy: one node graph "Proxy" with
-- the geometry as its output and the colour of every material behind a
-- Texture In of the material's name (0.8.59).
function OPS.proxysave(op)
  local out = { gen = op.gen, path = op.path, inputs = {} }
  local tmp = octane.nodegraph.createRootGraph("Operandi LiveBridge proxy save")
  local ok, err = pcall(function()
    local placed, first = {}, nil
    for _, id in ipairs(op.items or {}) do
      local pl = find(PFX .. "obj " .. id)
      if pl then
        first = first or pl
        placed[#placed + 1] = pl
      end
    end
    if not first then error("Octane doesn't have the mesh; is it shown?") end
    local tags = {}
    for _, m in ipairs(ownedWithPrefix(PFX .. "mat ")) do tags[m.name] = INAME(m):sub(#PFX + 5) end
    local g = octane.nodegraph.create{ type = octane.GT_STANDARD, name = "Proxy", graphOwner = tmp }
    local base = SVC.transformOf(first:getInputNode(octane.P_TRANSFORM))
    -- all at once, so that what they share stays shared
    local group = octane.node.create{ type = octane.NT_GEO_GROUP, name = PFX .. "proxy save", graphOwner = root() }
    group:setAttribute(octane.A_PIN_COUNT, #placed); group:evaluate()
    for i, pl in ipairs(placed) do group:connectToIx(i, pl) end
    local okC, copy = pcall(g.copyItemTree, g, group)
    group:destroy()
    if not okC then error(copy) end
    copy:updateProperties{ name = "Geometry" }
    -- the first mesh's place is the origin
    local inv = base and SVC.inverse(base)
    if inv then
      for i = 1, copy:getPinCount() do
        local pl = copy:getInputNodeIx(i)
        pl:setPinValue(octane.P_TRANSFORM, SVC.matMul(inv, SVC.transformOf(pl:getInputNode(octane.P_TRANSFORM))))
      end
    end
    local geo = octane.node.create{ type = octane.NT_OUT_GEOMETRY, name = "Geometry", graphOwner = g }
    geo:connectTo("input", copy)
    for _, m in ipairs(g:getOwnedItems()) do
      local tag = m:getProperties().isNode and tags[m.name]
      local ix
      for _, p in ipairs(tag and SVC.COLOR_PINS or {}) do ix = ix or pinIndex(m, p) end
      local src = ix and m:getInputNodeIx(ix)
      if src then
        local label = tag:gsub("_", " ")
        local lk = octane.node.create{ type = octane.NT_IN_TEXTURE, name = label, graphOwner = g }
        local sp = src:getProperties()
        if sp.pinOwned and (sp.type == octane.NT_TEX_RGB or sp.type == octane.NT_TEX_FLOAT) then
          local v = src:getAttribute(octane.A_VALUE)
          if sp.type == octane.NT_TEX_FLOAT and type(v) == "table" then v = v[1] end
          SVC.linkerValue(lk, "texture", v)
        else
          -- what feeds an input lies outside its graph
          lk:connectTo("input", tmp:copyItemTree(src))
        end
        m:connectToIx(ix, lk)
        m:updateProperties{ name = label }
        out.inputs[#out.inputs + 1] = label
      end
    end
    octane.nodegraph.exportToFile(tmp, op.path)
  end)
  tmp:destroy()
  if not ok then out.error = tostring(err) end
  writeAtomic(OUT .. "/proxy_saved.json", octane.json.encode(out))
end

local function objSig(o)
  return table.concat({ tostring(o.key), tostring(o.subd or 0),
                        o.proxy and octane.json.encode(o.proxy) or "",
                        o.layer and octane.json.encode(o.layer) or "", tostring(o.vis), tostring(o.shadowSet) }, "|")
end

local function matKey(m)
  local out = {}
  local function add(v)
    if type(v) == "table" then for _, x in ipairs(v) do add(x) end
    else out[#out + 1] = string.format("%.7g", v) end
  end
  add(m)
  return table.concat(out, ",")
end

function OPS.objects(op)
  local keep = {}
  local changed = false
  S.objSig = S.objSig or {}
  S.objMat = S.objMat or {}
  for _, o in ipairs(op.items) do
    keep[o.id] = true
    local sig = objSig(o)
    local mk = matKey(o.matrix)
    local same = S.objects[o.id] ~= nil and S.objSig[o.id] == sig
    local pl = same and find(PFX .. "obj " .. o.id) or nil
    if pl then
      -- unchanged: at most a new place
      if S.objMat[o.id] ~= mk then
        pl:setPinValue(octane.P_TRANSFORM, o.matrix)
        S.objMat[o.id] = mk
      end
      goto continue
    end
    changed = true
    S.objSig[o.id] = sig
    S.objMat[o.id] = mk
    pl = placement(o.id)
    if o.proxy then
      local ok, out, key = pcall(proxyGeometry, o.proxy)
      if ok and out then
        pl:connectTo(octane.P_GEOMETRY, objectLayer(o.id, out, o.layer))
        S.objects[o.id] = "proxy " .. key
      else
        logError(tostring(out))
        S.objects[o.id] = "proxy ?"
      end
    else
      local mesh = meshNode(o)
      pl:connectTo(octane.P_GEOMETRY, objectLayer(o.id, mesh, o.layer, o.shadowSet))
      S.objects[o.id] = o.key
    end
    pl:setPinValue(octane.P_TRANSFORM, o.matrix)
    if o.vis ~= nil then visSwitch("obj", o.id, pl, o.vis) else dropVis("obj", o.id) end
    ::continue::
  end
  for id, _ in pairs(S.objects) do
    if not keep[id] then
      changed = true
      local pl = find(PFX .. "obj " .. id); if pl then pl:destroy() end
      objectLayer(id, nil, nil)
      dropVis("obj", id)
      S.objects[id] = nil
      S.objSig[id], S.objMat[id] = nil, nil
    end
  end
  -- neu aufgebaute Objekte: ihre Material Map (Varianten aus dem Shader-Tree-Stapel) wieder einsetzen
  if changed and APPLY_OBJECT_VARIANTS then APPLY_OBJECT_VARIANTS() end
  if not changed then return end
  -- meshes nobody uses any more
  local used = {}
  for _, key in pairs(S.objects) do
    used[PFX .. "mesh " .. key] = true
    used[PFX .. key] = true                 -- "proxy <key>"
  end
  for _, key in pairs(S.scatters or {}) do
    used[PFX .. "mesh " .. key] = true
    used[PFX .. key] = true
  end
  SVC.proxyMeshes(used)
  for _, prefix in ipairs({ PFX .. "mesh ", PFX .. "proxy " }) do
    for _, it in ipairs(ownedWithPrefix(prefix)) do
      local n = INAME(it)
      if not used[n] then
        if prefix == PFX .. "proxy " then SVC.dropProxy(n:sub(#prefix + 1), it)
        else S.known[n] = nil; it:destroy() end
      end
    end
  end
  rebuildGroup()
end

-- visibility of keyed items at the current time: only the switch index
function OPS.visibility(op)
  for _, v in ipairs(op.items or {}) do
    local sw = find(visName(v.kind or "obj", v.id))
    local idx = sw and sw:getInputNodeIx(1)
    if idx then pcall(idx.setAttribute, idx, octane.A_VALUE, v.on and 1 or 2) end
  end
end

function OPS.xform(op)
  for _, x in ipairs(op.items) do
    local pl = find(PFX .. "obj " .. x.id)
    if pl then pl:setPinValue(octane.P_TRANSFORM, x.matrix) end
  end
end

-- True when the file exists and is not empty. Octane crashes on an empty
-- image file (a Dropbox placeholder, for example) and stops at a modal dialog
-- for a missing one, so neither is ever handed to it.
local function usableFile(path)
  if not path or path == "" then return false end
  local f = io.open(path, "rb")
  if not f then return false end
  local size = f:seek("end")
  f:close()
  return (size or 0) > 0
end

-- Empties filename attributes in OCS text whose file is not usable.
local function cleanOcs(xml)
  return (xml:gsub("(<attr name=[\"']filename[\"'][^>]*>)([^<]*)(</attr>)", function(a, path, c)
    if path == "" or usableFile(path) then return nil end
    logError("texture left out (missing or empty): " .. path)
    return a .. c
  end))
end

-- An 8-bit image (PNG, JPEG, ...) holds sRGB colours. Octane's image node
-- reads it as linear sRGB unless its colorSpace pin says sRGB (soak run 6,
-- 7.12.: the HDRI test sky was 1.3-1.8x too bright; gamma has no effect on a
-- linear image). The pin gets an owned colour space node set to sRGB.
local EIGHT_BIT = { png = true, jpg = true, jpeg = true, bmp = true, gif = true, tga = true, tif = true, tiff = true }
local function srgbImage(t, path)
  local ext = tostring(path or ""):match("%.([%w]+)$")
  if not (ext and EIGHT_BIT[ext:lower()]) then return end
  local ix = pinIndex(t, "colorSpace")
  if not ix then return end
  pcall(function()
    local cs = t:getInputNodeIx(ix)
    if not cs then
      local info = t:getPinInfoIx(ix)
      cs = octane.node.create{ type = info.defaultNodeType, name = "colorSpace", pinOwnerNode = t, pinOwnerIx = ix }
    end
    cs:setAttribute(octane.A_COLOR_SPACE, octane.namedColorSpace.SRGB, true)
  end)
end

local function imageNode(path, linear)
  if not usableFile(path) then
    logError("texture left out (missing or empty): " .. tostring(path))
    return nil
  end
  local name = PFX .. "tex " .. path .. (linear and " (linear)" or "")
  local t = find(name)
  if not t then
    t = ensure(octane.NT_TEX_IMAGE, name)
    t:setAttribute(octane.A_FILENAME, path)
    t:evaluate()
    if linear then pcall(setPin, t, "gamma", 1.0) else srgbImage(t, path) end
  end
  return t
end

SVC.imageNode = imageNode

-- The environment's image (nil: none, its node goes). Octane looks at the
-- middle of the image where Operandi looks at its edge (measured, straight
-- along -Z): half a turn, on a node of its own, as a material may show the
-- same file.
function SVC.skyImage(path)
  local name = PFX .. "sky image"
  local t = find(name)
  local usable = path and usableFile(path)
  if t and not (usable and t:getAttribute(octane.A_FILENAME) == path) then
    t:destroy(); S.known[name] = nil; t = nil
  end
  if path and not usable then logError("texture left out (missing or empty): " .. tostring(path)) end
  if usable and not t then
    t = ensure(octane.NT_TEX_IMAGE, name)
    t:setAttribute(octane.A_FILENAME, path)
    t:evaluate()
    srgbImage(t, path)
    setPin(t, "transform", { { 1, 0, 0, 0.5 }, { 0, 1, 0, 0 }, { 0, 0, 1, 0 } })
  end
  return t
end

-- An OSL texture node with Operandi's shader for one material input
-- (scene snapshot `albedo_osl`...): compiled again only when the code changes.
local function oslNode(tag, slot, code)
  local name = PFX .. "osl " .. tag .. " " .. slot
  local t = find(name)
  if t and t:getProperties().type ~= octane.NT_TEX_OSL then t:destroy(); t = nil end
  -- an image is a file parameter of the shader, a pin of the node: the pin
  -- keeps its value when the code changes, so another image (another render
  -- pass, a replaced texture) needs a new node
  local function files(text)
    local list = {}
    for line in tostring(text):gmatch("[^\n]+") do
      if line:find('widget = "filename"', 1, true) then list[#list + 1] = line end
    end
    return table.concat(list, "\n")
  end
  if t then
    local okF, before = pcall(t.getAttribute, t, "shaderCode")
    if okF and before ~= "" and files(before) ~= files(code) then t:destroy(); t = nil end
  end
  t = t or ensure(octane.NT_TEX_OSL, name)
  local okC, cur = pcall(t.getAttribute, t, "shaderCode")
  if not (okC and cur == code) then
    local ok, err = pcall(t.setAttribute, t, "shaderCode", code, true)
    if not ok then logError("OSL " .. tag .. " " .. slot .. ": " .. tostring(err)) end
  end
  local okE, errs = pcall(t.getAttribute, t, "errors")
  if okE and errs and errs ~= "" then
    logError("OSL " .. tag .. " " .. slot .. ": " .. tostring(errs):sub(1, 300))
  end
  return t
end

-- The OSL node of an input that no longer has one goes.
local function dropOsl(tag, slot)
  local t = find(PFX .. "osl " .. tag .. " " .. slot)
  if t then t:destroy() end
end

-- Names of all items directly in the scene graph.
-- Ids of all items directly in the scene graph (to find what a copy added).
local function rootNames()
  local set = {}
  for _, it in ipairs(root():getOwnedItems()) do set[it:getProperties().id] = true end
  return set
end


-- ---------------------------------------------------------------- Octane node trees from Modo
-- The plugin's Octane nodes in Modo's Schematic (cmOctane...) arrive as a tree
-- {label, cm, values, links}. The node type is found by its default name
-- ("Checks texture"), which is what the plugin calls it as well.

local function norm(s) return (tostring(s or ""):lower():gsub("[^%w]", "")) end

local function nodeTypes()
  if S.nodeTypes then return S.nodeTypes end
  local byName, list, rankOf = {}, {}, {}
  -- Several Octane nodes share a default name ("Comparison", "Range",
  -- "Normal"); the plugin's nodes are the ordinary texture/material ones, so
  -- those win, MaterialX, AOV-layer and internal variants last. Sorted, so the
  -- choice is the same on every start.
  local function rank(k)
    if k:match("_INTERNAL$") then return 9 end
    if k:sub(1, 20) == "NT_OUTPUT_AOV_LAYER_" then return 8 end
    if k:sub(1, 9) == "NT_TEX_MX" then return 7 end
    if k:sub(1, 7) == "NT_GEO_" then return 6 end
    if k:sub(1, 23) == "NT_TEX_COMPOSITE_LAYER_" then return 3 end
    if k:sub(1, 7) == "NT_TEX_" or k:sub(1, 7) == "NT_MAT_" then return 1 end
    return 2
  end
  local keys = {}
  for k, v in pairs(octane) do
    if type(k) == "string" and k:sub(1, 3) == "NT_" and type(v) == "number" then keys[#keys + 1] = k end
  end
  table.sort(keys)
  local g = octane.nodegraph.createRootGraph("Operandi LiveBridge node names")
  for _, k in ipairs(keys) do
    local v = octane[k]
    local ok, node = pcall(octane.node.create, { type = v, name = "", graphOwner = g })
    if ok and node then
      local n = norm(node:getProperties().name)
      local r = rank(k)
      if not byName[n] or r < rankOf[n] then byName[n] = v; rankOf[n] = r end
      list[#list + 1] = { n, v, r }
    end
  end
  g:destroy()
  S.nodeTypes = { byName = byName, list = list }
  return S.nodeTypes
end

-- Plugin node (cmOctane<Name>) -> Octane node type, where the default names do
-- not decide it (several Octane nodes share a name, or none matches).
local CM_MAP = {
  Compare = "NT_TEX_COMPARE", Blackbody = "NT_EMIS_BLACKBODY", Textureemission = "NT_EMIS_TEXTURE", Displacement = "NT_DISPLACEMENT",
  Mixmat = "NT_MAT_MIX", Mixtexture = "NT_TEX_MIX", TexMathBinary = "NT_TEX_MATH_BINARY",
  TexMathUnary = "NT_TEX_MATH_UNARY", BoxProj = "NT_PROJ_BOX", Boolean = "NT_BOOL", Float = "NT_FLOAT",
  FloatColor = "NT_FLOAT", Integer = "NT_INT", Enum = "NT_ENUM", String = "NT_STRING", Filename = "NT_FILE",
  IntComponentMerger = "NT_INT_COMPONENT_MERGER", IntComponentPicker = "NT_INT_COMPONENT_PICKER",
  FloatComponentMerger = "NT_FLOAT_COMPONENT_MERGER", FloatComponentPicker = "NT_FLOAT_COMPONENT_PICKER",
  FloatMathBinary = "NT_FLOAT_MATH_BINARY", FloatMathUnary = "NT_FLOAT_MATH_UNARY", FloatRange = "NT_FLOAT_RANGE",
  FloatIf = "NT_FLOAT_IF", IntIf = "NT_INT_IF", FloatToInt = "NT_FLOAT_TO_INT", IntToFloat = "NT_INT_TO_FLOAT",
  FloatRelationalOperator = "NT_FLOAT_RELATIONAL_OPERATOR", IntRelationalOperator = "NT_INT_RELATIONAL_OPERATOR",
  BoolLogicOperator = "NT_BOOL_LOGIC_OPERATOR", TexRange = "NT_TEX_RANGE",
  DiffuseMaterialLayer = "NT_MAT_DIFFUSE_LAYER", SpecularMaterialLayer = "NT_MAT_SPECULAR_LAYER",
  MetallicMaterialLayer = "NT_MAT_METALLIC_LAYER", SheenMaterialLayer = "NT_MAT_SHEEN_LAYER",
  LayeredMaterial = "NT_MAT_LAYER", LayerGroup = "NT_MAT_LAYER_GROUP", CompositeMaterial = "NT_MAT_COMPOSITE",
  CompositeTexture = "NT_TEX_COMPOSITE", MatClipping = "NT_MAT_CLIPPING",
  MatOpenPbrSurface = "NT_MAT_OPEN_PBR_SURFACE", MatStandardSurface = "NT_MAT_STANDARD_SURFACE",
  MedStandardVolume = "NT_MED_STANDARD_VOLUME", Gradient = "NT_TEX_GRADIENT", Gradient2 = "NT_TEX_GRADIENT",
  ToonRamp = "NT_TOON_RAMP", ToonRamp2 = "NT_TOON_RAMP", VolumeGradient = "NT_VOLUME_RAMP",
  VolumeGradient2 = "NT_VOLUME_RAMP", Transform2dFromUv = "NT_TRANSFORM_2D_FROM_UV",
  TransformLookat = "NT_TRANSFORM_LOOKAT", VecRotation = "NT_VEC_ROTATION",
  VertexDisplacement = "NT_VERTEX_DISPLACEMENT", VertexDisplacementMixer = "NT_VERTEX_DISPLACEMENT_MIXER",
  OutputAov = "NT_OUTPUT_AOV", AOVOutputGroup = "NT_OUTPUT_AOV_GROUP", RenderAovGroup = "NT_RENDER_AOV_GROUP",
  CompositeAOVLayer = "NT_COMPOSITE_AOV_LAYER",
}
-- the value of a value node (Float, Integer, Bool, RGB ...) is its A_VALUE attribute
local VALUE_CHANNELS = { float = true, integer = true, enabled = true, color = true, value = true, string = true }

local function snake(s) return (s:gsub("(%l)(%u)", "%1_%2"):gsub("(%d)(%u)", "%1_%2"):upper()) end
-- also splits a capital before a capitalised word ("ZDepth" -> Z_DEPTH)
local function snake2(s) return snake((s:gsub("(%u)(%u%l)", "%1_%2"))) end

local function typeFor(desc)
  -- the node type the kit names (plugin_nodes.json), when this Octane has it
  if desc.nt and octane[desc.nt] then return octane[desc.nt] end
  local cm = desc.cm or ""
  local mapped = CM_MAP[cm]
  if mapped and octane[mapped] then return octane[mapped] end
  -- families whose default names repeat elsewhere ("Adjust hue" is a texture
  -- layer and an output AOV layer): by the plugin name, NT_<FAMILY>_<NAME>
  for prefix, family in pairs({ TexCompositeLayer = "NT_TEX_COMPOSITE_LAYER_", Tex = "NT_TEX_",
                                OutputAovLayer = "NT_OUTPUT_AOV_LAYER_", Proj = "NT_PROJ_" }) do
    if cm:sub(1, #prefix) == prefix and #cm > #prefix then
      local nt = octane[family .. snake(cm:sub(#prefix + 1))]
      if nt then return nt end
    end
  end
  -- render AOVs (AovZDepth -> NT_AOV_Z_DEPTH), geometry (GeoSdfBox ->
  -- NT_GEO_SDF_BOX, GeoGaussianSplat, GeoMeshVolumeSdf); the soak found no
  -- node for them by their default names
  for prefix, family in pairs({ Aov = "NT_AOV_", Geo = "NT_GEO_" }) do
    if cm:sub(1, #prefix) == prefix and #cm > #prefix then
      local rest = cm:sub(#prefix + 1)
      local nt = octane[family .. snake2(rest)] or octane[family .. snake(rest)]
      if nt then return nt end
    end
  end
  local t = nodeTypes()
  local a, b = norm(desc.label), norm(desc.cm)
  if a ~= "" and t.byName[a] then return t.byName[a] end
  if t.byName[b] then return t.byName[b] end
  -- closest default name: the longest one the plugin name starts with (or that
  -- starts with it); sorted, so the same node is chosen every time
  if not t.sorted then
    t.sorted = {}
    for _, e in ipairs(t.list) do t.sorted[#t.sorted + 1] = e end
    table.sort(t.sorted, function(x, y)
      if #x[1] ~= #y[1] then return #x[1] > #y[1] end
      if x[1] ~= y[1] then return x[1] < y[1] end
      if x[3] ~= y[3] then return x[3] < y[3] end
      return x[2] < y[2]
    end)
  end
  for _, e in ipairs(t.sorted) do
    if b ~= "" and #e[1] >= 4 and (b:sub(1, #e[1]) == e[1] or e[1]:sub(1, #b) == b) then return e[2] end
  end
  return nil
end

-- Pin of a node by the plugin's channel name: exact, else ignoring case,
-- spaces and punctuation ("efficiencyortexture" = "efficiency or texture").
local function pinFor(node, name)
  local ix = pinIndex(node, name)
  if ix then return ix end
  local n = norm(name)
  for i = 1, node:getPinCount() do
    if norm(node:getPinInfoIx(i).name) == n then return i end
  end
  return nil
end

-- PT_BIT_MASK (light ID and light pass masks) takes a plain number too
-- (tested in Octane X 2027.1); it used to be dropped without a word
local VALUE_PINS = { [octane.PT_BOOL] = true, [octane.PT_FLOAT] = true, [octane.PT_INT] = true,
                     [octane.PT_ENUM] = true, [octane.PT_STRING] = true, [octane.PT_BIT_MASK or -1] = true }

local function setValueAttr(node, v)
  local tries = { v }
  if type(v) == "number" then tries[#tries + 1] = { v, 0, 0 }; tries[#tries + 1] = (v ~= 0) end
  for _, w in ipairs(tries) do
    if pcall(node.setAttribute, node, octane.A_VALUE, w, false) then return true end
  end
  return false
end

-- Dynamic pins (list nodes, ramps) come without their default value node, and
-- setPinValue only writes into a connected node: make that node, owned by the pin.
-- texture pins without a default node whose plugin value counts
local OWN_TEXTURE_PINS = { transmission = true }

local function ownValueNode(node, ix, v)
  local ok, cur = pcall(node.getInputNodeIx, node, ix)
  if ok and cur then return end
  local info = node:getPinInfoIx(ix)
  local t = info and info.defaultNodeType
  if (not t or t == 0) and info and info.type == octane.PT_TEXTURE and OWN_TEXTURE_PINS[info.name] then
    -- 0.8.31: a texture pin without a default node (the universal
    -- material's transmission) ignored a value set on it (soak run 10):
    -- the value goes into a float or RGB texture of its own. 0.8.32: only
    -- on the pins listed (on all of them a white texture replaced the
    -- environment's sky and bump pins got a texture, soak run 14)
    if type(v) == "number" then t = octane.NT_TEX_FLOAT
    elseif type(v) == "table" and #v >= 3 then t = octane.NT_TEX_RGB end
  end
  if t and t ~= 0 then
    pcall(octane.node.create, { type = t, name = info.name, pinOwnerNode = node, pinOwnerIx = ix })
  end
end

local function setPinIx(node, ix, v)
  ownValueNode(node, ix, v)
  local info = node:getPinInfoIx(ix)
  if info then
    local single = (info.dimensionCount or 1) == 1
    if type(v) == "table" and (info.type == octane.PT_BOOL or
        ((info.type == octane.PT_FLOAT or info.type == octane.PT_INT) and single)) then
      v = v[1]                         -- a vector value node on a single-value pin
    end
    if info.type == octane.PT_BOOL and type(v) == "number" then v = (v ~= 0) end
  end
  return pcall(node.setPinValueIx, node, ix, v)
end

-- The daylight's sundir pin holds a "Sun direction" node (from latitude,
-- longitude and time) by default: a direction set on the pin never reached
-- Octane (soak run 5, 7.12.). The direction goes into an owned float value
-- node that takes the sun direction node's place.
local function setSunDir(node, v)
  local ix = pinIndex(node, "sundir")
  if not ix or type(v) ~= "table" then return false end
  return (pcall(function()
    local cur = node:getInputNodeIx(ix)
    if not (cur and cur:getProperties().type == octane.NT_FLOAT) then
      cur = octane.node.create{ type = octane.NT_FLOAT, name = "sundir", pinOwnerNode = node, pinOwnerIx = ix }
    end
    cur:setAttribute(octane.A_VALUE, { v[1], v[2], v[3] }, true)
  end))
end

-- Channels of the plugin that have no Octane counterpart (its own import
-- settings), and Octane attributes that size a node's list of inputs.
local PLUGIN_ONLY = { textureImportType = true, colorType = true, controlPoints = true, xmlString = true }
local COUNT_ATTRS = { "materialCount", "layerCount", "pin_count", "displacementCount" }

-- Nodes with a variable number of inputs (composite material/texture, layered
-- material, layer groups, displacement mixer): the plugin always has its
-- maximum number of channels ("Layer_1" ... "Layer_20"); Octane gets as many
-- pins as the highest one that is linked (or, without links, that has a value).
local function sizeInputs(node, attrs, values, links)
  for _, a in ipairs(COUNT_ATTRS) do
    if attrs[a] then
      local n = 0
      for name, _ in pairs(links or values or {}) do
        local k = tonumber(tostring(name):match("_(%d+)$") or tostring(name):match("_(%d+)_%a+$"))
        if k and k > n then n = k end
      end
      if n > 0 then
        pcall(node.setAttribute, node, a, n, false)
        pcall(node.evaluate, node)
      end
      return n
    end
  end
end

-- Ramps (gradient map, toon ramp, volume ramp, "apply gradient map" layer):
-- control points from the plugin's curves ("@gradient": [[pos, rgb], ...]) or,
-- in the older nodes, from Position_k / Value_k (k = 1 ... controlPoints; the
-- tenth point is Position_0).
local function setRamp(node, attrs, values, handled)
  if not attrs.controlpoints then return end
  local points = nil
  for name, v in pairs(values) do
    if name:sub(1, 1) == "@" and type(v) == "table" then points = v; handled[name] = true end
  end
  if not points then
    local n = tonumber(values.controlPoints) or 0
    if n > 0 and values.Position_1 ~= nil then
      points = {}
      for k = 1, math.min(n, 10) do
        local j = k % 10
        local pos, val = values["Position_" .. j], values["Value_" .. j]
        if pos ~= nil then points[#points + 1] = { pos, val or 0 } end
      end
    end
  end
  for name, _ in pairs(values) do
    if name:match("^Position_%d+$") or name:match("^Value_%d+$") then handled[name] = true end
  end
  handled.controlPoints = true
  -- the plugin's "Apply gradient map" layer has an input value Octane does not
  if not pinFor(node, "input") then handled.input = true end
  if not points or #points == 0 then return end
  table.sort(points, function(a, b) return a[1] < b[1] end)
  pcall(node.setAttribute, node, "controlpoints", #points, false)
  pcall(node.evaluate, node)
  for k, p in ipairs(points) do
    local ixP, ixV = pinFor(node, "Position " .. k), pinFor(node, "Value " .. k)
    if ixP then setPinIx(node, ixP, p[1]) end
    if ixV then
      local v = p[2]
      if type(v) == "number" then v = { v, v, v } end
      setPinIx(node, ixV, v)
    end
  end
end

-- Puts the plugin's channel values onto an Octane node. Returns the names
-- that found no place (for the coverage test and the log). `links` are the
-- pins that will be linked (they decide how many inputs a list node gets).
local function applyValues(node, values, links)
  values = values or {}
  local attrs = {}
  for _, a in ipairs(node:getProperties().attributeNames or {}) do attrs[a] = true end
  local handled, missed = {}, {}
  -- OSL (texture, projection): the shader file's code goes into the node,
  -- Octane compiles it and makes a pin per shader parameter. The code is kept
  -- in the node, so an ORBX needs no .osl file.
  if values.oslFilename ~= nil then
    handled.oslFilename = true
    if attrs.shaderCode then
      local code = values.oslFilename ~= "" and readFile(values.oslFilename) or nil
      if code then
        -- gleicher Code: nicht neu setzen (Octane würde neu kompilieren)
        local okC, cur = pcall(node.getAttribute, node, "shaderCode")
        if not (okC and cur == code) then pcall(node.setAttribute, node, "shaderCode", code, true) end
        local okR, res = pcall(node.getAttribute, node, "result")
        local okE, errs = pcall(node.getAttribute, node, "errors")
        if okE and errs and errs ~= "" then
          logError("OSL " .. values.oslFilename .. ": " .. tostring(errs):sub(1, 300))
        end
      else
        missed[#missed + 1] = "oslFilename (file missing)"
      end
    end
  end
  sizeInputs(node, attrs, values, links)
  setRamp(node, attrs, values, handled)
  for name, v in pairs(values) do
    if handled[name] or PLUGIN_ONLY[name] then
      -- done above, or nothing to do
    elseif name == "sundir" and (node:getProperties().type == octane.NT_ENV_DAYLIGHT
                                 or node:getProperties().type == octane.NT_ENV_PLANETARY) then
      if not setSunDir(node, v) then missed[#missed + 1] = name end
    else
      local ix = pinFor(node, name)
      if ix then
        local info = node:getPinInfoIx(ix)
        -- a number on a link pin (texture, projection, ...) is the plugin's
        -- unlinked default; the Octane pin keeps its own
        if info.type == octane.PT_TRANSFORM and type(v) == "table" and type(v[1]) == "table" then
          -- a 3x4 matrix (shader tree stacks: texture locator of a projection). setPinValue on the pin is
          -- ignored without error (tested 21.11.); the matrix has to sit on an owned transform value node
          local okT = pcall(function()
            local t = node:getInputNodeIx(ix)
            if not (t and t:getProperties().type == octane.NT_TRANSFORM_VALUE) then
              t = octane.node.create{ type = octane.NT_TRANSFORM_VALUE, name = name, pinOwnerNode = node, pinOwnerIx = ix }
            end
            t:setAttribute(octane.A_TRANSFORM, v, true)
          end)
          if not okT then missed[#missed + 1] = name .. " (matrix)" end
        elseif VALUE_PINS[info.type] or type(v) == "table" then
          if not setPinIx(node, ix, v) then missed[#missed + 1] = name end
        elseif info.type == octane.PT_TEXTURE and type(v) == "number" then
          -- a plain value on a texture pin (metallic, roughness, specular
          -- ...): the plug-in's value for it, as a float texture
          if not setPinIx(node, ix, v) then missed[#missed + 1] = name end
        end
      elseif attrs[name] then
        if name == "filename" then
          if usableFile(v) then pcall(node.setAttribute, node, name, v, false)
          else missed[#missed + 1] = name .. " (file missing)" end
        else
          pcall(node.setAttribute, node, name, v, false)
        end
      elseif VALUE_CHANNELS[name] and setValueAttr(node, v) then
        -- done
      else
        missed[#missed + 1] = name
      end
    end
  end
  return missed
end

local VALUE_CMS = { Float = true, FloatColor = true, Integer = true, Boolean = true }

-- The value of a plain value node of the plugin, or nil.
local function valueOf(desc)
  if not VALUE_CMS[desc.cm or ""] or next(desc.links or {}) then return nil end
  for _, k in ipairs({ "float", "color", "integer", "enabled", "value" }) do
    local v = (desc.values or {})[k]
    if v ~= nil then
      if desc.cm == "Boolean" and type(v) == "number" then return v ~= 0 end
      return v
    end
  end
  return nil
end

local function buildTree(desc, prefix, counter)
  counter = counter or { n = 0 }
  local t = typeFor(desc)
  if not t then error("no Octane node for " .. tostring(desc.label or desc.cm)) end
  counter.n = counter.n + 1
  local node = octane.node.create{ type = t, name = prefix .. " " .. counter.n .. " " .. (desc.label or desc.cm),
                                   graphOwner = root() }
  NEWNODE(node)
  applyValues(node, desc.values, desc.links or {})
  for pin, sub in pairs(desc.links or {}) do
    -- a plain value node (Float, Integer, Boolean …) on a pin is just its
    -- value: set on the pin, no extra node (an OSL shader has dozens of them)
    local v = valueOf(sub)
    local ix = v ~= nil and pinFor(node, pin) or nil
    if ix and sub.cm == "Float" and type(v) == "table" then
      -- the plugin's Float node is a vector; on a single value or a
      -- texture pin only its first component counts (not a colour)
      local info = node:getPinInfoIx(ix)
      if info and (info.type == octane.PT_TEXTURE or (info.dimensionCount or 1) == 1) then v = v[1] end
    end
    if ix and setPinIx(node, ix, v) then
      -- done
    else
    local ok, child = pcall(buildTree, sub, prefix, counter)
    if ok and child then
      local ix2 = pinFor(node, pin)
      if ix2 then node:connectToIx(ix2, child) end
    else logError("node tree: " .. tostring(child)) end
    end
  end
  pcall(node.evaluate, node)
  return node
end

-- Coverage test: every plugin node in nodetest.json (written by Modo) is
-- built with the same translation; reports nodes without an Octane type and
-- channel values that found no pin, attribute or value.
function OPS.nodetest(op)
  local text = readFile(DIR .. "/" .. (op.file or "nodetest.json"))
  local okD, data = pcall(octane.json.decode, text or "")
  if not okD or not data then error("nodetest.json unreadable") end
  local g = octane.nodegraph.createRootGraph("Operandi LiveBridge node test")
  local res = { total = 0, clean = 0, noType = {}, missed = {}, types = {} }
  local names = {}
  for k in pairs(data.trees or {}) do names[#names + 1] = k end
  table.sort(names)
  for _, cm in ipairs(names) do
    local desc = data.trees[cm]
    res.total = res.total + 1
    local t = typeFor(desc)
    if not t then
      res.noType[#res.noType + 1] = cm
    else
      local n = octane.node.create{ type = t, name = "test", graphOwner = g }
      if not S.ntNames then
        S.ntNames = {}
        for k, v in pairs(octane) do
          if type(k) == "string" and k:sub(1, 3) == "NT_" and type(v) == "number" then S.ntNames[v] = k end
        end
      end
      res.types[cm] = S.ntNames[t] or tostring(t)
      local missed = applyValues(n, desc.values, nil)
      -- links of the test tree must find their pins too
      for pin, _ in pairs(desc.links or {}) do
        if not pinFor(n, pin) then missed[#missed + 1] = "link " .. pin end
      end
      if #missed > 0 then table.sort(missed); res.missed[cm] = missed else res.clean = res.clean + 1 end
      n:destroy()
    end
  end
  g:destroy()
  writeAtomic(OUT .. "/nodetest.json", octane.json.encode(res))
end

-- The node catalog for the Schematic (node_catalog.py): every node type this
-- Octane makes, with its output type and its input pins (name, label, pin
-- type, default node type and value). Read from the running Octane, so the
-- kit ships no list of Octane's nodes; written to out/node_catalog.json.
function OPS.nodecatalog(op)
  -- a pin's default as plain JSON values (nested inside: the main chunk is
  -- at Lua's limit of 200 locals)
  local function plain(v, depth)
    local t = type(v)
    if t == "number" or t == "string" or t == "boolean" then return v end
    if t == "table" and (depth or 0) < 2 then
      local out = {}
      for k, x in pairs(v) do
        local px = plain(x, (depth or 0) + 1)
        if px ~= nil and (type(k) == "number" or type(k) == "string") then out[k] = px end
      end
      return out
    end
    return nil
  end
  local ntName, ptName = {}, {}
  -- Octane's other number constants (NOISE_TYPE_..., ...): the names of the
  -- values an enum pin takes (0.8.48)
  local constants = {}
  for k, v in pairs(octane) do
    if type(k) == "string" and type(v) == "number" then
      if k:match("^%u[%u%d_]+$") and not k:match("^[NP]T_") and not k:match("^[AP]_") then constants[k] = v end
      if k:sub(1, 3) == "NT_" then if not ntName[v] or k < ntName[v] then ntName[v] = k end
      elseif k:sub(1, 3) == "PT_" then if not ptName[v] or k < ptName[v] then ptName[v] = k end end
    end
  end
  local keys = {}
  for v, k in pairs(ntName) do keys[#keys + 1] = k end
  table.sort(keys)
  local g = octane.nodegraph.createRootGraph("Operandi LiveBridge node catalog")
  local nodes, failed = {}, {}
  for _, k in ipairs(keys) do
    local ok, n = pcall(octane.node.create, { type = octane[k], name = "", graphOwner = g })
    if ok and n then
      local pr = n:getProperties()
      local pins = {}
      for i = 1, n:getPinCount() do
        local okI, info = pcall(n.getPinInfoIx, n, i)
        if okI and info then
          local pin = { name = info.name, label = info.label, description = info.description,
                        type = ptName[info.type] or tostring(info.type),
                        node = info.defaultNodeType and ntName[info.defaultNodeType] or nil,
                        group = info.groupName, dims = info.dimensionCount }
          local okV, v = pcall(n.getPinValueIx, n, i)
          if okV then pin.default = plain(v) end
          -- whatever else Octane says about an enum pin (0.8.48)
          if info.type == octane.PT_ENUM then pin.info = plain(info) end
          pins[#pins + 1] = pin
        end
      end
      nodes[#nodes + 1] = { nt = k, name = pr.name, output = ptName[pr.outputType] or tostring(pr.outputType),
                            linker = pr.isLinker or nil, pins = pins }
      n:destroy()
    else
      failed[#failed + 1] = k
    end
  end
  g:destroy()
  local version
  pcall(function() version = octane.apiinfo.octaneName() .. " " .. octane.apiinfo.octaneVersion() end)
  writeAtomic(OUT .. "/node_catalog.json", octane.json.encode({
    gen = op.gen, service = SVC.VERSION, octane = version, nodes = nodes, failed = failed,
    constants = constants }))
end

-- Shader-Tree-Stapel (Prototyp, Konzept qkLiveBridge-ShaderTree-Konzept): Modo sendet je Material-Tag
-- die Layer, die im Shader Tree über dem Material gelten, je Kanal von unten nach oben, Gruppen
-- verschachtelt. Hier wird daraus pro Pin eine Kette aus Mix-Texturen vor dem bisherigen Inhalt des
-- Pins: oben = Layer, unten = was darunter liegt, Menge = Deckkraft × Maske. Inhalte von Node-Layern
-- und Masken sind Bäume, die sich alle Materialien teilen ("stree <Modo-Id>").
S.stacks = S.stacks or {}        -- tag -> letzter stack-Op (nach OPS.material wieder anwenden)
S.stackBase = S.stackBase or {}  -- tag -> { pin -> { node = interner Name } | { value = v } }
S.streeSig = S.streeSig or {}    -- Modo-Id -> Signatur des gebauten Baums
local MIX_TOP, MIX_BOTTOM = "texture2", "texture1"   -- Mix-Textur: Menge 1 = texture2 (getestet 20.11.)

local function stackPrefix(tag) return PFX .. "stack " .. tag .. " " end

-- den Pins des Materials ihren Inhalt von vor dem Stapel zurückgeben, die Kette entfernen
local function restoreStack(tag)
  local base = S.stackBase[tag]
  local m = find(PFX .. "mat " .. tag)
  if base and m then
    for pin, b in pairs(base) do
      local ix = pinFor(m, pin)
      if ix then
        local src = b.node and find(b.node)
        if src then m:connectToIx(ix, src)
        elseif b.value ~= nil then
          pcall(m.disconnectIx, m, ix)
          setPinIx(m, ix, b.value)
        end
      end
    end
  end
  S.stackBase[tag] = nil
  destroyPrefix(stackPrefix(tag))
end

local function treeShape(desc)
  local keys = {}
  for k in pairs(desc.values or {}) do keys[#keys + 1] = k end
  table.sort(keys)
  -- eine andere Shader-Datei baut neu (in den vorhandenen Node geschrieben fehlten danach die Pins, 21.11.)
  return octane.json.encode({ cm = desc.cm, label = desc.label, links = desc.links or {}, keys = keys,
                              osl = (desc.values or {}).oslFilename })
end

local function sharedTree(id, desc)
  local prefix = PFX .. "stree " .. id
  local sig = octane.json.encode(desc)
  if S.streeSig[id] == sig then
    for _, n in ipairs(ownedWithPrefix(prefix .. " 1 ")) do return n end
  end
  -- nur Werte am obersten Node geändert (ein Regler an einem OSL-Procedural, Gamma eines Bildes): in den
  -- vorhandenen Node schreiben – neu gebaut müsste ein OSL-Node neu kompilieren
  S.streeShape = S.streeShape or {}
  local shape = treeShape(desc)
  if S.streeSig[id] and S.streeShape[id] == shape then
    for _, n in ipairs(ownedWithPrefix(prefix .. " 1 ")) do
      applyValues(n, desc.values, desc.links or {})
      pcall(n.evaluate, n)
      S.streeSig[id] = sig
      return n
    end
  end
  destroyPrefix(prefix .. " ")
  S.streeSig[id] = nil
  local ok, top = pcall(buildTree, desc, prefix)
  if not ok then logError("stack tree " .. id .. ": " .. tostring(top)); return nil end
  S.streeSig[id] = sig
  S.streeShape[id] = shape
  return top
end

local function stackNode(ctx, nt, label)
  ctx.n = ctx.n + 1
  local n = octane.node.create{ type = nt, name = ctx.prefix .. ctx.n .. " " .. label, graphOwner = root() }
  NEWNODE(n)
  return n
end

local function valueNode(ctx, v, label)
  local n = stackNode(ctx, type(v) == "table" and octane.NT_TEX_RGB or octane.NT_TEX_FLOAT, label)
  setValueAttr(n, v)
  return n
end

local function asNode(ctx, x, label)
  if x == nil then return nil end
  if x.node then return x.node end
  return valueNode(ctx, x.value, label)
end

local function contentOf(ctx, c, color, label)
  if not c then return nil end
  if c.tree then
    local n = sharedTree(c.tree, ctx.trees[c.tree] or {})
    return n and { node = n } or nil
  end
  local v = c.value
  if color and type(v) ~= "table" then v = { v, v, v } end
  if not color and type(v) == "table" then v = v[1] end
  return { value = v }
end

local function linkPin(node, pin, x, ctx, label)
  local ix = pinFor(node, pin)
  if not ix then logError("stack: no pin " .. pin); return end
  local src = asNode(ctx, x, label)
  if src then node:connectToIx(ix, src) end
end

-- Modos Blend-Modi -> Octanes Blend-Modi der Composite Texture (Werte aus den Plugin-Definitionen)
-- Getestet 20.11.: Layer_1 liegt unten; Modos Subtract (unten - Layer) ist Octanes "From" (29), Octanes
-- "Subtract" (23) rechnet Layer - unten. Divide: ungeprüft.
local BLEND_MODES = { multiply = 14, add = 0, subtract = 29, screen = 21, divide = 30, difference = 5,
                      darken = 4, lighten = 10, overlay = 17, hardlight = 8, exclusion = 6, softlight = 22,
                      colordodge = 3, colorburn = 2, normalblend = 51 }
local COMP_BOTTOM, COMP_TOP = "Layer_1", "Layer_2"   -- Layer_1 liegt unten (getestet 20.11.)

-- top mit Modos Blend-Modus über cur verrechnet (Composite Texture aus zwei Ebenen)
local function blendOver(ctx, cur, top, blend, label)
  local mode = BLEND_MODES[blend or "normal"]
  if not mode then
    if blend and blend ~= "normal" then logError("stack: blend mode " .. tostring(blend) .. " drawn as normal") end
    return top
  end
  local comp = stackNode(ctx, octane.NT_TEX_COMPOSITE, label .. " " .. blend)
  pcall(comp.setAttribute, comp, "layerCount", 2, false)
  pcall(comp.evaluate, comp)
  local lower = stackNode(ctx, octane.NT_TEX_COMPOSITE_LAYER, label .. " below")
  linkPin(lower, "input", cur, ctx, label .. " below value")
  local upper = stackNode(ctx, octane.NT_TEX_COMPOSITE_LAYER, label .. " " .. blend .. " layer")
  linkPin(upper, "input", top, ctx, label .. " value")
  local ix = pinFor(upper, "blendMode")
  if ix then setPinIx(upper, ix, mode) end
  local b, t = pinFor(comp, COMP_BOTTOM), pinFor(comp, COMP_TOP)
  if not b or not t then logError("stack: composite texture has no " .. COMP_BOTTOM .. "/" .. COMP_TOP); return top end
  comp:connectToIx(b, lower)
  comp:connectToIx(t, upper)
  return { node = comp }
end

-- Modos Invert: 1 - Wert
local function inverted(ctx, top, label)
  if top == nil then return nil end
  if top.value ~= nil then
    local v = top.value
    if type(v) == "table" then return { value = { 1 - v[1], 1 - v[2], 1 - v[3] } } end
    return { value = 1 - v }
  end
  local inv = stackNode(ctx, octane.NT_TEX_INVERT, label .. " invert")
  linkPin(inv, "texture", top, ctx, label)
  return { node = inv }
end

-- cur über top legen: Mix mit Menge = Deckkraft × Maske
local function mixOver(ctx, cur, top, opacity, mask, label, blend, invert, alpha)
  if top == nil or (opacity or 1) <= 0 then return cur end
  if invert then top = inverted(ctx, top, label) end
  if blend and blend ~= "normal" then top = blendOver(ctx, cur, top, blend, label) end
  local m = mask and contentOf(ctx, mask, false, label .. " mask")
  -- Alpha einer Image Map ("use"): wirkt wie eine weitere Maske
  local a = alpha and contentOf(ctx, alpha, false, label .. " alpha")
  if a and m then
    local both = stackNode(ctx, octane.NT_TEX_MULTIPLY, label .. " mask x alpha")
    linkPin(both, "texture1", m, ctx, label .. " mask")
    linkPin(both, "texture2", a, ctx, label .. " alpha")
    m = { node = both }
  elseif a then
    m = a
  end
  if (opacity or 1) >= 1 and not m then return top end
  local mix = stackNode(ctx, octane.NT_TEX_MIX, label)
  linkPin(mix, MIX_BOTTOM, cur, ctx, label .. " below")
  linkPin(mix, MIX_TOP, top, ctx, label .. " value")
  local amount
  if m and (opacity or 1) < 1 then
    local mul = stackNode(ctx, octane.NT_TEX_MULTIPLY, label .. " opacity")
    linkPin(mul, "texture1", m, ctx, label .. " mask")
    linkPin(mul, "texture2", { value = opacity }, ctx, label .. " opacity")
    amount = { node = mul }
  else
    amount = m or { value = opacity }
  end
  linkPin(mix, "amount", amount, ctx, label .. " amount")
  return { node = mix }
end

-- Inhalt mal Faktor (Modos Diffuse-Stärke bei Modo-Materialien)
local function scaled(ctx, top, scale, label)
  if top == nil or scale == nil or scale == 1 then return top end
  if top.value ~= nil then
    local v = top.value
    if type(v) == "table" then return { value = { v[1] * scale, v[2] * scale, v[3] * scale } } end
    return { value = v * scale }
  end
  local mul = stackNode(ctx, octane.NT_TEX_MULTIPLY, label .. " amount")
  linkPin(mul, "texture1", top, ctx, label)
  linkPin(mul, "texture2", { value = scale }, ctx, label .. " amount value")
  return { node = mul }
end

local function compileItems(ctx, items, cur, color, scale)
  for _, e in ipairs(items or {}) do
    if e.group then
      local inner = compileItems(ctx, e.items, cur, color, scale)
      cur = mixOver(ctx, cur, inner, e.opacity, e.mask, e.name or "group", e.blend, e.invert)
    else
      local top = scaled(ctx, contentOf(ctx, e.content, color, e.name or "layer"), scale, e.name or "layer")
      cur = mixOver(ctx, cur, top, e.opacity, e.mask, e.name or "layer", e.blend, e.invert,
                    e.content and e.content.alpha)
    end
  end
  return cur
end

local FLAT = { normal = { 0.5, 0.5, 1 }, bump = 0 }

local function applyStack(op)
  local tag = op.tag
  restoreStack(tag)
  local m = find(PFX .. "mat " .. tag)
  if not m or not op.channels or next(op.channels) == nil then return end
  local base = {}
  for _, ch in pairs(op.channels) do
    local pin, ix
    for _, p in ipairs(ch.pins or {}) do
      ix = pinFor(m, p)
      if ix then pin = m:getPinInfoIx(ix).name; break end
    end
    if not ix then
      logError("stack " .. tag .. ": material has none of " .. table.concat(ch.pins or {}, ", "))
    else
      local cur = m:getInputNodeIx(ix)
      local start
      if cur and not cur:getProperties().pinOwned then
        base[pin] = { node = INAME(cur) }
        start = { node = cur }
      else
        local okV, v = pcall(m.getPinValueIx, m, ix)
        if not okV or v == nil or (FLAT[pin] ~= nil and cur == nil) then v = FLAT[pin] or (ch.color and { 0, 0, 0 } or 0) end
        base[pin] = { value = v }
        start = { value = v }
      end
      local ctx = { prefix = stackPrefix(tag) .. pin .. " ", n = 0, trees = op.trees or {} }
      local out = compileItems(ctx, ch.items, start, ch.color, ch.scale)
      if out and out.node and out.node ~= cur then m:connectToIx(ix, out.node)
      elseif out and out.value ~= nil and out ~= start then
        -- ein reiner Wert (Constant ohne Maske, volle Deckkraft) ersetzt den Pin; vorher ging er verloren
        m:connectToIx(ix, valueNode(ctx, out.value, "value"))
      end
    end
  end
  S.stackBase[tag] = base
end

function OPS.stack(op)
  if op.channels and next(op.channels) ~= nil then S.stacks[op.tag] = op else S.stacks[op.tag] = nil end
  applyStack(op)
  STACK_TREE_GC()
end

-- Bäume, die kein Stapel und keine Variante mehr braucht
function STACK_TREE_GC()
  local used = {}
  for _, o in pairs(S.stacks) do for id, _ in pairs(o.trees or {}) do used[id] = true end end
  for _, v in pairs(S.vars or {}) do for id, _ in pairs(v.op.trees or {}) do used[id] = true end end
  for id, _ in pairs(S.streeSig) do
    if not used[id] then destroyPrefix(PFX .. "stree " .. id .. " "); S.streeSig[id] = nil end
  end
end

-- Varianten für Objekte mit Item-Masken: eine Kopie des Materials ("mat <tag>~<schlüssel>") mit eigenem
-- Stapel, im Objekt über eine Material Map ("matmap <obj>") zwischen Mesh und Object Layer Map/Placement.
S.vars = S.vars or {}            -- Variantenname -> { op = Variante, gen = Material-Stand beim Kopieren }
S.varObjects = S.varObjects or {}  -- Objekt-Id -> { pin -> Variantenname }
S.matGen = S.matGen or {}        -- tag -> Zähler, steigt mit jedem OPS.material

local function variantMaterial(vname, v)
  local tag = v.tag
  local m = find(PFX .. "mat " .. tag)
  if not m then return nil end
  local cur = S.vars[vname]
  local have = find(PFX .. "mat " .. vname)
  local fresh = not (cur and have and cur.gen == (S.matGen[tag] or 0))
  if fresh then
    restoreStack(vname)
    if have then have:destroy(); S.known[PFX .. "mat " .. vname] = nil end
    destroyPrefix(PFX .. "matvar " .. vname .. " ")
    -- vom Material ohne Stapel kopieren, danach den Stapel des Tags wieder anlegen
    local saved = S.stacks[tag]
    restoreStack(tag)
    local before = rootNames()
    local c = root():copyItemTree(m)
    c:updateProperties{ name = PFX .. "mat " .. vname }
    NEWNODE(c)
    local i = 0
    for _, it in ipairs(root():getOwnedItems()) do
      local pr = it:getProperties()
      if not before[pr.id] and pr.id ~= c:getProperties().id then
        i = i + 1
        it:updateProperties{ name = PFX .. "matvar " .. vname .. " " .. i .. " " .. pr.name }
        NEWNODE(it)
      end
    end
    if saved then local okS, e = pcall(applyStack, saved); if not okS then logError("stack " .. tag .. ": " .. tostring(e)) end end
  end
  -- Stapel nur neu bauen, wenn er sich geändert hat oder die Kopie neu ist
  local sig = octane.json.encode({ v.channels or {}, v.trees or {} })
  local prev = cur
  S.vars[vname] = { op = v, gen = S.matGen[tag] or 0, sig = sig }
  if fresh or not prev or prev.sig ~= sig or not S.stackBase[vname] then
    applyStack({ tag = vname, channels = v.channels, trees = v.trees })
  end
  return find(PFX .. "mat " .. vname)
end

local function dropVariant(vname)
  restoreStack(vname)
  local n = find(PFX .. "mat " .. vname)
  if n then n:destroy(); S.known[PFX .. "mat " .. vname] = nil end
  destroyPrefix(PFX .. "matvar " .. vname .. " ")
  S.vars[vname] = nil
end

-- Material Map eines Objekts setzen (wanted: pin -> Variantenname) oder entfernen (wanted = nil)
local function objectMatMap(id, wanted)
  local pl = find(PFX .. "obj " .. id)
  if not pl then return end
  local mapName = PFX .. "matmap " .. id
  local holder, hix = pl, pinIndex(pl, "geometry")
  if not hix then return end
  local n = pl:getInputNodeIx(hix)
  if n and INAME(n) == PFX .. "olmap " .. id then holder, hix = n, 1; n = n:getInputNodeIx(1) end
  local mm, geo = nil, n
  if n and INAME(n) == mapName then mm = n; geo = n:getInputNodeIx(1) end
  if not wanted or next(wanted) == nil then
    if mm then
      if geo then holder:connectToIx(hix, geo) end
      mm:destroy(); S.known[mapName] = nil
    end
    return
  end
  if not geo then return end
  if not mm then
    if not octane.NT_MAT_MAP then logError("stack: no NT_MAT_MAP in this Octane"); return end
    mm = ensure(octane.NT_MAT_MAP, mapName)
  end
  local c1 = mm:getInputNodeIx(1)
  if not c1 or nodeId(c1) ~= nodeId(geo) then mm:connectToIx(1, geo); pcall(mm.evaluate, mm) end
  for i = 2, mm:getPinCount() do
    local pin = mm:getPinInfoIx(i).name
    local target = (wanted[pin] and find(PFX .. "mat " .. wanted[pin]))
                   or (S.slotMat and S.slotMat[pin] and find(PFX .. "mat " .. S.slotMat[pin]))
                   or find(PFX .. "mat " .. (pin:match("^(.-)::") or pin))
    if target then
      local c = mm:getInputNodeIx(i)
      if not c or nodeId(c) ~= nodeId(target) then mm:connectToIx(i, target) end
    end
  end
  local h = holder:getInputNodeIx(hix)
  if not h or nodeId(h) ~= nodeId(mm) then holder:connectToIx(hix, mm) end
end

-- Slots aus Part-/Selection-Set-Masken an allen Meshes mit ihrem Material verbinden
S.slotMat = S.slotMat or {}
function APPLY_SLOTS()
  if next(S.slotMat) == nil then return end
  for _, it in ipairs(ownedWithPrefix(PFX .. "mesh ")) do
    if not INAME(it):find("@ml", 1, true) then
      for i = 1, it:getPinCount() do
        local info = it:getPinInfoIx(i)
        local sm = info.type == octane.PT_MATERIAL and S.slotMat[info.name]
        local m = sm and find(PFX .. "mat " .. sm)
        if m then
          local c = it:getInputNodeIx(i)
          if not c or nodeId(c) ~= nodeId(m) then it:connectToIx(i, m) end
        end
      end
    end
  end
end

function APPLY_OBJECT_VARIANTS()
  for id, wanted in pairs(S.varObjects) do
    local ok, e = pcall(objectMatMap, id, wanted)
    if not ok then logError("material map " .. id .. ": " .. tostring(e)) end
  end
end

-- Material-Slots des Meshes eines Objekts (Pin-Namen = Material-Tags), oder nil, wenn nicht feststellbar
local function objectSlots(id)
  local pl = find(PFX .. "obj " .. id)
  if not pl then return nil end
  local ix = pinIndex(pl, "geometry")
  local n = ix and pl:getInputNodeIx(ix)
  for _ = 1, 3 do
    if not n then return nil end
    local nm = INAME(n)
    if nm == PFX .. "olmap " .. id or nm == PFX .. "matmap " .. id then n = n:getInputNodeIx(1) else break end
  end
  if not n then return nil end
  local out = {}
  for i = 1, n:getPinCount() do
    local info = n:getPinInfoIx(i)
    if info.type == octane.PT_MATERIAL then out[info.name] = true end
  end
  return out
end

function OPS.stackvars(op)
  -- nur Varianten, die ein Objekt oder ein Slot wirklich braucht
  local objs, needed = {}, {}
  for _, vname in pairs(op.slots or {}) do needed[vname] = true end
  for id, w in pairs(op.objects or {}) do
    local slots = objectSlots(id)
    local ww = {}
    for pin, vname in pairs(w) do
      if not slots or slots[pin] then ww[pin] = vname; needed[vname] = true end
    end
    if next(ww) then objs[id] = ww end
  end
  local keep = {}
  for vname, v in pairs(op.variants or {}) do
    if needed[vname] then
      keep[vname] = true
      local ok, e = pcall(variantMaterial, vname, v)
      if not ok then logError("variant " .. vname .. ": " .. tostring(e)) end
    end
  end
  for vname, _ in pairs(S.vars) do if not keep[vname] then dropVariant(vname) end end
  -- Objekte ohne Variante mehr: Material Map weg
  for id, _ in pairs(S.varObjects) do
    if not objs[id] then pcall(objectMatMap, id, nil) end
  end
  S.varObjects = objs
  S.slotMat = op.slots or {}
  APPLY_SLOTS()
  APPLY_OBJECT_VARIANTS()
  STACK_TREE_GC()
end

-- nach einem neuen Material: Varianten dieses Tags neu kopieren, Material Maps neu verbinden
function REFRESH_VARIANTS(tag)
  S.matGen[tag] = (S.matGen[tag] or 0) + 1
  local any = false
  for vname, v in pairs(S.vars) do
    if v.op.tag == tag then
      any = true
      local ok, e = pcall(variantMaterial, vname, v.op)
      if not ok then logError("variant " .. vname .. ": " .. tostring(e)) end
    end
  end
  APPLY_SLOTS()
  if any or next(S.varObjects) then APPLY_OBJECT_VARIANTS() end
end


-- Diagnose: der Baum an Pins eines unserer Nodes als JSON (out/dump.json), für Tests.
local function dumpNode(n, depth, seen)
  if not n then return nil end
  local pr = n:getProperties()
  if not S.ntNames then
    S.ntNames = {}
    for k, v in pairs(octane) do
      if type(k) == "string" and k:sub(1, 3) == "NT_" and type(v) == "number" then S.ntNames[v] = k end
    end
  end
  local out = { name = pr.name, type = S.ntNames[pr.type] or tostring(pr.type), owned = pr.pinOwned or nil }
  if seen[pr.id] then out.seen = true; return out end
  seen[pr.id] = true
  if depth <= 0 then return out end
  local okA, v = pcall(n.getAttribute, n, octane.A_VALUE)
  if okA and v ~= nil then out.value = v end
  -- Text-Attribute (z. B. Compiler-Meldungen eines OSL-Nodes), gekürzt; den Shader-Code selbst nicht
  for _, a in ipairs(pr.attributeNames or {}) do
    if a ~= "shaderCode" then
      local okT, tv = pcall(n.getAttribute, n, a)
      if okT and (type(tv) == "string" or type(tv) == "boolean" or type(tv) == "number") then
        out.attrs = out.attrs or {}
        out.attrs[a] = type(tv) == "string" and tv:sub(1, 600) or tv
      end
    end
  end
  out.pins = {}
  for i = 1, n:getPinCount() do
    local info = n:getPinInfoIx(i)
    local ok, src = pcall(n.getInputNodeIx, n, i)
    if ok and src then
      out.pins[info.name] = dumpNode(src, depth - 1, seen)
    else
      local okV, val = pcall(n.getPinValueIx, n, i)
      if okV and val ~= nil and type(val) ~= "userdata" then out.pins[info.name] = { v = val } end
    end
  end
  return out
end

function OPS.dumppin(op)
  local res = {}
  for _, name in ipairs(op.nodes or {}) do
    local n = find(PFX .. name)
    if n then
      local entry = { ["(node)"] = dumpNode(n, 1, {}) }
      for _, pin in ipairs(op.pins or {}) do
        local ix = pinFor(n, pin)
        local src = ix and n:getInputNodeIx(ix)
        entry[pin] = src and dumpNode(src, op.depth or 6, {}) or (ix and "unconnected" or "no pin")
      end
      res[name] = entry
    else
      res[name] = "not found"
    end
  end
  writeAtomic(OUT .. "/dump.json", octane.json.encode(res))
end

function OPS.material(op)
  restoreStack(op.tag)
  local name = PFX .. "mat " .. op.tag
  local m
  if op.kind == "ocs" and op.xml then
    -- Import into a separate root graph first (importing straight into the
    -- scene while it renders is not safe), then copy the material tree over.
    local tmp = octane.nodegraph.createRootGraph("Operandi LiveBridge import")
    octane.nodegraph.importFromString(tmp, cleanOcs(op.xml), op.baseDir or DIR)
    local src
    for _, it in ipairs(tmp:getOwnedItems()) do
      local pr = it:getProperties()
      if pr.isNode and pr.outputType == octane.PT_MATERIAL then src = it end
    end
    if not src then tmp:destroy(); error("no material in OCS for " .. op.tag) end
    S.matRoot = S.matRoot or {}
    S.matRoot[op.tag] = src.name          -- for animated values of this node
    local old = find(name); if old then old:destroy() end
    destroyPrefix(PFX .. "matnode " .. op.tag .. " ")
    local before = rootNames()
    m = root():copyItemTree(src)
    tmp:destroy()
    m:updateProperties{ name = name }
    NEWNODE(m)
    local i = 0
    for _, it in ipairs(root():getOwnedItems()) do
      local pr = it:getProperties()
      if not before[pr.id] and pr.name ~= name then
        i = i + 1
        it:updateProperties{ name = PFX .. "matnode " .. op.tag .. " " .. i .. " " .. pr.name }
        NEWNODE(it)
      end
    end
  elseif op.kind == "tree" and op.tree then
    -- A material of Octane's own plug-in for the reference, from the scene
    -- file's records (plugin.py): its node tree, rebuilt only when it changed.
    S.matTreeSig = S.matTreeSig or {}
    m = find(name)
    if not (m and S.matTreeSig[op.tag] and S.matTreeSig[op.tag] == op.sig) then
      if m then m:destroy() end
      destroyPrefix(PFX .. "matnode " .. op.tag .. " ")
      local ok, top = pcall(buildTree, op.tree, PFX .. "matnode " .. op.tag)
      if ok and top then
        top:updateProperties{ name = name }
        m = top
        S.matTreeSig[op.tag] = op.sig
      else
        logError("material " .. op.tag .. ": " .. tostring(top))
        S.matTreeSig[op.tag] = nil
        m = ensure(octane.NT_MAT_UNIVERSAL, name)
      end
    end
  else
    m = find(name)
    if S.matTreeSig and S.matTreeSig[op.tag] then
      destroyPrefix(PFX .. "matnode " .. op.tag .. " ")
      S.matTreeSig[op.tag] = nil
    end
    -- an Octane material of the kit in Operandi's Shader Tree (materials.py):
    -- its Octane type and its values; a node of another type, or one that
    -- holds a kit material's values when Operandi's own material takes
    -- over, is made again
    local nt = (op.nt and octane[op.nt]) or octane.NT_MAT_UNIVERSAL
    S.matKit = S.matKit or {}
    if m and (m:getProperties().type ~= nt or (S.matKit[op.tag] and not op.values)) then
      m:destroy(); m = nil
    end
    m = m or ensure(nt, name)
    S.matKit[op.tag] = op.values and true or nil
    local cpin = op.colorPin or "albedo"
    -- a plain value where a texture was (another render pass, a layer turned
    -- off): the texture goes first, a value on its pin never reaches Octane
    local function free(ix, imagesOnly)
      local ok, c = pcall(m.getConnectedNodeIx, m, ix)
      if not (ok and c) or c:getProperties().pinOwned then return end
      if imagesOnly and INAME(c):sub(1, #PFX + 4) ~= PFX .. "tex " then return end
      if not pcall(m.disconnectIx, m, ix) then pcall(m.connectToIx, m, ix, nil) end
    end
    local function plain(pin, value)
      local ix = pinIndex(m, pin)
      if ix then free(ix); setPinIx(m, ix, value) end
    end
    for _, pin in ipairs({ "bump", "normal" }) do    -- an image that is gone
      local ix = not op[pin .. "Tex"] and pinIndex(m, pin)
      if ix then free(ix, true) end
    end
    if op.albedoOsl then connect(m, cpin, oslNode(op.tag, "albedo", op.albedoOsl))
    elseif op.albedoTex then connect(m, cpin, imageNode(op.albedoTex))
    elseif op.albedo then plain(cpin, op.albedo) end
    if not op.albedoOsl then dropOsl(op.tag, "albedo") end
    -- 0.8.27: texture layer stacks on roughness, metallic, specular,
    -- opacity and bump (Operandi's OSL of the stack, else its image file,
    -- else the plain value); a pin the material type lacks is skipped
    for _, slot in ipairs({ "roughness", "metallic", "specular", "opacity", "bump", "transmission" }) do
      local osl, tex = op[slot .. "Osl"], op[slot .. "Tex"]
      if osl and pinIndex(m, slot) then connect(m, slot, oslNode(op.tag, slot, osl))
      elseif tex then connect(m, slot, imageNode(tex, true))
      elseif op[slot] ~= nil then plain(slot, op[slot]) end
      if not (osl and pinIndex(m, slot)) then dropOsl(op.tag, slot) end
    end
    if op.normalTex then connect(m, "normal", imageNode(op.normalTex, true)) end
    -- 0.8.58: a glowing surface: a texture emission whose power is its
    -- radiance (Surface Brightness), from both sides as in Operandi
    local emName = PFX .. "matemission " .. op.tag
    if op.emission then
      local em = ensure(octane.NT_EMIS_TEXTURE, emName)
      setPin(em, "surfaceBrightness", true)
      setPin(em, "doubleSided", true)
      setPin(em, "power", op.emission.power)
      local pin = "efficiency or texture"
      if op.emission.osl then connect(em, pin, oslNode(op.tag, "emission", op.emission.osl))
      elseif op.emission.tex then connect(em, pin, imageNode(op.emission.tex))
      else
        local ix = pinIndex(em, pin)
        local ok, c = pcall(em.getConnectedNodeIx, em, ix)
        if ok and c and not c:getProperties().pinOwned then
          if not pcall(em.disconnectIx, em, ix) then pcall(em.connectToIx, em, ix, nil) end
        end
        ok, c = pcall(em.getInputNodeIx, em, ix)
        if not (ok and c and c:getProperties().type == octane.NT_TEX_RGB) then
          pcall(octane.node.create, { type = octane.NT_TEX_RGB, name = "texture", pinOwnerNode = em, pinOwnerIx = ix })
        end
        setPin(em, pin, op.emission.color or { 1, 1, 1 })
      end
      connect(m, "emission", em)
    else
      local em = find(emName)
      if em then S.known[emName] = nil; em:destroy() end
    end
    if not (op.emission and op.emission.osl) then dropOsl(op.tag, "emission") end
    -- 0.8.55: glass and the index of refraction. An op without them takes
    -- back what an earlier one set, so glass turned opaque is opaque again
    S.matGlass = S.matGlass or {}
    if not op.values then
      if op.ior then plain("ior", op.ior) end
      if op.fakeShadows then setPin(m, "fake_shadows", true) end
      local had = S.matGlass[op.tag]
      if had and had.transmission and not op.transmission then plain("transmission", { 0, 0, 0 }) end
      if had and had.ior and not op.ior then plain("ior", 1.5) end
      if had and had.fakeShadows and not op.fakeShadows then setPin(m, "fake_shadows", false) end
    end
    S.matGlass[op.tag] = not op.values and (op.transmission or op.ior) and
      { transmission = op.transmission ~= nil, ior = op.ior ~= nil, fakeShadows = op.fakeShadows } or nil
    if op.values then
      local missed = applyValues(m, op.values, {})
      if #missed > 0 then
        table.sort(missed)
        logError("material " .. op.tag .. ": no pin for " .. table.concat(missed, ", "))
      end
    end
  end
  -- connect to every mesh that has this material pin (not the shapes of
  -- mesh lights: they keep the light's emitter material)
  for _, it in ipairs(ownedWithPrefix(PFX .. "mesh ")) do
    if not INAME(it):find("@ml", 1, true) then
      local ix = pinIndex(it, op.tag)
      if ix then it:connectToIx(ix, m) end
    end
  end
  -- a shader tree stack over this material: on the new material again
  if S.stacks[op.tag] then
    local okS, errS = pcall(applyStack, S.stacks[op.tag])
    if not okS then logError("stack " .. op.tag .. ": " .. tostring(errS)) end
  end
  if REFRESH_VARIANTS then REFRESH_VARIANTS(op.tag) end
  SVC.proxyMaterial(op.tag, m)
end

-- Replicators: one scatter node per replicator and prototype mesh, the mesh
-- once and a transform per instance. The full list each time; stale scatters go.
function OPS.scatters(op)
  S.scatters = S.scatters or {}
  local keep = {}
  for _, sct in ipairs(op.items or {}) do
    keep[sct.id] = true
    -- copies of a mesh with an ORBX proxy (0.8.59) are copies of the proxy
    local mesh, proxy
    if sct.proxy then
      local okP, out, key = pcall(proxyGeometry, sct.proxy)
      if okP and out then mesh, proxy = out, "proxy " .. key else logError(tostring(out)) end
    end
    mesh = mesh or meshNode(sct)
    local node = ensure(octane.NT_GEO_SCATTER, PFX .. "scatter " .. sct.id)
    pcall(node.clearAnimator, node, octane.A_TRANSFORMS)
    node:setAttribute(octane.A_TRANSFORMS, sct.matrices or {}, false)
    -- an ID per instance (0, 1, 2 ...): Instance Color, Instance Range and the
    -- Cryptomatte instance pass vary per replicator instance
    local ids = {}
    for i = 1, #(sct.matrices or {}) do ids[i] = i - 1 end
    pcall(node.setAttribute, node, octane.A_USER_INSTANCE_IDS, ids, false)
    -- motion blur: the instances' transforms at the shutter samples around op.t
    if sct.blur and op.t and #(sct.matrices or {}) > 0 then
      local times = {}
      for i, o in ipairs(sct.blur.offsets) do times[i] = op.t + o end
      local ok, err = pcall(node.setArrayAnimator, node, octane.A_TRANSFORMS, times, sct.blur.values,
                            #times, 0, false)
      if not ok then logError("scatter blur " .. sct.id .. ": " .. tostring(err)) end
    end
    node:evaluate()
    -- an object layer for all copies (0.8.64): which lights light them
    node:connectTo("geometry", SVC.objectLayer("scatter " .. sct.id, mesh, sct.layer))
    S.scatters[sct.id] = proxy or sct.key
  end
  for id, _ in pairs(S.scatters) do
    if not keep[id] then
      local n = find(PFX .. "scatter " .. id); if n then n:destroy() end
      SVC.objectLayer("scatter " .. id, nil, nil)
      S.scatters[id] = nil
    end
  end
  rebuildGroup()
  -- the blur samples sit around op.t: Octane renders at that time
  if op.t and S.time ~= op.t then
    S.time = op.t
    octane.nodegraph.updateTime(root(), op.t)
  end
end

function OPS.environment(op)
  -- node "VisibleEnvironment": what only the camera sees (a dome light's
  -- even light is in the other one)
  local node = op.node or "Environment"
  local tag = op.node and "visenv" or "env"
  local env = find(PFX .. node)
  -- Octane keeps the sky it made of an OSL texture when only the code of the
  -- same node changes: another code gets a new node
  SVC.envOsl = SVC.envOsl or {}
  if op.osl ~= SVC.envOsl[tag] then dropOsl(tag, "color"); SVC.envOsl[tag] = op.osl end
  if op.kind == "texture" and op.file then
    if env and env:getProperties().type ~= octane.NT_ENV_TEXTURE then env:destroy(); env = nil end
    env = env or ensure(octane.NT_ENV_TEXTURE, PFX .. node)
    connect(env, "texture", SVC.skyImage(op.file))
    if op.power then setPin(env, "power", op.power) end
  elseif op.kind == "color" then
    -- one colour all round (Operandi's Constant); a gradient as an OSL
    -- texture (0.8.15), its mean colour when Octane can't compile it
    if env and env:getProperties().type ~= octane.NT_ENV_TEXTURE then env:destroy(); env = nil end
    env = env or ensure(octane.NT_ENV_TEXTURE, PFX .. node)
    local osl = op.osl and oslNode(tag, "color", op.osl)
    local okE, errs = false, nil
    if osl then okE, errs = pcall(osl.getAttribute, osl, "errors") end
    if osl and not (okE and errs and errs ~= "") then
      connect(env, "texture", osl)
    else
      dropOsl(tag, "color")
      -- 0.8.57: after a gradient or an image the pin was left empty or
      -- on the image, and the colour never arrived (a black sky): it gets
      -- a colour node of its own
      local ix = pinIndex(env, "texture")
      local ok, c = pcall(env.getConnectedNodeIx, env, ix)
      if ok and c and not c:getProperties().pinOwned then
        if not pcall(env.disconnectIx, env, ix) then pcall(env.connectToIx, env, ix, nil) end
      end
      ok, c = pcall(env.getInputNodeIx, env, ix)
      if not (ok and c) then
        pcall(octane.node.create, { type = octane.NT_TEX_RGB, name = "texture", pinOwnerNode = env, pinOwnerIx = ix })
      end
      pcall(setPin, env, "texture", op.color or { 1, 1, 1 })
    end
    if op.power then setPin(env, "power", op.power) end
  elseif op.kind == "daylight" then
    if env and env:getProperties().type ~= octane.NT_ENV_DAYLIGHT then env:destroy(); env = nil end
    env = env or ensure(octane.NT_ENV_DAYLIGHT, PFX .. node)
    if op.sundir then setSunDir(env, op.sundir) end
    if op.power then pcall(setPin, env, "power", op.power) end
    if op.turbidity then pcall(setPin, env, "turbidity", op.turbidity) end
    -- 0.8.15: the sun disc's size and the ground's colour
    if op.sunSize then pcall(setPin, env, "sun_size", op.sunSize) end
    pcall(setPin, env, "sunShadowsExclude", op.sunShadowsExclude or "")
    if op.groundColor then pcall(setPin, env, "groundColor", op.groundColor) end
  end
  if op.kind ~= "color" then dropOsl(tag, "color") end
  if op.kind ~= "texture" and not op.node then SVC.skyImage(nil) end
  if op.node then setPin(env, "visibleEnvironmentBackplate", true) end
  connect(renderTarget(), op.node and "cameraEnvironment" or "environment", env)
end

function OPS.render(op)
  if op.action == "pause" then octane.render.pause()
  elseif op.action == "resume" then octane.render.continue()
  elseif op.action == "restart" then octane.render.restart() end
end


-- Settings of the official Octane plugin (kernel, camera, imager, post
-- processing, environment): node type and pin values as the plugin keeps them
-- in Modo's oc_ channels, read on the Modo side by YT Bridge 2.
function OPS.pins(op)
  local name = PFX .. op.node
  local n = find(name)
  if n and n:getProperties().type ~= op.nt then n:destroy(); n = nil end
  if not n then n = octane.node.create{ type = op.nt, name = name, graphOwner = root() }; NEWNODE(n) end
  local bad = {}
  for pin, v in pairs(op.pins or {}) do
    local ok = pcall(setPin, n, pin, v)
    if not ok then bad[#bad + 1] = pin end
  end
  if op.rtPin then
    local rt = renderTarget()
    connect(rt, op.rtPin, n)
    -- offline the render target keeps its empty scene (kernel, film, geometry)
    if S.offline and OFFLINE_WIRE then OFFLINE_WIRE(rt) end
  end
  if #bad > 0 then logError(op.node .. ": pins not set: " .. table.concat(bad, ", ")) end
end

-- Pins of one of the bridge's settings nodes from the kit's settings pages
-- (settings.py): {node, pins = {name = value}, nt, rtPin}. With nt the node
-- is made (or made anew with another type) and wired to the render target's
-- rtPin (or, with owner and ownerPin, to that pin of another bridge node:
-- the imager's denoiser and upsampler); without it only an existing node
-- (Kernel, Environment) is set. A
-- pin name "a|b" sets the first of the names the node has: the kernels
-- name the same pin differently. Pins the node doesn't have are skipped.
function OPS.nodepins(op)
  local n
  if op.nt then
    local nt = octane[op.nt]
    if not nt then error("no node type " .. tostring(op.nt)) end
    renderTarget()
    n = ensure(nt, PFX .. op.node)
    if op.owner then
      -- a node another bridge node takes (the imager's denoiser, upsampler)
      local owner = find(PFX .. op.owner)
      if owner then connect(owner, op.ownerPin, n) end
    elseif op.rtPin then connect(renderTarget(), op.rtPin, n) end
  else
    n = find(PFX .. op.node)
    if not n then return end
  end
  local bad = {}
  for names, v in pairs(op.pins or {}) do
    for name in tostring(names):gmatch("[^|]+") do
      local ix = pinIndex(n, name)
      if ix then
        if not pcall(n.setPinValueIx, n, ix, v) then bad[#bad + 1] = name end
        break
      end
    end
  end
  if #bad > 0 then logError(op.node .. ": pins not set: " .. table.concat(bad, ", ")) end
end

-- Octane node trees from the plugin's Schematic on pins of one settings node
-- ("Camera", "Postproc"): {node, trees = {pin = {tree, sig}}}. A tree is
-- rebuilt only when its signature changed; pins no longer listed lose theirs.
function OPS.nodetrees(op)
  local target = find(PFX .. op.node)
  if not target then return end
  S.pinTreeSig = S.pinTreeSig or {}
  local base = PFX .. "pintree " .. op.node .. "."
  local keep = {}
  for pin, t in pairs(op.trees or {}) do
    local ix = pinFor(target, pin)
    if not ix then
      logError(op.node .. ": no pin " .. pin)
    else
      keep[pin] = true
      local prefix = base .. pin
      local key = op.node .. "." .. pin
      local top
      if S.pinTreeSig[key] == t.sig then
        for _, n in ipairs(ownedWithPrefix(prefix .. " 1 ")) do top = n end
      end
      if not top then
        destroyPrefix(prefix .. " ")
        local ok, node = pcall(buildTree, t.tree, prefix)
        if ok then top = node; S.pinTreeSig[key] = t.sig
        else logError(op.node .. " " .. pin .. ": " .. tostring(node)); S.pinTreeSig[key] = nil end
      end
      if top then
        local cur = target:getInputNodeIx(ix)
        if not cur or nodeId(cur) ~= nodeId(top) then target:connectToIx(ix, top) end
      end
    end
  end
  -- trees that are gone: their nodes, and the pin back to its own value
  for key, _ in pairs(S.pinTreeSig) do
    local node, pin = key:match("^(.-)%.(.+)$")
    if node == op.node and not keep[pin] then
      destroyPrefix(base .. pin .. " ")
      S.pinTreeSig[key] = nil
      local ix = pinFor(target, pin)
      if ix then pcall(target.disconnect, target, target:getPinInfoIx(ix).name) end
    end
  end
end

-- the camera op's pins (OPS.camera): not restored by OPS.pluginnode
local CAMERA_OP_PINS = { pos = true, target = true, up = true, fov = true, orthographic = true,
                         scale = true, lensShift = true, aperture = true, focalDepth = true,
                         autofocus = true }

-- A settings node of Octane's plug-in for the reference, from the scene
-- file's oc_ channels (plugin.py): {node, nt, values, rtPin}. The node is
-- made (or remade, for another type) when `nt` is given; the values go
-- onto the pins and attributes it has, the others are counted only (the
-- plug-in keeps several nodes' values on one item).
function OPS.pluginnode(op)
  local name = PFX .. op.node
  local nt = op.nt and octane[op.nt]
  if op.nt and not nt then logError(op.node .. ": no node type " .. op.nt .. " in this Octane"); return end
  local n = find(name)
  if n and nt and n:getProperties().type ~= nt then n:destroy(); n = nil end
  if not n then
    if not nt then return end
    n = octane.node.create{ type = nt, name = name, graphOwner = root() }
    NEWNODE(n)
  end
  -- 0.8.30: a pin the plug-in set before and no longer sets goes back to
  -- the value it had before the first set (soak run 10: a near clip depth
  -- stayed on the camera when the next scene used Modo's clipping); the
  -- camera op's own pins are left to it
  S.pluginSet = S.pluginSet or {}
  local id = nodeId(n)
  local rec = S.pluginSet[op.node]
  if not rec or rec.id ~= id then rec = { id = id, defaults = {}, set = {} }; S.pluginSet[op.node] = rec end
  local values = op.values or {}
  for k in pairs(values) do
    if rec.defaults[k] == nil and not (op.node == "Camera" and CAMERA_OP_PINS[k]) then
      local ix = pinFor(n, k)
      if ix then
        local okV, v = pcall(n.getPinValueIx, n, ix)
        if okV and v ~= nil then rec.defaults[k] = v end
      end
    end
  end
  for k in pairs(rec.set) do
    if values[k] == nil and rec.defaults[k] ~= nil then
      local ix = pinFor(n, k)
      if ix then setPinIx(n, ix, rec.defaults[k]) end
    end
  end
  rec.set = {}
  for k in pairs(values) do rec.set[k] = true end
  local missed = applyValues(n, values, {})
  S.pluginMissed = S.pluginMissed or {}
  S.pluginMissed[op.node] = missed
  if op.rtPin then
    local rt = renderTarget()
    connect(rt, op.rtPin, n)
    if S.offline and OFFLINE_WIRE then OFFLINE_WIRE(rt) end
  end
end

-- Custom LUT on the camera's imager (the plugin's oc_customLutFilename).
function OPS.lut(op)
  local im = find(PFX .. "Imager")
  if not im then return end
  if op.file and op.file ~= "" then
    local n = ensure(octane.NT_LUT_CUSTOM, PFX .. "lut")
    if (n:getAttribute(octane.A_FILENAME) or "") ~= op.file then
      n:setAttribute(octane.A_FILENAME, op.file); n:evaluate()
    end
    pcall(setPin, n, "strength", op.strength or 1)
    connect(im, "lut", n)
  else
    local n = find(PFX .. "lut")
    if n then
      pcall(im.disconnect, im, "lut")
      S.known[PFX .. "lut"] = nil
      n:destroy()
    end
  end
end

-- OSL camera: the shader file's code goes into the camera node (Octane
-- compiles it and makes a pin per parameter); the ORBX needs no .osl file.
function OPS.oslcamera(op)
  local cam = find(PFX .. "Camera")
  if not cam or cam:getProperties().type ~= octane.NT_CAM_OSL then S.oslCamera = nil; return end
  local file = op.file or ""
  -- the code itself is compared (a few KB; Octane X has no file date call)
  local code = file ~= "" and readFile(file) or nil
  local key = tostring(code) .. "|" .. tostring(nodeId(cam))
  if S.oslCamera == key then return end
  if not code then
    if file ~= "" then logError("OSL camera: file missing " .. file) end
    S.oslCamera = key
    return
  end
  local ok, err = pcall(cam.setAttribute, cam, "shaderCode", code, true)
  if not ok then logError("OSL camera: " .. tostring(err)) end
  local okE, errs = pcall(cam.getAttribute, cam, "errors")
  if okE and errs and errs ~= "" then
    -- a node that failed to compile once keeps its errors and does not
    -- compile new code (Octane X 2027.1 Beta 1): a fresh node, with the
    -- old one's position, target and up, on the render target
    local vals = {}
    for _, p in ipairs({ "pos", "target", "up", "stereoOutput", "stereoMode", "stereodist", "stereoSwitchEyes" }) do
      local ix = pinIndex(cam, p)
      if ix then local okV, v = pcall(cam.getPinValueIx, cam, ix); if okV then vals[p] = v end end
    end
    local name = PFX .. "Camera"
    S.known[name] = nil
    cam:destroy()
    cam = ensure(octane.NT_CAM_OSL, name)
    pcall(cam.setAttribute, cam, "shaderCode", code, true)
    for p, v in pairs(vals) do pcall(setPin, cam, p, v) end
    local rt = find(PFX .. "Render Target")
    if rt then connect(rt, "camera", cam) end
    okE, errs = pcall(cam.getAttribute, cam, "errors")
    key = tostring(code) .. "|" .. tostring(nodeId(cam))
    if okE and errs and errs ~= "" then logError("OSL camera " .. file .. ": " .. tostring(errs):sub(1, 300)) end
  end
  S.oslCamera = key
end

-- A settings node that is no longer wanted (e.g. no visible environment):
-- removing it leaves the render target pin empty.
function OPS.droppins(op)
  local name = PFX .. op.node
  local n = find(name)
  if n then S.known[name] = nil; n:destroy() end
  destroyPrefix(PFX .. "graph " .. op.node .. ".")
  if op.node == "VisibleEnvironment" and SVC.envOsl then
    dropOsl("visenv", "color")
    SVC.envOsl.visenv = nil
  end
end

-- OCIO view and look of the imager, as set in Modo on the camera. Octane
-- applies them in the viewport and, since the frames for Modo are saved with
-- the imager's settings, in the Render View too. The OCIO config itself is
-- Octane's preference; when it is not the one Modo uses, the status says so.
function OPS.ocio(op)
  local im = find(PFX .. "Imager")
  if not im then return end
  local view = op.view or ""
  -- 0.8.33: a config the kit names (its OCIO Config field) becomes Octane's
  -- own: the preference, so Standalone's settings needn't be opened.
  if op.use_config and op.config and op.config ~= "" then
    if readFile(op.config) then
      local prefs = octane.project.getPreferences()
      local _, cur = pcall(prefs.getAttribute, prefs, "ocioConfigOverrideFilename")
      local _, on = pcall(prefs.getAttribute, prefs, "ocioUseConfigOverride")
      if cur ~= op.config or not on then
        pcall(prefs.setAttribute, prefs, "ocioConfigOverrideFilename", op.config, false)
        pcall(prefs.setAttribute, prefs, "ocioUseConfigOverride", true, false)
        pcall(prefs.evaluate, prefs)
        journal("OCIO: Octane's config is now " .. op.config)
      end
    else
      logError("OCIO: the config " .. op.config .. " can't be read; Octane's stays")
    end
  end
  -- An OCIO view without a config loaded in Octane makes Octane stop at an
  -- error dialog and render nothing: leave the imager's own colour then.
  if view ~= "" and not view:lower():match("^none") then
    local prefs = octane.project.getPreferences()
    local okU, use = pcall(prefs.getAttribute, prefs, "ocioUseConfigOverride")
    local okF, file = pcall(prefs.getAttribute, prefs, "ocioConfigOverrideFilename")
    if okU and okF and not (use and file and file ~= "") then
      logError("OCIO: no OCIO config in Octane's preferences (Color management); view " .. view .. " not set")
      return
    end
  end
  local display, vname = view:match("^%s*(.-)%s*:%s*(.-)%s*$")
  if not display then display, vname = "", view end
  -- A view (or display) the config doesn't have stops Octane at an error
  -- dialog too, and every render after it saves no picture (soak run 4,
  -- 6.12.): look for them in the config file before setting anything.
  if vname ~= "" and not vname:lower():match("^none") then
    local prefs = octane.project.getPreferences()
    local _, file = pcall(prefs.getAttribute, prefs, "ocioConfigOverrideFilename")
    local text = (type(file) == "string" and file ~= "") and readFile(file) or nil
    if not text then
      logError("OCIO: the OCIO config " .. tostring(file) .. " can't be read; view " .. view .. " not set")
      return
    end
    local function has(name)
      local plain = name:gsub("(%W)", "%%%1")
      return text:find("name:%s*[\"']?" .. plain .. "[\"']?%s*[,}\n]") ~= nil
    end
    local function hasDisplay(name)
      local plain = name:gsub("(%W)", "%%%1")
      return text:find("\n%s*[\"']?" .. plain .. "[\"']?%s*:") ~= nil
    end
    if not has(vname) or (display ~= "" and not hasDisplay(display)) then
      logError("OCIO: the config " .. file .. " has no view " .. view .. "; not set")
      return
    end
  end
  local vn = im:getInputNode("ocioView")
  if vn then
    pcall(vn.setAttribute, vn, "ocioDisplayName", display, false)
    pcall(vn.setAttribute, vn, "ocioViewName", vname, false)
    pcall(vn.evaluate, vn)
  end
  local look = op.look or ""
  local l = look:lower()
  local useView = (l == "use view look" or l == "view look" or l == "(view look)" or l == "default")
  if l == "none" or l == "(none)" then look = "" end
  local ln = im:getInputNode("ocioLook")
  if ln then
    pcall(ln.setAttribute, ln, "ocioUseViewLook", useView, false)
    pcall(ln.setAttribute, ln, "ocioLookName", useView and "" or look, false)
    pcall(ln.evaluate, ln)
  end
  setPin(im, "ocioForceToneMapping", op.force and true or false)
  S.ocio = { display = display, view = vname, look = look }
  local pr = octane.project.getPreferences()
  local okU, use = pcall(pr.getAttribute, pr, "ocioUseConfigOverride")
  local okF, file = pcall(pr.getAttribute, pr, "ocioConfigOverrideFilename")
  if not op.use_config and op.config and op.config ~= "" and not (okU and use and okF and file == op.config) and vname ~= "" then
    logError("OCIO: Octane uses another config than Modo (Preferences > Color management): " .. op.config)
  end
end

-- A small node graph (OCS2 XML) connected to a pin of one of our nodes,
-- e.g. an environment texture. Imported through a separate root graph.
function OPS.graphpin(op)
  local target = find(PFX .. op.node)
  if not target then error("no node " .. op.node) end
  local prefix = PFX .. "graph " .. op.node .. "." .. op.pin .. " "
  destroyPrefix(prefix)
  local ix = pinIndex(target, op.pin)
  if not ix then error("no pin " .. op.pin) end
  local wanted = target:getPinInfoIx(ix).type
  local tmp = octane.nodegraph.createRootGraph("Operandi LiveBridge import")
  octane.nodegraph.importFromString(tmp, cleanOcs(op.xml), op.baseDir or DIR)
  local src
  for _, it in ipairs(tmp:getOwnedItems()) do
    local pr = it:getProperties()
    if pr.isNode and pr.outputType == wanted then src = it end
  end
  if not src then tmp:destroy(); error("nothing to connect to " .. op.pin) end
  local before = rootNames()
  local copy = root():copyItemTree(src)
  tmp:destroy()
  local i = 0
  for _, it in ipairs(root():getOwnedItems()) do
    local pr = it:getProperties()
    if not before[pr.id] then
      i = i + 1
      it:updateProperties{ name = prefix .. i .. " " .. pr.name }
      NEWNODE(it)
      if pr.isNode and pr.type == octane.NT_TEX_IMAGE then
        local okF, f = pcall(it.getAttribute, it, "filename")
        if okF then srgbImage(it, f) end
      end
    end
  end
  target:connectToIx(ix, copy)
end

local CLAY = { normal = 0, grey = 1, clay = 1, color = 2, coloredclay = 2 }
function OPS.clay(op)
  local mode = CLAY[string.lower(tostring(op.mode or "normal"))] or tonumber(op.mode) or 0
  -- plug-in scenes send their clay mode with every settings change: only a
  -- real change goes to Octane (it restarts the render)
  local okG, cur = pcall(function() return octane.render.getClayMode() end)
  if (okG and cur == mode) or (not okG and S.clay == mode) then return end
  octane.render.setClayMode(mode)
  S.clay = mode
end

-- White balance of the camera's imager (op.rgb, largest part 1), picked in
-- the render view: the colour that becomes white.
function OPS.whitebalance(op)
  local im = find(PFX .. "Imager")
  if not im then error("no imager yet") end
  local c = op.rgb or { 1, 1, 1 }
  setPin(im, "white_balance", { c[1], c[2], c[3] })
end

-- Render region. Octane keeps it relative to the resolution
-- (lockRelativeRegion), so it stays in place when the preview size changes
-- (half size while scrubbing). op.rel = {u0, v0, u1, v1} in 0..1; without it
-- (or with size 0) the region is cleared. A size of 0 does not mean "no
-- region" in Octane: it is clamped to 1 x 1 pixel and the image goes black;
-- the full frame is regionSize 65536 x 65536 (the node's default).
local function clearRegion(film)
  setPin(film, "regionOffsetRelative", { 0, 0 })
  setPin(film, "regionSizeRelative", { 1, 1 })
  setPin(film, "regionOffset", { 0, 0 })
  setPin(film, "regionSize", { 65536, 65536 })
end

function OPS.region(op)
  local film = find(PFX .. "Film")
  if not film then return end
  local r = op.rel
  if r and r[3] > r[1] and r[4] > r[2] then
    local rix = pinIndex(film, "resolution")
    local res = (rix and film:getPinValueIx(rix)) or { 1, 1 }
    local w, h = res[1], res[2]
    setPin(film, "regionOffsetRelative", { r[1], r[2] })
    setPin(film, "regionSizeRelative", { r[3] - r[1], r[4] - r[2] })
    setPin(film, "regionOffset", { math.floor(r[1] * w), math.floor(r[2] * h) })
    setPin(film, "regionSize", { math.max(1, math.floor((r[3] - r[1]) * w)), math.max(1, math.floor((r[4] - r[2]) * h)) })
  elseif op.size and op.size[1] > 0 and op.size[2] > 0 then
    setPin(film, "regionOffset", { op.offset[1], op.offset[2] })
    setPin(film, "regionSize", { op.size[1], op.size[2] })
  else
    clearRegion(film)
  end
end

local LIGHT_TYPES = { QUAD = 0, DISK = 1, DIRECTIONAL = 2, SPHERE = 3, TUBE = 4, SPOT = 3 }
-- light kinds with a node of their own (the others are analytic lights)
local LIGHT_NODE = { QUADLIGHT = octane.NT_LIGHT_QUAD, SPHERELIGHT = octane.NT_LIGHT_SPHERE,
                     DIRLIGHT = octane.NT_LIGHT_DIRECTIONAL, VOLSPOT = octane.NT_LIGHT_VOLUME_SPOT,
                     TOONDIR = octane.NT_TOON_DIRECTIONAL_LIGHT }
-- the parts a light may have besides "light <id>"; what a kind does not use is removed
local LIGHT_PARTS = { "lightem", "lightlayer", "lightnode", "lightmat", "lightdist", "lightproj", "lightgeo", "shadowrules", "shadowrule" }

local function dropNode(name)
  local n = find(name)
  if n then S.known[name] = nil; n:destroy() end
end

-- A quad or disk in the XY plane facing -Z (Modo's portal), as an Octane mesh.
local function portalMesh(name, l)
  local m = ensure(octane.NT_GEO_MESH, name)
  local w, h = (l.size and l.size[1] or 1) / 2, (l.size and l.size[2] or 1) / 2
  local key = string.format("%s %.6f %.6f %s", tostring(l.disk), w, h, tostring(nodeId(m)))
  if S.portalKey and S.portalKey[name] == key then return m end
  S.portalKey = S.portalKey or {}
  local verts, idx = {}, {}
  if l.disk then
    local n = 32
    verts[1] = { 0, 0, 0 }
    for i = 0, n - 1 do
      local a = 2 * math.pi * i / n
      verts[#verts + 1] = { w * math.cos(a), h * math.sin(a), 0 }
    end
    local polys = {}
    for i = 1, n do
      -- clockwise seen from +Z: the normal points along -Z
      idx[#idx + 1] = 0; idx[#idx + 1] = (i % n) + 1; idx[#idx + 1] = i
      polys[#polys + 1] = 3
    end
    m:setAttribute(octane.A_VERTICES_PER_POLY, polys, false)
  else
    verts = { { -w, -h, 0 }, { w, -h, 0 }, { w, h, 0 }, { -w, h, 0 } }
    idx = { 0, 3, 2, 1 }
    m:setAttribute(octane.A_VERTICES_PER_POLY, { 4 }, false)
  end
  m:setAttribute(octane.A_VERTICES, verts, false)
  m:setAttribute(octane.A_POLY_VERTEX_INDICES, idx, false)
  local mats = {}
  for i = 1, (l.disk and 32 or 1) do mats[i] = 0 end
  m:setAttribute(octane.A_POLY_MATERIAL_INDICES, mats, false)
  m:setAttribute(octane.A_MATERIAL_NAMES, { "portal" }, false)
  m:evaluate()
  S.portalKey[name] = key
  return m
end

-- A node tree from the plugin's Schematic linked into a light (medium,
-- emitter material, distribution), rebuilt only when it changed.
local function lightTree(id, pin, l)
  local tree = l.trees and l.trees[pin]
  local prefix = PFX .. "lighttree " .. id .. " " .. pin
  S.lightTreeSig = S.lightTreeSig or {}
  local key = id .. " " .. pin
  if not tree then
    if S.lightTreeSig[key] then destroyPrefix(prefix .. " "); S.lightTreeSig[key] = nil end
    return nil
  end
  local sig = l.treesSig and l.treesSig[pin]
  if sig and S.lightTreeSig[key] == sig then
    local have = ownedWithPrefix(prefix .. " ")
    for _, n in ipairs(have) do
      if INAME(n):match("^" .. prefix:gsub("%p", "%%%0") .. " 1 ") then return n end
    end
  end
  destroyPrefix(prefix .. " ")
  local ok, node = pcall(buildTree, tree, prefix)
  if not ok then logError("light " .. pin .. " " .. id .. ": " .. tostring(node)); S.lightTreeSig[key] = nil; return nil end
  S.lightTreeSig[key] = sig
  return node
end

-- The light's colour, or a texture tree on it, onto a pin ("efficiency or texture").
local function lightColour(id, node, l)
  S.lightTexSig = S.lightTexSig or {}
  local texSame = l.colorTex and l.colorTexSig and S.lightTexSig[id] == l.colorTexSig
                  and #ownedWithPrefix(PFX .. "lighttex " .. id .. " ") > 0
  if texSame then
    local cur = node:getInputNode("efficiency or texture")
    if cur and cur:getProperties().pinOwned then
      -- the kind changed: connect the kept tree to the new node
      for _, n in ipairs(ownedWithPrefix(PFX .. "lighttex " .. id .. " 1 ")) do connect(node, "efficiency or texture", n) end
    end
  elseif l.colorTex then
    destroyPrefix(PFX .. "lighttex " .. id .. " ")
    S.lightTexSig[id] = l.colorTexSig
    -- a texture on the light's colour (the official plugin leaves it out)
    local ok, tex = pcall(buildTree, l.colorTex, PFX .. "lighttex " .. id)
    if ok then connect(node, "efficiency or texture", tex)
    else logError("light texture " .. id .. ": " .. tostring(tex))
      S.lightTexSig[id] = nil
      pcall(setPin, node, "efficiency or texture", l.color or { 1, 1, 1 }) end
  else
    destroyPrefix(PFX .. "lighttex " .. id .. " ")
    S.lightTexSig[id] = nil
    pcall(setPin, node, "efficiency or texture", l.color or { 1, 1, 1 })
  end
end

-- Pins set from a light's settings. What a pin held before its first value is
-- kept, and comes back once the value is no longer sent (the setting undone,
-- or taken off with Operandi's Values).
function SVC.lightPins(id, part, node, values)
  S.lightPins = S.lightPins or {}
  S.lightPins[id] = S.lightPins[id] or {}
  local all, nid = S.lightPins[id], nodeId(node)
  if not all[part] or all[part].node ~= nid then all[part] = { node = nid, was = {} } end
  local was = all[part].was
  for pin, v in pairs(values) do
    if was[pin] == nil then
      local ok, old = pcall(node.getPinValue, node, pin)
      if ok then was[pin] = old end
    end
    pcall(setPin, node, pin, v)
  end
  for pin, old in pairs(was) do
    if values[pin] == nil then pcall(setPin, node, pin, old); was[pin] = nil end
  end
end

-- A Modo Mesh Light: no light node; its meshes (objects op, key "...@ml<id>")
-- emit through a diffuse material with the light's texture emission, as the
-- official plugin turns a mesh light into emitter geometry.
local function buildMeshLight(l)
  local id = l.id
  local used = { lightem = true, lightmat = true }
  local em = ensure(octane.NT_EMIS_TEXTURE, PFX .. "lightem " .. id)
  SVC.lightPins(id, "emission", em, l.emission or {})
  lightColour(id, em, l)
  local dist = lightTree(id, "distribution", l)
  if dist then connect(em, "distribution", dist) end
  local mat = lightTree(id, "emitterMaterial", l)
  if not mat then
    mat = EMITTER_MATERIAL(id)
    setPin(mat, "diffuse", { 0, 0, 0 })
    connect(mat, "emission", em)
  else
    used.lightmat = nil
  end
  local suffix = "@ml" .. id
  for _, key in pairs(S.objects or {}) do
    if type(key) == "string" and key:sub(-#suffix) == suffix then
      local m = find(PFX .. "mesh " .. key)
      if m then WIRE_EMITTER(m, mat) end
    end
  end
  if find(PFX .. "light " .. id) then      -- a light node from another kind
    dropNode(PFX .. "light " .. id)
    S.groupSig = nil
  end
  for _, what in ipairs(LIGHT_PARTS) do
    if not used[what] then dropNode(PFX .. what .. " " .. id) end
  end
  for _, pin in ipairs({ "medium", "barnDoorsMaterial" }) do lightTree(id, pin, {}) end
  dropVis("light", id)
end

local function buildLight(l)
  local id, kind = l.id, l.kind
  if kind == "MESHLIGHT" then return buildMeshLight(l) end
  local used = {}
  local before = find(PFX .. "light " .. id)
  local beforeId = before and nodeId(before)
  local function part(nt, what)
    used[what] = true
    return ensure(nt, PFX .. what .. " " .. id)
  end
  local light, core
  if kind == "TOONPOINT" or kind == "PORTAL" then
    -- no transform of their own: a placement carries it
    light = ensure(octane.NT_GEO_PLACEMENT, PFX .. "light " .. id)
    setPin(light, "transform", l.matrix)
    if kind == "TOONPOINT" then
      core = part(octane.NT_TOON_POINT_LIGHT, "lightnode")
    else
      used.lightgeo = true
      core = portalMesh(PFX .. "lightgeo " .. id, l)
      local pm = part(octane.NT_MAT_PORTAL, "lightmat")
      if not connect(core, "portal", pm) then core:connectToIx(1, pm) end
    end
    connect(light, "geometry", core)
  else
    light = ensure(LIGHT_NODE[kind] or octane.NT_LIGHT_ANALYTIC, PFX .. "light " .. id)
    core = light
    if kind == "TOONDIR" then setPin(light, "sundir", l.sundir) else setPin(light, "transform", l.matrix) end
  end
  if not LIGHT_NODE[kind] and kind ~= "TOONPOINT" and kind ~= "PORTAL" then
    setPin(light, "analyticLightType", LIGHT_TYPES[kind] or 0)
    if kind == "QUAD" then setPin(light, "quadAnalyticLightSize", l.size) end
    if kind == "DISK" then setPin(light, "diskAnalyticLightSize", l.size) end
    if kind == "SPHERE" or kind == "SPOT" then setPin(light, "sphereAnalyticLightRadius", l.radius) end
    if kind == "TUBE" then
      setPin(light, "tubeAnalyticLightCapRadius", l.radius)
      setPin(light, "tubeAnalyticLightLength", l.length)
    end
    if l.spread then setPin(light, "analyticLightSpreadAngle", l.spread) end
    if l.hardness then setPin(light, "analyticLightSpreadCutoffHardness", l.hardness) end
  end
  if kind == "QUADLIGHT" then setPin(light, "size", l.size) end
  if kind == "SPHERELIGHT" then setPin(light, "radius", l.radius) end
  for pin, v in pairs(l.spot or {}) do pcall(setPin, light, pin, v) end
  SVC.lightPins(id, "light", light, l.pins or {})

  if kind == "TOONPOINT" or kind == "TOONDIR" then
    -- toon lights carry power, pass and shadows themselves
    local em = l.emission or {}
    for _, pin in ipairs({ "power", "lightPassId", "castShadows" }) do
      if em[pin] ~= nil then pcall(setPin, core, pin, em[pin]) end
    end
    lightColour(id, core, l)
  elseif kind ~= "PORTAL" then
    -- Texture emission with a colour, as the official plugin writes it
    local em = part(octane.NT_EMIS_TEXTURE, "lightem")
    local pins = {}
    for pin, v in pairs(l.emission or {}) do
      if not (pin == "distribution" and (l.ies or kind == "VOLSPOT" or kind == "SPOT" or (l.trees and l.trees.distribution))) then
        pins[pin] = v
      end
    end
    SVC.lightPins(id, "emission", em, pins)
    lightColour(id, em, l)
    local dist = lightTree(id, "distribution", l)
    if dist then
      connect(em, "distribution", dist)
    elseif kind == "VOLSPOT" then
      -- the cone of the spotlight's own emitter: Octane derives it from width
      -- and throw distance only on its built-in emitter material
      local d = part(octane.NT_TEX_SPOTLIGHT, "lightdist")
      setPin(d, "orientation", 1)
      setPin(d, "target", { 0, -1, 0 })
      setPin(d, "coneAngle", l.cone or 53.13)
      setPin(d, "hardness", (l.spot and l.spot.hardness) or 0.7)
      connect(em, "distribution", d)
    elseif kind == "SPOT" then
      -- 0.8.56: a sphere light with a cone: a point light's brightness in
      -- the middle, nothing beside it. Orientation 3 is object space: the
      -- cone turns with the light, down its -Y
      local d = part(octane.NT_TEX_SPOTLIGHT, "lightdist")
      setPin(d, "orientation", 3)
      setPin(d, "target", { 0, -1, 0 })
      setPin(d, "coneAngle", l.cone or 45)
      setPin(d, "hardness", (l.spot and l.spot.hardness) or 1)
      connect(em, "distribution", d)
    elseif l.ies then
      local d = part(octane.NT_TEX_FLOATIMAGE, "lightdist")
      if d:getAttribute(octane.A_FILENAME) ~= l.ies then d:setAttribute(octane.A_FILENAME, l.ies) end
      -- 0.8.56: a spherical projection in object space reads the file
      -- around the light, and the light's own transform turns it: vertical
      -- 0 down its -Y, horizontal 0 along Z, 90 along -X. The image's own
      -- transform is a UV transform and stays unused (measured 30.12.2026
      -- in five positions with a lopsided file; it bent tilted lights).
      setPin(d, "transform", { { 1, 0, 0, 0 }, { 0, 1, 0, 0 }, { 0, 0, 1, 0 } })
      local p = part(octane.NT_PROJ_SPHERICAL, "lightproj")
      setPin(p, "positionType", 3)
      connect(d, "projection", p)
      connect(em, "distribution", d)
    end
    if LIGHT_NODE[kind] and kind ~= "DIRLIGHT" then
      -- quad, sphere and spot lights take a material with the emission
      local pin = (kind == "VOLSPOT") and "emitterMaterial" or "material1"
      local own = lightTree(id, "emitterMaterial", l)
      if own then
        connect(light, pin, own)
      else
        local mat = part(octane.NT_MAT_DIFFUSE, "lightmat")
        setPin(mat, "diffuse", { 0, 0, 0 })
        connect(mat, "emission", em)
        connect(light, pin, mat)
      end
    else
      connect(light, "emission", em)
    end
    if kind == "VOLSPOT" then
      local med = lightTree(id, "medium", l)
      if med then connect(light, "medium", med) end
      local bd = lightTree(id, "barnDoorsMaterial", l)
      if bd then connect(light, "barnDoorsMaterial", bd) end
    end
  end
  if (l.layer or l.shadowSet) and kind ~= "PORTAL" then
    local layer = part(octane.NT_OBJECTLAYER, "lightlayer")
    SVC.lightPins(id, "layer", layer, l.layer or {})
    SVC.shadowRule(id, layer, l.shadowSet)
    used.shadowrules, used.shadowrule = true, true
    connect(core, "objectLayer", layer)
  end
  for _, what in ipairs(LIGHT_PARTS) do
    if not used[what] then dropNode(PFX .. what .. " " .. id) end
  end
  if kind ~= "VOLSPOT" then
    for _, pin in ipairs({ "medium", "barnDoorsMaterial" }) do lightTree(id, pin, {}) end
  end
  if nodeId(light) ~= beforeId then S.groupSig = nil end   -- the group must point at the new node
  if l.visible ~= nil then visSwitch("light", id, light, l.visible) else dropVis("light", id) end
end

-- Full list of lights; lights no longer listed are removed.
function OPS.lights(op)
  S.lights = S.lights or {}
  local keep = {}
  for _, l in ipairs(op.items) do
    keep[l.id] = true
    local ok, err = pcall(buildLight, l)
    if not ok then logError("light " .. tostring(l.id) .. " (" .. tostring(l.kind) .. "): " .. tostring(err)) end
    S.lights[l.id] = true
  end
  for id, _ in pairs(S.lights) do
    if not keep[id] then
      dropNode(PFX .. "light " .. id)
      for _, what in ipairs(LIGHT_PARTS) do dropNode(PFX .. what .. " " .. id) end
      destroyPrefix(PFX .. "lighttex " .. id .. " ")
      destroyPrefix(PFX .. "lighttree " .. id .. " ")
      if S.lightTexSig then S.lightTexSig[id] = nil end
      if S.lightTreeSig then
        for k, _ in pairs(S.lightTreeSig) do if k:sub(1, #id + 1) == id .. " " then S.lightTreeSig[k] = nil end end
      end
      if S.portalKey then S.portalKey[PFX .. "lightgeo " .. id] = nil end
      dropVis("light", id)
      if S.lightPins then S.lightPins[id] = nil end
      S.lights[id] = nil
    end
  end
  rebuildGroup()
end

-- -------------------------------------------------------------- export

local IMAGE_TYPES = { octane.NT_TEX_IMAGE, octane.NT_TEX_FLOATIMAGE, octane.NT_TEX_ALPHAIMAGE }

-- True if two files have the same bytes. Sizes are compared first, so only
-- files of equal size are read; the string comparison runs in C.
local contentCache = {}
local function readCached(path)
  local c = contentCache[path]
  if c == nil then c = readFile(path) or false; contentCache[path] = c end
  return c
end

-- Collapses image and mesh files with the same content onto one path.
local function dedupeFiles(graph, report)
  local bySize = {}            -- size -> list of canonical paths
  contentCache = {}
  local function canonical(path)
    -- a path inside an imported package (an ORBX proxy: "assets/...") is
    -- resolved by Octane itself and packed as it is
    if path:sub(1, 1) ~= "/" and not path:match("^%a:[/\\]") then return path, "package" end
    local okS, size = pcall(octane.file.getFileSize, path)
    if not okS then return path, "package" end
    if not size or size <= 0 then return path, "missing" end
    local list = bySize[size]
    if not list then bySize[size] = { path }; return path, "unique" end
    for _, other in ipairs(list) do
      if other == path then return path, "shared" end
    end
    local mine = readCached(path)
    for _, other in ipairs(list) do
      if mine and mine == readCached(other) then return other, "merged" end
    end
    list[#list + 1] = path
    return path, "unique"
  end
  local function visit(nodes, kind)
    for _, n in ipairs(nodes) do
      local path = n:getAttribute(octane.A_FILENAME)
      if path and path ~= "" then
        local canon, how = canonical(path)
        if how == "merged" then n:setAttribute(octane.A_FILENAME, canon) end
        if report[how] then report[how][kind] = report[how][kind] + 1 end
      end
    end
  end
  for _, t in ipairs(IMAGE_TYPES) do visit(graph:findNodes(t, true), "textures") end
  visit(graph:findNodes(octane.NT_GEO_MESH, true), "meshes")
  contentCache = {}
end

-- ---------------------------------------------------------------- animation (export only)
-- Modo samples the timeline (qklb/animation.py) and writes one JSON file:
--   { fps, times = {t...},                 -- seconds, frame / fps
--     objects = { [id] = {matrix...} },    -- only items that move
--     camera  = { pos = {...}, fov = {...}, ... },   -- only values that change
--     lights  = { [id] = { matrix = {...}, power = {...} } },
--     meshes  = { [id] = { files = {...}, subd = n }       -- deforming meshes: OBJ per frame
--               or { abc = file, node = name, file = obj, subd = n } } }  -- or Alembic
-- The animators go onto the copy of the scene that is exported, never onto
-- the live scene: the live view keeps showing Modo's current frame.

local function inputNode(node, pinName)
  local ix = pinIndex(node, pinName)
  if not ix then return nil end
  return node:getInputNodeIx(ix)
end

local ANIM_TARGETS = nil   -- while animating the live scene: every animated attribute, to clear later

local function animate(valueNode, attr, times, values)
  if not valueNode then return false end
  local ok = pcall(valueNode.setAnimator, valueNode, attr, times, values, 0, false)
  if not ok and type(values[1]) == "number" then
    local wide = {}
    for i, v in ipairs(values) do wide[i] = { v, 0, 0, 0 } end
    ok = pcall(valueNode.setAnimator, valueNode, attr, times, wide, 0, false)
  end
  if ok and ANIM_TARGETS then ANIM_TARGETS[#ANIM_TARGETS + 1] = { valueNode, attr } end
  return ok
end

local function firstNamed(graph, name)
  -- recurse: in the live scene nodes may sit in parent groups (readable graph)
  local list = graph:findItemsByName(name, true)
  if (not list or not list[1]) and S.display[name] then list = graph:findItemsByName(S.display[name], true) end
  return list and list[1] or nil
end

SVC.animate, SVC.firstNamed = animate, firstNamed

-- Little-endian float32 values of a file, as one flat table.
local function readFloats(path)
  local data = readFile(path)
  if not data then return nil end
  local out, n, pos = {}, 0, 1
  local unpack = string.unpack
  local last = #data - 3
  while pos <= last do
    n = n + 1
    out[n], pos = unpack("<f", data, pos)
  end
  return out
end

-- One frame of a particle replicator: a scatter with the frame's instances,
-- moving along their velocities over the shutter (offsets around frame.t).
local function frameScatter(graph, name, mesh, frame, offsets)
  local f = readFloats(DIR .. "/" .. frame.bin) or {}
  local count = math.floor(#f / 15)
  local node = octane.node.create{ type = octane.NT_GEO_SCATTER, name = name, graphOwner = graph }
  node:connectTo("geometry", mesh)
  if count == 0 then node:evaluate(); return node, 0 end
  local t = frame.t
  local now, values = {}, {}
  local moving = #offsets > 1
  for e = 0, count - 1 do
    local b = e * 15
    local r1 = { f[b + 1], f[b + 2], f[b + 3], f[b + 4] }
    local r2 = { f[b + 5], f[b + 6], f[b + 7], f[b + 8] }
    local r3 = { f[b + 9], f[b + 10], f[b + 11], f[b + 12] }
    now[e + 1] = { r1, r2, r3 }
    if moving then
      local vx, vy, vz = f[b + 13], f[b + 14], f[b + 15]
      for _, o in ipairs(offsets) do
        values[#values + 1] = { { r1[1], r1[2], r1[3], r1[4] + vx * o },
                                { r2[1], r2[2], r2[3], r2[4] + vy * o },
                                { r3[1], r3[2], r3[3], r3[4] + vz * o } }
      end
    end
  end
  node:setAttribute(octane.A_TRANSFORMS, now, false)
  if moving then
    local times = {}
    for i, o in ipairs(offsets) do times[i] = t + o end
    local ok, err = pcall(node.setArrayAnimator, node, octane.A_TRANSFORMS, times, values, #times, 0, false)
    if not ok then error("particle frame " .. name .. ": " .. tostring(err)) end
  end
  node:evaluate()
  return node, count
end

-- The switch shows frame i's scatter while the time is in frame i's window
-- (around the frame, covering the shutter): only that frame's instances are
-- in the scene when Octane renders it.
local function frameSwitch(graph, name, nodes, times, offsets, fps)
  local sw = octane.node.create{ type = octane.NT_SWITCH_GEOMETRY, name = name, graphOwner = graph }
  sw:setAttribute(octane.A_OPTION_COUNT or "optionCount", #nodes)
  sw:evaluate()
  for i, n in ipairs(nodes) do sw:connectToIx(i + 1, n) end
  local lo, hi = 0, 0
  for _, o in ipairs(offsets) do lo = math.min(lo, o); hi = math.max(hi, o) end
  local gap = 1 / fps - (hi - lo)
  local pad = gap > 0 and gap * 0.45 or 0
  local at, val = {}, {}
  for i, t in ipairs(times) do
    at[#at + 1] = t + lo - pad; val[#val + 1] = i
    at[#at + 1] = t + hi + pad; val[#val + 1] = i
  end
  local index = sw:getInputNodeIx(1)
  local ok, err = pcall(index.setAnimator, index, octane.A_VALUE, at, val, 0, false)
  if not ok then error("particle switch: " .. tostring(err)) end
  return sw
end

local function addToGeometry(graph, node)
  local geo = firstNamed(graph, PFX .. "Geometry")
  if not geo then return end
  local n = geo:getAttribute(octane.A_PIN_COUNT)
  geo:setAttribute(octane.A_PIN_COUNT, n + 1)
  geo:evaluate()
  geo:connectToIx(n + 1, node)
end

-- The number of a file per frame, for compactMeshes, in the name of the mesh
-- node that shows it: Lua can't read a node's animator back. The same files at
-- the same times (a mesh that bends alike in two shots) have the same number.
SVC.sequences, SVC.sequenceNumbers = {}, {}
function SVC.sequence(times, files)
  local key = table.concat(times, " ") .. "|" .. table.concat(files, "|")
  if not SVC.sequenceNumbers[key] then
    SVC.sequences[#SVC.sequences + 1] = { times = times, files = files }
    SVC.sequenceNumbers[key] = #SVC.sequences
  end
  return SVC.sequenceNumbers[key]
end

-- 0.8.61: keys on a light's other settings: pins.light, pins.em (its
-- emission) and pins.layer (its object layer), each pin -> values. Only a
-- pin's own value node takes keys; one linked to it belongs to someone else.
function SVC.animateLight(graph, id, light, em, pins, times)
  local core = firstNamed(graph, PFX .. "lightnode " .. id) or light
  local nodes = { light = core, em = em, layer = firstNamed(graph, PFX .. "lightlayer " .. id) }
  local ok = true
  for what, series in pairs(pins) do
    for pin, values in pairs(series) do
      local node = nodes[what]
      local value = node and pinIndex(node, pin) and inputNode(node, pin)
      if not (value and value:getProperties().pinOwned and animate(value, octane.A_VALUE, times, values)) then
        ok = false
      end
    end
  end
  return ok
end

local function applyAnimation(tmp, anim, report, live)
  local times = anim.times or {}
  if #times < 2 then return end
  local r = { frames = #times, fps = anim.fps, objects = 0, camera = 0, lights = 0, meshes = 0, failed = {} }
  local function fail(what) r.failed[#r.failed + 1] = what end
  -- transforms may be sampled finer than once per frame (the plugin's
  -- "Animation Samples Per Frame", for motion blur of fast rotations)
  local xtimes = (anim.xtimes and #anim.xtimes >= #times) and anim.xtimes or times
  r.samplesPerFrame = (#times > 1) and math.floor((#xtimes - 1) / (#times - 1) + 0.5) or 1

  for id, mats in pairs(anim.objects or {}) do
    local pl = firstNamed(tmp, PFX .. "obj " .. id)
    if pl and animate(inputNode(pl, "transform"), octane.A_TRANSFORM, xtimes, mats) then
      r.objects = r.objects + 1
    else fail("object " .. id) end
  end

  local cam = firstNamed(tmp, PFX .. "Camera")
  for key, values in pairs(anim.camera or {}) do
    if cam and animate(inputNode(cam, key), octane.A_VALUE, xtimes, values) then
      r.camera = r.camera + 1
    else fail("camera " .. key) end
  end

  for id, l in pairs(anim.lights or {}) do
    local light = firstNamed(tmp, PFX .. "light " .. id)
    -- toon lights carry their power themselves; a toon directional light has a sun direction, no transform
    local em = firstNamed(tmp, PFX .. "lightem " .. id) or firstNamed(tmp, PFX .. "lightnode " .. id)
    if not em and light and pinIndex(light, "power") then em = light end
    -- a mesh light has no light node, only its emission
    local ok = light ~= nil or firstNamed(tmp, PFX .. "lightmat " .. id) ~= nil
    if light and l.matrix and pinIndex(light, "transform") then
      ok = animate(inputNode(light, "transform"), octane.A_TRANSFORM, xtimes, l.matrix)
    elseif light and l.matrix and pinIndex(light, "sundir") then
      local dirs = {}
      for i, m in ipairs(l.matrix) do
        local x, y, z = m[1][1], m[2][1], m[3][1]
        local n = math.sqrt(x * x + y * y + z * z); if n == 0 then n = 1 end
        dirs[i] = { x / n, y / n, z / n }
      end
      ok = animate(inputNode(light, "sundir"), octane.A_VALUE, xtimes, dirs)
    end
    if ok and l.power and em then ok = animate(inputNode(em, "power"), octane.A_VALUE, times, l.power) end
    if ok and l.color and em then
      local tex = inputNode(em, "efficiency or texture")
      if tex and tex:getProperties().pinOwned then ok = animate(tex, octane.A_VALUE, times, l.color) end
    end
    if not SVC.animateLight(tmp, id, light, em, l.pins or {}, times) then ok = false end
    if ok then r.lights = r.lights + 1 else fail("light " .. id) end
  end
  SVC.animateProxies(tmp, anim, times, r, fail)
  -- materials: values on the pins of the material's nodes (the plugin's
  -- override graph) or of the translated Modo material ("@root")
  r.materials = 0
  local function parseValue(t, text)
    if text == nil then return nil end
    if t == "list" or t == "float" then
      local okJ, v = pcall(octane.json.decode, text)
      return okJ and v or nil
    end
    if text == "true" or text == "false" then return text == "true" end
    local nums = {}
    for x in tostring(text):gmatch("[-%d%.eE+]+") do nums[#nums + 1] = tonumber(x) end
    if #nums == 1 then return nums[1] end
    return nums
  end
  local function matNode(tag, node)
    if node == "@root" or node == (S.matRoot and S.matRoot[tag]) then
      return firstNamed(tmp, PFX .. "mat " .. tag)
    end
    local want1 = "^" .. PFX:gsub("%p", "%%%0") .. "matnode " .. tag:gsub("%p", "%%%0") .. " %d+ " .. node:gsub("%p", "%%%0") .. "$"
    local want2 = "^" .. tag:gsub("%p", "%%%0") .. " · " .. node:gsub("%p", "%%%0") .. "$"
    local function walk(g)
      for _, it in ipairs(g:getOwnedItems()) do
        local n = it.name
        if n:match(want1) or n:match(want2) then return it end
        if it:getProperties().isGraph then
          local hit = walk(it)
          if hit then return hit end
        end
      end
    end
    return walk(tmp)
  end
  for tag, nodes in pairs(anim.materials or {}) do
    for nodeName, pins in pairs(nodes) do
      local node = matNode(tag, nodeName)
      for pin, series in pairs(pins) do
        local vals, okAll = {}, true
        for i, text in ipairs(series.values or {}) do
          local v = parseValue(series.type, text)
          if v == nil then okAll = false; break end
          vals[i] = v
        end
        -- "@value": a value node of its own (the plugin's "RGB color" etc.)
        local own = pin == "@value"
        local target = node and (own and node or inputNode(node, pin))
        local ok = okAll and #vals == #times and target ~= nil and (own or target:getProperties().pinOwned)
                   and animate(target, octane.A_VALUE, times, vals)
        if ok then r.materials = r.materials + 1 else fail("material " .. tag .. " " .. nodeName .. "." .. pin) end
      end
    end
  end
  -- compositor values (keyed in Modo): only into the exported copy; live,
  -- Modo sends the comps again at every time change
  r.comps = 0
  if not live then
    for nodeName, pins in pairs(anim.comps or {}) do
      local node = firstNamed(tmp, PFX .. nodeName:sub(#PFX + 1))
      for pin, values in pairs(pins) do
        local vals = {}
        for i, v in ipairs(values) do
          if type(v) == "boolean" then vals[i] = v and 1 or 0 else vals[i] = v end
        end
        local target = node and inputNode(node, pin)
        local ok = target ~= nil and #vals == #times and target:getProperties().pinOwned
                   and (animate(target, octane.A_VALUE, times, vals)
                        or animate(target, octane.A_VALUE, times, values))
        if ok then r.comps = r.comps + 1 else fail("comp " .. nodeName .. "." .. pin) end
      end
    end
  end
  -- visibility: the switch index, held around each frame (1 = shown, 2 = hidden)
  r.visibility = 0
  local half = 0.49 / ((anim.fps and anim.fps > 0) and anim.fps or 24)
  for kind, list in pairs(anim.visibility or {}) do
    for id, series in pairs(list) do
      local sw = firstNamed(tmp, visName(kind, id))
      local idx = sw and sw:getInputNodeIx(1)
      local at, val = {}, {}
      for i, t in ipairs(times) do
        local v = series[i] and 1 or 2
        at[#at + 1] = t - half; val[#val + 1] = v
        at[#at + 1] = t + half; val[#val + 1] = v
      end
      local ok = idx ~= nil and #series == #times and animate(idx, octane.A_VALUE, at, val)
      if ok then r.visibility = r.visibility + 1 else fail("visibility " .. kind .. " " .. id) end
    end
  end

  -- Replicators: every instance transform per frame, element by element
  for id, sc in pairs(anim.scatters or {}) do
    local node = firstNamed(tmp, PFX .. "scatter " .. id)
    local ok = false
    if node and sc.values and #sc.values == sc.count * #times then
      ok = pcall(node.setArrayAnimator, node, octane.A_TRANSFORMS, times, sc.values, #times, 0, false)
      if ok and ANIM_TARGETS then ANIM_TARGETS[#ANIM_TARGETS + 1] = { node, octane.A_TRANSFORMS } end
    end
    if ok then r.scatters = (r.scatters or 0) + 1 else fail("scatter " .. id) end
  end

  -- Particle replicators: one scatter per frame in a group of their own
  local seq = anim.scatterseq
  if seq and seq.items then
    local offsets = seq.offsets or { 0 }
    r.particleFrames = 0
    r.particleInstances = 0
    for id, sq in pairs(seq.items) do
      local static = firstNamed(tmp, PFX .. "scatter " .. id)
      local mesh = static and inputNode(static, "geometry")
      if not mesh then
        mesh = octane.node.create{ type = octane.NT_GEO_MESH, name = PFX .. "seqmesh " .. id, graphOwner = tmp }
        if sq.subd and sq.subd > 0 then
          loadInline(mesh, DIR .. "/" .. sq.file); applySubd(mesh, DIR .. "/" .. sq.file, sq.subd)
        else
          mesh:setAttribute(octane.A_FILENAME, DIR .. "/" .. sq.file)
        end
        mesh:evaluate()
        local ref = firstNamed(tmp, PFX .. "mesh " .. sq.key)
        for i = 1, mesh:getPinCount() do
          local src = ref and inputNode(ref, mesh:getPinInfoIx(i).name)
          if src then mesh:connectToIx(i, src) end
        end
      end
      if static then static:destroy() end
      local nodes, times = {}, {}
      for i, frame in ipairs(sq.frames) do
        local ok, node, count = pcall(frameScatter, tmp, PFX .. "particles " .. id .. " " .. i, mesh, frame, offsets)
        if ok then
          nodes[#nodes + 1] = node
          times[#times + 1] = frame.t
          r.particleFrames = r.particleFrames + 1
          r.particleInstances = r.particleInstances + count
        else
          fail(tostring(node))
        end
      end
      local okS, group = pcall(frameSwitch, tmp, PFX .. "particles " .. id, nodes, times, offsets, anim.fps or 24)
      if not okS then fail(tostring(group)); group = nil end
      if group then addToGeometry(tmp, group) end
    end
  end

  -- A deforming mesh written as Alembic (qkLiveBridgeAbc.lx, sub-frames included)
  -- becomes a geometry archive "animmesh <id>": its output goes straight to the
  -- mesh (object space, without the archive's own transforms), its inputs are
  -- named like the material pins of the mesh it replaces. The ORBX packs the
  -- .abc as an asset; Octane interpolates between the samples.
  -- Otherwise the mesh gets a mesh node of its own whose file changes per frame
  -- (identical frames share one file: the files are named by their content).
  for id, m in pairs(anim.meshes or {}) do
    local pl = firstNamed(tmp, PFX .. "obj " .. id)
    local old = pl and inputNode(pl, "geometry")
    if m.abc then
      local okA, errA = false, "no placement"
      if pl then
        okA, errA = pcall(function()
          local arch = octane.nodegraph.create{ type = octane.GT_GEOMETRYARCHIVE, name = PFX .. "animmesh " .. id,
                                                graphOwner = tmp }
          arch:setAttribute(octane.A_FILENAME, DIR .. "/" .. m.abc, false)
          if m.subd and m.subd > 0 then
            -- an Alembic SubD: the archive subdivides it (attributes on the mesh
            -- inside would be lost when the archive loads the file again)
            local info = (m.file and subdHeader(DIR .. "/" .. m.file)) or {}
            arch:setAttribute(octane.A_SUBD_LEVEL, m.subd, false)
            -- also a polygon mesh with the plugin's subdivision level (oc_octaneSubd)
            pcall(arch.setAttribute, arch, octane.A_ABCIMP_SUBDIV_ALL_MESHES, true, false)
            if info.bound then arch:setAttribute(octane.A_SUBD_BOUND_INTERP, info.bound, false) end
            if info.fvar then arch:setAttribute(octane.A_SUBD_FVR_BOUND_INTERP, info.fvar, false) end
          end
          arch:evaluate()
          local out = arch:findNodes(octane.NT_OUT_GEOMETRY, false)[1]
          local shape
          for _, n in ipairs(arch:findNodes(octane.NT_GEO_MESH, false)) do
            if n.name == m.node then shape = n end
          end
          if not (out and shape) then arch:destroy(); error("archive without mesh " .. tostring(m.node)) end
          out:connectTo("input", shape)
          for _, lk in ipairs(arch:getInputNodes()) do
            local src = old and inputNode(old, lk.name)
            if src then lk:connectTo("input", src) end
          end
          pl:connectTo("geometry", out)
          -- the export copy: the static mesh it replaces goes when nothing else uses it
          -- (its OBJ would otherwise be packed into the ORBX for nothing)
          if not live and old and old ~= out then
            local okD, dest = pcall(old.getDestinationNodes, old)
            if okD and dest and #dest == 0 then old:destroy() end
          end
        end)
      end
      if okA then r.meshes = r.meshes + 1 else fail("mesh " .. id .. ": " .. tostring(errA)) end
    else
    local files = {}
    for i, f in ipairs(m.files or {}) do files[i] = DIR .. "/" .. f end
    if pl and #files == #times then
      local mesh = octane.node.create{ type = octane.NT_GEO_MESH, graphOwner = tmp,
                                       name = PFX .. "animmesh " .. id .. (live and "" or " " .. SVC.sequence(times, files)) }
      local ok
      if m.subd and m.subd > 0 then
        -- a subdivided cage: inline (a file sequence would drop the
        -- subdivision), the points animated frame by frame
        ok = pcall(function()
          loadInline(mesh, files[1])
          applySubd(mesh, files[1], m.subd)
          local frames, count = {}, nil
          local cache = {}
          for i, f in ipairs(files) do
            if not cache[f] then
              local g2 = octane.nodegraph.createRootGraph("Operandi LiveBridge frame")
              local src = octane.node.create{ type = octane.NT_GEO_MESH, name = "f", graphOwner = g2 }
              src:setAttribute(octane.A_FILENAME, f, true)
              cache[f] = src:getAttribute(octane.A_VERTICES)
              g2:destroy()
            end
            frames[i] = cache[f]
            if count and #frames[i] ~= count then error("point count changes") end
            count = #frames[i]
          end
          local values = {}
          for e = 1, count do
            for i = 1, #frames do values[#values + 1] = frames[i][e] end
          end
          mesh:setArrayAnimator(octane.A_VERTICES, times, values, #times, 0, false)
        end)
        mesh:evaluate()
      else
        mesh:setAttribute(octane.A_FILENAME, files[1])
        mesh:evaluate()
      end
      for i = 1, mesh:getPinCount() do
        local name = mesh:getPinInfoIx(i).name
        local src = old and inputNode(old, name)
        if src then mesh:connectToIx(i, src) end
      end
      if not (m.subd and m.subd > 0) then
        ok = pcall(mesh.setAnimator, mesh, octane.A_FILENAME, times, files, 0, false)
      end
      pl:connectTo("geometry", mesh)
      if ok then r.meshes = r.meshes + 1 else fail("mesh " .. id) end
    else fail("mesh " .. id) end
    end
  end

  pcall(function()
    octane.project.getProjectSettings():setAttribute(octane.A_FRAMES_PER_SECOND, anim.fps)
  end)
  if not live then pcall(octane.nodegraph.updateTime, tmp, times[1], false) end
  local span = tmp:getAnimationTimeSpan()
  r.span = span
  report.animation = r
end

-- ---------------------------------------------------------------- live animation
-- Modo's "Animation live" switch: the sampled render range goes onto the live
-- scene (same animators as the ORBX), and playback or scrubbing in Modo only
-- sends the time. Octane then also renders motion blur, which needs the motion
-- around the current moment.

local function geometryPin(pl) return pinIndex(pl, "geometry") end

local function restoreMesh(id)
  local pl = find(PFX .. "obj " .. id)
  local key = S.objects[id]
  local mesh = key and find(PFX .. "mesh " .. key)
  if pl and mesh then pl:connectTo("geometry", mesh) end
end

local function clearLiveAnimation()
  for _, t in ipairs(S.animTargets or {}) do pcall(t[1].clearAnimator, t[1], t[2]) end
  S.animTargets = {}
  for _, it in ipairs(root():getOwnedItems()) do
    local n = INAME(it)
    local id = n:match("^" .. PFX .. "animmesh (.+)$") or n:match("^" .. PFX .. "velmesh (.+)$")
    if id then restoreMesh(id); it:destroy() end
  end
  S.liveAnim = nil
end

function OPS.animate(op)
  S.namesFull = true
  clearLiveAnimation()
  if not op.file then return end
  local text = readFile(DIR .. "/" .. op.file)
  local okD, anim = pcall(octane.json.decode, text or "")
  if not okD or not anim then error("animation file unreadable: " .. tostring(op.file)) end
  local report = {}
  ANIM_TARGETS = S.animTargets
  local ok, err = pcall(applyAnimation, root(), anim, report, true)
  ANIM_TARGETS = nil
  if not ok then error(err) end
  S.liveAnim = report.animation
  if op.t then S.time = op.t; octane.nodegraph.updateTime(root(), op.t) end
end

-- (Octane's interactive sub-sampling would give the first image sooner, but
-- an image saved from a sub-sampled pass is black, so it is not used.)
function OPS.time(op)
  -- a mesh shown with speeds for the last frame goes back to its file sequence;
  -- a velocity op in the same batch brings the speeds for the new frame
  for _, it in ipairs(ownedWithPrefix(PFX .. "velmesh ")) do
    local id = INAME(it):match("^" .. PFX .. "velmesh (.+)$")
    if id then
      local pl = find(PFX .. "obj " .. id)
      local seq = find(PFX .. "animmesh " .. id)
      if seq and seq:getProperties().isGraph then seq = seq:findNodes(octane.NT_OUT_GEOMETRY, false)[1] end
      if pl and seq then pl:connectTo("geometry", seq) end
    end
  end
  S.time = op.t
  octane.nodegraph.updateTime(root(), op.t)
end

-- Little-endian float32 triples from a file into a table of {x, y, z}.
local function readFloat3(path)
  local data = readFile(path)
  if not data then return nil end
  local out, n, pos = {}, 0, 1
  local unpack = string.unpack
  while pos + 11 <= #data do
    local x, y, z
    x, y, z, pos = unpack("<fff", data, pos)
    n = n + 1
    out[n] = { x, y, z }
  end
  return out
end

local MESH_ATTRS = { "A_VERTICES_PER_POLY", "A_VERTICES", "A_POLY_VERTEX_INDICES", "A_NORMALS",
                     "A_POLY_NORMAL_INDICES", "A_UVWS", "A_POLY_UVW_INDICES", "A_MATERIAL_NAMES",
                     "A_POLY_MATERIAL_INDICES", "A_OBJECT_NAMES", "A_POLY_OBJECT_INDICES", "A_SMOOTH_GROUPS" }

-- Deformation blur for the frame on screen: Octane takes per-vertex speeds only
-- on a mesh whose data lives in the node, not in a file. The frame's OBJ is read
-- by a loader node and its data copied, with the speeds, into "velmesh <id>".
function OPS.velocity(op)
  S.loader = S.loader or octane.nodegraph.createRootGraph("Operandi LiveBridge loader")
  for _, v in ipairs(op.items or {}) do
    local pl = find(PFX .. "obj " .. v.id)
    local speed = readFloat3(DIR .. "/" .. v.vel)
    if pl and speed then
      local src = octane.node.create{ type = octane.NT_GEO_MESH, name = "load", graphOwner = S.loader }
      src:setAttribute(octane.A_FILENAME, DIR .. "/" .. v.obj)
      src:evaluate()
      local verts = src:getAttribute(octane.A_VERTICES)
      if verts and #verts == #speed then
        local name = PFX .. "velmesh " .. v.id
        local mesh = find(name)
        if not mesh then
          mesh = octane.node.create{ type = octane.NT_GEO_MESH, name = name, graphOwner = root() }
          NEWNODE(mesh)
        end
        for _, a in ipairs(MESH_ATTRS) do
          if octane[a] then pcall(mesh.setAttribute, mesh, octane[a], src:getAttribute(octane[a]), false) end
        end
        mesh:setAttribute(octane.A_POLY_VERTEX_SPEED, speed, false)
        if v.subd and v.subd > 0 then
          -- same cage, same subdivision as the mesh it is a copy of
          for _, a in ipairs(SUBD_ATTRS) do
            local okA, val = pcall(src.getAttribute, src, a)
            if okA then pcall(mesh.setAttribute, mesh, a, val, false) end
          end
          pcall(mesh.setAttribute, mesh, "subdLevel", v.subd, false)
        end
        mesh:evaluate()
        local mats = find(PFX .. "mesh " .. (S.objects[v.id] or "")) or find(PFX .. "animmesh " .. v.id)
        if mats and mats:getProperties().isGraph then mats = mats:findNodes(octane.NT_GEO_MESH, false)[1] end
        for i = 1, mesh:getPinCount() do
          local inp = mats and inputNode(mats, mesh:getPinInfoIx(i).name)
          if inp then mesh:connectToIx(i, inp) end
        end
        pl:connectTo("geometry", mesh)
      else
        logError("velocity: point count differs for " .. v.id)
      end
      src:destroy()
    end
  end
end

-- Shutter: Octane's animation settings on the render target. 0 = no blur.
function OPS.motionblur(op)
  local fresh = not find(PFX .. "Animation")
  local an = find(PFX .. "Animation") or ensure(octane.NT_ANIMATION_SETTINGS, PFX .. "Animation")
  connect(renderTarget(), "animation", an)
  if op.fps then
    pcall(function() octane.project.getProjectSettings():setAttribute(octane.A_FRAMES_PER_SECOND, op.fps) end)
  end
  if op.alignment and fresh then
    -- Octane renders the first alignment a new node gets as its default
    -- (after) though the pin shows it, and two values set in one go count
    -- as the last (kit #35, measured in Octane 2026-12-15): another value
    -- now, the wanted one once that has reached the render
    setPin(an, "shutterAlignment", op.alignment == 2 and 3 or 2)
    S.alignLater = { value = op.alignment, at = now() }
  elseif op.alignment then
    S.alignLater = nil
    setPin(an, "shutterAlignment", op.alignment)
  end
  setPin(an, "shutterTime", op.shutter or 0)
end

-- ---------------------------------------------------------------- self test
-- Checks the Octane scene against what Modo says it sent: every object placed
-- with its mesh loaded, every material slot of every mesh filled, every image
-- loaded from a usable file, lights, replicators and the render target wired.
-- The result goes to out/selftest.json; Modo turns it into a report.

local function treeImages(node, out, seen)
  if not node or seen[node] then return end
  seen[node] = true
  local p = node:getProperties()
  if p.type == octane.NT_TEX_IMAGE or p.type == octane.NT_TEX_FLOATIMAGE or p.type == octane.NT_TEX_ALPHAIMAGE then
    local fn = node:getAttribute(octane.A_FILENAME) or ""
    out[#out + 1] = { node = p.name, file = fn, ok = fn ~= "" and usableFile(fn) }
  end
  for i = 1, node:getPinCount() do
    local ok, inp = pcall(node.getInputNodeIx, node, i)
    if ok and inp then treeImages(inp, out, seen) end
  end
end

function OPS.selftest(op)
  local e = op.expect or {}
  local r = { version = SVC.VERSION, gen = op.gen, objects = {}, materials = {}, images = {}, lights = {},
              scatters = {}, rt = {} }
  -- objects and meshes
  local meshesSeen = {}
  for _, o in ipairs(e.objects or {}) do
    local pl = find(PFX .. "obj " .. o.id)
    local res = { id = o.id, placed = pl ~= nil }
    if pl then
      local mesh = pl:getInputNode(octane.P_GEOMETRY)
      -- a geometry archive (deforming mesh as Alembic): its output leads to the mesh
      if mesh and mesh:getProperties().type == octane.NT_OUT_GEOMETRY then mesh = mesh:getInputNode("input") or mesh end
      res.mesh = mesh and mesh:getProperties().name or nil
      res.meshOk = mesh ~= nil and (INAME(mesh) == PFX .. "mesh " .. o.key
                                    or mesh:getProperties().name:find("animmesh", 1, true) ~= nil
                                    or mesh:getProperties().name:find("velmesh", 1, true) ~= nil
                                    or (mesh.graphOwner ~= nil and INAME(mesh.graphOwner):find("animmesh", 1, true) ~= nil))
      if mesh then
        local okV, verts = pcall(mesh.getAttribute, mesh, octane.A_VERTICES)
        res.vertices = okV and verts and #verts or 0
        if not meshesSeen[mesh] then
          meshesSeen[mesh] = true
          for i = 1, mesh:getPinCount() do
            local pin = mesh:getPinInfoIx(i).name
            local mat = mesh:getInputNodeIx(i)
            r.materials[#r.materials + 1] = { mesh = mesh:getProperties().name, slot = pin,
                                              material = mat and mat:getProperties().name or nil }
            if mat then treeImages(mat, r.images, {}) end
          end
        end
      end
    end
    r.objects[#r.objects + 1] = res
  end
  -- lights
  for _, id in ipairs(e.lights or {}) do
    local l = find(PFX .. "light " .. id)
    local em = l and (l:getInputNode("emission") or find(PFX .. "lightem " .. id) or find(PFX .. "lightnode " .. id)
                      or find(PFX .. "lightgeo " .. id) or (pinIndex(l, "power") and l))
    r.lights[#r.lights + 1] = { id = id, exists = l ~= nil, emission = em ~= nil }
    if em then treeImages(em, r.images, {}) end
  end
  -- replicators
  for _, sc in ipairs(e.scatters or {}) do
    local n = find(PFX .. "scatter " .. sc.id)
    local count = 0
    if n then local okT, t = pcall(n.getAttribute, n, octane.A_TRANSFORMS); count = okT and t and #t or 0 end
    local g = n and n:getInputNode("geometry")
    r.scatters[#r.scatters + 1] = { id = sc.id, exists = n ~= nil, instances = count, expected = sc.count,
                                    mesh = g ~= nil }
  end
  -- render target and settings
  local rt = find(PFX .. "Render Target")
  if rt then
    for _, pin in ipairs({ "camera", "environment", "mesh", "filmSettings", "kernel", "imager", "postproc",
                           "animation" }) do
      local okI, inp = pcall(rt.getInputNode, rt, pin)
      r.rt[pin] = okI and inp and inp:getProperties().name or false
    end
    local film = find(PFX .. "Film")
    if film then r.resolution = film:getPinValue("resolution") end
    local geo = find(PFX .. "Geometry")
    if geo then
      local n, empty = geo:getPinCount(), 0
      for i = 1, n do if not geo:getInputNodeIx(i) then empty = empty + 1 end end
      r.geometryInputs = n
      r.geometryEmpty = empty
    end
  end
  r.rendering = (octane.render.getRenderTargetNode() or {}).name
  local okG, gs = pcall(octane.render.getGeometryStatistics)
  if okG and type(gs) == "table" then
    r.geometryStats = {}
    for k, v in pairs(gs) do if type(v) ~= "table" then r.geometryStats[k] = v end end
  end
  local st = octane.render.getRenderResultStatistics()
  r.spp = st.beautySamplesPerPixel
  r.errors = S.errors
  writeAtomic(OUT .. "/selftest.json", octane.json.encode(r))
end


-- ---------------------------------------------------------------- render passes
-- Modo's render passes, rebuilt with Octane switches. Modo activates one pass
-- after another and sends the scene; "passsnap" keeps a copy of each state.
-- On export, every render target input that differs between the passes gets a
-- switch node (one input per pass), all switches read one shared int node
-- "Render pass" (1 = first pass). Optionally one render target per pass as
-- well, wired to the same nodes, so a farm can render a pass by its target name.

S.passes = S.passes or {}

function OPS.passclear(op)
  for _, p in pairs(S.passes) do pcall(p.graph.destroy, p.graph) end
  S.passes = {}
end

function OPS.passsnap(op)
  local rt = find(PFX .. "Render Target")
  if not rt then error("no render target") end
  local i = op.index or (#S.passes + 1)
  if S.passes[i] then pcall(S.passes[i].graph.destroy, S.passes[i].graph) end
  local g = octane.nodegraph.createRootGraph("Operandi LiveBridge pass " .. i)
  local copy = g:copyItemTree(rt)
  -- the live G-buffer AOVs are a tool for Modo, not part of a pass
  STRIP_GBUFFER(copy)
  S.passes[i] = { name = op.name or ("Pass " .. i), graph = g, rt = copy, animation = op.animation }
end

local function switchTypeFor(pinType)
  for k, v in pairs(octane) do
    if type(k) == "string" and k:sub(1, 3) == "PT_" and v == pinType then return octane["NT_SWITCH_" .. k:sub(4)] end
  end
  return nil
end

-- What a node is on its own: type, attributes, animators and the values on
-- its pins (owned value nodes), without its links. Two passes that give a node
-- the same signature share one node in the ORBX.
local function ownSig(node)
  local g = octane.nodegraph.createRootGraph("Operandi LiveBridge sig")
  pcall(g.copyFrom, g, { node })
  local ok, s = pcall(octane.nodegraph.exportToString, g)
  g:destroy()
  if not ok then return tostring({}) end
  return (s:gsub(" position='[^']*'", ""))
end

PASS_INDEX_NAME = "Render pass"

-- The selector of one pass group: "Render pass Finish (1 Red, 2 Blue)". One
-- unnamed group (Modo, protocol before 0.8.52) keeps the plain name.
function SVC.passIndexName(group)
  if not group.name then return PASS_INDEX_NAME end
  local list = {}
  for i, n in ipairs(group.passes) do list[i] = i .. " " .. n end
  local text = table.concat(list, ", ")
  if #text > 160 then text = "1 " .. group.passes[1] .. " ... " .. #group.passes .. " " .. group.passes[#group.passes] end
  return PASS_INDEX_NAME .. " " .. group.name .. " (" .. text .. ")"
end

local function shortName(base, names)
  local s = base .. " <" .. table.concat(names, ", ") .. ">"
  if #s > 120 then s = base .. " <" .. names[1] .. " +" .. (#names - 1) .. ">" end
  return s
end

-- One ORBX for all passes, with nothing stored twice. Every node of every
-- pass is identified by its name. A node that is the same in all passes
-- (meshes, images, most materials) exists once. A node that differs gets one
-- copy per distinct state, and where its users need different copies in
-- different passes, a switch picks them; all switches read the shared int
-- node "Render pass". So a pass that only changes a light's power adds one
-- emission node and one switch, not a second scene.
-- groups ({ {name, passes = {names}} }) and picks (per pass: which one of each
-- group) come from the host; every group has a selector of its own, and what
-- only one group decides hangs on that group's selector alone.
local function buildPasses(tmp, passes, targets, keys, fps, groups, picks)
  local P = #passes
  local info = { names = {}, variants = {}, shared = 0, switches = 0, targets = {}, unswitched = {} }
  if not (groups and picks and #picks == P) then
    groups, picks = { { passes = {} } }, {}
    for i, ps in ipairs(passes) do groups[1].passes[i] = ps.name; picks[i] = { i } end
  end
  for i, ps in ipairs(passes) do info.names[i] = ps.name end

  -- 1. the named nodes of every pass (owned pin nodes belong to their owner)
  local nodes, order = {}, {}
  for p, ps in ipairs(passes) do
    ps.keyOf, ps.seen = {}, {}
    local function visit(n, via)
      local pr = n:getProperties()
      local key
      if not pr.pinOwned then
        if ps.keyOf[pr.id] then return end
        key = n.name
        if ps.seen[key] then key = n.name .. "@" .. via end     -- two nodes, one name
        ps.seen[key] = true
        ps.keyOf[pr.id] = key
        if not nodes[key] then nodes[key] = {}; order[#order + 1] = key end
        nodes[key][p] = n
      end
      for i = 1, n:getPinCount() do
        local ok, c = pcall(n.getInputNodeIx, n, i)
        if ok and c then visit(c, (key or via) .. "/" .. n:getPinInfoIx(i).name) end
      end
    end
    visit(ps.rt, "")
  end
  local rtKey = passes[1].keyOf[passes[1].rt:getProperties().id]

  -- 2. one copy per distinct state
  local variants = {}       -- key -> { [p] = copy in tmp }
  local classes = {}        -- key -> { { node = copy, passes = {p...} } ... }
  for _, key in ipairs(order) do
    local bySig, list = {}, {}
    variants[key] = {}
    for p = 1, P do
      local n = nodes[key][p]
      if n then
        local sig = (key == rtKey or P == 1) and "same" or ownSig(n)
        local v = bySig[sig]
        if not v then
          local copies = tmp:copyFrom({ n })
          v = { node = copies[1], passes = {} }
          bySig[sig] = v
          list[#list + 1] = v
        end
        v.passes[#v.passes + 1] = p
        variants[key][p] = v.node
      end
    end
    classes[key] = list
    if #list > 1 then
      for _, v in ipairs(list) do
        local nm = {}
        for _, p in ipairs(v.passes) do nm[#nm + 1] = passes[p].name end
        v.node:updateProperties{ name = shortName((key:gsub("@.*", "")), nm) }
      end
      info.variants[#info.variants + 1] = key .. ": " .. #list
    else
      info.shared = info.shared + 1
    end
  end

  -- 3. links: direct where all passes of a copy agree, else a switch
  local indexes = {}
  for g, group in ipairs(groups) do
    local index = octane.node.create{ type = octane.NT_INT, name = SVC.passIndexName(group), graphOwner = tmp }
    local first = picks[1][g]
    if not pcall(index.setAttribute, index, octane.A_VALUE, { first, 0, 0 }) then
      pcall(index.setAttribute, index, octane.A_VALUE, first)
    end
    indexes[g] = index
  end
  local switchCache, emptyGeo = {}, nil
  local function idOf(n) return n and n:getProperties().id or 0 end
  -- The node group g's selector picks: byPass[k] for its k-th pass.
  local function groupSwitch(nt, pinName, g, byPass, filler)
    local ids = {}
    for k = 1, #groups[g].passes do ids[k] = idOf(byPass[k] or filler) end
    local ck = nt .. ":" .. g .. ":" .. table.concat(ids, ",")
    if switchCache[ck] then return switchCache[ck] end
    local sw = octane.node.create{ type = nt, name = "Pass switch " .. pinName, graphOwner = tmp }
    sw:setAttribute(octane.A_OPTION_COUNT or "optionCount", #groups[g].passes)
    sw:evaluate()
    sw:connectToIx(1, indexes[g])
    for k = 1, #groups[g].passes do
      local ok, err = pcall(sw.connectToIx, sw, k + 1, byPass[k] or filler)
      if not ok then info.unswitched[#info.unswitched + 1] = pinName .. ": " .. tostring(err) end
    end
    switchCache[ck] = sw
    info.switches = info.switches + 1
    return sw
  end
  -- opts[p]: the node pass p needs, for the passes in members
  local function choose(nt, pinName, opts, members)
    local same = true
    for _, p in ipairs(members) do same = same and idOf(opts[p]) == idOf(opts[members[1]]) end
    if same then return opts[members[1]] end
    local split
    for g = 1, #groups do
      local byPass, alone, count = {}, true, 0
      for _, p in ipairs(members) do
        local k = picks[p][g]
        if byPass[k] == nil then byPass[k] = opts[p]; count = count + 1
        elseif idOf(byPass[k]) ~= idOf(opts[p]) then alone = false end
      end
      if alone then return groupSwitch(nt, pinName, g, byPass, opts[members[1]]) end
      if count > 1 then split = split or g end
    end
    -- several groups decide together: a switch per pass of the first one
    if not split then return opts[members[1]] end
    local parts, byPass = {}, {}
    for _, p in ipairs(members) do
      local k = picks[p][split]
      parts[k] = parts[k] or {}
      table.insert(parts[k], p)
    end
    for k, list in pairs(parts) do byPass[k] = choose(nt, pinName, opts, list) end
    return groupSwitch(nt, pinName, split, byPass, opts[members[1]])
  end
  local function switchFor(pinType, pinName, opts, served)
    local nt = switchTypeFor(pinType)
    if not nt then
      info.unswitched[#info.unswitched + 1] = pinName .. ": Octane has no switch for it"
      return nil
    end
    local filled, filler = {}, nil
    for _, p in ipairs(served) do filler = filler or opts[p] end
    for _, p in ipairs(served) do
      filled[p] = opts[p]
      if not filled[p] and pinType == octane.PT_GEOMETRY then
        emptyGeo = emptyGeo or octane.node.create{ type = octane.NT_GEO_GROUP, name = "Pass: nothing", graphOwner = tmp }
        filled[p] = emptyGeo
      end
      filled[p] = filled[p] or filler
    end
    return choose(nt, pinName, filled, served)
  end
  local function wire(copy, src, served)
    -- copy: node in tmp; src[p]: the same node in pass p, for p in served
    for i = 1, copy:getPinCount() do
      local cin = copy:getInputNodeIx(i)
      if cin and cin:getProperties().pinOwned then
        local sub, all = {}, true
        for _, p in ipairs(served) do
          local ok, c = pcall(src[p].getInputNodeIx, src[p], i)
          if ok and c and c:getProperties().pinOwned then sub[p] = c else all = false end
        end
        if all then wire(cin, sub, served) end
      else
        local opts, first, differ = {}, nil, false
        for _, p in ipairs(served) do
          local ok, c = pcall(src[p].getInputNodeIx, src[p], i)
          local v
          if ok and c and not c:getProperties().pinOwned then
            local k = passes[p].keyOf[c:getProperties().id]
            v = k and variants[k][p] or nil
          end
          opts[p] = v
          if first == nil then first = idOf(v) elseif idOf(v) ~= first then differ = true end
        end
        if not differ then
          local v = opts[served[1]]
          if v then pcall(copy.connectToIx, copy, i, v) end
        else
          local filler
          for _, p in ipairs(served) do filler = filler or opts[p] end
          local pin = copy:getPinInfoIx(i)
          local sw = switchFor(pin.type, pin.name, opts, served)
          if sw then pcall(copy.connectToIx, copy, i, sw)
          elseif filler then pcall(copy.connectToIx, copy, i, filler) end
        end
      end
    end
  end
  for _, key in ipairs(order) do
    for _, v in ipairs(classes[key]) do
      local src = {}
      for _, p in ipairs(v.passes) do src[p] = nodes[key][p] end
      wire(v.node, src, v.passes)
    end
  end
  local base = variants[rtKey][1]

  -- 4. frame N (from 0) shows pass N+1: every selector holds its value for
  -- the whole frame
  if keys and P > 1 then
    fps = fps or 25
    local ok = true
    for g, index in ipairs(indexes) do
      local at, val = {}, {}
      for i = 1, P do
        local t = (i - 1) / fps
        at[#at + 1] = math.max(0, t - 0.49 / fps); val[#val + 1] = picks[i][g]
        at[#at + 1] = t + 0.49 / fps; val[#val + 1] = picks[i][g]
      end
      local okG = pcall(index.setAnimator, index, octane.A_VALUE, at, val, 0, false)
      if not okG then
        local wide = {}
        for k, v in ipairs(val) do wide[k] = { v, 0, 0 } end
        okG = pcall(index.setAnimator, index, octane.A_VALUE, at, wide, 0, false)
      end
      ok = ok and okG
    end
    info.keyed = ok
    info.fps = fps
    local ix = pinIndex(base, "animation")
    local an = ix and base:getInputNodeIx(ix)
    if an then setPin(an, "shutterTime", 0) end
  end

  -- 5. one render target per pass, wired straight to that pass's nodes
  if targets and P > 1 then
    for p, ps in ipairs(passes) do
      local t = octane.node.create{ type = octane.NT_RENDERTARGET, name = "Pass " .. ps.name, graphOwner = tmp }
      for i = 1, ps.rt:getPinCount() do
        local ok, c = pcall(ps.rt.getInputNodeIx, ps.rt, i)
        if ok and c and not c:getProperties().pinOwned then
          local k = ps.keyOf[c:getProperties().id]
          local v = k and variants[k][p]
          if v then pcall(t.connectToIx, t, i, v) end
        end
      end
      info.targets[#info.targets + 1] = t.name
    end
  end
  return info
end

-- One ORBX for several shots: a render target per shot, each with its own
-- animation over its own frames. A selector can't tell the shots apart, as
-- they share the timeline, so nothing is switched: a node whose content and
-- inputs are the same in several shots exists once, one that differs
-- (moves differently, say) once per state, and so do the nodes above it, up
-- to the shot's own render target. Those are small; the meshes and images
-- below them are files the ORBX holds once.
function SVC.buildShots(tmp, passes)
  local info = { names = {}, targets = {}, variants = {}, shared = 0, unlinked = {} }
  local bySig, serial, byName = {}, 0, {}      -- content and inputs -> { node, id, shots }
  local function idOf(n) return n:getProperties().id end
  for p, ps in ipairs(passes) do
    info.names[p] = ps.name
    local done = {}
    local build
    -- links of n (and of the value nodes its pins own) as { path of pins, variant }
    local function links(n, path, out)
      for i = 1, n:getPinCount() do
        local ok, c = pcall(n.getInputNodeIx, n, i)
        if ok and c then
          local way = { table.unpack(path) }
          way[#way + 1] = i
          if c:getProperties().pinOwned then links(c, way, out)
          else out[#out + 1] = { way, build(c) } end
        end
      end
      return out
    end
    build = function(n)
      local id = idOf(n)
      if done[id] then return done[id] end
      local list = links(n, {}, {})
      local sig = { ownSig(n), id == idOf(ps.rt) and tostring(p) or "" }
      for _, l in ipairs(list) do sig[#sig + 1] = table.concat(l[1], ".") .. "=" .. l[2].id end
      local key = table.concat(sig, "|")
      local v = bySig[key]
      if not v then
        serial = serial + 1
        v = { node = tmp:copyFrom({ n })[1], id = serial, shots = {} }
        bySig[key] = v
        byName[n.name] = byName[n.name] or {}
        table.insert(byName[n.name], v)
        for _, l in ipairs(list) do
          local at = v.node
          for k = 1, #l[1] - 1 do at = at and at:getInputNodeIx(l[1][k]) end
          local ok, err = pcall(function() at:connectToIx(l[1][#l[1]], l[2].node) end)
          if not ok then info.unlinked[#info.unlinked + 1] = n.name .. ": " .. tostring(err) end
        end
      end
      v.shots[#v.shots + 1] = ps.name
      done[id] = v
      return v
    end
    local target = build(ps.rt)
    target.isTarget = true
    target.node:updateProperties{ name = ps.name }
    info.targets[p] = ps.name
  end
  for name, list in pairs(byName) do
    if #list == 1 then info.shared = info.shared + 1
    elseif not list[1].isTarget then
      for _, v in ipairs(list) do v.node:updateProperties{ name = shortName(name, v.shots) } end
      info.variants[#info.variants + 1] = name .. ": " .. #list
    end
  end
  table.sort(info.variants)
  return info
end

-- Sorts the top level of a graph into nodegraphs: Lights, Materials, Geometry.
-- Render target, camera, film, kernel, environment and what only feeds them stay
-- on top. Octane's group() moves the nodes and adds the linkers itself, so the
-- wiring and the render result stay the same.
local GROUP_ORDER = { "Lights", "Materials", "Geometry" }

local function organize(graph)
  local top, cat = {}, {}            -- keyed by item id: Lua wrappers of one node differ
  for _, it in ipairs(graph:getOwnedItems()) do
    local p = it:getProperties()
    if p.isNode and it.name:sub(1, #PASS_INDEX_NAME) ~= PASS_INDEX_NAME then top[p.id] = { item = it, p = p } end
  end
  local function spread(id, c)
    if cat[id] then return end
    cat[id] = c
    local node = top[id].item
    for i = 1, node:getPinCount() do
      local ok, inp = pcall(node.getInputNodeIx, node, i)
      if ok and inp then
        local okP, pi = pcall(inp.getProperties, inp)
        if okP and top[pi.id] then spread(pi.id, c) end
      end
    end
  end
  local function seed(test, c)
    for id, e in pairs(top) do if test(e) then spread(id, c) end end
  end
  -- what feeds a light belongs to the light; then materials with their textures
  seed(function(e) return e.p.outputType == octane.PT_GEOMETRY and e.p.type ~= octane.NT_GEO_GROUP
                          and ((S.shown[e.item.name] or e.item.name):sub(1, #PFX + 6) == PFX .. "light ") end, "Lights")
  seed(function(e) return e.p.outputType == octane.PT_MATERIAL or e.p.outputType == octane.PT_MATERIAL_LAYER end,
       "Materials")
  seed(function(e) return e.p.outputType == octane.PT_GEOMETRY end, "Geometry")
  local lists = {}
  for id, c in pairs(cat) do lists[c] = lists[c] or {}; table.insert(lists[c], top[id].item) end
  local made = {}
  for _, c in ipairs(GROUP_ORDER) do
    local list = lists[c]
    if list and #list > 0 then
      local ok, g = pcall(graph.group, graph, list)
      if ok and g then
        pcall(g.updateProperties, g, { name = c })
        pcall(octane.nodegraph.unfold, g, false)
        made[#made + 1] = c .. " " .. #list
      else
        made[#made + 1] = c .. " failed: " .. tostring(g)
      end
    end
  end
  return made
end

-- Meshes that load a file, as the smaller file the host wrote beside it
-- (files = { [OBJ] = FBX }, paths in the bridge folder): an ORBX stores its
-- files as they are, and an OBJ is text. A geometry archive takes the mesh
-- node's place: its output goes where the mesh went, its material inputs get
-- what the mesh's material pins had. A file per frame becomes the archive's
-- animated file. A mesh whose archive doesn't hold the same polygons and
-- materials stays as it was.
function SVC.compactMeshes(graph, files)
  local info, small = { meshes = 0, kept = {} }, {}
  for from, to in pairs(files) do small[DIR .. "/" .. from] = DIR .. "/" .. to end
  local users = {}             -- mesh id -> { {node, pin} } it is connected to
  local function idOf(n) return n and n:getProperties().id or 0 end
  local function replace(owner, mesh, path, sequence)
    -- An object layer map has no layer input over an archive: the object's
    -- visibility and light links were gone in the ORBX. Such a mesh stays.
    for _, u in ipairs(users[idOf(mesh)] or {}) do
      if u[1]:getProperties().type == octane.NT_OBJECTLAYER_MAP then
        info.kept[#info.kept + 1] = mesh.name .. ": it has an object layer"
        return
      end
    end
    local arch = octane.nodegraph.create{ type = octane.GT_GEOMETRYARCHIVE, name = mesh.name, graphOwner = owner }
    local ok, err = pcall(function()
      arch:setAttribute(octane.A_FILENAME, path, false)
      arch:evaluate()
      local shapes = arch:findNodes(octane.NT_GEO_MESH, true)
      local out = arch:findNodes(octane.NT_OUT_GEOMETRY, false)[1]
      if #shapes ~= 1 or not out then error("the archive holds " .. #shapes .. " meshes") end
      local shape = shapes[1]
      for _, a in ipairs({ "vertices", "verticesPerPoly" }) do
        if #shape:getAttribute(a) ~= #mesh:getAttribute(a) then error("other " .. a) end
      end
      local inputs = {}
      for _, lk in ipairs(arch:getInputNodes()) do inputs[lk.name] = lk end
      local links = {}
      for i = 1, mesh:getPinCount() do
        local src = mesh:getConnectedNodeIx(i)   -- in a group: the linker
        local name = mesh:getPinInfoIx(i).name
        if src and not src:getProperties().pinOwned then
          if not inputs[name] then error("no material pin " .. name) end
          links[#links + 1] = { inputs[name], src }
        end
      end
      -- the shape as it is, without the archive's own transforms
      out:connectTo("input", shape)
      for _, l in ipairs(links) do l[1]:connectTo("input", l[2]) end
      if sequence then arch:setAnimator(octane.A_FILENAME, sequence.times, sequence.files, 0, false) end
      for _, u in ipairs(users[idOf(mesh)] or {}) do u[1]:connectToIx(u[2], out) end
      mesh:destroy()
    end)
    if ok then info.meshes = info.meshes + 1
    else
      info.kept[#info.kept + 1] = mesh.name .. ": " .. tostring(err)
      pcall(arch.destroy, arch)
    end
  end
  local found = {}
  local function walk(g)
    for _, it in ipairs(g:getOwnedItems()) do
      local p = it:getProperties()
      if p.isGraph then walk(it)
      else
        if p.type == octane.NT_GEO_MESH then
          local number = it.name:match("%(animmesh (%d+)%)") or it.name:match("animmesh %S+ (%d+)")
          local frames = number and SVC.sequences[tonumber(number)]
          if frames then
            local all = {}
            for _, f in ipairs(frames.files) do all[#all + 1] = small[f] end
            if #all == #frames.files then found[#found + 1] = { g, it, all[1], { times = frames.times, files = all } } end
          elseif not it.name:find("animmesh", 1, true) then
            local path = small[it:getAttribute(octane.A_FILENAME) or ""]
            if path then found[#found + 1] = { g, it, path } end
          end
        end
        for i = 1, it:getPinCount() do
          local c = it:getConnectedNodeIx(i)
          if c and c:getProperties().type == octane.NT_GEO_MESH then
            local id = idOf(c)
            users[id] = users[id] or {}
            table.insert(users[id], { it, i })
          end
        end
      end
    end
  end
  walk(graph)
  for _, f in ipairs(found) do replace(f[1], f[2], f[3], f[4]) end
  return info
end

-- Opens the written package again, as a render farm would, and checks it: a
-- render target, every mesh and image inside the package, the animation span.
local function verifyPackage(path)
  local v = { ok = false }
  local g = octane.nodegraph.createRootGraph("Operandi LiveBridge verify")
  local okI, err = pcall(octane.nodegraph.importFromFile, g, path)
  if not okI then v.error = tostring(err); g:destroy(); return v end
  local counts, outside = {}, {}
  local function walk(graph)
    for _, it in ipairs(graph:getOwnedItems()) do
      local p = it:getProperties()
      if p.isGraph then walk(it) else
        counts[p.type] = (counts[p.type] or 0) + 1
        if p.type == octane.NT_GEO_MESH or p.type == octane.NT_TEX_IMAGE or p.type == octane.NT_TEX_FLOATIMAGE
           or p.type == octane.NT_TEX_ALPHAIMAGE then
          local fn = it:getAttribute(octane.A_FILENAME) or ""
          if fn ~= "" and fn:sub(1, 7) ~= "assets/" and not usableFile(fn) then outside[#outside + 1] = fn end
        end
      end
    end
  end
  walk(g)
  v.renderTargets = counts[octane.NT_RENDERTARGET] or 0
  v.meshes = counts[octane.NT_GEO_MESH] or 0
  v.scatters = counts[octane.NT_GEO_SCATTER] or 0
  v.placements = counts[octane.NT_GEO_PLACEMENT] or 0
  v.missingFiles = outside
  local okS, span = pcall(g.getAnimationTimeSpan, g)
  if okS and span then v.span = span end
  g:destroy()
  v.ok = v.renderTargets >= 1 and #outside == 0
  return v
end

function OPS.export(op)
  local rt = find(PFX .. "Render Target")
  if not rt then error("nothing to export") end
  local t0 = now()
  local report = { path = op.path, unique = { textures = 0, meshes = 0 }, missing = { textures = 0, meshes = 0 },
                   merged = { textures = 0, meshes = 0 }, shared = { textures = 0, meshes = 0 } }
  local tmp = octane.nodegraph.createRootGraph("Operandi LiveBridge export")
  local anim
  if op.animation then
    local text = readFile(DIR .. "/" .. op.animation)
    local okD, a = pcall(octane.json.decode, text or "")
    if okD and a then anim = a
    else logError("animation file unreadable: " .. tostring(op.animation)) end
  end
  local passes = op.passes and #S.passes >= 1 and S.passes or nil
  if passes and op.shots then
    local failed = {}
    for _, p in ipairs(passes) do
      local a = p.animation and octane.json.decode(readFile(DIR .. "/" .. p.animation) or "")
      if a then
        local r = {}
        applyAnimation(p.graph, a, r)
        for _, what in ipairs((r.animation or {}).failed or {}) do failed[#failed + 1] = p.name .. ": " .. what end
      end
    end
    report.shots = SVC.buildShots(tmp, passes)
    report.shots.failed = failed
    OPS.passclear()
  elseif passes then
    -- animation onto every pass state, then the switches over them
    if anim then for _, p in ipairs(passes) do applyAnimation(p.graph, anim, report) end end
    report.passes = buildPasses(tmp, passes, op.passTargets ~= false, op.passKeys and not anim, op.fps,
                                op.passGroups, op.passPicks)
    OPS.passclear()
    -- beside the ORBX: which frame / render target is which pass
    local own = #report.passes.targets > 0
    local lines = { "# " .. op.path, "# fps " .. tostring(op.fps or ""),
                    own and "# frame\trender target\tpass" or "# frame\tpass" }
    for i, n in ipairs(report.passes.names) do
      lines[#lines + 1] = own and string.format("%d\t%s\t%s", i - 1, "Pass " .. n, n)
                          or string.format("%d\t%s", i - 1, n)
    end
    writeAtomic((op.path:gsub("%.orbx$", "")) .. "_passes.txt", table.concat(lines, "\n") .. "\n")
  else
    tmp:copyItemTree(rt)
    if anim then applyAnimation(tmp, anim, report) end
  end
  if op.fps then
    pcall(function() octane.project.getProjectSettings():setAttribute(octane.A_FRAMES_PER_SECOND, op.fps) end)
  end
  if op.optimize ~= false then dedupeFiles(tmp, report) end
  -- the live G-buffer AOVs are a tool for Modo, not part of the farm scene
  -- the live render region is a preview aid: the farm renders the full frame
  for _, f in ipairs(tmp:findNodes(octane.NT_FILM_SETTINGS, true)) do pcall(clearRegion, f) end
  for _, t in ipairs(tmp:findNodes(octane.NT_RENDERTARGET, false)) do
    STRIP_GBUFFER(t)
  end
  tmp:deleteUnconnectedItems()
  -- the farm scene always gets the readable names, also when live is flat
  if op.readable ~= false then
    for _, it in ipairs(tmp:getOwnedItems()) do
      local n = it.name
      if n:sub(1, #PFX) == PFX then
        local base, suffix = n:match("^(.-)( <.*>)$")
        base = base or n
        pcall(it.updateProperties, it, { name = (S.display[base] or labelFor(base)) .. (suffix or "") })
      end
    end
  end
  if op.organize ~= false then report.groups = organize(tmp) end
  if op.compact then report.compact = SVC.compactMeshes(tmp, op.compact) end
  SVC.sequences, SVC.sequenceNumbers = {}, {}
  pcall(octane.nodegraph.unfold, tmp, false)
  local placements = tmp:findNodes(octane.NT_GEO_PLACEMENT, true)
  report.placements = #placements
  octane.nodegraph.exportToFile(tmp, op.path)
  local assets = tmp:getAssetPaths() or {}
  report.assets = {}
  local dupes = 0
  contentCache = {}
  for i, a in ipairs(assets) do
    report.assets[#report.assets + 1] = a
    for j = 1, i - 1 do
      local b = assets[j]
      local okA, sa = pcall(octane.file.getFileSize, a)
      local okB, sb = pcall(octane.file.getFileSize, b)
      if b ~= a and okA and okB and sa == sb and readCached(a) == readCached(b) then
        dupes = dupes + 1; break
      end
    end
  end
  contentCache = {}
  report.duplicateAssets = dupes
  tmp:destroy()
  report.verify = verifyPackage(op.path)
  report.size = octane.file.getFileSize(op.path)
  report.ms = now() - t0
  report.gen = S.gen
  S.lastExport = report
  writeAtomic(OUT .. "/export.json", octane.json.encode(report))
end


-- ---------------------------------------------------------------- G-buffer
-- Position, normals and depth of the live render, for tools in Modo that work
-- on the render image (pickers, light painting). Octane renders them as info
-- AOVs next to the beauty (1 ray per pixel, no filter, so each pixel holds the
-- surface under its centre). Whenever the geometry or the camera changed and
-- the info passes are complete, one multi-layer EXR is written and
-- out/gbuffer.json names it. Lights and materials do not change these passes,
-- so painting light does not write them again.

local GBUF_AOVS = {
  { nt = "NT_AOV_POSITION",       name = "aov position",      id = 1002, layer = "Position" },
  { nt = "NT_AOV_SHADING_NORMAL", name = "aov normal",        id = 1001, layer = "Normal (shading)" },
  { nt = "NT_AOV_SMOOTH_NORMAL",  name = "aov smooth normal", id = 1008, layer = "Normal (smooth)" },
  { nt = "NT_AOV_Z_DEPTH",        name = "aov depth",         id = 1003, layer = "Z-depth" },
}
-- ops that cannot move a surface or the camera
local NOT_GEOMETRY = { labels = true, lights = true, ocio = true, saveimage = true, nodetrees = true, lut = true,
                       oslcamera = true, offline = true, environment = true, render = true, clay = true, region = true, whitebalance = true,
                       selftest = true, export = true, passsnap = true, passclear = true, gbuffer = true, nodetest = true,
                       hello = true, motionblur = true, pins = true, graphpin = true, stack = true, dumppin = true, stackvars = true }

S.geoGen = S.geoGen or 1

-- One AOV group on the render target: the plugin's render passes (render
-- item, oc_renderPass…, sent by Modo as op "aovs") as AOV nodes, plus the
-- G-buffer info AOVs while Modo uses them. The ORBX keeps only the plugin's.
local AOV_SPECIAL = { ZDepth = "NT_AOV_Z_DEPTH", VolumeZDepthFront = "NT_AOV_VOLUME_Z_DEPTH_FRONT",
                      VolumeZDepthBack = "NT_AOV_VOLUME_Z_DEPTH_BACK", Noise = "NT_AOV_NOISE_BEAUTY",
                      VertexNormal = "NT_AOV_SMOOTH_NORMAL", SSS = "NT_AOV_SSS",
                      Emitters = "NT_AOV_EMIT", UvCoordinates = "NT_AOV_UV_COORD" }
local CRYPTO_SUB = { MaterialNode = 0, MaterialNodeName = 1, MaterialPinName = 2, ObjectNode = 3,
                     ObjectNodeName = 4, ObjectPinName = 5, Instance = 6 }
local AOV_GROUP_PINS = { "renderPassesRaw", "renderPassCryptomatteCount", "renderPassInfoMaxSamples", "samplingMode" }
local AOV_NODE_PINS = { "aodist", "aoAlphaShadows", "bump", "opacity", "Z_depth_max", "UV_max", "uvSet", "maxSpeed" }

-- {key, nt, sub} per enabled pass of the plugin, sorted by key
local function pluginAovs()
  local spec = S.aovPlugin
  local out = {}
  if not (spec and spec.on) then return out end
  for pin, v in pairs(spec.values or {}) do
    local name = pin:match("^renderPass(%u.*)$")
    local on = (v == true or v == 1)
    if name and on and not name:match("Count$") and not name:match("SeedFactor$")
       and not name:match("MaxSamples$") then
      local nt, sub
      local ln, kind = name:match("^Light(%d+)(%a*)$")
      if ln then
        nt, sub = "NT_AOV_LIGHT" .. (kind ~= "" and ("_" .. kind:upper()) or ""), tonumber(ln) + 1
      elseif name:match("^AmbientLight") then
        nt, sub = "NT_AOV_LIGHT" .. (name:match("Direct$") and "_DIRECT" or name:match("Indirect$") and "_INDIRECT" or ""), 1
      elseif name:match("^SunLight") then
        nt, sub = "NT_AOV_LIGHT" .. (name:match("Direct$") and "_DIRECT" or name:match("Indirect$") and "_INDIRECT" or ""), 0
      elseif name:match("^Custom%d+$") then
        nt, sub = "NT_AOV_CUSTOM", tonumber(name:sub(7)) - 1
      elseif name:match("^Cryptomatte") then
        local c = name:sub(12)
        if CRYPTO_SUB[c] then nt, sub = "NT_AOV_CRYPTOMATTE", CRYPTO_SUB[c] end
      else
        nt = AOV_SPECIAL[name] or ("NT_AOV_" .. snake(name))
      end
      if nt and octane[nt] then
        out[#out + 1] = { key = "pass " .. name, nt = nt, sub = sub }
      elseif nt then
        logError("render pass " .. name .. ": no Octane AOV " .. nt)
      end
    end
  end
  table.sort(out, function(a, b) return a.key < b.key end)
  return out
end

local function aovNode(e)
  local name = PFX .. "aov " .. e.key
  local nt = e.ntNum or octane[e.nt]
  local n = find(name)
  if n and n:getProperties().type ~= nt then n:destroy(); n = nil end
  n = n or ensure(nt, name)
  if e.sub ~= nil then pcall(setPin, n, "subType", e.sub) end
  for _, pin in ipairs(AOV_NODE_PINS) do
    local v = S.aovPlugin and S.aovPlugin.values and S.aovPlugin.values[pin]
    if v ~= nil and pinIndex(n, pin) then pcall(setPin, n, pin, v) end
  end
  return n
end

function GBUFFER_NODES()
  local list = pluginAovs()
  local have = {}
  for _, e in ipairs(list) do have[e.nt] = true end
  local plugin = #list
  if S.gbufferOn then
    for _, a in ipairs(GBUF_AOVS) do
      if not have[a.nt] then list[#list + 1] = { key = a.name:sub(5), nt = a.nt, gbuf = true } end
    end
  end
  -- render AOVs the compositor's layers read: Octane renders them anyway, but
  -- shows and saves them (thumbnails, "Show") only when they are in the group
  if S.comps and S.comps.used then
    local seen = {}
    for _, e in ipairs(list) do seen[tostring(octane[e.nt] or e.ntNum) .. ":" .. tostring(e.sub or 0)] = true end
    for _, id in ipairs(S.comps.used) do
      local okI, info = pcall(octane.render.getRenderPassInfo, id)
      if id ~= 0 and okI and info and info.nodeType then
        local k = tostring(info.nodeType) .. ":" .. tostring(info.subType or 0)
        if not seen[k] then
          seen[k] = true
          list[#list + 1] = { key = "comp " .. id, ntNum = info.nodeType,
                              sub = (info.subType and info.subType ~= 0) and info.subType or nil, comp = true }
        end
      end
    end
  end
  -- nodes no longer used
  local used = {}
  for _, e in ipairs(list) do used[PFX .. "aov " .. e.key] = true end
  for _, n in ipairs(ownedWithPrefix(PFX .. "aov ")) do
    local k = INAME(n)
    if not used[k] then S.known[k] = nil; n:destroy() end
  end
  -- Octane shows and saves output AOVs (the compositor's comps) only while a
  -- render AOV group is connected (checked 17.11.2026): keep an empty one then
  local comps = S.comps and S.comps.list and #S.comps.list > 0
  if #list == 0 and not comps then
    local g = find(PFX .. "Render AOVs"); if g then g:destroy() end
    return nil
  end
  local g = find(PFX .. "Render AOVs")
  if not g then
    g = octane.node.create{ type = octane.NT_RENDER_AOV_GROUP, name = PFX .. "Render AOVs", graphOwner = root() }
    NEWNODE(g)
  end
  if g:getAttribute(octane.A_AOV_COUNT) ~= #list then
    g:setAttribute(octane.A_AOV_COUNT, #list)
    g:evaluate()
  end
  setPin(g, "enabled", true)
  if plugin > 0 then
    -- the plugin's settings; the G-buffer then waits for its info samples
    for _, pin in ipairs(AOV_GROUP_PINS) do
      local v = S.aovPlugin.values[pin]
      if v == nil and pin == "samplingMode" then v = 0 end   -- Octane's default
      if v ~= nil then pcall(setPin, g, pin, v) end
    end
  else
    setPin(g, "samplingMode", 2)            -- non-distributed, without pixel filtering
    setPin(g, "renderPassInfoMaxSamples", 1)
  end
  local first = g:getPinCount() - #list
  for i, e in ipairs(list) do
    local n = aovNode(e)
    local cur = g:getInputNodeIx(first + i)
    if cur == nil or nodeId(cur) ~= nodeId(n) then g:connectToIx(first + i, n) end
  end
  S.aovGbufOnly = {}
  for _, e in ipairs(list) do if e.gbuf then S.aovGbufOnly[PFX .. "aov " .. e.key] = true end end
  return g
end

-- Octane's displayed pass is also switched for a moment for thumbnails and
-- the A|B view. Putting it back can fail while a comp is being rebuilt (its
-- pass is gone for a moment); Octane then kept showing the thumbnail's pass
-- (Material ID, Cryptomatte) and the Render View showed that instead of the
-- comp. ensureDisplay puts the wanted pass back; false while it cannot.
local function ensureDisplay()
  local want = S.displayPass or 0
  local okG, cur = pcall(octane.render.getDisplayRenderPassId)
  if okG and cur == want then S.displayFailSince = nil; return true end
  if pcall(octane.render.setDisplayRenderPassId, want) then
    local ok2, now2 = pcall(octane.render.getDisplayRenderPassId)
    if (not ok2) or now2 == want then S.displayFailSince = nil; return true end
  end
  -- a pass that stays away (3 s): the beauty pass, and the wanted one again
  -- as soon as Octane lists it (COMP.showWanted)
  S.displayFailSince = S.displayFailSince or now()
  if now() - S.displayFailSince > 3000 and want ~= 0 then
    if want >= 10000 then S.displayWanted = { id = want, until_ = now() + 8000 } end
    S.displayPass = 0
    S.displayFailSince = nil
    pcall(octane.render.setDisplayRenderPassId, 0)
    return true
  end
  return false
end

-- Which passes the view can show: written for Modo (out/aovs.json).
local function writeAovList()
  local rt = find(PFX .. "Render Target")
  local passes = { { id = 0, name = "Beauty" } }
  local okE, ids = pcall(octane.render.getEnabledAovs, rt)
  -- the G-buffer's own AOVs are Modo's tools, not passes to look at
  local gb = {}
  for _, a in ipairs(GBUF_AOVS) do
    if (S.aovGbufOnly or {})[PFX .. a.name] then gb[a.id] = true end
  end
  if okE and type(ids) == "table" then
    for _, id in ipairs(ids) do
      if id ~= 0 and not gb[id] then
        local okI, info = pcall(octane.render.getRenderPassInfo, id)
        local compName = S.comps and S.comps.passIds and S.comps.passIds[id]
        passes[#passes + 1] = { id = id, name = compName or (okI and info and info.name) or tostring(id),
                                info = okI and info and info.isInfo or false, comp = compName ~= nil }
      end
    end
  end
  writeAtomic(OUT .. "/aovs.json", octane.json.encode{ passes = passes, display = S.displayPass or 0 })
end

local function applyAovs()
  local rt = find(PFX .. "Render Target")
  if not rt then return end
  local g = GBUFFER_NODES()
  if g then connect(rt, "renderPasses", g)
  else
    local ix = pinIndex(rt, "renderPasses")
    if ix then pcall(rt.disconnect, rt, "renderPasses") end
  end
  if S.displayPass and S.displayPass ~= 0 then
    if not pcall(octane.render.setDisplayRenderPassId, S.displayPass) then S.displayPass = 0 end
  end
  pcall(writeAovList)
end

function OPS.aovs(op)
  S.aovPlugin = { on = op.on and true or false, values = op.values or {} }
  applyAovs()
end

-- The pass the view shows (0 = beauty). The preview image is saved with
-- saveImage3, which saves the displayed pass.
function OPS.display(op)
  S.displayPass = tonumber(op.id) or 0
  S.displayWanted = nil
  local ok = pcall(octane.render.setDisplayRenderPassId, S.displayPass)
  if not ok then
    -- a comp that Octane does not list yet (just built): show it once it does
    if S.displayPass >= 10000 then S.displayWanted = { id = S.displayPass, until_ = now() + 8000 } end
    S.displayPass = 0
    pcall(octane.render.setDisplayRenderPassId, 0)
  end
  pcall(writeAovList)
end

-- Octane 2027's real-time mode (the lightning button in Octane's render
-- view: an AI denoiser and upscaler over few samples) for the live view;
-- off for final renders, which can't save the render state in it (0.8.38).
function OPS.realtime(op)
  local ok, err = pcall(octane.render.setRealTime, op.on == true)
  S.realtime = ok and op.on == true or false
  if not ok then journal("realtime: this Octane has no real-time mode (" .. tostring(err) .. ")") end
end

function OPS.gbuffer(op)
  S.gbufferOn = op.on ~= false
  if S.gbufferOn then
    S.gbufGen = nil
    S.geoAt = now()
    S.gbufLevel = octane.render.getRenderResultStatistics().changeLevel
  end
  applyAovs()
end

-- ---------------------------------------------------------------- compositing (output AOVs)
-- The comps of Modo's compositor (qklb/comp.py): one output AOV per comp in an
-- output AOV group on the render target ("compositeAovs"). A comp is a layer
-- stack ("Layer 1" = bottom); a blend layer gets a blending settings node and
-- its own effects in a layer group; group and mask layers hold layers.
-- Changing a layer does not restart the render: Octane composites again.
-- The n-th comp is render pass 10000 + n - 1 (display and saving).
S.comps = S.comps or { list = {}, names = {}, passIds = {} }
local COMP = {}
function COMP.showWanted()
  local w = S.displayWanted
  if not w then return end
  if now() > w.until_ then S.displayWanted = nil; return end
  if pcall(octane.render.setDisplayRenderPassId, w.id) then
    S.displayPass = w.id
    S.displayWanted = nil
    pcall(writeAovList)
  end
end


function COMP.link(node, pinName, src)
  local ix = pinIndex(node, pinName)
  if not ix then return false end
  local cur = node:getInputNodeIx(ix)
  if not cur or nodeId(cur) ~= nodeId(src) then node:connectToIx(ix, src) end
  return true
end

function COMP.count(node, attr, n)
  local ok, cur = pcall(node.getAttribute, node, attr)
  if ok and cur ~= n then node:setAttribute(attr, n); node:evaluate() end
  return ok
end

function COMP.stack(container, list, used)
  -- a layer whose node this Octane doesn't have is left out (COMP.node)
  local nodes = {}
  for _, e in ipairs(list) do
    local n = COMP.node(e, used)
    if n then nodes[#nodes + 1] = n end
  end
  COMP.count(container, octane.A_LAYER_COUNT, #nodes)
  for i, n in ipairs(nodes) do COMP.link(container, "Layer " .. i, n) end
end

-- A blend mode by name (Operandi's compositor sends names): Octane's
-- constant when this build has one, else nil.
function COMP.blendMode(name)
  if not name then return nil end
  local key = tostring(name):upper():gsub("[^%w]", "_")
  for _, pre in ipairs({ "BLEND_MODE_", "BLENDMODE_", "BLEND_" }) do
    local v = octane[pre .. key]
    if type(v) == "number" then return v end
  end
  return nil
end

-- The points of a Curves layer (kit comp_looks.py), channel by channel.
COMP.CURVES = { primary = "A_CUSTOM_CURVE_POINTS_PRIMARY", red = "A_CUSTOM_CURVE_POINTS_SECONDARY_RED",
                green = "A_CUSTOM_CURVE_POINTS_SECONDARY_GREEN", blue = "A_CUSTOM_CURVE_POINTS_SECONDARY_BLUE" }

function COMP.curve(n, curve)
  local fresh = false
  for channel, attr in pairs(COMP.CURVES) do
    local id, points = octane[attr], curve[channel] or {}
    if id then
      local ok, cur = pcall(n.getAttribute, n, id)
      local same = ok and type(cur) == "table" and #cur == #points
      for i = 1, same and #points or 0 do
        if math.abs(cur[i][1] - points[i][1]) > 1e-5 or math.abs(cur[i][2] - points[i][2]) > 1e-5 then same = false end
      end
      if not same then
        if not pcall(n.setAttribute, n, id, points, false) then logError("comp curve: its " .. channel .. " points weren't taken") end
        fresh = true
      end
    end
  end
  if fresh then pcall(n.evaluate, n) end
end

-- Is it the whole name of a look in the OCIO config's text? Part of one, or
-- a colour space's, ends in Octane's error dialog.
function COMP.ocioNamed(text, name)
  local section
  for line in text:gmatch("[^\r\n]+") do
    section = line:match("^([%w_]+):") or section
    local found = section == "looks" and line:match("name:%s*([^,}]+)")
    if found and found:gsub("%s+$", ""):gsub("^[\"'](.*)[\"']$", "%1") == name then return true end
  end
  return false
end

-- An OCIO look for a comp layer; false when Octane's config doesn't have it:
-- Octane then stops at an error dialog (see OPS.ocio).
function COMP.ocioLook(n, e, used)
  local prefs = octane.project.getPreferences()
  local okU, use = pcall(prefs.getAttribute, prefs, "ocioUseConfigOverride")
  local okF, file = pcall(prefs.getAttribute, prefs, "ocioConfigOverrideFilename")
  local text = okU and okF and use and type(file) == "string" and file ~= "" and readFile(file) or nil
  if not text or not COMP.ocioNamed(text, e.ocioLook) then
    logError("comp layer " .. tostring(e.name) .. ": Octane's OCIO config has no look " .. e.ocioLook)
    return false
  end
  local lname = PFX .. "cocio " .. e.id
  local l = ensure(octane.NT_OCIO_LOOK, lname)
  used[lname] = true
  pcall(l.setAttribute, l, "ocioUseViewLook", false, false)
  pcall(l.setAttribute, l, "ocioLookName", e.ocioLook, false)
  pcall(l.evaluate, l)
  COMP.link(n, "ocioLook", l)
  return true
end

function COMP.node(e, used)
  local name = PFX .. "cl " .. e.id
  if type(octane[e.nt or ""]) ~= "number" then
    logError("comp layer " .. tostring(e.name) .. ": this Octane has no " .. tostring(e.nt))
    return nil
  end
  local n = ensure(octane[e.nt], name)
  used[name] = true
  S.comps.names[e.id] = e.name
  pcall(setPin, n, "enabled", e.on ~= false)
  for pin, v in pairs(e.pins or {}) do
    if not pcall(setPin, n, pin, v) then logError("comp layer " .. tostring(e.name) .. ": pin " .. pin) end
  end
  if e.file ~= nil then
    local f = e.file
    if f ~= "" and not usableFile(f) then logError("comp image left out (missing or empty): " .. f); f = "" end
    local okA, cur = pcall(n.getAttribute, n, octane.A_FILENAME)
    if okA and (cur or "") ~= f then n:setAttribute(octane.A_FILENAME, f); n:evaluate() end
  end
  if e.curve then COMP.curve(n, e.curve) end
  if e.ocioLook and e.ocioLook ~= "" and not COMP.ocioLook(n, e, used) then pcall(setPin, n, "enabled", false) end
  if e.layerName ~= nil then
    -- a layer of a multi-layer EXR (offline compositing)
    local okL, cur = pcall(n.getAttribute, n, octane.A_IMAGE_CHOSEN_LAYER_NAME)
    if okL and (cur or "") ~= e.layerName then
      n:setAttribute(octane.A_IMAGE_CHOSEN_LAYER_NAME, e.layerName); n:evaluate()
    end
  end
  if e.imageFile ~= nil then
    -- an image layer that moves (kit comp_image.py): the image as colour and
    -- alpha textures, black (and clear) outside, placed by a UV transform
    -- from the frame onto the image
    local f = e.imageFile
    if f ~= "" and not usableFile(f) then logError("comp image left out (missing or empty): " .. f); f = "" end
    local fresh = false
    for _, part in ipairs({ { "cimg ", octane.NT_TEX_IMAGE, "rgbTexture" },
                            { "calpha ", octane.NT_TEX_ALPHAIMAGE, "alphaTexture" } }) do
      local tname = PFX .. part[1] .. e.id
      local t = ensure(part[2], tname)
      used[tname] = true
      local okA, cur = pcall(t.getAttribute, t, octane.A_FILENAME)
      if okA and (cur or "") ~= f then t:setAttribute(octane.A_FILENAME, f); fresh = true end
      pcall(setPin, t, "borderModeU", IMAGE_BORDER_BLACK)
      pcall(setPin, t, "borderModeV", IMAGE_BORDER_BLACK)
      pcall(t.evaluate, t)
      COMP.link(n, part[3], t)
    end
    if e.uvMatrix then
      local xname = PFX .. "cuv " .. e.id
      local x = ensure(octane.NT_TRANSFORM_VALUE, xname)
      used[xname] = true
      local m = e.uvMatrix
      local ok = pcall(x.setAttribute, x, octane.A_TRANSFORM,
                       { { m[1][1], m[1][2], 0, m[1][3] }, { m[2][1], m[2][2], 0, m[2][3] }, { 0, 0, 1, 0 } }, true)
      if not ok then
        ok = pcall(x.setAttribute, x, octane.A_TRANSFORM, { m[1], m[2] }, true)
      end
      if not ok then logError("comp image " .. tostring(e.name) .. ": its placement wasn't taken") end
      COMP.link(n, "uvTransform", x)
    end
    if fresh then pcall(n.evaluate, n); S.compsRestart = true end
  end
  if e.texFile ~= nil then
    -- a drawn mask: an image texture over the whole frame (resolution-free,
    -- unlike an image layer, which is placed pixel for pixel)
    local tname = PFX .. "ctex " .. e.id
    local t = ensure(octane.NT_TEX_FLOATIMAGE, tname)
    used[tname] = true
    local f = e.texFile
    if f ~= "" and not usableFile(f) then logError("mask image left out (missing or empty): " .. f); f = "" end
    local okA, cur = pcall(t.getAttribute, t, octane.A_FILENAME)
    local fresh = okA and (cur or "") ~= f
    if fresh then t:setAttribute(octane.A_FILENAME, f); t:evaluate() end
    COMP.link(n, "rgbTexture", t)
    if fresh then
      -- a new mask image: compositing alone kept the image from before it
      -- was read (the whole frame took the adjustment until the next
      -- change, Leo 2026-12-11), so the render starts again
      pcall(n.evaluate, n)
      S.compsRestart = true
    end
  end
  if e.nt == "NT_OUTPUT_AOV_LAYER_APPLY_IMAGER_AND_POST_PROCESSING" then
    -- the camera's imager and post processing as Modo sends them
    local im, pp = find(PFX .. "Imager"), find(PFX .. "Postproc")
    if im then COMP.link(n, "imager", im) end
    if pp then COMP.link(n, "postproc", pp) end
  end
  if pinIndex(n, "blendingSettings") then
    local bname = PFX .. "cb " .. e.id
    local b = ensure(octane.NT_BLENDING_SETTINGS, bname)
    used[bname] = true
    setPin(b, "blendMode", e.blend or COMP.blendMode(e.blendName) or 16)
    COMP.link(n, "blendingSettings", b)
  end
  local kids = e.children or {}
  if pinIndex(n, "effects") then
    local fx = {}
    for _, c in ipairs(kids) do fx[#fx + 1] = c end
    if e.opacity and (e.opacity < 0.9999 or e.opAnimated) then
      -- opacity is the top effect of the layer
      fx[#fx + 1] = { id = e.id .. "#op", name = (e.name or "") .. " opacity",
                      nt = "NT_OUTPUT_AOV_LAYER_ADJUST_OPACITY", on = true, pins = { opacity = e.opacity } }
    end
    if #fx > 0 then
      local gname = PFX .. "cfx " .. e.id
      local g = ensure(octane.NT_OUTPUT_AOV_LAYER_GROUP, gname)
      used[gname] = true
      COMP.stack(g, fx, used)
      COMP.link(n, "effects", g)
    end
  elseif pcall(n.getAttribute, n, octane.A_LAYER_COUNT) then
    COMP.stack(n, kids, used)
  end
  return n
end

function COMP.apply()
  local rt = find(PFX .. "Render Target")
  if not rt then return end
  local used = {}
  local list = S.comps.list or {}
  S.comps.passIds = {}
  if #list == 0 then
    pcall(rt.disconnect, rt, "compositeAovs")
  else
    local gname = PFX .. "comps"
    local g = ensure(octane.NT_OUTPUT_AOV_GROUP, gname)
    used[gname] = true
    COMP.count(g, octane.A_AOV_COUNT, #list)
    for i, c in ipairs(list) do
      local name = PFX .. "comp " .. c.id
      local o = ensure(octane.NT_OUTPUT_AOV, name)
      used[name] = true
      S.comps.names[c.id] = c.name
      setPin(o, "enabled", c.on ~= false)
      COMP.stack(o, c.layers or {}, used)
      COMP.link(g, "Input " .. i, o)
      S.comps.passIds[10000 + i - 1] = c.name
    end
    COMP.link(rt, "compositeAovs", g)
  end
  for _, prefix in ipairs({ PFX .. "cl ", PFX .. "cb ", PFX .. "cfx ", PFX .. "ctex ", PFX .. "cocio ", PFX .. "comp ", PFX .. "comps" }) do
    for _, n in ipairs(ownedWithPrefix(prefix)) do
      local k = INAME(n)
      if not used[k] then S.known[k] = nil; n:destroy() end
    end
  end
  -- comps need a render AOV group on the render target, holding the AOVs
  -- they read (see GBUFFER_NODES)
  local used, seenU = {}, {}
  local function walkUsed(elems)
    for _, e in ipairs(elems or {}) do
      if e.nt == "NT_OUTPUT_AOV_LAYER_BLEND_RENDER_AOV" and e.on ~= false and e.pins and e.pins.input then
        local id = math.floor(tonumber(e.pins.input) or 0)
        if not seenU[id] then seenU[id] = true; used[#used + 1] = id end
      end
      -- Cryptomatte masks read a Cryptomatte pass (its type is the pass id)
      if (e.nt == "NT_OUTPUT_AOV_LAYER_BLEND_CRYPTOMATTE_MASK" or e.nt == "NT_OUTPUT_AOV_LAYER_MASK_WITH_CRYPTOMATTE")
         and e.on ~= false and e.pins and e.pins.cryptomatteType then
        local id = math.floor(tonumber(e.pins.cryptomatteType) or 2001)
        if not seenU[id] then seenU[id] = true; used[#used + 1] = id end
      end
      walkUsed(e.children)
    end
  end
  for _, c in ipairs(list) do walkUsed(c.layers) end
  table.sort(used)
  local usedKey = table.concat(used, ",") .. "|" .. tostring(#list > 0)
  if usedKey ~= S.comps.usedKey then
    S.comps.used = used
    S.comps.usedKey = usedKey
    S.compsRestart = true
    pcall(applyAovs)
  end
  -- a comp that is shown and no longer exists: back to the beauty pass
  if S.displayPass and S.displayPass >= 10000 and not S.comps.passIds[S.displayPass] then
    S.displayPass = 0
    pcall(octane.render.setDisplayRenderPassId, 0)
  end
  pcall(COMP.showWanted)
  pcall(writeAovList)
  S.aovListAgain = now() + 1500      -- Octane lists new output AOVs a moment later
end

function OPS.comps(op)
  S.comps.list = op.comps or {}
  COMP.apply()
end

-- The output AOV layer nodes and blend modes this Octane has, with each
-- node's pins, as out/comp_layers.json (for compositors that build comps
-- by name, and to check their names).
function OPS.complayertypes(op)
  local nodes, blends = {}, {}
  local g = octane.nodegraph.createRootGraph("Operandi LiveBridge comp layers")
  for k, v in pairs(octane) do
    if type(k) == "string" and type(v) == "number" then
      if k:sub(1, 20) == "NT_OUTPUT_AOV_LAYER_" then
        local pins = {}
        local ok, n = pcall(octane.node.create, { type = v, name = k, graphOwner = g })
        if ok and n then
          for i = 1, n:getPinCount() do
            local okP, info = pcall(n.getPinInfoIx, n, i)
            if okP and info then pins[#pins + 1] = info.name end
          end
        end
        nodes[#nodes + 1] = { nt = k, pins = pins }
      elseif k:match("^BLEND_MODE_") or k:match("^BLENDMODE_") then
        blends[#blends + 1] = { name = k, value = v }
      end
    end
  end
  g:destroy()
  table.sort(nodes, function(a, b) return a.nt < b.nt end)
  table.sort(blends, function(a, b) return a.value < b.value end)
  writeAtomic(OUT .. "/comp_layers.json", octane.json.encode({ nodes = nodes, blends = blends }))
end

-- Before / after in the Render View: Modo shows the pass op.id left of a
-- divider; each saved frame then comes with out/frame_b.png.
function OPS.abview(op)
  S.ab = op.on and { id = tonumber(op.id) or 0 } or nil
  S.postDirty = S.postDirty or now()
end

-- Thumbnails for the compositor's layers: each requested render pass saved
-- once as out/thumb_<id>.png (the display pass is switched for a moment and
-- put back). Modo asks every few seconds while the compositor is open.
function OPS.thumbs(op)
  local ids = op.ids or {}
  S.thumbQueue = {}
  S.thumbInfo = S.thumbInfo or {}
  local st = octane.render.getRenderResultStatistics()
  local spp = st.beautySamplesPerPixel or 0
  if spp <= 0 then return end
  for i, id in ipairs(ids) do
    if i > 12 then break end
    if S.offline and id < 10000 then goto skip end
    local info = S.thumbInfo[id]
    -- stale: none yet, the render restarted, or twice the samples since
    if not info or info.level ~= st.changeLevel or spp >= 2 * info.spp then
      S.thumbQueue[#S.thumbQueue + 1] = id
    end
    ::skip::
  end
end

-- One thumbnail per idle tick, at most every 300 ms: a saved image costs
-- ~90 ms (1280 px), twelve at once stalled Octane for a second.
function thumbStep()
  local q = S.thumbQueue
  if not q or #q == 0 then return end
  local t = now()
  if t - (S.lastThumb or 0) < 300 then return end
  S.lastThumb = t
  local id = table.remove(q, 1)
  local st = octane.render.getRenderResultStatistics()
  if (st.beautySamplesPerPixel or 0) <= 0 then return end
  -- not while the shown pass is not displayed (a comp being rebuilt): the
  -- way back could fail; the thumbnail comes on a later tick
  if not ensureDisplay() then table.insert(q, 1, id); return end
  if pcall(octane.render.setDisplayRenderPassId, id) then
    local tmp = OUT .. "/thumb_tmp.png"
    if octane.render.saveImage3(tmp, octane.imageSaveFormat.PNG_8, FRAME_COLOR) then
      replaceFile(tmp, OUT .. "/thumb_" .. id .. ".png")
      S.thumbInfo[id] = { spp = st.beautySamplesPerPixel, level = st.changeLevel }
    end
  end
  ensureDisplay()
  if #q == 0 then
    writeAtomic(OUT .. "/thumbs.json", octane.json.encode{ t = t, spp = st.beautySamplesPerPixel })
  end
end

-- A value while a slider is dragged in Modo: straight onto the node (the
-- channel is set when the slider is let go, then "comps" follows as usual).
function OPS.comppin(op)
  local n
  if op.pin == "blendMode" then n = find(PFX .. "cb " .. op.id)
  elseif op.pin == "opacity" and not op.effect then n = find(PFX .. "cl " .. op.id .. "#op")
  else n = find(PFX .. "cl " .. op.id) end
  if n then pcall(setPin, n, op.pin, op.value) end
end

-- For a pass snapshot or the ORBX: the render target copy keeps the plugin's
-- passes, the G-buffer AOVs go.
function STRIP_GBUFFER(t)
  local ix = pinIndex(t, "renderPasses")
  local g = ix and t:getInputNodeIx(ix)
  if not IS_GBUFFER(g) then return end
  -- copies carry the names the live nodes had: internal or readable
  local drop = {}
  for k, _ in pairs(S.aovGbufOnly or {}) do
    drop[k] = true
    if S.display[k] then drop[S.display[k]] = true end
    drop[labelFor(k)] = true
  end
  local keep = {}
  local count = g:getAttribute(octane.A_AOV_COUNT) or 0
  local first = g:getPinCount() - count
  for i = 1, count do
    local n = g:getInputNodeIx(first + i)
    if n and not drop[n.name] then keep[#keep + 1] = n end
  end
  local hasComps = false
  local cix = pinIndex(t, "compositeAovs")
  if cix and t:getInputNodeIx(cix) then hasComps = true end
  if #keep == 0 and not hasComps then pcall(t.disconnect, t, "renderPasses"); return end
  if #keep ~= count then
    g:setAttribute(octane.A_AOV_COUNT, #keep)
    g:evaluate()
    first = g:getPinCount() - #keep
    for i, n in ipairs(keep) do g:connectToIx(first + i, n) end
  end
  for _, pin in ipairs(AOV_GROUP_PINS) do
    local v = S.aovPlugin and S.aovPlugin.values and S.aovPlugin.values[pin]
    if v == nil and pin == "samplingMode" then v = 0 end
    if v ~= nil then pcall(setPin, g, pin, v) end
  end
end

local function saveGbuffer()
  if S.offline then return end
  if not S.gbufferOn or S.gbufGen == S.geoGen then return end
  if now() - (S.geoAt or 0) < 250 then return end
  local st = octane.render.getRenderResultStatistics()
  -- the change level before the edit: the passes count only once Octane
  -- rendered past it (before that they still show the old state)
  if S.gbufLevel and st.changeLevel <= S.gbufLevel and now() - (S.geoAt or 0) < 3000 then return end
  if st.hasPendingUpdates or (st.infoSamplesPerPixel or 0) < (st.infoMaxSamplesPerPixel or 1) then return end
  if (st.infoMaxSamplesPerPixel or 0) == 0 then return end
  S.gbufSlot = 1 - (S.gbufSlot or 0)
  local file = "gbuffer_" .. S.gbufSlot .. ".exr"
  local ex = {}
  for _, a in ipairs(GBUF_AOVS) do ex[#ex + 1] = { renderPassId = a.id, exportName = a.layer } end
  local t0 = now()
  local ok, err = pcall(octane.render.saveRenderPassesMultiExr, OUT .. "/" .. file, ex,
                        octane.imageSaveType.EXR_32_LINEAR)
  if not ok then logError("gbuffer: " .. tostring(err)); S.gbufGen = S.geoGen; return end
  S.gbufGen = S.geoGen
  local layers = {}
  for _, a in ipairs(GBUF_AOVS) do layers[#layers + 1] = a.layer end
  writeAtomic(OUT .. "/gbuffer.json", octane.json.encode{
    file = file, geoGen = S.geoGen, gen = S.gen, changeLevel = st.changeLevel,
    width = st.width or (S.res and S.res[1]), height = st.height or (S.res and S.res[2]),
    layers = layers, ms = now() - t0, time = os.time() })
end


-- ---------------------------------------------------------------- save image
-- Saves the live render to a file, as the plugin's "Save image" and its
-- animation render do, with the plugin's save settings (format, OCIO colour
-- space and look, premultiplied alpha, compression). when = "now" saves what
-- is there; "done" waits until Octane rendered past the state at the time of
-- the op and reached max samples (for animation frames). Each save is
-- confirmed in out/saved.json with the op's id.

local SAVE_FORMATS = { png8 = "PNG_8", png16 = "PNG_16", exr16 = "EXR_16", exr32 = "EXR_32",
                       tiff8 = "TIFF_8", tiff16 = "TIFF_16", jpeg = "JPEG" }

local function colorProps(op)
  local t = octane.outputColorSpaceType
  if op.colorSpace and op.colorSpace ~= "" then
    return { type = t.OCIO_COLOR_SPACE, ocioColorSpaceName = op.colorSpace, ocioLookName = op.look or "",
             forceToneMapping = op.force and true or false }
  end
  -- 0.8.27: an EXR holds the picture after the imager, as the plugin
  -- saves it (soak: its EXR matched its PNG; ours was linear, before the
  -- imager); op.linear asks for the linear render instead
  if (op.fmt == "exr16" or op.fmt == "exr32") and op.linear then
    return { type = t.KNOWN_COLOR_SPACE, colorSpace = octane.namedColorSpace.LINEAR_SRGB,
             forceToneMapping = op.force and true or false }
  end
  return { type = t.USE_IMAGER_SETTINGS, colorSpace = octane.namedColorSpace.SRGB }
end


-- ---------------------------------------------------------------- offline compositing
-- Render once, composite as often as wanted: the comps read the passes from a
-- saved multi-layer EXR (blend image layers, qklb/offline.py swaps them in)
-- instead of the live render. The render target then renders an empty scene
-- with one sample at the size of the EXR -- Octane computes output AOVs only
-- while it renders -- and every later change of a comp arrives without a
-- render (changemanager.update after each batch). The render target node
-- stays the same; only its geometry, kernel and film pins are switched, so
-- no new render has to be started (impossible from a scripted graph). Back to
-- live = the live nodes reconnected, which renders the scene again.
local OFF = {}

-- width and height from an EXR header (dataWindow)
function OFF.exrSize(path)
  local f = io.open(path, "rb")
  if not f then return nil end
  local data = f:read(65536)
  f:close()
  if not data or data:sub(1, 4) ~= "\x76\x2f\x31\x01" then return nil end
  local pos = 9
  while pos <= #data and data:byte(pos) ~= 0 do
    local name, p1 = data:match("^([^\0]*)\0()", pos)
    if not name then return nil end
    local typ, p2 = data:match("^([^\0]*)\0()", p1)
    if not typ then return nil end
    local size = string.unpack("<i4", data, p2)
    if name == "dataWindow" then
      local x0, y0, x1, y1 = string.unpack("<i4i4i4i4", data, p2 + 4)
      return x1 - x0 + 1, y1 - y0 + 1
    end
    pos = p2 + 4 + size
  end
  return nil
end

-- Octane's EXR layer name of every render pass, for Modo (out/exrlayers.json)
function OFF.writeLayerMap()
  if S.exrLayersWritten then return end
  local map = {}
  local okA, ids = pcall(octane.render.getAllRenderPassIds)
  for _, id in ipairs(okA and ids or {}) do
    local ok, info = pcall(octane.render.getRenderPassInfo, id)
    if ok and info then map[tostring(id)] = info.exrLayerName or info.name end
  end
  map["0"] = map["0"] or "Beauty"
  writeAtomic(OUT .. "/exrlayers.json", octane.json.encode(map))
  S.exrLayersWritten = true
end

-- the passes worth keeping: the beauty and every render AOV (not the
-- G-buffer's own, not the comps)
function OFF.passes()
  local rt = find(PFX .. "Render Target")
  local list, seen = {}, {}
  local gb = {}
  for _, a in ipairs(GBUF_AOVS) do
    if (S.aovGbufOnly or {})[PFX .. a.name] then gb[a.id] = true end
  end
  local function add(id)
    if seen[id] or gb[id] or id >= 10000 then return end
    seen[id] = true
    local ok, info = pcall(octane.render.getRenderPassInfo, id)
    list[#list + 1] = { renderPassId = id, exportName = ok and info and (info.exrLayerName or info.name) or tostring(id) }
  end
  add(0)
  local okE, ids = pcall(octane.render.getEnabledAovs, rt)
  for _, id in ipairs(okE and ids or {}) do add(id) end
  return list
end

-- all passes into one EXR (32 bit linear); written next to the target and
-- renamed, so a reader never sees half a file
function OFF.save(path, saveType)
  OFF.writeLayerMap()
  octane.file.createDirectory(path:match("^(.*)[/\\]") or ".")
  local tmp = path:gsub("%.exr$", "") .. ".part.exr"
  local passes = OFF.passes()
  local t0 = now()
  local ok, res = pcall(octane.render.saveRenderPassesMultiExr, tmp, passes, saveType or octane.imageSaveType.EXR_32_LINEAR)
  if not ok or res == false then
    os.remove(tmp)
    return false, tostring(res)
  end
  os.remove(path)
  local okR, errR = os.rename(tmp, path)
  if not okR then return false, tostring(errR) end
  local names = {}
  for _, p in ipairs(passes) do names[#names + 1] = p.exportName end
  journal(string.format("multi-layer EXR %s: %d passes, %.0f ms", path, #passes, now() - t0))
  return true, names
end

function OFFLINE_WIRE(rt)
  local o = S.offline
  if not o then return end
  local geo = ensure(octane.NT_GEO_GROUP, PFX .. "offline geometry")
  local kern = ensure(octane.NT_KERN_PATHTRACING, PFX .. "offline kernel")
  setPin(kern, "maxsamples", 1)
  local film = ensure(octane.NT_FILM_SETTINGS, PFX .. "offline film")
  if o.res then setPin(film, "resolution", o.res) end
  connect(rt, "mesh", geo)
  connect(rt, "kernel", kern)
  connect(rt, "filmSettings", film)
end

-- After every batch: an op that connects a live node to the render target
-- (plugin settings as "pins", a reset, the environment) must not undo the
-- offline wiring. Puts it back and names the pin in the journal.
function OFFLINE_CHECK()
  if not S.offline then return end
  local rt = find(PFX .. "Render Target")
  if not rt then return end
  local want = { mesh = PFX .. "offline geometry", kernel = PFX .. "offline kernel",
                 filmSettings = PFX .. "offline film" }
  local bad = {}
  for pin, name in pairs(want) do
    local ix = pinIndex(rt, pin)
    local cur = ix and rt:getInputNodeIx(ix)
    local n = find(name)
    if not n or not cur or nodeId(cur) ~= nodeId(n) then bad[#bad + 1] = pin end
  end
  if #bad > 0 then
    table.sort(bad)
    journal("offline: wiring put back (" .. table.concat(bad, ", ") .. ")")
    OFFLINE_WIRE(rt)
    S.offlineRewired = table.concat(bad, ", ")
  end
end

-- {on, file, snapshot, id}: snapshot = save the live render's passes to that
-- path first (then file defaults to it); file = an EXR of the frame (its size
-- sets the film). on = false: back to the live scene.
function OPS.offline(op)
  local res = { id = op.id, on = op.on and true or false }
  if op.snapshot then
    if S.offline then
      res.error = "already offline: the live render is not there to save"
    else
      local ok, names = OFF.save(op.snapshot)
      res.snapshot = op.snapshot
      res.saved = ok
      if ok then res.layers = names else res.error = names end
    end
  end
  local rt = find(PFX .. "Render Target")
  if op.on and not res.error then
    local file = op.file or op.snapshot
    local w, h
    if file then w, h = OFF.exrSize(file) end      -- ("file and f()" would keep only w)
    if not w then
      res.error = "no readable EXR: " .. tostring(file)
      res.on = S.offline ~= nil
    else
      OFF.writeLayerMap()
      S.offline = { file = file, res = { w, h } }
      S.offlineHold = true      -- the first sample of the empty scene is awaited
      res.size = { w, h }
      if rt then OFFLINE_WIRE(rt) end
    end
  elseif not op.on then
    if S.offline then
      S.offline = nil
      S.offlineHold = true
      pcall(renderTarget)       -- the live nodes back: the scene renders again
    end
  else
    res.on = S.offline ~= nil
  end
  if res.error then logError("offline: " .. res.error) end
  writeAtomic(OUT .. "/offline.json", octane.json.encode(res))
end

local function doSave(op)
  local fmt = octane.imageSaveFormat[SAVE_FORMATS[op.fmt or "png8"] or "PNG_8"]
  local options = nil
  if op.fmt == "exr16" or op.fmt == "exr32" then
    options = octane.exrCompressionType[op.compression or "ZIP"] or octane.exrCompressionType.ZIP
  elseif op.fmt == "tiff8" or op.fmt == "tiff16" then
    options = octane.tiffCompressionType[op.compression or "LZW"] or octane.tiffCompressionType.LZW
  elseif op.fmt == "jpeg" then
    options = op.quality or 90
  end
  local premult = op.premultiplied and octane.premultipliedAlphaType.LINEARIZED
                  or octane.premultipliedAlphaType.NONE
  octane.file.createDirectory(op.path:match("^(.*)[/\\]") or ".")
  local st = octane.render.getRenderResultStatistics()
  local isExr = op.fmt == "exr16" or op.fmt == "exr32"
  local ok, res
  if op.layers == "MultiLayer" and isExr and not S.offline then
    -- the plugin's "Save Layers: Multi-Layer": every pass in the one EXR
    -- (linear, as Octane writes passes; compression is Octane's own, ZIP)
    ok, res = OFF.save(op.path, op.fmt == "exr16" and octane.imageSaveType.EXR_16_LINEAR or nil)
    if not ok then logError("multi-layer EXR: " .. tostring(res)) end
  else
    local dwa = isExr and (op.compression == "DWAA" or op.compression == "DWAB") and op.dwa
    if dwa then
      -- DWA: the compression level after the type (falls back without it)
      ok, res = pcall(octane.render.saveImage3, op.path, fmt, colorProps(op), premult, options, dwa)
      if not ok then ok, res = pcall(octane.render.saveImage3, op.path, fmt, colorProps(op), premult, options) end
    else
      ok, res = pcall(octane.render.saveImage3, op.path, fmt, colorProps(op), premult, options)
    end
  end
  local saved = ok and res
  if not saved then logError("save image: " .. tostring(res)) end
  local base = op.path:gsub("%.[^%./\\]+$", "")
  local discrete = nil
  if saved and op.layers == "DiscreteFiles" and not S.offline then
    -- "Multi-Layer Discrete Files": one file per render pass beside the image,
    -- <name>_<pass>.<ext> (the beauty is the image itself)
    local dir, stem = base:match("^(.*)[/\\]([^/\\]+)$")
    local ex = {}
    for _, p in ipairs(OFF.passes()) do
      if p.renderPassId ~= 0 then
        ex[#ex + 1] = { renderPassId = p.renderPassId, exportName = stem .. "_" .. p.exportName:gsub("[^%w%-_]", "_") }
      end
    end
    if #ex > 0 then
      local okP, errP = pcall(octane.render.saveRenderPasses3, dir, ex, fmt, {})
      if not okP or errP == false then logError("render passes: " .. tostring(errP))
      else
        -- 0.8.37: which file holds which pass (the kit sorts them into
        -- one folder per pass, for After Effects)
        discrete = {}
        local ext = op.path:match("(%.[^%./\\]+)$") or ""
        for _, e in ipairs(ex) do
          discrete[#discrete + 1] = { id = e.renderPassId, path = dir .. "/" .. e.exportName .. ext }
        end
      end
    end
  end
  if saved and op.deep then
    -- the plugin's "Save Deep": a deep EXR beside the image, when the
    -- kernel renders deep data (oc_deepEnable)
    local okC, can = pcall(octane.render.canSaveDeepImage)
    if okC and can then
      local okD, errD = pcall(octane.render.saveDeepImage, base .. "_deep.exr")
      if not okD or errD == false then logError("deep image: " .. tostring(errD)) end
    else
      logError("deep image: the render has no deep data (turn on Deep Image in the kernel)")
    end
  end
  local multi = nil
  if op.multiExr and not S.offline then
    local okM, names = OFF.save(op.multiExr)
    multi = { path = op.multiExr, ok = okM, error = (not okM) and names or nil }
    if not okM then logError("multi-layer EXR: " .. tostring(names)) end
  end
  writeAtomic(OUT .. "/saved.json", octane.json.encode{
    id = op.id, path = op.path, ok = saved and true or false, error = (not ok) and tostring(res) or nil,
    multiExr = multi, passFiles = discrete,
    spp = st.beautySamplesPerPixel, maxSpp = st.beautyMaxSamplesPerPixel, time = os.time() })
end

function OPS.saveimage(op)
  if op.when == "done" then
    -- 0.8.29: the level before the scene changes, not the level
    -- when this op arrives: a save in its own batch after the change saw
    -- the old frame's sample count and saved the cleared image (soak run
    -- 9, black after 2 s when the environment type changed)
    -- (no change since the last save: nothing to wait for)
    local cur = octane.render.getRenderResultStatistics().changeLevel
    op.level = S.levelBeforeChange and math.min(cur, S.levelBeforeChange) or -1
    -- 0.8.42: something changed, so the image must be seen rendering again
    -- before it is saved. A finished image whose resolution then changed
    -- kept reporting its old, full sample count and the first frame of an
    -- animation render was saved black (kit issue #37)
    op.fresh = S.levelBeforeChange == nil
    S.levelBeforeChange = nil
    op.at = now()
    S.pendingSave = op
  else
    -- 0.8.51: "now" with the id of a save that waits replaces it (a render
    -- finished early), "never" only takes it back (one cancelled)
    if S.pendingSave and S.pendingSave.id == op.id then S.pendingSave = nil end
    if op.when ~= "never" then doSave(op) end
  end
end

-- The changes since the last save, once the image has rendered them to the
-- end, no longer count: a later save need not wait for them (0.8.42; a level
-- left from long ago let the first frame of an animation render save black)
local function settleChanges()
  if not S.levelBeforeChange then return end
  local st = octane.render.getRenderResultStatistics()
  local max = st.beautyMaxSamplesPerPixel or 0
  if not st.hasPendingUpdates and st.changeLevel > S.levelBeforeChange and max > 0
      and (st.beautySamplesPerPixel or 0) >= max then
    S.levelBeforeChange = nil
  end
end

-- The wanted shutter alignment of a new Animation node (OPS.motionblur).
local ALIGN_AFTER_MS = 300
local function alignLater()
  local a = S.alignLater
  if not a or now() - a.at < ALIGN_AFTER_MS then return end
  S.alignLater = nil
  local an = find(PFX .. "Animation")
  if an then setPin(an, "shutterAlignment", a.value) end
end

local function pendingSave()
  local op = S.pendingSave
  if not op then
    -- not in the same step as a batch: its changes haven't reached the image
    if not S.batchJustIn then settleChanges() end
    return
  end
  local st = octane.render.getRenderResultStatistics()
  local max = st.beautyMaxSamplesPerPixel or 0
  if st.hasPendingUpdates or (max > 0 and (st.beautySamplesPerPixel or 0) < max) then
    op.fresh = true
  end
  if st.hasPendingUpdates then return end
  -- the new state must have reached the image (or nothing changed at all)
  if st.changeLevel <= op.level and now() - op.at < 10000 then return end
  if not op.fresh and now() - op.at < 10000 then return end
  if max > 0 and (st.beautySamplesPerPixel or 0) < max then return end
  S.pendingSave = nil
  doSave(op)
end

-- ---------------------------------------------------------------- render + image

-- Renders cannot be started from inside a scripted graph. OperandiLiveBridge_start.lua
-- starts the render once; afterwards Octane keeps rendering our render target
-- and picks up every change by itself. Here we only check that it still does.
local function ensureRendering()
  local active = octane.render.getRenderTargetNode()
  S.started = active ~= nil and NAMED(active, PFX .. "Render Target")
  S.activeTarget = active and active.name or nil
end

-- After a change Octane clears the render buffer at once but keeps reporting
-- the old sample count until the first new sample is in, about 90 ms later;
-- that is also when changeLevel goes up. An image saved in between is empty
-- (black in Modo). So after every batch we hold the last image until
-- changeLevel has moved on.
-- the frame for Modo as the Octane viewport shows it: with the imager's OCIO
-- view and look when it has one, else sRGB
FRAME_COLOR = { type = octane.outputColorSpaceType.USE_IMAGER_SETTINGS, colorSpace = octane.namedColorSpace.SRGB }

-- Render statistics for the Render View: time, speed, memory per device,
-- geometry and version. Memory and geometry are asked at most once a second,
-- the system info once.
local function renderStats(st)
  local t = now()
  if not S.sysInfo then
    local ok, si = pcall(octane.apiinfo.getSystemInfo)
    S.sysInfo = ok and si or {}
  end
  if not S.statsCache or t - (S.statsAt or 0) > 1000 then
    local devices = {}
    local okN, n = pcall(octane.render.getDeviceCount)
    for i = 1, (okN and n or 0) do
      local okP, p = pcall(octane.render.getDeviceProperties, i)
      local okM, m = pcall(octane.render.getMemoryUsage, i)
      if okP and p and p.usedForRendering ~= false then
        devices[#devices + 1] = {
          name = p.name, used = okM and m and m.usedMemory or nil, total = okM and m and m.totalMemory or nil,
          outOfCore = okM and m and m.outOfCoreMemory or nil,
          textures = p.imageTexturesSize, geometry = p.geometryDataSize, film = p.filmSize,
        }
      end
    end
    local okG, g = pcall(octane.render.getGeometryStatistics)
    g = okG and g or {}
    -- Octane X 2027.1 Beta 1 reports the triangle count under the
    -- displacement and hair fields and 0 under triangleCount
    local tris = (g.triangleCount or 0) > 0 and g.triangleCount or (g.displTriangleCount or 0)
    S.statsCache = { devices = devices, triangles = tris, meshes = g.meshCount, lights = g.analyticLightCount,
                     emitters = g.emittingInstanceCount }
    S.statsAt = t
  end
  local c = S.statsCache
  return {
    renderTime = st.renderTime, estimatedTime = st.estimatedRenderTime, samplesPerSecond = st.beautySamplesPerSecond,
    devices = c.devices, triangles = c.triangles, meshes = c.meshes, lights = c.lights, emitters = c.emitters,
    octane = S.sysInfo.octaneVersionName or S.sysInfo.octaneVersion, cpu = S.sysInfo.cpuModel, os = S.sysInfo.os,
  }
end

-- The frame as a BMP: Octane's render buffer (8-bit RGBA, the bottom row
-- first) written as it is behind a BITMAPV4 header whose channel masks say
-- that byte order. Measured on an M1 Max, Octane 2027.1: 1 ms at 960 x 540,
-- 2 ms at 1920 x 1080, 9 ms at 3840 x 2160, where saveImage3's PNG took 80
-- ms, 260 ms and about 1 s. Needs Octane's ffi module to read the buffer;
-- returns nil when anything is missing (the PNG path then runs), "black"
-- for a buffer a first sample hasn't reached yet, else true. A field of
-- SVC, not a local: the main chunk is at Lua's limit of 200 locals.
function SVC.saveFrameBmp(st, path)
  if SVC.ffi == nil then
    local ok, mod = pcall(require, "ffi")
    SVC.ffi = ok and mod or false
  end
  local ffi = SVC.ffi
  if not ffi or not octane.render.grabRenderResult then return nil end
  local ok, results = pcall(octane.render.grabRenderResult)
  if not ok or type(results) ~= "table" or #results == 0 then return nil end
  local want = S.displayPass or 0
  local res
  for _, r in ipairs(results) do
    if (r.renderPassId or 0) == want then res = r; break end
  end
  res = res or (#results == 1 and want == 0 and results[1]) or nil
  local img = res and res.image
  if not img then return nil end
  local okp, props = pcall(img.getProperties, img)
  if not okp or props.isHdr or props.bytesPerChannel ~= 1 or props.channelCount ~= 4 then return nil end
  local w, h = props.size[1], props.size[2]
  local okr, raw = pcall(img.getRawPixels, img)
  if not okr or type(raw) ~= "table" or not raw.ptr or raw.length ~= w * h * 4 then return nil end
  local p = ffi.cast("const uint8_t*", raw.ptr)
  -- a first sample not yet in the buffer reads as all black: 64 pixels
  -- spread over the picture tell
  local lit = false
  for i = 0, 63 do
    local at = math.floor(i * (w * h - 1) / 63) * 4
    if p[at] ~= 0 or p[at + 1] ~= 0 or p[at + 2] ~= 0 then lit = true; break end
  end
  if not lit and (S.blackTries or 0) < 8 then
    S.blackTries = (S.blackTries or 0) + 1
    return "black"
  end
  local data = ffi.string(p, raw.length)
  local okShared, shared = pcall(SVC.writeShared, data, w, h, OUT .. "/frame.shm")
  if okShared and shared and SVC.skipBmp(st) then
    S.blackTries = 0
    return true
  end
  local head = string.pack("<c2I4I2I2I4", "BM", 122 + raw.length, 0, 0, 122)
    .. string.pack("<I4i4i4I2I2I4I4i4i4I4I4", 108, w, h, 1, 32, 3, raw.length, 2835, 2835, 0, 0)
    .. string.pack("<I4I4I4I4I4", 0xFF, 0xFF00, 0xFF0000, 0xFF000000, 0x73524742)
    .. string.rep("\0", 48)
  local tmp = path .. ".tmp"
  local f = io.open(tmp, "wb")
  if not f then return nil end
  f:write(head, data)
  f:close()
  if not replaceFile(tmp, path) then return nil end
  S.bmpAt = now()
  S.blackTries = 0
  return true
end

-- Whether this frame needs no BMP: the kit's view shows the shared frame it
-- just went into. The BMP stays as what the view falls back to and what the
-- white balance pick reads, so one is written once the picture has rested
-- for a second, every 5 s after that, and for the finished render.
function SVC.skipBmp(st)
  if not S.sharedView or not S.bmpAt then return false end
  if (st.beautySamplesPerPixel or 0) >= (st.beautyMaxSamplesPerPixel or math.huge) then return false end
  local t, moved = now(), S.restartAt or 0
  return t - moved < 1000 or (S.bmpAt > moved + 1000 and t - S.bmpAt < 5000)
end

-- The frame shared through memory (Operandi's kit view `shared`): out/
-- frame.shm in Operandi's shared-frame format (its docs/KITS.md, "Shared
-- frames"): two slots, so the view always reads a finished frame.
-- Operandi maps the file; here it is written in place with Lua's own io,
-- which lands in the same pages of the system's file cache Operandi's
-- mapping shows, so a frame never waits for the disk (the system writes
-- the latest state back now and then, not every frame). No C calls: an
-- mmap through Octane's ffi took Octane down twice (2026-12-17).
SVC.SHM_HEADER, SVC.SHM_SLOT_HEADER = 64, 32
function SVC.shmOpen(path, capacity)
  local total = SVC.SHM_HEADER + 2 * (SVC.SHM_SLOT_HEADER + capacity)
  -- a new file of the full size, renamed over the old one: a reader's
  -- mapping of the old file keeps its pages (never shortened in place)
  local tmp = path .. ".new"
  local f = io.open(tmp, "wb")
  if not f then return nil end
  f:write("OPKF", string.pack("<I4I8I4I4I8", 1, 0, 0, 0, capacity), string.rep("\0", 32))
  f:seek("set", total - 1); f:write("\0"); f:close()
  if not replaceFile(tmp, path) then os.remove(tmp); return nil end
  local fh = io.open(path, "r+b")
  if not fh then return nil end
  fh:setvbuf("no")
  return { file = fh, capacity = capacity, seq = 0, slot = 1 }
end

-- `data`: the frame's RGBA bytes, rows bottom first, as a Lua string.
function SVC.writeShared(data, w, h, path)
  local m = SVC.shm
  -- someone removed the file: writing on would go where no view looks
  local there = m and io.open(path, "rb")
  if there then there:close() end
  if not m or not there or m.capacity < #data then
    if m then m.file:close() end
    SVC.shm = SVC.shmOpen(path, #data)
    m = SVC.shm
    if not m then return false end
  end
  local slot = 1 - m.slot
  local start = SVC.SHM_HEADER + slot * (SVC.SHM_SLOT_HEADER + m.capacity)
  local seq = m.seq + 1
  local f = m.file
  -- pixels, then the slot's header, then the header names the slot
  if not (f:seek("set", start + SVC.SHM_SLOT_HEADER) and f:write(data)
      and f:seek("set", start) and f:write(string.pack("<I4I4I4I4I8", w, h, 1, 0, seq))
      and f:seek("set", 8) and f:write(string.pack("<I8I4", seq, slot))) then
    f:close(); SVC.shm = nil
    return false
  end
  f:flush()
  m.slot, m.seq = slot, seq
  return true
end

local function saveFrame()
  local st = octane.render.getRenderResultStatistics()
  local spp = st.beautySamplesPerPixel or 0
  if spp <= 0 then return end
  if (st.subsampleMode or 1) > 1 then return end    -- a sub-sampled pass saves as black
  local t = now()
  if S.waitLevel then
    if st.changeLevel == S.waitLevel and t - S.waitSince < 3000 then return end
    -- Octane reports the first new sample a moment before the image buffer
    -- holds all of it; a frame saved then is black or half black. So the
    -- first sample is only noted, and the image is saved on a later tick.
    if not S.seenAt then S.seenAt = t; return end
    if t - S.seenAt < 20 and t - S.waitSince < 3000 then return end
    -- the buffer a change just cleared isn't ready yet either
    if S.restartAt and t - S.restartAt < 30 then return end
    S.waitLevel = nil
    S.seenAt = nil
    S.lastSaveSpp = -1
    S.lastSave = 0
  end
  -- New samples go out as they come while they still change the picture, but
  -- saving takes at most about a quarter of the time (8K: 40 ms a frame). A
  -- PNG (no buffer to read, or before / after) keeps the slower steps.
  local interval = spp < 16 and 120 or (spp < 256 and 400 or 1500)
  if S.fastSave and spp < 256 then
    interval = math.max(spp < 16 and 33 or 100, 3 * (S.saveMs or 0))
  end
  if S.postDirty and not S.waitLevel then
    -- a compositing change: the same samples, composited anew; one tick for
    -- Octane to redo the output AOVs, then save at once (at most ~15 per s)
    if t - S.postDirty < 25 or t - (S.lastSave or 0) < 60 then return end
  else
    if spp == S.lastSaveSpp then return end
    if spp > S.lastSaveSpp and t - S.lastSave < interval then return end
  end
  -- the frame is the displayed pass: only when that is the pass Modo shows
  if not ensureDisplay() then return end
  -- before / after (S.ab) still goes the PNG way: frame_b is Modo's
  local fast = not S.ab and SVC.saveFrameBmp(st, OUT .. "/frame.bmp")
  if fast == "black" then return end
  S.fastSave = fast and true or false
  S.saveMs = now() - t
  local tmpPath = OUT .. "/frame_tmp.png"
  if fast or octane.render.saveImage3(tmpPath, octane.imageSaveFormat.PNG_8, FRAME_COLOR) then
    -- A first sample that has not reached the image buffer yet saves as an
    -- all-black image, which compresses to a tiny PNG. Such a frame is not
    -- shown; the next tick tries again (a scene that really is black gets
    -- through after a few tries).
    local size = fast and 0 or (octane.file.getFileSize(tmpPath) or 0)
    local w = st.size[1]
    if fast then
      -- written and checked for black by saveFrameBmp
    elseif S.goodSize and S.goodWidth == w and size < S.goodSize * 0.06 and (S.blackTries or 0) < 8 then
      S.blackTries = (S.blackTries or 0) + 1
      return
    end
    S.blackTries = 0
    if not fast then
      if size >= (S.goodSize or 0) * 0.06 or S.goodWidth ~= w then S.goodSize = size; S.goodWidth = w end
      replaceFile(tmpPath, OUT .. "/frame.png")
    end
    S.frame = S.frame + 1
    S.lastSave = t
    if S.owedAt then
      S.firstMs = t - S.owedAt
      S.owedAt = nil
    end
    S.postDirty = nil
    -- before / after in the Render View: the B pass as well, in the same tick
    -- (the display is switched and put back before Octane draws again)
    local shown = S.displayPass or 0
    if S.ab and S.ab.id ~= shown and pcall(octane.render.setDisplayRenderPassId, S.ab.id) then
      local tmpB = OUT .. "/frame_b_tmp.png"
      if octane.render.saveImage3(tmpB, octane.imageSaveFormat.PNG_8, FRAME_COLOR) then
        replaceFile(tmpB, OUT .. "/frame_b.png")
      end
      ensureDisplay()
    elseif S.ab and S.ab.id == shown then
      -- the same pass on both sides
      local f = io.open(OUT .. "/frame.png", "rb")
      local data = f and f:read("*a"); if f then f:close() end
      if data then writeAtomic(OUT .. "/frame_b.png", data) end
    end
    S.lastSaveSpp = spp
    S.frameGen = S.gen
    writeAtomic(OUT .. "/status.json", octane.json.encode{
      version = SVC.VERSION, gen = S.gen, frame = S.frame, frameGen = S.frameGen, spp = spp,
      maxSpp = st.beautyMaxSamplesPerPixel, state = st.renderState,
      width = st.size[1], height = st.size[2], t = t, errors = S.errors,
      paused = octane.render.isPaused(), active = S.started, target = S.activeTarget,
      offline = S.offline and S.offline.file or nil, realtime = S.realtime or false,
      boot = S.boot, stats = renderStats(st),
    })
  end
end

local function writeStatus()
  local st = octane.render.getRenderResultStatistics()
  writeAtomic(OUT .. "/status.json", octane.json.encode{
    version = SVC.VERSION, gen = S.gen, frame = S.frame, frameGen = S.frameGen or 0,
    spp = st.beautySamplesPerPixel,
    maxSpp = st.beautyMaxSamplesPerPixel, state = st.renderState,
    width = st.size[1], height = st.size[2], t = now(), errors = S.errors,
    paused = octane.render.isPaused(), active = S.started, target = S.activeTarget,
      offline = S.offline and S.offline.file or nil, offlineRewired = S.offlineRewired,
    boot = _G.__qkLiveBridgeInstance, stats = renderStats(st), realtime = S.realtime or false,
  })
end

-- ---------------------------------------------------------------- loop

-- Ops that change only what is done with the finished samples (compositing,
-- which pass is shown, thumbnails): Octane does not restart the render, so
-- the frame for Modo is saved right away instead of waiting for a new sample.
-- "comps" restarts only when the comps read other AOVs (COMP.apply sets
-- S.compsRestart).
POST_ONLY = { dumppin = true, comps = true, comppin = true, display = true, thumbs = true, labels = true, abview = true }

-- Ops of a drag: what moves, sent again and again.
SVC.MOVES = { camera = true, settings = true, xform = true, lights = true, proxyinputs = true }

-- True while the frame of the last move is still to come. The next batch
-- then stays in the inbox: the kit sends the next move only once this one is
-- acknowledged, so moves come as fast as Octane makes pictures of them and
-- each gets its picture. Taking it at once restarted the render before it
-- had anything to show, and setting a pin waited for the samples under way
-- (up to 0.7 s, 2026-12-18). Not for longer than three times the last wait
-- (0.25 to 1.5 s): a move that changes nothing has no frame to come.
function SVC.frameOwed()
  if not S.owedAt then return false end
  local limit = math.min(1500, math.max(250, 3 * (S.firstMs or 100)))
  if now() - S.owedAt > limit or octane.render.isPaused() or S.offline then
    S.firstMs = math.min(500, 1.5 * (S.firstMs or 100))
    S.owedAt = nil
    return false
  end
  return true
end

local function processInbox()
  local ok, files = pcall(octane.file.listDirectory, INBOX, true, false, false, false)
  if not ok or not files or #files == 0 then return false end
  table.sort(files)
  local changed, restart = false, false
  S.onlyMoves = true
  -- a long batch keeps the heartbeat from being written; "busy" tells Modo
  -- that the service is working, not gone
  writeAtomic(OUT .. "/busy", tostring(now()))
  for _, path in ipairs(files) do
    if path:sub(-5) == ".json" then
      local text = readFile(path)
      os.remove(path)
      local okD, batch = pcall(octane.json.decode, text or "")
      if okD and type(batch) == "table" then
        for _, op in ipairs(batch.ops or {}) do
          local fn = OPS[op.op]
          if not SVC.MOVES[op.op] then S.onlyMoves = false end
          if fn then
            journal("start " .. tostring(op.op) .. " " .. tostring(op.tag or op.kind or (op.items and #op.items) or ""))
            local opStart = now()
            -- the image's state before the first scene change since the
            -- last save, for a save that waits for it (OPS.saveimage)
            if op.op ~= "saveimage" and not POST_ONLY[op.op] and not S.levelBeforeChange then
              S.levelBeforeChange = octane.render.getRenderResultStatistics().changeLevel
            end
            S.compsRestart = false
            local okOp, err = pcall(fn, op)
            if not POST_ONLY[op.op] or S.compsRestart then restart = true end
            if not NOT_GEOMETRY[op.op] then S.geoGen = (S.geoGen or 1) + 1; S.geoAt = now(); S.gbufLevel = octane.render.getRenderResultStatistics().changeLevel end
            journal((okOp and "done " or "fail ") .. tostring(op.op) .. string.format(" %.1f ms", now() - opStart))
            if LAYOUT_OPS[op.op] then S.layoutAt = now() end
            if not okOp then logError(op.op .. ": " .. tostring(err)) end
          else
            logError("unknown op " .. tostring(op.op))
          end
        end
        S.gen = math.max(S.gen, batch.gen or 0)
        changed = true
      else
        logError("bad batch " .. path)
      end
    end
  end
  os.remove(OUT .. "/busy")
  return changed, restart
end

local function step(name, fn)
  local ok, err = pcall(fn)
  if not ok then logError(name .. ": " .. tostring(err)) end
  return ok
end

-- Ops that add or remove nodes. Some time after the last of them the scene
-- graph is tidied with Octane's own auto layout (the node editor's unfold),
-- which moves nodes only and does not restart the render.
LAYOUT_OPS = { reset = true, objects = true, scatters = true, material = true, lights = true, pins = true,
               graphpin = true, environment = true, animate = true, motionblur = true }
local LAYOUT_DELAY = 1500

local function tidy()
  if S.layoutAt and now() - S.layoutAt > LAYOUT_DELAY then
    S.layoutAt = nil
    octane.nodegraph.unfold(root(), false)
  end
end

local INSTANCE = tostring(os.clock()) .. tostring({})

local function tick()
  -- A modal dialog in Octane (a missing file, say) lets the event loop run
  -- inside a tick. The busy flag is global, so neither this service nor a
  -- newly started one works on the scene until the dialog is closed, and an
  -- instance that has been replaced stops at the next tick.
  if _G.__qkLiveBridgeInstance ~= INSTANCE then return end
  if _G.__qkLiveBridgeBusy then return end
  local began = now()
  if not S.owedAt and began - (S.tickAt or 0) < 20 then return end
  S.tickAt = began
  _G.__qkLiveBridgeBusy = true
  local changed, restart = false, false
  -- a move's frame first, then (in the same tick) the next batch
  if SVC.frameOwed() then
    step("render", ensureRendering)
    if S.started then step("frame", saveFrame) end
  end
  local owed = S.owedAt ~= nil
  -- The start script starts the render and waits for its first sample;
  -- events (this timer) run meanwhile. Ops that rewire the render target in
  -- that moment (offline after a restart, with Modo's batches already in
  -- the inbox) left a windowless Octane stuck at its first sample. So the
  -- inbox waits until the render has a sample (at most 10 s).
  if not S.renderReady then
    local okS, st0 = pcall(octane.render.getRenderResultStatistics)
    local spp0 = okS and st0 and st0.beautySamplesPerPixel or 0
    if spp0 > 0 and not S.firstSampleAt then S.firstSampleAt = now() end
    if (S.firstSampleAt and now() - S.firstSampleAt > 300) or now() - (S.initAt or 0) > 10000 then
      S.renderReady = true
      journal(string.format("render ready after %.0f ms", now() - (S.initAt or 0)))
    end
  end
  if S.renderReady and not owed then step("inbox", function() changed, restart = processInbox() end) end
  if changed then
    step("names", function()
      local t0 = now()
      local n = S.namesFull and -1 or #(S.newNames or {})
      applyNames()
      if n ~= 0 then journal(string.format("names %s %.1f ms", n < 0 and "all" or n, now() - t0)) end
    end)
    if S.offline then step("offline", OFFLINE_CHECK) end
    step("update", octane.changemanager.update)
    if restart and S.offline and not S.offlineHold then
      -- offline the scene is empty: a time, camera or object change renders
      -- nothing new (changeLevel may not move), so the frame is saved like a
      -- compositing change instead of waiting up to 3 s
      restart = false
    end
    S.offlineHold = nil
    if restart then
      step("hold", function()
        -- 0.8.35: while changes keep coming (a drag sends one every tick)
        -- the first change's wait stands, so a frame goes out as soon as
        -- Octane has rendered anything since; re-arming it on every batch
        -- held the picture until the mouse was let go
        if not S.waitLevel then
          S.waitLevel = octane.render.getRenderResultStatistics().changeLevel
          S.waitSince = now()
          S.seenAt = nil
        end
        S.restartAt = now()
        S.owedAt = S.onlyMoves and S.started and S.restartAt or nil
      end)
    else
      S.postDirty = S.postDirty or now()
    end
  end
  if not owed then
    step("render", ensureRendering)
    if changed then step("status", writeStatus) end
    if S.started then step("frame", saveFrame) end
    if not changed then step("gbuffer", saveGbuffer) end
    if not changed and not S.postDirty then step("thumbs", thumbStep) end
    step("align", alignLater)
    S.batchJustIn = changed
    step("save", pendingSave)
    if not changed then step("layout", tidy) end
  end
  local t = now()
  if t - (S.lastBeat or 0) > 1000 then
    S.lastBeat = t
    -- Modo asks a headless Octane to quit by writing the file "quit"
    -- (the start script's loop removes the file; it runs in a Lua state of
    -- its own, so the flag here only helps where the state is shared)
    local q = io.open(DIR .. "/quit", "rb")
    if q then
      q:close()
      _G.__qkLiveBridgeStay = false
    end
    step("heartbeat", function() writeAtomic(OUT .. "/heartbeat", tostring(t)) end)
    if S.aovListAgain and t > S.aovListAgain then
      S.aovListAgain = nil
      step("aovlist", writeAovList)
    end
    if S.displayWanted then step("display", COMP.showWanted) end
  end
  _G.__qkLiveBridgeBusy = false
end

-- ---------------------------------------------------------------- scripted graph entry points

function SVC.onInit(self, graph)
  octane.file.createDirectory(DIR)
  octane.file.createDirectory(INBOX)
  octane.file.createDirectory(OUT)
  octane.file.createDirectory(DIR .. "/meshes")
  if _G.__qkLiveBridgeTimer then pcall(octane.timer.stop, _G.__qkLiveBridgeTimer) end
  _G.__qkLiveBridgeInstance = INSTANCE
  S.boot = INSTANCE
  S.initAt = now()
  _G.__qkLiveBridgeTimer = octane.timer.create(TICK, tick)
  SVC.timer = _G.__qkLiveBridgeTimer
  pcall(loadNames)
  S.namesFull = true
  pcall(renderTarget)
  pcall(writeStatus)
end

function SVC.onEvaluate(self, graph) return false end

return SVC
