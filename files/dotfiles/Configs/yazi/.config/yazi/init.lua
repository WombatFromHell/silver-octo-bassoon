require("gvfs"):setup({})

if not os.getenv("YAZI_NO_SESSION") then
	require("session-mgr"):setup()
end

-- show link status
Status:children_add(function(self)
	local h = self._current.hovered
	if h and h.link_to then
		return " -> " .. tostring(h.link_to)
	else
		return ""
	end
end, 3300, Status.LEFT)

-- show user/group name
Status:children_add(function()
	local h = cx.active.current.hovered
	if not h or ya.target_family() ~= "unix" then
		return ""
	end

	return ui.Line({
		ui.Span(ya.user_name(h.cha.uid) or tostring(h.cha.uid)):fg("magenta"),
		":",
		ui.Span(ya.group_name(h.cha.gid) or tostring(h.cha.gid)):fg("magenta"),
		" ",
	})
end, 500, Status.RIGHT)

-- Publish the active tab's cwd to a tmux pane option whenever it changes
local function publish()
	if not os.getenv("TMUX") then
		return
	end
	Command("tmux"):arg("set-option"):arg("-p"):arg("@yazi_cwd"):arg(tostring(cx.active.current.cwd)):spawn()
end

ps.sub("cd", publish)
ps.sub("tab", publish) -- keep it correct when switching tabs
