from unittest.mock import MagicMock, patch
import pytest
from zaliver.tiktok_upload import reels_warmup as warmup


def test_upload_warmup_watches_recommendations_until_deadline(monkeypatch):
    now = [0.0]
    watched = []
    advanced = []
    monkeypatch.setattr(warmup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(warmup, "_ensure_reels_feed", lambda page: None)
    monkeypatch.setattr(warmup, "_current_video_src", lambda page: "video")
    def watch(page, **kwargs):
        watched.append(kwargs)
        now[0] += 5.0
    monkeypatch.setattr(warmup, "_watch_current_reel", watch)
    monkeypatch.setattr(warmup, "_advance_to_next_reel", lambda page, **kwargs: advanced.append(1) or True)
    warmup.warmup_recommendations_for_duration(object(), 12)
    assert len(watched) == 3
    assert len(advanced) == 2
    assert all(not item["watch_full"] for item in watched)


def test_warmup_retries_once_when_next_reel_does_not_change(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(warmup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(warmup, "_ensure_reels_feed", lambda page: None)
    monkeypatch.setattr(warmup, "_current_video_src", lambda page: "video")

    def watch(page, **kwargs):
        now[0] += 5.0

    monkeypatch.setattr(warmup, "_watch_current_reel", watch)
    calls = {"n": 0}

    def advance(page, **kwargs):
        calls["n"] += 1
        return calls["n"] >= 2

    monkeypatch.setattr(warmup, "_advance_to_next_reel", advance)
    warmup.warmup_recommendations_for_duration(MagicMock(), 12)
    assert calls["n"] >= 2


def test_warmup_stops_after_second_failed_switch(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(warmup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(warmup, "_ensure_reels_feed", lambda page: None)
    monkeypatch.setattr(warmup, "_current_video_src", lambda page: "video")

    def watch(page, **kwargs):
        now[0] += 1.0

    monkeypatch.setattr(warmup, "_watch_current_reel", watch)
    monkeypatch.setattr(warmup, "_advance_to_next_reel", lambda page, **kwargs: False)
    with pytest.raises(RuntimeError, match="не удалось переключить рекомендацию"):
        warmup.warmup_recommendations_for_duration(MagicMock(), 30)


def test_advance_uses_next_button_and_requires_change():
    page = MagicMock()
    page.locator.return_value.first.is_disabled.return_value = False
    with patch.object(warmup, '_current_post_key', return_value='card:0'), patch.object(
        warmup, '_wait_for_post_change', return_value=True
    ):
        assert warmup._advance_to_next_reel(page, prev_src='video')
    page.locator.return_value.first.click.assert_called_once()
    page.keyboard.press.assert_not_called()


def test_feed_reports_incomplete_when_transition_fails():
    page = MagicMock()
    with patch.object(warmup, '_ensure_reels_feed'), patch.object(warmup, '_current_video_src', return_value='v'), patch.object(
        warmup, '_watch_current_reel'
    ), patch.object(warmup, '_advance_to_next_reel', return_value=False):
        with pytest.raises(RuntimeError, match='1 из 3'):
            warmup.browse_tiktok_reels(page, count=3, like_probability_pct=0, follow_probability_pct=0)


def test_search_advance_clicks_dialog_next_and_checks_transition():
    page = MagicMock()
    button = page.locator.return_value.first
    button.count.return_value = 1
    button.is_visible.return_value = True
    button.is_disabled.return_value = False
    with patch.object(warmup, '_current_post_key', return_value='post:1'), patch.object(
        warmup, '_wait_for_post_change', return_value=True
    ) as changed:
        assert warmup._advance_to_next_reel(page, prev_src='video', sideways=True)
    page.locator.assert_called_once_with('[role="dialog"] [data-e2e="arrow-right"]')
    button.click.assert_called_once()
    changed.assert_called_once()
    page.keyboard.press.assert_not_called()


def test_search_advance_falls_back_to_keyboard_when_button_missing():
    page = MagicMock()
    page.locator.return_value.first.count.return_value = 0
    with patch.object(warmup, '_current_post_key', return_value='post:1'), patch.object(
        warmup, '_wait_for_post_change', return_value=True
    ):
        assert warmup._advance_to_next_reel(page, prev_src='video', sideways=True)
    page.keyboard.press.assert_called_once_with('ArrowRight')


def test_explore_without_feed_opens_tiktok_home_by_address():
    page = MagicMock()
    page.url = "https://www.tiktok.com/explore"
    navigated = []

    def go(page, url, **kwargs):
        navigated.append(url)
        page.url = "https://www.tiktok.com/explore"

    with patch.object(warmup, "_navigate_page_to", go), patch.object(
        warmup, "select_tiktok_personalized_ads_if_present"
    ), patch.object(warmup, "_click_foryou_nav_if_present", return_value=True), patch.object(
        warmup, "_feed_is_visible", return_value=False
    ):
        with pytest.raises(RuntimeError, match="For You"):
            warmup._ensure_reels_feed(page)
    assert navigated == [warmup.TIKTOK_URL]


def test_explore_feed_ready_after_address_navigation():
    page = MagicMock()
    page.url = "https://www.tiktok.com/explore"
    seen = {"n": 0}

    def visible(page, timeout_ms):
        seen["n"] += 1
        return seen["n"] >= 3

    with patch.object(warmup, "_navigate_page_to") as go, patch.object(
        warmup, "select_tiktok_personalized_ads_if_present"
    ), patch.object(warmup, "_click_foryou_nav_if_present", return_value=True), patch.object(
        warmup, "_feed_is_visible", side_effect=visible
    ):
        warmup._ensure_reels_feed(page)
    go.assert_called_once_with(page, warmup.TIKTOK_URL, label="For You")


def test_search_advance_rejects_unchanged_post():
    page = MagicMock()
    with patch.object(warmup, '_current_post_key', return_value='post:1'), patch.object(
        warmup, '_wait_for_post_change', return_value=False
    ):
        assert not warmup._advance_to_next_reel(page, prev_src='video', sideways=True)
