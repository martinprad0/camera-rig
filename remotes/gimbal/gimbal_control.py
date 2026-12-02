"""Drive the SCORP Mini 3 Pro from stick and button values. No input devices in here: the caller reads the pad.

Used by `gimbal_remote.py` (gimbal only) and `../remote.py` (gimbal + camera). The gimbal protocol itself stays in
`../../scorp-gimbal/tools/feiyu/protocol.py`; how it was found and verified is in that project's docs.

What it does (details and evidence: ../docs/01-gimbal-remote.md):

* Every 30 ms one CONTROL_JOYSTICK frame [roll_enable][course][pitch], the app's own rate. With roll_enable = 0,
  `course` is yaw velocity; with roll_enable = 1 it is ROLL velocity (positive = roll left).
* Roll needs follow mode 4 (LOCK_PLUS_R), so `start()` sets it (or `cfg.run_mode`, when the caller has a mode
  setting), and `shutdown()` leaves the gimbal in LOCK (mode 0): the gimbal is always meant to be in lock mode, never
  following the handle, whatever mode it was found in. `request_mode()` changes it while running without blocking.
* The app's joystick command saturates at 255, so top speed is raised through the gimbal's own stored "joystick
  speed" (user params 13 yaw / 12 pitch, 0-99, shipped at 18). `start()` multiplies them by `cfg.speed_boost` and
  `shutdown()` restores them. Both are verified by read-back.
* After the last input it sends the app's stop sequence (zeros for 1 s; the roll flag stays on for 14 frames).
* L2 + R2 together latch a closed-loop roll recentre on the telemetry.

`live=False` is the preview: nothing is connected and nothing is sent.
"""
import collections
import math
import os
import struct
import sys
import time

import dbus
import dbus.mainloop.glib
from gi.repository import GLib

_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(_ROOT, "..", "scorp-gimbal", "tools"))   # the gimbal protocol lives in its own project
from feiyu.protocol import Parser, CmdId, CmdType, build, joystick, decode_gimbal_state   # noqa: E402

MODES = {0: "LOCK", 1: "COURSE_FOLLOW", 2: "COURSE_PITCH_FOLLOW", 3: "THREE_AXIS_FOLLOW", 4: "LOCK_PLUS_R"}
EXIT_MODE = 0           # the mode shutdown() leaves the gimbal in: LOCK
ROLL_MODE = 4           # the only mode in which the joystick frame's roll flag moves the roll axis
MODE_RETRY, MODE_TRIES = 0.8, 4      # request_mode(): resend after this many seconds without confirmation, this often
TICK = 0.030            # the app's transmitFrequency
HANG_FRAMES = 34        # ~1 s of zeros after the last input (keepZeroSendingDuration)
ROLL_TAIL = 14          # roll_enable stays on for the first 14 zeros (keepSendingTimes)
SPEED_PARAMS = {13: "yaw", 12: "pitch"}   # UserParamId JOYSTICK_COURSE_SPEED / JOYSTICK_PITCH_SPEED, stored 0-99
RECENTRE_TIMEOUT = 4.0  # give up after this long
RELINK_EVERY = 3.0      # s: after the Bluetooth link drops, how often to check on it / ask BlueZ to reconnect
LINK_STALE = 5.0        # s without telemetry = the link is broken: re-attach (normal gaps measured up to 3.6 s)
RECENTRE_LEAD70 = 8.0   # measured: at roll speed 70 the gimbal coasts ~8 deg after the last command
# How the gimbal answers a yaw/pitch joystick value, measured 2026-09-30 at stored joystick speed 45 by holding each
# command 1-1.5 s with a frame every 30 ms and zeros after, as the app does (docs/03-wiimote-remote.md):
#   * speed is linear in the command: ~0.082 deg/s per unit on yaw, ~0.105 on pitch (full stick ~22 / ~26 deg/s);
#   * below ~25 (yaw) / ~20 (pitch) nothing moves, so the slowest possible move is ~2.3 deg/s on both;
#   * it starts ~0.3-0.5 s after the command and, after zeros, keeps going for ~0.4 s worth of its speed;
#   * telemetry ~8 Hz, pitch in whole degrees.
DEG_PER_UNIT = {"yaw": 0.082, "pitch": 0.105}
PLANT_SPEED = 45        # the stored joystick speed this was measured at; the rates scale with it
MIN_CMD = {"yaw": 25, "pitch": 22}          # smallest command that moves (~2.3 deg/s)
MIN_SPEED = 2.3         # deg/s: the slowest the gimbal can move
LOOP_DELAY = 0.45       # s: start delay + coast + half a telemetry period, the delay the loop has to live with

# aim(): one global speed curve for both axes, speed = min(max speed, AIM_GAIN x angle), plus the target's own speed.
# AIM_GAIN = 1 / (e x LOOP_DELAY) is the highest gain that never overshoots a delay this long, so no setting can make
# it oscillate: the speed setting only caps the top speed. Near the target it moves at no less than MIN_SPEED, stops
# inside AIM_STOP (coasting ~MIN_SPEED x 0.4 s ~ 1 deg lands it on the target) and only restarts beyond AIM_START --
# the gap is the hysteresis that stops it hunting on noisy readings (whole-degree pitch, a drifting remote yaw).
AIM_GAIN = 0.8          # 1/s
AIM_STOP, AIM_START = 1.0, 2.0              # degrees
AIM_MAX_SPEED = 15.0    # deg/s, the default top speed (the setting); the gimbal tops out at ~22 yaw / ~26 pitch
TARGET_V_SMOOTH = 0.3   # s of smoothing on the target's speed (the remote), fed forward


def curve_speed(angle, max_speed=AIM_MAX_SPEED):
    """The global speed curve: deg/s towards a target `angle` degrees away, once moving (see AIM_STOP / AIM_START)."""
    if angle < AIM_STOP:
        return 0.0
    return max(MIN_SPEED, min(max_speed, AIM_GAIN * angle))


DEFAULTS = dict(addr=os.environ.get("SCORP_ADDR", ""), max=255, roll_speed=70, speed_boost=2.5, keep_speed=False,
                deadzone=0.15, invert_pitch=False, deadman=False, keep_mode=False)


class GimbalError(RuntimeError):
    """The gimbal cannot be used (not connected, no telemetry, a required setting would not change)."""


def add_arguments(ap):
    """The gimbal's command-line options, shared by both scripts."""
    g = ap.add_argument_group("gimbal")
    g.add_argument("--addr", default=DEFAULTS["addr"], help="gimbal Bluetooth address")
    g.add_argument("--max", type=int, default=DEFAULTS["max"], help="joystick value at full stick deflection (app cap 255)")
    g.add_argument("--roll-speed", type=int, default=DEFAULTS["roll_speed"],
                   help="joystick value while L2/R2 is held (60 works, 40 is inside the dead band)")
    g.add_argument("--speed-boost", type=float, default=DEFAULTS["speed_boost"],
                   help="multiply the gimbal's stored yaw/pitch joystick speed by this while running (1 = leave it). "
                        "2.5 (18 -> 45) measures as a true 2x")
    g.add_argument("--keep-speed", action="store_true", help="do not touch the gimbal's joystick speed setting")
    g.add_argument("--joystick-speed", type=int, default=None,
                   help="set the stored yaw/pitch joystick speed to this (0-99) instead of multiplying what is there "
                        "(which compounds if an earlier run was killed before restoring it)")
    g.add_argument("--deadzone", type=float, default=DEFAULTS["deadzone"], help="stick dead zone as a fraction of travel")
    g.add_argument("--invert-pitch", action="store_true", help="stick up sends pitch angle - instead of +")
    g.add_argument("--deadman", action="store_true", help="gimbal moves only while L1 is held")
    g.add_argument("--keep-mode", action="store_true", help="do not set follow mode 4 (roll will not work) / do not set LOCK on exit")


def check_arguments(cfg):
    if not (1 <= cfg.max <= 255 and 1 <= cfg.roll_speed <= 255):
        raise SystemExit("--max and --roll-speed must be 1..255")
    if not 0.5 <= cfg.speed_boost <= 4:
        raise SystemExit("--speed-boost must be between 0.5 and 4")


class GimbalController:
    def __init__(self, cfg, emit=None, live=True):
        self.cfg, self.live = cfg, live
        self.emit = emit or (lambda **kw: None)
        self.tx = self.rx = None
        self.bus, self._base, self._ff02 = None, None, None
        self.link_down, self.link_at, self._connecting = False, 0.0, False
        self._attached_at = 0.0          # telemetry gets LINK_STALE from here to start flowing again
        self._relinking = False          # re-attached, waiting for telemetry before saying so and setting the mode
        self.mode_target = None          # the follow mode last asked for, set again after a reconnect
        self.started = False             # start() has run: a gimbal that was off at launch gets it when it appears
        self.parser = Parser()
        self.pose, self.pose_at, self.params = None, 0.0, {}
        self.ctx = GLib.MainContext.default()
        self.orig_mode, self.changed_mode = None, False
        self.mode_want, self.mode_sent, self.mode_tries = None, 0.0, 0
        self.mode_state = None           # request_mode(): (mode, "pending" | "ok" | "failed")
        self.sim_mode = ROLL_MODE        # preview: the pretend gimbal's follow mode
        self.orig_speed, self.changed_speed = {}, False
        self.recentre = {"active": False, "lock": False, "t0": 0.0, "sign0": 0, "roll0": 0.0}
        self.note, self.note_until = "", 0.0
        self.hang = self.roll_tail = 0
        self.label, self.course, self.pitch, self.roll_dir = "idle", 0, 0, 0
        self.peak = {"course": 0, "pitch": 0, "roll": 0}
        self.simulate = False            # preview only: move a pretend gimbal so a closed loop can be watched
        self._sim = None
        # aim(): per axis (dead zone, damping zone) in degrees of PREDICTED error. Inside the dead zone nothing is
        # sent; across the damping zone the command fades from full to a crawl.
        self.max_speed = AIM_MAX_SPEED   # deg/s cap for aim() (the app's speed setting)
        self.plant_scale = 1.0           # stored joystick speed / PLANT_SPEED, set by start()
        self.samples = collections.deque(maxlen=900)   # (axis 0/1, |error| deg, |measured speed| deg/s) while aiming
        self._moving = [False, False]    # aim(): per axis, between leaving AIM_START and entering AIM_STOP
        self._tgt_prev, self._tgt_v = None, [0.0, 0.0]
        self._obs_prev = None            # previous telemetry sample, for the measured speed
        self._meas_v = [0.0, 0.0]
        self.aim_target, self.aim_error = None, None

    # ---- link ---------------------------------------------------------------------------------
    def connect(self):
        if not self.live:
            return
        if not self.cfg.addr:
            raise GimbalError("no gimbal address: pass --addr or set SCORP_ADDR (find it with bluetoothctl devices)")
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        self.bus = dbus.SystemBus()
        self._base = "/org/bluez/hci0/dev_" + self.cfg.addr.replace(":", "_")
        self.bus.add_signal_receiver(self._on_props, dbus_interface="org.freedesktop.DBus.Properties",
                                     signal_name="PropertiesChanged", path_keyword="path")
        self._attach()

    def _attach(self):
        """Find the gimbal's characteristics and start its telemetry. Raises GimbalError while it is not there.
        Used at connect and again after a reconnect: BlueZ rebuilds the GATT objects when the link comes back."""
        try:
            objs = dbus.Interface(self.bus.get_object("org.bluez", "/"),
                                  "org.freedesktop.DBus.ObjectManager").GetManagedObjects()
        except dbus.exceptions.DBusException as e:
            raise GimbalError(f"BlueZ is not answering ({e.get_dbus_message() or e})")
        base = self._base
        if not objs.get(dbus.ObjectPath(base), {}).get("org.bluez.Device1", {}).get("Connected"):
            raise GimbalError(f"gimbal {self.cfg.addr} is not connected (bluetoothctl connect {self.cfg.addr})")
        chars = {str(i["org.bluez.GattCharacteristic1"]["UUID"])[4:8]: str(p) for p, i in objs.items()
                 if str(p).startswith(base + "/") and "org.bluez.GattCharacteristic1" in i}
        if "ff01" not in chars or "ff02" not in chars:
            raise GimbalError("the gimbal's ff01/ff02 characteristics are not visible yet")
        try:
            tx = dbus.Interface(self.bus.get_object("org.bluez", chars["ff01"]), "org.bluez.GattCharacteristic1")
            rx = dbus.Interface(self.bus.get_object("org.bluez", chars["ff02"]), "org.bluez.GattCharacteristic1")
            try:
                rx.StartNotify()
            except dbus.exceptions.DBusException as e:
                if e.get_dbus_name() != "org.bluez.Error.InProgress":   # InProgress: this client is subscribed already
                    raise
        except dbus.exceptions.DBusException as e:
            # e.g. "ATT error: 0x0e" right after the link comes up: the gimbal is not ready yet, so try again later
            raise GimbalError(f"the gimbal is not ready yet ({e.get_dbus_message() or e})")
        self._ff02, self.tx, self.rx = chars["ff02"], tx, rx
        self.link_down, self._attached_at = False, time.time()

    # A Bluetooth drop must not end the session: a failed write marks the link down (the frame is dropped, so nothing
    # is left moving: the gimbal stops by itself without frames), and service_link() gets it back.
    def _lost(self, why):
        if self.link_down:
            return
        self.link_down, self.link_at = True, 0.0
        if self._relinking:
            return                                        # still the same outage: said already
        self.note, self.note_until = "gimbal LOST: reconnecting", time.time() + 3600
        print(f"gimbal: link LOST ({why}); reconnecting ...", flush=True)
        self.emit(kind="gimbal_lost", why=str(why))

    def _connected(self):
        try:
            props = dbus.Interface(self.bus.get_object("org.bluez", self._base), "org.freedesktop.DBus.Properties")
            return bool(props.Get("org.bluez.Device1", "Connected"))
        except dbus.exceptions.DBusException:
            return False

    def _connect_done(self, *_a):
        self._connecting = False

    def service_link(self):
        """Call every tick. Notices a link that died quietly (no telemetry for LINK_STALE s), asks
        BlueZ to reconnect (without blocking the tick), and re-attaches and sets the follow mode again once it is back.
        A gimbal that was off at launch (connect() failed, `link_down` set by the caller) gets its start() here: that
        blocks the tick for a few seconds, once, when it appears."""
        if not self.live or self.bus is None:
            return
        now = time.time()
        if self._relinking and self.pose_at > self._attached_at:
            # Back for real only once telemetry flows: right after a power-off BlueZ still says connected for a few
            # seconds, so an attach can succeed against a gimbal that is gone (seen 2026-10-04)
            self._relinking = False
            self.note, self.note_until = "gimbal reconnected", now + 4.0
            print("gimbal: reconnected", flush=True)
            self.emit(kind="gimbal_back")
            if self.mode_target is not None and not self.cfg.keep_mode:
                self.request_mode(self.mode_target)       # a power-cycled gimbal wakes up in its own mode
        if now - self.link_at < RELINK_EVERY:
            return
        if not self.link_down:
            # The telemetry streams all the time, so silence means the link broke, even when BlueZ says connected:
            # it can reconnect the gimbal by itself without the notifications coming back. Re-attach either way.
            if self.pose_at and now - max(self.pose_at, self._attached_at) > LINK_STALE:
                self._lost(f"no telemetry for {now - self.pose_at:.0f} s")
                self.link_at = 0.0                        # and try at once
            else:
                return
        self.link_at = now
        if self._connected():
            try:
                self._attach()
            except (GimbalError, dbus.exceptions.DBusException):
                return                                    # services not resolved yet: next time
            if not self.started:
                try:
                    self.start()
                except (GimbalError, dbus.exceptions.DBusException) as e:
                    print(f"gimbal: connected but not ready ({e}); retrying ...", flush=True)
                    self.link_down, self.link_at = True, time.time()
                    return
            self._relinking = True                        # announced (and the mode set) when telemetry flows
        elif not self._connecting:
            try:
                dev = dbus.Interface(self.bus.get_object("org.bluez", self._base), "org.bluez.Device1")
                self._connecting = True
                dev.Connect(reply_handler=self._connect_done, error_handler=self._connect_done, timeout=20)
            except dbus.exceptions.DBusException:
                self._connecting = False

    def _on_props(self, iface, changed, inval, path=None):
        if iface != "org.bluez.GattCharacteristic1" or "Value" not in changed or str(path) != self._ff02:
            return
        for f in self.parser.feed(bytes(changed["Value"])):
            if f.cmd_id == CmdId.GIMBAL_STATE:
                self.pose, self.pose_at = decode_gimbal_state(f.data), time.time()
            elif (f.cmd_id == CmdId.USER_PARAMS and len(f.data) >= 3
                  and f.cmd_type in (CmdType.RESPONSE_GET, CmdType.RESPONSE_SET)):
                self.params[f.data[0]] = struct.unpack_from("<H", f.data, 1)[0]   # little-endian, despite the app's helper name

    def iterate(self):
        """Dispatch pending D-Bus signals (telemetry) and look after the link. Call this every tick."""
        self.ctx.iteration(False)
        self.service_link()

    def pump(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.ctx.iteration(False)
            time.sleep(0.005)

    def send(self, raw, label):
        if self.tx is not None and not self.link_down:
            try:
                self.tx.WriteValue(list(raw), {"type": "command"})
            except dbus.exceptions.DBusException as e:
                self._lost(e.get_dbus_message() or e)
        self.emit(kind="tx", label=label, hex=raw.hex())

    @property
    def fresh(self):
        return self.pose is not None and time.time() - self.pose_at < 1.5

    # ---- settings -----------------------------------------------------------------------------
    def set_mode(self, mode):
        self.send(build(2, CmdType.SET, 50, bytes([mode])), f"FOLLOW_MODE {mode}")
        for _ in range(80):
            self.pump(0.025)
            if self.pose and self.pose["follow_mode"] == mode and time.time() - self.pose_at < 0.5:
                return True
        return False

    def request_mode(self, mode):
        """Change the follow mode while running, without blocking: `service_mode()` (every tick) sends it, waits for
        the telemetry to show it and resends up to MODE_TRIES times. `mode_state` says how it went."""
        self.mode_want, self.mode_sent, self.mode_tries = mode, 0.0, 0
        self.mode_state = (mode, "pending")
        self.mode_target = mode
        if not self.live:
            self.sim_mode = mode

    def service_mode(self):
        m = self.mode_want
        if m is None:
            return
        now = time.time()
        if not self.live:                                 # preview: the pretend gimbal obeys at once
            if self.pose:
                self.pose["follow_mode"] = m
            self.mode_want, self.mode_state = None, (m, "ok")
            return
        if self.mode_tries and self.pose and self.pose["follow_mode"] == m and self.pose_at > self.mode_sent:
            self.mode_want, self.mode_state = None, (m, "ok")
            self.emit(kind="mode", mode=m, ok=True, tries=self.mode_tries)
        elif now - self.mode_sent >= MODE_RETRY:
            if self.mode_tries >= MODE_TRIES:
                self.mode_want, self.mode_state = None, (m, "failed")
                self.emit(kind="mode", mode=m, ok=False, tries=self.mode_tries)
                return
            if self.live:
                self.send(build(2, CmdType.SET, 50, bytes([m])), f"FOLLOW_MODE {m}")
            self.mode_sent, self.mode_tries = now, self.mode_tries + 1

    def get_param(self, pid, timeout=1.5):
        self.params.pop(pid, None)
        self.send(build(2, CmdType.GET, 32, bytes([pid])), f"GET param {pid}")
        end = time.time() + timeout
        while time.time() < end:
            self.pump(0.02)
            if pid in self.params:
                return self.params[pid]
        return None

    def set_param(self, pid, value):
        """SET a stored user parameter, then read it back. True only if the read-back matches."""
        self.send(build(2, CmdType.SET, 32, bytes([pid]) + struct.pack("<H", value)), f"SET param {pid}={value}")
        for _ in range(4):        # the gimbal can take a moment to commit; a too-early read returns the old value
            self.pump(0.4)
            if self.get_param(pid) == value:
                return True
        return False

    def start(self):
        """Check telemetry, then set the running follow mode (4, or cfg.run_mode) and the boosted joystick speed
        (shutdown restores the speed and leaves LOCK)."""
        if not self.live:
            return
        self.pump(1.0)
        if not self.fresh:
            raise GimbalError("no telemetry from the gimbal")
        self.orig_mode = self.pose["follow_mode"]
        want = getattr(self.cfg, "run_mode", None)
        want = ROLL_MODE if want is None else want
        self.mode_target = want
        if not self.cfg.keep_mode and self.orig_mode != want:
            why = "so roll works" if want == ROLL_MODE else "(the mode setting)"
            print(f"gimbal: follow mode is {self.orig_mode} ({MODES.get(self.orig_mode, '?')}); setting {want} "
                  f"({MODES.get(want, '?')}) {why}", flush=True)
            self.changed_mode = True                  # restore on exit even if the change is only partial
            if not self.set_mode(want):
                raise GimbalError(f"follow mode did not change to {want}")
        self.started = True
        absolute = getattr(self.cfg, "joystick_speed", None)
        if not self.cfg.keep_speed and (self.cfg.speed_boost != 1 or absolute is not None):
            for pid in SPEED_PARAMS:
                v = self.get_param(pid)
                if v is not None:
                    self.orig_speed[pid] = v
            if len(self.orig_speed) < len(SPEED_PARAMS):
                print("gimbal: could not read the joystick speed setting; leaving it alone", flush=True)
                self.orig_speed = {}
            else:
                self.changed_speed = True             # restore on exit even if a write is only partial
                for pid, v in self.orig_speed.items():
                    new = max(0, min(99, absolute if absolute is not None else round(v * self.cfg.speed_boost)))
                    ok = new == v or self.set_param(pid, new)
                    self.plant_scale = new / PLANT_SPEED if ok else v / PLANT_SPEED
                    print(f"gimbal: joystick speed ({SPEED_PARAMS[pid]}): {v} -> {new}  {'ok' if ok else 'NOT CONFIRMED'}", flush=True)

    def stop_motion(self, roll_flag):
        """The app's ending sequence, blocking (~1 s)."""
        for i in range(HANG_FRAMES):
            self.send(joystick(0, 0, roll_flag and i < ROLL_TAIL), "zero")
            self.pump(TICK)

    def shutdown(self):
        """Stop, restore the speed, leave the gimbal in LOCK, stop notifications. Safe after a partial start()."""
        if self.live and self.tx is not None and self.link_down:
            print("gimbal: not connected at exit; nothing restored (it stops by itself without frames)", flush=True)
        elif self.live and self.tx is not None:
            try:
                self.stop_motion(roll_flag=True)
                if self.changed_speed:
                    for pid, v in self.orig_speed.items():
                        ok = self.set_param(pid, v)
                        print(f"gimbal: restoring joystick speed ({SPEED_PARAMS[pid]}) to {v}: {'ok' if ok else 'NOT CONFIRMED'}")
                if not self.cfg.keep_mode and self.orig_mode is not None:
                    ok = self.set_mode(EXIT_MODE)
                    print(f"gimbal: follow mode -> {EXIT_MODE} ({MODES[EXIT_MODE]}), was {self.orig_mode} "
                          f"({MODES.get(self.orig_mode, '?')}) before: {'ok' if ok else 'NOT CONFIRMED'}")
                self.rx.StopNotify()
            except dbus.DBusException as e:
                print("gimbal: cleanup error:", e)
        self.emit(kind="gimbal_end", peak=self.peak)

    # ---- one control tick ---------------------------------------------------------------------
    def shape(self, raw):
        """0..255 stick value -> -1..1 with a dead zone and a gentle curve for fine control near centre."""
        d = max(-1.0, min(1.0, (raw - 127) / 127.0))     # raw 255 is 1.008 of the half-range; clamp
        if abs(d) < self.cfg.deadzone:
            return 0.0
        return math.copysign(((abs(d) - self.cfg.deadzone) / (1 - self.cfg.deadzone)) ** 1.5, d)

    def tick(self, stick_x, stick_y, l2, r2, enabled=True):
        """Decide and send this tick's frame. stick_x/stick_y are raw 0-255; `enabled` gates all motion (dead-man)."""
        cfg, rc, now = self.cfg, self.recentre, time.time()
        sx, sy = self.shape(stick_x), self.shape(stick_y)
        course = round(sx * cfg.max) if enabled else 0
        pitch = round((sy if cfg.invert_pitch else -sy) * cfg.max) if enabled else 0
        roll_dir = ((1 if l2 else 0) - (1 if r2 else 0)) if enabled else 0        # +1 = roll left

        # L2 + R2 together: recentre the roll. It is latched, so it finishes even if the buttons are let go one after
        # the other; until BOTH are up, a single leftover button is ignored rather than becoming a roll command in
        # the wrong direction.
        if not (l2 or r2):
            rc["lock"] = False
        if l2 and r2 and enabled and not rc["lock"]:
            rc.update(active=True, lock=True, t0=now, sign0=0)
            self.emit(kind="recentre", event="start", roll=(self.pose or {}).get("roll_deg"))
        if rc["lock"]:
            roll_dir = 0
        if rc["active"]:
            lead = max(2.0, RECENTRE_LEAD70 * cfg.roll_speed / 70.0)
            p, why = self.pose, None
            if now - rc["t0"] > RECENTRE_TIMEOUT:
                why = "timeout"
            elif p is None:
                why = "preview: no gimbal to measure" if now - rc["t0"] > 1.0 else None
            elif now - self.pose_at > 0.6:
                why = "no fresh telemetry"
            else:
                r = p["roll_deg"]
                if rc["sign0"] == 0:
                    rc["roll0"] = r
                    rc["sign0"] = 1 if r > 0 else -1
                if abs(r) <= lead and abs(rc["roll0"]) <= lead:
                    why = f"already within {lead:.0f} deg of 0 (roll {r:+.0f})"
                elif abs(r) <= lead:
                    why = f"stopped sending at roll {r:+.0f}"
                elif r * rc["sign0"] < 0:
                    why = f"crossed 0 (roll {r:+.0f})"
                else:
                    roll_dir = 1 if r > 0 else -1                                 # +course = roll left = angle decreases
            if why:
                rc["active"], self.roll_tail = False, ROLL_TAIL
                self.note, self.note_until = f"recentre: {why}", now + 4.0
                self.emit(kind="recentre", event="done", why=why, roll=(p or {}).get("roll_deg"))

        return self._output(course, pitch, roll_dir, "recentre" if rc["active"] else "roll")

    def _output(self, course, pitch, roll_dir, roll_label="roll", move_label="move"):
        """Send this tick's frame for the given velocities, with the app's stop sequence after the last input."""
        cfg = self.cfg
        if roll_dir:
            frame, label = joystick(roll_dir * cfg.roll_speed, pitch, True), roll_label
            self.hang, self.roll_tail = HANG_FRAMES, ROLL_TAIL
        elif self.roll_tail > 0:
            frame, label, self.roll_tail = joystick(0, 0, True), "roll-stop", self.roll_tail - 1
        elif course or pitch:
            frame, label, self.hang = joystick(course, pitch, False), move_label, HANG_FRAMES
        elif self.hang > 0:
            frame, label, self.hang = joystick(0, 0, False), "zero", self.hang - 1
        else:
            frame, label = None, "idle"
        self.peak["course"] = max(self.peak["course"], abs(course))
        self.peak["pitch"] = max(self.peak["pitch"], abs(pitch))
        self.peak["roll"] = max(self.peak["roll"], abs(roll_dir))
        if frame is not None:
            self.send(frame, label)
        sent_course = 0 if roll_dir or self.roll_tail else course
        if not self.live and self.simulate:
            self._simulate(sent_course, pitch, roll_dir)
        if label != self.label:
            self.emit(kind="state", label=label, course=course, pitch=pitch, roll_dir=roll_dir)
        self.label, self.course, self.pitch, self.roll_dir = label, course, pitch, roll_dir
        return label

    # ---- closed loop on the telemetry: point at an absolute yaw / pitch -------------------------------------------
    def aim(self, yaw, pitch, label="aim", yaw_rate=0):
        """One tick of driving the gimbal towards (yaw, pitch) in degrees, in the telemetry's own frame.

        There is no usable "go to angle" for a moving target (cmd 93 plans one move and ignores roll), so this is a
        loop on the joystick velocity with the global speed curve (curve_speed) plus the target's own speed, and a
        stop / restart hysteresis per axis. See the constants above for where every number comes from.

        Yaw takes the short way round. `pitch=None` leaves pitch alone; `yaw=None` sends `yaw_rate` (a raw joystick
        value) instead, for a remote that can measure pitch but not heading. Returns the (yaw, pitch) error, or None
        without fresh telemetry (then it sends the stop sequence).
        """
        p = self.pose
        if p is None or time.time() - self.pose_at > 0.6:
            self.aim_target, self.aim_error = (yaw, pitch), None
            self._output(0, 0, 0)
            return None
        self._observe()
        errors = ((yaw - p["yaw_deg"] + 180.0) % 360.0 - 180.0 if yaw is not None else 0.0,
                  pitch - p["pitch_deg"] if pitch is not None else 0.0)
        tv = self._target_velocity(yaw, pitch)
        cmds = []
        for i, (axis, e, target) in enumerate((("yaw", errors[0], yaw), ("pitch", errors[1], pitch))):
            if target is None:
                self._moving[i] = False
                cmds.append(0)
                continue
            follow = abs(tv[i]) >= MIN_SPEED                      # the target itself moves faster than the slowest move
            if abs(e) > AIM_START:
                self._moving[i] = True
            elif abs(e) < AIM_STOP and not follow:
                self._moving[i] = False
            if not (self._moving[i] or follow):
                cmds.append(0)
                continue
            v = tv[i] + math.copysign(min(self.max_speed, AIM_GAIN * abs(e)), e)
            v = max(-self.max_speed * 1.2, min(self.max_speed * 1.2, v))   # a little headroom to catch up with a pan
            if abs(v) < MIN_SPEED:
                v = math.copysign(MIN_SPEED, v if v else e)
            u = v / (DEG_PER_UNIT[axis] * self.plant_scale)
            u = math.copysign(max(MIN_CMD[axis], min(self.cfg.max, abs(u))), u)
            cmds.append(int(round(u)))
        course = cmds[0] if yaw is not None else max(-self.cfg.max, min(self.cfg.max, int(yaw_rate)))
        self.aim_target, self.aim_error = (yaw, pitch), errors
        self._output(course, cmds[1], 0, move_label=label)
        return errors

    def drive(self, yaw_speed, pitch_speed, label="stick"):
        """Open loop: move at these deg/s (yaw right +, pitch up +), converted with the measured speed per command unit.
        Anything non-zero moves at least at the slowest speed the gimbal has (MIN_CMD); zero on both = stop sequence."""
        cmds = []
        for axis, v in (("yaw", yaw_speed), ("pitch", pitch_speed)):
            if not v:
                cmds.append(0)
                continue
            u = v / (DEG_PER_UNIT[axis] * self.plant_scale)
            cmds.append(int(round(math.copysign(max(MIN_CMD[axis], min(self.cfg.max, abs(u))), u))))
        self._moving = [False, False]
        self.aim_target, self.aim_error = None, None
        return self._output(cmds[0], cmds[1], 0, move_label=label)

    def _observe(self):
        """Speed measured from the telemetry (0.4 s apart at least: pitch comes in whole degrees), and a sample of
        (error, speed) for the app's speed-curve view."""
        p = self.pose
        prev = self._obs_prev
        if prev is None or self.pose_at - prev[0] > 1.5:
            self._obs_prev = (self.pose_at, p["yaw_deg"], p["pitch_deg"])
            return
        dt = self.pose_at - prev[0]
        if dt < 0.4:
            return
        self._meas_v = [((p["yaw_deg"] - prev[1] + 180.0) % 360.0 - 180.0) / dt, (p["pitch_deg"] - prev[2]) / dt]
        self._obs_prev = (self.pose_at, p["yaw_deg"], p["pitch_deg"])
        if self.aim_error:
            for i in range(2):
                if self.aim_target[i] is not None:
                    self.samples.append((i, abs(self.aim_error[i]), abs(self._meas_v[i])))

    def _target_velocity(self, yaw, pitch):
        """Smoothed deg/s of the aim target; 0 for a fixed target, reset when it jumps (a new go-to, a re-sync)."""
        now = time.time()
        prev, self._tgt_prev = self._tgt_prev, (now, yaw, pitch)
        if prev is None or not 0 < now - prev[0] < 0.2:
            self._tgt_v = [0.0, 0.0]
            return self._tgt_v
        dt = now - prev[0]
        for i, (a, b) in enumerate(((prev[1], yaw), (prev[2], pitch))):
            if a is None or b is None:
                self._tgt_v[i] = 0.0
                continue
            d = (b - a + 180.0) % 360.0 - 180.0 if i == 0 else b - a
            if abs(d) > 10.0:                                    # a jump, not motion
                self._tgt_v[i] = 0.0
                continue
            self._tgt_v[i] += (d / dt - self._tgt_v[i]) * min(1.0, dt / TARGET_V_SMOOTH)
        return self._tgt_v

    def _simulate(self, course, pitch, roll_dir):
        """Preview: a pretend gimbal with the measured behaviour (see DEG_PER_UNIT): no motion below the minimum
        command, speed linear above it, a 0.3 s delay and a short velocity lag (together the ~0.4 s coast after zeros),
        8 Hz telemetry and whole-degree pitch. Tests can make it worse: `sim_gain` (x the speed), `sim_delay` (s),
        `sim_dead` (extra dead band, units)."""
        now = time.time()
        if self._sim is None:
            self._sim = {"t": now, "v": [0.0, 0.0], "pos": [0.0, 0.0], "roll": 0.0, "hist": [], "tel": 0.0}
            self.pose = {"yaw_deg": 0.0, "pitch_deg": 0.0, "roll_deg": 0.0, "follow_mode": self.sim_mode}
        s = self._sim
        dt, s["t"] = min(0.1, now - s["t"]), now
        s["hist"].append((now, course, pitch))
        while len(s["hist"]) > 1 and s["hist"][1][0] <= now - getattr(self, "sim_delay", 0.3):
            s["hist"].pop(0)
        _, c, pc = s["hist"][0]
        for i, (axis, u) in enumerate((("yaw", c), ("pitch", pc))):
            dead = MIN_CMD[axis] - 2 + getattr(self, "sim_dead", 0)
            want = DEG_PER_UNIT[axis] * getattr(self, "sim_gain", 1.0) * u if abs(u) > dead else 0.0
            s["v"][i] += (want - s["v"][i]) * min(1.0, dt / 0.12)
            s["pos"][i] += s["v"][i] * dt
        s["pos"][1] = max(-90.0, min(88.0, s["pos"][1]))
        s["roll"] = max(-25.0, min(25.0, s["roll"] - roll_dir * 25.0 * dt))
        if now - s["tel"] >= 0.12:                                        # the gimbal reports at ~8 Hz
            s["tel"] = now
            self.pose = {"yaw_deg": (s["pos"][0] + 180.0) % 360.0 - 180.0, "pitch_deg": float(round(s["pos"][1])),
                         "roll_deg": s["roll"], "follow_mode": self.sim_mode}
            self.pose_at = now

    def log_pose(self):
        p = self.pose
        if p:
            self.emit(kind="pose", yaw=p["yaw_deg"], roll=p["roll_deg"], pitch=p["pitch_deg"], mode=p["follow_mode"],
                      course=self.course, pitch_cmd=self.pitch, roll_dir=self.roll_dir)

    def status(self):
        """One-line description of the gimbal's current command and pose."""
        p = self.pose
        pose = (f"yaw {p['yaw_deg']:+6.1f} roll {p['roll_deg']:+6.1f} pitch {p['pitch_deg']:+6.1f} "
                f"mode {p['follow_mode']}") if p else "pose --"
        roll_txt = {1: "roll LEFT ", -1: "roll RIGHT", 0: "          "}[self.roll_dir]
        extra = f" [{self.note}]" if time.time() < self.note_until else ""
        return f"{self.label:<9} yaw {self.course:+4d} pitch {self.pitch:+4d} {roll_txt} | {pose}{extra}"
