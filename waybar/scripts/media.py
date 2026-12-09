"""MPRIS controls for the Waybar media popup."""

import json
import re
import subprocess
import threading
import urllib.parse
import urllib.request

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib, Gtk, Pango
from media_status import playerctl


ART_LIMIT = 8 * 1024 * 1024
ART_SIZE = 104


def display_time(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def mpris_property(bus, name, interface, prop):
    reply = bus.call_sync(
        name, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties", "Get",
        GLib.Variant("(ss)", (interface, prop)),
        GLib.VariantType.new("(v)"), Gio.DBusCallFlags.NO_AUTO_START, 250, None,
    )
    return reply.unpack()[0]


def player_can_seek():
    def can_seek(bus, instance):
        return mpris_property(bus, f"org.mpris.MediaPlayer2.{instance}",
                              "org.mpris.MediaPlayer2.Player", "CanSeek")

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        try:
            return can_seek(bus, "playerctld")
        except GLib.Error:
            players = playerctl("--list-all").stdout.splitlines()
            player = next((name for name in players if name != "playerctld"), None)
            return bool(player and can_seek(bus, player))
    except (GLib.Error, OSError, subprocess.TimeoutExpired):
        return False


class MediaControls(Gtk.Box):
    def __init__(self, set_status):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.set_status = set_status
        self.duration = 0
        self.position = 0
        self.dragging = False
        self.updating_seek = False
        self.seek_source = 0
        self.art_url = None
        self.art_generation = 0
        self._media_buttons = []
        self.focus_in_flight = False
        self.media_available = False

        info = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.pack_start(info, False, False, 0)
        self.art = Gtk.Image()
        self.art.set_size_request(ART_SIZE, ART_SIZE)
        self.art.set_from_icon_name("audio-x-generic", Gtk.IconSize.DIALOG)
        info.pack_start(self.art, False, False, 0)

        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        details.set_valign(Gtk.Align.CENTER)
        info.pack_start(details, True, True, 0)
        self.title_button = Gtk.Button()
        self.title_button.set_relief(Gtk.ReliefStyle.NONE)
        self.title_button.get_style_context().add_class("media-title")
        self.title_button.set_halign(Gtk.Align.START)
        self.title_button.set_tooltip_text("Focus the media player window")
        self.title_button.connect("clicked", self.focus_player)
        self.title = Gtk.Label(label="No media playing", xalign=0)
        self.title.set_ellipsize(Pango.EllipsizeMode.END)
        self.title.set_max_width_chars(28)
        self.title_button.add(self.title)
        details.pack_start(self.title_button, False, False, 0)
        self.artist = Gtk.Label(label="", xalign=0)
        self.artist.set_ellipsize(Pango.EllipsizeMode.END)
        self.artist.set_max_width_chars(28)
        details.pack_start(self.artist, False, False, 0)
        self.state = Gtk.Label(label="", xalign=0)
        details.pack_start(self.state, False, False, 0)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        controls.set_halign(Gtk.Align.CENTER)
        self.pack_start(controls, False, False, 0)
        self.add_button(controls, "⏮", "Previous track", "previous")
        self.add_button(controls, "−10", "Seek backward 10 seconds", "position", "10-")
        self.play_button = Gtk.Button(label="▶")
        self.play_button.set_tooltip_text("Play or pause")
        self.play_button.connect("clicked", self.command, "play-pause")
        controls.pack_start(self.play_button, False, False, 0)
        self._media_buttons.append(self.play_button)
        self.add_button(controls, "+10", "Seek forward 10 seconds", "position", "10+")
        self.add_button(controls, "⏭", "Next track", "next")

        self.timeline = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.pack_start(self.timeline, False, False, 0)
        time_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.timeline.pack_start(time_row, False, False, 0)
        self.elapsed = Gtk.Label(label="0:00", xalign=0)
        self.remaining = Gtk.Label(label="0:00", xalign=1)
        time_row.pack_start(self.elapsed, True, True, 0)
        time_row.pack_end(self.remaining, True, True, 0)
        self.seek = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.seek.get_style_context().add_class("applet-scale")
        self.seek.set_draw_value(False)
        self.seek.set_hexpand(True)
        self.seek.get_accessible().set_name("Track position")
        self.seek.connect("button-press-event", self.seek_started)
        self.seek.connect("button-release-event", self.seek_finished)
        self.seek.connect("value-changed", self.seek_changed)
        self.timeline.pack_start(self.seek, False, False, 0)

        self.refresh()
        self.refresh_source = GLib.timeout_add_seconds(1, self.refresh)
        self.connect("destroy", self.stop_refresh)

    def stop_refresh(self, _widget):
        GLib.source_remove(self.refresh_source)
        if self.seek_source:
            GLib.source_remove(self.seek_source)
            self.seek_source = 0
        self.art_generation += 1

    def add_button(self, parent, label, tooltip, *command):
        button = Gtk.Button(label=label)
        button.set_tooltip_text(tooltip)
        button.connect("clicked", self.command, *command)
        parent.pack_start(button, False, False, 0)
        self._media_buttons.append(button)

    def command(self, _button, *args):
        try:
            result = playerctl(*args)
            if result.returncode:
                self.set_status(result.stderr.strip() or "Media command failed.")
            else:
                self.set_status("")
                self.refresh()
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
            self.set_status(str(error))

    def focus_player(self, button):
        if self.focus_in_flight or not self.media_available:
            return
        self.focus_in_flight = True
        button.set_sensitive(False)
        applet = self.get_toplevel()
        applet.dialog_open = True
        self.set_status("Finding the media player window…")

        def find_window():
            try:
                player = playerctl("metadata", "--format", "{{playerInstance}}\t{{title}}")
                if player.returncode:
                    raise ValueError("Could not identify the active media player.")
                instance, _, title = player.stdout.rstrip("\n").partition("\t")
                if not instance:
                    raise ValueError("The active media player has no instance name.")

                bus = Gio.bus_get_sync(Gio.BusType.SESSION)
                if instance == "playerctld":
                    names = mpris_property(bus, "org.mpris.MediaPlayer2.playerctld",
                                           "com.github.altdesktop.playerctld", "PlayerNames")
                    if not names:
                        raise ValueError("Could not resolve the active media player window.")
                    bus_name = names[0]
                else:
                    bus_name = f"org.mpris.MediaPlayer2.{instance}"
                owner = bus.call_sync(
                    "org.freedesktop.DBus", "/org/freedesktop/DBus",
                    "org.freedesktop.DBus", "GetConnectionUnixProcessID",
                    GLib.Variant("(s)", (bus_name,)), GLib.VariantType.new("(u)"),
                    Gio.DBusCallFlags.NONE, 500, None,
                ).unpack()[0]

                result = subprocess.run(["hyprctl", "-j", "clients"], capture_output=True,
                                        text=True, timeout=2, check=True)
                clients = json.loads(result.stdout)
                matches = [client for client in clients if client.get("pid") == owner]
                if not matches:
                    entry = bus_name.removeprefix("org.mpris.MediaPlayer2.").split(".", 1)[0]
                    classes = {entry.casefold()}
                    try:
                        desktop_entry = mpris_property(bus, bus_name, "org.mpris.MediaPlayer2", "DesktopEntry")
                        if desktop_entry:
                            classes.add(desktop_entry.removesuffix(".desktop").casefold())
                    except GLib.Error:
                        pass
                    matches = [
                        client for client in clients
                        if any(client.get(key, "").casefold() in classes for key in ("class", "initialClass"))
                    ]
                if len(matches) > 1 and title:
                    matches = [client for client in matches if title.casefold() in
                               client.get("title", "").casefold()]
                if len(matches) != 1:
                    raise ValueError("Could not identify one matching media window.")
                address = matches[0].get("address", "")
                if not re.fullmatch(r"0x[0-9a-fA-F]+", address):
                    raise ValueError("The media window has no valid address.")
                subprocess.run(
                    ["hyprctl", "dispatch", f"hl.dsp.focus({{ window = 'address:{address}' }})"],
                    capture_output=True, text=True, timeout=2, check=True,
                )
                active_result = subprocess.run(
                    ["hyprctl", "-j", "activewindow"], capture_output=True,
                    text=True, timeout=2, check=True,
                )
                active = json.loads(active_result.stdout)
                if active.get("address", "").lower() != address.lower():
                    raise ValueError("The media window did not receive focus.")
                GLib.idle_add(self.finish_focus, button, "")
            except (GLib.Error, OSError, subprocess.SubprocessError, ValueError) as error:
                GLib.idle_add(self.finish_focus, button, str(error))

        threading.Thread(target=find_window, daemon=True).start()

    def finish_focus(self, button, error):
        self.focus_in_flight = False
        applet = self.get_toplevel()
        if not applet.get_visible():
            return GLib.SOURCE_REMOVE
        button.set_sensitive(self.media_available)
        if error:
            applet.dialog_open = False
            self.set_status(error)
            return GLib.SOURCE_REMOVE
        self.set_status("")
        applet.destroy()
        return GLib.SOURCE_REMOVE

    def seek_started(self, *_args):
        self.dragging = True
        return False

    def seek_finished(self, *_args):
        self.dragging = False
        if self.seek_source:
            GLib.source_remove(self.seek_source)
            self.seek_source = 0
        self.apply_seek()
        return False

    def seek_changed(self, scale):
        if self.updating_seek or not self.seek.get_sensitive():
            return False
        if self.dragging:
            self.elapsed.set_text(display_time(scale.get_value()))
        else:
            if self.seek_source:
                GLib.source_remove(self.seek_source)
            self.seek_source = GLib.timeout_add(150, self.apply_seek)
        return False

    def apply_seek(self):
        self.seek_source = 0
        if self.seek.get_sensitive():
            try:
                result = playerctl("position", str(round(self.seek.get_value())))
                if result.returncode:
                    self.set_status(result.stderr.strip() or "Could not seek in this track.")
            except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
                self.set_status(str(error))
        return GLib.SOURCE_REMOVE

    def refresh(self):
        try:
            metadata = playerctl("metadata", "--format",
                                 "{{title}}\t{{artist}}\t{{mpris:length}}\t{{mpris:artUrl}}")
            if metadata.returncode:
                self.title.set_text("No media playing")
                self.media_available = False
                self.title_button.set_sensitive(False)
                self.artist.set_text("")
                self.state.set_text("")
                self.duration = 0
                self.position = 0
                self.elapsed.set_text("0:00")
                self.remaining.set_text("0:00")
                self.seek.set_range(0, 1)
                self.updating_seek = True
                self.seek.set_value(0)
                self.updating_seek = False
                self.set_controls_sensitive(False)
                self.update_art("")
                return GLib.SOURCE_CONTINUE
            fields = metadata.stdout.rstrip("\n").split("\t", 3)
            fields += [""] * (4 - len(fields))
            title, artist, duration, art_url = fields
            self.title.set_text(title or "Unknown title")
            self.artist.set_text(artist)
            self.artist.set_visible(bool(artist))
            status = playerctl("status")
            playback_state = status.stdout.strip()
            playing = playback_state == "Playing"
            available = playback_state in ("Playing", "Paused")
            self.media_available = available
            self.title_button.set_sensitive(available and not self.focus_in_flight)
            self.state.set_text(playback_state if available else "Stopped")
            self.play_button.set_label("⏸" if playing else "▶")
            self.duration = int(duration) / 1_000_000 if duration.isdigit() else 0
            if not available:
                self.position = 0
                self.duration = 0
                self.elapsed.set_text("0:00")
                self.remaining.set_text("0:00")
                self.seek.set_range(0, 1)
                self.updating_seek = True
                self.seek.set_value(0)
                self.updating_seek = False
                self.update_art(art_url)
                self.set_controls_sensitive(False)
                return GLib.SOURCE_CONTINUE
            position = playerctl("position")
            if position.returncode == 0:
                self.position = float(position.stdout.strip())
            else:
                self.position = 0
            seekable = self.duration > 0 and position.returncode == 0 and player_can_seek()
            self.set_controls_sensitive(True, seekable=seekable)
            self.elapsed.set_text(display_time(self.position))
            self.remaining.set_text(display_time(self.duration))
            self.updating_seek = True
            self.seek.set_range(0, max(self.duration, 1))
            if not self.dragging and not self.seek_source:
                self.seek.set_value(min(self.position, self.duration))
            self.updating_seek = False
            self.update_art(art_url)
        except (OSError, ValueError, subprocess.TimeoutExpired, RuntimeError) as error:
            self.seek.set_sensitive(False)
            self.set_status(str(error))
        return GLib.SOURCE_CONTINUE

    def set_controls_sensitive(self, enabled, *, seekable=False):
        for button in self._media_buttons:
            button.set_sensitive(enabled)
        self.seek.set_sensitive(seekable)

    def update_art(self, url):
        if url == self.art_url:
            return
        self.art_url = url
        self.art_generation += 1
        generation = self.art_generation
        self.art.set_from_icon_name("audio-x-generic", Gtk.IconSize.DIALOG)
        if not url:
            return

        def size_art(loader, width, height):
            factor = ART_SIZE / max(width, height)
            loader.set_size(max(1, round(width * factor)), max(1, round(height * factor)))

        def load_art():
            try:
                parsed = urllib.parse.urlparse(url)
                if parsed.scheme == "file":
                    with open(urllib.request.url2pathname(parsed.path), "rb") as image:
                        data = image.read(ART_LIMIT + 1)
                elif parsed.scheme in ("http", "https"):
                    request = urllib.request.Request(url, headers={"User-Agent": "Waybar media applet"})
                    with urllib.request.urlopen(request, timeout=3) as response:
                        data = response.read(ART_LIMIT + 1)
                else:
                    data = b""
                if not data or len(data) > ART_LIMIT:
                    raise ValueError("Album art is unavailable")
                loader = GdkPixbuf.PixbufLoader.new()
                loader.connect("size-prepared", size_art)
                loader.write(data)
                loader.close()
                pixbuf = loader.get_pixbuf()
                GLib.idle_add(self.set_art, generation, pixbuf)
            except (OSError, ValueError, GLib.Error):
                GLib.idle_add(self.set_art, generation, None)

        threading.Thread(target=load_art, daemon=True).start()

    def set_art(self, generation, pixbuf):
        if generation == self.art_generation:
            if pixbuf:
                self.art.set_from_pixbuf(pixbuf)
            else:
                self.art.set_from_icon_name("audio-x-generic", Gtk.IconSize.DIALOG)
        return GLib.SOURCE_REMOVE
