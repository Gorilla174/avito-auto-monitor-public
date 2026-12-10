import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import telegram_commands as commands


class TelegramCommandTests(unittest.TestCase):
    def test_start_and_help_return_instructions(self):
        self.assertIn("/status", commands.command_response("/start"))
        self.assertIn("/sources", commands.command_response("/help"))

    def test_status_describes_schedule_without_claiming_live_run(self):
        answer = commands.command_response("/status")
        self.assertIn("каждые 5 минут", answer)
        self.assertIn("не подтверждает выполнение", answer)

    def test_sources_lists_all_three_sources(self):
        answer = commands.command_response("/sources")
        for source in ("Drom", "Avito", "Telegram"):
            self.assertIn(source, answer)

    def test_unknown_command_is_ignored(self):
        self.assertIsNone(commands.command_response("/unknown"))

    def test_offset_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "offset.json"
            with patch.object(commands, "OFFSET_FILE", path):
                commands.save_offset(12345)
                self.assertEqual(commands.load_offset(), 12345)
                self.assertEqual(json.loads(path.read_text())["offset"], 12345)

    @patch.object(commands, "telegram_request")
    def test_only_configured_chat_receives_command_reply(self, api):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "offset.json"
            with patch.object(commands, "OFFSET_FILE", path), \\
                 patch.object(commands, "BOT_TOKEN", "test-token"), \\
                 patch.object(commands, "CHAT_ID", "123"):
                api.side_effect = [
                    None,
                    [
                        {"update_id": 10, "message": {"chat": {"id": 999}, "text": "/start"}},
                        {"update_id": 11, "message": {"chat": {"id": 123}, "text": "/help"}},
                    ],
                    None,
                ]
                commands.process_commands()
                self.assertEqual(api.call_count, 3)
                self.assertEqual(api.call_args_list[2].args[0], "sendMessage")
                self.assertEqual(api.call_args_list[2].args[1]["chat_id"], "123")
                self.assertEqual(commands.load_offset(), 12)


if __name__ == "__main__":
    unittest.main()
