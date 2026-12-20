"""Protocol tests. The status frames below were captured from a real desk
(Ergonice, TiMotion TC15S control box, TWD1 module), except the one marked as
computed; every command frame is either documented by the phone app or was
verified on that desk."""

from __future__ import annotations

import unittest

from _loader import protocol as p


def status(hex_frame: str):
    return p.parse_status(bytes.fromhex(hex_frame))


class ChecksumTests(unittest.TestCase):
    def test_mask_is_seven_bits(self):
        # Only the reset-mode frames have a byte sum with bit 7 set; they prove
        # that the mask is 0x7F and not 0xFF.
        self.assertEqual(p.checksum(bytes.fromhex("990301ff")), 0x1C)
        self.assertEqual(p.checksum(bytes.fromhex("994101ff")), 0x5A)

    def test_known_command_frames(self):
        self.assertEqual(p.build_command(p.CMD_UP, 0x63).hex(), "d9ff01633c")
        self.assertEqual(p.build_command(p.CMD_DOWN, 0x60).hex(), "d9ff02603a")
        self.assertEqual(p.build_command(p.CMD_TARGET, 0x50).hex(), "d9ff04502c")

    def test_fixed_frames(self):
        self.assertEqual(p.STOP_FRAME.hex(), "d9ff000058")
        self.assertEqual(p.UP_FRAME.hex(), "d9ff010059")
        self.assertEqual(p.DOWN_FRAME.hex(), "d9ff02005a")
        self.assertEqual(p.RESET_FRAME.hex(), "d9ff03005b")


class MoveToTests(unittest.TestCase):
    def test_verified_on_the_desk(self):
        # 74 cm: this exact frame drove the desk from 130 cm down to 74 cm.
        self.assertEqual(p.move_to_frame(74).hex(), "d9ff044a26")

    def test_range(self):
        for height in (p.HEIGHT_MIN_CM, 111, p.HEIGHT_MAX_CM):
            self.assertEqual(len(p.move_to_frame(height)), 5)
        for height in (0, 64, 131, 255, -1):
            with self.assertRaises(ValueError):
                p.move_to_frame(height)


class StatusTests(unittest.TestCase):
    def test_idle(self):
        s = status("9940016f49")
        self.assertEqual((s.height_cm, s.direction), (111, p.Direction.IDLE))
        self.assertFalse(s.moving or s.collision or s.reset_mode)

    def test_moving_down_and_up(self):
        down = status("9941016e49")
        self.assertEqual((down.height_cm, down.direction), (110, p.Direction.DOWN))
        up = status("9942014b27")
        self.assertEqual((up.height_cm, up.direction), (75, p.Direction.UP))
        self.assertTrue(up.moving)

    def test_collision_reverse(self):
        # Captured while the anti-collision sensor tripped at 75 cm.
        down = status("9951014b36")
        self.assertEqual((down.height_cm, down.direction), (75, p.Direction.DOWN))
        self.assertTrue(down.collision)
        up = status("9952014b37")
        self.assertEqual(up.direction, p.Direction.UP)
        self.assertTrue(up.collision)

    def test_reset_mode(self):
        for frame in ("990301ff1c", "994101ff5a", "994201ff5b"):
            s = status(frame)
            self.assertTrue(s.reset_mode, frame)
            self.assertIsNone(s.height_cm, frame)
        self.assertEqual(status("994101ff5a").direction, p.Direction.DOWN)

    def test_limits_and_calibration_points(self):
        self.assertEqual(status("994001411b").height_cm, 65)  # lowest
        self.assertEqual(status("9940014620").height_cm, 70)
        self.assertEqual(status("9940014a24").height_cm, 74)
        # 130 cm (factory top) is computed with the checksum rule, not captured:
        # the logged run recorded heights, not raw frames.
        self.assertEqual(status("994001825c").height_cm, 130)

    def test_rejects_garbage(self):
        self.assertIsNone(p.parse_status(b""))
        self.assertIsNone(p.parse_status(bytes(5)))
        self.assertIsNone(status("9940016f48"))  # bad checksum
        self.assertIsNone(status("9840016f49"))  # wrong head
        self.assertIsNone(status("9940016f4900"))  # wrong length

    def test_protocol2_frame_recognition(self):
        for length, kind in ((11, 0), (14, 1), (19, 2)):
            frame = bytes([0x9D, kind]) + bytes(length - 2)
            self.assertTrue(p.is_protocol2_frame(frame), length)
        self.assertFalse(p.is_protocol2_frame(bytes.fromhex("9940016f49")))
        self.assertFalse(p.is_protocol2_frame(b""))
        self.assertFalse(p.is_protocol2_frame(bytes([0x9D, 3]) + bytes(9)))

    def test_equality_ignores_raw_bytes(self):
        a = p.DeskStatus(74, p.Direction.IDLE, False, False, b"a")
        b = p.DeskStatus(74, p.Direction.IDLE, False, False, b"b")
        self.assertEqual(a, b)


class Protocol2CommandTests(unittest.TestCase):
    def test_query_and_verified_tx_frames(self):
        self.assertEqual(p.QUERY_FRAME.hex(), "dd01000000000000")
        self.assertEqual(p.p2_stop_frame(flags=0x70, sensitivity=5).hex(), "dd00700000000575")
        self.assertEqual(
            p.p2_stop_frame(flags=0x70, sensitivity=5, stop_auto=True, version=21).hex(),
            "dd00f00000000575",
        )
        self.assertEqual(p.p2_up_frame(flags=0x70, sensitivity=5).hex(), "dd00710000000576")
        self.assertEqual(p.p2_down_frame(flags=0x70, sensitivity=5).hex(), "dd00720000000577")
        self.assertEqual(p.p2_reset_frame(flags=0x70, sensitivity=5).hex(), "dd00730000000578")
        self.assertEqual(
            p.p2_move_to_frame(77.4, flags=0x70, sensitivity=5, slot=1).hex(),
            "dd0070010306057f",
        )
        self.assertEqual(
            p.p2_move_to_frame(100.5, flags=0x70, sensitivity=5, slot=2).hex(),
            "dd00700203ed0567",
        )
        self.assertEqual(
            p.p2_move_to_frame(100.5, flags=0x70, sensitivity=5, slot=4).hex(),
            "dd00700403ed0569",
        )
        self.assertEqual(
            p.p2_move_to_frame(103.0, flags=0x70, sensitivity=5, slot=4).hex(),
            "dd00700404060503",
        )
        self.assertEqual(
            p.p2_move_to_frame(82.7, flags=0x70, sensitivity=5, slot=4).hex(),
            "dd007004033b0537",
        )
        self.assertEqual(
            p.p2_move_to_frame(95.0, flags=0x30, sensitivity=0, slot=1).hex(),
            "dd00300103b6006a",
        )

    def test_protocol20_7bit_encoding_and_no_stop_auto_bit(self):
        # 950 mm -> (950 >> 7) = 7 (0x07), (950 & 0x7F) = 54 (0x36)
        frame = p.p2_move_to_frame(
            95.0,
            flags=0x70,
            sensitivity=0,
            slot=1,
            version=p.P2_VERSION_20,
        )
        self.assertEqual(frame.hex(), "dd0070010736002e")

        stop_v20 = p.p2_stop_frame(
            flags=0x70,
            sensitivity=5,
            stop_auto=True,
            version=p.P2_VERSION_20,
        )
        self.assertEqual(stop_v20.hex(), "dd00700000000575")

    def test_move_to_range(self):
        self.assertEqual(len(p.p2_move_to_frame(66.0, min_cm=66.0, max_cm=131.0)), 8)
        self.assertEqual(len(p.p2_move_to_frame(131.0, min_cm=66.0, max_cm=131.0)), 8)
        for height in (54.9, 65.9, 131.1, 140.1):
            with self.assertRaises(ValueError):
                p.p2_move_to_frame(height, min_cm=66.0, max_cm=131.0)

    def test_sensitivity_validation_and_frames(self):
        self.assertEqual(p.P2_SENSITIVITY_MIN, 0)
        self.assertEqual(p.P2_SENSITIVITY_MAX, 9)
        for level in range(10):
            self.assertTrue(p.valid_p2_sensitivity(level), level)
        for bad in (-1, 10, True, False, 5.0, "5"):
            self.assertFalse(p.valid_p2_sensitivity(bad), repr(bad))
            with self.assertRaises(ValueError):
                p.p2_sensitivity_frame(bad)

        self.assertEqual(p.p2_sensitivity_frame(0, flags=0x70).hex(), "dd00700000000070")
        self.assertEqual(p.p2_sensitivity_frame(3, flags=0x70).hex(), "dd00700000000373")
        self.assertEqual(p.p2_sensitivity_frame(5, flags=0x70).hex(), "dd00700000000575")
        self.assertEqual(p.p2_sensitivity_frame(9, flags=0x70).hex(), "dd00700000000979")
        self.assertEqual(p.p2_sensitivity_frame(3, flags=0x00).hex(), "dd00000000000303")

        # Unknown and Protocol 1 states reject sensitivity_frame
        with self.assertRaises(ValueError):
            p.ProtocolState().sensitivity_frame(5)
        v1 = p.ProtocolState()
        v1.feed(bytes.fromhex("9940016f49"), 1.0)
        with self.assertRaises(ValueError):
            v1.sensitivity_frame(5)

        # Protocol 2.1 preserves active flags
        v21 = p.ProtocolState()
        v21.feed(bytes.fromhex("9d00351200040294051e04"), 1.0)
        v21.feed(bytes.fromhex("9d017000056402c5000000000020"), 1.1)
        self.assertEqual(v21.sensitivity_frame(3).hex(), "dd00700000000373")

        # Protocol 2.0 also preserves active flags
        v20 = p.ProtocolState()
        v20.feed(bytes.fromhex("9d003502000405140a1e7c"), 1.0)
        s1_v20_body = bytes.fromhex("9d017000056407360000000000")
        v20.feed(s1_v20_body + bytes((p.p2_checksum(s1_v20_body),)), 1.1)
        self.assertEqual(v20.sensitivity_frame(0).hex(), "dd00700000000070")


class Protocol2RxTests(unittest.TestCase):
    def test_settings_frame_real_capture(self):
        s = p.parse_protocol2_frame(bytes.fromhex("9d00351200040294051e04"))
        self.assertIsInstance(s, p.Protocol2Settings)
        assert isinstance(s, p.Protocol2Settings)
        self.assertEqual(s.protocol_version, 21)
        self.assertEqual(s.motor_count, 2)
        self.assertTrue(s.supports_limits)
        self.assertTrue(s.supports_ttouch)
        self.assertEqual(s.default_sensitivity, 5)
        self.assertEqual(s.product_id, 4)
        self.assertEqual(s.min_height_cm, 66.0)
        self.assertEqual(s.max_height_cm, 131.0)
        self.assertIsNone(p.parse_status(bytes.fromhex("9d00351200040294051e04")))

    def test_settings_frame_protocol20_synthetic(self):
        # b3=0x02 => version 20, 2 motors; 660mm=(0x05, 0x14), 1310mm=(0x0a, 0x1e)
        frame = bytes.fromhex("9d003502000405140a1e7c")
        s = p.parse_protocol2_frame(frame)
        self.assertIsInstance(s, p.Protocol2Settings)
        assert isinstance(s, p.Protocol2Settings)
        self.assertEqual(s.protocol_version, 20)
        self.assertEqual(s.motor_count, 2)
        self.assertEqual(s.min_height_cm, 66.0)
        self.assertEqual(s.max_height_cm, 131.0)

    def test_status1_real_captures(self):
        idle = p.parse_protocol2_frame(bytes.fromhex("9d017000056402c5000000000020"))
        self.assertIsInstance(idle, p.Protocol2Status1)
        assert isinstance(idle, p.Protocol2Status1)
        self.assertEqual(idle.status.height_cm, 70.9)
        self.assertEqual(idle.status.direction, p.Direction.IDLE)
        self.assertFalse(idle.status.moving or idle.status.collision or idle.status.reset_mode)
        self.assertEqual(idle.flags, 0x70)
        self.assertEqual(idle.sensitivity, 5)
        self.assertEqual(idle.battery, 100)
        self.assertEqual(
            p.parse_status(bytes.fromhex("9d017000056402c5000000000020")),
            idle.status,
        )

        up_ble = p.parse_protocol2_frame(bytes.fromhex("9d0170001564037a000000000066"))
        assert isinstance(up_ble, p.Protocol2Status1)
        self.assertEqual(up_ble.status.height_cm, 89.0)
        self.assertEqual(up_ble.status.direction, p.Direction.UP)
        self.assertTrue(up_ble.status.moving)
        self.assertFalse(up_ble.handset_pressing)

        down_ble = p.parse_protocol2_frame(bytes.fromhex("9d017200256402c3000000000040"))
        assert isinstance(down_ble, p.Protocol2Status1)
        self.assertEqual(down_ble.status.height_cm, 70.7)
        self.assertEqual(down_ble.status.direction, p.Direction.DOWN)
        self.assertTrue(down_ble.status.moving)
        self.assertFalse(down_ble.handset_pressing)

        up_handset = p.parse_protocol2_frame(bytes.fromhex("9d017000556402fd000000000028"))
        assert isinstance(up_handset, p.Protocol2Status1)
        self.assertEqual(up_handset.status.height_cm, 76.5)
        self.assertEqual(up_handset.status.direction, p.Direction.UP)
        self.assertTrue(up_handset.handset_pressing)

        down_handset = p.parse_protocol2_frame(bytes.fromhex("9d0170006564030200000000003e"))
        assert isinstance(down_handset, p.Protocol2Status1)
        self.assertEqual(down_handset.status.height_cm, 77.0)
        self.assertEqual(down_handset.status.direction, p.Direction.DOWN)
        self.assertTrue(down_handset.handset_pressing)

    def test_status1_error_flags(self):
        def make_s1(err: int, b4: int = 0x25, h_hi: int = 0x02, h_lo: int = 0xC5) -> bytes:
            body = bytes((0x9D, 0x01, 0x70, 0x00, b4, 0x64, h_hi, h_lo, err, 0, 0, 0, 0))
            return body + bytes((p.p2_checksum(body),))

        collision = p.parse_status(make_s1(0x08))
        assert collision is not None
        self.assertTrue(collision.collision)
        self.assertFalse(collision.reset_mode)
        self.assertEqual(collision.height_cm, 70.9)

        ttouch = p.parse_status(make_s1(0x10))
        assert ttouch is not None
        self.assertTrue(ttouch.collision)
        self.assertFalse(ttouch.reset_mode)

        reset = p.parse_status(make_s1(0x01))
        assert reset is not None
        self.assertTrue(reset.reset_mode)
        self.assertIsNone(reset.height_cm)
        self.assertEqual(reset.direction, p.Direction.DOWN)

    def test_status2_real_captures_and_unset_memories(self):
        normal = p.parse_protocol2_frame(
            bytes.fromhex("9d027000056402980450029802c4032b04512a")
        )
        self.assertIsInstance(normal, p.Protocol2Status2)
        assert isinstance(normal, p.Protocol2Status2)
        self.assertEqual(normal.min_limit_cm, 66.4)
        self.assertEqual(normal.max_limit_cm, 110.4)
        self.assertEqual(normal.memories_cm, (66.4, 70.8, 81.1, 110.5))
        self.assertFalse(normal.at_upper_limit or normal.at_lower_limit)
        self.assertIsNone(p.parse_status(bytes.fromhex("9d027000056402980450029802c4032b04512a")))

        at_upper = p.parse_protocol2_frame(
            bytes.fromhex("9d027020056402980450029802c4032b04514a")
        )
        assert isinstance(at_upper, p.Protocol2Status2)
        self.assertTrue(at_upper.at_upper_limit)
        self.assertFalse(at_upper.at_lower_limit)

        at_lower = p.parse_protocol2_frame(
            bytes.fromhex("9d027040056402980450029802c4032b04516a")
        )
        assert isinstance(at_lower, p.Protocol2Status2)
        self.assertTrue(at_lower.at_lower_limit)
        self.assertFalse(at_lower.at_upper_limit)

        body = bytes.fromhex("9d02400005640000000002980000032b0000")
        unset = p.parse_protocol2_frame(body + bytes((p.p2_checksum(body),)))
        assert isinstance(unset, p.Protocol2Status2)
        self.assertIsNone(unset.min_limit_cm)
        self.assertIsNone(unset.max_limit_cm)
        self.assertEqual(unset.memories_cm, (66.4, None, 81.1, None))

    def test_rejects_bad_and_captured_noise_frames(self):
        for hx in (
            "9d00351200040294051e05",  # bad checksum
            "9d017000056402c5000000000021",  # bad checksum
            "9d027000056402980450029802c4032b04512b",  # bad checksum
            "9d017000056402c50000000000",  # wrong length
            "990200000000000000989803034242",  # real capture noise
            "9d0200000000000000989803034242",  # real capture noise (15B)
            "9d600300000000000000989803035656",  # real capture noise (16B)
        ):
            raw = bytes.fromhex(hx)
            self.assertFalse(p.is_protocol2_frame(raw), hx)
            self.assertIsNone(p.parse_protocol2_frame(raw), hx)
            self.assertIsNone(p.parse_status(raw), hx)


class ProtocolStateTests(unittest.TestCase):
    def test_protocol1_autodetection(self):
        state = p.ProtocolState()
        self.assertTrue(state.feed(bytes.fromhex("9940016f49"), 10.0))
        self.assertIs(state.protocol, p.Protocol.V1)
        self.assertEqual(state.wake_frame(), p.STOP_FRAME)
        self.assertEqual((state.min_height_cm, state.max_height_cm), (65, 130))
        self.assertEqual(state.status_time, 10.0)
        self.assertEqual(state.height_time, 10.0)
        self.assertEqual(state.move_to_frame(74).hex(), "d9ff044a26")

    def test_protocol2_handshake_and_9d02_height_freshness(self):
        state = p.ProtocolState()
        # 9D 02 arrives first
        self.assertTrue(
            state.feed(bytes.fromhex("9d027000056402980450029802c4032b04512a"), 1.0)
        )
        self.assertIs(state.protocol, p.Protocol.V2)
        self.assertEqual(state.status_time, 1.0)
        self.assertEqual(state.height_time, 0.0)
        self.assertIsNone(state.status.height_cm)

        # 9D 00 settings
        self.assertTrue(state.feed(bytes.fromhex("9d00351200040294051e04"), 1.1))
        self.assertEqual((state.min_height_cm, state.max_height_cm), (66.0, 131.0))
        self.assertEqual((state.active_min_height_cm, state.active_max_height_cm), (66.4, 110.4))
        self.assertEqual(state.memories_cm, (66.4, 70.8, 81.1, 110.5))

        # 9D 01 live status
        self.assertTrue(state.feed(bytes.fromhex("9d017000056402c5000000000020"), 1.2))
        self.assertEqual(state.status.height_cm, 70.9)
        self.assertEqual(state.status_time, 1.2)
        self.assertEqual(state.height_time, 1.2)

        # 9D 02 refreshes status_time, preserves height_cm, and does NOT advance height_time;
        # no observable entity fields changed, so feed() returns False.
        self.assertFalse(
            state.feed(bytes.fromhex("9d027000056402980450029802c4032b04512a"), 5.0)
        )
        self.assertEqual(state.status.height_cm, 70.9)
        self.assertEqual(state.status_time, 5.0)
        self.assertEqual(state.height_time, 1.2)
        self.assertFalse(
            state.feed(bytes.fromhex("9d027000056402980450029802c4032b04512a"), 5.1)
        )
        self.assertEqual(state.status_time, 5.1)
        self.assertEqual(state.height_time, 1.2)

    def test_direct_moving_9d01_to_idle_9d02_and_collision_clear(self):
        state = p.ProtocolState()
        # Moving down with collision at 82.7 cm
        body = bytes.fromhex("9d0170002564033b0800000000")
        self.assertTrue(state.feed(body + bytes((p.p2_checksum(body),)), 2.0))
        assert state.status is not None
        self.assertEqual(state.status.height_cm, 82.7)
        self.assertTrue(state.status.moving)
        self.assertTrue(state.status.collision)

        # Transitions directly to 9D 02 idle: preserves 82.7 cm, clears moving & collision
        self.assertTrue(
            state.feed(bytes.fromhex("9d027000056402980450029802c4032b04512a"), 2.1)
        )
        self.assertEqual(state.status.height_cm, 82.7)
        self.assertEqual(state.status.direction, p.Direction.IDLE)
        self.assertFalse(state.status.moving)
        self.assertFalse(state.status.collision)

    def test_protocol20_redecodes_earlier_frames_when_9d00_arrives_later(self):
        state = p.ProtocolState()
        # 7-bit packed 950mm = (0x07, 0x36), 660mm = (0x05, 0x14), 1310mm = (0x0A, 0x1E)
        s1_body = bytes.fromhex("9d017000056407360000000000")
        s1_v20 = s1_body + bytes((p.p2_checksum(s1_body),))
        s2_body = bytes.fromhex("9d027000056405140a1e0514000000000000")
        s2_v20 = s2_body + bytes((p.p2_checksum(s2_body),))

        # Before 9D 00 arrives, default version is 21, so 07 36 would read 1846mm (184.6cm)
        state.feed(s1_v20, 1.0)
        state.feed(s2_v20, 1.1)
        self.assertEqual(state.status.height_cm, 184.6)

        # Now 9D 00 arrives identifying version 20
        settings_v20 = bytes.fromhex("9d003502000405140a1e7c")
        self.assertTrue(state.feed(settings_v20, 1.2))
        self.assertEqual(state.p2_version, p.P2_VERSION_20)
        self.assertEqual(state.status.height_cm, 95.0)
        self.assertEqual(state.status.direction, p.Direction.IDLE)
        self.assertEqual(state.soft_min_cm, 66.0)
        self.assertEqual(state.soft_max_cm, 131.0)
        self.assertEqual(state.memories_cm, (66.0, None, None, None))

    def test_settings_echo_and_cancel_auto_frames(self):
        state = p.ProtocolState()
        state.feed(bytes.fromhex("9d00351200040294051e04"), 1.0)
        state.feed(bytes.fromhex("9d017000056402c5000000000020"), 1.1)

        self.assertEqual(state.stop_frame().hex(), "dd00700000000575")
        self.assertEqual(state.stop_frame(cancel_auto=True).hex(), "dd00f00000000575")
        self.assertEqual(state.up_frame().hex(), "dd00710000000576")
        self.assertEqual(state.down_frame().hex(), "dd00720000000577")
        self.assertEqual(state.reset_frame().hex(), "dd00730000000578")
        self.assertEqual(state.move_to_frame(77.4).hex(), "dd0070010306057f")

    def test_protocol1_up_and_down_frames(self):
        state = p.ProtocolState()
        state.feed(bytes.fromhex("9940016f49"), 1.0)

        self.assertEqual(state.up_frame().hex(), "d9ff010059")
        self.assertEqual(state.down_frame().hex(), "d9ff02005a")

    def test_p2_error_state_mapping_and_precedence(self):
        self.assertEqual(p.p2_error_state(0x00), "ok")
        self.assertEqual(p.p2_error_state(0x01), "reset")
        self.assertEqual(p.p2_error_state(0x02), "overheat")
        self.assertEqual(p.p2_error_state(0x04), "imbalance")
        self.assertEqual(p.p2_error_state(0x08), "collision")
        self.assertEqual(p.p2_error_state(0x10), "anti_collision")
        self.assertEqual(p.p2_error_state(0x20), "unknown")
        self.assertEqual(p.p2_error_state(0x01 | 0x08), "reset")
        self.assertEqual(p.p2_error_state(0x02 | 0x10), "overheat")
        self.assertEqual(p.p2_error_state(0x04 | 0x10), "imbalance")

    def test_protocol2_diagnostic_field_tracking_and_feed_changes(self):
        state = p.ProtocolState()
        self.assertIsNone(state.collision_sensitivity)
        self.assertIsNone(state.p2_error)
        self.assertIsNone(state.error_state)
        self.assertIsNone(state.handset_pressing)
        self.assertIsNone(state.at_upper_limit)
        self.assertIsNone(state.at_lower_limit)

        # 9D 00 settings populates default sensitivity
        self.assertTrue(state.feed(bytes.fromhex("9d00351200040294051e04"), 1.0))
        self.assertEqual(state.collision_sensitivity, 5)
        self.assertIsNone(state.error_state)

        # 9D 01 with handset pressing, upper limit, overheat error (0x02), sensitivity=3
        s1_body = bytes.fromhex("9d017020436402c50200000000")
        s1_frame = s1_body + bytes((p.p2_checksum(s1_body),))
        self.assertTrue(state.feed(s1_frame, 1.1))
        self.assertEqual(state.collision_sensitivity, 3)
        self.assertEqual(state.p2_error, 0x02)
        self.assertEqual(state.error_state, "overheat")
        self.assertTrue(state.handset_pressing)
        self.assertTrue(state.at_upper_limit)
        self.assertFalse(state.at_lower_limit)

        # 9D 00 arriving later does not overwrite live sensitivity from Status 1
        self.assertFalse(state.feed(bytes.fromhex("9d00351200040294051e04"), 1.2))
        self.assertEqual(state.collision_sensitivity, 3)

        # Idle 9D 02 clears error back to "ok", updates handset/limits/sensitivity
        self.assertTrue(
            state.feed(bytes.fromhex("9d027040056402980450029802c4032b04516a"), 1.3)
        )
        self.assertEqual(state.collision_sensitivity, 5)
        self.assertEqual(state.p2_error, 0)
        self.assertEqual(state.error_state, "ok")
        self.assertFalse(state.handset_pressing)
        self.assertFalse(state.at_upper_limit)
        self.assertTrue(state.at_lower_limit)

        # Repeating identical 9D 02 returns False; changing just lower-limit flag returns True
        self.assertFalse(
            state.feed(bytes.fromhex("9d027040056402980450029802c4032b04516a"), 1.4)
        )
        self.assertTrue(
            state.feed(bytes.fromhex("9d027000056402980450029802c4032b04512a"), 1.5)
        )
        self.assertFalse(state.at_lower_limit)

        # Flipping only handset_pressing on 9D 02 returns True
        s2_handset = bytes.fromhex("9d027000456402980450029802c4032b0451")
        self.assertTrue(state.feed(s2_handset + bytes((p.p2_checksum(s2_handset),)), 1.6))
        self.assertTrue(state.handset_pressing)

    @staticmethod
    def _s1_frame(height_cm: float, *, flags: int = 0x70, b4: int = 0x05) -> bytes:
        mm = round(height_cm * 10)
        body = bytes((0x9D, 0x01, flags, 0x00, b4, 0x64, mm >> 8, mm & 0xFF, 0, 0, 0, 0, 0))
        return body + bytes((p.p2_checksum(body),))

    @staticmethod
    def _s2_frame(
        soft_min_cm: float | None,
        soft_max_cm: float | None,
        *,
        flags: int = 0x70,
        b3: int = 0x00,
    ) -> bytes:
        lo_mm = round(soft_min_cm * 10) if soft_min_cm is not None else 0
        hi_mm = round(soft_max_cm * 10) if soft_max_cm is not None else 0
        body = bytes(
            (
                0x9D,
                0x02,
                flags,
                b3,
                0x05,
                0x64,
                lo_mm >> 8,
                lo_mm & 0xFF,
                hi_mm >> 8,
                hi_mm & 0xFF,
                0x02,
                0x98,
                0x02,
                0xC4,
                0x03,
                0x2B,
                0x04,
                0x51,
            )
        )
        return body + bytes((p.p2_checksum(body),))

    def test_soft_limit_overshoot_expands_effective_bounds_and_keeps_raw_height(self):
        state = p.ProtocolState()
        state.feed(bytes.fromhex("9d00351200040294051e04"), 1.0)  # factory 66.0..131.0
        s2_110_5 = self._s2_frame(66.4, 110.5)
        state.feed(s2_110_5, 1.1)
        self.assertEqual((state.active_min_height_cm, state.active_max_height_cm), (66.4, 110.5))

        # 1 mm upper coast (110.6 cm vs 110.5 cm soft limit) expands active_max, preserves raw height
        self.assertTrue(state.feed(self._s1_frame(110.6), 1.2))
        self.assertEqual(state.status.height_cm, 110.6)
        self.assertEqual(state.active_max_height_cm, 110.6)

        # Repeating unchanged 9D 02 returns False and keeps expanded 110.6 cm
        self.assertFalse(state.feed(s2_110_5, 1.3))
        self.assertEqual(state.active_max_height_cm, 110.6)

        # Moving back down to 80.0 keeps expanded upper bound 110.6
        self.assertTrue(state.feed(self._s1_frame(80.0), 1.4))
        self.assertEqual(state.active_max_height_cm, 110.6)

        # Lower limit overshoot (66.3 cm vs 66.4 cm soft limit) expands active_min symmetrically
        self.assertTrue(state.feed(self._s1_frame(66.3), 1.5))
        self.assertEqual(state.status.height_cm, 66.3)
        self.assertEqual((state.active_min_height_cm, state.active_max_height_cm), (66.3, 110.6))

    def test_overshoot_expands_regardless_of_9d01_9d02_arrival_order(self):
        state = p.ProtocolState()
        state.feed(bytes.fromhex("9d00351200040294051e04"), 1.0)
        self.assertTrue(state.feed(self._s1_frame(110.6), 1.1))
        self.assertEqual(state.active_max_height_cm, 131.0)

        self.assertTrue(state.feed(self._s2_frame(66.4, 110.5), 1.2))
        self.assertEqual(state.status.height_cm, 110.6)
        self.assertEqual(state.active_max_height_cm, 110.6)

    def test_out_of_tolerance_overshoot_does_not_expand_bounds(self):
        state = p.ProtocolState()
        state.feed(bytes.fromhex("9d00351200040294051e04"), 1.0)
        state.feed(self._s2_frame(66.4, 110.5), 1.1)

        # Exceeds P2_LIMIT_OVERSHOOT_MAX_CM (1.0 cm) -> do not expand active_max
        self.assertTrue(state.feed(self._s1_frame(112.0), 1.2))
        self.assertEqual(state.status.height_cm, 112.0)
        self.assertEqual(state.active_max_height_cm, 110.5)

    def test_factory_limit_overshoot_expands_effective_and_command_bounds(self):
        state = p.ProtocolState()
        state.feed(bytes.fromhex("9d00351200040294051e04"), 1.0)  # factory 66.0..131.0
        state.feed(self._s2_frame(None, None, flags=0x40), 1.1)
        self.assertEqual((state.min_height_cm, state.max_height_cm), (66.0, 131.0))

        self.assertTrue(state.feed(self._s1_frame(131.1, flags=0x40), 1.2))
        self.assertEqual(state.active_max_height_cm, 131.1)
        self.assertEqual(state.max_height_cm, 131.1)
        self.assertEqual(len(state.move_to_frame(131.1)), 8)

        self.assertTrue(state.feed(self._s1_frame(65.9, flags=0x40), 1.3))
        self.assertEqual(state.active_min_height_cm, 65.9)
        self.assertEqual(state.min_height_cm, 65.9)
        self.assertEqual(len(state.move_to_frame(65.9)), 8)

    def test_syncs_limit_changes_and_disabled_flags_reset_overshoot(self):
        state = p.ProtocolState()
        state.feed(bytes.fromhex("9d00351200040294051e04"), 1.0)  # factory 66.0..131.0
        state.feed(self._s2_frame(66.4, 110.5), 1.1)
        state.feed(self._s1_frame(110.6), 1.2)
        state.feed(self._s1_frame(66.3), 1.3)
        self.assertEqual((state.active_min_height_cm, state.active_max_height_cm), (66.3, 110.6))

        # Raising upper soft limit to 120.0 syncs immediately and resets old overshoot
        self.assertTrue(state.feed(self._s2_frame(66.4, 120.0), 1.4))
        self.assertEqual((state.active_min_height_cm, state.active_max_height_cm), (66.3, 120.0))

        # Lowering upper soft limit to 105.0 while desk is at 80.0 shrinks active_max down to 105.0
        state.feed(self._s1_frame(80.0), 1.5)
        self.assertTrue(state.feed(self._s2_frame(66.4, 105.0), 1.6))
        self.assertEqual((state.active_min_height_cm, state.active_max_height_cm), (66.3, 105.0))

        # Clearing upper-limit flag in 9D 01 immediately reverts active_max to factory_max (131.0)
        self.assertTrue(state.feed(self._s1_frame(80.0, flags=0x60), 1.7))
        self.assertIsNone(state.soft_max_cm)
        self.assertEqual((state.active_min_height_cm, state.active_max_height_cm), (66.3, 131.0))

        # Clearing lower-limit flag in 9D 02 immediately reverts active_min to factory_min (66.0)
        self.assertTrue(state.feed(self._s2_frame(66.4, 105.0, flags=0x40), 1.8))
        self.assertIsNone(state.soft_min_cm)
        self.assertIsNone(state.soft_max_cm)
        self.assertEqual((state.active_min_height_cm, state.active_max_height_cm), (66.0, 131.0))


if __name__ == "__main__":
    unittest.main()
