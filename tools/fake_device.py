"""Fake serial devices for testing without the hub.

Creates N pseudo-terminals that act like consoles: they print a banner and a
periodic heartbeat, and echo back whatever you type (with a prompt on Enter).

    python tools/fake_device.py 3 --config demo.toml

prints the pty paths and writes a ready-to-use serialhub config.
"""

from __future__ import annotations

import argparse
import os
import selectors
import time
import tty


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("count", type=int, nargs="?", default=3)
    ap.add_argument("--config", help="write a serialhub config pointing at the ptys")
    ap.add_argument("--interval", type=float, default=5.0, help="heartbeat seconds")
    args = ap.parse_args()

    sel = selectors.DefaultSelector()
    devices = []
    for i in range(1, args.count + 1):
        master, slave = os.openpty()
        tty.setraw(slave)
        path = os.ttyname(slave)
        devices.append((i, master, slave, path))
        sel.register(master, selectors.EVENT_READ, i)
        os.write(master, f"\r\nfake-device-{i} ready\r\nfake{i}> ".encode())
        print(f"device {i}: {path}")

    if args.config:
        with open(args.config, "w") as f:
            f.write('[daemon]\nhost = "127.0.0.1"\nport = 7600\nlog_dir = "./logs"\n\n')
            for i, _, _, path in devices:
                f.write(f'[[port]]\nname = "fake{i:02d}"\nlabel = "Fake device {i}"\n'
                        f'device = "{path}"\nbaudrate = 9600\n\n')
        print(f"wrote {args.config}")

    print("Ctrl-C to stop")
    masters = {i: m for i, m, _, _ in devices}
    next_beat = time.time() + args.interval
    try:
        while True:
            for key, _ in sel.select(timeout=max(0, next_beat - time.time())):
                i, m = key.data, key.fileobj
                try:
                    data = os.read(m, 1024)
                except OSError:
                    continue
                for b in data:
                    if b in (13, 10):
                        os.write(m, f"\r\nfake{i}> ".encode())
                    elif b == 0x7F:
                        os.write(m, b"\b \b")
                    else:
                        os.write(m, bytes([b]))
            if time.time() >= next_beat:
                stamp = time.strftime("%H:%M:%S")
                for i, m in masters.items():
                    os.write(m, f"\r\n[{stamp}] fake-device-{i} heartbeat\r\nfake{i}> ".encode())
                next_beat = time.time() + args.interval
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
