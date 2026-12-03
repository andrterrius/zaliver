"""Сопоставление вырезанных аватарок и названий каналов с отмеченными профилями."""

from __future__ import annotations

import random
import re
from pathlib import Path

from zaliver.ui.antic_profile_row import _profile_id, _profile_name
from zaliver.ui.profile_list_helpers import _profile_custom_data
from zaliver.ui.profile_avatar_data import (
    NAME_CHANGE_COOLDOWN_DAYS,
    TT_NICKNAME_CHANGE_COOLDOWN_DAYS,
    TT_USERNAME_CHANGE_COOLDOWN_DAYS,
    channel_name_change_blocked_label,
    is_channel_name_change_blocked,
    is_tiktok_nickname_change_blocked,
    is_tiktok_username_change_blocked,
    tiktok_nickname_change_blocked_label,
    tiktok_username_change_blocked_label,
)

_NAME_SPLIT_RE = re.compile(r"[,;\n]+")


def parse_cycling_field_lines(data_text: str) -> list[str]:
    """Элементы многострочного поля: одна строка — один элемент, зацикливание по профилям."""
    return [line.strip() for line in (data_text or "").splitlines() if line.strip()]


def parse_channel_names_text(data_text: str) -> list[str]:
    """Названия каналов, разделённые запятой, точкой с запятой или новой строкой."""
    names: list[str] = []
    seen: set[str] = set()
    for part in _NAME_SPLIT_RE.split(data_text or ""):
        name = part.strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def parse_channel_names_file(path: str | Path) -> list[str]:
    file_path = Path(path)
    text = file_path.read_text(encoding="utf-8-sig")
    return parse_channel_names_text(text)


def _profile_custom_data_dict(profile: dict[str, object]) -> dict[str, object]:
    cd = profile.get("custom_data")
    if isinstance(cd, dict):
        return cd
    return _profile_custom_data(profile)


def _name_change_block(
    custom_data: dict[str, object],
    *,
    platform: str,
) -> tuple[bool, str]:
    if (platform or "").strip().lower() == "tiktok":
        blocked = is_tiktok_username_change_blocked(custom_data)
        if not blocked:
            return False, ""
        label = tiktok_username_change_blocked_label(custom_data)
        return True, f"Лимит {TT_USERNAME_CHANGE_COOLDOWN_DAYS} дн. (до {label})"
    blocked = is_channel_name_change_blocked(custom_data)
    if not blocked:
        return False, ""
    label = channel_name_change_blocked_label(custom_data)
    return True, f"Лимит {NAME_CHANGE_COOLDOWN_DAYS} дн. (до {label})"


def _nickname_change_block(
    custom_data: dict[str, object],
    *,
    platform: str,
) -> tuple[bool, str]:
    if (platform or "").strip().lower() != "tiktok":
        return False, ""
    blocked = is_tiktok_nickname_change_blocked(custom_data)
    if not blocked:
        return False, ""
    label = tiktok_nickname_change_blocked_label(custom_data)
    return True, f"Лимит {TT_NICKNAME_CHANGE_COOLDOWN_DAYS} дн. (до {label})"


def _empty_row(
    profile: dict[str, object],
    *,
    status: str,
    platform: str = "youtube",
) -> dict[str, object]:
    cd = _profile_custom_data_dict(profile)
    blocked, blocked_reason = _name_change_block(cd, platform=platform)
    skip_nickname, _nick_reason = _nickname_change_block(cd, platform=platform)
    return {
        "profile_id": _profile_id(profile),
        "profile_name": _profile_name(profile),
        "avatar_png": b"",
        "avatar_index": 0,
        "channel_name": "",
        "name_index": 0,
        "channel_description": "",
        "description_index": 0,
        "video_default_title": "",
        "video_title_index": 0,
        "skip_name_change": blocked,
        "skip_nickname_change": skip_nickname,
        "name_change_reason": blocked_reason,
        "status": status,
        "can_save": False,
    }


def build_selected_profile_avatar_rows(
    profiles: list[dict[str, object]],
    *,
    platform: str = "youtube",
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for profile in profiles:
        rows.append(
            _empty_row(
                profile,
                status="Выберите файлы с аватарками и/или названия",
                platform=platform,
            )
        )
    return rows


def _cycle_pick(items: list, index: int):
    if not items:
        return None
    return items[index % len(items)]


def assign_avatars_to_selected_profiles(
    profiles: list[dict[str, object]],
    avatar_pngs: list[bytes],
    *,
    shuffle: bool = False,
    channel_names: list[str] | None = None,
    shuffle_names: bool = False,
    channel_descriptions: list[str] | None = None,
    shuffle_descriptions: bool = False,
    video_default_titles: list[str] | None = None,
    shuffle_video_titles: bool = False,
    display_names: list[str] | None = None,
    platform: str = "youtube",
) -> list[dict[str, object]]:
    """Сопоставляет аватарки, описания, названия каналов и названия для видео с профилями.

    Если элементов меньше, чем профилей, список зацикливается (10 аватарок на 30 профилей
    — каждая аватарка назначается трём профилям подряд).
    """
    pngs = list(avatar_pngs)
    if shuffle and len(pngs) > 1:
        random.shuffle(pngs)

    names = list(channel_names or [])
    if shuffle_names and len(names) > 1:
        random.shuffle(names)

    descriptions = list(channel_descriptions or [])
    if shuffle_descriptions and len(descriptions) > 1:
        random.shuffle(descriptions)

    video_titles = list(video_default_titles or [])
    if shuffle_video_titles and len(video_titles) > 1:
        random.shuffle(video_titles)

    nicknames = list(display_names or [])

    profile_count = len(profiles)
    rows: list[dict[str, object]] = []
    for i, profile in enumerate(profiles):
        png_pick = _cycle_pick(pngs, i)
        png = png_pick if isinstance(png_pick, (bytes, bytearray)) else b""
        has_avatar = bool(png)
        channel_name = str(_cycle_pick(names, i) or "")
        has_name = bool(channel_name)
        channel_description = str(_cycle_pick(descriptions, i) or "")
        has_description = bool(channel_description)
        video_title = str(_cycle_pick(video_titles, i) or "")
        has_video_title = bool(video_title)
        display_name = str(_cycle_pick(nicknames, i) or "")
        has_display_name = bool(display_name)

        cd = _profile_custom_data_dict(profile)
        skip_name, name_reason = _name_change_block(cd, platform=platform)
        skip_nickname, nick_reason = _nickname_change_block(cd, platform=platform)
        if not (skip_name and has_name):
            name_reason = ""
        if skip_nickname and has_display_name and nick_reason:
            name_reason = (
                f"{name_reason}; {nick_reason}" if name_reason else nick_reason
            )
        is_tiktok = (platform or "").strip().lower() == "tiktok"
        name_useful = has_name and (not skip_name)
        nickname_useful = is_tiktok and has_display_name and not skip_nickname

        can_save = (
            has_avatar
            or name_useful
            or nickname_useful
            or has_video_title
            or has_description
        )
        status_parts: list[str] = []
        if has_avatar:
            status_parts.append("Аватарка")
        if has_description:
            status_parts.append("Описание")
        if has_name:
            if skip_name:
                status_parts.append(
                    "Юзернейм не будет изменён"
                    if is_tiktok
                    else "Название не будет изменено"
                )
            else:
                status_parts.append("Юзернейм" if is_tiktok else "Название")
        if has_display_name:
            status_parts.append(
                "Имя не будет изменено" if skip_nickname else "Имя"
            )
        if has_video_title:
            status_parts.append("Название для видео")
        if not status_parts:
            status_parts.append("Нечего сохранять")

        rows.append(
            {
                "profile_id": _profile_id(profile),
                "profile_name": _profile_name(profile),
                "avatar_png": png,
                "avatar_index": (i % len(pngs)) + 1 if pngs else 0,
                "channel_name": channel_name,
                "display_name": display_name,
                "name_index": (i % len(names)) + 1 if names else 0,
                "channel_description": channel_description,
                "description_index": (i % len(descriptions)) + 1 if descriptions else 0,
                "video_default_title": video_title,
                "video_title_index": (i % len(video_titles)) + 1 if video_titles else 0,
                "skip_name_change": skip_name,
                "skip_nickname_change": skip_nickname,
                "name_change_reason": name_reason,
                "status": " · ".join(status_parts),
                "can_save": can_save,
            }
        )

    if profile_count > 0 and len(pngs) > profile_count:
        for j, png in enumerate(pngs[profile_count:], start=profile_count + 1):
            rows.append(
                {
                    "profile_id": "",
                    "profile_name": "",
                    "avatar_png": png,
                    "avatar_index": j,
                    "channel_name": "",
                    "name_index": 0,
                    "channel_description": "",
                    "description_index": 0,
                    "video_default_title": "",
                    "video_title_index": 0,
                    "skip_name_change": False,
                    "name_change_reason": "",
                    "status": "Лишняя аватарка (нет профиля)",
                    "can_save": False,
                }
            )
    if profile_count > 0 and len(descriptions) > profile_count:
        for j, desc in enumerate(descriptions[profile_count:], start=profile_count + 1):
            rows.append(
                {
                    "profile_id": "",
                    "profile_name": "",
                    "avatar_png": b"",
                    "avatar_index": 0,
                    "channel_name": "",
                    "name_index": 0,
                    "channel_description": desc,
                    "description_index": j,
                    "video_default_title": "",
                    "video_title_index": 0,
                    "skip_name_change": False,
                    "name_change_reason": "",
                    "status": "Лишнее описание (нет профиля)",
                    "can_save": False,
                }
            )
    if profile_count > 0 and len(names) > profile_count:
        for j, name in enumerate(names[profile_count:], start=profile_count + 1):
            rows.append(
                {
                    "profile_id": "",
                    "profile_name": "",
                    "avatar_png": b"",
                    "avatar_index": 0,
                    "channel_name": name,
                    "name_index": j,
                    "channel_description": "",
                    "description_index": 0,
                    "video_default_title": "",
                    "video_title_index": 0,
                    "skip_name_change": False,
                    "name_change_reason": "",
                    "status": "Лишнее название (нет профиля)",
                    "can_save": False,
                }
            )
    if profile_count > 0 and len(video_titles) > profile_count:
        for j, title in enumerate(video_titles[profile_count:], start=profile_count + 1):
            rows.append(
                {
                    "profile_id": "",
                    "profile_name": "",
                    "avatar_png": b"",
                    "avatar_index": 0,
                    "channel_name": "",
                    "name_index": 0,
                    "channel_description": "",
                    "description_index": 0,
                    "video_default_title": title,
                    "video_title_index": j,
                    "skip_name_change": False,
                    "name_change_reason": "",
                    "status": "Лишнее название для видео (нет профиля)",
                    "can_save": False,
                }
            )
    return rows
