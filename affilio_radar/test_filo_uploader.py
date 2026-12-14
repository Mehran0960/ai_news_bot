import unittest
import json
from pathlib import Path
from unittest.mock import Mock, patch

from filo_uploader import (
    FiloUploadError,
    _find_login_captcha_field,
    _find_publish_button,
    _ensure_filo_audience_flags_disabled,
    _ensure_filo_comments_enabled,
    _ensure_filo_downloads_enabled,
    _ensure_filo_republish_revenue_enabled,
    _ensure_filo_original_ownership_flag_enabled,
    _apply_filo_form_flags_best_effort,
    _apply_filo_form_flags_strict,
    _read_filo_original_ownership_flag,
    _visible_enabled_first,
    _wait_for_filo_login_form_hydration,
    _normalize_text,
    _success_flag,
    _title_matches,
    filo_credentials_available,
    upload_filo_video,
    dispatch_filo_card_workflow,
    verify_filo_login,
)


class FiloUploaderUnitTests(unittest.TestCase):
    def test_credentials_check_requires_both_values(self):
        self.assertFalse(filo_credentials_available({}))
        self.assertFalse(filo_credentials_available({"FILO_USER": "user"}))
        self.assertFalse(filo_credentials_available({"FILO_PASS": "pass"}))
        self.assertTrue(filo_credentials_available({"FILO_USER": " user ", "FILO_PASS": " pass "}))

    def test_success_flag_accepts_supported_api_truthy_values(self):
        for value in (True, 1, "1", "true", "YES", "success", "OK"):
            self.assertTrue(_success_flag(value))
        for value in (False, 0, "0", "false", "", None):
            self.assertFalse(_success_flag(value))

    def test_persian_and_arabic_text_normalization_is_stable(self):
        self.assertEqual(_normalize_text("آفرچین ۱۲۳"), _normalize_text("آفرچین ۱۲۳"))
        self.assertTrue(_title_matches("فعال | پیشنهاد ویژه آفرچین", "پیشنهاد ویژه آفرچین"))

    def test_publish_button_finder_supports_input_submit_controls(self):
        page = Mock()
        collection = Mock()
        candidate = Mock()
        candidate.count.return_value = 1
        candidate.is_visible.return_value = True
        candidate.is_enabled.return_value = True
        collection.evaluate_all.return_value = [{
            "index": 0,
            "tag": "input",
            "text": "بارگذاری ویدیو",
            "disabled": False,
            "visible": True,
        }]
        collection.nth.return_value = candidate
        page.locator.return_value = collection

        self.assertIs(_find_publish_button(page), candidate)
        collection.nth.assert_called_once_with(0)

    def test_login_selector_skips_visible_but_disabled_submit_decoy(self):
        page = Mock()
        collection = Mock()
        disabled = Mock()
        enabled = Mock()
        collection.count.return_value = 2
        collection.nth.side_effect = [disabled, enabled]
        disabled.count.return_value = 1
        disabled.is_visible.return_value = True
        disabled.is_enabled.return_value = False
        enabled.count.return_value = 1
        enabled.is_visible.return_value = True
        enabled.is_enabled.return_value = True
        page.locator.return_value = collection

        self.assertIs(_visible_enabled_first(page, ["button[type='submit']"]), enabled)

    def test_login_captcha_field_is_detected_before_submit(self):
        page = Mock()
        collection = Mock()
        captcha = Mock()
        collection.first = captcha
        captcha.count.return_value = 1
        captcha.is_visible.return_value = True
        page.locator.return_value = collection

        self.assertIs(_find_login_captcha_field(page), captcha)

    def test_login_waits_for_vue_v_model_handlers_before_fill(self):
        page = Mock()
        _wait_for_filo_login_form_hydration(page)
        script = page.wait_for_function.call_args.args[0]
        self.assertIn("Object.getOwnPropertySymbols", script)
        self.assertIn("_assign", script)
        self.assertEqual(page.wait_for_function.call_args.kwargs["timeout"], 20_000)

    def test_login_check_requires_credentials_without_launching_browser(self):
        with self.assertRaises(FiloUploadError) as caught:
            verify_filo_login(env={})
        self.assertEqual(caught.exception.code, "filo_credentials_missing")
        self.assertFalse(caught.exception.submission_started)

    def test_missing_credentials_fail_before_browser_start(self):
        with self.assertRaises(FiloUploadError) as caught:
            upload_filo_video(Path("missing.mp4"), "پیشنهاد آفرچین", env={})
        self.assertEqual(caught.exception.code, "filo_credentials_missing")
        self.assertFalse(caught.exception.submission_started)

    def test_bad_video_path_fails_before_browser_start(self):
        with self.assertRaises(FiloUploadError) as caught:
            upload_filo_video(Path("missing.mp4"), "پیشنهاد آفرچین",
                              env={"FILO_USER": "user", "FILO_PASS": "pass"})
        self.assertEqual(caught.exception.code, "filo_video_file_invalid")
        self.assertFalse(caught.exception.submission_started)


    def test_audience_flags_are_forced_unchecked_and_verified(self):
        page = Mock()
        collection = Mock()
        kids = Mock()
        under18 = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0,
                "checked": True,
                "disabled": False,
                "visible": True,
                "labelTexts": ["محتوای مناسب کودکان"],
                "ariaLabel": "",
                "ancestorTexts": [],
                "labelIndex": 0,
            },
            {
                "index": 1,
                "checked": False,
                "disabled": False,
                "visible": True,
                "labelTexts": ["محتوای نامناسب برای افراد زیر ۱۸ سال"],
                "ariaLabel": "",
                "ancestorTexts": [],
                "labelIndex": 1,
            },
        ]
        collection.nth.side_effect = [kids, under18]
        kids.is_checked.side_effect = [True, False]
        kids.is_visible.return_value = True
        kids.is_enabled.return_value = True
        under18.is_checked.side_effect = [False, False]
        page.locator.return_value = collection

        result = _ensure_filo_audience_flags_disabled(page)

        self.assertEqual(result, {"kids": False, "under18": False})
        kids.uncheck.assert_called_once_with()
        under18.uncheck.assert_not_called()

    def test_audience_flags_use_stable_filo_ids_when_labels_are_not_associated(self):
        page = Mock()
        collection = Mock()
        kids = Mock()
        under18 = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0, "id": "madeForKids", "name": "", "checked": False,
                "disabled": False, "visible": False, "labelTexts": [],
                "ariaLabel": "", "ancestorTexts": [
                    "محتوای مناسب کودکان محتوای نامناسب برای افراد زیر ۱۸ سال"
                ], "labelIndex": -1,
            },
            {
                "index": 1, "id": "over18", "name": "", "checked": False,
                "disabled": False, "visible": False, "labelTexts": [],
                "ariaLabel": "", "ancestorTexts": [
                    "محتوای مناسب کودکان محتوای نامناسب برای افراد زیر ۱۸ سال"
                ], "labelIndex": -1,
            },
        ]
        collection.nth.side_effect = [kids, under18]
        kids.is_checked.return_value = False
        under18.is_checked.return_value = False
        page.locator.return_value = collection

        result = _ensure_filo_audience_flags_disabled(page)

        self.assertEqual(result, {"kids": False, "under18": False})
        collection.nth.assert_any_call(0)
        collection.nth.assert_any_call(1)

    def test_shared_ancestor_text_is_not_used_to_guess_audience_checkbox(self):
        page = Mock()
        collection = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0, "id": "other1", "name": "", "checked": False,
                "disabled": False, "visible": True, "labelTexts": [],
                "ariaLabel": "", "ancestorTexts": [
                    "محتوای مناسب کودکان محتوای نامناسب برای افراد زیر ۱۸ سال"
                ], "labelIndex": -1,
            },
            {
                "index": 1, "id": "other2", "name": "", "checked": False,
                "disabled": False, "visible": True, "labelTexts": [],
                "ariaLabel": "", "ancestorTexts": [
                    "محتوای مناسب کودکان محتوای نامناسب برای افراد زیر ۱۸ سال"
                ], "labelIndex": -1,
            },
        ]
        page.locator.return_value = collection

        result = _ensure_filo_audience_flags_disabled(page)

        self.assertEqual(result, {"kids": None, "under18": None})
        collection.nth.assert_not_called()
    def test_direct_checkbox_label_wins_over_shared_ancestor_text(self):
        page = Mock()
        collection = Mock()
        kids = Mock()
        under18 = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0, "checked": False, "disabled": False, "visible": True,
                "labelTexts": ["محتوای مناسب کودکان"], "ariaLabel": "",
                "ancestorTexts": ["محتوای مناسب کودکان محتوای نامناسب برای افراد زیر ۱۸ سال"],
                "labelIndex": 0,
            },
            {
                "index": 1, "checked": False, "disabled": False, "visible": True,
                "labelTexts": ["محتوای نامناسب برای افراد زیر ۱۸ سال"], "ariaLabel": "",
                "ancestorTexts": ["محتوای مناسب کودکان محتوای نامناسب برای افراد زیر ۱۸ سال"],
                "labelIndex": 1,
            },
        ]
        collection.nth.side_effect = [kids, under18]
        kids.is_checked.return_value = False
        under18.is_checked.return_value = False
        page.locator.return_value = collection

        result = _ensure_filo_audience_flags_disabled(page)

        self.assertEqual(result, {"kids": False, "under18": False})
        collection.nth.assert_any_call(0)
        collection.nth.assert_any_call(1)

    def test_audience_flag_missing_is_reported_without_blocking_other_flags(self):
        page = Mock()
        collection = Mock()
        kids = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0,
                "checked": False,
                "disabled": False,
                "visible": True,
                "labelTexts": ["محتوای مناسب کودکان"],
                "ariaLabel": "",
                "ancestorTexts": [],
                "labelIndex": 0,
            }
        ]
        collection.nth.return_value = kids
        kids.is_checked.return_value = False
        page.locator.return_value = collection

        result = _ensure_filo_audience_flags_disabled(page)

        self.assertEqual(result, {"kids": False, "under18": None})
        collection.nth.assert_called_once_with(0)
    def test_ambiguous_audience_flag_is_reported_without_blocking_under18_flag(self):
        page = Mock()
        collection = Mock()
        under18 = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0,
                "checked": False,
                "disabled": False,
                "visible": True,
                "labelTexts": ["محتوای مناسب کودکان"],
                "ariaLabel": "",
                "ancestorTexts": [],
                "labelIndex": 0,
            },
            {
                "index": 1,
                "checked": False,
                "disabled": False,
                "visible": True,
                "labelTexts": ["محتوای مناسب کودکان"],
                "ariaLabel": "",
                "ancestorTexts": [],
                "labelIndex": 1,
            },
            {
                "index": 2,
                "checked": False,
                "disabled": False,
                "visible": True,
                "labelTexts": ["محتوای نامناسب برای افراد زیر ۱۸ سال"],
                "ariaLabel": "",
                "ancestorTexts": [],
                "labelIndex": 2,
            },
        ]
        collection.nth.return_value = under18
        under18.is_checked.return_value = False
        page.locator.return_value = collection

        result = _ensure_filo_audience_flags_disabled(page)

        self.assertEqual(result, {"kids": None, "under18": False})
        collection.nth.assert_called_once_with(2)
    def test_audience_flag_that_remains_checked_is_reported_without_blocking_submit_stage(self):
        page = Mock()
        collection = Mock()
        kids = Mock()
        under18 = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0,
                "checked": True,
                "disabled": False,
                "visible": True,
                "labelTexts": ["محتوای مناسب کودکان"],
                "ariaLabel": "",
                "ancestorTexts": [],
                "labelIndex": 0,
            },
            {
                "index": 1,
                "checked": False,
                "disabled": False,
                "visible": True,
                "labelTexts": ["محتوای نامناسب برای افراد زیر ۱۸ سال"],
                "ariaLabel": "",
                "ancestorTexts": [],
                "labelIndex": 1,
            },
        ]
        collection.nth.side_effect = [kids, under18]
        kids.is_checked.side_effect = [True, True]
        kids.is_visible.return_value = True
        kids.is_enabled.return_value = True
        under18.is_checked.return_value = False
        page.locator.return_value = collection

        result = _ensure_filo_audience_flags_disabled(page)

        self.assertEqual(result, {"kids": None, "under18": False})
        kids.uncheck.assert_called_once_with()
    def test_offerchin_original_ownership_flag_is_checked_and_verified(self):
        page = Mock()
        collection = Mock()
        checkbox = Mock()
        collection.evaluate_all.return_value = [{
            "index": 0,
            "disabled": False,
            "labelTexts": ["تولید ویدئو توسط خودم"],
            "ariaLabel": "",
            "ancestorTexts": [],
            "labelIndex": 0,
        }]
        collection.nth.return_value = checkbox
        checkbox.is_checked.side_effect = [False, True]
        checkbox.is_visible.return_value = True
        checkbox.is_enabled.return_value = True
        page.locator.return_value = collection

        self.assertTrue(_ensure_filo_original_ownership_flag_enabled(page))
        checkbox.check.assert_called_once_with()

    def test_offerchin_original_ownership_flag_ambiguous_fails_closed(self):
        page = Mock()
        collection = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0, "disabled": False,
                "labelTexts": ["تولید ویدئو توسط خودم"], "ariaLabel": "",
                "ancestorTexts": [], "labelIndex": 0,
            },
            {
                "index": 1, "disabled": False,
                "labelTexts": ["تولید ویدئو توسط خودم"], "ariaLabel": "",
                "ancestorTexts": [], "labelIndex": 1,
            },
        ]
        page.locator.return_value = collection

        with self.assertRaises(FiloUploadError) as caught:
            _ensure_filo_original_ownership_flag_enabled(page)

        self.assertEqual(caught.exception.code, "filo_flag_made_by_me_not_unique")
        collection.nth.assert_not_called()

    def test_offerchin_original_ownership_uses_stable_id_when_label_is_unassociated(self):
        page = Mock()
        collection = Mock()
        checkbox = Mock()
        collection.evaluate_all.return_value = [{
            "index": 2, "id": "isMadeByMe", "name": "", "value": "true",
            "checked": False, "visible": True, "labelVisible": False,
            "disabled": False, "labelTexts": [], "ariaLabel": "", "labelIndex": -1,
        }]
        collection.nth.return_value = checkbox
        checkbox.is_checked.side_effect = [False, True]
        checkbox.is_visible.return_value = True
        checkbox.is_enabled.return_value = True
        page.locator.return_value = collection

        self.assertTrue(_ensure_filo_original_ownership_flag_enabled(page))
        collection.nth.assert_called_once_with(2)
        checkbox.check.assert_called_once_with()

    def test_offerchin_original_ownership_prefers_single_visible_duplicate(self):
        page = Mock()
        collection = Mock()
        checkbox = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0, "id": "desktop-copy", "name": "", "value": "true",
                "checked": False, "visible": False, "labelVisible": False,
                "disabled": False, "labelTexts": ["تولید ویدئو توسط خودم"],
                "ariaLabel": "", "labelIndex": 0,
            },
            {
                "index": 1, "id": "mobile-copy", "name": "", "value": "true",
                "checked": False, "visible": True, "labelVisible": True,
                "disabled": False, "labelTexts": ["تولید ویدئو توسط خودم"],
                "ariaLabel": "", "labelIndex": 1,
            },
        ]
        collection.nth.return_value = checkbox
        checkbox.is_checked.side_effect = [False, True]
        checkbox.is_visible.return_value = True
        checkbox.is_enabled.return_value = True
        page.locator.return_value = collection

        self.assertTrue(_ensure_filo_original_ownership_flag_enabled(page))
        collection.nth.assert_called_once_with(1)
        checkbox.check.assert_called_once_with()

    def test_offerchin_original_ownership_never_matches_shared_ancestor_text(self):
        page = Mock()
        collection = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0, "id": "unrelated-a", "name": "", "value": "",
                "checked": False, "visible": True, "labelVisible": False,
                "disabled": False, "labelTexts": [], "ariaLabel": "",
                "ancestorTexts": ["تولید ویدئو توسط خودم"], "labelIndex": -1,
            },
            {
                "index": 1, "id": "unrelated-b", "name": "", "value": "",
                "checked": False, "visible": True, "labelVisible": False,
                "disabled": False, "labelTexts": [], "ariaLabel": "",
                "ancestorTexts": ["تولید ویدئو توسط خودم"], "labelIndex": -1,
            },
        ]
        page.locator.return_value = collection

        with self.assertRaises(FiloUploadError) as caught:
            _ensure_filo_original_ownership_flag_enabled(page)

        self.assertEqual(caught.exception.code, "filo_flag_made_by_me_not_unique")
        collection.nth.assert_not_called()

    def test_offerchin_original_ownership_flag_reader_reports_checked_state(self):
        page = Mock()
        collection = Mock()
        checkbox = Mock()
        collection.evaluate_all.return_value = [{
            "index": 0,
            "disabled": False,
            "labelTexts": ["تولید ویدئو توسط خودم"],
            "ariaLabel": "",
            "ancestorTexts": [],
            "labelIndex": 0,
        }]
        collection.nth.return_value = checkbox
        checkbox.is_checked.return_value = True
        page.locator.return_value = collection

        self.assertTrue(_read_filo_original_ownership_flag(page))


    def test_offerchin_download_and_republish_flags_are_enabled(self):
        page = Mock()
        with patch("filo_uploader._set_filo_checkbox_state", return_value=True) as setter:
            self.assertTrue(_ensure_filo_downloads_enabled(page))
            setter.assert_called_once_with(
                page, "downloads",
                ("اجازه بارگیری ویدیو", "اجازه‌ی بارگیری ویدیو", "اجازه بارگیری ویدئو",
                 "اجازه دانلود ویدیو", "اجازه دانلود ویدئو"),
                desired_checked=True,
            )
            setter.reset_mock()
            self.assertTrue(_ensure_filo_republish_revenue_enabled(page))
            setter.assert_called_once_with(
                page, "can_republish",
                ("این ویدیو می‌تونه توسط بقیه مجدد منتشر بشه",
                 "این ویدئو می‌تواند توسط دیگران بازنشر شود",
                 "بازنشر توسط دیگران",
                 "بخشی از درآمد حاصل از ویدیوی جدید برای من"),
                desired_checked=True,
            )


    def test_offerchin_comments_flag_is_checked_and_verified(self):
        page = Mock()
        locator = Mock()
        checkbox = Mock()
        locator.count.return_value = 1
        locator.first = checkbox
        checkbox.is_checked.side_effect = [False, True]
        checkbox.is_visible.return_value = True
        checkbox.is_enabled.return_value = True
        page.locator.return_value = locator

        self.assertTrue(_ensure_filo_comments_enabled(page))
        checkbox.check.assert_called_once_with()

    def test_offerchin_comments_flag_ambiguous_fails_closed(self):
        page = Mock()
        locator = Mock()
        locator.count.return_value = 2
        page.locator.return_value = locator

        with self.assertRaises(FiloUploadError) as caught:
            _ensure_filo_comments_enabled(page)

        self.assertEqual(caught.exception.code, "filo_flag_comments_not_unique")



    def test_audience_flags_accept_the_exact_requested_filo_labels(self):
        page = Mock()
        collection = Mock()
        kids = Mock()
        under18 = Mock()
        collection.evaluate_all.return_value = [
            {
                "index": 0, "id": "madeForKids", "name": "", "checked": False,
                "disabled": False, "visible": True,
                "labelTexts": ["ویدئوی اختصاصی برای کودکان"],
                "ariaLabel": "", "labelIndex": 0,
            },
            {
                "index": 1, "id": "over18", "name": "", "checked": False,
                "disabled": False, "visible": True,
                "labelTexts": ["عدم نمایش ویدیو به افراد زیر 18 سال"],
                "ariaLabel": "", "labelIndex": 1,
            },
        ]
        collection.nth.side_effect = [kids, under18]
        kids.is_checked.return_value = False
        under18.is_checked.return_value = False
        page.locator.return_value = collection

        result = _ensure_filo_audience_flags_disabled(page)

        self.assertEqual(result, {"kids": False, "under18": False})
        collection.nth.assert_any_call(0)
        collection.nth.assert_any_call(1)

    def test_checkbox_control_failures_never_block_publish_stage(self):
        audience_result = {"kids": None, "under18": False}
        with patch(
            "filo_uploader._ensure_filo_audience_flags_disabled",
            return_value=audience_result,
        ), patch(
            "filo_uploader._ensure_filo_original_ownership_flag_enabled",
            side_effect=FiloUploadError("filo_flag_made_by_me_not_unique"),
        ), patch(
            "filo_uploader._ensure_filo_comments_enabled",
            side_effect=FiloUploadError("filo_flag_comments_not_unique"),
        ) as comments_setter, patch(
            "filo_uploader._ensure_filo_downloads_enabled",
            side_effect=FiloUploadError("filo_flag_downloads_not_unique"),
        ), patch(
            "filo_uploader._ensure_filo_republish_revenue_enabled",
            side_effect=FiloUploadError("filo_flag_can_republish_not_unique"),
        ):
            result = _apply_filo_form_flags_best_effort(Mock())

        self.assertEqual(result, {
            "kids": None,
            "under18": False,
            "made_by_me": None,
            "comments": None,
            "downloads": None,
            "can_republish": None,
        })
        comments_setter.assert_called_once()


    def test_strict_flag_gate_requires_all_requested_flags(self):
        with patch(
            "filo_uploader._ensure_filo_audience_flags_disabled",
            return_value={"kids": False, "under18": False},
        ), patch(
            "filo_uploader._ensure_filo_original_ownership_flag_enabled",
            return_value=True,
        ), patch(
            "filo_uploader._ensure_filo_comments_enabled",
            return_value=True,
        ), patch(
            "filo_uploader._ensure_filo_downloads_enabled",
            return_value=True,
        ), patch(
            "filo_uploader._ensure_filo_republish_revenue_enabled",
            return_value=True,
        ):
            result = _apply_filo_form_flags_strict(Mock())

        self.assertEqual(result, {
            "kids": False,
            "under18": False,
            "made_by_me": True,
            "comments": True,
            "downloads": True,
            "can_republish": True,
        })

    def test_strict_flag_gate_blocks_submit_when_any_flag_is_unverified(self):
        with patch(
            "filo_uploader._ensure_filo_audience_flags_disabled",
            return_value={"kids": None, "under18": False},
        ), patch(
            "filo_uploader._ensure_filo_original_ownership_flag_enabled",
            return_value=True,
        ), patch(
            "filo_uploader._ensure_filo_comments_enabled",
            return_value=True,
        ), patch(
            "filo_uploader._ensure_filo_downloads_enabled",
            return_value=True,
        ), patch(
            "filo_uploader._ensure_filo_republish_revenue_enabled",
            return_value=True,
        ):
            with self.assertRaises(FiloUploadError) as caught:
                _apply_filo_form_flags_strict(Mock())

        self.assertTrue(caught.exception.code.startswith("filo_form_flags_unverified"))


    def test_card_dispatch_is_separate_and_allowlisted(self):
        class FakeResponse:
            status = 204
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        calls = []
        def opener(request, timeout):
            calls.append((request, timeout))
            return FakeResponse()

        result = dispatch_filo_card_workflow(
            "Abc_123",
            env={"GITHUB_REPOSITORY": "Mehran0960/ai_news_bot", "GITHUB_TOKEN": "token"},
            opener=opener,
        )
        self.assertEqual(result["status"], "dispatched")
        self.assertEqual(result["http_status"], 204)
        self.assertEqual(len(calls), 1)
        request, timeout = calls[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer token")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["ref"], "main")
        self.assertEqual(payload["inputs"]["mode"], "apply_auto")
        self.assertEqual(payload["inputs"]["video_code"], "Abc_123")

        invalid = dispatch_filo_card_workflow(
            "Abc_123",
            env={"GITHUB_REPOSITORY": "Mehran0960/other", "GITHUB_TOKEN": "token"},
            opener=lambda *_args, **_kwargs: self.fail("must not dispatch"),
        )
        self.assertEqual(invalid["reason"], "repository_not_allowlisted")
        no_token = dispatch_filo_card_workflow(
            "Abc_123",
            env={"GITHUB_REPOSITORY": "Mehran0960/ai_news_bot"},
            opener=lambda *_args, **_kwargs: self.fail("must not dispatch"),
        )
        self.assertEqual(no_token["reason"], "github_token_missing")


if __name__ == "__main__":
    unittest.main()
