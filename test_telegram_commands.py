import json
import os
import tempfile
import unittest

from telegram_commands import command_reply, get_update_offset, reply_for_update, requested_search_mode, set_search_mode, set_update_offset


class TelegramCommandTests(unittest.TestCase):
    def test_start_command_has_welcome_and_help(self):
        reply = command_reply("/start")
        self.assertIn("Привет", reply)
        self.assertIn("/status", reply)

    def test_status_command_mentions_five_minute_schedule(self):
        self.assertIn("каждые 5 минут", command_reply("/status"))

    def test_sources_command_lists_all_three_sources(self):
        reply = command_reply("/sources")
        for source in ("Drom", "Avito", "Telegram"):
            self.assertIn(source, reply)

    def test_help_command_lists_available_commands(self):
        reply = command_reply("/help")
        for command in ("/start", "/status", "/sources", "/help", "/search200", "/search100"):
            self.assertIn(command, reply)

    def test_command_with_bot_suffix_is_supported(self):
        self.assertIsNotNone(command_reply("/status@my_search_bot"))

    def test_unknown_text_is_ignored(self):
        self.assertIsNone(command_reply("привет"))
        self.assertIsNone(command_reply("/unknown"))

    def test_only_configured_chat_receives_replies(self):
        update = {
            "update_id": 10,
            "message": {
                "text": "/help",
                "chat": {"id": 123},
                "from": {"is_bot": False},
            },
        }
        self.assertIsNone(reply_for_update(update, "456"))
        self.assertEqual(reply_for_update(update, "123")[0], "123")

    def test_bot_messages_are_ignored(self):
        update = {
            "update_id": 11,
            "message": {
                "text": "/help",
                "chat": {"id": 123},
                "from": {"is_bot": True},
            },
        }
        self.assertIsNone(reply_for_update(update, "123"))

    def test_search_commands_are_recognized(self):
        self.assertEqual(requested_search_mode("/search200"), "200k")
        self.assertEqual(requested_search_mode("/search100@my_search_bot"), "100k")
        self.assertIsNone(requested_search_mode("/search300"))

    def test_selecting_mode_preserves_existing_sent_history(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            original = {
                "ids": ["200k|old-listing"],
                "messages": {"old-listing": {"message_id": 7}},
                "settings": {"other_setting": "keep"},
            }
            with open(path, "w", encoding="utf-8") as file:
                json.dump(original, file)

            set_search_mode("100k", path)

            with open(path, "r", encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(saved["ids"], original["ids"])
            self.assertEqual(saved["messages"], original["messages"])
            self.assertEqual(saved["settings"]["other_setting"], "keep")
            self.assertEqual(saved["settings"]["active_search_mode"], "100k")


    def test_update_offset_is_persisted_without_changing_search_mode_or_history(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            original = {
                "ids": ["100k|old-listing"],
                "messages": {"old-listing": {"message_id": 9}},
                "settings": {"active_search_mode": "100k", "keep": True},
            }
            with open(path, "w", encoding="utf-8") as file:
                json.dump(original, file)

            self.assertIsNone(get_update_offset(path))
            set_update_offset(12345, path)

            with open(path, "r", encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(get_update_offset(path), 12345)
            self.assertEqual(saved["ids"], original["ids"])
            self.assertEqual(saved["messages"], original["messages"])
            self.assertEqual(saved["settings"]["active_search_mode"], "100k")
            self.assertTrue(saved["settings"]["keep"])

    def test_search_command_replies_confirm_selected_limit(self):
        self.assertIn("200 000 ₽", command_reply("/search200"))
        self.assertIn("100 000 ₽", command_reply("/search100"))


if __name__ == "__main__":
    unittest.main()
