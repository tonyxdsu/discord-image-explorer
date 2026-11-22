"""Command line, and the entry point of the launcher .exe.

    python -m app index <export folder> [--data-dir DIR]
    python -m app serve [--data-dir DIR] [--dev] [--browser | --no-window] [--port N]
    python -m app fetch [--data-dir DIR]
    python -m app sign-out
    python -m app listing <recording.har> <export folder> [--no-download]

`index` imports every DiscordChatExporter JSON export in a folder, then embeds and reads the
images. `serve` opens the app in its own window; `--browser` and `--no-window` are for
development. `fetch` gets the images of a chat you open in the Discord window, straight from
Discord's own client, and indexes them; `sign-out` forgets that window's sign-in. `listing`
does the first half of a fetch from a recording of the client's traffic. Heavy imports (torch,
the web server, the window) happen inside the commands, so `--help` and argument errors answer
at once.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import APP_NAME, __version__
from .library import DATA_DIR_ENV, Library

log = logging.getLogger("app")

# Fixed, so the page keeps one address between runs. Chosen above Windows' ephemeral range,
# which on a PC with WSL or Hyper-V starts as low as 1024. If it is taken, any free port is used.
DEFAULT_PORT = 42871


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app", description=f"{APP_NAME} {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    data_dir_help = (f"where the library is kept (default: the {DATA_DIR_ENV} environment variable, "
                     r"else %%LOCALAPPDATA%%\DiscordImageExplorer)")

    index = commands.add_parser("index", help="import the exports in a folder, then index their images")
    index.add_argument("export_folder", help="folder that holds DiscordChatExporter JSON exports")
    index.add_argument("--data-dir", help=data_dir_help)
    index.add_argument("--rebuild-thumbnails", action="store_true",
                       help="make every thumbnail again, for after the thumbnail size has changed")
    index.set_defaults(run=run_index)

    serve = commands.add_parser("serve", help="open the app")
    serve.add_argument("--data-dir", help=data_dir_help)
    serve.add_argument("--dev", action="store_true", help='show the "this is the one I wanted" button')
    how = serve.add_mutually_exclusive_group()
    how.add_argument("--browser", action="store_true", help="open a browser tab instead of the app's window")
    how.add_argument("--no-window", action="store_true", help="only run the local server and print its address")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT, help="preferred port on 127.0.0.1 (default: %(default)s)")
    serve.set_defaults(run=run_serve)

    fetch = commands.add_parser(
        "fetch", help="get the images of a chat from Discord's own client, and index them",
        description="Opens the Discord window (Microsoft Edge on Discord's web client, with a profile of its own). "
                    "You sign in there and open a chat. The app then lists the chat's files through Discord's own "
                    "search, downloads the images without a login, and indexes them. Automating a user account "
                    "is against Discord's terms of service: use it at your own risk.")
    fetch.add_argument("--data-dir", help=data_dir_help)
    fetch.add_argument("--to", metavar="FOLDER", help="where fetched chats are kept (default: `chats` in the data directory)")
    fetch.add_argument("--no-index", action="store_true", help="fetch only; run `index` on the folder later")
    fetch.add_argument("--port", type=int, help=argparse.SUPPRESS)
    fetch.add_argument("--also-host", action="append", default=[], help=argparse.SUPPRESS)  # a test page's address
    fetch.set_defaults(run=run_fetch)

    sign_out = commands.add_parser(
        "sign-out", help="forget the Discord window's sign-in",
        description="Closes the Discord window and deletes its profile folder, which is where Edge keeps the sign-in.")
    sign_out.add_argument("--port", type=int, help=argparse.SUPPRESS)
    sign_out.set_defaults(run=run_sign_out)

    listing = commands.add_parser(
        "listing", help="write an export folder from a recording of Discord's own image search",
        description="Reads the result pages of a has:image search from a HAR file (saved from the Network tab "
                    "of the developer tools while paging through the results), downloads the image files they "
                    "list from Discord's file servers, and writes a folder that `index` can read. No login is "
                    "used. Download links last less than a day, so run this soon after recording.")
    listing.add_argument("recording", help="the HAR file")
    listing.add_argument("export_folder", help="folder to write into; created if missing")
    listing.add_argument("--no-download", action="store_true",
                         help="write the export without fetching the image files")
    listing.set_defaults(run=run_listing)

    args = parser.parse_args(argv)
    return args.run(args)


def run_index(args: argparse.Namespace) -> int:
    # A Windows console, or a pipe, may not be able to print every character in a file name.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    folder = Path(args.export_folder)
    if not folder.is_dir():
        print(f"Not a folder: {folder}", file=sys.stderr)
        return 2
    from .importer import import_folder
    from .indexer import index_library

    library = Library(args.data_dir).open()
    started = time.perf_counter()
    imported = import_folder(library, folder, report=print, rebuild_thumbnails=args.rebuild_thumbnails)
    if imported.chats == 0:
        print(f"No DiscordChatExporter JSON exports found in {folder}", file=sys.stderr)
        return 1
    try:
        index_library(library, report=print)
    except KeyboardInterrupt:
        print("Stopped. Finished work is saved; run the same command to continue.", file=sys.stderr)
        return 130
    counts = library.counts()
    print(f"Library: {counts['images']} images from {counts['chats']} chat(s), {counts['embedded']} embedded, "
          f"{counts['ocr_done']} read for text, in {library.dir} ({time.perf_counter() - started:.1f} s)")
    return 0


def run_listing(args: argparse.Namespace) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    from .listing import read_har, write_listing

    try:
        recording = read_har(Path(args.recording))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Not a readable HAR recording: {args.recording} ({type(error).__name__})", file=sys.stderr)
        return 2
    if recording.with_login:
        print(f"WARNING: this recording contains your Discord login ({recording.with_login} requests carry it). "
              "It is not used or copied here, but anyone who gets the file can use your account. Delete the "
              'file when this is done, and save future recordings with the default "sanitized" export.',
              file=sys.stderr)
    if recording.server_pages:
        print(f"{recording.server_pages} result page(s) of a server-wide search were skipped: "
              "only direct and group chats are read so far.", file=sys.stderr)
    if recording.unreadable:
        print(f"{recording.unreadable} search response(s) had failed or were saved without their content.",
              file=sys.stderr)
    if not recording.pages:
        print(f"No image-search result pages found in {args.recording}", file=sys.stderr)
        return 1
    try:
        write_listing(recording.pages, Path(args.export_folder), download=not args.no_download,
                      has=recording.has, report=print)
    except KeyboardInterrupt:
        print("Stopped. Files already fetched are kept; run the same command to continue.", file=sys.stderr)
        return 130
    print(f"Written to {args.export_folder}. To add it to the library: python -m app index <that folder>")
    return 0


WARNING = ("Automating a user account is against Discord's terms of service, so use this at your own risk. "
           "This app never uses your access token: it works Discord's own web client in a browser with real "
           "clicks and key presses, the way a person would.")
WARNED_FILE = "fetch-warned.json"


def run_fetch(args: argparse.Namespace) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    import json
    from datetime import datetime

    from . import discord_window as window
    from .fetch import Stopped, fetch_chat, note_trouble, staying_away

    def ask(question: str) -> str:
        try:
            return input(question)
        except EOFError:
            return "q"

    library = Library(args.data_dir).open()
    folder = Path(args.to) if args.to else library.dir / "chats"
    port = args.port or window.DEFAULT_PORT
    away = staying_away(library.dir)
    if away:
        left, sign = away
        back = datetime.fromtimestamp(time.time() + left)
        print(f"The last fetch ended on {sign}. To keep the account out of trouble, fetch stays away until "
              f"{back:%H:%M} ({max(1, round(left / 60))} minute(s) from now).", file=sys.stderr)
        return 3

    # The warning comes once for each sign-in: a profile folder made anew counts as a new one.
    profile, warned = window.default_profile(), library.dir / WARNED_FILE
    made = profile.stat().st_ctime if profile.is_dir() else None
    try:
        seen = json.loads(warned.read_text(encoding="utf-8")).get("profile_made")
    except (OSError, ValueError, AttributeError):
        seen = None
    if made is None or seen != made:
        print(WARNING)
        if ask("Type yes to go on: ").strip().lower() != "yes":
            print("Nothing was fetched.")
            return 1

    if window.browser_info(port) is None:
        if window.find_edge() is None:
            print("Microsoft Edge was not found on this PC. Fetching needs it.", file=sys.stderr)
            return 1
        if not window.open_window(port):
            print("Edge started but could not be reached. If a Discord window from an earlier run is still open, "
                  "close it and run this again.", file=sys.stderr)
            return 1
    if profile.is_dir():
        warned.write_text(json.dumps({"profile_made": profile.stat().st_ctime}), encoding="utf-8")
    state = window.window_on_show(port)
    if state:
        window.bring_to_front(state["handle"])
    print("The Discord window is open. Sign in there if it asks.")

    result = None
    while result is None:
        if ask("Open the chat you want in the Discord window, then press Enter here (q to quit): ").strip().lower() == "q":
            window.close_window(port)
            return 0
        try:
            result = fetch_chat(port, folder, print, ask, hosts=(*window.CLIENT_HOSTS, *args.also_host))
        except Stopped as stop:
            print(stop)
    stop, files = result.stopped, result.files
    if result.declined:
        print("Nothing was fetched.")
    if files is not None:
        print(f"{files.files:,} images listed, {files.downloaded:,} downloaded, {files.already_here:,} already here"
              + (f", {files.gone:,} no longer on Discord" if files.gone else "")
              + (f", {files.failed:,} failed" if files.failed else "") + ".")
    if stop is not None:
        print(f"The fetch stopped early: {stop}", file=sys.stderr)
        if stop.trouble:
            until = datetime.fromtimestamp(note_trouble(library.dir, stop.trouble, stop.wait))
            print(f"That is trouble: {stop.trouble}. Fetch stays away until {until:%H:%M}.", file=sys.stderr)
        elif files is not None and not result.complete:
            print("What it has is kept. Run fetch again to continue.", file=sys.stderr)
    if stop is not None and stop.keep_window:
        print("The Discord window is left open so you can see what Discord wants.")
    else:
        window.close_window(port)

    if files is None or args.no_index or not (files.downloaded or files.new_messages):
        return 0 if stop is None else 1
    from .importer import import_folder
    from .indexer import index_library

    imported = import_folder(library, folder, report=print)
    minutes = max(1, round(imported.new_images * 0.5 / 60))
    print(f"Indexing {imported.new_images:,} new images (about {minutes} minute(s); Ctrl+C keeps what is done).")
    try:
        index_library(library, report=print)
    except KeyboardInterrupt:
        print("Stopped. Finished work is saved; run `index` on the fetch folder to continue.", file=sys.stderr)
        return 130
    counts = library.counts()
    print(f"Library: {counts['images']:,} images from {counts['chats']} chat(s), {counts['embedded']:,} embedded. "
          "Restart the app to see the new ones.")
    return 0 if stop is None else 1


def run_sign_out(args: argparse.Namespace) -> int:
    import shutil

    from . import discord_window as window

    if window.close_window(args.port or window.DEFAULT_PORT):
        time.sleep(2)  # Edge lets go of the folder as it closes
    profile = window.default_profile()
    if not profile.is_dir():
        print("There is no sign-in to forget: the Discord window has not been used on this PC.")
        return 0
    for attempt in range(10):
        try:
            shutil.rmtree(profile)
            break
        except OSError:
            if attempt == 9:
                print(f"Could not delete {profile}. Close every Edge window that uses it and run this again.", file=sys.stderr)
                return 1
            time.sleep(0.5)
    print("Signed out on this PC: the Discord window's profile folder is deleted.")
    print("Discord itself still lists that session under Settings > Devices until you log it out there.")
    return 0


def run_serve(args: argparse.Namespace) -> int:
    library = Library(args.data_dir).open()
    setup_logging(library)
    # Opening the app must not call out to the internet. The model is read from the local
    # Hugging Face cache, which `index` filled; without this, every start asks the Hub
    # whether the cached files are current.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from .server import LocalServer, create_app

    server = LocalServer(create_app(library), args.port)
    url = server.url + ("?dev=1" if args.dev else "")
    log.info("version %s, data in %s, serving on %s", __version__, library.dir, server.url)

    if args.browser or args.no_window:
        print(f"{APP_NAME} is at {url}  (Ctrl+C stops it)", flush=True)
        if args.browser:
            threading.Timer(0.5, webbrowser.open, [url]).start()
        server.run()
        return 0

    from .window import open_window
    server.start()
    try:
        open_window(url, APP_NAME)  # returns when the window is closed
    finally:
        server.stop()
        log.info("stopped")
    # Left to itself, the interpreter now spends about eight seconds unloading .NET and CUDA,
    # holding the GPU memory all the while. The window is closed, the server has stopped and
    # the log is written, so leave at once.
    logging.shutdown()
    os._exit(0)


def setup_logging(library: Library) -> None:
    """Log to app.log in the data directory, and to the console when there is one.

    Log lines carry ids, counts and timings only: never message text, user names or search
    queries, so a log can be shared when something goes wrong.
    """
    handlers: list[logging.Handler] = [
        RotatingFileHandler(library.log_path, maxBytes=1_000_000, backupCount=1, encoding="utf-8")]
    if sys.stderr is not None and not isinstance(sys.stderr, _Discard):
        handlers.append(logging.StreamHandler())
    # Libraries may speak up only to warn; open_clip alone writes a dozen lines per start.
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers, force=True)
    for name in ("app", "uvicorn"):
        logging.getLogger(name).setLevel(logging.INFO)
    # On Windows, asyncio logs an error with a traceback whenever a browser drops a connection
    # it no longer needs. That is routine here, not a fault.
    logging.getLogger("asyncio").addFilter(
        lambda record: not (record.exc_info and isinstance(record.exc_info[1], ConnectionResetError)))

    def log_uncaught(exc_type, exc, tb):
        log.error("uncaught error", exc_info=(exc_type, exc, tb))

    sys.excepthook = log_uncaught
    threading.excepthook = lambda a: log.error(
        "uncaught error in thread %s", a.thread.name if a.thread else "?",
        exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


class _Discard:
    """Stands in for the console streams pythonw does not have, so a stray print cannot crash."""

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


def launch() -> int:
    """What the launcher .exe runs: `serve`, with any arguments given to the .exe.

    The launcher runs under pythonw, which has no console, so an error would vanish. It is
    written to app.log and shown in a message box instead.
    """
    if sys.stdout is None:
        sys.stdout = _Discard()
    if sys.stderr is None:
        sys.stderr = _Discard()
    try:
        return main(["serve", *sys.argv[1:]])
    except SystemExit as stop:  # argparse rejected the arguments
        if stop.code not in (0, None):
            _error_box(f"Unrecognised arguments: {' '.join(sys.argv[1:])}\n\n"
                       "Accepted: --dev, --data-dir <folder>, --port <number>")
        raise
    except Exception as error:
        log.exception("could not start")
        # Name the log only if there is one: the failure may be that the data folder is unreachable.
        log_file = next((handler.baseFilename for handler in logging.getLogger().handlers
                         if isinstance(handler, RotatingFileHandler)), None)
        _error_box(f"{APP_NAME} could not start.\n\n{type(error).__name__}: {error}"
                   + (f"\n\nDetails are in {log_file}" if log_file else ""))
        return 1


def _error_box(text: str) -> None:
    if sys.platform == "win32":
        import ctypes
        MB_ICONERROR, MB_SETFOREGROUND = 0x10, 0x10000
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, MB_ICONERROR | MB_SETFOREGROUND)


if __name__ == "__main__":
    sys.exit(main())
