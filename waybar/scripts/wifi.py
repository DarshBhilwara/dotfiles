"""Discover and join Wi-Fi networks through NetworkManager."""

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("NM", "1.0")
from gi.repository import Gio, GLib, Gtk, NM, Pango


Security = getattr(NM, "80211ApSecurityFlags")
AccessPointFlags = getattr(NM, "80211ApFlags")


def ssid(access_point):
    value = access_point.get_ssid()
    return value.get_data() if value else b""


def network_label(name):
    return NM.utils_ssid_to_utf8(list(name)) or name.decode("utf-8", "replace")


def security_type(access_point):
    rsn = access_point.get_rsn_flags()
    methods = access_point.get_wpa_flags() | rsn
    if methods & Security.KEY_MGMT_PSK:
        return "wpa-psk"
    if rsn & Security.KEY_MGMT_SAE:
        return "sae"
    if rsn & (Security.KEY_MGMT_OWE | Security.KEY_MGMT_OWE_TM):
        return "owe"
    if access_point.get_flags() & AccessPointFlags.PRIVACY:
        return "saved-only"
    return None


def wifi_connection(name, key_management, passphrase, *, hidden=False):
    connection = NM.SimpleConnection.new()
    wireless = NM.SettingWireless.new()
    wireless.set_property("ssid", GLib.Bytes.new(name))
    wireless.set_property("mode", "infrastructure")
    wireless.set_property("hidden", hidden)
    connection.add_setting(wireless)
    if key_management:
        security = NM.SettingWirelessSecurity.new()
        security.set_property("key-mgmt", key_management)
        if passphrase:
            security.set_property("psk", passphrase)
        connection.add_setting(security)
    return connection


class Wifi(Gtk.Box):
    def __init__(self, status):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.status = status
        self.cancel = Gio.Cancellable()
        self.client = None
        self.device = None
        self.pending = None
        self.scan_timeout = 0
        self.device_signals = []
        self.connect("destroy", self.destroyed)

        toolbar = Gtk.Box(spacing=8)
        self.toggle = Gtk.Button(label="Wi-Fi")
        self.toggle.set_sensitive(False)
        self.toggle.connect("clicked", self.toggle_radio)
        self.scan = Gtk.Button(label="Scan")
        self.scan.set_sensitive(False)
        self.scan.connect("clicked", self.scan_networks)
        self.hidden = Gtk.Button(label="Join hidden…")
        self.hidden.set_sensitive(False)
        self.hidden.connect("clicked", self.join_hidden)
        toolbar.pack_start(self.toggle, True, True, 0)
        toolbar.pack_end(self.scan, False, False, 0)
        toolbar.pack_end(self.hidden, False, False, 0)
        self.pack_start(toolbar, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_overlay_scrolling(False)
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(310)
        self.networks = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        scroll.add(self.networks)
        self.pack_start(scroll, True, True, 0)

        self.status("Loading Wi-Fi…")
        NM.Client.new_async(self.cancel, self.on_client)

    def destroyed(self, *_):
        self.cancel.cancel()
        self.stop_scan_timer()
        self.disconnect_device_signals()

    def on_client(self, _source, result):
        if self.cancel.is_cancelled():
            return
        try:
            self.client = NM.Client.new_finish(result)
        except GLib.Error:
            self.status("NetworkManager is unavailable.")
            return
        for signal in ("notify::nm-running", "notify::wireless-enabled", "device-added", "device-removed"):
            self.client.connect(signal, self.update_device)
        for signal in ("connection-added", "connection-removed"):
            self.client.connect(signal, self.render)
        self.update_device()

    def disconnect_device_signals(self):
        for handler in self.device_signals:
            self.device.disconnect(handler)
        self.device_signals.clear()

    def update_device(self, *_):
        if self.cancel.is_cancelled():
            return
        devices = [device for device in self.client.get_devices() if isinstance(device, NM.DeviceWifi)]
        device = next((device for device in devices if device.get_active_access_point()),
                      devices[0] if devices else None)
        if device != self.device:
            self.disconnect_device_signals()
            self.stop_scan_timer()
            self.device = device
            if device:
                self.device_signals = [
                    device.connect("notify::last-scan", self.scan_updated),
                    device.connect("notify::active-access-point", self.render),
                    device.connect("notify::active-connection", self.render),
                ]
        enabled = self.client.wireless_get_enabled()
        self.toggle.set_label("Turn Wi-Fi off" if enabled else "Turn Wi-Fi on")
        self.toggle.set_sensitive(self.client.get_nm_running() and self.device is not None)
        self.render()

    def render(self, *_):
        if self.cancel.is_cancelled():
            return
        enabled = self.client.wireless_get_enabled()
        ready = enabled and self.device is not None
        self.scan.set_sensitive(ready and not self.scan_timeout)
        self.hidden.set_sensitive(ready and self.pending is None)
        for row in self.networks.get_children():
            row.destroy()
        if not self.client.get_nm_running():
            self.status("NetworkManager is unavailable.")
            return
        active_ap = self.device.get_active_access_point() if ready else None
        active = self.device.get_active_connection() if ready else None
        access_points = sorted(self.device.get_access_points(),
                               key=lambda ap: (ap != active_ap, -ap.get_strength())) if ready else []
        saved = sorted(
            (profile for profile in self.client.get_connections()
             if profile.get_setting_wireless() and not profile.get_flags() & NM.SettingsConnectionFlags.VOLATILE),
            key=lambda profile: (not active or profile.get_uuid() != active.get_uuid(), profile.get_id().casefold()),
        )
        matched = set()
        if saved:
            self.section("Saved networks")
        for profile in saved:
            compatible = ready and self.device.connection_valid(profile)
            nearby = [ap for ap in access_points if compatible and ap.connection_valid(profile)]
            matched.update(ap.get_path() for ap in nearby)
            ap = nearby[0] if nearby else None
            connected = active is not None and profile.get_uuid() == active.get_uuid()
            hidden = profile.get_setting_wireless().get_hidden()
            name = profile.get_id()
            detail = "Connected" if connected else f"{ap.get_strength()}%" if ap else "Hidden" if hidden else "Out of range"
            self.network_row(name, detail, ap, connected, profile, bool(compatible and (ap or hidden)))

        nearby = {}
        for ap in access_points:
            name = ssid(ap)
            if name and ap.get_path() not in matched:
                nearby.setdefault((name, security_type(ap)), ap)
        if nearby:
            self.section("Nearby networks")
        for (name, security), ap in nearby.items():
            connected = ap == active_ap
            detail = "Connected" if connected else f"{'Secured' if security else 'Open'} · {ap.get_strength()}%"
            self.network_row(network_label(name), detail, ap, connected)
        self.networks.show_all()
        if self.pending is None:
            if not self.device:
                self.status("No Wi-Fi adapter found.")
            elif not enabled:
                self.status("Wi-Fi is off.")
            elif self.scan_timeout:
                self.status("Scanning…")
            else:
                self.status("" if access_points else "No nearby networks. Select Scan.")

    def section(self, text):
        label = Gtk.Label(xalign=0, margin_top=5)
        label.set_markup(f"<b>{GLib.markup_escape_text(text)}</b>")
        self.networks.pack_start(label, False, False, 0)

    def network_row(self, name, detail, access_point, connected, profile=None, can_connect=True):
        row = Gtk.Box(spacing=8)
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(label=name, xalign=0, ellipsize=Pango.EllipsizeMode.END, tooltip_text=name)
        labels.pack_start(title, False, False, 0)
        subtitle = Gtk.Label(xalign=0)
        subtitle.set_markup(f"<small>{GLib.markup_escape_text(detail)}</small>")
        labels.pack_start(subtitle, False, False, 0)
        row.pack_start(labels, True, True, 0)
        action = Gtk.Button(label="Disconnect" if connected else "Connect")
        action.set_sensitive(self.pending is None and (connected or can_connect))
        if connected:
            action.connect("clicked", self.disconnect_network)
        elif profile:
            action.connect("clicked", lambda *_: self.activate(access_point, name, profile, saved=True))
        else:
            action.connect("clicked", self.join, access_point, name)
        row.pack_start(action, False, False, 0)
        if profile:
            forget = Gtk.Button(label="Forget", tooltip_text=f"Remove saved profile for {name}")
            forget.set_sensitive(self.pending is None)
            forget.connect("clicked", self.forget, profile, name)
            row.pack_end(forget, False, False, 0)
        self.networks.pack_start(row, False, False, 0)

    def disconnect_network(self, *_):
        self.change_connection(self.device, self.device.disconnect_async, self.device.disconnect_finish,
                               "Disconnecting…", "Wi-Fi disconnected.")

    def forget(self, _button, profile, name):
        parent = self.get_toplevel()
        dialog = Gtk.MessageDialog(transient_for=parent, modal=True, destroy_with_parent=True,
                                   message_type=Gtk.MessageType.QUESTION, text=f"Forget {name}?")
        dialog.format_secondary_text("This removes the saved profile and its credentials.")
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Forget", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        parent.dialog_open = True
        try:
            confirmed = dialog.run() == Gtk.ResponseType.OK
        finally:
            dialog.destroy()
            parent.dialog_open = False
        if confirmed and not self.cancel.is_cancelled():
            self.change_connection(profile, profile.delete_async, profile.delete_finish,
                                   f"Forgetting {name}…", f"Forgot {name}.")

    def change_connection(self, target, start, finish, progress, message):
        self.pending = target
        self.render()
        self.status(progress)

        def finished(_source, result):
            if self.cancel.is_cancelled():
                return
            self.pending = None
            self.render()
            try:
                finish(result)
            except GLib.Error as error:
                self.status(error.message)
            else:
                self.status(message)

        start(self.cancel, finished)

    def toggle_radio(self, *_):
        enabled = not self.client.wireless_get_enabled()

        def finished(client, result):
            if not self.cancel.is_cancelled():
                try:
                    client.dbus_set_property_finish(result)
                except GLib.Error as error:
                    self.status(error.message)

        self.client.dbus_set_property(
            "/org/freedesktop/NetworkManager", "org.freedesktop.NetworkManager",
            "WirelessEnabled", GLib.Variant("b", enabled), 5000, self.cancel, finished,
        )

    def scan_networks(self, *_):
        def timed_out():
            self.scan_timeout = 0
            self.render()
            return GLib.SOURCE_REMOVE

        self.scan_timeout = GLib.timeout_add_seconds(12, timed_out)
        self.render()

        def finished(device, result):
            if self.cancel.is_cancelled() or device != self.device:
                return
            try:
                device.request_scan_finish(result)
            except GLib.Error as error:
                self.scan_updated()
                self.status(error.message)

        self.device.request_scan_async(self.cancel, finished)

    def stop_scan_timer(self):
        if self.scan_timeout:
            GLib.source_remove(self.scan_timeout)
            self.scan_timeout = 0

    def scan_updated(self, *_):
        self.stop_scan_timer()
        self.render()

    def join(self, _button, access_point, name):
        profile = next((profile for profile in self.client.get_connections()
                        if access_point.connection_valid(profile) and self.device.connection_valid(profile)), None)
        if profile:
            self.activate(access_point, name, profile, saved=True)
            return
        security = security_type(access_point)
        if security == "saved-only":
            self.status("This network needs an existing NetworkManager profile.")
        elif security in ("wpa-psk", "sae"):
            self.ask_password(access_point, name, security)
        else:
            self.activate(access_point, name, wifi_connection(ssid(access_point), security, ""))

    def join_hidden(self, *_):
        if self.pending is not None:
            return
        prompt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        name_entry = Gtk.Entry(placeholder_text="Network name (SSID)")
        security = Gtk.ComboBoxText()
        for key, label in (("wpa-psk", "WPA/WPA2 Personal"), ("sae", "WPA3 Personal"), ("open", "Open")):
            security.append(key, label)
        security.set_active(0)
        password = Gtk.Entry(placeholder_text="Password", visibility=False)
        actions = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        join = Gtk.Button(label="Join")
        cancel = Gtk.Button(label="Cancel")
        actions.pack_start(cancel, False, False, 0)
        actions.pack_start(join, False, False, 0)
        for widget in (name_entry, security, password, actions):
            prompt.pack_start(widget, False, False, 0)

        def validate(*_):
            secured = security.get_active_id() != "open"
            password.set_sensitive(secured)
            name_length = len(name_entry.get_text().encode("utf-8"))
            join.set_sensitive(0 < name_length <= 32 and (not secured or bool(password.get_text())))

        def close(*_):
            prompt.destroy()
            self.pending = None
            self.render()

        def submit(*_):
            if not join.get_sensitive():
                return
            name = name_entry.get_text()
            method = security.get_active_id()
            secret = password.get_text() if method != "open" else ""
            close()
            connection = wifi_connection(name.encode("utf-8"), method if secret else None, secret, hidden=True)
            self.activate(None, name, connection)

        name_entry.connect("changed", validate)
        name_entry.connect("activate", lambda *_: submit() if security.get_active_id() == "open" else password.grab_focus())
        security.connect("changed", validate)
        password.connect("changed", validate)
        password.connect("activate", submit)
        cancel.connect("clicked", close)
        join.connect("clicked", submit)
        self.pack_start(prompt, False, False, 0)
        self.pending = prompt
        self.render()
        validate()
        prompt.show_all()
        name_entry.grab_focus()

    def ask_password(self, access_point, name, security):
        if self.pending is not None:
            return
        prompt = Gtk.Box(spacing=6)
        entry = Gtk.Entry(visibility=False, placeholder_text=f"Password for {name}", hexpand=True)
        join = Gtk.Button(label="Join")
        join.set_sensitive(False)
        cancel = Gtk.Button(label="Cancel")

        def close(*_):
            prompt.destroy()
            self.pending = None
            self.render()

        def submit(*_):
            if secret := entry.get_text():
                close()
                self.activate(access_point, name, wifi_connection(ssid(access_point), security, secret))

        entry.connect("changed", lambda *_: join.set_sensitive(bool(entry.get_text())))
        entry.connect("activate", submit)
        join.connect("clicked", submit)
        cancel.connect("clicked", close)
        prompt.pack_start(entry, True, True, 0)
        prompt.pack_start(join, False, False, 0)
        prompt.pack_start(cancel, False, False, 0)
        self.pack_start(prompt, False, False, 0)
        self.pending = prompt
        self.render()
        prompt.show_all()
        entry.grab_focus()

    def activate(self, access_point, name, connection, *, saved=False):
        if self.device is None:
            self.status("No Wi-Fi adapter found.")
            return
        self.pending = name
        self.render()
        self.status(f"Connecting to {name}…")

        def save_finished(profile, result):
            if not self.cancel.is_cancelled():
                try:
                    profile.save_finish(result)
                except GLib.Error:
                    self.status("Connected, but NetworkManager could not save the profile.")
                else:
                    self.render()

        def changed(active, state, _reason=0):
            if self.cancel.is_cancelled():
                return
            if state in (NM.ActiveConnectionState.ACTIVATED, NM.ActiveConnectionState.DEACTIVATED):
                if handler := handlers.pop("state", None):
                    active.disconnect(handler)
                self.pending = None
                self.render()
                if state == NM.ActiveConnectionState.DEACTIVATED:
                    self.status(f"Could not connect to {name}. Check the network or password and retry.")
                elif not saved and (profile := active.get_connection()):
                    profile.save_async(self.cancel, save_finished)

        def started(client, result):
            if self.cancel.is_cancelled():
                return
            try:
                if saved:
                    active = client.activate_connection_finish(result)
                else:
                    active, _ = client.add_and_activate_connection2_finish(result)
            except GLib.Error as error:
                self.pending = None
                self.render()
                self.status(error.message)
                return
            handlers["state"] = active.connect("state-changed", changed)
            changed(active, active.get_state())

        handlers = {}
        path = access_point.get_path() if access_point else None
        if saved:
            self.client.activate_connection_async(
                connection, self.device, path, self.cancel, started,
            )
        else:
            # Only save newly entered credentials after NetworkManager connects.
            options = GLib.Variant("a{sv}", {"persist": GLib.Variant("s", "volatile")})
            self.client.add_and_activate_connection2(
                connection, self.device, path, options, self.cancel, started,
            )
