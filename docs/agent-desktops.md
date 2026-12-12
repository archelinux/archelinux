# Agent desktops

An agent desktop runs a separate Wayland compositor with its own windows, input, and browser profile. Open that entire desktop in a tile from your archelinux session. Close the tile and the task keeps running.

## Start a desktop

Select **arche-agent-desktop** in the installer, or install the optional package from the archelinux repository.

```sh
sudo pacman -S arche-agent-desktop
id=$(arche-agent-desktop start --name 'Browser review' --project "$PWD")
arche-agent-desktop launch "$id" -- foot
```

Use a project directory or a separate worktree for each agent that edits files. The selected directory is writable at `/project` in the task. Omit `--project` to work in a private home. Apps shipped as native Wayland clients can use `launch`. For a browser, install Firefox and run `arche-agent-desktop launch "$id" -- firefox`. Each desktop gets a fresh profile directory. Tasks start offline in a private network namespace. Install `passt` and add `--network` to `start` to let tasks make outbound connections. The network helper keeps host loopback and desktop sockets outside the task namespace. Services reachable over your network may still be reachable by the task.

The package includes a private Sway compositor that renders agent desktops in software. It runs on hosts using either Sway or SwayFX and needs no GPU render node. The packaged viewer uses the host's XWayland support under Sway. The supervisor is a transient user service and continues while the user's systemd manager is running. Session homes are temporary. Copy files you want to retain into the project before stopping the desktop.

## Watch and take over

Press **Super+Shift+A** to pick a desktop and an action. Run `swaymsg reload` once after installing into a running session. If you use a custom Sway config without the packaged includes, add this binding with an available shortcut.

```sway
bindsym $mod+Shift+a exec arche-agent-desktop pick
```

- **Watch** opens a read-only tile. You can close it, reopen it, or leave it open while the agent works.
- **Take over** opens an interactive viewer and pauses the agent's computer-use input. Close the interactive viewer to leave input paused.
- **Resume agent** returns control. The agent must request a new screenshot before its next input.

Terminal equivalents are `watch ID`, `take-over ID`, and `hand-back ID` on `arche-agent-desktop`. Run `list` or `status ID` for JSON state. Stop a session with `arche-agent-desktop stop ID`. If a compositor exits, the list shows the session as unavailable. Check `journalctl --user -u arche-agent-desktop-ID.service`, then stop the old session to remove its temporary files.

Custom viewers can use `watch --viewer /absolute/path/to/viewer ID` or the corresponding `take-over` command. The executable receives a local RFB socket path and either `watch` or `control` as two arguments. Keep the executable in the foreground for the lifetime of the viewer. The watch server disables remote input, and both servers disable resize requests. The default viewer disables clipboard transfer. Configure other trusted viewers to do the same.

## Connect a computer-use agent

Run the driver with `arche-agent-desktop run ID -- COMMAND …`. This launches it with a private home, a project mount if configured, and one Unix socket in `ARCHE_AGENT_SOCKET`. The driver controls its assigned desktop through that socket. Launch desktop apps separately with `launch`. The graphical apps share the session's display and should be trusted as occupants of that desktop.

The socket accepts one newline-delimited JSON request per connection. It responds with one newline-delimited JSON object containing `ok`. Connect directly from a driver or pipe a request into `arche-agent-desktop action` inside the driver sandbox.

| Operation | Fields |
|---|---|
| `observe` | Returns a base64-encoded PNG in `image`, dimensions and a `frame` token |
| `move`, `click` | `frame`, integer `x` and `y` in the screenshot, with a top-left origin. `click` accepts an optional `button` of `left`, `middle` or `right` |
| `scroll` | `frame`, `x`, `y`, signed `steps` from -20 to 20 excluding zero |
| `key` | `frame` and `keys`, an ordered chord of XKB names such as `["Control_L","a"]` |
| `text` | `frame` and `text`, up to 4096 characters |
| `status` | Returns desktop identity, dimensions and current input ownership |

Obtain a new frame before each input. The requested coordinates are physical pixels of the fixed 1280×800 desktop. Owner takeover invalidates outstanding tokens. While the owner has control, or the desktop is parked, actions return `paused` and observations contain a null token. Discard a rejected action and obtain a fresh frame after resuming.

For a local test without model credentials, launch Foot first and then run this driver from a shared project. It enters text into the focused app and writes screenshots before and after input.

```python
# Save as desktop-demo.py in the project.
import base64
import json
import os
from pathlib import Path
import socket
import time

def call(op, **fields):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.connect(os.environ["ARCHE_AGENT_SOCKET"])
        conn.sendall(json.dumps({"op": op, **fields}).encode() + b"\n")
        with conn.makefile("rb") as reply:
            result = json.load(reply)
    if not result["ok"]:
        raise RuntimeError(result["error"])
    return result

for op, fields in [
    ("click", {"x": 300, "y": 200}),
    ("text", {"text": "Hello from an agent desktop"}),
    ("key", {"keys": ["End"]}),
    ("scroll", {"x": 300, "y": 200, "steps": -1}),
]:
    frame = call("observe")
    if op == "click":
        Path("desktop-before.png").write_bytes(base64.b64decode(frame["image"]))
    call(op, frame=frame["frame"], **fields)
    time.sleep(0.15)
Path("desktop-after.png").write_bytes(base64.b64decode(call("observe")["image"]))
```

Run it with `arche-agent-desktop run "$id" -- python /project/desktop-demo.py`. Use the journal for the driver's output if it exits before creating the screenshots.
