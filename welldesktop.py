"""Make a PyQt6 app look at home on KDE and on GNOME-style desktops.

Call prepare() before creating the QApplication and apply(app) straight after.

On KDE nothing is changed: the system Qt already uses Breeze and KDE's
colours. Elsewhere the app uses Fusion with the GTK theme's own colours
(or GNOME's Adwaita colours), follows the light/dark setting and accent
colour, and keeps up when they change.
"""

import ctypes
import os
import re
import subprocess
import sys

from PyQt6.QtCore import QEvent, QFileSystemWatcher, QLibraryInfo, QObject, QTimer, pyqtSlot
from PyQt6.QtDBus import QDBusConnection, QDBusMessage
from PyQt6.QtGui import QColor, QFont, QIcon, QPalette
from PyQt6.QtWidgets import QApplication, QPlainTextEdit, QProxyStyle, QStyle, QTextEdit

# libadwaita accent colours (GNOME 47+)
ACCENTS = {
    "blue": "#3584e4", "teal": "#2190a4", "green": "#3a944a",
    "yellow": "#c88800", "orange": "#ed5b00", "red": "#e62d42",
    "pink": "#d56199", "purple": "#9141ac", "slate": "#6f8396",
}

# Ubuntu's Yaru theme colours
YARU = {
    "": "#e95420", "bark": "#787859", "sage": "#657b69", "olive": "#4b8501",
    "viridian": "#03875b", "prussiangreen": "#308280", "blue": "#0073e5",
    "purple": "#7764d8", "magenta": "#b34cb3", "red": "#da3450",
}

LIGHT = {"window": "#fafafb", "base": "#ffffff", "alt": "#f4f4f5",
         "text": "#2e2e33", "button": "#ebebed", "accent_text": "#ffffff"}
DARK = {"window": "#222226", "base": "#1d1d20", "alt": "#28282c",
        "text": "#ffffff", "button": "#38383c", "accent_text": "#ffffff"}
PLAIN_BLACK = "#242424"


def is_kde():
    return "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper()


def prepare():
    if is_kde():
        return
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    # Qt draws its own plain title bars on GNOME under Wayland; through
    # XWayland the window gets GNOME's real title bar instead.
    if "GNOME" in desktop and os.environ.get("XDG_SESSION_TYPE") == "wayland":
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb;wayland")
    if "QT_QPA_PLATFORMTHEME" not in os.environ:
        os.environ["QT_QPA_PLATFORMTHEME"] = "gtk3" if _has_gtk3_theme() else "xdgdesktopportal"


def apply(app):
    if is_kde():
        return
    app.setStyle(_Style("Fusion"))
    app._well_desktop = _Desktop(app)


def _has_gtk3_theme():
    plugins = QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath)
    return os.path.exists(os.path.join(plugins, "platformthemes", "libqgtk3.so"))


PORTAL = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
          "org.freedesktop.portal.Settings")


def read_settings():
    # Snaps can't run gsettings, so they ask the desktop portal instead
    if not os.environ.get("SNAP"):
        settings = read_gsettings()
        if settings:
            return settings
    return read_portal()


def read_gsettings():
    env = dict(os.environ)
    # A bundled app may have pointed the library path at its own copies,
    # which the system's gsettings mustn't pick up.
    if "LD_LIBRARY_PATH_ORIG" in env:
        env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    elif getattr(sys, "frozen", False):
        env.pop("LD_LIBRARY_PATH", None)
    try:
        out = subprocess.run(["gsettings", "list-recursively", "org.gnome.desktop.interface"],
                             capture_output=True, text=True, timeout=3, env=env).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    values = {}
    for line in out.splitlines():
        parts = line.split(" ", 2)
        if len(parts) == 3:
            values[parts[1]] = parts[2].strip("'")
    return values


def read_portal():
    bus = QDBusConnection.sessionBus()

    def read(namespace, key):
        message = QDBusMessage.createMethodCall(*PORTAL, "ReadOne")
        message.setArguments([namespace, key])
        reply = bus.call(message, timeout=1000)
        if reply.type() == QDBusMessage.MessageType.ReplyMessage and reply.arguments():
            return reply.arguments()[0]
        return None

    values = {}
    scheme = read("org.freedesktop.appearance", "color-scheme")
    if isinstance(scheme, int):
        values["color-scheme"] = {1: "prefer-dark", 2: "prefer-light"}.get(scheme, "default")
    accent = read("org.freedesktop.appearance", "accent-color")
    if isinstance(accent, tuple) and len(accent) == 3 and all(0 <= x <= 1 for x in accent):
        values["accent-rgb"] = QColor.fromRgbF(*accent).name()
    for key in ("gtk-theme", "icon-theme", "font-name"):
        value = read("org.gnome.desktop.interface", key)
        if isinstance(value, str):
            values[key] = value
    return values


def is_dark(settings):
    scheme = settings.get("color-scheme", "default")
    if scheme == "prefer-dark":
        return True
    if scheme == "prefer-light":
        return False
    return settings.get("gtk-theme", "").lower().endswith("dark")


def colours(settings, dark):
    c = theme_colours(settings.get("gtk-theme", ""), dark)
    if not c:
        return adwaita_colours(settings, dark)
    if dark:
        # text areas keep the plain black other apps use, not the theme's tint
        c["editor"] = PLAIN_BLACK
    return c


def adwaita_colours(settings, dark):
    c = dict(DARK if dark else LIGHT)
    theme = settings.get("gtk-theme", "").lower()
    if theme.endswith("-dark"):
        theme = theme[:-5]
    if settings.get("accent-rgb"):
        c["accent"] = settings["accent-rgb"]
    elif theme.startswith("yaru"):
        c["accent"] = YARU.get(theme[5:], YARU[""])
    else:
        c["accent"] = ACCENTS.get(settings.get("accent-color"), ACCENTS["blue"])
    return c


def theme_colours(name, dark):
    """Colours from the GTK 3 theme's own files, e.g. Zorin's themes."""
    if not name or name.lower().startswith(("adwaita", "yaru")):
        return None
    names = [name]
    if dark and name.lower().endswith("-light"):
        names.insert(0, name[:-6] + "-Dark")
    elif not dark and name.lower().endswith("-dark"):
        names.insert(0, name[:-5] + "-Light")

    data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    dirs = [os.path.join(data, "themes"), os.path.expanduser("~/.themes")]
    dirs += [os.path.join(d, "themes") for d in
             (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")]

    for theme in names:
        for folder in dirs:
            for css in (["gtk-dark.css"] if dark else []) + ["gtk.css"]:
                path = os.path.join(folder, theme, "gtk-3.0", css)
                found = _read_define_colors(path)
                if found:
                    return found
    return None


def _read_define_colors(path):
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    defined = dict(re.findall(r"@define-color\s+([\w-]+)\s+([^;]+);", text))

    def get(key, seen=()):
        value = defined.get(key, "").strip()
        if value.startswith("@") and value not in seen:
            return get(value[1:], seen + (value,))
        return _parse_colour(value)

    window, base = get("theme_bg_color"), get("theme_base_color")
    fg, accent = get("theme_fg_color"), get("theme_selected_bg_color")
    if not all((window, base, fg, accent)):
        return None
    return {
        "window": window, "base": base, "accent": accent,
        "text": get("theme_text_color") or fg, "window_text": fg,
        "accent_text": get("theme_selected_fg_color") or QColor("#ffffff"),
        "placeholder": get("placeholder_text_color"),
        "disabled": get("insensitive_fg_color"),
        "button": _mix(window, fg, 0.1),
        "alt": _mix(base, fg, 0.04),
    }


def _parse_colour(value):
    m = re.fullmatch(r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)", value)
    if m:
        r, g, b = (int(float(x)) for x in m.groups()[:3])
        return QColor(r, g, b, int(float(m.group(4) or 1) * 255))
    colour = QColor(value)
    return colour if value and colour.isValid() else None


def _mix(a, b, amount):
    return QColor(round(a.red() + (b.red() - a.red()) * amount),
                  round(a.green() + (b.green() - a.green()) * amount),
                  round(a.blue() + (b.blue() - a.blue()) * amount))


def make_palette(c, dark):
    c = {k: QColor(v) for k, v in c.items() if v is not None}
    text = c["text"]
    window_text = c.get("window_text", text)
    accent = c["accent"]

    p = QPalette(c["button"], c["window"])
    for role, colour in [
        (QPalette.ColorRole.WindowText, window_text),
        (QPalette.ColorRole.ButtonText, window_text),
        (QPalette.ColorRole.Text, text),
        (QPalette.ColorRole.Base, c["base"]),
        (QPalette.ColorRole.AlternateBase, c["alt"]),
        (QPalette.ColorRole.ToolTipBase, c["base"]),
        (QPalette.ColorRole.ToolTipText, text),
        (QPalette.ColorRole.Highlight, accent),
        (QPalette.ColorRole.HighlightedText, c["accent_text"]),
        (QPalette.ColorRole.Link, accent.lighter(130) if dark else accent.darker(115)),
        (QPalette.ColorRole.LinkVisited, accent.lighter(110) if dark else accent.darker(140)),
    ]:
        p.setColor(role, colour)

    faded = QColor(text)
    faded.setAlphaF(0.5)
    p.setColor(QPalette.ColorRole.PlaceholderText, c.get("placeholder", faded))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText,
                 QPalette.ColorRole.Text):
        p.setColor(QPalette.ColorGroup.Disabled, role, c.get("disabled", faded))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Highlight, c["button"])
    return p


class _Style(QProxyStyle):
    # GNOME apps don't underline menu and button shortcut letters
    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_UnderlineShortcut:
            return 0
        return super().styleHint(hint, option, widget, returnData)


class _Desktop(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.dark = False
        self.editor = None
        self.settings = None
        self.timer = QTimer(self, singleShot=True, interval=300, timeout=self.update)
        self.update()

        QDBusConnection.sessionBus().connect(*PORTAL, "SettingChanged", self.portal_changed)
        # Settings live in dconf; watch its folder and re-read after a change.
        folder = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "dconf")
        self.watcher = QFileSystemWatcher(self)
        if os.path.isdir(folder):
            self.watcher.addPath(folder)
            self.watcher.directoryChanged.connect(lambda _: self.timer.start())
        app.installEventFilter(self)

    def update(self):
        settings = read_settings()
        if settings == self.settings:
            return
        self.settings = settings
        self.dark = is_dark(settings)
        c = colours(settings, self.dark)
        self.editor = c.pop("editor", None)
        self.app.setPalette(make_palette(c, self.dark))

        if os.environ.get("QT_QPA_PLATFORMTHEME") != "gtk3":
            # without the GTK theme plugin Qt doesn't know GNOME's font or icons
            font = settings.get("font-name", "")
            name, _, size = font.rpartition(" ")
            if name and size.replace(".", "", 1).isdigit():
                self.app.setFont(QFont(name, round(float(size))))
            if settings.get("icon-theme"):
                QIcon.setThemeName(settings["icon-theme"])

        for widget in self.app.topLevelWidgets():
            self.colour_text_areas(widget)
            if widget.isVisible():
                set_title_bar_style(widget, self.dark)

    @pyqtSlot(QDBusMessage)
    def portal_changed(self, message):
        self.timer.start()

    def colour_text_areas(self, window):
        palette = self.app.palette()
        if self.editor:
            palette.setColor(QPalette.ColorRole.Base, QColor(self.editor))
        for area in window.findChildren(QPlainTextEdit) + window.findChildren(QTextEdit):
            area.setPalette(palette)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Show and getattr(obj, "isWindow", None) and obj.isWindow():
            self.colour_text_areas(obj)
            set_title_bar_style(obj, self.dark)
        return False


_x11 = None


def set_title_bar_style(widget, dark):
    """Ask the window manager for a dark or light title bar (X11 only)."""
    global _x11
    if QApplication.platformName() != "xcb":
        return
    if _x11 is None:
        try:
            lib = ctypes.CDLL("libX11.so.6")
            lib.XOpenDisplay.restype = ctypes.c_void_p
            lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
            lib.XInternAtom.restype = ctypes.c_ulong
            lib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
            lib.XChangeProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
                                            ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_char_p, ctypes.c_int]
            lib.XFlush.argtypes = [ctypes.c_void_p]
            display = lib.XOpenDisplay(None)
            _x11 = (lib, display) if display else False
        except OSError:
            _x11 = False
    if not _x11:
        return
    lib, display = _x11
    value = b"dark" if dark else b"light"
    lib.XChangeProperty(display, int(widget.winId()),
                        lib.XInternAtom(display, b"_GTK_THEME_VARIANT", 0),
                        lib.XInternAtom(display, b"UTF8_STRING", 0),
                        8, 0, value, len(value))
    lib.XFlush(display)
