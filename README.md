# ChefsTemp ProTemp S1 for Home Assistant

> ⚠️ **UNOFFICIAL, COMMUNITY-MADE PROJECT.** This integration is **not
> supported, endorsed, or approved by ChefsTemp** in any way. No ChefsTemp
> affiliation, no ChefsTemp support channel. "ChefsTemp" and "ProTemp" are
> trademarks of their owners. **Use at your own risk.**

Grill and probe temperatures from a **ChefsTemp ProTemp S1** base station, and
control of its **Breezo fan**, as Home Assistant entities.

## Choose how Home Assistant reaches your S1

| Mode | Temperatures | Fan control | Needs |
|---|---|---|---|
| **Local (Bluetooth)** | yes | yes | Bluetooth adapter or ESPHome Bluetooth proxy near the S1. No account, no internet. |
| **Cloud (Wi-Fi)** | yes | no | The S1 on your Wi-Fi, and your ChefsTemp account. |
| **Hybrid** | yes (from the cloud) | yes (Bluetooth) | Both of the above. |

You also choose **°C or °F** when you set up. It is the default unit for the
temperature entities and the fan's target temperature (you can still change it
per entity in Home Assistant).

### Important limitation (Local and Hybrid)

The S1 accepts **one Bluetooth connection at a time**. While Home Assistant is
connected, **the ChefsTemp phone app cannot connect**. To use the app, turn off
the **Bluetooth connection** switch in Home Assistant; turn it on again to give
control back. Cloud mode has no such limit.

## What you get

| Entity | Notes |
|---|---|
| Ambient temperature | The base's own probe. Unavailable while the S1 is off. |
| Sensor 1 temperature | 0.1° resolution. Unavailable while the probe is unplugged. |
| Sensors 2–4 temperature | One per probe channel (CH2–CH4). Unavailable while the probe is unplugged. |
| Online | On while the S1 is connected and sending. |
| Fan (switch) | Local and Hybrid. Starts the fan with the settings below, or stops it. |
| Fan mode, Fan blowing, Fan duration, Fan target temperature | Local and Hybrid. *Timer* mode blows for the duration (continuous or breathing); *Temperature* mode blows whenever the grill is below the target. Changing a setting while the fan runs applies it immediately. |
| Bluetooth connection (switch) | Local and Hybrid. Off = Home Assistant lets go so the phone app can connect. |

### Fan safety

* The fan only ever starts from **your explicit action** (the switch, a button,
  a service call you configured). Nothing in the integration starts it by itself.
* Bluetooth to the S1 has **no authentication**: anyone within radio range can
  send it commands. That is the manufacturer's design and cannot be changed
  here. Do not automate the fan to start unattended.
* A fan command is only treated as successful when the S1 confirms it. The
  fan's switch shows *unknown* (never "off") until the S1 has reported its state.

## How it works, and what it sends where

**Bluetooth (Local, Hybrid):** Home Assistant connects to the S1 over Bluetooth
and reads its notifications. Nothing leaves your home. Commands are sent only
for the fan, only when you ask.

**Cloud (Cloud, Hybrid):** The S1 also keeps a connection to the manufacturer's
server, and the ChefsTemp app reads temperatures from it. This integration does
the same: it signs in with **your** ChefsTemp account and listens for **your**
device's messages.

* Your account name and password are typed once into Home Assistant and stored
  in Home Assistant's own config storage (not encrypted, like every integration's
  settings). They are sent to the manufacturer's server, and nowhere else.
* The cloud part is **read-only** and subscribes only to your own device's topic.
* **The S1 is only online while you grill, so the integration is polite:** it
  checks locally (a ping on your own network) whether the S1 is switched on and
  contacts the server only then. While the S1 is off, nothing is sent. Attempts
  are rate-limited with exponential backoff, and a refused login is never
  retried (Home Assistant asks you to sign in again).

### Security note you should know about

The manufacturer's server uses **unencrypted MQTT** (port 1883). Your account
password therefore crosses the internet in clear text, exactly as it does for
the S1 base and the official app. This integration cannot fix that. Use a
password that you do not use anywhere else. (Local mode avoids the cloud, and
the account, entirely.)

## Requirements

* **Local / Hybrid:** Home Assistant's Bluetooth integration with an adapter or
  proxy within range of the S1.
* **Cloud / Hybrid:** Home Assistant on the **same local network** as the S1 (for
  presence detection and discovery), and a ChefsTemp account that already works
  in the official app, with the S1 added.

## Installation

**HACS (custom repository):** HACS → ⋮ → Custom repositories → add this
repository as type *Integration* → install → restart Home Assistant.

**Manual:** copy `custom_components/chefstemp_s1` into your Home Assistant
`config/custom_components/` folder and restart.

## Setup

Switch the S1 on. Home Assistant normally discovers it (Wi-Fi or Bluetooth) and
shows it under *Settings → Devices & services*. Otherwise choose *Add integration
→ ChefsTemp ProTemp S1*. Pick the mode and the unit, then follow the steps:
Bluetooth device, and/or the S1's IP address and your ChefsTemp login.

Existing installs from version 0.1 are upgraded automatically to Cloud mode in °C.

**Two discovery popups?** If the S1 appears twice (once asking for the IP, once
asking for the account name), that is one device found over two paths: Wi-Fi and
Bluetooth. Set it up **once** — pick the mode you prefer — then complete the
other popup too if you like: instances of the same S1 merge into the Wi-Fi
instance automatically, and the Bluetooth-only one disappears.

## Troubleshooting

* *Two instances of my S1:* they merge automatically at setup; if you still see
  two (for example one set up before the update), delete the extra one under
  *Settings → Devices & services → ChefsTemp ProTemp S1 → ⋮ → Delete*.

* *Entities are unavailable:* the S1 is off, out of range, or the probe is
  unplugged. This is normal between grills.
* *The phone app cannot connect:* turn off the **Bluetooth connection** switch.
* *The fan does not react:* check that the **Bluetooth connection** switch is on
  and the Fan switch is not *unavailable*.
* *"The ChefsTemp server refused this account…":* check the account name and
  password in the official app.
* Download diagnostics from the integration page when reporting a problem. They
  contain no account name, password, IP or MAC/Bluetooth address.

## Development

```bash
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python pytest-homeassistant-custom-component paho-mqtt icmplib
.venv/bin/python -m pytest tests
```

The tests cover the frame parser and fan commands (with real captured frames),
the connection rules (never connect while the S1 is absent, backoff, one session
at a time, no retry after a refused login), the fan safety rules (nothing is sent
without a user action, commands must be confirmed), the MQTT session against a
fake broker, the config flow, entities and diagnostics. Never commit captures,
real account names, passwords or MAC addresses; the tests use made-up values.

## License

MIT, see [LICENSE](LICENSE).
