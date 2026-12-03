from unittest.mock import MagicMock, patch

import pytest

from zaliver.tiktok_upload import reels_upload
from zaliver.title_variables import TitleVariableContext, expand_tiktok_title_description


def test_identical_random_caption_is_expanded_once():
    template = "День {rand_num:1-31} {rand:играю|бегаю}\n\n{rand:#рек|#реки}"
    ctx = TitleVariableContext()
    with patch("zaliver.title_variables.random.randint", return_value=21) as randint, patch(
        "zaliver.title_variables.random.choice", side_effect=lambda options: options[0]
    ) as choice:
        title, description = expand_tiktok_title_description(template, template, ctx)
    assert reels_upload._build_tiktok_caption(title, description) == "День 21 играю\n\n#рек"
    assert randint.call_count == 1
    assert choice.call_count == 2


def test_caption_combines_title_and_description_without_repeating_title():
    build = reels_upload._build_tiktok_caption
    assert build("Title", "Title") == "Title"
    assert build("Title", "Title\n\nDetails") == "Title\n\nDetails"
    assert build("Title", "Details") == "Title\n\nDetails"
    assert build("Title", "Title extended") == "Title\n\nTitle extended"
    assert build("", "Details") == "Details"


def test_caption_check_rejects_duplicates_and_extra_text():
    assert reels_upload._caption_write_ok("hello world", "hello world")
    assert not reels_upload._caption_write_ok("hello world", "hello worldhello world")
    assert not reels_upload._caption_write_ok("hello world", "prefix hello world")


def test_caption_insert_uses_one_input_method():
    page = MagicMock()
    area = MagicMock()
    reels_upload._paste_caption_text(page, area, "hello")
    area.click.assert_called_once()
    page.keyboard.insert_text.assert_called_once_with("hello")
    area.evaluate.assert_not_called()


def test_caption_verification_catches_delayed_duplicate():
    page = MagicMock()
    area = MagicMock()
    with patch.object(reels_upload, "_pick_caption_area", return_value=area), patch.object(
        reels_upload, "_read_caption_text", side_effect=["hello", "hellohello"]
    ):
        assert not reels_upload._caption_remains_correct(page, "hello")


def test_failed_caption_read_is_not_treated_as_empty():
    area = MagicMock()
    area.evaluate.side_effect = RuntimeError("editor unavailable")
    with pytest.raises(RuntimeError, match="editor unavailable"):
        reels_upload._read_caption_text(area)


def test_empty_description_clears_studio_caption():
    assert reels_upload._build_tiktok_caption("Title", "  ") == ""
    page = MagicMock()
    area = MagicMock()
    with patch.object(reels_upload, "_pick_caption_area", return_value=area), patch.object(
        reels_upload, "_read_caption_text", return_value="filename"
    ), patch.object(reels_upload, "_caption_is_empty_now", side_effect=[False, True]), patch.object(
        reels_upload, "_clear_caption_field", return_value=True
    ) as clear:
        assert reels_upload._verify_or_refill_caption(page, "")
        clear.assert_called_once_with(page, area)


def test_caption_mentions_are_taken_from_zaliver_text():
    names = reels_upload._caption_mention_usernames
    assert names("привет @test и @user.name!") == ["test", "user.name"]
    assert names("почта a@mail.com") == []
    assert names("@test.") == ["test"]
    assert not reels_upload._caption_has_mentions("без упоминания")


def test_mention_row_handle_drops_follower_count():
    assert reels_upload._mention_row_handle("theorytestpractice · 1.2M follower") == (
        "theorytestpractice"
    )
    assert reels_upload._mention_row_handle("@Test") == "Test"


def test_mention_click_uses_matching_username_or_first():
    page = MagicMock()
    items = MagicMock()
    first = MagicMock()
    second = MagicMock()
    page.locator.return_value = items
    items.count.return_value = 2
    items.nth.side_effect = lambda index: (first, second)[index]
    for row, handle in (
        (first, "other · 1 follower"),
        (second, "test · 2 follower"),
    ):
        row.is_visible.return_value = True
        uid = MagicMock()
        row.locator.return_value = uid
        uid.count.return_value = 1
        uid.first.inner_text.return_value = handle
    page.evaluate.return_value = False
    assert reels_upload._click_mention_user(page, "test")
    second.click.assert_called_once()
    first.click.assert_not_called()

    first.reset_mock()
    second.reset_mock()
    for row, handle in (
        (first, "other · 1 follower"),
        (second, "another · 2 follower"),
    ):
        uid = row.locator.return_value
        uid.first.inner_text.return_value = handle
    assert reels_upload._click_mention_user(page, "missing")
    first.click.assert_called_once()
    second.click.assert_not_called()


def test_caption_with_mentions_stops_after_each_username():
    page = MagicMock()
    area = MagicMock()
    items = MagicMock()
    row = MagicMock()
    page.locator.return_value = items
    items.count.return_value = 1
    items.nth.return_value = row
    row.is_visible.return_value = True
    uid = MagicMock()
    row.locator.return_value = uid
    uid.count.return_value = 1
    uid.first.inner_text.return_value = "someoneelse · 1 follower"
    page.evaluate.return_value = False
    assert reels_upload._type_caption_with_mentions(page, area, "hi @test and @other!")
    page.locator.assert_any_call(".mention-list-popover .mention-suggestion-item")
    assert row.click.call_count == 2
    assert [call.args for call in page.keyboard.insert_text.call_args_list] == [
        ("hi ",),
        (" and ",),
        ("!",),
    ]
    assert [call.args for call in page.keyboard.type.call_args_list] == [
        ("@test",),
        ("@other",),
    ]
    assert all(
        call.kwargs.get("delay") == reels_upload._MENTION_KEY_DELAY_MS
        for call in page.keyboard.type.call_args_list
    )


def test_caption_mention_check_accepts_selected_user():
    assert reels_upload._caption_mention_text_ok("hi @aaa there", "hi @zzz there")
    assert not reels_upload._caption_mention_text_ok("hi @aaa there", "there only")


def test_empty_caption_verification_detects_restored_filename():
    page = MagicMock()
    area = MagicMock()
    with patch.object(reels_upload, "_pick_caption_area", return_value=area), patch.object(
        reels_upload, "_read_caption_text", side_effect=["", "filename"]
    ):
        assert not reels_upload._caption_remains_correct(page, "")
    assert not reels_upload._caption_write_ok("", "filename")
    assert reels_upload._caption_write_ok("", "")
