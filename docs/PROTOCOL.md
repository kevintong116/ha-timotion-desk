# TiMotion TWD1 Bluetooth protocol

What the TiMotion **TWD1** Bluetooth module speaks, as used by the *Stand Up Pls*
phone app and by many desk brands that build on TiMotion parts. This is the
reference the integration is written against, so each statement says how it was
established.

Evidence levels used below:

- **Verified** — observed on real desks: Protocol 1 (Ergonice frame, TiMotion
  TC15S-Z73 control box, TDH18P handset, TWD1 module) and Protocol 2 (TiMotion
  TC15S control box, TDH6PR handset, TWD1 module, captured via BTSnoop logs).
- **App** — established for interoperability from the official mobile apps
  (*Stand Up Pls* and *Smart-Move*); none of their code is included here.
- **Derived** — follows from the two above but was not exercised on its own.

## Transport

A Bluetooth LE peripheral that advertises as `stand UP- NNNN` (four digits) with
the Nordic UART Service. **Verified.**

| | UUID | Properties |
|---|---|---|
| Service | `6e400001-b5a3-f393-e0a9-e50e24dcca9e` | |
| Notify (desk → host) | `6e400003-…` | notify |
| Write (host → desk) | `6e400002-…` | write, write without response |

There are no readable characteristics. The module accepts **one connection at a
time**: while the phone app (or this integration) is connected the desk stops
advertising.

It sends nothing until it has received a first frame. After any frame it streams
status at roughly 10 frames per second for as long as the link stays up. **Verified.**

## Frames

All frames are 5 bytes. The last byte is a checksum:

```
checksum = (byte0 + byte1 + byte2 + byte3) & 0x7F
```

The mask is **0x7F, not 0xFF**. It only differs when the byte sum has bit 7 set,
which is why most frames look as if a plain 8-bit sum would do. The reset-mode
status frames and the stop frame are where it matters. **Verified** (all captured
status frames and all tested command frames) and **App** (`WorkQueueKt.MASK` is 127).

### Commands (host → desk)

```
D9 FF <cmd> <arg> <checksum>
```

| cmd | meaning | arg | evidence |
|---|---|---|---|
| `00` | stop / "just give me status" | `00` | Verified |
| `01` | up (keep sending while you want to move) | `00` | Verified |
| `02` | down (same) | `00` | Verified |
| `03` | **reset** (re-measure the lowest height, see below) | `00` | App; the same state was entered from the handset (Verified) |
| `04` | move to a height | height in cm | Verified (130 → 74 cm) |

Resulting fixed frames: stop `D9 FF 00 00 58`, up `D9 FF 01 00 59`,
down `D9 FF 02 00 5A`, reset `D9 FF 03 00 5B`, and for example 74 cm
`D9 FF 04 4A 26`.

**The desk behaves like a handset button.** It keeps moving only while it keeps
receiving command frames. The app resends every 100 ms and, when the user lets go,
sends stop frames for about 600 ms. Move-to-height works the same way: resend the
`04` frame until the desk reports idle at the target.

The `arg` byte of up/down is ignored by the module (older write-ups pass the last
height there; zero works).

### Status (desk → host)

```
99 <status> <height hi> <height lo> <checksum>
height_cm = ((hi << 8) | lo) - 256
```

| status | meaning | evidence |
|---|---|---|
| `40` | idle | Verified |
| `41` | moving down | Verified |
| `42` | moving up | Verified |
| `51` / `52` | down / up **with the anti-collision flag** (bit 4, `0x10`) | Verified |
| `03` | height-reset mode; height field is the sentinel `01 FF` | Verified |

Bits: `0x40` always set, `0x01` down, `0x02` up, `0x10` collision (T-Touch
sensor tripped). On a collision the desk reverses a few centimetres, pauses, then
the move can resume; one captured example went `0x41` → `0x51` → `0x52` (up 3 cm)
→ idle → `0x41`.

Height calibration points (**Verified**): lowest 65 cm = raw `0x0141`; 74 cm =
`0x014A`; 111 cm = `0x016F`; factory top 130 cm (stops by itself). A desk that has
just been reset reports from 65 cm.

#### Reset mode

Entering the handset's reset sequence (both arrows held) produces `99 03 01 FF 1C`
(three times in one capture), followed by moves with the sentinel height while the
box drives to its lowest point and re-measures. Afterwards heights restart at the
bottom (65 cm). Memory slots were kept across a reset on the tested desk. The
phone app holds its Reset button the same way as a handset: it sends `03`
repeatedly while pressed.

## What is *not* exposed

Everything below lives in the control box / handset and **cannot be read or set
over this module**:

- the handset's memory slots (M1…M3),
- upper and lower travel limits (factory limit on the tested desk: 130 cm),
- collision sensitivity,
- the display unit.

Evidence: the module has only one write and one notify characteristic; it
answered the phone app's own "send me everything" frame (`DD 01 00 00 00 00 00 00`)
with an ordinary status frame and nothing else (**Verified**).

The phone app's own "M1/M2" are numbers stored on the phone (`SharedPreferences`
keys `m1`/`m2`); it drives to them with the move-to-height command (**App**). They
are unrelated to the handset's slots.

## Protocol 2

Newer TWD1 modules (and integrated BLE TC15S variants) speak a richer protocol
with 1 mm height resolution, hardware/user limits, and the four saved handset
memory slots.

### Handshake and checksum

- **Initial query frame (`DD 01 00 00 00 00 00 00`)**: sent after enabling
  notifications to wake the module and solicit `9D 00`, `9D 01`, and `9D 02`
  frames (**Verified**). On Protocol 1 modules this frame triggers an ordinary
  5-byte status reply (**Verified**), making it safe for auto-detection.
- **Checksum (TX & RX)**: `sum(frame[2:-1]) & 0x7F` — 7-bit masked sum over
  bytes `2` through `n - 2` (excluding header bytes `0..1` and checksum byte
  `n - 1`) (**Verified**).

### Sub-versions (2.0 vs 2.1)

The high nibble of `9D 00` byte 3 identifies the 16-bit integer encoding (**App**):

- **`20` (`(byte3 >> 4) == 0`)**: 14-bit values packed as two 7-bit bytes
  (`((hi & 0x7F) << 7) | (lo & 0x7F)`, encoded as `(mm >> 7) & 0x7F`, `mm & 0x7F`).
- **`21` (`(byte3 >> 4) != 0`, e.g. `0x12`)**: standard 16-bit big-endian
  values (`(hi << 8) | lo`), plus support for the `0x80` stop-auto-move bit.
  (**Verified** on TC15S + TDH6PR + TWD1.)

### Commands (host → desk, 8 bytes)

```
DD 00 <b2> <slot> <height_hi> <height_lo> <b6> <checksum>
```

- **Byte 2 (`b2`)**: `(flags & 0x70) | stop_auto_bit | cmd_nibble`:
  - Echoes settings bits from the desk (`0x10` upper limit set, `0x20` lower
    limit set, `0x40` memory auto-movement enabled) so commands never clear
    existing desk settings (**Verified** / **App**).
  - `0x80` (Protocol 2.1 only): cancel an active automatic memory move
    (`DD 00 F0 00 00 00 <sens> <sum>`) (**Verified**).
  - Low nibble command: `00` stop / memory move, `01` up, `02` down, `03` reset,
    `04` move to upper limit, `08` move to lower limit (**Verified** / **App**).
- **Byte 3 (`slot`)**: `00` for stop/up/down/reset; `01`/`02`/`04`/`08` for
  M1–M4 (`01` is used for move-to-target-height and does not overwrite stored
  handset memories) (**Verified** / **App**).
- **Bytes 4–5**: target height in millimetres (encoded per sub-version; `00 00`
  otherwise).
- **Byte 6 (`b6`)**: echoed t-touch sensitivity (`& 0x0F`); bits `0x10` / `0x20`
  / `0x40` optionally request Status 1 / Status 2 / Settings (**App**).

Verified command examples (with `flags = 0x70`, `sensitivity = 5`):
- Stop: `DD 00 70 00 00 00 05 75`
- Cancel auto-move (2.1): `DD 00 F0 00 00 00 05 75`
- Up / Down / Reset: `DD 00 71 00 00 00 05 76` / `DD 00 72 00 00 00 05 77` / `DD 00 73 00 00 00 05 78`
- Move to 77.4 cm (`774` mm = `0x0306`) via slot 1: `DD 00 70 01 03 06 05 7F`

**Stopping an active move:** When `flags & 0x40` (memory auto-move) is active on
Protocol 2.1, a plain `DD 00 70 ...` does not stop the move; send `DD 00 F0 ...`
(`stop_auto=True`) every 100 ms until the desk reports idle, then send normal
stop frames (`DD 00 70 ...`) (**Verified** / **App**).

**Setting collision sensitivity:** Write `DD 00 <flags> 00 00 00 <0..9> <sum>`
(where `0` disables anti-collision / t-touch and `1`–`9` adjust sensitivity from
least to most sensitive) while preserving the desk's active `flags` bits
(`0x70` mask). The official app sends the frame 5 times at 100 ms intervals and
does not gate the control on the `supports_ttouch` bit (**App**).

**Reset sequence:** Hold `DD 00 <flags|03> 00 00 00 <sens> <sum>` every 100 ms
until the desk enters reset mode (`9D 01` with `error & 0x01`), drives to its
lowest point and beeps, clears `error & 0x01`, and returns to idle; then send
normal stop frames (`DD 00 <flags> ...`). Sending a query frame
(`DD 01 00 00 00 00 00 00`) afterward refreshes the newly calibrated height if
the desk transitioned straight to `9D 02` (**App**).

### Notifications (desk → host)

All valid notifications start with `0x9D`, have length 11, 14, or 19 matching
byte 1 (`00`, `01`, `02`), and pass the 7-bit checksum (**Verified**).

#### `9D 00` — Settings (11 bytes)

- Byte 2: `& 0x0F` default sensitivity, `& 0x10` supports upper/lower limits,
  `& 0x20` supports t-touch.
- Byte 3: `(b3 >> 4)` sub-version (`0` = 2.0, else 2.1), `b3 & 0x0F` motor count.
- Bytes 4–5: product ID.
- Bytes 6–7: factory minimum height (mm).
- Bytes 8–9: factory maximum height (mm).

Captured example: `9D 00 35 12 00 04 02 94 05 1E 04` (sub-version 2.1, 2
motors, 66.0–131.0 cm). **Verified.**

#### `9D 01` — Status 1 (14 bytes, sent on query and while moving)

- Byte 2 (`flags1`): `& 0x70` active settings (`0x10` upper limit, `0x20` lower
  limit, `0x40` auto-move).
- Byte 3 (`flags2`): `0x20` at upper limit, `0x40` at lower limit.
- Byte 4 (`flags3`): `& 0x0F` sensitivity, `0x10` motor up, `0x20` motor down,
  `0x40` handset pressing.
- Byte 5: battery level (`0–100`).
- Bytes 6–7: current desk height in mm (e.g. `02 C5` = `709` mm = `70.9` cm).
- Byte 8 (`error`): `0x01` reset mode, `0x02` overheat, `0x04` imbalance,
  `0x08` collision, `0x10` t-touch anti-collision (**App**). When `0x01` is set,
  the desk is in reset mode and height is not valid.
- Bytes 9–12: per-motor fault flags (**App**).

#### `9D 02` — Status 2 (19 bytes, streamed continuously while idle)

- Bytes 2–5: same `flags1`, `flags2`, `flags3`, and `battery` as `9D 01`.
- Bytes 6–7: configured lower soft limit in mm (e.g. `02 98` = `66.4` cm).
- Bytes 8–9: configured upper soft limit in mm (e.g. `04 50` = `110.4` cm).
- Bytes 10–17: four saved handset memory slots M1–M4 (2 bytes each, mm).
  Captured example: `9D 02 70 00 05 64 02 98 04 50 02 98 02 C4 03 2B 04 51 2A`
  (limits 66.4–110.4 cm, memories 66.4 / 70.8 / 81.1 / 110.5 cm). **Verified.**

Because `9D 02` does not carry current height and an arrival can transition
directly from moving `9D 01` to idle `9D 02`, the integration preserves the
most recent `9D 01` height across `9D 02` updates while refreshing status
liveness, and re-queries `DD 01 ...` for a fresh `9D 01` height before starting
a new move after idle periods (**Verified**).

## Handset serial line (not Bluetooth)

For comparison: the handset itself talks to the control box over a serial line
(9600 baud in the community TC15 controller project, frames like
`D8 D8 FF 02 02` for up). That is a different layer from the Bluetooth module
described here and would be the way to see the handset's M buttons; it needs
hardware spliced onto the handset cable and is out of scope for this integration.

## Safety notes found the hard way

- Never send `03` while experimenting: it starts a reset.
- A frame with a wrong checksum is silently ignored, which also means a "stop"
  built with the 8-bit mask (`…D8`) does nothing. Always send `D9 FF 00 00 58`.
- A desk that did not move after a command is almost always one that is already at
  its limit, or one whose Bluetooth link is held by another client.
