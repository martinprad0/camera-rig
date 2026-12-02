#!/usr/bin/env python3
"""A Wii Remote (+ Motion Plus) drives the SCORP Mini 3 Pro gimbal and the Sony ZV-E10, with a window showing the
camera's liveview and what every control is doing.

    B (hold)              gimbal FOLLOWS the remote: it points where the remote points (yaw + pitch)
    HOME                  SYNC: the remote's current direction becomes the gimbal's current direction
    1 / 2  (hold 3 s)     STORE the gimbal's current angle in slot 1 / 2 (the remote buzzes)
    1 / 2  (press)        GO TO the angle stored in slot 1 / 2 (nothing stored: nothing happens)
    1 + 2  (hold 2 s)     HOME: roll back to 0, then yaw 0 / pitch 0 (B cancels)
    NUNCHUK STICK         move the gimbal (cancels a go-to); while B follows, it shifts where the remote points

    D-PAD UP / DOWN       camera zoom tele / wide while held
    D-PAD LEFT / RIGHT    select a camera setting (ISO, shutter, aperture, EV, white balance, ... across 5 menu pages)
    + / -                 step the selected setting up / down
    NUNCHUK C / Z         next / previous camera menu page (Exposure, Color, Focus & drive, Movie, Mode)
    NUNCHUK C + Z         live feed on / off (off saves the camera's battery; remembered, also across reconnects)
    A                     record start/stop in Movie or S&Q; take a picture in a stills mode

    python3 wiimote_remote.py              # live: gimbal over Bluetooth, camera over Wi-Fi Direct
    python3 wiimote_remote.py --preview    # PREVIEW: reads the remote, drives a simulated gimbal, connects to nothing

The remote points with its IR end, held like a TV remote. Without a Motion Plus it can only measure pitch and roll
(gravity says nothing about heading): B then follows pitch and turns the gimbal by TILTING the remote sideways, like
a steering wheel. With a Motion Plus it follows heading too. Roll is never followed: the gimbal keeps the horizon.

Follow is GLOBAL (the default: after a sync, the remote's direction is the gimbal's, until the remote's yaw drifts;
Home re-syncs) or LOCAL (Settings tab: every B press re-syncs, so the gimbal moves by as much as the remote turns
from where it was when B went down, and yaw drift never piles up between presses).

Calibrate once per remote (`python3 tools/wiimote_check.py --calibrate`, or the Calibrate button in the window).

Requirements are the unified remote's (docs/02-unified-remote.md): host python3, gimbal connected in Bluetooth
(`bluetoothctl connect XX:XX:XX:XX:XX:XX`), camera on with PC Remote over Wi-Fi Direct and this PC on its network,
and the Wii Remote paired (it shows up as "Nintendo RVL-CNT-01"). If the camera's Wi-Fi drops, the camera is reconnected
by itself: this PC rejoins the camera's network from its saved NetworkManager profile (common/camera_wifi.py) and a new
camera session starts; the gimbal carries on meanwhile (--no-wifi-join leaves the network alone). What a live run changes on each device and restores is
also the same (LOCK, mode 0, on exit; the joystick speed set to 45 on the gimbal; camera settings you change stay
changed), except the follow mode while running: the Settings tab's GIMBAL MODE, Lock by default.
"""
import argparse
import array
import colorsys
import json
import math
import os
import signal
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "gimbal"))
sys.path.insert(0, os.path.join(HERE, "sony"))
from common.hostexec import ensure_dbus                                   # noqa: E402
ensure_dbus(__file__)
import gi                                                                 # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, Gio, GLib, Graphene, Gtk                   # noqa: E402
import cairo                                                              # noqa: E402
import gimbal_control as gc                                               # noqa: E402
from common.frame_stats import analyse, HUE_BINS                          # noqa: E402
from common import lut as luts                                            # noqa: E402
from camera_worker import CameraWorker, detect                            # noqa: E402
from common import camera_wifi                                            # noqa: E402
from common.wiimote import (Wiimote, Calibrator, save_config, BUTTON_NAMES, BTN_A, BTN_B, BTN_HOME, BTN_ONE, BTN_TWO,  # noqa: E402
                            BTN_C, BTN_Z, KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT, KEY_PLUS, KEY_MINUS)

SLOTS = {BTN_ONE: 1, BTN_TWO: 2}
TILT_DEADZONE, TILT_FULL = 8.0, 40.0      # accel-only yaw: degrees of sideways tilt for no / full turn speed
HOME_HOLD = 2.0                           # s: 1 + 2 held together this long = go home (yaw 0, pitch 0, roll 0)
ARRIVED_FOR, GOTO_TIMEOUT = 0.5, 20.0     # a GO TO is done once both axes have stopped (within 1 deg) this long; gives up after
# The camera's settings as menu pages: left / right walk through all of them in this order, C / Z jump a page
CAMERA_PAGES = (("Exposure", ("ISO", "Shutter", "Aperture", "EV")),
                ("Color", ("White balance", "Picture profile", "DRO")),
                ("Focus & drive", ("Focus", "Metering", "Drive")),
                ("Movie", ("Resolution", "Frame rate", "Bitrate")),
                ("Mode", ("Shoot mode", "Zoom mode")))
CAMERA_SETTINGS = tuple(name for _, names in CAMERA_PAGES for name in names)
VIRTUAL = {"Frame rate", "Bitrate"}       # both live in the camera's one "Movie quality" code (e.g. 30p 100M)


def _quality(be, code):
    """(fps, Mbps) of a Movie quality code, from its name ("120p 100M"); None if unknown."""
    try:
        fps, rate = be.fmt("Movie quality", code).split()
        return int(fps.rstrip("p")), int(rate.rstrip("M"))
    except (ValueError, AttributeError):
        return None


def setting_view(name, st, be):
    """How a camera setting looks and what it can be set to, for the menus, the overlay and + / -.

    Returns {"text", "choices": [(label, camera_setting, value)], "index" (of the current value, or None), "rw",
    "relative"}. Frame rate and Bitrate are views of Movie quality: a frame-rate choice keeps the bitrate when that
    combination exists (else the highest for that rate), and the bitrate choices are those of the current rate."""
    if be is None:
        return {"text": "?", "choices": [], "index": None, "rw": False, "relative": False}
    if name in VIRTUAL:
        opts = [c for c in (st.get("Movie quality_options") or []) if _quality(be, c)]
        cur = _quality(be, st.get("Movie quality"))
        view = {"rw": bool(st.get("Movie quality_rw")), "relative": False, "choices": [], "index": None}
        if cur is None:
            view["text"] = "?"
            return view
        if name == "Frame rate":
            for fps in sorted({_quality(be, c)[0] for c in opts}):
                same = [c for c in opts if _quality(be, c)[0] == fps]
                keep = [c for c in same if _quality(be, c)[1] == cur[1]]
                code = keep[0] if keep else max(same, key=lambda c: _quality(be, c)[1])
                view["choices"].append((f"{fps}p", "Movie quality", code))
                if fps == cur[0]:
                    view["index"] = len(view["choices"]) - 1
            view["text"] = f"{cur[0]}p"
        else:
            for code in sorted((c for c in opts if _quality(be, c)[0] == cur[0]), key=lambda c: _quality(be, c)[1]):
                view["choices"].append((f"{_quality(be, code)[1]} Mbps", "Movie quality", code))
                if code == st.get("Movie quality"):
                    view["index"] = len(view["choices"]) - 1
            view["text"] = f"{cur[1]} Mbps"
        return view
    value, relative = st.get(name), bool(st.get(name + "_relative"))
    values = [] if relative else be.order(name, list(st.get(name + "_options") or []))
    return {"text": be.fmt(name, value), "choices": [(be.fmt(name, v), name, v) for v in values],
            "index": values.index(value) if value in values else None,
            "rw": bool(st.get(name + "_rw")), "relative": relative}
SETTING_SIGN = {"Aperture": -1}           # + / - as the user means them vs the camera's step: - = higher f-number
FEED_ROTATIONS = (0, 90, 180, 270)        # degrees clockwise
STICK_SPEED_RANGE = (gc.MIN_SPEED, 22.0)  # deg/s the stick setting can span: the gimbal's slowest and fastest moves


def stick_curve(x, lo, hi):
    """Speed for a stick pushed x (0..1) past its dead zone: lo right away, hi at full push, and a square in between,
    so the first half of the travel stays slow (a quarter of the way up the range) and the rest is for speed."""
    return lo + (hi - lo) * x * x


STICK_DEADZONE = 0.15                     # Nunchuk stick: fraction of travel that does nothing
SETTINGS_DEFAULTS = {"speed": gc.AIM_MAX_SPEED,    # deg/s: the top speed of the global speed curve
                     "follow": "global",           # "global" | "local" (re-sync on every B press)
                     "feed_rotation": 0,           # degrees clockwise: 90 / 270 for a camera mounted vertically
                     "stick_speed": [3.0, 15.0],   # deg/s: Nunchuk stick at a light push / at full push
                     "scopes": True,               # histogram + colour spectrogram over the feed
                     "lut": "off",                 # viewing LUT on the feed: "off" | "auto" | a common/lut.py key
                     "gimbal_mode": 0,             # follow mode while running: 0 LOCK (see GIMBAL_MODES)
                     "liveview": True}             # pull the camera's live feed (off saves its battery: no stream)
# The gimbal's follow modes, as the Settings tab offers them. Home still levels the roll in any of them: it switches to
# mode 4 for that step (the only mode with roll control) and back.
GIMBAL_MODES = ((0, "Lock", "the gimbal holds its direction whatever the handle does"),
                (4, "Lock + roll", "lock, and the roll axis can be driven (the mode this app used to run in)"),
                (1, "Pan follow", "yaw follows the handle, pitch and roll are held"),
                (2, "Pan + tilt follow", "yaw and pitch follow the handle, roll is held"),
                (3, "3-axis follow", "all three axes follow the handle"))


def mode_name(mode):
    return next((name for m, name, _ in GIMBAL_MODES if m == mode), f"mode {mode}")


def wrap(a):
    return (a + 180.0) % 360.0 - 180.0


class Remote:
    """The control logic, with no GUI in it: remote in, gimbal and camera out. `tick()` every gc.TICK seconds."""

    def __init__(self, args, wm, gimbal, emit):
        self.args, self.wm, self.gimbal, self.emit = args, wm, gimbal, emit
        self.worker = None               # set when the camera is up (it connects in the background)
        self.gimbal_ok = gimbal is not None
        self.mode = "idle"               # idle | follow | stick | goto 1 | goto 2 | goto home
        self.follow_on = False           # --b-toggle only
        self.offset = None               # (yaw, pitch) added to the remote's angles to get the gimbal's; None = not synced
        self.target = None               # smoothed (yaw or None, pitch) the gimbal is being driven to
        self.presets = {1: None, 2: None}
        self.hold = {}                   # slot button -> [t_pressed, stored]
        self.goto = None                 # {"slot": 1 | 2 | "home", "target": (yaw, pitch), "t0", "ok_since", "phase"}
        self.combo_t = None              # when 1 and 2 both became held (go home after HOME_HOLD)
        self._cz_selected = None         # the camera setting selected before a C or Z press (C + Z restores it)
        self._cz_done = False            # this C + Z press has toggled the feed already
        self.combo_done = False
        self.selected = 0
        self.zoom_dir = 0
        self.calibrator = None
        self.messages = []               # (time, text), newest last, for the window
        self.intent = ""                 # preview: what the camera would have been told
        saved = wm.config.get("settings", {})          # the Settings tab; kept in the same file as the calibration
        self.settings = {k: json.loads(json.dumps(saved.get(k, v))) for k, v in SETTINGS_DEFAULTS.items()}   # copies
        self._save_pending = False
        self._camera_note = ""
        self._camera_rec = None
        self.on_settings = []            # callbacks after any settings change (the Settings views redraw)
        self._mode_applied = getattr(args, "run_mode", None)   # the follow mode start() set (or None: preview)
        self._mode_borrowed = False      # home switched to mode 4 for its roll step and must switch back
        self._t = time.time()

    # ---- settings -----------------------------------------------------------------------------
    def apply_settings(self, save=False):
        st, g = self.settings, self.gimbal
        if g is not None:
            g.max_speed = float(st["speed"])
            if not self.args.keep_mode and st["gimbal_mode"] != self._mode_applied and not self._mode_borrowed:
                self._mode_applied = st["gimbal_mode"]
                g.request_mode(st["gimbal_mode"])
        for fn in self.on_settings:
            fn()
        if save and not self._save_pending:                    # a slider drag changes this many times a second:
            self._save_pending = True                          # write the file once it settles
            GLib.timeout_add(500, self._save_settings)

    def _save_settings(self):
        self._save_pending = False
        self.wm.config["settings"] = dict(self.settings)
        save_config(self.wm.config)
        self.emit(kind="settings", **self.settings)
        return False

    # ---- helpers ------------------------------------------------------------------------------
    def say(self, text):
        self.messages.append((time.time(), text))
        del self.messages[:-6]
        self.emit(kind="msg", text=text)

    @property
    def pose(self):
        g = self.gimbal
        if g is None or g.pose is None or time.time() - g.pose_at > 1.5:
            return None
        return g.pose

    @property
    def remote_angles(self):
        o = self.wm.orient
        return (o.yaw if o.has_yaw else None), o.pitch

    def sync(self, quiet=False):
        p, (wy, wp) = self.pose, self.remote_angles
        if p is None:
            if time.time() - getattr(self, "_nosync_at", 0.0) > 2.0:   # B held retries every tick: say it once
                self._nosync_at = time.time()
                self.say("sync: no gimbal position to sync to")
            return False
        self.offset = (wrap(p["yaw_deg"] - wy) if wy is not None else 0.0, p["pitch_deg"] - wp)
        self.target = None
        if not quiet:
            self.wm.rumble(80)
            self.say(f"synced: remote -> gimbal yaw {p['yaw_deg']:+.1f} pitch {p['pitch_deg']:+.1f}")
        self.emit(kind="sync", yaw=p["yaw_deg"], pitch=p["pitch_deg"], remote_yaw=wy, remote_pitch=wp)
        return True

    def store(self, slot):
        p = self.pose
        if p is None:
            self.say(f"slot {slot}: no gimbal position to store")
            return
        self.presets[slot] = (p["yaw_deg"], p["pitch_deg"])
        self.wm.rumble(350)
        self.say(f"slot {slot} stored: yaw {p['yaw_deg']:+.1f} pitch {p['pitch_deg']:+.1f}")
        self.emit(kind="store", slot=slot, yaw=p["yaw_deg"], pitch=p["pitch_deg"])

    def start_goto(self, slot):
        if self.presets[slot] is None:
            return                                           # nothing stored: do nothing, as asked
        self.goto = {"slot": slot, "target": self.presets[slot], "t0": time.time(), "ok_since": None, "phase": "aim"}
        self.say(f"going to slot {slot}")
        self.emit(kind="goto", slot=slot, target=self.presets[slot])

    def start_home(self):
        """Back to yaw 0, pitch 0, roll 0. Roll first: it shares the joystick frame's `course` field with yaw, so the
        two cannot be driven together; the roll recentre (L2 + R2 on the PS2 pad) lands within a few degrees of 0."""
        self.goto = {"slot": "home", "target": (0.0, 0.0), "t0": time.time(), "ok_since": None, "phase": "roll"}
        self.wm.rumble(350)
        self.say("going home: roll 0, then yaw 0 / pitch 0")
        self.emit(kind="goto", slot="home", target=[0.0, 0.0])

    @property
    def local(self):
        return self.settings["follow"] == "local"

    @property
    def stick(self):
        """Nunchuk stick past its dead zone, (x right, y up), each -1..1: 0 = at the dead zone's edge, 1 = full."""
        out = []
        for d in self.wm.stick:
            d = max(-1.0, min(1.0, d))
            out.append(0.0 if abs(d) < STICK_DEADZONE else math.copysign((abs(d) - STICK_DEADZONE) / (1 - STICK_DEADZONE), d))
        return tuple(out)

    @property
    def stick_speed(self):
        """The stick as gimbal speeds, deg/s (yaw right +, pitch up +): like walking in a game, a light push creeps at
        the low speed, and the speed climbs along stick_curve to the high one at full push."""
        lo, hi = self.settings["stick_speed"]
        return tuple(math.copysign(stick_curve(abs(x), lo, hi), x) if x else 0.0 for x in self.stick)

    @property
    def setting(self):
        return CAMERA_SETTINGS[self.selected]

    @property
    def page(self):
        """(index, title, names) of the menu page holding the selected setting."""
        for i, (title, names) in enumerate(CAMERA_PAGES):
            if self.setting in names:
                return i, title, names

    def set_liveview(self, on):
        """Live feed on / off. Off, the camera stops streaming (~1 MB/s over its Wi-Fi), the main cost of this app to its
        battery; settings, zoom and record keep working. Saved, and given to every new camera session."""
        on = bool(on)
        if on == self.settings["liveview"] and (not self.worker or self.worker.liveview == on):
            return
        self.settings["liveview"] = on
        if self.worker:
            self.worker.liveview = on
            self.worker._lv_fail = 0
        self.wm.rumble(80 if on else 200)
        self.say("live feed ON" if on else "live feed OFF (saves the camera's battery)")
        self.apply_settings(save=True)

    def jump_page(self, step):
        i = (self.page[0] + step) % len(CAMERA_PAGES)
        self.selected = CAMERA_SETTINGS.index(CAMERA_PAGES[i][1][0])

    def bump(self, name, step):
        """+1 / -1 on a camera setting, as the user sees it. Aperture is inverted: - raises the f-number (a smaller
        opening), + lowers it; the camera's own step control counts the other way (+1 stops down). Frame rate and
        Bitrate step through their views of Movie quality."""
        if name not in VIRTUAL:
            self.camera("bump", name, step * SETTING_SIGN.get(name, 1))
            return
        w = self.worker
        if not w:
            return
        with w.lock:
            st = dict(w.state)
        view = setting_view(name, st, w.backend)
        if not view["rw"] or view["index"] is None:
            w.state["note"] = f"{name} cannot be changed right now"
            return
        j = max(0, min(len(view["choices"]) - 1, view["index"] + step))
        if j == view["index"]:
            w.state["note"] = f"{name} at limit ({view['text']})"
            return
        _, real, value = view["choices"][j]
        w.set_value(real, value)

    def shoot(self):
        """A: record / photo. While a start or stop is still on its way the camera ignores another press, and a
        queued one would toggle again afterwards, so it is dropped here."""
        if self.worker and getattr(self.worker, "rec_busy", False):
            self.say("A ignored: the camera is still starting / stopping the recording")
            return
        self.camera("post", "shoot", coalesce_key="shoot")

    def camera(self, action, *a, **kw):
        if self.worker:
            getattr(self.worker, action)(*a, **kw)

    # ---- one tick -----------------------------------------------------------------------------
    def tick(self):
        now = time.time()
        dt, self._t = now - self._t, now
        if self.gimbal is not None:
            if self._mode_borrowed and (self.goto is None or self.goto["phase"] != "roll"):
                self._mode_borrowed = False                  # home's roll step is over (or cancelled): mode back
                self._mode_applied = self.settings["gimbal_mode"]
                self.gimbal.request_mode(self._mode_applied)
            self.gimbal.service_link()                       # a Bluetooth drop: reconnect, never quit
            self.gimbal.service_mode()
        was_connected = self.wm.connected
        edges = self.wm.poll()
        if was_connected != self.wm.connected:
            self.say("Wii Remote connected" if self.wm.connected else "Wii Remote LOST: stopping")
            self.follow_on = False
        if self.calibrator is not None:
            edges = []                                       # the remote is being turned about: ignore its buttons
            if self.calibrator.done or self.calibrator.cancelled:
                if self.calibrator.done:
                    self.say(self.calibrator.result)
                self.calibrator, self.offset = None, None
        for code, val in edges:
            self.on_button(code, val, now)
        held = self.wm.held if self.calibrator is None else set()
        if not (BTN_C in held and BTN_Z in held):          # C + Z let go: the next press of both toggles again
            self._cz_done = False
            if BTN_C not in held and BTN_Z not in held:
                self._cz_selected = None                   # no page jump to undo (both edges can come in one poll)

        # 1 + 2 held together: cancel what each would do alone, and after HOME_HOLD go home
        if BTN_ONE in held and BTN_TWO in held:
            for h in self.hold.values():
                h[1] = True                                  # no store, and no go-to on release
            self.combo_t = self.combo_t or now
            if not self.combo_done and now - self.combo_t >= HOME_HOLD:
                self.combo_done = True
                if self.gimbal_ok:
                    self.start_home()
        elif BTN_ONE not in held and BTN_TWO not in held:
            self.combo_t, self.combo_done = None, False

        # 1 / 2 held for --hold seconds: store (once per press)
        for code, h in self.hold.items():
            if not h[1] and now - h[0] >= self.args.hold:
                h[1] = True
                self.store(SLOTS[code])

        # what the camera said about the last thing it was asked (a write, a limit, an error): into the events
        if self.worker:
            rec = self.worker.state.get("rec")               # every recording change, including the camera's own
            if rec != self._camera_rec:
                if self._camera_rec is not None or rec:
                    self.emit(kind="rec", value=rec)
                    self.say(f"camera: recording state {rec} ({'recording' if rec == 1 else 'idle' if rec == 0 else '?'})")
                self._camera_rec = rec
            note = self.worker.state.get("note", "")
            if note != self._camera_note:
                self._camera_note = note
                if note and not note.startswith(("connected", "ready")) and "queued" not in note:   # the overlay shows those
                    self.say(f"camera: {note}")

        # camera zoom follows the d-pad's up / down while held
        want = 1 if KEY_UP in held and KEY_DOWN not in held else (-1 if KEY_DOWN in held and KEY_UP not in held else 0)
        if want != self.zoom_dir:
            self.zoom_dir = want
            self.camera("post", "zoom", want, coalesce_key="zoom")
            self.intent = {1: "zoom TELE", -1: "zoom WIDE", 0: "zoom stop"}[want]

        # gimbal
        following = self.wm.connected and (self.follow_on if self.args.b_toggle else BTN_B in held)
        self.wm.hold_bias = following                          # a slow pan must not be re-zeroed away as gyro drift
        if following and self.mode != "follow":
            self.goto = None
            if (self.offset is None or self.local) and not self.sync(quiet=True):
                following = False
            else:
                self.say("follow ON" + (" (local: re-centred here)" if self.local else ""))
        elif not following and self.mode == "follow":
            self.say("follow off")
            self.target = None
        sx, sy = self.stick if self.calibrator is None else (0.0, 0.0)
        if not following and (sx or sy) and self.goto:
            self.say(f"go to {self.goto['slot']} cancelled by the stick")
            self.goto = None
        if not self.gimbal_ok:
            self.mode = "follow" if following else "stick" if sx or sy else "idle"
            return
        if following:
            self.mode = "follow"
            self._follow(dt, sx, sy)
        elif sx or sy:
            self.mode = "stick"
            self.gimbal.drive(*self.stick_speed)
        elif self.goto:
            self.mode = f"goto {self.goto['slot']}"                    # "goto 1", "goto 2", "goto home"
            self._goto(now)
        else:
            self.mode = "idle"
            self.gimbal.tick(127, 127, False, False)             # centred stick: the stop sequence, then silence
        if self.gimbal.pose_at != getattr(self, "_logged_pose_at", None):   # every new telemetry sample, for tuning
            self._logged_pose_at = self.gimbal.pose_at
            self.gimbal.log_pose()
            if self.mode != "idle" and self.gimbal.aim_error:
                self.emit(kind="aim", mode=self.mode, target=self.gimbal.aim_target, error=self.gimbal.aim_error)

    def on_button(self, code, val, now):
        if val == 1:
            self.emit(kind="button", button=BUTTON_NAMES.get(code, code))
        if val == 1 and code == BTN_B and self.args.b_toggle:
            self.follow_on = not self.follow_on
        elif val == 1 and code == BTN_HOME:
            self.sync()
        elif val == 1 and code == BTN_A:
            self.shoot()
            self.intent = "shoot (record or photo, by shoot mode)"
            if not self.worker:
                self.say("A: no camera")
        elif val == 1 and code in (KEY_LEFT, KEY_RIGHT):
            self.selected = (self.selected + (1 if code == KEY_RIGHT else -1)) % len(CAMERA_SETTINGS)
        elif val == 1 and code in (BTN_C, BTN_Z):
            other = BTN_Z if code == BTN_C else BTN_C
            if other in self.wm.held:                        # C + Z together: live feed on / off
                # Once per press: both edges often arrive in one poll, each already seeing the other held, which
                # toggled twice (off and back on in the same ms, 2026-10-04). Re-armed when C or Z is let go (tick).
                if not self._cz_done:
                    self._cz_done = True
                    if self._cz_selected is not None:
                        self.selected = self._cz_selected    # undo the first button's page jump
                    self.set_liveview(not self.settings["liveview"])
            else:
                self._cz_selected = self.selected
                self.jump_page(1 if code == BTN_C else -1)
        elif val == 1 and code in (KEY_PLUS, KEY_MINUS):
            step = 1 if code == KEY_PLUS else -1
            self.bump(self.setting, step)
            self.intent = f"{self.setting} {'+' if step > 0 else '-'}1 step"
        elif code in SLOTS:
            if val == 1:
                self.hold[code] = [now, False]
            else:
                h = self.hold.pop(code, None)
                if h and not h[1]:
                    self.start_goto(SLOTS[code])

    def _follow(self, dt, sx=0.0, sy=0.0):
        wy, wp = self.remote_angles
        if sx or sy:                                             # the stick moves the whole frame the remote points in
            oy, op = self.offset
            vx, vy = self.stick_speed
            op = max(-89.0 - wp, min(88.0 - wp, op + vy * dt))
            self.offset = (wrap(oy + vx * dt) if wy is not None else oy, op)
        oy, op = self.offset
        want_pitch = max(-89.0, min(88.0, wp + op))
        want_yaw = wrap(wy + oy) if wy is not None else None
        # smooth the target a little: the remote shakes in a hand, the gimbal should not
        k = min(1.0, dt / self.args.smooth) if self.args.smooth > 0 else 1.0
        if self.target is None or (want_yaw is None) != (self.target[0] is None):
            self.target = (want_yaw, want_pitch)
        else:
            ty, tp = self.target
            ty = wrap(ty + k * wrap(want_yaw - ty)) if want_yaw is not None else None
            self.target = (ty, tp + k * (want_pitch - tp))
        yaw_rate = 0
        if want_yaw is None:                                     # no heading: sideways tilt steers the yaw
            r = self.wm.orient.roll
            if abs(r) > TILT_DEADZONE:
                x = min(1.0, (abs(r) - TILT_DEADZONE) / (TILT_FULL - TILT_DEADZONE))
                yaw_rate = math.copysign(self.args.max * x ** 1.5, r)
            if sx:                                               # the stick steers too, and wins over the tilt
                u = self.stick_speed[0] / (gc.DEG_PER_UNIT["yaw"] * self.gimbal.plant_scale)
                yaw_rate = math.copysign(max(gc.MIN_CMD["yaw"], abs(u)), u)
        self.gimbal.aim(self.target[0], self.target[1], label="follow", yaw_rate=yaw_rate)

    def _goto(self, now):
        g = self.goto
        name = f"slot {g['slot']}" if g["slot"] != "home" else "home"
        if g["phase"] == "roll":
            gm = self.gimbal
            if gm.pose and gm.pose["follow_mode"] != gc.ROLL_MODE and not self.args.keep_mode:
                if gm.mode_want is None:                     # roll only moves in mode 4: borrow it for this step
                    if g.get("mode_asked"):
                        self.say("home: the gimbal would not switch to mode 4, so the roll is left as it is")
                        g["phase"] = "aim"
                    else:
                        g["mode_asked"], self._mode_borrowed = True, True
                        gm.request_mode(gc.ROLL_MODE)
                return
            # the gimbal's own roll recentre, latched by "both roll buttons held"; pitch and yaw are held still
            self.gimbal.tick(127, 127, True, True)
            if not self.gimbal.recentre["active"]:
                g["phase"] = "aim"
                self.gimbal.tick(127, 127, False, False)           # release the latch
            return
        yaw, pitch = g["target"]
        err = self.gimbal.aim(yaw, pitch, label=f"goto{g['slot']}")
        if err is not None and self.gimbal.course == 0 and self.gimbal.pitch == 0:     # both stopped: within 1 deg
            g["ok_since"] = g["ok_since"] or now
            if now - g["ok_since"] >= ARRIVED_FOR:
                self.say(f"at {name}")
                self.goto = None
        else:
            g["ok_since"] = None
        if self.goto and now - g["t0"] > GOTO_TIMEOUT + (6.0 if g["slot"] == "home" else 0.0):
            self.say(f"{name}: gave up after {GOTO_TIMEOUT:.0f} s")
            self.goto = None


# ============================================================================================================
# The window
# ============================================================================================================
CSS = b"""
window.main { background: #111316; color: #e4e7eb; }
.panel { background: #1b1e23; border-radius: 10px; padding: 12px; }
.head { font-weight: 700; font-size: 9pt; letter-spacing: 2px; color: #8b95a5; }
.big { font-size: 15pt; font-weight: 700; }
.mono { font-family: monospace; }
.dim { color: #7c8594; }
.chip { padding: 2px 7px; border-radius: 6px; background: #2a2f37; color: #7c8594; font-family: monospace; font-weight: 700; }
.chip.on { background: #3d8bfd; color: #ffffff; }
.mode { padding: 3px 10px; border-radius: 6px; font-weight: 700; background: #2a2f37; }
.mode.follow { background: #1f9d55; color: #fff; }
.mode.goto { background: #3d8bfd; color: #fff; }
.mode.stick { background: #b8860b; color: #fff; }
togglebutton.seg { padding: 4px 16px; }
.ok { color: #5ad17a; } .warn { color: #f0b429; } .bad { color: #ff6b6b; }
.setting { padding: 5px 12px; border-radius: 7px; background: rgba(20,22,26,0.75); font-weight: 700; font-family: monospace; }
.setting.sel { background: #f0b429; color: #15171a; }
.setting.ro { color: #7c8594; }
.pagechip { padding: 5px 12px; border-radius: 7px; background: #3d8bfd; color: #fff; font-weight: 800; font-size: 9pt; letter-spacing: 1px; }
.menuname.sel { color: #f0b429; font-weight: 700; }
.rec { background: #e03131; color: #fff; padding: 4px 12px; border-radius: 7px; font-weight: 800; }
.shootmode { background: rgba(20,22,26,0.75); padding: 4px 12px; border-radius: 7px; font-weight: 700; }
.feed { background: #000; border-radius: 10px; }
.nofeed { color: #5c6573; font-size: 13pt; }
.msg { font-family: monospace; font-size: 9pt; color: #aab3c0; }
progressbar trough { min-height: 6px; } progressbar progress { min-height: 6px; background: #f0b429; }
levelbar block.filled { background: #3d8bfd; }
"""


def label(text="", css=(), xalign=0.0, **kw):
    if kw.get("wrap"):
        kw.setdefault("max_width_chars", 44)            # a long message must wrap, not widen the side panel
        kw.setdefault("width_chars", 20)
    w = Gtk.Label(label=text, xalign=xalign, **kw)
    for c in css:
        w.add_css_class(c)
    return w


def set_state_class(widget, ok):
    for c in ("ok", "warn", "bad"):
        widget.remove_css_class(c)
    widget.add_css_class({True: "ok", None: "warn", False: "bad"}[ok])


AXIS_COLORS = {0: (0.24, 0.55, 0.99), 1: (0.35, 0.82, 0.48)}     # yaw, pitch


class SpeedCurveView(Gtk.DrawingArea):
    """The global speed curve (gimbal_control.curve_speed): deg/s against the angle to the target, with the stop /
    restart band, and dots of the speed the gimbal was measured moving at, per axis, this session."""
    XMAX, VMAX = 30.0, 26.0
    L, R, T, B = 34, 12, 12, 22

    def __init__(self, ctl):
        super().__init__(content_height=210, hexpand=True)
        self.ctl = ctl
        self.set_draw_func(self._draw)

    def _xy(self, a, v, w, h):
        return (self.L + a / self.XMAX * (w - self.L - self.R),
                self.T + (1 - min(v, self.VMAX) / self.VMAX) * (h - self.T - self.B))

    def _draw(self, area, cr, w, h):
        ctl = self.ctl
        cr.set_source_rgb(0.09, 0.10, 0.12)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        cr.set_font_size(9)
        cr.set_line_width(1)
        for a in range(0, 31, 5):
            x, _ = self._xy(a, 0, w, h)
            cr.set_source_rgb(0.16, 0.18, 0.21)
            cr.move_to(x, self.T)
            cr.line_to(x, h - self.B)
            cr.stroke()
            cr.set_source_rgb(0.45, 0.49, 0.55)
            cr.move_to(x - 6, h - 7)
            cr.show_text(f"{a}°")
        for v in range(0, 26, 5):
            _, y = self._xy(0, v, w, h)
            cr.set_source_rgb(0.16, 0.18, 0.21)
            cr.move_to(self.L, y)
            cr.line_to(w - self.R, y)
            cr.stroke()
            cr.set_source_rgb(0.45, 0.49, 0.55)
            cr.move_to(2, y + 3)
            cr.show_text(f"{v}°/s")
        # the stop band (nothing sent once inside) and the restart band (hysteresis)
        x0, _ = self._xy(0, 0, w, h)
        x1, _ = self._xy(gc.AIM_STOP, 0, w, h)
        x2, _ = self._xy(gc.AIM_START, 0, w, h)
        cr.set_source_rgba(0.88, 0.30, 0.30, 0.25)
        cr.rectangle(x0, self.T, x1 - x0, h - self.T - self.B)
        cr.fill()
        cr.set_source_rgba(0.94, 0.71, 0.16, 0.18)
        cr.rectangle(x1, self.T, x2 - x1, h - self.T - self.B)
        cr.fill()
        # measured dots
        g = ctl.gimbal
        if g is not None:
            for ax, a, v in list(g.samples):
                cr.set_source_rgba(*AXIS_COLORS[ax], 0.5)
                x, y = self._xy(min(a, self.XMAX), v, w, h)
                cr.new_path()
                cr.arc(x, y, 1.8, 0, 2 * math.pi)
                cr.fill()
        # the curve
        vmax = float(ctl.settings["speed"])
        cr.new_path()
        cr.set_source_rgb(1, 1, 1)
        cr.set_line_width(2.5)
        n = 300
        for j in range(n + 1):
            a = j / n * self.XMAX
            x, y = self._xy(a, gc.curve_speed(a, vmax), w, h)
            (cr.line_to if j else cr.move_to)(x, y)
        cr.stroke()
        cr.set_source_rgb(0.55, 0.60, 0.66)
        cr.move_to(x2 + 4, self.T + 11)
        cr.show_text("stop < 1°, restart > 2°")
        for i, name in ((0, "yaw (measured)"), (1, "pitch (measured)")):
            cr.set_source_rgb(*AXIS_COLORS[i])
            cr.move_to(w - self.R - 96, self.T + 11 + 12 * i)
            cr.show_text(name)


class StickSpeedView(Gtk.DrawingArea):
    """The stick's speed setting: one slider with two handles (speed at a light push, speed at full push) and, under
    it, the curve the stick follows between them, with where the stick is right now."""
    L, R, SLIDER_H = 38, 14, 34
    STEP = 0.5

    def __init__(self, ctl):
        super().__init__(content_height=190, hexpand=True)
        self.ctl, self.grab = ctl, None
        self.set_draw_func(self._draw)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._begin)
        drag.connect("drag-update", self._update)
        drag.connect("drag-end", lambda *_a: setattr(self, "grab", None))
        self.add_controller(drag)
        self._x0 = 0.0

    def _sx(self, v, w):
        lo, hi = STICK_SPEED_RANGE
        return self.L + (v - lo) / (hi - lo) * (w - self.L - self.R)

    def _value(self, x, w):
        lo, hi = STICK_SPEED_RANGE
        v = lo + (x - self.L) / (w - self.L - self.R) * (hi - lo)
        v = round(v / self.STEP) * self.STEP
        return max(lo, min(hi, v))

    def _begin(self, gesture, x, y):
        w = self.get_width()
        lo, hi = self.ctl.settings["stick_speed"]
        dl, dh = abs(x - self._sx(lo, w)), abs(x - self._sx(hi, w))
        self.grab = 0 if dl < dh or (dl == dh and x < self._sx(lo, w)) else 1
        self._x0 = x
        self._update(gesture, 0, 0)

    def _update(self, gesture, dx, dy):
        if self.grab is None:
            return
        w = self.get_width()
        v = self._value(self._x0 + dx, w)
        span = list(self.ctl.settings["stick_speed"])
        if self.grab == 0:
            span[0] = min(v, span[1] - self.STEP)
        else:
            span[1] = max(v, span[0] + self.STEP)
        if span != self.ctl.settings["stick_speed"]:
            self.ctl.settings["stick_speed"] = span
            self.ctl.apply_settings(save=True)

    def _draw(self, area, cr, w, h):
        lo, hi = self.ctl.settings["stick_speed"]
        rmin, rmax = STICK_SPEED_RANGE
        cr.set_source_rgb(0.09, 0.10, 0.12)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        cr.set_font_size(9)
        # the slider: a track over the gimbal's whole speed range, the chosen span filled, two handles
        ty = 16
        cr.set_line_width(4)
        cr.set_line_cap(1)
        cr.set_source_rgb(0.20, 0.22, 0.26)
        cr.move_to(self._sx(rmin, w), ty)
        cr.line_to(self._sx(rmax, w), ty)
        cr.stroke()
        cr.set_source_rgb(0.94, 0.71, 0.16)
        cr.move_to(self._sx(lo, w), ty)
        cr.line_to(self._sx(hi, w), ty)
        cr.stroke()
        for v, name in ((lo, "light push"), (hi, "full push")):
            x = self._sx(v, w)
            cr.new_path()
            cr.set_source_rgb(1, 1, 1)
            cr.arc(x, ty, 7, 0, 2 * math.pi)
            cr.fill()
            cr.set_source_rgb(0.85, 0.87, 0.90)
            text = f"{v:g}°/s"
            cr.move_to(max(2, min(w - 40, x - 14)), ty + 20)
            cr.show_text(text)
        # the curve: speed against how far the stick is pushed
        top, bot = self.SLIDER_H + 12, h - 18
        left, right = self.L, w - self.R
        vy = lambda v: bot - (v - 0) / rmax * (bot - top)
        cr.set_line_width(1)
        for v in (0, 5, 10, 15, 20):
            cr.set_source_rgb(0.16, 0.18, 0.21)
            cr.move_to(left, vy(v))
            cr.line_to(right, vy(v))
            cr.stroke()
            cr.set_source_rgb(0.45, 0.49, 0.55)
            cr.move_to(2, vy(v) + 3)
            cr.show_text(f"{v}°/s")
        dz = left + STICK_DEADZONE * (right - left)
        cr.set_source_rgba(0.88, 0.30, 0.30, 0.18)
        cr.rectangle(left, top, dz - left, bot - top)
        cr.fill()
        cr.set_source_rgb(0.45, 0.49, 0.55)
        for frac, text in ((0.0, "centre"), (STICK_DEADZONE, "dead zone"), (1.0, "full")):
            cr.move_to(min(w - 30, left + frac * (right - left) + 2), h - 5)
            cr.show_text(text)
        cr.new_path()
        cr.set_source_rgb(1, 1, 1)
        cr.set_line_width(2.5)
        cr.move_to(left, vy(0))
        cr.line_to(dz, vy(0))
        for j in range(101):
            x = j / 100
            cr.line_to(dz + x * (right - dz), vy(stick_curve(x, lo, hi)))
        cr.stroke()
        # where the stick is now (the larger of its two axes)
        m = max(abs(c) for c in self.ctl.stick)
        if m:
            x = dz + m * (right - dz)
            cr.set_source_rgb(0.94, 0.71, 0.16)
            cr.arc(x, vy(stick_curve(m, lo, hi)), 5, 0, 2 * math.pi)
            cr.fill()


SPECTRO_FRAMES = 120                      # colour spectrogram history, in frames (~20-30 s at the feed's rate)
EV_RANGE = 3.0                            # the exposure meter spans +-3 EV, like the camera's


class Scopes:
    """Picture statistics over time, fed with every new liveview frame (common/frame_stats.py)."""

    def __init__(self):
        self.stats = None
        self.hue_cols = []                    # per frame: HUE_BINS amounts
        self.surface = None                   # the spectrogram as a small image: x = frame, y = hue

    def feed(self, jpeg, linear=None):
        st = analyse(jpeg, linear)
        if st is None:
            return
        self.stats = st
        self.hue_cols.append(st.hue)
        del self.hue_cols[:-SPECTRO_FRAMES]
        self._render()

    def _render(self):
        """Each column one frame, each row one hue (red at the top, round the wheel to red again); the pixel is that
        hue, as bright as the amount of it relative to the most colourful cell in the history."""
        cols, n = self.hue_cols, SPECTRO_FRAMES
        peak = max((max(c) for c in cols), default=0.0) or 1.0
        data = array.array("I", [0xFF0E1013]) * (n * HUE_BINS)
        off = n - len(cols)                   # right-aligned: the newest frame is at the right edge
        for x, col in enumerate(cols):
            for y, amount in enumerate(col):
                if amount <= 0:
                    continue
                v = min(1.0, (amount / peak) ** 0.5)
                r, g, b = colorsys.hsv_to_rgb((y + 0.5) / HUE_BINS, 0.85, v)
                data[y * n + x + off] = 0xFF000000 | int(r * 255) << 16 | int(g * 255) << 8 | int(b * 255)
        self.surface = cairo.ImageSurface.create_for_data(memoryview(data).cast("B"), cairo.FORMAT_ARGB32,
                                                          n, HUE_BINS, n * 4)
        self._keep = data                     # the surface borrows this buffer


class ScopesView(Gtk.DrawingArea):
    """Over a corner of the feed: the RGB + luma histogram (the exposure bar graph) and the colour spectrogram."""
    HIST_H, SPEC_H, PAD = 86, 78, 8

    def __init__(self, scopes):
        super().__init__(content_width=300, content_height=self.HIST_H + self.SPEC_H + 3 * self.PAD + 22,
                         halign=Gtk.Align.END, valign=Gtk.Align.START)
        self.scopes = scopes
        self.set_draw_func(self._draw)

    def _draw(self, area, cr, w, h):
        cr.set_source_rgba(0.06, 0.07, 0.08, 0.78)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        st, pad = self.scopes.stats, self.PAD
        cr.set_font_size(9)
        cr.set_source_rgb(0.62, 0.66, 0.72)
        cr.move_to(pad, pad + 8)
        cr.show_text("EXPOSURE  (luma + R G B)" if st else "EXPOSURE  (no frame yet)")
        x0, y0, hw, hh = pad, pad + 14, w - 2 * pad, self.HIST_H
        cr.set_source_rgb(0.16, 0.18, 0.21)
        cr.set_line_width(1)
        for q in (0.25, 0.5, 0.75):                       # quarter lines; the middle one is mid-tones
            cr.move_to(x0 + q * hw, y0)
            cr.line_to(x0 + q * hw, y0 + hh)
        cr.stroke()
        if st:
            peak = max(max(st.luma), max(st.red), max(st.green), max(st.blue)) or 1.0
            n = len(st.luma)
            bw = hw / n
            cr.set_source_rgba(0.9, 0.92, 0.95, 0.45)
            for i, v in enumerate(st.luma):
                bh = min(1.0, v / peak) * hh
                cr.rectangle(x0 + i * bw, y0 + hh - bh, bw + 0.3, bh)
            cr.fill()
            for hist, rgb in ((st.red, (1.0, 0.35, 0.35)), (st.green, (0.35, 0.9, 0.45)), (st.blue, (0.4, 0.6, 1.0))):
                cr.set_source_rgba(*rgb, 0.9)
                cr.set_line_width(1.2)
                for i, v in enumerate(hist):
                    (cr.line_to if i else cr.move_to)(x0 + (i + 0.5) * bw, y0 + hh - min(1.0, v / peak) * hh)
                cr.stroke()
            for frac, xx, text in ((st.clip_lo, x0 + 2, "▲ shadows"), (st.clip_hi, x0 + hw - 52, "highlights ▲")):
                if frac > 0.005:                          # clipping warnings, over half a percent
                    cr.set_source_rgb(1.0, 0.42, 0.42)
                    cr.move_to(xx, y0 + 10)
                    cr.show_text(f"{text} {frac * 100:.0f}%" if "▲ s" in text else f"{frac * 100:.0f}% {text}")
        # colour spectrogram
        y1 = y0 + hh + pad + 12
        cr.set_source_rgb(0.62, 0.66, 0.72)
        cr.move_to(pad, y1 - 3)
        cr.show_text("COLOUR  (hue over the last ~20 s, newest right)")
        surf = self.scopes.surface
        if surf is not None:
            cr.save()
            cr.rectangle(x0, y1, hw, self.SPEC_H)
            cr.clip()
            cr.translate(x0, y1)
            cr.scale(hw / SPECTRO_FRAMES, self.SPEC_H / HUE_BINS)
            cr.set_source_surface(surf, 0, 0)
            cr.get_source().set_filter(cairo.FILTER_NEAREST)
            cr.paint()
            cr.restore()
        for i in range(HUE_BINS):                        # the hue key at the left edge
            r, g, b = colorsys.hsv_to_rgb((i + 0.5) / HUE_BINS, 0.9, 0.9)
            cr.set_source_rgb(r, g, b)
            cr.rectangle(x0 - 5, y1 + i * self.SPEC_H / HUE_BINS, 3, self.SPEC_H / HUE_BINS + 0.3)
            cr.fill()


class FeedView(Gtk.Widget):
    """The liveview frame, scaled to fit and turned by `rotation` degrees clockwise (a camera mounted vertically)."""

    def __init__(self):
        super().__init__(hexpand=True, vexpand=True)
        self.texture, self.rotation = None, 0

    def set_texture(self, texture):
        self.texture = texture
        self.queue_draw()

    def set_rotation(self, degrees):
        self.rotation = degrees % 360
        self.queue_draw()

    def do_snapshot(self, snap):
        tex, w, h = self.texture, self.get_width(), self.get_height()
        if tex is None or w <= 0 or h <= 0:
            return
        tw, th = tex.get_width(), tex.get_height()
        fw, fh = (th, tw) if self.rotation in (90, 270) else (tw, th)     # its size once turned
        k = min(w / fw, h / fh)
        snap.save()
        snap.translate(Graphene.Point().init(w / 2, h / 2))
        snap.rotate(self.rotation)
        snap.append_texture(tex, Graphene.Rect().init(-tw * k / 2, -th * k / 2, tw * k, th * k))
        snap.restore()


class Window:
    def __init__(self, app, ctl, args, status):
        self.ctl, self.args, self.status = ctl, args, status
        self.frame_n = -1
        self.scopes = Scopes()
        self.win = Gtk.ApplicationWindow(application=app, title="Wiimote Gimbal Remote")
        self.win.add_css_class("main")
        self.win.set_default_size(1400, 820)
        header = Gtk.HeaderBar()
        self.win.set_titlebar(header)
        self.live_badge = label("LIVE" if args.go else "PREVIEW  (nothing is sent; drop --preview)", ("mode",))
        self.live_badge.add_css_class("follow" if args.go else "goto")
        header.pack_start(self.live_badge)
        cal_btn = Gtk.Button(label="Calibrate remote")
        cal_btn.connect("clicked", self.on_calibrate)
        header.pack_end(cal_btn)

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, margin_top=12, margin_bottom=12,
                       margin_start=12, margin_end=12)
        self.win.set_child(root)
        root.append(self.build_feed())
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        side.set_size_request(400, -1)
        side.append(self.build_exposure())
        side.append(self.build_controller())
        side.append(self.build_gimbal())
        side.append(self.build_camera())
        side.append(self.build_legend())
        stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, hexpand=False)
        for name, title, child in (("status", "Status", side), ("camera", "Camera", self.build_camera_menu()),
                                   ("settings", "Settings", self.build_settings())):
            scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=child, hexpand=False)
            scroller.set_size_request(430, -1)
            stack.add_titled(scroller, name, title)
        header.set_title_widget(Gtk.StackSwitcher(stack=stack))
        root.append(stack)
        if getattr(args, "page", None):
            stack.set_visible_child_name(args.page)
        self.win.present()

    # ---- layout -------------------------------------------------------------------------------
    def build_feed(self):
        overlay = Gtk.Overlay(hexpand=True, vexpand=True)
        frame = Gtk.Box()
        frame.add_css_class("feed")
        self.picture = FeedView()
        self.picture.set_rotation(self.ctl.settings["feed_rotation"])
        self.ctl.on_settings.append(lambda: self.picture.set_rotation(self.ctl.settings["feed_rotation"]))
        frame.append(self.picture)
        overlay.set_child(frame)
        self.nofeed = label("no camera feed", ("nofeed",), xalign=0.5, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        overlay.add_overlay(self.nofeed)

        top = Gtk.Box(spacing=8, halign=Gtk.Align.FILL, valign=Gtk.Align.START, margin_top=12, margin_start=12,
                      margin_end=12)
        self.rec = label("● REC", ("rec",))
        self.shootmode = label("", ("shootmode",))
        self.fps = label("", ("shootmode", "mono"))
        top.append(self.rec)
        spacer = Gtk.Box(hexpand=True)
        top.append(spacer)
        keys = [k for k, _ in luts.CHOICES]
        self.lut_drop = Gtk.DropDown.new_from_strings([text for _, text in luts.CHOICES])
        self.lut_drop.set_selected(keys.index(self.ctl.settings["lut"]) if self.ctl.settings["lut"] in keys else 0)
        self.lut_drop.set_tooltip_text("Viewing LUT: show a flat picture profile (S-Log, HLG, Cine) as a normal "
                                       "picture on this screen. The recording is not changed.")
        self.lut_drop.connect("notify::selected", self.on_lut, keys)
        top.append(self.lut_drop)
        self.lut_chip = label("", ("shootmode",), valign=Gtk.Align.CENTER)
        self.lut_chip.set_visible(False)
        top.append(self.lut_chip)
        self.lut = None
        self.scopes_btn = Gtk.ToggleButton(label="Scopes", active=self.ctl.settings["scopes"])
        self.scopes_btn.set_tooltip_text("Show / hide the exposure histogram and the colour spectrogram")
        self.scopes_btn.connect("toggled", self.on_scopes)
        top.append(self.scopes_btn)
        top.append(self.fps)
        top.append(self.shootmode)
        overlay.add_overlay(top)
        self.scopes_view = ScopesView(self.scopes)
        self.scopes_view.set_margin_top(58)
        self.scopes_view.set_margin_end(12)
        self.scopes_view.set_visible(self.ctl.settings["scopes"])
        overlay.add_overlay(self.scopes_view)

        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.END, halign=Gtk.Align.CENTER,
                         margin_bottom=14)
        row = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        self.page_chip = label("", ("pagechip",), valign=Gtk.Align.CENTER)
        row.append(self.page_chip)
        self.setting_labels = []
        for _ in range(max(len(names) for _, names in CAMERA_PAGES)):
            w = label("", ("setting",))
            row.append(w)
            self.setting_labels.append(w)
        bottom.append(row)
        zrow = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        zrow.append(label("W", ("setting",)))
        self.zoombar = Gtk.LevelBar(min_value=0, max_value=100, valign=Gtk.Align.CENTER)
        self.zoombar.set_size_request(260, 8)
        zrow.append(self.zoombar)
        zrow.append(label("T", ("setting",)))
        self.zoomtxt = label("", ("setting",))
        zrow.append(self.zoomtxt)
        bottom.append(zrow)
        overlay.add_overlay(bottom)
        return overlay

    def panel(self, title):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.add_css_class("panel")
        box.append(label(title, ("head",)))
        return box

    def build_exposure(self):
        p = self.panel("EXPOSURE")
        self.cam_battery = None                           # camera battery %, from the worker's refresh
        self.battery_meter = Gtk.DrawingArea(content_width=380, content_height=26)
        self.battery_meter.set_draw_func(self.draw_battery)
        p.append(self.battery_meter)
        self.meter = Gtk.DrawingArea(content_width=380, content_height=62)
        self.meter.set_draw_func(self.draw_meter)
        p.append(self.meter)
        return p

    def build_controller(self):
        p = self.panel("CONTROLLER")
        self.wm_name = label("", ("big",))
        self.wm_state = label("", ("dim",), wrap=True)
        p.append(self.wm_name)
        p.append(self.wm_state)
        chips = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, min_children_per_line=6, max_children_per_line=6,
                            column_spacing=4, row_spacing=4, homogeneous=True)
        self.chips = {}
        for code, name in BUTTON_NAMES.items():
            c = label({"Up": "↑", "Down": "↓", "Left": "←", "Right": "→"}.get(name, name), ("chip",), xalign=0.5)
            chips.append(c)
            self.chips[code] = c
        p.append(chips)
        row = Gtk.Box(spacing=10)
        self.horizon = Gtk.DrawingArea(content_width=120, content_height=120)
        self.horizon.set_draw_func(self.draw_horizon)
        row.append(self.horizon)
        self.stickview = Gtk.DrawingArea(content_width=64, content_height=64, valign=Gtk.Align.CENTER)
        self.stickview.set_draw_func(self.draw_stick)
        row.append(self.stickview)
        self.wm_angles = label("", ("mono",))
        row.append(self.wm_angles)
        p.append(row)
        self.cal_prompt = label("", ("warn",), wrap=True)
        p.append(self.cal_prompt)
        return p

    def build_gimbal(self):
        p = self.panel("GIMBAL  ·  SCORP Mini 3 Pro")
        row = Gtk.Box(spacing=8)
        self.g_mode = label("IDLE", ("mode",), valign=Gtk.Align.CENTER)
        row.append(self.g_mode)
        self.g_conn = label("", (), wrap=True, hexpand=True)
        row.append(self.g_conn)
        p.append(row)
        self.aim = Gtk.DrawingArea(content_width=380, content_height=200)
        self.aim.set_draw_func(self.draw_aim)
        p.append(self.aim)
        self.g_pose = label("", ("mono",))
        p.append(self.g_pose)
        self.slot_labels = {}
        for slot in (1, 2):
            row = Gtk.Box(spacing=8)
            lab = label("", ("mono",), hexpand=True)
            bar = Gtk.ProgressBar(valign=Gtk.Align.CENTER, visible=False)
            bar.set_size_request(90, -1)
            row.append(lab)
            row.append(bar)
            p.append(row)
            self.slot_labels[slot] = (lab, bar)
        self.sync_lbl = label("", ("dim",))
        p.append(self.sync_lbl)
        return p

    def build_camera(self):
        p = self.panel("CAMERA  ·  ZV-E10")
        self.c_conn = label("", (), wrap=True)
        p.append(self.c_conn)
        self.c_note = label("", ("dim", "mono"), wrap=True)
        p.append(self.c_note)
        self.msgs = label("", ("msg",), wrap=True)
        p.append(label("EVENTS", ("head",)))
        p.append(self.msgs)
        return p

    def build_legend(self):
        p = self.panel("CONTROLS")
        rows = [("B", "hold: gimbal follows the remote" if not self.args.b_toggle else "toggle follow"),
                ("Home", "sync remote direction to gimbal"),
                ("1 / 2", f"hold {self.args.hold:g} s: store  ·  press: go to"),
                ("1 + 2", f"hold both {HOME_HOLD:g} s: home (0 / 0 / 0)"),
                ("Stick", "Nunchuk: move the gimbal (with B: shift the aim)"),
                ("↑ / ↓", "zoom tele / wide"), ("← / →", "select camera setting"), ("+ / −", "change setting"),
                ("C / Z", "Nunchuk: next / previous camera menu page"),
                ("C + Z", "Nunchuk, both: live feed on / off (off saves the camera's battery)"),
                ("A", "record (movie) / photo (stills)")]
        grid = Gtk.Grid(column_spacing=12, row_spacing=3)
        for i, (k, v) in enumerate(rows):
            grid.attach(label(k, ("chip", "on"), xalign=0.5), 0, i, 1, 1)
            grid.attach(label(v, ("dim",)), 1, i, 1, 1)
        p.append(grid)
        return p

    def build_camera_menu(self):
        """Every camera setting as a menu (the remote's pages), the feed rotation, and the camera's buttons."""
        ctl = self.ctl
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_size_request(400, -1)

        p = self.panel("FEED")
        row = Gtk.Box(spacing=10)
        row.append(label("Rotate", ()))
        seg = Gtk.Box(halign=Gtk.Align.START)
        seg.add_css_class("linked")
        first = None
        for deg, text in zip(FEED_ROTATIONS, ("0°", "90° ↻", "180°", "90° ↺")):
            b = Gtk.ToggleButton(label=text)
            b.add_css_class("seg")
            if first:
                b.set_group(first)
            first = first or b
            b.set_active(ctl.settings["feed_rotation"] == deg)
            b.connect("toggled", self.on_rotation, deg)
            seg.append(b)
        row.append(seg)
        p.append(row)
        p.append(label("For the camera mounted vertically: ↻ turns the picture clockwise, ↺ anticlockwise. Only the "
                       "picture on this screen turns; the recording is whatever the camera records.",
                       ("dim",), wrap=True))
        row = Gtk.Box(spacing=10)
        row.append(label("Live view", (), hexpand=True))
        self.lv_switch = Gtk.Switch(active=self.ctl.settings["liveview"], valign=Gtk.Align.CENTER)
        self.lv_switch.connect("notify::active", self.on_liveview)
        self.ctl.on_settings.append(lambda: self.lv_switch.get_active() != self.ctl.settings["liveview"]
                                    and self.lv_switch.set_active(self.ctl.settings["liveview"]))
        row.append(self.lv_switch)
        p.append(row)
        box.append(p)

        p = self.panel("CAMERA BUTTONS")
        row = Gtk.Box(spacing=8)
        shoot = Gtk.Button(label="● Record / ◉ Photo  (A)", hexpand=True)
        shoot.connect("clicked", lambda _b: ctl.shoot())
        row.append(shoot)
        for text, direction in (("Zoom W", -1), ("Zoom T", 1)):
            b = Gtk.Button(label=text)
            press = Gtk.GestureClick()                 # zoom while held, like the d-pad
            press.connect("pressed", lambda *_a, d=direction: ctl.camera("post", "zoom", d, coalesce_key="zoom"))
            press.connect("released", lambda *_a: ctl.camera("post", "zoom", 0, coalesce_key="zoom"))
            press.connect("stopped", lambda *_a: ctl.camera("post", "zoom", 0, coalesce_key="zoom"))
            b.add_controller(press)
            row.append(b)
        p.append(row)
        box.append(p)

        self.menu = {}          # setting name -> {"name": label, "drop": DropDown, "values": [...], "minus", "plus"}
        self._menu_updating = False
        for title, names in CAMERA_PAGES:
            p = self.panel(title.upper())
            grid = Gtk.Grid(column_spacing=6, row_spacing=4)
            for r, name in enumerate(names):
                nl = label(name, ("menuname",), hexpand=True)
                drop = Gtk.DropDown.new_from_strings(["?"])
                drop.set_size_request(170, -1)
                drop.connect("notify::selected", self.on_menu_pick, name)
                minus, plus = Gtk.Button(label="−"), Gtk.Button(label="+")
                minus.connect("clicked", lambda _b, n=name: ctl.bump(n, -1))
                plus.connect("clicked", lambda _b, n=name: ctl.bump(n, 1))
                for c, w in enumerate((nl, minus, drop, plus)):
                    grid.attach(w, c, r, 1, 1)
                self.menu[name] = {"name": nl, "drop": drop, "values": [], "minus": minus, "plus": plus}
            p.append(grid)
            box.append(p)
        box.append(label("On the remote: ← / → walk through these settings, Nunchuk C / Z jump a page, + / − step "
                         "the selected one. Greyed out: the camera does not allow it in this mode (EV in M, for "
                         "example); aperture moves in steps only, so it has − / + but no list.",
                         ("dim",), wrap=True))
        return box

    def refresh_menu(self, st, be):
        """Bring the Camera tab's menus up to date with what the camera reports."""
        self._menu_updating = True
        try:
            for name, m in self.menu.items():
                (m["name"].add_css_class if name == self.ctl.setting else m["name"].remove_css_class)("sel")
                view = setting_view(name, st, be)
                rw, relative, values = view["rw"], view["relative"], view["choices"]
                if not values:
                    text = view["text"]
                    if m["values"] or m.get("text") != text:
                        m["drop"].set_model(Gtk.StringList.new([text]))
                        m["drop"].set_selected(0)
                        m["text"] = text
                elif values != m["values"]:
                    m["drop"].set_model(Gtk.StringList.new([label for label, _, _ in values]))
                    m.pop("text", None)
                m["values"] = values
                i = view["index"]
                if values and i is not None and m["drop"].get_selected() != i:
                    m["drop"].set_selected(i)
                m["drop"].set_sensitive(rw and not relative and bool(values))
                m["minus"].set_sensitive(rw)
                m["plus"].set_sensitive(rw)
        finally:
            self._menu_updating = False

    def on_menu_pick(self, drop, _pspec, name):
        if self._menu_updating:
            return
        m, i = self.menu[name], drop.get_selected()
        if 0 <= i < len(m["values"]) and self.ctl.worker:
            _, real, value = m["values"][i]
            self.ctl.worker.set_value(real, value)
            self.ctl.selected = CAMERA_SETTINGS.index(name)

    def on_lut(self, drop, _pspec, keys):
        key = keys[drop.get_selected()]
        if self.ctl.settings["lut"] != key:
            self.ctl.settings["lut"] = key
            self.ctl.apply_settings(save=True)
            self.frame_n = -1                            # re-grade the frame on screen now, not at the next one

    def current_lut(self):
        choice, w = self.ctl.settings["lut"], self.ctl.worker
        profile = w.state.get("Picture profile") if w else None
        lut = luts.resolve(choice, profile)
        if choice == "off":
            text = ""
        elif lut:
            text = f"{lut.label} → 709"
        elif choice == "auto":
            text = (f"PP{profile} {luts.PROFILE_GAMMA.get(profile, '')}: no LUT needed" if profile
                    else "PP off: no LUT needed" if profile == 0 else "no picture profile yet")
        else:
            text = ""
        return lut, text

    def on_scopes(self, button):
        on = button.get_active()
        self.scopes_view.set_visible(on)
        if self.ctl.settings["scopes"] != on:
            self.ctl.settings["scopes"] = on
            self.ctl.apply_settings(save=True)

    def on_rotation(self, button, deg):
        if button.get_active() and self.ctl.settings["feed_rotation"] != deg:
            self.ctl.settings["feed_rotation"] = deg
            self.ctl.apply_settings(save=True)

    def on_liveview(self, switch, _pspec):
        self.ctl.set_liveview(switch.get_active())

    def build_settings(self):
        ctl = self.ctl
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_size_request(400, -1)
        p = self.panel("GIMBAL MODE")
        row = Gtk.Box(spacing=10)
        row.append(label("While running", ()))
        drop = Gtk.DropDown.new_from_strings([name for _, name, _ in GIMBAL_MODES])
        drop.set_hexpand(True)
        modes = [m for m, _, _ in GIMBAL_MODES]
        drop.set_selected(modes.index(ctl.settings["gimbal_mode"]) if ctl.settings["gimbal_mode"] in modes else 0)

        def on_mode(dd, _pspec):
            m = modes[dd.get_selected()]
            if ctl.settings["gimbal_mode"] != m:
                ctl.settings["gimbal_mode"] = m
                ctl.apply_settings(save=True)
                ctl.say(f"gimbal mode: {mode_name(m)}")

        drop.connect("notify::selected", on_mode)
        row.append(drop)
        p.append(row)
        self.gmode_state = label("", ("mono",), wrap=True)
        p.append(self.gmode_state)
        p.append(label("\n".join(f"{name}: {what}." for _, name, what in GIMBAL_MODES) +
                       "\nThe app switches the gimbal to this mode when it starts and whenever you change it here, "
                       "and leaves it in Lock when it quits. Home (1 + 2) levels the roll in any mode: it switches to "
                       "Lock + roll for that step and back. In a follow mode, B and the go-tos fight the handle "
                       "on the axes that follow it.", ("dim",), wrap=True))
        box.append(p)

        p = self.panel("SPEED")
        row = Gtk.Box(spacing=10)
        row.append(label("Top speed", ()))
        speed = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 3.0, 22.0, 1.0)
        speed.set_hexpand(True)
        speed.set_digits(0)
        speed.set_draw_value(True)
        speed.set_value_pos(Gtk.PositionType.RIGHT)
        speed.set_value(float(ctl.settings["speed"]))
        speed.add_mark(gc.AIM_MAX_SPEED, Gtk.PositionType.BOTTOM, "default")

        def on_speed(scale):
            ctl.settings["speed"] = round(scale.get_value())
            ctl.apply_settings(save=True)

        speed.connect("value-changed", on_speed)
        row.append(speed)
        p.append(row)
        p.append(label("°/s, both axes. It only caps how fast big moves go; how the gimbal slows down and stops is "
                       "fixed by what was measured, so no setting can make it oscillate.", ("dim",), wrap=True))
        self.curve = SpeedCurveView(ctl)
        p.append(self.curve)
        p.append(label("The curve: speed = 0.8 x angle (the fastest that never overshoots the gimbal's ~0.45 s "
                       "delay), never slower than 2.3°/s (the slowest the gimbal can move) and never above the top "
                       "speed. Inside 1° it stops and waits until the target is 2° away again, so noisy readings "
                       "(whole-degree pitch, the remote's drifting yaw) cannot make it hunt. The remote's own speed "
                       "is added, so a steady pan is followed without lag; pans slower than ~2.3°/s move in "
                       "1-2° steps, as slow as this gimbal allows. Dots: speeds measured this session.",
                       ("dim",), wrap=True))
        ctl.on_settings.append(self.curve.queue_draw)
        box.append(p)

        p = self.panel("NUNCHUK STICK SPEED")
        self.stick_curve = StickSpeedView(ctl)
        p.append(self.stick_curve)
        ctl.on_settings.append(self.stick_curve.queue_draw)
        p.append(label("Drag the two handles: the left one is the speed as soon as the stick leaves its dead zone, "
                       "the right one the speed at full push. In between the speed grows with the square of the "
                       "push, so half-way is still slow (a quarter of the way up) and the last part of the travel is "
                       "for fast moves, like walking and running in a game. The gimbal cannot go slower than "
                       f"{gc.MIN_SPEED:g}°/s or faster than ~22°/s.", ("dim",), wrap=True))
        box.append(p)

        p = self.panel("FOLLOW")
        row = Gtk.Box(spacing=0, halign=Gtk.Align.START)
        row.add_css_class("linked")
        buttons = {}
        for key, text in (("global", "Global"), ("local", "Local")):
            b = Gtk.ToggleButton(label=text)
            b.add_css_class("seg")
            if key != "global":
                b.set_group(buttons["global"])
            buttons[key] = b
            row.append(b)
        buttons[ctl.settings["follow"]].set_active(True)

        def on_follow(b, key):
            if b.get_active() and ctl.settings["follow"] != key:
                ctl.settings["follow"] = key
                ctl.apply_settings(save=True)
                ctl.say(f"follow: {key}")

        for key, b in buttons.items():
            b.connect("toggled", on_follow, key)
        p.append(row)
        p.append(label("Global: once synced (Home, or the first B), the remote's direction IS the gimbal's; its yaw "
                       "drifts a few degrees a minute, so re-sync with Home now and then.\n"
                       "Local: every B press re-syncs, so the gimbal turns by as much as the remote turns from "
                       "where it was when B went down, like lifting and moving a mouse. Drift can only build up "
                       "while B is held.\n"
                       "Either way, the Nunchuk stick moves the gimbal (its speeds are below); while B is held it "
                       "shifts where the remote points.", ("dim",), wrap=True))
        p.append(label(f"Saved in {os.path.expanduser('~/.config/remotes/wiimote.json')}", ("dim",), wrap=True))
        box.append(p)
        return box

    # ---- drawing ------------------------------------------------------------------------------
    def draw_battery(self, area, cr, w, h):
        """The camera's battery, as it reports it (0xd218, refreshed about once a second): a bar and the percent."""
        bat = self.cam_battery
        cr.set_source_rgb(0.09, 0.10, 0.12)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        left, right, top, bh = 22, w - 22, 4, 10
        cr.set_source_rgb(0.55, 0.60, 0.66)
        cr.set_line_width(1)
        cr.rectangle(left + 0.5, top + 0.5, right - left - 4, bh)
        cr.stroke()
        cr.rectangle(right - 3, top + 3, 3, bh - 5)                     # the battery's terminal
        cr.fill()
        cr.set_font_size(10)
        cr.move_to(left, h - 2)
        if bat is None:
            cr.set_source_rgb(0.5, 0.54, 0.6)
            cr.show_text("CAMERA BATTERY  --  (not reported yet)")
            return
        cr.set_source_rgb(*((0.35, 0.82, 0.48) if bat > 50 else (0.94, 0.71, 0.16) if bat > 20 else (1.0, 0.42, 0.42)))
        cr.show_text(f"CAMERA BATTERY  {bat}%" + ("   LOW" if bat <= 20 else ""))
        cr.rectangle(left + 2, top + 2, (right - left - 7) * bat / 100, bh - 3)
        cr.fill()

    def draw_meter(self, area, cr, w, h):
        """Exposure indicator, like the camera's metered-manual scale: -3..+3 EV in 1/3 steps and where the picture
        sits, measured from the liveview frame as its average against middle grey."""
        st = self.scopes.stats
        cr.set_source_rgb(0.09, 0.10, 0.12)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        left, right, base = 22, w - 22, 30
        x = lambda ev: left + (ev + EV_RANGE) / (2 * EV_RANGE) * (right - left)
        cr.set_source_rgb(0.55, 0.60, 0.66)
        cr.set_line_width(1)
        cr.set_font_size(9)
        for k in range(-9, 10):
            ev = k / 3
            big = k % 3 == 0
            cr.move_to(x(ev), base)
            cr.line_to(x(ev), base - (9 if big else 4))
            if big:
                cr.move_to(x(ev) - (4 if k == 0 else 7), base + 11)
                cr.show_text("0" if k == 0 else f"{k // 3:+d}")
        cr.stroke()
        cr.move_to(left, base)
        cr.line_to(right, base)
        cr.stroke()
        cr.set_font_size(10)
        if st is None:
            cr.set_source_rgb(0.5, 0.54, 0.6)
            cr.move_to(left, h - 6)
            cr.show_text("EXPOSURE  --  (needs the camera feed)")
            return
        ev = st.ev
        inside = abs(ev) <= EV_RANGE
        mx = x(max(-EV_RANGE, min(EV_RANGE, ev)))
        cr.set_source_rgb(*(((0.35, 0.82, 0.48) if abs(ev) <= 1 / 3 else (0.94, 0.71, 0.16)) if inside
                            else (1.0, 0.42, 0.42)))
        cr.move_to(mx, base - 11)
        cr.line_to(mx - 6, base - 21)
        cr.line_to(mx + 6, base - 21)
        cr.close_path()
        cr.fill()
        cr.move_to(left, h - 6)
        extra = "".join(f"   {name} {frac * 100:.0f}%" for name, frac in (("highlights", st.clip_hi),
                                                                         ("shadows", st.clip_lo)) if frac > 0.005)
        cr.show_text(f"EXPOSURE  {ev:+.1f} EV{'' if inside else ' (off the scale)'}{extra}")
        cr.set_source_rgb(0.45, 0.49, 0.55)
        cr.set_font_size(8)
        cr.move_to(right - 118, h - 6)
        cr.show_text("preview average vs middle grey")

    def draw_stick(self, area, cr, w, h):
        """The Nunchuk stick: the dead zone, and where the stick is (after the curve, as it drives the gimbal)."""
        wm = self.ctl.wm
        cx, cy, r = w / 2, h / 2, min(w, h) / 2 - 3
        cr.set_source_rgb(0.16, 0.18, 0.21) if wm.has_nunchuk else cr.set_source_rgb(0.12, 0.13, 0.15)
        cr.arc(cx, cy, r, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgb(0.24, 0.27, 0.31)
        cr.arc(cx, cy, r * STICK_DEADZONE, 0, 2 * math.pi)
        cr.fill()
        if not wm.has_nunchuk:
            cr.set_source_rgb(0.40, 0.44, 0.50)
            cr.set_font_size(9)
            cr.move_to(cx - 18, cy + 3)
            cr.show_text("no stick")
            return
        rx, ry = wm.stick
        sx, sy = self.ctl.stick
        cr.set_source_rgb(0.45, 0.49, 0.55)                    # raw position, dim
        cr.arc(cx + max(-1, min(1, rx)) * r, cy - max(-1, min(1, ry)) * r, 3, 0, 2 * math.pi)
        cr.fill()
        on = sx or sy
        cr.set_source_rgb(0.94, 0.71, 0.16) if on else cr.set_source_rgb(0.55, 0.60, 0.66)
        cr.arc(cx + sx * r, cy - sy * r, 6, 0, 2 * math.pi)
        cr.fill()

    def draw_horizon(self, area, cr, w, h):
        """The remote's pitch and roll as an attitude indicator."""
        o = self.ctl.wm.orient
        cx, cy, r = w / 2, h / 2, min(w, h) / 2 - 2
        cr.arc(cx, cy, r, 0, 2 * math.pi)
        cr.clip()
        cr.set_source_rgb(0.16, 0.30, 0.48)
        cr.paint()
        cr.save()
        cr.translate(cx, cy)
        cr.rotate(-math.radians(o.roll))
        off = max(-r, min(r, o.pitch / 90.0 * r))
        cr.set_source_rgb(0.40, 0.29, 0.18)
        cr.rectangle(-2 * r, off, 4 * r, 2 * r)
        cr.fill()
        cr.set_source_rgb(1, 1, 1)
        cr.set_line_width(1.5)
        cr.move_to(-2 * r, off)
        cr.line_to(2 * r, off)
        cr.stroke()
        cr.restore()
        cr.set_source_rgb(0.94, 0.71, 0.16)
        cr.set_line_width(3)
        cr.move_to(cx - r * 0.5, cy)
        cr.line_to(cx - r * 0.15, cy)
        cr.move_to(cx + r * 0.15, cy)
        cr.line_to(cx + r * 0.5, cy)
        cr.stroke()

    def draw_aim(self, area, cr, w, h):
        """Yaw across, pitch up: the gimbal (white ring), where it is being driven (green / blue), and the slots."""
        ctl = self.ctl
        cr.set_source_rgb(0.09, 0.10, 0.12)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        p = ctl.pose
        span_x = 90.0                                      # +-90 deg of yaw around the gimbal's heading
        cx = w / 2
        yaw0 = p["yaw_deg"] if p else 0.0

        def xy(yaw, pitch):
            x = cx + wrap(yaw - yaw0) / span_x * (w / 2 - 10)
            y = h / 2 - pitch / 90.0 * (h / 2 - 10)
            return max(6, min(w - 6, x)), max(6, min(h - 6, y))

        cr.set_line_width(1)
        cr.set_source_rgb(0.20, 0.22, 0.26)
        for d in (-60, -30, 0, 30, 60):
            x, _ = xy(yaw0 + d, 0)
            cr.move_to(x, 0)
            cr.line_to(x, h)
            _, y = xy(yaw0, d)
            cr.move_to(0, y)
            cr.line_to(w, y)
        cr.stroke()
        cr.set_source_rgb(0.35, 0.38, 0.43)
        cr.select_font_face("monospace")
        cr.set_font_size(10)
        cr.move_to(4, 12)
        cr.show_text("pitch +90  (gimbal centred)")
        cr.move_to(4, h - 4)
        cr.show_text("-90")
        cr.move_to(w - 64, h / 2 - 4)
        cr.show_text("yaw +90 →")

        for slot, v in ctl.presets.items():
            if v:
                x, y = xy(*v)
                cr.new_path()
                cr.set_source_rgb(0.94, 0.71, 0.16)
                cr.rectangle(x - 7, y - 7, 14, 14)
                cr.stroke()
                cr.move_to(x - 3, y + 4)
                cr.show_text(str(slot))
                cr.new_path()
        cr.new_path()
        tgt = None
        if ctl.mode == "follow" and ctl.target:
            ty, tp = ctl.target
            tgt = (ty if ty is not None else yaw0, tp)
            cr.set_source_rgb(0.35, 0.82, 0.48)
        elif ctl.goto:
            tgt = ctl.goto["target"]
            cr.set_source_rgb(0.24, 0.55, 0.99)
        if tgt and p:
            x, y = xy(*tgt)
            gx, gy = xy(p["yaw_deg"], p["pitch_deg"])
            cr.set_line_width(2)
            cr.move_to(gx, gy)
            cr.line_to(x, y)
            cr.stroke()
            cr.arc(x, y, 6, 0, 2 * math.pi)
            cr.fill()
        elif ctl.offset and ctl.wm.connected and not ctl.local:   # not following: where the remote would send it
            wy, wp = ctl.remote_angles
            ghost = (wrap(wy + ctl.offset[0]) if wy is not None else yaw0, wp + ctl.offset[1])
            x, y = xy(*ghost)
            cr.set_source_rgba(0.35, 0.82, 0.48, 0.45)
            cr.set_line_width(1.5)
            cr.arc(x, y, 6, 0, 2 * math.pi)
            cr.stroke()
        if p:
            x, y = xy(p["yaw_deg"], p["pitch_deg"])
            cr.set_source_rgb(1, 1, 1)
            cr.set_line_width(2.5)
            cr.arc(x, y, 10, 0, 2 * math.pi)
            cr.stroke()
            cr.move_to(x - 15, y)
            cr.line_to(x - 5, y)
            cr.move_to(x + 5, y)
            cr.line_to(x + 15, y)
            cr.stroke()
        else:
            cr.set_source_rgb(0.5, 0.5, 0.5)
            cr.set_font_size(13)
            cr.move_to(cx - 70, h / 2)
            cr.show_text("no gimbal position")

    # ---- refresh ------------------------------------------------------------------------------
    def refresh_frame(self):
        w = self.ctl.worker
        # no stale picture: with the feed off or the camera gone, a frozen last frame would pass for a live one
        off = ("live feed off  ·  Nunchuk C + Z turns it on" if not self.ctl.settings["liveview"]
               else None if w else "no camera feed")
        if off:
            if self.picture.texture is not None:
                self.picture.set_texture(None)
            if self.nofeed.get_text() != off or not self.nofeed.get_visible():
                self.nofeed.set_text(off)
                self.nofeed.set_visible(True)
            return
        with w.lock:
            jpeg, n = w.frame, w.frame_n
        if jpeg and n != self.frame_n:
            self.frame_n = n
            lut, text = self.current_lut()
            if self.lut_chip.get_text() != text:
                self.lut_chip.set_text(text)
                self.lut_chip.set_visible(bool(text))
            self.lut = lut
            self.scopes.feed(jpeg, lut.linear if lut else None)   # ~10 ms: histogram, colour, exposure
            self.scopes_view.queue_draw()
            self.meter.queue_draw()
            try:
                tex = luts.apply(jpeg, lut)              # ~10 ms more with a LUT
                if tex is not None:
                    self.picture.set_texture(tex)
                    self.nofeed.set_visible(False)
            except GLib.Error:
                pass

    def refresh(self):
        ctl, wm, now = self.ctl, self.ctl.wm, time.time()
        # controller
        if wm.connected:
            bat = wm.battery()
            self.wm_name.set_text("Wii Remote" + ("  +  Motion Plus" if wm.has_gyro else "")
                                  + ("  +  Nunchuk" if wm.has_nunchuk else ""))
            cal = wm.cal
            calibrated = cal.accel_ok and (cal.gyro_ok or not wm.has_gyro)
            sensing = "yaw + pitch (gyro)" if wm.orient.has_yaw else "pitch (tilt sideways = turn)"
            self.wm_state.set_text(f"{wm.uniq or ''}   battery {bat if bat is not None else '?'}%\n"
                                   f"follows: {sensing}\n"
                                   f"calibration: {'OK' if calibrated else 'NOT CALIBRATED: press Calibrate remote'}")
            set_state_class(self.wm_state, True if calibrated else None)
        else:
            self.wm_name.set_text("no Wii Remote")
            self.wm_state.set_text("press 1+2 on the remote to connect it")
            set_state_class(self.wm_state, False)
        for code, chip in self.chips.items():
            (chip.add_css_class if code in wm.held else chip.remove_css_class)("on")
        o = wm.orient
        self.wm_angles.set_text(f"yaw   {o.yaw:+7.1f}{'' if o.has_yaw else ' n/a'}\n"
                                f"pitch {o.pitch:+7.1f}\nroll  {o.roll:+7.1f}")
        self.cal_prompt.set_visible(ctl.calibrator is not None)
        if ctl.calibrator:
            self.cal_prompt.set_text("CALIBRATING  " + ctl.calibrator.prompt)
        self.horizon.queue_draw()
        self.stickview.queue_draw()

        # gimbal
        for c in ("follow", "goto"):
            self.g_mode.remove_css_class(c)
        self.g_mode.set_text(ctl.mode.upper())
        if ctl.mode != "idle":
            self.g_mode.add_css_class(ctl.mode.split()[0])
        g = ctl.gimbal
        if self.status.get("gimbal_off"):
            self.g_conn.set_text("OFF: " + self.status["gimbal_off"])
            set_state_class(self.g_conn, False)
        elif not self.args.go:
            self.g_conn.set_text("simulated (preview)")
            set_state_class(self.g_conn, None)
        elif g is not None and g.link_down:
            self.g_conn.set_text("NOT CONNECTED: connecting ... (switch the gimbal on)")
            set_state_class(self.g_conn, False)
        else:
            fresh = ctl.pose is not None
            self.g_conn.set_text("connected" if fresh else "connected, no telemetry")
            set_state_class(self.g_conn, fresh or None)
        p = ctl.pose
        want = ctl.settings["gimbal_mode"]
        if g is None:
            self.gmode_state.set_text("gimbal not connected")
        else:
            ms = g.mode_state
            now_txt = f"the gimbal is in {mode_name(p['follow_mode'])} (mode {p['follow_mode']})" if p else "no telemetry"
            if ms and ms[1] == "pending":
                now_txt += f"; switching to {mode_name(ms[0])} ..."
            elif ms and ms[1] == "failed":
                now_txt += f"; it did NOT switch to {mode_name(ms[0])}"
            elif p and p["follow_mode"] != want and not ctl._mode_borrowed and not self.args.keep_mode:
                now_txt += " (changed on the gimbal itself?)"
            self.gmode_state.set_text(now_txt)
        if p and g:
            err = g.aim_error if ctl.mode != "idle" and g.aim_error else None
            self.g_pose.set_text(f"yaw {p['yaw_deg']:+7.1f}  pitch {p['pitch_deg']:+6.1f}  roll {p['roll_deg']:+6.1f}\n"
                                 f"mode {mode_name(p['follow_mode'])}\n"
                                 f"cmd yaw {g.course:+4d}  pitch {g.pitch:+4d}"
                                 + (f"   error {err[0]:+5.1f} {err[1]:+5.1f}" if err else ""))
        else:
            self.g_pose.set_text("pose --")
        for slot, (lab, bar) in self.slot_labels.items():
            v = ctl.presets[slot]
            lab.set_text(f"slot {slot}: " + (f"yaw {v[0]:+7.1f}  pitch {v[1]:+6.1f}" if v else "empty"))
            code = BTN_ONE if slot == 1 else BTN_TWO
            h = ctl.hold.get(code)
            bar.set_visible(bool(h))
            if ctl.combo_t:                                    # 1 + 2 together: both bars count down to "home"
                bar.set_fraction(min(1.0, (now - ctl.combo_t) / HOME_HOLD))
                lab.set_text(lab.get_text() + "   (1+2: home)")
            elif h:
                bar.set_fraction(1.0 if h[1] else min(1.0, (now - h[0]) / self.args.hold))
        if ctl.local:
            self.sync_lbl.set_text("follow: LOCAL (every B press re-centres the remote on the gimbal)")
        else:
            self.sync_lbl.set_text("follow: GLOBAL, " + ("synced (Home to re-sync)" if ctl.offset
                                                         else "not synced: Home, or the first B syncs"))
        self.aim.queue_draw()
        if self.curve.get_mapped():
            self.curve.queue_draw()
        if self.stick_curve.get_mapped():
            self.stick_curve.queue_draw()                      # the stick's live dot                            # the measured dots grow while the gimbal moves

        # camera
        w = ctl.worker
        st = {}
        if w:
            with w.lock:
                st = dict(w.state)
        if st.get("battery") != self.cam_battery:
            self.cam_battery = st.get("battery")
            self.battery_meter.queue_draw()
        if self.status.get("camera_off"):
            self.c_conn.set_text("OFF: " + self.status["camera_off"])
            set_state_class(self.c_conn, False)
        elif not self.args.go:
            self.c_conn.set_text("preview: not connected   ·   would do: " + (ctl.intent or "-"))
            set_state_class(self.c_conn, None)
        elif not w:
            self.c_conn.set_text(self.status.get("camera_msg", "connecting ..."))
            set_state_class(self.c_conn, None)
        else:
            self.c_conn.set_text(f"{self.status.get('camera_how', '')}  ·  {st.get('note', '')}")
            set_state_class(self.c_conn, True if w.running else False)
        be = w.backend if w else None
        page_i, page_title, names = ctl.page
        self.page_chip.set_text(f"{page_title.upper()}  {page_i + 1}/{len(CAMERA_PAGES)}")
        for i, lab in enumerate(self.setting_labels):
            lab.set_visible(i < len(names))
            if i >= len(names):
                continue
            name = names[i]
            val = setting_view(name, st, be)["text"]
            pending = (w.steps.get(name, 0) if w else 0) * SETTING_SIGN.get(name, 1)   # aperture steps still to send, as pressed
            lab.set_text(f"{name} {val}" + (f"  {'+' if pending > 0 else '−'}{abs(pending)} step{'s' * (abs(pending) > 1)}"
                                            if pending else ""))
            (lab.add_css_class if name == ctl.setting else lab.remove_css_class)("sel")
            (lab.add_css_class if be and not setting_view(name, st, be)["rw"] else lab.remove_css_class)("ro")
        self.refresh_menu(st, be)
        busy = bool(w and getattr(w, "rec_busy", False))
        self.rec.set_visible(bool(st.get("rec")) or busy)
        self.rec.set_text(("● REC  stopping …" if st.get("rec") else "◌ REC  starting …") if busy else "● REC")
        mode = st.get("mode")
        movie = st.get("movie")
        self.shootmode.set_text(("● MOVIE  " if movie else "◉ PHOTO  " if movie is False else "")
                                + (be.fmt_mode(mode) if be and mode is not None else "mode ?"))
        zoom = st.get("zoom")
        self.zoombar.set_value(zoom or 0)
        arrow = {1: "  ▲ tele", -1: "  ▼ wide", 0: ""}[ctl.zoom_dir]
        self.zoomtxt.set_text(f"zoom {zoom if zoom is not None else '--'}{arrow}")
        self.fps.set_visible(bool(w and w.liveview))
        if w:
            self.fps.set_text(f"{w.frame_fps:4.1f} fps")
        self.c_note.set_text(f"selected: {ctl.setting}  (←/→; C/Z: page)   +/− to change")
        self.msgs.set_text("\n".join(time.strftime("%H:%M:%S ", time.localtime(t)) + m for t, m in ctl.messages[-6:])
                           or "-")

    def on_calibrate(self, _btn):
        ctl = self.ctl
        if ctl.calibrator:
            ctl.calibrator.cancel()
            ctl.say("calibration cancelled")
            return
        if not ctl.wm.connected:
            ctl.say("calibrate: no Wii Remote")
            return
        ctl.calibrator = Calibrator(ctl.wm)
        ctl.say("calibration started: follow the instructions in the CONTROLLER panel")

    def screenshot(self, path):
        w = self.win
        width, height = w.get_width(), w.get_height()
        snap = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(w).snapshot(snap, width, height)
        node = snap.to_node()
        if node is None:                                  # not drawn yet: nothing to capture
            return False
        tex = w.get_native().get_renderer().render_texture(node, Graphene.Rect().init(0, 0, width, height))
        tex.save_to_png(path)
        return True


# ============================================================================================================
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--preview", dest="go", action="store_false",
                    help="send nothing: simulate the gimbal and leave the camera alone (default: drive the devices)")
    ap.add_argument("--go", action="store_true", default=True, help=argparse.SUPPRESS)   # the old flag; live is the default now
    ap.add_argument("--no-gimbal", action="store_true", help="camera only")
    ap.add_argument("--no-camera", action="store_true", help="gimbal only")
    ap.add_argument("--no-wifi-join", action="store_true", help="never switch this PC onto the camera's Wi-Fi (by default "
                    "it rejoins a saved DIRECT-...ZV-E10 network whenever the camera cannot be reached)")
    ap.add_argument("--no-liveview", action="store_true", help="start with the live feed off (C + Z or the Camera tab's "
                    "switch turns it on; the choice is otherwise remembered between runs)")
    ap.add_argument("--liveview-fps", type=float, default=15.0, help="liveview frames per second to ask for, at most (Wi-Fi "
                    "Direct delivers ~9.6 with power saving off, so 15 never holds a frame back; 8 cost 1.3 fps)")
    ap.add_argument("--b-toggle", action="store_true", help="B toggles follow instead of following while held")
    ap.add_argument("--hold", type=float, default=3.0, help="seconds 1 / 2 must be held to store an angle")
    ap.add_argument("--smooth", type=float, default=0.12, help="seconds of smoothing on the follow target")
    ap.add_argument("--no-grab", action="store_true", help="let the desktop see the remote's buttons too")
    ap.add_argument("--seconds", type=float, default=0.0, help="quit after this long")
    ap.add_argument("--screenshot", help=argparse.SUPPRESS)
    ap.add_argument("--screenshot-after", type=float, default=2.5, help=argparse.SUPPRESS)
    ap.add_argument("--page", choices=("status", "camera", "settings"), help=argparse.SUPPRESS)       # debugging: save the window as PNG, then quit
    gc.add_arguments(ap)
    # The aim loop's model of the gimbal was measured at stored joystick speed 45, so set 45 outright rather than
    # multiply whatever is stored (a killed earlier run once left 45 there, and x2.5 made it 99).
    ap.set_defaults(joystick_speed=gc.PLANT_SPEED)
    args = ap.parse_args()
    gc.check_arguments(args)
    if args.no_gimbal and args.no_camera:
        sys.exit("--no-gimbal and --no-camera together leave nothing to drive")

    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    log = open(os.path.join(HERE, "results", f"wiimote-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), "w")
    log_lock = threading.Lock()
    quitting = threading.Event()

    def emit(**kw):
        kw["t"] = round(time.time(), 3)
        with log_lock:
            log.write(json.dumps(kw) + "\n")
            log.flush()

    wm = Wiimote(grab=not args.no_grab)
    wm.scan(force=True)
    print(f"Wii Remote: {'found ' + (wm.uniq or '') if wm.connected else 'NOT FOUND (press 1+2 on it; the window waits)'}"
          f"{'  + Motion Plus' if wm.has_gyro else ''}{'  + Nunchuk' if wm.has_nunchuk else ''}", flush=True)
    status = {}
    gimbal = None
    if not args.no_gimbal:
        args.run_mode = wm.config.get("settings", {}).get("gimbal_mode", SETTINGS_DEFAULTS["gimbal_mode"])
        gimbal = gc.GimbalController(args, emit=emit, live=args.go)
        if args.go:
            try:
                gimbal.connect()
                gimbal.start()
            except (gc.GimbalError, gc.dbus.exceptions.DBusException) as e:   # never a reason not to start
                if gimbal.bus is not None and not gimbal.started and (gimbal.tx is None or not gimbal.fresh):
                    # not connected yet, or connected with no telemetry yet: it starts when it is ready
                    gimbal.link_down = True
                    gimbal.note, gimbal.note_until = "gimbal not connected: waiting for it", time.time() + 3600
                    print(f"*** GIMBAL NOT CONNECTED YET ({e}): it will start as soon as it connects", flush=True)
                else:
                    status["gimbal_off"] = str(e)
                    print(f"*** GIMBAL IS OFF: {e}", flush=True)
                    if gimbal.tx is None:
                        gimbal = None
        else:
            gimbal.simulate = True
            gimbal.sim_mode = args.run_mode
    ctl = Remote(args, wm, gimbal if not status.get("gimbal_off") else None, emit)
    if args.no_liveview:
        ctl.settings["liveview"] = False                   # this run only (not saved unless changed in the run)
    ctl.apply_settings()

    # s: between rejoin attempts (a scan itself takes 4-7 s, so this scans back to back: the camera is often switched off
    # to save its battery and should be back as soon as its network beacons); unreachable this long on its Wi-Fi = re-up
    WIFI_EVERY, WIFI_STALE = 1.0, 45.0

    def connect_camera():
        """Keep trying until the camera answers: it is often switched on, or its PC Remote started, after this. While it
        cannot be reached, put this PC back on the camera's Wi-Fi (the network falls back to another one when it drops).
        Returns the running worker, or None when the app is closing."""
        tries, wifi_at, down_since = 0, 0.0, time.time()
        while not quitting.is_set():
            tries += 1
            backend, how, notes = detect("wifi")           # USB needs pyusb, which the host does not have
            if backend is None:
                wifi = ""
                if not args.no_wifi_join and time.time() - wifi_at >= WIFI_EVERY:
                    stale = time.time() - down_since >= WIFI_STALE
                    joined, wifi = camera_wifi.rejoin(force=stale)
                    wifi_at = time.time()
                    if stale:
                        down_since = time.time()
                    emit(kind="camera_wifi", joined=joined, msg=wifi, forced=stale)
                    if joined:
                        ctl.say(f"Wi-Fi: {wifi}")
                        continue                           # try the camera at once
                status["camera_msg"] = (f"no camera over Wi-Fi Direct yet (try {tries}"
                                        + (f"; Wi-Fi: {wifi}" if wifi else "; is this PC on its DIRECT-... network, "
                                           "with PC Remote on?") + ")  retrying ...")
                if tries == 1:
                    emit(kind="camera_off", notes=notes)
                quitting.wait(1.0)                         # a probe is one TCP connect: cheap
                continue
            status["camera_how"] = how
            status["camera_msg"] = f"connecting to {how} ..."
            w = CameraWorker(backend, refresh_every=1.0, liveview=ctl.settings["liveview"], liveview_fps=args.liveview_fps,
                             watch_link=True)
            w.start()
            for _ in range(120):
                if w.state["note"] != "connecting" or quitting.is_set():
                    break
                time.sleep(0.25)
            if not w.running:
                status["camera_msg"] = f"camera: {w.state['note']}  retrying ..."
                emit(kind="camera_fail", note=w.state["note"])
                quitting.wait(3.0)
                continue
            if quitting.is_set():                          # the app closed while this was connecting
                w.running = False
                return None
            ctl.say(f"camera connected ({how})")
            emit(kind="camera_on", how=how, tries=tries)
            return w
        return None

    def start_camera():
        """Connect, then watch the session: when the link dies (the worker stops itself), reconnect from scratch."""
        while not quitting.is_set():
            w = connect_camera()
            if w is None:
                return
            ctl.worker = w
            while w.running and w.is_alive() and not quitting.is_set():
                quitting.wait(0.5)
            if quitting.is_set():
                return
            ctl.worker = None                              # the window shows status["camera_msg"] again
            why = w.state.get("note", "")
            status["camera_msg"] = f"camera LOST ({why}): reconnecting ..."
            ctl.say("camera LOST: reconnecting")
            emit(kind="camera_lost", note=why, frames=w.frame_n)
            w.running = False                              # its own cleanup closes the dead session in the background

    if args.go and not args.no_camera:
        threading.Thread(target=start_camera, daemon=True).start()
    elif args.no_camera:
        status["camera_off"] = "--no-camera"
    if args.no_gimbal:
        status["gimbal_off"] = "--no-gimbal"

    app = Gtk.Application(application_id="local.gamepadremotes.wiimote", flags=Gio.ApplicationFlags.NON_UNIQUE)
    ui = {}

    def on_activate(app):
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        css = Gtk.CssProvider()
        css.load_from_data(CSS, len(CSS))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        ui["w"] = Window(app, ctl, args, status)

        def tick():
            try:
                ctl.tick()
                ui["w"].refresh_frame()
            except Exception as e:                        # never leave the gimbal moving on a bug: stop and quit
                import traceback
                traceback.print_exc()
                emit(kind="error", error=repr(e))
                app.quit()
                return False
            return True

        def refresh():
            ui["w"].refresh()
            return True

        GLib.timeout_add(int(gc.TICK * 1000), tick)
        GLib.timeout_add(100, refresh)
        if args.seconds:
            GLib.timeout_add(int(args.seconds * 1000), lambda: app.quit() or False)
        if args.screenshot:
            def shot():
                if not ui["w"].screenshot(args.screenshot):
                    return True                           # try again next second
                app.quit()
                return False
            GLib.timeout_add(int(args.screenshot_after * 1000), lambda: shot() and GLib.timeout_add(1000, shot) and False)

    app.connect("activate", on_activate)
    try:
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix
        add_signal = GLibUnix.signal_add
    except (ValueError, ImportError):
        add_signal = GLib.unix_signal_add
    for sig in (signal.SIGINT, signal.SIGTERM):
        add_signal(GLib.PRIORITY_DEFAULT, sig, lambda: app.quit() or False)
    try:
        app.run([sys.argv[0]])
    finally:
        print("stopping ...", flush=True)
        quitting.set()
        if ctl.worker:
            ctl.worker.running = False                  # the worker's own cleanup stops the zoom and closes the camera
        if gimbal and args.go:
            gimbal.shutdown()
        if ctl.worker:
            ctl.worker.join(timeout=10)
        wm.close()
        emit(kind="end", presets=ctl.presets,
             frames=ctl.worker.frame_n if ctl.worker else None, fps=round(ctl.worker.frame_fps, 2) if ctl.worker else None)
        print("log:", log.name)


if __name__ == "__main__":
    main()
