-- ─────────────────────────────────────────────────────────────────────────────
-- Constants
-- ─────────────────────────────────────────────────────────────────────────────
local PLUGIN_NAME = "Squish"
-- Stamped by `make build` (same contract as the .sh sources); keep this exact
-- declaration — the Makefile grep guard fails the build if it drifts.
local VERSION = "1.6.15"
local DEFAULT_TIMEOUT = 3.0
local DEFAULT_SQUISH_CMD = "squish"
local DEFAULT_UNSQUISH_CMD = "unsquish"

local NOTIFY_IDS = {
	BUILD = "squish-build",
	EXTRACT = "squish-extract",
	MOUNT = "squish-mount",
	UNMOUNT = "squish-unmount",
	VERIFY = "squish-verify",
}

local MESSAGES = {
	BUILD_SUCCESS = function(target)
		return "Built: " .. target
	end,
	BUILD_ERROR = "Build failed",
	EXTRACT_SUCCESS = "Extracted successfully",
	EXTRACT_ERROR = "Extraction failed",
	MOUNT_SUCCESS = "Mounted successfully",
	MOUNT_ERROR = "Mount failed",
	UNMOUNT_SUCCESS = "Unmounted successfully",
	UNMOUNT_ERROR = "Unmount failed",
	START_UNMOUNT = "Attempting to unmount...",
	VERIFY_SUCCESS = "Checksum verified",
	VERIFY_ERROR = "Checksum mismatch",
	-- exit code 2 from squish/unsquish means the run was stopped, not broken
	CANCELLED = "Cancelled",
	NO_SELECTION = "No item selected",
	NEED_SQSH = "Select a .sqsh file",
	FILE_NOT_FOUND = function(url)
		return "File does not exist: " .. url
	end,
	UNKNOWN_ACTION = function(a)
		return "Unknown action: " .. a
	end,
	USAGE = "Usage: squish -- <build|build-pick|extract|extract-pick|verify|mount|unmount|unmount-tracked|jump>",
	CMD_FAILED = "Failed to execute command",
}

local CONFIG = {
	timeout = DEFAULT_TIMEOUT,
	squish_cmd = DEFAULT_SQUISH_CMD,
	unsquish_cmd = DEFAULT_UNSQUISH_CMD,
}

-- ─────────────────────────────────────────────────────────────────────────────
-- Sync context for accessing cx
-- ─────────────────────────────────────────────────────────────────────────────
local get_hovered = ya.sync(function()
	local h = cx.active.current.hovered
	if not h then
		return nil
	end
	return {
		url = tostring(h.url),
		name = h.name,
		is_dir = h.cha.is_dir,
	}
end)

-- ponytail: cx.active.selected is a map, so item order is arbitrary;
-- fine for bundling into an archive. Falls back to the hovered item
-- (like dnd.lua does) so a single hover still builds
local get_selected = ya.sync(function()
	local items = {}
	-- ponytail: cx.active.selected iterates as (index, url); capture the value.
	-- .url guards both Url values and File values across yazi versions.
	for _, u in pairs(cx.active.selected) do
		items[#items + 1] = tostring(u.url or u)
	end
	if #items == 0 then
		local h = cx.active.current.hovered
		if h then
			items[#items + 1] = tostring(h.url)
		end
	end
	return items
end)

-- ─────────────────────────────────────────────────────────────────────────────
-- Helpers
-- ─────────────────────────────────────────────────────────────────────────────
local function notify(content, level, id)
	ya.notify({
		title = PLUGIN_NAME,
		content = content,
		level = level or "info",
		timeout = CONFIG.timeout,
		id = id,
	})
end

local function is_sqsh_file(path)
	local lower = path:lower()
	return lower:match("%.sqsh$") or lower:match("%.squashfs$")
end

local function parse_list_mounts_line(line)
	local archive, mountpoint = line:match("^(.-)%s*%->%s*(.+)$")
	if archive and mountpoint then
		return archive, mountpoint
	end
	return nil, nil
end

local function get_mountpoint_display(mountpoint)
	return mountpoint:match("([^/]+)[/]?$") or mountpoint
end

local function get_tracked_mounts()
	local mounts = {}
	local handle = io.popen(CONFIG.squish_cmd .. " --list-mounts 2>/dev/null")
	if not handle then
		return mounts
	end

	for line in handle:lines() do
		local archive, mountpoint = parse_list_mounts_line(line)
		if archive and mountpoint then
			table.insert(mounts, {
				archive = archive,
				mountpoint = mountpoint,
				display = get_mountpoint_display(mountpoint),
			})
		end
	end
	handle:close()
	return mounts
end

local function validate_build(items)
	if #items == 0 then
		return false, MESSAGES.NO_SELECTION
	end
	return true
end

local function validate_hovered(h)
	if not h then
		return false, MESSAGES.NO_SELECTION
	end

	if not is_sqsh_file(h.url) then
		return false, MESSAGES.NEED_SQSH
	end

	local cha = fs.cha(Url(h.url))
	if not cha then
		return false, MESSAGES.FILE_NOT_FOUND(h.url)
	end

	return true
end

-- ponytail: fetch + validate the hovered file in one step so every
-- file-action handler stays a single line and can't forget validation.
local function get_validated_hovered()
	local h = get_hovered()
	local ok, err = validate_hovered(h)
	if not ok then
		notify(err, "error")
		return nil
	end
	return h
end

-- ─────────────────────────────────────────────────────────────────────────────
-- Command Builders
-- ─────────────────────────────────────────────────────────────────────────────
-- ponytail: `level` mirrors squish -c; nil omits the flag so squish keeps
-- its own default, like the CLI's blank-answer behavior.
local function build_squish_cmd(items, target, level)
	local sources = {}
	for _, u in ipairs(items) do
		table.insert(sources, ya.quote(u))
	end
	-- -f is the plugin default: the target comes from a prompt or an inferred
	-- name, so a collision means overwrite (fresh), not dodge.
	local cmd =
		string.format("%s --pipe -f %s -o %s", CONFIG.squish_cmd, table.concat(sources, " "), ya.quote(target))
	if level then
		cmd = cmd .. " -c " .. level
	end
	return cmd
end

-- force adds -f: replace a non-empty output directory instead of refusing.
local function build_unsquish_cmd(file_url, extract_path, force)
	local flag = force and " -f" or ""
	if extract_path and extract_path ~= "" then
		return string.format("%s --pipe%s -o %s %s", CONFIG.unsquish_cmd, flag, ya.quote(extract_path), ya.quote(file_url))
	end
	return string.format("%s --pipe%s %s", CONFIG.unsquish_cmd, flag, ya.quote(file_url))
end

local function build_mount_cmd(file_url)
	return string.format("%s --pipe -m %s", CONFIG.squish_cmd, ya.quote(file_url))
end

local function build_unmount_cmd(file_url)
	return string.format("%s -u %s", CONFIG.squish_cmd, ya.quote(file_url))
end

local function build_verify_cmd(file_url)
	-- --pipe so the hash phase and the hash-file phases reach this plugin as progress.
	return string.format("%s --pipe --check %s", CONFIG.squish_cmd, ya.quote(file_url))
end

-- ─────────────────────────────────────────────────────────────────────────────
-- Command Execution
-- ─────────────────────────────────────────────────────────────────────────────
-- ponytail: squish prints its own "Compression failed" wrapper as the LAST
-- stderr line; the real cause is the underlying tool's error just before it.
-- Show the last few lines so mksquashfs's message isn't masked.
local function err_detail(lines)
	local n = #lines
	if n == 0 then
		return nil
	end
	local start = math.max(1, n - 2)
	local out = {}
	for i = start, n do
		out[#out + 1] = lines[i]
	end
	return table.concat(out, " | ")
end

-- ponytail: squish/unsquish mark each progress phase with a `phase <name>` line
-- on stdout, then stream bare 0-100 percentages. One custom task per phase
-- (extract.lua precedent): workload = 100 once, then processed deltas — the
-- scheduler sums them cumulatively, so a gauge needs no throttling.
local PHASE_LABELS = {
	hash = "Hashing:",
	["hashfile-read"] = "Reading hash file...",
	["hashfile-write"] = "Writing hash file...",
}

local function run_with_pipe_progress(cmd_str, title_start)
	local child, err = Command("sh"):arg({ "-c", cmd_str }):stdout(Command.PIPED):stderr(Command.PIPED):spawn()
	if not child then
		return false, MESSAGES.CMD_FAILED
	end

	-- A child scope, not the entry's: pane `C` cancels it without tearing down
	-- the entry, whose Lua-state teardown would SIGKILL the child before this
	-- loop could act (see .pi/HANDOFF-yazi-child-terminate.md). This handle is
	-- the cancel poll and is never handed over — ya.task consumes the scope
	-- userdata it is given (mlua take), so each task gets a fresh child below.
	local scope = rt.scope():child()
	local task, last = nil, 0
	local err_lines = {}

	-- Succeeds whatever task is open, then opens the next one.
	local function spawn_task(label)
		if task then
			task:succeed()
		end
		task = ya.task("custom", { scope = rt.scope():child(), progress = true })
			:name(PLUGIN_NAME .. ": " .. label):spawn()
		task:progress({ workload = 100 })
		task:log(label)
		last = 0
	end

	while true do
		if scope:cancelled() then
			-- SIGTERM reaches the script's trap, which takes the backend's
			-- process group down with it; (false, err) on an already-reaped
			-- child is tolerated — wait() below still reaps.
			child:terminate()
			break
		end
		-- event 3 = timeout (nothing read): falls through to the no-op below;
		-- the loop top re-checks for cancellation, so silent phases cancel live.
		local line, event = child:read_line_with({ timeout = 250 })
		if event == 2 then
			break
		elseif event == 1 then
			local msg = line and line:match("^%s*(.-)%s*$")
			if msg and msg ~= "" then
				err_lines[#err_lines + 1] = msg
			end
		else
			-- yazi keeps the trailing newline, so neither `phase` nor a percentage
			-- matches unless the line is trimmed first.
			local msg = line and line:match("^%s*(.-)%s*$")
			local phase = msg and msg:match("^phase (%S+)$")
			if phase then
				spawn_task(PHASE_LABELS[phase] or title_start)
			else
				local pct = tonumber(msg)
				if pct and pct >= 0 and pct <= 100 then
					-- Lazy start: build's compression streams bare percentages before
					-- any phase marker (and its hash is silent without `pv`).
					if not task then
						spawn_task(title_start)
					end
					-- processed is a delta, never absolute; clamp so a rewind cannot
					-- underflow into mlua's u64 error.
					task:progress({ processed = math.max(0, pct - last) })
					last = pct
				elseif task and msg then
					-- Defensive: stdout is a closed protocol (bare ints + phase markers),
					-- so this is unreachable today; a future line surfaces in inspect.
					task:log(msg)
				end
			end
		end
	end

	local status = child:wait()
	local success = status and status.success
	-- Close the gauge to 100% before succeeding: silent phases (the hash file)
	-- stream no percentages at all, so their task would otherwise linger at 0%.
	-- Never fail() here: exit 2 is a cancel, and the final notification is the
	-- outcome channel; a failed gauge would misreport both. On failure the open
	-- task is left for the scope teardown to drop, so no task lingers in the pane.
	if success and task then
		task:progress({ processed = 100 - last })
		task:succeed()
	end
	local detail
	if not success then
		detail = err_detail(err_lines) or (err and tostring(err)) or "no output"
	end
	return success, detail, status and status.code
end

-- ponytail: do_refresh emits a yazi refresh on success — used uniformly by
-- mount/unmount so a freshly created mountpoint/dir is shown without a manual
-- reload. build/extract use run_progress_op which always refreshes.
local function run_simple_command(cmd_str, notify_id, start_msg, success_msg, error_msg, do_refresh)
	notify(start_msg, "info", notify_id)
	local child = Command("sh"):arg({ "-c", cmd_str }):stdout(Command.PIPED):stderr(Command.PIPED):spawn()
	if not child then
		notify(error_msg, "error", notify_id)
		return false
	end

	local out = child:wait_with_output()
	if not out then
		notify(error_msg, "error", notify_id)
		return false
	end

	local success = out.status and out.status.success
	if success then
		notify(success_msg, "info", notify_id)
		if do_refresh then
			ya.emit("refresh", {})
		end
	else
		local detail = out.stderr and out.stderr:match("[^\n]*%S[^\n]*%s*$") or ""
		notify(error_msg .. (detail ~= "" and (": " .. detail) or ""), "error", notify_id)
	end

	return success
end

-- ponytail: build/extract/verify/mount share this tail. Progress rides the
-- per-phase tasks in run_with_pipe_progress; only the result notifies.
local function run_progress_op(cmd, id, title, success_msg, error_msg)
	local success, detail, code = run_with_pipe_progress(cmd, title)
	if success then
		notify(success_msg, "info", id)
		ya.emit("refresh", {})
	elseif code == 2 then
		-- a stopped run cleaned up its own partial output; that is not a failure
		notify(MESSAGES.CANCELLED, "info", id)
		ya.emit("refresh", {})
	else
		notify(error_msg .. ": " .. (detail or "unknown"), "error", id)
	end
	return success
end

-- ─────────────────────────────────────────────────────────────────────────────
-- Operations
-- ─────────────────────────────────────────────────────────────────────────────
-- ponytail: date-named in the first item's parent dir; on collision
-- squish falls back to its archive-YYYYMMDD-N naming
local function default_build_target(items)
	if #items == 1 then
		return items[1] .. ".sqsh"
	end
	local parent = tostring(Url(items[1]).parent)
	return parent .. "/archive-" .. os.date("%Y%m%d") .. ".sqsh"
end

-- The build tail shared by both actions: run squish with the chosen target
-- and optional level, reporting under the same messages either way.
local function do_build(items, target, level)
	run_progress_op(
		build_squish_cmd(items, target, level),
		NOTIFY_IDS.BUILD,
		"Building:",
		MESSAGES.BUILD_SUCCESS(target),
		MESSAGES.BUILD_ERROR
	)
end

local function run_build(items)
	do_build(items, default_build_target(items))
end

-- ponytail: replicates squish --prompt's two questions as yazi input boxes.
-- The CLI can't prompt in --pipe mode (its dialog renderers are yad/zenity only).
-- A blank name falls back to default_build_target — the same "inferred" answer
-- the desktop form gives; a blank level omits -c so squish keeps its default.
local function run_build_pick(items)
	local name, ev = ya.input({
		title = "Archive name:",
		pos = { "center", w = 50 },
		value = default_build_target(items),
	})
	if ev ~= 1 then
		return
	end

	local level, ev2 = ya.input({
		title = "Compression level (blank = squish default):",
		pos = { "center", w = 50 },
		value = "",
	})
	if ev2 ~= 1 then
		return
	end
	level = level:match("^%s*(.-)%s*$") or ""
	if level ~= "" and not level:match("^%d+$") then
		notify("Compression level must be a number", "error")
		return
	end

	local target = name ~= "" and name or default_build_target(items)
	-- A name typed without the suffix is still the archive we write, so give it one.
	if not target:match("%.sqsh$") then
		target = target .. ".sqsh"
	end

	do_build(items, target, level ~= "" and level or nil)
end

local function run_extract(file_url, extract_path, force)
	local cmd = build_unsquish_cmd(file_url, extract_path, force)
	run_progress_op(cmd, NOTIFY_IDS.EXTRACT, "Extracting:", MESSAGES.EXTRACT_SUCCESS, MESSAGES.EXTRACT_ERROR)
end

local function run_extract_pick(file_url)
	local default_path = file_url:gsub("%.[^.]+$", "")
	local value, event = ya.input({
		title = "Extract to:",
		pos = { "center", w = 50 },
		value = default_path,
	})

	if event ~= 1 or not value or value == "" then
		return
	end

	-- extract-pick is the overwrite flow: -f replaces a non-empty target dir.
	run_extract(file_url, value, true)
end

local function run_mount(file_url)
	local cmd = build_mount_cmd(file_url)
	run_progress_op(cmd, NOTIFY_IDS.MOUNT, "Mounting:", MESSAGES.MOUNT_SUCCESS, MESSAGES.MOUNT_ERROR)
end

local function run_unmount(file_url)
	local cmd = build_unmount_cmd(file_url)
	run_simple_command(
		cmd,
		NOTIFY_IDS.UNMOUNT,
		MESSAGES.START_UNMOUNT,
		MESSAGES.UNMOUNT_SUCCESS,
		MESSAGES.UNMOUNT_ERROR,
		true
	)
end

-- ponytail: unmount-tracked and jump share the same selection UI; pick once
-- and let each caller decide what to do with the chosen mount.
local function pick_tracked_mount(title)
	local mounts = get_tracked_mounts()
	if #mounts == 0 then
		notify("No tracked mounts found", "warn")
		return nil
	end

	local cands = {}
	for i, m in ipairs(mounts) do
		local archive_name = m.archive:match("([^/]+)$") or m.archive
		table.insert(cands, { on = tostring(i), desc = string.format("%s -> %s/", archive_name, m.display) })
	end

	local idx = ya.which({ title = title, cands = cands })
	return idx and mounts[idx] or nil
end

local function run_unmount_tracked()
	local m = pick_tracked_mount("Unmount tracked mount")
	if not m then
		return
	end
	run_simple_command(
		build_unmount_cmd(m.archive),
		NOTIFY_IDS.UNMOUNT,
		MESSAGES.START_UNMOUNT,
		MESSAGES.UNMOUNT_SUCCESS,
		MESSAGES.UNMOUNT_ERROR,
		true
	)
end

local function run_jump()
	local m = pick_tracked_mount("Jump to mount")
	if not m then
		return
	end
	ya.emit("tab_create", { tostring(Url(m.mountpoint)) })
end

-- ─────────────────────────────────────────────────────────────────────────────
-- Action dispatcher (composition pattern)
-- ─────────────────────────────────────────────────────────────────────────────
local ACTIONS = {
	build = function()
		local items = get_selected()
		local ok, err = validate_build(items)
		if not ok then
			notify(err, "error")
			return
		end
		run_build(items)
	end,
	["build-pick"] = function()
		local items = get_selected()
		local ok, err = validate_build(items)
		if not ok then
			notify(err, "error")
			return
		end
		run_build_pick(items)
	end,
	extract = function(job)
		local h = get_validated_hovered()
		if not h then
			return
		end
		run_extract(h.url, job.args[2])
	end,
	["extract-pick"] = function()
		local h = get_validated_hovered()
		if not h then
			return
		end
		run_extract_pick(h.url)
	end,
	verify = function()
		local h = get_validated_hovered()
		if not h then
			return
		end
		run_progress_op(build_verify_cmd(h.url), NOTIFY_IDS.VERIFY, "Verifying:",
			MESSAGES.VERIFY_SUCCESS, MESSAGES.VERIFY_ERROR)
	end,
	mount = function()
		local h = get_validated_hovered()
		if not h then
			return
		end
		run_mount(h.url)
	end,
	unmount = function()
		local h = get_validated_hovered()
		if not h then
			return
		end
		run_unmount(h.url)
	end,
	["unmount-tracked"] = function()
		run_unmount_tracked()
	end,
	jump = function()
		run_jump()
	end,
}

-- ─────────────────────────────────────────────────────────────────────────────
-- Setup & Entry
-- ─────────────────────────────────────────────────────────────────────────────
local M = {}

-- ponytail: yazi's spawned processes may not inherit the interactive shell's
-- PATH (~/.local/bin); resolve a bare name against the common user-install
-- location so `squish` is found without manual config. Absolute paths and
-- explicit opts pass through untouched.
local function resolve_exe(name)
	if name:match("/") then
		return name
	end
	local home = os.getenv("HOME") or ""
	for _, dir in ipairs({ home .. "/.local/bin", "/usr/local/bin" }) do
		local ok, cha = pcall(fs.cha, Url(dir .. "/" .. name))
		if ok and cha then
			return dir .. "/" .. name
		end
	end
	return name
end

function M.setup(_, opts)
	opts = opts or {}
	CONFIG.timeout = opts.timeout or DEFAULT_TIMEOUT
	CONFIG.squish_cmd = resolve_exe(opts.squish_cmd or DEFAULT_SQUISH_CMD)
	CONFIG.unsquish_cmd = resolve_exe(opts.unsquish_cmd or DEFAULT_UNSQUISH_CMD)
end

function M.entry(_, job)
	local action = job.args and job.args[1]
	if not action then
		notify(MESSAGES.USAGE, "error")
		return
	end

	local handler = ACTIONS[action]
	if not handler then
		notify(MESSAGES.UNKNOWN_ACTION(action), "error")
		return
	end

	handler(job)
end

return M
