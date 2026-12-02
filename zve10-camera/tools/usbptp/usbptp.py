#!/usr/bin/env python3
"""Raw PTP over USB, so the Sony control opcodes are reachable on the cable.

libgphoto2 models every Sony vendor code as a PROPERTY, and writes it with
SetDevicePropValue. Two of the controls on this body are not properties at all:

    0xd2dd  Zoom Operation    momentary motor: -1 wide, 0 stop, +1 tele
    0x5007  Aperture          relative step: 1 stops down, -1 opens up

They only move when sent as SDIOControlDevice (0x9207). Over Wi-Fi we send that
ourselves and both work. Over USB libgphoto2 has no way to send it, so zoom
looked like a USB limitation -- it is a LIBRARY limitation. PTP is the same
protocol either way; only the framing differs, and the framing is short:

    uint32 length (including this header)
    uint16 container type   1 command, 2 data, 3 response, 4 event
    uint16 code
    uint32 transaction id
    ...    up to five uint32 parameters, or the data payload

This talks to the bulk endpoints directly with pyusb. Nothing else may hold the
interface at the same time, so close any gphoto2 session first.
"""

import struct
import time

import usb.core
import usb.util

VID, PID = 0x054C, 0x0D97

CMD, DATA, RESP, EVENT = 1, 2, 3, 4
RC_OK = 0x2001

OP_OPEN_SESSION = 0x1002
OP_CLOSE_SESSION = 0x1003
OP_SDIO_CONNECT = 0x9201
OP_SDIO_GET_EXT_DEVICE_INFO = 0x9202
OP_SDIO_SET_EXT_PROP = 0x9205
OP_SDIO_CONTROL_DEVICE = 0x9207
OP_SDIO_GET_ALL_EXT_PROP_INFO = 0x9209

ZOOM = 0xd2dd
APERTURE = 0x5007
STEP_UP, STEP_DOWN = 1, 0xFFFF


class UsbPtp:
    def __init__(self, timeout=8000):
        self.timeout = timeout
        self.dev = None
        self.txn = 0

    # ---- plumbing -------------------------------------------------------
    def open(self):
        self.dev = usb.core.find(idVendor=VID, idProduct=PID)
        if self.dev is None:
            raise ConnectionError("no ZV-E10 on USB (054c:0d97)")
        try:
            if self.dev.is_kernel_driver_active(0):
                self.dev.detach_kernel_driver(0)
        except (NotImplementedError, usb.core.USBError):
            pass
        cfg = self.dev.get_active_configuration()
        intf = cfg[(0, 0)]
        self.ep_out = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(
                e.bEndpointAddress) == usb.util.ENDPOINT_OUT
            and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK)
        self.ep_in = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(
                e.bEndpointAddress) == usb.util.ENDPOINT_IN
            and usb.util.endpoint_type(e.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK)
        usb.util.claim_interface(self.dev, 0)
        return f"054c:0d97 bulk in 0x{self.ep_in.bEndpointAddress:02x} " \
               f"out 0x{self.ep_out.bEndpointAddress:02x}"

    def close(self):
        if self.dev is not None:
            try:
                usb.util.release_interface(self.dev, 0)
                usb.util.dispose_resources(self.dev)
            except usb.core.USBError:
                pass

    def _send(self, ctype, code, payload=b"", params=()):
        body = b"".join(struct.pack("<I", p) for p in params) + payload
        pkt = struct.pack("<IHHI", 12 + len(body), ctype, code, self.txn) + body
        self.ep_out.write(pkt, self.timeout)

    def _read_container(self):
        raw = bytes(self.ep_in.read(512, self.timeout))
        if len(raw) < 12:
            raise IOError(f"short container: {len(raw)} bytes")
        length, ctype, code, txn = struct.unpack("<IHHI", raw[:12])
        body = raw[12:]
        while len(body) + 12 < length:
            body += bytes(self.ep_in.read(
                min(16384, length - 12 - len(body)), self.timeout))
        return ctype, code, txn, body

    def operation(self, code, params=(), data=None):
        """One PTP transaction. Returns (response_code, data_in, out_params)."""
        self.txn += 1
        self._send(CMD, code, params=params)
        if data is not None:
            self._send(DATA, code, payload=data)
        data_in, rc, out_params = b"", None, []
        while True:
            ctype, rcode, _txn, body = self._read_container()
            if ctype == DATA:
                data_in += body
                continue
            if ctype == RESP:
                rc = rcode
                out_params = [struct.unpack("<I", body[i:i + 4])[0]
                              for i in range(0, len(body) - 3, 4)]
                break
            if ctype == EVENT:
                continue
            raise IOError(f"unexpected container type {ctype}")
        return rc, data_in, out_params

    # ---- Sony ------------------------------------------------------------
    def handshake(self):
        """OpenSession then Sony's mandatory vendor init, as libgphoto2 does."""
        rc, _, _ = self.operation(OP_OPEN_SESSION, params=(1,))
        if rc != RC_OK:
            raise ConnectionError(f"OpenSession failed 0x{rc:04x}")
        for phase in (1, 2):
            rc, _, _ = self.operation(OP_SDIO_CONNECT, params=(phase, 0, 0))
            if rc != RC_OK:
                raise ConnectionError(f"SDIOConnect({phase}) failed 0x{rc:04x}")
        rc, ext, _ = self.operation(OP_SDIO_GET_EXT_DEVICE_INFO, params=(0xC8,))
        self.operation(OP_SDIO_CONNECT, params=(3, 0, 0))
        return ext

    def props(self):
        import os
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "..", "ptpip"))
        from props import parse_all
        rc, data, _ = self.operation(OP_SDIO_GET_ALL_EXT_PROP_INFO, params=(0xC8,))
        return parse_all(data) if rc == RC_OK else {}

    def control(self, code, value, fmt="<h"):
        """SDIOControlDevice: the path libgphoto2 cannot take."""
        rc, _, _ = self.operation(OP_SDIO_CONTROL_DEVICE, params=(code,),
                                  data=struct.pack(fmt, value))
        return rc

    def set_prop(self, code, value, fmt="<H"):
        rc, _, _ = self.operation(OP_SDIO_SET_EXT_PROP, params=(code,),
                                  data=struct.pack(fmt, value))
        return rc

    def close_session(self):
        try:
            self.operation(OP_CLOSE_SESSION)
        except Exception:
            pass


def zoom_pulse(cam, direction, hold=1.0):
    """Run the zoom motor for `hold` seconds, then stop. Always stops."""
    try:
        cam.control(ZOOM, direction, fmt="<b")
        time.sleep(hold)
    finally:
        cam.control(ZOOM, 0, fmt="<b")
