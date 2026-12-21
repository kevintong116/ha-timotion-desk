# TiMotion Desk

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

Control and follow a **sit-stand desk with a TiMotion TWD1 Bluetooth module** from Home Assistant: live height, whether it is moving, collision events, named height presets (as many as you like) and move-to-height. Desks that advertise as `stand UP- NNNN` and are driven by the *Stand Up Pls* app use this module, whatever brand is on the frame.

> **Unofficial.** Not affiliated with or endorsed by TiMOTION, any desk brand, Home Assistant, Nabu Casa or the Open Home Foundation. See [NOTICE](NOTICE).

> **Status: early.** Built from protocols reverse-engineered and verified on real desks (Protocol 1: TiMotion TC15S-Z73, TDH18P handset; Protocol 2: TiMotion TC15S, TDH6PR handset). The protocol layer and the movement safety logic have unit tests built from real captured frames. See [docs/PROTOCOL.md](docs/PROTOCOL.md) for exactly what is known and how.

## Supported desks

**Desks with a TiMotion TWD1 Bluetooth module speaking either "protocol 1" or "protocol 2" are supported** (detected automatically on connect):

- **Protocol 1** (5-byte `99` / `D9` frames): 1 cm height resolution, height/direction/collision/reset status, and move-to-height within 65–130 cm.
- **Protocol 2** (sub-versions 2.0 and 2.1; 11/14/19-byte `9D` and 8-byte `DD` frames): 0.1 cm (1 mm) height resolution, hardware min/max bounds, diagnostic soft-limit sensors, and reading the handset's saved memory slots (M1–M4).

Not supported: other desk brands' Bluetooth modules (Linak, IKEA Idåsen, Jiecang, Desky, …). Home Assistant has or can load separate integrations for those.

## Features

- **Cover**: raise, lower, stop, and 0–100% height positioning across the desk's travel limits (`mdi:desk`), ready for Home Assistant dashboards and custom desk cards.
- **Sensors**: *Height* (cm; 1 cm on protocol 1, 0.1 cm on protocol 2), *State* (idle, moving up, moving down, reset mode), and on protocol 2 diagnostic *Minimum height* / *Maximum height* limits, *Error*, and *Memory 1*–*Memory 4*.
- **Binary sensors**: *Moving*, *Collision* (the anti-collision sensor tripped), *Connected* (diagnostic), and on protocol 2 diagnostic *Handset pressing*, *Lower limit reached*, and *Upper limit reached*.
- **Select** *Preset*: pick a named height (or *Memory 1*–*Memory 4* read from a protocol 2 desk) and the desk drives there. It shows the current preset when the desk is within 1 cm of one.
- **Numbers**: *Target height* (type any height within the desk's bounds — 65–130 cm on protocol 1, or the desk's reported range in 0.1 cm steps on protocol 2; shows the target while moving) and, on protocol 2, *Collision sensitivity* (configuration slider, `0` = off, `1`–`9`).
- **Button**: diagnostic *Reset height* (disabled by default); stop is built into the *Cover* entity.
- Live updates also when the desk is moved with the **handset**.

## Presets

Presets are not limited to the handset's memory buttons and are kept in Home Assistant:

1. *Settings → Devices & services → TiMotion Desk → Configure*.
2. **Add a preset**: a name and a height. Add as many as you need.
3. Edit or remove them from the same menu.

They show up in the *Preset* dropdown immediately. On **protocol 1** desks, the handset's own memory slots live in the control box and **cannot be read over Bluetooth**; if you want the same heights, add them as presets by hand. On **protocol 2** desks, saved handset slots (*Memory 1*–*Memory 4*) are read automatically and appear in the *Preset* dropdown alongside your custom presets.

## Requirements

| | |
|---|---|
| Home Assistant | 2026.10 or newer |
| Bluetooth | A Bluetooth adapter or ESPHome Bluetooth proxy in range of the desk (a connectable one) |
| Desk | A TiMotion **TWD1** module speaking *protocol 1* or *protocol 2* (advertises `stand UP- NNNN`), see [Supported desks](#supported-desks) |

## Installation

1. Open the **Marketplace** (*Settings → Marketplace*, formerly HACS), add `https://github.com/kevintong116/ha-timotion-desk` as a custom repository of type **Integration**, download it and restart Home Assistant.
2. The desk is discovered automatically; confirm it under *Settings → Devices & services*. Or add it by hand: *Add integration → TiMotion Desk*.

Close the *Stand Up Pls* phone app first: **the desk accepts only one Bluetooth connection**.

## Dashboard card

To control the desk from a Home Assistant dashboard, consider using [timotion-desk-card](https://github.com/kevintong116/timotion-desk-card) (installable via the Home Assistant Marketplace / HACS as a custom Dashboard repository). It adds an animated desk card with live height, press-and-hold up/down controls, a stop button while moving, and height presets.

Example configuration (replace `stand_up_1234` with your desk's entity prefix):

```yaml
type: custom:timotion-desk-card
name: Standing Desk
desk: cover.stand_up_1234
height_sensor: sensor.stand_up_1234_height
height_number_entity: number.stand_up_1234_target_height  # Recommended for exact preset targeting
min_height_sensor: sensor.stand_up_1234_minimum_height    # Optional (protocol 2)
max_height_sensor: sensor.stand_up_1234_maximum_height    # Optional (protocol 2)
connection_sensor: binary_sensor.stand_up_1234_connected  # Optional (only with Keep connected on)
moving_sensor: binary_sensor.stand_up_1234_moving         # Optional
presets:
  - label: Standing
    target: 108.5
  - label: Sitting
    target: 76.2
```

Setting `height_number_entity` gives exact `0.1 cm` (protocol 2) / `1 cm` (protocol 1) preset positioning instead of 1% cover rounding. Omit `connection_sensor` if you turn *Keep connected* off so the card stays interactive while idle.

## Keep connected

By default Home Assistant keeps the connection open so height and handset moves show up live. That locks the phone app out. Turn *Keep connected* off in *Configure → Connection* and Home Assistant connects only to send a command and lets go after 30 seconds; the sensors then update only while it is connected.

## Safety

- Movement uses the desk's own up/down or move-to-height commands, resent every 0.1 s like a held handset button, and always ends with stop frames (including auto-movement cancellation on protocol 2.1).
- A move is aborted if the collision sensor trips, a handset button is pressed (protocol 2), the desk moves the wrong way, the desk reports nothing for 3 s, or after 60 s.
- Heights are bounded to 65–130 cm on protocol 1 or the control box's reported travel limits on protocol 2, and the control box enforces its own limits.
- The *Reset height* button re-measures the desk's lowest point exactly like holding both handset arrows. Leave it disabled unless you need it.
- Keep the desk clear when you move it from automations. The collision sensor is the only obstacle protection.

## Troubleshooting

- **Not discovered / "not in range"**: the desk stops advertising while another client is connected. Close the phone app, wait a few seconds.
- **No height**: the module only starts streaming after its first command; the integration sends a stop frame on connect. If *Connected* is on but there is no height, reload the integration.
- **Height looks offset**: run a reset from the handset (both arrows) so the control box re-measures.

## Development

```bash
python -m unittest discover -s tests -v
```

The codec ([`protocol.py`](custom_components/timotion_desk/protocol.py)) and the movement supervisor ([`motion.py`](custom_components/timotion_desk/motion.py)) have no Home Assistant imports and are covered by the tests. Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/); releases are cut by release-please.

## License

Apache-2.0, see [LICENSE](LICENSE).
