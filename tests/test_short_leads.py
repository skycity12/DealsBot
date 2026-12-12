from types import SimpleNamespace
from unittest.mock import Mock

import leads
import scanner


def redirect(url):
    return SimpleNamespace(status_code=302, headers={'Location': url})


def test_shortener_can_land_on_actual_product_without_fetching_amazon():
    get = Mock(side_effect=[redirect('https://amzlinks.in/p'),
                            redirect('https://www.amazon.eg/-/ar/title/dp/B012345678')])
    assert leads.resolve_product('https://link.amazon/start', get=get) == ('B012345678', None)
    assert [args[0] for args, _ in get.call_args_list] == [
        'https://link.amazon/start', 'https://amzlinks.in/p']


def test_search_and_category_targets_never_count_as_products():
    for path in ('/s?k=B012345678', '/b?node=100', '/stores/a/dp/B012345678', '/s/dp/B012345678'):
        get = Mock(return_value=redirect(f'https://www.amazon.eg{path}'))
        assert leads.resolve_product('https://amzon.my/test', get=get) == (None, 'skip_category')
        get.assert_called_once()


def test_refuses_unapproved_hop_without_requesting_it():
    get = Mock(return_value=redirect('https://www.amazon.eg.invalid/dp/B012345678'))
    assert leads.resolve_product('https://amzon.my/test', get=get) == (None, 'skip_short_domain')
    get.assert_called_once()


def test_source_category_language_still_skips_short_link():
    url = 'https://amzon.my/test'
    assert leads.pick_product_links([f'تصفح كل العروض {url}'], [url]) == ([], 1, 0)
    assert leads.pick_product_links([f'شاشة بسعر 900 جنيه {url}'], [url]) == ([url], 0, 0)


def test_lead_run_tracks_destination_outcomes_and_queues_only_product(monkeypatch):
    posts = [
        (f'AmazonEgyptOffers/{i}', [f'https://amzon.my/{i}'], '', '')
        for i in range(1, 4)
    ]
    monkeypatch.setattr(scanner.requests, 'get', lambda *x, **kw: SimpleNamespace(status_code=200, text=''))
    monkeypatch.setattr(leads, 'parse_channel', lambda *x: posts)
    monkeypatch.setattr(leads, 'resolve_product', Mock(side_effect=[('B012345678', None),
                                                                   (None, 'skip_category'),
                                                                   (None, 'skip_short_domain')]))
    seen, ctx = {'asins': {}}, {}
    s = dict(lead_channels=['AmazonEgyptOffers'], lead_posts_per_run=20, lead_max_checks=0,
             collection_shape='single_only')
    assert scanner.build_lead_cards(s, seen, ctx, {}) == []
    assert list(seen['leads']['asins']) == ['B012345678']
    assert seen['leads']['asins']['B012345678']['source_post'] == posts[0][0]
    assert ctx['stats']['lead_read.AmazonEgyptOffers'] == 3
    assert ctx['stats']['skip_category.AmazonEgyptOffers'] == 1
    assert ctx['stats']['skip_short_domain.AmazonEgyptOffers'] == 1
    assert ctx['stats']['skip_category_posts.AmazonEgyptOffers'] == 1
    assert ctx['stats']['skip_short_domain_posts.AmazonEgyptOffers'] == 1
