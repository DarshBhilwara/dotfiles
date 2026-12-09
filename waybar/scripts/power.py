"""Compact Hyprland power actions for the Waybar popup."""

import os
import subprocess

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk


ACTIONS = (
    ("s", "Power off", "system-shutdown-symbolic",
     ("hyprshutdown", "--top-label", "Shutting down…", "--post-cmd", "systemctl poweroff")),
    ("u", "Suspend", "media-playback-pause-symbolic", ("systemctl", "suspend")),
    ("r", "Restart", "system-reboot-symbolic",
     ("hyprshutdown", "--top-label", "Restarting…", "--post-cmd", "systemctl reboot")),
    ("l", "Lock", "system-lock-screen-symbolic", ("hyprlock",)),
    ("e", "Log out", "system-log-out-symbolic",
     ("hyprshutdown", "--top-label", "Logging out…")),
)
ACTION_BY_KEY = {shortcut: (title, command) for shortcut, title, _icon, command in ACTIONS}


class PowerActions(Gtk.Grid):
    def __init__(self, window, set_status):
        super().__init__(column_spacing=8, row_spacing=8, column_homogeneous=True)
        self.window = window
        self.set_status = set_status
        self.buttons = {}
        self.action_pending = False

        for index, (shortcut, title, icon_name, _command) in enumerate(ACTIONS):
            row, column = divmod(index, 3)
            button = self.make_button(shortcut, title, icon_name)
            button.connect("clicked", self.activate_action, shortcut)
            self.attach(button, column, row, 1, 1)
            self.buttons[shortcut] = button

    @staticmethod
    def make_button(shortcut, title, icon_name):
        button = Gtk.Button()
        button.get_style_context().add_class("power-action")
        button.set_tooltip_text(f"{title} ({shortcut.upper()})")
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        icon = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.DIALOG)
        label = Gtk.Label(label=title)
        key_label = Gtk.Label(label=shortcut.upper())
        key_label.get_style_context().add_class("power-shortcut")
        content.pack_start(icon, False, False, 0)
        content.pack_start(label, False, False, 0)
        content.pack_start(key_label, False, False, 0)
        button.add(content)
        return button

    def activate_key(self, key):
        shortcut = (key or "").lower()
        if shortcut not in self.buttons:
            return False
        self.activate(shortcut)
        return True

    def activate_action(self, _button, shortcut):
        self.activate(shortcut)

    def activate(self, shortcut):
        if self.action_pending:
            return
        title, command = ACTION_BY_KEY[shortcut]
        self.action_pending = True
        try:
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as error:
            self.action_pending = False
            self.set_status(f"Could not launch {command[0]}: {error}")
            return

        if command[0] == "hyprlock":
            self.window.destroy()
            return

        for button in self.buttons.values():
            button.set_sensitive(False)
        self.set_status(f"Starting {title}…")
        GLib.child_watch_add(GLib.PRIORITY_DEFAULT, process.pid, self.report_exit,
                             process, command[0], title)

    def report_exit(self, _pid, status, process, command, title):
        self.action_pending = False
        exit_code = os.waitstatus_to_exitcode(status)
        process.returncode = exit_code
        if exit_code:
            for button in self.buttons.values():
                button.set_sensitive(True)
            self.set_status(f"{command} could not start {title.lower()} (status {exit_code}).")
        else:
            self.window.destroy()
