from unittest.mock import Mock, patch

import requests

from zaliver.stats_server_client import PLATFORM_TIKTOK, notify_uploaded_video


def test_rejected_response_keeps_status_and_body():
    resp = Mock(status_code=422, text='{"error":"oembed"}')
    with patch("zaliver.stats_server_client.requests.post", return_value=resp):
        result = notify_uploaded_video(
            video_id="abc",
            username="user",
            platform=PLATFORM_TIKTOK,
        )
    assert not result
    assert result.detail == 'status 422: {"error":"oembed"}'


def test_network_error_keeps_exception_text():
    with patch(
        "zaliver.stats_server_client.requests.post",
        side_effect=requests.ConnectionError("feh1kc.site unreachable"),
    ):
        result = notify_uploaded_video(
            video_id="abc",
            username="user",
            platform=PLATFORM_TIKTOK,
        )
    assert not result
    assert "ConnectionError" in result.detail
    assert "feh1kc.site unreachable" in result.detail
