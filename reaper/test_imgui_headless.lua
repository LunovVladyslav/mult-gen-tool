--[[
  Headless smoke test for the ReaImGui scripts.
  ============================================

  Runs a script's draw loop for several frames against captured API responses, with `reaper`
  and `ImGui` mocked, so the whole widget tree is actually executed.

  Why this exists: `luac -p` proves a script parses, and parsing was never the problem. The
  failures that actually reach REAPER are runtime ones — a constant that does not exist
  (`ChildFlags_Border` is spelled `Borders`), arithmetic on a nil field, a Begin without its
  End on some branch. In REAPER those surface as a modal error mid-session; here they surface
  in a second, with a stack trace, before the file is installed.

  The mock is deliberately strict: an unknown ImGui symbol is an error rather than a silent
  nil, because a silent nil is exactly how `ChildFlags_Border` got shipped. Symbol names are
  checked against the ReaImGui API dump, so this also fails when a call is spelled wrong.

  It does NOT check that the window looks right — only that every code path runs. Layout
  still needs eyes.

      lua reaper/test_imgui_headless.lua "<script.lua>" <fixture-dir>
--]]

local script_path = assert(arg[1], "usage: test_imgui_headless.lua <script.lua> <fixture-dir>")
local fixtures = assert(arg[2], "need a fixture directory")

-- The set of valid symbols is read from ReaImGui's own API dump rather than hand-maintained,
-- so the mock is exactly as strict as the real shim (whose __index also errors on an unknown
-- field). A hand-written list would have to be right to be useful, and would silently rot.
--
-- **Per-version, not just per-name.** ReaImGui serves a different symbol set for each API
-- version a script asks for, and the dump documents only the newest. Ignoring that is how a
-- panel shipped calling `ChildFlags_Borders` — real in 0.10, absent in the 0.9 it requested —
-- and crashed on the first draw while this harness reported it clean. Each symbol's "since"
-- version is parsed, and anything newer than the script's requested version is refused.
local DOC = os.getenv("APPDATA") .. "\\REAPER\\Data\\reaper_imgui_doc.html"
local SINCE, IS_FUNC, DOC_VERSION = {}, {}, nil
do
  local f = io.open(DOC, "rb")
  if not f then
    io.stderr:write("cannot read the ReaImGui API dump at " .. DOC ..
      "\n(open REAPER's ReaImGui documentation once to generate it)\n")
    os.exit(1)
  end
  local doc = f:read("*a"); f:close()
  DOC_VERSION = doc:match("Generated for version%s*([%d%.]+)")
  for name, summary, body in doc:gmatch('<details id="([^"]+)"><summary>([^<]*)</summary>(.-)</details>') do
    SINCE[name] = body:match("v([%d%.]+)%+") or "0.1"
    IS_FUNC[name] = summary:match("^Function") ~= nil
  end
end

--- Compare dotted versions. "0.9" < "0.10" — string compare would get that backwards.
local function ver_le(a, b)
  local A, B = {}, {}
  for p in tostring(a):gmatch("%d+") do A[#A + 1] = tonumber(p) end
  for p in tostring(b):gmatch("%d+") do B[#B + 1] = tonumber(p) end
  for i = 1, math.max(#A, #B) do
    local x, y = A[i] or 0, B[i] or 0
    if x ~= y then return x < y end
  end
  return true
end

local API_VERSION = nil          -- filled in when the script calls require 'imgui' '<ver>'
local CONST_VALUE, next_const = {}, 0

-- Every stack ImGui expects to be empty again by the end of a frame. Style pushes count too:
-- an unbalanced PushStyleColor does not fail where it is written — it silently tints whatever
-- draws next, or trips an assert deep inside ImGui, which is a miserable thing to debug from a
-- modal error box.
local frame = {
  begin_depth = 0, table_depth = 0, child_depth = 0, tabbar_depth = 0,
  style_color = 0, style_var = 0, item_width = 0, group_depth = 0, disabled_depth = 0,
}
local calls = 0

-- Widgets whose first argument after ctx is a label ImGui will read as a string. Passing a
-- number works in Lua right up until ReaImGui refuses it.
local LABELLED = {}
for name in ([[
  Button SmallButton Selectable Checkbox Text TextWrapped TextDisabled SetTooltip InputText
  InputTextMultiline InputInt InputDouble SliderInt SliderDouble DragDouble Combo BeginCombo
  BeginChild BeginTable BeginTabItem BeginTabBar TableSetupColumn SeparatorText CollapsingHeader
  RadioButton SetItemTooltip TreeNode
]]):gmatch("%S+") do LABELLED[name] = true end

-- Interaction. Without it the harness proves very little: every branch behind a button stays
-- unreached, and the log viewer — the whole reason the monitor exists — never draws. So each
-- frame "clicks" exactly one control, rotating through them, until every one has been pressed
-- once. Deterministic, and it reaches the code that only runs after a click.
-- A second pass then walks every combo one entry per frame, because a mode selector hides
-- whole branches of the UI behind it — on entry 0 most of the panel never draws at all.
local click = { target = 0, seen = 0, index = 0, walk_combos = false, combo_max = 0 }
local function pressed()
  click.index = click.index + 1
  if click.index > click.seen then click.seen = click.index end
  return click.index == click.target
end

local ImGui = setmetatable({}, {
  __index = function(_, k)
    if SINCE[k] == nil then
      -- The real shim raises here too, so this is the same failure REAPER would show — just
      -- without a modal dialog mid-session.
      error(("no such ImGui symbol: ImGui.%s"):format(k), 2)
    end
    if API_VERSION and not ver_le(SINCE[k], API_VERSION) then
      error(("ImGui.%s needs API %s, but this script asked for %s")
        :format(k, SINCE[k], API_VERSION), 2)
    end
    if not IS_FUNC[k] then
      if CONST_VALUE[k] == nil then
        next_const = next_const + 1
        CONST_VALUE[k] = next_const  -- distinct integer: flags are or'd, never compared
      end
      return CONST_VALUE[k]
    end
    return function(ctx, ...)
      calls = calls + 1
      if ctx ~= "CTX" then error(("ImGui.%s called without a context"):format(k), 2) end
      local a = { ... }
      -- BeginChild/BeginTable take a str_id which ImGui also accepts as an integer id, so they
      -- are exempt from the string rule; everything else here shows its label to a human.
      if LABELLED[k] and k ~= "BeginChild" and k ~= "BeginTable" and type(a[1]) ~= "string" then
        error(("ImGui.%s got a %s label, not a string"):format(k, type(a[1])), 2)
      end
      if k == "PushStyleColor" then frame.style_color = frame.style_color + 1; return end
      if k == "PopStyleColor" then
        frame.style_color = frame.style_color - (a[1] or 1); return
      end
      if k == "PushStyleVar" then frame.style_var = frame.style_var + 1; return end
      if k == "PopStyleVar" then frame.style_var = frame.style_var - (a[1] or 1); return end
      if k == "PushItemWidth" then frame.item_width = frame.item_width + 1; return end
      if k == "PopItemWidth" then frame.item_width = frame.item_width - 1; return end
      if k == "BeginGroup" then frame.group_depth = frame.group_depth + 1; return end
      if k == "EndGroup" then frame.group_depth = frame.group_depth - 1; return end
      if k == "BeginDisabled" then frame.disabled_depth = frame.disabled_depth + 1; return end
      if k == "EndDisabled" then frame.disabled_depth = frame.disabled_depth - 1; return end
      if k == "Begin" then frame.begin_depth = frame.begin_depth + 1; return true, true end
      if k == "End" then frame.begin_depth = frame.begin_depth - 1; return end
      if k == "BeginTable" then
        if type(a[2]) ~= "number" then error("BeginTable: column count must be a number", 2) end
        frame.table_depth = frame.table_depth + 1; return true
      end
      if k == "EndTable" then frame.table_depth = frame.table_depth - 1; return end
      if k == "BeginChild" then frame.child_depth = frame.child_depth + 1; return true end
      if k == "EndChild" then frame.child_depth = frame.child_depth - 1; return end
      if k == "BeginTabBar" then frame.tabbar_depth = frame.tabbar_depth + 1; return true end
      if k == "EndTabBar" then frame.tabbar_depth = frame.tabbar_depth - 1; return end
      if k == "BeginTabItem" then return true, true end
      if k == "Checkbox" then local p = pressed(); return p, (p and not a[2]) or a[2] end
      if k == "Selectable" then return pressed(), a[2] end
      if k == "Button" then return pressed() end
      if k == "InputText" or k == "InputTextMultiline" then return false, a[2] end
      if k == "Combo" then
        -- Combos are walked as well as clicked: a mode selector hides whole branches of the
        -- UI behind it, and leaving it on entry 0 would mean most of the panel never draws.
        -- ReaImGui takes items as a \0-separated string, usually with a trailing separator
        -- ("a\0b\0c\0" is three items, not four). Counting it as four would hand the script an
        -- out-of-range index and produce a failure the user could never trigger.
        local items = tostring(a[3] or "")
        local n = 0
        for _ in items:gmatch("[^%z]+") do n = n + 1 end
        if n > click.combo_max then click.combo_max = n end
        if n > 0 and (click.walk_combos or pressed()) then
          return true, ((a[2] or 0) + 1) % n
        end
        return false, a[2]
      end
      if k == "SliderDouble" or k == "SliderInt" or k == "DragDouble"
        or k == "InputInt" or k == "InputDouble" then return false, a[2] end
      if k == "GetContentRegionAvail" then return 400, 400 end
      if k == "GetFontSize" then return 13 end
      if k == "IsItemHovered" or k == "CollapsingHeader" or k == "BeginCombo"
        or k == "RadioButton" or k == "BeginTooltip" then return false end
      return true
    end
  end,
})

-- ---- fixtures: map a URL to a captured response ---------------------------
local function slurp(p)
  local f = io.open(p, "rb"); if not f then return nil end
  local t = f:read("*a"); f:close(); return t
end
local function spit(p, s)
  local f = assert(io.open(p, "wb")); f:write(s or ""); f:close()
end

-- Order matters: the first pattern that matches wins, so specific routes precede general ones.
-- The bare "/jobs" entry is last because it is what a POST hits, and it is what lets the panel
-- get a job id, poll it to "done", and run its placement path — without it the panel's main
-- flow (submit -> poll -> place takes -> audition) never executes at all.
local ROUTES = {
  { "/health",   "health.json" },
  { "/tools",    "tools.json" },
  { "/jobs%?",   "jobs.json" },
  { "/log",      "log.json" },
  { "/export",   "export.json" },
  { "/report",   "report.json" },
  { "/jobs/[^/]+$", "detail.json" },
  { "/jobs",     "submit.json" },
}

-- REAPER's own API: the project model cannot be faked meaningfully, so scripts run their
-- "nothing selected, empty project" path. The functions that always return a number in real
-- REAPER return one here, because a nil where a number is guaranteed produces a failure the
-- user would never see — a false alarm is as bad as a miss in a test nobody trusts.
local messages = {}
local ITEM, TRACK, SOURCE = {"item"}, {"track"}, {"source"}
local TAKES = { {"take1"}, {"take2"}, {"take3"} }   -- distinct, so "which is active" is real
local TRACK_COUNT, TAKE_COUNT, ACTIVE_TAKE = 1, 1, 1

reaper = setmetatable({
  ImGui_GetBuiltinPath = function() return "." end,
  Master_GetTempo = function() return 128.0 end,
  GetCursorPosition = function() return 0.0 end,
  CountTracks = function() return TRACK_COUNT end,
  CountTakes = function() return TAKE_COUNT end,
  GetSet_LoopTimeRange = function() return 0.0, 30.0 end,
  TrackFX_GetInstrument = function() return -1 end,
  file_exists = function() return true end,
  GetUserInputs = function() return false, "" end,

  -- One selected 30-second audio item. Without it the generation panel renders only its
  -- "select an item first" view and almost none of the UI is reached — and that UI is the
  -- part being changed. Tables stand in for REAPER's opaque pointers; Lua does not care.
  GetSelectedMediaItem = function() return ITEM end,
  GetTrack = function() return TRACK end,
  GetMediaItem_Track = function() return TRACK end,
  GetTrackMediaItem = function() return ITEM end,
  -- Takes are distinct objects and one of them is active, because take_state() finds the active
  -- index by comparing GetTake(i) against GetActiveTake(). A mock returning the same object for
  -- every index would report index 0 forever and the variant row would look correct while
  -- being wrong.
  GetActiveTake = function() return TAKES[ACTIVE_TAKE] end,
  GetTake = function(_, i) return TAKES[(i or 0) + 1] end,
  SetActiveTake = function(tk)
    for i, t in ipairs(TAKES) do if t == tk then ACTIVE_TAKE = i end end
  end,
  GetMediaItemTake_Source = function() return SOURCE end,
  GetMediaSourceFileName = function() return "C:\\riffs\\riff.wav" end,
  ValidatePtr2 = function() return true end,
  TakeIsMIDI = function() return false end,
  GetSetMediaItemTakeInfo_String = function() return true, "riff" end,
  GetMediaItemInfo_Value = function(_, key)
    if key == "D_LENGTH" then return 30.0 end
    if key == "D_POSITION" then return 8.0 end
    return 0.0
  end,
  time_precise = function() return os.clock() + 1000 end,
  -- A script that pops a dialog and returns has not failed — "Generate stem" is supposed to
  -- do exactly that with nothing selected. Record it and report it as a skip.
  ShowMessageBox = function(msg) messages[#messages + 1] = tostring(msg); return 0 end,
  ShowConsoleMsg = function() end,
  GetExtState = function() return "" end,
  SetExtState = function() end,
  defer = function(fn) _G.__deferred = fn end,
  ExecProcess = function(cmd)
    local url = cmd:match('"(http[^"]+)"') or ""
    local out = cmd:match('%-o%s+"([^"]+)"')
    for _, r in ipairs(ROUTES) do
      if url:find(r[1]) then
        local body = slurp(fixtures .. "/" .. r[2])
        if out then spit(out, body) end
        return "0\n" .. (body or "")
      end
    end
    if out then spit(out, "") end
    return "0\n"
  end,
  -- InsertMedia has to appear to work, or the panel's "REAPER read none of these as audio"
  -- branch is the only one ever tested. Counting is how the real script verifies insertion
  -- (InsertMedia reports success even when REAPER silently creates nothing), so the mock
  -- has to move those counts.
  InsertMedia = function(_, mode)
    if mode == 1 then TRACK_COUNT = TRACK_COUNT + 1 else TAKE_COUNT = TAKE_COUNT + 1 end
    return 1
  end,
}, { __index = function() return function() return nil end end })

package.loaded['imgui'] = setmetatable({}, {
  __call = function(_, version)
    API_VERSION = version
    -- The dump describes exactly one API version. Asked for an older one, this harness cannot
    -- tell which symbols existed back then — ChildFlags_Border, real in 0.9, is simply not in
    -- a 0.10 dump. Refusing beats validating against the wrong surface and calling it a pass.
    if version and DOC_VERSION and not ver_le(version, DOC_VERSION) then
      io.stderr:write(("FAIL: script asks for ImGui API %s, newer than the installed %s\n")
        :format(version, DOC_VERSION))
      os.exit(1)
    end
    if version and DOC_VERSION and version ~= DOC_VERSION:match("^(%d+%.%d+)") then
      io.stderr:write(("FAIL: script asks for ImGui API %s but the only documentation on disk "
        .. "is %s.\nThe older symbol set cannot be checked — put the script on %s, or supply a "
        .. "matching dump.\n"):format(version, DOC_VERSION, DOC_VERSION:match("^(%d+%.%d+)")))
      os.exit(1)
    end
    return ImGui
  end,
})
rawset(ImGui, "CreateContext", function() return "CTX" end)

-- ---- run ------------------------------------------------------------------
local chunk = assert(loadfile(script_path))
local ok, err = pcall(chunk)
if not ok then
  io.stderr:write("FAIL (load): " .. tostring(err) .. "\n"); os.exit(1)
end

-- A script that never defers is a one-shot action (the dialog-based "Generate stem", which
-- needs no ReaImGui at all). Running to completion is a pass, not a failure; there is simply
-- no draw loop to exercise.
if not _G.__deferred then
  print("SKIP — one-shot script, no draw loop"
    .. (#messages > 0 and (": " .. messages[1]:gsub("%s+", " "):sub(1, 80)) or ""))
  os.exit(0)
end

-- Frame 0 draws untouched (target 0 presses nothing) to learn how many controls exist; after
-- that, one frame per control. The count can grow as clicks reveal new controls, so the bound
-- is re-read each pass, with a ceiling in case a click toggles something back and forth.
local MAX_FRAMES = 400
local i, phase_end = 0, nil

local function draw(label)
  local fn = _G.__deferred
  if not fn then io.stderr:write("FAIL: script stopped deferring its loop\n"); os.exit(1) end
  _G.__deferred = nil
  click.index = 0
  local ran, e = pcall(fn)
  if not ran then
    io.stderr:write(("FAIL (frame %d, %s): %s\n"):format(i, label, tostring(e)))
    os.exit(1)
  end
  for name, depth in pairs(frame) do
    if depth ~= 0 then
      io.stderr:write(("FAIL (frame %d, %s): unbalanced %s = %d\n"):format(i, label, name, depth))
      os.exit(1)
    end
  end
  i = i + 1
end

while i < MAX_FRAMES do            -- pass 1: one click per frame, rotating
  click.target = i
  draw("clicking control #" .. i)
  if i > click.seen then break end
end

click.target, click.walk_combos = -1, true
for _ = 1, math.max(0, click.combo_max - 1) do   -- pass 2: walk every combo
  draw("walking combos")
end

print(("OK — %d frames, %d controls exercised, %d combo entries, %d ImGui calls, "
  .. "all Begin/End balanced"):format(i, click.seen, click.combo_max, calls))
