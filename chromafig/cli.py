from __future__ import annotations

import argparse
import sys
import threading
import webbrowser

import matplotlib

# Figures are drawn on matplotlib.figure.Figure directly; pin the non-GUI backend
# so a frozen build never tries to load a GUI toolkit.
matplotlib.use("Agg")

from chromafig import __version__  # noqa: E402
from chromafig.webui.server import create_server  # noqa: E402

HANDSHAKE_PREFIX = "CHROMAFIG_URL"
# How long a stop waits for requests in progress (an export writing its files). A
# request still running after this is treated as stuck and given up. The desktop host
# waits a little longer than this before it kills the sidecar (SHUTDOWN_TIMEOUT).
DRAIN_TIMEOUT = 600.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chromafig",
        description="Open the chromafig browser app on this computer (127.0.0.1 only).",
    )
    parser.add_argument(
        "sequence",
        nargs="?",
        help="ChemStation sequence folder to open on start",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="TCP port on 127.0.0.1 (default 0: the OS picks a free port)",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="do not open a browser window",
    )
    parser.add_argument(
        "--sidecar",
        action="store_true",
        help=(
            f"run as a desktop-shell sidecar: print one '{HANDSHAKE_PREFIX} <url>' "
            "line, never open a browser, and exit on a 'quit' line or when stdin "
            "is closed"
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"chromafig {__version__}"
    )
    return parser


def _shutdown_on_quit(server) -> None:
    """stdin 에 'quit' 줄이 오거나 stdin 이 닫히면(부모가 죽은 경우) 서버를 끄는다."""

    def watch() -> None:
        try:
            for line in iter(sys.stdin.buffer.readline, b""):
                if line.strip() == b"quit":
                    break
        except (OSError, ValueError):
            pass
        server.shutdown()

    threading.Thread(target=watch, name="stdin-watch", daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    server = create_server(
        port=args.port, initial_path=None if args.sidecar else args.sequence
    )
    url = server.url
    if args.sidecar:
        print(f"{HANDSHAKE_PREFIX} {url}", flush=True)
        _shutdown_on_quit(server)
        # Opened after the handshake, so a slow sequence does not count against the
        # host's start-up limit; the page's first request waits in the listen queue.
        if args.sequence:
            server.open_initial(args.sequence)
    else:
        print(f"chromafig is running at {url}", flush=True)
        if server.state.error:
            print(f"Could not open {args.sequence}: {server.state.error}", flush=True)
        print("Press Ctrl+C to stop.", flush=True)
        if not args.no_browser and not webbrowser.open(url):
            print(f"No browser opened by itself. Open {url} in a browser.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.", flush=True)
    finally:
        running = server.drain(DRAIN_TIMEOUT)
        if running:
            print(
                f"Stopped with {running} request(s) still running after "
                f"{DRAIN_TIMEOUT:g} s.",
                file=sys.stderr,
                flush=True,
            )
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
