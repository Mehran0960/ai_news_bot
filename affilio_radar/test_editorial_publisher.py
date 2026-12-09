import unittest
import json
import re
from unittest.mock import patch
import os
import tempfile
import threading
from pathlib import Path
from datetime import datetime, timedelta, timezone
from io import BytesIO
from PIL import Image

from editorial_publisher import (
    _finalize_if_terminal,
    _handle_channel_destination,
    _deliver_channels_concurrently,
    _hydrate_confirmed_editorial_receipts,
    _rehydrate_orphaned_editorial_entries,
    _editorial_photo_delivery_started,
    _pending_product_video_exists,
    _record_failure,
    _selected_channel_destinations,
    _channel_spacing_guard_applies,
    _selected_video_destinations,
    _format_message,
    _public_editorial_payload,
    _send_bot_photo,
    _video_description,
    _load_bank,
    queue_editorial_if_due,
    run_editorial_publisher,
)
from editorial_video import render_editorial_poster, render_editorial_video
import affilio_radar as radar
from publisher import editorial_fifo_lock_entry
from platform_registry import PLATFORM_NAMES
from publication_policy import channel_post_interval_seconds, MIN_CHANNEL_POST_INTERVAL_SECONDS

NOW = datetime(2026, 11, 12, 18, 0, tzinfo=timezone.utc)


def editorial_item(editorial_id="test-guide", topic="purchase-planning"):
    return {
        "editorial_id": editorial_id,
        "title": "راهنمای کوتاه خرید آگاهانه",
        "body": "پیش از انتخاب، نیاز، هزینه نهایی، مشخصات و شرایط بازگشت را بررسی کن.",
        "topic": topic,
        "sources": [{"source_id": "s1", "title": "منبع رسمی راهنمای خرید", "url": "https://consumer.ftc.gov/articles/online-shopping"}],
        "claims": [{"text": "هزینه‌های جانبی را بررسی کن", "source_ids": ["s1"]}],
        "reviewed_at": (NOW - timedelta(days=1)).isoformat(),
        "review_due_at": (NOW + timedelta(days=30)).isoformat(),
    }


def add_confirmed_product_posts(state, count=7, *, published_at=None):
    published = state.setdefault("published", {})
    stamp = (published_at or (NOW - timedelta(hours=1))).timestamp()
    existing = sum(
        1 for key in published
        if isinstance(key, str) and re.fullmatch(r"dkp-\d{1,12}", key)
    )
    for index in range(count):
        product_id = f"dkp-{900000 + existing + index + 1}"
        published[product_id] = {
            "content_type": "product",
            "ts": stamp + index,
            "delivery_status": {"telegram": "sent", "bale": "sent"},
        }
    return state


class EditorialPublisherTests(unittest.TestCase):
    def test_editorial_photo_destinations_send_concurrently_and_merge_receipts(self):
        content_id = "editorial:parallel-photo-test"
        item = editorial_item("parallel-photo-test", "delivery")
        platforms = {
            name: {"status": "pending", "attempts": 0}
            for name in ("telegram", "bale", "rubika", "eitaa")
        }
        entry = {
            "content_id": content_id,
            "sequence_number": 42,
            "status": "queued",
            "scheduled_at": NOW.isoformat(),
            "delivery_started_at": NOW.isoformat(),
            "payload": item,
            "platforms": platforms,
        }
        state = {
            "editorial_delivery_queue": {content_id: entry},
            "editorial_delivery_history": [],
            "editorial_content_ledger": [],
            "content_delivery_queue": {},
            "last_channel_published_at": (NOW - timedelta(hours=1)).isoformat(),
        }
        barrier = threading.Barrier(4)

        def receipt(destination, *args, **kwargs):
            barrier.wait(timeout=4)
            return {"message_id": f"{destination}-receipt"}

        with patch("editorial_publisher._destination_ready", return_value=(True, "")), \
             patch("editorial_publisher._send_bot_photo", side_effect=lambda destination, *a, **kw: receipt(destination)), \
             patch("editorial_publisher._send_rubika_image", side_effect=lambda *a, **kw: receipt("rubika")), \
             patch("editorial_publisher._send_eitaa_image", side_effect=lambda *a, **kw: receipt("eitaa")), \
             patch("editorial_publisher.reflow_product_queue_after_delivery"), \
             patch("editorial_publisher._save") as save:
            updated = _deliver_channels_concurrently(
                state,
                entry,
                b"poster-bytes",
                ("telegram", "bale", "rubika", "eitaa"),
                NOW,
            )

        save.assert_not_called()
        for destination in ("telegram", "bale", "rubika", "eitaa"):
            self.assertEqual(updated["platforms"][destination]["status"], "sent")
            self.assertEqual(
                updated["platforms"][destination]["message_id"],
                f"{destination}-receipt",
            )
        history = state.get("editorial_delivery_history") or []
        self.assertEqual(len(history), 1)
        for destination in ("telegram", "bale", "rubika", "eitaa"):
            self.assertEqual(history[0]["destinations"][destination]["status"], "sent")

    def test_photo_worker_can_select_exactly_one_destination(self):
        for destination in ("telegram", "bale", "rubika", "eitaa"):
            with patch.dict(os.environ, {"OFFERCHIN_EDITORIAL_CHANNEL_DESTINATION": destination}, clear=True):
                self.assertEqual(_selected_channel_destinations(), (destination,))
        with patch.dict(os.environ, {"OFFERCHIN_EDITORIAL_CHANNEL_DESTINATION": "youtube"}, clear=True):
            with self.assertRaisesRegex(ValueError, "unsupported_editorial_channel_destination"):
                _selected_channel_destinations()

    def test_existing_editorial_delivery_bypasses_new_post_spacing_guard(self):
        state = {
            "editorial_delivery_queue": {
                "editorial:retry": {
                    "content_id": "editorial:retry",
                    "sequence_number": 12,
                    "status": "partial",
                    "platforms": {"telegram": {"status": "sent"}, "bale": {"status": "retry"}},
                }
            }
        }
        self.assertFalse(_channel_spacing_guard_applies(state))
        self.assertTrue(_channel_spacing_guard_applies({"editorial_delivery_queue": {}}))

    def test_video_worker_can_select_exactly_one_destination(self):
        for destination in ("youtube", "aparat", "filo"):
            with patch.dict(os.environ, {"OFFERCHIN_EDITORIAL_VIDEO_DESTINATION": destination}, clear=True):
                self.assertEqual(_selected_video_destinations(), (destination,))
        with patch.dict(os.environ, {"OFFERCHIN_EDITORIAL_VIDEO_DESTINATION": "telegram"}, clear=True):
            with self.assertRaisesRegex(ValueError, "unsupported_editorial_video_destination"):
                _selected_video_destinations()

    def test_product_video_fifo_is_scoped_to_selected_destination(self):
        state = {
            "published": {
                "dkp-1": {
                    "video_generation_status": "generated",
                    "youtube_upload_status": "retry",
                    "aparat_upload_status": "uploaded",
                    "filo_upload_status": "published",
                }
            }
        }
        self.assertTrue(_pending_product_video_exists(state, {"youtube"}))
        self.assertFalse(_pending_product_video_exists(state, {"aparat"}))
        self.assertFalse(_pending_product_video_exists(state, {"filo"}))

    def test_confirmed_receipts_are_restored_before_a_stale_queue_can_resend(self):
        item = editorial_item("delivery-guide", "delivery")
        from editorial_content import editorial_content_fingerprint
        state = {
            "editorial_delivery_history": [{
                "editorial_id": "delivery-guide",
                "content_fingerprint": editorial_content_fingerprint(item),
                "destinations": {
                    "telegram": {"status": "sent", "message_id": "tg-101"},
                    "bale": {"status": "sent", "message_id": "ba-101"},
                    "filo": {"status": "manual_review", "last_error": "awaiting_approval"},
                },
            }]
        }
        entry = {"content_id": "editorial:delivery-guide", "payload": item, "platforms": {
            "telegram": {"status": "pending"}, "bale": {"status": "pending"},
            "filo": {"status": "pending"}, "youtube": {"status": "pending"},
        }}
        restored = _hydrate_confirmed_editorial_receipts(state, entry)
        self.assertEqual(restored, 3)
        self.assertEqual(entry["platforms"]["telegram"]["message_id"], "tg-101")
        self.assertEqual(entry["platforms"]["bale"]["message_id"], "ba-101")
        self.assertEqual(entry["platforms"]["filo"]["status"], "manual_review")
        self.assertEqual(entry["platforms"]["youtube"]["status"], "pending")

    def test_recent_orphaned_editorial_rehydrates_video_queue_without_replaying_photo_receipts(self):
        item = editorial_item("orphan-guide", "delivery")
        item["content_id"] = "editorial:orphan-guide"
        published_at = NOW - timedelta(minutes=20)
        state = {
            "editorial_delivery_queue": {},
            "editorial_delivery_attempts": [],
            "editorial_delivery_history": [{
                "content_id": "editorial:orphan-guide",
                "editorial_id": "orphan-guide",
                "sequence_number": 1554,
                "related_product_id": "dkp-5741395",
                "published_at": published_at.isoformat(),
                "content_fingerprint": __import__("editorial_content").editorial_content_fingerprint(item),
                "destinations": {
                    "telegram": {"status": "sent", "message_id": "tg-1554", "attempts": 1},
                    "bale": {"status": "sent", "message_id": "ba-1554", "attempts": 1},
                    "rubika": {"status": "sent", "message_id": "rb-1554", "attempts": 1},
                    "eitaa": {"status": "not_connected", "attempts": 0},
                    "youtube": {"status": "pending", "attempts": 0},
                    "aparat": {"status": "pending", "attempts": 0},
                    "filo": {"status": "pending", "attempts": 0},
                },
            }],
        }
        recovered = _rehydrate_orphaned_editorial_entries(
            state, [item], now=NOW
        )
        self.assertEqual(recovered, 1)
        entry = state["editorial_delivery_queue"]["editorial:orphan-guide"]
        self.assertTrue(_editorial_photo_delivery_started(entry))
        self.assertEqual(entry["platforms"]["telegram"]["message_id"], "tg-1554")
        self.assertEqual(entry["platforms"]["bale"]["message_id"], "ba-1554")
        self.assertEqual(entry["platforms"]["youtube"]["status"], "pending")
        self.assertEqual(entry["payload"]["sequence_number"], 1554)
        # The previously posted event remains resumable after its product slot vanished.
        self.assertIs(
            queue_editorial_if_due(state, [item], now=NOW + timedelta(minutes=40)),
            entry,
        )
        projection = radar.build_video_upload_dispatch_state(
            state, now=NOW + timedelta(minutes=40)
        )
        self.assertEqual(len(projection["editorial_video_queue"]), 1)
        self.assertEqual(
            set(projection["editorial_video_queue"][0]["platforms"]),
            {"youtube", "aparat", "filo"},
        )
        self.assertEqual(projection["editorial_channel_queue"], [])

    def test_orphaned_editorial_recovery_skips_stale_or_terminal_events(self):
        item = editorial_item("old-guide", "delivery")
        item["content_id"] = "editorial:old-guide"
        row = {
            "content_id": "editorial:old-guide",
            "editorial_id": "old-guide",
            "sequence_number": 90,
            "published_at": (NOW - timedelta(hours=25)).isoformat(),
            "destinations": {
                "telegram": {"status": "sent"},
                "youtube": {"status": "pending"},
            },
        }
        stale_state = {"editorial_delivery_history": [row], "editorial_delivery_queue": {}}
        self.assertEqual(
            _rehydrate_orphaned_editorial_entries(stale_state, [item], now=NOW), 0
        )
        row["published_at"] = NOW.isoformat()
        terminal_state = {
            "editorial_delivery_history": [row],
            "editorial_delivery_queue": {},
            "editorial_delivery_attempts": [{
                "content_id": "editorial:old-guide",
                "sequence_number": 90,
                "status": "completed",
            }],
        }
        self.assertEqual(
            _rehydrate_orphaned_editorial_entries(terminal_state, [item], now=NOW), 0
        )

    def test_load_bank_merges_manually_approved_source_items(self):
        base = editorial_item(editorial_id="base-guide", topic="purchase-planning")
        approved = editorial_item(editorial_id="digikala-delivery", topic="delivery")
        approved["priority"] = "high"
        approved["sources"] = [{
            "source_id": "digikala-mag-delivery",
            "publisher": "دیجی‌کالا مگ",
            "title": "راهنمای زمان تحویل",
            "url": "https://www.digikala.com/mag/digikala-delivery-time/",
        }]
        approved["claims"] = [{
            "text": "بازه تحویل هر سفارش را در صفحه سفارش بررسی کن",
            "source_ids": ["digikala-mag-delivery"],
        }]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bank_path = root / "editorial_bank.json"
            approved_path = root / "editorial_approved_items.json"
            bank_path.write_text(json.dumps([base], ensure_ascii=False), encoding="utf-8")
            approved_path.write_text(json.dumps([approved], ensure_ascii=False), encoding="utf-8")
            with patch("editorial_publisher.EDITORIAL_BANK", bank_path), patch(
                "editorial_publisher.EDITORIAL_APPROVED_ITEMS", approved_path
            ):
                loaded = _load_bank()

        self.assertEqual({item["editorial_id"] for item in loaded}, {"base-guide", "digikala-delivery"})
        chosen = __import__("editorial_content").select_editorial_fallback(
            loaded, {}, now=NOW, related_product={}
        )
        self.assertEqual(chosen["editorial_id"], "digikala-delivery")
        self.assertEqual(chosen["sources"][0]["publisher"], "دیجی‌کالا مگ")

    def test_editorial_fifo_lock_is_disabled_by_default(self):
        state = {
            "editorial_delivery_queue": {
                "editorial:test": {
                    "content_id": "editorial:test", "sequence_number": 4, "status": "partial",
                    "platforms": {
                        "telegram": {"status": "pending"},
                        "bale": {"status": "pending"},
                        "youtube": {"status": "pending"},
                    },
                }
            }
        }
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(editorial_fifo_lock_entry(state))

    def test_editorial_never_locks_or_delays_a_product(self):
        state = {
            "editorial_delivery_queue": {
                "editorial:test": {
                    "content_id": "editorial:test", "sequence_number": 4, "status": "partial",
                    "platforms": {
                        "telegram": {"status": "pending"},
                        "bale": {"status": "pending"},
                        "youtube": {"status": "pending"},
                    },
                }
            },
            "content_delivery_queue": {
                "dkp-product": {"content_type": "product", "status": "queued",
                    "scheduled_at": (NOW + timedelta(seconds=1)).isoformat()}
            }
        }
        with patch.dict(os.environ, {"OFFERCHIN_EDITORIAL_PUBLISH_ENABLED": "true"}, clear=True):
            self.assertIsNone(editorial_fifo_lock_entry(state))

    def test_editorial_lock_releases_after_core_photo_channels_are_terminal(self):
        state = {
            "editorial_delivery_queue": {
                "editorial:test": {
                    "content_id": "editorial:test",
                    "sequence_number": 4,
                    "status": "partial",
                    "platforms": {
                        "telegram": {"status": "sent"},
                        "bale": {"status": "sent"},
                        "youtube": {"status": "pending"},
                        "aparat": {"status": "retry"},
                        "filo": {"status": "pending"},
                    },
                }
            }
        }
        with patch.dict(os.environ, {"OFFERCHIN_EDITORIAL_PUBLISH_ENABLED": "true"}, clear=True):
            self.assertIsNone(editorial_fifo_lock_entry(state))

    def test_editorial_photo_retry_does_not_block_due_product_slot(self):
        state = {
            "editorial_delivery_queue": {
                "editorial:test": {
                    "content_id": "editorial:test",
                    "sequence_number": 4,
                    "status": "partial",
                    "platforms": {
                        "telegram": {"status": "sent"},
                        "bale": {"status": "pending"},
                        "youtube": {"status": "uploaded"},
                        "aparat": {"status": "uploaded"},
                        "filo": {"status": "uploaded"},
                    },
                }
            },
            "content_delivery_queue": {
                "dkp-product": {"content_type": "product", "status": "queued",
                    "scheduled_at": NOW.isoformat()}
            }
        }
        self.assertIsNone(editorial_fifo_lock_entry(state))

    def test_editorial_never_publishes_without_a_selected_product_slot(self):
        state = {
            "publication_sequence_counter": 12,
            "last_channel_published_at": (NOW - timedelta(days=10)).isoformat(),
        }
        entry = queue_editorial_if_due(state, [editorial_item()], now=NOW)
        self.assertIsNone(entry)
        self.assertFalse(state.get("editorial_delivery_queue"))
        self.assertEqual(state["publication_sequence_counter"], 12)

    def test_removed_or_unrelated_active_queue_item_is_cancelled_before_a_new_relevant_item_is_queued(self):
        stale = editorial_item("app-permissions", "privacy-and-security")
        current = editorial_item("device-guide", "device-compatibility")
        product_at = NOW + timedelta(hours=2)
        state = {
            "last_channel_published_at": (NOW - timedelta(minutes=20)).isoformat(),
            "content_delivery_queue": {
                "dkp-next": {
                    "content_type": "product",
                    "status": "queued",
                    "scheduled_at": product_at.isoformat(),
                    "payload": {
                        "product_id": "dkp-next",
                        "title": "گوشی هوشمند",
                        "offerchin_four_factor": {"generality_group": "mobile_productivity"},
                    },
                    "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
                }
            },
            "editorial_delivery_queue": {
                "editorial:app-permissions": {
                    "content_id": "editorial:app-permissions",
                    "content_type": "editorial",
                    "related_product_id": "dkp-next",
                    "status": "queued",
                    "scheduled_at": (NOW + timedelta(minutes=20)).isoformat(),
                    "payload": {
                        **stale,
                        "content_type": "editorial",
                        "content_id": "editorial:app-permissions",
                    },
                    "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
                }
            },
        }
        add_confirmed_product_posts(state)
        entry = queue_editorial_if_due(state, [current], now=NOW)
        self.assertEqual(entry["content_id"], "editorial:device-guide")
        self.assertNotIn("editorial:app-permissions", state["editorial_delivery_queue"])
        self.assertEqual(entry["payload"]["topic"], "device-compatibility")

    def test_editorial_requires_seven_new_product_posts_after_the_last_editorial(self):
        item = editorial_item()
        product_at = NOW + timedelta(hours=2)
        state = {
            "last_channel_published_at": NOW.isoformat(),
            "content_delivery_queue": {
                "dkp-next": {
                    "content_type": "product",
                    "status": "queued",
                    "scheduled_at": product_at.isoformat(),
                    "payload": {"product_id": "dkp-next", "title": "گوشی هوشمند"},
                    "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
                }
            },
            "editorial_delivery_history": [{
                "content_id": "editorial:old",
                "published_at": (NOW - timedelta(hours=2)).isoformat(),
                "destinations": {"telegram": {"status": "sent"}, "bale": {"status": "sent"}},
            }],
        }
        add_confirmed_product_posts(state, count=6, published_at=NOW - timedelta(hours=1))
        self.assertIsNone(queue_editorial_if_due(state, [item], now=NOW))
        add_confirmed_product_posts(state, count=1, published_at=NOW - timedelta(minutes=30))
        entry = queue_editorial_if_due(state, [item], now=NOW)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["content_id"], "editorial:test-guide")

    def test_editorial_fallback_obeys_shared_daily_channel_post_cap(self):
        state = {}
        with patch("editorial_publisher._pending_product_video_exists", return_value=False), \
             patch("editorial_publisher.radar.daily_channel_posts_count", return_value=72), \
             patch("editorial_publisher.radar.MAX_DAILY_CHANNEL_POSTS", 72):
            self.assertIsNone(queue_editorial_if_due(state, [editorial_item()], now=NOW))
        self.assertFalse(state.get("editorial_delivery_queue"))

    def test_editorial_uses_a_stable_shared_31_to_47_minute_slot(self):
        product_at = NOW + timedelta(hours=2)
        state = {
            "last_channel_published_at": (NOW - timedelta(minutes=20)).isoformat(),
            "content_delivery_queue": {
                "dkp-next": {
                    "content_type": "product",
                    "status": "queued",
                    "scheduled_at": product_at.isoformat(),
                    "payload": {"product_id": "dkp-next", "title": "گوشی هوشمند"},
                    "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
                }
            },
        }
        add_confirmed_product_posts(state)
        entry = queue_editorial_if_due(state, [editorial_item()], now=NOW)
        self.assertIsNotNone(entry)
        expected_editorial_at = NOW - timedelta(minutes=20) + timedelta(
            seconds=channel_post_interval_seconds("editorial:test-guide:dkp-next")
        )
        self.assertEqual(datetime.fromisoformat(entry["scheduled_at"]), expected_editorial_at)
        self.assertGreaterEqual(
            (product_at - expected_editorial_at).total_seconds(),
            MIN_CHANNEL_POST_INTERVAL_SECONDS,
        )

    def test_short_product_gap_is_reserved_for_an_editorial_without_bursting(self):
        product_at = NOW + timedelta(minutes=2)
        state = {
            "last_channel_published_at": NOW.isoformat(),
            "content_delivery_queue": {
                "dkp-short-gap": {
                    "content_type": "product",
                    "status": "queued",
                    "scheduled_at": product_at.isoformat(),
                    "payload": {"product_id": "dkp-short-gap", "title": "گوشی موبایل"},
                    "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
                }
            },
        }
        add_confirmed_product_posts(state)
        entry = queue_editorial_if_due(state, [editorial_item()], now=NOW)
        self.assertIsNotNone(entry)
        editorial_at = datetime.fromisoformat(entry["scheduled_at"])
        reserved_product_at = datetime.fromisoformat(
            state["content_delivery_queue"]["dkp-short-gap"]["scheduled_at"]
        )
        self.assertGreaterEqual(
            (editorial_at - NOW).total_seconds(),
            MIN_CHANNEL_POST_INTERVAL_SECONDS,
        )
        self.assertGreaterEqual(
            (reserved_product_at - editorial_at).total_seconds(),
            MIN_CHANNEL_POST_INTERVAL_SECONDS,
        )

    def test_late_wakeup_reserves_a_future_editorial_and_next_product_gap(self):
        product_at = NOW + timedelta(minutes=2)
        state = {
            "last_channel_published_at": (NOW - timedelta(minutes=2)).isoformat(),
            "content_delivery_queue": {
                "dkp-late-wakeup": {
                    "content_type": "product",
                    "status": "queued",
                    "scheduled_at": product_at.isoformat(),
                    "payload": {"product_id": "dkp-late-wakeup", "title": "گوشی موبایل"},
                    "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
                }
            },
        }
        add_confirmed_product_posts(state)
        entry = queue_editorial_if_due(state, [editorial_item()], now=NOW)
        self.assertIsNotNone(entry)
        editorial_at = datetime.fromisoformat(entry["scheduled_at"])
        last_channel_at = datetime.fromisoformat(state["last_channel_published_at"])
        self.assertGreaterEqual(
            editorial_at - last_channel_at,
            timedelta(seconds=MIN_CHANNEL_POST_INTERVAL_SECONDS),
        )
        self.assertGreaterEqual(
            datetime.fromisoformat(state["content_delivery_queue"]["dkp-late-wakeup"]["scheduled_at"]),
            datetime.fromisoformat(entry["scheduled_at"]) + timedelta(
                seconds=MIN_CHANNEL_POST_INTERVAL_SECONDS
            ),
        )

    def test_editorial_slot_reserves_scheduler_and_delivery_runway(self):
        product_at = NOW + timedelta(seconds=75)
        state = {
            "last_channel_published_at": NOW.isoformat(),
            "content_delivery_queue": {
                "dkp-no-runway": {
                    "content_type": "product",
                    "status": "queued",
                    "scheduled_at": product_at.isoformat(),
                    "payload": {"product_id": "dkp-no-runway", "title": "گوشی موبایل"},
                    "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
                }
            },
        }
        add_confirmed_product_posts(state)
        with patch.dict(os.environ, {
            "OFFERCHIN_EDITORIAL_DISPATCH_POLL_SECONDS": "60",
            "OFFERCHIN_EDITORIAL_DEFAULT_DELIVERY_SECONDS": "30",
        }, clear=True):
            entry = queue_editorial_if_due(state, [editorial_item()], now=NOW)

        self.assertIsNotNone(entry)
        self.assertGreaterEqual(
            datetime.fromisoformat(state["content_delivery_queue"]["dkp-no-runway"]["scheduled_at"]),
            datetime.fromisoformat(entry["scheduled_at"]) + timedelta(
                seconds=MIN_CHANNEL_POST_INTERVAL_SECONDS
            ),
        )

    def test_active_editorial_is_cancelled_when_only_delivery_time_remains(self):
        editorial = {
            "content_id": "editorial:window-closed",
            "sequence_number": 31,
            "status": "queued",
            "scheduled_at": (NOW - timedelta(seconds=5)).isoformat(),
            "next_attempt_at": (NOW - timedelta(seconds=5)).isoformat(),
            "related_product_id": "dkp-product-soon",
            "payload": editorial_item(),
            "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
        }
        product = {
            "content_type": "product",
            "status": "queued",
            "scheduled_at": (NOW + timedelta(seconds=20)).isoformat(),
            "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
        }
        state = {
            "editorial_delivery_queue": {editorial["content_id"]: editorial},
            "content_delivery_queue": {"dkp-product-soon": product},
        }
        with patch.dict(os.environ, {
            "OFFERCHIN_EDITORIAL_DISPATCH_POLL_SECONDS": "60",
            "OFFERCHIN_EDITORIAL_DEFAULT_DELIVERY_SECONDS": "30",
        }, clear=True):
            self.assertIsNone(queue_editorial_if_due(state, [editorial_item()], now=NOW))

        self.assertNotIn(editorial["content_id"], state["editorial_delivery_queue"])
        self.assertEqual(editorial["status"], "cancelled")
        self.assertEqual(editorial["last_detail"], "editorial_dispatch_window_closed_before_product")

    def test_editorial_recovers_an_overdue_product_slot_after_seven_products(self):
        last_channel = NOW - timedelta(hours=2)
        original_product_slot = NOW - timedelta(minutes=1)
        state = {
            "last_channel_published_at": last_channel.isoformat(),
            "content_delivery_queue": {
                "dkp-1": {
                    "content_type": "product",
                    "status": "queued",
                    "selected_at": (NOW - timedelta(minutes=5)).isoformat(),
                    "scheduled_at": original_product_slot.isoformat(),
                    "payload": {"product_id": "dkp-1", "title": "گوشی هوشمند"},
                    "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
                }
            },
        }
        add_confirmed_product_posts(state, count=7, published_at=NOW - timedelta(hours=1))

        entry = queue_editorial_if_due(state, [editorial_item()], now=NOW)

        self.assertIsNotNone(entry)
        self.assertEqual(entry["related_product_id"], "dkp-1")
        editorial_at = datetime.fromisoformat(entry["scheduled_at"])
        reserved_product_at = datetime.fromisoformat(
            state["content_delivery_queue"]["dkp-1"]["scheduled_at"]
        )
        self.assertGreaterEqual(
            editorial_at - last_channel,
            timedelta(seconds=MIN_CHANNEL_POST_INTERVAL_SECONDS),
        )
        self.assertGreaterEqual(
            reserved_product_at - editorial_at,
            timedelta(seconds=MIN_CHANNEL_POST_INTERVAL_SECONDS),
        )

    def test_active_editorial_is_cancelled_after_related_product_was_publicly_sent(self):
        editorial = {
            "content_id": "editorial:late-midpoint",
            "sequence_number": 20,
            "status": "queued",
            "scheduled_at": (NOW - timedelta(minutes=1)).isoformat(),
            "next_attempt_at": (NOW - timedelta(minutes=1)).isoformat(),
            "related_product_id": "dkp-already-posted",
            "payload": editorial_item(),
            "platforms": {},
        }
        product = {
            "content_type": "product",
            "status": "partial",
            "scheduled_at": (NOW - timedelta(seconds=30)).isoformat(),
            "platforms": {
                "telegram": {"status": "sent"},
                "bale": {"status": "sent"},
                "rubika": {"status": "pending"},
            },
        }
        state = {
            "editorial_delivery_queue": {editorial["content_id"]: editorial},
            "content_delivery_queue": {"dkp-already-posted": product},
        }
        self.assertIsNone(queue_editorial_if_due(state, [editorial_item()], now=NOW))
        self.assertNotIn(editorial["content_id"], state["editorial_delivery_queue"])
        self.assertEqual(editorial["status"], "cancelled")

    def test_active_editorial_is_cancelled_when_related_product_slot_becomes_due(self):
        editorial = {
            "content_id": "editorial:expired-midpoint",
            "sequence_number": 21,
            "status": "partial",
            "scheduled_at": (NOW - timedelta(minutes=2)).isoformat(),
            "next_attempt_at": (NOW - timedelta(minutes=2)).isoformat(),
            "related_product_id": "dkp-due-now",
            "payload": editorial_item(),
            "platforms": {"telegram": {"status": "sent", "attempts": 1}},
        }
        product = {
            "content_type": "product",
            "status": "queued",
            "selected_at": (NOW - timedelta(minutes=5)).isoformat(),
            "scheduled_at": (NOW - timedelta(seconds=5)).isoformat(),
            "platforms": {
                "telegram": {"status": "pending"},
                "bale": {"status": "pending"},
            },
        }
        state = {
            "editorial_delivery_queue": {editorial["content_id"]: editorial},
            "content_delivery_queue": {"dkp-due-now": product},
        }
        self.assertIsNone(queue_editorial_if_due(state, [editorial_item()], now=NOW))
        self.assertNotIn(editorial["content_id"], state["editorial_delivery_queue"])
        self.assertEqual(editorial["status"], "cancelled")
        self.assertEqual(editorial["last_detail"], "editorial_midpoint_passed_related_product_due")

    def test_pending_product_video_does_not_hold_back_editorial_channel_post(self):
        state = {
            "last_channel_published_at": (NOW - timedelta(minutes=60)).isoformat(),
            "published": {
                "dkp-1": {
                    "video_generation_status": "pending",
                    "youtube_upload_status": "retry",
                    "aparat_upload_status": "uploaded",
                    "filo_upload_status": "uploaded",
                }
            },
            "content_delivery_queue": {
                "dkp-next": {
                    "content_type": "product",
                    "status": "queued",
                    "scheduled_at": (NOW + timedelta(hours=2)).isoformat(),
                    "payload": {"product_id": "dkp-next", "title": "گوشی هوشمند"},
                    "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
                }
            },
        }
        add_confirmed_product_posts(state)
        entry = queue_editorial_if_due(state, [editorial_item()], now=NOW)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["status"], "queued")

    def test_channel_publisher_prequeues_editorial_before_shared_spacing_window(self):
        state = {
            "last_channel_published_at": (NOW - timedelta(minutes=5)).isoformat(),
            "content_delivery_queue": {
                "dkp-next": {
                    "content_type": "product",
                    "status": "queued",
                    "scheduled_at": (NOW + timedelta(hours=2)).isoformat(),
                    "payload": {"product_id": "dkp-next", "title": "گوشی هوشمند"},
                    "platforms": {
                        "telegram": {"status": "pending"},
                        "bale": {"status": "pending"},
                    },
                }
            },
        }
        add_confirmed_product_posts(
            state, count=7, published_at=NOW - timedelta(hours=1)
        )
        with patch("editorial_publisher.radar.load_state", return_value=state), \
             patch("editorial_publisher._load_bank", return_value=[editorial_item()]), \
             patch("editorial_publisher._rehydrate_orphaned_editorial_entries", return_value=0), \
             patch("editorial_publisher._save") as save_state, \
             patch("editorial_publisher._refresh_dispatch_projection") as refresh_projection, \
             patch("editorial_publisher._deliver_channels_concurrently") as deliver_channels:
            result = run_editorial_publisher(mode="channels", publish=True, now=NOW)

        self.assertEqual(result, 0)
        queued = state["editorial_delivery_queue"]["editorial:test-guide"]
        editorial_at = datetime.fromisoformat(queued["scheduled_at"])
        self.assertGreater(editorial_at, NOW)
        self.assertGreaterEqual(
            editorial_at,
            NOW - timedelta(minutes=5)
            + timedelta(seconds=MIN_CHANNEL_POST_INTERVAL_SECONDS),
        )
        self.assertGreaterEqual(
            datetime.fromisoformat(state["content_delivery_queue"]["dkp-next"]["scheduled_at"]),
            editorial_at + timedelta(seconds=MIN_CHANNEL_POST_INTERVAL_SECONDS),
        )
        self.assertEqual(queued["status"], "queued")
        deliver_channels.assert_not_called()
        self.assertTrue(save_state.called)
        self.assertTrue(refresh_projection.called)

    def test_video_only_editorial_retry_does_not_block_new_channel_editorial(self):
        old_item = editorial_item("old-video-retry", "purchase-planning")
        old_id = "editorial:old-video-retry"
        old_editorial = {
            "content_id": old_id,
            "sequence_number": 10,
            "status": "partial",
            "scheduled_at": (NOW - timedelta(days=1)).isoformat(),
            "related_product_id": "dkp-old-related",
            "payload": old_item,
            "photo_slot_attempted_at": (NOW - timedelta(days=1)).isoformat(),
            "platforms": {
                "telegram": {"status": "sent", "message_id": "tg-old"},
                "bale": {"status": "sent", "message_id": "bale-old"},
                "rubika": {"status": "sent", "message_id": "rubika-old"},
                "eitaa": {"status": "not_connected"},
                "youtube": {"status": "pending", "attempts": 0},
                "aparat": {"status": "not_connected"},
                "filo": {"status": "manual_review"},
            },
        }
        next_product = {
            "content_type": "product",
            "status": "queued",
            "scheduled_at": (NOW + timedelta(hours=2)).isoformat(),
            "payload": {"product_id": "dkp-next", "title": "گوشی هوشمند"},
            "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
        }
        state = {
            "last_channel_published_at": (NOW - timedelta(hours=1)).isoformat(),
            "editorial_delivery_history": [{
                "editorial_id": "older-confirmed",
                "published_at": (NOW - timedelta(days=2)).isoformat(),
                "destinations": {"telegram": {"status": "sent", "message_id": "tg-older"}},
            }],
            "editorial_delivery_queue": {old_id: old_editorial},
            "content_delivery_queue": {"dkp-next": next_product},
        }
        add_confirmed_product_posts(state, count=7)

        self.assertTrue(_channel_spacing_guard_applies(state))
        entry = queue_editorial_if_due(
            state,
            [editorial_item("new-channel-editorial")],
            now=NOW,
            pending_destinations=("telegram", "bale", "rubika", "eitaa"),
        )

        self.assertIsNotNone(entry)
        self.assertEqual(entry["payload"]["editorial_id"], "new-channel-editorial")
        self.assertIn(old_id, state["editorial_delivery_queue"])
        self.assertEqual(old_editorial["platforms"]["youtube"]["status"], "pending")

    def test_related_editorial_uses_shared_slot_before_its_product(self):
        product_at = NOW + timedelta(hours=2)
        product = {
            "product_id": "dkp-related",
            "title": "گوشی هوشمند",
            "image_url": "https://dkstatics-public.digikala.com/digikala-products/test.jpg",
            "offerchin_four_factor": {"generality_group": "mobile_productivity"},
        }
        state = {
            "last_channel_published_at": NOW.isoformat(),
            "content_delivery_queue": {
                "dkp-related": {
                    "content_type": "product",
                    "status": "queued",
                    "selected_at": NOW.isoformat(),
                    "scheduled_at": product_at.isoformat(),
                    "payload": product,
                    "platforms": {"telegram": {"status": "pending"}, "bale": {"status": "pending"}},
                }
            },
        }
        bank = [
            editorial_item("fashion-fit", "fit-and-size"),
            editorial_item("device-fit", "device-compatibility"),
        ]
        add_confirmed_product_posts(state)
        entry = queue_editorial_if_due(state, bank, now=NOW)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["related_product_id"], "dkp-related")
        self.assertEqual(entry["payload"]["editorial_id"], "device-fit")
        self.assertNotIn("related_product_image_url", entry["payload"])
        self.assertNotIn("related_product_title", entry["payload"])
        self.assertEqual(
            datetime.fromisoformat(entry["scheduled_at"]),
            NOW + timedelta(
                seconds=channel_post_interval_seconds("editorial:device-fit:dkp-related")
            ),
        )
        reserved = datetime.fromisoformat(state["content_delivery_queue"]["dkp-related"]["scheduled_at"])
        self.assertGreaterEqual(
            (reserved - datetime.fromisoformat(entry["scheduled_at"])).total_seconds(),
            MIN_CHANNEL_POST_INTERVAL_SECONDS,
        )

    def test_failed_editorial_releases_reserved_product_and_downstream_slots(self):
        original = NOW + timedelta(minutes=4)
        reserved = NOW + timedelta(minutes=70)
        shift = reserved - original
        entry = {
            "content_id": "editorial:failed-reservation",
            "content_type": "editorial",
            "status": "partial",
            "related_product_id": "dkp-reserved",
            "related_product_original_scheduled_at": original.isoformat(),
            "related_product_reserved_scheduled_at": reserved.isoformat(),
            "platforms": {name: {"status": "not_connected"} for name in PLATFORM_NAMES},
        }
        state = {
            "editorial_delivery_queue": {entry["content_id"]: entry},
            "content_delivery_queue": {
                "dkp-reserved": {
                    "content_type": "product",
                    "status": "queued",
                    "scheduled_at": reserved.isoformat(),
                    "next_attempt_at": reserved.isoformat(),
                },
                "dkp-later": {
                    "content_type": "product",
                    "status": "queued",
                    "scheduled_at": (reserved + timedelta(minutes=40)).isoformat(),
                    "next_attempt_at": (reserved + timedelta(minutes=40)).isoformat(),
                },
            },
        }
        self.assertTrue(_finalize_if_terminal(state, entry, NOW))
        self.assertEqual(
            datetime.fromisoformat(state["content_delivery_queue"]["dkp-reserved"]["scheduled_at"]),
            original,
        )
        self.assertEqual(
            datetime.fromisoformat(state["content_delivery_queue"]["dkp-later"]["scheduled_at"]),
            reserved + timedelta(minutes=40) - shift,
        )
        self.assertEqual(entry["status"], "failed")

    def test_editorial_public_message_never_shows_sources_or_commerce(self):
        item = editorial_item()
        item["topic"] = "device-compatibility"
        item["related_product_affiliate_url"] = radar.build_affilio_tracking_link(
            "https://www.digikala.com/product/dkp-123/"
        )
        item["title"] = (
            "زمان تحویل سفارش\n"
            "📚 منبع: [دیجی‌کالا مگ](https://www.digikala.com/mag/digikala-delivery-time/)\n"
            "🛒 [مشاهدهٔ پیشنهاد مرتبط (پیوند همکاری در فروش)](https://aflo.ir/QekEYTRg)"
        )
        item["body"] = (
            "⏱️ زمان رسیدن سفارش برای همه کالاها یکسان نیست؛ نوع کالا، شهر مقصد، "
            "موجودی فروشنده و روش ارسال می‌توانند آن را تغییر دهند.\n"
            "✅ پیش از پرداخت، بازه تحویل و روش‌های فعال برای همان کالا و نشانی را "
            "در صفحه سفارش بررسی کن؛ به یک زمان عمومی تکیه نکن.\n\n"
            "📚 منبع: [دیجی‌کالا مگ](https://www.digikala.com/mag/digikala-delivery-time/)\n\n"
            "🛒 [مشاهدهٔ پیشنهاد مرتبط (پیوند همکاری در فروش)]"
            "(https://aflo.ir/QekEYTRg?p=https%3A%2F%2Fwww.digikala.com%2Fproduct%2Fdkp-22231712%2F)"
        )
        message = _format_message(item, html_mode=True, platform="telegram")
        self.assertIn("🔌", message)
        self.assertIn("💡", message)
        self.assertIn("به یک زمان عمومی تکیه نکن", message)
        for forbidden in ("منبع:", "consumer.ftc.gov", "digikala.com/mag/", "aflo.ir", "پیوند همکاری در فروش", "مشاهدهٔ پیشنهاد مرتبط"):
            self.assertNotIn(forbidden, message)
        video_description = _video_description(item)
        self.assertIn("به یک زمان عمومی تکیه نکن", video_description)
        for forbidden in ("منبع:", "digikala.com/mag/", "aflo.ir", "پیوند همکاری در فروش", "مشاهدهٔ پیشنهاد مرتبط"):
            self.assertNotIn(forbidden, video_description)
        public_asset_payload = _public_editorial_payload(item)
        self.assertIn("به یک زمان عمومی تکیه نکن", public_asset_payload["body"])
        self.assertIn("زمان تحویل", public_asset_payload["title"])
        for public_text in (public_asset_payload["title"], public_asset_payload["body"]):
            for forbidden in ("منبع:", "digikala.com/mag/", "aflo.ir", "پیوند همکاری در فروش", "مشاهدهٔ پیشنهاد مرتبط"):
                self.assertNotIn(forbidden, public_text)
        self.assertEqual(public_asset_payload["sources"], item["sources"])

        bale = _format_message(item, html_mode=True, platform="bale")
        self.assertIn("زمان تحویل سفارش", bale)
        self.assertNotIn("دکمهٔ خرید", bale)
        self.assertNotIn("reply_markup", bale)
        self.assertNotIn("aflo.ir", bale)

        plain = _format_message(item, html_mode=False, platform="rubika")
        self.assertIn("زمان تحویل سفارش", plain)
        self.assertNotIn("consumer.ftc.gov", plain)
        self.assertNotIn("aflo.ir", plain)
        self.assertNotIn("منبع:", plain)

    def test_editorial_without_verified_affiliate_url_has_no_commercial_cta(self):
        item = editorial_item()
        item["related_product_affiliate_url"] = "https://www.digikala.com/best-selling/"
        message = _format_message(item, html_mode=True, platform="telegram")
        self.assertNotIn("پیوند همکاری در فروش", message)
        self.assertNotIn("aflo.ir", message)

    def test_bale_editorial_photo_has_no_commercial_button_or_source_link(self):
        item = editorial_item()
        item["related_product_affiliate_url"] = radar.build_affilio_tracking_link(
            "https://www.digikala.com/product/dkp-123/"
        )
        caption = _format_message(item, html_mode=True, platform="bale")
        with patch("editorial_publisher.radar.BALE_BOT_TOKEN", "test-token"), \
             patch("editorial_publisher.radar.BALE_CHANNEL_ID", "@OfferChin"), \
             patch("editorial_publisher.requests.post") as post:
            post.return_value.json.return_value = {
                "ok": True, "result": {"message_id": 77}
            }
            receipt = _send_bot_photo("bale", b"png-bytes", caption, item=item)

        self.assertEqual(receipt, {"message_id": "77"})
        payload = post.call_args.kwargs["data"]
        self.assertNotIn("reply_markup", payload)
        self.assertNotIn("consumer.ftc.gov", payload["caption"])
        self.assertNotIn("aflo.ir", payload["caption"])
        self.assertNotIn("منبع:", payload["caption"])
        self.assertNotIn("پیوند همکاری در فروش", payload["caption"])

    def test_video_description_never_includes_sources_or_affiliate_links(self):
        item = editorial_item()
        item["related_product_affiliate_url"] = radar.build_affilio_tracking_link(
            "https://www.digikala.com/product/dkp-123/"
        )
        description = _video_description(item)
        self.assertIn("پیش از انتخاب", description)
        self.assertNotIn("FTC", description)
        self.assertNotIn("consumer.ftc.gov", description)
        self.assertNotIn("پیوند همکاری در فروش", description)
        self.assertNotIn("aflo.ir", description)
        self.assertNotIn("digikala.com/mag/", description)

    def test_editorial_body_sentences_and_list_items_render_as_separate_paragraphs(self):
        item = editorial_item()
        item["body"] = "جملهٔ اول کامل است. جملهٔ دوم پرسشی است؟\nنکتهٔ سوم هم جداست."
        html_message = _format_message(item, html_mode=True, platform="telegram")
        self.assertIn(
            "💡 جملهٔ اول کامل است.\n📌 جملهٔ دوم پرسشی است؟\n✅ نکتهٔ سوم هم جداست.",
            html_message,
        )
        self.assertNotIn("consumer.ftc.gov", html_message)
        self.assertNotIn("منبع:", html_message)

    def test_video_fifo_uses_canonical_sequence_for_timestamp_ties(self):
        same_timestamp = NOW.timestamp()
        later_sequence = (same_timestamp, "dkp-a", {"sequence_number": 12})
        earlier_sequence = (same_timestamp, "dkp-z", {"sequence_number": 11})
        ordered = sorted(
            [later_sequence, earlier_sequence],
            key=radar._video_upload_candidate_sort_key,
        )
        self.assertEqual(ordered[0][1], "dkp-z")

    def test_editorial_video_renderer_creates_mp4_file(self):
        with tempfile.TemporaryDirectory(prefix="offerchin-editorial-test-") as directory:
            target = Path(directory) / "editorial-test.mp4"
            rendered = render_editorial_video(
                editorial_item(), target, duration_seconds=6, fps=12
            )
            self.assertEqual(rendered, target)
            self.assertTrue(target.is_file())
            self.assertGreater(target.stat().st_size, 1024)

    def test_video_poster_is_topic_led_and_ignores_related_product_photos(self):
        item = editorial_item()
        item["related_product_image_url"] = "https://dkstatics-public.digikala.com/digikala-products/product.jpg"
        with patch("editorial_video._load_related_product_image",
                   side_effect=AssertionError("product photography must not be requested"),
                   create=True):
            poster = render_editorial_poster(item)
        image = Image.open(BytesIO(poster))
        self.assertEqual(image.size, (720, 1280))
        self.assertEqual(image.format, "PNG")
        self.assertNotEqual(image.getpixel((360, 310)), (14, 25, 43))

    def test_telegram_and_bale_editorial_photo_paths_use_send_photo(self):
        state = {}
        entry = {
            "content_id": "editorial:test-guide",
            "payload": {
                "content_id": "editorial:test-guide",
                "editorial_id": "test-guide",
                "topic": "test-topic",
            },
            "platforms": {},
        }
        with patch("editorial_publisher._destination_ready", return_value=(True, "")), \
             patch("editorial_publisher._send_bot_photo", return_value={"message_id": "12345"}) as sender, \
             patch("editorial_publisher._save"):
            _handle_channel_destination(
                state, entry, "telegram", b"png-bytes", "editorial test", NOW
            )
        sender.assert_called_once_with(
            "telegram", b"png-bytes", "editorial test", item=entry["payload"]
        )
        self.assertEqual(entry["platforms"]["telegram"]["status"], "sent")

    def test_api_acceptance_without_message_id_is_manual_review(self):
        state = {}
        entry = {"content_id": "editorial:test-guide", "platforms": {}}
        with patch("editorial_publisher._destination_ready", return_value=(True, "")), \
             patch("editorial_publisher._send_bot_message", return_value={"api_accepted": True}), \
             patch("editorial_publisher._save"):
            _handle_channel_destination(
                state, entry, "telegram", b"", "editorial test", NOW
            )
        target = entry["platforms"]["telegram"]
        self.assertEqual(target["status"], "manual_review")
        self.assertEqual(
            target["last_error"],
            "api_accepted_without_public_message_id_unverified",
        )

    def test_network_timeout_is_manual_review_not_blind_retry(self):
        state = {"status": "sending", "attempts": 1}
        entry = {"platforms": {"youtube": state}}
        import requests
        _record_failure(entry, "youtube", requests.exceptions.Timeout("timed out"), NOW)
        self.assertEqual(state["status"], "manual_review")

    def test_adapter_wrapped_network_failure_is_manual_review(self):
        state = {"status": "sending", "attempts": 1}
        entry = {"platforms": {"rubika": state}}
        _record_failure(entry, "rubika", RuntimeError("Rubika sendFile: network failure"), NOW)
        self.assertEqual(state["status"], "manual_review")

    def test_queue_finalizes_only_when_every_destination_is_terminal(self):
        entry = {
            "content_id": "editorial:test-guide",
            "sequence_number": 2,
            "platforms": {name: {"status": "not_connected"} for name in PLATFORM_NAMES},
        }
        state = {"editorial_delivery_queue": {entry["content_id"]: entry}}
        self.assertTrue(_finalize_if_terminal(state, entry, NOW))
        self.assertNotIn(entry["content_id"], state["editorial_delivery_queue"])
        self.assertEqual(state["editorial_delivery_attempts"][-1]["status"], "failed")

    def test_pending_platform_prevents_finalization(self):
        entry = {
            "content_id": "editorial:test-guide",
            "sequence_number": 2,
            "platforms": {name: {"status": "not_connected"} for name in PLATFORM_NAMES},
        }
        entry["platforms"]["youtube"]["status"] = "pending"
        state = {"editorial_delivery_queue": {entry["content_id"]: entry}}
        self.assertFalse(_finalize_if_terminal(state, entry, NOW))
        self.assertIn(entry["content_id"], state["editorial_delivery_queue"])


if __name__ == "__main__":
    unittest.main()
