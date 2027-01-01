import json
import os
import unittest
from io import BytesIO
from unittest.mock import patch

from ai_planner import _normalise_result, build_ai_plan, configured_providers, llm_is_configured, llm_provider_status


class AIPlannerTests(unittest.TestCase):
    def test_no_key_uses_rules_engine(self):
        with patch.dict(os.environ, {}, clear=True):
            result = build_ai_plan("Напоминай каждые 2 часа проверить заявки")
        self.assertEqual(result["planner"], "rules_v2")
        self.assertEqual(result["config"]["interval_minutes"], 120)

    def test_model_cannot_claim_unimplemented_capability_is_available(self):
        result = _normalise_result({
            "capability_id": "competitor_monitor",
            "confidence": "high",
            "summary": "Буду отслеживать цены.",
            "questions": [],
            "interval_minutes": None,
        }, "Хочу мониторить цены конкурентов")
        self.assertEqual(result["planner"], "llm_openrouter")
        self.assertEqual(result["status"], "planned")
        self.assertFalse(result["available_now"])
        self.assertIsNone(result["config"])

    def test_model_reminder_plan_is_bounded_and_server_composed(self):
        result = _normalise_result({
            "capability_id": "telegram_reminder",
            "confidence": "high",
            "summary": "Подготовлено напоминание.",
            "questions": [],
            "interval_minutes": 120,
        }, "Проверять новые заявки")
        self.assertEqual(result["config"]["interval_minutes"], 120)
        self.assertEqual(result["config"]["task_type"], "telegram_reminder")
        self.assertEqual(result["config"]["message"], "Проверять новые заявки")
        self.assertTrue(result["draft_available"])

    def test_invalid_interval_requires_clarification_instead_of_guessing_daily(self):
        for interval in (None, 1, 43201, True):
            with self.subTest(interval=interval):
                result = _normalise_result({
                    "capability_id": "telegram_reminder",
                    "confidence": "medium",
                    "summary": "Напоминание.",
                    "questions": [],
                    "interval_minutes": interval,
                }, "Проверять заявки")
                self.assertEqual(result["status"], "needs_details")
                self.assertFalse(result["available_now"])
                self.assertFalse(result["draft_available"])
                self.assertIsNone(result["config"])
                self.assertTrue(any("интервал" in question.lower() for question in result["questions"]))

    def test_model_can_ask_clarifying_questions_without_forcing_a_match(self):
        result = _normalise_result({
            "capability_id": None,
            "confidence": "low",
            "summary": "Нужно понять, что именно отслеживать.",
            "questions": ["Какой сервис использовать?"],
            "interval_minutes": None,
        }, "Сделай автоматизацию")
        self.assertEqual(result["planner"], "llm_openrouter")
        self.assertEqual(result["status"], "needs_details")
        self.assertEqual(result["questions"], ["Какой сервис использовать?"])
        self.assertIsNone(result["config"])

    def test_unknown_capability_falls_back_to_rules(self):
        result = _normalise_result({
            "capability_id": "run_shell",
            "confidence": "high",
            "summary": "Run a command",
            "questions": [],
            "interval_minutes": None,
        }, "Сделай что-нибудь полезное для бизнеса")
        self.assertEqual(result["planner"], "rules_fallback")
        self.assertNotIn("run_shell", str(result))

    def test_provider_failure_falls_back_without_failing_endpoint(self):
        with patch.dict(os.environ, {"TASKPILOT_LLM_API_KEY": "test-key"}):
            with patch("ai_planner.urllib.request.urlopen", side_effect=TimeoutError()):
                result = build_ai_plan("Напоминай каждые 2 часа проверить заявки")
        self.assertEqual(result["planner"], "rules_fallback")
        self.assertEqual(result["config"]["interval_minutes"], 120)

    def test_successful_provider_response_is_parsed(self):
        payload = {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "capability_id": "telegram_reminder",
                        "confidence": "high",
                        "summary": "Нужно напоминать каждые два часа.",
                        "questions": [],
                        "interval_minutes": 120,
                    })
                }
            }]
        }
        with patch.dict(os.environ, {"TASKPILOT_LLM_API_KEY": "test-key"}):
            with patch("ai_planner.urllib.request.urlopen", return_value=BytesIO(json.dumps(payload).encode())):
                result = build_ai_plan("Напоминай каждые 2 часа проверить заявки")
        self.assertEqual(result["planner"], "llm_openrouter")
        self.assertEqual(result["config"]["interval_minutes"], 120)


    def test_multiple_providers_are_ordered_and_keys_are_not_exposed(self):
        env = {
            "TASKPILOT_LLM_API_KEY": "router-secret",
            "TASKPILOT_OPENAI_API_KEY": "openai-secret",
            "TASKPILOT_LLM_PROVIDER_ORDER": "openai,openrouter",
        }
        with patch.dict(os.environ, env, clear=True):
            providers = configured_providers()
            status = llm_provider_status()
        self.assertEqual([item["id"] for item in providers], ["openai", "openrouter"])
        self.assertEqual(status["provider"], "OpenAI")
        self.assertEqual(status["fallback_providers"], ["OpenRouter"])
        self.assertNotIn("secret", json.dumps(status).lower())

    def test_primary_provider_failure_uses_secondary_provider(self):
        payload = {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "capability_id": "telegram_reminder",
                        "confidence": "high",
                        "summary": "Проверять заявки каждые два часа.",
                        "questions": [],
                        "interval_minutes": 120,
                    })
                }
            }]
        }
        with patch.dict(os.environ, {
            "TASKPILOT_LLM_API_KEY": "router-secret",
            "TASKPILOT_OPENAI_API_KEY": "openai-secret",
            "TASKPILOT_LLM_PROVIDER_ORDER": "openrouter,openai",
        }, clear=True):
            with patch("ai_planner.urllib.request.urlopen", side_effect=[
                TimeoutError(),
                BytesIO(json.dumps(payload).encode()),
            ]):
                result = build_ai_plan("Проверять заявки каждые два часа")
        self.assertEqual(result["planner"], "llm_openai")
        self.assertEqual(result["provider_used"], "OpenAI")
        self.assertIn("резервный провайдер", result["notice"])

    def test_provider_usage_metadata_is_returned_without_guessing_cost(self):
        payload = {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "capability_id": "telegram_reminder",
                        "confidence": "high",
                        "summary": "Напоминание.",
                        "questions": [],
                        "interval_minutes": 120,
                    })
                }
            }],
            "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60},
        }
        with patch.dict(os.environ, {"TASKPILOT_LLM_API_KEY": "test-key"}, clear=True):
            with patch("ai_planner.urllib.request.urlopen", return_value=BytesIO(json.dumps(payload).encode())):
                result = build_ai_plan("Напоминай каждые два часа проверить заявки")
        self.assertEqual(result["usage"]["input_tokens"], 40)
        self.assertEqual(result["usage"]["output_tokens"], 20)
        self.assertEqual(result["usage"]["total_tokens"], 60)
        self.assertIsNone(result["usage"]["cost_usd"])

    def test_provider_key_status_never_returns_secret(self):
        with patch.dict(os.environ, {"TASKPILOT_LLM_API_KEY": "secret-value"}):
            self.assertTrue(llm_is_configured())


if __name__ == "__main__":
    unittest.main()
