"""Minimal reader for the PS2 pad on the 0810:0001 "Dual PSX" adapter, with no dependencies.

The zve10-camera remote uses the `evdev` package inside the `python` toolbox. That toolbox has
no D-Bus/PyGObject, so it cannot reach BlueZ, and the host has no `evdev`. Rather than install
into either, this reads the kernel's /dev/input/event* records directly: each is a
`struct input_event` = (tv_sec, tv_usec, type, code, value), 24 bytes on x86-64.

The adapter exposes TWO identical event devices, one per socket, and the pad may be on either,
so find_pads() returns every match (see zve10-camera/docs/05-drivers.md).
"""
import glob, os, struct

EV_KEY, EV_ABS = 0x01, 0x03
_FMT = struct.Struct("llHHi")


def find_pads():
    """Paths of every event node whose device is named like the adapter."""
    out = []
    for name_file in sorted(glob.glob("/sys/class/input/event*/device/name")):
        try:
            name = open(name_file).read().strip()
        except OSError:
            continue
        if "Joystick" in name or "PSX" in name:
            out.append("/dev/" + name_file.split("/")[4].replace("event", "input/event"))
    return out


def open_pads(paths=None):
    return [os.open(p, os.O_RDONLY | os.O_NONBLOCK) for p in (paths or find_pads())]


def read_events(fd):
    """All pending (type, code, value) records on `fd`, without blocking."""
    out = []
    while True:
        try:
            data = os.read(fd, _FMT.size * 32)
        except BlockingIOError:
            return out
        except OSError:
            return out
        if not data:
            return out
        for i in range(0, len(data) - _FMT.size + 1, _FMT.size):
            _, _, typ, code, val = _FMT.unpack_from(data, i)
            if typ in (EV_KEY, EV_ABS):
                out.append((typ, code, val))
        if len(data) < _FMT.size * 32:
            return out


class PadState:
    """Current stick positions and held buttons, fed by read_events().

    Axes start at the stick centre (127). Auto-repeat events (value 2) are ignored. Stick events are counted so
    a caller can tell "buttons arrive but no sticks" (the pad is in digital mode) from "nothing arrives".
    """
    CENTRE = 127

    def __init__(self):
        self.axes = {}
        self.held = set()
        self.raw_events = 0
        self.stick_events = 0
        self.hat_presses = []       # d-pad presses from the last update(): (HAT0X or HAT0Y code, -1 or +1)

    def axis(self, code):
        return self.axes.get(code, self.CENTRE)

    def update(self, events):
        """Apply (type, code, value) events. Returns the list of (code, value) button EDGES: 1 = pressed, 0 = released.
        D-pad presses are left in `self.hat_presses`."""
        edges = []
        self.hat_presses = []
        for typ, code, val in events:
            self.raw_events += 1
            if typ == EV_ABS:
                self.axes[code] = val
                if code in (16, 17):                    # HAT0X / HAT0Y: the d-pad, -1/0/+1
                    if val:
                        self.hat_presses.append((code, val))
                else:
                    self.stick_events += 1
            elif typ == EV_KEY and val in (0, 1):
                (self.held.add if val else self.held.discard)(code)
                edges.append((code, val))
        return edges
