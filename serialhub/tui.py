"""Textual menu of ports. Enter attaches (raw terminal), Esc/q quits."""

from __future__ import annotations

import asyncio
import re
import sys
import time

import aiohttp
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import DataTable, Footer, Header, Log

ANSI_RE = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]")
STATUS_STYLE = {"open": "bold green", "missing": "dim", "error": "bold red", "lost": "yellow"}
COLUMNS = ("Name", "Label", "Device", "Settings", "Status", "RX", "TX", "Last RX", "Clients")


def _human(n: int) -> str:
    for unit in ("B", "K", "M", "G"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}T"


def _ago(ts: float | None) -> str:
    if not ts:
        return "-"
    s = int(time.time() - ts)
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def _clean_tail(raw: bytes) -> str:
    text = ANSI_RE.sub(b"", raw).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return text.decode("utf-8", errors="replace")


class SerialHubApp(App):
    TITLE = "serialhub"
    CSS = """
    DataTable { height: 1fr; }
    #preview { height: 40%; border-top: solid $accent; }
    """
    BINDINGS = [
        Binding("enter", "attach", "Attach"),
        Binding("r", "refresh", "Refresh"),
        Binding("q,escape", "quit", "Quit"),
    ]

    def __init__(self, base_url: str):
        super().__init__()
        self.base_url = base_url
        self.session: aiohttp.ClientSession | None = None
        self.ports: dict[str, dict] = {}
        self._busy = False

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(id="ports", cursor_type="row", zebra_stripes=True)
        yield Log(id="preview", highlight=False)
        yield Footer()

    async def on_mount(self) -> None:
        self.sub_title = self.base_url
        table = self.query_one(DataTable)
        for c in COLUMNS:
            table.add_column(c, key=c)
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3))
        await self.action_refresh()
        self.poller = self.set_interval(1.0, self.action_refresh)

    async def on_unmount(self) -> None:
        if self.session:
            await self.session.close()

    def _selected(self) -> str | None:
        table = self.query_one(DataTable)
        if table.row_count == 0:
            return None
        row_key, _ = table.coordinate_to_cell_key(table.cursor_coordinate)
        return row_key.value

    def _cells(self, p: dict) -> list:
        status = Text(p["status"], style=STATUS_STYLE.get(p["status"], ""))
        return [
            Text(p["name"], style="bold"), p["label"], p["device"], p["settings"], status,
            _human(p["rx_bytes"]), _human(p["tx_bytes"]), _ago(p["last_rx"]), str(p["clients"]),
        ]

    async def action_refresh(self) -> None:
        if self._busy or self.session is None:
            return
        self._busy = True
        try:
            async with self.session.get(f"{self.base_url}/api/ports") as r:
                data = await r.json()
            self.sub_title = self.base_url
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            self.sub_title = f"daemon unreachable at {self.base_url} ({type(e).__name__})"
            return
        finally:
            self._busy = False

        table = self.query_one(DataTable)
        names = [p["name"] for p in data]
        if names != list(self.ports):
            table.clear()
            for p in data:
                table.add_row(*self._cells(p), key=p["name"])
        else:
            for p in data:
                for col, val in zip(COLUMNS, self._cells(p)):
                    table.update_cell(p["name"], col, val)
        self.ports = {p["name"]: p for p in data}
        await self._update_preview()

    async def _update_preview(self) -> None:
        name = self._selected()
        log = self.query_one(Log)
        if not name or self.session is None:
            return
        try:
            async with self.session.get(f"{self.base_url}/api/ports/{name}/tail",
                                        params={"bytes": "4096"}) as r:
                raw = await r.read()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return
        p = self.ports.get(name, {})
        header = f"── {name} {p.get('label') or ''} [{p.get('status', '?')}] ── Enter to attach ──\n"
        log.clear()
        log.write(header + _clean_tail(raw))

    async def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        await self._update_preview()

    async def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        await self.action_attach()

    async def action_attach(self) -> None:
        name = self._selected()
        if not name:
            return
        self.poller.pause()
        try:
            with self.suspend():
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "serialhub", "attach", name, "--url", self.base_url
                )
                await proc.wait()
        finally:
            self.poller.resume()
        await self.action_refresh()


def run_tui(base_url: str) -> None:
    SerialHubApp(base_url).run()
