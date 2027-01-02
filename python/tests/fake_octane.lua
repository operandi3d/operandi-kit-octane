-- SPDX-License-Identifier: GPL-3.0-or-later
-- Copyright (c) 2026 Leonard Billeke
-- Additional permission (GPL section 7): see LICENSE-EXCEPTION.
-- As much of Octane's Lua API as the proxy ops of the service use, for
-- test_proxy_service.py: graphs, nodes, pins and linkers. It holds to
-- Octane's rule that nodes connect within one graph only; a nested graph's
-- linkers belong to the graph around it on their outer side.
local serial = 0
local function id() serial = serial + 1; return serial end
FILES = {}              -- path -> function(graph) that fills it
WRITTEN = {}            -- path -> text
IMPORTS = 0

local PT = { "MATERIAL", "TEXTURE", "FLOAT", "INT", "BOOL", "GEOMETRY", "TRANSFORM", "CAMERA", "FILM_SETTINGS",
             "KERNEL", "ENVIRONMENT", "IMAGER", "POSTPROCESSING", "RENDER_PASSES", "RENDER_LAYER",
             "ANIMATION_SETTINGS", "RENDERTARGET", "OUTPUT_AOV_GROUP", "PROJECTION", "MEDIUM", "EMISSION",
             "OBJECTLAYER", "RULE", "RULES" }
octane = { GT_STANDARD = "graph", GT_GEOMETRYARCHIVE = "archive", A_VALUE = "value", A_FILENAME = "file",
           A_PIN_COUNT = "count", A_RULE_COUNT = "count", A_TRANSFORMS = "transforms", A_TRANSFORM = "matrix", A_USER_INSTANCE_IDS = "ids",
           P_TRANSFORM = "transform", P_GEOMETRY = "geometry" }
for i, k in ipairs(PT) do octane["PT_" .. k] = i end

-- node type -> output pin type, pins
local TYPES = {
  NT_IN_MATERIAL = { "MATERIAL", { { "input", "MATERIAL" } }, linker = "in" },
  NT_IN_TEXTURE = { "TEXTURE", { { "input", "TEXTURE" } }, linker = "in" },
  NT_IN_FLOAT = { "FLOAT", { { "input", "FLOAT" } }, linker = "in" },
  NT_IN_BOOL = { "BOOL", { { "input", "BOOL" } }, linker = "in" },
  NT_IN_TRANSFORM = { "TRANSFORM", { { "input", "TRANSFORM" } }, linker = "in" },
  NT_IN_PROJECTION = { "PROJECTION", { { "input", "PROJECTION" } }, linker = "in" },
  NT_IN_MEDIUM = { "MEDIUM", { { "input", "MEDIUM" } }, linker = "in" },
  NT_IN_EMISSION = { "EMISSION", { { "input", "EMISSION" } }, linker = "in" },
  NT_IN_GEOMETRY = { "GEOMETRY", { { "input", "GEOMETRY" } }, linker = "in" },
  NT_PROJ_UVW = { "PROJECTION", {} }, NT_PROJ_BOX = { "PROJECTION", { { "transform", "TRANSFORM" } } },
  NT_MEDIUM = { "MEDIUM", {} },
  NT_EMIS_TEXTURE = { "EMISSION", { { "surfaceBrightness", "BOOL" }, { "doubleSided", "BOOL" }, { "power", "FLOAT" },
                                    { "samplingRate", "FLOAT" }, { "lightPassId", "INT" }, { "castShadows", "BOOL" },
                                    { "efficiency or texture", "TEXTURE" } } },
  NT_LIGHT_ANALYTIC = { "GEOMETRY", { { "transform", "TRANSFORM" }, { "emission", "EMISSION" }, { "objectLayer", "OBJECTLAYER" },
                                      { "analyticLightType", "INT" }, { "quadAnalyticLightSize", "FLOAT" },
                                      { "analyticLightSpreadAngle", "FLOAT" }, { "analyticLightSpreadCutoffHardness", "FLOAT" },
                                      { "analyticLightFalloffRadius", "FLOAT" }, { "normalize", "BOOL" } } },
  NT_OBJECTLAYER = { "OBJECTLAYER", { { "general_visibility", "FLOAT" }, { "camera_visibility", "BOOL" },
                                      { "shadow_visibility", "BOOL" }, { "dirtVisibility", "BOOL" },
                                      { "curvatureVisibility", "BOOL" }, { "roundEdgesVisibility", "BOOL" },
                                      { "layerId", "INT" }, { "bakingGroupId", "INT" }, { "randomSeed", "INT" },
                                      { "customAov", "INT" }, { "customAovChannel", "INT" },
                                      { "lightPassMask", "INT" }, { "traceSets", "TEXTURE" },
                                      { "traceSetVisibilityRules", "RULES" }, { "objectColor", "TEXTURE" } } },
  NT_TRACE_SET_VISIBILITY_RULE_GROUP = { "RULES", {}, counted = "RULE" },
  NT_TRACE_SET_VISIBILITY_RULE = { "RULE", { { "exclude", "TEXTURE" }, { "applyToBounceTypes", "INT" } } },
  NT_OBJECTLAYER_MAP = { "GEOMETRY", { { "geometry", "GEOMETRY" }, { "objectLayer1", "OBJECTLAYER" } } },
  NT_TRANSFORM_VALUE = { "TRANSFORM", {} },
  NT_TRANSFORM_3D = { "TRANSFORM", { { "translation", "FLOAT" }, { "rotation", "FLOAT" }, { "scale", "FLOAT" } } },
  NT_OUT_GEOMETRY = { "GEOMETRY", { { "input", "GEOMETRY" } }, linker = "out" },
  NT_MAT_UNIVERSAL = { "MATERIAL", { { "albedo", "TEXTURE" }, { "roughness", "TEXTURE" }, { "emission", "EMISSION" }, { "medium", "MEDIUM" },
                                     { "transmission", "TEXTURE" }, { "bump", "TEXTURE" }, { "normal", "TEXTURE" } } },
  NT_MAT_DIFFUSE = { "MATERIAL", { { "diffuse", "TEXTURE" } } },
  NT_TEX_RGB = { "TEXTURE", {} }, NT_TEX_FLOAT = { "TEXTURE", {} }, NT_TEX_IMAGE = { "TEXTURE", { { "transform", "TRANSFORM" } } },
  NT_FLOAT = { "FLOAT", {} }, NT_INT = { "INT", {} }, NT_BOOL = { "BOOL", {} }, NT_TRANSFORM = { "TRANSFORM", {} },
  NT_GEO_MESH = { "GEOMETRY", { { "Paint", "MATERIAL" } } },
  NT_GEO_GROUP = { "GEOMETRY", {} }, NT_GEO_SCATTER = { "GEOMETRY", { { "geometry", "GEOMETRY" } } },
  NT_GEO_PLACEMENT = { "GEOMETRY", { { "transform", "TRANSFORM" }, { "geometry", "GEOMETRY" } } },
}
local byType = {}
for k, _ in pairs(TYPES) do octane[k] = k; byType[k] = TYPES[k] end
-- every other constant: a value of its own that no node has
setmetatable(octane, { __index = function(_, k)
  if type(k) == "string" and k:match("^%u+_") then return "?" .. k end
  -- a table of constants (outputColorSpaceType and the like)
  return setmetatable({}, { __index = function(_, c) return "?" .. tostring(k) .. "." .. tostring(c) end })
end })

local Item = {}
Item.__index = Item
local function gone(n) assert(not n.dead, "a deleted item was touched: " .. tostring(n.name)) end

-- the graph a node's inputs, or its output, connect in
local function inner(n) return n.linker == "in" and n.graph.graph or n.graph end
local function outer(n) return n.linker == "out" and n.graph.graph or n.graph end

function Item:getProperties()
  gone(self)
  return { id = self.id, name = self.name, type = self.type, isGraph = self.isGraph or false, isNode = not self.isGraph,
           isLinker = self.linker ~= nil, outputType = self.out and octane["PT_" .. self.out], pinOwned = self.owner ~= nil }
end
function Item:updateProperties(p) gone(self); self.name = p.name or self.name end
function Item:getOwnedItems() gone(self); local o = {}; for i, x in ipairs(self.items) do o[i] = x end; return o end
function Item:findItemsByName(name, deep)
  local o = {}
  for _, x in ipairs(self.items) do
    if x.name == name then o[#o + 1] = x end
    if deep then for _, y in ipairs(x:findItemsByName(name, true)) do o[#o + 1] = y end end
  end
  return o
end
local function linkers(g, way)
  local o = {}
  for _, x in ipairs(g.items) do if x.linker == way then o[#o + 1] = x end end
  return o
end
function Item:getInputNodes() assert(self.isGraph); return linkers(self, "in") end
function Item:getOutputNodes() assert(self.isGraph); return linkers(self, "out") end
function Item:getPinCount() gone(self); return #self.pins end
function Item:getPinInfoIx(i) return { name = self.pins[i][1], type = octane["PT_" .. self.pins[i][2]] } end
function Item:getInputNodeIx(i) gone(self); return self.links[i] end
Item.getConnectedNodeIx = Item.getInputNodeIx
function Item:index(name)
  for i, p in ipairs(self.pins) do if p[1] == name then return i end end
  error("no pin " .. name)
end
function Item:getInputNode(name) return self:getInputNodeIx(self:index(name)) end
function Item:disconnectIx(i)
  local c = self.links[i]
  self.links[i] = nil
  if c and c.owner == self then c.dead = true end
end
function Item:connectToIx(i, src)
  gone(self)
  if not src then return self:disconnectIx(i) end
  gone(src)
  assert(not src.owner, "a node owned by a pin can't be connected elsewhere")
  assert(src.out == self.pins[i][2], "a " .. tostring(src.out) .. " on a " .. self.pins[i][2] .. " pin")
  local from = src.linker == "out" and (src.graph == self.graph and src.graph or outer(src)) or src.graph
  -- an output linker counts inside its own graph's parent; at the top of a
  -- proxy it hands over to the scene
  assert(from == inner(self), "nodes of two graphs: " .. src.name .. " to " .. self.name)
  self:disconnectIx(i)
  self.links[i] = src
end
function Item:connectTo(name, src) return self:connectToIx(self:index(name), src) end
-- a value on a pin is a value node the pin owns
function Item:setPinValueIx(i, v)
  local kind = self.pins[i][2]
  local nt = (kind == "TEXTURE" and (type(v) == "table" and "NT_TEX_RGB" or "NT_TEX_FLOAT"))
    or (kind == "TRANSFORM" and "NT_TRANSFORM_VALUE") or (kind == "BOOL" and "NT_BOOL") or "NT_FLOAT"
  local n = self.links[i]
  assert(not n or n.owner, "a value set on a pin with a node: it never reaches Octane")
  if not n or n.type ~= nt then n = octane.node.create{ type = nt, name = "v", pinOwnerNode = self, pinOwnerIx = i } end
  n.attrs[kind == "TRANSFORM" and "matrix" or "value"] = v
end
function Item:setPinValue(name, v) self:setPinValueIx(self:index(name), v) end
function Item:getPinValue(name)
  local n = self.links[self:index(name)]
  return n and n.attrs.value
end
function Item:setAnimator(a, times, values) self.anim = { attr = a, times = times, values = values } end
function Item:setAttribute(a, v)
  gone(self)
  if a == "value" then
    if self.type == "NT_TEX_FLOAT" then assert(type(v) == "number", "a number")
    elseif self.type == "NT_BOOL" then assert(type(v) == "boolean", "a bool")
    else assert(type(v) == "table" and #v == 3, "three numbers") end
  end
  self.attrs[a] = v
  if a == "count" then
    self.pins = {}
    for i = 1, v do self.pins[i] = { "input" .. i, byType[self.type].counted or "GEOMETRY" } end
  end
end
function Item:getAttribute(a)
  gone(self)
  assert(a ~= "matrix" or self.type == "NT_TRANSFORM_VALUE", "no such attribute")
  return self.attrs[a]
end
function Item:getAnimationTimeSpan() return { 0, 1 } end
function Item:evaluate() end
function Item:clearAnimator() end
function Item:destroy()
  gone(self)
  self.dead = true
  for i, x in ipairs(self.graph and self.graph.items or {}) do if x == self then table.remove(self.graph.items, i); break end end
  local function drop(g)
    for _, x in ipairs(g.items) do
      for i, c in pairs(x.links or {}) do if c == self then x.links[i] = nil end end
      if x.isGraph then drop(x) end
    end
  end
  if self.graph then
    drop(self.graph)
    if self.graph.graph then drop(self.graph.graph) end
  end
  for _, x in ipairs(self.items or {}) do x.dead = true end
end

local function make(p)
  local n = setmetatable({ id = id(), name = p.name or "", type = p.type, items = {}, links = {}, values = {}, attrs = {},
                           pins = {} }, Item)
  local t = byType[p.type]
  if t then
    n.out, n.linker = t[1], t.linker
    for i, x in ipairs(t[2]) do n.pins[i] = x end
  end
  if p.pinOwnerNode then
    n.owner = p.pinOwnerNode
    p.pinOwnerNode:disconnectIx(p.pinOwnerIx)
    p.pinOwnerNode.links[p.pinOwnerIx] = n
  else
    n.graph = p.graphOwner
    if n.graph then n.graph.items[#n.graph.items + 1] = n end
  end
  return n
end

-- the nodes of one graph that feed `x`, x last
local function feeding(x, seen, out)
  if seen[x] then return out end
  seen[x] = true
  for _, s in pairs(x.linker ~= "in" and x.links or {}) do
    if s.owner then
      for _, y in pairs(s.links) do feeding(y, seen, out) end
    else feeding(s, seen, out) end
  end
  if not x.owner then out[#out + 1] = x end
  return out
end

local function copy(list, owner)
  local new, made = {}, {}
  local function one(x, g, pinOwner)
    local c = setmetatable({}, Item)
    for k, v in pairs(x) do c[k] = v end
    c.id, c.graph, c.owner, c.items, c.links, c.values, c.attrs = id(), g, pinOwner, {}, {}, {}, {}
    for k, v in pairs(x.values) do c.values[k] = v end
    for k, v in pairs(x.attrs) do c.attrs[k] = v end
    new[x] = c
    if g then g.items[#g.items + 1] = c end
    for _, y in ipairs(x.items) do one(y, c) end
    return c
  end
  for i, x in ipairs(list) do made[i] = one(x, owner) end
  local function wire(x, c)
    for i, s in pairs(x.links) do
      if s.owner then c.links[i] = one(s, nil, c); wire(s, c.links[i])
      else c.links[i] = new[s] end
    end
  end
  local pairsNow = {}
  for x, c in pairs(new) do pairsNow[#pairsNow + 1] = { x, c } end
  for _, xc in ipairs(pairsNow) do wire(xc[1], xc[2]) end
  return made
end
function Item:copyFrom(list) return copy(list, self) end
-- the item with all that feeds it
function Item:copyItemTree(x)
  gone(x)
  if x.owner then return copy({ x }, self)[1] end
  local list = feeding(x, {}, {})
  return copy(list, self)[#list]
end

octane.node = { create = make }
octane.nodegraph = {
  create = function(p) local g = make(p); g.isGraph = true; return g end,
  createRootGraph = function(name) local g = make{ type = "graph", name = name }; g.isGraph = true; return g end,
  importFromFile = function(g, path) IMPORTS = IMPORTS + 1; FILES[path](g) end,
  exportToFile = function(g, path)
    local kept = copy(g.items, nil)
    FILES[path] = function(to)
      local made = copy(kept, to)
      for _, m in ipairs(made) do m.graph = to end
    end
  end,
  setLinearTimeTransform = function() end, unfold = function() end, updateTime = function() end,
}
local scene = octane.nodegraph.createRootGraph("scene")
octane.project = { getSceneGraph = function() return scene end }
octane.json = { encode = ENCODE, decode = DECODE }
octane.util = { getCurrentMillis = function() return 0 end }
octane.file = {
  getSpecialDirectories = function() return { tempDirectory = TEMP } end,
  getFileSize = function(p) return FILES[p] and 10 or 0 end,
  createDirectory = function() end, listDirectory = function() return {} end,
}
octane.timer = { create = function() end, stop = function() end }
octane.render = { getRenderResultStatistics = function() return { changeLevel = 0 } end }

NODE = make
GRAPH = octane.nodegraph.create
