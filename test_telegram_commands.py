import json
import os
import tempfile
import unittest

from telegram_commands import (
    add_subscriber, command_reply, get_latest_messages, get_subscribers, get_update_offset,
    remove_subscriber, reply_for_update, set_update_offset,
    process_pending_commands_during_latest,
)


class TelegramCommandTests(unittest.TestCase):
    def test_start_explains_subscription_and_stop(self):
        self.assertIn("/stop", command_reply("/start"))
        self.assertIn("250 км", command_reply("/start"))

    def test_status_mentions_external_five_minute_schedule(self):
        self.assertIn("каждые 5 минут", command_reply("/status"))

    def test_sources_lists_all_three_sources(self):
        reply = command_reply("/sources")
        for source in ("Drom", "Avito", "Telegram"):
            self.assertIn(source, reply)

    def test_help_lists_subscribe_unsubscribe_and_latest(self):
        self.assertIn("/start", command_reply("/help"))
        self.assertIn("/stop", command_reply("/help"))
        self.assertIn("/latest", command_reply("/help"))

    def test_latest_returns_up_to_100_newest_messages(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            records = {
                str(i): {"message": f"listing-{i}", "sent_at": f"2026-12-18T00:00:{i:03d}+00:00"}
                for i in range(1, 106)
            }
            with open(path, "w", encoding="utf-8") as file:
                json.dump({"ids": [], "messages": records, "settings": {}}, file)
            self.assertEqual(
                get_latest_messages(limit=100, state_path=path),
                [f"listing-{i}" for i in range(105, 5, -1)],
            )

    def test_latest_records_keep_photo_and_clickable_url(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            record = {
                "message": "Mazda 6\\n150 000 ₽",
                "photo_url": "https://img.example/car.jpg",
                "url": "https://example.com/car",
                "sent_at": "2026-12-18T00:00:00+00:00",
            }
            with open(path, "w", encoding="utf-8") as file:
                json.dump({"messages": {"car": record}}, file)
            from telegram_commands import get_latest_records
            latest = get_latest_records(state_path=path)
            self.assertEqual(latest[0]["photo_url"], record["photo_url"])
            self.assertEqual(latest[0]["url"], record["url"])


    def test_latest_falls_back_to_saved_listing_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump({"messages": {"old": {"title": "Mazda", "price": 150000, "url": "https://example.com"}}}, file)
            result = get_latest_messages(state_path=path)
            self.assertIn("Mazda", result[0])
            self.assertIn("150,000 ₽", result[0])

    def test_any_private_chat_can_start(self):
        update = {"message": {"text": "/start", "chat": {"id": 123, "type": "private"}, "from": {"is_bot": False}}}
        self.assertEqual(reply_for_update(update)[0], "123")

    def test_groups_and_bot_messages_are_ignored(self):
        group = {"message": {"text": "/start", "chat": {"id": -1, "type": "group"}}}
        bot = {"message": {"text": "/start", "chat": {"id": 123, "type": "private"}, "from": {"is_bot": True}}}
        self.assertIsNone(reply_for_update(group))
        self.assertIsNone(reply_for_update(bot))

    def test_unknown_text_is_ignored(self):
        self.assertIsNone(command_reply("привет"))
        self.assertIsNone(command_reply("/unknown"))

    def test_subscriber_registration_is_unique_and_preserves_history(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            original = {"ids": ["old"], "messages": {"old": {"message_id": 1}}, "settings": {"keep": True}}
            with open(path, "w", encoding="utf-8") as file:
                json.dump(original, file)
            add_subscriber(123, path)
            add_subscriber("123", path)
            self.assertEqual(get_subscribers(path), ["123"])
            remove_subscriber(123, path)
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(get_subscribers(path), [])
            self.assertEqual(saved["ids"], ["old"])
            self.assertEqual(saved["messages"], original["messages"])
            self.assertTrue(saved["settings"]["keep"])

    def test_update_offset_preserves_subscribers_and_history(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            add_subscriber(123, path)
            set_update_offset(456, path)
            self.assertEqual(get_update_offset(path), 456)
            set_update_offset(400, path)
            self.assertEqual(get_update_offset(path), 456)
            self.assertEqual(get_subscribers(path), ["123"])

    def test_stop_during_latest_removes_subscriber_and_replies_immediately(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            add_subscriber(123, path)
            set_update_offset(10, path)
            calls = []

            def fake_telegram(token, method, data):
                calls.append((method, data))
                if method == "getUpdates":
                    return [{
                        "update_id": 10,
                        "message": {
                            "text": "/stop",
                            "chat": {"id": 123, "type": "private"},
                            "from": {"is_bot": False},
                        },
                    }]
                return {}

            stopped = process_pending_commands_during_latest(
                "token", "123", state_path=path, call=fake_telegram
            )
            self.assertTrue(stopped)
            self.assertEqual(get_subscribers(path), [])
            self.assertEqual(get_update_offset(path), 11)
            self.assertEqual(calls[-1][0], "sendMessage")
            self.assertIn("отключена", calls[-1][1]["text"])

    def test_start_during_latest_adds_subscriber_and_replies_immediately(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            set_update_offset(20, path)
            calls = []

            def fake_telegram(token, method, data):
                calls.append((method, data))
                if method == "getUpdates":
                    return [{
                        "update_id": 20,
                        "message": {
                            "text": "/start",
                            "chat": {"id": 456, "type": "private"},
                            "from": {"is_bot": False},
                        },
                    }]
                return {}

            stopped = process_pending_commands_during_latest(
                "token", "456", state_path=path, call=fake_telegram
            )
            self.assertFalse(stopped)
            self.assertEqual(get_subscribers(path), ["456"])
            self.assertEqual(get_update_offset(path), 21)
            self.assertEqual(calls[-1][0], "sendMessage")
            self.assertIn("подключён", calls[-1][1]["text"])

    def test_budget_switch_commands_are_not_exposed(self):
        self.assertIsNone(command_reply("/search200"))
        self.assertIsNone(command_reply("/search100"))


if __name__ == "__main__":
    unittest.main()
