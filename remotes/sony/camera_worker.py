"""The ZV-E10 side of the gamepad remotes: a worker thread that owns the camera connection.

Shared by `camera_remote.py` (Sony only, in the `python` toolbox) and `../remote.py` (gimbal + camera, on the host).
It contains no input-device code, so it imports on either interpreter. The camera code itself stays in
`../../zve10-camera/tools/backends.py`; this module only imports it.

Three behaviours are worth knowing before reading the code:

* Camera I/O runs on a worker thread. Writes take 200 ms to 1.2 s and a refresh takes ~90 ms, so doing either on
  the input loop would make the pad feel dead for a second at a time. The input loop only ever posts intents.

* Rapid presses are PREDICTED, not re-derived. Each press advances a local target immediately; the worker writes
  towards the newest one. Re-deriving "one step from what the camera last reported" made three fast presses land
  one step, because reads lag writes by about a second.

* Relative controls are PACED, not acknowledged. Confirming each step by polling both mis-detected limits and
  starved the next write; sending one step every 0.9 s delivered 5 of 5 notches.

* With `watch_link`, a dead link ENDS the worker. Three camera calls failing in a row, or one failing while the
  camera's address is no longer on a local network (the Wi-Fi dropped), sets `lost` and stops the thread, so the
  caller can rejoin the Wi-Fi and start a fresh worker (a PTP/IP session does not survive a drop). Off by default:
  the other remotes keep the old behaviour of reporting errors and carrying on.

Transports: USB needs `pyusb`, which exists only in the toolbox, so on the host only Wi-Fi is available.
"""
import os
import queue
import subprocess
import sys
import threading
import time

SONY_TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "zve10-camera", "tools")
sys.path.insert(0, SONY_TOOLS)
from backends import PARAMS, SETTINGS, detect        # noqa: E402  (path set up just above)


class CameraWorker(threading.Thread):
    """Owns the camera connection. Everything reaching it goes through here."""

    LINK_TIMEOUT = 6.0      # s: socket timeout once connected with `watch_link` (the open uses 25 s)
    LINK_FAILS = 3          # camera calls failing in a row that count as a lost link

    def __init__(self, backend, refresh_every=1.0, liveview=False, liveview_fps=10.0, watch_link=False):
        super().__init__(daemon=True)
        self.backend = backend
        self.refresh_every = refresh_every
        self.liveview = liveview            # pull liveview frames whenever the queue is idle
        self.liveview_gap = 1.0 / liveview_fps
        self.frame, self.frame_n, self.frame_fps = None, 0, 0.0   # latest JPEG, read under `lock`
        self._lv_fail = 0
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.running = True
        self.state = {"note": "connecting", "rec": None, "zoom": None}
        self.targets = {}       # absolute params: the predicted value
        self.steps = {}         # relative params: net pending +/-1 steps
        self.limit = {}         # relative params: (direction, value) where the last steps hit the end of travel
        self._zoom = 0
        self.rec_busy = False   # a record press is waiting for the camera to start / stop
        self.watch_link = watch_link
        self.lost = False       # the link died (watch_link only): the thread has stopped, start a new worker
        self._fails = 0

    # ---- helpers on the worker thread ----------------------------------
    def _note(self, text):
        with self.lock:
            self.state["note"] = text

    def _refresh(self):
        snap = self.backend.read()
        with self.lock:
            for key, value in snap.items():
                if key in SETTINGS:
                    target = self.targets.get(key)
                    if target is None:
                        self.state[key] = value
                    elif value == target:
                        self.targets.pop(key, None)   # the camera caught up
                        self.state[key] = value
                    # else keep the prediction: the write is still in flight
                else:
                    self.state[key] = value

    def _ok(self):
        self._fails = 0

    def _failed(self, what, e):
        """A camera call raised. With `watch_link`, decide whether the link is gone."""
        self._note(f"{what}: {e}")
        if not self.watch_link:
            return
        self._fails += 1
        if self._fails >= self.LINK_FAILS or not self._on_link():
            self.lost = True
            self.running = False
            self._note(f"camera link LOST ({what}: {e})")

    def _on_link(self):
        """Is the camera's address still on a directly attached network? After the Wi-Fi drops it is not (no route,
        or only through the home router's gateway). Asks the kernel's routing table; sends nothing to the camera."""
        ip = getattr(self.backend, "ip", None)
        if ip is None:
            return True                      # USB: no network to lose
        try:
            r = subprocess.run(["ip", "-o", "route", "get", ip], capture_output=True, text=True, timeout=2)
        except Exception:
            return True
        return r.returncode == 0 and " via " not in r.stdout

    def _options(self, name):
        opts = list(self.state.get(name + "_options") or [])
        return self.backend.order(name, opts)

    def _sync(self, name):
        """Walk an absolute parameter to whatever target the pad accumulated."""
        for _ in range(8):
            with self.lock:
                target = self.targets.get(name)
            if target is None:
                return
            t0 = time.perf_counter()
            try:
                rc = self.backend.write_value(name, target)
            except Exception as e:
                self._note(f"{name}: {e}")
                with self.lock:
                    self.targets.pop(name, None)
                return
            ms = (time.perf_counter() - t0) * 1000
            self._note(f"{name} -> {self.backend.fmt(name, target)} ({ms:.0f} ms)"
                       + (f" rc 0x{rc:04x}" if rc else ""))
            self._refresh()
            with self.lock:
                still = self.targets.get(name)
            if still is None or still == target:
                return

    def _relsync(self, name):
        """Apply queued +/-1 steps to a relative control, paced not confirmed."""
        started = self.state.get(name)
        sent = 0
        for _ in range(24):
            with self.lock:
                pending = self.steps.get(name, 0)
                if not pending:
                    break
                direction = 1 if pending > 0 else -1
                self.steps[name] = pending - direction
            try:
                self.backend.step_relative(name, direction)
            except Exception as e:
                self._note(f"{name}: {e}")
                with self.lock:
                    self.steps[name] = 0
                return
            sent += 1
        time.sleep(0.6)
        self._refresh()
        now = self.state.get(name)
        if sent and now == started:
            self.limit[name] = (direction, now)
            self._note(f"{name} at limit ({self.backend.fmt(name, now)})")
        elif sent:
            self._note(f"{name} -> {self.backend.fmt(name, now)} ({sent} step(s))")

    def _set_zoom(self, direction):
        if direction == self._zoom:
            return
        self._zoom = direction
        if not self.backend.has_zoom:
            if direction:
                self._note("zoom unavailable on this transport")
            return
        self.backend.zoom(direction)
        self._note({1: "zoom TELE", -1: "zoom WIDE", 0: "zoom stop"}[direction])

    def _toggle_record(self):
        """One press of the movie button ("down" only: see backends.toggle_record), then wait for 0xd21d to change.
        A start shows after 0.5-0.9 s and a stop after 2.3-2.7 s (measured 2026-09-30), and a press while the camera
        is still starting or stopping is ignored by it, so `rec_busy` is set until the change shows (the caller drops
        presses meanwhile).
        The state is read right before the press: the refreshed copy can be a second old."""
        self.rec_busy = True
        try:
            self._refresh()
            before = self.state.get("rec")
            t0 = time.perf_counter()
            self.backend.toggle_record()
            self._note("record: starting ..." if not before else "record: stopping ...")
            while (time.perf_counter() - t0) < 10.0:
                time.sleep(0.25)
                self._refresh()
                now = self.state.get("rec")
                if now != before:
                    self._note(f"recording {'STOPPED' if before else 'STARTED'} "
                               f"({(time.perf_counter()-t0)*1000:.0f} ms)")
                    return
            self._note("record: no state change in 10 s")
        finally:
            self.rec_busy = False

    def _shoot(self):
        """A: record in Movie / S&Q, take a picture in any stills mode."""
        with self.lock:
            movie = self.state.get("movie")
        if movie is None:
            self._note("shoot: shoot mode unknown, doing nothing")
        elif movie:
            self._toggle_record()
        else:
            t0 = time.perf_counter()
            self.backend.shoot_still()
            self._note(f"photo ({(time.perf_counter() - t0) * 1000:.0f} ms)")

    def _pull_frame(self):
        t0 = time.time()
        try:
            jpeg = self.backend.liveview()
        except Exception as e:
            jpeg = None
            self._failed("liveview", e)
        if jpeg:
            self._ok()
            self._lv_fail = 0
            with self.lock:
                dt = t0 - getattr(self, "_lv_t", t0)
                self._lv_t = t0
                if dt > 0:
                    self.frame_fps += (1.0 / dt - self.frame_fps) * 0.2
                self.frame, self.frame_n = jpeg, self.frame_n + 1
        else:
            self._lv_fail += 1
            if self._lv_fail >= 20:
                self.liveview = False
                self._note("liveview: no frames, turned off")

    # ---- thread body ----------------------------------------------------
    def run(self):
        try:
            who = self.backend.open()
        except Exception as e:
            self._note(f"connect failed: {e}")
            self.running = False
            return
        self._note(f"connected: {who}")
        if self.watch_link and getattr(self.backend, "sock", None) is not None:
            self.backend.sock.settimeout(self.LINK_TIMEOUT)   # a dead link shows in seconds, not 25 s per call
        self._refresh()
        self._note("ready")
        last = time.time()
        try:
            next_frame = 0.0
            while self.running:
                if self.liveview and self.q.empty() and time.time() >= next_frame:
                    next_frame = time.time() + self.liveview_gap
                    self._pull_frame()
                wait = max(0.0, min(0.25, next_frame - time.time())) if self.liveview else 0.25
                try:
                    action, arg = self.q.get(timeout=wait)
                except queue.Empty:
                    if time.time() - last > self.refresh_every:
                        try:
                            self._refresh()
                            self._ok()
                        except Exception as e:
                            self._failed("read error", e)
                        last = time.time()
                    continue
                try:
                    {"zoom": self._set_zoom, "sync": self._sync,
                     "relsync": self._relsync,
                     "record": lambda _: self._toggle_record(),
                     "shoot": lambda _: self._shoot()}[action](arg)
                except Exception as e:
                    self._failed("error", e)
                last = time.time()
        finally:
            try:
                if self.backend.has_zoom:
                    self.backend.zoom(0)
            except Exception:
                pass
            self.backend.close()

    # ---- called from the input thread -----------------------------------
    def post(self, action, arg=None, coalesce_key=None):
        if coalesce_key is not None:
            kept = []
            while True:
                try:
                    kept.append(self.q.get_nowait())
                except queue.Empty:
                    break
            # a string drops every queued item of that action; a tuple drops only that exact (action, arg), so a
            # queued write of one setting survives a write of another
            same = (lambda it: it == coalesce_key) if isinstance(coalesce_key, tuple) else \
                (lambda it: it[0] == coalesce_key)
            for item in kept:
                if not same(item):
                    self.q.put(item)
        self.q.put((action, arg))

    def bump(self, name, direction):
        """Advance the PREDICTED value at once; the worker catches up."""
        with self.lock:
            if not self.state.get(name + "_rw"):
                self.state["note"] = f"{name} is not settable on this transport"
                return
            relative = self.state.get(name + "_relative")
        if relative:
            with self.lock:
                # skip only while the value is still the one the limit was found at (it can change on the body)
                if self.limit.get(name) == (direction, self.state.get(name)) and not self.steps.get(name):
                    self.state["note"] = f"{name} already at its limit ({self.backend.fmt(name, self.state.get(name))})"
                    return                          # a step further that way would only cost 0.9 s of nothing
                self.limit.pop(name, None)
                self.steps[name] = self.steps.get(name, 0) + direction
                pending = self.steps[name]
            self.post("relsync", name, coalesce_key="relsync")
            self._note(f"{name} {pending:+d} step(s) queued")
            return
        with self.lock:
            opts = self._options(name)
            if not opts:
                self.state["note"] = f"{name} offers no choice list"
                return
            current = self.targets.get(name, self.state.get(name))
            try:
                i = opts.index(current)
            except ValueError:
                i = 0
            j = max(0, min(len(opts) - 1, i + direction))
            if j == i:
                self.state["note"] = f"{name} at limit"
                return
            self.targets[name] = opts[j]
            self.state[name] = opts[j]          # optimistic, for the display
        self.post("sync", name, coalesce_key=("sync", name))

    def set_value(self, name, value):
        """Jump an absolute setting straight to `value` (a choice from its options), e.g. from a menu."""
        with self.lock:
            if not self.state.get(name + "_rw") or self.state.get(name + "_relative"):
                self.state["note"] = f"{name} cannot be set to a value right now"
                return
            self.targets[name] = value
            self.state[name] = value
        self.post("sync", name, coalesce_key=("sync", name))

    def status(self, selected):
        """One-line description for a status display: recording, zoom, the three settings (selected one bracketed)."""
        with self.lock:
            st = dict(self.state)
            lagging = set(self.targets) | {k for k, v in self.steps.items() if v}
        zoom = st.get("zoom")
        zoom_txt = f"zoom {zoom:3d}/100" if zoom is not None else "zoom  -- "
        params = "  ".join(
            f"{'[' if n == selected else ' '}{n} {self.backend.fmt(n, st.get(n))}{'*' if n in lagging else ''}{']' if n == selected else ' '}"
            for n in PARAMS)
        return f"{'REC' if st.get('rec') else '   '}  {zoom_txt}  {params}  {st.get('note', '')[:40]}"
