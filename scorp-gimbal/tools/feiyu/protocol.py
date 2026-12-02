"""FeiyuTech "AK" protocol: frame codec and the few decoders we have verified.

Derived from the decompiled Feiyu SCORP 1.5.12 Android app (com.feiyutech.lib.gimbal:
AkCmdWriter, AkSplitter, AkProtocol, GimbalStateParser) and checked against frames
captured from a real SCORP Mini 3 Pro (results/gatt-probe-*.jsonl). See
docs/03-decompiled-protocol.md for the evidence behind each field.

Pure Python, no I/O, no dependencies: it builds and parses bytes, it never talks to a
device. Transport lives elsewhere.

Frame, all multi-byte fields little-endian:

    a5 5a | src | dest | cmd:u16 | msg | len:u16 | data[len] | crc:u16
    cmd   = (type << 13) | cmd_id           (type in the top 3 bits)
    crc   = CRC-16/XMODEM over everything after the a5 5a magic

Host -> gimbal frames use src = 3. Gimbal -> host broadcasts use dest = 0xFF.
"""
from dataclasses import dataclass
import struct

MAGIC = b"\xa5\x5a"
HOST = 0x03          # what the app puts in `src`; AkCmdWriter.generateWholeCmd
BROADCAST = 0xFF


class Target:        # AkProtocol.Target — device addresses on the gimbal's internal bus
    GIMBAL_A = 0; GIMBAL_B = 1; GIMBAL_C = 2; KEYBOARD = 4; BLUETOOTH = 6
    FOCUS_FOLLOWER = 7; REMOTE = 8; USB_HUB = 9; AI_MODULE = 10; VCAM = 12
    MULTIFUNCTION_KNOB = 13; IMAGE_TRANSMISSION = 15; BLE_REMOTE = 17; HANDLE_BLE = 18


class CmdType:       # AkProtocol.CmdType
    PUSH = 0; SET = 1; GET = 2; RESPONSE_SET = 3; RESPONSE_GET = 4
    NAMES = {0: "PUSH", 1: "SET", 2: "GET", 3: "RESP_SET", 4: "RESP_GET"}


class CmdId:         # subset of AkProtocol.CmdId; full table in docs/03
    CONTROL_JOYSTICK = 14
    USB_CAMERA_CONNECTION_STATE = 73
    GIMBAL_STATE = 30
    SYS_PARAMS = 31
    USER_PARAMS = 32
    DEVICE_INFO = 33
    FIRMWARE_VERSION = 38
    KEY_FUNCTION_EVENT = 80
    ERROR = 79
    BLUETOOTH_HEARTBEAT = 153
    NAMES = {14: "CONTROL_JOYSTICK", 30: "GIMBAL_STATE", 31: "SYS_PARAMS", 32: "USER_PARAMS",
             33: "DEVICE_INFO", 38: "FIRMWARE_VERSION", 73: "USB_CAMERA_CONNECTION_STATE",
             79: "ERROR", 80: "KEY_FUNCTION_EVENT", 153: "BLUETOOTH_HEARTBEAT"}


def crc16_xmodem(data: bytes, crc: int = 0) -> int:
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


@dataclass
class Frame:
    src: int
    dest: int
    cmd_type: int
    cmd_id: int
    msg_id: int
    data: bytes

    @property
    def name(self) -> str:
        return CmdId.NAMES.get(self.cmd_id, f"cmd{self.cmd_id}")

    def encode(self) -> bytes:
        body = bytes([self.src, self.dest]) + struct.pack(
            "<HBH", (self.cmd_type << 13) | self.cmd_id, self.msg_id, len(self.data)) + self.data
        return MAGIC + body + struct.pack("<H", crc16_xmodem(body))


def build(target: int, cmd_type: int, cmd_id: int, data: bytes = b"", msg_id: int = 0) -> bytes:
    """A host->gimbal frame, byte-for-byte what AkCmdWriter.generateWholeCmd produces."""
    return Frame(HOST, target, cmd_type, cmd_id, msg_id, bytes(data)).encode()


def get(target: int, cmd_id: int, data: bytes = b"") -> bytes:
    return build(target, CmdType.GET, cmd_id, data)


def joystick(course: int, pitch: int, enable_roll: bool = False, cap: int = 255) -> bytes:
    """CONTROL_JOYSTICK: PUSH to gimbal A, data = [roll_enable, course s16, pitch s16].

    The app clamps to +-255 for AK gimbals, which is the default `cap`. Values are s16 on the wire, so a
    larger `cap` is possible; whether the gimbal honours values above 255 is what docs/03 records.
    Measured signs: with roll_enable=0, +course = yaw right, +pitch = pitch angle +; with roll_enable=1,
    +course = roll LEFT.
    """
    clamp = lambda v: max(-cap, min(cap, int(v)))
    return build(Target.GIMBAL_A, CmdType.PUSH, CmdId.CONTROL_JOYSTICK,
                 struct.pack("<Bhh", 1 if enable_roll else 0, clamp(course), clamp(pitch)))


class Parser:
    """Reassembles frames from an arbitrary chunking of the notify stream.

    Bad-CRC frames are dropped and counted, like AkSplitter (which logs them and resets).
    """
    def __init__(self):
        self.buf = bytearray()
        self.bad_crc = 0

    def feed(self, chunk: bytes):
        self.buf += chunk
        while True:
            i = self.buf.find(MAGIC)
            if i < 0:
                del self.buf[:-1]          # keep a possible lone 0xA5 at the end
                return
            del self.buf[:i]
            if len(self.buf) < 11:
                return
            n = struct.unpack_from("<H", self.buf, 7)[0]
            total = 11 + n
            if len(self.buf) < total:
                return
            raw = bytes(self.buf[:total])
            if struct.unpack_from("<H", raw, total - 2)[0] == crc16_xmodem(raw[2:-2]):
                cmd = struct.unpack_from("<H", raw, 4)[0]
                yield Frame(raw[2], raw[3], cmd >> 13, cmd & 0x1FFF, raw[6], raw[9:9 + n])
                del self.buf[:total]
            else:
                self.bad_crc += 1
                del self.buf[:2]           # resync past this magic


def s16(b: bytes, i: int) -> int:
    return struct.unpack_from("<h", b, i)[0]


def decode_gimbal_state(d: bytes) -> dict:
    """GIMBAL_STATE push (GimbalStateParser). Angles are signed centidegrees.

    Verified: framing, length 17 on the SCORP Mini 3 Pro, and that the values are
    plausible for a resting gimbal. NOT verified against motion: angle sign/zero and the
    meaning of strength bytes 10-12 are read straight from the app's parser.
    """
    out = {
        "pitch_deg": s16(d, 1) / 100, "roll_deg": s16(d, 3) / 100, "yaw_deg": s16(d, 5) / 100,
        "battery_grid": d[7],                       # 0..4 for this model (electricity maxGrid=4)
        "flags0": d[0],
        "selfie": (d[8] >> 3) & 1, "standby": (d[8] >> 2) & 1,
    }
    if len(d) > 9:  out["task_type"] = d[9]
    if len(d) > 10: out["pitch_strength"] = d[10]
    if len(d) > 11: out["roll_strength"] = d[11]
    if len(d) > 12: out["yaw_strength"] = d[12]
    if len(d) > 13: out["handle_level"] = d[13]
    if len(d) > 15:
        p = struct.unpack_from("<H", d, 14)[0]
        out["peripherals"] = {"focus_follower_a": (p >> 1) & 1, "focus_follower_b": (p >> 2) & 1,
                              "tracking_module": (p >> 3) & 1, "image_transmission": (p >> 4) & 1,
                              "raw": p}
    if len(d) > 16:
        out["follow_mode"] = d[16] if d[16] != 0xFF else d[0] & 7
    if len(d) > 17: out["ble_remote_state"] = d[17]
    return out
