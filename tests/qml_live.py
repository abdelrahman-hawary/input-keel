#!/usr/bin/env python3
"""Load the real QML bridge in the test compositor against a fake backend.

The production Fcitx service and existing shortcuts are never called. Tests the
installed KDE QML types, transient failure recovery, and service lifecycle; no keys are injected.
"""
import os
from pathlib import Path
import tempfile

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

DBusGMainLoop(set_as_default=True)
bus = dbus.SessionBus()
loop = GLib.MainLoop()
project = Path(__file__).resolve().parents[1]
backend_name = "org.kde.EnglishGuardTestBackend"
plugin = "englishguard-qml-test"
scripting = dbus.Interface(bus.get_object("org.kde.KWin", "/Scripting", introspect=False),
                           "org.kde.kwin.Scripting")
shortcuts = dbus.Interface(bus.get_object("org.kde.kglobalaccel", "/component/kwin", introspect=False),
                           "org.kde.kglobalaccel.Component")
predicate = lambda: False


class Backend(dbus.service.Object):
    def __init__(self):
        super().__init__(bus, "/englishguard")
        self.windows = []
        self.toggles = 0
        self.queries = 0
        self.ready = True
        self.fail_next_set_window = False
        self.fail_next_toggle = False

    def event(self):
        if predicate():
            loop.quit()

    @dbus.service.method("org.kde.EnglishGuard1", in_signature="", out_signature="b")
    def Ready(self):
        self.queries += 1
        self.event()
        return self.ready

    @dbus.service.method("org.kde.EnglishGuard1", in_signature="sss", out_signature="")
    def SetWindow(self, desktop, resource_class, resource_name):
        if self.fail_next_set_window:
            self.fail_next_set_window = False
            raise dbus.DBusException("Simulated transient SetWindow error")
        self.windows.append((str(desktop), str(resource_class), str(resource_name)))
        self.event()

    @dbus.service.method("org.kde.EnglishGuard1", in_signature="", out_signature="")
    def Toggle(self):
        if self.fail_next_toggle:
            self.fail_next_toggle = False
            raise dbus.DBusException("Simulated transient Toggle error")
        self.toggles += 1
        self.event()

    @dbus.service.signal("org.kde.EnglishGuard1", signature="")
    def Loaded(self):
        pass

    @dbus.service.signal("org.kde.EnglishGuard1", signature="")
    def PolicyChanged(self):
        pass


backend = Backend()


def wait_for(condition):
    global predicate
    predicate = condition
    if not condition():
        timer = GLib.timeout_add(4000, lambda: (loop.quit(), False)[1])
        loop.run()
        if GLib.MainContext.default().find_source_by_id(timer) is not None:
            GLib.source_remove(timer)
    predicate = lambda: False
    assert condition(), "QML bridge did not produce the expected event"


def settle(ms=200):
    wait = GLib.MainLoop()
    GLib.timeout_add(ms, lambda: (wait.quit(), False)[1])
    wait.run()


def own():
    assert bus.request_name(backend_name, dbus.bus.NAME_FLAG_DO_NOT_QUEUE) == dbus.bus.REQUEST_NAME_REPLY_PRIMARY_OWNER


def main():
    assert not bus.name_has_owner(backend_name), "Another QML test backend is running"
    assert not scripting.isScriptLoaded(plugin, signature="s"), "Another QML test script is running"
    source = (project / "package/contents/ui/main.qml").read_text()
    source = source.replace("org.fcitx.Fcitx5", backend_name)
    source = source.replace('"English Guard Language Toggle Backward"', '"Input Keel Probe Backward"')
    source = source.replace('"English Guard Language Toggle"', '"Input Keel Probe Toggle"')
    source = source.replace('"Meta+Shift+Space"', '""').replace('"Meta+Space"', '""')
    qmlcache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "kwin/qmlcache"
    before_cache = set(qmlcache.glob("*.qmlc")) if qmlcache.is_dir() else set()
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".qml", prefix="englishguard-qml-") as file:
            file.write(source)
            file.flush()

            def load():
                index = scripting.loadDeclarativeScript(file.name, plugin, signature="ss")
                assert index >= 0
                scripting.start()

            load()
            settle()
            assert backend.queries == 0, "Bridge contacted an unavailable service"
            own()
            wait_for(lambda: len(backend.windows) >= 1)
            assert len(backend.windows[-1]) == 3
            shortcuts.invokeShortcut("Input Keel Probe Toggle", signature="s")
            wait_for(lambda: backend.toggles == 1)
            before = len(backend.windows)
            bus.release_name(backend_name)
            settle()
            shortcuts.invokeShortcut("Input Keel Probe Toggle", signature="s")
            settle()
            assert backend.toggles == 1
            own()
            wait_for(lambda: len(backend.windows) > before)
            shortcuts.invokeShortcut("Input Keel Probe Backward", signature="s")
            wait_for(lambda: backend.toggles == 2)
            scripting.unloadScript(plugin, signature="s")
            before = len(backend.windows)
            load()
            wait_for(lambda: len(backend.windows) > before)
            backend.ready = False
            bus.release_name(backend_name)
            settle()
            queries = backend.queries
            own()
            wait_for(lambda: backend.queries > queries)
            settle()
            shortcuts.invokeShortcut("Input Keel Probe Toggle", signature="s")
            settle()
            assert backend.toggles == 2, "Not-ready backend received a toggle"
            before = len(backend.windows)
            backend.ready = True
            backend.Loaded()
            wait_for(lambda: len(backend.windows) > before)
            assert backend.toggles == 2, "Rejected toggle replayed after Loaded()"
            backend.ready = False
            queries = backend.queries
            backend.PolicyChanged()
            wait_for(lambda: backend.queries > queries)
            settle()
            shortcuts.invokeShortcut("Input Keel Probe Toggle", signature="s")
            settle()
            assert backend.toggles == 2
            before = len(backend.windows)
            backend.ready = True
            backend.PolicyChanged()
            wait_for(lambda: len(backend.windows) > before)

            # Verify automatic timer-based self-recovery after a transient D-Bus failure
            before_win = len(backend.windows)
            backend.fail_next_toggle = True
            shortcuts.invokeShortcut("Input Keel Probe Toggle", signature="s")
            wait_for(lambda: len(backend.windows) > before_win)
            shortcuts.invokeShortcut("Input Keel Probe Toggle", signature="s")
            wait_for(lambda: backend.toggles == 3)

            # A shortcut used while the backend is unavailable must not replay later.
            backend.ready = False
            queries = backend.queries
            backend.PolicyChanged()
            wait_for(lambda: backend.queries > queries)
            settle()
            backend.ready = True
            before = len(backend.windows)
            shortcuts.invokeShortcut("Input Keel Probe Toggle", signature="s")
            wait_for(lambda: len(backend.windows) > before)
            settle()
            assert backend.toggles == 3, "A shortcut was replayed after recovery"
            shortcuts.invokeShortcut("Input Keel Probe Toggle", signature="s")
            wait_for(lambda: backend.toggles == 4)

            print("PASS: real KWin QML bridge, shortcuts, startup ordering, backend restart, policy rejection, and transient error self-recovery")
    finally:
        if scripting.isScriptLoaded(plugin, signature="s"):
            scripting.unloadScript(plugin, signature="s")
        accelerator = dbus.Interface(bus.get_object("org.kde.kglobalaccel", "/kglobalaccel"),
                                     "org.kde.KGlobalAccel")
        for action in ["Input Keel Probe Toggle", "Input Keel Probe Backward"]:
            accelerator.unregister("kwin", action)
        if bus.name_has_owner(backend_name):
            bus.release_name(backend_name)
        if qmlcache.is_dir():
            markers = (
                b"EnglishGuardTestBackend",
                "EnglishGuardTestBackend".encode("utf-16-le"),
                b"Input Keel Probe",
                "Input Keel Probe".encode("utf-16-le"),
            )
            for entry in qmlcache.glob("*.qmlc"):
                if entry not in before_cache:
                    data = entry.read_bytes()
                    if any(marker in data for marker in markers):
                        entry.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
