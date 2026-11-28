// SPDX-License-Identifier: MIT
#include <algorithm>
#include <array>
#include <cctype>
#include <cstdint>
#include <dlfcn.h>
#include <filesystem>
#include <fstream>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <tuple>
#include <unordered_set>
#include <utility>
#include <vector>

#include <fcitx-config/iniparser.h>
#include <fcitx-module/dbus/dbus_public.h>
#include <fcitx-utils/capabilityflags.h>
#include <fcitx-utils/dbus/objectvtable.h>
#include <fcitx-utils/log.h>
#include <fcitx-utils/standardpaths.h>
#include <fcitx/addonfactory.h>
#include <fcitx/addonmanager.h>
#include <fcitx/event.h>
#include <fcitx/globalconfig.h>
#include <fcitx/inputcontext.h>
#include <fcitx/inputmethodgroup.h>
#include <fcitx/inputmethodmanager.h>
#include <fcitx/instance.h>

namespace {
using namespace fcitx;

struct ScopedFlag {
    bool &flag;
    explicit ScopedFlag(bool &target) noexcept : flag(target) { flag = true; }
    ~ScopedFlag() noexcept { flag = false; }
    ScopedFlag(const ScopedFlag &) = delete;
    ScopedFlag &operator=(const ScopedFlag &) = delete;
};

constexpr auto kProtectedMarkers = std::to_array<std::string_view>({
    // JetBrains / IntelliJ IDEA
    "idea",
    "idea64",
    "intellij-idea",
    "intellij-idea-community-edition",
    "intellij-idea-ultimate-edition",
    "jetbrains-idea",
    "jetbrains-intellij-idea",
    "com.jetbrains.intellij",

    // Terminal Emulators
    "konsole",
    "org.kde.konsole",
    "yakuake",
    "org.kde.yakuake",
    "kitty",
    "alacritty",
    "org.alacritty.alacritty",
    "wezterm",
    "org.wezfurlong.wezterm",
    "foot",
    "footclient",
    "ghostty",
    "com.mitchellh.ghostty",
    "xterm",
    "uxterm",
    "rxvt",
    "urxvt",
    "st",
    "st-256color",
    "gnome-terminal",
    "gnome-terminal-server",
    "org.gnome.terminal",
    "ptyxis",
    "org.gnome.ptyxis",
    "kgx",
    "org.gnome.console",
    "blackbox",
    "com.raggesilver.blackbox",
    "terminator",
    "tilix",
    "com.gexperts.tilix",
    "xfce4-terminal",
    "qterminal",
    "lxterminal",
    "mate-terminal",
    "terminology",
    "rio",
    "com.rioterm.rio",
    "contour",
    "org.contourterminal.contour",

    // Authentication, Keyring, Secret & Lockscreen Prompts
    "polkit",
    "polkit-kde-authentication-agent",
    "polkit-kde-authentication-agent-1",
    "org.kde.polkit-kde-authentication-agent-1",
    "polkit-gnome-authentication-agent-1",
    "gcr-prompter",
    "org.gnome.keyring.systemprompter",
    "kwallet",
    "org.kde.kwallet",
    "kwalletd",
    "kwalletd5",
    "kwalletd6",
    "org.kde.kwalletd",
    "org.kde.kwalletd5",
    "org.kde.kwalletd6",
    "ksecretd",
    "org.kde.ksecretd",
    "secretprompter",
    "org.kde.secretprompter",
    "ksshaskpass",
    "org.kde.ksshaskpass",
    "ssh-askpass",
    "lxqt-openssh-askpass",
    "kdesu",
    "org.kde.kdesu",
    "kdesudo",
    "pinentry",
    "org.gnupg.pinentry",
    "kscreenlocker_greet",
    "org.kde.kscreenlocker_greet",
});

constexpr auto kProtectedPrefixes = std::to_array<std::string_view>({
    "jetbrains-idea-",
    "jetbrains-idea.",
    "com.jetbrains.intellij-",
    "com.jetbrains.intellij.",
    "pinentry-",
    "pinentry.",
    "org.gnupg.pinentry-",
    "org.gnupg.pinentry.",
});

std::string modulePath() {
    Dl_info info{};
    if (dladdr(reinterpret_cast<const void *>(&modulePath), &info) != 0 &&
        info.dli_fname != nullptr) {
        return std::string(info.dli_fname);
    }
    return {};
}

std::string identity(std::string value) {
    value = std::filesystem::path(value).filename().string();
    std::transform(value.begin(), value.end(), value.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    if (value.ends_with(".desktop")) {
        value.resize(value.size() - 8);
    }
    return value;
}

class InputKeel final : public AddonInstance, public dbus::ObjectVTable<InputKeel> {
public:
    explicit InputKeel(Instance *instance) : instance_(instance) {
        reloadConfig();
        for (const auto type : {EventType::InputContextFocusIn,
                                EventType::InputContextCapabilityChanged,
                                EventType::InputContextSwitchInputMethod}) {
            watchers_.push_back(instance_->watchEvent(
                type, EventWatcherPhase::PreInputMethod, [this](Event &event) {
                    reconcile(static_cast<InputContextEvent &>(event).inputContext());
                }));
        }
        watchers_.push_back(instance_->watchEvent(
            EventType::InputContextFocusOut, EventWatcherPhase::PostInputMethod,
            [this](Event &) {
                auto *ic = instance_->mostRecentInputContext();
                if (!windowProtected_ && (!ic || !ic->hasFocus())) {
                    restoreLanguage();
                }
            }));
        watchers_.push_back(instance_->watchEvent(
            EventType::InputContextDestroyed, EventWatcherPhase::PostInputMethod,
            [this](Event &event) {
                auto *destroyed = static_cast<InputContextEvent &>(event).inputContext();
                auto *ic = instance_->mostRecentInputContext();
                if (!windowProtected_ && (!ic || ic == destroyed || !ic->hasFocus())) {
                    restoreLanguage();
                }
            }));
        // A changed/misconfigured group must not let a non-US key reach a password IM.
        // Normally the synchronous switch watcher has already selected US.
        watchers_.push_back(instance_->watchEvent(
            EventType::InputContextKeyEvent, EventWatcherPhase::PreInputMethod,
            [this](Event &event) {
                auto &key = static_cast<KeyEvent &>(event);
                reconcile(key.inputContext());
                if (locked_) {
                    if (instance_->inputMethod(key.inputContext()) != "keyboard-us") {
                        key.filterAndAccept();
                    } else {
                        // The core translates rawKey before PreInputMethod.
                        // The compositor's original key uses our US fallback.
                        key.setRawKey(key.origKey());
                    }
                }
            }));
        for (const auto type : {EventType::InputMethodGroupChanged,
                                EventType::GlobalConfigReloaded}) {
            watchers_.push_back(instance_->watchEvent(
                type, EventWatcherPhase::PostInputMethod,
                [this](Event &) {
                    reconcile(instance_->mostRecentInputContext());
                    policyChanged();
                }));
        }
        auto *module = instance_->addonManager().addon("dbus", true);
        if (!module || !module->call<IDBusModule::bus>()->addObjectVTable(
                           "/englishguard", "org.kde.EnglishGuard1", *this)) {
            throw std::runtime_error("Input Keel could not register its D-Bus interface");
        }
        published_ = true;
        reconcile(instance_->mostRecentInputContext());
        loaded();
        FCITX_INFO() << "Input Keel loaded";
    }

    void reloadConfig() override {
        applications_.clear();
        applications_.reserve(kProtectedMarkers.size() + 16);
        for (const auto marker : kProtectedMarkers) {
            applications_.emplace(marker);
        }

        // Desktop categories cover installed terminal emulators without matching
        // arbitrary window titles or unrelated names containing "terminal".
        for (const auto &base : StandardPaths::global().directories(StandardPathsType::Data)) {
            std::error_code error;
            auto root = base / "applications";
            std::filesystem::recursive_directory_iterator entries(
                root, std::filesystem::directory_options::skip_permission_denied, error);
            for (auto end = std::filesystem::recursive_directory_iterator();
                 !error && entries != end; entries.increment(error)) {
                std::error_code entryError;
                if (entries->path().extension() != ".desktop" ||
                    !entries->is_regular_file(entryError)) {
                    continue;
                }
                std::ifstream file(entries->path());
                RawConfig desktop;
                readFromIni(desktop, file);
                auto categories = desktop.get("Desktop Entry/Categories");
                if (!categories ||
                    (";" + categories->value() + ";").find(";TerminalEmulator;") == std::string::npos) {
                    continue;
                }
                auto relative = entries->path().lexically_relative(root).string();
                std::replace(relative.begin(), relative.end(), '/', '-');
                if (auto id = identity(std::move(relative)); !id.empty()) {
                    applications_.insert(std::move(id));
                }
                if (auto wmclass = desktop.get("Desktop Entry/StartupWMClass")) {
                    if (auto id = identity(wmclass->value()); !id.empty()) {
                        applications_.insert(std::move(id));
                    }
                }
            }
        }

        RawConfig config;
        readAsIni(config, "conf/englishguard.conf");
        if (const auto applications = config.get("Applications")) {
            for (const auto &name : applications->subItems()) {
                if (const auto entry = applications->get(name); entry && !entry->value().empty()) {
                    if (auto id = identity(entry->value()); !id.empty()) {
                        applications_.insert(std::move(id));
                    }
                }
            }
        }

        reconcile(instance_->mostRecentInputContext());
        if (published_) {
            policyChanged();
        }
    }

    bool ready() const {
        const auto &manager = instance_->inputMethodManager();
        if (manager.groupCount() != 1) {
            return false;
        }
        const auto &group = manager.currentGroup();
        const auto &list = group.inputMethodList();
        const auto &config = instance_->globalConfig();
        return group.defaultLayout() == "us" &&
               group.defaultInputMethod() == "keyboard-ara" &&
               list.size() == 2 &&
               list[0].name() == "keyboard-us" &&
               list[1].name() == "keyboard-ara" &&
               !config.allowInputMethodForPassword() &&
               !config.activeByDefault() &&
               !config.showPreeditForPassword() &&
               config.shareInputState() == PropertyPropagatePolicy::All &&
               config.resetStateWhenFocusIn() == PropertyPropagatePolicy::No;
    }

    void setWindow(const std::string &desktop, const std::string &resourceClass,
                   const std::string &resourceName) {
        if (desktop.empty() && resourceClass.empty() && resourceName.empty()) {
            windowUpdated(++windowRevision_);
            return;
        }
        windowProtected_ = protectedProgram(desktop) ||
                           protectedProgram(resourceClass) ||
                           protectedProgram(resourceName);
        reconcileWindow();
        windowUpdated(++windowRevision_);
    }

    void toggle() {
        reconcileWindow();
        if (!locked_) {
            instance_->toggle();
        }
    }

    std::tuple<bool, bool, uint64_t, std::string> status() const {
        return {ready(), locked_, windowRevision_, modulePath()};
    }

    FCITX_OBJECT_VTABLE_METHOD(ready, "Ready", "", "b");
    FCITX_OBJECT_VTABLE_METHOD(setWindow, "SetWindow", "sss", "");
    FCITX_OBJECT_VTABLE_METHOD(toggle, "Toggle", "", "");
    FCITX_OBJECT_VTABLE_METHOD(status, "Status", "", "bbts");
    FCITX_OBJECT_VTABLE_SIGNAL(loaded, "Loaded", "");
    FCITX_OBJECT_VTABLE_SIGNAL(policyChanged, "PolicyChanged", "");
    FCITX_OBJECT_VTABLE_SIGNAL(windowUpdated, "WindowUpdated", "t");

private:
    bool protectedProgram(const std::string &program) const {
        const auto name = identity(program);
        if (name.empty()) {
            return false;
        }
        if (applications_.contains(name)) {
            return true;
        }
        for (const auto prefix : kProtectedPrefixes) {
            if (name.starts_with(prefix)) {
                return true;
            }
        }
        return false;
    }

    void lockLanguage() {
        if (!locked_) {
            // State() remains logical even when a password field already reports
            // the US fallback as its current input method.
            savedActive_ = instance_->state() == 2;
            locked_ = true;
        }
    }

    void reconcileWindow() {
        auto *ic = instance_->mostRecentInputContext();
        if (ic && ic->hasFocus()) {
            reconcile(ic);
        } else if (windowProtected_) {
            // The compositor can activate a protected window before its input
            // context exists. Block the shortcut and retain the previous state.
            lockLanguage();
            ScopedFlag guard(changing_);
            instance_->deactivate();
        } else {
            restoreLanguage();
        }
    }

    void reconcile(InputContext *ic) {
        if (changing_ || !ic || !ic->hasFocus()) {
            return;
        }
        const auto flags = ic->capabilityFlags();
        const bool password = flags.test(CapabilityFlag::Password) ||
                              flags.test(CapabilityFlag::Sensitive);
        // Toolkit identities may be nonempty but generic (for example java).
        // The compositor's protected window identity remains authoritative.
        const bool protect = password ||
                             flags.test(CapabilityFlag::Terminal) ||
                             protectedProgram(ic->program()) ||
                             windowProtected_;
        if (protect) {
            lockLanguage();
            ScopedFlag guard(changing_);
            if (instance_->inputMethod(ic) != "keyboard-us") {
                instance_->setCurrentInputMethod(ic, "keyboard-us", false);
            }
        } else {
            restoreLanguage();
        }
    }

    void restoreLanguage() {
        if (!locked_ || changing_) {
            return;
        }
        locked_ = false;
        ScopedFlag guard(changing_);
        if (savedActive_) {
            instance_->activate();
        } else {
            instance_->deactivate();
        }
    }

    Instance *instance_;
    std::unordered_set<std::string> applications_;
    bool windowProtected_ = false;
    bool locked_ = false;
    bool savedActive_ = false;
    bool changing_ = false;
    bool published_ = false;
    uint64_t windowRevision_ = 0;
    std::vector<std::unique_ptr<HandlerTableEntry<EventHandler>>> watchers_;
};

class Factory final : public AddonFactory {
public:
    AddonInstance *create(AddonManager *manager) override {
        return new InputKeel(manager->instance());
    }
};
} // namespace

FCITX_ADDON_FACTORY(Factory)
