from datetime import UTC, datetime
import json
from pathlib import Path
import socket
from urllib.error import HTTPError, URLError

import pytest
import agent_usage_insights.watchdog as w

SECRET = 'SYNTHETIC_TOKEN_BODY_EXCEPTION_MUST_NOT_PERSIST'


class Response:
    def __init__(self, status=200, body=b'{"status":"ready"}'):
        self.status, self.body = status, body
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, limit):
        assert limit == 256
        return self.body


@pytest.mark.parametrize('result,category,status', [
    (Response(), 'ready', 200),
    (Response(503, SECRET.encode()), 'http_status', 503),
    (HTTPError('https://example/' + SECRET, 404, SECRET, None, None), 'http_status', 404),
    (Response(200, SECRET.encode()), 'invalid_json', 200),
    (Response(200, b'\xff'), 'invalid_json', 200),
    (Response(200, json.dumps({'status': SECRET}).encode()), 'not_ready', 200),
    (URLError(TimeoutError(SECRET)), 'timeout', None),
    (TimeoutError(SECRET), 'timeout', None),
    (URLError(socket.gaierror(-2, SECRET)), 'dns', None),
    (URLError(ConnectionRefusedError(SECRET)), 'refused', None),
    (OSError(SECRET), 'network', None),
])
def test_probe_fixed_categories_and_timing(monkeypatch, result, category, status):
    ticks = iter((10.0, 10.125))
    monkeypatch.setattr(w.time, 'monotonic', lambda: next(ticks))
    def open_(url, timeout):
        assert url == 'http://127.0.0.1:28768/api/v1/readiness' and timeout == 3
        if isinstance(result, Exception): raise result
        return result
    monkeypatch.setattr(w, 'urlopen', open_)
    record = w._probe_dashboard(28768)
    assert record['category'] == category and record['http_status'] == status
    assert record['duration_ms'] == 125
    assert record['started_at'] and record['finished_at']
    assert SECRET not in json.dumps(record)


def config(tmp_path, dashboard=True):
    return w.WatchdogConfig(tmp_path/'synthetic', tmp_path/'state.json', 100, 200, 60,
                            dashboard_port=28768 if dashboard else None)


def run(config):
    return w.run(config, anomaly_push_url='https://example/anomaly/' + SECRET,
                 availability_push_url='https://example/availability/' + SECRET,
                 dashboard_push_url='https://example/dashboard/' + SECRET if config.dashboard_port else None,
                 now=datetime(2026, 11, 3, tzinfo=UTC))


def evidence(config):
    path = config.state_path.with_name(config.state_path.name + '.evidence.json')
    raw = path.read_text()
    assert SECRET not in raw
    assert len(raw.encode()) <= w.MAX_EVIDENCE_BYTES
    assert path.stat().st_mode & 0o777 == 0o600
    data = json.loads(raw)
    assert len(data['runs']) <= w.MAX_EVIDENCE_RUNS
    return data['runs']


def metrics(monkeypatch):
    monkeypatch.setattr(w, 'collect_metrics', lambda *args: dict(spike_30m_tokens=0, top_session_24h_tokens=0, top_session_30m_tokens=0))


@pytest.mark.parametrize('failed_route', [None, 'anomaly', 'dashboard', 'availability'])
def test_run_separates_probe_and_push_failures(tmp_path, monkeypatch, failed_route):
    c = config(tmp_path); metrics(monkeypatch)
    # Enter an existing stable Web state so all three routes are eligible.
    w._write_state(c.state_path, {'active_reasons': [], 'dashboard': {'status': 'up', 'consecutive_successes': 2, 'consecutive_failures': 0}})
    monkeypatch.setattr(w, 'urlopen', lambda *args, **kwargs: Response(200, SECRET.encode()))
    sent = []
    def push(url, status, message):
        route = url.split('/')[3]
        current = evidence(c)[-1]
        assert current['outcome'] == 'running' and current['finished_at'] is None
        assert current['stage'] == route + '_push'
        sent.append(route)
        if route == failed_route: raise w.PushError(SECRET)
    monkeypatch.setattr(w, 'push_status', push)
    if failed_route:
        with pytest.raises(w.PushError): run(c)
    else:
        assert run(c)[0] == 'up'
    record = evidence(c)[-1]
    assert record['probe']['category'] == 'invalid_json'
    assert record['outcome'] == ('failed' if failed_route else 'succeeded')
    assert record['finished_at'] and record['duration_ms'] >= 0
    routes = ['anomaly', 'dashboard', 'availability']
    expected = routes[:routes.index(failed_route)+1] if failed_route else routes
    assert sent == expected
    assert record['stage'] == failed_route + '_push' if failed_route else record['stage'] == 'completed'
    for route in routes:
        assert record['push'][route] == ('failed' if route == failed_route else 'succeeded' if route in expected else 'not_attempted')


def test_long_collection_is_observable_before_completion(tmp_path, monkeypatch):
    c = config(tmp_path, False)
    clock = [1.0]
    monkeypatch.setattr(w.time, 'monotonic', lambda: clock[0])
    def collect(*args):
        assert evidence(c)[-1]['outcome'] == 'running'
        assert evidence(c)[-1]['stage'] == 'collection'
        clock[0] += 632
        return dict(spike_30m_tokens=0, top_session_24h_tokens=0, top_session_30m_tokens=0)
    monkeypatch.setattr(w, 'collect_metrics', collect)
    monkeypatch.setattr(w, 'push_status', lambda *args: None)
    run(c)
    record = evidence(c)[-1]
    assert record['duration_ms'] == 632000 and record['probe'] is None
    assert record['push']['dashboard'] == 'not_attempted'


def test_collection_failure_records_finish_without_sending(tmp_path, monkeypatch):
    c = config(tmp_path)
    monkeypatch.setattr(w, 'collect_metrics', lambda *args: (_ for _ in ()).throw(OSError(SECRET)))
    monkeypatch.setattr(w, 'push_status', lambda *args: pytest.fail('must not send'))
    with pytest.raises(OSError): run(c)
    record = evidence(c)[-1]
    assert record['outcome'] == 'failed' and record['stage'] == 'collection'
    assert record['finished_at'] and record['duration_ms'] >= 0
    assert set(record['push'].values()) == {'not_attempted'}


def test_retention_limits_and_untrusted_history(tmp_path, monkeypatch):
    c = config(tmp_path, False); metrics(monkeypatch)
    monkeypatch.setattr(w, 'push_status', lambda *args: None)
    monkeypatch.setattr(w, 'MAX_EVIDENCE_RUNS', 3)
    for _ in range(5): run(c)
    assert len(evidence(c)) == 3
    # Exercise bytes independently of the count cap.
    monkeypatch.setattr(w, 'MAX_EVIDENCE_BYTES', 700)
    run(c)
    assert len(evidence(c)) < 3
    path = c.state_path.with_name(c.state_path.name + '.evidence.json')
    old = evidence(c)[-1]
    monkeypatch.setattr(w, 'MAX_EVIDENCE_BYTES', 64 * 1024)
    malformed = dict(old, stage=[SECRET])
    path.write_text(json.dumps({'runs': [dict(old, injected=SECRET), malformed, old]}))
    run(c)
    assert all(w._valid_evidence(item) for item in evidence(c))
    assert not list(tmp_path.glob('.watchdog-evidence-*'))


@pytest.mark.parametrize('unsafe', ['symlink', 'public', 'fifo'])
def test_unsafe_evidence_target_is_preserved_and_does_not_change_run(tmp_path, monkeypatch, capsys, unsafe):
    import os
    c = config(tmp_path, False); metrics(monkeypatch)
    monkeypatch.setattr(w, 'push_status', lambda *args: None)
    path = c.state_path.with_name(c.state_path.name + '.evidence.json')
    target = tmp_path/'protected'; target.write_text(SECRET)
    if unsafe == 'symlink': path.symlink_to(target)
    elif unsafe == 'public': path.write_text(SECRET); path.chmod(0o644)
    else: os.mkfifo(path, 0o600)
    assert run(c)[0] == 'up'
    assert target.read_text() == SECRET
    if unsafe == 'public': assert path.read_text() == SECRET
    assert 'evidence_write_failed' in capsys.readouterr().err


def test_evidence_failure_preserves_push_failure(tmp_path, monkeypatch, capsys):
    c = config(tmp_path, False); metrics(monkeypatch)
    monkeypatch.setattr(w.tempfile, 'mkstemp', lambda **kwargs: (_ for _ in ()).throw(OSError(SECRET)))
    monkeypatch.setattr(w, 'push_status', lambda *args: (_ for _ in ()).throw(w.PushError('fixed failure')))
    with pytest.raises(w.PushError, match='fixed failure'): run(c)
    err = capsys.readouterr().err
    assert SECRET not in err and 'evidence_write_failed' in err


def test_cli_retains_active_threshold_exit_one(tmp_path, monkeypatch):
    c = config(tmp_path, False)
    monkeypatch.setattr(w, 'load_config', lambda path: c)
    monkeypatch.setattr(w, 'collect_metrics', lambda *args: dict(spike_30m_tokens=100, top_session_24h_tokens=0, top_session_30m_tokens=0))
    monkeypatch.setattr(w, 'push_status', lambda *args: None)
    monkeypatch.setenv(w.DEFAULT_ANOMALY_PUSH_URL_ENV, 'https://example/anomaly')
    monkeypatch.setenv(w.DEFAULT_AVAILABILITY_PUSH_URL_ENV, 'https://example/availability')
    with pytest.raises(SystemExit) as caught:
        w.main(['--config', str(tmp_path/'synthetic-config')])
    assert caught.value.code == 1
    assert evidence(c)[-1]['outcome'] == 'succeeded'


def test_pending_web_is_not_attempted_and_actual_push_error_is_fixed(tmp_path, monkeypatch):
    c = config(tmp_path); metrics(monkeypatch)
    calls = []
    def open_(request, timeout):
        if isinstance(request, str): return Response()
        calls.append(request.full_url)
        raise URLError(SECRET)
    monkeypatch.setattr(w, 'urlopen', open_)
    with pytest.raises(w.PushError, match='^Uptime Kuma Push request failed$'):
        run(c)
    record = evidence(c)[-1]
    assert record['probe']['category'] == 'ready'
    assert record['push'] == dict(anomaly='failed', dashboard='not_attempted', availability='not_attempted')
    assert len(calls) == 1


def test_cli_operation_error_does_not_echo_exception(tmp_path, monkeypatch, capsys):
    c = config(tmp_path, False)
    monkeypatch.setattr(w, 'load_config', lambda path: c)
    monkeypatch.setattr(w, 'collect_metrics', lambda *args: (_ for _ in ()).throw(OSError(SECRET)))
    monkeypatch.setenv(w.DEFAULT_ANOMALY_PUSH_URL_ENV, 'https://example/anomaly')
    monkeypatch.setenv(w.DEFAULT_AVAILABILITY_PUSH_URL_ENV, 'https://example/availability')
    with pytest.raises(SystemExit) as caught:
        w.main(['--config', str(tmp_path/'synthetic-config')])
    assert caught.value.code == 2
    assert capsys.readouterr().err.strip() == 'agent-usage-watchdog: operation_failed'
    assert evidence(c)[-1]['outcome'] == 'failed'
