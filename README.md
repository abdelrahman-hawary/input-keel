# Input Keel

Keep US keyboard input in your terminal while typing in Arabic elsewhere on KDE Plasma Wayland. Input Keel switches to US for recognized terminals, IntelliJ IDEA, authentication prompts, and password or sensitive fields reported by an application. When you leave that context, it restores the input method you were using.

| Where you type | Input Keel behavior |
| --- | --- |
| Editor, browser, or other ordinary app | **Meta+Space** or **Meta+Shift+Space** switches between Arabic and US. |
| Recognized terminal, IntelliJ IDEA, or authentication prompt | US stays selected. The shortcuts keep the current layout. |
| Field marked password or sensitive by the app | Uses US while the field has focus. |

## Install

The tested desktop is **Fedora 44 KDE on x86-64**, with KWin 6.8.3 and Fcitx 5.1.23. You need a working Plasma Wayland session with Fcitx selected as the virtual keyboard/input method. In Plasma's Layouts settings, save US as the only layout with the default variant and no layout-switching XKB options. In Fcitx, set up one group with US first and Arabic second, make Arabic the active input method for that group, share input state across windows, and turn off input method reset on focus. Turn off Fcitx’s **Active by Default**, password input, and password preedit options. Clear competing Fcitx switching shortcuts and free **Meta+Space** and **Meta+Shift+Space** in Plasma.

Install the build tools and Python D-Bus bindings on Fedora:

```sh
sudo dnf install gcc-c++ make pkgconf-pkg-config fcitx5-devel python3-dbus python3-gobject-base
```

Download and unpack the Input Keel source bundle from [Releases](https://github.com/abdelrahman-hawary/input-keel/releases), or use a full Git checkout. Run these commands from the project directory inside the session where you want to use it:

```sh
make
python3 -B tools/install.py --apply
make check-live
```

Installation is per-user and can restart the current session’s Fcitx process to load the native addon. It checks the required layout settings before deployment. To remove Input Keel:

```sh
python3 -B tools/install.py --uninstall
```

## How it works

A KWin QML script sends active-window application identifiers on your session D-Bus. The Fcitx addon combines them with input-context capabilities and selects the input method. It also checks events reaching Fcitx so changing the input method from the tray or D-Bus cannot leave a supported protected context in Arabic. You can add an exact application identifier under `[Applications]` in `$XDG_CONFIG_HOME/fcitx5/conf/englishguard.conf` (or in `~/.config/fcitx5/conf/englishguard.conf` when the variable is unset):

```ini
[Applications]
0=org.example.Terminal
```

Input Keel runs locally. Its window bridge sends application IDs, with no window titles or typed text. The addon checks key events in memory and keeps no typing history. The policy applies to input served by this Fcitx session. Apps that bypass Fcitx or fail to flag an unrecognized sensitive field fall outside its coverage. The operating system login screen uses its own layout policy.

## Development

```sh
make check          # Native Fcitx integration on a private D-Bus session
make check-wayland  # Real KWin QML bridge on a headless Wayland session
make check-live     # Read-only audit of the installed session
```

The automated tests need `dbus-run-session` (the `dbus-daemon` package on Fedora). The headless test also uses the KWin and Plasma QML modules. Maintain a full Git checkout for releases. The annotated tag records the version and cumulative build, and the source bundle carries the generated release metadata. After verifying the deployed revision, run `python3 -B tools/release.py finalize` to record the next official release. Reapply the installation and run `make check-live` to confirm the installed metadata matches the new release. Read the current version with `python3 -B tools/release.py version`.

[MIT license](LICENSE)
