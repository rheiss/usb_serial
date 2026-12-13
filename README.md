# serialhub

Console server + TUI for multi-port USB-to-RS232 hubs (built for the StarTech
ICUSB23216FD 16-port, daisy-chainable). Runs on macOS and Linux.

```
 USB hub(s) ── serialhub daemon ──┬── serialhub tui      (port menu)
               • owns all ports   ├── serialhub attach   (raw terminal, like tio)
               • scrollback       └── web UI (planned: xterm.js over the same WebSocket)
               • per-port logs
```

The daemon is the only thing that opens the ports (exclusively). Clients connect
over HTTP/WebSocket, so several can watch one port, and nothing is lost while
nobody is attached.

## Install

```sh
uv venv && uv pip install -e .        # or: python3 -m venv .venv && .venv/bin/pip install -e .
source .venv/bin/activate
```

## Setup

```sh
serialhub list                 # what USB serial ports are present
serialhub init-config --baud 9600   # writes ./serialhub.toml, one [[port]] per device
```

Edit `serialhub.toml` to give ports names, labels and per-port settings
(baudrate, bytesize, parity, stopbits, rtscts, xonxoff). Config is looked for at
`./serialhub.toml`, `~/.config/serialhub/serialhub.toml`, `/etc/serialhub/serialhub.toml`,
or `$SERIALHUB_CONFIG`, or pass `-c FILE`.

**Port numbering:** the order the OS enumerates the 16 ports may not match the
hub's printed labels. Plug a device into port 1, watch which row's RX counter
moves in the TUI, and rename the entries to match.

* **macOS:** devices are `/dev/cu.usbserial-…`. These names are stable. Use `cu.*`, never `tty.*`.
* **Linux:** `init-config` writes `/dev/serial/by-id/…` paths, because `/dev/ttyUSBn`
  can be renumbered. Your user needs to be in the `dialout` group (`uucp` on Arch).

## Run

```sh
serialhub daemon               # terminal 1 (or run under launchd/systemd)
serialhub tui                  # terminal 2: arrow keys, Enter = attach, q = quit
serialhub attach port03        # jump straight to one port
```

While attached: **Ctrl-] q** detaches (back to the menu), **Ctrl-] b** sends a BREAK.
Logs go to `~/.serialhub/logs/<port>/<YYYY-MM-DD>.log`.

## Try it without hardware

```sh
python tools/fake_device.py 3 --config demo.toml   # leave running
serialhub -c demo.toml daemon
serialhub -c demo.toml tui
```

## API (for the web UI / scripts)

| Method | Path | |
|---|---|---|
| GET | `/api/ports` | JSON status of every port |
| GET | `/api/ports/{name}/tail?bytes=N` | recent raw output |
| WS  | `/ws/ports/{name}?scrollback=1` | binary frames = port data both ways; text frames = JSON events (`hello`, `status`, `error`); send `{"cmd":"break"}` for BREAK |

The daemon binds to `127.0.0.1` by default. **There is no authentication yet.**
Don't bind it to `0.0.0.0` on an untrusted network.

## Roadmap

- [ ] Web UI: static page served by the daemon, port list + xterm.js terminals
- [ ] Auth (token / basic) before exposing on the network
- [ ] launchd plist + systemd unit
- [ ] Optional per-port TCP listeners (telnet/nc access, ser2net style)
- [ ] Log rotation/retention
