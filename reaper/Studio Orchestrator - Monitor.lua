--[[
  Studio Orchestrator — Monitor
  =============================

  System and job state in one window: what the GPU is doing right now, what the worker is
  doing, what the machine is equipped with, every recent job with its takes and measurements,
  and the logs behind them.

  Separate from the generation panel on purpose. The panel answers "make me a part"; this
  answers "what happened, and why". Mixing them would clutter the thing you use most.

  Architecture (SPEC §3.4) unchanged: a read-only client of the public API. It calls
  /health, /tools, /jobs, /jobs/{id} and /jobs/{id}/log — nothing privileged, no orchestrator
  logic in Lua. Everything here is equally visible with curl.

  Why the logs matter enough to have a viewer: several failures in this project left nothing
  useful on screen — a tool that exits 0 having written nothing, a Windows sharing violation
  that killed the worker before any step ran. The answer was always in a file nobody was
  looking at.

  Requires ReaImGui. Install: copy into %APPDATA%\REAPER\Scripts\, then
  Actions ▸ Show action list ▸ New action ▸ Load ReaScript.
--]]

if not reaper.ImGui_GetBuiltinPath then
  reaper.ShowMessageBox(
    "ReaImGui is not installed.\n\nExtensions > ReaPack > Browse packages, filter 'imgui',\n" ..
    "install \"ReaImGui: ReaScript binding for Dear ImGui\", then restart REAPER.",
    "Studio Orchestrator", 0)
  return
end
package.path = reaper.ImGui_GetBuiltinPath() .. '/?.lua'
-- API version 0.10: this is what the installed ReaImGui provides, and what its own
-- documentation dump describes. Asking for 0.9 gets the 0.9 symbol set, where
-- ChildFlags_Borders does not exist (it was ChildFlags_Border then) — and nothing on
-- disk documents 0.9, so neither a person nor the test harness can check a script
-- written against it. Script, docs and harness stay on one version deliberately.
local ImGui = require 'imgui' '0.10'

local ctx = ImGui.CreateContext('Studio Orchestrator Monitor')

local API = "http://127.0.0.1:8000"
local REFRESH_HEALTH = 2.0     -- cheap; this is the live pulse
local REFRESH_JOBS = 6.0       -- the job list changes far less often
local REFRESH_LOG = 3.0        -- only while following a running step

local COL_OK   = 0x4CAF50FF
local COL_WARN = 0xFFB300FF
local COL_BAD  = 0xE53935FF
local COL_DIM  = 0x9E9E9EFF

-- ---------------------------------------------------------------- transport
local RESP = (os.getenv("TEMP") or ".") .. "\\so_monitor_resp.json"

local function http_get(url)
  reaper.ExecProcess('cmd.exe /C curl.exe -s -m 10 "' .. url .. '" -o "' .. RESP .. '"', 15000)
  local f = io.open(RESP, "rb")
  if not f then return nil end
  local t = f:read("*a"); f:close()
  return t
end

local function jnum(s, k)
  if not s then return nil end
  return tonumber(s:match('"' .. k .. '"%s*:%s*([%-%d%.]+)'))
end
local function jstr(s, k)
  if not s then return nil end
  return s:match('"' .. k .. '"%s*:%s*"([^"]*)"')
end
local function jbool(s, k)
  return s ~= nil and s:match('"' .. k .. '"%s*:%s*true') ~= nil
end
local function jobj(s, k)  -- a nested object, or nil when the key is null
  if not s then return nil end
  return s:match('"' .. k .. '"%s*:%s*(%b{})')
end

--- Extract a JSON array by key. Not a parser — `%b` balancing over our own responses, whose
-- shape is known and shallow.
--
-- `%b[]` alone is not enough: it counts brackets inside strings too, so a caption containing a
-- lone "[" makes it return nothing and the Takes tab goes silently empty — a user can trigger
-- that by typing. `tail` names the key that follows the array in the response, which gives a
-- second pattern that does not care about balance. Between them, one always works.
local function array(json, key, tail)
  if not json then return nil end
  local arr = json:match('"' .. key .. '"%s*:%s*(%b[])')
  if arr then return arr end
  if tail then return json:match('"' .. key .. '"%s*:%s*%[(.*)%]%s*,%s*"' .. tail .. '"') end
  return json:match('"' .. key .. '"%s*:%s*%[(.*)%]')
end

--- Split such an array into its top-level objects.
local function objects(json, key, tail)
  local out = {}
  for obj in (array(json, key, tail) or ""):gmatch('%b{}') do out[#out + 1] = obj end
  return out
end

local function colored(col, text)
  ImGui.PushStyleColor(ctx, ImGui.Col_Text, col)
  ImGui.Text(ctx, text)
  ImGui.PopStyleColor(ctx)
end

local function hhmmss(sec)
  sec = math.floor(sec or 0)
  return string.format("%d:%02d", math.floor(sec / 60), sec % 60)
end

-- ------------------------------------------------------------------- state
local S = {
  health = nil, tools = nil, jobs = {}, selected = nil, detail = nil,
  log = "", log_label = "", log_step = nil, log_take = nil, follow = false,
  t_health = 0, t_jobs = 0, t_log = 0, auto = true, err = nil,
}

local function refresh_health()
  S.health = http_get(API .. "/health")
  S.err = S.health and nil or "no reply from " .. API
end
local function refresh_jobs() S.jobs = objects(http_get(API .. "/jobs?limit=30"), "jobs") end
local function refresh_tools() S.tools = http_get(API .. "/tools") end

local function select_job(id)
  S.selected = id
  S.detail = http_get(API .. "/jobs/" .. id)
end

local function load_log(step, take, follow)
  if not S.selected then return end
  local url = API .. "/jobs/" .. S.selected .. "/log?tail=400"
  if step then
    url = url .. "&step=" .. step
    if take then url = url .. "&take=" .. take end
  end
  local r = http_get(url)
  -- the body arrives JSON-escaped; turn it back into something readable
  local txt = r and r:match('"text"%s*:%s*"(.*)"%s*}%s*$')
  if not txt then
    S.log = (r and jstr(r, "detail")) or "(no log)"
  else
    S.log = txt:gsub('\\n', '\n'):gsub('\\r', ''):gsub('\\"', '"'):gsub('\\\\', '\\')
  end
  S.log_step, S.log_take = step, take
  S.log_label = step and ("step " .. step .. (take and (" take " .. take) or "")) or "worker log"
  if follow ~= nil then S.follow = follow end
end

-- -------------------------------------------------------------------- draw
local function draw_pulse()
  if not S.health then
    colored(COL_BAD, "No reply from " .. API)
    ImGui.TextWrapped(ctx, "Start it with:  conda run -p ./env uvicorn app.main:app")
    return
  end

  local used, phys = jnum(S.health, "vram_used_mb"), jnum(S.health, "vram_physical_mb") or 8192
  local budget = jnum(S.health, "vram_budget_mb")
  if used then
    -- The number that matters on this card: a full generation peaks near 96% of 8151 MB, so
    -- the bar is nearly always deep in the red during a run. That is expected, not a fault.
    local frac = used / phys
    local col = (frac > 0.95 and COL_BAD) or (frac > 0.8 and COL_WARN) or COL_OK
    ImGui.PushStyleColor(ctx, ImGui.Col_PlotHistogram, col)
    ImGui.ProgressBar(ctx, frac, -1, 0,
      string.format("VRAM  %d / %d MB   (%d%%, budget %d)", used, phys,
        jnum(S.health, "vram_used_pct") or 0, budget or 0))
    ImGui.PopStyleColor(ctx)
  else
    colored(COL_DIM, "VRAM: unavailable (nvidia-smi not found)")
  end

  local alive = jbool(S.health, "worker_alive")
  local queue = jnum(S.health, "queue_depth") or 0
  colored(alive and COL_OK or COL_BAD,
    string.format("worker %s     queue %d", alive and "alive" or "STOPPED", queue))
  if not alive then
    ImGui.TextWrapped(ctx, "The worker thread is not running — nothing will start. "
      .. "Restart the orchestrator.")
  end

  local run = jobj(S.health, "running")
  if run then
    local job = jstr(run, "job_id")
    colored(COL_WARN, string.format("RUNNING  %s  step %d (%s)  take %d   %s elapsed",
      job or "?", jnum(run, "step") or 0, jstr(run, "op") or "?", jnum(run, "take") or 0,
      hhmmss(jnum(run, "elapsed_sec"))))
    ImGui.SameLine(ctx)
    if ImGui.Button(ctx, "watch log", 90, 0) then
      select_job(job)
      load_log(jnum(run, "step"), jnum(run, "take"), true)
    end
  else
    colored(COL_DIM, "idle")
  end
end

local function draw_jobs()
  local flags = ImGui.TableFlags_Borders | ImGui.TableFlags_RowBg | ImGui.TableFlags_ScrollY
  if ImGui.BeginTable(ctx, "jobs", 5, flags, 0, 300) then
    for _, c in ipairs({"job", "status", "ops", "takes", "peak VRAM"}) do
      ImGui.TableSetupColumn(ctx, c)
    end
    ImGui.TableHeadersRow(ctx)
    for _, o in ipairs(S.jobs) do
      local id = jstr(o, "job_id") or "?"
      local st = jstr(o, "status") or "?"
      local failed = jnum(o, "failed_takes") or 0
      ImGui.TableNextRow(ctx)
      ImGui.TableNextColumn(ctx)
      if ImGui.Selectable(ctx, id, S.selected == id) then select_job(id) end
      ImGui.TableNextColumn(ctx)
      local col = (st == "failed" and COL_BAD) or (st == "running" and COL_WARN)
        or (failed > 0 and COL_WARN) or COL_DIM
      colored(col, failed > 0 and (st .. " (" .. failed .. " bad)") or st)
      ImGui.TableNextColumn(ctx)
      ImGui.Text(ctx, ((array(o, "ops") or ""):gsub('[%[%]"]', ''):gsub(',', ', ')))
      ImGui.TableNextColumn(ctx)
      ImGui.Text(ctx, tostring(jnum(o, "takes") or 0))
      ImGui.TableNextColumn(ctx)
      local v = jnum(o, "vram_peak_mb")
      ImGui.Text(ctx, v and string.format("%d MB", v) or "-")
    end
    ImGui.EndTable(ctx)
  end
end

local function draw_takes()
  if not S.detail then
    ImGui.TextWrapped(ctx, "Select a job on the Jobs tab.")
    return
  end
  ImGui.Text(ctx, "job " .. tostring(S.selected) .. "   " .. tostring(jstr(S.detail, "status")))
  if ImGui.Button(ctx, "worker log (job.log)", 170, 0) then load_log(nil, nil, false) end
  ImGui.SameLine(ctx)
  if ImGui.Button(ctx, "reload job", 100, 0) then select_job(S.selected) end
  ImGui.Spacing(ctx)

  -- One row per take with the SPEC §6.2 measurements. Reading them side by side is how you
  -- notice that variants generated at identical settings differ wildly.
  local flags = ImGui.TableFlags_Borders | ImGui.TableFlags_RowBg
  if ImGui.BeginTable(ctx, "takes", 8, flags) then
    for _, c in ipairs({"step", "op", "take", "exit", "VRAM", "bpm", "drift%", "key"}) do
      ImGui.TableSetupColumn(ctx, c)
    end
    ImGui.TableHeadersRow(ctx)
    local i = 0
    -- "created_at" follows "steps" in the Manifest (SPEC §6.2, frozen); "takes" is last in a
    -- step, so the unbalanced-bracket fallback has an anchor in both cases.
    for _, step in ipairs(objects(S.detail, "steps", "created_at")) do
      local op = jstr(step, "op") or "?"
      local sel = jnum(step, "selected_take")
      for _, take in ipairs(objects(step, "takes")) do
        local n = jnum(take, "n") or 0
        local exit_code = jnum(take, "exit_code")
        ImGui.TableNextRow(ctx)
        ImGui.TableNextColumn(ctx); ImGui.Text(ctx, tostring(i))
        ImGui.TableNextColumn(ctx); ImGui.Text(ctx, op)
        ImGui.TableNextColumn(ctx)
        -- Clicking the take opens its log; the selected take is the one downstream reads.
        if ImGui.Selectable(ctx, (sel == n and "* " or "  ") .. n .. "##t" .. i .. "_" .. n,
            S.log_step == i and S.log_take == n) then
          load_log(i, n, false)
        end
        ImGui.TableNextColumn(ctx)
        colored(exit_code == 0 and COL_OK or COL_BAD, tostring(exit_code or "-"))
        ImGui.TableNextColumn(ctx); ImGui.Text(ctx, tostring(jnum(take, "vram_peak_mb") or "-"))
        ImGui.TableNextColumn(ctx)
        local bpm = jnum(take, "bpm_measured")
        ImGui.Text(ctx, bpm and string.format("%.1f", bpm) or "-")
        ImGui.TableNextColumn(ctx)
        local d = jnum(take, "bpm_drift")
        -- 2.5% is the configured threshold; it is measured against the nearest tempo octave,
        -- so a legato pad read at half time does not show up as 50% drift.
        if d then colored(d > 2.5 and COL_BAD or (d > 1.5 and COL_WARN or COL_OK),
          string.format("%.2f", d)) else ImGui.Text(ctx, "-") end
        ImGui.TableNextColumn(ctx); ImGui.Text(ctx, tostring(jstr(take, "key") or "-"))
      end
      i = i + 1
    end
    ImGui.EndTable(ctx)
  end
  ImGui.TextWrapped(ctx, "* = selected take (the one downstream steps and the .RPP use). "
    .. "Click a take number to open its log.")
end

local function draw_log()
  if S.log == "" then
    ImGui.TextWrapped(ctx, "Pick a take on the Takes tab, or press \"watch log\" while a step "
      .. "is running.\n\nThe worker log (job.log) is where a crash lands when it happens "
      .. "before any step runs — a job that failed with no takes leaves its traceback only "
      .. "there.")
    return
  end
  ImGui.Text(ctx, S.log_label)
  ImGui.SameLine(ctx)
  local _, f = ImGui.Checkbox(ctx, "follow", S.follow); S.follow = f
  ImGui.SameLine(ctx)
  if ImGui.Button(ctx, "reload", 70, 0) then load_log(S.log_step, S.log_take) end
  if ImGui.BeginChild(ctx, "logbox", -1, -1, ImGui.ChildFlags_Borders,
      ImGui.WindowFlags_HorizontalScrollbar) then
    for line in (S.log .. "\n"):gmatch("([^\n]*)\n") do
      if line:match("^%[analysis%]") then colored(COL_WARN, line)
      elseif line:match("[Ee]rror") or line:match("Traceback") then colored(COL_BAD, line)
      else ImGui.Text(ctx, line) end
    end
    if S.follow then ImGui.SetScrollHereY(ctx, 1.0) end
    ImGui.EndChild(ctx)
  end
end

local function draw_system()
  if not S.tools then
    if ImGui.Button(ctx, "load", 80, 0) then refresh_tools() end
    return
  end
  ImGui.SeparatorText(ctx, "Tools")
  local flags = ImGui.TableFlags_Borders | ImGui.TableFlags_RowBg
  if ImGui.BeginTable(ctx, "tools", 4, flags) then
    for _, c in ipairs({"tool", "kind", "env", "notes"}) do ImGui.TableSetupColumn(ctx, c) end
    ImGui.TableHeadersRow(ctx)
    for _, t in ipairs(objects(S.tools, "tools")) do
      local kind = jstr(t, "kind") or "?"
      ImGui.TableNextRow(ctx)
      ImGui.TableNextColumn(ctx); ImGui.Text(ctx, jstr(t, "name") or "?")
      ImGui.TableNextColumn(ctx); ImGui.Text(ctx, kind)
      ImGui.TableNextColumn(ctx)
      if kind == "binary" then
        colored(COL_DIM, "n/a")             -- ffmpeg has no env by design
      else
        local ok = jbool(t, "env_present") and jbool(t, "wrapper_present")
        colored(ok and COL_OK or COL_BAD, ok and "present" or "MISSING")
      end
      ImGui.TableNextColumn(ctx)
      local ck = array(t, "checkpoints")
      if ck then
        local n = select(2, ck:gsub('"[^"]+"', ''))
        colored(n > 0 and COL_OK or COL_BAD, n .. " checkpoints")
      elseif jstr(t, "repo") then
        colored(jbool(t, "repo_present") and COL_OK or COL_BAD, "repo")
      else
        ImGui.Text(ctx, "")
      end
    end
    ImGui.EndTable(ctx)
  end
  ImGui.TextWrapped(ctx, "\"present\" means the files are there — not that the env works. "
    .. "python scripts/doctor.py is what proves a tool can actually execute.")

  ImGui.SeparatorText(ctx, "Operations")
  local ops = S.tools:match('"ops"%s*:%s*(%b{})') or ""
  local line, count = {}, 0
  for op, kind in ops:gmatch('"([%w_]+)"%s*:%s*"(%w+)"') do
    line[#line + 1] = { op, kind }
    count = count + 1
  end
  for idx, e in ipairs(line) do
    colored(e[2] == "real" and COL_OK or COL_DIM, e[1] .. (e[2] == "stub" and "  (stub)" or ""))
    if idx % 4 ~= 0 and idx < count then ImGui.SameLine(ctx, 0, 18) end
  end
end

-- -------------------------------------------------------------------- loop
local function loop()
  local now = reaper.time_precise()
  if S.auto then
    if now - S.t_health > REFRESH_HEALTH then S.t_health = now; refresh_health() end
    if now - S.t_jobs > REFRESH_JOBS then
      S.t_jobs = now
      refresh_jobs()
      if S.selected then select_job(S.selected) end
    end
    if S.follow and now - S.t_log > REFRESH_LOG then
      S.t_log = now
      load_log(S.log_step, S.log_take)
    end
  end

  ImGui.SetNextWindowSize(ctx, 760, 640, ImGui.Cond_FirstUseEver)
  local visible, open = ImGui.Begin(ctx, 'Studio Orchestrator — Monitor', true)
  if visible then
    draw_pulse()
    ImGui.Separator(ctx)
    local _, a = ImGui.Checkbox(ctx, "auto refresh", S.auto); S.auto = a
    ImGui.SameLine(ctx)
    if ImGui.Button(ctx, "refresh now", 110, 0) then
      refresh_health(); refresh_jobs(); refresh_tools()
      if S.selected then select_job(S.selected) end
      if S.log ~= "" then load_log(S.log_step, S.log_take) end
    end

    if ImGui.BeginTabBar(ctx, "tabs") then
      if ImGui.BeginTabItem(ctx, "Jobs") then draw_jobs(); ImGui.EndTabItem(ctx) end
      if ImGui.BeginTabItem(ctx, "Takes") then draw_takes(); ImGui.EndTabItem(ctx) end
      if ImGui.BeginTabItem(ctx, "Log") then draw_log(); ImGui.EndTabItem(ctx) end
      if ImGui.BeginTabItem(ctx, "System") then draw_system(); ImGui.EndTabItem(ctx) end
      ImGui.EndTabBar(ctx)
    end
    ImGui.End(ctx)
  end
  if open then reaper.defer(loop) end
end

refresh_health(); refresh_jobs(); refresh_tools()
reaper.defer(loop)
