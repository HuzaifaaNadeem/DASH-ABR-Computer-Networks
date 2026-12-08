"""Filter completed runs, compute statistics, and validate the experiment matrix."""
import csv
import json
from pathlib import Path
import subprocess
import sys
from packet_metrics import summarize
from report import build

ROOT = Path(__file__).resolve().parent


def main(session):
    session = Path(session)
    clean = session / 'validated'
    clean.mkdir(exist_ok=True)
    records = [json.loads(p.read_text()) for p in sorted((session / 'runs').glob('*.json'))]
    completed = [r for r in records if r['completed']]
    # Repeated attempts of the same condition retain the latest successful attempt.
    selected = {}
    for record in sorted(completed, key=lambda r: (session / 'runs' / (r['id'] + '.json')).stat().st_mtime):
        selected[(record['profile'], record['strategy'], record['run_number'])] = record['id']
    ids = set(selected.values())
    for name in ['telemetry.csv', 'network_profile.csv']:
        source = session / name
        if source.exists():
            with source.open(newline='') as handle, (clean / name).open('w', newline='') as out:
                reader = csv.DictReader(handle)
                writer = csv.DictWriter(out, fieldnames=reader.fieldnames)
                writer.writeheader()
                writer.writerows(row for row in reader if row['run_id'] in ids)
    missing = [f'{p}_{s}_run{n}' for p in ['A', 'B', 'C']
               for s in ['throughput', 'bola', 'dynamic'] for n in range(1, 6)
               if (p, s, n) not in selected]
    manifest = {'complete_runs': len(ids), 'required_runs': 45, 'missing': missing,
                'excluded_attempts': len(records) - len(ids), 'selected_run_ids': sorted(ids)}
    (session / 'completion.json').write_text(json.dumps(manifest, indent=2))
    if ids:
        packets = summarize(session, ids)
        packet_args = ['--packet-metrics', str(session / 'packet_metrics.csv')] if packets else []
        subprocess.run([sys.executable, str(ROOT / 'analyze_results.py'), '--input', str(clean),
                        '--output', str(session / 'analysis'), *packet_args], check=True)
    build(session)
    print(f'{len(ids)}/45 complete runs. See completion.json for missing conditions.')


if __name__ == '__main__':
    main(sys.argv[1])
