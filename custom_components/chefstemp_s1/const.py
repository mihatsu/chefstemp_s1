"""Constants for the ChefsTemp ProTemp S1 integration."""

from __future__ import annotations

import re

DOMAIN = "chefstemp_s1"

CONF_MAC = "mac"  # the base's Wi-Fi MAC: identifies it on the cloud side
CONF_MODE = "mode"
CONF_UNIT = "unit"
CONF_BLE_ADDRESS = "ble_address"

MODE_LOCAL = "local"  # Bluetooth only: temperatures and fan, no account
MODE_CLOUD = "cloud"  # Wi-Fi / vendor cloud: temperatures only
MODE_HYBRID = "hybrid"  # cloud temperatures, fan over Bluetooth
MODES = (MODE_LOCAL, MODE_CLOUD, MODE_HYBRID)

UNIT_C = "c"
UNIT_F = "f"
UNITS = (UNIT_C, UNIT_F)

# Bluetooth side of the base. The name is what the base advertises while it is
# connectable; the two characteristics are its notification and command channel.
BLE_LOCAL_NAME = "ProTemp S1 Base"
BLE_NOTIFY_UUID = "0783b03e-8535-b5a0-7140-a304d2495cb8"
BLE_WRITE_UUID = "0783b03e-8535-b5a0-7140-a304d2495cba"
BLE_SEEN_FOR_SECONDS = 45.0  # an advertisement this recent means "the base is here"
FAN_CONFIRM_TIMEOUT = 4.0  # seconds to wait for the base to confirm a fan command

SENSOR_COUNT = 4

# The vendor's broker. The base station and the vendor's own app both reach it by
# this address (the address is baked into the base's firmware, there is no DNS name).
BROKER_HOST = "198.58.114.115"
BROKER_PORT = 1883
BROKER_KEEPALIVE = 60

# The broker expects "<client type>_<account name>" as the user name (the vendor's app uses
# "iOS_"; "HA_" was tested and accepted by the broker).
USERNAME_PREFIX = "HA_"

# A reading counts as "live" for this long after the last frame carrying it.
FRESH_FOR_SECONDS = 45.0
# How often the entities re-evaluate availability.
AVAILABILITY_TICK_SECONDS = 15.0

_MAC_RE = re.compile(r"^[0-9A-F]{12}$")


def normalize_mac(value: str) -> str | None:
    """Return the MAC as 12 uppercase hex digits, or None if it is not a MAC."""
    cleaned = re.sub(r"[\s:.\-]", "", value).upper()
    return cleaned if _MAC_RE.match(cleaned) else None


def broker_username(account: str) -> str:
    """The MQTT user name for an account name."""
    return f"{USERNAME_PREFIX}{account}"


def normalize_ble_address(value: str) -> str:
    """A stable identifier for a Bluetooth address (MAC on Linux, UUID on macOS)."""
    return re.sub(r"[^0-9A-Za-z]", "", value).upper()
