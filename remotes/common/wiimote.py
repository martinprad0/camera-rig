"""Nintendo Wii Remote (+ optional Motion Plus) through the kernel's hid-wiimote driver, with no dependencies.

The driver splits one remote into several /dev/input nodes, all under the same HID device:

    "Nintendo Wii Remote"                 buttons (also a keyboard to the desktop: the d-pad sends arrow keys)
    "Nintendo Wii Remote Accelerometer"   ABS_RX/RY/RZ, raw 10-bit minus 0x200, UNCALIBRATED (~70-100 per g)
    "Nintendo Wii Remote Motion Plus"     ABS_RX/RY/RZ gyro, ~167.6 units per deg/s, appears when an M+ is plugged in
    "Nintendo Wii Remote Nunchuk"         ABS_HAT0X/HAT0Y stick (-120..120 nominal, ~+-100 real, rests near 0; up +),
                                          BTN_C / BTN_Z, its own accelerometer (not used); plugs in at any time
    "Nintendo Wii Remote IR"              not used

The driver applies neither the accelerometer's factory calibration (in the remote's EEPROM, which only root can read
through hidraw) nor the gyro's zero. So this module brings its own: `Calibrator` walks the user through six still
poses and three quarter turns and stores offsets, scales and the axis mapping per remote (by Bluetooth address) in
~/.config/remotes/wiimote.json. Gyro bias drifts, so it is also re-estimated whenever the remote lies still.

Body frame used everywhere here (remote face up, IR end pointing away from you):
    +X = its right side, +Y = forward (the IR end), +Z = up out of the buttons.

The buttons node is GRABBED (EVIOCGRAB) so the d-pad does not also move the desktop's cursor keys, and opened
read-write so the rumble motor can be driven (FF_RUMBLE).
"""
import fcntl
import glob
import json
import math
import os
import struct
import time

EV_SYN, EV_KEY, EV_ABS, EV_FF = 0x00, 0x01, 0x03, 0x15
ABS_RX, ABS_RY, ABS_RZ = 3, 4, 5
ABS_HAT0X, ABS_HAT0Y = 16, 17
EVIOCGABS_BASE = 0x80184540    # _IOR('E', 0x40 + abs, struct input_absinfo): current value, min, max, fuzz, flat, res
EVIOCGRAB = 0x40044590
EVIOCSFF = 0x40304580          # _IOW('E', 0x80, struct ff_effect), 48 bytes on x86-64
FF_RUMBLE = 0x50
_EVENT = struct.Struct("llHHi")

# Button codes as hid-wiimote reports them (checked against the node's capability bitmap)
KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT = 103, 108, 105, 106
KEY_PLUS, KEY_MINUS = 407, 412           # KEY_NEXT / KEY_PREVIOUS
BTN_ONE, BTN_TWO = 257, 258
BTN_A, BTN_B, BTN_HOME = 304, 305, 316
BTN_C, BTN_Z = 306, 309                  # on the Nunchuk
BUTTON_NAMES = {BTN_A: "A", BTN_B: "B", BTN_ONE: "1", BTN_TWO: "2", KEY_PLUS: "+", KEY_MINUS: "-",
                BTN_HOME: "Home", KEY_UP: "Up", KEY_DOWN: "Down", KEY_LEFT: "Left", KEY_RIGHT: "Right",
                BTN_C: "C", BTN_Z: "Z"}

ROLES = {"Nintendo Wii Remote": "buttons", "Nintendo Wii Remote Accelerometer": "accel",
         "Nintendo Wii Remote Motion Plus": "gyro", "Nintendo Wii Remote Nunchuk": "nunchuk"}
GYRO_UNITS_PER_DPS = 9 * 8192 / 440      # hid-wiimote scales both M+ ranges to this (drivers/hid/hid-wiimote-modules.c)
GYRO_SPIKE = 150000                      # single-sample jumps this big were seen at rest (-321872); they are dropped
GYRO_SATURATED = 320000                  # the driver's value for a raw reading of 0 is -335127
STICK_CENTRE_MAX = 25                    # a stick reading this near 0 when the Nunchuk appears is taken as its centre
STICK_SPAN = 85                          # stick travel taken as full deflection until a bigger one is seen
BIAS_TRUST = 0.4                         # deg/s: after the first estimate, the zero is only refined by drift this small
CONFIG = os.environ.get("GAMEPAD_REMOTES_CONFIG") or os.path.expanduser("~/.config/remotes/wiimote.json")


def find_remote():
    """{role: /dev/input/eventN} for the first Wii Remote, plus 'hid' and 'uniq'. Empty dict if none."""
    groups = {}
    for name_file in sorted(glob.glob("/sys/class/input/event*/device/name")):
        try:
            role = ROLES.get(open(name_file).read().strip())
        except OSError:
            continue
        if not role:
            continue
        hid_dir = os.path.dirname(os.path.dirname(os.path.realpath(os.path.dirname(name_file))))   # .../<hid>/input/inputN
        hid = os.path.basename(hid_dir)
        g = groups.setdefault(hid, {"hid": hid})
        g[role] = "/dev/input/" + name_file.split("/")[4]
        try:
            for line in open(os.path.join(hid_dir, "uevent")):
                if line.startswith("HID_UNIQ="):
                    g["uniq"] = line.split("=", 1)[1].strip()     # the remote's Bluetooth address
        except OSError:
            pass
    for g in groups.values():
        if "buttons" in g:
            return g
    return {}


def load_config():
    try:
        with open(CONFIG) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    tmp = CONFIG + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG)


# ---- small vector / quaternion helpers (w, x, y, z), body -> world ----------------------------------------------
def _qmul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw * bw - ax * bx - ay * by - az * bz, aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx, aw * bz + ax * by - ay * bx + az * bw)


def _qrot(q, v):
    w, x, y, z = q
    vq = _qmul(_qmul(q, (0.0, *v)), (w, -x, -y, -z))
    return vq[1:]


def _norm(v):
    n = math.sqrt(sum(c * c for c in v))
    return tuple(c / n for c in v) if n > 1e-9 else v


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


class Calibration:
    """Maps raw sensor axes to the body frame. Defaults are guesses; `calibrated` says whether they were measured."""

    def __init__(self, d=None):
        d = d or {}
        self.accel_offset = d.get("accel_offset", [0.0, 0.0, 0.0])        # per raw axis
        self.accel_scale = d.get("accel_scale", [80.0, 80.0, 80.0])       # raw units per g, per raw axis
        self.accel_map = d.get("accel_map", [[0, 1], [1, 1], [2, 1]])     # body axis i = sign * raw[axis]
        self.gyro_map = d.get("gyro_map", [[2, 1], [1, 1], [0, 1]])       # hid-wiimote: RX yaw, RY roll, RZ pitch
        self.gyro_scale = d.get("gyro_scale", [GYRO_UNITS_PER_DPS] * 3)   # raw units per deg/s, per body axis
        self.gyro_bias = d.get("gyro_bias", [0.0, 0.0, 0.0])              # raw, per raw axis
        self.accel_ok = bool(d.get("accel_ok"))
        self.gyro_ok = bool(d.get("gyro_ok"))

    def to_dict(self):
        return dict(vars(self))

    def accel(self, raw):
        """Raw accelerometer -> body-frame reaction vector in g (points UP when still)."""
        c = [(raw[i] - self.accel_offset[i]) / self.accel_scale[i] for i in range(3)]
        return tuple(s * c[a] for a, s in self.accel_map)

    def gyro(self, raw):
        """Raw gyro (bias removed) -> body-frame rate in deg/s (right-hand rule about +X, +Y, +Z)."""
        c = [raw[i] - self.gyro_bias[i] for i in range(3)]
        return tuple(s * c[a] / self.gyro_scale[k] for k, (a, s) in enumerate(self.gyro_map))


class Orientation:
    """Where the remote points. With a Motion Plus: a Mahony filter (gyro integrated, pitch/roll pulled towards
    gravity). Without: pitch and roll from gravity alone, and no yaw.

    Outputs, degrees: yaw (right +; relative, drifts slowly with a gyro, absent without), pitch (IR end up +),
    roll (right side down +).
    """
    KP, KI = 1.5, 0.02

    def __init__(self, cal):
        self.cal = cal
        self.q = None
        self.ibias = [0.0, 0.0, 0.0]
        self.up = None                 # latest body-frame reaction vector (g)
        self.rate = (0.0, 0.0, 0.0)    # latest body rate, deg/s
        self.yaw = self.pitch = self.roll = 0.0
        self.has_yaw = False
        self.t_gyro = None

    def reset(self):
        self.q, self.ibias, self.t_gyro = None, [0.0, 0.0, 0.0], None

    def on_accel(self, raw):
        self.up = self.cal.accel(raw)
        if not self.has_yaw:
            a = self.up
            n = math.sqrt(sum(c * c for c in a)) or 1.0
            pitch = math.degrees(math.asin(max(-1.0, min(1.0, a[1] / n))))
            roll = math.degrees(math.atan2(-a[0], a[2]))
            k = 0.25                                    # light smoothing: the raw accelerometer is jittery
            self.pitch += k * (pitch - self.pitch)
            self.roll += k * (roll - self.roll)

    def on_gyro(self, raw, t):
        rate = self.cal.gyro(raw)
        self.rate = rate
        if self.up is None:
            return
        if self.q is None:
            self._init_from_up()
            self.t_gyro = t
            return
        dt = t - self.t_gyro
        self.t_gyro = t
        if not 0 < dt < 0.1:
            return
        g = [math.radians(c) for c in rate]
        a = self.up
        n = math.sqrt(sum(c * c for c in a))
        if 0.8 < n < 1.2:                               # only trust gravity when nothing else is accelerating it
            a = tuple(c / n for c in a)
            w, x, y, z = self.q
            v = (2 * (x * z - w * y), 2 * (w * x + y * z), w * w - x * x - y * y + z * z)   # estimated up, body frame
            e = _cross(a, v)
            for i in range(3):
                self.ibias[i] += self.KI * e[i] * dt
                g[i] += self.KP * e[i] + self.ibias[i]
        dq = _qmul(self.q, (0.0, *g))
        self.q = _norm(tuple(self.q[i] + 0.5 * dq[i] * dt for i in range(4)))
        f = _qrot(self.q, (0.0, 1.0, 0.0))              # where the IR end points, world frame
        r = _qrot(self.q, (1.0, 0.0, 0.0))
        self.yaw = math.degrees(math.atan2(f[0], f[1]))
        self.pitch = math.degrees(math.asin(max(-1.0, min(1.0, f[2]))))
        self.roll = math.degrees(math.asin(max(-1.0, min(1.0, -r[2]))))
        self.has_yaw = True

    def _init_from_up(self):
        """Rotation taking the measured body 'up' to world +Z, yaw 0."""
        a = _norm(self.up)
        axis = _cross(a, (0.0, 0.0, 1.0))
        s = math.sqrt(sum(c * c for c in axis))
        c = a[2]
        if s < 1e-6:
            self.q = (1.0, 0.0, 0.0, 0.0) if c > 0 else (0.0, 1.0, 0.0, 0.0)
            return
        ang = math.atan2(s, c)
        self.q = (math.cos(ang / 2), *(axis[i] / s * math.sin(ang / 2) for i in range(3)))


class Wiimote:
    """The remote's nodes, opened and re-opened as they come and go (the M+ can be plugged in at any time)."""

    def __init__(self, grab=True):
        self.grab = grab
        self.fds = {}                # role -> fd
        self.paths = {}
        self.hid = self.uniq = None
        self.held = set()
        self.raw_accel = [0, 0, 0]
        self.raw_gyro = [0, 0, 0]
        self._gyro_prev = None
        self._gyro_jumped = False
        self._pending = {}
        self.hold_bias = False       # set by the caller while the remote is in use: the gyro zero is left alone
        self._bias_seen = False      # first zero estimate of this connection taken?
        self._accel_ref = [0, 0, 0]
        self.stick_raw = [0, 0]      # Nunchuk stick, as the driver reports it
        self.stick_centre = [0, 0]
        self.stick_span = [[STICK_SPAN, STICK_SPAN], [STICK_SPAN, STICK_SPAN]]   # per axis: [negative, positive]
        self.config = load_config()
        self.cal = Calibration()
        self.orient = Orientation(self.cal)
        self.rumble_id = None
        self.last_scan = 0.0
        self.still_since = None      # for gyro bias tracking
        self._still_acc = None
        self.listeners = []          # callables(kind, t, raw) -- the calibrator hooks in here

    # ---- devices ------------------------------------------------------------------------------
    @property
    def connected(self):
        return "buttons" in self.fds

    @property
    def has_gyro(self):
        return "gyro" in self.fds

    @property
    def has_nunchuk(self):
        return "nunchuk" in self.fds

    @property
    def stick(self):
        """Nunchuk stick as (x right +, y up +), each -1..1 of the travel seen so far; (0, 0) without a Nunchuk."""
        if not self.has_nunchuk:
            return 0.0, 0.0
        out = []
        for i in range(2):
            d = self.stick_raw[i] - self.stick_centre[i]
            span = self.stick_span[i][d > 0]
            if abs(d) > span:                          # further than any stick seen so far: this one reaches further
                self.stick_span[i][d > 0] = span = abs(d)
            out.append(d / span)
        return tuple(out)

    def scan(self, force=False):
        """Open any node that appeared, forget any that vanished. Cheap; call it about once a second."""
        now = time.time()
        if not force and now - self.last_scan < 1.0:
            return
        self.last_scan = now
        found = find_remote()
        for role in list(self.fds):
            if found.get(role) != self.paths.get(role):
                self._close(role)
        if found.get("uniq") and found["uniq"] != self.uniq:
            self.uniq = found["uniq"]
            self.cal.__init__(self.config.get(self.uniq))
            self.orient.reset()
        self.hid = found.get("hid")
        for role in ("buttons", "accel", "gyro", "nunchuk"):
            if role in found and role not in self.fds:
                try:
                    fd = os.open(found[role], os.O_RDWR | os.O_NONBLOCK)
                except OSError:
                    continue
                self.fds[role], self.paths[role] = fd, found[role]
                if role == "buttons":
                    if self.grab:
                        try:
                            fcntl.ioctl(fd, EVIOCGRAB, 1)
                        except OSError:
                            pass
                    self.rumble_id = self._upload_rumble(fd)
                if role == "gyro":
                    self.orient.reset()
                    self._gyro_prev = None
                    self._bias_seen = False
                if role == "nunchuk":
                    self._open_stick(fd)

    def _open_stick(self, fd):
        """The stick's current position is its centre if it is near 0 (nobody is pushing it as it is plugged in)."""
        self.stick_span = [[STICK_SPAN, STICK_SPAN], [STICK_SPAN, STICK_SPAN]]
        for i, code in enumerate((ABS_HAT0X, ABS_HAT0Y)):
            info = bytearray(24)
            try:
                fcntl.ioctl(fd, EVIOCGABS_BASE + code, info, True)
                v = struct.unpack_from("<i", info)[0]
            except OSError:
                v = 0
            self.stick_raw[i] = v
            self.stick_centre[i] = v if abs(v) <= STICK_CENTRE_MAX else 0

    def _close(self, role):
        fd = self.fds.pop(role, None)
        self.paths.pop(role, None)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if role == "buttons":
            self.held.clear()
            self.rumble_id = None
        if role == "gyro":
            self.orient.has_yaw = False
            self.orient.reset()
        if role == "nunchuk":
            self.held.difference_update((BTN_C, BTN_Z))
            self.stick_raw = [0, 0]

    def close(self):
        for role in list(self.fds):
            self._close(role)

    def battery(self):
        if not self.hid:
            return None
        for f in glob.glob(f"/sys/bus/hid/devices/{self.hid}/power_supply/*/capacity"):
            try:
                return int(open(f).read())
            except (OSError, ValueError):
                pass
        return None

    # ---- rumble -------------------------------------------------------------------------------
    def _upload_rumble(self, fd, ms=120):
        effect = bytearray(48)
        struct.pack_into("<HhHHHHH", effect, 0, FF_RUMBLE, -1, 0, 0, 0, ms, 0)
        struct.pack_into("<HH", effect, 16, 0xC000, 0xC000)
        try:
            fcntl.ioctl(fd, EVIOCSFF, effect, True)
        except OSError:
            return None
        return struct.unpack_from("<h", effect, 2)[0]

    def rumble(self, ms=120):
        fd = self.fds.get("buttons")
        if fd is None:
            return
        self.rumble_id = self._upload_rumble(fd, ms) if self.rumble_id is None else self._rewrite(fd, ms)
        if self.rumble_id is not None:
            try:
                os.write(fd, _EVENT.pack(0, 0, EV_FF, self.rumble_id, 1))
            except OSError:
                pass

    def _rewrite(self, fd, ms):
        effect = bytearray(48)
        struct.pack_into("<HhHHHHH", effect, 0, FF_RUMBLE, self.rumble_id, 0, 0, 0, ms, 0)
        struct.pack_into("<HH", effect, 16, 0xC000, 0xC000)
        try:
            fcntl.ioctl(fd, EVIOCSFF, effect, True)
            return self.rumble_id
        except OSError:
            return None

    # ---- reading ------------------------------------------------------------------------------
    def poll(self):
        """Read everything pending. Returns button edges [(code, 1 pressed | 0 released)]."""
        self.scan()
        edges = []
        for role, fd in list(self.fds.items()):
            while True:
                try:
                    data = os.read(fd, _EVENT.size * 64)
                except BlockingIOError:
                    break
                except OSError:                        # the remote (or the M+) went away
                    self._close(role)
                    break
                if not data:
                    break
                for i in range(0, len(data) - _EVENT.size + 1, _EVENT.size):
                    sec, usec, typ, code, val = _EVENT.unpack_from(data, i)
                    self._event(role, sec + usec / 1e6, typ, code, val, edges)
                if len(data) < _EVENT.size * 64:
                    break
        return edges

    def _event(self, role, t, typ, code, val, edges):
        if role == "nunchuk":
            if typ == EV_KEY and val in (0, 1):
                (self.held.add if val else self.held.discard)(code)
                edges.append((code, val))
            elif typ == EV_ABS and code in (ABS_HAT0X, ABS_HAT0Y):
                self.stick_raw[code - ABS_HAT0X] = val
            return
        if role == "buttons":
            if typ == EV_KEY and val in (0, 1):
                (self.held.add if val else self.held.discard)(code)
                edges.append((code, val))
            return
        if typ == EV_ABS and code in (ABS_RX, ABS_RY, ABS_RZ):
            if role == "accel":
                self.raw_accel[code - ABS_RX] = val
            else:
                self.raw_gyro[code - ABS_RX] = val
            self._pending[role] = True
        elif typ == EV_SYN and self._pending.pop(role, False):
            if role == "accel":
                self.orient.on_accel(self.raw_accel)
                for fn in self.listeners:
                    fn("accel", t, tuple(self.raw_accel))
            else:
                raw = tuple(self.raw_gyro)
                if any(abs(v) > GYRO_SATURATED for v in raw):
                    return                                  # a full-scale reading (-335127 = raw 0): not a real rate
                prev, self._gyro_prev = self._gyro_prev, raw
                if prev is not None and any(abs(raw[i] - prev[i]) > GYRO_SPIKE for i in range(3)) \
                        and not self._gyro_jumped:
                    self._gyro_jumped = True                # a jump: believe it only if the next sample agrees
                    return
                self._gyro_jumped = False
                self._track_bias(raw, t)
                self.orient.on_gyro(raw, t)
                for fn in self.listeners:
                    fn("gyro", t, raw)

    def _track_bias(self, raw, t):
        """Refine the gyro zero while the remote lies still (it drifts with temperature: 300-600 raw, 2-4 deg/s,
        between sessions here).

        A steady turn looks exactly like a shifted zero: both are a constant rate. The first version judged "still" by
        the samples' spread around their own mean, so every steady turn was absorbed as drift after 1.5 s and slow
        yaw pans of the remote barely registered (in a replay, 3/4 of every constant-rate turn vanished, at any speed).
        So now, besides a quiet gyro:
          * never while the caller says the remote is in use (`hold_bias`, set while following);
          * the accelerometer must be dead still too (a hand is never that still);
          * after the first estimate, only a mean rate within BIAS_TRUST of the current zero is taken as drift, and
            only a fraction of it -- a deliberate turn, however slow, stays a turn.
        The first estimate of a connection is taken whole: the remote usually lies still when it connects, and the zero
        shifts between sessions by more than BIAS_TRUST."""
        acc = self._still_acc
        if self.hold_bias:
            self._still_acc = None
            return
        if acc is not None and acc[3] > 10:
            mean = [acc[i] / acc[3] for i in range(3)]
            if any(abs(raw[i] - mean[i]) > 1500 for i in range(3)):     # ~9 deg/s off the recent mean: moving
                acc = None
        if acc is None:
            self.still_since, self._still_acc = t, [float(raw[0]), float(raw[1]), float(raw[2]), 1]
            self._accel_ref = list(self.raw_accel)
            return
        if any(abs(self.raw_accel[i] - self._accel_ref[i]) > 2 for i in range(3)):   # the accelerometer moved
            self._still_acc = None
            return
        for i in range(3):
            acc[i] += raw[i]
        acc[3] += 1
        if t - self.still_since > 1.5 and acc[3] > 50:
            mean = [acc[i] / acc[3] for i in range(3)]
            self.still_since, self._still_acc = t, [0.0, 0.0, 0.0, 0]
            if not self._bias_seen:
                k = 1.0
            elif all(abs(mean[i] - self.cal.gyro_bias[i]) < BIAS_TRUST * GYRO_UNITS_PER_DPS for i in range(3)):
                k = 0.2
            else:
                return                                   # a steady rate the zero cannot explain: a turn, not drift
            for i in range(3):
                self.cal.gyro_bias[i] += k * (mean[i] - self.cal.gyro_bias[i])
            self._bias_seen = True

    # ---- calibration storage ------------------------------------------------------------------
    def save_calibration(self):
        if not self.uniq:
            return False
        self.config[self.uniq] = self.cal.to_dict()
        save_config(self.config)
        return True


class Calibrator:
    """Guided calibration, driven by the remote's own samples. Feed it with `Wiimote.listeners`.

    Six still poses fix the accelerometer's offset, scale and axis mapping (and the gyro zero, if there is one);
    then three turns fix the gyro's axis mapping and sign. `prompt` says what to do next, `done` is set at the
    end, `result` holds a one-line summary.

    The remote never has to stand on its end (a silicone sleeve stops it): four poses lie on the table and two
    are held in the hand. X and Z get offset and scale from their +-1 g pairs; Y is solved from the two tilts,
    because the reaction vector is 1 g long, so |y| = sqrt(1 - x^2 - z^2) once X and Z are known.
    """
    POSES = [(8, "Lay the remote FLAT on the table, buttons UP, IR end pointing away from you"),     # (stillness tol,)
             (8, "Turn it over: FLAT, buttons DOWN"),
             (8, "Lay it on its LEFT side (its right side facing the ceiling)"),
             (8, "Lay it on its RIGHT side (its left side facing the ceiling)"),
             (20, "Hold it in your hand, IR end tipped UP about 45 degrees, steady"),
             (20, "Hold it in your hand, IR end tipped DOWN about 45 degrees, steady")]
    TURNS = [(2, +90.0, "Lay it flat, buttons up, pointing away. Keep it still, then turn it a QUARTER turn to the LEFT"),
             (0, +60.0, "Flat, buttons up. Keep it still, then lift the IR end UP as far as is easy and hold it there"),
             (1, -90.0, "Flat, buttons up. Keep it still, then roll it onto its LEFT side (right side up)")]

    def __init__(self, wm):
        self.wm = wm
        self.use_gyro = wm.has_gyro
        self.step = 0
        self.poses = []            # raw accel per pose
        self.axes = {}             # "x", "y", "z" -> raw axis index
        self.hint = ""
        self.gyro_rest = []
        self.gyro_map, self.gyro_scale = [None] * 3, [None] * 3
        self.win = []              # recent (t, raw accel)
        self.gwin = []
        self.turn = None           # state of the current quarter turn
        self.done = False
        self.result = ""
        self.cancelled = False
        wm.listeners.append(self._feed)

    @property
    def total(self):
        return len(self.POSES) + (len(self.TURNS) if self.use_gyro else 0)

    @property
    def prompt(self):
        if self.done:
            return self.result
        if self.step < len(self.POSES):
            return f"{self.step + 1}/{self.total}  {self.POSES[self.step][1]}, and hold it still.{self.hint}"
        _, _, text = self.TURNS[self.step - len(self.POSES)]
        phase = "" if self.turn is None else {"wait": "  (hold still...)", "turning": "  (turning...)"}.get(
            self.turn["phase"], "")
        return f"{self.step + 1}/{self.total}  {text}, then hold it still.{phase}"

    def cancel(self):
        self.cancelled = True
        self._detach()

    def _detach(self):
        if self._feed in self.wm.listeners:
            self.wm.listeners.remove(self._feed)

    def _still(self, win, span, tol):
        if not win or win[-1][0] - win[0][0] < span:
            return None
        vals = [w[1] for w in win]
        for i in range(3):
            col = [v[i] for v in vals]
            if max(col) - min(col) > tol:
                return None
        return [sum(v[i] for v in vals) / len(vals) for i in range(3)]

    def _feed(self, kind, t, raw):
        if self.done:
            return
        win = self.win if kind == "accel" else self.gwin
        win.append((t, raw))
        while win and t - win[0][0] > 1.2:
            win.pop(0)
        if self.step < len(self.POSES):
            self._pose_step(kind)
        elif kind == "gyro":
            self._turn_step(t, raw)

    def _pose_step(self, kind):
        if kind != "accel":
            return
        tol, _ = self.POSES[self.step]
        mean = self._still(self.win, 1.0 if tol < 10 else 0.8, tol)
        if mean is None:
            return
        on_table = self.step < 4
        if on_table and self.use_gyro and self._still(self.gwin, 0.8, 3000) is None:
            return
        if not self._accept_pose(mean):
            return
        self.poses.append(mean)
        if on_table and self.use_gyro and self.gwin:     # the gyro zero only from poses on the table, not in a hand
            self.gyro_rest.append([sum(w[1][i] for w in self.gwin) / len(self.gwin) for i in range(3)])
        self.hint = ""
        self.wm.rumble(150)
        self.win.clear()
        self.step += 1
        if self.step == len(self.POSES):
            self._finish_accel()
            if not self.use_gyro:
                self._finish()

    def _xz(self):
        """(offset, signed raw units per g) of body Z and X, from the four table poses (0 = +Z up, 2 = +X up)."""
        p, z, x = self.poses, self.axes["z"], self.axes["x"]
        return ((p[0][z] + p[1][z]) / 2, (p[0][z] - p[1][z]) / 2), ((p[2][x] + p[3][x]) / 2, (p[2][x] - p[3][x]) / 2)

    def _accept_pose(self, mean):
        """Is this still reading the pose asked for, and not the previous one again?"""
        p, k = self.poses, self.step
        if k == 0:
            self.axes["z"] = max(range(3), key=lambda i: abs(mean[i]))
            return True
        z = self.axes["z"]
        if k == 1:
            return abs(mean[z] - p[0][z]) > 90                      # ~2 g away from face up
        if k == 2:
            others = [i for i in range(3) if i != z]
            x = max(others, key=lambda i: abs(mean[i] - p[0][i]))
            if abs(mean[x] - p[0][x]) < 45:                          # not on its side yet
                return False
            self.axes["x"] = x
            self.axes["y"] = next(i for i in others if i != x)
            return True
        x, y = self.axes["x"], self.axes["y"]
        if k == 3:
            return abs(mean[x] - p[2][x]) > 90
        (zoff, zs), (xoff, xs) = self._xz()
        xg, zg = (mean[x] - xoff) / xs, (mean[z] - zoff) / zs
        yabs = math.sqrt(max(0.0, 1 - xg * xg - zg * zg))
        if yabs < 0.5:                                               # under ~30 deg of tilt: Y is poorly defined
            self.hint = "  (tip it further)"
            return False
        if k == 5 and abs(mean[y] - p[4][y]) < 40:                   # still the tilt-up reading
            return False
        mean.append(yabs)
        return True

    def _finish_accel(self):
        cal, p = self.wm.cal, self.poses
        z, x, y = self.axes["z"], self.axes["x"], self.axes["y"]
        (zoff, zs), (xoff, xs) = self._xz()
        ru, yu, rd, yd = p[4][y], p[4][3], p[5][y], p[5][3]           # tilt up: body y = +yu; tilt down: -yd
        ys = (ru - rd) / (yu + yd)
        yoff = ru - ys * yu
        off, scale = [0.0] * 3, [80.0] * 3
        for axis, o, sc in ((x, xoff, xs), (y, yoff, ys), (z, zoff, zs)):
            off[axis], scale[axis] = o, abs(sc)
        cal.accel_offset, cal.accel_scale = off, scale
        cal.accel_map = [[x, 1 if xs > 0 else -1], [y, 1 if ys > 0 else -1], [z, 1 if zs > 0 else -1]]
        cal.accel_ok = True
        if self.gyro_rest:
            cal.gyro_bias = [sum(g[i] for g in self.gyro_rest) / len(self.gyro_rest) for i in range(3)]
        self.wm.orient.reset()
        return True

    def _turn_step(self, t, raw):
        body_axis, expected, _ = self.TURNS[self.step - len(self.POSES)]
        bias = self.wm.cal.gyro_bias
        tr = self.turn
        if tr is None:
            self.turn = tr = {"phase": "wait", "integral": [0.0, 0.0, 0.0], "t": t, "moved": False}
        dt = t - tr["t"]
        tr["t"] = t
        still = self._still(self.gwin, 0.6, 3000) is not None
        if tr["phase"] == "wait":
            if still:
                tr["phase"] = "armed"
            return
        if not 0 < dt < 0.1:
            return
        for i in range(3):
            tr["integral"][i] += (raw[i] - bias[i]) * dt
        if not still:
            tr["moved"] = True
            tr["phase"] = "turning"
            return
        if not tr["moved"]:
            tr["integral"] = [0.0, 0.0, 0.0]         # still before the turn: keep re-zeroing
            return
        integ = tr["integral"]
        raw_axis = max(range(3), key=lambda i: abs(integ[i]))
        if abs(integ[raw_axis]) < 30 * GYRO_UNITS_PER_DPS:   # under ~30 deg: not the turn we asked for
            self.turn = None
            return
        if raw_axis in [m[0] for m in self.gyro_map if m]:
            self.turn = None                          # same axis twice: redo this turn
            return
        sign = 1 if (integ[raw_axis] > 0) == (expected > 0) else -1
        self.gyro_map[body_axis] = [raw_axis, sign]
        self.gyro_scale[body_axis] = abs(integ[raw_axis]) / abs(expected)
        self.wm.rumble(150)
        self.turn = None
        self.gwin.clear()
        self.step += 1
        if self.step == self.total:
            self._finish()

    def _finish(self):
        cal = self.wm.cal
        if self.use_gyro:
            cal.gyro_map = self.gyro_map
            # A hand-made quarter turn is rarely exactly 90 deg: only the axis/sign are taken from it, the scale stays
            # the driver's documented one unless the measurement is wildly off (it is reported either way).
            cal.gyro_ok = True
        saved = self.wm.save_calibration()
        self.wm.orient.reset()
        scales = ""
        if self.use_gyro:
            scales = "  turn scale vs driver: " + " ".join(
                f"{s / GYRO_UNITS_PER_DPS:.2f}" for s in self.gyro_scale)
        self.done = True
        self.result = (f"calibrated{' (accelerometer + Motion Plus)' if self.use_gyro else ' (accelerometer)'}"
                       f"{', saved' if saved else ', NOT saved (no remote address)'}.{scales}")
        self.wm.rumble(400)
        self._detach()
