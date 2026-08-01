--[[
  Studio Orchestrator — Generate stem
  ==================================

  Select an item (audio OR MIDI), run this script, fill one dialog. Generated variants arrive as
  REAPER takes on a single item — press `T` to audition them.

  Architecture (SPEC §3.4) — this script is a *client of the public API*, nothing more:
    * no privileged endpoints; everything here is doable with curl or from the SPA that no
      longer exists
    * NO orchestrator logic in Lua — operation semantics, takes and the manifest are
      server-side. This file gathers context, POSTs a job, and places the result.
    * REAPER is an entry point, never a dependency: the system works without it.

  Three things this file gets right that are easy to get wrong:

  1. **REAPER stays responsive.** Generation takes minutes. A `while` loop with a sleep would
     freeze the whole DAW for that long, so polling runs through `reaper.defer()` — the script
     yields between checks and you can keep working.
  2. **Commas survive in the caption.** `GetUserInputs` returns one comma-separated string, so
     "punchy kick, tight snare" would be torn apart. The caption is the last field and the
     result is split only n-1 times, leaving the tail intact.
  3. **Insertion is verified, not assumed.** `InsertMedia` reports success even when REAPER
     silently creates nothing (a placeholder that looks like a .wav and is not one). Objects are
     counted before and after.

  Verified on this machine: curl.exe ships with Windows (Lua has no HTTP); MIDI must become
  audio first because ACE-Step conditions on audio, never MIDI (SPEC §8.9), and command 40209
  renders it through the track's instrument, after which the original take is restored.

  Install: copy into %APPDATA%\REAPER\Scripts\, then
  Actions ▸ Show action list ▸ New action ▸ Load ReaScript.
--]]

local API = "http://127.0.0.1:8000"
local TIMEOUT_SECONDS = 1800        -- generation on 8 GB is slow; be patient
local POLL_EVERY = 2.0              -- seconds between status checks
local TRACKS = "vocals,backing_vocals,drums,bass,guitar,keyboard,percussion,strings,synth,fx,brass,woodwinds"
local EXT = "StudioOrchestrator"    -- namespace for remembered settings

-- ---------------------------------------------------------------- utilities
local function msg(s) reaper.ShowConsoleMsg(tostring(s) .. "\n") end

local function fail(s)
  reaper.ShowMessageBox(tostring(s), "Studio Orchestrator", 0)
end

local function tmp_path(name)
  local dir = os.getenv("TEMP") or os.getenv("TMP") or "."
  return dir .. "\\so_" .. name
end

local function trim(s) return (tostring(s or ""):gsub("^%s+", ""):gsub("%s+$", "")) end

-- Settings survive between runs, so a second variation is two keystrokes rather than retyping
-- the caption. persist=true keeps them across REAPER restarts.
local function remember(key, value) reaper.SetExtState(EXT, key, tostring(value), true) end
local function recall(key, fallback)
  local v = reaper.GetExtState(EXT, key)
  if v == nil or v == "" then return fallback end
  return v
end

--- Split a GetUserInputs result into `n` fields, leaving commas in the LAST one alone.
local function split_fields(s, n)
  local out, start = {}, 1
  for _ = 1, n - 1 do
    local pos = s:find(",", start, true)
    if not pos then break end
    out[#out + 1] = s:sub(start, pos - 1)
    start = pos + 1
  end
  out[#out + 1] = s:sub(start)
  return out
end

local function run(cmd, timeout_ms)
  local out = reaper.ExecProcess(cmd, timeout_ms or 30000)
  if not out then return nil end
  local nl = out:find("\n")
  return nl and out:sub(nl + 1) or ""
end

-- curl writes to a file rather than stdout: avoids every quoting pitfall in ExecProcess.
local function http(method, url, body_file)
  local out_file = tmp_path("resp.json")
  local cmd = 'cmd.exe /C curl.exe -s -X ' .. method .. ' "' .. url .. '"'
  if body_file then
    cmd = cmd .. ' -H "Content-Type: application/json" --data-binary "@' .. body_file .. '"'
  end
  cmd = cmd .. ' -o "' .. out_file .. '"'
  run(cmd, 60000)
  local f = io.open(out_file, "rb")
  if not f then return nil end
  local text = f:read("*a"); f:close()
  return text
end

-- Minimal JSON field reads. Only a handful of known fields are ever needed, and keeping the Lua
-- side dumb is the point (SPEC §3.4).
local function jget(json, key)
  if not json then return nil end
  local s = json:match('"' .. key .. '"%s*:%s*"([^"]*)"')
  if s then return s end
  return json:match('"' .. key .. '"%s*:%s*([%-%d%.]+)')
end

local function json_escape(s)
  return (s:gsub("\\", "\\\\"):gsub('"', '\\"'))
end

-- ------------------------------------------------------- source audio
--- Return an absolute audio path for the selected item, rendering MIDI if needed.
local function source_audio_for(item)
  local take = reaper.GetActiveTake(item)
  if not take then return nil, "the selected item has no take" end

  if not reaper.TakeIsMIDI(take) then
    local path = reaper.GetMediaSourceFileName(reaper.GetMediaItemTake_Source(take), "")
    if path == "" then return nil, "could not resolve the item's audio file" end
    return path
  end

  -- MIDI: render through the track's instrument (SPEC §8.9).
  local track = reaper.GetMediaItem_Track(item)
  if reaper.TrackFX_GetInstrument(track) < 0 then
    return nil, "This is a MIDI item but its track has no instrument.\n\n"
      .. "ACE-Step conditions on audio, never MIDI, so the part must be rendered first.\n"
      .. "Add a VSTi to the track and run again."
  end

  reaper.Main_OnCommand(40289, 0)                 -- unselect all items
  reaper.SetMediaItemSelected(item, true)
  reaper.Main_OnCommand(40209, 0)                 -- apply track/take FX as new take

  local rendered = reaper.GetActiveTake(item)
  if not rendered or rendered == take then return nil, "rendering the MIDI item produced no take" end
  local path = reaper.GetMediaSourceFileName(reaper.GetMediaItemTake_Source(rendered), "")

  reaper.SetActiveTake(take)                      -- leave the project as the user had it
  if path == "" then return nil, "rendered take has no file on disk" end
  return path
end

-- ------------------------------------------------------- placing results
local function place_results(job_id, position)
  -- all_takes=true so every variant comes back, not only the selected one
  local exported = http("POST", API .. "/jobs/" .. job_id .. "/export?all_takes=true")
  if not exported then return fail("the job finished but exporting it failed") end

  local files = {}
  for path in exported:gmatch('"([^"]-%.[Ww][Aa][Vv])"') do
    local abs = path:gsub("\\\\", "\\")
    if reaper.file_exists(abs) then files[#files + 1] = abs end
  end
  table.sort(files)                               -- take_01, take_02, ... in order

  reaper.PreventUIRefresh(1)
  reaper.SetEditCurPos(position, false, false)    -- align the result with the source item

  local placed, rejected, item = 0, {}, nil
  for _, abs in ipairs(files) do
    local ok
    if not item then
      local before = reaper.CountTracks(0)
      reaper.InsertMedia(abs, 1)                  -- 1 = onto a new track
      ok = reaper.CountTracks(0) > before
      if ok then
        local track = reaper.GetTrack(0, reaper.CountTracks(0) - 1)
        item = track and reaper.GetTrackMediaItem(track, 0) or nil
        if item then
          reaper.Main_OnCommand(40289, 0)
          reaper.SetMediaItemSelected(item, true)
        end
      end
    else
      -- 3 = add to the selected item as another TAKE. This is the take switcher the old SPA
      -- plan called its central feature — REAPER's own, cycled with `T`.
      local before = reaper.CountTakes(item)
      reaper.InsertMedia(abs, 3)
      ok = reaper.CountTakes(item) > before
    end

    if ok then
      placed = placed + 1
      msg("  variant    : " .. abs)
    else
      rejected[#rejected + 1] = abs
      msg("  REJECTED   : " .. abs .. "  (REAPER could not read it as audio)")
    end
  end
  reaper.PreventUIRefresh(-1)
  reaper.UpdateArrange()

  if placed == 0 then
    local detail = "no audio came back at all"
    if #rejected > 0 then
      detail = "REAPER refused " .. #rejected .. " file(s) as unreadable audio:\n  "
        .. table.concat(rejected, "\n  ")
    end
    return fail("Job " .. job_id .. " finished, but nothing was inserted.\n\n" .. detail)
  end
  if placed > 1 then
    msg(string.format("  done       : %d variants as takes — press T to cycle them", placed))
  else
    msg("  done       : 1 file placed")
  end
end

-- ------------------------------------------------------- non-blocking wait
local watch = {}

local function poll()
  if reaper.time_precise() - watch.last < POLL_EVERY then
    reaper.defer(poll)                            -- yield; REAPER stays usable
    return
  end
  watch.last = reaper.time_precise()

  local elapsed = reaper.time_precise() - watch.started
  if elapsed > TIMEOUT_SECONDS then
    return fail("Job " .. watch.job_id .. " is still running after "
      .. math.floor(elapsed) .. "s. It may still finish — check the job log.")
  end

  local body = http("GET", API .. "/jobs/" .. watch.job_id)
  local status = jget(body or "", "status")

  if status == "done" then
    msg(string.format("  status     : done in %.0fs", elapsed))
    return place_results(watch.job_id, watch.position)
  elseif status == "failed" then
    return fail("Job " .. watch.job_id .. " failed.\n\n"
      .. "The step log in the job's workspace folder says why "
      .. "(logs/job.log if it died before any step ran).")
  end

  -- a heartbeat every ~15s, so a long generation does not look like a hang
  if elapsed - (watch.announced or 0) >= 15 then
    watch.announced = elapsed
    msg(string.format("  ... %s, %.0fs elapsed", status or "working", elapsed))
  end
  reaper.defer(poll)
end

-- ------------------------------------------------------------ main
local function main()
  local item = reaper.GetSelectedMediaItem(0, 0)
  if not item then
    return fail("Select the item to generate against first (your riff, audio or MIDI).")
  end

  -- One dialog, not three. Caption is LAST so its commas survive split_fields(); every field is
  -- prefilled from the previous run.
  local defaults = table.concat({
    recall("instrument", "drums"),
    recall("variants", "3"),
    recall("caption", ""),
  }, ",")
  local ok, answer = reaper.GetUserInputs(
    "Studio Orchestrator — generate stem", 3,
    "Instrument,Variants (1-6),Caption — describe the part,extrawidth=260", defaults)
  if not ok then return end

  local fields = split_fields(answer, 3)
  local instrument = trim(fields[1]):lower()
  local variants = math.max(1, math.min(6, math.floor(tonumber(trim(fields[2])) or 1)))
  local caption = trim(fields[3])

  if not (("," .. TRACKS .. ","):find("," .. instrument .. ",", 1, true)) then
    return fail("'" .. instrument .. "' is not an ACE-Step track.\n\nPick one of:\n\n"
      .. TRACKS:gsub(",", ", "))
  end

  remember("instrument", instrument)
  remember("variants", variants)
  remember("caption", caption)

  local audio, err = source_audio_for(item)
  if not audio then return fail(err) end

  -- Context the model conditions on. From MIDI these are exact rather than estimated, which is
  -- why the extra render is worth it (SPEC §8.9).
  local tempo = reaper.Master_GetTempo()
  local length = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
  local position = reaper.GetMediaItemInfo_Value(item, "D_POSITION")

  local caption_field = ""
  if caption ~= "" then
    caption_field = string.format(',"caption":"%s"', json_escape(caption))
  end
  local body = string.format(
    '{"inputs":{"reference":"%s"},"steps":[{"op":"stemgen","params":' ..
    '{"target_instrument":"%s","bpm":%.4f,"duration":%.3f,"variants":%d%s}}]}',
    json_escape(audio), instrument, tempo, length, variants, caption_field)

  local body_file = tmp_path("job.json")
  local bf = io.open(body_file, "wb")
  if not bf then return fail("cannot write a temp file for the request") end
  bf:write(body); bf:close()

  reaper.ClearConsole()
  msg("Studio Orchestrator")
  msg("  source     : " .. audio)
  msg("  instrument : " .. instrument .. "   variants: " .. variants)
  msg("  caption    : " .. (caption ~= "" and caption or "(server default)"))
  msg(string.format("  tempo      : %.2f bpm, %.2f s", tempo, length))

  local resp = http("POST", API .. "/jobs", body_file)
  if not resp then
    return fail("No reply from the orchestrator.\n\nIs it running on " .. API .. "?")
  end
  local job_id = jget(resp, "job_id")
  if not job_id then
    return fail("Unexpected reply from the API:\n\n" .. tostring(resp):sub(1, 400))
  end
  msg("  job        : " .. job_id)
  msg("  (REAPER stays usable while this runs)")

  watch.job_id = job_id
  watch.position = position
  watch.started = reaper.time_precise()
  watch.last = 0
  reaper.defer(poll)
end

main()
