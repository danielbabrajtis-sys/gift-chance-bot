import asyncio
import math
import os
import random
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiogram


class OfflineBot:
    """Constructor stub: tests never create a Telegram client or make requests."""

    def __init__(self, token):
        self.token = token


with patch.object(aiogram, "Bot", OfflineBot), patch.dict(
    os.environ,
    {"BOT_TOKEN": "", "ADMIN_ID": "1", "CHANNEL_ID": "@offline_test"},
):
    import main


class GiftLogicTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_values = {
            "DB_NAME": main.DB_NAME,
            "ADMIN_ID": main.ADMIN_ID,
            "CHANNEL_ID": main.CHANNEL_ID,
            "DISCUSSION_GROUP_ID": main.DISCUSSION_GROUP_ID,
            "bot": main.bot,
        }
        main.DB_NAME = str(Path(self.temp_dir.name) / "test.db")
        main.ADMIN_ID = 424242
        main.CHANNEL_ID = "@offline_test"
        main.DISCUSSION_GROUP_ID = None
        main.bot = OfflineBot("")
        main.init_db()

    def tearDown(self):
        for name, value in self.original_values.items():
            setattr(main, name, value)
        self.temp_dir.cleanup()

    def add_tickets(self, user_id, count):
        with main.connect_db() as db:
            db.execute("""
                INSERT INTO users (user_id, tickets)
                VALUES (?, ?)
                ON CONFLICT(user_id) DO UPDATE SET tickets = excluded.tickets
            """, (user_id, count))

    def table_snapshot(self):
        tables = ("users", "invite_links", "referrals", "gifts", "settings", "wins")
        with main.connect_db() as db:
            return {
                table: db.execute(
                    f"SELECT * FROM {table} ORDER BY rowid"
                ).fetchall()
                for table in tables
            }

    def test_probability_stage_and_seeded_distribution(self):
        self.assertTrue(main.should_award_gift(0.0))
        self.assertTrue(main.should_award_gift(0.199999))
        self.assertFalse(main.should_award_gift(0.20))
        self.assertFalse(main.should_award_gift(0.999999))

        rng = random.Random(4102)
        trials = 20_000
        observed = sum(
            main.should_award_gift(rng.random()) for _ in range(trials)
        ) / trials
        self.assertAlmostEqual(observed, 0.20, delta=0.015)

    def test_mystery_box_probability_is_one_percent(self):
        self.assertTrue(main.should_award_mystery(0.0))
        self.assertTrue(main.should_award_mystery(0.004999))
        self.assertFalse(main.should_award_mystery(0.005))
        self.assertFalse(main.should_award_mystery(0.999999))

        rng = random.Random(2201)
        trials = 100_000
        observed = sum(
            main.should_award_mystery(rng.random()) for _ in range(trials)
        ) / trials
        self.assertAlmostEqual(observed, main.MYSTERY_WIN_PROBABILITY, delta=0.001)


    def test_normalized_weighted_selection_and_seeded_distribution(self):
        gifts = [("a", "A", 75.0), ("b", "B", 25.0)]
        normalized = main.normalize_gift_weights(gifts)
        self.assertEqual(len(normalized), 2)
        self.assertAlmostEqual(sum(normalized), 1.0)
        self.assertEqual(normalized, [0.75, 0.25])

        rng = random.Random(901)
        selections = rng.choices(
            [gift[0] for gift in gifts],
            weights=normalized,
            k=20_000,
        )
        observed_a = selections.count("a") / len(selections)
        self.assertAlmostEqual(observed_a, 0.75, delta=0.015)
        self.assertEqual(main.normalize_gift_weights([]), [])

    def test_referrals_no_longer_change_gift_weights_or_chances(self):
        now = datetime(2026, 10, 13, 12, tzinfo=timezone.utc)
        with main.connect_db() as db:
            for referred_id in range(10_000, 10_010):
                main.credit_referral(
                    db,
                    referred_id,
                    77,
                    credited_at=now - timedelta(hours=1),
                )

        total, active, gifts = main.get_current_gift_weights(77, now=now)
        by_key = {gift[0]: gift for gift in gifts}
        self.assertEqual((total, active), (10, 10))
        self.assertEqual(by_key["teddy"][2], 80)
        self.assertEqual(by_key["ring"][2], 2)
        self.assertEqual(by_key["nft"][2], 1)
        self.assertEqual(
            main.get_gift_boost_percent("nft", True, 10),
            0.0,
        )

        with main.connect_db() as db:
            db.execute(
                "UPDATE settings SET value = '1' WHERE key = 'bonus_percent'"
            )
        self.assertEqual(main.get_bonus_multiplier(), 1.0)
        _, _, scaled = main.get_current_gift_weights(77, now=now)
        scaled_by_key = {gift[0]: gift for gift in scaled}
        self.assertEqual(scaled_by_key["teddy"][2], 80)

    def test_active_referrals_expire_independently_and_persist(self):
        now = datetime(2026, 10, 13, 12, tzinfo=timezone.utc)
        cutoff = now - timedelta(hours=48)
        entries = [
            (20_001, cutoff - timedelta(microseconds=1)),
            (20_002, cutoff),
            (20_003, cutoff + timedelta(microseconds=1)),
            (20_004, now - timedelta(hours=1)),
            (20_005, now + timedelta(seconds=1)),
        ]
        with main.connect_db() as db:
            for referred_id, timestamp in entries:
                main.credit_referral(db, referred_id, 88, credited_at=timestamp)
            db.execute(
                "INSERT INTO referrals (referred_id, inviter_id, joined_at) "
                "VALUES (?, ?, NULL)",
                (20_006, 88),
            )
            db.execute(
                "INSERT INTO referrals (referred_id, inviter_id, joined_at) "
                "VALUES (?, ?, ?)",
                (20_007, 88, "not-a-timestamp"),
            )

        stored = {}
        with main.connect_db() as db:
            stored = dict(db.execute(
                "SELECT referred_id, joined_at FROM referrals WHERE inviter_id = 88"
            ).fetchall())

        # A fresh connection simulates a process restart; activity is recalculated.
        self.assertEqual(main.get_active_referral_count(88, now=now), 2)
        self.assertEqual(main.get_active_referral_count(88, now=now), 2)
        with main.connect_db() as db:
            after = dict(db.execute(
                "SELECT referred_id, joined_at FROM referrals WHERE inviter_id = 88"
            ).fetchall())
        self.assertEqual(after, stored)
        self.assertIsNone(after[20_006])
        self.assertEqual(after[20_007], "not-a-timestamp")

    def test_new_referrals_store_utc_and_duplicates_do_not_credit_twice(self):
        credited_at = datetime(2026, 10, 13, 12, tzinfo=timezone.utc)
        with main.connect_db() as db:
            first_total = main.credit_referral(
                db, 30_001, 90, credited_at=credited_at
            )
        self.assertEqual(first_total, 1)
        with main.connect_db() as db:
            first_timestamp = db.execute(
                "SELECT joined_at FROM referrals WHERE referred_id = 30001"
            ).fetchone()[0]
        parsed = main.parse_referral_timestamp(first_timestamp)
        self.assertEqual(parsed, credited_at)
        self.assertEqual(parsed.utcoffset(), timedelta(0))

        with main.connect_db() as db:
            duplicate_total = main.credit_referral(
                db,
                30_001,
                90,
                credited_at=credited_at + timedelta(hours=1),
            )
        self.assertIsNone(duplicate_total)
        self.assertEqual(main.get_ticket_count(90), 1)
        with main.connect_db() as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM referrals WHERE referred_id = 30001"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT joined_at FROM referrals WHERE referred_id = 30001"
                ).fetchone()[0],
                first_timestamp,
            )

    def test_ticket_consumption_is_atomic_under_concurrency(self):
        self.add_tickets(101, 1)
        barrier = threading.Barrier(2)

        def attempt():
            barrier.wait(timeout=5)
            return main.try_consume_ticket(101)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: attempt(), range(2)))
        self.assertEqual(sum(outcomes), 1)
        self.assertEqual(main.get_ticket_count(101), 0)

    def test_gift_command_opens_roulette_without_spending_ticket(self):
        self.add_tickets(102, 3)
        user = SimpleNamespace(id=102, username="test_user", full_name="Test User")
        message = FakeMessage(user)
        with patch.dict(os.environ, {"WEBAPP_URL": "https://example.test"}):
            asyncio.run(main.gift_command(message))
        self.assertEqual(main.get_ticket_count(102), 3)
        self.assertTrue(any("3 билетов" in reply for reply in message.replies))
        self.assertIn("20%", message.replies[-1])

    def test_primary_mini_app_root_serves_roulette_instead_of_upgrader(self):
        response = asyncio.run(main.roulette_index(SimpleNamespace()))
        self.assertEqual(Path(response._path).parent.name, "roulette_web")
        self.assertEqual(Path(response._path).name, "index.html")

    def test_registering_user_updates_daily_streak_without_quests(self):
        main.register_user(777, "streak_user")
        with main.connect_db() as db:
            row = db.execute(
                "SELECT last_day, streak, best_streak FROM user_streaks WHERE user_id=777"
            ).fetchone()
        self.assertEqual(row, (main.today_utc(), 1, 1))

    def test_roulette_spin_spends_ticket_and_records_miss(self):
        self.add_tickets(103, 1)
        request = SimpleNamespace(
            headers={"X-Telegram-Init-Data": "valid"},
            path="/api/roulette/spin",
            method="POST",
            json=AsyncMock(return_value={"green_cells": [0]}),
        )
        fake_random = SimpleNamespace(random=lambda: 0.9, choice=lambda values: values[0])
        with patch.object(main, "verify_webapp_init_data", return_value={"id": 103, "first_name": "Test"}), \
             patch.object(main.random, "SystemRandom", return_value=fake_random), \
             patch.object(main, "publish_roulette_result", new=AsyncMock()):
            response = asyncio.run(main.roulette_api(request))
        payload = json.loads(response.text)
        self.assertFalse(payload["won"])
        self.assertNotIn(payload["cell"], [0])
        self.assertEqual(payload["tickets"], 0)
        self.assertEqual(main.get_ticket_count(103), 0)
        with main.connect_db() as db:
            row = db.execute(
                "SELECT selected_cells,result_cell FROM roulette_attempts WHERE user_id=103"
            ).fetchone()
        self.assertEqual(json.loads(row[0]), [0])
        self.assertNotIn(row[1], [0])

    def test_roulette_spin_records_server_selected_win(self):
        self.add_tickets(104, 1)
        request = SimpleNamespace(
            headers={"X-Telegram-Init-Data": "valid"},
            path="/api/roulette/spin",
            method="POST",
            json=AsyncMock(return_value={"green_cells": [2]}),
        )
        selected = ("teddy", "🧸 Мишка", 80.0, 0)
        fake_random = SimpleNamespace(
            random=lambda: 0.1,
            choices=lambda population, weights, k: [selected],
            choice=lambda values: values[0],
        )
        publisher = AsyncMock()
        with patch.object(main, "verify_webapp_init_data", return_value={"id": 104, "first_name": "Test"}), \
             patch.object(main.random, "SystemRandom", return_value=fake_random), \
             patch.object(main, "publish_roulette_result", publisher):
            response = asyncio.run(main.roulette_api(request))
        payload = json.loads(response.text)
        self.assertTrue(payload["won"])
        self.assertEqual(payload["giftKey"], "teddy")
        self.assertIn(payload["cell"], [2])
        self.assertEqual(payload["tickets"], 0)
        publisher.assert_not_awaited()
        announce_request = SimpleNamespace(
            headers={"X-Telegram-Init-Data": "valid"},
            path="/api/roulette/announce",
            method="POST",
            json=AsyncMock(return_value={"attemptId": payload["attemptId"]}),
        )
        with patch.object(main, "verify_webapp_init_data", return_value={"id": 104, "first_name": "Test"}), \
             patch.object(main, "publish_roulette_result", publisher):
            announced = asyncio.run(main.roulette_api(announce_request))
        self.assertEqual(json.loads(announced.text)["ok"], True)
        publisher.assert_awaited_once()
        with main.connect_db() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM wins WHERE user_id=104 AND gift_key='teddy'"
            ).fetchone()[0], 1)

    def test_roulette_payload_accepts_query_string_selection(self):
        self.assertEqual(main.normalize_roulette_cells("1,8"), [1, 8])
        self.assertEqual(main.normalize_roulette_cells("2 7"), [2, 7])

    def test_roulette_payload_accepts_legacy_cell_field_aliases_and_numeric_strings(self):
        self.assertEqual(main.normalize_roulette_cells({"green_cells": [1, 8]}), [1, 8])
        self.assertEqual(main.normalize_roulette_cells({"selected_cells": ["2", "7"]}), [2, 7])
        self.assertEqual(main.normalize_roulette_cells({"selectedCells": "[3, 9]"}), [3, 9])
        self.assertEqual(main.normalize_roulette_cells([0, 6]), [0, 6])
        self.assertIsNone(main.normalize_roulette_cells({"source": "old-upgrader"}))

    def test_roulette_rejects_bad_cell_selection_without_spending_ticket(self):
        self.add_tickets(105, 1)
        request = SimpleNamespace(
            headers={"X-Telegram-Init-Data": "valid"},
            path="/api/roulette/spin",
            method="POST",
            json=AsyncMock(return_value={"green_cells": [2, 2]}),
        )
        with patch.object(main, "verify_webapp_init_data", return_value={"id": 105, "first_name": "Test"}):
            response = asyncio.run(main.roulette_api(request))
        self.assertEqual(response.status, 400)
        self.assertEqual(main.get_ticket_count(105), 1)

    def test_random_drop_interval_can_be_set_from_zero_to_24_hours(self):
        message = FakeMessage(
            SimpleNamespace(id=main.ADMIN_ID, username="admin", full_name="Admin"),
            text="/random_interval 0 24",
        )
        asyncio.run(main.random_interval_command(message))
        self.assertEqual(main.get_random_drop_interval_hours(), (0.0, 24.0))

    def test_init_db_preserves_existing_rows_and_commands(self):
        with main.connect_db() as db:
            db.execute(
                "INSERT INTO users (user_id, username, tickets) VALUES (501, 'saved', 7)"
            )
            db.execute(
                "INSERT INTO invite_links (inviter_id, link) VALUES (501, 'saved-link')"
            )
            db.execute(
                "INSERT INTO referrals (referred_id, inviter_id, joined_at) "
                "VALUES (502, 501, '2026-10-13 11:00:00')"
            )
            db.execute(
                "UPDATE gifts SET weight = 123.5, rare = 1 WHERE gift_key = 'teddy'"
            )
            db.execute(
                "UPDATE settings SET value = '2.5' WHERE key = 'bonus_percent'"
            )
            db.execute(
                "INSERT INTO wins (user_id, gift_key, gift_name) "
                "VALUES (501, 'teddy', 'Saved gift')"
            )
        before = self.table_snapshot()
        main.init_db()
        main.init_db()
        self.assertEqual(self.table_snapshot(), before)

        expected_handlers = (
            "start_command", "invite_command", "track_referral", "gift_command",
            "stats_command", "gifts_command", "admin_command", "setweight_command",
            "setbonus_command", "testticket_command",
        )
        for handler_name in expected_handlers:
            self.assertTrue(callable(getattr(main, handler_name)))

    def test_legacy_setbonus_command_reports_disabled_bonuses(self):
        message = FakeMessage(
            SimpleNamespace(id=main.ADMIN_ID, username="admin", full_name="Admin"),
            text="/setbonus 1",
        )
        asyncio.run(main.setbonus_command(message))
        self.assertEqual(main.get_bonus_percent(), 0.5)
        self.assertEqual(main.get_bonus_multiplier(), 1.0)
        self.assertTrue(any("отключены" in reply.lower() for reply in message.replies))


    def test_upgrader_chance_has_no_artificial_half_percent_floor(self):
        self.assertAlmostEqual(main.upgrader_chance_for_values(1, 2000), 0.00048)
        self.assertAlmostEqual(main.upgrader_chance_for_values(100, 150), 0.64)
        self.assertEqual(main.upgrader_chance_for_values(1, 1), 0.0)

    def test_upgrader_targets_require_minimum_x1_2_multiplier(self):
        original = main.UPGRADER_GIFTS
        try:
            main.UPGRADER_GIFTS = {
                "source": ("🎁", "Source", 100, 0),
                "below_min": ("🎁", "Below minimum", 119, 0),
                "at_min": ("🎁", "At minimum", 120, 0),
            }
            self.assertFalse(main.upgrader_target_allowed("source", "below_min"))
            self.assertTrue(main.upgrader_target_allowed("source", "at_min"))
        finally:
            main.UPGRADER_GIFTS = original

    def test_upgrader_nft_targets_require_at_least_one_percent_chance(self):
        self.assertGreaterEqual(main.upgrader_chance_for_values(100, 9600), 0.01)
        self.assertLess(main.upgrader_chance_for_values(100, 9601), 0.01)
        original = main.UPGRADER_GIFTS
        try:
            main.UPGRADER_GIFTS = {
                "gift": ("🎁", "Gift", 100, 0),
                "nft_allowed": ("💎", "NFT allowed", 9600, 0),
                "nft_too_rare": ("💎", "NFT too rare", 9601, 0),
            }
            self.assertTrue(main.upgrader_target_allowed("gift", "nft_allowed"))
            self.assertFalse(main.upgrader_target_allowed("gift", "nft_too_rare"))
        finally:
            main.UPGRADER_GIFTS = original

    def test_upgrader_wheel_angle_matches_server_outcome(self):
        for chance in (0.00001, 0.2, 0.5, 0.95):
            half_win = chance * 180
            for _ in range(100):
                win_angle = main.upgrader_wheel_angle(chance, True)
                win_signed = ((win_angle + 180) % 360) - 180
                self.assertLessEqual(abs(win_signed), half_win + 1e-9)

                lose_angle = main.upgrader_wheel_angle(chance, False)
                lose_signed = ((lose_angle + 180) % 360) - 180
                self.assertGreaterEqual(abs(lose_signed), half_win - 1e-9)


    def test_upgrader_state_does_not_send_the_entire_market_catalog(self):
        unrelated_catalog = {
            f"nft_market_unrelated_{index}": ("💎", f"Unrelated NFT {index}", 500 + index, 0)
            for index in range(2500)
        }
        request = SimpleNamespace(headers={"X-Telegram-Init-Data": "offline"}, path="/api/upgrader/state")
        with patch.object(main, "verify_webapp_init_data", return_value={"id": 424242}), patch.object(main, "is_moderator", return_value=False), patch.object(main, "is_upgrader_admin", return_value=False), patch.dict(main.UPGRADER_GIFTS, unrelated_catalog):
            response = asyncio.run(main.upgrader_api(request))
        self.assertEqual(response.status, 200)
        payload = json.loads(response.text)
        self.assertIn("gifts", payload)
        self.assertFalse(any(item["key"].startswith("nft_market_unrelated_") for item in payload["gifts"]))
        self.assertLess(len(response.body), 20000)

    def test_upgrader_admin_state_serializes_sqlite_tuples(self):
        with main.connect_db() as db:
            db.execute("INSERT INTO upgrader_admins(user_id,granted_by) VALUES(?,?)", (123456, 1))
            db.execute("""INSERT INTO upgrader_promos
                (code,amount,max_uses,created_by,min_amount,max_amount,nft_chance)
                VALUES(?,?,?,?,?,?,?)""", ("TESTPROMO", 10, 5, 1, 10, 10, 0.0))
            db.execute("""INSERT INTO upgrader_price_history
                (gift_key,day_key,price_stars,currency,market_price,captured_at)
                VALUES(?,?,?,?,?,?)""", ("nft_market_test", "2027-01-02", 500, "STARS", 500.0, "2027-01-02T00:00:00+00:00"))
        request = SimpleNamespace(headers={"X-Telegram-Init-Data": "offline"}, method="GET")
        with patch.object(main, "verify_webapp_init_data", return_value={"id": 424242}), patch.object(main, "is_upgrader_admin", return_value=True), patch.dict(main.UPGRADER_GIFTS, {"nft_market_test": ("💎", "Test NFT", 500, 0.0)}):
            response = asyncio.run(main.upgrader_admin_api(request))
        self.assertEqual(response.status, 200)
        payload = json.loads(response.text)
        self.assertTrue(any(admin["user_id"] == 123456 for admin in payload["admins"]))
        self.assertEqual(payload["promos"][0]["code"], "TESTPROMO")
        self.assertEqual(payload["priceHistory"][0]["gift_key"], "nft_market_test")


    def test_upgrader_catalog_response_uses_gzip_without_changing_json(self):
        payload = {"gifts": [{"key": str(index), "name": "Telegram NFT"} for index in range(500)]}
        compressed_request = SimpleNamespace(headers={"Accept-Encoding": "gzip, deflate"})
        compressed = main.upgrader_catalog_response(payload, compressed_request)
        self.assertEqual(compressed.headers.get("Content-Encoding"), "gzip")
        self.assertEqual(json.loads(main.gzip.decompress(compressed.body)), payload)
        plain_request = SimpleNamespace(headers={})
        plain = main.upgrader_catalog_response(payload, plain_request)
        self.assertIsNone(plain.headers.get("Content-Encoding"))
        self.assertEqual(json.loads(plain.body), payload)


    def test_upgrader_catalog_refresh_is_background_and_single_flight(self):
        calls = 0

        async def fake_refresh():
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.02)
            data = {
                "gifts": [{"key": "nft_market_test", "name": "Test NFT", "valueStars": 500, "type": "nft"}],
                "updatedAt": "2027-01-02T00:00:00+00:00",
                "nftCount": 1,
            }
            main._UPGRADER_MARKET_CACHE.update({"at": main.time.time(), "data": data})
            return data

        request = SimpleNamespace(headers={})

        async def exercise():
            first, second = await asyncio.gather(
                main.upgrader_catalog_api(request),
                main.upgrader_catalog_api(request),
            )
            self.assertTrue(json.loads(first.text)["refreshing"])
            self.assertTrue(json.loads(second.text)["refreshing"])
            await asyncio.sleep(0.05)
            third = await main.upgrader_catalog_api(request)
            payload = json.loads(third.text)
            self.assertFalse(payload["refreshing"])
            self.assertEqual(payload["nftCount"], 1)

        with patch.object(main, "_UPGRADER_MARKET_CACHE", {"at": 0, "data": None}), patch.object(main, "_UPGRADER_MARKET_REFRESH_TASK", None), patch.object(main, "_refresh_upgrader_catalog", new=AsyncMock(side_effect=fake_refresh)):
            asyncio.run(exercise())
        self.assertEqual(calls, 1)


    def test_starprice_setup_token_creates_and_secures_project_key(self):
        sessions = []

        class FakeResponse:
            def __init__(self, status, payload):
                self.status = status
                self.payload = payload

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def json(self, content_type=None):
                return self.payload

        class FakeSession:
            def __init__(self, *args, **kwargs):
                self.calls = []
                sessions.append(self)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def get(self, url, **kwargs):
                self.calls.append(("GET", url, kwargs))
                return FakeResponse(200, {"project": None, "expires_at": "2030-01-01T00:00:00Z"})

            def post(self, url, **kwargs):
                self.calls.append(("POST", url, kwargs))
                return FakeResponse(201, {"api_key": "spg_test_project_key"})

            def delete(self, url, **kwargs):
                self.calls.append(("DELETE", url, kwargs))
                return FakeResponse(204, {})

        with tempfile.TemporaryDirectory() as directory:
            secret_path = os.path.join(directory, ".starprice.env")

            async def exercise():
                with patch.object(main, "STARPRICE_SECRET_FILE", secret_path), patch.dict(main.os.environ, {"STARPRICE_SETUP_TOKEN": "sps_test_temporary", "STARPRICE_API_KEY": ""}, clear=False), patch.object(main.aiohttp, "ClientSession", FakeSession):
                    key = await main.ensure_starprice_api_key()
                    self.assertEqual(key, "spg_test_project_key")
                    self.assertEqual(main._load_starprice_api_key(), "spg_test_project_key")
                    self.assertEqual(main.os.stat(secret_path).st_mode & 0o777, 0o600)
                    self.assertNotIn("STARPRICE_SETUP_TOKEN", main.os.environ)

            asyncio.run(exercise())

        calls = [call for session in sessions for call in session.calls]
        self.assertEqual([call[0] for call in calls], ["GET", "POST", "DELETE"])
        self.assertTrue(all(call[1] == "https://starprice.me/api/v1/setup/gifts" for call in calls))
        self.assertTrue(all(call[2].get("allow_redirects") is False for call in calls))


class FakeMessage:
    def __init__(self, user, text="/gift"):
        self.from_user = user
        self.chat = SimpleNamespace(type="private", id=user.id)
        self.text = text
        self.replies = []
        self.answer_kwargs = []

    async def answer(self, text, **kwargs):
        self.replies.append(text)
        self.answer_kwargs.append(kwargs)


if __name__ == "__main__":
    unittest.main()
