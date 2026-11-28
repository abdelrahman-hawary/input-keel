#!/usr/bin/env python3
"""Check, install, reload, or uninstall the Input Keel native backend and KWin bridge."""
import argparse
import configparser
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
import time

PROJECT = Path(__file__).resolve().parents[1]
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
DESCRIPTOR = None
RELEASE_VERSION = "unreleased"
LEGACY_ENV = b"XMODIFIERS=@im=fcitx\n"

PACKAGE_RELPATHS = (
    Path("metadata.json"),
    Path("contents/ui/main.qml"),
)


def descriptor_path():
    return DESCRIPTOR if DESCRIPTOR is not None else DATA / "fcitx5/addon/englishguard.conf"


def runtime_dir():
    return DATA / "english-guard/runtime"


def kwin_package_dir():
    return DATA / "kwin/scripts/englishguard"


def env_conf_path():
    return CONFIG / "environment.d/90-english-guard-fcitx.conf"


def ini(path):
    result = configparser.ConfigParser(interpolation=None, strict=False)
    result.read(path)
    return result


def source_binary(require_built=False):
    built = PROJECT / "build/libenglishguard.so"
    if require_built and (PROJECT / "Makefile").is_file():
        subprocess.run(["make", "-s", "-C", str(PROJECT), "all"], check=True)
    if built.is_file() or require_built:
        return built
    desc_file = descriptor_path()
    if desc_file.is_file():
        desc = ini(desc_file)
        configured = desc.get("Addon", "Library", fallback="")
        if configured:
            candidate = Path(configured + ".so")
            if candidate.is_file() and candidate.parent.resolve() == runtime_dir().resolve():
                return candidate
    return built


def package_bytes(rel):
    content = (PROJECT / "package" / rel).read_bytes()
    if rel == Path("metadata.json"):
        metadata = json.loads(content)
        metadata["KPlugin"]["Version"] = RELEASE_VERSION
        return (json.dumps(metadata, indent=4, ensure_ascii=False) + "\n").encode()
    return content


def kwin_package_matches():
    dst = kwin_package_dir()
    src = PROJECT / "package"
    if not dst.is_dir():
        return False
    for rel in PACKAGE_RELPATHS:
        src_file = src / rel
        dst_file = dst / rel
        if not src_file.is_file() or not dst_file.is_file() or dst_file.is_symlink():
            return False
        if package_bytes(rel) != dst_file.read_bytes():
            return False
    return True


def prerequisites(require_built=False):
    errors = []

    def require(condition, message):
        if not condition:
            errors.append(message)

    keyboard = ini(CONFIG / "kxkbrc")
    require(keyboard.get("Layout", "LayoutList", fallback="") == "us",
            "KDE Layout/LayoutList must contain only us")
    require(not keyboard.get("Layout", "VariantList", fallback=""),
            "KDE US layout must have no variant")
    require(not keyboard.get("Layout", "Options", fallback=""),
            "KDE XKB options must not introduce another layout switch")
    kwin = ini(CONFIG / "kwinrc")
    if not require_built:
        require(kwin.getboolean("Plugins", "englishguardEnabled", fallback=False),
                "Input Keel must be enabled in KWin Scripts")
    require(kwin.get("Wayland", "InputMethod", fallback="") ==
            "/usr/share/applications/org.fcitx.Fcitx5.desktop",
            "KWin must launch Fcitx 5 as the Wayland input method")
    profile = ini(CONFIG / "fcitx5/profile")
    groups = [s for s in profile.sections() if s.startswith("Groups/") and s.count("/") == 1]
    require(groups == ["Groups/0"], "Fcitx must have exactly one group")
    require(profile.get("Groups/0", "Default Layout", fallback="") == "us",
            "Fcitx group Default Layout must be us")
    require(profile.get("Groups/0", "DefaultIM", fallback="") == "keyboard-ara",
            "Fcitx group DefaultIM must be keyboard-ara")
    items = [s for s in profile.sections() if s.startswith("Groups/0/Items/")]
    require(items == ["Groups/0/Items/0", "Groups/0/Items/1"] and
            [profile.get(s, "Name", fallback="") for s in items] == ["keyboard-us", "keyboard-ara"],
            "Fcitx group must contain keyboard-us then keyboard-ara")
    fcitx = ini(CONFIG / "fcitx5/config")
    for key, expected in {"ShareInputState": "All", "resetStateWhenFocusIn": "No",
                          "ActiveByDefault": "False", "AllowInputMethodForPassword": "False",
                          "ShowPreeditForPassword": "False"}.items():
        require(fcitx.get("Behavior", key, fallback="") == expected,
                f"Fcitx Behavior/{key} must be {expected}")
    for key in ["TriggerKeys", "AltTriggerKeys", "EnumerateForwardKeys", "EnumerateBackwardKeys",
                "EnumerateGroupForwardKeys", "EnumerateGroupBackwardKeys", "ActivateKeys", "DeactivateKeys"]:
        require(fcitx.get("Hotkey", key, fallback="missing") == "" and
                not fcitx.has_section("Hotkey/" + key),
                f"Fcitx Hotkey/{key} must be empty; KWin owns Meta+Space")
    disabled = fcitx["Behavior/DisabledAddons"].values() if fcitx.has_section("Behavior/DisabledAddons") else []
    require("englishguard" not in disabled, "Input Keel must not be in DisabledAddons")
    require(source_binary(require_built=require_built).is_file(),
            "Build the native addon with make first")
    return errors


def session():
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    controller = dbus.Interface(
        bus.get_object("org.fcitx.Fcitx5", "/controller", follow_name_owner_changes=True),
        "org.fcitx.Fcitx.Controller1")
    guard = dbus.Interface(
        bus.get_object("org.fcitx.Fcitx5", "/englishguard", introspect=False, follow_name_owner_changes=True),
        "org.kde.EnglishGuard1")
    scripting = dbus.Interface(bus.get_object("org.kde.KWin", "/Scripting", introspect=False),
                               "org.kde.kwin.Scripting")
    return bus, controller, guard, scripting


def service_pid(bus, name):
    reply = bus.call_blocking(
        "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
        "GetConnectionUnixProcessID", "s", (name,), timeout=2)
    return int(reply)


def wayland_attached(bus, controller):
    """Verify that the Fcitx service on this bus is a child of this compositor."""
    fcitx_pid = service_pid(bus, "org.fcitx.Fcitx5")
    kwin_pid = service_pid(bus, "org.kde.KWin")
    try:
        status = Path(f"/proc/{fcitx_pid}/status").read_text()
    except FileNotFoundError:
        return False
    parent = next((line.split()[1] for line in status.splitlines()
                   if line.startswith("PPid:")), "0")
    return int(parent) == kwin_pid and "Group [wayland:]" in str(controller.DebugInfo(timeout=2))


def await_fcitx_start(bus, action):
    from gi.repository import GLib
    loop = GLib.MainLoop()
    started = False

    def owner_changed(name, old_owner, new_owner):
        nonlocal started
        if str(name) == "org.fcitx.Fcitx5" and str(new_owner):
            started = True
            loop.quit()

    match = bus.add_signal_receiver(
        owner_changed,
        signal_name="NameOwnerChanged",
        dbus_interface="org.freedesktop.DBus",
        bus_name="org.freedesktop.DBus",
        path="/org/freedesktop/DBus",
        arg0="org.fcitx.Fcitx5",
    )
    timer = GLib.timeout_add(8000, lambda: (loop.quit(), False)[1])
    try:
        action()
        if not started:
            loop.run()
        if not started:
            raise RuntimeError("Timed out waiting for Fcitx 5 to restart under KWin Wayland")
    finally:
        match.remove()
        if GLib.MainContext.default().find_source_by_id(timer) is not None:
            GLib.source_remove(timer)


def set_kwin_value(group, key, value, *, notify=False):
    # KConfigWatcher subscribes to notifications by relative config name.
    command = ["kwriteconfig6", "--file", "kwinrc",
               "--group", group, "--key", key]
    if notify:
        command.append("--notify")
    command.extend(["--delete"] if value is None else [value])
    subprocess.run(command, check=True, env=dict(os.environ, XDG_CONFIG_HOME=str(CONFIG)))


def restart_wayland_fcitx(bus, controller):
    """Restart only the input method belonging to the current compositor."""
    import dbus

    if not wayland_attached(bus, controller):
        raise RuntimeError("Fcitx must be the input method launched by this KWin session")
    input_method = ini(CONFIG / "kwinrc").get("Wayland", "InputMethod")
    owner = bus.get_name_owner("org.fcitx.Fcitx5")
    try:
        controller.Exit(timeout=2)
    except dbus.DBusException as error:
        if error.get_dbus_name() not in {"org.freedesktop.DBus.Error.NoReply",
                                         "org.freedesktop.DBus.Error.ServiceUnknown"}:
            raise
    deadline = time.monotonic() + 4
    while bus.name_has_owner("org.fcitx.Fcitx5"):
        try:
            if bus.get_name_owner("org.fcitx.Fcitx5") != owner:
                return  # KWin has already relaunched the input method.
        except dbus.DBusException as error:
            if error.get_dbus_name() != "org.freedesktop.DBus.Error.NameHasNoOwner":
                raise
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("Fcitx did not stop after its D-Bus Exit request")
        time.sleep(0.05)

    try:
        set_kwin_value("Wayland", "InputMethod", "", notify=True)
        time.sleep(0.3)
    finally:
        set_kwin_value("Wayland", "InputMethod", input_method, notify=True)


def reload_kwin(bus, scripting):
    pkg_dir = kwin_package_dir()
    if not (pkg_dir / "metadata.json").is_file():
        pkg_dir = PROJECT / "package"
    if scripting.isScriptLoaded("englishguard", signature="s"):
        scripting.unloadScript("englishguard", signature="s")
    metadata = json.loads((pkg_dir / "metadata.json").read_text())
    main_script = metadata["X-Plasma-MainScript"]
    path = f"{pkg_dir}/contents/./{main_script}"
    index = scripting.loadDeclarativeScript(path, "englishguard", signature="ss")
    if index < 0:
        raise RuntimeError("KWin refused to load Input Keel")
    scripting.start()


def prune_empty_parents(directory, stop_at):
    current = directory
    stop_resolved = stop_at.resolve()
    while current.exists() and current.resolve() != stop_resolved:
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def atomic_write(path, content, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".englishguard-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(mode)
        temporary.replace(path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def backend_status(guard):
    import dbus
    try:
        ready, locked, revision, library = guard.Status(timeout=2)
    except dbus.DBusException as error:
        if error.get_dbus_name() in {"org.freedesktop.DBus.Error.UnknownObject",
                                     "org.freedesktop.DBus.Error.UnknownInterface"}:
            return None
        raise
    return {"ready": bool(ready), "locked": bool(locked), "revision": int(revision),
            "library": Path(str(library)).resolve() if str(library) else None}


def persistent_backend(library):
    """Check the next-session descriptor and its immutable library copy."""
    desc_file = descriptor_path()
    if not desc_file.is_file() or desc_file.is_symlink() or library.is_symlink():
        return False
    descriptor = ini(desc_file)
    expected = {"Type": "SharedLibrary", "Category": "Module", "OnDemand": "False",
                "Library": str(library.with_suffix("")), "Version": RELEASE_VERSION}
    dependencies = dict(descriptor.items("Addon/Dependencies")) if descriptor.has_section("Addon/Dependencies") else {}
    src = source_binary(require_built=False)
    return (all(descriptor.get("Addon", key, fallback="") == value for key, value in expected.items())
            and set(dependencies.values()) == {"core:5.1.23", "dbus"}
            and library.is_file()
            and src.is_file()
            and library.read_bytes() == src.read_bytes())


def await_backend(bus, signal_name, action, condition):
    """Wait for a specific backend acknowledgement, with no polling."""
    from gi.repository import GLib
    loop = GLib.MainLoop()

    def received(*args):
        if condition():
            loop.quit()

    match = bus.add_signal_receiver(received, signal_name, "org.kde.EnglishGuard1",
                                    bus_name="org.fcitx.Fcitx5", path="/englishguard")
    timer = GLib.timeout_add(8000, lambda: (loop.quit(), False)[1])
    try:
        action()
        if not condition():
            loop.run()
        if not condition():
            raise RuntimeError(f"Timed out waiting for native backend {signal_name}")
    finally:
        match.remove()
        if GLib.MainContext.default().find_source_by_id(timer) is not None:
            GLib.source_remove(timer)


def deploy_kwin_package():
    for rel in PACKAGE_RELPATHS:
        atomic_write(kwin_package_dir() / rel, package_bytes(rel), 0o644)


def snapshot(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RuntimeError(f"Expected a regular file: {path}")
    if not path.exists():
        return None
    return path.read_bytes(), stat.S_IMODE(path.stat().st_mode)


def restore(path, saved, stop_at):
    if saved is None:
        path.unlink(missing_ok=True)
        prune_empty_parents(path.parent, stop_at)
    else:
        atomic_write(path, *saved)


def installed_assets():
    package = kwin_package_dir()
    for directory in (runtime_dir(), package, package / "contents", package / "contents/ui"):
        if directory.is_symlink():
            raise RuntimeError(f"Cannot modify a symlinked runtime directory: {directory}")
    paths = {descriptor_path(): snapshot(descriptor_path())}
    if paths[descriptor_path()] is not None:
        descriptor = ini(descriptor_path())
        library = Path(descriptor.get("Addon", "Library", fallback="") + ".so")
        if (library.parent != runtime_dir()
                or not re.fullmatch(r"libenglishguard-[0-9a-f]{64}\.so", library.name)):
            raise RuntimeError("An unrecognized Fcitx addon occupies the installation path")
    for rel in PACKAGE_RELPATHS:
        path = package / rel
        saved = snapshot(path)
        if rel == Path("metadata.json") and saved is not None:
            plugin_id = json.loads(saved[0]).get("KPlugin", {}).get("Id", "englishguard")
            if plugin_id != "englishguard":
                raise RuntimeError("Another KWin script occupies the installation path")
        paths[path] = saved
    return paths


def release_libraries():
    for path in runtime_dir().glob("libenglishguard-*.so"):
        match = re.fullmatch(r"libenglishguard-([0-9a-f]{64})\.so", path.name)
        if (match and path.is_file() and not path.is_symlink()
                and hashlib.sha256(path.read_bytes()).hexdigest() == match[1]):
            yield path


@contextmanager
def installation_lock():
    CONFIG.mkdir(parents=True, exist_ok=True)
    fd = os.open(CONFIG, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def install(bus, controller, guard, scripting):
    source = source_binary(require_built=True)
    binary = source.read_bytes()
    digest = hashlib.sha256(binary).hexdigest()
    rt_dir = runtime_dir()
    library = rt_dir / f"libenglishguard-{digest}.so"
    if any(char in str(library) for char in [";", "\n", "\r"]):
        raise RuntimeError("Fcitx addon library path contains a reserved separator")

    desc_file = descriptor_path()
    template = (PROJECT / "native/englishguard.conf.in").read_text()
    descriptor_text = template.replace("@LIBRARY_PATH@", str(library.with_suffix("")))
    descriptor_text = descriptor_text.replace("@VERSION@", RELEASE_VERSION)
    saved_files = installed_assets()
    if library.is_symlink() or (library.exists() and not library.is_file()):
        raise RuntimeError("Expected a regular file at the native library destination")
    had_script = scripting.isScriptLoaded("englishguard", signature="s")

    status = backend_status(guard)
    if status and not status["ready"]:
        raise RuntimeError("The loaded native backend is not ready; correct its live configuration first")

    created_library = descriptor_written = package_written = script_stopped = restarted = fresh_load = False
    try:
        if not library.exists():
            atomic_write(library, binary, 0o755)
            created_library = True
        elif hashlib.sha256(library.read_bytes()).hexdigest() != digest:
            raise RuntimeError("Installed library content does not match its hash")

        atomic_write(desc_file, descriptor_text.encode(), 0o644)
        descriptor_written = True

        if not status:
            if had_script:
                scripting.unloadScript("englishguard", signature="s")
                script_stopped = True
            fresh_load = True
            await_backend(bus, "Loaded", controller.Refresh,
                          lambda: bool((backend_status(guard) or {}).get("ready")))
            status = backend_status(guard)

        package_written = True
        deploy_kwin_package()

        revision = status["revision"]
        await_backend(bus, "WindowUpdated", lambda: reload_kwin(bus, scripting),
                      lambda: (backend_status(guard) or {}).get("revision", 0) > revision)
        loaded = backend_status(guard)

        if bus.name_has_owner("org.kde.KWin") and loaded["library"] != library.resolve():
            previous_im = str(controller.CurrentInputMethod(timeout=2))
            restarted = True
            await_fcitx_start(bus, lambda: restart_wayland_fcitx(bus, controller))
            if not (backend_status(guard) or {}).get("ready"):
                raise RuntimeError("Fcitx 5 restarted under KWin Wayland but Input Keel is not ready")
            revision = backend_status(guard)["revision"]
            await_backend(bus, "WindowUpdated", lambda: reload_kwin(bus, scripting),
                          lambda: (backend_status(guard) or {}).get("revision", 0) > revision)
            loaded = backend_status(guard)
            if previous_im in {"keyboard-us", "keyboard-ara"}:
                controller.SetCurrentIM(previous_im, timeout=2)

        if loaded["library"] != library.resolve():
            print("Backend and bridge active; binary update staged, logout/login required. Deployment is incomplete.")
            return False

        for candidate in release_libraries():
            if candidate.resolve() != library.resolve():
                candidate.unlink(missing_ok=True)

        print("Current native backend and QML bridge active; window update acknowledged.")
        return True
    except Exception:
        if descriptor_written:
            restore(desc_file, saved_files[desc_file], DATA)
        if package_written:
            for rel in PACKAGE_RELPATHS:
                path = kwin_package_dir() / rel
                restore(path, saved_files[path], DATA)
        if package_written or script_stopped or fresh_load:
            try:
                if restarted or (fresh_load and bus.name_has_owner("org.kde.KWin")
                                 and backend_status(guard) is not None):
                    await_fcitx_start(bus, lambda: restart_wayland_fcitx(bus, controller))
                if saved_files[kwin_package_dir() / "metadata.json"] is not None:
                    reload_kwin(bus, scripting)
                elif scripting.isScriptLoaded("englishguard", signature="s"):
                    scripting.unloadScript("englishguard", signature="s")
            except Exception as rollback_error:
                print(f"Files restored; session recovery failed: {rollback_error}", file=sys.stderr)
        if created_library:
            library.unlink(missing_ok=True)
            prune_empty_parents(rt_dir, DATA)
        raise


def uninstall():
    bus, controller, guard, scripting = session()
    files = installed_assets()
    status = backend_status(guard)
    was_loaded = bool(scripting.isScriptLoaded("englishguard", signature="s"))
    plugin = ini(CONFIG / "kwinrc").get("Plugins", "englishguardEnabled", fallback=None)
    env_path = env_conf_path()
    # Retire the single assignment written by the former installer.
    if env_path.is_file() and not env_path.is_symlink() and env_path.read_bytes() == LEGACY_ENV:
        files[env_path] = snapshot(env_path)
    changed = []
    try:
        if was_loaded and not scripting.unloadScript("englishguard", signature="s"):
            raise RuntimeError("KWin refused to unload its Input Keel script")
        for path, saved in files.items():
            if saved is not None:
                path.unlink()
                changed.append(path)
        if plugin is not None:
            set_kwin_value("Plugins", "englishguardEnabled", None)
        if status is not None:
            previous_im = str(controller.CurrentInputMethod(timeout=2))
            await_fcitx_start(bus, lambda: restart_wayland_fcitx(bus, controller))
            if backend_status(guard) is not None:
                raise RuntimeError("The uninstalled addon is still loaded in Fcitx")
            if previous_im in {"keyboard-us", "keyboard-ara"}:
                controller.SetCurrentIM(previous_im, timeout=2)
    except Exception:
        for path in changed:
            restore(path, files[path], DATA)
        if plugin is not None:
            set_kwin_value("Plugins", "englishguardEnabled", plugin)
        if was_loaded:
            reload_kwin(bus, scripting)
        raise

    for path in release_libraries():
        path.unlink()
    for path in changed:
        if path.is_relative_to(DATA):
            prune_empty_parents(path.parent, DATA)
    prune_empty_parents(runtime_dir(), DATA)
    print("Removed Input Keel and unloaded its session integrations.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="read-only configuration and backend status")
    mode.add_argument("--apply", action="store_true", help="install or update the native backend and KWin bridge")
    mode.add_argument("--reload-kwin", action="store_true", help="reload the installed KWin script only")
    mode.add_argument("--uninstall", action="store_true", help="remove the installed KWin package and addon descriptor")
    args = parser.parse_args()
    from release import current

    global RELEASE_VERSION
    RELEASE_VERSION = current().version

    if args.reload_kwin:
        bus, _, _, scripting = session()
        reload_kwin(bus, scripting)
        print("KWin script reloaded.")
        return

    if args.uninstall:
        with installation_lock():
            uninstall()
        return

    errors = prerequisites(require_built=args.apply)
    if errors:
        for error in errors:
            print("FAIL:", error)
        raise SystemExit(1)
    print("Configuration prerequisites: PASS")

    bus, controller, guard, scripting = session()
    if args.apply:
        with installation_lock():
            state = ini(CONFIG / "kwinrc").get("Plugins", "englishguardEnabled", fallback=None)
            set_kwin_value("Plugins", "englishguardEnabled", "true")
            try:
                applied = install(bus, controller, guard, scripting)
            except Exception:
                set_kwin_value("Plugins", "englishguardEnabled", state)
                raise
        raise SystemExit(0 if applied else 2)

    status = backend_status(guard)
    ready = bool(status and status["ready"])
    print("Native backend:", "READY" if ready else "NOT ACTIVE / NOT READY")

    pkg_dst = kwin_package_dir()
    pkg_meta_file = pkg_dst / "metadata.json"
    package_clean = kwin_package_matches()
    native_bridge = False
    if pkg_meta_file.is_file():
        package = json.loads(pkg_meta_file.read_text())
        native_bridge = (package.get("X-Plasma-API") == "declarativescript"
                         and package.get("X-Plasma-MainScript") == "ui/main.qml")
    registered = bool(scripting.isScriptLoaded("englishguard", signature="s"))
    acknowledged = bool(status and status["revision"] > 0)

    src_bin = source_binary(require_built=False)
    expected = runtime_dir() / ("libenglishguard-" + hashlib.sha256(src_bin.read_bytes()).hexdigest() + ".so")
    current_binary = bool(status and status["library"] == expected.resolve())
    persistent = persistent_backend(expected)
    attached = wayland_attached(bus, controller)

    print("KWin package mode:", "native QML" if native_bridge else "invalid")
    print("KWin package clean:", package_clean)
    print("KWin script registered:", registered)
    print("Native bridge has acknowledged a window:", acknowledged)
    print("Current binary loaded:", current_binary)
    print("Persistent native descriptor and library valid:", persistent)
    print("Wayland compositor attachment:", attached)

    all_ok = (ready and package_clean and native_bridge and registered
              and acknowledged and current_binary and persistent and attached)
    raise SystemExit(0 if all_ok else 2)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
