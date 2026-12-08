"""Own the namespace lab and only the child processes started by this session."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
import pwd
from pathlib import Path
import signal
import shlex
import socket
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--batch', action='store_true')
    parser.add_argument('--https', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('Launch with Start-Linux.sh so namespace setup can use sudo.')
    lock = open('/run/dash-abr-lab.lock', 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('The DASH lab is already running. Close its launcher first.')
    for port in (8080, 8443):
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(('127.0.0.1', port))
            except OSError as exc:
                if exc.errno != 98:
                    raise
                details = subprocess.run(['ss', '-ltnp', f'sport = :{port}'],
                                         capture_output=True, text=True)
                raise SystemExit(
                    f'Port {port} is already in use. Close the earlier DASH launcher '
                    'with Ctrl+C, or stop the process shown below, then launch again.\n'
                    + details.stdout
                ) from None
    existing = subprocess.check_output(['ip', 'netns', 'list'], text=True)
    if any(line.split()[0] in {'dashclient', 'dashr1', 'dashr2', 'dashserver'} for line in existing.splitlines()):
        raise SystemExit('Existing DASH namespaces found. After confirming no lab is running, use sudo bash setup_topology.sh destroy.')
    session = ROOT / 'results' / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    for folder in ('captures', 'runs', 'evidence'):
        (session / folder).mkdir(parents=True, exist_ok=True)
    processes = []
    handles = []
    topology_started = False

    def run(*cmd, **kwargs):
        return subprocess.run(cmd, check=True, **kwargs)

    def launch(cmd, name, **kwargs):
        handle = (session / (name + '.log')).open('w')
        handles.append(handle)
        process = subprocess.Popen(cmd, stdout=handle, stderr=handle, start_new_session=True, **kwargs)
        processes.append(process)
        return process

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        topology_started = True
        run('bash', str(ROOT / 'setup_topology.sh'), 'create')
        evidence = session / 'evidence' / 'routing-and-traceroute.txt'
        with evidence.open('w') as handle:
            run('bash', str(ROOT / 'setup_topology.sh'), 'show', stdout=handle)
            run('ip', 'netns', 'exec', 'dashclient', 'traceroute', '-n', '-I', '-w', '1', '10.0.3.10', stdout=handle)
        tls = ROOT / '.runtime' / 'tls'
        tls.mkdir(parents=True, exist_ok=True)
        if not (tls / 'server.crt').exists():
            run('openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '365',
                '-keyout', str(tls / 'server.key'), '-out', str(tls / 'server.crt'),
                '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1,IP:10.0.3.10')
            (tls / 'server.key').chmod(0o600)
        config = (ROOT / 'nginx.conf').read_text()
        account = pwd.getpwuid(int(os.getenv('SUDO_UID', '0'))).pw_name
        config = f'user {account};\n' + config
        for old, new in [('/srv/www', str(ROOT / 'site')), ('/srv/dash', str(ROOT / 'dash_output')),
                         ('/srv/tls', str(tls)), ('/tmp/dash-abr-nginx', str(session / 'nginx'))]:
            config = config.replace(old, new)
        config = config.replace('proxy_set_header Host $host;', 'proxy_set_header Host $http_host;')
        config = config.replace('worker_processes auto;', 'worker_processes 1;')
        config = config.replace('http {', 'http {\n    client_max_body_size 256k;')
        config_path = ROOT / '.runtime' / 'nginx.conf'
        config_path.write_text(config)
        env = dict(os.environ, DASH_SESSION=str(session), LOG_FILE=str(session / 'telemetry.csv'))
        launch(['ip', 'netns', 'exec', 'dashserver', sys.executable, str(ROOT / 'lab_collector.py')], 'collector', env=env)
        run('ip', 'netns', 'exec', 'dashserver', 'nginx', '-t', '-c', str(config_path))
        launch(['ip', 'netns', 'exec', 'dashserver', 'nginx', '-c', str(config_path), '-g', 'daemon off;'], 'nginx')
        # Capture before the browser connects, including TCP and TLS handshakes.
        capture = launch(['ip', 'netns', 'exec', 'dashr2', 'tcpdump', '-i', 'r2wan', '-U', '-s', '0',
                          '-w', str(session / 'captures' / 'session.pcap')], 'capture')
        for port in (8080, 8443):
            bridge = shlex.join(['ip', 'netns', 'exec', 'dashclient', sys.executable,
                                 str(ROOT / 'bridge.py'), str(port)])
            launch(['socat', f'TCP-LISTEN:{port},bind=127.0.0.1,reuseaddr,fork', f'EXEC:{bridge}'], f'bridge-{port}')
        for _ in range(60):
            if any(p.poll() is not None for p in processes):
                raise RuntimeError(f'A lab service exited. Inspect logs in {session}')
            try:
                with urllib.request.urlopen('http://127.0.0.1:8080/telemetry/health', timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.5)
        else:
            raise RuntimeError('The routed telemetry health check failed.')
        (ROOT / '.runtime' / 'session.json').write_text(json.dumps({'session': str(session)}))
        print(f'\nSession folder: {session}\nPlayer: http://localhost:8080/\nHTTP/2: https://localhost:8443/\n', flush=True)
        print('Traffic enters dashclient and crosses R1 and R2. Ctrl+C stops the lab and saves results.', flush=True)
        if args.batch:
            run(sys.executable, str(ROOT / 'batch.py'), '--url',
                'https://localhost:8443/' if args.https else 'http://localhost:8080/', '--session', str(session))
        else:
            while True:
                time.sleep(1)
                if any(p.poll() is not None for p in processes):
                    raise RuntimeError(f'A lab service exited. Inspect {session}')
    except KeyboardInterrupt:
        print('\nSaving session and shutting down owned services...', flush=True)
    finally:
        # Collector first finalizes per-run captures while namespaces still exist.
        for process in processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
        for handle in handles:
            handle.close()
        pcap = session / 'captures' / 'session.pcap'
        if pcap.exists():
            converted = subprocess.run(['editcap', '-F', 'pcapng', str(pcap), str(pcap.with_suffix('.pcapng'))])
            if converted.returncode == 0:
                pcap.unlink()
        if topology_started:
            subprocess.run(['bash', str(ROOT / 'setup_topology.sh'), 'destroy'])
        subprocess.run([sys.executable, str(ROOT / 'finalize.py'), str(session)])
        uid, gid = int(os.getenv('SUDO_UID', '0')), int(os.getenv('SUDO_GID', '0'))
        for path in [session, *session.rglob('*')]:
            os.chown(path, uid, gid)
        print(f'Results saved in {session}', flush=True)


if __name__ == '__main__':
    os.chdir(ROOT)
    main()
