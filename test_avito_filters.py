import unittest
from bs4 import BeautifulSoup
import requests
from unittest.mock import Mock, patch
from datetime import datetime, timezone

from avito_search_parser import (
    get_distance_km,
    get_listing_location,
    parse_atom_feed,
    is_allowed_location,
    MAX_DISTANCE_KM,
)
from bot import ad_fingerprint, fingerprints_match


def atom_entry(city_slug, summary, listing_id="1234567890"):
    published = datetime.now(timezone.utc).isoformat()
    return f"""<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>avito:{listing_id}</id>
        <title>ВАЗ 2114</title>
        <summary>{summary}</summary>
        <published>{published}</published>
        <link href="https://www.avito.ru/{city_slug}/avtomobili/{listing_id}"/>
      </entry>
    </feed>"""


class AvitoFilterTests(unittest.TestCase):
    def test_known_locality_distance_is_calculated(self):
        self.assertEqual(get_distance_km("Челябинск"), 0)
        self.assertGreater(get_distance_km("Магнитогорск"), 200)

    def test_unknown_locality_is_not_assumed_to_be_chelyabinsk(self):
        self.assertIsNone(
            get_listing_location(
                "https://www.avito.ru/unknown-city/avtomobili/1234567890",
                "Адрес не указан",
            )
        )

    def test_atom_rejects_unknown_locality(self):
        ads = parse_atom_feed(
            atom_entry("unknown-city", "Цена 150 000 ₽, адрес не указан")
        )
        self.assertEqual(ads, [])

    def test_radius_is_250_km_and_ekaterinburg_is_exception(self):
        self.assertEqual(MAX_DISTANCE_KM, 250)
        self.assertTrue(is_allowed_location("Екатеринбург", get_distance_km("Екатеринбург")))
        self.assertFalse(is_allowed_location("Магнитогорск", get_distance_km("Магнитогорск")))

    def test_atom_rejects_locality_outside_250_km(self):
        ads = parse_atom_feed(
            atom_entry("magnitogorsk", "Магнитогорск, цена 150 000 ₽")
        )
        self.assertEqual(ads, [])

    def test_atom_rejects_explicitly_inactive_listing(self):
        ads = parse_atom_feed(
            atom_entry(
                "chelyabinsk",
                "Челябинск, цена 150 000 ₽. Объявление снято с продажи",
            )
        )
        self.assertEqual(ads, [])

    def test_atom_accepts_ekaterinburg_exception(self):
        ads = parse_atom_feed(
            atom_entry("ekaterinburg", "Екатеринбург, цена 150 000 ₽")
        )
        self.assertEqual(len(ads), 1)
        self.assertEqual(ads[0]["location"], "Екатеринбург")

    def test_atom_accepts_recent_listing_inside_radius(self):
        ads = parse_atom_feed(
            atom_entry("chelyabinsk", "Челябинск, цена 150 000 ₽")
        )
        self.assertEqual(len(ads), 1)
        self.assertEqual(ads[0]["distance_km"], 0)

    def test_damage_filter_ignores_explicit_negation(self):
        from bot import damage_reason
        self.assertIsNone(damage_reason("Не битая, ДТП не было, документы в порядке"))

    def test_damage_filter_rejects_positive_damage(self):
        from bot import damage_reason
        self.assertIsNotNone(damage_reason("После ДТП требуется кузовной ремонт"))

    def test_damage_filter_ignores_negated_dtp_variants(self):
        from bot import damage_reason
        self.assertIsNone(damage_reason("В серьёзных ДТП автомобиль не участвовал"))
        self.assertIsNone(damage_reason("ДТП не было, машина не битая"))

    def test_atom_damage_filter_ignores_negated_dtp_after_phrase(self):
        from avito_search_parser import get_damage_reason
        self.assertIsNone(get_damage_reason("В серьёзных ДТП автомобиль не участвовал"))
        self.assertIsNone(get_damage_reason("Автомобиль не участвовал в ДТП"))
        self.assertIsNone(get_damage_reason("ДТП не было, машина не битая"))

    def test_atom_damage_filter_still_rejects_positive_damage(self):
        from avito_search_parser import get_damage_reason
        self.assertIsNotNone(get_damage_reason("Автомобиль битый после ДТП"))

    def test_drom_distance_estimate_for_known_city(self):
        from avito_parser import get_distance
        self.assertEqual(get_distance("", "chelyabinsk"), 0)
        self.assertGreater(get_distance("", "ekaterinburg"), 150)

    def test_drom_distance_uses_city_and_distance_from_card(self):
        from avito_parser import get_distance
        self.assertEqual(get_distance("Копейск (≈ 20 км)", "chelyabinsk"), 20)

    def test_drom_damage_filter_ignores_negated_dtp(self):
        from avito_parser import get_damage_reason
        self.assertIsNone(get_damage_reason("В серьёзных ДТП автомобиль не участвовал"))
        self.assertIsNone(get_damage_reason("ДТП не было, машина не битая"))

    def test_drom_damage_filter_rejects_positive_damage(self):
        from avito_parser import get_damage_reason
        self.assertIsNotNone(get_damage_reason("Автомобиль битый после ДТП"))

    def test_all_sources_reject_non_running_and_missing_documents(self):
        from bot import damage_reason
        from avito_search_parser import get_damage_reason as avito_damage_reason
        from avito_parser import get_damage_reason as drom_damage_reason
        bad_texts = (
            "Двигатель не заводится",
            "Мотор не запускается",
            "Документы утеряны",
            "Документы не в порядке",
        )
        for text in bad_texts:
            self.assertIsNotNone(damage_reason(text), text)
            self.assertIsNotNone(avito_damage_reason(text), text)
            self.assertIsNotNone(drom_damage_reason(text), text)



    def test_all_sources_allow_explicitly_working_brakes(self):
        from bot import damage_reason
        from avito_search_parser import get_damage_reason as avito_damage_reason
        from avito_parser import get_damage_reason as drom_damage_reason

        safe_texts = (
            "Тормоза работают исправно",
            "Тормозная система полностью исправна",
            "Проблем с тормозами нет, колодки новые",
        )
        for text in safe_texts:
            self.assertIsNone(damage_reason(text), text)
            self.assertIsNone(avito_damage_reason(text), text)
            self.assertIsNone(drom_damage_reason(text), text)

    def test_drom_visible_card_fallback_extracts_listing(self):
        from avito_parser import extract_drom_card_offers
        html = """
        <div class="listing">
          <a href="/chelyabinsk/auto/1234567890.html">ВАЗ 2114, 2008</a>
          <div>150 000 ₽ Челябинск сегодня</div>
        </div>
        """
        ads = extract_drom_card_offers(BeautifulSoup(html, "html.parser"))
        self.assertEqual(len(ads), 1, f"Fallback returned: {ads!r}")
        self.assertEqual(ads[0]["price"], 150000)
        self.assertIn("ВАЗ 2114", ads[0]["title"])

    @patch("avito_parser.requests.get")
    def test_drom_detail_allows_explicitly_undamaged_listing(self, mock_get):
        from avito_parser import validate_drom_detail
        response = Mock(status_code=200, text="<html><body><div>Описание <span class='e1kauou20'>Автомобиль не битый, ДТП не было. Документы в порядке. Состояние хорошее, двигатель работает ровно, коробка переключает нормально, салон чистый.</span></div></body></html>")
        mock_get.return_value = response
        self.assertEqual(
            validate_drom_detail("https://auto.drom.ru/example/123.html"),
            (True, None),
        )

    @patch("avito_parser.requests.get")
    def test_drom_detail_ignores_site_wide_dtp_promo(self, mock_get):
        from avito_parser import validate_drom_detail
        response = Mock(
            status_code=200,
            text="<html><body><div>Описание <span class='e1kauou20'>Автомобиль не битый, ДТП не было. Документы в порядке. "
                 "Состояние хорошее, двигатель работает ровно.</span></div>"
                 "<div>Отзывы: Купил машину, видел, что это битый вариант.</div>"
                 "Поиск ДТП и расчетов ремонтов проверка наличия залогов и прочие услуги сайта.</body></html>",
        )
        mock_get.return_value = response
        self.assertEqual(
            validate_drom_detail("https://auto.drom.ru/example/123.html"),
            (True, None),
        )

    @patch("avito_parser.requests.get")
    def test_drom_detail_rejects_damage_in_description(self, mock_get):
        from avito_parser import validate_drom_detail
        response = Mock(status_code=200, text="<html><body><div>Описание <span class='e1kauou20'>Автомобиль битый, после ДТП требуется ремонт кузова. Есть повреждения передней части, подробности указаны в описании объявления.</span></div></body></html>")
        mock_get.return_value = response
        ok, reason = validate_drom_detail("https://auto.drom.ru/example/123.html")
        self.assertFalse(ok)
        self.assertIn("повреждения", reason)

    @patch("avito_parser.requests.get")
    def test_drom_detail_ignores_damage_words_outside_seller_description(self, mock_get):
        from avito_parser import validate_drom_detail
        response = Mock(
            status_code=200,
            text="<html><body><div>Описание <span class='e1kauou20'>Машина в хорошем состоянии, "
                 "двигатель и коробка работают нормально, документы в порядке.</span></div>"
                 "<div>Отзывы других пользователей: видел, что это битый вариант.</div></body></html>",
        )
        mock_get.return_value = response
        self.assertEqual(
            validate_drom_detail("https://auto.drom.ru/example/123.html"),
            (True, None),
        )

    @patch("avito_parser.requests.get")
    def test_drom_detail_fails_closed_when_seller_description_missing(self, mock_get):
        from avito_parser import validate_drom_detail
        response = Mock(
            status_code=200,
            text="<html><body><div>Отзывы: автомобиль битый после ДТП.</div></body></html>",
        )
        mock_get.return_value = response
        ok, reason = validate_drom_detail("https://auto.drom.ru/example/123.html")
        self.assertFalse(ok)
        self.assertIn("описание продавца не найдено", reason)

    @patch("avito_parser.requests.get")
    def test_drom_detail_fails_closed_when_page_unavailable(self, mock_get):
        from avito_parser import validate_drom_detail
        mock_get.side_effect = requests.Timeout("timeout")
        ok, reason = validate_drom_detail("https://auto.drom.ru/example/123.html")
        self.assertFalse(ok)
        self.assertIn("не удалось проверить", reason)


    def test_removed_listing_checks_are_bounded_and_rotated(self):
        from bot import check_and_delete_removed_messages
        from datetime import timedelta
        now = datetime.now(timezone.utc)
        messages = {f"listing-{i}": {"sent_at": (now - timedelta(minutes=10)).isoformat(), "chat_id": "chat", "message_id": i} for i in range(12)}
        with patch("bot.load_state", return_value=(set(), messages)) as load:
            with patch("bot.check_listing_status", return_value="active") as status_check:
                with patch("bot.save_sent") as save:
                    check_and_delete_removed_messages()
        self.assertEqual(status_check.call_count, 8)
        self.assertEqual(save.call_count, 1)
        self.assertEqual(sum(1 for r in messages.values() if r.get("last_status_check")), 8)

class DualPriceSearchTests(unittest.TestCase):
    def test_listing_under_100k_is_in_both_searches(self):
        from bot import filter_ads_by_price
        ad = {"id": "car-80k", "price": 80000}
        self.assertEqual(filter_ads_by_price([ad], 200000), [ad])
        self.assertEqual(filter_ads_by_price([ad], 100000), [ad])

    def test_listing_between_100k_and_200k_is_only_in_main_search(self):
        from bot import filter_ads_by_price
        ad = {"id": "car-150k", "price": 150000}
        self.assertEqual(filter_ads_by_price([ad], 200000), [ad])
        self.assertEqual(filter_ads_by_price([ad], 100000), [])

    def test_listing_above_200k_is_in_neither_search(self):
        from bot import filter_ads_by_price
        ad = {"id": "car-220k", "price": 220000}
        self.assertEqual(filter_ads_by_price([ad], 200000), [])
        self.assertEqual(filter_ads_by_price([ad], 100000), [])

    def test_active_search_mode_defaults_to_200k_and_reads_selection(self):
        import json
        import os
        import tempfile
        from bot import get_active_search_mode

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            self.assertEqual(get_active_search_mode(path), "200k")
            with open(path, "w", encoding="utf-8") as file:
                json.dump({"ids": [], "messages": {}, "settings": {"active_search_mode": "100k"}}, file)
            self.assertEqual(get_active_search_mode(path), "100k")

    def test_saving_listing_history_preserves_selected_search_mode(self):
        import json
        import os
        import tempfile
        from unittest.mock import patch
        from bot import save_sent

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sent_ads.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump({"ids": [], "messages": {}, "settings": {"active_search_mode": "100k"}}, file)
            with patch("bot.SENT_FILE", path):
                save_sent({"100k|listing-1"}, {})
            with open(path, "r", encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(saved["settings"]["active_search_mode"], "100k")
            self.assertIn("100k|listing-1", saved["ids"])


class DuplicateProtectionTests(unittest.TestCase):
    def test_identical_cross_source_fingerprints_match(self):
        left = ad_fingerprint({
            "title": "ВАЗ 2114 2008 года 150000 км",
            "price": 150000,
            "location": "Челябинск",
        })
        right = ad_fingerprint({
            "title": "ВАЗ 2114 2008 года 151000 км",
            "price": 150000,
            "location": "Челябинск",
        })
        self.assertTrue(fingerprints_match(left, right))

    def test_different_prices_do_not_match(self):
        left = ad_fingerprint({
            "title": "ВАЗ 2114 2008 года 150000 км",
            "price": 150000,
            "location": "Челябинск",
        })
        right = ad_fingerprint({
            "title": "ВАЗ 2114 2008 года 150000 км",
            "price": 190000,
            "location": "Челябинск",
        })
        self.assertFalse(fingerprints_match(left, right))

    def test_same_model_and_price_but_different_year_is_not_duplicate(self):
        left = ad_fingerprint({
            "title": "Лада 2110 2002 215000 км",
            "price": 110000,
            "location": "Челябинск",
        })
        right = ad_fingerprint({
            "title": "Лада 2110 2003 330000 км",
            "price": 110000,
            "location": "Челябинск",
        })
        self.assertFalse(fingerprints_match(left, right))

    def test_same_model_and_price_but_different_mileage_is_not_duplicate(self):
        left = ad_fingerprint({
            "title": "Lifan Smily 2013 180000 км",
            "price": 135000,
            "location": "Челябинск",
        })
        right = ad_fingerprint({
            "title": "Lifan Smily 2013 170000 км",
            "price": 135000,
            "location": "Челябинск",
        })
        self.assertFalse(fingerprints_match(left, right))

    def test_fingerprint_reads_mileage_from_description(self):
        left = ad_fingerprint({
            "title": "ВАЗ 2114 2008 года",
            "text": "Пробег 150000 км, документы в порядке",
            "price": 150000,
            "location": "Челябинск",
        })
        right = ad_fingerprint({
            "title": "ВАЗ 2114 2008 года",
            "text": "Пробег 151000 км, один владелец",
            "price": 150000,
            "location": "Челябинск",
        })
        self.assertEqual(left["year"], 2008)
        self.assertEqual(left["mileage"], 150000)
        self.assertTrue(fingerprints_match(left, right))

    def test_fingerprint_still_rejects_different_mileage_in_description(self):
        left = ad_fingerprint({
            "title": "Lifan Smily 2013",
            "text": "Пробег 180000 км",
            "price": 135000,
            "location": "Челябинск",
        })
        right = ad_fingerprint({
            "title": "Lifan Smily 2013",
            "text": "Пробег 170000 км",
            "price": 135000,
            "location": "Челябинск",
        })
        self.assertFalse(fingerprints_match(left, right))

    def test_fuzzy_match_requires_year_and_mileage(self):
        left = ad_fingerprint({
            "title": "ВАЗ 2114 2008 года",
            "price": 150000,
            "location": "Челябинск",
        })
        right = ad_fingerprint({
            "title": "ВАЗ 2114 2008 года",
            "price": 150000,
            "location": "Челябинск",
        })
        self.assertFalse(fingerprints_match(left, right))


class AvitoBoilerplateDamageTests(unittest.TestCase):
    def test_atom_ignores_conditional_accident_disclaimer(self):
        from avito_search_parser import get_damage_reason
        self.assertIsNone(get_damage_reason(
            "Обязательно информируем клиента при наличии ДТП, сколов, дефектов лакокрасочного покрытия"
        ))

    def test_atom_ignores_generic_vehicle_history_disclaimer(self):
        from avito_search_parser import get_damage_reason
        self.assertIsNone(get_damage_reason(
            "История эксплуатации автомобиля могла включать ДТП или иные повреждения, "
            "в том числе незначительные как и в любом автомобиле"
        ))

    def test_atom_ignores_explicit_no_accident_statement_with_repair_history(self):
        from avito_search_parser import get_damage_reason
        self.assertIsNone(get_damage_reason(
            "Серьезных ДТП не было (менялось переднее пассажирское крыло и дверь)"
        ))

    def test_atom_still_rejects_actual_accident_and_damage(self):
        from avito_search_parser import get_damage_reason
        self.assertIsNotNone(get_damage_reason(
            "Автомобиль участвовал в ДТП, повреждена передняя часть"
        ))
        self.assertIsNotNone(get_damage_reason(
            "После ДТП требуется кузовной ремонт"
        ))


    def test_atom_ignores_mixed_keyboard_no_accident_phrases(self):
        from avito_search_parser import get_damage_reason
        # These exact-style fragments appeared in the production Atom feed.
        self.assertIsNone(get_damage_reason(
            "стекла все родные, бeз дтп (зеленая автотека)"
        ))
        self.assertIsNone(get_damage_reason(
            "сeрьезныx дтп не былo (менялось переднее пассажирское крыло и дверь)"
        ))

    def test_atom_still_rejects_mixed_keyboard_positive_accident(self):
        from avito_search_parser import get_damage_reason
        self.assertIsNotNone(get_damage_reason(
            "автомобиль участвовал в дтп, повреждена передняя часть"
        ))


class SourceHealthTests(unittest.TestCase):
    def test_telegram_channel_health_reports_partial_outages(self):
        from bot import format_telegram_channel_health

        report = format_telegram_channel_health(
            8, 10, [("channel_a", "HTTP 403"), ("channel_b", "Timeout")]
        )

        self.assertIn("Доступных Telegram-каналов: 8 из 10", report)
        self.assertIn("Проблемных Telegram-каналов: 2 из 10", report)
        self.assertIn("channel_a: HTTP 403", report)
        self.assertIn("channel_b: Timeout", report)

    def test_telegram_channel_health_reports_no_failures(self):
        from bot import format_telegram_channel_health

        report = format_telegram_channel_health(10, 10, [])

        self.assertIn("Проблемных Telegram-каналов: 0 из 10", report)

    def test_collect_source_records_success_and_adds_ads(self):
        from bot import collect_source

        ads = [{"id": "drom:1"}]
        collected = []
        failures = []

        result = collect_source("Drom", lambda: ads, collected, failures)

        self.assertTrue(result)
        self.assertEqual(collected, ads)
        self.assertEqual(failures, [])

    def test_collect_source_accepts_valid_empty_result(self):
        from bot import collect_source

        collected = []
        failures = []

        result = collect_source("Avito", lambda: [], collected, failures)

        self.assertTrue(result)
        self.assertEqual(collected, [])
        self.assertEqual(failures, [])

    def test_collect_source_records_exception_without_stopping_other_sources(self):
        from bot import collect_source

        collected = []
        failures = []

        def unavailable():
            raise TimeoutError("source timed out")

        result = collect_source("Telegram", unavailable, collected, failures)

        self.assertFalse(result)
        self.assertEqual(collected, [])
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0][0], "Telegram")
        self.assertIsInstance(failures[0][1], TimeoutError)

    def test_dry_run_does_not_send_messages_or_save_state(self):
        import os
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        from bot import process_ads

        ad = {
            "id": "avito:dry-run-test",
            "url": "https://www.avito.ru/example",
            "title": "Lada Priora",
            "price": 150000,
            "location": "Челябинск",
            "age_days": 1,
            "source": "Avito",
        }
        output = StringIO()
        with patch.dict(os.environ, {"DRY_RUN": "1"}):
            with patch("bot.load_state", return_value=(set(), {})):
                with patch("bot.send_message", side_effect=AssertionError("send_message must not run")):
                    with patch("bot.save_sent", side_effect=AssertionError("save_sent must not run")):
                        with redirect_stdout(output):
                            process_ads([ad])

        self.assertIn("[DRY RUN] до 200 000 ₽: подходящее новое объявление", output.getvalue())
        self.assertIn("Новых объявлений отправлено (до 200 000 ₽): 1", output.getvalue())


if __name__ == "__main__":
    unittest.main()

# Regression coverage for conservative duplicate matching.
