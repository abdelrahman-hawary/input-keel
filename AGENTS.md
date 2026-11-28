# Working on Input Keel

Read [README.md](README.md) for setup and verification. Preserve the installed Fcitx and KWin IDs (`englishguard`), shortcut IDs and runtime paths for in-place upgrades.

- Build and verify with `make check`. That suite must use the freshly built library.
- Verify QML changes on a private Wayland compositor with `make check-wayland`. Use `make check-live` to audit a deployment.
- Keep builds, virtual sessions, logs and local configuration out of Git. Record official versions with the release tool after deployment verification.
