#!/usr/bin/env python3
"""Switch to a Bluetooth audio output when a device connects."""

import json
import os
import re
import subprocess


NEW_SINK = re.compile(r"Event 'new' on sink #([0-9]+)")
CARD_EVENT = re.compile(r"Event '(change|remove)' on card #([0-9]+)")
BLUETOOTH_SINK_PREFIX = "bluez_output."


def pactl_json(*arguments):
    result = subprocess.run(
        ["pactl", "-f", "json", "list", *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=2,
    )
    return json.loads(result.stdout)


def card_identity(sink, cards):
    properties = sink.get("properties", {})
    device_id = str(properties.get("device.id", ""))
    address = properties.get("api.bluez5.address")
    for card in cards:
        card_properties = card.get("properties", {})
        object_id = str(card_properties.get("object.id", ""))
        if device_id and object_id == device_id:
            return str(card.get("index"))
        if address and card_properties.get("api.bluez5.address") == address:
            return str(card.get("index"))
    return None


def main():
    print("<span font_desc=\"Symbols Nerd Font 13px\" weight=\"normal\">󰂯</span>", flush=True)
    try:
        events = subprocess.Popen(
            ["pactl", "subscribe"],
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "LC_ALL": "C"},
        )
    except OSError:
        return

    handled_cards = set()
    try:
        sinks = pactl_json("sinks")
        cards = pactl_json("cards")
        for sink in sinks:
            if sink["name"].startswith(BLUETOOTH_SINK_PREFIX):
                identity = card_identity(sink, cards)
                if identity is not None:
                    handled_cards.add(identity)
        for event in events.stdout:
            sink_match = NEW_SINK.search(event)
            card_match = CARD_EVENT.search(event)
            if card_match:
                action, index = card_match.groups()
                if action == "remove":
                    handled_cards.discard(index)
                elif action == "change" and index in handled_cards:
                    cards = pactl_json("cards")
                    card = next((item for item in cards if str(item.get("index")) == index), None)
                    if card and card.get("properties", {}).get("api.bluez5.connection") == "disconnected":
                        handled_cards.discard(index)
                continue
            if not sink_match:
                continue

            sinks = pactl_json("sinks")
            sink = next(
                (item for item in sinks if str(item.get("index")) == sink_match.group(1)),
                None,
            )
            if not sink or not sink["name"].startswith(BLUETOOTH_SINK_PREFIX):
                continue
            cards = pactl_json("cards")
            identity = card_identity(sink, cards)
            if identity and identity in handled_cards:
                continue
            result = subprocess.run(
                ["pactl", "set-default-sink", sink["name"]],
                check=False,
                timeout=2,
            )
            if result.returncode == 0 and identity:
                handled_cards.add(identity)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    finally:
        events.stdout.close()
        if events.poll() is None:
            events.terminate()
        events.wait()


if __name__ == "__main__":
    main()
