"""Редактирование профиля TikTok: фото, имя, юзернейм и bio в модалке Edit profile."""

from __future__ import annotations

import random
import re
import time
from datetime import datetime
from pathlib import Path

from zaliver.tiktok_upload.tiktok_availability import (
    adopt_tiktok_page,
    verify_tiktok_home_available,
)
from zaliver.tiktok_upload.logutil import emit_tiktok_log, tiktok_entrypoint
from zaliver.tiktok_upload.register import (
    accept_tiktok_cookie_consent_if_present,
    _navigate_page_to,
)

LANGUAGE_PREFERENCES_URL = "https://www.tiktok.com/language/preferences/"
_BIO_MAX_LEN = 80
_NAME_MAX_LEN = 30
_USERNAME_MAX_LEN = 24
_USERNAME_RETRY_MAX = 8
_PAGE_READY_TIMEOUT_MS = 60_000
_SAVE_WAIT_S = 20.0
_RUSSIAN_LANG_RE = re.compile(r"^\s*Русский\s*$")
_YAZYK_RE = re.compile(r"язык", re.IGNORECASE)
_USERNAME_REJECT_RE = re.compile(
    r"(isn.?t available|not available|already|taken|unavailable|"
    r"занят|недоступ|уже использ|уже занят)",
    re.IGNORECASE,
)
_NICKNAME_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
    "янв": 1,
    "фев": 2,
    "мар": 3,
    "апр": 4,
    "мая": 5,
    "май": 5,
    "июн": 6,
    "июл": 7,
    "авг": 8,
    "сен": 9,
    "окт": 10,
    "ноя": 11,
    "дек": 12,
}


class TikTokEditProfileError(RuntimeError):
    """Ошибка редактирования профиля TikTok."""


def _log(message: str) -> None:
    emit_tiktok_log(message, tag="[tt-edit]")


def _page_url(page) -> str:
    try:
        return (page.url or "").strip()
    except Exception:
        return ""


def _popup(page):
    return page.locator('[data-e2e="edit-profile-popup"]').first


def _pause(page, ms: int) -> None:
    try:
        page.wait_for_timeout(ms)
    except Exception:
        time.sleep(ms / 1000.0)


def _read_control_value(locator) -> str:
    try:
        return (locator.input_value(timeout=3_000) or "").strip()
    except Exception:
        pass
    try:
        return (locator.evaluate("el => (el && el.value) || ''") or "").strip()
    except Exception:
        return ""


def _control_disabled(locator) -> bool:
    try:
        if locator.get_attribute("disabled") is not None:
            return True
    except Exception:
        pass
    try:
        aria = (locator.get_attribute("aria-disabled") or "").strip().lower()
        if aria in ("true", "1"):
            return True
    except Exception:
        pass
    try:
        return bool(
            locator.evaluate(
                """(el) => {
                    if (!el) return true;
                    if (el.disabled) return true;
                    if (el.getAttribute('aria-disabled') === 'true') return true;
                    if (el.readOnly) return true;
                    return false;
                }"""
            )
        )
    except Exception:
        return False


def _fill_control(locator, text: str, *, label: str) -> None:
    """Заполнить input/textarea так, чтобы React увидел изменение."""
    locator.wait_for(state="visible", timeout=20_000)
    try:
        locator.click(timeout=5_000)
    except Exception:
        pass

    try:
        locator.fill(text, timeout=15_000)
    except Exception as exc:
        _log(f"Edit profile: {label}.fill не удался: {exc!r}")

    if _read_control_value(locator) != text:
        try:
            locator.evaluate(
                """(el, value) => {
                    const proto = el instanceof HTMLTextAreaElement
                        ? window.HTMLTextAreaElement.prototype
                        : window.HTMLInputElement.prototype;
                    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                    if (setter) setter.call(el, value);
                    else el.value = value;
                    el.dispatchEvent(new InputEvent('input', {
                        bubbles: true,
                        cancelable: true,
                        data: value,
                        inputType: 'insertText',
                    }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                }""",
                text,
            )
        except Exception as exc:
            _log(f"Edit profile: {label} evaluate-fill: {exc!r}")

    if _read_control_value(locator) != text:
        try:
            locator.click(timeout=5_000)
            try:
                locator.press("Control+A")
            except Exception:
                pass
            try:
                locator.fill("")
            except Exception:
                pass
            locator.press_sequentially(text, delay=15, timeout=60_000)
        except Exception as exc:
            _log(f"Edit profile: {label} press_sequentially: {exc!r}")

    deadline = time.monotonic() + 8.0
    actual = ""
    while time.monotonic() < deadline:
        actual = _read_control_value(locator)
        if actual == text:
            break
        _pause(locator.page, 200)

    if actual != text:
        raise TikTokEditProfileError(
            f"{label} не попало в поле "
            f"(ожидали {len(text)} симв., в поле {len(actual)})."
        )
    try:
        locator.evaluate("el => el.blur && el.blur()")
    except Exception:
        pass
    _pause(locator.page, 400)
    _log(f"Edit profile: {label} заполнено ({len(text)} симв.).")


def _sanitize_username(raw: str) -> str:
    s = (raw or "").strip().lstrip("@").lower()
    s = re.sub(r"[^a-z0-9._]", "", s)
    s = re.sub(r"\.{2,}", ".", s).strip(".")
    if len(s) > _USERNAME_MAX_LEN:
        s = s[:_USERNAME_MAX_LEN].rstrip(".")
    return s


def _username_candidate(base: str, *, suffix: int | None = None) -> str:
    base = _sanitize_username(base)
    if not base:
        raise TikTokEditProfileError("Пустой юзернейм после нормализации.")
    if suffix is None:
        return base[:_USERNAME_MAX_LEN]
    suf = str(int(suffix))
    room = _USERNAME_MAX_LEN - len(suf)
    if room < 1:
        return suf[:_USERNAME_MAX_LEN]
    stem = base[:room].rstrip("._")
    if not stem:
        stem = "u"
    return f"{stem}{suf}"[:_USERNAME_MAX_LEN]


def _clip(text: str, limit: int, *, label: str) -> str:
    value = (text or "").strip()
    if len(value) > limit:
        _log(f"Edit profile: {label} обрезано с {len(value)} до {limit} символов.")
        value = value[:limit].rstrip()
    return value


def _open_own_profile(page) -> None:
    """Сайдбар Profile (data-e2e=nav-profile) → своя страница."""
    accept_tiktok_cookie_consent_if_present(page, appear_seconds=2.0)
    nav = page.locator('a[data-e2e="nav-profile"]').first
    try:
        nav.wait_for(state="visible", timeout=25_000)
    except Exception as exc:
        raise TikTokEditProfileError(
            "Не найдена кнопка Profile в сайдбаре (data-e2e=nav-profile) "
            f"(URL={_page_url(page)!r})."
        ) from exc
    href = ""
    try:
        href = (nav.get_attribute("href") or "").strip()
    except Exception:
        href = ""
    _log(f"Edit profile: открываем свой профиль ({href or 'nav-profile'})…")
    try:
        nav.click(timeout=15_000)
    except Exception:
        nav.click(timeout=10_000, force=True)
    entrance = page.locator('button[data-e2e="edit-profile-entrance"]').first
    try:
        entrance.wait_for(state="visible", timeout=45_000)
    except Exception as exc:
        raise TikTokEditProfileError(
            "На своём профиле нет кнопки Edit profile "
            f"(URL={_page_url(page)!r})."
        ) from exc
    _log(f"Edit profile: свой профиль открыт (URL={_page_url(page)!r}).")


def _open_edit_popup(page):
    btn = page.locator('button[data-e2e="edit-profile-entrance"]').first
    _log("Edit profile: открываем модалку Edit profile…")
    try:
        btn.click(timeout=15_000)
    except Exception:
        btn.click(timeout=10_000, force=True)
    popup = _popup(page)
    try:
        popup.wait_for(state="visible", timeout=20_000)
        popup.locator('textarea[data-e2e="edit-profile-bio-input"]').first.wait_for(
            state="visible", timeout=20_000
        )
    except Exception as exc:
        raise TikTokEditProfileError(
            "Модалка Edit profile не открылась "
            f"(URL={_page_url(page)!r})."
        ) from exc
    _pause(page, 400)
    return popup


def _confirm_avatar_crop_if_present(page) -> None:
    """Edit photo поверх Edit profile: зум не трогаем, жмём Apply."""
    popup = _popup(page)
    apply_re = re.compile(r"^\s*(Apply|Применить)\s*$", re.IGNORECASE)
    deadline = time.monotonic() + 8.0
    apply_btn = None
    while time.monotonic() < deadline:
        try:
            buttons = popup.locator("button").filter(has_text=apply_re)
            count = buttons.count()
        except Exception:
            count = 0
        for i in range(count):
            btn = buttons.nth(i)
            try:
                if not btn.is_visible():
                    continue
                e2e = (btn.get_attribute("data-e2e") or "").strip()
                if e2e.startswith("edit-profile-"):
                    continue
                apply_btn = btn
                break
            except Exception:
                continue
        if apply_btn is not None:
            break
        _pause(page, 250)
    if apply_btn is None:
        _log("Edit profile: окно Edit photo не появилось.")
        return
    _log("Edit profile: Edit photo — зум не меняем, нажимаем Apply.")
    try:
        apply_btn.click(timeout=8_000)
    except Exception:
        apply_btn.click(timeout=8_000, force=True)
    gone = time.monotonic() + 8.0
    while time.monotonic() < gone:
        try:
            title = popup.get_by_text(re.compile(r"^\s*Edit photo\s*$", re.I)).first
            if title.count() == 0 or not title.is_visible():
                break
        except Exception:
            break
        _pause(page, 200)
    _pause(page, 400)


def _upload_avatar(page, avatar_path: Path) -> None:
    path = avatar_path.resolve()
    if not path.is_file():
        raise TikTokEditProfileError(f"Файл аватарки не найден: {path}")
    popup = _popup(page)
    inputs = popup.locator('input[type="file"]')
    transferred = False
    try:
        count = inputs.count()
    except Exception:
        count = 0
    for i in range(max(0, count)):
        inp = inputs.nth(i)
        try:
            inp.set_input_files(str(path), timeout=30_000)
            transferred = True
            _log(f"Edit profile: файл аватарки передан в input[{i}].")
            break
        except Exception as exc:
            _log(f"Edit profile: set_input_files input[{i}] не удался: {exc!r}")
    if not transferred:
        edit_icon = popup.locator('[data-e2e="edit-profile-avatar-edit-icon"]').first
        try:
            with page.expect_file_chooser(timeout=20_000) as fc_info:
                edit_icon.click(timeout=10_000)
            fc_info.value.set_files(str(path))
            transferred = True
            _log("Edit profile: файл аватарки выбран через иконку фото.")
        except Exception as exc:
            raise TikTokEditProfileError(
                f"Не удалось передать файл аватарки в Edit profile: {exc!r}"
            ) from exc
    _confirm_avatar_crop_if_present(page)
    _pause(page, 600)


def _username_input(popup):
    return popup.locator('[data-e2e="edit-profile-username-input"] input').first


def _name_box(popup):
    return popup.locator('[data-e2e="edit-profile-name-input"]').first


def _name_input(popup):
    return _name_box(popup).locator("input").first


def _month_number(token: str) -> int | None:
    key = re.sub(r"[^a-zа-яё]", "", (token or "").lower())
    if not key:
        return None
    if key in _NICKNAME_MONTHS:
        return _NICKNAME_MONTHS[key]
    return _NICKNAME_MONTHS.get(key[:3])


def _parse_nickname_available_at(text: str) -> datetime | None:
    """Дата из «You can change it again after Dec 10, 2026»."""
    raw = text or ""
    year = month = day = None
    match = re.search(
        r"\b([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})",
        raw,
    )
    if match:
        month = _month_number(match.group(1))
        day = int(match.group(2))
        year = int(match.group(3))
    if month is None:
        match = re.search(
            r"\b(\d{1,2})\s+([A-Za-zА-Яа-яЁё.]{3,12})\s+(\d{4})",
            raw,
        )
        if match:
            day = int(match.group(1))
            month = _month_number(match.group(2))
            year = int(match.group(3))
    if month is None:
        match = re.search(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})", raw)
        if match:
            day = int(match.group(1))
            month = int(match.group(2))
            year = int(match.group(3))
    if month is None or day is None or year is None:
        return None
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    local_tz = datetime.now().astimezone().tzinfo
    try:
        return datetime(year, month, day, tzinfo=local_tz)
    except ValueError:
        return None


def _read_nickname_lock(popup) -> tuple[bool, datetime | None]:
    """
    Никнейм после смены — не input, а текст:
    «You can change it again after Dec 10, 2026».
    """
    box = _name_box(popup)
    try:
        if box.count() == 0 or not box.is_visible():
            return False, None
    except Exception:
        return False, None
    try:
        inputs = box.locator("input")
        has_input = inputs.count() > 0
        if has_input and not _control_disabled(inputs.first):
            return False, None
    except Exception:
        has_input = False
    tip = ""
    try:
        tip = (box.inner_text(timeout=3_000) or "").strip()
    except Exception:
        tip = ""
    available = _parse_nickname_available_at(tip)
    locked_phrase = bool(
        re.search(r"again after|change it again|можете изменить", tip, re.IGNORECASE)
    )
    if available is None and not locked_phrase and has_input:
        return False, None
    if available is None and not locked_phrase and not has_input:
        return False, None
    when = (
        available.strftime("%d.%m.%Y")
        if available is not None
        else "дата не разобрана"
    )
    _log(f"Edit profile: никнейм только для чтения, снова можно после {when}.")
    return True, available


def _bio_input(popup):
    return popup.locator('textarea[data-e2e="edit-profile-bio-input"]').first


def _username_box(popup):
    return popup.locator('[data-e2e="edit-profile-username-input"]').first


def _read_username_lock(popup) -> tuple[bool, datetime | None]:
    """После смены юзернейм только для чтения: «again after Jan 2, 2027»."""
    box = _username_box(popup)
    try:
        if box.count() == 0 or not box.is_visible():
            return False, None
    except Exception:
        return False, None
    try:
        inputs = box.locator("input")
        has_input = inputs.count() > 0
        if has_input and not _control_disabled(inputs.first):
            return False, None
    except Exception:
        has_input = False
    tip = ""
    try:
        tip = (box.inner_text(timeout=3_000) or "").strip()
    except Exception:
        tip = ""
    available = _parse_nickname_available_at(tip)
    locked_phrase = bool(
        re.search(r"again after|every 30 days|раз в 30|каждые 30", tip, re.IGNORECASE)
    )
    if available is None and not locked_phrase:
        return False, None
    if has_input and available is None and not locked_phrase:
        return False, None
    when = (
        available.strftime("%d.%m.%Y")
        if available is not None
        else "дата не разобрана"
    )
    _log(f"Edit profile: юзернейм только для чтения, снова можно после {when}.")
    return True, available


def _username_rejected(popup) -> bool:
    field = _username_input(popup)
    try:
        aria = (field.get_attribute("aria-invalid") or "").strip().lower()
        if aria == "true":
            return True
    except Exception:
        pass
    try:
        box = popup.locator('[data-e2e="edit-profile-username-input"]').first
        text = (box.inner_text(timeout=2_000) or "")
        tip = popup.locator('[data-e2e="edit-profile-username-tip"]').first
        tip_text = ""
        try:
            if tip.count() > 0:
                tip_text = tip.inner_text(timeout=1_000) or ""
        except Exception:
            tip_text = ""
        extra = text.replace(tip_text, " ")
        if _USERNAME_REJECT_RE.search(extra):
            return True
    except Exception:
        pass
    try:
        error = _username_box(popup).locator("p").filter(
            has_text=re.compile(r"isn.t available|not available|занят", re.I)
        )
        if error.count() > 0 and error.first.is_visible():
            return True
    except Exception:
        pass
    return False


def _username_available(popup) -> bool:
    """Свободный юзернейм: aria-invalid=false и зелёная галочка."""
    field = _username_input(popup)
    try:
        if field.count() == 0 or not field.is_visible():
            return False
        aria = (field.get_attribute("aria-invalid") or "").strip().lower()
        if aria == "true":
            return False
    except Exception:
        return False
    try:
        tick = _username_box(popup).locator("svg").first
        return tick.count() > 0 and tick.is_visible()
    except Exception:
        return False


def _apply_username(page, popup, username: str) -> str:
    base = _sanitize_username(username)
    if len(base) < 2:
        raise TikTokEditProfileError(
            f"Юзернейм {username!r} после очистки короче 2 символов "
            "(буквы, цифры, точка и подчёркивание)."
        )
    field = _username_input(popup)
    current = _read_control_value(field)
    if current.lower() == base.lower():
        _log(f"Edit profile: юзернейм уже {current!r} — смена не нужна.")
        return current

    applied = ""
    for attempt in range(1, _USERNAME_RETRY_MAX + 1):
        if attempt == 1:
            candidate = _username_candidate(base)
        else:
            suffix = random.randint(1, 10_000)
            candidate = _username_candidate(base, suffix=suffix)
            _log(
                f"Edit profile: юзернейм занят — пробуем {candidate!r} "
                f"(попытка {attempt}/{_USERNAME_RETRY_MAX})."
            )
        _fill_control(field, candidate, label="юзернейм")
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            if _username_rejected(popup):
                break
            if _username_available(popup):
                applied = candidate
                break
            _pause(page, 400)
        if applied == candidate and _username_available(popup):
            break
        _log(f"Edit profile: юзернейм {candidate!r} не прошёл проверку.")
        applied = ""

    if not applied:
        raise TikTokEditProfileError(
            f"Не удалось подобрать свободный юзернейм от базы {base!r} "
            f"(попыток: {_USERNAME_RETRY_MAX})."
        )
    _log(f"Edit profile: юзернейм в форме — {applied!r}.")
    return applied


def _apply_name(popup, display_name: str) -> str | None:
    """
    Никнейм (Name).
    Возвращает прежнее значение, если поле изменено.
    None — имя не трогали (пустое, уже такое или поле закрыто лимитом).
    """
    text = _clip(display_name, _NAME_MAX_LEN, label="никнейм")
    if not text:
        return None
    locked, _available = _read_nickname_lock(popup)
    if locked:
        return None
    field = _name_input(popup)
    try:
        if field.count() == 0:
            _log("Edit profile: поле никнейма не найдено — имя не меняем.")
            return None
    except Exception:
        return None
    if _control_disabled(field):
        _log("Edit profile: поле Name недоступно — имя не меняем.")
        return None
    current = _read_control_value(field)
    if current == text:
        _log(f"Edit profile: имя уже {current!r} — смена не нужна.")
        return None
    _fill_control(field, text, label="никнейм")
    return current


def _apply_bio(popup, description: str) -> None:
    text = _clip(description, _BIO_MAX_LEN, label="bio")
    if not text:
        return
    field = _bio_input(popup)
    if _read_control_value(field) == text:
        _log("Edit profile: bio уже совпадает — правка не нужна.")
        return
    _fill_control(field, text, label="bio")


def _save_button(popup):
    return popup.locator('button[data-e2e="edit-profile-save"]').first


def _save_disabled(popup) -> bool:
    return _control_disabled(_save_button(popup))


def _close_edit_popup(page) -> None:
    popup = _popup(page)
    close = popup.locator('[data-e2e="edit-profile-close"]').first
    try:
        if close.count() > 0 and close.is_visible():
            close.click(timeout=5_000)
            _pause(page, 400)
            return
    except Exception:
        pass
    cancel = popup.locator('button[data-e2e="edit-profile-cancel"]').first
    try:
        cancel.click(timeout=5_000)
    except Exception:
        pass
    _pause(page, 400)


def _popup_error_text(page) -> str:
    chunks: list[str] = []
    try:
        alerts = page.locator('[role="alert"]')
        for i in range(min(alerts.count(), 6)):
            item = alerts.nth(i)
            try:
                if not item.is_visible():
                    continue
                in_confirm = bool(
                    item.evaluate(
                        """el => !!el.closest('[data-e2e="set-username-popup"]')"""
                    )
                )
                if in_confirm:
                    continue
                text = (item.inner_text(timeout=1_000) or "").strip()
                if text:
                    chunks.append(text)
            except Exception:
                continue
    except Exception:
        pass
    return " | ".join(chunks)


def _nickname_confirm_visible(page) -> bool:
    popup = page.locator('[data-e2e="set-username-popup"]').first
    try:
        return popup.count() > 0 and popup.is_visible()
    except Exception:
        return False


def _confirm_nickname_change_if_present(page) -> bool:
    """Один и тот же попап: «Set nickname?» (7 дней) или «Set your username?» (30 дней)."""
    if not _nickname_confirm_visible(page):
        return False
    popup = page.locator('[data-e2e="set-username-popup"]').first
    title = ""
    try:
        title = (
            popup.locator('[data-e2e="set-username-popup-title"]').inner_text(timeout=2_000)
            or ""
        ).strip()
    except Exception:
        title = ""
    if re.search(r"username", title, re.IGNORECASE):
        _log("Edit profile: подтверждаем смену юзернейма (раз в 30 дней)…")
    else:
        _log(f"Edit profile: подтверждаем смену ника (раз в 7 дней), окно {title!r}…")
    btn = page.locator('button[data-e2e="set-username-popup-confirm"]').first
    try:
        btn.click(timeout=10_000)
    except Exception:
        btn.click(timeout=8_000, force=True)
    _pause(page, 600)
    return True


def _own_profile_visible(page) -> bool:
    try:
        root = page.locator('[data-e2e="user-page"]').first
        entrance = page.locator('button[data-e2e="edit-profile-entrance"]').first
        return (
            root.count() > 0
            and root.is_visible()
            and entrance.count() > 0
            and entrance.is_visible()
        )
    except Exception:
        return False


def _wait_back_on_own_profile(page) -> None:
    """После Save TikTok закрывает модалку и снова показывает свой профиль."""
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        popup_open = False
        try:
            popup = _popup(page)
            popup_open = popup.count() > 0 and popup.is_visible()
        except Exception:
            popup_open = False
        if not popup_open and _own_profile_visible(page):
            _log("Edit profile: снова открыт свой профиль TikTok.")
            return
        _pause(page, 300)
    raise TikTokEditProfileError(
        "После сохранения не вернулись на страницу своего профиля TikTok "
        f"(URL={_page_url(page)!r})."
    )


def _click_save_and_wait(page) -> None:
    popup = _popup(page)
    btn = _save_button(popup)
    try:
        btn.wait_for(state="visible", timeout=10_000)
    except Exception as exc:
        raise TikTokEditProfileError(
            f"Кнопка Save не найдена в Edit profile (URL={_page_url(page)!r})."
        ) from exc
    if _save_disabled(popup):
        raise TikTokEditProfileError(
            "Кнопка Save осталась неактивной — форма не увидела изменения."
        )
    _log("Edit profile: нажимаем Save…")
    try:
        btn.click(timeout=15_000)
    except Exception:
        try:
            btn.click(timeout=10_000, force=True)
        except Exception as exc:
            raise TikTokEditProfileError(f"Не удалось нажать Save: {exc!r}") from exc

    deadline = time.monotonic() + _SAVE_WAIT_S
    while time.monotonic() < deadline:
        if _confirm_nickname_change_if_present(page):
            continue
        err = _popup_error_text(page)
        if err:
            raise TikTokEditProfileError(f"TikTok не сохранил профиль: {err}")
        try:
            popup_open = popup.count() > 0 and popup.is_visible()
        except Exception:
            popup_open = False
        if not popup_open and _own_profile_visible(page):
            _log("Edit profile: модалка закрылась, открыт свой профиль.")
            return
        _pause(page, 300)

    err = _popup_error_text(page)
    if err:
        raise TikTokEditProfileError(f"TikTok не сохранил профиль: {err}")
    raise TikTokEditProfileError(
        f"После Save модалка Edit profile не закрылась за {_SAVE_WAIT_S:.0f} с "
        f"(URL={_page_url(page)!r})."
    )


def _run_profile_modal_edits(
    page,
    *,
    bio: str,
    avatar: Path | None,
    username: str,
    display_name: str,
    on_nickname_changed=None,
    on_username_changed=None,
) -> str | None:
    """
    Profile → Edit profile → фото, Name, Username, Bio → Save.
    Возвращает применённый юзернейм, если его меняли.
    """
    _open_own_profile(page)
    popup = _open_edit_popup(page)

    if avatar is not None:
        _upload_avatar(page, avatar)
        popup = _popup(page)

    applied: str | None = None
    username_changed = False
    user_locked, user_until = _read_username_lock(popup)
    if user_locked and on_username_changed is not None:
        try:
            on_username_changed(user_until)
        except Exception as exc:
            _log(f"Edit profile: не удалось записать лимит юзернейма: {exc!r}")
    elif username:
        before = ""
        try:
            before = _read_control_value(_username_input(popup))
        except Exception:
            before = ""
        applied = _apply_username(page, popup, username)
        username_changed = bool(applied) and applied.lower() != before.lower()
        popup = _popup(page)

    previous_name: str | None = None
    locked, locked_until = _read_nickname_lock(popup)
    if locked and on_nickname_changed is not None:
        try:
            on_nickname_changed(locked_until)
        except Exception as exc:
            _log(f"Edit profile: не удалось записать лимит ника: {exc!r}")
    elif display_name:
        previous_name = _apply_name(popup, display_name)

    if bio:
        _apply_bio(popup, bio)

    if _save_disabled(popup):
        _log("Edit profile: изменений нет, Save неактивна — закрываем модалку.")
        _close_edit_popup(page)
        _wait_back_on_own_profile(page)
        return applied

    nickname_saved = False
    try:
        _click_save_and_wait(page)
        nickname_saved = previous_name is not None
    except TikTokEditProfileError as exc:
        if previous_name is None:
            raise
        popup = _popup(page)
        try:
            still_open = popup.count() > 0 and popup.is_visible()
        except Exception:
            still_open = False
        if not still_open:
            raise
        _log(
            "Edit profile: сохранение с новым именем не прошло "
            f"({exc}) — возвращаем прежнее имя и сохраняем остальное."
        )
        _fill_control(_name_input(popup), previous_name, label="прежнее имя")
        if _save_disabled(popup):
            _log(
                "Edit profile: после возврата прежнего имени сохранять больше нечего."
            )
            _close_edit_popup(page)
            _wait_back_on_own_profile(page)
            return applied
        _click_save_and_wait(page)
    if nickname_saved and on_nickname_changed is not None:
        try:
            on_nickname_changed(None)
        except Exception as exc:
            _log(f"Edit profile: не удалось записать лимит смены ника: {exc!r}")
    if username_changed and on_username_changed is not None:
        try:
            on_username_changed(None)
        except Exception as exc:
            _log(f"Edit profile: не удалось записать лимит смены юзернейма: {exc!r}")
    return applied


def _change_tiktok_language_to_russian(page) -> None:
    """
    /language/preferences/ → выбрать «Русский» → после обновления страницы
    должно быть слово «язык».
    """
    _log(f"Language: открываем {LANGUAGE_PREFERENCES_URL}")
    _navigate_page_to(page, LANGUAGE_PREFERENCES_URL, label="TikTok language preferences")
    accept_tiktok_cookie_consent_if_present(page, appear_seconds=3.0)

    deadline = time.monotonic() + 45.0
    list_ready = False
    while time.monotonic() < deadline:
        try:
            search = page.locator(
                'input[aria-label="Search input"], '
                'input[aria-label*="Search" i], '
                'input[aria-label*="Поиск" i], '
                'input[placeholder="Search"], '
                'input[placeholder*="Поиск" i]'
            ).first
            if search.count() > 0 and search.is_visible():
                list_ready = True
                break
        except Exception:
            pass
        try:
            if page.locator('[role="button"]').filter(has_text=_RUSSIAN_LANG_RE).count() > 0:
                list_ready = True
                break
        except Exception:
            pass
        try:
            page.wait_for_timeout(250)
        except Exception:
            time.sleep(0.25)
    if not list_ready:
        raise TikTokEditProfileError(
            "Не дождались списка языков на Language preferences "
            f"(URL={_page_url(page)!r})."
        )

    try:
        ru_row = page.locator('[role="button"]').filter(has_text=_RUSSIAN_LANG_RE).first
        checked = ru_row.locator('input[type="checkbox"][aria-checked="true"]')
        if checked.count() > 0:
            _log("Language: «Русский» уже выбран.")
            if _page_has_yazyk(page):
                _log("Language: на странице есть «язык» — ок.")
                return
    except Exception:
        pass

    ru_btn = page.locator('[role="button"]').filter(has_text=_RUSSIAN_LANG_RE).first
    try:
        ru_btn.wait_for(state="visible", timeout=20_000)
    except Exception as exc:
        raise TikTokEditProfileError(
            f"Не найден пункт языка «Русский»: {exc!r}"
        ) from exc

    try:
        if ru_btn.locator('input[aria-checked="true"]').count() > 0:
            _log("Language: «Русский» уже отмечен.")
            if _page_has_yazyk(page):
                return
    except Exception:
        pass

    _log("Language: выбираем «Русский»…")
    try:
        ru_btn.scroll_into_view_if_needed(timeout=8_000)
    except Exception:
        pass
    try:
        ru_btn.click(timeout=15_000)
    except Exception:
        try:
            ru_btn.click(timeout=10_000, force=True)
        except Exception as exc:
            raise TikTokEditProfileError(
                f"Не удалось нажать «Русский»: {exc!r}"
            ) from exc

    if not _wait_page_has_yazyk(page, timeout_s=30.0):
        raise TikTokEditProfileError(
            "После выбора «Русский» на странице не появилось слово «язык» "
            f"(URL={_page_url(page)!r})."
        )
    _log("Language: язык сменён на русский (на странице есть «язык»).")


def _page_has_yazyk(page) -> bool:
    try:
        body = page.locator("body")
        text = (body.inner_text(timeout=5_000) or "")
        return bool(_YAZYK_RE.search(text))
    except Exception:
        pass
    try:
        return page.get_by_text(_YAZYK_RE).count() > 0
    except Exception:
        return False


def _wait_page_has_yazyk(page, *, timeout_s: float = 30.0) -> bool:
    deadline = time.monotonic() + max(3.0, float(timeout_s))
    while time.monotonic() < deadline:
        if _page_has_yazyk(page):
            return True
        try:
            page.wait_for_timeout(400)
        except Exception:
            time.sleep(0.4)
    return _page_has_yazyk(page)


@tiktok_entrypoint
def run_tiktok_edit_profile(
    page,
    *,
    description: str | None = None,
    avatar_path: str | Path | None = None,
    username: str | None = None,
    display_name: str | None = None,
    change_language: bool = False,
    session_login: str = "",
    session_password: str = "",
    session_twofa: str = "",
    profile_id: str | None = None,
    on_nickname_changed=None,
    on_username_changed=None,
) -> str | None:
    """
    Как у YouTube (аватарка, название, описание), в модалке своего профиля TikTok.

    0) Опционально: Language preferences → Русский.
    1) Сайдбар Profile → Edit profile.
    2) Фото, Name (название), Username и Bio → Save.

    Юзернейм и имя пользователя задаются отдельно.
    Возвращает итоговый юзернейм, если его меняли, иначе None.
    """
    bio = (description or "").strip()
    avatar = Path(avatar_path) if avatar_path else None
    if avatar is not None and not avatar.is_file():
        raise TikTokEditProfileError(f"Файл аватарки не найден: {avatar}")
    raw_name = (username or "").strip().lstrip("@")
    want_username = _sanitize_username(raw_name) if raw_name else ""
    shown_name = (display_name or "").strip()
    do_lang = bool(change_language)
    if not bio and avatar is None and not raw_name and not shown_name and not do_lang:
        raise TikTokEditProfileError(
            "Не заданы смена языка, bio, аватарка, юзернейм или имя профиля."
        )

    _log("Edit profile: проверка сессии / главной TikTok…")
    verify_tiktok_home_available(
        page,
        session_login=session_login,
        session_password=session_password,
        session_twofa=session_twofa,
        profile_id=profile_id,
    )
    page = adopt_tiktok_page(page)

    if do_lang:
        _change_tiktok_language_to_russian(page)

    applied: str | None = None
    if bio or avatar is not None or raw_name or shown_name:
        applied = _run_profile_modal_edits(
            page,
            bio=bio,
            avatar=avatar,
            username=want_username,
            display_name=shown_name,
            on_nickname_changed=on_nickname_changed,
            on_username_changed=on_username_changed,
        )

    _log("Edit profile: готово.")
    return applied
