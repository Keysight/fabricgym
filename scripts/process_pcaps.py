#!/usr/bin/env python3
"""
Process PCAP files from traffic_capture role into time-series data.

Converts packet captures to time-series format compatible with analyze_ring_traffic.ipynb.
Uses tcpstat for fast processing (~800x faster than tshark).

Usage:
    # Process PCAPs from latest exp1 run
    ./process_pcaps.py exp1

    # Process specific run
    ./process_pcaps.py exp1 --run-path /path/to/run

    # Custom output path
    ./process_pcaps.py exp1 --output /path/to/output.parquet

Requirements:
    - tcpstat (sudo apt-get install tcpstat)
    - pandas
    - pyarrow
    - fabricgym._results library

Performance: ~0.4s per 1.9 GB PCAP, 4 PCAPs in ~1.5s total
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

# Add parent directory to import fabricgym._results
sys.path.insert(0, str(Path(__file__).parent.parent))

try:
    import pandas as pd
    import pyarrow.parquet as pq  # noqa: F401
except ImportError as e:
    print(f"Error: {e}", file=sys.stderr)
    print("Install: pip install pandas pyarrow", file=sys.stderr)
    sys.exit(1)

from fabricgym._results import ResultManager


def check_tcpstat():
    """Verify tcpstat is available."""
    try:
        subprocess.run(["tcpstat", "-h"], capture_output=True, text=True, timeout=5)
        # tcpstat returns non-zero for -h, just check it exists
        return True
    except FileNotFoundError:
        print(
            "Error: tcpstat not found. Install with: sudo apt-get install tcpstat", file=sys.stderr
        )
        print("Fallback: tshark can be used but is ~800x slower", file=sys.stderr)
        return False
    except Exception as e:
        print(f"Error checking tcpstat: {e}", file=sys.stderr)
        return False


def process_pcap_to_timeseries(pcap_path, node_name, bucket_seconds=1.0):
    """
    Process a PCAP file into time-series data using tcpstat.

    tcpstat is ~800x faster than tshark for aggregation tasks.

    Args:
        pcap_path: Path to PCAP file
        node_name: Node identifier
        bucket_seconds: Time bucket size in seconds

    Returns:
        list of dicts with time_offset, packets, bytes
    """
    print(f"Processing {pcap_path.name} (node: {node_name})...")

    # Use tcpstat for fast aggregation
    # %S: timestamp (unix epoch)
    # %N: packet count in interval
    # %B: byte count in interval
    cmd = [
        "tcpstat",
        "-r",
        str(pcap_path),
        "-o",
        "%S %N %B\\n",
        str(int(bucket_seconds)),  # Interval in seconds
    ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=120,  # tcpstat: ~0.4s per 1.9 GB PCAP, 120s is very generous
        )

        if result.returncode != 0:
            print(
                f"  Warning: tcpstat failed for {pcap_path.name}: {result.stderr}", file=sys.stderr
            )
            return []

        # Parse tcpstat output
        # Format: timestamp packet_count byte_count (space-separated)
        rows = []
        first_timestamp = None

        for line in result.stdout.strip().split("\n"):
            if not line.strip():
                continue

            try:
                parts = line.split()
                if len(parts) >= 3:
                    timestamp = float(parts[0])
                    packets = int(parts[1])
                    bytes_val = float(parts[2])  # May be float in scientific notation

                    if first_timestamp is None:
                        first_timestamp = timestamp

                    time_offset = timestamp - first_timestamp

                    rows.append(
                        {
                            "node": node_name,
                            "interface": "eth1",
                            "time_offset": time_offset,
                            "packets": packets,
                            "bytes": int(bytes_val),
                        }
                    )

            except (ValueError, IndexError):
                continue

        if not rows:
            print(f"  Warning: No data parsed from {pcap_path.name}", file=sys.stderr)
            return []

        total_bytes = sum(r["bytes"] for r in rows)
        total_packets = sum(r["packets"] for r in rows)
        print(
            f"  Extracted {len(rows)} time buckets, {total_bytes / 1e9:.2f} GB total from {total_packets:,} packets"
        )

        return rows

    except subprocess.TimeoutExpired:
        print(f"  Error: tcpstat timeout processing {pcap_path.name}", file=sys.stderr)
        return []
    except Exception as e:
        print(f"  Error processing {pcap_path.name}: {e}", file=sys.stderr)
        return []


def get_fabric_ips_from_survey(run_path):
    """
    Extract fabric IPs (eth1) for all hosts from fabric_survey.json.

    This file is generated during the experiment and contains eth1 IPs
    that were captured while containers were running.

    Args:
        run_path: Path to run directory

    Returns:
        dict: {node_name: fabric_ip}
    """
    survey_json = run_path / "topology" / "fabric_survey.json"
    if not survey_json.exists():
        print(f"Warning: fabric_survey.json not found at {survey_json}", file=sys.stderr)
        return {}

    try:
        with open(survey_json) as f:
            survey = json.load(f)

        fabric_ips = {}
        for node in survey.get("nodes", []):
            name = node.get("name", "")
            role = node.get("role", "")

            # Only include hosts
            if role != "host":
                continue

            fabric_ip = node.get("fabric_ip")
            if fabric_ip:
                fabric_ips[name] = fabric_ip

        return fabric_ips
    except Exception as e:
        print(f"Warning: Could not parse fabric_survey.json: {e}", file=sys.stderr)
        return {}


def process_pcap_per_flow(pcap_path, node_name, fabric_ips, bucket_seconds=1.0):
    """
    Process PCAP file into per-flow (src→dst) time-series using tcpdump splitting.

    Fast approach:
    1. Use tcpdump BPF filter to split PCAP by destination IP
    2. Run tcpstat on each small split PCAP
    3. Clean up temp files

    Args:
        pcap_path: Path to PCAP file
        node_name: Source node identifier
        fabric_ips: Dict of {node_name: fabric_ip} for all hosts
        bucket_seconds: Time bucket size

    Returns:
        list of dicts with time_offset, dst_node, packets, bytes
    """
    import os
    import tempfile

    print(f"  Extracting per-flow data from {pcap_path.name}...")

    # Get source IP
    src_ip = fabric_ips.get(node_name)
    if not src_ip:
        print(f"    Warning: No fabric IP for {node_name}, skipping per-flow", file=sys.stderr)
        return []

    all_flows = []
    temp_files = []

    try:
        # For each potential destination
        for dst_node, dst_ip in fabric_ips.items():
            if dst_node == node_name:
                continue  # Skip self

            # Create temp file for this flow
            temp_fd, temp_path = tempfile.mkstemp(
                suffix=".pcap", prefix=f"flow_{node_name}_to_{dst_node}_"
            )
            os.close(temp_fd)
            temp_files.append(temp_path)

            # Use tcpdump to filter by destination IP
            # BPF filter is very fast (optimized C code)
            filter_cmd = ["tcpdump", "-r", str(pcap_path), "-w", temp_path, f"dst host {dst_ip}"]

            result = subprocess.run(filter_cmd, capture_output=True, text=True, timeout=30)

            if result.returncode != 0:
                # No packets for this destination is fine
                continue

            # Check if temp file has content
            if Path(temp_path).stat().st_size < 100:  # Less than 100 bytes = no packets
                continue

            # Now use tcpstat on the filtered PCAP
            tcpstat_cmd = [
                "tcpstat",
                "-r",
                temp_path,
                "-o",
                "%S %N %B\\n",
                str(int(bucket_seconds)),
            ]

            result = subprocess.run(tcpstat_cmd, capture_output=True, text=True, timeout=30)

            if result.returncode != 0:
                continue

            # Parse output
            first_timestamp = None
            for line in result.stdout.strip().split("\n"):
                if not line.strip():
                    continue

                try:
                    parts = line.split()
                    if len(parts) >= 3:
                        timestamp = float(parts[0])
                        packets = int(parts[1])
                        bytes_val = float(parts[2])

                        if first_timestamp is None:
                            first_timestamp = timestamp

                        time_offset = timestamp - first_timestamp

                        all_flows.append(
                            {
                                "src_node": node_name,
                                "dst_node": dst_node,
                                "time_offset": time_offset,
                                "packets": packets,
                                "bytes": int(bytes_val),
                            }
                        )
                except (ValueError, IndexError):
                    continue

        if all_flows:
            total_bytes = sum(f["bytes"] for f in all_flows)
            flow_count = len({(f["src_node"], f["dst_node"]) for f in all_flows})
            print(f"    Extracted {flow_count} flows, {total_bytes / 1e9:.2f} GB total")

        return all_flows

    finally:
        # Clean up temp files
        for temp_file in temp_files:
            try:
                Path(temp_file).unlink()
            except Exception:
                pass


def merge_pcap_timeseries(pcap_dir, start_time_iso, bucket_seconds=1.0):
    """
    Merge all PCAP files in directory into unified time-series.
    Process one PCAP at a time to minimize memory usage.

    Args:
        pcap_dir: Directory containing .pcap files
        start_time_iso: Experiment start time (ISO format) for timestamp conversion
        bucket_seconds: Time bucket size

    Returns:
        pandas.DataFrame with columns: timestamp (ms), node, interface, metric, value
    """
    pcap_files = list(pcap_dir.glob("*.pcap"))
    if not pcap_files:
        print(f"No PCAP files found in {pcap_dir}", file=sys.stderr)
        return None

    print(f"\nFound {len(pcap_files)} PCAP files")

    # Parse start time to get absolute timestamp base
    start_dt = pd.to_datetime(start_time_iso).tz_localize(None)
    start_ms = int(start_dt.timestamp() * 1000)

    # Collect all rows (memory-efficient: just dicts, not DataFrames)
    all_rows = []
    for pcap_file in pcap_files:
        node_name = pcap_file.stem  # Filename without .pcap
        node_data = process_pcap_to_timeseries(pcap_file, node_name, bucket_seconds)

        if not node_data:
            continue

        # Convert to metric format immediately
        for bucket in node_data:
            timestamp = start_ms + int(bucket["time_offset"] * 1000)
            base = {
                "timestamp": timestamp,
                "node": bucket["node"],
                "interface": bucket["interface"],
            }
            # Only add non-zero values to save space
            if bucket["bytes"] > 0:
                all_rows.append(
                    {**base, "metric": "pcap_tx_bytes", "value": float(bucket["bytes"])}
                )
            if bucket["packets"] > 0:
                all_rows.append(
                    {**base, "metric": "pcap_tx_packets", "value": float(bucket["packets"])}
                )

    if not all_rows:
        print("No data extracted from any PCAP", file=sys.stderr)
        return None

    # Convert to DataFrame only at the end
    result_df = pd.DataFrame(all_rows)

    return result_df


def merge_pcap_flows(pcap_dir, run_path, start_time_iso, bucket_seconds=1.0):
    """
    Extract per-flow (src→dst) time-series from PCAPs.

    Args:
        pcap_dir: Directory containing .pcap files
        run_path: Run directory path (for topology lookup)
        start_time_iso: Experiment start time
        bucket_seconds: Time bucket size

    Returns:
        pandas.DataFrame with columns: timestamp, src_node, dst_node, bytes, packets
    """
    pcap_files = list(pcap_dir.glob("*.pcap"))
    if not pcap_files:
        return None

    print("\n=== Extracting Per-Flow Data ===")
    print(f"Found {len(pcap_files)} PCAP files")

    # Get fabric IPs from fabric_survey.json (captured during experiment)
    fabric_ips = get_fabric_ips_from_survey(run_path)
    if not fabric_ips:
        print("Warning: Could not get fabric IPs from fabric_survey.json", file=sys.stderr)
        print("  Fabric survey is generated by topology role during experiment", file=sys.stderr)
        return None

    print(f"Fabric IPs: {len(fabric_ips)} hosts")
    for node, ip in sorted(fabric_ips.items()):
        print(f"  {node}: {ip}")

    # Parse start time
    start_dt = pd.to_datetime(start_time_iso).tz_localize(None)
    start_ms = int(start_dt.timestamp() * 1000)

    # Process each PCAP for per-flow data
    all_flows = []
    for pcap_file in pcap_files:
        node_name = pcap_file.stem
        flow_data = process_pcap_per_flow(pcap_file, node_name, fabric_ips, bucket_seconds)

        if not flow_data:
            continue

        # Convert to absolute timestamps
        for flow in flow_data:
            timestamp = start_ms + int(flow["time_offset"] * 1000)
            all_flows.append(
                {
                    "timestamp": timestamp,
                    "src_node": flow["src_node"],
                    "dst_node": flow["dst_node"],
                    "bytes": flow["bytes"],
                    "packets": flow["packets"],
                }
            )

    if not all_flows:
        print("No flow data extracted", file=sys.stderr)
        return None

    df = pd.DataFrame(all_flows)

    # Summary
    unique_flows = df[["src_node", "dst_node"]].drop_duplicates()
    total_flows = len(unique_flows)
    total_bytes = df["bytes"].sum()

    print(f"\n✓ Extracted {total_flows} unique flows")
    print(f"  Total traffic: {total_bytes / 1e9:.2f} GB")
    print(f"  Time points: {len(df)}")

    return df


def main():
    parser = argparse.ArgumentParser(description="Process PCAP files to time-series")
    parser.add_argument("--run-path", help="Specific run path (default: latest)")
    parser.add_argument("--output", help="Output parquet file path")
    parser.add_argument(
        "--bucket", type=float, default=1.0, help="Time bucket size in seconds (default: 1.0)"
    )
    parser.add_argument("--flows", action="store_true", help="Extract per-flow (src→dst) data")

    args = parser.parse_args()

    # Check tcpstat availability
    if not check_tcpstat():
        sys.exit(1)

    # Find run
    if args.run_path:
        # Direct path provided - use it as-is
        run_path = Path(args.run_path)
        if not run_path.exists():
            print(f"Error: Run path not found: {run_path}", file=sys.stderr)
            sys.exit(1)
        pcap_dir = run_path / "pcaps"
    else:
        # Find latest run via ResultManager
        manager = ResultManager()
        run = manager.get_latest_run()
        if not run:
            print("Error: No runs found", file=sys.stderr)
            sys.exit(1)
        run_path = run.path
        pcap_dir = run_path / "pcaps"

    print(f"Processing run: {run_path}")

    # Find PCAP directory
    if not pcap_dir.exists():
        print(f"Error: No pcaps directory found at {pcap_dir}", file=sys.stderr)
        print("Make sure traffic_capture role was enabled", file=sys.stderr)
        sys.exit(1)

    # Load workload execution timing for timestamp base
    exec_file = run_path / "workload_execution.json"
    if not exec_file.exists():
        print("Error: No workload_execution.json found", file=sys.stderr)
        sys.exit(1)

    with open(exec_file) as f:
        exec_data = json.load(f)

    start_time = exec_data.get("traffic_start_time") or exec_data.get("start_time")
    if not start_time:
        print("Error: No start_time in workload_execution.json", file=sys.stderr)
        sys.exit(1)

    # Process PCAPs for aggregate data
    print("\n=== Processing Aggregate Traffic ===")
    df = merge_pcap_timeseries(pcap_dir, start_time, args.bucket)

    if df is None or len(df) == 0:
        print("Error: No data generated from PCAPs", file=sys.stderr)
        sys.exit(1)

    # Output aggregate data
    output_path = args.output or (run_path / "traffic_pcap.parquet")
    output_path = Path(output_path)

    df.to_parquet(output_path, compression="snappy", index=False)

    print(f"\n✓ Exported {len(df)} data points to {output_path}")
    print(f"  Nodes: {df['node'].nunique()}")
    print(f"  Metrics: {df['metric'].nunique()}")
    print(f"  Time range: {df['timestamp'].min()} to {df['timestamp'].max()} ms")
    print(f"  File size: {output_path.stat().st_size / 1024:.1f} KB")

    # Process PCAPs for per-flow data if requested
    if args.flows:
        flows_df = merge_pcap_flows(pcap_dir, run_path, start_time, args.bucket)

        if flows_df is not None and len(flows_df) > 0:
            flows_path = run_path / "traffic_flows.parquet"
            flows_df.to_parquet(flows_path, compression="snappy", index=False)

            print(f"\n✓ Exported per-flow data to {flows_path}")
            print(f"  Unique flows: {len(flows_df[['src_node', 'dst_node']].drop_duplicates())}")
            print(f"  Time points: {len(flows_df)}")
            print(f"  File size: {flows_path.stat().st_size / 1024:.1f} KB")
        else:
            print("\n⚠️  No per-flow data generated", file=sys.stderr)


if __name__ == "__main__":
    main()
