from types import SimpleNamespace
from unittest.mock import Mock

import scanner


def setup(monkeypatch, by_channel, *, index=0, asins=None, blocked=False, seen_posts=None):
    opened = []
    def channel(url, **kwargs):
        name = url.rsplit('/', 1)[-1]
        opened.append(name)
        return SimpleNamespace(status_code=200, text=name)
    def posts(name, limit):
        return [(f'{name}/{i}', [f'https://amazon.eg/dp/B{i:09d}'], '', '')
                for i in by_channel.get(name, [])][-limit:]
    monkeypatch.setattr(scanner.requests, 'get', channel)
    monkeypatch.setattr(scanner.leads, 'parse_channel', posts)
    monkeypatch.setattr(scanner, 'post_deal_info', lambda html: {})
    monkeypatch.setattr(scanner.time, 'time', lambda: 1797138720)
    monkeypatch.setattr(scanner.time, 'sleep', lambda s: None)
    fetch = Mock(side_effect=scanner.PageBlocked('CAPTCHA')) if blocked else Mock(return_value='ok')
    monkeypatch.setattr(scanner, 'fetch_page', fetch)
    monkeypatch.setattr(scanner, 'page_unavailable', lambda html: False)
    monkeypatch.setattr(scanner, 'product_card', lambda html, a: (a, 'product', 100, 150, 'image'))
    monkeypatch.setattr(scanner, '_note_offer', lambda *args: None)
    cfg = {'lead_channels': ['A', 'B', 'C', 'D'], 'lead_max_checks': 3, 'lead_posts_per_run': 20,
           'lead_rotation': True, 'collection_shape': 'single_only'}
    state = {'asins': {}, 'leads': {'rotation_index': index, 'posts': seen_posts or {}, 'asins': asins or {}}}
    ctx = {'leads_only': True}
    return opened, fetch, cfg, state, ctx


def test_skips_empty_channel_and_takes_only_three_newest_of_one_channel(monkeypatch):
    opened, fetch, cfg, state, ctx = setup(monkeypatch, {'A': [9], 'B': [1,2,3,4,5], 'C': [6]},
                                           seen_posts={'A/9': 1797138700})
    cards = scanner.build_lead_cards(cfg, state, ctx, {})
    assert opened == ['A', 'B']
    assert [int(card[0][1:]) for card in cards] == [5,4,3]
    assert 'B/2' not in state['leads']['posts']
    assert state['leads']['rotation_index'] == 2
    assert ctx['lead_rotation'] == {'channel':'B', 'inspected':['A','B'], 'source_posts':3,
                                    'product_attempts':3, 'processed':3, 'legacy_attempts':0}
    opened.clear()
    scanner.build_lead_cards(cfg, state, {'leads_only': True}, {})
    assert opened == ['C']


def test_two_blocks_stop_product_attempts_notwithstanding_three_source_posts(monkeypatch):
    opened, fetch, cfg, state, ctx = setup(monkeypatch, {'D': [1,2,3]}, index=3, blocked=True)
    assert scanner.build_lead_cards(cfg, state, ctx, {}) == []
    assert opened == ['D']
    assert fetch.call_count == 2
    assert ctx['stats']['blocked_pages'] == 2
    assert ctx['lead_rotation']['processed'] == 3
    assert ctx['lead_rotation']['product_attempts'] == 2
    assert state['leads']['rotation_index'] == 0
    assert all(not x['done'] for x in state['leads']['asins'].values())


def test_queue_only_uses_selected_channel_and_combined_budget(monkeypatch):
    a=lambda i, ch: (f'B{i:09d}', {'source_post':f'{ch}/{i}', 'done':False, 't':1797138700})
    opened, fetch, cfg, state, ctx = setup(monkeypatch, {'B': [9]}, asins=dict([a(1,'A'), a(2,'B'), a(3,'B'), a(4,'B')]))
    cards = scanner.build_lead_cards(cfg, state, ctx, {})
    assert [int(card[0][1:]) for card in cards] == [9,2,3]
    assert ctx['lead_rotation']['processed'] == 3
    assert not state['leads']['asins']['B000000001']['done']


def test_full_empty_pass_retries_only_one_known_source(monkeypatch):
    records = {'B000000001': {'done':False, 't':1797138700},
               'B000000002': {'source_post':'C/2', 'done':False, 't':1797138700},
               'B000000003': {'source_post':'D/3', 'done':False, 't':1797138700}}
    opened, fetch, cfg, state, ctx = setup(monkeypatch, {}, index=1, asins=records)
    cards = scanner.build_lead_cards(cfg, state, ctx, {})
    assert opened == ['B','C','D','A']
    assert [card[0] for card in cards] == ['B000000002', 'B000000001']
    assert ctx['lead_rotation']['legacy_attempts'] == 1
    assert ctx['lead_rotation']['channel'] == 'C'
    assert state['leads']['rotation_index'] == 3
    assert records['B000000001']['done'] and not records['B000000003']['done']


def test_one_block_does_not_stop_and_three_attempts_is_the_limit(monkeypatch):
    _, fetch, cfg, state, ctx = setup(monkeypatch, {'A': [1,2,3,4]})
    fetch.side_effect = [scanner.PageBlocked('CAPTCHA'), 'ok', 'ok']
    cards = scanner.build_lead_cards(cfg, state, ctx, {})
    assert [int(card[0][1:]) for card in cards] == [3,2]
    assert fetch.call_count == 3
    assert ctx['stats']['blocked_pages'] == 1


def test_blocked_product_persists_and_never_reenters_queue(monkeypatch, tmp_path):
    opened, fetch, cfg, state, ctx = setup(monkeypatch, {'A': [1]}, blocked=True)
    p = tmp_path / 'bot_state.leads.json'
    monkeypatch.setattr(scanner, 'DRY_RUN', False)
    ctx.update(blocked_state_file=p, seen=state, candidate_records={'B000000001': {}})
    assert not scanner.build_lead_cards(cfg, state, ctx, {})
    assert fetch.call_count == 1
    assert 'B000000001' not in state['leads']['asins']
    assert 'B000000001' not in ctx['candidate_records']
    saved = scanner.botstate.load(p)['blocked']
    assert saved['B000000001']['reason'] == 'CAPTCHA'
    state['leads']['posts'].clear()  # even a fresh source post cannot requeue it
    ctx_next = {'leads_only': True, 'blocked_products': saved}
    assert not scanner.build_lead_cards(cfg, state, ctx_next, {})
    assert fetch.call_count == 1
    assert ctx_next['stats']['skip_permanent_block'] == 1
