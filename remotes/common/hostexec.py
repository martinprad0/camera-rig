"""Relaunch a script on the HOST python when it is started somewhere that has no D-Bus (the `python` toolbox).

The gimbal is reached over Bluetooth through BlueZ's D-Bus API, which the host python has and the toolbox does not.
The Sony remote is normally started inside the toolbox (`toolbox run -c python python3.11 ...`), so people naturally
start the others the same way. Rather than make that an error, `ensure_dbus()` re-executes the same command on the
host through `flatpak-spawn --host`, the bridge toolbox itself uses. The pad's /dev/input nodes and BlueZ are
reachable from there, and the terminal is passed through, so the display and Ctrl-C behave normally.

It never loops: a relaunched process carries GAMEPAD_REMOTES_HOSTED=1 and fails with a clear message instead.
"""
import os
import shutil
import sys


def ensure_dbus(script_path):
    try:
        import dbus            # noqa: F401
        import gi              # noqa: F401
        return
    except ImportError:
        pass
    name = os.path.basename(script_path)
    if os.environ.get("GAMEPAD_REMOTES_HOSTED"):
        sys.exit(f"{name}: the host python has no dbus/PyGObject either, so the gimbal's Bluetooth cannot be reached.")
    spawn = shutil.which("flatpak-spawn")
    if not spawn:
        sys.exit(f"{name} needs the host python3 (D-Bus + PyGObject for the gimbal's Bluetooth) and this environment "
                 f"has no flatpak-spawn to reach it. Run it directly on the host:  python3 {script_path}")
    print(f"{name}: no D-Bus here (toolbox); relaunching on the host python3 ...", file=sys.stderr, flush=True)
    env = ["--env=GAMEPAD_REMOTES_HOSTED=1"] + [f"--env={k}={os.environ[k]}" for k in ("TERM", "COLORTERM", "LANG")
                                                if k in os.environ]
    os.execvp(spawn, [spawn, "--host", *env, "python3", os.path.abspath(script_path), *sys.argv[1:]])
