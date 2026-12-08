"""Compute server TCP payload utilization from a saved router-interface capture."""
import csv
import subprocess
from pathlib import Path


def summarize(session, ids):
    session = Path(session)
    with (session / 'network_profile.csv').open(newline='') as handle:
        transitions = list(csv.DictReader(handle))
    rows = []
    for run_id in ids:
        path = session / 'captures' / (run_id + '.pcapng')
        if not path.exists():
            continue
        output = subprocess.check_output(['tshark', '-r', str(path), '-Y',
            '(tcp.srcport == 8080 || tcp.srcport == 8443) && tcp.len > 0 && !tcp.analysis.retransmission',
            '-T', 'fields', '-e', 'frame.time_epoch', '-e', 'tcp.len'], text=True)
        packets = [line.split('\t') for line in output.splitlines() if '\t' in line]
        if len(packets) < 2:
            continue
        times = [float(p[0]) for p in packets]
        total_bytes = sum(int(p[1]) for p in packets)
        changes = sorted((float(r['epoch_s']), float(r['capacity_kbps']))
                         for r in transitions if r['run_id'] == run_id)
        start, end = min(times), max(times)
        capacity_bits = 0
        for index, (timestamp, kbps) in enumerate(changes):
            next_time = changes[index + 1][0] if index + 1 < len(changes) else end
            capacity_bits += max(0, min(end, next_time) - max(start, timestamp)) * kbps * 1000
        rows.append({'run_id': run_id, 'server_tcp_payload_bytes': total_bytes,
                     'bandwidth_utilization_pct': 100 * total_bytes * 8 / capacity_bits if capacity_bits else 0,
                     'capture_interval_s': end - start})
    if rows:
        with (session / 'packet_metrics.csv').open('w', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    return rows
