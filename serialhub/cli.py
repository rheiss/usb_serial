from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from .config import load_config


def _base_url(args) -> str:
    if getattr(args, "url", None):
        return args.url.rstrip("/")
    return load_config(args.config, required=False).daemon.url


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="serialhub", description="Multi-port serial console server + TUI")
    ap.add_argument("-c", "--config", help="config file (default: ./serialhub.toml, "
                    "~/.config/serialhub/serialhub.toml, $SERIALHUB_CONFIG)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="list USB serial ports found on this machine")
    p.add_argument("--all", action="store_true", help="include non-USB ports")

    p = sub.add_parser("init-config", help="write a starter config from discovered ports")
    p.add_argument("-o", "--out", default="serialhub.toml")
    p.add_argument("--baud", type=int, default=9600)
    p.add_argument("--all", action="store_true", help="include non-USB ports")
    p.add_argument("--force", action="store_true", help="overwrite existing file")

    sub.add_parser("daemon", help="run the console server (owns the ports)")

    p = sub.add_parser("tui", help="port menu (connects to the daemon)")
    p.add_argument("--url", help="daemon URL, e.g. http://127.0.0.1:7600")

    p = sub.add_parser("attach", help="raw terminal on one port (Ctrl-] q detaches)")
    p.add_argument("name")
    p.add_argument("--url", help="daemon URL")
    p.add_argument("--no-scrollback", action="store_true")

    args = ap.parse_args(argv)

    try:
        if args.cmd == "list":
            from .discover import discover, format_table
            print(format_table(discover(args.all)))

        elif args.cmd == "init-config":
            from .discover import discover, format_table, generate_config
            ports = discover(args.all)
            print(format_table(ports))
            if not ports:
                sys.exit(1)
            out = Path(args.out)
            if out.exists() and not args.force:
                sys.exit(f"{out} exists; use --force to overwrite")
            out.write_text(generate_config(ports, args.baud))
            print(f"\nwrote {out} with {len(ports)} ports")

        elif args.cmd == "daemon":
            from .daemon import run_daemon
            run_daemon(load_config(args.config))

        elif args.cmd == "tui":
            from .tui import run_tui
            run_tui(_base_url(args))

        elif args.cmd == "attach":
            from .attach import attach
            sys.exit(asyncio.run(attach(_base_url(args), args.name, not args.no_scrollback)))

    except (FileNotFoundError, ValueError) as e:
        sys.exit(f"serialhub: {e}")
    except KeyboardInterrupt:
        pass
