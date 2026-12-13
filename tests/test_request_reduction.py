from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import scanner


@pytest.mark.parametrize('status', [200, 403, 429, 503])
def test_restriction_stops_at_first_get(monkeypatch, status):
    session = Mock(get=Mock(return_value=SimpleNamespace(status_code=status, text='blocked', headers={})))
    monkeypatch.setattr(scanner, 'SESSION', session)
    monkeypatch.setattr(scanner.amazon_verify, 'looks_blocked', lambda _: True)
    with pytest.raises(scanner.PageBlocked) as exc:
        scanner.fetch_page('https://amazon.eg/dp/B012345678')
    assert scanner.blocked_error(exc.value)
    session.get.assert_called_once()


def test_ordinary_transient_failure_can_still_retry(monkeypatch):
    session = Mock(get=Mock(side_effect=[SimpleNamespace(status_code=502),
                                         SimpleNamespace(status_code=200, text='valid')]))
    monkeypatch.setattr(scanner, 'SESSION', session)
    monkeypatch.setattr(scanner.amazon_verify, 'looks_blocked', lambda _: False)
    monkeypatch.setattr(scanner.time, 'sleep', lambda _: None)
    assert scanner.fetch_page('https://amazon.eg/dp/B012345678') == 'valid'
    assert session.get.call_count == 2


def test_same_run_product_html_is_kept_for_shipping_and_precheck(monkeypatch):
    fetch = Mock(return_value='fresh product HTML')
    monkeypatch.setattr(scanner, 'fetch_page', fetch)
    cache = {}
    first = scanner.product_page_for_run('B012345678', cache)
    assert scanner.product_page_for_run('B012345678', cache) == first
    assert cache['B012345678'] == first
    fetch.assert_called_once()


@pytest.mark.parametrize('next_status', [200, 503, 502])
def test_unmarked_503_gets_at_most_one_more_attempt(monkeypatch, next_status):
    responses = [SimpleNamespace(status_code=x, headers={}, text='no block marker')
                 for x in (503, next_status)]
    session = Mock(get=Mock(side_effect=responses))
    monkeypatch.setattr(scanner, 'SESSION', session)
    monkeypatch.setattr(scanner.amazon_verify, 'looks_blocked', lambda _: False)
    monkeypatch.setattr(scanner.time, 'sleep', lambda _: None)
    if next_status == 200:
        assert scanner.fetch_page('https://amazon.eg/dp/B012345678') == 'no block marker'
    else:
        with pytest.raises((RuntimeError, scanner.PageBlocked)):
            scanner.fetch_page('https://amazon.eg/dp/B012345678')
    assert session.get.call_count == 2
