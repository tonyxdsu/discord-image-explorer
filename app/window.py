"""The app's own window: the page, drawn by the web engine built into Windows (WebView2).

pywebview hosts the engine in an ordinary window with no address bar or tabs. The page is the
same one a browser would show. Only "Open in chat" differs: pywebview would hand a link that
opens a new tab to the default browser, so the page asks this module for a second window of
the app instead.
"""
from __future__ import annotations

import ctypes
import logging
import sys
from urllib.parse import urlsplit

import webview

from . import APP_NAME

log = logging.getLogger(__name__)

BACKGROUND = "#111214"       # the page's background, so the window never flashes white
CHAT_BACKGROUND = "#36393e"  # the background of DiscordChatExporter's dark HTML export


class _Bridge:
    """What the page may ask the window to do. pywebview exposes the public methods to the
    page's JavaScript as window.pywebview.api."""

    def __init__(self, origin: str):
        self._origin = origin

    def open_chat(self, path: str, title: str = "") -> bool:
        """Open a chat export, scrolled to a message, in a second window. Only this app's own
        /export/ pages are accepted, so the page cannot be made to open anything else."""
        if not isinstance(path, str) or not path.startswith("/export/"):
            return False
        chat = webview.create_window(f"{title} - {APP_NAME}" if title else APP_NAME, self._origin + path,
                                     width=1100, height=900, min_size=(480, 360),
                                     background_color=CHAT_BACKGROUND, text_select=True, zoomable=True)
        _match_title_bar(chat, CHAT_BACKGROUND)
        return True


def open_window(url: str, title: str) -> None:
    """Show the app, and return when its window has been closed."""
    parts = urlsplit(url)
    main = webview.create_window(title, url, js_api=_Bridge(f"{parts.scheme}://{parts.netloc}"),
                                 width=1500, height=950, min_size=(640, 480),
                                 background_color=BACKGROUND, text_select=True, zoomable=True)
    _match_title_bar(main, BACKGROUND)

    def close_chat_windows() -> None:
        log.info("window closed")
        for window in list(webview.windows):
            if window is not main:
                window.destroy()

    main.events.closed += close_chat_windows  # closing the app closes the chats it opened
    webview.start()
    log.info("window loop ended")


def _match_title_bar(window, color: str) -> None:
    """Colour the window's title bar like the page under it. Windows 11 takes the exact
    colour; Windows 10 only goes dark. Cosmetic, so a failure is ignored."""
    def apply() -> None:
        if sys.platform != "win32":
            return
        try:
            handle = ctypes.c_void_p(window.native.Handle.ToInt64())
            red, green, blue = (int(color[i:i + 2], 16) for i in (1, 3, 5))
            dark_mode, caption_color = 20, 35  # DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_CAPTION_COLOR
            for attribute, value in ((dark_mode, 1), (caption_color, red | green << 8 | blue << 16)):
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    handle, attribute, ctypes.byref(ctypes.c_int(value)), ctypes.sizeof(ctypes.c_int))
        except Exception:
            log.debug("could not colour the title bar", exc_info=True)

    window.events.shown += apply
