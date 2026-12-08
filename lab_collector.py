"""Single-run controller and collector, launched inside dashserver by lab.py."""
import atexit
import csv
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4

from flask import jsonify, request
from waitress import serve
from logger_server import app, LOG_FILE, ALLOWED_PROFILES, ALLOWED_STRATEGIES

ROOT = Path(__file__).resolve().parent
SESSION = Path(os.environ['DASH_SESSION'])
RUN_LOCK = threading.RLock()
active = None


def command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True)


def set_rate(rate, run_id, profile):
    for ns, dev in [('dashr1', 'r1wan'), ('dashr2', 'r2wan')]:
        prefix = ['ip', 'netns', 'exec', ns, 'tc']
        command(*prefix, 'qdisc', 'replace', 'dev', dev, 'root', 'handle', '1:', 'htb', 'default', '10')
        command(*prefix, 'class', 'replace', 'dev', dev, 'parent', '1:', 'classid', '1:10',
                'htb', 'rate', rate, 'ceil', rate, 'burst', '16k', 'cburst', '16k')
        command(*prefix, 'qdisc', 'replace', 'dev', dev, 'parent', '1:10', 'handle', '10:',
                'netem', 'delay', '0ms', 'limit', '1000')
    path = SESSION / 'network_profile.csv'
    new = not path.exists()
    with path.open('a', newline='') as handle:
        writer = csv.writer(handle)
        if new:
            writer.writerow(['timestamp_utc', 'epoch_s', 'run_id', 'profile', 'capacity_kbps'])
        writer.writerow([time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), time.time(),
                         run_id, profile, int(rate.removesuffix('kbit'))])


def replay(run):
    schedule = {'A': [], 'B': [(30, '1000kbit'), (60, '6000kbit')]} 
    try:
        index = 0
        while not run['stop'].wait(0.25):
            elapsed = time.monotonic() - run['started']
            if time.monotonic() - run['heartbeat'] > 45:
                run['error'] = 'Player heartbeat lost. Run is incomplete.'
                break
            if run['profile'] == 'C':
                step = int(elapsed // 10)
                if step > index:
                    set_rate('4000kbit' if step % 2 else '800kbit', run['id'], 'C')
                    index = step
            else:
                steps = schedule[run['profile']]
                if index < len(steps) and elapsed >= steps[index][0]:
                    set_rate(steps[index][1], run['id'], run['profile'])
                    index += 1
    except Exception as exc:
        run['error'] = str(exc)


def stop_run(completed=False, failures=0):
    global active
    if active is None:
        return
    run = active
    run['stop'].set()
    if run.get('thread'):
        run['thread'].join(timeout=5)
    capture = run.get('capture')
    if capture and capture.poll() is None:
        capture.send_signal(signal.SIGINT)
        try:
            capture.wait(timeout=10)
        except subprocess.TimeoutExpired:
            capture.kill()
            capture.wait()
    if capture and capture.returncode != 0:
        run['error'] = 'tcpdump did not exit successfully. Inspect its capture log.'
    run['capture_log'].close()
    pcap = SESSION / 'captures' / (run['id'] + '.pcap')
    try:
        command('editcap', '-F', 'pcapng', str(pcap), str(pcap.with_suffix('.pcapng')))
        pcap.unlink()
    except Exception as exc:
        run['error'] = 'Packet capture conversion failed: ' + str(exc)
    result = {key: run[key] for key in ['id', 'profile', 'strategy', 'run_number', 'error']}
    observed = {'playback_first_frame', 'playback_ended'}.issubset(run['events'])
    if completed and not observed:
        run['error'] = 'Required playback start/end telemetry is missing.'
        result['error'] = run['error']
    result.update(completed=bool(completed and observed and not failures and not run['error']),
                  telemetry_failures=failures)
    (SESSION / 'runs' / (run['id'] + '.json')).write_text(json.dumps(result, indent=2))
    active = None
    return result


@app.before_request
def restrict_controls():
    if request.path in ['/begin', '/finish']:
        origin = request.headers.get('Origin')
        if origin and urlsplit(origin).netloc != request.host:
            return jsonify(error='Origin does not match this lab'), 403
    if request.path == '/log' and request.method == 'POST':
        with RUN_LOCK:
            payload = request.get_json(silent=True) or {}
            if active is None or payload.get('run_id') != active['id']:
                return jsonify(error='Run is no longer active'), 409
            active['heartbeat'] = time.monotonic()
            if active['error']:
                return jsonify(error=active['error']), 503


@app.post('/begin')
def begin():
    global active
    data = request.get_json(silent=True) or {}
    profile, strategy, number = data.get('profile'), data.get('strategy'), data.get('run_number')
    if profile not in ALLOWED_PROFILES or strategy not in ALLOWED_STRATEGIES or type(number) is not int or not 1 <= number <= 5:
        return jsonify(error='Invalid profile, strategy, or run number'), 400
    with RUN_LOCK:
        if active and time.monotonic() - active['heartbeat'] > 45:
            stop_run()
        if active:
            return jsonify(error='A run is active. Finish or reset it first.'), 409
        run_id = f'{profile}_{strategy}_run{number}_{uuid4().hex[:8]}'
        log = (SESSION / 'captures' / (run_id + '.capture.txt')).open('w')
        active = dict(id=run_id, profile=profile, strategy=strategy, run_number=number,
                      started=time.monotonic(), heartbeat=time.monotonic(), stop=threading.Event(),
                      error=None, capture_log=log, events=set())
        try:
            active['capture'] = subprocess.Popen(['ip', 'netns', 'exec', 'dashr2', 'tcpdump',
                '-i', 'r2wan', '-U', '-s', '0', '-w', str(SESSION / 'captures' / (run_id + '.pcap'))],
                stdout=log, stderr=log)
            time.sleep(0.3)
            if active['capture'].poll() is not None:
                raise RuntimeError('tcpdump failed. See capture log.')
            set_rate({'A': '5000kbit', 'B': '10000kbit', 'C': '800kbit'}[profile], run_id, profile)
            active['started'] = time.monotonic()
            active['thread'] = threading.Thread(target=replay, args=(active,), daemon=True)
            active['thread'].start()
        except Exception as exc:
            active['error'] = str(exc)
            stop_run()
            return jsonify(error=str(exc)), 500
        return jsonify(run_id=run_id)


@app.post('/finish')
def finish():
    data = request.get_json(silent=True) or {}
    with RUN_LOCK:
        if active is None or data.get('run_id') != active['id']:
            return jsonify(error='Run ID does not match'), 409
        result = stop_run(data.get('completed') is True, data.get('telemetry_failures', 1))
    return jsonify(result)


@app.get('/status')
def status():
    with RUN_LOCK:
        return jsonify(active=active['id'] if active else None, error=active['error'] if active else None,
                       session=str(SESSION), telemetry=str(LOG_FILE))


@app.after_request
def record_successful_events(response):
    if request.path == '/log' and response.status_code == 201:
        data = request.get_json(silent=True) or {}
        with RUN_LOCK:
            if active and data.get('run_id') == active['id']:
                active['events'].add(data.get('event_type'))
    return response


def shutdown(*_):
    with RUN_LOCK:
        stop_run()
    raise SystemExit(0)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    atexit.register(stop_run)
    serve(app, host='127.0.0.1', port=5001, threads=8)
