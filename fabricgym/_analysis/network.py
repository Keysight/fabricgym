"""
Network analysis utilities: ECMP path distribution and RoCEv2 protocol math.

Detects ECMP hash imbalance from per-link utilization data, identifying
hot/cold links that indicate suboptimal load balancing.

The RoCEv2 helpers are standards math over packet sizes, not report
vocabulary and not any one vendor's: a provider deriving its own protocol
overhead needs the same numbers a core table does, so they live here rather
than in `_reporting` (where they began) or in a plugin (which would fork
them for the next provider).
"""

import numpy as np


def analyze_ecmp_distribution(
    per_link_utilization: dict[str, float],
    cv_threshold: float = 15.0,
) -> dict:
    """
    Analyze ECMP path distribution for load balancing quality.

    A coefficient of variation (CV) below the threshold across all ECMP
    paths indicates acceptable load balancing. Links significantly above
    or below the mean are flagged as hot/cold.

    Args:
        per_link_utilization: Mapping of link name to utilization percentage
            (e.g., {"leaf1-spine1": 72.5, "leaf1-spine2": 68.3}).
        cv_threshold: CV percentage threshold for pass/fail (default 15%).

    Returns:
        Dict with keys:
        - cv_across_paths: float - CV percentage across all links
        - pass_fail: str - "PASS" or "FAIL"
        - hot_links: list[str] - Links with utilization > mean + 1 stddev
        - cold_links: list[str] - Links with utilization < mean - 1 stddev
        - mean_utilization: float - Mean utilization across links
        - std_utilization: float - Standard deviation of utilization
        - link_count: int - Number of links analyzed

    Since: v1.0.0
    """
    if not per_link_utilization:
        return {
            "cv_across_paths": 0.0,
            "pass_fail": "FAIL",
            "hot_links": [],
            "cold_links": [],
            "mean_utilization": 0.0,
            "std_utilization": 0.0,
            "link_count": 0,
        }

    link_names = list(per_link_utilization.keys())
    values = np.array(list(per_link_utilization.values()), dtype=np.float64)

    mean_util = float(np.mean(values))
    std_util = float(np.std(values, ddof=1)) if len(values) > 1 else 0.0

    # CV = (std / mean) * 100
    cv = (std_util / mean_util * 100.0) if mean_util > 0 else 0.0

    # Identify hot/cold links (> 1 stddev from mean)
    hot_links = []
    cold_links = []
    if std_util > 0:
        for name, val in zip(link_names, values, strict=False):
            if val > mean_util + std_util:
                hot_links.append(name)
            elif val < mean_util - std_util:
                cold_links.append(name)

    return {
        "cv_across_paths": round(cv, 2),
        "pass_fail": "PASS" if cv < cv_threshold else "FAIL",
        "hot_links": hot_links,
        "cold_links": cold_links,
        "mean_utilization": round(mean_util, 2),
        "std_utilization": round(std_util, 2),
        "link_count": len(link_names),
    }


# IB path MTUs a RoCEv2 QP can negotiate. 4096 is the production cap
# (the 8K IB MTU is not deployed).
_IB_MTUS = (4096, 2048, 1024, 512, 256)
# Fit margin for negotiation: NICs reserve the IPv6 worst case
# (IPv6 40 + UDP 8 + BTH 12 + ICRC 4), so IB 4096 needs ethernet_mtu >= 4160.
_ROCEV2_FIT_MARGIN = 64
# Wire bytes added per RoCEv2 Write Middle packet on IPv4:
# Eth 14 + IPv4 20 + UDP 8 + BTH 12 + ICRC 4 + FCS 4 (preamble/IFG excluded,
# matching the draft's packet_size).
_ROCEV2_WIRE_OVERHEAD = 62


def rocev2_ib_mtu(ethernet_mtu: int) -> int:
    """Largest IB path MTU a RoCEv2 QP negotiates under ``ethernet_mtu``.

    A RoCEv2 queue pair runs at one of the InfiniBand path MTUs (4096, 2048,
    1024, 512 or 256 bytes), never at the Ethernet MTU itself. NICs reserve
    64 bytes of headroom for the IPv6 worst case, so the IB MTU must fit in
    ``ethernet_mtu - 64``: an Ethernet MTU of 4160 or more gets 4096, 4158
    drops to 2048. Use it to turn a configured link MTU into the value
    [`rocev2_protocol_overhead`][fabricgym.analysis.rocev2_protocol_overhead]
    takes.

    Args:
        ethernet_mtu: Ethernet (L3) MTU of the path in bytes, as configured
            on the NIC or switch port, e.g. 9000 or 4500.

    Returns:
        The negotiated IB path MTU in bytes; never above 4096, since the
        8K IB MTU is not deployed.

    Raises:
        ValueError: If ``ethernet_mtu`` is below 320 bytes, too small for
            even the 256-byte IB MTU.

    Example:
        ```python
        from fabricgym.analysis import rocev2_ib_mtu

        assert rocev2_ib_mtu(9000) == 4096
        assert rocev2_ib_mtu(1500) == 1024
        ```

    Since: v1.0.0
    """
    for ib_mtu in _IB_MTUS:
        if ib_mtu + _ROCEV2_FIT_MARGIN <= ethernet_mtu:
            return ib_mtu
    raise ValueError(
        f"ethernet_mtu={ethernet_mtu} cannot fit the smallest IB MTU "
        f"({_IB_MTUS[-1]} + {_ROCEV2_FIT_MARGIN} margin)"
    )


def rocev2_protocol_overhead(ib_mtu: int) -> float:
    """Protocol Overhead Factor H = packet_size / payload_size, the bytes on the wire per payload byte.

    A static protocol constant for RoCEv2 Write Middle packets — e.g.
    4158/4096 ≈ 1.0151 at IB MTU 4096 — not a measured wire-byte ratio.
    Takes the negotiated IB path MTU; derive it with :func:`rocev2_ib_mtu`
    when only the Ethernet MTU is known. Rejects non-IB-MTU values so an
    Ethernet MTU can't silently slip in.

    Args:
        ib_mtu: Negotiated IB path MTU in bytes: one of 4096, 2048, 1024,
            512 or 256.

    Returns:
        The ratio of wire bytes to payload bytes per packet, always above 1.

    Raises:
        ValueError: If ``ib_mtu`` is not one of the IB path MTUs.

    Since: v1.0.0
    """
    if ib_mtu not in _IB_MTUS:
        raise ValueError(f"ib_mtu={ib_mtu} is not an IB path MTU {sorted(_IB_MTUS)}")
    return (ib_mtu + _ROCEV2_WIRE_OVERHEAD) / ib_mtu
