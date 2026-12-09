"""Calendar and Dunst notification applets."""

from datetime import date
from html import unescape
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk, Pango


DUNST_NAME = "org.freedesktop.Notifications"
DUNST_PATH = "/org/freedesktop/Notifications"
DUNST_INTERFACE = "org.dunstproject.cmd0"
PROPERTIES = "org.freedesktop.DBus.Properties"


def connect_dunst(callback):
    Gio.DBusProxy.new_for_bus(
        Gio.BusType.SESSION, Gio.DBusProxyFlags.DO_NOT_AUTO_START, None,
        DUNST_NAME, DUNST_PATH, DUNST_INTERFACE, None, callback,
    )


def read_property(proxy, key, default=None):
    value = proxy.get_cached_property(key)
    return default if value is None else value.unpack()


def pending_count(proxy):
    return read_property(proxy, "displayedLength", 0) + read_property(proxy, "waitingLength", 0)


def build_calendar():
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    calendar = Gtk.Calendar()
    today_button = Gtk.Button(label="Today", halign=Gtk.Align.END)
    box.pack_start(calendar, True, True, 0)
    box.pack_start(today_button, False, False, 0)

    def mark_today(*_):
        today = date.today()
        year, month, _ = calendar.get_date()
        calendar.clear_marks()
        if (year, month + 1) == (today.year, today.month):
            calendar.mark_day(today.day)

    def select_today(*_):
        today = date.today()
        calendar.select_month(today.month - 1, today.year)
        calendar.select_day(today.day)
        mark_today()

    calendar.connect("month-changed", mark_today)
    today_button.connect("clicked", select_today)
    select_today()
    return box


def notification_text(value):
    return unescape(re.sub(r"</?(?:b|i|u|a|img)\b[^>]*>", "", value, flags=re.I)).strip()


def notification_window(entry, clients):
    appname = notification_text(entry.get("appname", "")).casefold()
    origin = notification_text(entry.get("body", "")).partition("\n")[0].strip().casefold()
    whatsapp = appname == "whatsapp" or origin == "web.whatsapp.com"
    brave_classes = {"brave", "brave-browser", "brave-browser-beta", "brave-browser-nightly"}
    if whatsapp or appname in brave_classes | {"brave browser"}:
        classes = brave_classes
    else:
        classes = {appname.removesuffix(".desktop")} - {""}
    matches = [
        client for client in clients
        if classes.intersection(
            client.get(key, "").casefold() for key in ("class", "initialClass")
        )
    ]
    if whatsapp:
        matches = [client for client in matches if re.search(r"\bwhatsapp\b", client.get("title", ""), re.I)]
    if len(matches) == 1:
        return matches[0]
    return None


class Notifications(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.get_style_context().add_class("notification-history")
        css = Gtk.CssProvider()
        css.load_from_data(b"""
            .notification-history separator {
                min-height: 1px;
                background-color: #797087;
            }
            .notification-history .notification-app { color: #c0a0dd; }
            .notification-history .notification-title { font-weight: bold; }
        """)
        Gtk.StyleContext.add_provider_for_screen(self.get_screen(), css,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.proxy = None
        self.entries = None
        self.request = None
        self.follow_in_flight = False
        self.cancel = Gio.Cancellable()
        self.connect("destroy", lambda *_: self.cancel.cancel())

        toolbar = Gtk.Box(spacing=8)
        self.pause = Gtk.Button(label="Do Not Disturb")
        self.pause.connect("clicked", self.toggle_pause)
        self.clear = Gtk.Button(label="Clear all", tooltip_text="Dismiss and remove all notifications")
        self.clear.connect("clicked", self.clear_all)
        toolbar.pack_start(self.pause, True, True, 0)
        toolbar.pack_end(self.clear, False, False, 0)
        self.pack_start(toolbar, False, False, 0)

        self.archive = Gtk.Button(no_show_all=True, tooltip_text="Move active and queued notifications into history")
        self.archive.connect("clicked", lambda *_: self.modify("NotificationCloseAll"))
        self.pack_start(self.archive, False, False, 0)

        self.message = Gtk.Label(label="Loading notification history…", xalign=0, wrap=True)
        self.pack_start(self.message, False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_overlay_scrolling(False)
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(380)
        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scroll.add(self.rows)
        self.pack_start(scroll, True, True, 0)
        self.pause.set_sensitive(False)
        self.clear.set_sensitive(False)
        connect_dunst(self.connected)

    def connected(self, _source, result):
        if self.cancel.is_cancelled():
            return
        try:
            self.proxy = Gio.DBusProxy.new_for_bus_finish(result)
        except GLib.Error:
            self.message.set_text("Dunst is unavailable.")
            return
        self.proxy.connect("notify::g-name-owner", self.refresh)
        self.proxy.connect("g-properties-changed", self.properties_changed)
        self.refresh()

    def properties_changed(self, _proxy, changed, _invalidated):
        if "historyLength" in changed.unpack():
            self.refresh()
        else:
            self.update_controls()

    def update_controls(self):
        paused = read_property(self.proxy, "paused")
        pending = pending_count(self.proxy)
        self.pause.set_sensitive(paused is not None)
        self.pause.set_label("Do Not Disturb · On" if paused else "Do Not Disturb · Off")
        self.clear.set_sensitive(bool(self.entries) or pending > 0)
        self.archive.set_label(f"Move to history ({pending})")
        self.archive.set_visible(pending > 0)

    def refresh(self, *_):
        if self.cancel.is_cancelled():
            return
        self.update_controls()
        request = self.request = object()
        if not self.proxy.get_name_owner():
            self.render([])
            self.message.set_text("Dunst is unavailable.")
            return

        def loaded(proxy, result):
            if request is not self.request or self.cancel.is_cancelled():
                return
            try:
                entries, = proxy.call_finish(result).unpack()
            except GLib.Error:
                self.message.set_text("Could not load Dunst history.")
                self.message.show()
                return
            self.render(entries)

        self.proxy.call("NotificationListHistory", None, Gio.DBusCallFlags.NONE, 4000,
                        self.cancel, loaded)

    def render(self, entries):
        self.message.set_text("" if entries else "No saved notifications")
        self.message.set_visible(not entries)
        if self.entries == entries:
            return
        self.entries = entries
        for row in self.rows.get_children():
            row.destroy()
        for index, entry in enumerate(entries):
            row = Gtk.Box(spacing=8)
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            application = notification_text(entry["appname"])
            if application:
                label = self.add_text(labels, application)
                label.get_style_context().add_class("notification-app")
            title = self.add_text(labels, notification_text(entry["summary"]) or "Notification")
            title.get_style_context().add_class("notification-title")
            if body := notification_text(entry["body"]):
                self.add_text(labels, body)
            open_button = Gtk.Button()
            open_button.set_halign(Gtk.Align.FILL)
            open_button.set_hexpand(True)
            open_button.set_relief(Gtk.ReliefStyle.NONE)
            open_button.get_accessible().set_name(f"Focus {title.get_text()}")
            open_button.get_accessible().set_name(
                f"Open notification from {application or 'unknown app'}: "
                f"{notification_text(entry['summary'])}"
            )
            for label in labels.get_children():
                if isinstance(label, Gtk.Label):
                    label.set_selectable(False)
            open_button.add(labels)
            open_button.set_tooltip_text("Focus this notification's window")
            open_button.connect("clicked", self.focus_notification, entry)
            row.pack_start(open_button, True, True, 0)
            remove = Gtk.Button.new_from_icon_name("window-close-symbolic", Gtk.IconSize.BUTTON)
            remove.set_valign(Gtk.Align.START)
            remove.set_relief(Gtk.ReliefStyle.NONE)
            remove.set_tooltip_text("Remove notification")
            remove.connect("clicked", self.remove, entry["id"])
            row.pack_end(remove, False, False, 0)
            if index:
                divider = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
                divider.set_size_request(-1, 1)
                self.rows.pack_start(divider, False, True, 0)
            self.rows.pack_start(row, False, False, 2)
        self.rows.show_all()
        self.update_controls()

    @staticmethod
    def add_text(box, text):
        label = Gtk.Label(label=text, xalign=0, wrap=True, selectable=True)
        label.set_max_width_chars(36)
        label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        box.pack_start(label, False, False, 0)
        return label

    def remove(self, _button, entry_id):
        self.modify("NotificationRemoveFromHistory", GLib.Variant("(u)", (entry_id,)))

    def focus_notification(self, button, entry):
        if self.follow_in_flight:
            return
        self.follow_in_flight = True
        button.set_sensitive(False)
        applet = self.get_toplevel()
        applet.dialog_open = True
        self.message.set_text("Finding the notification's window…")
        self.message.show()
        owner = self.proxy.get_name_owner()

        def follow():
            try:
                result = subprocess.run(
                    ["hyprctl", "-j", "clients"], capture_output=True, text=True,
                    timeout=2, check=True,
                )
                clients = json.loads(result.stdout)
                client = notification_window(entry, clients)
                if client is None:
                    raise ValueError("Could not identify one matching window.")
                address = client.get("address", "")
                if not re.fullmatch(r"0x[0-9a-fA-F]+", address):
                    raise ValueError("The matching window has no valid address.")
                subprocess.run(
                    ["hyprctl", "dispatch", f"hl.dsp.focus({{ window = 'address:{address}' }})"],
                    capture_output=True, text=True, timeout=2, check=True,
                )
                result = subprocess.run(
                    ["hyprctl", "-j", "activewindow"], capture_output=True, text=True,
                    timeout=2, check=True,
                )
                active = json.loads(result.stdout)
                if active.get("address", "").lower() != address.lower():
                    raise ValueError("The matching window did not receive focus.")
                if not self.cancel.is_cancelled():
                    GLib.idle_add(self.remove_followed_notification, entry, owner, button)
            except (OSError, subprocess.SubprocessError, ValueError) as error:
                if not self.cancel.is_cancelled():
                    GLib.idle_add(self.follow_failed, button, str(error))

        Thread(target=follow, daemon=True).start()

    def remove_followed_notification(self, entry, owner, button):
        if self.cancel.is_cancelled():
            return GLib.SOURCE_REMOVE
        if self.proxy.get_name_owner() != owner:
            self.follow_failed(button, "Dunst restarted before the notification could be removed.")
            return GLib.SOURCE_REMOVE
        self.proxy.call(
            "NotificationRemoveFromHistory",
            GLib.Variant("(u)", (entry["id"],)),
            Gio.DBusCallFlags.NONE,
            4000,
            self.cancel,
            lambda proxy, result: self.follow_finished(proxy, result, button),
        )
        return GLib.SOURCE_REMOVE

    def follow_finished(self, proxy, result, button):
        if self.cancel.is_cancelled():
            return
        try:
            proxy.call_finish(result)
        except GLib.Error:
            self.follow_failed(button, "Could not remove the notification from history.")
            return
        self.get_toplevel().destroy()

    def follow_failed(self, button, message):
        if self.cancel.is_cancelled():
            return GLib.SOURCE_REMOVE
        self.follow_in_flight = False
        self.get_toplevel().dialog_open = False
        button.set_sensitive(True)
        self.message.set_text(message)
        self.message.show()
        return GLib.SOURCE_REMOVE

    def toggle_pause(self, _button):
        paused = not read_property(self.proxy, "paused", False)
        self.modify(f"{PROPERTIES}.Set", GLib.Variant(
            "(ssv)", (DUNST_INTERFACE, "paused", GLib.Variant("b", paused)),
        ))

    def clear_all(self, _button):
        if pending_count(self.proxy):
            self.modify("NotificationCloseAll", then=lambda: self.modify("NotificationClearHistory"))
        else:
            self.modify("NotificationClearHistory")

    def modify(self, method, parameters=None, *, then=None):
        def finished(proxy, result):
            if self.cancel.is_cancelled():
                return
            try:
                proxy.call_finish(result)
            except GLib.Error:
                self.message.set_text("Could not update Dunst.")
                self.message.show()
                return
            if then:
                then()
            else:
                self.refresh()

        self.proxy.call(method, parameters, Gio.DBusCallFlags.NONE, 4000, self.cancel, finished)


def watch_status():
    loop = GLib.MainLoop()
    last_payload = None
    configured_owner = None

    def publish(proxy=None, *_):
        nonlocal last_payload, configured_owner
        owner = proxy.get_name_owner() if proxy else None
        count = read_property(proxy, "historyLength") if owner else None
        paused = read_property(proxy, "paused") if owner else None
        bell = "󰂛" if count is not None and paused else "󰂚"
        icon = f'<span font_desc="Symbols Nerd Font 12px" weight="normal">{bell}</span>'
        if count is None:
            payload = {"text": icon, "tooltip": "Dunst is unavailable", "class": "offline"}
        else:
            pending = pending_count(proxy)
            payload = {
                "text": f"{icon} {count + pending}",
                "tooltip": f"{count} saved notification{'s' if count != 1 else ''}"
                           + (f" · {pending} active or queued" if pending else "")
                           + (" · Do Not Disturb on" if paused else ""),
                "class": "dnd" if paused else "active",
            }
        if payload != last_payload:
            print(json.dumps(payload), flush=True)
            last_payload = payload
        if count is not None and paused is False and owner != configured_owner:
            configured_owner = owner
            config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
            base = config_home / "dunst" / "dunstrc"
            overlay = Path(__file__).resolve().parents[1] / "dunst-waybar.conf"
            if base.is_file() and overlay.is_file():
                proxy.call("ConfigReload", GLib.Variant("(as)", ([str(base), str(overlay)],)),
                           Gio.DBusCallFlags.NONE, 5000, None, reloaded)

    def reloaded(proxy, result):
        try:
            proxy.call_finish(result)
        except GLib.Error as error:
            print(f"Could not apply Waybar's Dunst settings: {error.message}", file=sys.stderr)

    def connected(_source, result):
        try:
            proxy = Gio.DBusProxy.new_for_bus_finish(result)
        except GLib.Error:
            publish()
            loop.quit()
            return
        proxy.connect("notify::g-name-owner", publish)
        proxy.connect("g-properties-changed", publish)
        proxies.append(proxy)
        publish(proxy)

    proxies = []
    connect_dunst(connected)
    loop.run()


if __name__ == "__main__":
    watch_status()
