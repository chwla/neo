"""Neo on a Linux desktop: no icon, because many desktops have no place for one.

Started again it opens the browser. It is quit on its page (Settings), and ``neo ask`` opens the
small window: the system's keyboard settings can give that a shortcut, which no app may do itself
under Wayland.
"""

from __future__ import annotations

import shutil
import signal
import subprocess
import sys
import webbrowser

from app.desk.keeper import Keeper

#: Browsers that can show a page as a window without the browser around it.
_BROWSERS = (
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "brave-browser",
    "microsoft-edge", "microsoft-edge-stable", "vivaldi",
)


def say(words: str) -> None:
    print(words, file=sys.stderr)
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "--app-name=Neo", "Neo", words], check=False, timeout=10)


def small_window(address: str) -> None:
    browser = next((found for name in _BROWSERS if (found := shutil.which(name))), None)
    if browser is None:
        webbrowser.open(address)
        return
    subprocess.Popen(
        [browser, f"--app={address}", "--window-size=640,620"], start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def run(keeper: Keeper, show: bool = True) -> int:
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    keeper.start()
    try:
        while True:
            message = keeper.heard.get()
            if message.get("ready") and show:
                show = False
                webbrowser.open(keeper.address)
            elif "window" in message:
                small_window(keeper.address + message["window"])
            elif "browser" in message:
                webbrowser.open(keeper.address + message["browser"])
            elif message.get("quit"):
                break
            elif "stopped" in message:
                say(message["stopped"])
                return 1
    except KeyboardInterrupt:
        pass
    keeper.quit()
    return 0
