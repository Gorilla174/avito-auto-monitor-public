import unittest

from telegram_commands import command_reply, reply_for_update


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
        for command in ("/start", "/status", "/sources", "/help"):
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


if __name__ == "__main__":
    unittest.main()
