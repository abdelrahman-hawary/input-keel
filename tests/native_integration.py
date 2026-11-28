#!/usr/bin/env python3
"""Exercise the actual addon, controller and D-Bus frontend on a private bus.

No connection to the desktop session; all Fcitx data lives in a temporary tree.
Requires fcitx5, dbus-run-session, python3-dbus and python3-gobject-base.
"""
import configparser
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

PROJECT = Path(__file__).resolve().parents[1]

PROFILE = """[Groups/0]
Name=Test Policy
Default Layout=us
DefaultIM=keyboard-ara
[Groups/0/Items/0]
Name=keyboard-us
[Groups/0/Items/1]
Name=keyboard-ara
[GroupOrder]
0=Test Policy
"""
CONFIG = """[Hotkey]
TriggerKeys=Control+space
AltTriggerKeys=
EnumerateForwardKeys=
EnumerateBackwardKeys=
EnumerateGroupForwardKeys=
EnumerateGroupBackwardKeys=
ActivateKeys=
DeactivateKeys=
[Behavior]
ActiveByDefault=False
ShareInputState=All
resetStateWhenFocusIn=No
AllowInputMethodForPassword=False
ShowPreeditForPassword=False
"""


def isolated(root):
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    DBusGMainLoop(set_as_default=True)
    service = "org.fcitx.Fcitx5"
    bus = dbus.SessionBus()
    if bus.name_has_owner(service):
        raise RuntimeError("Native tests require a private bus without an existing Fcitx instance")
    loop = GLib.MainLoop()
    process = None
    cases = 0

    def settle():
        wait = GLib.MainLoop()
        GLib.timeout_add(15, lambda: (wait.quit(), False)[1])
        wait.run()

    def start(require_ready=True):
        nonlocal process
        def changed(name, old, new):
            if name == service and new:
                loop.quit()

        match = bus.add_signal_receiver(changed, "NameOwnerChanged", "org.freedesktop.DBus")
        process = subprocess.Popen(
            ["fcitx5", "-D", "-k", "--disable", "all", "--enable",
             "keyboard,dbus,dbusfrontend,englishguard"],
            stdout=subprocess.DEVNULL, stderr=log,
        )
        timeout = GLib.timeout_add(8000, lambda: (loop.quit(), False)[1])
        if not bus.name_has_owner(service):
            loop.run()
        GLib.source_remove(timeout)
        match.remove()
        if not bus.name_has_owner(service):
            raise RuntimeError("Isolated Fcitx did not start")
        controller = dbus.Interface(bus.get_object(service, "/controller"),
                                    "org.fcitx.Fcitx.Controller1")
        controller.GetAddons()
        guard = dbus.Interface(bus.get_object(service, "/englishguard", introspect=False),
                               "org.kde.EnglishGuard1")
        if require_ready:
            assert guard.Ready(), "Native policy prerequisites not satisfied"
        factory = dbus.Interface(bus.get_object(service, "/org/freedesktop/portal/inputmethod"),
                                 "org.fcitx.Fcitx.InputMethod1")
        return controller, guard, factory

    class Context:
        def __init__(self, program):
            path, _ = factory.CreateInputContext(dbus.Array([("program", program)], signature="(ss)"))
            self.path = str(path)
            self.ic = dbus.Interface(bus.get_object(service, path), "org.fcitx.Fcitx.InputContext1")
            self.commits = []
            self.match = bus.add_signal_receiver(lambda text: self.commits.append(str(text)),
                                                 "CommitString", "org.fcitx.Fcitx.InputContext1",
                                                 path=self.path)
            self.ic.SetCapability(dbus.UInt64(0))

        def focus(self):
            self.ic.FocusIn()

        def blur(self):
            self.ic.FocusOut()

        def password(self, enabled):
            self.ic.SetCapability(dbus.UInt64(8 if enabled else 0))

        def key(self, symbol=ord("a"), code=38, state=0):
            self.commits.clear()
            accepted = self.ic.ProcessKeyEvent(dbus.UInt32(symbol), dbus.UInt32(code),
                                              dbus.UInt32(state), False, dbus.UInt32(1))
            self.ic.ProcessKeyEvent(dbus.UInt32(symbol), dbus.UInt32(code),
                                    dbus.UInt32(state), True, dbus.UInt32(2))
            settle()
            return "".join(self.commits) if accepted else chr(symbol)

        def close(self):
            self.ic.DestroyIC()
            self.match.remove()

    def check(label, actual, expected):
        nonlocal cases
        assert actual == expected, f"{label}: expected {expected!r}, got {actual!r}"
        cases += 1

    with (root / "fcitx.log").open("a") as log:
        try:
            controller, guard, factory = start()
            normal = Context("org.example.Editor")
            terminal = Context("org.kde.konsole")
            idea = Context("jetbrains-idea-ce")
            auth = Context("org.kde.polkit-kde-authentication-agent-1")
            normal.focus()
            check("startup fallback", str(controller.CurrentInputMethod()), "keyboard-us")
            controller.SetCurrentIM("keyboard-ara")
            check("normal Arabic selection", str(controller.CurrentInputMethod()), "keyboard-ara")
            check("normal Arabic key translation", normal.key(), "ش")
            guard.Toggle()
            check("normal guarded shortcut to English", str(controller.CurrentInputMethod()), "keyboard-us")
            guard.Toggle()
            check("normal guarded shortcut to Arabic", str(controller.CurrentInputMethod()), "keyboard-ara")
            normal.blur()
            terminal.focus()
            check("terminal entry", str(controller.CurrentInputMethod()), "keyboard-us")
            for method, args in [("Activate", ()), ("Toggle", ()),
                                 ("SetCurrentIM", ("keyboard-ara",))]:
                getattr(controller, method)(*args)
                check(f"terminal manual {method}", str(controller.CurrentInputMethod()), "keyboard-us")
                check(f"terminal key after {method}", terminal.key(), "a")
            guard.Toggle()
            check("guarded shortcut", str(controller.CurrentInputMethod()), "keyboard-us")
            terminal.ic.ProcessKeyEvent(dbus.UInt32(32), dbus.UInt32(65), dbus.UInt32(4), False, dbus.UInt32(3))
            terminal.ic.ProcessKeyEvent(dbus.UInt32(32), dbus.UInt32(65), dbus.UInt32(4), True, dbus.UInt32(4))
            check("native Fcitx hotkey remains US", str(controller.CurrentInputMethod()), "keyboard-us")
            for symbol, code, state in [("A", 38, 1), ("@", 11, 1), ("/", 61, 0), ("\\", 51, 0), ("2", 11, 0)]:
                check("US key/modifier " + symbol, terminal.key(ord(symbol), code, state), symbol)
            terminal.blur()
            idea.focus()
            controller.SetCurrentIM("keyboard-ara")
            check("IDEA protected-to-protected", str(controller.CurrentInputMethod()), "keyboard-us")
            idea.blur()
            auth.focus()
            controller.Toggle()
            check("authentication", str(controller.CurrentInputMethod()), "keyboard-us")
            auth.blur()
            normal.focus()
            check("restore Arabic across protected chain", str(controller.CurrentInputMethod()), "keyboard-ara")
            check("restored Arabic key", normal.key(), "ش")
            for program in ["com.jetbrains.IntelliJ-IDEA-Community", "org.gnupg.pinentry",
                            "org.gnupg.pinentry-qt", "org.kde.ksecretd", "org.kde.secretprompter",
                            "org.kde.kwalletd", "org.kde.kscreenlocker_greet"]:
                other = Context(program)
                normal.blur()
                other.focus()
                controller.Activate()
                check("IDEA/auth variant " + program, str(controller.CurrentInputMethod()), "keyboard-us")
                other.blur()
                normal.focus()
                other.close()
                check("variant restoration", str(controller.CurrentInputMethod()), "keyboard-ara")

            # Abrupt InputContextDestroyed without FocusOut while normal window has no focus
            guard.SetWindow("org.example.Editor", "", "")
            normal.blur()
            abrupt = Context("org.gnupg.pinentry")
            abrupt.focus()
            check("abrupt context locked", bool(guard.Status()[1]), True)
            abrupt.close()
            settle()
            check("InputContextDestroyed releases lock without FocusOut", bool(guard.Status()[1]), False)
            check("InputContextDestroyed restores Arabic", str(controller.CurrentInputMethod()), "keyboard-ara")
            normal.focus()

            normal.blur()
            guard.SetWindow("org.kde.konsole", "", "")
            check("unfocused protected window locks immediately", bool(guard.Status()[1]), True)
            guard.Toggle()
            check("unfocused protected shortcut keeps US selected", str(controller.CurrentInputMethod()), "keyboard-us")
            guard.SetWindow("org.example.Editor", "", "")
            check("unfocused protected shortcut preserves Arabic", str(controller.CurrentInputMethod()), "keyboard-ara")
            normal.focus()

            controller.Deactivate()
            normal.blur()
            terminal.focus()
            terminal.blur()
            guard.SetWindow("org.example.Editor", "", "")
            guard.Toggle()
            normal.focus()
            check("normal no-focus shortcut is retained", str(controller.CurrentInputMethod()), "keyboard-ara")

            controller.Deactivate()
            normal.blur()
            terminal.focus()
            terminal.blur()
            guard.SetWindow("org.example.Editor", "", "")
            controller.Activate()
            normal.focus()
            check("normal no-focus manual selection is retained", str(controller.CurrentInputMethod()), "keyboard-ara")

            normal.blur()
            terminal.focus()
            terminal.blur()
            guard.SetWindow("org.example.Editor", "", "")
            check("Arabic restored before next normal field focuses", str(controller.CurrentInputMethod()), "keyboard-ara")
            guard.Toggle()
            normal.focus()
            check("new English selection survives normal FocusIn", str(controller.CurrentInputMethod()), "keyboard-us")

            controller.Activate()
            normal.blur()
            terminal.focus()
            terminal.blur()
            guard.SetWindow("jetbrains-idea", "", "")
            idea.focus()
            idea.blur()
            guard.SetWindow("org.example.Editor", "", "")
            normal.focus()
            check("no-focus protected chain restores Arabic", str(controller.CurrentInputMethod()), "keyboard-ara")

            normal.blur()
            terminal.focus()
            guard.SetWindow("org.example.Editor", "", "")
            terminal.blur()
            check("lock released when FocusOut follows SetWindow", bool(guard.Status()[1]), False)
            check("Arabic restored when FocusOut follows SetWindow", str(controller.CurrentInputMethod()), "keyboard-ara")
            normal.focus()
            normal.blur()

            disposable = Context("org.kde.konsole")
            disposable.focus()
            disposable.close()
            guard.SetWindow("org.example.Editor", "", "")
            check("lock released after protected context destruction", bool(guard.Status()[1]), False)
            guard.Toggle()
            normal.focus()
            check("selection survives protected context destruction", str(controller.CurrentInputMethod()), "keyboard-us")
            controller.Activate()

            status = guard.Status()
            check("status readiness", bool(status[0]), True)
            check("status bridge acknowledgement", int(status[2]) > 0, True)
            check("status reports actual loaded binary", Path(str(status[3])).resolve(),
                  (root / "addon-build/libenglishguard.so").resolve())

            controller.Deactivate()
            normal.blur()
            terminal.focus()
            controller.Activate()
            terminal.blur()
            normal.focus()
            check("restore English", str(controller.CurrentInputMethod()), "keyboard-us")

            for original in ["keyboard-us", "keyboard-ara"]:
                controller.SetCurrentIM(original)
                normal.password(True)
                check(f"password from {original}", str(controller.CurrentInputMethod()), "keyboard-us")
                controller.Toggle()
                controller.SetCurrentIM("keyboard-ara")
                guard.Toggle()
                check("manual password selection stays US", str(controller.CurrentInputMethod()), "keyboard-us")
                check("password key stays US", normal.key(), "a")
                normal.password(False)
                check(f"exact password restoration {original}", str(controller.CurrentInputMethod()), original)

            controller.SetCurrentIM("keyboard-ara")
            normal.password(True)
            normal.blur()
            terminal.focus()
            normal.password(False)
            controller.Activate()
            terminal.blur()
            normal.focus()
            check("password-to-terminal chain restoration", str(controller.CurrentInputMethod()), "keyboard-ara")

            controller.SetCurrentIM("keyboard-ara")
            normal.blur()
            terminal.focus()
            terminal.close()
            normal.focus()
            check("protected application closes", str(controller.CurrentInputMethod()), "keyboard-ara")

            terminal = Context("org.kde.konsole")
            normal.blur()
            terminal.focus()
            check("restarted terminal protected", str(controller.CurrentInputMethod()), "keyboard-us")
            terminal.blur()
            normal.focus()
            check("restarted terminal restoration", str(controller.CurrentInputMethod()), "keyboard-ara")

            for program in ["org.example.Terminal", "ExampleTerminalClass", "custom-private-terminal"]:
                other = Context(program)
                normal.blur()
                other.focus()
                check(f"desktop/custom matching {program}", str(controller.CurrentInputMethod()), "keyboard-us")
                other.blur()
                normal.focus()
                other.close()
                check("metadata context restoration", str(controller.CurrentInputMethod()), "keyboard-ara")

            for program in ["footnotes", "org.example.polkit-docs", "kitty-editor",
                            "com.example.xterm-report", "org.example.Editor"]:
                other = Context(program)
                normal.blur()
                other.focus()
                check(f"avoid substring match {program}", str(controller.CurrentInputMethod()), "keyboard-ara")
                other.blur()
                normal.focus()
                other.close()

            normal.blur()
            anonymous = Context("")
            anonymous.focus()
            guard.SetWindow("org.kde.konsole", "", "")
            check("anonymous KWin bridge", str(controller.CurrentInputMethod()), "keyboard-us")
            rev_before = int(guard.Status()[2])
            guard.SetWindow("", "", "")
            status_after_empty = guard.Status()
            check("empty SetWindow advances revision", int(status_after_empty[2]), rev_before + 1)
            check("empty SetWindow keeps protected lock", bool(status_after_empty[1]), True)
            check("empty SetWindow keeps US input method", str(controller.CurrentInputMethod()), "keyboard-us")
            controller.Activate()
            check("anonymous manual activation", str(controller.CurrentInputMethod()), "keyboard-us")
            guard.SetWindow("org.example.Editor", "", "")
            check("anonymous bridge restoration", str(controller.CurrentInputMethod()), "keyboard-ara")
            anonymous.blur()
            normal.focus()

            generic = Context("java")
            normal.blur()
            generic.focus()
            guard.SetWindow("jetbrains-idea", "jetbrains-idea", "")
            controller.SetCurrentIM("keyboard-ara")
            check("generic Java context uses IDEA identity", str(controller.CurrentInputMethod()), "keyboard-us")
            check("generic Java protected typing", generic.key(), "a")
            guard.SetWindow("org.example.Editor", "org.example.Editor", "")
            generic.blur()
            normal.focus()
            check("generic identity restoration", str(controller.CurrentInputMethod()), "keyboard-ara")

            unknown = Context("unlisted-terminal")
            normal.blur()
            unknown.focus()
            unknown.ic.SetCapability(dbus.UInt64(1 << 32))
            check("native Terminal capability", str(controller.CurrentInputMethod()), "keyboard-us")
            controller.Activate()
            check("native Terminal manual activation", str(controller.CurrentInputMethod()), "keyboard-us")
            unknown.blur()
            normal.focus()
            check("native Terminal restoration", str(controller.CurrentInputMethod()), "keyboard-ara")

            normal.ic.SetCapability(dbus.UInt64(1 << 36))
            check("Sensitive capability", str(controller.CurrentInputMethod()), "keyboard-us")
            controller.Activate()
            normal.ic.SetCapability(dbus.UInt64(0))
            check("Sensitive restoration", str(controller.CurrentInputMethod()), "keyboard-ara")

            normal.blur()
            terminal.focus()
            terminal.password(True)
            controller.SetInputMethodGroupInfo("Test Policy", "ara",
                                               [("keyboard-us", ""), ("keyboard-ara", "")])
            check("invalid group reports not ready", bool(guard.Ready()), False)
            check("non-US password fallback fails closed", terminal.key(), "")
            controller.SetInputMethodGroupInfo("Test Policy", "us",
                                               [("keyboard-us", ""), ("keyboard-ara", "")])
            terminal.password(False)
            terminal.blur()
            normal.focus()
            check("corrected group reports ready", bool(guard.Ready()), True)
            check("restore Arabic after invalid group", str(controller.CurrentInputMethod()), "keyboard-ara")

            for _ in range(50):
                normal.blur()
                terminal.focus()
                controller.Activate()
                terminal.blur()
                normal.focus()
                check("rapid transition Arabic restoration", str(controller.CurrentInputMethod()), "keyboard-ara")

            controller.Save()

            def semantics(text):
                parsed = configparser.ConfigParser(interpolation=None)
                parsed.read_string(text)
                return {section: {key: value.strip('"') for key, value in parsed[section].items()}
                        for section in parsed.sections()}

            check("persistent profile semantics unchanged",
                  semantics((root / "config/fcitx5/profile").read_text()), semantics(PROFILE))
            controller.Exit()
            process.wait(timeout=5)

            controller, guard, factory = start()
            restarted = Context("org.kde.konsole")
            restarted.focus()
            controller.Activate()
            check("daemon restart policy loaded", str(controller.CurrentInputMethod()), "keyboard-us")
            check("daemon restart US typing", restarted.key(), "a")
            controller.Exit()
            process.wait(timeout=5)

            # Exercise the production installer against real Fcitx on this private bus.
            (root / "data/fcitx5/addon/englishguard.conf").unlink()
            controller, guard, factory = start(require_ready=False)
            sys.path.insert(0, str(PROJECT / "tools"))
            spec = importlib.util.spec_from_file_location("englishguard_install", PROJECT / "tools/install.py")
            installer = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(installer)
            installer.PROJECT = root / "installer-project"
            installer.CONFIG = root / "config"
            installer.DATA = root / "data"
            addon_dest = installer.PROJECT / "build/libenglishguard.so"
            addon_dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / "addon-build/libenglishguard.so", addon_dest)
            for filename in ["native/englishguard.conf.in", "package/metadata.json",
                             "package/contents/ui/main.qml"]:
                destination = installer.PROJECT / filename
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(PROJECT / filename, destination)
            reloaded = []

            def reload_bridge(*args):
                reloaded.append(True)
                guard.SetWindow("org.example.Editor", "", "")

            installer.reload_kwin = reload_bridge

            class Scripting:
                def isScriptLoaded(self, *args, **kwargs):
                    return False

            check("fresh install completes", installer.install(bus, controller, guard, Scripting()), True)
            check("installer loads native module by absolute library path", bool(guard.Ready()), True)
            check("installer reloads compositor script once", len(reloaded), 1)
            check("installer deploys clean KWin package", installer.kwin_package_matches(), True)
            installed = Context("org.kde.konsole")
            installed.focus()
            controller.Activate()
            check("installed module enforces US", str(controller.CurrentInputMethod()), "keyboard-us")
            check("installed module types US", installed.key(), "a")
            check("same binary reinstall completes without logout", installer.install(bus, controller, guard, Scripting()), True)
            check("already-loaded install refreshes bridge without restarting Fcitx", len(reloaded), 2)
            library = installer.backend_status(guard)["library"]
            check("persistent descriptor valid", installer.persistent_backend(library), True)
            descriptor = installer.descriptor_path().read_bytes()
            installer.descriptor_path().unlink()
            check("missing descriptor rejected", installer.persistent_backend(library), False)
            for before, after in [(b"OnDemand=False", b"OnDemand=True"),
                                  (b"Library=", b"Library=/incorrect"),
                                  (b"1=dbus", b"1=missing")]:
                installer.descriptor_path().write_bytes(descriptor.replace(before, after))
                check("changed persistent descriptor rejected", installer.persistent_backend(library), False)
            installer.descriptor_path().write_bytes(descriptor)

            saved_project, saved_data = installer.PROJECT, installer.DATA
            installer.PROJECT = root / "denied-project"
            shutil.copytree(saved_project, installer.PROJECT)
            installer.DATA = root / "denied-data"
            saved_write = installer.atomic_write

            def denied_write(path, *args, **kwargs):
                if path == installer.descriptor_path():
                    raise PermissionError("injected read-only descriptor")
                return saved_write(path, *args, **kwargs)

            installer.atomic_write = denied_write
            reloads_before = len(reloaded)
            try:
                installer.install(bus, controller, guard, Scripting())
                raise AssertionError("Denied write unexpectedly succeeded")
            except PermissionError:
                pass
            check("denied write creates no descriptor", installer.descriptor_path().exists(), False)
            check("denied write removes unused runtime", (installer.DATA / "english-guard/runtime").exists(), False)
            check("denied write does not reload KWin", len(reloaded), reloads_before)
            installer.atomic_write = saved_write
            installer.PROJECT, installer.DATA = saved_project, saved_data

            previous_descriptor = b"# rollback sentinel\n" + installer.descriptor_path().read_bytes()
            installer.descriptor_path().write_bytes(previous_descriptor)
            deployed_meta_path = installer.kwin_package_dir() / "metadata.json"
            previous_package = b'{"sentinel": true}\n'
            deployed_meta_path.write_bytes(previous_package)
            failures = []

            def fail_once(*args):
                failures.append(True)
                if len(failures) == 1:
                    raise RuntimeError("injected KWin reload failure")

            installer.reload_kwin = fail_once
            try:
                installer.install(bus, controller, guard, Scripting())
                raise AssertionError("Failed update unexpectedly succeeded")
            except RuntimeError as error:
                check("update failure is reported", str(error), "injected KWin reload failure")
            check("failed update restores descriptor", installer.descriptor_path().read_bytes(), previous_descriptor)
            check("failed update restores deployed package metadata", deployed_meta_path.read_bytes(), previous_package)
            check("failed update reloads the restored script", len(failures), 2)
            controller.Exit()
            process.wait(timeout=5)
            print(f"PASS: {cases} native assertions (real Fcitx controller, frontend, key translation, restart, rollback)")
        finally:
            if process and process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--inside":
        isolated(Path(sys.argv[2]))
        return
    with tempfile.TemporaryDirectory(prefix="englishguard-test-") as directory:
        root = Path(directory)
        for name in ["addon-build", "config/fcitx5/conf", "data/fcitx5/addon", "data/applications", "cache", "runtime"]:
            (root / name).mkdir(parents=True, exist_ok=True)
        (root / "runtime").chmod(0o700)
        shutil.copy2(PROJECT / "build/libenglishguard.so", root / "addon-build/libenglishguard.so")
        (root / "config/fcitx5/profile").write_text(PROFILE)
        (root / "config/fcitx5/config").write_text(CONFIG)
        (root / "config/fcitx5/conf/englishguard.conf").write_text("[Applications]\n0=custom-private-terminal\n")
        (root / "data/applications/org.example.Terminal.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Test terminal\nExec=true\n"
            "Categories=Utility;TerminalEmulator;\nStartupWMClass=ExampleTerminalClass\n")
        # Non-regular desktop entries must never stall native startup.
        os.mkfifo(root / "data/applications/not-a-file.desktop")
        template = (PROJECT / "native/englishguard.conf.in").read_text()
        (root / "data/fcitx5/addon/englishguard.conf").write_text(
            template.replace("@LIBRARY_PATH@", "libenglishguard")
        )
        libdir = subprocess.check_output(["pkg-config", "--variable=libdir", "Fcitx5Module"], text=True).strip()
        env = dict(PATH=os.environ["PATH"], HOME=str(root), LANG="C.UTF-8",
                   XDG_CONFIG_HOME=str(root / "config"), XDG_DATA_HOME=str(root / "data"),
                   XDG_CACHE_HOME=str(root / "cache"),
                   XDG_RUNTIME_DIR=str(root / "runtime"),
                   FCITX_ADDON_DIRS=f"{root / 'addon-build'}:{Path(libdir) / 'fcitx5'}",
                   XDG_DATA_DIRS="/usr/local/share:/usr/share", XDG_CONFIG_DIRS="/etc/xdg")
        result = subprocess.run(
            ["dbus-run-session", "--", sys.executable, "-B", __file__, "--inside", str(root)],
            env=env, timeout=60,
        )
        if result.returncode:
            log = root / "fcitx.log"
            if log.is_file():
                print(log.read_text(), file=sys.stderr)
            raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
