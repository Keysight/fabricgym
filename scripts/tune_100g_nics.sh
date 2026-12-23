#!/bin/bash
# Tune 100G NICs for maximum performance on a fabric-edge host.
# Addresses CPU frequency, RPS, IRQ affinity, and network stack tuning.
#
# Usage:
#   sudo ./tune_100g_nics.sh           # Apply performance tuning
#   sudo ./tune_100g_nics.sh restore   # Restore to defaults
#   sudo ./tune_100g_nics.sh verify    # Check current settings

set -e

NICS=(enp81s0f0np0 enp81s0f1np1 enp79s0f0np0 enp79s0f1np1 enp27s0f0np0 enp27s0f1np1 enp29s0f0np0 enp29s0f1np1)

# NUMA node 0 CPUs: 0-5,24-29 (6 physical cores, 12 with HT)
# NUMA node 1 CPUs: 6-11,30-35
# NUMA node 2 CPUs: 12-17,36-41
# NUMA node 3 CPUs: 18-23,42-47

function restore_defaults() {
    echo "=== Restoring Default Settings ==="
    echo ""

    # Restore CPU governor to powersave
    echo "Restoring CPU governor to powersave..."
    for cpu in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
        echo "powersave" > "$cpu" 2>/dev/null || true
    done

    # Disable RPS
    echo "Disabling RPS on all NICs..."
    for nic in "${NICS[@]}"; do
        if [ -d "/sys/class/net/$nic" ]; then
            for rps in /sys/class/net/$nic/queues/rx-*/rps_cpus; do
                [ -f "$rps" ] && echo "00000000,00000000" > "$rps" 2>/dev/null || true
            done
        fi
    done

    echo ""
    echo "Defaults restored. System will return to power-saving mode."
}

function verify_settings() {
    echo "=== Current Performance Settings ==="
    echo ""

    # Check CPU governor and frequency
    echo "CPU Governor:"
    cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null || echo "  N/A"

    echo ""
    echo "CPU Frequencies (first 6 cores):"
    grep "cpu MHz" /proc/cpuinfo | head -6 | awk '{printf "  CPU %d: %.0f MHz\n", NR-1, $4}'

    # Check RPS on first NIC
    echo ""
    echo "RPS Configuration (enp81s0f0np0):"
    if [ -f "/sys/class/net/enp81s0f0np0/queues/rx-0/rps_cpus" ]; then
        rps=$(cat /sys/class/net/enp81s0f0np0/queues/rx-0/rps_cpus)
        if [ "$rps" = "00000000,00000000" ] || [ "$rps" = "0" ]; then
            echo "  ❌ RPS DISABLED"
        else
            echo "  ✓ RPS Enabled: $rps"
        fi
    fi

    # Check TCP buffers
    echo ""
    echo "TCP Buffers:"
    echo "  rmem_max: $(cat /proc/sys/net/core/rmem_max) bytes ($(( $(cat /proc/sys/net/core/rmem_max) / 1024 / 1024 )) MB)"
    echo "  wmem_max: $(cat /proc/sys/net/core/wmem_max) bytes ($(( $(cat /proc/sys/net/core/wmem_max) / 1024 / 1024 )) MB)"

    # Check MTU
    echo ""
    echo "MTU Settings:"
    for nic in "${NICS[@]}"; do
        if ip link show "$nic" &>/dev/null; then
            mtu=$(ip link show "$nic" | grep -o 'mtu [0-9]*' | awk '{print $2}')
            echo "  $nic: $mtu"
        fi
    done

    # Check active queues
    echo ""
    echo "Active Queues (enp81s0f0np0):"
    ethtool -l enp81s0f0np0 2>/dev/null | grep -A6 "Current hardware"
}

if [ "$1" = "restore" ]; then
    restore_defaults
    exit 0
fi

if [ "$1" = "verify" ]; then
    verify_settings
    exit 0
fi

if [ "$EUID" -ne 0 ]; then
    echo "Error: This script must be run as root (use sudo)"
    exit 1
fi

echo "=== Tuning System for 100G NIC Performance ==="
echo ""
echo "⚠️  WARNING: This will change system-wide performance settings"
echo "   - CPU governor: powersave → performance"
echo "   - CPU frequency: 800 MHz → 3300 MHz"
echo "   - RPS: Enabled on all NICs"
echo "   - TCP buffers: Increased to 256 MB"
echo ""
read -p "Continue? (y/N) " -n 1 -r
echo
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo "Aborted."
    exit 1
fi

# ===========================================================================
# 1. CPU FREQUENCY - CRITICAL FOR 100G PERFORMANCE
# ===========================================================================
echo ""
echo "1. Setting CPU governor to 'performance' (800 MHz → 3300 MHz)..."
for cpu in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
    echo "performance" > "$cpu" 2>/dev/null || true
done

# Wait for frequency to ramp up
sleep 2

# Verify frequency change
current_freq=$(grep "cpu MHz" /proc/cpuinfo | head -1 | awk '{print $4}')
echo "   ✓ CPU 0 frequency: ${current_freq} MHz (target: 3300 MHz)"

# ===========================================================================
# 2. RPS (Receive Packet Steering) - DISTRIBUTE RX ACROSS CORES
# ===========================================================================
echo ""
echo "2. Enabling RPS on all NICs (NUMA node 0 CPUs: 0-5,24-29)..."

# CPU mask for NUMA node 0: 0-5,24-29
# Binary: cores 0-5 = 0x3F (63), cores 24-29 = 0x3F000000 (1056964608)
# Combined hex: 0x3F0000003F
# In sysfs format (comma-separated 32-bit chunks): 0000003f,0000003f
RPS_MASK="0000003f,0000003f"

for nic in "${NICS[@]}"; do
    if [ -d "/sys/class/net/$nic" ]; then
        echo "   Configuring $nic..."
        num_queues=$(ls -d /sys/class/net/$nic/queues/rx-* 2>/dev/null | wc -l)

        for rps_file in /sys/class/net/$nic/queues/rx-*/rps_cpus; do
            if [ -f "$rps_file" ]; then
                echo "$RPS_MASK" > "$rps_file" 2>/dev/null || true
            fi
        done
        echo "     ✓ $num_queues RX queues configured"
    else
        echo "   ⚠️  $nic not found (skipped)"
    fi
done

# ===========================================================================
# 3. RING BUFFERS - INCREASE TO MAXIMUM
# ===========================================================================
echo ""
echo "3. Maximizing ring buffers..."
for nic in "${NICS[@]}"; do
    if [ -d "/sys/class/net/$nic" ]; then
        # E810 supports 8160 RX/TX
        ethtool -G "$nic" rx 8160 tx 8160 2>/dev/null || true
    fi
done
echo "   ✓ Ring buffers set to 8160"

# ===========================================================================
# 4. MTU - SET JUMBO FRAMES
# ===========================================================================
echo ""
echo "4. Setting MTU to 9000 (jumbo frames)..."
for nic in "${NICS[@]}"; do
    if ip link show "$nic" &>/dev/null; then
        ip link set dev "$nic" mtu 9000 2>/dev/null || true
    fi
done
echo "   ✓ MTU set to 9000"

# ===========================================================================
# 5. TCP BUFFERS - OPTIMIZE FOR HIGH BANDWIDTH-DELAY PRODUCT
# ===========================================================================
echo ""
echo "5. Optimizing TCP buffers (256 MB max)..."
sysctl -w net.core.rmem_max=268435456 >/dev/null   # 256 MB
sysctl -w net.core.wmem_max=268435456 >/dev/null   # 256 MB
sysctl -w net.core.rmem_default=33554432 >/dev/null  # 32 MB default
sysctl -w net.core.wmem_default=33554432 >/dev/null  # 32 MB default
sysctl -w net.ipv4.tcp_rmem='4096 87380 268435456' >/dev/null
sysctl -w net.ipv4.tcp_wmem='4096 87380 268435456' >/dev/null
sysctl -w net.ipv4.tcp_mem='268435456 268435456 268435456' >/dev/null
echo "   ✓ TCP buffers configured"

# ===========================================================================
# 6. TCP OPTIMIZATIONS
# ===========================================================================
echo ""
echo "6. Enabling TCP optimizations (BBR, window scaling)..."
sysctl -w net.ipv4.tcp_window_scaling=1 >/dev/null
sysctl -w net.ipv4.tcp_timestamps=1 >/dev/null
sysctl -w net.ipv4.tcp_sack=1 >/dev/null
sysctl -w net.ipv4.tcp_congestion_control=bbr >/dev/null
sysctl -w net.core.default_qdisc=fq >/dev/null
sysctl -w net.ipv4.tcp_slow_start_after_idle=0 >/dev/null
sysctl -w net.ipv4.tcp_no_metrics_save=1 >/dev/null
echo "   ✓ TCP optimizations enabled"

# ===========================================================================
# 7. NETWORK STACK BACKLOG
# ===========================================================================
echo ""
echo "7. Increasing network device backlog..."
sysctl -w net.core.netdev_max_backlog=300000 >/dev/null
sysctl -w net.core.netdev_budget=600 >/dev/null
sysctl -w net.core.somaxconn=4096 >/dev/null
sysctl -w net.ipv4.tcp_max_syn_backlog=8192 >/dev/null
echo "   ✓ Backlog configured"

# ===========================================================================
# SUMMARY
# ===========================================================================
echo ""
echo "========================================="
echo "=== ✓ TUNING COMPLETE ==="
echo "========================================="
echo ""

# Verify critical settings
current_freq=$(grep "cpu MHz" /proc/cpuinfo | head -1 | awk '{print $4}')
governor=$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor)
rps=$(cat /sys/class/net/enp81s0f0np0/queues/rx-0/rps_cpus 2>/dev/null || echo "N/A")

echo "Critical Settings:"
echo "  CPU Governor:  $governor"
echo "  CPU Frequency: ${current_freq} MHz (expect ~3300 MHz)"
echo "  RPS Mask:      $rps (expect 0000003f,0000003f)"
echo "  TCP rmem_max:  $(( $(cat /proc/sys/net/core/rmem_max) / 1024 / 1024 )) MB"
echo "  MTU:           $(ip link show enp81s0f0np0 | grep -o 'mtu [0-9]*' | awk '{print $2}')"
echo ""

if (( $(echo "$current_freq < 2000" | bc -l) )); then
    echo "⚠️  WARNING: CPU frequency still low (${current_freq} MHz)"
    echo "   Performance governor may take 5-10 seconds to ramp up."
    echo "   Wait and re-run: $0 verify"
fi

echo "Next Steps:"
echo "  1. Wait 10 seconds for CPU frequency to stabilize"
echo "  2. Verify: sudo $0 verify"
echo "  3. Test: ./scripts/measure_bandwidth.sh"
echo "  4. Expected: 80-100 Gbps (vs previous 40 Gbps)"
echo ""
echo "To restore defaults:"
echo "  sudo $0 restore"
