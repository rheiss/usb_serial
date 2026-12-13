"""Raw terminal <-> port bridge via the daemon (like tio/screen, but shared).

Ctrl-] detaches.  Ctrl-] then b sends a serial BREAK.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import termios
import tty

import aiohttp

ESCAPE = b"\x1d"  # Ctrl-]


async def attach(base_url: str, name: str, scrollback: bool = True) -> int:
    url = f"{base_url}/ws/ports/{name}?scrollback={'1' if scrollback else '0'}"
    in_fd, out_fd = sys.stdin.fileno(), sys.stdout.fileno()
    if not os.isatty(in_fd):
        print("attach needs an interactive terminal", file=sys.stderr)
        return 2

    def say(text: str) -> None:
        os.write(out_fd, f"\r\n\x1b[7m[serialhub] {text}\x1b[0m\r\n".encode())

    try:
        session = aiohttp.ClientSession()
        ws = await session.ws_connect(url, heartbeat=30)
    except aiohttp.ClientError as e:
        await session.close()
        print(f"cannot connect to daemon at {base_url}: {e}", file=sys.stderr)
        return 1

    loop = asyncio.get_running_loop()
    keys: asyncio.Queue[bytes] = asyncio.Queue()
    old_attrs = termios.tcgetattr(in_fd)
    tty.setraw(in_fd)
    loop.add_reader(in_fd, lambda: keys.put_nowait(os.read(in_fd, 1024)))
    say(f"attached to {name} -- Ctrl-] q to detach, Ctrl-] b to send BREAK")

    async def keyboard() -> None:
        escaped = False
        while True:
            data = await keys.get()
            out = bytearray()
            for b in data:
                ch = bytes([b])
                if escaped:
                    escaped = False
                    if ch in (b"q", b".", ESCAPE):  # detach
                        if out:
                            await ws.send_bytes(bytes(out))
                        return
                    if ch == b"b":
                        await ws.send_str(json.dumps({"cmd": "break"}))
                        say("BREAK sent")
                        continue
                    # unknown: pass the escape char + key through
                    out += ESCAPE + ch
                elif ch == ESCAPE:
                    escaped = True
                else:
                    out += ch
            if out:
                await ws.send_bytes(bytes(out))

    async def screen() -> None:
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.BINARY:
                os.write(out_fd, msg.data)
            elif msg.type == aiohttp.WSMsgType.TEXT:
                ev = json.loads(msg.data)
                if ev.get("event") == "hello":
                    if ev["status"] != "open":
                        say(f"port is {ev['status']}: {ev.get('error') or ''}")
                elif ev.get("event") == "status":
                    say(f"port {ev['status']}" + (f": {ev['error']}" if ev.get("error") else ""))
                elif ev.get("event") == "error":
                    say(ev.get("error", "error"))
            else:
                break
        say("daemon closed the connection")

    tasks = [asyncio.create_task(keyboard()), asyncio.create_task(screen())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        loop.remove_reader(in_fd)
        termios.tcsetattr(in_fd, termios.TCSADRAIN, old_attrs)
        await ws.close()
        await session.close()
        print(f"\r\n[serialhub] detached from {name}")
    return 0
