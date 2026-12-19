from datetime import UTC, datetime, timedelta
import json

import pytest
import agent_usage_insights.watchdog as w

SECRET = 'SYNTHETIC_CREDENTIAL_DETAIL_MUST_NOT_PERSIST'
SERVICE = 'SYNTHETIC_KEYCHAIN_SERVICE_MUST_NOT_PERSIST'
ACCOUNT = 'SYNTHETIC_ACCOUNT_MUST_NOT_PERSIST'


def setup_cli(tmp_path, monkeypatch):
    c = w.WatchdogConfig(tmp_path/'unused-source', tmp_path/'state.json', 100, 200, 60)
    clock = [100.0]
    monkeypatch.setattr(w.time, 'monotonic', lambda: clock[0])
    base = datetime(2026, 11, 3, tzinfo=UTC)
    monkeypatch.setattr(w, '_utc_stamp', lambda: (base + timedelta(seconds=clock[0]-100)).isoformat(timespec='milliseconds').replace('+00:00', 'Z'))
    def load(path):
        clock[0] += 7
        return c
    monkeypatch.setattr(w, 'load_config', load)
    args = ['--config', str(tmp_path/'not-read'),
            '--anomaly-keychain-service', SERVICE, '--anomaly-keychain-account', ACCOUNT+'-a',
            '--availability-keychain-service', SERVICE, '--availability-keychain-account', ACCOUNT+'-b']
    return c, clock, args


def records(c):
    path = c.state_path.with_name(c.state_path.name + '.evidence.json')
    raw = path.read_text()
    assert all(value not in raw for value in [SECRET, SERVICE, ACCOUNT, str(c.source_root), 'https://'])
    assert path.stat().st_mode & 0o777 == 0o600
    assert len(raw.encode()) <= 64*1024
    result = json.loads(raw)['runs']
    assert len(result) <= 48
    assert all(w._valid_evidence(item) for item in result)
    return result


@pytest.mark.parametrize('failed_call', [None, 1, 2])
def test_cli_includes_config_and_credential_time_in_one_record(tmp_path, monkeypatch, capsys, failed_call):
    c, clock, args = setup_cli(tmp_path, monkeypatch)
    count = [0]
    def keychain(service, account):
        count[0] += 1
        current = records(c)
        assert len(current) == 1 and current[0]['outcome'] == 'running'
        assert current[0]['stage'] == 'credentials' and current[0]['finished_at'] is None
        assert current[0]['started_at'] == '2026-11-03T00:00:00.000Z'
        assert set(current[0]['push'].values()) == {'not_attempted'}
        clock[0] += 90 if count[0] == 1 else 12
        if count[0] == failed_call:
            raise ValueError(SECRET)
        return 'https://example/' + ('anomaly/' if count[0] == 1 else 'availability/') + SECRET
    monkeypatch.setattr(w, 'keychain_push_url', keychain)
    def metrics(*args):
        assert records(c)[-1]['stage'] == 'collection'
        clock[0] += 20
        return dict(spike_30m_tokens=0, top_session_24h_tokens=0, top_session_30m_tokens=0)
    monkeypatch.setattr(w, 'collect_metrics', metrics)
    sent = []
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
    def open_(request, timeout):
        assert timeout == 10
        sent.append(request.full_url.split('/')[3])
        return Response()
    monkeypatch.setattr(w, 'urlopen', open_)
    with pytest.raises(SystemExit) as caught:
        w.main(args)
    result = records(c)
    assert len(result) == 1  # CLI and run share one record rather than creating two.
    r = result[0]
    assert r['duration_ms'] == (97000 if failed_call == 1 else 109000 if failed_call == 2 else 129000)
    assert r['finished_at'] and r['probe'] is None
    if failed_call:
        assert caught.value.code == 2 and r['outcome'] == 'failed' and r['stage'] == 'credentials'
        assert set(r['push'].values()) == {'not_attempted'} and not sent
        assert capsys.readouterr().err.strip() == 'agent-usage-watchdog: operation_failed'
    else:
        assert caught.value.code == 0 and r['outcome'] == 'succeeded' and r['stage'] == 'completed'
        assert sent == ['anomaly', 'availability']
        assert r['push'] == dict(anomaly='succeeded', dashboard='not_attempted', availability='succeeded')


def test_config_failure_has_no_fallback_evidence_destination(tmp_path, monkeypatch, capsys):
    c, clock, args = setup_cli(tmp_path, monkeypatch)
    def fail(path):
        clock[0] += 33
        raise ValueError(SECRET)
    monkeypatch.setattr(w, 'load_config', fail)
    monkeypatch.setattr(w, 'keychain_push_url', lambda *args: pytest.fail('must not retrieve credentials'))
    with pytest.raises(SystemExit) as caught:
        w.main(args)
    assert caught.value.code == 2
    assert capsys.readouterr().err.strip() == 'agent-usage-watchdog: operation_failed'
    assert list(tmp_path.iterdir()) == []
