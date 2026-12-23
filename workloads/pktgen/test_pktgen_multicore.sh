#!/bin/bash
#
# Test pktgen with multiple cores (line-rate capable)
# Usage: test_pktgen_multicore.sh <interface> <src_ip> <dst_ip> <dst_mac> <duration_sec>
#

set -e

INTERFACE="$1"
SRC_IP="$2"
DST_IP="$3"
DST_MAC="$4"
DURATION="${5:-10}"

# Use cores 16-47 (32 cores for maximum throughput)
START_CORE=16
END_CORE=47

echo "Testing pktgen on $INTERFACE with $(($END_CORE - $START_CORE + 1)) CPU cores"
echo "  $SRC_IP → $DST_IP (MAC: $DST_MAC)"
echo "  Duration: ${DURATION}s"

# Load pktgen module
sudo modprobe pktgen

# Reset pktgen
echo "reset" | sudo tee /proc/net/pktgen/pgctrl > /dev/null

# Add device instances to each CPU thread
echo "Configuring pktgen instances..."
for i in $(seq $START_CORE $END_CORE); do
    echo "add_device ${INTERFACE}@${i}" | sudo tee /proc/net/pktgen/kpktgend_${i} > /dev/null
done
echo "  ✓ Added $(($END_CORE - $START_CORE + 1)) pktgen instances"

# Set TX queue size for better performance
sudo ethtool -G $INTERFACE tx 1024 2>/dev/null || echo "  Note: Could not set TX queue size"

# Configure each pktgen instance
echo "Configuring parameters..."
for i in $(seq $START_CORE $END_CORE); do
    PGDEV="/proc/net/pktgen/${INTERFACE}@${i}"

    echo "count 0" | sudo tee $PGDEV > /dev/null  # Infinite packets
    echo "pkt_size 8996" | sudo tee $PGDEV > /dev/null  # Near MTU
    echo "dst $DST_IP" | sudo tee $PGDEV > /dev/null
    echo "dst_mac $DST_MAC" | sudo tee $PGDEV > /dev/null
    echo "src_min $SRC_IP" | sudo tee $PGDEV > /dev/null
    echo "src_max $SRC_IP" | sudo tee $PGDEV > /dev/null
    echo "flag QUEUE_MAP_CPU" | sudo tee $PGDEV > /dev/null
    echo "flag NO_TIMESTAMP" | sudo tee $PGDEV > /dev/null
done
echo "  ✓ Configured $(($END_CORE - $START_CORE + 1)) instances"

# Start traffic
echo ""
echo "🚀 Starting pktgen..."
echo "start" | sudo tee /proc/net/pktgen/pgctrl > /dev/null

# Wait for duration
sleep $DURATION

# Stop traffic
echo "stop" | sudo tee /proc/net/pktgen/pgctrl > /dev/null
echo "✓ Stopped"

# Collect results from all instances
echo ""
echo "Results:"
TOTAL_PKTS=0
TOTAL_BYTES=0
MIN_ELAPSED=999999999999
MAX_ELAPSED=0

for i in $(seq $START_CORE $END_CORE); do
    PGDEV="/proc/net/pktgen/${INTERFACE}@${i}"

    PKTS=$(sudo cat $PGDEV | grep "pkts-sofar:" | awk '{print $NF}')
    ELAPSED=$(sudo cat $PGDEV | grep "Result:" | grep -o "elapsed_time(us)=[0-9]*" | cut -d= -f2)

    if [ -n "$PKTS" ] && [ -n "$ELAPSED" ]; then
        TOTAL_PKTS=$((TOTAL_PKTS + PKTS))
        TOTAL_BYTES=$((TOTAL_BYTES + PKTS * 8996))

        if [ $ELAPSED -lt $MIN_ELAPSED ]; then
            MIN_ELAPSED=$ELAPSED
        fi
        if [ $ELAPSED -gt $MAX_ELAPSED ]; then
            MAX_ELAPSED=$ELAPSED
        fi
    fi
done

# Calculate aggregate throughput
if [ $TOTAL_PKTS -gt 0 ] && [ $MAX_ELAPSED -gt 0 ]; then
    ELAPSED_SEC=$(echo "scale=6; $MAX_ELAPSED / 1000000" | bc)
    GBPS=$(echo "scale=2; ($TOTAL_BYTES * 8) / $MAX_ELAPSED / 1000" | bc)
    MPPS=$(echo "scale=2; $TOTAL_PKTS / $ELAPSED_SEC / 1000000" | bc)

    echo ""
    echo "Aggregate Results:"
    echo "  Total packets: $(printf "%'d" $TOTAL_PKTS)"
    echo "  Total bytes: $(echo "scale=2; $TOTAL_BYTES / 1000000000" | bc) GB"
    echo "  Duration: ${ELAPSED_SEC}s"
    echo "  Throughput: $GBPS Gbps"
    echo "  Packet rate: $MPPS Mpps"
fi
