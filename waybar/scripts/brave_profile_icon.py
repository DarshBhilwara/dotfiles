"""Resolve a Brave workspace avatar for the Waybar GTK module."""

import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
PNG = b"\x89PNG\r\n\x1a\n"


def argument(args, name):
    for index, value in enumerate(args):
        if value.startswith(name + "="):
            return value.partition("=")[2]
        if value == name and index + 1 < len(args):
            return args[index + 1]
    return None


def workspace_profile(workspace):
    try:
        rules = (CONFIG / "hypr/hyprland.lua").read_text()
    except OSError:
        return None
    profiles = set(re.findall(
        r'''exec_cmd\('brave --profile-directory="([^"]+)"',\s*\{\s*workspace\s*=\s*"'''
        + re.escape(workspace) + r'(?: silent)?"',
        rules,
    ))
    return next(iter(profiles)) if len(profiles) == 1 else None


def avatar_from_pack(path, index, first, count, dimensions):
    data = path.read_bytes()
    version, _, resources, _ = struct.unpack_from("<IB3xHH", data)
    if version != 5:
        return None
    entries = list(struct.iter_unpack("<HI", data[12:12 + 6 * (resources + 1)]))
    images = {}
    for (resource, start), (_, end) in zip(entries, entries[1:]):
        if start + 24 <= end <= len(data) and data[start:start + 8] == PNG:
            if struct.unpack_from(">II", data, start + 16) == dimensions:
                images[resource] = (start, end)

    # Identify the avatar block by its dimensions and contiguous resource IDs.
    blocks = [resource for resource in images if resource - 1 not in images
              and all(resource + offset in images for offset in range(count))
              and resource + count not in images]
    if len(blocks) != 1:
        return None
    resource = blocks[0] + index - first
    start, end = images[resource]
    return data[start:end]


def resolve(pid, app_id, workspace):
    process = Path("/proc") / str(int(pid))
    try:
        args = os.fsdecode((process / "cmdline").read_bytes()).rstrip("\0").split("\0")
    except OSError:
        args = []
    data_dir = argument(args, "--user-data-dir")
    if data_dir:
        root = Path(data_dir)
        if not root.is_absolute():
            root = (process / "cwd").resolve(strict=True) / root
    else:
        root = CONFIG / "BraveSoftware/Brave-Browser"

    state = json.loads((root / "Local State").read_text()).get("profile", {})
    profiles = state.get("info_cache", {})
    active = state.get("last_active_profiles", [])
    # Windows in a shared Brave process inherit the first launch's PID and argv.
    profile = workspace_profile(workspace) if not data_dir else None
    if profile is None and len(active) == 1:
        profile = active[0]
    if profile is None and len(profiles) == 1:
        profile = next(iter(profiles))
    if profile is None and data_dir and not active:
        profile = argument(args, "--profile-directory")
    if profile not in profiles or Path(profile).name != profile or profile in {".", ".."}:
        return None

    info = profiles[profile]
    if info.get("use_gaia_picture"):
        filename = info.get("gaia_picture_file_name") or "Google Profile Picture.png"
        if Path(filename).name == filename:
            picture = root / profile / filename
            if picture.is_file():
                return picture

    match = re.fullmatch(r"chrome://theme/IDR_PROFILE_AVATAR_(\d+)", info.get("avatar_icon", ""))
    if not match:
        return None
    index = int(match[1])
    try:
        install = (process / "exe").resolve(strict=True).parent
    except OSError:
        install = Path("/opt/brave-bin")
    if 56 <= index <= 89:
        data = avatar_from_pack(install / "brave_100_percent.pak", index, 56, 34, (288, 288))
    elif 27 <= index <= 55:
        data = avatar_from_pack(install / "chrome_100_percent.pak", index, 27, 29, (96, 96))
    elif 0 <= index <= 25:
        data = avatar_from_pack(install / "chrome_200_percent.pak", index, 0, 26, (76, 62))
    else:
        return None
    if data is None:
        return None

    icons = CACHE / "waybar-clock-hover" / "brave-avatars"
    icons.mkdir(parents=True, exist_ok=True)
    icon = icons / (hashlib.sha256(data).hexdigest() + ".png")
    if not icon.is_file():
        with tempfile.NamedTemporaryFile(dir=icons, delete=False) as temporary:
            temporary.write(data)
        try:
            os.replace(temporary.name, icon)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
    return icon


if __name__ == "__main__":
    try:
        avatar = resolve(*sys.argv[1:])
        if avatar is not None:
            print(avatar.resolve())
    except (OSError, ValueError, TypeError, KeyError, AttributeError, struct.error):
        pass
