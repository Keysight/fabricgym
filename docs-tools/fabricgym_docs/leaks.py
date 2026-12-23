"""Find what must not reach a public site: private IPv4 and any IPv6
addresses, and email addresses."""

from __future__ import annotations

import ipaddress
import re

_IPV4 = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?!\w)(?!\.\d)")
# A candidate only: ipaddress decides. Two groups and a digit keep code such
# as Foo::bar, xs[::2] and a::b from counting.
_IPV6 = re.compile(r"(?<![\w:.])((?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4})(?![\w:])")
_EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
_EXAMPLE_DOMAINS = ("example.com", "example.org", "example.net")
# A `<fabric>@<site>.yaml` topology file looks like an address. No real
# address ends in these suffixes, none being a top-level domain; `.md` and
# `.py` are country domains, so they stay addresses.
_FILE_SUFFIXES = ("yaml", "yml", "json", "toml")
_DOC_RANGES = tuple(
    ipaddress.ip_network(r)
    for r in ("0.0.0.0/8", "127.0.0.0/8", "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
)
# Shared address space, where a lab behind a carrier NAT lives; Python does
# not count it as private.
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_IPV6_DOC = ipaddress.ip_network("2001:db8::/32")
_PREFIX = re.compile(r"/(\d{1,2})(?!\d)")


def _is_network(address: str, prefix: str) -> bool:
    """Whether address/prefix is a network written by its own network address."""
    try:
        return (
            int(prefix) <= 32
            and ipaddress.ip_network(f"{address}/{prefix}", strict=True) is not None
        )
    except ValueError:
        return False


def scan(pages: dict[str, str]) -> list[str]:
    found = []
    for rel in sorted(pages):
        for n, line in enumerate(pages[rel].splitlines(), 1):
            for m in _IPV4.finditer(line):
                try:
                    ip = ipaddress.IPv4Address(m.group(1))
                except ValueError:
                    continue
                prefix = _PREFIX.match(line, m.end())
                if prefix and _is_network(m.group(1), prefix.group(1)):
                    continue  # a range in CIDR form names no host
                if (ip.is_private or ip in _CGNAT) and not any(ip in r for r in _DOC_RANGES):
                    found.append(f"{rel}:{n}: private address {ip}")
            for m in _IPV6.finditer(line):
                text = m.group(1)
                if sum(1 for g in text.split(":") if g) < 2 or not any(c.isdigit() for c in text):
                    continue
                bracketed = (
                    line[m.start() - 1 : m.start()] == "[" and line[m.end() : m.end() + 1] == "]"
                )
                if bracketed and all(g.isdigit() for g in text.split(":") if g):
                    continue  # a slice such as xs[1::2]
                try:
                    ip6 = ipaddress.IPv6Address(text)
                except ValueError:
                    continue
                # Lab IPv6 is rarely behind a NAT, so a global address reveals
                # as much as a ULA or link-local one.
                if not (ip6.is_loopback or ip6.is_unspecified or ip6 in _IPV6_DOC):
                    found.append(f"{rel}:{n}: IPv6 address {ip6}")
            for m in _EMAIL.finditer(line):
                domain = m.group(1).lower()
                if domain.rsplit(".", 1)[1] in _FILE_SUFFIXES:
                    continue
                if not any(domain == d or domain.endswith("." + d) for d in _EXAMPLE_DOMAINS):
                    found.append(f"{rel}:{n}: email address {m.group(0)}")
    return found
