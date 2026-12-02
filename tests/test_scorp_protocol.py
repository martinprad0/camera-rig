"""Offline tests for the SCORP "AK" frame codec, using notifications captured from a real gimbal.

Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import json
import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scorp-gimbal", "tools"))

from feiyu.protocol import (CmdId, CmdType, Frame, Parser, Target, build, crc16_xmodem,  # noqa: E402
                            decode_gimbal_state, joystick)

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "scorp-notify.jsonl")


def chunks():
    with open(FIXTURE) as fh:
        return [bytes.fromhex(json.loads(line)["hex"]) for line in fh]


class Codec(unittest.TestCase):
    def test_crc_check_value(self):
        self.assertEqual(crc16_xmodem(b"123456789"), 0x31C3)   # the standard CRC-16/XMODEM check

    def test_joystick_frames_match_the_documented_bytes(self):
        self.assertEqual(joystick(0, 0).hex(" "), "a5 5a 03 00 0e 00 00 05 00 00 00 00 00 00 cc 45")
        self.assertEqual(joystick(100, -50).hex(" "), "a5 5a 03 00 0e 00 00 05 00 00 64 00 ce ff 44 fd")

    def test_joystick_clamps(self):
        self.assertEqual(joystick(10_000, -10_000), joystick(255, -255))
        self.assertEqual(joystick(400, 0, cap=400)[10:12], (400).to_bytes(2, "little"))

    def test_type_lives_in_the_top_three_bits(self):
        f = next(Parser().feed(build(Target.GIMBAL_A, CmdType.GET, CmdId.DEVICE_INFO, b"\x01")))
        self.assertEqual((f.src, f.dest, f.cmd_type, f.cmd_id, f.data), (3, 0, CmdType.GET, CmdId.DEVICE_INFO, b"\x01"))


class Capture(unittest.TestCase):
    def parse(self, pieces):
        p, frames = Parser(), []
        for c in pieces:
            frames += list(p.feed(c))
        return p, frames

    def test_every_captured_frame_parses_and_round_trips(self):
        p, frames = self.parse(chunks())
        self.assertGreater(len(frames), 100)
        self.assertEqual(p.bad_crc, 0)
        self.assertEqual(len(p.buf), 0)
        for f in frames:
            self.assertEqual(next(Parser().feed(f.encode())), f)

    def test_any_chunking_gives_the_same_frames(self):
        stream = b"".join(chunks())
        _, expected = self.parse([stream])
        rnd = random.Random(7)
        for _ in range(20):
            cuts, i = [], 0
            while i < len(stream):
                n = rnd.randint(1, 40)
                cuts.append(stream[i:i + n])
                i += n
            self.assertEqual(self.parse(cuts)[1], expected)

    def test_corruption_is_counted_and_skipped(self):
        good = joystick(10, 10)
        bad = bytearray(good)
        bad[10] ^= 0xFF
        p, frames = self.parse([bytes(bad) + good])
        self.assertEqual((p.bad_crc, len(frames)), (1, 1))

    def test_gimbal_state_decodes_to_plausible_angles(self):
        _, frames = self.parse(chunks())
        states = [decode_gimbal_state(f.data) for f in frames if f.cmd_id == CmdId.GIMBAL_STATE]
        self.assertTrue(states)
        for s in states:
            for k in ("pitch_deg", "roll_deg", "yaw_deg"):
                self.assertLessEqual(abs(s[k]), 360)
            self.assertIn(s["battery_grid"], range(0, 5))


if __name__ == "__main__":
    unittest.main()
