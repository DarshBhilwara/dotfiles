#!/usr/bin/python3
"""Render the current track for Waybar's custom media module."""

import json
import subprocess


def playerctl(*args, timeout=3):
    return subprocess.run(
        ["playerctl", "--player", "playerctld,%any", *args],
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def status():
    try:
        result = playerctl("metadata", "--format", "{{status}}\t{{title}}")
    except (OSError, subprocess.TimeoutExpired):
        return {"text": ""}
    if result.returncode:
        return {"text": ""}

    state, _, title = result.stdout.partition("\t")
    title = " ".join(title.split())
    icon = {"Playing": "▶", "Paused": "⏸"}.get(state)
    if not title or not icon:
        return {"text": ""}
    short_title = title if len(title) <= 30 else title[:29].rstrip() + "…"
    return {"text": f"{icon} {short_title}", "tooltip": f"{title}\n{state}"}


if __name__ == "__main__":
    print(json.dumps(status(), ensure_ascii=False))
