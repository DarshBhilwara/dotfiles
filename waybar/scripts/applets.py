#!/usr/bin/python3
"""Compact GTK popups for Waybar's system controls."""

import json
import fcntl
import os
import re
import subprocess
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell
except (ImportError, ValueError):
    GtkLayerShell = None


BG = "#1f1f28"
FG = "#ddd8bb"
ACCENT = "#725e97"
_calendar_lock_fd = None


def acquire_calendar_lock():
    global _calendar_lock_fd
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", os.path.join(os.path.expanduser("~"), ".cache"))
    os.makedirs(runtime_dir, mode=0o700, exist_ok=True)
    lock_path = os.path.join(runtime_dir, "waybar-calendar-applet.lock")
    _calendar_lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(_calendar_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(_calendar_lock_fd)
        _calendar_lock_fd = None
        return False
    return True


def run(args, *, timeout=6):
    return subprocess.run(args, text=True, capture_output=True,
                          timeout=timeout, check=False)


def output(args, *, timeout=6):
    result = run(args, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "The system command failed.")
    return result.stdout.strip()


class Applet:
    def __init__(self, kind):
        self.kind = kind
        self.audio_default_buttons = {"sink": {}, "source": {}}
        self.power_actions = None
        self.window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.window.get_style_context().add_class("applet-window")
        self.window.dialog_open = False
        self.window.set_title("Waybar control")
        self.window.set_default_size(340, -1)
        self.window.set_resizable(False)
        self.window.set_decorated(False)
        self.window.set_skip_taskbar_hint(True)
        self.window.set_skip_pager_hint(True)
        self.window.set_keep_above(True)
        self.window.connect("key-press-event", self.on_key)
        self.window.connect("focus-out-event", self.on_focus_out)
        self.window.connect("destroy", lambda *_: Gtk.main_quit())
        if GtkLayerShell and GtkLayerShell.is_supported():
            GtkLayerShell.init_for_window(self.window)
            GtkLayerShell.set_layer(self.window, GtkLayerShell.Layer.OVERLAY)
            GtkLayerShell.set_anchor(self.window, GtkLayerShell.Edge.TOP, True)
            GtkLayerShell.set_margin(self.window, GtkLayerShell.Edge.TOP, 8)
            if kind != "calendar":
                GtkLayerShell.set_anchor(self.window, GtkLayerShell.Edge.RIGHT, True)
                GtkLayerShell.set_margin(self.window, GtkLayerShell.Edge.RIGHT, 12)
            GtkLayerShell.set_keyboard_mode(self.window, GtkLayerShell.KeyboardMode.ON_DEMAND)

        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        frame.get_style_context().add_class("applet")
        self.window.add(frame)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                       margin_start=14, margin_end=14, margin_top=12, margin_bottom=12)
        frame.pack_start(root, True, True, 0)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        root.pack_start(header, False, False, 0)
        title = {"brightness": "Brightness", "volume": "Volume", "wifi": "Wi-Fi",
                 "bluetooth": "Bluetooth", "calendar": "Calendar",
                 "notifications": "Notifications", "power": "Power",
                 "media": "Media"}[kind]
        heading = Gtk.Label(label=title, xalign=0)
        heading.get_style_context().add_class("heading")
        header.pack_start(heading, True, True, 0)
        close = Gtk.Button.new_from_icon_name("window-close-symbolic", Gtk.IconSize.BUTTON)
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.set_tooltip_text("Close")
        close.connect("clicked", lambda *_: self.window.destroy())
        header.pack_end(close, False, False, 0)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        root.pack_start(self.content, True, True, 0)
        self.status = Gtk.Label(label="", xalign=0, wrap=True, no_show_all=True)
        self.status.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.status.set_max_width_chars(40)
        self.status.get_style_context().add_class("status")
        root.pack_start(self.status, False, False, 0)

        if kind == "brightness":
            self.brightness_ui()
        elif kind == "volume":
            self.volume_ui()
        elif kind == "wifi":
            self.wifi_ui()
        elif kind == "bluetooth":
            self.bluetooth_ui()
        elif kind == "calendar":
            from extras import build_calendar

            self.content.pack_start(build_calendar(), True, True, 0)
        elif kind == "notifications":
            from extras import Notifications

            self.content.pack_start(Notifications(), True, True, 0)
        elif kind == "power":
            from power import PowerActions

            self.power_actions = PowerActions(self.window, self.set_status)
            self.content.pack_start(self.power_actions, False, False, 0)
        elif kind == "media":
            from media import MediaControls

            self.content.pack_start(MediaControls(self.set_status), False, False, 0)
        else:
            raise ValueError("Unknown applet")
        self.window.show_all()
        self.window.present()

    def on_key(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self.window.destroy()
            return True
        modifiers = (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK |
                     Gdk.ModifierType.MOD4_MASK | Gdk.ModifierType.SUPER_MASK |
                     Gdk.ModifierType.META_MASK | Gdk.ModifierType.HYPER_MASK)
        if (self.power_actions and not event.state & modifiers and
                self.power_actions.activate_key(Gdk.keyval_name(event.keyval))):
            return True
        return False

    def on_focus_out(self, *_args):
        GLib.timeout_add(180, self.close_if_inactive)
        return False

    def close_if_inactive(self):
        if not self.window.is_active() and not self.window.dialog_open:
            self.window.destroy()
        return GLib.SOURCE_REMOVE

    def set_status(self, message):
        self.status.set_text(message)
        self.status.set_visible(bool(message))

    def button(self, label, callback):
        button = Gtk.Button(label=label)
        button.set_halign(Gtk.Align.FILL)
        button.connect("clicked", callback)
        self.content.pack_start(button, False, False, 0)
        return button

    def scale(self, parent, value, setter, *, minimum=0, maximum=100):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        parent.pack_start(row, False, False, 0)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, minimum, maximum, 1)
        scale.get_style_context().add_class("applet-scale")
        scale.set_draw_value(False)
        scale.set_hexpand(True)
        scale.set_value(value)
        value_label = Gtk.Label(label=f"{value}%", xalign=1)
        value_label.set_width_chars(5)
        row.pack_start(scale, True, True, 0)
        row.pack_start(value_label, False, False, 0)
        state = {"source": 0}

        def apply_value():
            state["source"] = 0
            setter(round(scale.get_value()))
            return GLib.SOURCE_REMOVE

        def changed(widget):
            value_label.set_text(f"{round(widget.get_value())}%")
            if state["source"]:
                GLib.source_remove(state["source"])
            state["source"] = GLib.timeout_add(80, apply_value)

        def released(*_):
            if state["source"]:
                GLib.source_remove(state["source"])
                apply_value()
            return False

        scale.connect("value-changed", changed)
        scale.connect("button-release-event", released)
        return scale

    def brightness_ui(self):
        try:
            listing = output(["brightnessctl", "-c", "backlight", "-l", "-m"])
            devices = []
            for line in listing.splitlines():
                fields = line.split(",")
                if len(fields) < 4:
                    continue
                device, _, _, percent = fields[:4]
                devices.append((device, self.brightness_name(device),
                                int(percent.rstrip("%"))))
            if not devices:
                raise RuntimeError("No screen backlight was found.")
            scroller, rows = self.device_list()
            for device, label, value in devices:
                row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                rows.pack_start(row, False, False, 0)
                row.pack_start(Gtk.Label(label=label, xalign=0), False, False, 0)
                self.scale(row, value, lambda percent, device=device:
                           self.set_brightness(device, percent), minimum=1)
            scroller.show_all()
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            self.set_status(str(error))

    def set_brightness(self, device, value):
        self._set_value(["brightnessctl", "-q", "-d", device,
                         "s", f"{value}%"])

    @staticmethod
    def brightness_name(device):
        match = re.search(r"card\d+-(eDP-\d+|DP-\d+|HDMI-A-\d+)",
                          os.path.realpath(f"/sys/class/backlight/{device}"))
        if match:
            return match.group(1)
        if device.startswith("amdgpu_bl"):
            return f"GPU {device.removeprefix('amdgpu_bl')}".strip()
        if device.endswith("_backlight"):
            return device.removesuffix("_backlight").replace("_", " ").title()
        return device.replace("_", " ").title()

    def volume_ui(self):
        try:
            if not hasattr(self, "volume_refresh"):
                self.volume_refresh = Gtk.Button(label="Refresh audio devices")
                self.volume_refresh.connect("clicked", self.refresh_volume)
                self.content.pack_start(self.volume_refresh, False, False, 0)
            sinks = json.loads(output(["pactl", "-f", "json", "list", "sinks"]))
            sources = json.loads(output(["pactl", "-f", "json", "list", "sources"]))
            microphones = [source for source in sources
                           if source.get("monitor_of_sink") is None
                           and not source.get("name", "").endswith(".monitor")]
            if not sinks and not microphones:
                if getattr(self, "sink_scroller", None):
                    self.sink_scroller.destroy()
                    self.sink_scroller = None
                raise RuntimeError("No audio devices were found.")
            try:
                self.default_sink = output(["pactl", "get-default-sink"])
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                self.default_sink = None
            try:
                self.default_source = output(["pactl", "get-default-source"])
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                self.default_source = None
            if getattr(self, "sink_scroller", None):
                self.sink_scroller.destroy()
            self.audio_default_buttons = {"sink": {}, "source": {}}
            scroller, rows = self.device_list()
            self.sink_scroller = scroller
            groups = (("Outputs", "sink", sinks, self.default_sink),
                      ("Inputs", "source", microphones, self.default_source))
            for heading, kind, devices, default in groups:
                if not devices:
                    continue
                if kind == "source" and sinks:
                    rows.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 4)
                rows.pack_start(Gtk.Label(label=heading, xalign=0), False, False, 0)
                for device in devices:
                    name = device["name"]
                    label = device.get("description") or name
                    channel = next(iter(device.get("volume", {}).values()), {})
                    current = int(str(channel.get("value_percent", "0%")).rstrip("%"))
                    self.audio_device_row(rows, name, label, current,
                                          bool(device.get("mute")), name == default, kind)
            scroller.show_all()
            self.set_status("")
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            self.set_status(str(error))

    def refresh_volume(self, *_):
        self.volume_ui()

    def device_list(self):
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_overlay_scrolling(False)
        scroller.set_propagate_natural_height(True)
        scroller.set_max_content_height(360)
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        scroller.add(rows)
        self.content.pack_start(scroller, True, True, 0)
        return scroller, rows

    def audio_device_row(self, rows, device, name, value, muted, is_default, kind):
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        rows.pack_start(row, False, False, 0)
        heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.pack_start(heading, False, False, 0)
        label = Gtk.Label(label=self.short_audio_name(name), xalign=0, hexpand=True)
        label.set_max_width_chars(28)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_tooltip_text(name)
        heading.pack_start(label, True, True, 0)
        mute = Gtk.Button(label="Unmute" if muted else "Mute")
        mute.muted = muted
        mute.connect("clicked", self.toggle_device_mute, kind, device, mute)
        heading.pack_start(mute, False, False, 0)
        default = Gtk.Button(label="Default" if is_default else "Set default")
        default.set_sensitive(not is_default)
        default.connect("clicked", self.make_default_audio_device, kind, device, default)
        heading.pack_start(default, False, False, 0)
        self.audio_default_buttons[kind][device] = default
        self.scale(row, value, lambda percent: self.set_device_volume(kind, device, percent),
                   maximum=max(value, 100))

    @staticmethod
    def short_audio_name(description):
        name = re.sub(r"\s+", " ", description).strip()
        name = re.sub(r"\s+Digital Stereo \(HDMI\)$", " · HDMI", name, flags=re.I)
        name = re.sub(r"\s+Analog Stereo$", " · Analog", name, flags=re.I)
        name = re.sub(r"\s+Speaker \+ Headphones$", " · Speakers", name, flags=re.I)
        name = re.sub(r"\s+Stereo$", "", name, flags=re.I)
        return name or "Audio output"

    def set_device_volume(self, kind, device, value):
        self._set_value(["pactl", f"set-{kind}-volume", device, f"{value}%"])

    def toggle_device_mute(self, _button, kind, device, button):
        try:
            muted = not button.muted
            output(["pactl", f"set-{kind}-mute", device, "1" if muted else "0"])
            button.muted = muted
            button.set_label("Unmute" if muted else "Mute")
            self.set_status("")
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            self.set_status(str(error))

    def make_default_audio_device(self, _button, kind, device, button):
        try:
            output(["pactl", f"set-default-{kind}", device])
            self.update_default_buttons(self.audio_default_buttons[kind], button)
            self.set_status("")
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            self.set_status(str(error))

    @staticmethod
    def update_default_buttons(buttons, selected):
        for button in buttons.values():
            is_default = button is selected
            button.set_label("Default" if is_default else "Set default")
            button.set_sensitive(not is_default)

    def _set_value(self, args):
        try:
            result = run(args)
            if result.returncode:
                self.set_status(result.stderr.strip() or "Could not apply that setting.")
            else:
                self.set_status("")
        except (OSError, subprocess.TimeoutExpired) as error:
            self.set_status(str(error))
        return GLib.SOURCE_REMOVE

    def wifi_ui(self):
        from wifi import Wifi

        self.content.pack_start(Wifi(self.set_status), True, True, 0)

    def bluetooth_ui(self):
        from bluetooth import BluetoothControls

        self.content.pack_start(BluetoothControls(), False, False, 0)


def main():
    if len(sys.argv) != 2:
        print("Usage: applets.py brightness|volume|wifi|bluetooth|calendar|notifications|power|media", file=sys.stderr)
        return 2
    if sys.argv[1] == "calendar" and not acquire_calendar_lock():
        return 0
    if not Gtk.init_check()[0]:
        print("Could not connect to a graphical display.", file=sys.stderr)
        return 1
    css = Gtk.CssProvider()
    css.load_from_data((f"""
        window {{ background-color: {BG}; color: {FG}; }}
        window.applet-window {{ background-color: transparent; }}
        .applet {{ background-color: {BG}; color: {FG}; border: 1px solid {ACCENT}; border-radius: 10px; }}
        .heading {{ color: {FG}; font-size: 14px; font-weight: bold; }}
        .status {{ color: {FG}; }}
        button {{ background: #2a2a36; color: {FG}; border: 1px solid #454454; border-radius: 6px; padding: 5px 8px; }}
        button:hover {{ background: {ACCENT}; }}
        button.power-action {{ min-width: 86px; min-height: 68px; padding: 9px; }}
        label.power-shortcut {{ color: #aaa5c6; font-size: 10px; }}
        scale.applet-scale {{ min-height: 20px; padding: 4px 10px; }}
        scale.applet-scale trough {{ min-height: 7px; background: #555568; border: none; border-radius: 4px; box-shadow: none; }}
        scale.applet-scale highlight {{ background: #aa91cf; border: none; border-radius: 4px; box-shadow: none; }}
        scale.applet-scale slider {{ min-width: 14px; min-height: 14px; background: {FG}; border: 1px solid {BG}; border-radius: 50%; box-shadow: none; }}
        entry {{ background: #2a2a36; color: {FG}; }}
    """).encode())
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    Applet(sys.argv[1])
    Gtk.main()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, ImportError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2)
