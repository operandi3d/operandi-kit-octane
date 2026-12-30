-- SPDX-License-Identifier: GPL-3.0-or-later
-- Copyright (c) 2026 Leonard Billeke
-- Additional permission (GPL section 7): see LICENSE-EXCEPTION.
-- Starts (or restarts) the Operandi LiveBridge service in the current Octane project.
-- Run it from Octane's Script menu once per session, or after opening another
-- project. It places a scripted node graph named "Operandi LiveBridge Service" in the
-- scene; the graph holds the service script and its timer.
--
-- Modo can also launch Octane with it (qklb.octane):
--   octane --script OperandiLiveBridge_start.lua                       window
--   octane --no-gui --script OperandiLiveBridge_start.lua -a headless  no window
-- Without a window Octane quits when its script ends, so in headless mode this
-- script stays and keeps Octane's event loop (and the service timer) running
-- until Modo asks it to stop (file "quit" in the bridge folder).

local function scriptDir()
  local src = debug.getinfo(1, "S").source
  if src:sub(1, 1) == "@" then return src:sub(2):match("^(.*)[/\\]") end
  return nil
end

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

local headless = false
local candidates = {}
local here = scriptDir()
if here then candidates[#candidates + 1] = here .. "/OperandiLiveBridge_service.lua" end
-- from the Script menu the chunk has no file name: Octane's script folder
local dirs = octane.file.getSpecialDirectories()
if dirs.userScriptDirectory and dirs.userScriptDirectory ~= "" then
  candidates[#candidates + 1] = dirs.userScriptDirectory .. "/OperandiLiveBridge_service.lua"
  candidates[#candidates + 1] = dirs.userScriptDirectory .. "/octane/OperandiLiveBridge_service.lua"
end
candidates[#candidates + 1] = dirs.userHomeDirectory .. "/OperandiLiveBridge/octane/OperandiLiveBridge_service.lua"
for _, a in ipairs(arg or {}) do
  if a == "headless" then headless = true
  elseif a:sub(-4) == ".lua" then table.insert(candidates, 1, a) end
end

local code, from
for _, p in ipairs(candidates) do
  local f = io.open(p, "rb")
  if f then code = f:read("*a"); f:close(); from = p; break end
end
if not code then error("OperandiLiveBridge_service.lua not found in:\n" .. table.concat(candidates, "\n")) end

local root = octane.project.getSceneGraph()
if _G.__qkLiveBridgeBusy then
  error("Operandi LiveBridge is still working on a change, probably waiting for a dialog in Octane. Close the dialog, then start again.")
end
-- the service under its old name ("qkLiveBridge Service", up to 0.8.17) too
for _, name in ipairs({ "Operandi LiveBridge Service", "qkLiveBridge Service" }) do
  for _, it in ipairs(root:findItemsByName(name)) do it:destroy() end
end

local g = octane.nodegraph.create{ type = octane.GT_SCRIPTED, graphOwner = root, name = "Operandi LiveBridge Service" }
g:setAttribute(octane.A_SCRIPT, code)
g:evaluate()

-- The service creates "Operandi Render Target" in its onInit. Renders cannot be
-- started from inside a scripted graph, so this script starts it once: stop at
-- the first callback and let the engine continue in the background.
local rt
-- with the readable graph the target shows another name; the service keeps
-- its registry in _G
do
  for _, it in ipairs(root:findItemsByName("Operandi Render Target")) do rt = it end
end
if not rt then
  for _, it in ipairs(root:findItemsByName("Render target")) do
    if it:getProperties().type == octane.NT_RENDERTARGET then rt = it end
  end
end
local current = octane.render.getRenderTargetNode()
local same = current and rt and current:getProperties().id == rt:getProperties().id
if rt and same then
  -- already rendering our target (a restart of the service): starting again
  -- would block until the first sample, while the scene is being resent
  if octane.render.isPaused() then octane.render.continue() end
elseif rt then
  octane.render.start{ renderTargetNode = rt, maxSamples = 1,
                       callback = function() octane.render.callbackStop() end }
  octane.render.continue()
end
print("Operandi LiveBridge service started from " .. from .. (rt and ", rendering Operandi Render Target" or ""))

if headless then
  -- the service's timer runs in a Lua state of its own: a flag it sets does
  -- not reach this loop, so the loop watches the file "quit" itself (Modo
  -- writes it, qklb.octane_app.quit_headless). With --no-gui Octane stops
  -- once this script ends.
  local quitFile = operandiBridgeDir() .. "/quit"
  -- The kit writes the time (seconds) into "host" every 10 s while Operandi
  -- runs (octane_app.HOST_FILE). Once it is a minute old Operandi is gone
  -- and nothing else uses this Octane, so it quits; on Windows it stayed
  -- in the Task Manager (kit issue). No "host" file (an older kit): stays.
  local hostFile = operandiBridgeDir() .. "/host"
  local HOST_TIMEOUT = 60
  local lastLook, graceUntil = os.time(), os.time() + HOST_TIMEOUT
  local function hostGone(t)
    local f = io.open(hostFile, "rb")
    if not f then return false end
    local beat = tonumber((f:read("a") or ""):match("%d+"))
    f:close()
    return beat ~= nil and t - beat > HOST_TIMEOUT
  end
  _G.__qkLiveBridgeStay = true
  while _G.__qkLiveBridgeStay do
    octane.gui.dispatchGuiEvents(100)
    local q = io.open(quitFile, "rb")
    if q then
      q:close()
      os.remove(quitFile)
      print("Operandi LiveBridge: quit requested")
      break
    end
    local t = os.time()
    if t - lastLook >= 5 then
      -- a long gap is the computer waking from sleep: give the kit time
      -- to beat again before reading its silence as Operandi being gone
      if t - lastLook > 30 then graceUntil = t + HOST_TIMEOUT end
      lastLook = t
      if t > graceUntil and hostGone(t) then
        print("Operandi LiveBridge: Operandi is gone, quitting")
        break
      end
    end
  end
end
return 0
