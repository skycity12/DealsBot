"""Offline tests (no network, no Telegram, no Amazon). Run:  python -m unittest discover -s tests -v"""
import copy
import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import botstate  # noqa: E402
import categories as cats  # noqa: E402
import weekly  # noqa: E402

CAIRO = ZoneInfo("Africa/Cairo")
CONFIG = json.loads((ROOT / "scanner_config.json").read_text(encoding="utf-8"))
CATS = CONFIG["categories"]
LINK = lambda asin: f"https://www.amazon.eg/dp/{asin}?tag=offershunte0f-21"  # noqa: E731


def cai(y, m, d, hh=0, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=CAIRO)


class FakeClient:
    """Records calls; can fail chosen methods. Behaves like a live bot."""

    def __init__(self, fail=None, perms=None):
        self.calls, self.fail, self.n = [], dict(fail or {}), 1000
        self.perms = perms or {"status": "administrator", "can_post_messages": True,
                               "can_edit_messages": True}
        self.ws = None

    def bind(self, ws):
        self.ws = ws

    def call(self, method, payload):
        weekly._guard(method, payload)
        self.calls.append((method, copy.deepcopy(payload)))
        if self.fail.get(method, 0) > 0:
            self.fail[method] -= 1
            raise weekly.TelegramError(f"{method}: boom")
        self.n += 1
        if method == "getMe":
            return {"id": 7}
        if method == "getChatMember":
            return dict(self.perms)
        if method == "sendMessage":
            return {"message_id": self.n}
        if method == "sendPoll":
            return {"message_id": self.n, "poll": {"id": f"p{self.n}"}}
        if method == "stopPoll":
            return {"total_voter_count": 5, "is_closed": True,
                    "options": [{"text": "لبس", "voter_count": 3, "voters": ["secret"]},
                                {"text": "جزم", "voter_count": 2}]}
        return True

    def names(self):
        return [m for m, _ in self.calls]


def seeded_state(path, now, n=8, shipped=True):
    st = botstate.load(path)
    for i in range(n):
        c = weekly.new_candidate(f"B0TEST{i:04d}", f"Product number {i} حذاء", "جزم", now,
                                 origin="lead")   # only lead deals may reach the digest
        c.update(verified=True, amazon_sold=(i % 2 == 0), shipped_by_amazon=shipped)
        c["days"] = [(now.date() - timedelta(days=d)).isoformat() for d in range(i % 5)] or [now.date().isoformat()]
        st["candidates"][c["asin"]] = c
    botstate.save(path, st)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.sf = self.dir / "bot_state.json"
        self.cfg = copy.deepcopy(CONFIG)
        self.cfg["weekly"]["enabled"] = True   # the live config has it off
        self.settings = {"timezone": "Africa/Cairo", "channel_id": "@chan"}
        # Thursday 2026-11-26 21:05 Cairo is inside the weekly window
        self.now = cai(2026, 11, 26, 21, 5)

    def tearDown(self):
        self.tmp.cleanup()

    def run_job(self, client, live=True, now=None):
        return weekly.run_weekly(self.cfg, self.settings, state_file=self.sf, live=live,
                                 client=client, link_fn=LINK, now=now or self.now,
                                 handle="@OffersHunter2026", log=lambda *_: None)


class TestCategories(unittest.TestCase):
    def test_config_valid(self):
        cats.validate(CATS)

    def test_examples(self):
        c = lambda t: cats.classify(t, CATS)["hashtag"]  # noqa: E731
        self.assertEqual(c("كفر حماية لموبايل سامسونج"), "#اكسسوارات_موبايل")   # accessory before phone
        self.assertEqual(c("Samsung Galaxy A55 5G Smartphone"), "#موبايلات")
        self.assertEqual(c("Tefal Air Fryer 4L"), "#أجهزة_منزلية")
        self.assertEqual(c("Nike Running Shoes men"), "#جزم")
        self.assertEqual(c("تيشيرت قطن رجالي"), "#لبس")
        self.assertEqual(c("Fantasy novel"), "#متنوع")                         # 'fan' must not match
        self.assertEqual(c(""), "#متنوع")

    def test_validate_rejects_bad(self):
        with self.assertRaises(ValueError):
            cats.validate([{"name": "x", "hashtag": "x"}])
        with self.assertRaises(ValueError):
            cats.validate([{"name": "x", "hashtag": "#x"}])   # no default


class TestTime(unittest.TestCase):
    def test_quiet_hours(self):
        q = {"start": "00:00", "end": "09:00"}
        self.assertTrue(in_q(cai(2026, 11, 22, 0, 0), q))
        self.assertTrue(in_q(cai(2026, 11, 22, 8, 59), q))
        self.assertFalse(in_q(cai(2026, 11, 22, 9, 0), q))
        self.assertFalse(in_q(cai(2026, 11, 22, 23, 59), q))
        wrap = {"start": "22:00", "end": "06:00"}
        self.assertTrue(in_q(cai(2026, 11, 22, 23, 0), wrap))
        self.assertTrue(in_q(cai(2026, 11, 22, 5, 0), wrap))
        self.assertFalse(in_q(cai(2026, 11, 22, 12, 0), wrap))
        self.assertFalse(in_q(cai(2026, 11, 22, 3, 0), None))

    def test_dst_handled_by_zoneinfo_not_fixed_utc(self):
        w = CONFIG["weekly"]
        winter = weekly.scheduled_time(cai(2027, 1, 14, 22, 0), w["weekday"], w["hour"], w["minute"])
        summer = weekly.scheduled_time(cai(2027, 7, 15, 22, 0), w["weekday"], w["hour"], w["minute"])
        self.assertEqual((winter.hour, summer.hour), (21, 21))                 # always 21:00 Cairo
        self.assertEqual(winter.astimezone(timezone.utc).hour, 19)              # UTC+2
        self.assertEqual(summer.astimezone(timezone.utc).hour, 18)              # UTC+3 (DST)

    def test_due_window_and_week_key(self):
        w = CONFIG["weekly"]
        self.assertFalse(weekly.check_due(cai(2026, 11, 26, 20, 59), w, True)[0])
        due, sched, key = weekly.check_due(cai(2026, 11, 26, 21, 0), w, True)
        self.assertTrue(due)
        self.assertEqual(sched.weekday(), 3)
        self.assertEqual(key, "2026-W48")
        self.assertTrue(weekly.check_due(cai(2026, 11, 27, 2, 0), w, True)[0])    # live catch-up
        self.assertFalse(weekly.check_due(cai(2026, 11, 27, 4, 0), w, True)[0])
        self.assertFalse(weekly.check_due(cai(2026, 11, 26, 21, 40), w, False)[0])  # dry window short
        self.assertTrue(weekly.check_due(cai(2026, 11, 26, 21, 10), w, False)[0])
        # after midnight the key is still the scheduled Thursday's week
        self.assertEqual(weekly.check_due(cai(2026, 11, 27, 1, 0), w, True)[2], "2026-W48")


def in_q(now, q):
    return weekly.in_quiet_hours(now, q)


class TestRankingAndDigest(Base):
    def test_ranking_deterministic_and_eligibility(self):
        seeded_state(self.sf, self.now, n=9)
        st = botstate.load(self.sf)
        st["candidates"]["B0TEST0003"]["shipped_by_amazon"] = False        # excluded
        st["candidates"]["B0TEST0004"]["last_seen"] = weekly._iso(self.now - timedelta(days=9))  # too old
        w = self.cfg["weekly"]
        a = weekly.select_items(st["candidates"], self.now, w)
        b = weekly.select_items(copy.deepcopy(st["candidates"]), self.now, w)
        self.assertEqual([c["asin"] for c in a], [c["asin"] for c in b])
        self.assertLessEqual(len(a), 7)
        ids = {c["asin"] for c in a}
        self.assertNotIn("B0TEST0003", ids)
        self.assertNotIn("B0TEST0004", ids)
        self.assertTrue(a[0]["amazon_sold"])   # Amazon-sold + more days ranks first

    def test_digest_content_rules(self):
        seeded_state(self.sf, self.now, n=8)
        st = botstate.load(self.sf)
        items = weekly.select_items(st["candidates"], self.now, self.cfg["weekly"])
        text = weekly.build_digest(items, LINK, self.cfg["weekly"], CATS, "@OffersHunter2026")
        for bad in ("جنيه", "EGP", "%", "خصم", "كان:", "بقى", "مخزون", "خطأ", "السعر", "price", "discount"):
            self.assertNotIn(bad, text)
        self.assertEqual(text.count("tag=offershunte0f-21"), len(items))
        self.assertIn("#جزم", text)
        self.assertIn("1. <b>", text)
        self.assertTrue(text.rstrip().endswith(self.cfg["weekly"]["disclosure"]))   # disclosure last
        self.assertLessEqual(len(text), 4096)


class TestWeeklyDryRun(Base):
    def test_dry_run_never_touches_network_or_prod_state(self):
        dry = botstate.state_path(self.dir, False)
        seeded_state(dry, self.now)
        self.sf = dry
        with mock.patch("requests.post", side_effect=AssertionError("network used")):
            r = self.run_job(weekly.SimClient(None, lambda *_: None), live=False)
        self.assertEqual(r, "complete")
        self.assertFalse((self.dir / "bot_state.json").exists())
        st = botstate.load(dry)
        self.assertEqual(st["weekly_sim"]["weeks"]["2026-W48"]["status"], "complete")
        self.assertEqual(st["weekly"]["weeks"], {})              # real section untouched

    def test_gate_logic_in_scanner_expression(self):
        # same expression scanner.main uses: weekly_live needs EVERY condition
        gate = lambda dry, wl, tok, ch: (not dry) and bool(wl) and bool(tok) and bool(ch)  # noqa: E731
        self.assertFalse(gate(True, True, "t", "c"))     # global dry-run wins
        self.assertFalse(gate(False, False, "t", "c"))   # weekly_live=false
        self.assertFalse(gate(False, True, None, "c"))
        self.assertTrue(gate(False, True, "t", "c"))
        self.assertIs(CONFIG["settings"]["dry_run"], False)   # live posting (Dec 10 2026)
        self.assertIs(CONFIG["settings"]["weekly_live"], False)


class TestWeeklyLive(Base):
    def setUp(self):
        super().setUp()
        seeded_state(self.sf, self.now)

    def test_full_run_order_and_payloads(self):
        st = botstate.load(self.sf)
        st["weekly"]["current_digest"] = {"message_id": 111, "week": "2026-W47"}
        st["weekly"]["current_poll"] = {"message_id": 222, "poll_id": "old", "week": "2026-W47",
                                        "options": ["لبس", "جزم"]}
        botstate.save(self.sf, st)
        c = FakeClient()
        self.assertEqual(self.run_job(c), "complete")
        self.assertEqual(c.names(), ["getMe", "getChatMember", "sendMessage", "pinChatMessage",
                                     "unpinChatMessage", "stopPoll", "sendPoll"])
        d = dict(c.calls)
        self.assertEqual(d["unpinChatMessage"], {"chat_id": "@chan", "message_id": 111})
        self.assertEqual(d["stopPoll"], {"chat_id": "@chan", "message_id": 222})
        p = d["sendPoll"]
        self.assertIs(p["is_anonymous"], True)
        self.assertEqual(p["type"], "regular")
        self.assertIs(p["allows_multiple_answers"], True)
        self.assertEqual([o["text"] for o in p["options"]], [c_["name"] for c_ in CATS])
        self.assertNotIn("allow_paid_broadcast", json.dumps(c.calls))
        self.assertNotIn("unpinAllChatMessages", c.names())
        st = botstate.load(self.sf)
        self.assertEqual(st["weekly"]["current_digest"]["message_id"], dict(c.calls)["pinChatMessage"]["message_id"])
        res = st["weekly"]["poll_results"][0]
        self.assertEqual(res["total_voter_count"], 5)
        self.assertNotIn("voters", json.dumps(res))          # no personal data kept
        self.assertEqual(st["weekly"]["current_poll"]["poll_id"][0], "p")

    def test_same_week_not_sent_twice(self):
        c = FakeClient()
        self.assertEqual(self.run_job(c), "complete")
        n = len(c.calls)
        self.assertEqual(self.run_job(c, now=self.now + timedelta(minutes=30)), "already_complete")
        self.assertEqual(len(c.calls), n)

    def test_partial_failure_pin_then_recovery_without_resending(self):
        c = FakeClient(fail={"pinChatMessage": 1})
        self.assertEqual(self.run_job(c), "step_failed:pin_digest")
        self.assertEqual(c.names().count("sendMessage"), 1)
        self.assertNotIn("unpinChatMessage", c.names())       # never unpin before pin succeeded
        self.assertEqual(self.run_job(c, now=self.now + timedelta(minutes=30)), "complete")
        self.assertEqual(c.names().count("sendMessage"), 1)   # digest NOT duplicated
        self.assertEqual(c.names().count("sendPoll"), 1)

    def test_pin_gives_up_old_digest_stays_and_poll_still_sent(self):
        st = botstate.load(self.sf)
        st["weekly"]["current_digest"] = {"message_id": 111, "week": "2026-W47"}
        botstate.save(self.sf, st)
        c = FakeClient(fail={"pinChatMessage": 99})
        t = self.now
        outcomes = []
        for i in range(3):
            outcomes.append(self.run_job(c, now=t + timedelta(minutes=30 * i)))
        self.assertEqual(outcomes[-1], "complete")
        self.assertNotIn("unpinChatMessage", c.names())       # old pin untouched
        self.assertEqual(c.names().count("sendMessage"), 1)

    def test_missing_permissions_abort_before_any_send(self):
        c = FakeClient(perms={"status": "administrator", "can_post_messages": True,
                              "can_edit_messages": False})
        for i in range(3):
            self.run_job(c, now=self.now + timedelta(minutes=30 * i))
        self.assertNotIn("sendMessage", c.names())
        self.assertNotIn("sendPoll", c.names())
        st = botstate.load(self.sf)
        self.assertEqual(st["weekly"]["weeks"]["2026-W48"]["status"], "needs_attention")

    def test_interrupted_send_is_not_retried_blindly(self):
        st = botstate.load(self.sf)
        wk = weekly._new_week("2026-W48", weekly.scheduled_time(self.now, 3, 21, 0))
        wk["steps"]["check_permissions"]["status"] = "done"
        wk["steps"]["send_digest"]["status"] = "in_progress"   # process died mid-send
        wk["digest_text"] = "x"
        st["weekly"]["weeks"]["2026-W48"] = wk
        botstate.save(self.sf, st)
        c = FakeClient()
        self.assertEqual(self.run_job(c), "needs_manual_check")
        self.assertEqual(c.calls, [])

    def test_protected_messages_never_unpinned(self):
        self.cfg["weekly"]["protected_message_ids"] = {"intro": 111, "index": 112}
        st = botstate.load(self.sf)
        st["weekly"]["current_digest"] = {"message_id": 111, "week": "x"}
        botstate.save(self.sf, st)
        c = FakeClient()
        self.assertEqual(self.run_job(c), "complete")
        self.assertNotIn("unpinChatMessage", c.names())

    def test_insufficient_items_posts_nothing(self):
        self.sf.unlink()
        seeded_state(self.sf, self.now, n=3)
        c = FakeClient()
        self.assertEqual(self.run_job(c), "skipped_insufficient_items")
        self.assertEqual(c.calls, [])

    def test_lock_busy_skips(self):
        with botstate.locked(self.sf):
            c = FakeClient()
            self.assertEqual(self.run_job(c), "locked")
            self.assertEqual(c.calls, [])

    def test_stale_lock_is_recovered(self):
        lock = Path(str(self.sf) + ".lock")
        lock.write_text("dead")
        old = datetime.now().timestamp() - 3 * 3600
        import os
        os.utime(lock, (old, old))
        with botstate.locked(self.sf):
            pass
        self.assertFalse(lock.exists())


class TestClientGuards(unittest.TestCase):
    def test_forbidden_methods_and_params(self):
        for bad in ("unpinAllChatMessages", "deleteMessage", "setMessageReaction"):
            with self.assertRaises(weekly.TelegramError):
                weekly._guard(bad, {"chat_id": 1})
        with self.assertRaises(weekly.TelegramError):
            weekly._guard("sendMessage", {"chat_id": 1, "allow_paid_broadcast": True})
        with self.assertRaises(weekly.TelegramError):
            weekly._guard("unpinChatMessage", {"chat_id": 1})          # no message_id

    def test_poll_validation(self):
        weekly.validate_poll("ok?", ["a", "b"])
        with self.assertRaises(ValueError):
            weekly.validate_poll("q", ["only one"])
        with self.assertRaises(ValueError):
            weekly.validate_poll("q" * 301, ["a", "b"])

    def test_poll_options_follow_categories(self):
        # one option per category, in config order (the list changed on Dec 10 2026)
        self.assertEqual(weekly.poll_options(CONFIG),
                         [c["name"] for c in CATS])


class TestCandidateMemory(Base):
    def test_no_price_fields_and_merge(self):
        c = weekly.touch({}, "B0AAAAAAAA", "Shoes", "جزم", self.now)
        self.assertFalse({"price", "list_price", "discount", "stock"} & set(c))
        disk = {"B0AAAAAAAA": copy.deepcopy(c)}
        mem = {"B0AAAAAAAA": copy.deepcopy(c)}
        mem["B0AAAAAAAA"]["days"].append("2026-11-27")
        mem["B0AAAAAAAA"]["deferred"] = True
        weekly.merge_candidates(disk, mem)
        self.assertEqual(len(disk["B0AAAAAAAA"]["days"]), 2)
        self.assertTrue(disk["B0AAAAAAAA"]["deferred"])

    def test_flush_daily_counter_resets_by_date(self):
        weekly.flush_scan_state(self.sf, {}, "2026-11-22", 4, self.now)
        weekly.flush_scan_state(self.sf, {}, "2026-11-22", 3, self.now)
        self.assertEqual(weekly.daily_count(botstate.load(self.sf), "2026-11-22"), 7)
        self.assertEqual(weekly.daily_count(botstate.load(self.sf), "2026-11-23"), 0)


class TestCaption(unittest.TestCase):
    def test_caption_carries_no_hashtags(self):
        import scanner
        cat = cats.classify("Nike shoes", CATS)
        cap = scanner.build_caption("Nike shoes", 500, 1000, 50, CONFIG["settings"], "#x", None, cat)
        self.assertNotIn("#", cap)
        self.assertIn("اشترك في", cap.splitlines()[-1])      # the footer stays


class TestBundleOverlap(unittest.TestCase):
    """A single and a bundle carrying the same ASIN never both go out close together."""

    def setUp(self):
        import scanner
        self.scanner = scanner
        self.saved = dict(scanner.BUNDLES)
        scanner.BUNDLES.clear()
        scanner.BUNDLES["B0AAAAAAAA+B0BBBBBBBB"] = {
            "items": [{"asin": "B0AAAAAAAA", "price": 100},
                      {"asin": "B0BBBBBBBB", "price": 200}],
            "source_key": "B0AAAAAAAA+B0BBBBBBBB",
        }

    def tearDown(self):
        self.scanner.BUNDLES.clear()
        self.scanner.BUNDLES.update(self.saved)

    def test_single_inside_a_queued_bundle_steps_aside(self):
        deals = [{"asin": "B0AAAAAAAA"}, {"asin": "B0AAAAAAAA+B0BBBBBBBB"}]
        self.assertEqual(self.scanner.bundle_members_in(deals),
                         {"B0AAAAAAAA", "B0BBBBBBBB"})

    def test_bundle_holds_while_an_item_is_fresh(self):
        now = time.time()
        bundle = self.scanner.BUNDLES["B0AAAAAAAA+B0BBBBBBBB"]
        fresh = {"asins": {"B0BBBBBBBB": {"price": 200, "t": now - 60}}}
        self.assertEqual(self.scanner.bundle_items_posted_recently(bundle, fresh),
                         ["B0BBBBBBBB"])
        old = {"asins": {"B0BBBBBBBB": {
            "price": 200,
            "t": now - (self.scanner.BUNDLE_OVERLAP_HOLD_HOURS + 1) * 3600}}}
        self.assertEqual(self.scanner.bundle_items_posted_recently(bundle, old), [])

    def test_bundle_with_no_recent_items_is_not_held(self):
        bundle = self.scanner.BUNDLES["B0AAAAAAAA+B0BBBBBBBB"]
        self.assertEqual(self.scanner.bundle_items_posted_recently(bundle, {"asins": {}}), [])


class TestBundleShape(unittest.TestCase):
    """A variant list is not a bundle, a bundle is capped, and labels never dangle."""

    def setUp(self):
        import scanner
        self.scanner = scanner

    def test_one_product_in_many_variants_is_not_a_bundle(self):
        titles = ["سائل تنظيف لجميع الاغراض من فيبا برائحة الليمون، 500 جرام",
                  "سائل تنظيف لجميع الاغراض من فيبا، 2 كجم ليمون",
                  "سائل تنظيف لجميع الاغراض من فيبا، 4 كجم، تفاح اخضر"]
        self.assertTrue(self.scanner._same_product_family([{"title": t} for t in titles]))

    def test_mixed_products_are_a_bundle(self):
        titles = ["مفرمة متعددة الاستخدامات", "خلاط بلينديو 450 وات",
                  "خلاط بليند فورس من مولينكس"]
        self.assertFalse(self.scanner._same_product_family([{"title": t} for t in titles]))

    def test_bundle_cap_is_four(self):
        self.assertEqual(self.scanner.BUNDLE_MAX_ITEMS, 4)

    def test_six_products_post_as_four_and_two(self):
        items = [{"asin": f"B{i}"} for i in range(6)]
        chunks = self.scanner.split_bundle_items(items)
        self.assertEqual([len(c) for c in chunks], [4, 2])

    def test_ten_products_post_as_four_four_two(self):
        items = [{"asin": f"B{i}"} for i in range(10)]
        chunks = self.scanner.split_bundle_items(items)
        self.assertEqual([len(c) for c in chunks], [4, 4, 2])

    def test_a_remainder_of_one_is_kept_as_its_own_chunk(self):
        items = [{"asin": f"B{i}"} for i in range(9)]
        chunks = self.scanner.split_bundle_items(items)
        self.assertEqual([len(c) for c in chunks], [4, 4, 1])

    def test_splitting_drops_nothing_and_keeps_the_order(self):
        items = [{"asin": f"B{i}", "price": i} for i in range(7)]
        chunks = self.scanner.split_bundle_items(items)
        self.assertEqual([it["asin"] for c in chunks for it in c],
                         [it["asin"] for it in items])

    def test_a_short_list_stays_one_bundle(self):
        self.assertEqual([len(c) for c in
                          self.scanner.split_bundle_items([{"asin": "A"}] * 4)], [4])

class TestBundleDropsPostedItems(unittest.TestCase):
    """A bundle skips the members already posted in the window (owner, Dec 10 2026).

    The rest of the bundle still goes out; when one product is left it posts as a
    normal single product, never as a bundle of one.
    """

    PAGE = ('<div id="productTitle">منتج رقم {a} للاختبار</div>'
            '<div id="corePrice_feature_div"><span class="priceToPay">'
            '<span class="a-offscreen">EGP100</span></span></div>'
            '<span class="a-price a-text-price"><span class="a-offscreen">EGP150</span></span>'
            '<a id="sellerProfileTriggerId">Shop</a>'
            '<div id="fulfillerInfoFeature_feature_div">Ships from Amazon</div>')

    def setUp(self):
        import scanner
        self.scanner = scanner
        self.saved = dict(scanner.BUNDLES)
        scanner.BUNDLES.clear()
        self.s = json.loads((ROOT / "scanner_config.json").read_text(encoding="utf-8"))["settings"]
        self.s["repost_after_days"] = 1
        self.s["repost_min_drop"] = 0.1

    def tearDown(self):
        self.scanner.BUNDLES.clear()
        self.scanner.BUNDLES.update(self.saved)

    def _build(self, recent):
        page = lambda a: self.PAGE.format(a=a)  # noqa: E731
        seen = {"asins": {a: {"price": 100, "t": time.time() - 60} for a in recent}, "fps": {}}
        with mock.patch.object(self.scanner, "fetch_page", lambda url, retries=4: page(url.split("/dp/")[1][:10])), \
                mock.patch.object(self.scanner.time, "sleep", lambda *_: None):
            return self.scanner.build_bundle("B0AAAAAAAA+B0BBBBBBBB+B0CCCCCCCC",
                                             self.s, seen=seen, posted={})

    def test_a_posted_member_leaves_the_bundle(self):
        cards, _ = self._build(["B0BBBBBBBB"])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0][0], "B0AAAAAAAA+B0CCCCCCCC")
        self.assertEqual([it["asin"] for it in self.scanner.BUNDLES[cards[0][0]]["items"]],
                         ["B0AAAAAAAA", "B0CCCCCCCC"])

    def test_two_posted_members_leave_one_product_which_posts_alone(self):
        cards, _ = self._build(["B0AAAAAAAA", "B0BBBBBBBB"])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0][0], "B0CCCCCCCC")          # an ASIN key: a single post
        self.assertNotIn("B0CCCCCCCC", self.scanner.BUNDLES)

    def test_nothing_posted_keeps_the_whole_bundle(self):
        cards, _ = self._build([])
        self.assertEqual(len(cards), 1)
        self.assertEqual(len(self.scanner.BUNDLES[cards[0][0]]["items"]), 3)


class TestQuantityOffer(unittest.TestCase):
    """A "2 for the price of 1" deal is read and priced, not dropped for having no %."""

    def setUp(self):
        import offers
        self.offers = offers

    def test_two_for_one_is_read(self):
        self.assertEqual(self.offers._qty_offer("Savings: Get 2 for the price of 1"), (2, 1))

    def test_three_for_two_is_read(self):
        self.assertEqual(self.offers._qty_offer("3 for 2"), (3, 2))

    def test_arabic_quantity_offer_is_read(self):
        self.assertEqual(self.offers._qty_offer("قطعتين بسعر قطعة، ضيف قطعتين أثناء الشراء"), (2, 1))

    def test_buy_one_get_one_free_is_read(self):
        self.assertEqual(self.offers._qty_offer("Buy 1 get 1 free"), (2, 1))

    def test_plain_text_is_not_an_offer(self):
        self.assertIsNone(self.offers._qty_offer("كيس توفي 200 جرام"))

    def test_page_offer_finds_the_savings_badge(self):
        html = ('<html><div id="promoPriceBlockMessage_feature_div">'
                'Savings: Get 2 for the price of 1</div></html>')
        found = self.offers.page_offers(html)
        self.assertEqual([(o["kind"], o["pieces"], o["pay"]) for o in found], [("qty", 2, 1)])

    def test_caption_prints_the_price_of_the_pair_and_of_one_piece(self):
        line = self.offers.caption_line({"kind": "qty", "pieces": 2, "pay": 1}, 85)
        self.assertIn("85 جنيه", line)          # what the buyer pays for the two
        self.assertIn("42.5 جنيه", line)        # what one bag then costs
        self.assertNotIn("42.50", line)

    def test_the_same_offer_twice_prints_once(self):
        page = [{"kind": "coupon", "percent": 20,
                 "condition": {"kind": "card", "name": "NBE Visa Signature", "signin": True}},
                {"kind": "coupon", "percent": 20, "pieces": 70,
                 "condition": {"kind": "card", "name": "NBE Visa Signature", "signin": True}}]
        line = self.offers.caption_line(page, 85)
        self.assertEqual(len(line.splitlines()), 1)
        self.assertEqual(line.count("NBE Visa Signature"), 1)

    def test_a_page_with_two_offers_gets_two_lines(self):
        page = [{"kind": "qty", "pieces": 2, "pay": 1},
                {"kind": "coupon", "percent": 20,
                 "condition": {"kind": "card", "name": "NBE Visa Signature", "signin": True}}]
        line = self.offers.caption_line(page, 85)
        self.assertEqual(len(line.splitlines()), 2)
        self.assertIn("42.5 جنيه", line)
        self.assertIn("NBE Visa Signature", line)


class TestSavingBadge(unittest.TestCase):
    """A "وفر X% على N سلعة" badge is a quantity deal: one piece gets cheaper."""

    def setUp(self):
        import offers
        self.offers = offers

    HTML = ('<html><div><span><span>تسجيل الدخول للاستفادة من الكوبون.</span>'
            '<label id="greenBadgepctch1">وفر 40%</label>'
            '<span id="promoMessageCXCWpctch1"> على 2 سلعة (سلع) رمز العرض الترويجي: 923F4BE9</span>'
            '</span></div></html>')

    def test_badge_is_read_as_a_quantity_offer(self):
        found = self.offers.page_offers(self.HTML)
        self.assertIn(("multi", 2, 40), [(o["kind"], o["pieces"], o["percent"]) for o in found])

    def test_any_percentage_is_read_not_only_forty(self):
        html = self.HTML.replace("وفر 40%", "وفر 30%")
        found = self.offers.page_offers(html)
        self.assertIn(("multi", 2, 30), [(o["kind"], o["pieces"], o["percent"]) for o in found])

    def test_line_prints_what_one_piece_and_the_pair_cost(self):
        line = self.offers.caption_line({"kind": "multi", "pieces": 2, "percent": 40}, 608)
        self.assertIn("364.8 جنيه", line)
        self.assertIn("729.6 جنيه", line)
        self.assertNotIn("365 جنيه", line)      # never the rounded price

    def test_a_stray_big_number_is_not_a_quantity(self):
        html = ('<html><div id="promoPriceBlockMessage_feature_div">'
                'خصم 20% . تم شراء 700+ سلعة في الشهر الماضي</div></html>')
        found = self.offers.page_offers(html)
        self.assertEqual([o["pieces"] for o in found], [None])

    def test_bank_letters_in_front_of_card_name_the_bank(self):
        self.assertEqual(
            self.offers._card_name("25% discount on AAIB card. أدخل الرمز AAIB25"),
            "AAIB")

    def test_four_for_three_with_tatweel_is_read(self):
        self.assertEqual(self.offers._qty_offer("4 بـــــــــــسعر 3 لبعض المنتجات"), (4, 3))


class TestPromoCode(unittest.TestCase):
    """A code the page states goes in the caption on its own line, next to its offer."""

    def setUp(self):
        import offers
        self.offers = offers

    PAGE = ('<html><div>'
            '<span><label id="greenBadgepctch1">وفر 40%</label>'
            '<span id="promoMessageCXCWpctch1"> على 2 سلعة (سلع) رمز العرض الترويجي: 923F4BE9</span></span>'
            '<span><label id="greenBadgepctch2">توفير</label>'
            '<span id="promoMessageCXCWpctch2"> تسجيل الدخول للاستفادة من الكوبون. '
            '20% off NBE Visa Signature Credit Cards. '
            'أدخل الرمز NBEDEC500 عند إتمام الشراء.</span></span>'
            '</div></html>')

    def test_code_lands_on_its_own_offer(self):
        found = self.offers.page_offers(self.PAGE)
        by_kind = {(o["kind"], o.get("percent")): (o.get("codes") or [None])[0] for o in found}
        self.assertEqual(by_kind[("multi", 40)], "923F4BE9")
        self.assertEqual(by_kind[("coupon", 20)], "NBEDEC500")

    def test_code_has_its_own_line_after_the_offer(self):
        lines = self.offers.caption_line(self.offers.page_offers(self.PAGE), 608).splitlines()
        self.assertEqual(lines[0].count("عند شراء قطعتين"), 1)      # the quantity deal leads
        self.assertEqual(lines[1], "🎟️ كود العرض: 923F4BE9")
        self.assertIn("NBE Visa Signature", lines[2])
        self.assertEqual(lines[3], "🎟️ كود العرض: NBEDEC500")

    def test_code_is_printed_once(self):
        page = [{"kind": "coupon", "percent": 20, "codes": ["NBEDEC500"],
                 "condition": {"kind": "card", "name": "NBE Visa Signature"}},
                {"kind": "coupon", "percent": 25, "codes": ["NBEDEC500"],
                 "condition": {"kind": "card", "name": "AAIB"}}]
        line = self.offers.caption_line(page, 608)
        self.assertEqual(line.count("NBEDEC500"), 1)

    def test_every_code_on_the_page_is_printed(self):
        page = [{"kind": "multi", "pieces": 2, "percent": 40, "codes": ["923F4BE9"]},
                {"kind": "coupon", "percent": 20, "codes": ["NBEDEC500"],
                 "condition": {"kind": "card", "name": "NBE Visa Signature"}},
                {"kind": "coupon", "percent": 25, "codes": ["AAIB25"],
                 "condition": {"kind": "card", "name": "AAIB"}}]
        line = self.offers.caption_line(page, 608)
        for code in ("923F4BE9", "NBEDEC500", "AAIB25"):
            self.assertIn("🎟️ كود العرض: " + code, line.splitlines())
        self.assertEqual(sum(1 for l in line.splitlines() if l.startswith("🎟️")), 3)

    def test_two_codes_on_one_offer_both_print(self):
        page = [{"kind": "coupon", "percent": 20, "codes": ["NBEDEC500", "EXTRA50"],
                 "condition": {"kind": "card", "name": "NBE Visa Signature"}}]
        line = self.offers.caption_line(page, 608)
        self.assertIn("NBEDEC500", line)
        self.assertIn("EXTRA50", line)

    def test_an_offer_without_a_code_gets_no_line(self):
        line = self.offers.caption_line({"kind": "coupon", "percent": 20,
                                         "condition": {"kind": "signin"}}, 608)
        self.assertNotIn("🎟️", line)


class TestFreshSeller(unittest.TestCase):
    """The seller comes from the page in hand, so "مش أمازون" cannot be a stale read."""

    def setUp(self):
        import scanner
        self.scanner = scanner

    def _page(self, sold_by):
        return ('<html><div id="tabular-buybox">'
                '<div class="tabular-buybox-container">'
                '<span class="tabular-buybox-label">Sold by</span>'
                f'<span class="tabular-buybox-text">{sold_by}</span></div>'
                '<div class="tabular-buybox-container">'
                '<span class="tabular-buybox-label">Ships from</span>'
                '<span class="tabular-buybox-text">Amazon.eg</span></div></div></html>')

    def test_amazon_seller_page_reads_as_amazon(self):
        info = self.scanner.fulfillment_info(self._page("Amazon.eg"))
        self.assertTrue(info["amazon_sold"])
        self.assertIsNone(info["seller"])

    def test_third_party_seller_page_names_that_seller(self):
        info = self.scanner.fulfillment_info(self._page("QNBB"))
        self.assertFalse(info["amazon_sold"])
        self.assertEqual(info["seller"], "QNBB")

    def test_label_never_ends_on_a_connector(self):
        name = self.scanner.bundle_short_name(
            "سائل تنظيف الأطباق برائحة: الليمون الأخضر 4 كجم", [])
        self.assertNotIn(name.split()[-1], self.scanner.DANGLING_WORDS)


if __name__ == "__main__":
    unittest.main()


class TestPrecheck(unittest.TestCase):
    """The pre-publish check: a caption goes out only when the page it was built
    from says the same thing (owner, Dec 10 2026)."""

    def setUp(self):
        import precheck
        import scanner
        self.scanner, self.precheck = scanner, precheck
        self.html = "page ... رمز العرض 923F4BE9"
        self.s = {"offer_reading": True, "require_shipped_by_amazon": True,
                  "suspicious_discount": 90, "min_discount": 0}
        self.d = {"asin": "B0TEST123", "title": "منتج", "price": 608.0,
                  "list_price": 659.0, "discount": 8.0, "info": {},
                  "image": "", "link": "", "cat": None, "s_deal": {},
                  "source": "x", "fp": "f", "bundle": False}
        self.card = ("B0TEST123", "منتج", 608.0, 659.0, "img")
        self.info = {"amazon_sold": True, "seller": None, "shipped_by_amazon": True}
        self._real = (scanner.product_card, scanner.fulfillment_info,
                      scanner.page_unavailable, precheck.offers.page_offers,
                      precheck.offers.caption_line)
        scanner.product_card = lambda h, a: self.card
        scanner.fulfillment_info = lambda h: self.info
        scanner.page_unavailable = lambda h: False
        self.offers = []
        precheck.offers.page_offers = lambda h: self.offers
        precheck.offers.caption_line = lambda pages, price: (
            "🔁 عند شراء قطعتين: القطعة تطلع <b>364.8 جنيه</b> "
            "(خصم 40% على الكمية · الاتنين <b>729.6 جنيه</b>)\n🎟️ كود العرض: 923F4BE9"
            if pages else None)

    def tearDown(self):
        import precheck
        (self.scanner.product_card, self.scanner.fulfillment_info,
         self.scanner.page_unavailable, precheck.offers.page_offers,
         precheck.offers.caption_line) = self._real

    def _caption(self, price=608.0, list_price=659.0, discount=8.0, offer_line=None):
        return self.scanner.build_caption(
            "منتج", price, list_price, discount, self.s, [], seller=self.info,
            offer_line=offer_line)

    OFFER_LINE = ("🔁 عند شراء قطعتين: القطعة تطلع <b>364.8 جنيه</b> "
                  "(خصم 40% على الكمية · الاتنين <b>729.6 جنيه</b>)\n"
                  "🎟️ كود العرض: 923F4BE9")

    def test_matching_post_passes(self):
        cap = self._caption(offer_line=self.OFFER_LINE)
        self.offers = [{"kind": "multi", "percent": 40, "pieces": 2, "codes": ["923F4BE9"]}]
        res = self.precheck.check(self.d, cap, self.s, html=self.html)
        self.assertTrue(res["ok"], res["problems"])

    def test_price_difference_is_a_warning_not_a_block(self):
        # the source post is the reference for the price (owner, Dec 10 2026)
        cap = self._caption()
        self.card = ("B0TEST123", "منتج", 499.0, 659.0, "img")
        res = self.precheck.check(self.d, cap, self.s, html=self.html)
        self.assertTrue(res["ok"], res["problems"])
        self.assertTrue(any("السعر" in x for x in res["warnings"]))

    def test_unreadable_price_blocks_when_the_post_has_no_price_either(self):
        cap = self._caption()
        self.card = None
        res = self.precheck.check(self.d, cap, self.s, html=self.html)
        self.assertFalse(res["ok"])
        self.assertTrue(any("سعر" in x for x in res["problems"]))

    def test_caption_without_a_list_price_does_not_block_the_post(self):
        # nothing false is printed when the caption has no "was" price, so the
        # page's own list price is only a warning (owner, Dec 12 2026)
        cap = self._caption(price=608.0, list_price=None, discount=0.0)
        res = self.precheck.check(self.d, cap, self.s, html=self.html)
        self.assertTrue(res["ok"], res["problems"])
        self.assertTrue(any("سعر قائمة" in x for x in res["warnings"]))

    def test_not_shipped_by_amazon_blocks_the_post(self):
        cap = self._caption()
        self.info = {"amazon_sold": None, "seller": None, "shipped_by_amazon": None}
        res = self.precheck.check(self.d, cap, self.s, html=self.html)
        self.assertFalse(res["ok"])
        self.assertTrue(any("الشحن" in x for x in res["problems"]))

    def test_missing_code_on_page_blocks_the_post(self):
        cap = self._caption(offer_line="🎟️ كود العرض: 999CODE")
        self.offers = [{"kind": "multi", "percent": 40, "pieces": 2, "codes": ["999CODE"]}]
        res = self.precheck.check(self.d, cap, self.s, html="page with no code at all")
        self.assertFalse(res["ok"])
        self.assertTrue(any("999CODE" in x for x in res["problems"]))


class TestCaptionFacts(unittest.TestCase):
    def test_reads_every_printed_number(self):
        import precheck
        cap = ("💰 <b>عرض حلو</b>\n\n🛍 <b>منتج</b>\n\n"
               "❌ كان: <s>659 جنيه</s>\n✅ بقى: <b>608 جنيه</b>\n"
               "📉 خصم <b>8%</b>  ·  💸 وفّرت <b>51 جنيه</b>\n"
               "🏪 البائع: أمازون ✅ · 📦 الشحن من أمازون")
        f = precheck.caption_facts(cap)
        self.assertEqual(f["price"], 608)
        self.assertEqual(f["list_price"], 659)
        self.assertEqual(f["discount_pct"], 8)
        self.assertEqual(f["saved"], 51)
        self.assertIn("أمازون", f["seller"])


class TestCouponLimits(unittest.TestCase):
    """The ceiling and the floor a coupon states, printed and checked (owner, Dec 10 2026)."""

    def test_cap_and_min_are_read_from_the_page(self):
        import offers
        self.assertEqual(offers._cap_min("10%max EGP 400| ABCXVisa Cards")[0], 400)
        self.assertEqual(offers._cap_min("خصم 25% بكارت AAIB بحد أقصى 500 جنيه بحد أدنى 750 جنيه"),
                         (500, 750))

    def test_coupon_line_carries_the_cap(self):
        import offers
        line = offers._line_for({"kind": "coupon", "percent": 10,
                                 "condition": {"kind": "card", "name": "ABCX Visa", "signin": True},
                                 "cap": 400}, 8399)
        self.assertIn("بحد أقصى 400 جنيه", line)
        self.assertIn("لازم تسجل دخول", line)

    def test_no_cap_means_no_parenthesis(self):
        import offers
        line = offers._line_for({"kind": "coupon", "percent": 25,
                                 "condition": {"kind": "card", "name": "AAIB", "signin": True}}, 8399)
        self.assertNotIn("بحد أقصى", line)

    def test_a_cap_the_page_does_not_carry_blocks_the_post(self):
        import precheck
        cap = ("💰 <b>عرض</b>\n\n🛍 <b>منتج</b>\n\n✅ السعر: <b>8399 جنيه</b>\n"
               "💳 خصم 10% بكارت ABCX Visa (بحد أقصى 400 جنيه) — لازم تسجل دخول\n"
               "🏪 البائع: أمازون ✅ · 📦 الشحن من أمازون")
        f = precheck.caption_facts(cap)
        self.assertEqual(f["cap"], 400)


class TestQuantityFromTheSourcePost(unittest.TestCase):
    """The quantity deal can come from the post itself (owner, Dec 10 2026).

    "٢ بسعر ١" in the source post, with a product page that states no promotion:
    the caption still says what two cost and what one piece then costs.
    """

    def test_source_offer_reads_the_numbers(self):
        import offers
        o = offers.source_offer("خصم 40% — اشتري ٢ بسعر ١")
        self.assertEqual((o["kind"], o["pieces"], o["pay"]), ("qty", 2, 1))

    def test_caption_line_from_the_source_post(self):
        import offers
        line = offers.caption_line(None, 85, offers.source_offer("اشتري ٢ بسعر ١"))
        self.assertIn("قطعتين بسعر قطعة", line)
        self.assertIn("85 جنيه", line)      # what the two cost
        self.assertIn("42.5 جنيه", line)    # what one piece then costs
        self.assertNotIn("42.50", line)

    def test_the_page_wins_when_it_states_a_deal(self):
        import offers
        pages = [{"kind": "multi", "pieces": 2, "percent": 40}]
        line = offers.caption_line(pages, 608, offers.source_offer("٢ بسعر ١"))
        self.assertIn("364.8 جنيه", line)
        self.assertNotIn("قطعتين بسعر قطعة", line)

    def test_three_for_two_is_shown_when_it_is_the_only_deal(self):
        # owner, Dec 10 2026: "٣ بسعر ٢" gets the same line when nothing better exists
        import offers
        line = offers.caption_line(None, 85, offers.source_offer("3 for 2"))
        self.assertIn("٣ بسعر ٢", line)
        self.assertIn("170 جنيه", line)         # what the three cost
        self.assertIn("56.67 جنيه", line)       # what one piece then costs

    def test_two_for_one_wins_over_three_for_two(self):
        import offers
        page = [{"kind": "qty", "pieces": 3, "pay": 2}]
        line = offers.caption_line(page, 85, offers.source_offer("٢ بسعر ١"))
        self.assertIn("قطعتين بسعر قطعة", line)
        self.assertNotIn("٣ بسعر ٢", line)

    def test_two_different_ladders_get_no_line(self):
        import offers
        page = [{"kind": "qty", "pieces": 3, "pay": 2},
                {"kind": "qty", "pieces": 4, "pay": 3}]
        self.assertIsNone(offers.caption_line(page, 85))

    def test_a_post_with_no_quantity_deal_changes_nothing(self):
        import offers
        self.assertIsNone(offers.caption_line(None, 85, offers.source_offer("خصم 30% بس")))


class TestOneQuantityLine(unittest.TestCase):
    """One quantity line, the simplest deal only (owner, Dec 10 2026)."""

    def test_two_for_less_wins_and_five_is_dropped(self):
        import offers
        pages = [{"kind": "multi", "percent": 25, "pieces": 2, "codes": ["37B24A60"]},
                 {"kind": "multi", "percent": 5, "pieces": 5},
                 {"kind": "coupon", "percent": 20, "codes": ["NBEDEC500"],
                  "condition": {"kind": "card", "name": "NBE Visa Signature", "signin": True}}]
        line = offers.caption_line(pages, 179)
        self.assertEqual(line.count("🔁"), 1)
        self.assertIn("قطعتين", line)
        self.assertNotIn("5 قطع", line)
        self.assertIn("NBEDEC500", line)

    def test_a_five_piece_deal_gets_no_line(self):
        import offers
        self.assertIsNone(offers.caption_line([{"kind": "multi", "percent": 5, "pieces": 5}], 179))


class TestChannelGuard(unittest.TestCase):
    """The channel itself is the last line of defence against a duplicate post.

    seen.json only helps when the run can push it: on Dec 10 2026 four lead runs
    could not ("cannot pull with rebase: You have unstaged changes") and the same
    five products went out three times each (posts 2119-2133).
    """

    def setUp(self):
        import scanner
        self.scanner = scanner
        self.saved = dict(scanner.BUNDLES)
        scanner.BUNDLES.clear()
        self.s = {"repost_after_days": 1, "repost_hard_days": 2, "repost_min_drop": 0.10}

    def tearDown(self):
        self.scanner.BUNDLES.clear()
        self.scanner.BUNDLES.update(self.saved)

    def test_asin_already_on_the_channel_is_skipped(self):
        d = {"asin": "B0AAAAAAAA", "price": 100}
        self.assertTrue(self.scanner.on_channel_recently(
            d, {"B0AAAAAAAA": time.time()}, {"asins": {}}, self.s))

    def test_a_real_price_drop_earns_a_repost_after_24_hours(self):
        # owner, Dec 11 2026: 24 h is the floor, 48 h the ceiling; in between only a
        # price at least 10% below the last post brings it back
        now = time.time()
        d = {"asin": "B0AAAAAAAA", "price": 80}
        seen = {"asins": {"B0AAAAAAAA": {"price": 100, "t": now - 30 * 3600}}}
        self.assertFalse(self.scanner.on_channel_recently(
            d, {"B0AAAAAAAA": now - 30 * 3600}, seen, self.s))

    def test_nothing_comes_back_inside_24_hours_however_far_the_price_fell(self):
        now = time.time()
        d = {"asin": "B0AAAAAAAA", "price": 50}
        seen = {"asins": {"B0AAAAAAAA": {"price": 100, "t": now - 20 * 3600}}}
        self.assertTrue(self.scanner.on_channel_recently(
            d, {"B0AAAAAAAA": now - 20 * 3600}, seen, self.s))

    def test_a_small_drop_does_not_earn_a_repost_between_24_and_48_hours(self):
        now = time.time()
        d = {"asin": "B0AAAAAAAA", "price": 95}
        seen = {"asins": {"B0AAAAAAAA": {"price": 100, "t": now - 30 * 3600}}}
        self.assertTrue(self.scanner.on_channel_recently(
            d, {"B0AAAAAAAA": now - 30 * 3600}, seen, self.s))

    def test_after_48_hours_any_price_comes_back(self):
        now = time.time()
        d = {"asin": "B0AAAAAAAA", "price": 100}
        seen = {"asins": {"B0AAAAAAAA": {"price": 100, "t": now - 50 * 3600}}}
        self.assertFalse(self.scanner.on_channel_recently(
            d, {"B0AAAAAAAA": now - 50 * 3600}, seen, self.s))

    def test_already_posted_follows_the_same_window(self):
        now = time.time()
        seen = {"asins": {"B0AAAAAAAA": {"price": 100, "t": now - 30 * 3600}}}
        self.assertTrue(self.scanner.already_posted("B0AAAAAAAA", 95, seen, {}, self.s))
        self.assertFalse(self.scanner.already_posted("B0AAAAAAAA", 80, seen, {}, self.s))
        fresh = {"asins": {"B0AAAAAAAA": {"price": 100, "t": now - 20 * 3600}}}
        self.assertTrue(self.scanner.already_posted("B0AAAAAAAA", 50, fresh, {}, self.s))

    def test_a_bundle_holding_an_asin_from_the_channel_is_held(self):
        self.scanner.BUNDLES["B0AAAAAAAA+B0BBBBBBBB"] = {
            "items": [{"asin": "B0AAAAAAAA", "price": 100},
                      {"asin": "B0BBBBBBBB", "price": 200}],
            "source_key": "B0AAAAAAAA+B0BBBBBBBB",
        }
        d = {"asin": "B0AAAAAAAA+B0BBBBBBBB", "price": 300}
        self.assertTrue(self.scanner.on_channel_recently(
            d, {"B0BBBBBBBB": time.time()}, {"asins": {}}, self.s))

    def test_an_unseen_asin_is_not_held(self):
        d = {"asin": "B0CCCCCCCC", "price": 100}
        self.assertFalse(self.scanner.on_channel_recently(
            d, {"B0AAAAAAAA": time.time()}, {"asins": {}}, self.s))

    def test_channel_page_parsing_reads_new_posts_only(self):
        now = time.time()
        stamp = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime(  # noqa: E731
            "%Y-%m-%dT%H:%M:%S+00:00")
        page = (
            '<div data-post="Offerhunter2026/101" data-view="x">'
            '<span class="tgme_widget_message_date"><time datetime="%s"></time></span>'
            '<a href="https://www.amazon.eg/dp/B0NEWNEW01?tag=offershunte0f-21">buy</a></div>'
            '<div data-post="Offerhunter2026/99" data-view="x">'
            '<span class="tgme_widget_message_date"><time datetime="%s"></time></span>'
            '<a href="https://www.amazon.eg/dp/B0OLDOLD01?tag=offershunte0f-21">buy</a></div>'
        ) % (stamp(now - 3600), stamp(now - 5 * 86400))
        resp = mock.Mock(status_code=200, text=page)
        with mock.patch.object(self.scanner.requests, "get", return_value=resp):
            got = self.scanner.channel_recent_asins("Offerhunter2026", 1, pages=1)
        self.assertIn("B0NEWNEW01", got)
        self.assertNotIn("B0OLDOLD01", got)

    def test_a_channel_that_does_not_answer_blocks_nothing(self):
        resp = mock.Mock(status_code=502, text="")
        with mock.patch.object(self.scanner.requests, "get", return_value=resp):
            self.assertEqual(self.scanner.channel_recent_asins("Offerhunter2026", 1), {})


class TestBlockedPage(unittest.TestCase):
    """A blocked or overloaded page is deferred to a later run, never dropped."""

    def test_block_and_overload_are_recognised(self):
        import scanner
        self.assertTrue(scanner.blocked_error(RuntimeError("CAPTCHA (blocked)")))
        self.assertTrue(scanner.blocked_error(RuntimeError("HTTP 503")))
        self.assertTrue(scanner.blocked_error(RuntimeError("HTTP 429")))
        self.assertFalse(scanner.blocked_error(RuntimeError("HTTP 404")))
        self.assertFalse(scanner.blocked_error(RuntimeError("network error: timeout")))


class TestPriceFromSource(unittest.TestCase):
    """The source post is the reference for the price (owner, Dec 10 2026)."""

    def test_the_post_price_wins_over_the_page_price(self):
        import scanner
        card = ("B0AAAAAAAA", "Chocolate", 60.0, 75.0, "img")
        got = scanner.price_from_source(card, {"az_price": 48.75})
        self.assertEqual(got[2], 48.75)
        self.assertEqual(got[3], 75.0)      # the was-price still comes from the page

    def test_a_matching_price_changes_nothing(self):
        import scanner
        card = ("B0AAAAAAAA", "Chocolate", 48.75, 75.0, "img")
        self.assertIs(scanner.price_from_source(card, {"az_price": 48.75}), card)

    def test_no_post_price_keeps_the_page_price(self):
        import scanner
        card = ("B0AAAAAAAA", "Chocolate", 48.75, 75.0, "img")
        self.assertIs(scanner.price_from_source(card, {}), card)
        self.assertIs(scanner.price_from_source(card, {"az_price": None}), card)
