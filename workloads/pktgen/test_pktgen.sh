#!/bin/bash
#
# Test pktgen on a single NIC
# Usage: test_pktgen.sh <interface> <src_ip> <dst_ip> <duration_sec> [dst_mac]
#

set -e

INTERFACE="$1"
SRC_IP="$2"
DST_IP="$3"
DURATION="${4:-10}"
DST_MAC="$5"

echo "Testing pktgen on $INTERFACE: $SRC_IP → $DST_IP for ${DURATION}s"

# If MAC not provided, try to resolve it
if [ -z "$DST_MAC" ]; then
    echo "Resolving destination MAC address..."
    ping -c 2 -W 2 -I $SRC_IP $DST_IP > /dev/null 2>&1 || echo "  Warning: ping failed, ARP may be incomplete"
    DST_MAC=$(ip neighbor show $DST_IP | awk '{print $5}' | head -1)

    if [ -z "$DST_MAC" ] || [ "$DST_MAC" = "FAILED" ]; then
        echo "  ✗ Could not resolve MAC for $DST_IP"
        echo "  Usage: $0 <interface> <src_ip> <dst_ip> <duration> <dst_mac>"
        exit 1
    fi
fi

echo "  ✓ Destination MAC: $DST_MAC"

# Load module
sudo modprobe pktgen

# Reset
echo "reset" | sudo tee /proc/net/pktgen/pgctrl > /dev/null

# Configure thread 0
echo "rem_device_all" | sudo tee /proc/net/pktgen/kpktgend_0 > /dev/null
echo "add_device $INTERFACE" | sudo tee /proc/net/pktgen/kpktgend_0 > /dev/null

# Configure device
PGDEV="/proc/net/pktgen/$INTERFACE"
echo "count 0" | sudo tee $PGDEV > /dev/null  # Infinite
echo "clone_skb 0" | sudo tee $PGDEV > /dev/null
echo "pkt_size 1500" | sudo tee $PGDEV > /dev/null
echo "dst $DST_IP" | sudo tee $PGDEV > /dev/null
echo "dst_mac $DST_MAC" | sudo tee $PGDEV > /dev/null
echo "src_min $SRC_IP" | sudo tee $PGDEV > /dev/null
echo "src_max $SRC_IP" | sudo tee $PGDEV > /dev/null
echo "udp_src_min 9" | sudo tee $PGDEV > /dev/null
echo "udp_src_max 9" | sudo tee $PGDEV > /dev/null
echo "udp_dst_min 9" | sudo tee $PGDEV > /dev/null
echo "udp_dst_max 9" | sudo tee $PGDEV > /dev/null
echo "delay 0" | sudo tee $PGDEV > /dev/null  # Line rate

echo "✓ pktgen configured"

# Start
echo "start" | sudo tee /proc/net/pktgen/pgctrl > /dev/null
echo "🚀 Started generating packets..."

# Wait
sleep $DURATION

# Stop
echo "stop" | sudo tee /proc/net/pktgen/pgctrl > /dev/null
echo "✓ Stopped"

# Read results
echo ""
echo "Results:"
sudo cat /proc/net/pktgen/$INTERFACE | grep -E "Result:|pkts-sofar:|bytes-sofar:|pps:|bps:"

# Calculate throughput
BYTES=$(sudo cat /proc/net/pktgen/$INTERFACE | grep "bytes-sofar:" | awk '{print $NF}')
ELAPSED_US=$(sudo cat /proc/net/pktgen/$INTERFACE | grep "Result:" | grep -o "elapsed_time(us)=[0-9]*" | cut -d= -f2)

if [ -n "$BYTES" ] && [ -n "$ELAPSED_US" ]; then
    GBPS=$(echo "scale=2; ($BYTES * 8) / ($ELAPSED_US / 1000000) / 1000000000" | bc)
    echo ""
    echo "Throughput: $GBPS Gbps"
fi
