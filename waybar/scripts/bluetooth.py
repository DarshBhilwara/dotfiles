"""Bluetooth controls backed by BlueZ's ObjectManager and Agent1 APIs."""

import re

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk


BLUEZ = "org.bluez"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
PROPERTIES = "org.freedesktop.DBus.Properties"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
BATTERY = "org.bluez.Battery1"
AGENT = "org.bluez.Agent1"
AGENT_PATH = "/org/example/waybar/agent"
ADDRESS_NAME = re.compile(r"(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}", re.IGNORECASE)
DEVICE_ICONS = {
    "audio-card": "audio-speakers-symbolic",
    "audio-headset": "audio-headset-symbolic",
    "audio-headphones": "audio-headphones-symbolic",
    "input-keyboard": "input-keyboard-symbolic",
    "input-mouse": "input-mouse-symbolic",
    "input-gaming": "input-gaming-symbolic",
    "computer": "computer-symbolic",
    "phone": "phone-symbolic",
    "camera-video": "camera-video-symbolic",
}
DIVIDER_STYLE = Gtk.CssProvider()
DIVIDER_STYLE.load_from_data(
    b"separator.bluetooth-divider { background-color: #756f83; min-height: 1px; }"
)
AGENT_XML = """<node><interface name="org.bluez.Agent1">
<method name="Release"/>
<method name="RequestPinCode"><arg name="device" type="o" direction="in"/><arg name="pincode" type="s" direction="out"/></method>
<method name="DisplayPinCode"><arg name="device" type="o" direction="in"/><arg name="pincode" type="s" direction="in"/></method>
<method name="RequestPasskey"><arg name="device" type="o" direction="in"/><arg name="passkey" type="u" direction="out"/></method>
<method name="DisplayPasskey"><arg name="device" type="o" direction="in"/><arg name="passkey" type="u" direction="in"/><arg name="entered" type="q" direction="in"/></method>
<method name="RequestConfirmation"><arg name="device" type="o" direction="in"/><arg name="passkey" type="u" direction="in"/></method>
<method name="RequestAuthorization"><arg name="device" type="o" direction="in"/></method>
<method name="AuthorizeService"><arg name="device" type="o" direction="in"/><arg name="uuid" type="s" direction="in"/></method>
<method name="Cancel"/>
</interface></node>"""


def unpack(value):
    if isinstance(value, GLib.Variant):
        return unpack(value.unpack())
    if isinstance(value, dict):
        return {key: unpack(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [unpack(item) for item in value]
    return value


def device_presentation(device):
    address = device.get("Address", "")
    alias = device.get("Alias", "").strip()
    name = device.get("Name", "").strip()
    label = next((candidate for candidate in (alias, name)
                  if candidate and not ADDRESS_NAME.fullmatch(candidate)), None)
    named = label is not None
    if not label:
        icon = device.get("Icon", "")
        label = {
            "audio-card": "Audio device",
            "audio-headset": "Headset",
            "audio-headphones": "Headphones",
            "input-keyboard": "Keyboard",
            "input-mouse": "Mouse",
            "input-gaming": "Game controller",
            "computer": "Computer",
            "phone": "Phone",
            "camera-video": "Camera",
        }.get(icon, "Unnamed device")
    suffix = f"…{address[-5:]}" if address else ""
    return label, DEVICE_ICONS.get(device.get("Icon"), "bluetooth-symbolic"), named, suffix


class BluetoothControls(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        self.bus = None
        self.agent_registration = 0
        self.bluez_owner = None
        self.alive = True
        self.subscriptions = []
        self.adapters = {}
        self.devices = {}
        self.batteries = {}
        self.discovery_owned = set()
        self.status = Gtk.Label(label="", xalign=0, wrap=True, no_show_all=True)

        self.power = Gtk.Button(label="Turn Bluetooth off")
        self.power.connect("clicked", self.toggle_power)
        self.pack_start(self.power, False, False, 0)
        self.scan = Gtk.Button(label="Scan for devices")
        self.scan.connect("clicked", self.toggle_scan)
        self.pack_start(self.scan, False, False, 0)
        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.device_row_heights = Gtk.SizeGroup.new(Gtk.SizeGroupMode.VERTICAL)
        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_overlay_scrolling(False)
        self.scroll.set_max_content_height(320)
        self.scroll.set_propagate_natural_height(True)
        self.scroll.add(self.rows)
        self.pack_start(self.scroll, True, True, 0)
        self.power.set_sensitive(False)
        self.scan.set_sensitive(False)
        self.pack_start(self.status, False, False, 0)
        self.connect("destroy", self.cleanup)

        Gio.bus_get(Gio.BusType.SYSTEM, None, self.bus_ready, None)

    def bus_ready(self, _source, result, _data=None):
        try:
            self.bus = Gio.bus_get_finish(result)
        except GLib.Error as error:
            self.set_status(f"Bluetooth is unavailable: {error.message}")
            return
        if not self.alive:
            return
        self.agent_info = Gio.DBusNodeInfo.new_for_xml(AGENT_XML).interfaces[0]
        try:
            self.agent_registration = self.bus.register_object(
                AGENT_PATH, self.agent_info, self.agent_method, None, None)
        except GLib.Error as error:
            self.set_status(f"Could not register the Bluetooth pairing agent: {error.message}")
        self.bus.call(
            BLUEZ, "/org/bluez", "org.bluez.AgentManager1", "RegisterAgent",
            GLib.Variant("(os)", (AGENT_PATH, "KeyboardDisplay")), None,
            Gio.DBusCallFlags.NONE, 5000, None, self.register_agent_done, None)
        self.subscriptions.append(self.bus.signal_subscribe(
            BLUEZ, OBJECT_MANAGER, "InterfacesAdded", "/", None,
            Gio.DBusSignalFlags.NONE, self.interfaces_added))
        self.subscriptions.append(self.bus.signal_subscribe(
            BLUEZ, OBJECT_MANAGER, "InterfacesRemoved", "/", None,
            Gio.DBusSignalFlags.NONE, self.interfaces_removed))
        self.subscriptions.append(self.bus.signal_subscribe(
            BLUEZ, PROPERTIES, "PropertiesChanged", None, None,
            Gio.DBusSignalFlags.NONE, self.properties_changed))
        self.bus.call(
            BLUEZ, "/", OBJECT_MANAGER, "GetManagedObjects", None, None,
            Gio.DBusCallFlags.NONE, 5000, None, self.managed_objects_done, None)
        self.bus.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            "GetNameOwner", GLib.Variant("(s)", (BLUEZ,)), GLib.VariantType.new("(s)"),
            Gio.DBusCallFlags.NONE, 5000, None, self.owner_done, None)

    def register_agent_done(self, connection, result, _data):
        try:
            connection.call_finish(result)
            if not self.alive:
                return
            if not self.devices:
                self.set_status("")
        except GLib.Error as error:
            self.set_status(f"Bluetooth pairing prompts are unavailable: {error.message}")

    def managed_objects_done(self, connection, result, _data):
        try:
            managed = unpack(connection.call_finish(result))[0]
            if not self.alive:
                return
            for path, interfaces in managed.items():
                self.update_object(path, interfaces)
            self.render()
        except GLib.Error as error:
            self.set_status(f"Could not read Bluetooth devices: {error.message}")

    def owner_done(self, connection, result, _data):
        try:
            owner = connection.call_finish(result).unpack()[0]
            if self.alive:
                self.bluez_owner = owner
        except GLib.Error:
            self.bluez_owner = None

    def interfaces_added(self, _connection, _sender, _path, _interface, _signal, params):
        if not self.alive:
            return
        path, interfaces = unpack(params)
        self.update_object(path, interfaces)
        self.render()

    def interfaces_removed(self, _connection, _sender, _path, _interface, _signal, params):
        if not self.alive:
            return
        path, interfaces = unpack(params)
        if DEVICE in interfaces:
            self.devices.pop(path, None)
            self.batteries.pop(path, None)
        if ADAPTER in interfaces:
            self.adapters.pop(path, None)
            self.discovery_owned.discard(path)
        if BATTERY in interfaces:
            self.batteries.pop(path, None)
        self.render()

    def properties_changed(self, _connection, _sender, path, _interface, _signal, params):
        if not self.alive:
            return
        interface, changed, invalidated = unpack(params)
        values = (self.adapters if interface == ADAPTER else
                  self.devices if interface == DEVICE else
                  self.batteries if interface == BATTERY else None)
        if values is None or path not in values:
            return
        values[path].update(changed)
        for key in invalidated:
            values[path].pop(key, None)
        if interface == ADAPTER and not values[path].get("Powered"):
            self.discovery_owned.discard(path)
        if interface in (ADAPTER, BATTERY) or {
            "Alias", "Name", "Icon", "Address", "Connected", "Paired",
        }.intersection(
            (*changed, *invalidated)
        ):
            self.render()

    def update_object(self, path, interfaces):
        if ADAPTER in interfaces:
            self.adapters[path] = interfaces[ADAPTER]
        if DEVICE in interfaces:
            device = interfaces[DEVICE]
            self.devices[path] = device
        if BATTERY in interfaces:
            self.batteries[path] = interfaces[BATTERY]

    def toggle_power(self, *_args):
        enabled = not any(adapter.get("Powered") for adapter in self.adapters.values())
        for path, adapter in self.adapters.items():
            if bool(adapter.get("Powered")) != enabled:
                self.set_property(path, ADAPTER, "Powered", enabled)

    def toggle_scan(self, *_args):
        if self.discovery_owned:
            for path in list(self.discovery_owned):
                self.call_async(path, ADAPTER, "StopDiscovery", ("scan-stop", path))
            self.set_status("Stopping scan…")
            return
        for path, adapter in self.adapters.items():
            if adapter.get("Powered"):
                self.call_async(path, ADAPTER, "StartDiscovery", ("scan-start", path))
        self.set_status("Scanning for Bluetooth devices…")

    def set_property(self, path, interface, name, value):
        variant = GLib.Variant("b", value)
        parameters = GLib.Variant("(ssv)", (interface, name, variant))
        self.bus.call(BLUEZ, path, PROPERTIES, "Set", parameters, None,
                      Gio.DBusCallFlags.NONE, 5000, None, self.operation_done,
                      ("action", name))

    def call_async(self, path, interface, method, context=None, parameters=None):
        if interface == ADAPTER and method == "StartDiscovery" and not self.adapters.get(path, {}).get("Powered", False):
            self.set_status("Turn Bluetooth on before scanning.")
            return
        timeout = 75000 if method == "Pair" else 20000
        self.bus.call(BLUEZ, path, interface, method, parameters, None,
                      Gio.DBusCallFlags.NONE, timeout, None, self.operation_done,
                      context or ("action", method))

    def operation_done(self, connection, result, context):
        if not self.alive:
            return
        try:
            connection.call_finish(result)
            kind, value = context
            if kind == "scan-start":
                self.discovery_owned.add(value)
            elif kind == "scan-stop":
                self.discovery_owned.discard(value)
            elif kind == "forget":
                self.devices.pop(value, None)
                self.batteries.pop(value, None)
            elif kind == "pair" and not self.devices.get(value, {}).get("Connected"):
                self.set_status("Paired. Connecting…")
                self.call_async(value, DEVICE, "Connect")
                self.render()
                return
            self.set_status("Device forgotten." if kind == "forget" else "")
        except GLib.Error as error:
            self.set_status(error.message)
        self.render()

    def device_action(self, _button, path, connected, paired):
        method = "Disconnect" if connected else "Connect" if paired else "Pair"
        self.set_status(f"{method}ing device…" if method != "Connect" else "Connecting…")
        context = ("pair", path) if method == "Pair" else ("action", method)
        self.call_async(path, DEVICE, method, context)

    def forget_device(self, _button, path):
        device = self.devices.get(path)
        if not device:
            return
        name = device.get("Alias") or device.get("Name") or device.get("Address") or "this device"
        if not self.ask_yes_no(f"Forget {name}? You’ll need to pair it again to reconnect."):
            return
        adapter = device.get("Adapter")
        if not adapter or adapter not in self.adapters:
            self.set_status("Bluetooth adapter is unavailable.")
            return
        self.set_status(f"Forgetting {name}…")
        self.call_async(
            adapter, ADAPTER, "RemoveDevice", ("forget", path),
            GLib.Variant("(o)", (path,)),
        )

    def agent_method(self, _connection, _sender, _path, _interface, method, parameters, invocation):
        if not self.alive or not self.bluez_owner or _sender != self.bluez_owner:
            invocation.return_dbus_error("org.bluez.Error.Rejected", "Only BlueZ may use this agent")
            return
        values = unpack(parameters)
        try:
            if method == "Release":
                invocation.return_value(None)
            elif method == "Cancel":
                self.set_status("Bluetooth pairing cancelled.")
                invocation.return_value(None)
            elif method == "DisplayPinCode":
                self.set_status(f"Enter this Bluetooth PIN on the other device: {values[1]}")
                invocation.return_value(None)
            elif method == "DisplayPasskey":
                self.set_status(f"Enter {values[1]:06d} on the other device")
                invocation.return_value(None)
            elif method == "RequestPinCode":
                pin = self.ask_text("Bluetooth PIN", "Enter the device PIN")
                self.return_prompt(invocation, "s", pin)
            elif method == "RequestPasskey":
                passkey = self.ask_text("Bluetooth passkey", "Enter the six digit passkey")
                if not re.fullmatch(r"\d{1,6}", passkey or ""):
                    raise ValueError("Enter a numeric passkey with up to six digits.")
                invocation.return_value(GLib.Variant("(u)", (int(passkey),)))
            elif method == "RequestConfirmation":
                if not self.ask_yes_no(f"Confirm Bluetooth passkey {values[1]:06d}"):
                    raise ValueError("Passkey was not confirmed.")
                invocation.return_value(None)
            elif method == "RequestAuthorization":
                if not self.ask_yes_no("Allow this Bluetooth device to connect?"):
                    raise ValueError("Device authorization was declined.")
                invocation.return_value(None)
            elif method == "AuthorizeService":
                if not self.ask_yes_no(f"Allow Bluetooth service {values[1]}?"):
                    raise ValueError("Bluetooth service authorization was declined.")
                invocation.return_value(None)
            else:
                invocation.return_dbus_error("org.bluez.Error.Rejected", "Unsupported agent request")
        except (ValueError, RuntimeError) as error:
            invocation.return_dbus_error("org.bluez.Error.Rejected", str(error))

    @staticmethod
    def return_prompt(invocation, signature, value):
        if value is None:
            invocation.return_dbus_error("org.bluez.Error.Rejected", "Pairing was cancelled")
        else:
            invocation.return_value(GLib.Variant(f"({signature})", (value,)))

    def ask_yes_no(self, prompt):
        parent = self.get_toplevel()
        self._set_parent_dialog(True)
        dialog = Gtk.MessageDialog(transient_for=parent, modal=True,
                                   message_type=Gtk.MessageType.QUESTION,
                                   buttons=Gtk.ButtonsType.YES_NO, text=prompt)
        response = dialog.run()
        dialog.destroy()
        self._set_parent_dialog(False)
        return response == Gtk.ResponseType.YES

    def ask_text(self, title, prompt):
        parent = self.get_toplevel()
        self._set_parent_dialog(True)
        dialog = Gtk.Dialog(title=title, transient_for=parent, modal=True)
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Continue", Gtk.ResponseType.OK)
        entry = Gtk.Entry()
        entry.set_visibility(False)
        dialog.get_content_area().pack_start(Gtk.Label(label=prompt, xalign=0), False, False, 8)
        dialog.get_content_area().pack_start(entry, False, False, 8)
        dialog.show_all()
        response = dialog.run()
        value = entry.get_text()
        dialog.destroy()
        self._set_parent_dialog(False)
        return value if response == Gtk.ResponseType.OK else None

    def _set_parent_dialog(self, active):
        parent = self.get_toplevel()
        if hasattr(parent, "dialog_open"):
            parent.dialog_open = active

    def render(self):
        ready = bool(self.adapters)
        self.power.set_sensitive(ready)
        powered = any(adapter.get("Powered", False) for adapter in self.adapters.values())
        self.scan.set_sensitive(powered)
        self.power.set_label("Turn Bluetooth off" if powered else "Turn Bluetooth on")
        self.scan.set_label("Stop scanning" if self.discovery_owned else "Scan for devices")
        for child in self.rows.get_children():
            child.destroy()
        devices = sorted(self.devices.items(), key=self.device_sort_key)
        groups = (
            ("Connected", lambda device: bool(device.get("Connected"))),
            ("Paired", lambda device: bool(device.get("Paired") and not device.get("Connected"))),
            ("Nearby devices", lambda device: not device.get("Paired") and not device.get("Connected")),
        )
        has_group = False
        for heading, matches in groups:
            members = [(path, device) for path, device in devices if matches(device)]
            if not members:
                continue
            if has_group:
                self.add_device_divider()
            title = Gtk.Label(label=heading, xalign=0)
            title.get_style_context().add_class("heading")
            self.rows.pack_start(title, False, False, 2)
            for index, (path, device) in enumerate(members):
                if index:
                    self.add_device_divider()
                self.device_row(path, device)
            has_group = True
        self.rows.show_all()
        if not self.adapters:
            self.set_status("No Bluetooth adapter is available.")
        elif not self.devices and not self.status.get_text():
            self.set_status("Scan for nearby devices.")

    def device_row(self, path, device):
        name, icon_name, named, suffix = device_presentation(device)
        connected = bool(device.get("Connected"))
        paired = bool(device.get("Paired"))
        primary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.device_row_heights.add_widget(primary)
        primary.set_tooltip_text(device.get("Address", "") or name)
        icon = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.BUTTON)
        icon.set_valign(Gtk.Align.CENTER)
        primary.pack_start(icon, False, False, 2)
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        details.set_hexpand(True)
        details.set_valign(Gtk.Align.CENTER)
        title_text = name if named or not suffix else f"{name} {suffix}"
        title = Gtk.Label(label=title_text, xalign=0,
                          tooltip_text=device.get("Address", "") or name)
        title.set_ellipsize(3)
        title.set_hexpand(True)
        details.pack_start(title, False, False, 0)
        info = ""
        battery = self.batteries.get(path, {}).get("Percentage")
        if battery is not None:
            info = f"Battery · {battery}%"
        if info:
            address = Gtk.Label(label=info, xalign=0)
            address.get_style_context().add_class("status")
            details.pack_start(address, False, False, 0)
        primary.pack_start(details, True, True, 0)
        action_label = "Disconnect" if connected else "Connect" if paired else "Pair"
        action = Gtk.Button(label=action_label, valign=Gtk.Align.CENTER)
        action.connect("clicked", self.device_action, path, connected, paired)
        primary.pack_end(action, False, False, 0)
        if paired:
            secondary = Gtk.Button(label="Forget", valign=Gtk.Align.CENTER)
            secondary.set_relief(Gtk.ReliefStyle.NONE)
            secondary.set_tooltip_text(f"Remove {name} from paired devices")
            secondary.get_style_context().add_class("destructive-action")
            secondary.connect("clicked", self.forget_device, path)
            primary.pack_end(secondary, False, False, 0)
        self.rows.pack_start(primary, False, False, 1)

    @staticmethod
    def device_sort_key(item):
        _path, device = item
        name, _icon, named, _suffix = device_presentation(device)
        return (not device.get("Connected", False),
                not device.get("Paired", False), not named,
                name.casefold(), device.get("Address", "").casefold())

    def add_device_divider(self):
        divider = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        divider.get_style_context().add_class("bluetooth-divider")
        divider.get_style_context().add_provider(
            DIVIDER_STYLE, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.rows.pack_start(divider, False, False, 0)

    def set_status(self, message):
        self.status.set_text(message)
        self.status.set_visible(bool(message))

    def cleanup(self, *_args):
        self.alive = False
        if self.bus:
            for subscription in self.subscriptions:
                self.bus.signal_unsubscribe(subscription)
            self.subscriptions.clear()
        if self.bus and self.agent_registration:
            self.bus.call("org.bluez", "/org/bluez", "org.bluez.AgentManager1",
                          "UnregisterAgent", GLib.Variant("(o)", (AGENT_PATH,)), None,
                          Gio.DBusCallFlags.NONE, 1000, None, None, None)
        for path in list(self.discovery_owned):
            self.bus.call(BLUEZ, path, ADAPTER, "StopDiscovery", None, None,
                          Gio.DBusCallFlags.NONE, 1000, None, None, None)
        self.discovery_owned.clear()
        if self.bus and self.agent_registration:
            self.bus.unregister_object(self.agent_registration)
            self.agent_registration = 0
