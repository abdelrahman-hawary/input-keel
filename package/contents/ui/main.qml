// SPDX-License-Identifier: MIT
import QtQuick
import org.kde.kwin
import org.kde.plasma.workspace.dbus as DBus

Item {
    id: root
    visible: false
    property bool nativeReady: false
    property bool initialSyncPending: true
    property int recoveryAttempts: 0
    readonly property int maxRecoveryAttempts: 3

    function syncWindow() {
        if (!nativeReady || !fcitxWatcher.registered) {
            return;
        }
        const window = Workspace.activeWindow;
        if (!window && !initialSyncPending) {
            return;
        }
        initialSyncPending = false;
        windowCall.arguments = [
            window ? String(window.desktopFileName || "") : "",
            window ? String(window.resourceClass || "") : "",
            window ? String(window.resourceName || "") : ""
        ];
        windowCall.call();
    }

    function scheduleRecovery() {
        root.nativeReady = false;
        root.initialSyncPending = true;
        if (fcitxWatcher.registered && root.recoveryAttempts < root.maxRecoveryAttempts) {
            root.recoveryAttempts += 1;
            recoveryTimer.restart();
        }
    }

    function toggle() {
        if (nativeReady && fcitxWatcher.registered) {
            toggleCall.call();
        } else if (fcitxWatcher.registered) {
            readyCall.call();
        }
    }

    Timer {
        id: recoveryTimer
        interval: 250
        repeat: false
        onTriggered: {
            if (fcitxWatcher.registered && !root.nativeReady) {
                readyCall.call();
            }
        }
    }

    DBus.DBusServiceWatcher {
        id: fcitxWatcher
        watchedService: "org.fcitx.Fcitx5"
        onRegisteredChanged: {
            recoveryTimer.stop();
            root.recoveryAttempts = 0;
            root.nativeReady = false;
            root.initialSyncPending = true;
            if (registered) {
                readyCall.call();
            }
        }
    }

    DBus.SignalWatcher {
        busType: DBus.BusType.Session
        service: "org.fcitx.Fcitx5"
        path: "/englishguard"
        iface: "org.kde.EnglishGuard1"
        function dbusLoaded() {
            recoveryTimer.stop();
            root.recoveryAttempts = 0;
            readyCall.call();
        }
        function dbusPolicyChanged() {
            recoveryTimer.stop();
            root.recoveryAttempts = 0;
            readyCall.call();
        }
        function dbusWindowUpdated() {}
    }

    DBusCall {
        id: readyCall
        service: "org.fcitx.Fcitx5"
        path: "/englishguard"
        dbusInterface: "org.kde.EnglishGuard1"
        method: "Ready"
        onFinished: function(returnValue) {
            const ready = fcitxWatcher.registered && Boolean(returnValue[0]);
            root.nativeReady = ready;
            if (ready) {
                recoveryTimer.stop();
                root.recoveryAttempts = 0;
                root.initialSyncPending = true;
                root.syncWindow();
            } else {
                console.warn("Input Keel: native policy prerequisites are not satisfied");
            }
        }
        onFailed: {
            console.warn("Input Keel: native backend is unavailable");
            root.scheduleRecovery();
        }
    }

    DBusCall {
        id: windowCall
        service: "org.fcitx.Fcitx5"
        path: "/englishguard"
        dbusInterface: "org.kde.EnglishGuard1"
        method: "SetWindow"
        onFailed: {
            root.scheduleRecovery();
        }
    }

    DBusCall {
        id: toggleCall
        service: "org.fcitx.Fcitx5"
        path: "/englishguard"
        dbusInterface: "org.kde.EnglishGuard1"
        method: "Toggle"
        onFailed: {
            root.scheduleRecovery();
        }
    }

    ShortcutHandler {
        name: "English Guard Language Toggle"
        text: "Input Keel: switch Arabic and English"
        sequence: "Meta+Space"
        onActivated: root.toggle()
    }

    ShortcutHandler {
        name: "English Guard Language Toggle Backward"
        text: "Input Keel: switch Arabic and English"
        sequence: "Meta+Shift+Space"
        onActivated: root.toggle()
    }

    Connections {
        target: Workspace
        function onWindowActivated() { root.syncWindow(); }
    }

    Connections {
        target: Workspace.activeWindow
        enabled: Boolean(Workspace.activeWindow)
        ignoreUnknownSignals: true
        function onWindowClassChanged() { root.syncWindow(); }
        function onDesktopFileNameChanged() { root.syncWindow(); }
        function onWindowRoleChanged() { root.syncWindow(); }
    }

    Component.onCompleted: {
        if (fcitxWatcher.registered) {
            readyCall.call();
        }
    }
}
