import unittest

from workflow_planner import build_plan


class WorkflowPlannerTests(unittest.TestCase):
    def test_reminder_request_builds_validated_config(self):
        plan = build_plan("Напоминай каждые 2 часа проверить новые заявки")
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["config"]["task_type"], "telegram_reminder")
        self.assertEqual(plan["config"]["interval_minutes"], 120)
        self.assertTrue(plan["available_now"])
        self.assertTrue(plan["draft_available"])

    def test_reminder_without_interval_uses_daily_draft_and_asks(self):
        plan = build_plan("Напоминай проверить остатки на складе")
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["config"]["interval_minutes"], 1440)
        self.assertTrue(plan["questions"])

    def test_explicit_daily_schedule_does_not_ask_for_frequency(self):
        plan = build_plan("Напоминай каждый день проверить новые заявки")
        self.assertEqual(plan["config"]["interval_minutes"], 1440)
        self.assertEqual(len(plan["questions"]), 1)
        self.assertIn("привяжи Telegram", plan["questions"][0])

    def test_hourly_and_weekly_phrases_are_parsed(self):
        hourly = build_plan("Напоминай каждый час проверить заявки")
        weekly = build_plan("Напоминай раз в неделю проверить отчёт")
        self.assertEqual(hourly["config"]["interval_minutes"], 60)
        self.assertEqual(weekly["config"]["interval_minutes"], 10080)
        self.assertEqual(len(hourly["questions"]), 1)
        self.assertEqual(len(weekly["questions"]), 1)

    def test_spelled_out_interval_is_parsed(self):
        plan = build_plan("Напоминай каждые два часа проверить заявки")
        self.assertEqual(plan["config"]["interval_minutes"], 120)
        self.assertEqual(len(plan["questions"]), 1)

    def test_interval_outside_supported_range_requires_clarification(self):
        plan = build_plan("Напоминай каждые 50000 минут проверить заявки")
        self.assertEqual(plan["config"]["interval_minutes"], 1440)
        self.assertTrue(any("Как часто" in question for question in plan["questions"]))

    def test_competitor_monitor_is_not_claimed_as_available(self):
        plan = build_plan("Хочу мониторить цены конкурентов")
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["matched_capability"], "competitor_monitor")
        self.assertIsNone(plan["config"])
        self.assertFalse(plan["available_now"])

    def test_webhook_request_matches_supported_integration(self):
        plan = build_plan("Подключить CRM через webhook и присылать новые заявки в Telegram")
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["matched_capability"], "webhook_notifications")
        self.assertTrue(plan["available_now"])
        self.assertIsNone(plan["config"])
        self.assertTrue(plan["questions"])
    def test_unknown_request_asks_clarifying_questions(self):
        plan = build_plan("Сделай что-нибудь полезное для бизнеса")
        self.assertEqual(plan["status"], "needs_details")
        self.assertIsNone(plan["matched_capability"])

    def test_planner_ranks_intent_and_reports_confidence(self):
        plan = build_plan("Напоминай каждые 2 часа проверить новые заявки")
        self.assertEqual(plan["planner"], "rules_v2")
        self.assertEqual(plan["matched_capability"], "telegram_reminder")
        self.assertEqual(plan["confidence"], "high")
        self.assertIn("напомина", " ".join(plan["matched_keywords"]))

    def test_ambiguous_request_asks_before_selecting_a_workflow(self):
        plan = build_plan("Контроль сроков и заказов")
        self.assertEqual(plan["status"], "needs_details")
        self.assertIsNone(plan["matched_capability"])
        self.assertEqual(plan["confidence"], "low")


if __name__ == "__main__":
    unittest.main()
