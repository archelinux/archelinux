-- archelinux Hyprland defaults (Litho Dark). ~/.config/hypr/hyprland.lua
-- loads this file first; settings and binds there override these. Do not
-- edit this copy: package updates replace it. To change a default binding,
-- call hl.unbind("ALT + D") in your file before binding the key again.
-- Restore your own file: arche-defaults reset hypr
-- Alt+Return: terminal; Alt+D: launcher; Alt+Shift+E: end session.

local mod = "ALT"
local terminal = "foot"
local menu = "fuzzel"
local lock = "swaylock -f -c 000000"

hl.monitor({ output = "", mode = "preferred", position = "auto", scale = "auto" })

hl.config({
    general = {
        gaps_in = 5,
        gaps_out = 9,
        border_size = 1,
        col = {
            active_border = "rgba(998f9fff)",
            inactive_border = "rgba(34363aff)",
        },
        resize_on_border = false,
        layout = "dwindle",
    },
    decoration = {
        rounding = 0,
        shadow = { enabled = false },
        blur = { enabled = false },
    },
    animations = { enabled = true },
    dwindle = { preserve_split = true },
    input = {
        -- To add layouts, set them in your file, for example:
        -- hl.config({ input = { kb_layout = "us,de" } })
        kb_layout = "us",
        follow_mouse = 1,
        touchpad = { natural_scroll = true },
    },
    misc = {
        force_default_wallpaper = 0,
        disable_hyprland_logo = true,
    },
})

hl.on("hyprland.start", function()
    hl.exec_cmd("swaybg -i /usr/share/arche/twin-blades.jpg -m fill")
    hl.exec_cmd("mako")
    hl.exec_cmd("/usr/lib/arche/arche-waybar hyprland")
    hl.exec_cmd("swayidle -w timeout 900 '" .. lock .. "' before-sleep '" .. lock .. "'")
end)

hl.bind(mod .. " + Return", hl.dsp.exec_cmd(terminal))
hl.bind(mod .. " + D", hl.dsp.exec_cmd(menu))
hl.bind(mod .. " + Escape", hl.dsp.exec_cmd(lock))
hl.bind(mod .. " + SHIFT + Q", hl.dsp.window.close())
hl.bind(mod .. " + SHIFT + E", hl.dsp.exit())
hl.bind(mod .. " + F", hl.dsp.window.fullscreen())
hl.bind(mod .. " + SHIFT + Space", hl.dsp.window.float({ action = "toggle" }))
hl.bind(mod .. " + E", hl.dsp.layout("togglesplit"))

for key, direction in pairs({ H = "left", J = "down", K = "up", L = "right" }) do
    hl.bind(mod .. " + " .. key, hl.dsp.focus({ direction = direction }))
    hl.bind(mod .. " + SHIFT + " .. key, hl.dsp.window.move({ direction = direction }))
end

for i = 1, 9 do
    hl.bind(mod .. " + " .. i, hl.dsp.focus({ workspace = i }))
    hl.bind(mod .. " + SHIFT + " .. i, hl.dsp.window.move({ workspace = i }))
end
hl.bind(mod .. " + Minus", hl.dsp.workspace.toggle_special("scratchpad"))
hl.bind(mod .. " + SHIFT + Minus", hl.dsp.window.move({ workspace = "special:scratchpad" }))

hl.bind(mod .. " + mouse:272", hl.dsp.window.drag(), { mouse = true })
hl.bind(mod .. " + mouse:273", hl.dsp.window.resize(), { mouse = true })

local media = { locked = true, repeating = true }
hl.bind("XF86AudioRaiseVolume", hl.dsp.exec_cmd("wpctl set-volume -l 1 @DEFAULT_AUDIO_SINK@ 5%+"), media)
hl.bind("XF86AudioLowerVolume", hl.dsp.exec_cmd("wpctl set-volume @DEFAULT_AUDIO_SINK@ 5%-"), media)
hl.bind("XF86AudioMute", hl.dsp.exec_cmd("wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle"), { locked = true })
hl.bind("XF86AudioMicMute", hl.dsp.exec_cmd("wpctl set-mute @DEFAULT_AUDIO_SOURCE@ toggle"), { locked = true })
hl.bind("XF86AudioPlay", hl.dsp.exec_cmd("playerctl play-pause"), { locked = true })
hl.bind("XF86AudioNext", hl.dsp.exec_cmd("playerctl next"), { locked = true })
hl.bind("XF86AudioPrev", hl.dsp.exec_cmd("playerctl previous"), { locked = true })
hl.bind("XF86MonBrightnessUp", hl.dsp.exec_cmd("brightnessctl -q set +5%"), media)
hl.bind("XF86MonBrightnessDown", hl.dsp.exec_cmd("brightnessctl -q set 5%-"), media)
