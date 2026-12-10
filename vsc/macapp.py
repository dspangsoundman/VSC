"""VSC as a Mac program: a Dock icon and a menu bar item around the recorder service.

Open the app to start VSC; its page opens in the web browser. Click the Dock icon or
"Open VSC" in the menu bar to bring the page back. Quit from either place: a recording
in progress is closed properly first, and every way of quitting asks before it stops one.
"""
import os
import threading
import webbrowser

import rumps

from vsc import service as S

boot = {"error": None}


def url():
    host = S.cfg.get("bind") or "127.0.0.1"
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return "http://%s:%s/" % (host, S.cfg.get("port"))


def run_service():
    try:
        S.main()
    except Exception as e:          # most often: the port is taken (VSC is already open)
        boot["error"] = str(e)


def clock(sec):
    sec = int(sec or 0)
    return "%d:%02d:%02d" % (sec // 3600, sec // 60 % 60, sec % 60) if sec >= 3600 else "%d:%02d" % (sec // 60, sec % 60)


class VSCApp(rumps.App):
    def __init__(self):
        super().__init__("VSC", quit_button=None)
        self.status = rumps.MenuItem("Starting…")
        self.updates = rumps.MenuItem("Check for updates…", callback=self.open_updates)
        self.menu = [rumps.MenuItem("Open VSC", callback=self.open_page), None, self.status, None,
                     rumps.MenuItem("Version %s" % S.__version__), self.updates, rumps.MenuItem("Quit VSC", callback=self.quit_app)]
        self.told = False
        self.thread = None
        rumps.events.before_quit.register(shut_down)
        self.timer = rumps.Timer(self.tick, 1)
        self.timer.start()
        self.opened = bool(os.environ.get("VSC_NO_OPEN"))

    def open_page(self, _=None):
        webbrowser.open(url())

    def open_updates(self, _=None):
        webbrowser.open(url() + "settings#updates")

    def tick(self, _):
        if S.upd.get("quit"):                     # the new version is in place: make way for it
            S.upd["quit"] = False
            rumps.quit_application()
            return
        new = S.upd["latest"]["version"] if S.upd.get("latest") and S.upd["latest"].get("newer") else None
        want = "Update to %s…" % new if new else "Check for updates…"
        if self.updates.title != want:
            self.updates.title = want
        if self.thread is None and not self.told:
            if not self.start():
                return
        if boot["error"] and not self.told:
            self.told = True
            rumps.alert("VSC could not start", "%s\n\nIf VSC is already open, use that one." % boot["error"])
            rumps.quit_application()
            return
        if not self.thread or not self.thread.is_alive():
            return
        state = S.st.get("state")
        if state == "recording" and S.st.get("paused"):
            self.title = "❙❙ VSC"
            self.status.title = "Paused  %s" % clock(S.state().get("seconds"))
        elif state == "recording":
            self.title = "● VSC"
            self.status.title = "Recording  %s" % clock(S.state().get("seconds"))
        elif S.pl.get("state") == "playing":
            self.title = "▶ VSC"
            self.status.title = "Playing"
        else:
            self.title = "VSC"
            self.status.title = "Ready"
        if not self.opened and S.cfg.get("port"):
            self.opened = True
            self.open_page()

    def start(self):
        """Sort out the page's port, then start the service. False when this copy should not run."""
        try:
            what, port = S.port_plan()
        except Exception as e:
            boot["error"] = str(e)
            self.thread = threading.Thread(target=lambda: None)
            return True
        if what == "running":                     # VSC is already open: show that one
            self.told = True
            self.open_page()
            rumps.quit_application()
            return False
        if what == "moved":
            rumps.alert("VSC is using port %d" % port,
                        "Another program on this Mac already uses the usual port, so VSC moved to the next free one.\n\n"
                        "Its page is now %s\n\nYou can pick a different port in Setup." % url())
        self.thread = threading.Thread(target=run_service, daemon=True)
        self.thread.start()
        shut_down.thread = self.thread
        return True

    def quit_app(self, _=None):
        rumps.quit_application()          # asks first while recording: see _ask_before_quit


def shut_down():
    """Runs on every way out (menu, Dock, Cmd-Q, log-out): the service closes its files first."""
    S.stop.set()
    t = getattr(shut_down, "thread", None)
    if t:
        t.join(20)


def _dock_click():
    """A click on the Dock icon opens the page, like reopening a window."""
    try:
        import objc
        from rumps import rumps as R

        def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
            webbrowser.open(url())
            return False

        objc.classAddMethods(R.NSApp, [applicationShouldHandleReopen_hasVisibleWindows_])
    except Exception:
        pass


def _ask_before_quit():
    """Every way of quitting (menu bar, Dock, Cmd-Q, log-out) asks first while a recording is running."""
    try:
        import objc
        from rumps import rumps as R

        def applicationShouldTerminate_(self, app):
            if S.st.get("state") == "recording":
                paused = S.st.get("paused")
                if rumps.alert("VSC is recording" if not paused else "VSC has a paused recording",
                               "Are you sure you want to quit? Quitting stops the recording and closes its files. It cannot be continued afterwards.",
                               ok="Stop and quit", cancel="Keep recording") != 1:
                    return 0              # NSTerminateCancel
            return 1                      # NSTerminateNow

        objc.classAddMethods(R.NSApp, [applicationShouldTerminate_])
    except Exception:
        pass


def _stay_awake():
    """Keep macOS from napping the app or sleeping the Mac while VSC is open."""
    try:
        from Foundation import NSProcessInfo
        opts = 0x00FFFFFF | (1 << 20)       # user initiated + no idle system sleep
        return NSProcessInfo.processInfo().beginActivityWithOptions_reason_(opts, "VSC records in the background")
    except Exception:
        return None


def main():
    S.load_cfg()
    keep = _stay_awake()
    _dock_click()
    _ask_before_quit()
    VSCApp().run()
    return keep


if __name__ == "__main__":
    main()
