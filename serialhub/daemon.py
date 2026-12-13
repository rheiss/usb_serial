"""The daemon: owns every serial port, keeps scrollback + logs, serves clients.

HTTP / WebSocket API (all clients -- TUI, attach, future web UI -- use this):

    GET  /api/ports                    -> JSON list of port status
    GET  /api/ports/{name}/tail?bytes=N -> raw bytes of recent scrollback
    WS   /ws/ports/{name}              -> on connect: scrollback (binary),
                                          then live output (binary).
                                          Server text frames are JSON events.
                                          Client binary frames are written to
                                          the port.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path

import serial
from aiohttp import WSMsgType, web

from .config import Config, DaemonConfig, PortConfig

log = logging.getLogger("serialhub")

CLIENT_QUEUE_MAX = 1024  # chunks; a client this far behind gets dropped


class PortWorker:
    def __init__(self, cfg: PortConfig, dcfg: DaemonConfig):
        self.cfg = cfg
        self.dcfg = dcfg
        self.buffer = bytearray()
        self.subscribers: set[asyncio.Queue] = set()
        self.ser: serial.Serial | None = None
        self.status = "starting"
        self.error: str | None = None
        self.rx_bytes = 0
        self.tx_bytes = 0
        self.last_rx: float | None = None
        self.opened_at: float | None = None
        self._log_fh = None
        self._log_day: str | None = None

    # ---- status -------------------------------------------------------
    def info(self) -> dict:
        c = self.cfg
        return {
            "name": c.name,
            "label": c.label,
            "device": c.device,
            "settings": f"{c.baudrate} {c.bytesize}{c.parity}{c.stopbits:g}",
            "status": self.status,
            "error": self.error,
            "rx_bytes": self.rx_bytes,
            "tx_bytes": self.tx_bytes,
            "last_rx": self.last_rx,
            "opened_at": self.opened_at,
            "clients": len(self.subscribers),
        }

    def _set_status(self, status: str, error: str | None = None) -> None:
        if status != self.status or error != self.error:
            self.status, self.error = status, error
            log.info("%s: %s%s", self.cfg.name, status, f" ({error})" if error else "")
            self._broadcast_event({"event": "status", "status": status, "error": error})

    # ---- main loop ----------------------------------------------------
    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            if not os.path.exists(self.cfg.device):
                self._set_status("missing", f"{self.cfg.device} not present")
                await asyncio.sleep(self.dcfg.reconnect_interval)
                continue
            try:
                self.ser = self._open()
            except (serial.SerialException, OSError, ValueError) as e:
                self._set_status("error", str(e))
                await asyncio.sleep(self.dcfg.reconnect_interval)
                continue

            self.opened_at = time.time()
            self._set_status("open")
            self._log_marker(f"opened {self.cfg.device} {self.info()['settings']}")
            lost: asyncio.Future = loop.create_future()
            fd = self.ser.fileno()

            def on_readable() -> None:
                try:
                    data = os.read(fd, 4096)
                except BlockingIOError:
                    return
                except OSError as e:
                    if not lost.done():
                        lost.set_result(str(e))
                    return
                if not data:
                    if not lost.done():
                        lost.set_result("device closed")
                    return
                self._on_rx(data)

            loop.add_reader(fd, on_readable)
            try:
                reason = await lost
            finally:
                loop.remove_reader(fd)
                self._close()
            self._set_status("lost", reason)
            self._log_marker(f"lost: {reason}")
            await asyncio.sleep(self.dcfg.reconnect_interval)

    def _open(self) -> serial.Serial:
        c = self.cfg
        return serial.Serial(
            c.device,
            baudrate=c.baudrate,
            bytesize=c.bytesize,
            parity=c.parity,
            stopbits=c.stopbits,
            rtscts=c.rtscts,
            xonxoff=c.xonxoff,
            timeout=0,
            write_timeout=2,
            exclusive=True,
        )

    def _close(self) -> None:
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser = None
        self.opened_at = None

    # ---- data ---------------------------------------------------------
    def _on_rx(self, data: bytes) -> None:
        self.rx_bytes += len(data)
        self.last_rx = time.time()
        self.buffer += data
        overflow = len(self.buffer) - self.dcfg.scrollback
        if overflow > 0:
            del self.buffer[:overflow]
        self._log_write(data)
        self._deliver(data)

    def _deliver(self, item: bytes | str) -> None:
        for q in list(self.subscribers):
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                # client is hopelessly behind: drop it (None = "disconnect")
                self.subscribers.discard(q)
                while not q.empty():
                    q.get_nowait()
                q.put_nowait(None)

    def write(self, data: bytes) -> bool:
        if self.ser is None:
            return False
        try:
            self.ser.write(data)
        except (serial.SerialException, OSError) as e:
            log.warning("%s: write failed: %s", self.cfg.name, e)
            return False
        self.tx_bytes += len(data)
        return True

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=CLIENT_QUEUE_MAX)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def _broadcast_event(self, event: dict) -> None:
        self._deliver(json.dumps(event))

    # ---- logging to disk ----------------------------------------------
    def _log_file(self):
        day = datetime.now().strftime("%Y-%m-%d")
        if day != self._log_day:
            if self._log_fh:
                self._log_fh.close()
            d = Path(self.dcfg.log_dir) / self.cfg.name
            d.mkdir(parents=True, exist_ok=True)
            self._log_fh = open(d / f"{day}.log", "ab", buffering=0)
            self._log_day = day
        return self._log_fh

    def _log_write(self, data: bytes) -> None:
        try:
            self._log_file().write(data)
        except OSError as e:
            log.warning("%s: log write failed: %s", self.cfg.name, e)

    def _log_marker(self, text: str) -> None:
        ts = datetime.now().isoformat(timespec="seconds")
        self._log_write(f"\n[serialhub {ts}] {text}\n".encode())


# ---- HTTP / WebSocket server -------------------------------------------

def build_app(config: Config) -> web.Application:
    workers = {pc.name: PortWorker(pc, config.daemon) for pc in config.ports}
    app = web.Application()
    app["workers"] = workers

    async def lifecycle(app: web.Application):
        tasks = [asyncio.create_task(w.run(), name=f"port:{n}") for n, w in workers.items()]
        yield
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for w in workers.values():
            w._close()

    app.cleanup_ctx.append(lifecycle)

    def get_worker(request: web.Request) -> PortWorker:
        name = request.match_info["name"]
        if name not in workers:
            raise web.HTTPNotFound(text=f"no such port: {name}")
        return workers[name]

    async def list_ports(request: web.Request):
        return web.json_response([w.info() for w in workers.values()])

    async def tail(request: web.Request):
        w = get_worker(request)
        n = max(0, min(int(request.query.get("bytes", 4096)), len(w.buffer)))
        return web.Response(body=bytes(w.buffer[-n:] if n else b""),
                            content_type="application/octet-stream")

    async def ws_port(request: web.Request):
        w = get_worker(request)
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        q = w.subscribe()
        await ws.send_str(json.dumps({"event": "hello", **w.info()}))
        if w.buffer and request.query.get("scrollback", "1") != "0":
            await ws.send_bytes(bytes(w.buffer))

        async def pump_out():
            while True:
                item = await q.get()
                if item is None:
                    await ws.close(message=b"client too slow")
                    return
                if isinstance(item, bytes):
                    await ws.send_bytes(item)
                else:
                    await ws.send_str(item)

        out_task = asyncio.create_task(pump_out())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    if not w.write(msg.data):
                        await ws.send_str(json.dumps({"event": "error", "error": "port not open"}))
                elif msg.type == WSMsgType.TEXT:
                    try:
                        cmd = json.loads(msg.data)
                    except ValueError:
                        continue
                    if cmd.get("cmd") == "break" and w.ser is not None:
                        await asyncio.to_thread(w.ser.send_break, 0.25)
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            out_task.cancel()
            w.unsubscribe(q)
        return ws

    app.router.add_get("/api/ports", list_ports)
    app.router.add_get("/api/ports/{name}/tail", tail)
    app.router.add_get("/ws/ports/{name}", ws_port)
    return app


def run_daemon(config: Config) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not config.ports:
        raise SystemExit("config has no [[port]] entries")
    log.info("serialhub: %d ports, listening on %s:%d, logs in %s",
             len(config.ports), config.daemon.host, config.daemon.port, config.daemon.log_dir)
    web.run_app(build_app(config), host=config.daemon.host, port=config.daemon.port,
                print=None)
