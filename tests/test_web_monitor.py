from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import plistlib
import threading

import pytest
from agent_usage_insights import web_monitor as m, watchdog as w

URL = 'https://example.invalid/push/SYNTHETIC_SECRET'


def config(tmp_path):
    return m.WebMonitorConfig(28768, tmp_path/'web.json', tmp_path/'usage.json')


def probe(ready=True):
    return dict(started_at='2026-11-08T00:00:00.000Z', finished_at='2026-11-08T00:00:00.001Z',
                duration_ms=1, http_status=200 if ready else None, category='ready' if ready else 'refused')


def evidence(c):
    raw = m._evidence_path(c.state_path).read_text()
    assert 'SYNTHETIC_SECRET' not in raw and 'https://' not in raw
    runs = json.loads(raw)['runs']
    assert all(w._valid_evidence(r) for r in runs)
    assert all(r['push']['anomaly'] == r['push']['availability'] == 'not_attempted' for r in runs)
    return runs


def test_two_bad_down_two_good_up_and_isolated_evidence(tmp_path, monkeypatch):
    c = config(tmp_path)
    c.usage_state_path.write_text('UNCHANGED')
    results = iter([False, False, True, True])
    monkeypatch.setattr(m, '_probe_dashboard', lambda port, **kwargs: probe(next(results)))
    sent = []
    monkeypatch.setattr(w, 'push_status', lambda url, status, msg: sent.append((status, msg)))
    assert [m.run(c, dashboard_push_url=URL) for _ in range(4)] == ['pending', 'down', 'down', 'up']
    assert sent == [('down', 'Web unavailable'), ('down', 'Web unavailable'), ('up', 'Web available')]
    assert c.usage_state_path.read_text() == 'UNCHANGED'
    assert not m._evidence_path(c.usage_state_path).exists()
    assert len(evidence(c)) == 4
    assert c.state_path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('failure', ['blocked_collection', 'failed_collection', 'anomaly_push'])
def test_usage_failure_cannot_suppress_independent_checks(tmp_path, monkeypatch, failure):
    c = config(tmp_path)
    usage = w.WatchdogConfig(tmp_path/'unused', c.usage_state_path, 100, 200, 50)
    entered, release = threading.Event(), threading.Event()
    errors = []
    def collect(*args):
        entered.set()
        if failure == 'blocked_collection':
            assert release.wait(5)
        if failure == 'failed_collection':
            raise OSError('synthetic collection failure')
        return dict(spike_30m_tokens=0, top_session_30m_tokens=0, top_session_24h_tokens=0)
    monkeypatch.setattr(w, 'collect_metrics', collect)
    sent = []
    def push(url, status, message):
        if url == 'anomaly' and failure == 'anomaly_push':
            raise w.PushError('synthetic')
        sent.append((url, status))
    monkeypatch.setattr(w, 'push_status', push)
    def usage_run():
        try:
            w.run(usage, anomaly_push_url='anomaly', availability_push_url='availability')
        except (OSError, w.PushError) as exc:
            errors.append(type(exc).__name__)
    worker = threading.Thread(target=usage_run)
    worker.start()
    try:
        assert entered.wait(5)
        base = datetime(2026, 11, 8, tzinfo=UTC)
        now = [0]
        monkeypatch.setattr(m, '_probe_dashboard', lambda port, **kwargs: probe())
        # Four independent scheduler ticks span a synthetic 15-minute stall.
        monkeypatch.setattr(w, '_utc_stamp', lambda: (base+timedelta(seconds=now[0])).isoformat(timespec='milliseconds').replace('+00:00', 'Z'))
        for tick in (0, 300, 600, 900):
            now[0] = tick
            m.run(c, dashboard_push_url=URL)
        assert [s for url, s in sent if url == URL] == ['up', 'up', 'up']
        assert len(evidence(c)) == 4
        if failure == 'blocked_collection':
            assert worker.is_alive()
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert bool(errors) == (failure != 'blocked_collection')


def test_disable_legacy_route_skips_secret_probe_and_push(tmp_path, monkeypatch):
    usage = w.WatchdogConfig(tmp_path/'unused', tmp_path/'usage.json', 100, 200, 50, dashboard_port=28768)
    monkeypatch.setattr(w, 'load_config', lambda path: usage)
    monkeypatch.setenv(w.DEFAULT_ANOMALY_PUSH_URL_ENV, 'anomaly')
    monkeypatch.setenv(w.DEFAULT_AVAILABILITY_PUSH_URL_ENV, 'availability')
    monkeypatch.setattr(w, 'dashboard_push_url_file', lambda path: pytest.fail('legacy secret lookup'))
    monkeypatch.setattr(w, '_probe_dashboard', lambda port: pytest.fail('legacy probe'))
    monkeypatch.setattr(w, 'collect_metrics', lambda *args: dict(spike_30m_tokens=0, top_session_30m_tokens=0, top_session_24h_tokens=0))
    sent = []
    monkeypatch.setattr(w, 'push_status', lambda url, status, msg: sent.append(url))
    with pytest.raises(SystemExit) as caught:
        w.main(['--config', str(tmp_path/'unused'), '--disable-dashboard', '--dashboard-push-url-file', str(tmp_path/'not-read')])
    assert caught.value.code == 0 and sent == ['anomaly', 'availability']
    assert 'dashboard' not in json.loads(usage.state_path.read_text())


def cli_files(tmp_path):
    c = config(tmp_path)
    path = tmp_path/'config.json'
    path.write_text(json.dumps(dict(dashboard_port=c.dashboard_port, state_path=str(c.state_path), usage_state_path=str(c.usage_state_path))))
    secret = tmp_path/'url'
    secret.write_text(URL)
    secret.chmod(0o600)
    return c, path, secret


@pytest.mark.parametrize('failure', ['credentials', 'push', 'state'])
def test_cli_failure_privacy_and_stage(tmp_path, monkeypatch, capsys, failure):
    c, path, secret = cli_files(tmp_path)
    monkeypatch.setattr(m, '_probe_dashboard', lambda port, **kwargs: probe())
    monkeypatch.setattr(w, 'push_status', lambda *args: None)
    m.run(c, dashboard_push_url=URL)  # first success makes next run publish
    if failure == 'credentials':
        secret.chmod(0o644)
    elif failure == 'push':
        def fail(*args):
            raise w.PushError(URL)
        monkeypatch.setattr(w, 'push_status', fail)
    else:
        c.state_path.write_text('{"active_reasons": ["SYNTHETIC_SECRET"]}')
    with pytest.raises(SystemExit) as caught:
        m.main(['--config', str(path), '--dashboard-push-url-file', str(secret)])
    assert caught.value.code == 2
    assert capsys.readouterr().err.strip() == 'agent-usage-web-monitor: operation_failed'
    last = evidence(c)[-1]
    assert last['outcome'] == 'failed'
    assert last['stage'] == ('credentials' if failure == 'credentials' else 'dashboard_push' if failure == 'push' else 'credentials')


@pytest.mark.parametrize('bad', ['shared', 'evidence', 'relative', 'symlink', 'hardlink', 'config', 'secret'])
def test_path_guards(tmp_path, bad):
    c, path, secret = cli_files(tmp_path)
    protected = [path, secret]
    if bad == 'shared': c = replace(c, state_path=c.usage_state_path)
    elif bad == 'evidence': c = replace(c, state_path=m._evidence_path(c.usage_state_path))
    elif bad == 'relative': c = replace(c, state_path=Path('relative'))
    elif bad == 'symlink':
        link = tmp_path/'link'; link.symlink_to(tmp_path, target_is_directory=True)
        c = replace(c, state_path=link/'web.json')
    elif bad == 'hardlink':
        c.usage_state_path.write_text('unchanged'); c.state_path.hardlink_to(c.usage_state_path)
    elif bad == 'config': c = replace(c, state_path=path)
    elif bad == 'secret': c = replace(c, state_path=secret)
    with pytest.raises(ValueError): m._validate(c, *protected)


@pytest.mark.parametrize('patch', [dict(dashboard_port=True), dict(dashboard_port=80), dict(source_root='forbidden'), dict(state_path='relative')])
def test_config_rejects_unsupported_or_unsafe(tmp_path, patch):
    c, path, secret = cli_files(tmp_path)
    data = json.loads(path.read_text()); data.update(patch); path.write_text(json.dumps(data))
    with pytest.raises(ValueError): m.load_config(path)


def test_separate_launch_templates():
    root = Path(__file__).parents[1]/'packaging/watchdog'
    web = plistlib.loads((root/'ai.exaedge.agent-usage-web-monitor.plist.tmpl').read_bytes())
    usage = plistlib.loads((root/'ai.exaedge.agent-usage-watchdog.plist.tmpl').read_bytes())
    for p in (web, usage):
        assert p['StartInterval'] == 300 and p['RunAtLoad'] is False and p['Umask'] == 0o77
    assert web['Label'] != usage['Label'] and web['StandardErrorPath'] != usage['StandardErrorPath']
    assert web['ProgramArguments'][1:3] == ['-m', 'agent_usage_insights.web_monitor']
    assert '--disable-dashboard' in usage['ProgramArguments']
    assert '--dashboard-push-url-file' not in usage['ProgramArguments']


def test_migrated_counters_preserve_debounce_and_usage_state(tmp_path, monkeypatch):
    c = config(tmp_path)
    legacy = {'active_reasons': ['spike_30m_tokens'], 'dashboard': {
        'status': 'down', 'consecutive_failures': 0, 'consecutive_successes': 1}}
    c.usage_state_path.write_text(json.dumps(legacy))
    before = c.usage_state_path.read_bytes()
    m._write_state(c.state_path, dict(version=1, role='web_monitor', dashboard=legacy['dashboard']))
    assert m._read_state(c.state_path)['dashboard'] == legacy['dashboard']
    monkeypatch.setattr(m, '_probe_dashboard', lambda port, **kwargs: probe())
    sent = []
    monkeypatch.setattr(w, 'push_status', lambda url, status, msg: sent.append(status))
    assert m.run(c, dashboard_push_url=URL) == 'up'
    assert sent == ['up'] and c.usage_state_path.read_bytes() == before


def test_cli_success_and_missing_config_never_fetches_secret(tmp_path, monkeypatch, capsys):
    c, path, secret = cli_files(tmp_path)
    monkeypatch.setattr(m, '_probe_dashboard', lambda port, **kwargs: probe())
    monkeypatch.setattr(w, 'push_status', lambda *args: None)
    with pytest.raises(SystemExit) as caught:
        m.main(['--config', str(path), '--dashboard-push-url-file', str(secret)])
    assert caught.value.code == 0 and capsys.readouterr().out.strip() == 'Web pending'
    assert evidence(c)[-1]['push']['dashboard'] == 'not_attempted'
    monkeypatch.setattr(m, 'dashboard_push_url_file', lambda path: pytest.fail('must not fetch credential'))
    with pytest.raises(SystemExit) as caught:
        m.main(['--config', str(tmp_path/'missing'), '--dashboard-push-url-file', str(secret)])
    assert caught.value.code == 2 and capsys.readouterr().err.strip() == 'agent-usage-web-monitor: operation_failed'


@pytest.mark.parametrize("value", [0, -1, True, 31, "30", None])
def test_probe_timeout_validation(tmp_path, value):
    c, path, secret = cli_files(tmp_path)
    data = json.loads(path.read_text()); data["probe_timeout_seconds"] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError): m.load_config(path)


def test_config_reload_timeout_and_backward_default(tmp_path):
    c, path, secret = cli_files(tmp_path)
    assert m.load_config(path).probe_timeout_seconds == 30
    for timeout in (30, 3):
        data = json.loads(path.read_text()); data["probe_timeout_seconds"] = timeout
        path.write_text(json.dumps(data))
        assert m.load_config(path).probe_timeout_seconds == timeout


def test_dedicated_timeout_reaches_http_legacy_and_push_unchanged(tmp_path, monkeypatch):
    seen = []
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, count): return b'{"status":"ready"}'
    def open_url(request, *, timeout):
        seen.append(timeout)
        return Response()
    monkeypatch.setattr(w, "urlopen", open_url)
    c = config(tmp_path)
    assert m.run(c, dashboard_push_url=URL) == "pending"
    assert m.run(c, dashboard_push_url=URL) == "up"
    assert w._probe_dashboard(28768)["category"] == "ready"
    assert seen == [30, 30, 10, 3]
