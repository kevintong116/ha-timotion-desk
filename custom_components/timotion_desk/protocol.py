"""Frame codec for TiMotion TWD1 Bluetooth modules (protocol 1 and protocol 2).

Pure Python on purpose: no Home Assistant imports, so it can be unit tested
with the plain standard library. See docs/PROTOCOL.md for how each rule was
established.

Protocol 1 uses 5 byte frames:

    command  D9 FF <cmd> <arg> <sum>
    status   99 <status> <height hi> <height lo> <sum>

``sum`` is the sum of the first four bytes masked with 0x7F (not 0xFF).

Protocol 2 uses 8 byte command frames and 11 / 14 / 19 byte notification
frames:

    command  DD 00 <flags|cmd> <slot> <height hi> <height lo> <sens> <sum>
    status   9D <type> ... <sum>

``sum`` is the sum of bytes 2 through n-2 masked with 0x7F.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum, StrEnum

SERVICE_UUID = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NOTIFY_CHAR_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # desk -> host
WRITE_CHAR_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # host -> desk

DEVICE_NAME_PREFIX = "stand UP-"

# Factory travel of the protocol 1 desks this was developed on. The control box
# enforces its own limits; these only bound what we are willing to ask for.
HEIGHT_MIN_CM = 65
HEIGHT_MAX_CM = 130

# Fallback bounds for protocol 2 desks before 9D 00 settings are received.
P2_HEIGHT_MIN_CM = 55.0
P2_HEIGHT_MAX_CM = 140.0
# Max motor coast / encoder overshoot (cm) allowed to expand an active limit.
P2_LIMIT_OVERSHOOT_MAX_CM = 1.0
_P2_VALID_MIN_MM = 400
_P2_VALID_MAX_MM = 2000

CHECKSUM_MASK = 0x7F

_TX_HEAD = (0xD9, 0xFF)
_RX_HEAD = 0x99

CMD_STOP = 0x00
CMD_UP = 0x01
CMD_DOWN = 0x02
CMD_RESET = 0x03
CMD_TARGET = 0x04

# Protocol 1 status byte: bit 6 is always set. Bits 0/1 = moving down/up, bit 4
# = the anti-collision sensor has triggered. 0x03 on its own (with the 0x01FF
# height sentinel) means the control box is in height-reset mode.
_STATUS_DOWN = 0x01
_STATUS_UP = 0x02
_STATUS_COLLISION = 0x10
_STATUS_RESET_MODE = 0x03
_HEIGHT_SENTINEL = 0x01FF
_HEIGHT_OFFSET = 256

# Protocol 2 constants
_P2_TX_HEAD = 0xDD
_P2_RX_HEAD = 0x9D
_P2_TYPE_SETTINGS = 0x00
_P2_TYPE_STATUS1 = 0x01
_P2_TYPE_STATUS2 = 0x02
_P2_FRAME_LENGTHS = {
    _P2_TYPE_SETTINGS: 11,
    _P2_TYPE_STATUS1: 14,
    _P2_TYPE_STATUS2: 19,
}

# Initial query / wake frame understood by both protocol 1 and protocol 2.
QUERY_FRAME = bytes((0xDD, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00))

P2_CMD_STOP = 0x00
P2_CMD_UP = 0x01
P2_CMD_DOWN = 0x02
P2_CMD_RESET = 0x03
P2_CMD_MAX = 0x04
P2_CMD_MIN = 0x08

P2_FLAG_UPPER_LIMIT = 0x10
P2_FLAG_LOWER_LIMIT = 0x20
P2_FLAG_AUTO_MOVE = 0x40
P2_FLAG_STOP_AUTO = 0x80
P2_FLAGS_SETTINGS_MASK = P2_FLAG_UPPER_LIMIT | P2_FLAG_LOWER_LIMIT | P2_FLAG_AUTO_MOVE

P2_SLOT_M1 = 0x01
P2_SLOT_M2 = 0x02
P2_SLOT_M3 = 0x04
P2_SLOT_M4 = 0x08
P2_SLOT_TARGET = P2_SLOT_M1

P2_VERSION_20 = 20
P2_VERSION_21 = 21

# Protocol 2 settings / status / error bitmasks
_P2_SUPPORT_LIMITS = 0x10
_P2_SUPPORT_TTOUCH = 0x20

_P2_AT_UPPER_LIMIT = 0x20  # status byte 3
_P2_AT_LOWER_LIMIT = 0x40  # status byte 3

_P2_SENSITIVITY_MASK = 0x0F  # status byte 4
P2_SENSITIVITY_MIN = 0  # 0 = anti-collision / T-touch disabled
P2_SENSITIVITY_MAX = 9  # 1 = least sensitive .. 5 = default .. 9 = most sensitive
_P2_MOTOR_UP = 0x10          # status byte 4
_P2_MOTOR_DOWN = 0x20        # status byte 4
_P2_HANDSET_PRESSING = 0x40  # status byte 4

_P2_ERR_RESET = 0x01      # status 1 byte 8
_P2_ERR_OVERHEAT = 0x02   # status 1 byte 8
_P2_ERR_IMBALANCE = 0x04  # status 1 byte 8
_P2_ERR_COLLISION = 0x08  # status 1 byte 8
_P2_ERR_TOUCH = 0x10      # status 1 byte 8

P2_ERROR_STATES = (
    "ok",
    "reset",
    "overheat",
    "imbalance",
    "collision",
    "anti_collision",
    "unknown",
)


def p2_error_state(error: int) -> str:
    """Map a protocol 2 status-1 error bitmask to a diagnostic state key."""
    if error == 0:
        return "ok"
    if error & _P2_ERR_RESET:
        return "reset"
    if error & _P2_ERR_OVERHEAT:
        return "overheat"
    if error & _P2_ERR_IMBALANCE:
        return "imbalance"
    if error & _P2_ERR_COLLISION:
        return "collision"
    if error & _P2_ERR_TOUCH:
        return "anti_collision"
    return "unknown"


class Protocol(IntEnum):
    """TWD1 wire protocol family."""

    V1 = 1
    V2 = 2


def checksum(data: bytes) -> int:
    """Checksum over the first four bytes of a protocol 1 frame."""
    return sum(data[:4]) & CHECKSUM_MASK


def p2_checksum(body: bytes) -> int:
    """Checksum over bytes 2..end of a protocol 2 frame body (excluding tail)."""
    return sum(body[2:]) & CHECKSUM_MASK


def build_command(command: int, argument: int = 0) -> bytes:
    """Build a 5 byte protocol 1 command frame."""
    body = bytes((*_TX_HEAD, command, argument))
    return body + bytes((checksum(body),))


STOP_FRAME = build_command(CMD_STOP)
UP_FRAME = build_command(CMD_UP)
DOWN_FRAME = build_command(CMD_DOWN)
RESET_FRAME = build_command(CMD_RESET)


def valid_height(
    height_cm: float,
    min_cm: float = HEIGHT_MIN_CM,
    max_cm: float = HEIGHT_MAX_CM,
) -> bool:
    """Whether a target height is inside the range we will ever request."""
    return min_cm <= height_cm <= max_cm


def move_to_frame(height_cm: int) -> bytes:
    """Command a protocol 1 control box to drive to ``height_cm`` by itself."""
    if not valid_height(height_cm):
        raise ValueError(
            f"height must be between {HEIGHT_MIN_CM} and {HEIGHT_MAX_CM} cm"
        )
    return build_command(CMD_TARGET, height_cm)


def _decode_p2_u16(hi: int, lo: int, version: int = P2_VERSION_21) -> int:
    if version == P2_VERSION_20:
        return ((hi & 0x7F) << 7) | (lo & 0x7F)
    return (hi << 8) | lo


def _encode_p2_u16(value: int, version: int = P2_VERSION_21) -> tuple[int, int]:
    if version == P2_VERSION_20:
        return ((value >> 7) & 0x7F, value & 0x7F)
    return ((value >> 8) & 0xFF, value & 0xFF)


def _decode_mm_cm(hi: int, lo: int, version: int = P2_VERSION_21) -> float | None:
    mm = _decode_p2_u16(hi, lo, version)
    if _P2_VALID_MIN_MM <= mm <= _P2_VALID_MAX_MM:
        return round(mm / 10, 1)
    return None


def build_p2_command(
    command: int = P2_CMD_STOP,
    *,
    flags: int = 0,
    slot: int = 0,
    height_mm: int = 0,
    sensitivity: int = 0,
    stop_auto: bool = False,
    version: int = P2_VERSION_21,
) -> bytes:
    """Build an 8 byte protocol 2 command frame."""
    b2 = (
        (flags & P2_FLAGS_SETTINGS_MASK)
        | (P2_FLAG_STOP_AUTO if (stop_auto and version == P2_VERSION_21) else 0)
        | (command & 0x0F)
    )
    b3 = slot & 0xFF
    b4, b5 = _encode_p2_u16(height_mm, version)
    b6 = sensitivity & _P2_SENSITIVITY_MASK
    body = bytes((_P2_TX_HEAD, 0x00, b2, b3, b4, b5, b6))
    return body + bytes((p2_checksum(body),))


def p2_stop_frame(
    *,
    flags: int = 0,
    sensitivity: int = 0,
    stop_auto: bool = False,
    version: int = P2_VERSION_21,
) -> bytes:
    """Build a protocol 2 stop frame."""
    return build_p2_command(
        P2_CMD_STOP,
        flags=flags,
        sensitivity=sensitivity,
        stop_auto=stop_auto,
        version=version,
    )


def p2_up_frame(*, flags: int = 0, sensitivity: int = 0) -> bytes:
    """Build a protocol 2 move-up frame."""
    return build_p2_command(P2_CMD_UP, flags=flags, sensitivity=sensitivity)


def p2_down_frame(*, flags: int = 0, sensitivity: int = 0) -> bytes:
    """Build a protocol 2 move-down frame."""
    return build_p2_command(P2_CMD_DOWN, flags=flags, sensitivity=sensitivity)


def p2_reset_frame(*, flags: int = 0, sensitivity: int = 0) -> bytes:
    """Build a protocol 2 height-reset frame."""
    return build_p2_command(P2_CMD_RESET, flags=flags, sensitivity=sensitivity)


def valid_p2_sensitivity(sensitivity: int) -> bool:
    """Whether ``sensitivity`` is a valid protocol 2 collision sensitivity level (0–9)."""
    return (
        isinstance(sensitivity, int)
        and not isinstance(sensitivity, bool)
        and P2_SENSITIVITY_MIN <= sensitivity <= P2_SENSITIVITY_MAX
    )


def p2_sensitivity_frame(sensitivity: int, *, flags: int = 0) -> bytes:
    """Build a protocol 2 collision sensitivity command frame (0 = off, 1–9)."""
    if not valid_p2_sensitivity(sensitivity):
        raise ValueError(
            f"sensitivity must be an integer between {P2_SENSITIVITY_MIN} and {P2_SENSITIVITY_MAX}"
        )
    return build_p2_command(P2_CMD_STOP, flags=flags, sensitivity=sensitivity)


def p2_move_to_frame(
    height_cm: float,
    *,
    flags: int = 0,
    sensitivity: int = 0,
    min_cm: float = P2_HEIGHT_MIN_CM,
    max_cm: float = P2_HEIGHT_MAX_CM,
    slot: int = P2_SLOT_TARGET,
    version: int = P2_VERSION_21,
) -> bytes:
    """Command a protocol 2 control box to drive to ``height_cm``."""
    if not valid_height(height_cm, min_cm, max_cm):
        raise ValueError(f"height must be between {min_cm} and {max_cm} cm")
    return build_p2_command(
        P2_CMD_STOP,
        flags=flags,
        slot=slot,
        height_mm=round(height_cm * 10),
        sensitivity=sensitivity,
        version=version,
    )


class Direction(StrEnum):
    """Direction of travel reported by the desk."""

    IDLE = "idle"
    UP = "up"
    DOWN = "down"


@dataclass(frozen=True, slots=True)
class DeskStatus:
    """One decoded status frame."""

    height_cm: float | None  # None while the desk is in reset mode
    direction: Direction
    collision: bool
    reset_mode: bool
    raw: bytes = field(compare=False, repr=False, default=b"")

    @property
    def moving(self) -> bool:
        """True while the motors are running (also while reversing)."""
        return self.direction is not Direction.IDLE


@dataclass(frozen=True, slots=True)
class Protocol2Settings:
    """Decoded protocol 2 settings frame (9D 00, 11 bytes)."""

    product_id: int
    protocol_version: int
    motor_count: int
    supports_limits: bool
    supports_ttouch: bool
    default_sensitivity: int
    min_height_cm: float | None
    max_height_cm: float | None
    raw: bytes = field(compare=False, repr=False, default=b"")


@dataclass(frozen=True, slots=True)
class Protocol2Status1:
    """Decoded protocol 2 live status frame (9D 01, 14 bytes)."""

    status: DeskStatus
    flags: int
    sensitivity: int
    battery: int
    handset_pressing: bool
    at_upper_limit: bool
    at_lower_limit: bool
    error: int


@dataclass(frozen=True, slots=True)
class Protocol2Status2:
    """Decoded protocol 2 idle limits and memory slots frame (9D 02, 19 bytes)."""

    direction: Direction
    flags: int
    sensitivity: int
    battery: int
    handset_pressing: bool
    at_upper_limit: bool
    at_lower_limit: bool
    min_limit_cm: float | None
    max_limit_cm: float | None
    memories_cm: tuple[float | None, float | None, float | None, float | None]
    raw: bytes = field(compare=False, repr=False, default=b"")


def is_protocol2_frame(data: bytes) -> bool:
    """Whether ``data`` is a valid protocol 2 frame (9D 00/01/02)."""
    if len(data) < 3 or data[0] != _P2_RX_HEAD:
        return False
    expected_len = _P2_FRAME_LENGTHS.get(data[1])
    if expected_len is None or len(data) != expected_len:
        return False
    return p2_checksum(data[:-1]) == data[-1]


def parse_protocol2_frame(
    data: bytes, *, version: int = P2_VERSION_21
) -> Protocol2Settings | Protocol2Status1 | Protocol2Status2 | None:
    """Decode a protocol 2 notification frame, or return None if invalid."""
    data = bytes(data)
    if not is_protocol2_frame(data):
        return None

    kind = data[1]
    if kind == _P2_TYPE_SETTINGS:
        p2_ver = P2_VERSION_20 if ((data[3] >> 4) & 0x0F) == 0 else P2_VERSION_21
        return Protocol2Settings(
            product_id=_decode_p2_u16(data[4], data[5], p2_ver),
            protocol_version=p2_ver,
            motor_count=data[3] & 0x0F,
            supports_limits=bool(data[2] & _P2_SUPPORT_LIMITS),
            supports_ttouch=bool(data[2] & _P2_SUPPORT_TTOUCH),
            default_sensitivity=data[2] & _P2_SENSITIVITY_MASK,
            min_height_cm=_decode_mm_cm(data[6], data[7], p2_ver),
            max_height_cm=_decode_mm_cm(data[8], data[9], p2_ver),
            raw=data,
        )

    flags = data[2] & P2_FLAGS_SETTINGS_MASK
    at_upper_limit = bool(data[3] & _P2_AT_UPPER_LIMIT)
    at_lower_limit = bool(data[3] & _P2_AT_LOWER_LIMIT)
    b4 = data[4]
    sensitivity = b4 & _P2_SENSITIVITY_MASK
    handset_pressing = bool(b4 & _P2_HANDSET_PRESSING)
    direction = _p2_direction(b4)
    battery = data[5]

    if kind == _P2_TYPE_STATUS1:
        error = data[8]
        reset_mode = bool(error & _P2_ERR_RESET)
        collision = bool(error & (_P2_ERR_COLLISION | _P2_ERR_TOUCH))
        height_cm = None if reset_mode else _decode_mm_cm(data[6], data[7], version)
        return Protocol2Status1(
            status=DeskStatus(
                height_cm=height_cm,
                direction=direction,
                collision=collision,
                reset_mode=reset_mode,
                raw=data,
            ),
            flags=flags,
            sensitivity=sensitivity,
            battery=battery,
            handset_pressing=handset_pressing,
            at_upper_limit=at_upper_limit,
            at_lower_limit=at_lower_limit,
            error=error,
        )

    # _P2_TYPE_STATUS2
    return Protocol2Status2(
        direction=direction,
        flags=flags,
        sensitivity=sensitivity,
        battery=battery,
        handset_pressing=handset_pressing,
        at_upper_limit=at_upper_limit,
        at_lower_limit=at_lower_limit,
        min_limit_cm=_decode_mm_cm(data[6], data[7], version),
        max_limit_cm=_decode_mm_cm(data[8], data[9], version),
        memories_cm=(
            _decode_mm_cm(data[10], data[11], version),
            _decode_mm_cm(data[12], data[13], version),
            _decode_mm_cm(data[14], data[15], version),
            _decode_mm_cm(data[16], data[17], version),
        ),
        raw=data,
    )


def parse_status(data: bytes, *, p2_version: int = P2_VERSION_21) -> DeskStatus | None:
    """Decode a status frame (protocol 1 or protocol 2 status 1), or return None."""
    data = bytes(data)
    if len(data) == 5 and data[0] == _RX_HEAD:
        if checksum(data) != data[4]:
            return None

        status = data[1]
        raw_height = (data[2] << 8) | data[3]

        if status == _STATUS_RESET_MODE or raw_height == _HEIGHT_SENTINEL:
            # In reset mode the height field is a sentinel (255 cm), not a height.
            return DeskStatus(
                height_cm=None,
                direction=_direction(status) if status != _STATUS_RESET_MODE else Direction.IDLE,
                collision=False,
                reset_mode=True,
                raw=data,
            )

        return DeskStatus(
            height_cm=raw_height - _HEIGHT_OFFSET,
            direction=_direction(status),
            collision=bool(status & _STATUS_COLLISION),
            reset_mode=False,
            raw=data,
        )

    if len(data) == 14 and data[0] == _P2_RX_HEAD and data[1] == _P2_TYPE_STATUS1:
        parsed = parse_protocol2_frame(data, version=p2_version)
        return parsed.status if isinstance(parsed, Protocol2Status1) else None

    return None


class ProtocolState:
    """Protocol auto-detection, echoed settings, and status tracking for one desk."""

    def __init__(self, protocol: Protocol | None = None) -> None:
        self.protocol: Protocol | None = protocol
        self.status: DeskStatus | None = None
        self.status_time: float = 0.0
        self.height_time: float = 0.0
        self.p2_version: int = P2_VERSION_21
        self.p2_flags: int = 0
        self.p2_sensitivity: int = 0
        self.factory_min_cm: float | None = None
        self.factory_max_cm: float | None = None
        self.soft_min_cm: float | None = None
        self.soft_max_cm: float | None = None
        self.memories_cm: tuple[float | None, float | None, float | None, float | None] = (
            None,
            None,
            None,
            None,
        )
        self.collision_sensitivity: int | None = None
        self.p2_error: int | None = None
        self.handset_pressing: bool | None = None
        self.at_upper_limit: bool | None = None
        self.at_lower_limit: bool | None = None
        self._overshoot_min_cm: float | None = None
        self._overshoot_max_cm: float | None = None
        self._overshoot_min_base: float | None = None
        self._overshoot_max_base: float | None = None
        self._last_p2_status1_raw: bytes | None = None
        self._last_p2_status2_raw: bytes | None = None

    @property
    def _reported_min_height_cm(self) -> float | None:
        if self.soft_min_cm is not None and (self.p2_flags & P2_FLAG_LOWER_LIMIT):
            return self.soft_min_cm
        return self.factory_min_cm

    @property
    def _reported_max_height_cm(self) -> float | None:
        if self.soft_max_cm is not None and (self.p2_flags & P2_FLAG_UPPER_LIMIT):
            return self.soft_max_cm
        return self.factory_max_cm

    def _sync_effective_bounds(self) -> None:
        """Reset overshoot when reported limits change; expand on small limit overshoot."""
        base_min = self._reported_min_height_cm
        base_max = self._reported_max_height_cm
        if base_min != self._overshoot_min_base:
            self._overshoot_min_base = base_min
            self._overshoot_min_cm = None
        if base_max != self._overshoot_max_base:
            self._overshoot_max_base = base_max
            self._overshoot_max_cm = None

        height = self.status.height_cm if self.status is not None else None
        if height is None:
            return
        if (
            base_min is not None
            and height < base_min
            and base_min - height <= P2_LIMIT_OVERSHOOT_MAX_CM
        ):
            if self._overshoot_min_cm is None or height < self._overshoot_min_cm:
                self._overshoot_min_cm = height
        if (
            base_max is not None
            and height > base_max
            and height - base_max <= P2_LIMIT_OVERSHOOT_MAX_CM
        ):
            if self._overshoot_max_cm is None or height > self._overshoot_max_cm:
                self._overshoot_max_cm = height

    def feed(self, data: bytes, now: float) -> bool:
        """Process one incoming notification frame.

        Returns True when protocol, status, limits, memory slots, or diagnostics changed.
        """
        data = bytes(data)
        if len(data) == 5 and data[0] == _RX_HEAD:
            status = parse_status(data)
            if status is None:
                return False
            changed = self.protocol is not Protocol.V1 or status != self.status
            self.protocol = Protocol.V1
            self.status = status
            self.status_time = now
            if status.height_cm is not None:
                self.height_time = now
            return changed

        parsed = parse_protocol2_frame(data, version=self.p2_version)
        if parsed is None:
            return False

        prev_sig = (
            self.protocol,
            self.status,
            self.factory_min_cm,
            self.factory_max_cm,
            self.soft_min_cm,
            self.soft_max_cm,
            self.active_min_height_cm,
            self.active_max_height_cm,
            self.min_height_cm,
            self.max_height_cm,
            self.memories_cm,
            self.collision_sensitivity,
            self.p2_error,
            self.handset_pressing,
            self.at_upper_limit,
            self.at_lower_limit,
        )
        self.protocol = Protocol.V2

        if isinstance(parsed, Protocol2Settings):
            self.factory_min_cm = parsed.min_height_cm
            self.factory_max_cm = parsed.max_height_cm
            if self.collision_sensitivity is None:
                self.collision_sensitivity = parsed.default_sensitivity
            if parsed.protocol_version != self.p2_version:
                self.p2_version = parsed.protocol_version
                self._overshoot_min_cm = None
                self._overshoot_max_cm = None
                self._overshoot_min_base = None
                self._overshoot_max_base = None
                if self._last_p2_status2_raw is not None:
                    s2 = parse_protocol2_frame(self._last_p2_status2_raw, version=self.p2_version)
                    if isinstance(s2, Protocol2Status2):
                        self.soft_min_cm = (
                            s2.min_limit_cm if (s2.flags & P2_FLAG_LOWER_LIMIT) else None
                        )
                        self.soft_max_cm = (
                            s2.max_limit_cm if (s2.flags & P2_FLAG_UPPER_LIMIT) else None
                        )
                        self.memories_cm = s2.memories_cm
                if self._last_p2_status1_raw is not None:
                    s1 = parse_protocol2_frame(self._last_p2_status1_raw, version=self.p2_version)
                    if isinstance(s1, Protocol2Status1):
                        if self.status is not None and self.status.raw == self._last_p2_status2_raw:
                            self.status = DeskStatus(
                                height_cm=s1.status.height_cm,
                                direction=self.status.direction,
                                collision=self.status.collision,
                                reset_mode=self.status.reset_mode,
                                raw=self.status.raw,
                            )
                        else:
                            self.status = s1.status
        elif isinstance(parsed, Protocol2Status1):
            self._last_p2_status1_raw = data
            self.p2_flags = parsed.flags
            if not (parsed.flags & P2_FLAG_LOWER_LIMIT):
                self.soft_min_cm = None
            if not (parsed.flags & P2_FLAG_UPPER_LIMIT):
                self.soft_max_cm = None
            self.p2_sensitivity = parsed.sensitivity
            self.collision_sensitivity = parsed.sensitivity
            self.p2_error = parsed.error
            self.handset_pressing = parsed.handset_pressing
            self.at_upper_limit = parsed.at_upper_limit
            self.at_lower_limit = parsed.at_lower_limit
            self.status = parsed.status
            self.status_time = now
            if parsed.status.height_cm is not None:
                self.height_time = now
        else:
            # Protocol2Status2: preserves last known height without advancing height_time.
            self._last_p2_status2_raw = data
            self.p2_flags = parsed.flags
            self.p2_sensitivity = parsed.sensitivity
            self.collision_sensitivity = parsed.sensitivity
            self.p2_error = 0
            self.handset_pressing = parsed.handset_pressing
            self.at_upper_limit = parsed.at_upper_limit
            self.at_lower_limit = parsed.at_lower_limit
            self.soft_min_cm = (
                parsed.min_limit_cm if (parsed.flags & P2_FLAG_LOWER_LIMIT) else None
            )
            self.soft_max_cm = (
                parsed.max_limit_cm if (parsed.flags & P2_FLAG_UPPER_LIMIT) else None
            )
            self.memories_cm = parsed.memories_cm
            prev_height = self.status.height_cm if self.status is not None else None
            self.status = DeskStatus(
                height_cm=prev_height,
                direction=parsed.direction,
                collision=False,
                reset_mode=False,
                raw=parsed.raw,
            )
            self.status_time = now

        self._sync_effective_bounds()

        new_sig = (
            self.protocol,
            self.status,
            self.factory_min_cm,
            self.factory_max_cm,
            self.soft_min_cm,
            self.soft_max_cm,
            self.active_min_height_cm,
            self.active_max_height_cm,
            self.min_height_cm,
            self.max_height_cm,
            self.memories_cm,
            self.collision_sensitivity,
            self.p2_error,
            self.handset_pressing,
            self.at_upper_limit,
            self.at_lower_limit,
        )
        return new_sig != prev_sig

    @property
    def min_height_cm(self) -> float:
        """Lower height bound allowed when commanding a target height."""
        if self.protocol is Protocol.V2:
            active_min = self.active_min_height_cm
            if self.factory_min_cm is not None:
                if active_min is not None and active_min < self.factory_min_cm:
                    return active_min
                return self.factory_min_cm
            if active_min is not None:
                return active_min
            return P2_HEIGHT_MIN_CM
        return HEIGHT_MIN_CM

    @property
    def max_height_cm(self) -> float:
        """Upper height bound allowed when commanding a target height."""
        if self.protocol is Protocol.V2:
            active_max = self.active_max_height_cm
            if self.factory_max_cm is not None:
                if active_max is not None and active_max > self.factory_max_cm:
                    return active_max
                return self.factory_max_cm
            if active_max is not None:
                return active_max
            return P2_HEIGHT_MAX_CM
        return HEIGHT_MAX_CM

    @property
    def active_min_height_cm(self) -> float | None:
        """Configured lower limit when enabled, otherwise factory minimum, expanded on overshoot."""
        base = self._reported_min_height_cm
        if base is None:
            return None
        if (
            self._overshoot_min_cm is not None
            and self._overshoot_min_base == base
            and self._overshoot_min_cm < base
        ):
            return self._overshoot_min_cm
        return base

    @property
    def active_max_height_cm(self) -> float | None:
        """Configured upper limit when enabled, otherwise factory maximum, expanded on overshoot."""
        base = self._reported_max_height_cm
        if base is None:
            return None
        if (
            self._overshoot_max_cm is not None
            and self._overshoot_max_base == base
            and self._overshoot_max_cm > base
        ):
            return self._overshoot_max_cm
        return base

    @property
    def error_state(self) -> str | None:
        """Decoded protocol 2 error state, or None before status arrives."""
        if self.p2_error is None:
            return None
        return p2_error_state(self.p2_error)

    @property
    def auto_move_enabled(self) -> bool:
        """Whether the desk's memory auto-movement flag is set."""
        return self.protocol is Protocol.V2 and bool(self.p2_flags & P2_FLAG_AUTO_MOVE)

    def wake_frame(self) -> bytes:
        """Frame to request status from an idle desk."""
        return STOP_FRAME if self.protocol is Protocol.V1 else QUERY_FRAME

    def stop_frame(self, *, cancel_auto: bool = False) -> bytes:
        """Frame to stop movement (or cancel auto-movement on protocol 2.1)."""
        if self.protocol is Protocol.V2:
            return p2_stop_frame(
                flags=self.p2_flags,
                sensitivity=self.p2_sensitivity,
                stop_auto=cancel_auto,
                version=self.p2_version,
            )
        return STOP_FRAME

    def up_frame(self) -> bytes:
        """Frame to drive the desk upward while resent."""
        if self.protocol is Protocol.V2:
            return p2_up_frame(
                flags=self.p2_flags,
                sensitivity=self.p2_sensitivity,
            )
        return UP_FRAME

    def down_frame(self) -> bytes:
        """Frame to drive the desk downward while resent."""
        if self.protocol is Protocol.V2:
            return p2_down_frame(
                flags=self.p2_flags,
                sensitivity=self.p2_sensitivity,
            )
        return DOWN_FRAME

    def reset_frame(self) -> bytes:
        """Frame to trigger the control box height reset."""
        if self.protocol is Protocol.V2:
            return p2_reset_frame(
                flags=self.p2_flags,
                sensitivity=self.p2_sensitivity,
            )
        return RESET_FRAME

    def sensitivity_frame(self, sensitivity: int) -> bytes:
        """Frame to set protocol 2 collision sensitivity (0 = off, 1–9)."""
        if self.protocol is not Protocol.V2:
            raise ValueError(
                "collision sensitivity is only supported on protocol 2 desks"
            )
        return p2_sensitivity_frame(sensitivity, flags=self.p2_flags)

    def move_to_frame(self, height_cm: float) -> bytes:
        """Frame to drive the desk to ``height_cm``."""
        if self.protocol is Protocol.V2:
            return p2_move_to_frame(
                height_cm,
                flags=self.p2_flags,
                sensitivity=self.p2_sensitivity,
                min_cm=self.min_height_cm,
                max_cm=self.max_height_cm,
                version=self.p2_version,
            )
        return move_to_frame(round(height_cm))


def _direction(status: int) -> Direction:
    if status & _STATUS_UP:
        return Direction.UP
    if status & _STATUS_DOWN:
        return Direction.DOWN
    return Direction.IDLE


def _p2_direction(flags3: int) -> Direction:
    if flags3 & _P2_MOTOR_UP:
        return Direction.UP
    if flags3 & _P2_MOTOR_DOWN:
        return Direction.DOWN
    return Direction.IDLE
