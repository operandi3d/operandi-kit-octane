-- SPDX-License-Identifier: GPL-3.0-or-later
-- Copyright (c) 2026 Leonard Billeke
-- Additional permission (GPL section 7): see LICENSE-EXCEPTION.
--
-- Operandi Batch: a second Octane, without a window, that renders the jobs
-- the kit queued while the first Octane stays live (Leo, 2026-12-10).
--
--   octane --no-gui --script OperandiBatch.lua -a headless
--
-- The batch folder is <Octane's temp folder>/OperandiLiveBridge/batch:
--   queue.json            {"order": [job ids], "paused": false}   (the kit writes it)
--   jobs/<id>/job.json    {"name", "orbx", "output", "fmt", "samples", "times", "frames", "ready"}
--   jobs/<id>/scene.orbx  the scene as it was when it was added (the live service exports it)
--   jobs/<id>/state.json  {"state", "frame", "frames", "message", "updated"}   (this script)
--   jobs/<id>/stop        the kit asks to stop this job
--   worker.json           {"alive": os.time(), "job": id or nil}           (this script)
--   quit                  the kit asks this Octane to quit
-- Jobs run in queue order; one whose state is done, failed or stopped is skipped.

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
local B = operandiBridgeDir() .. "/batch"
local SAVE = { png8 = "PNG_8", png16 = "PNG_16", exr16 = "EXR_16", exr32 = "EXR_32",
               tiff8 = "TIFF_8", tiff16 = "TIFF_16", jpeg = "JPEG" }
local COLOR = { type = octane.outputColorSpaceType.USE_IMAGER_SETTINGS, colorSpace = octane.namedColorSpace.SRGB }

local function readFile(p)
  local f = io.open(p, "rb"); if not f then return nil end
  local s = f:read("*a"); f:close(); return s
end

local function writeAtomic(p, s)
  local t = p .. ".tmp"
  local f = io.open(t, "wb"); if not f then return false end
  f:write(s); f:close()
  os.remove(p)
  return os.rename(t, p)
end

local function readJson(p)
  local ok, v = pcall(octane.json.decode, readFile(p) or "")
  if ok then return v end
  return nil
end

local function exists(p)
  local f = io.open(p, "rb"); if f then f:close(); return true end
  return false
end

local function jobDir(id) return B .. "/jobs/" .. id end

local function setState(id, state)
  state.updated = os.time()
  writeAtomic(jobDir(id) .. "/state.json", octane.json.encode(state))
end

local function heartbeat(id)
  writeAtomic(B .. "/worker.json", octane.json.encode({ alive = os.time(), job = id }))
end

-- The file for frame n: a run of # takes the number, zero-padded to its length.
local function framePath(pattern, n)
  local s, e = nil, nil
  local i = 1
  while true do
    local a, b = pattern:find("#+", i)
    if not a then break end
    s, e, i = a, b, b + 1
  end
  if not s then return pattern end
  return pattern:sub(1, s - 1) .. string.format("%0" .. (e - s + 1) .. "d", n) .. pattern:sub(e + 1)
end

local function renderTarget()
  local root = octane.project.getSceneGraph()
  local found = root:findNodes(octane.NT_RENDERTARGET, true)
  return found and found[1] or nil
end

-- The samples per pixel of a job, set in the scene's kernels: render.start
-- renders to the kernel's own number whatever maxSamples says (Octane 2027.1).
-- A kernel behind a switch (a render pass of its own) is one of several.
local function setSamples(rt, samples)
  local seen = {}
  local function visit(node)
    local id = node and node:getProperties().id
    if not id or seen[id] then return end
    seen[id] = true
    for i = 1, node:getPinCount() do
      local pin = node:getPinInfoIx(i)
      if pin.name == "maxsamples" then pcall(node.setPinValueIx, node, i, samples)
      elseif pin.type == octane.PT_KERNEL then visit(node:getInputNodeIx(i)) end
    end
  end
  pcall(function() visit(rt:getInputNode(octane.P_KERNEL)) end)
end

-- Renders job `id`; returns its final state.
local function run(id, job)
  local stopFile = jobDir(id) .. "/stop"
  local frames = job.frames or {}
  local times = job.times or {}
  local count = math.max(1, #times)
  setState(id, { state = "rendering", frame = 0, frames = count, message = "loading the scene" })
  local okL, loaded = pcall(octane.project.load, job.orbx)
  if not okL or loaded == false then
    return { state = "failed", frame = 0, frames = count, message = "can't load " .. tostring(job.orbx) }
  end
  local rt = renderTarget()
  if not rt then return { state = "failed", frame = 0, frames = count, message = "the scene has no render target" } end
  if job.samples and job.samples > 0 then setSamples(rt, job.samples) end
  local fmt = octane.imageSaveFormat[SAVE[job.fmt or "png8"] or "PNG_8"]
  local stopped = false
  local lastLook = 0
  for i = 1, count do
    local t = times[i]
    if t then pcall(octane.nodegraph.updateTime, octane.project.getSceneGraph(), t) end
    setState(id, { state = "rendering", frame = i - 1, frames = count, message = "frame " .. i .. " of " .. count })
    local args = { renderTargetNode = rt,
                   callback = function()
                     local c = os.clock()
                     if c - lastLook > 0.5 then
                       lastLook = c
                       heartbeat(id)
                       if exists(stopFile) then stopped = true; octane.render.callbackStop() end
                     end
                   end }
    if job.samples and job.samples > 0 then args.maxSamples = job.samples end
    local okR, err = pcall(octane.render.start, args)
    if stopped then
      return { state = "stopped", frame = i - 1, frames = count, message = "stopped" }
    end
    if not okR then
      return { state = "failed", frame = i - 1, frames = count, message = "render: " .. tostring(err) }
    end
    local path = framePath(job.output, frames[i] or (i - 1))
    local okS, saved = pcall(octane.render.saveImage3, path, fmt, COLOR, octane.premultipliedAlphaType.NONE)
    if not okS or saved == false then
      return { state = "failed", frame = i - 1, frames = count, message = "can't save " .. path }
    end
  end
  return { state = "done", frame = count, frames = count, message = "done" }
end

local function nextJob()
  local queue = readJson(B .. "/queue.json") or {}
  if queue.paused then return nil end
  for _, id in ipairs(queue.order or {}) do
    local state = readJson(jobDir(id) .. "/state.json")
    local s = state and state.state or "waiting"
    if s == "waiting" then
      local job = readJson(jobDir(id) .. "/job.json")
      if job and job.ready and exists(job.orbx or "") then return id, job end
    end
  end
  return nil
end

print("Operandi Batch: watching " .. B)
_G.__operandiBatchStay = true
while _G.__operandiBatchStay do
  octane.gui.dispatchGuiEvents(250)
  if exists(B .. "/quit") then
    os.remove(B .. "/quit")
    break
  end
  local id, job = nextJob()
  heartbeat(id)
  if id then
    local okRun, final = pcall(run, id, job)
    if not okRun then final = { state = "failed", frame = 0, frames = 1, message = tostring(final) } end
    os.remove(jobDir(id) .. "/stop")
    setState(id, final)
    heartbeat(nil)
  end
end
print("Operandi Batch: quit requested")
return 0
