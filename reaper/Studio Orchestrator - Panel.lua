--[[
  Studio Orchestrator — Panel  (ReaImGui)
  ======================================

  A dockable panel for generating stems: pick an instrument from a list, set how many variants
  you want, describe the part, hit Generate. Progress is live, and finished variants arrive as
  REAPER takes on one item — press `T` to audition them.

  This supersedes the three-dialog script; that one still works and needs no extension, so both
  are kept as separate actions.

  Architecture (SPEC §3.4) — unchanged by having a nicer UI: this is a *client of the public
  API*. No privileged endpoints, and **no orchestrator logic in Lua** — operation semantics,
  takes and the manifest stay server-side. REAPER remains an entry point, never a dependency.

  Two things that matter more than they look:

  * **Nothing blocks.** Everything runs from `reaper.defer`, and polling is throttled, so REAPER
    stays fully usable across a multi-minute generation. A busy-wait here would freeze the DAW.
  * **Insertion is verified.** `InsertMedia` reports success even when REAPER silently creates
    nothing (a placeholder that looks like a .wav and is not one), so objects are counted before
    and after.

  Requires: ReaImGui (ReaPack → ReaTeam Extensions → "ReaImGui: ReaScript binding for Dear ImGui").
  Install: copy into %APPDATA%\REAPER\Scripts\, then
  Actions ▸ Show action list ▸ New action ▸ Load ReaScript.
--]]

local OK, err = pcall(function()
  package.path = reaper.ImGui_GetBuiltinPath() .. '/?.lua'
end)
if not OK or not reaper.ImGui_GetBuiltinPath then
  reaper.ShowMessageBox(
    "ReaImGui is not installed.\n\n" ..
    "Extensions > ReaPack > Browse packages, filter for 'imgui', install\n" ..
    "\"ReaImGui: ReaScript binding for Dear ImGui\" (Author: cfillion, Type: Extension),\n" ..
    "then restart REAPER.\n\n" ..
    "The dialog-based action \"Studio Orchestrator - Generate stem\" works without it.",
    "Studio Orchestrator", 0)
  return
end
-- API version 0.10: this is what the installed ReaImGui provides, and what its own
-- documentation dump describes. Asking for 0.9 gets the 0.9 symbol set, where
-- ChildFlags_Borders does not exist (it was ChildFlags_Border then) — and nothing on
-- disk documents 0.9, so neither a person nor the test harness can check a script
-- written against it. Script, docs and harness stay on one version deliberately.
local ImGui = require 'imgui' '0.10'

-- DockingEnable lets the panel be docked into REAPER's layout instead of floating loose.
local ctx = ImGui.CreateContext('Studio Orchestrator', ImGui.ConfigFlags_DockingEnable)

local API = "http://127.0.0.1:8000"
local EXT = "StudioOrchestrator"
local POLL_EVERY = 2.0        -- seconds between status checks
local TIMEOUT = 1800

local TRACKS = {
  "vocals", "backing_vocals", "drums", "bass", "guitar", "keyboard",
  "percussion", "strings", "synth", "fx", "brass", "woodwinds",
}
local TRACK_ITEMS = table.concat(TRACKS, "\0") .. "\0"   -- Combo wants null-separated items

-- The distinction that caused the most confusion, straight from ACE-Step's own docs:
--   lego  — "Generate a specific instrument track IN CONTEXT OF existing audio": the model
--           writes its OWN notes, complementary to what you played.
--   cover — "TRANSFORM existing audio while MAINTAINING STRUCTURE, changing style/timbre":
--           your notes, a different sound.
-- Asking lego to re-voice a melody returns a different melody, and it is behaving correctly.
--   repaint — "Regenerate a specific time segment while keeping the rest unchanged". The bounds
--           come straight from REAPER's time selection, which is what makes it worth having:
--           select a bar, regenerate only that bar.
--   text2music — a whole track from a description alone. No source item; genre, key and tempo
--           are the whole input.
local MODES = {
  { key = "add",       label = "Add a new part (your take stays, model plays along)" },
  { key = "transform", label = "Transform this part (same notes, new sound)" },
  { key = "repaint",   label = "Repaint a section (only the time selection changes)" },
  { key = "track",     label = "Create a full track (from a description — no item needed)" },
}
local MODE_ITEMS = "Add a new part\0Transform this part\0Repaint a section\0Create a full track\0"

-- ------------------------------------------------------------------ styling
-- The panel used to print a paragraph under every control. Each one earned its place the first
-- time and was noise the twentieth, and together they buried the controls they explained. They
-- are all still here, behind a (?) — the ones that describe a *current condition* ("this item
-- is 7.5s") stay on screen, because those change with the project and are the point.
local COL_OK   = 0x4CAF50FF
local COL_WARN = 0xFFB300FF
local COL_BAD  = 0xE53935FF
local COL_DIM  = 0x9E9E9EFF
local COL_ACCENT = 0x42A5F5FF

local function help(text)
  ImGui.SameLine(ctx)
  ImGui.TextDisabled(ctx, "(?)")
  ImGui.SetItemTooltip(ctx, text)
end

-- The take report is long, multi-line prose; the ReaScript console is the only place in REAPER
-- that can hold it. (This existed only in the dialog script — the panel called it without
-- defining it, so "Check" raised a modal error every time it was pressed.)
local function msg(s) reaper.ShowConsoleMsg(tostring(s) .. "\n") end

local function note(col, text)
  ImGui.PushStyleColor(ctx, ImGui.Col_Text, col)
  ImGui.TextWrapped(ctx, text)
  ImGui.PopStyleColor(ctx)
end

-- ---------------------------------------------------------------- utilities
local function tmp_path(name)
  return (os.getenv("TEMP") or os.getenv("TMP") or ".") .. "\\so_panel_" .. name
end

--- REAPER's time selection, expressed relative to an item's start.
-- repainting_start/end are offsets into the source audio while the time selection is in project
-- time, so the item's position comes off both. nil when there is no selection, or none that
-- overlaps the item.
local function repaint_bounds(item)
  if not item then return nil end
  local ts, te = reaper.GetSet_LoopTimeRange(false, false, 0, 0, false)
  if not ts or not te or te <= ts then return nil end
  local pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
  local len = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
  local s = math.max(0, ts - pos)
  local e = math.min(len, te - pos)
  if e <= s then return nil end
  return s, e
end

local function remember(k, v) reaper.SetExtState(EXT, k, tostring(v), true) end
local function recall(k, d)
  local v = reaper.GetExtState(EXT, k)
  if v == nil or v == "" then return d end
  return v
end

local function run(cmd, ms)
  local out = reaper.ExecProcess(cmd, ms or 30000)
  if not out then return nil end
  local nl = out:find("\n")
  return nl and out:sub(nl + 1) or ""
end

-- Lua has no HTTP; curl.exe ships with Windows. Responses go to a file to sidestep every
-- shell-quoting pitfall in ExecProcess.
local function http(method, url, body_file)
  local out_file = tmp_path("resp.json")
  local cmd = 'cmd.exe /C curl.exe -s -m 30 -X ' .. method .. ' "' .. url .. '"'
  if body_file then
    cmd = cmd .. ' -H "Content-Type: application/json" --data-binary "@' .. body_file .. '"'
  end
  run(cmd .. ' -o "' .. out_file .. '"', 40000)
  local f = io.open(out_file, "rb")
  if not f then return nil end
  local t = f:read("*a"); f:close()
  return t
end

local function jget(json, key)
  if not json then return nil end
  local s = json:match('"' .. key .. '"%s*:%s*"([^"]*)"')
  if s then return s end
  return json:match('"' .. key .. '"%s*:%s*([%-%d%.]+)')
end

local function json_escape(s) return (s:gsub("\\", "\\\\"):gsub('"', '\\"')) end

-- ------------------------------------------------------------------- state
local S = {
  mode       = tonumber(recall("mode", "0")) or 0,               -- 0 = add, 1 = transform
  instrument = tonumber(recall("panel_instrument", "2")) or 2,   -- default: drums
  variants   = tonumber(recall("variants", "3")) or 3,
  caption    = recall("caption", ""),
  avoid      = recall("avoid", ""),
  keyscale   = recall("keyscale", ""),                           -- empty = let the model decide
  tempo      = 0,                                                -- filled from REAPER each frame
  tempo_override = recall("tempo_override", "0") == "1",
  closeness  = tonumber(recall("closeness", "0.7")) or 0.7,      -- cover: how close to the source
  track_len  = tonumber(recall("track_len", "60")) or 60,        -- full-track length in seconds
  use_reasynth = recall("use_reasynth", "0") == "1",
  job_id     = nil,
  status     = "idle",
  note       = "",
  started    = 0,
  last_poll  = 0,
  elapsed    = 0,
  vram       = nil,
  placed     = 0,
  source     = nil,
  position   = 0,
}

-- ------------------------------------------------------- source audio
local function source_audio_for(item)
  local take = reaper.GetActiveTake(item)
  if not take then return nil, "the selected item has no take" end

  if not reaper.TakeIsMIDI(take) then
    local p = reaper.GetMediaSourceFileName(reaper.GetMediaItemTake_Source(take), "")
    if p == "" then return nil, "could not resolve the item's audio file" end
    return p
  end

  -- Why an instrument is needed at all: ACE-Step has **no MIDI input** — verified by source
  -- inspection, zero references in its entire codebase (SPEC §8.9). It conditions on audio.
  -- A MIDI item carries notes but no sound, so something has to play them first. The instrument
  -- is not a requirement of *generation*; it is what turns the notes into something to listen to.
  local track = reaper.GetMediaItem_Track(item)
  local borrowed_fx = nil
  if reaper.TrackFX_GetInstrument(track) < 0 then
    if not S.use_reasynth then
      return nil, "MIDI item, but the track has no instrument.\n" ..
        "Add a VSTi, or tick 'Use ReaSynth' to render with REAPER's built-in synth."
    end
    -- Borrowed, not installed: added for the render and removed straight after, so the project
    -- is left exactly as it was found.
    borrowed_fx = reaper.TrackFX_AddByName(track, "ReaSynth (Cockos)", false, -1)
    if borrowed_fx < 0 then borrowed_fx = reaper.TrackFX_AddByName(track, "ReaSynth", false, -1) end
    if borrowed_fx < 0 then
      return nil, "could not load ReaSynth — add an instrument to the track instead"
    end
  end

  reaper.Main_OnCommand(40289, 0)
  reaper.SetMediaItemSelected(item, true)
  reaper.Main_OnCommand(40209, 0)              -- apply track/take FX as new take
  local rendered = reaper.GetActiveTake(item)
  local p = ""
  if rendered and rendered ~= take then
    p = reaper.GetMediaSourceFileName(reaper.GetMediaItemTake_Source(rendered), "")
  end
  reaper.SetActiveTake(take)                   -- leave the project as the user had it

  if borrowed_fx and borrowed_fx >= 0 then
    reaper.TrackFX_Delete(track, borrowed_fx)
  end

  if p == "" then return nil, "rendering the MIDI item produced no audio" end
  return p
end

-- ------------------------------------------------------- placing results
local function place_results()
  local exported = http("POST", API .. "/jobs/" .. S.job_id .. "/export?all_takes=true")
  if not exported then S.note = "export failed"; return end

  local files = {}
  for path in exported:gmatch('"([^"]-%.[Ww][Aa][Vv])"') do
    local abs = path:gsub("\\\\", "\\")
    if reaper.file_exists(abs) then files[#files + 1] = abs end
  end
  table.sort(files)

  reaper.PreventUIRefresh(1)
  reaper.SetEditCurPos(S.position, false, false)
  local placed, item = 0, nil
  for _, abs in ipairs(files) do
    local ok
    if not item then
      local before = reaper.CountTracks(0)
      reaper.InsertMedia(abs, 1)               -- 1 = new track
      ok = reaper.CountTracks(0) > before
      if ok then
        local tr = reaper.GetTrack(0, reaper.CountTracks(0) - 1)
        item = tr and reaper.GetTrackMediaItem(tr, 0) or nil
        if item then
          reaper.Main_OnCommand(40289, 0)
          reaper.SetMediaItemSelected(item, true)
        end
      end
    else
      -- 3 = add to the selected item as another TAKE: REAPER's own take switcher, cycled with T
      local before = reaper.CountTakes(item)
      reaper.InsertMedia(abs, 3)
      ok = reaper.CountTakes(item) > before
    end
    if ok then placed = placed + 1 end
  end
  reaper.PreventUIRefresh(-1)
  reaper.UpdateArrange()

  S.placed = placed
  S.item = item                                  -- kept so the panel can switch takes itself

  -- Name every take. Without this all variants read as the same filename on the item and there
  -- is no way to tell which one is sounding — which is exactly how it felt in practice.
  if item and placed > 0 then
    local n = reaper.CountTakes(item)
    for i = 0, n - 1 do
      local tk = reaper.GetTake(item, i)
      if tk then
        reaper.GetSetMediaItemTakeInfo_String(
          tk, "P_NAME", string.format("variant %d of %d", i + 1, n), true)
      end
    end
    reaper.UpdateArrange()
  end

  if placed == 0 then
    S.note = "nothing could be inserted — REAPER read none of the files as audio"
  elseif placed > 1 then
    S.note = string.format("%d variants ready — switch them below, or press T on the item",
      placed)
  else
    S.note = "1 file placed"
  end
end

--- Which take is active, and how many there are. nil when the item is gone or has only one.
local function take_state()
  if not S.item then return nil end
  if not reaper.ValidatePtr2(0, S.item, "MediaItem*") then S.item = nil; return nil end
  local n = reaper.CountTakes(S.item)
  if n < 2 then return nil end
  local active = reaper.GetActiveTake(S.item)
  local idx = 0
  for i = 0, n - 1 do
    if reaper.GetTake(S.item, i) == active then idx = i break end
  end
  return idx, n
end

local function switch_take(delta)
  local idx, n = take_state()
  if not idx then return end
  local target = (idx + delta) % n
  local tk = reaper.GetTake(S.item, target)
  if tk then
    reaper.SetActiveTake(tk)
    -- Select it too, so `T` and the arrange view agree with what the panel just did.
    reaper.Main_OnCommand(40289, 0)
    reaper.SetMediaItemSelected(S.item, true)
    reaper.UpdateArrange()
  end
end

-- ------------------------------------------------------------- job control
local function generate()
  -- A full track is generated from text alone: text2music takes no source audio, so there is
  -- nothing to select and the arrangement is placed at the edit cursor.
  if S.mode == 3 then
    if S.caption == "" then
      S.status, S.note = "idle",
        "Describe the track first — genre, mood, instrumentation. text2music has no audio to " ..
        "work from, so the text is the entire input."
      return
    end
    local extra = string.format(',"caption":"%s"', json_escape(S.caption))
    if S.keyscale ~= "" then
      extra = extra .. string.format(',"keyscale":"%s"', json_escape(S.keyscale))
    end
    local tempo = S.tempo_override and S.tempo or reaper.Master_GetTempo()
    S.position = reaper.GetCursorPosition()
    S.source = "(no source — generated from the description)"
    local body = string.format(
      '{"inputs":{},"steps":[{"op":"arrange","params":' ..
      '{"mode":"text2music","bpm":%.4f,"duration":%.1f,"variants":%d%s}}]}',
      tempo, S.track_len, S.variants, extra)
    local bf_path = tmp_path("job.json")
    local bf = io.open(bf_path, "wb")
    if not bf then S.note = "cannot write a temp file"; return end
    bf:write(body); bf:close()
    local resp = http("POST", API .. "/jobs", bf_path)
    if not resp then
      S.status, S.note = "idle", "No reply. Is the orchestrator running on " .. API .. "?"
      return
    end
    local id = jget(resp, "job_id")
    if not id then
      S.status, S.note = "idle", "Unexpected reply: " .. tostring(resp):sub(1, 200)
      return
    end
    S.job_id, S.status, S.started, S.last_poll = id, "queued", reaper.time_precise(), 0
    S.note, S.placed, S.vram, S.takes_done = "", 0, nil, 0
    return
  end

  local item = reaper.GetSelectedMediaItem(0, 0)
  if not item then
    S.status, S.note = "idle", "Select the item to generate against first."
    return
  end
  local audio, err2 = source_audio_for(item)
  if not audio then S.status, S.note = "idle", err2; return end

  -- Tempo comes from the project unless you deliberately override it. The orchestrator passes it
  -- straight through, and ACE-Step only invents a tempo when the field is empty — so an imported
  -- value is never silently replaced.
  local tempo = S.tempo_override and S.tempo or reaper.Master_GetTempo()
  local length = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
  S.position = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
  S.source = audio

  -- Both channels of conditioning at once: the audio carries harmony and rhythm, the text says
  -- what to make of it. That is why a plain synth render is still usable input — the notes and
  -- timing come through it even if the tone does not.
  local extra = ""
  if S.caption ~= "" then extra = string.format(',"caption":"%s"', json_escape(S.caption)) end
  if S.avoid ~= "" then
    extra = extra .. string.format(',"lm_negative_prompt":"%s"', json_escape(S.avoid))
  end
  if S.keyscale ~= "" then
    extra = extra .. string.format(',"keyscale":"%s"', json_escape(S.keyscale))
  end

  local body
  if S.mode == 2 then
    -- Repaint: only the time selection is regenerated, the rest of the take is left alone.
    local rs, re = repaint_bounds(item)
    if not rs then
      S.status, S.note = "idle",
        "Repaint needs a time selection overlapping the item — drag one in the arrange view."
      return
    end
    body = string.format(
      '{"inputs":{"reference":"%s"},"steps":[{"op":"arrange","params":' ..
      '{"mode":"repaint","bpm":%.4f,"duration":%.3f,"variants":%d,' ..
      '"repainting_start":%.3f,"repainting_end":%.3f%s}}]}',
      json_escape(audio), tempo, length, S.variants, rs, re, extra)
  elseif S.mode == 1 then
    -- Transform: `cover` keeps the source's structure and changes its sound. `closeness` is
    -- ACE-Step's cover_noise_strength — 0 discards the source entirely, 1 hugs it.
    body = string.format(
      '{"inputs":{"reference":"%s"},"steps":[{"op":"arrange","params":' ..
      '{"mode":"cover","bpm":%.4f,"duration":%.3f,"variants":%d,"cover_noise_strength":%.3f%s}}]}',
      json_escape(audio), tempo, length, S.variants, S.closeness, extra)
  else
    body = string.format(
      '{"inputs":{"reference":"%s"},"steps":[{"op":"stemgen","params":' ..
      '{"target_instrument":"%s","bpm":%.4f,"duration":%.3f,"variants":%d%s}}]}',
      json_escape(audio), TRACKS[S.instrument + 1], tempo, length, S.variants, extra)
  end

  local bf_path = tmp_path("job.json")
  local bf = io.open(bf_path, "wb")
  if not bf then S.note = "cannot write a temp file"; return end
  bf:write(body); bf:close()

  local resp = http("POST", API .. "/jobs", bf_path)
  if not resp then
    S.status, S.note = "idle", "No reply. Is the orchestrator running on " .. API .. "?"
    return
  end
  local id = jget(resp, "job_id")
  if not id then
    S.status, S.note = "idle", "Unexpected reply: " .. tostring(resp):sub(1, 200)
    return
  end
  S.job_id, S.status, S.started, S.last_poll = id, "queued", reaper.time_precise(), 0
  S.note, S.placed, S.vram, S.takes_done = "", 0, nil, 0
end

local function poll()
  local now = reaper.time_precise()
  S.elapsed = now - S.started
  if now - S.last_poll < POLL_EVERY then return end
  S.last_poll = now

  if S.elapsed > TIMEOUT then
    S.status, S.note, S.job_id = "failed", "timed out waiting for the job", nil
    return
  end

  local body = http("GET", API .. "/jobs/" .. S.job_id)
  -- The job's own status is the FIRST "status" in the manifest; each step has one too.
  local st = jget(body or "", "status")
  if st then S.status = st end
  local v = body and body:match('"vram_peak_mb"%s*:%s*(%d+)')
  if v then S.vram = tonumber(v) end

  -- Variants run sequentially (one worker, SPEC §7), so each finished take is real progress.
  -- Without this a 5-minute run looks identical to a hang — which is exactly how it felt.
  if body then
    local _, takes = body:gsub('"exit_code"', '')
    S.takes_done = takes
  end

  if st == "done" then
    S.last_job = S.job_id                       -- kept so "Check" can ask about these takes
    place_results()
    S.job_id = nil
  elseif st == "failed" then
    S.note = "Job failed — see the step log, or logs/job.log if it died before any step ran."
    S.job_id = nil
  end
end

-- ------------------------------------------------------------------ draw
--- Describe the currently selected item, so Generate is never a guess.
-- Recomputed every frame: the selection changes outside this panel, and showing a stale name
-- would be worse than showing none.
local function selection_summary()
  local item = reaper.GetSelectedMediaItem(0, 0)
  if not item then return nil, "no item selected" end
  local take = reaper.GetActiveTake(item)
  if not take then return item, "selected item has no take" end
  local len = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
  local pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
  local name = select(2, reaper.GetSetMediaItemTakeInfo_String(take, "P_NAME", "", false))
  if reaper.TakeIsMIDI(take) then
    local track = reaper.GetMediaItem_Track(item)
    local has_inst = reaper.TrackFX_GetInstrument(track) >= 0
    local how
    if has_inst then
      how = "  (rendered through the track instrument)"
    elseif S.use_reasynth then
      how = "  (no instrument — will borrow ReaSynth for the render)"
    else
      how = "   no instrument on the track"
    end
    return item, string.format("MIDI  %s  %.2fs @ %.2fs%s", name, len, pos, how)
  end
  return item, string.format("audio  %s  %.2fs @ %.2fs", name, len, pos)
end

local function draw()
  local busy = S.job_id ~= nil

  -- What we are about to generate against, live, in a box of its own. This is the single most
  -- important line on the panel — it is the difference between generating against the riff you
  -- meant and against whatever happened to be selected — and as plain grey text it read like
  -- every other line.
  local sel_item, sel_text = selection_summary()
  local needs_item = S.mode ~= 3          -- a full track is generated from text alone
  if ImGui.BeginChild(ctx, "source", -1, 46, ImGui.ChildFlags_Borders) then
    ImGui.Text(ctx, "SOURCE")
    ImGui.SameLine(ctx)
    if not needs_item then
      note(COL_DIM, "not used — a full track comes from the description alone")
    elseif sel_item then
      note(COL_OK, sel_text)
    else
      note(COL_BAD, "nothing selected — pick the item to generate against")
    end

    -- ACE-Step supports 10-600 s (constants.py DURATION_MIN/MAX; their docs say "10-20 seconds
    -- minimum"). Below that it returns truncated, off-target audio — which is what every early
    -- take here was, all of them 7.5-8 s taken straight from the item. The server raises the
    -- request to 10 s; say so here so the longer result is expected rather than surprising.
    if sel_item and needs_item then
      local len = reaper.GetMediaItemInfo_Value(sel_item, "D_LENGTH")
      if len > 0 and len < 10.0 then
        note(COL_WARN, string.format(
          "%.2fs is below the model's 10s minimum — this will be generated as 10s.", len))
      end
    end
    ImGui.EndChild(ctx)
  end

  ImGui.BeginDisabled(ctx, busy)
  local ch

  ImGui.SeparatorText(ctx, "What to make")

  ch, S.mode = ImGui.Combo(ctx, "Mode", S.mode, MODE_ITEMS)
  if ch then remember("mode", S.mode) end
  note(COL_ACCENT, MODES[S.mode + 1].label)

  if S.mode == 0 then
    -- Only "add a part" targets a specific instrument; cover and repaint re-voice what is there.
    ch, S.instrument = ImGui.Combo(ctx, "Instrument", S.instrument, TRACK_ITEMS)
    if ch then remember("panel_instrument", S.instrument) end
    help("The model writes its OWN part for this instrument, alongside what you played — it "
      .. "does not re-voice your notes. That is 'Transform this part'.")
  elseif S.mode == 1 then
    ch, S.closeness = ImGui.SliderDouble(ctx, "Keep source", S.closeness, 0.0, 1.0, "%.2f")
    if ch then remember("closeness", S.closeness) end
    help("1.0 hugs your performance, 0.0 throws it away. ACE-Step ships this at 0.0, which "
      .. "turns 'transform' into 'invent something new' — hence the default here.")
  elseif S.mode == 3 then
    ch, S.track_len = ImGui.SliderInt(ctx, "Length (s)", math.floor(S.track_len), 10, 300)
    if ch then remember("track_len", S.track_len) end
    help("Describe the track in Caption: genre, mood, instrumentation. Nothing is selected and "
      .. "nothing is listened to — the text, key and tempo are the whole input.")
  else
    -- Repaint bounds come from the time selection, so show exactly what will be replaced.
    local rs, re = repaint_bounds(sel_item)
    if rs then
      note(COL_OK, string.format("replacing %.2fs to %.2fs of the item (%.2fs)", rs, re, re - rs))
    else
      note(COL_WARN, "No time selection over the item. Drag one in the arrange view — that "
        .. "range is what gets regenerated; everything outside it is kept.")
    end
  end

  ch, S.variants = ImGui.SliderInt(ctx, "Variants", S.variants, 1, 6)
  if ch then remember("variants", S.variants) end
  help("Each variant is a separate generation with its own seed, and arrives as a REAPER take "
    .. "on the same item. They run one after another (single worker), so six variants take "
    .. "six times as long.")

  ImGui.SeparatorText(ctx, "Musical context")

  -- Tempo is read from the project every frame unless overridden, so it follows REAPER.
  local project_tempo = reaper.Master_GetTempo()
  if not S.tempo_override then S.tempo = project_tempo end
  ImGui.BeginDisabled(ctx, not S.tempo_override)
  ch, S.tempo = ImGui.InputDouble(ctx, "Tempo", S.tempo, 1.0, 10.0, "%.2f")
  ImGui.EndDisabled(ctx)
  ImGui.SameLine(ctx)
  ch, S.tempo_override = ImGui.Checkbox(ctx, "override", S.tempo_override)
  if ch then remember("tempo_override", S.tempo_override and "1" or "0") end
  if not S.tempo_override then
    note(COL_DIM, string.format("following the project: %.2f bpm", project_tempo))
  end

  -- Left empty, ACE-Step infers the key. Explicit values are never overridden by its CoT —
  -- metadata is only filled in where the field is blank.
  ch, S.keyscale = ImGui.InputText(ctx, "Key", S.keyscale)
  if ch then remember("keyscale", S.keyscale) end
  if S.keyscale == "" then
    note(COL_DIM, "empty = let the model infer it (e.g. \"A minor\", \"F# major\")")
  end

  ImGui.SeparatorText(ctx, "Description")

  ch, S.caption = ImGui.InputText(ctx, "Caption", S.caption)
  if ch then remember("caption", S.caption) end
  help("What to generate. The model takes BOTH channels: the audio gives harmony, rhythm and "
    .. "timing; this text says what to make of it. Name the instrument, the playing style and "
    .. "the character — \"warm sustained string ensemble, slow bowed swells, legato\" beats "
    .. "\"strings\". Max 512 characters.")
  if S.mode == 3 and S.caption == "" then
    note(COL_BAD, "A full track is generated from this text alone — it cannot be empty.")
  end

  -- The negative prompt: what NOT to produce. The direct lever against the source bleeding into
  -- the result (a drums request came back carrying the reference's power chords).
  --
  -- It only applies to "Add a new part": `lm_negative_prompt` is an LM parameter, and upstream's
  -- `skip_lm_tasks = {cover, repaint, extract}` means the LM never runs for the other two modes.
  -- Greyed out rather than hidden, so it is obvious *why* it does nothing there.
  -- Hidden, not greyed out, where it cannot work: `lm_negative_prompt` is a language-model
  -- parameter and ACE-Step skips the LM for transform/repaint (skip_lm_tasks), with no
  -- DiT-level negative prompt anywhere. A control that does nothing is worse than no control.
  if S.mode == 0 or S.mode == 3 then
    ch, S.avoid = ImGui.InputText(ctx, "Avoid", S.avoid)
    if ch then remember("avoid", S.avoid) end
    help("What NOT to produce — the direct lever when the source keeps bleeding into the "
      .. "result (a drums request coming back carrying the reference's power chords). Beats "
      .. "turning 'Keep source' down, which degrades the audio instead.")
  else
    note(COL_DIM,
      "No negative prompt in this mode — say it positively in Caption (\"guitar only, no synth\").")
  end

  ch, S.use_reasynth = ImGui.Checkbox(ctx, "Use ReaSynth when the track has no instrument",
    S.use_reasynth)
  if ch then remember("use_reasynth", S.use_reasynth and "1" or "0") end
  help("MIDI becomes audio before the model hears it — ACE-Step has no MIDI input at all, it "
    .. "listens. If the track has no instrument, ReaSynth is borrowed for the render and "
    .. "removed immediately after. A thin synth tone is a poor stand-in for a real instrument, "
    .. "which is why this is opt-in.")
  ImGui.EndDisabled(ctx)

  ImGui.Spacing(ctx)
  -- Generate is disabled with nothing selected, and in repaint mode with no range to repaint:
  -- better a dead button than an error dialog. It also *says why* — a greyed-out button with no
  -- explanation is the most annoying thing a panel can do.
  local repaint_ready = S.mode ~= 2 or (repaint_bounds(sel_item) ~= nil)
  local text_ready = S.mode ~= 3 or S.caption ~= ""
  local blocked
  if needs_item and sel_item == nil then blocked = "select an item first"
  elseif not repaint_ready then blocked = "drag a time selection over the item"
  elseif not text_ready then blocked = "write a caption first" end

  ImGui.BeginDisabled(ctx, busy or blocked ~= nil)
  ImGui.PushStyleColor(ctx, ImGui.Col_Button, 0x2E7D32FF)
  ImGui.PushStyleColor(ctx, ImGui.Col_ButtonHovered, 0x43A047FF)
  ImGui.PushStyleColor(ctx, ImGui.Col_ButtonActive, 0x1B5E20FF)
  local verb = busy and "Working..."
    or (S.variants > 1 and string.format("Generate %d variants", S.variants) or "Generate")
  if ImGui.Button(ctx, verb, 170, 28) then generate() end
  ImGui.PopStyleColor(ctx, 3)
  ImGui.EndDisabled(ctx)
  ImGui.SameLine(ctx)
  ImGui.BeginDisabled(ctx, busy or S.placed == 0)
  if ImGui.Button(ctx, "One more", 90, 28) then generate() end   -- same settings, new seeds
  ImGui.EndDisabled(ctx)
  if blocked and not busy then
    ImGui.SameLine(ctx)
    note(COL_WARN, blocked)
  end

  ImGui.Separator(ctx)
  if busy then
    -- Finished takes are the only honest progress: how long one generation takes is not knowable
    -- up front, so a percentage of *time* would be invented. A percentage of *variants* is real.
    local done = S.takes_done or 0
    local frac = (S.variants > 0) and (done / S.variants) or 0
    local label
    if done > 0 then
      label = string.format("variant %d of %d   %.0fs", math.min(done + 1, S.variants),
        S.variants, S.elapsed)
    else
      label = string.format("%s   %.0fs", S.status, S.elapsed)
      frac = (S.elapsed % 3.0) / 3.0    -- nothing finished yet: animate rather than sit at zero
    end
    ImGui.PushStyleColor(ctx, ImGui.Col_PlotHistogram, COL_ACCENT)
    ImGui.ProgressBar(ctx, frac, -1, 22, label)
    ImGui.PopStyleColor(ctx)
    note(COL_DIM, "job " .. tostring(S.job_id) .. "  —  REAPER stays usable")
    if S.variants > 1 then
      note(COL_DIM, "Variants run one after another (single worker), so expect roughly a "
        .. "minute or two each on this card.")
    end
  else
    note(COL_DIM, "status: " .. S.status)
  end
  if S.vram then
    -- Peak against the physical card, not the budget: on a full generation this sits near 96%,
    -- which is worth seeing rather than being surprised by an OOM later.
    local pct = math.floor(S.vram / 8151 * 100)
    note(pct > 95 and COL_WARN or COL_DIM,
      string.format("VRAM peak: %d MB of 8151 (%d%%)", S.vram, pct))
  end
  if S.note ~= "" then
    note(S.note:match("[Ff]ailed") and COL_BAD or COL_WARN, S.note)
  end

  -- Auditioning the variants. REAPER only draws the ACTIVE take, so three variants look like
  -- one item and `T` is invisible unless you already know about it. These buttons make the
  -- comparison explicit and say which one is sounding.
  local idx, n = take_state()
  if idx then
    ImGui.SeparatorText(ctx, string.format("Variants (%d)", n))

    -- One button per variant, the active one lit. Prev/Next alone never showed *how many* there
    -- were — "I generated three and only see one" was the complaint that prompted this, and the
    -- answer is that REAPER draws only the active take. A row of lit/unlit numbers says it at a
    -- glance and makes any variant one click away instead of several.
    for i = 0, n - 1 do
      if i > 0 then ImGui.SameLine(ctx) end
      local active = (i == idx)
      if active then
        ImGui.PushStyleColor(ctx, ImGui.Col_Button, COL_ACCENT)
        ImGui.PushStyleColor(ctx, ImGui.Col_ButtonHovered, COL_ACCENT)
      end
      if ImGui.Button(ctx, tostring(i + 1), 34, 26) and not active then
        switch_take(i - idx)                  -- switch_take is relative
      end
      if active then ImGui.PopStyleColor(ctx, 2) end
    end

    ImGui.SameLine(ctx)
    ImGui.Dummy(ctx, 8, 0)
    ImGui.SameLine(ctx)
    if ImGui.Button(ctx, "Play", 60, 26) then
      reaper.SetEditCurPos(reaper.GetMediaItemInfo_Value(S.item, "D_POSITION"), true, true)
      reaper.CSurf_OnPlay()                   -- named API rather than command id 1007
    end
    ImGui.SameLine(ctx)
    -- "Sounds strange" is hard to act on; "33 ms of jitter against a 16 ms floor, and more
    -- instructions will not fix it" is. The measurement already existed — this surfaces it.
    if ImGui.Button(ctx, "Check", 60, 26) then
      local tempo = S.tempo_override and S.tempo or reaper.Master_GetTempo()
      local r = http("GET", string.format("%s/jobs/%s/takes/%d/report?bpm=%.4f",
        API, S.last_job or "", idx + 1, tempo))
      reaper.ClearConsole()
      msg("Take report — variant " .. (idx + 1))
      msg((r or "no reply"):gsub('\\n', '\n'):gsub('^.*"report":"', ''):gsub('"}%s*$', ''))
    end
    help("Measures the take and says in words whether it is usable: tempo, drift, jitter "
      .. "against the detector's own noise floor, and whether more instructions would help. "
      .. "The report opens in the ReaScript console.")
    note(COL_DIM, string.format("variant %d of %d is sounding. REAPER draws only the active "
      .. "take — Options > Show all takes in lanes stacks them visually instead.", idx + 1, n))
  end
end

-- ------------------------------------------------------------------ loop
local function loop()
  if S.job_id then poll() end

  -- AlwaysAutoResize: the panel is compact and its height changes as status lines appear, so
  -- letting it fit its own content beats leaving a slab of empty space under the controls.
  ImGui.SetNextWindowSize(ctx, 470, 0, ImGui.Cond_FirstUseEver)
  local visible, open = ImGui.Begin(ctx, 'Studio Orchestrator', true,
    ImGui.WindowFlags_AlwaysAutoResize | ImGui.WindowFlags_NoCollapse)
  if visible then
    draw()
    ImGui.End(ctx)
  end
  if open then reaper.defer(loop) end
end

reaper.defer(loop)
