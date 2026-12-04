"""The MangaVibe window and menu bar icon of the Mac app (issue #375). launcher.py loads it on a Mac
(its desktop_module()); mac/make-app.py puts it in MangaVibe.app/Contents/Resources.

For now (step 2) there is no window yet: tray_available() is False, so the launcher opens MangaVibe
in the default browser and runs until it is ended (Activity Monitor, `kill`, logging out). Step 3
adds the pywebview (WKWebView) window and the menu bar icon.
"""

NO_WINDOW = "The Mac app has no window yet"  # launcher.py's log line when window_available() is False


def tray_available():
    """False until the menu bar icon is there: the launcher then uses the browser."""
    return False


def window_available():
    return False
