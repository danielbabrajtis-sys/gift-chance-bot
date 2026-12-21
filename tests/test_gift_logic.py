import asyncio
import json
import math
import os
import random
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
        self.assertTrue(main.should_award_gift(0.249999))
        self.assertFalse(main.should_award_gift(0.25))
        self.assertFalse(main.should_award_gift(0.999999))

        rng = random.Random(4102)
        trials = 20_000
        observed = sum(
            main.should_award_gift(rng.random()) for _ in range(trials)
        ) / trials
        self.assertAlmostEqual(observed, 0.25, delta=0.015)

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

    def test_category_boosts_and_legacy_setbonus_multiplier(self):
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
        self.assertAlmostEqual(by_key["teddy"][2], 80 * 1.001)
        self.assertAlmostEqual(by_key["ring"][2], 2 * 1.002)
        self.assertAlmostEqual(by_key["nft"][2], 1 * 1.01)
        self.assertEqual(
            main.get_gift_boost_percent("nft", True, 10),
            1.0,
        )

        with main.connect_db() as db:
            db.execute(
                "UPDATE settings SET value = '1' WHERE key = 'bonus_percent'"
            )
        self.assertEqual(main.get_bonus_multiplier(), 2.0)
        _, _, scaled = main.get_current_gift_weights(77, now=now)
        scaled_by_key = {gift[0]: gift for gift in scaled}
        self.assertAlmostEqual(scaled_by_key["teddy"][2], 80 * 1.002)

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
        self.add_tickets(102, 2)
        user = SimpleNamespace(id=102, username="test_user", full_name="Test User")
        message = FakeMessage(user)

        with patch.dict(os.environ, {"WEBAPP_URL": "https://mini.example"}):
            asyncio.run(main.gift_command(message))

        self.assertEqual(main.get_ticket_count(102), 2)
        with main.connect_db() as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM wins WHERE user_id = 102"
                ).fetchone()[0],
                0,
            )
        self.assertTrue(any("ABUM РУЛЕТКА" in reply for reply in message.replies))

    def test_gift_command_without_webapp_url_does_not_spend_ticket(self):
        self.add_tickets(103, 2)
        user = SimpleNamespace(id=103, username="test_user", full_name="Test User")
        message = FakeMessage(user)

        with patch.dict(os.environ, {"WEBAPP_URL": ""}):
            asyncio.run(main.gift_command(message))

        self.assertEqual(main.get_ticket_count(103), 2)
        self.assertTrue(any("WEBAPP_URL" in reply for reply in message.replies))

    def test_roulette_spin_keeps_existing_gift_chance_and_awards_prize(self):
        self.add_tickets(104, 1)
        publisher = AsyncMock()

        class FakeRequest:
            path = "/api/spin"
            headers = {"X-Telegram-Init-Data": "valid"}

            async def json(self):
                return {"green_cells": [1, 8]}

        user_data = {"id": 104, "first_name": "Winner", "username": "winner104"}
        with patch.object(main, "verify_webapp_init_data", return_value=user_data), \
             patch.object(main, "should_award_gift", return_value=True), \
             patch.object(
                 main,
                 "get_current_gift_weights",
                 return_value=(0, 0, [("teddy", "🧸 Мишка", 1.0, False, 0.0)]),
             ), \
             patch.object(main, "normalize_gift_weights", return_value=[1.0]), \
             patch.object(main, "publish_roulette_result", publisher):
            response = asyncio.run(main.upgrader_api(FakeRequest()))

        result = json.loads(response.text)
        self.assertTrue(result["won"])
        self.assertIn(result["cell"], [1, 8])
        self.assertEqual(result["gift"], "🧸 Мишка")
        self.assertEqual(main.get_ticket_count(104), 1)  # daily gift quest awards its existing +1 ticket
        publisher.assert_not_awaited()
        with main.connect_db() as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM wins WHERE user_id=104").fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM roulette_attempts WHERE user_id=104").fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute("SELECT announced FROM roulette_attempts WHERE user_id=104").fetchone()[0],
                0,
            )

        class AnnounceRequest:
            path = "/api/announce"
            headers = {"X-Telegram-Init-Data": "valid"}

        with patch.object(main, "verify_webapp_init_data", return_value=user_data), \
             patch.object(main, "publish_roulette_result", publisher):
            asyncio.run(main.upgrader_api(AnnounceRequest()))
        publisher.assert_awaited_once()
        with main.connect_db() as db:
            self.assertEqual(
                db.execute("SELECT announced FROM roulette_attempts WHERE user_id=104").fetchone()[0],
                1,
            )

    def test_chat_member_invite_credits_ticket_once_and_notifies_inviter(self):
        inviter_id = 905
        referred_id = 906
        with main.connect_db() as db:
            db.execute(
                "INSERT INTO invite_links(inviter_id,link) VALUES(?,?)",
                (inviter_id, "https://t.me/+ref-test"),
            )
        sender = AsyncMock()
        main.bot = SimpleNamespace(send_message=sender)
        event = SimpleNamespace(
            chat=SimpleNamespace(username="offline_test", id=-1001),
            old_chat_member=SimpleNamespace(status=main.ChatMemberStatus.LEFT),
            new_chat_member=SimpleNamespace(
                status=main.ChatMemberStatus.MEMBER,
                user=SimpleNamespace(id=referred_id, is_bot=False),
            ),
            invite_link=SimpleNamespace(invite_link="https://t.me/+ref-test"),
        )

        with patch.object(main, "complete_daily_quest", return_value=False):
            asyncio.run(main.track_referral(event))
            asyncio.run(main.track_referral(event))

        self.assertEqual(main.get_ticket_count(inviter_id), 1)
        self.assertEqual(main.get_referral_count(inviter_id), 1)
        sender.assert_awaited_once()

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
                "UPDATE gifts SET weight = 123.5 WHERE gift_key = 'teddy'"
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

    def test_setbonus_command_remains_effective_at_legacy_scale(self):
        message = FakeMessage(
            SimpleNamespace(id=main.ADMIN_ID, username="admin", full_name="Admin"),
            text="/setbonus 1",
        )
        asyncio.run(main.setbonus_command(message))
        self.assertEqual(main.get_bonus_percent(), 1.0)
        self.assertEqual(main.get_bonus_multiplier(), 2.0)
        self.assertTrue(any("2×" in reply for reply in message.replies))


class FakeMessage:
    def __init__(self, user, text="/gift"):
        self.from_user = user
        self.text = text
        self.replies = []

    async def answer(self, text, **kwargs):
        self.replies.append(text)


if __name__ == "__main__":
    unittest.main()
