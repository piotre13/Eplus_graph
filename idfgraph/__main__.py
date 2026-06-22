"""CLI entry point.

Usage:
    python -m idfgraph path/to/model.idf [--port 8000] [--idd Energy+.idd]
                                         [--no-browser]
"""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser

import uvicorn

from .server import create_app


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="idfgraph",
                                description="Interactive graph viewer for EnergyPlus IDF files")
    p.add_argument("idf", nargs="?", default=None,
                   help="optional .idf to preload; otherwise pick one in the UI")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--idd", default=None,
                   help="optional Energy+.idd for precise (hybrid) edges")
    p.add_argument("--no-browser", action="store_true",
                   help="do not auto-open the browser")
    args = p.parse_args(argv)

    app = create_app(args.idf, args.idd)
    url = f"http://{args.host}:{args.port}"
    print(f"\n  IDF Graph running")
    print(f"  {'preloaded ' + args.idf if args.idf else 'no file loaded — pick one in the browser'}")
    print(f"  Open: {url}\n  (Ctrl-C to stop)\n")

    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
