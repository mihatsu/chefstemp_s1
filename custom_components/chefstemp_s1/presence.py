"""Local presence checks. Nothing here talks to the vendor's server."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os

from homeassistant.core import HomeAssistant

from .const import normalize_mac

_LOGGER = logging.getLogger(__name__)

_PRIVILEGED = hasattr(os, "geteuid") and os.geteuid() == 0
_warned = False


def is_local_address(host: str) -> bool:
    """True for a private or link-local IP address (the only kind we will probe)."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_link_local


async def async_ping(host: str, *, timeout: float = 1.5) -> bool:
    """Ping a local device. False if it does not answer or ping is not permitted."""
    global _warned  # noqa: PLW0603
    if not is_local_address(host):
        return False
    try:
        from icmplib import async_ping as icmp_ping  # noqa: PLC0415

        result = await icmp_ping(host, count=2, interval=0.2, timeout=timeout, privileged=_PRIVILEGED)
    except Exception as err:  # noqa: BLE001 - permissions, no route, ...
        if not _warned:
            _warned = True
            _LOGGER.warning(
                "Cannot ping local devices (%s). The S1 will only be noticed when it asks for an address (DHCP)",
                type(err).__name__,
            )
        return False
    return bool(result.is_alive)


def _read_arp_table(host: str) -> str | None:
    try:
        with open("/proc/net/arp", encoding="utf-8") as table:
            next(table, None)  # header
            for line in table:
                fields = line.split()
                if len(fields) >= 4 and fields[0] == host:
                    return normalize_mac(fields[3])
    except OSError:
        return None
    return None


async def async_resolve_mac(hass: HomeAssistant, host: str) -> str | None:
    """Find the MAC address of a local device from the network's ARP table."""
    if not is_local_address(host):
        return None
    await async_ping(host)  # makes sure the ARP table has an entry
    await asyncio.sleep(0)
    mac = await hass.async_add_executor_job(_read_arp_table, host)
    return mac if mac and mac != "000000000000" else None
