"""Залив видео в TikTok: главная → Upload → Studio → файл → Post."""

from __future__ import annotations

import os
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from zaliver.tiktok_upload.tiktok_availability import (
    verify_tiktok_home_available,
)
from zaliver.tiktok_upload.logutil import emit_tiktok_log, tiktok_entrypoint
from zaliver.tiktok_upload.register import TIKTOK_URL, _navigate_page_to, select_tiktok_personalized_ads_if_present
from zaliver.text_format import (
    BLANK_LINE_BRAILLE,
    blank_line_gap_count,
    preserve_blank_lines,
)

# Playwright при connect_over_cdp шлёт тело файла по CDP и режет ~50 MiB.
# DOM.setFileInputFiles с путями на хосте браузера обходит это.
_PLAYWRIGHT_REMOTE_UPLOAD_LIMIT_BYTES = 50 * 1024 * 1024
_FILE_PICKER_TRANSFER_MS = 1_200_000
# Ожидание следующего UI после клика/файла (IG долго рисует Select Crop).
_ACTION_TIMEOUT_MS = 30_000
_SELECT_CROP_MISSING_ERR = (
    "Кнопка Select Crop не появилась после передачи файла."
)
_NEW_POST_CLICK_ERR = (
    "Не удалось нажать «Upload» в сайдбаре TikTok."
)
_CREATE_PUBLICATION_ERR = (
    "Не удалось выбрать «Публикация» в меню Create."
)
_CREATE_DIALOG_ERR = "Страница загрузки TikTok Studio не открылась."
# Первая попытка Create + одна повторная после reload; затем профиль исключается.
_CREATE_FLOW_RETRY_ATTEMPTS = 2

_NEW_POST_ARIA = (
    "Новая публикация",
    "New post",
    "Create",
    "Создать",
)
# Доступное имя ссылки Create в сайдбаре (в т.ч. collapsed: svg + скрытый «Создать»).
_NEW_POST_LINK_NAME_RE = re.compile(
    r"^(новая\s+публикация|new\s+post|создать|create)$",
    re.I,
)
# Подменю после Create: Post / Live video / Ad (EN) или Публикация / Прямой эфир / Объявление.
_CREATE_MENU_POST_RE = re.compile(r"^(post|публикация)$", re.I)
_CREATE_MENU_POST_ARIA = ("Post", "Публикация")
_CREATE_SUBMENU_OPEN_ARIA = (
    "Post",
    "Публикация",
    "Live video",
    "Прямой эфир",
    "Ad",
    "Объявление",
)
_CREATE_DIALOG_ARIA = (
    "Создание публикации",
    "Create new post",
    "New post",
)
_SELECT_FILE_BTN_RE = re.compile(
    r"выбрать на компьютере|select from computer|select files?|"
    r"select video|select file|"
    r"выбрать видео|выбрать файлы?|загрузить видео",
    re.I,
)
_NEXT_RE = re.compile(r"^\s*(Далее|далее|Next|next)\s*$")
_SHARE_RE = re.compile(r"^\s*(Поделиться|поделиться|Share|share)\s*$")
_OK_DISMISS_RE = re.compile(
    r"^(ок|ok|понятно|хорошо|ясно|got it)$", re.I
)
_DONE_RE = re.compile(r"^(done|готово)$", re.I)
_POST_SHARED_ARIA = (
    "Post shared",
    "Reel shared",
    "Публикация отправлена",
    "Видео опубликовано",
    "Ролик опубликован",
    "Reel опубликован",
    "Видео Reels опубликовано",
    "Ваше видео Reels опубликовано",
)
_POST_SHARED_HEADING_RE = re.compile(
    r"reel shared|post shared|your reel has been shared|"
    r"публикация отправлена|рилс опубликован|"
    r"видео опубликовано|ролик опубликован|"
    r"ваше видео(?:\s+reels)?\s+опубликовано|"
    r"видео\s+reels\s+опубликовано",
    re.I,
)
# Ошибка после Share: «Не удалось разместить публикацию» + кнопка «Повторить».
_POST_FAILED_HEADING_RE = re.compile(
    r"не удалось разместить публикацию|"
    r"could(?:\s+not|n't)\s+(?:share|post)|"
    r"unable to (?:share|post)|"
    r"your post could not be shared|"
    r"we could(?:\s+not|n't)\s+post",
    re.I,
)
_POST_FAILED_ARIA_RE = re.compile(
    r"произошла ошибка|something went wrong|повторите попытку|please try again",
    re.I,
)
_RETRY_BTN_RE = re.compile(r"^(повторить|retry|try again)$", re.I)
_REEL_HREF_RE = re.compile(r"/reel/([^/?#]+)/?", re.I)
_TT_VIDEO_HREF_RE = re.compile(r"/@([^/?#]+)/video/(\d{8,})", re.I)
_TURN_ON_BTN_RE = re.compile(
    r"turn\s*on|enable|включить",
    re.I,
)
_GOT_IT_BTN_RE = re.compile(
    r"got\s*it|понятно|хорошо|ясно",
    re.I,
)
_CONTENT_LIMIT_TITLE_RE = re.compile(
    r"на контент могут быть наложены ограничения|"
    r"content may be restricted|"
    r"restrictions may apply",
    re.I,
)
_CHECKING_PROGRESS_RE = re.compile(
    r"checking in progress|"
    r"copyright check in progress|"
    r"checking copyright.{0,40}progress|"
    r"проверк[аи].{0,40}процессе|"
    r"ид[её]т проверка|"
    r"проверка выполняется|"
    r"проверяем(?:\s|$)",
    re.I,
)
_CHECKING_OK_RE = re.compile(
    r"проблем не обнаружено|"
    r"проблем не найдено|"
    r"нарушений не обнаружено|"
    r"no (?:issues|problems) (?:found|detected)|"
    r"no copyright (?:issues|problems)|"
    r"copyright check (?:passed|complete)|"
    r"didn['’]?t find (?:any )?(?:issues|problems)",
    re.I,
)
_POST_BTN_RE = re.compile(
    r"^\s*(post|опубликовать|разместить)\s*$",
    re.I,
)
_SCHEDULE_BTN_RE = re.compile(
    r"^\s*(запланировать|schedule)\s*$",
    re.I,
)
_ALLOW_SCHEDULE_RE = re.compile(r"^\s*(разрешить|allow)\s*$", re.I)
_TT_MONTHS = {
    "январ": 1,
    "феврал": 2,
    "март": 3,
    "апрел": 4,
    "ма": 5,
    "июн": 6,
    "июл": 7,
    "август": 8,
    "сентябр": 9,
    "октябр": 10,
    "ноябр": 11,
    "декабр": 12,
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}


class TikTokReelsUploadError(RuntimeError):
    """Ошибка сценария залива Тиктоков."""


def _log(message: str) -> None:
    emit_tiktok_log(message, tag="[tiktok]")


def _cdp_chrome_file_path(local_path: str) -> str:
    p = Path(local_path).expanduser().resolve()
    return os.path.normpath(str(p))


def _validate_video_file_path(video_path: str | Path) -> Path:
    p = Path(video_path).expanduser()
    deadline = time.monotonic() + 12.0
    last_err: Exception | None = None
    while True:
        try:
            if p.is_file():
                return p
        except Exception as e:
            last_err = e
        if time.monotonic() >= deadline:
            raise TikTokReelsUploadError(
                f"Видеофайл не найден/не доступен: {video_path!r}. "
                f"expanded={str(p)!r}, last_stat_err={last_err!r}"
            )
        time.sleep(0.25)


def _new_post_svg_locator(page):
    """Любой svg «Новая публикация» / New post / Create / Создать."""
    loc = page.locator(f'svg[aria-label="{_NEW_POST_ARIA[0]}"]')
    for aria in _NEW_POST_ARIA[1:]:
        loc = loc.or_(page.locator(f'svg[aria-label="{aria}"]'))
    return loc


def _new_post_nav_link_locator(page):
    """
    Альтернативный сайдбар: плюсик в <a href="#" role="link"> (_a6hd),
    часто внутри span[aria-describedby] + скрытый текст «Создать».
    """
    svg = _new_post_svg_locator(page)
    by_svg = (
        page.locator('a[role="link"][href="#"]').filter(has=svg)
        .or_(page.locator("a._a6hd").filter(has=svg))
        .or_(page.locator('span[aria-describedby] a[role="link"]').filter(has=svg))
    )
    by_name = page.get_by_role("link", name=_NEW_POST_LINK_NAME_RE)
    return by_svg.or_(by_name)


def _is_hash_nav_link(locator) -> bool:
    """True для <a href="#" role="link"> (Create / пункты меню Create)."""
    try:
        return bool(
            locator.evaluate(
                """(el) => {
                    const a = el.closest
                        ? (el.closest('a[role="link"], a._a6hd, a[href]') || el)
                        : el;
                    if (!a || !a.tagName) return false;
                    if (String(a.tagName).toUpperCase() !== 'A') return false;
                    const href = (a.getAttribute('href') || '').trim();
                    return href === '#' || href === '';
                }"""
            )
        )
    except Exception:
        return False


def _click_new_post_element(page, target, *, label: str = "") -> str:
    """Клик по кнопке/ссылке Create; для href=\"#\" — несколько стратегий."""
    shown = (label or "").strip() or "Новая публикация"

    def _press_enter() -> None:
        target.focus()
        page.keyboard.press("Enter")

    def _settled() -> bool:
        # Короткий опрос: мастер / подменю Post после Create.
        deadline = time.monotonic() + 0.55
        while time.monotonic() < deadline:
            if _create_flow_started(page):
                return True
            try:
                page.wait_for_timeout(70)
            except Exception:
                time.sleep(0.07)
        return False

    # Для <a href="#"> React иногда игнорирует один synthetic click —
    # пробуем DOM-события, force click и Enter.
    if _is_hash_nav_link(target):
        strategies: tuple[tuple[str, Any], ...] = (
            ("dom", lambda: _dom_click(target)),
            ("force", lambda: target.click(timeout=5_000, force=True)),
            ("enter", _press_enter),
        )
    else:
        strategies = (
            ("dom", lambda: _dom_click(target)),
            ("force", lambda: target.click(timeout=5_000, force=True)),
        )
    last_err: Exception | None = None
    hash_link = _is_hash_nav_link(target)
    for name, fn in strategies:
        try:
            fn()
        except Exception as e:
            last_err = e
            continue
        if name != "dom":
            _log(f"TikToks upload: клик Create через {name}.")
        if not hash_link:
            return shown
        if _settled():
            return shown
        _log(
            f"TikToks upload: после Create ({name}) UI не открылся — "
            "другая стратегия…"
        )
    if last_err is not None and not hash_link:
        raise last_err
    # Hash-link: клики без исключения, но UI мог открыться с задержкой.
    return shown


def _click_new_post_target(page, svg) -> str:
    """Клик по svg или кликабельному предку. Возвращает aria-label для лога."""
    label = ""
    try:
        label = (svg.get_attribute("aria-label") or "").strip()
    except Exception:
        label = ""
    clickable = svg.locator(
        "xpath=ancestor::*[@role='button' or @role='link' or self::a or self::button][1]"
    )
    # DOM/JS клик: на фоновой вкладке Playwright visible/force по координатам
    # часто бесполезен — кликаем сам узел.
    try:
        target = clickable.first if clickable.count() else svg
    except Exception:
        target = svg
    try:
        return _click_new_post_element(page, target, label=label)
    except Exception:
        try:
            return _click_new_post_element(page, svg, label=label)
        except Exception:
            svg.click(timeout=5_000, force=True)
            return label or "Новая публикация"


def _try_click_new_post_once(page, *, appear_timeout_ms: float = 250) -> bool:
    """
    Одна попытка: дождаться кнопки в DOM (attached) и кликнуть.
    Не требуем visible — фоновые вкладки часто «невидимы» для Playwright.
    """
    wait_ms = max(50, int(appear_timeout_ms))

    # 1) Классика: svg[aria-label=…] → кликабельный предок.
    try:
        svg = _new_post_svg_locator(page).first
        svg.wait_for(state="attached", timeout=wait_ms)
        label = _click_new_post_target(page, svg)
        _log(f"TikToks upload: клик по «{label}».")
        return True
    except Exception:
        pass

    # 2) Альтернативный дизайн: <a href="#" role="link" class="_a6hd"> + плюсик.
    try:
        link = _new_post_nav_link_locator(page).first
        link.wait_for(state="attached", timeout=min(400, wait_ms))
        label = ""
        try:
            svg = link.locator("svg[aria-label]").first
            if int(svg.count()) > 0:
                label = (svg.get_attribute("aria-label") or "").strip()
        except Exception:
            label = ""
        shown = label or "Новая публикация"
        _click_new_post_element(page, link, label=shown)
        _log(f"TikToks upload: клик по ссылке Create (nav href=# «{shown}»).")
        return True
    except Exception:
        pass

    # 3) Fallback: любой svg с title «Новая публикация».
    try:
        titled = page.locator("svg title").filter(
            has_text=re.compile(r"новая публикация|new post|создать|create", re.I)
        )
        if int(titled.count()) <= 0:
            return False
        svg = titled.first.locator("xpath=ancestor::svg[1]")
        try:
            svg.wait_for(state="attached", timeout=min(400, wait_ms))
        except Exception:
            if int(svg.count()) <= 0:
                return False
        _click_new_post_target(page, svg)
        _log("TikToks upload: клик по svg через <title>.")
        return True
    except Exception:
        return False


def _create_submenu_svg_locator(page):
    """Иконки пунктов выпадающего меню Create (Post / Live / Ad)."""
    loc = page.locator(f'svg[aria-label="{_CREATE_SUBMENU_OPEN_ARIA[0]}"]')
    for aria in _CREATE_SUBMENU_OPEN_ARIA[1:]:
        loc = loc.or_(page.locator(f'svg[aria-label="{aria}"]'))
    return loc


def _create_menu_post_svg_locator(page):
    """Только пункт Post / Публикация в меню Create."""
    loc = page.locator(f'svg[aria-label="{_CREATE_MENU_POST_ARIA[0]}"]')
    for aria in _CREATE_MENU_POST_ARIA[1:]:
        loc = loc.or_(page.locator(f'svg[aria-label="{aria}"]'))
    return loc


def _create_menu_post_link_locator(page):
    """
    Ссылка «Публикация» / Post в flyout после Create
    (рядом с «Прямой эфир» / «Объявление»).
    """
    svg = _create_menu_post_svg_locator(page)
    return (
        page.locator('a[role="link"][href="#"]').filter(has=svg)
        .or_(page.get_by_role("link", name=_CREATE_MENU_POST_RE))
        .or_(
            page.locator('a[role="link"]').filter(
                has_text=re.compile(r"^\s*(публикация|post)\s*$", re.I)
            )
        )
    )


def _create_flow_started(page) -> bool:
    """После клика Create: диалог, кроп/подпись или подменю Create (быстрый опрос)."""
    try:
        dlg = _create_dialog_locator(page)
        n = int(dlg.count())
        for i in range(min(n, 4)):
            try:
                if dlg.nth(i).is_visible(timeout=50):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    try:
        crop = page.locator(_CROP_BTN_SVG_SEL)
        n = int(crop.count())
        for i in range(min(n, 3)):
            try:
                if crop.nth(i).is_visible(timeout=40):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    try:
        cap = page.locator(_CAPTION_FIELD_CSS)
        n = int(cap.count())
        for i in range(min(n, 3)):
            try:
                if cap.nth(i).is_visible(timeout=40):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    # Flyout открыт: Публикация / Прямой эфир / Объявление (или EN).
    try:
        menu = _create_submenu_svg_locator(page)
        n = int(menu.count())
        for i in range(min(n, 6)):
            try:
                el = menu.nth(i)
                try:
                    if el.is_visible(timeout=40):
                        return True
                except Exception:
                    pass
                fly = el.locator(
                    "xpath=ancestor::div[@aria-hidden='false'][1]"
                )
                if int(fly.count()) > 0:
                    return True
            except Exception:
                continue
    except Exception:
        pass
    try:
        link = _create_menu_post_link_locator(page)
        n = int(link.count())
        for i in range(min(n, 3)):
            try:
                el = link.nth(i)
                if el.is_visible(timeout=40):
                    return True
                fly = el.locator(
                    "xpath=ancestor::div[@aria-hidden='false'][1]"
                )
                if int(fly.count()) > 0:
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _create_wizard_already_open(page) -> bool:
    """Мастер создания реально виден — повторный Create даст «Отменить»."""
    try:
        dlg = _create_dialog_locator(page)
        n = int(dlg.count())
        for i in range(min(n, 4)):
            try:
                if dlg.nth(i).is_visible(timeout=300):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    # Только видимые маркеры кропа/подписи (скрытый DOM прошлого залива — не считаем).
    try:
        crop = page.locator(_CROP_BTN_SVG_SEL)
        n = int(crop.count())
        for i in range(min(n, 3)):
            try:
                if crop.nth(i).is_visible(timeout=200):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    try:
        cap = page.locator(_CAPTION_FIELD_CSS)
        n = int(cap.count())
        for i in range(min(n, 3)):
            try:
                if cap.nth(i).is_visible(timeout=200):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _dismiss_discard_create_dialog(page, *, prefer_keep: bool = False) -> None:
    """Закрыть «Отменить публикацию?» / Discard post, если всплыл."""
    discard_re = re.compile(
        r"отменить|discard|leave|удалить|delete\s*post|не\s*сохранять|"
        r"выйти|throw\s*away|unsaved",
        re.I,
    )
    keep_re = re.compile(
        r"продолжить\s*редактирование|continue\s*editing|остаться|keep\s*editing",
        re.I,
    )
    if prefer_keep:
        try:
            keep = page.locator('[role="dialog"]').get_by_role("button", name=keep_re)
            if keep.count() and keep.first.is_visible(timeout=400):
                _dom_click(keep.first)
                page.wait_for_timeout(300)
                _log(
                    "TikToks upload: диалог отмены — продолжаем редактирование."
                )
                return
        except Exception:
            pass
    try:
        btn = page.locator('[role="dialog"]').get_by_role("button", name=discard_re)
        if btn.count() and btn.first.is_visible(timeout=400):
            _dom_click(btn.first)
            page.wait_for_timeout(400)
            _log("TikToks upload: закрыли диалог отмены публикации.")
    except Exception:
        pass


def _click_new_post_in_sidebar(page, *, max_seconds: float = 90.0) -> None:
    """Сайдбар главной: svg «Новая публикация» / New post → открыть диалог создания."""
    # Хвост прошлого залива на этой вкладке.
    _dismiss_discard_create_dialog(page, prefer_keep=False)
    if _create_wizard_already_open(page):
        _log(
            "TikToks upload: мастер создания уже открыт — "
            "«Новая публикация» не нажимаем (иначе «Отменить»)."
        )
        return

    _log("TikToks upload: ищем кнопку «Новая публикация» в сайдбаре…")
    deadline = time.monotonic() + max(10.0, float(max_seconds))
    last_url = ""
    poll_chunk_ms = 300.0
    while time.monotonic() < deadline:
        if _create_flow_started(page):
            _dismiss_discard_create_dialog(page, prefer_keep=True)
            _log("TikToks upload: мастер/меню Create открыто.")
            return
        try:
            last_url = (page.url or "").strip()
        except Exception:
            last_url = ""
        remaining_ms = max(50.0, (deadline - time.monotonic()) * 1000.0)
        chunk = min(poll_chunk_ms, remaining_ms)
        if not _try_click_new_post_once(page, appear_timeout_ms=chunk):
            continue
        # Клик «успешен», но на _a6hd/href=# UI может открыться с задержкой.
        settle_until = time.monotonic() + 1.8
        while time.monotonic() < settle_until:
            if _create_flow_started(page):
                _dismiss_discard_create_dialog(page, prefer_keep=True)
                return
            try:
                page.wait_for_timeout(100)
            except Exception:
                time.sleep(0.1)
        _log(
            "TikToks upload: после клика Create UI не открылся — "
            "повторяем (в т.ч. nav href=#)…"
        )

    if _create_flow_started(page):
        return
    raise TikTokReelsUploadError(
        _NEW_POST_CLICK_ERR + (f" URL={last_url!r}" if last_url else "")
    )


def _try_click_create_submenu_once(page) -> bool:
    """Быстрый клик Post/Публикация в выпадающем меню Create (без долгих wait)."""
    # 1) Ссылка flyout: «Публикация» рядом с «Прямой эфир» / «Объявление».
    try:
        links = _create_menu_post_link_locator(page)
        n = int(links.count())
        for i in range(min(n, 4)):
            link = links.nth(i)
            open_fly = False
            try:
                if link.is_visible(timeout=40):
                    open_fly = True
            except Exception:
                pass
            if not open_fly:
                try:
                    fly = link.locator(
                        "xpath=ancestor::div[@aria-hidden='false'][1]"
                    )
                    open_fly = int(fly.count()) > 0
                except Exception:
                    open_fly = False
            if not open_fly:
                continue
            try:
                _dom_click(link)
            except Exception:
                link.click(timeout=4_000, force=True)
            _log("TikToks upload: в меню Create выбрали «Публикация» (link).")
            return True
    except Exception:
        pass

    # 2) svg[aria-label=Post|Публикация] → кликабельный предок.
    try:
        svgs = _create_menu_post_svg_locator(page)
        n = int(svgs.count())
    except Exception:
        return False
    menu_svg = None
    for i in range(min(n, 4)):
        cand = svgs.nth(i)
        try:
            if cand.is_visible(timeout=40):
                menu_svg = cand
                break
        except Exception:
            pass
        try:
            fly = cand.locator(
                "xpath=ancestor::div[@aria-hidden='false'][1]"
            )
            if int(fly.count()) > 0:
                menu_svg = cand
                break
        except Exception:
            continue
    if menu_svg is None:
        return False
    clickable = menu_svg.locator(
        "xpath=ancestor::*[@role='button' or @role='link' "
        "or self::a or self::button][1]"
    )
    try:
        target = clickable.first if clickable.count() else menu_svg
    except Exception:
        target = menu_svg
    try:
        _dom_click(target)
    except Exception:
        try:
            target.click(timeout=4_000, force=True)
        except Exception:
            try:
                menu_svg.click(timeout=4_000, force=True)
            except Exception:
                return False
    try:
        label = (menu_svg.get_attribute("aria-label") or "").strip() or "Post"
    except Exception:
        label = "Post"
    _log(f"TikToks upload: в меню Create выбрали «{label}».")
    return True


def _click_create_submenu_post_if_present(
    page, *, timeout_ms: float = 4_000
) -> bool:
    """
    После Create иногда выпадает меню
    (Post / Live video / Ad или Публикация / Прямой эфир / Объявление).
    Кликаем Post / Публикация; если сразу открылся диалог — выходим быстро.
    Если меню висит, а «Публикация» не находится — ошибка (reload + повтор).
    """
    deadline = time.monotonic() + max(0.3, float(timeout_ms) / 1000.0)
    clicked_post = False
    while time.monotonic() < deadline:
        try:
            if _create_dialog_locator(page).first.is_visible(timeout=80):
                return False
        except Exception:
            pass

        if _try_click_create_submenu_once(page):
            clicked_post = True
            # Даём диалогу появиться; при пустом клике повторим.
            settle_until = time.monotonic() + 0.9
            while time.monotonic() < settle_until:
                try:
                    if _create_dialog_locator(page).first.is_visible(timeout=60):
                        return True
                except Exception:
                    pass
                try:
                    page.wait_for_timeout(80)
                except Exception:
                    time.sleep(0.08)
            # Клик был, диалога ещё нет — возможно нужен повтор.
            continue

        time.sleep(0.05)

    try:
        if _create_dialog_locator(page).first.is_visible(timeout=80):
            return clicked_post
    except Exception:
        pass
    if (
        not clicked_post
        and not _create_wizard_already_open(page)
        and _create_flow_started(page)
    ):
        raise TikTokReelsUploadError(_CREATE_PUBLICATION_ERR)
    return clicked_post

def _create_dialog_locator(page):
    parts = [
        page.locator(f'[role="dialog"][aria-label="{aria}"]')
        for aria in _CREATE_DIALOG_ARIA
    ]
    loc = parts[0]
    for p in parts[1:]:
        loc = loc.or_(p)
    return loc.or_(
        page.locator('[role="dialog"]').filter(
            has=page.get_by_role(
                "heading",
                name=re.compile(r"создание публикации|create new post|new post", re.I),
            )
        )
    )


def _wait_create_dialog(page, *, timeout_ms: float = 90_000) -> Any:
    dialog = _create_dialog_locator(page)
    # Как раньше: ждём visible, иначе CDP setFile до гидрации → залипает
    # экран «Выбрать на компьютере» поверх уже смонтированной обрезки.
    # Fallback attached — только для фоновых вкладок multi-tab.
    try:
        dialog.first.wait_for(
            state="visible", timeout=min(_ACTION_TIMEOUT_MS, timeout_ms)
        )
    except Exception:
        try:
            dialog.first.wait_for(state="attached", timeout=timeout_ms)
        except Exception as e:
            raise TikTokReelsUploadError(
                f"{_CREATE_DIALOG_ERR} {e!r}"
            ) from e
        _log(
            "TikToks upload: диалог создания в DOM (attached) — "
            "visible не дождались (фон?)."
        )
    else:
        _log("TikToks upload: диалог «Создание публикации» открыт.")
    return dialog


def _create_file_input_locator(dialog):
    """form > input[type=file] внутри диалога создания."""
    return (
        dialog.locator('form input[type="file"]')
        .or_(dialog.locator('input[type="file"][accept*="video"]'))
        .or_(dialog.locator('input[type="file"]'))
    )


_ZALIVER_FILE_INPUT_MARK = "data-zaliver-reels-file"


def _cdp_set_file_input_on_target_once(
    target,
    files_path: str,
    *,
    prefer_selector: str | None = None,
) -> bool:
    """Одна попытка DOM.setFileInputFiles на Page|Frame."""
    ctx = getattr(target, "context", None) or target.page.context
    session = None
    search_id: str | None = None
    try:
        session = ctx.new_cdp_session(target)
        session.send("DOM.enable", {})

        doc_params: dict = {"depth": -1}
        try:
            snap = session.send("DOM.getDocument", {**doc_params, "pierce": True})
        except Exception:
            snap = session.send("DOM.getDocument", doc_params)
        root_id = int((snap.get("root") or {}).get("nodeId") or 0)
        selectors: tuple[str, ...] = (
            'form input[type="file"]',
            'input[type="file"][accept*="video"]',
            'input[type="file"]',
        )
        if prefer_selector:
            selectors = (prefer_selector,) + tuple(
                s for s in selectors if s != prefer_selector
            )
        if root_id > 0:
            for sel in selectors:
                try:
                    qs = session.send(
                        "DOM.querySelector", {"nodeId": root_id, "selector": sel}
                    )
                except Exception as qe:
                    _log(f"TikToks upload: CDP querySelector({sel!r}): {qe!r}")
                    continue
                nid = int(qs.get("nodeId") or 0)
                if nid <= 0:
                    continue
                try:
                    session.send(
                        "DOM.setFileInputFiles",
                        {"nodeId": nid, "files": [files_path]},
                    )
                    _log(
                        f"TikToks upload: CDP querySelector({sel!r}) → setFileInputFiles ок."
                    )
                    return True
                except Exception as e:
                    _log(
                        f"TikToks upload: setFileInputFiles после querySelector({sel!r}): {e!r}"
                    )
                    continue

        session.send("Runtime.enable", {})

        def _discard() -> None:
            nonlocal search_id
            if search_id is None:
                return
            try:
                session.send("DOM.discardSearchResults", {"searchId": search_id})
            except Exception:
                pass
            search_id = None

        params: dict = {"query": prefer_selector or 'input[type="file"]'}
        try:
            search = session.send(
                "DOM.performSearch",
                {**params, "includeUserAgentShadowDOM": True},
            )
        except Exception:
            search = session.send("DOM.performSearch", params)
        search_id = search.get("searchId")
        count = int(search.get("resultCount") or 0)
        node_id: int | None = None
        if search_id is not None and count > 0:
            nodes = session.send(
                "DOM.getSearchResults",
                {"searchId": search_id, "fromIndex": 0, "toIndex": count},
            )
            ids = nodes.get("nodeIds") or []
            if ids:
                node_id = int(ids[0])

        if node_id is None:
            _discard()
            expr = r"""(() => {
                const find = (root) => {
                    const q = root.querySelector(
                        'form input[type="file"], input[type="file"]'
                    );
                    if (q) return q;
                    const all = root.querySelectorAll('*');
                    for (let i = 0; i < all.length; i++) {
                        const el = all[i];
                        if (el.shadowRoot) {
                            const r = find(el.shadowRoot);
                            if (r) return r;
                        }
                    }
                    return null;
                };
                return find(document);
            })()"""
            ev = session.send(
                "Runtime.evaluate",
                {"expression": expr, "returnByValue": False, "awaitPromise": False},
            )
            if ev.get("exceptionDetails"):
                _log(
                    f"TikToks upload: CDP Runtime.evaluate — {ev.get('exceptionDetails')!r}"
                )
                return False
            res = ev.get("result") or {}
            if res.get("subtype") != "node" or not res.get("objectId"):
                _log("TikToks upload: CDP — input[type=file] не найден.")
                return False
            rn = session.send("DOM.requestNode", {"objectId": res["objectId"]})
            node_id = int(rn.get("nodeId") or 0) or None

        if node_id is None:
            _discard()
            return False

        try:
            session.send(
                "DOM.setFileInputFiles", {"nodeId": node_id, "files": [files_path]}
            )
        except Exception as e:
            _log(f"TikToks upload: CDP DOM.setFileInputFiles отклонён: {e!r}")
            _discard()
            return False
        _discard()
        _log("TikToks upload: DOM.setFileInputFiles (CDP, локальный путь) выполнен.")
        return True
    except Exception as e:
        _log(f"TikToks upload: CDP исключение на цели {type(target).__name__}: {e!r}")
        return False
    finally:
        if search_id is not None and session is not None:
            try:
                session.send("DOM.discardSearchResults", {"searchId": search_id})
            except Exception:
                pass
        if session is not None:
            try:
                session.detach()
            except Exception:
                pass


def _set_file_input_via_cdp(
    page,
    preferred_frame,
    resolved_local_path: str,
    *,
    prefer_selector: str | None = None,
) -> bool:
    files_path = _cdp_chrome_file_path(resolved_local_path)
    order: list = []
    seen: set[int] = set()

    def _add(t) -> None:
        if t is None:
            return
        k = id(t)
        if k in seen:
            return
        seen.add(k)
        order.append(t)

    _add(preferred_frame)
    _add(page)
    try:
        mf = page.main_frame
        _add(mf() if callable(mf) else mf)
    except Exception:
        pass
    try:
        frames = page.frames
        frames_iter = frames() if callable(frames) else frames
        for fr in frames_iter:
            _add(fr)
    except Exception:
        pass

    _log(f"TikToks upload: CDP — целей в очереди: {len(order)}")
    for i, tgt in enumerate(order):
        _log(
            f"TikToks upload: CDP setFileInputFiles — цель {i + 1}/{len(order)} "
            f"({type(tgt).__name__})…"
        )
        if _cdp_set_file_input_on_target_once(
            tgt, files_path, prefer_selector=prefer_selector
        ):
            return True
    return False


def _mark_dialog_file_input(dialog) -> str | None:
    """Пометить input файла в диалоге Create — CDP не возьмёт чужой input на странице."""
    loc = _create_file_input_locator(dialog)
    try:
        if not loc.count():
            return None
        loc.first.evaluate(
            """(el, attr) => {
              document.querySelectorAll('[' + attr + ']').forEach(
                n => n.removeAttribute(attr)
              );
              el.setAttribute(attr, '1');
            }""",
            _ZALIVER_FILE_INPUT_MARK,
        )
        return f'input[{_ZALIVER_FILE_INPUT_MARK}="1"]'
    except Exception as e:
        _log(f"TikToks upload: не удалось пометить file input: {e!r}")
        return None


def _dismiss_info_dialogs(page) -> None:
    """OK / «Понятно» на подсказках вроде «видеопубликации теперь как Reels»."""
    try:
        dlg = page.locator('[role="dialog"]')
        if not dlg.count():
            return
        btn = dlg.get_by_role("button", name=_OK_DISMISS_RE).first
        if btn.count() and btn.is_visible(timeout=120):
            btn.click(timeout=3_000)
            page.wait_for_timeout(150)
            _log("TikToks upload: закрыт информационный диалог.")
    except Exception:
        pass


def _attach_video_file(
    page, dialog, video_path: Path, *, keep_in_background: bool = False
) -> None:
    try:
        resolved = str(video_path.resolve())
    except OSError:
        resolved = str(video_path)
    try:
        sz = video_path.stat().st_size
    except OSError:
        sz = -1
    _log(
        f"TikToks upload: передаём файл resolved={resolved!r}, size={sz} "
        "(CDP DOM.setFileInputFiles)…"
    )

    if not keep_in_background:
        try:
            page.bring_to_front()
        except Exception:
            pass

    _wait_studio_file_picker(page)
    file_input = _create_file_input_locator(dialog)
    try:
        if int(file_input.count()) <= 0:
            file_input = _create_file_input_locator(page)
    except Exception:
        file_input = _create_file_input_locator(page)
    preferred_frame = page
    try:
        if file_input.count():
            preferred_frame = file_input.first.element_handle().owner_frame() or page
    except Exception:
        preferred_frame = page

    prefer_sel = _mark_dialog_file_input(dialog) or _mark_dialog_file_input(page)
    if prefer_sel:
        _log(f"TikToks upload: file input помечен для CDP: {prefer_sel}")

    file_submitted = False
    cdp_deadline = time.monotonic() + 45.0
    cdp_attempt = 0
    while time.monotonic() < cdp_deadline and not file_submitted:
        cdp_attempt += 1
        if cdp_attempt > 1:
            _wait_studio_file_picker(page, timeout_s=20.0)
            prefer_sel = (
                _mark_dialog_file_input(dialog)
                or _mark_dialog_file_input(page)
                or prefer_sel
            )
            try:
                if file_input.count():
                    preferred_frame = (
                        file_input.first.element_handle().owner_frame() or page
                    )
            except Exception:
                preferred_frame = page
            _log(
                f"TikToks upload: повтор CDP setFileInputFiles "
                f"(попытка {cdp_attempt})…"
            )
        if _set_file_input_via_cdp(
            page, preferred_frame, resolved, prefer_selector=prefer_sel
        ):
            file_submitted = True
            break
        try:
            page.wait_for_timeout(500)
        except Exception:
            time.sleep(0.5)
    if not file_submitted:
        _log(
            "TikToks upload: CDP не удался — fallback file chooser / set_input_files…"
        )
        select_btn = (
            page.get_by_role("button", name=_SELECT_FILE_BTN_RE)
            .or_(page.locator('[data-e2e="select_video_button"]'))
            .or_(dialog.get_by_role("button", name=_SELECT_FILE_BTN_RE))
            .or_(dialog.locator("button").filter(has_text=_SELECT_FILE_BTN_RE))
        )
        last_err: Exception | None = None
        for attempt in range(1, 4):
            try:
                _log(f"TikToks upload: file chooser… (попытка {attempt}/3)")
                with page.expect_file_chooser(timeout=240_000) as fc_info:
                    if select_btn.count() and select_btn.first.is_visible(timeout=4_000):
                        select_btn.first.click(timeout=60_000)
                    else:
                        # Скрытый input — клик через evaluate может не открыть chooser;
                        # пробуем set_input_files напрямую ниже.
                        raise RuntimeError("select button not visible")
                fc_info.value.set_files(resolved, timeout=_FILE_PICKER_TRANSFER_MS)
                file_submitted = True
                last_err = None
                break
            except Exception as e:
                last_err = e
                try:
                    file_input.first.set_input_files(
                        resolved, timeout=_FILE_PICKER_TRANSFER_MS
                    )
                    file_submitted = True
                    last_err = None
                    break
                except Exception as e2:
                    last_err = e2
                    err_t = str(e2).lower()
                    if "50" in err_t and "mb" in err_t:
                        raise TikTokReelsUploadError(
                            "Видео слишком велико для передачи через Playwright по CDP; "
                            "обход через DOM.setFileInputFiles не удался."
                        ) from e2
                    page.wait_for_timeout(500)
        if not file_submitted and last_err is not None:
            raise TikTokReelsUploadError(
                f"Не удалось передать файл в диалог создания: {last_err!r}"
            ) from last_err

    if sz > _PLAYWRIGHT_REMOTE_UPLOAD_LIMIT_BYTES and not file_submitted:
        raise TikTokReelsUploadError(
            f"Файл {sz} байт не передан (лимит Playwright ~50 MiB без CDP)."
        )

    page.wait_for_timeout(800)
    _dismiss_info_dialogs(page)
    _log(f"TikToks upload: файл передан — {video_path.name!r}.")


# Кнопка «Select Crop» / «Выбрать размер и обрезать» (RU UI TikTok).
# aria-label EN: «Select Crop» (C заглавная) — селектор чувствителен к регистру.
_CROP_BTN_ARIA = (
    "Select Crop",
    "Select crop",
    "Выбрать размер и обрезать",
    "Выбрать обрезку",
    "Обрезка",
)
_CROP_BTN_ARIA_RE = re.compile(
    r"select\s*crop|выбрать\s+размер\s+и\s+обрезать|выбрать\s+обрезку|^обрезка$",
    re.I,
)
_CROP_BTN_SVG_SEL = ", ".join(f'svg[aria-label="{a}"]' for a in _CROP_BTN_ARIA)

SETTINGS_KEY_TIKTOK_CROP_ASPECT = "tiktok/crop_aspect"
DEFAULT_TIKTOK_CROP_ASPECT = "original"
TIKTOK_CROP_ASPECTS = ("original", "1:1", "9:16", "16:9")

# Пункты Select Crop в IG (текст + aria-label EN/RU).
# 9:16 RU: «…в портной ориентации» — опечатка TikTok.
_CROP_ASPECT_SPECS: dict[str, dict[str, Any]] = {
    "original": {
        "label": "Оригинал",
        "text_re": re.compile(r"^(оригинал|original)$", re.I),
        "aria": (
            "Photo outline icon",
            "Original icon",
            "Crop original icon",
            "Значок контура фото",
        ),
    },
    "1:1": {
        "label": "1:1",
        "text_re": re.compile(r"^1\s*:\s*1$"),
        "aria": (
            "Crop square icon",
            "Значок обрезки в квадрате",
        ),
    },
    "9:16": {
        "label": "9:16",
        "text_re": re.compile(r"^9\s*:\s*16$"),
        "aria": (
            "Crop portrait icon",
            "Значок обрезки в портной ориентации",
            "Значок обрезки в портретной ориентации",
        ),
    },
    "16:9": {
        "label": "16:9",
        "text_re": re.compile(r"^16\s*:\s*9$"),
        "aria": (
            "Crop landscape icon",
            "Значок обрезки в альбомной ориентации",
        ),
    },
}
_CROP_MENU_OPTION_RE = re.compile(
    r"^(оригинал|original|1\s*:\s*1|9\s*:\s*16|16\s*:\s*9)$",
    re.I,
)


def normalize_tiktok_crop_aspect(value: object | None) -> str:
    raw = str(value or "").strip().lower().replace(" ", "")
    raw = raw.replace("/", ":")
    aliases = {
        "original": "original",
        "оригинал": "original",
        "orig": "original",
        "1:1": "1:1",
        "square": "1:1",
        "9:16": "9:16",
        "portrait": "9:16",
        "vertical": "9:16",
        "16:9": "16:9",
        "landscape": "16:9",
        "horizontal": "16:9",
    }
    return aliases.get(raw, DEFAULT_TIKTOK_CROP_ASPECT)


def tiktok_crop_aspect_from_settings(settings: object | None = None) -> str:
    """Читает обрезку из настроек TikTok. По умолчанию — оригинал."""
    if settings is not None and all(
        callable(getattr(settings, name, None)) for name in ("contains", "value")
    ):
        s = settings
    else:
        from zaliver.config.store import ensure_settings_store

        s = ensure_settings_store(settings)
    if not s.contains(SETTINGS_KEY_TIKTOK_CROP_ASPECT):
        return DEFAULT_TIKTOK_CROP_ASPECT
    return normalize_tiktok_crop_aspect(
        s.value(SETTINGS_KEY_TIKTOK_CROP_ASPECT, DEFAULT_TIKTOK_CROP_ASPECT)
    )


def _crop_aspect_svg_sel(aspect: str) -> str:
    spec = _CROP_ASPECT_SPECS.get(aspect) or _CROP_ASPECT_SPECS["original"]
    return ", ".join(f'svg[aria-label="{a}"]' for a in spec["aria"])


def _crop_btn_svg_locator(page):
    """svg кнопки кропа: точные aria-label + case-insensitive fallback."""
    exact = page.locator(_CROP_BTN_SVG_SEL)
    by_role = page.get_by_role("img", name=_CROP_BTN_ARIA_RE)
    return exact.or_(by_role)


def _select_file_ui_locator(page):
    """Кнопка/текст первого шага мастера («Выбрать на компьютере»)."""
    return (
        page.get_by_role("button", name=_SELECT_FILE_BTN_RE)
        .or_(page.locator("button").filter(has_text=_SELECT_FILE_BTN_RE))
        .or_(page.get_by_text(_SELECT_FILE_BTN_RE))
    )


def _select_file_ui_still_up(page) -> bool:
    try:
        loc = _select_file_ui_locator(page)
        n = int(loc.count())
        for i in range(min(n, 4)):
            try:
                if loc.nth(i).is_visible(timeout=200):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


_CLEAR_CROP_COVER_JS = r"""() => {
  const cropRe = /select\s*crop|выбрать\s+размер|выбрать\s+обрезку|^обрезка$/i;
  const fileStepRe = /select from computer|выбрать на компьютере|drag photos|перетащите|select files|перетащите сюда/i;
  const svgs = Array.from(document.querySelectorAll('svg[aria-label]'));
  const cropSvg = svgs.find(s => cropRe.test(s.getAttribute('aria-label') || ''));
  if (!cropSvg) return {hidden: 0, reason: 'no-crop'};

  const hasCrop = (root) => {
    for (const svg of root.querySelectorAll('svg[aria-label]')) {
      if (cropRe.test(svg.getAttribute('aria-label') || '')) return true;
    }
    return false;
  };

  let hidden = 0;
  // 1) Отдельные dialog без кропа, пока кроп уже есть в другом.
  for (const dlg of document.querySelectorAll('[role="dialog"]')) {
    const text = (dlg.innerText || '').slice(0, 2500);
    if (hasCrop(dlg)) continue;
    if (!fileStepRe.test(text) && !dlg.querySelector('input[type="file"]')) continue;
    dlg.style.setProperty('visibility', 'hidden', 'important');
    dlg.style.setProperty('pointer-events', 'none', 'important');
    dlg.style.setProperty('opacity', '0', 'important');
    hidden++;
  }

  // 2) elementFromPoint: что реально лежит поверх кнопки кропа.
  const r = cropSvg.getBoundingClientRect();
  if (r.width > 0 && r.height > 0) {
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    let top = document.elementFromPoint(x, y);
    let guard = 0;
    while (top && guard < 12) {
      guard++;
      if (cropSvg === top || cropSvg.contains(top) || (top.contains && top.contains(cropSvg))) {
        break;
      }
      const txt = ((top.innerText || '') + ' ' + (top.getAttribute('aria-label') || '')).slice(0, 400);
      const looksFileStep = fileStepRe.test(txt) || !!top.querySelector?.('input[type="file"]');
      const st = window.getComputedStyle(top);
      const covers =
        looksFileStep ||
        st.position === 'fixed' ||
        st.position === 'absolute' ||
        (parseFloat(st.opacity || '1') > 0.05 && top.getBoundingClientRect().height > 80);
      if (covers && !hasCrop(top)) {
        top.style.setProperty('visibility', 'hidden', 'important');
        top.style.setProperty('pointer-events', 'none', 'important');
        top.style.setProperty('opacity', '0', 'important');
        hidden++;
        top = document.elementFromPoint(x, y);
        continue;
      }
      top = top.parentElement;
    }
  }

  // 3) Внутри dialog с кропом спрятать панели первого шага (без кропа внутри).
  for (const dlg of document.querySelectorAll('[role="dialog"]')) {
    if (!hasCrop(dlg)) continue;
    for (const el of dlg.querySelectorAll('div, section, form, aside')) {
      if (hasCrop(el)) continue;
      const t = (el.innerText || '').trim();
      if (!t || t.length > 800) continue;
      if (!fileStepRe.test(t)) continue;
      const box = el.getBoundingClientRect();
      if (box.width < 60 || box.height < 40) continue;
      el.style.setProperty('visibility', 'hidden', 'important');
      el.style.setProperty('pointer-events', 'none', 'important');
      el.style.setProperty('opacity', '0', 'important');
      hidden++;
    }
  }
  return {hidden, reason: 'ok'};
}"""


def _clear_layers_covering_crop(page) -> int:
    """Спрятать слои, которые перекрывают Select Crop (elementFromPoint + file-step)."""
    try:
        res = page.evaluate(_CLEAR_CROP_COVER_JS)
    except Exception as e:
        _log(f"TikToks upload: clear crop cover: {e!r}")
        return 0
    if not isinstance(res, dict):
        return 0
    n = int(res.get("hidden") or 0)
    if n:
        _log(f"TikToks upload: скрыто слоёв поверх кропа: {n}")
    return n


def _wait_crop_step_ready(page, *, timeout_ms: float = _ACTION_TIMEOUT_MS) -> None:
    """
    После CDP setFile: дождаться смены шага (выбор файла → обрезка).

    Если кроп уже в DOM, а поверх него залип первый шаг — принудительно
    скрываем перекрывающие слои (по elementFromPoint).
    """
    crop = _crop_btn_svg_locator(page)
    css_crop = page.locator(_CROP_BTN_SVG_SEL)
    wait_ms = max(_ACTION_TIMEOUT_MS, int(float(timeout_ms)))
    deadline = time.monotonic() + wait_ms / 1000.0
    saw_crop = False
    cleared_once = False
    # CSS wait_for на 30 с: or_-локатор + пробы 150 мс рвали шаг, пока IG
    # ещё обрабатывает файл.
    for loc in (css_crop, crop):
        remaining = int((deadline - time.monotonic()) * 1000)
        if remaining < 1_000:
            break
        try:
            loc.first.wait_for(
                state="attached",
                timeout=min(wait_ms, remaining),
            )
            saw_crop = True
            _log("TikToks upload: Select Crop в DOM.")
            break
        except Exception:
            continue

    while time.monotonic() < deadline:
        if not saw_crop:
            try:
                crop.first.wait_for(
                    state="attached",
                    timeout=min(
                        _ACTION_TIMEOUT_MS,
                        max(1_000, int((deadline - time.monotonic()) * 1000)),
                    ),
                )
                saw_crop = True
            except Exception:
                try:
                    if int(crop.count()) > 0:
                        saw_crop = True
                except Exception:
                    pass

        select_up = _select_file_ui_still_up(page)
        if saw_crop and not select_up:
            # Даже без текста кнопки слой может перекрывать — проверим и снимем.
            n = _clear_layers_covering_crop(page)
            if n == 0 or cleared_once:
                _log("TikToks upload: шаг обрезки готов.")
                return
            cleared_once = True
            page.wait_for_timeout(200)
            continue

        if saw_crop and select_up:
            _clear_layers_covering_crop(page)
            cleared_once = True
            if not _select_file_ui_still_up(page):
                _log("TikToks upload: экран выбора файла снят, кроп доступен.")
                return
        page.wait_for_timeout(250)

    if not saw_crop:
        raise TikTokReelsUploadError(_SELECT_CROP_MISSING_ERR)
    _clear_layers_covering_crop(page)
    _log(
        "TikToks upload: кроп в DOM после таймаута — сняли оверлеи, продолжаем."
    )


def _click_crop_target(target) -> None:
    """DOM-клик первым: Playwright click ждёт, пока меню не перекроет кнопку."""
    try:
        _dom_click(target)
        return
    except Exception:
        pass
    try:
        target.click(timeout=10_000)
        return
    except Exception:
        pass
    target.click(timeout=20_000, force=True)


def _select_crop_aspect(page, aspect: str = DEFAULT_TIKTOK_CROP_ASPECT) -> None:
    """Сразу после файла: Select Crop → Оригинал / 1:1 / 9:16 / 16:9."""
    chosen = normalize_tiktok_crop_aspect(aspect)
    spec = _CROP_ASPECT_SPECS[chosen]
    label = str(spec["label"])
    text_re: re.Pattern[str] = spec["text_re"]
    svg_sel = _crop_aspect_svg_sel(chosen)
    _log(f"TikToks upload: выбираем обрезку {label}…")
    _wait_crop_step_ready(page, timeout_ms=_ACTION_TIMEOUT_MS)

    try:
        svg = _crop_btn_svg_locator(page).first
        btn = svg.locator("xpath=ancestor::button[1]")
        target = btn if btn.count() else svg.locator(
            "xpath=ancestor::*[@role='button'][1]"
        )
        if not target.count():
            target = svg
        _click_crop_target(target)
        _log("TikToks upload: открыли меню Select Crop.")
    except Exception as e:
        raise TikTokReelsUploadError(
            f"Не удалось нажать Select Crop: {e!r}"
        ) from e

    page.wait_for_timeout(500)

    option = (
        page.locator('[role="button"]').filter(has_text=text_re)
        .or_(page.locator(svg_sel))
        .or_(page.get_by_text(text_re, exact=True))
    )
    try:
        text_opt = page.locator('[role="button"]').filter(
            has=page.locator("span", has_text=text_re)
        )
        if text_opt.count() and text_opt.first.is_visible(timeout=_ACTION_TIMEOUT_MS):
            _click_crop_target(text_opt.first)
        else:
            svg_opt = page.locator(svg_sel).first
            if svg_opt.count() and svg_opt.is_visible(timeout=_ACTION_TIMEOUT_MS):
                clickable = svg_opt.locator(
                    "xpath=ancestor::*[@role='button'][1]"
                )
                _click_crop_target(clickable if clickable.count() else svg_opt)
            else:
                _click_crop_target(option.first)
        _log(f"TikToks upload: выбрано {label}.")
    except Exception as e:
        raise TikTokReelsUploadError(
            f"Не удалось выбрать обрезку {label}: {e!r}"
        ) from e

    page.wait_for_timeout(400)
    _close_crop_aspect_menu_if_open(page)


def _upload_wizard_dialog(page):
    """Диалог мастера создания (Create / crop / caption), не любой dialog на странице."""
    return (
        _create_dialog_locator(page)
        .or_(
            page.locator('[role="dialog"]').filter(
                has=page.locator(_CROP_BTN_SVG_SEL)
            )
        )
        .or_(
            page.locator('[role="dialog"]').filter(
                has=page.locator('[role="button"]').filter(has_text=_NEXT_RE).or_(
                    page.locator('[role="button"]').filter(has_text=_SHARE_RE)
                )
            )
        )
        .last
    )


def _dialog_action_button(page, name_re: re.Pattern[str]):
    """Кнопка Далее/Поделиться в шапке мастера создания."""
    dlg = _upload_wizard_dialog(page)
    return (
        dlg.locator('[role="button"]').filter(has_text=name_re)
        .or_(dlg.get_by_role("button", name=name_re))
        .or_(dlg.locator("button").filter(has_text=name_re))
        .or_(page.locator('[role="dialog"] [role="button"]').filter(has_text=name_re))
        .or_(page.get_by_role("button", name=name_re))
    )


def _next_button_locator(page):
    """
    «Далее» / Next в мастере — как в DOM IG:
    <div role="button" tabindex="0">Далее</div>
    """
    in_dialog = page.locator('[role="dialog"] [role="button"]').filter(
        has_text=_NEXT_RE
    )
    return (
        in_dialog
        .or_(page.get_by_role("button", name=_NEXT_RE))
        .or_(page.locator('[role="button"]').filter(has_text=_NEXT_RE))
    )


def _first_visible_locator(loc, *, probes: int = 8, timeout_ms: int = 150):
    """Первый реально видимый матч (не .first из скрытого DOM)."""
    try:
        n = int(loc.count())
    except Exception:
        return None
    for i in range(min(n, max(1, probes))):
        cand = loc.nth(i)
        try:
            if cand.is_visible(timeout=timeout_ms):
                return cand
        except Exception:
            continue
    return None


def _pick_action_target(loc, *, prefer_last: bool = True):
    """Видимый кандидат, иначе последний в DOM."""
    visible = _first_visible_locator(loc, probes=12, timeout_ms=50)
    if visible is not None:
        return visible
    try:
        n = int(loc.count())
    except Exception:
        return None
    if n <= 0:
        return None
    return loc.last if prefer_last else loc.first


def _dom_click(locator) -> None:
    """
    Клик напрямую по элементу в DOM (без hit-test по координатам).

    Playwright force=True всё равно кликает в точку на экране: если меню кропа
    поверх «Далее», событие получает оверлей, а не кнопка.
    """
    locator.evaluate(
        """(el) => {
            el.focus?.();
            const opts = { bubbles: true, cancelable: true, view: window, buttons: 1 };
            for (const type of [
                'pointerover', 'pointerenter', 'mouseover', 'mouseenter',
                'pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click',
            ]) {
                el.dispatchEvent(new MouseEvent(type, opts));
            }
            if (typeof el.click === 'function') el.click();
        }"""
    )


def _click_next_button(page, *, find_timeout_s: float = 8.0) -> bool:
    """Найти и нажать «Далее». True если клик выполнен."""
    nxt = _next_button_locator(page)
    deadline = time.monotonic() + max(0.5, float(find_timeout_s))
    target = None
    while time.monotonic() < deadline:
        # Сначала видимая в диалоге, иначе последний DOM-кандидат.
        target = _pick_action_target(nxt, prefer_last=True)
        if target is not None:
            break
        try:
            if int(nxt.count()) > 0:
                target = nxt.last
                break
        except Exception:
            pass
        page.wait_for_timeout(80)
    if target is None:
        return False

    # 1) DOM-клик (главный путь при перекрытом меню кропа)
    try:
        _dom_click(target)
        return True
    except Exception as e1:
        _log(f"TikToks upload: DOM-клик «Далее» не удался: {e1!r}")

    # 2) Playwright force — запасной
    try:
        target.click(timeout=6_000, force=True)
        return True
    except Exception as e2:
        _log(f"TikToks upload: force-клик «Далее» не удался: {e2!r}")
    return False


# Lexical caption: aria-label/placeholder «Добавьте подпись…» (многоточие …).
_CAPTION_ARIA_RE = re.compile(
    r"добавьте\s+подпись|напишите\s+подпись|write\s+a\s+caption|"
    r"добавьте\s+описание|напишите\s+описание|"
    r"caption|подпись|описание|description",
    re.I,
)

_CAPTION_FIELD_CSS = (
    '[data-e2e="caption_container"] .public-DraftEditor-content, '
    '[data-e2e="caption_container"] [contenteditable="true"], '
    '[data-lexical-editor="true"][role="textbox"][contenteditable="true"], '
    '[role="textbox"][contenteditable="true"][aria-label*="подпись" i], '
    '[role="textbox"][contenteditable="true"][aria-label*="описание" i], '
    '[role="textbox"][contenteditable="true"][aria-label*="caption" i], '
    '[role="textbox"][contenteditable="true"][aria-label*="description" i], '
    '[role="textbox"][contenteditable="true"][aria-placeholder*="подпись" i], '
    '[role="textbox"][contenteditable="true"][aria-placeholder*="описание" i], '
    '[role="textbox"][contenteditable="true"][aria-placeholder*="caption" i], '
    '[role="textbox"][contenteditable="true"][aria-placeholder*="description" i]'
)


def _on_caption_or_share_screen(page) -> bool:
    """
    Экран подписи/Share внутри мастера создания.

    Важно: не искать Share по всей странице — в ленте IG полно кнопок
    «Поделиться», из‑за них цикл «Далее» сразу выходил без клика.
    """
    try:
        dlg = page.locator('[role="dialog"]')
        if int(dlg.locator(_CAPTION_FIELD_CSS).count()) > 0:
            return True
    except Exception:
        pass
    try:
        # Только шапка мастера / dialog, не лента.
        share = page.locator(
            '[role="dialog"] div[style*="--x-height"] > [role="button"], '
            '[role="dialog"] [role="button"]'
        ).filter(has_text=_SHARE_RE)
        n = int(share.count())
        for i in range(min(n, 6)):
            try:
                raw = (share.nth(i).inner_text(timeout=200) or "").strip()
            except Exception:
                continue
            if _SHARE_RE.match(raw):
                return True
    except Exception:
        pass
    return False


def _close_crop_aspect_menu_if_open(page) -> None:
    """Меню обрезки часто перекрывает «Далее» — закрыть DOM-кликом по превью / Escape."""
    try:
        preview = (
            page.locator('[role="dialog"]')
            .locator("img, video, canvas, [style*='background-image']")
            .first
        )
        if preview.count():
            try:
                _dom_click(preview)
            except Exception:
                try:
                    preview.click(timeout=2_000, force=True)
                except Exception:
                    pass
            page.wait_for_timeout(200)
    except Exception:
        pass
    # Если меню ещё открыто — лёгкий Escape (не закрывает весь мастер).
    try:
        menu_opt = page.locator('[role="button"]').filter(
            has_text=_CROP_MENU_OPTION_RE
        )
        if menu_opt.count() and menu_opt.first.is_visible(timeout=150):
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
    except Exception:
        pass


def _click_next_until_caption_or_share(page, *, max_clicks: int = 6) -> None:
    """Прокликать «Далее» (обрезка / фильтры) до экрана подписи или Share."""
    clicked = 0
    _log("TikToks upload: жмём «Далее»…")
    _close_crop_aspect_menu_if_open(page)
    for i in range(max_clicks):
        _dismiss_info_dialogs(page)
        if _on_caption_or_share_screen(page):
            _log("TikToks upload: экран Share / подписи.")
            return

        if i == 0:
            _close_crop_aspect_menu_if_open(page)

        if not _click_next_button(page, find_timeout_s=8.0 if clicked == 0 else 4.0):
            _log(f"TikToks upload: «Далее» не найдена (шаг {i + 1}).")
            # Меню кропа могло перехватить — закрыть и ещё раз.
            if clicked == 0:
                _close_crop_aspect_menu_if_open(page)
                if _click_next_button(page, find_timeout_s=5.0):
                    clicked += 1
                    _log("TikToks upload: «Далее» после закрытия меню кропа.")
                else:
                    break
            else:
                break
        else:
            clicked += 1
            _log(f"TikToks upload: «Далее» ({clicked}/{max_clicks}).")

        # Короткая пауза + опрос; не путать с Share из ленты.
        page.wait_for_timeout(250)
        settle_deadline = time.monotonic() + 2.5
        while time.monotonic() < settle_deadline:
            if _on_caption_or_share_screen(page):
                _log("TikToks upload: экран Share / подписи.")
                return
            # Экран сменился, «Далее» снова в DOM — можно жать следующий шаг.
            if time.monotonic() - (settle_deadline - 2.5) >= 0.35:
                try:
                    vis = _pick_action_target(
                        _next_button_locator(page), prefer_last=True
                    )
                    if vis is not None:
                        break
                except Exception:
                    pass
            page.wait_for_timeout(80)

    if _on_caption_or_share_screen(page):
        return
    raise TikTokReelsUploadError(
        "Не удалось нажать «Далее» после обрезки "
        f"(кликов={clicked}). Мастер застрял на экране кропа."
    )


def _caption_input_locator(page):
    """Поле Description в TikTok Studio (DraftEditor) или Lexical caption."""
    return (
        page.locator('[data-e2e="caption_container"] .public-DraftEditor-content')
        .or_(
            page.locator(
                '[data-e2e="caption_container"] [contenteditable="true"]'
            )
        )
        .or_(page.locator(_CAPTION_FIELD_CSS))
        .or_(page.get_by_role("textbox", name=_CAPTION_ARIA_RE))
        .or_(
            page.locator('[role="dialog"]').locator(
                '[data-lexical-editor="true"], '
                '[role="textbox"][contenteditable="true"], '
                "textarea"
            )
        )
    )


def _js_set_caption(locator, text: str) -> None:
    """Ввод подписи через JS в Lexical / textarea (без hit-test)."""
    locator.evaluate(
        """(el, value) => {
            const fire = (type, init) => {
                try {
                    el.dispatchEvent(new InputEvent(type, Object.assign({ bubbles: true, cancelable: true }, init || {})));
                } catch (_) {
                    el.dispatchEvent(new Event(type, { bubbles: true }));
                }
            };
            el.focus();
            const tag = (el.tagName || '').toUpperCase();
            if (tag === 'TEXTAREA' || tag === 'INPUT') {
                const proto = tag === 'TEXTAREA'
                    ? window.HTMLTextAreaElement.prototype
                    : window.HTMLInputElement.prototype;
                const desc = Object.getOwnPropertyDescriptor(proto, 'value');
                if (desc && desc.set) desc.set.call(el, value);
                else el.value = value;
                fire('input', { inputType: 'insertText', data: value });
                el.dispatchEvent(new Event('change', { bubbles: true }));
                return;
            }
            try {
                const sel = window.getSelection();
                const range = document.createRange();
                range.selectNodeContents(el);
                sel.removeAllRanges();
                sel.addRange(range);
            } catch (_) {}
            try { document.execCommand('selectAll', false, null); } catch (_) {}
            try { document.execCommand('delete', false, null); } catch (_) {}
            try {
                document.execCommand('insertText', false, value);
            } catch (_) {
                const p = el.querySelector('p') || el;
                p.textContent = value;
                fire('input', { inputType: 'insertText', data: value });
            }
            el.dispatchEvent(new Event('change', { bubbles: true }));
            el.blur?.();
            el.focus?.();
        }""",
        text,
    )


def _read_caption_text(area) -> str:
    return area.evaluate(
        "(el) => el ? String((el.tagName === 'TEXTAREA' || "
        "el.tagName === 'INPUT') ? el.value : "
        "(el.innerText ?? el.textContent ?? '')) : ''"
    ) or ""


def _focus_caption_without_scroll(area) -> None:
    area.evaluate(
        """(el) => {
            try { el.focus({ preventScroll: true }); }
            catch (_) { try { el.focus(); } catch (__) {} }
        }"""
    )


def _paste_caption_text(page, area, text: str) -> None:
    """Вставить описание целиком, без посимвольного тайпинга (он скроллит Studio)."""
    # Draft.js needs a real click to establish its internal selection after
    # the previous caption was deleted; focus() alone is not sufficient.
    area.click(timeout=4_000)
    page.keyboard.insert_text(text)


# @username из текста Zaliver. Точка в конце не входит: это граница предложения.
_TIKTOK_MENTION_RE = re.compile(
    r"(?<![\w.])@([A-Za-z0-9_](?:[A-Za-z0-9_.]{0,22}[A-Za-z0-9_])?)"
)
_MENTION_KEY_DELAY_MS = 50
_MENTION_POPUP_TIMEOUT_S = 8.0

_MENTION_POPUP_OPEN_JS = """() => {
    const pop = document.querySelector('.mention-list-popover');
    if (!pop) return false;
    const rect = pop.getBoundingClientRect();
    const style = getComputedStyle(pop);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    return rect.width > 20 && rect.height > 10;
}"""


def _caption_has_mentions(text: str) -> bool:
    return _TIKTOK_MENTION_RE.search(text or "") is not None


def _caption_mention_usernames(text: str) -> list[str]:
    return [match.group(1) for match in _TIKTOK_MENTION_RE.finditer(text or "")]


def _caption_mention_text_ok(wanted: str, got: str, *, video_stem: str = "") -> bool:
    """После выбора упоминания ник в поле может стать ником первого пользователя."""
    have = _caption_compare_norm(got)
    want = _caption_compare_norm(wanted)
    if not have:
        return False
    stem = _caption_compare_norm(video_stem)
    if stem and have == stem and want != stem:
        return False
    if _OUTPUT_STEM_RE.fullmatch(have) and have != want:
        return False
    pos = 0
    last = 0
    saw_plain = False
    for match in _TIKTOK_MENTION_RE.finditer(want):
        plain = want[last:match.start()]
        last = match.end()
        if not plain:
            continue
        saw_plain = True
        found = have.find(plain, pos)
        if found < 0:
            return False
        pos = found + len(plain)
    tail = want[last:]
    if tail:
        saw_plain = True
        if have.find(tail, pos) < 0:
            return False
    return True if saw_plain or have else False


def _move_caption_caret_to_end(area) -> None:
    area.evaluate(
        """(el) => {
            el.focus();
            const sel = window.getSelection();
            if (!sel) return;
            const range = document.createRange();
            range.selectNodeContents(el);
            range.collapse(false);
            sel.removeAllRanges();
            sel.addRange(range);
        }"""
    )


def _mention_row_handle(user_id_text: str) -> str:
    """Ник из строки списка: «name · 1.2M follower» → name."""
    raw = (user_id_text or "").strip().lstrip("@")
    for sep in ("·", "•", "・"):
        if sep in raw:
            raw = raw.split(sep, 1)[0]
            break
    return raw.strip().lstrip("@")


def _click_mention_user(page, username: str) -> bool:
    """Нажать видимую строку с этим ником. Если её нет — первую в списке."""
    wanted = (username or "").strip().lstrip("@")
    _log(f"TikToks upload: упоминание @{wanted} — ищем среди видимых.")
    items = page.locator(".mention-list-popover .mention-suggestion-item")
    deadline = time.monotonic() + _MENTION_POPUP_TIMEOUT_S
    clicked = False
    while time.monotonic() < deadline and not clicked:
        try:
            count = int(items.count())
        except Exception:
            count = 0
        visible = []
        for index in range(count):
            row = items.nth(index)
            try:
                if row.is_visible():
                    visible.append(row)
            except Exception:
                continue
        if not visible:
            try:
                page.wait_for_timeout(150)
            except Exception:
                time.sleep(0.15)
            continue
        target = None
        for row in visible:
            handle = ""
            try:
                uid = row.locator(".user-id")
                if int(uid.count()) > 0:
                    handle = _mention_row_handle(uid.first.inner_text(timeout=500))
            except Exception:
                handle = ""
            if handle.casefold() == wanted.casefold():
                target = row
                _log(f"TikToks upload: упоминание @{wanted} найдено в списке.")
                break
        if target is None:
            target = visible[0]
            _log(
                f"TikToks upload: @{wanted} среди видимых нет — "
                "берём первого."
            )
        try:
            target.click(timeout=2_000)
            clicked = True
        except Exception as exc:
            _log(f"TikToks upload: клик по упоминанию @{wanted}: {exc!r}")
            try:
                page.wait_for_timeout(150)
            except Exception:
                time.sleep(0.15)
    if not clicked:
        _log(f"TikToks upload: окно упоминаний для @{username} не дало пользователя.")
        return False
    close_deadline = time.monotonic() + 2.0
    while time.monotonic() < close_deadline:
        try:
            if not page.evaluate(_MENTION_POPUP_OPEN_JS):
                return True
        except Exception:
            return True
        try:
            page.wait_for_timeout(100)
        except Exception:
            time.sleep(0.1)
    _log(f"TikToks upload: окно упоминаний @{username} не закрылось после выбора.")
    return False


def _type_caption_with_mentions(page, area, text: str) -> bool:
    """Ввести описание, останавливаясь после каждого @username."""
    area.click(timeout=4_000)
    last = 0
    for match in _TIKTOK_MENTION_RE.finditer(text):
        plain = text[last:match.start()]
        if plain:
            _move_caption_caret_to_end(area)
            page.keyboard.insert_text(plain)
        username = match.group(1)
        _move_caption_caret_to_end(area)
        page.keyboard.type("@" + username, delay=_MENTION_KEY_DELAY_MS)
        if not _click_mention_user(page, username):
            _log(
                f"TikToks upload: @{username} не выбран — "
                "продолжаем ввод и опубликуем."
            )
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
        last = match.end()
    tail = text[last:]
    if tail:
        _move_caption_caret_to_end(area)
        page.keyboard.insert_text(tail)
    _log(
        "TikToks upload: описание с упоминаниями введено "
        f"({len(_caption_mention_usernames(text))})."
    )
    return True


def _caption_gaps_preserved(wanted: str, got: str) -> bool:
    need = blank_line_gap_count(wanted)
    if need <= 0:
        return True
    return blank_line_gap_count(got) >= need


def _caption_compare_norm(text: str) -> str:
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw = raw.replace(BLANK_LINE_BRAILLE, "\n").replace("\u200b", "")
    lines = [ln.rstrip() for ln in raw.split("\n")]
    return "\n".join(lines).strip()


def _build_tiktok_caption(title: str, description: str) -> str:
    title = (title or "").strip()
    description = (description or "").strip()
    if not description:
        return ""
    if not title:
        return description
    normalized_title = _caption_compare_norm(title)
    normalized_description = _caption_compare_norm(description)
    if normalized_description == normalized_title or normalized_description.startswith(
        normalized_title + "\n"
    ):
        return description
    return f"{title}\n\n{description}"


_OUTPUT_STEM_RE = re.compile(r".+_u_[0-9a-f]{8,}$", re.I)


def _caption_still_ours(wanted: str, got: str, *, video_stem: str = "") -> bool:
    """True, если в поле всё ещё наше описание, а не имя файла Studio."""
    want = _caption_compare_norm(wanted)
    have = _caption_compare_norm(got)
    if not want:
        return True
    stem = _caption_compare_norm(video_stem)
    if stem and have == stem and want != stem:
        return False
    if have and _OUTPUT_STEM_RE.fullmatch(have) and have != want:
        return False
    if have == want:
        return True
    compact_want = re.sub(r"\s+", "", want)
    compact_have = re.sub(r"\s+", "", have)
    if compact_want and compact_have == compact_want:
        return True
    return False


def _pick_caption_area(page, *, timeout_s: float = 30.0):
    deadline = time.monotonic() + max(0.4, float(timeout_s))
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            loc = _caption_input_locator(page)
            n = int(loc.count())
            if n <= 0:
                page.wait_for_timeout(200)
                continue
            picked = None
            for i in range(min(n, 10)):
                cand = loc.nth(i)
                try:
                    label = (
                        (cand.get_attribute("aria-label") or "")
                        + " "
                        + (cand.get_attribute("aria-placeholder") or "")
                    ).lower()
                    if (
                        "подпись" in label
                        or "описан" in label
                        or "caption" in label
                        or "description" in label
                    ):
                        picked = cand
                        break
                except Exception:
                    continue
            return picked or loc.first
        except Exception as e:
            last_err = e
        try:
            page.wait_for_timeout(200)
        except Exception:
            time.sleep(0.2)
    if last_err is not None:
        _log(f"TikToks upload: поле описания не найдено last_err={last_err!r}")
    return None


def _caption_write_ok(wanted: str, got: str, *, video_stem: str = "") -> bool:
    if not _caption_compare_norm(wanted):
        return _caption_field_is_empty(got)
    return _caption_still_ours(wanted, got, video_stem=video_stem) and (
        _caption_gaps_preserved(wanted, got)
    )


def _caption_field_is_empty(got: str) -> bool:
    """Пустое поле DraftEditor: нет видимого текста (не имя файла, не наша подпись)."""
    have = _caption_compare_norm(got)
    if not have:
        return True
    compact = re.sub(r"[\s\u200b\u2800\ufeff\u2063]+", "", have)
    return not compact


_CAPTION_SKIP_NONEMPTY_LOG = ""


def _caption_is_empty_now(page, area) -> bool:
    got = _read_caption_text(area)
    # The Studio counter can lag behind the editable DOM while React processes
    # input. The field's actual text is authoritative when deciding whether to
    # clear it before inserting a new caption.
    return _caption_field_is_empty(got)


def _clear_caption_field(page, area, *, timeout_s: float = 8.0) -> bool:
    """Стереть весь текст в описании и дождаться реально пустого поля."""
    if _caption_is_empty_now(page, area):
        return True
    got0 = _read_caption_text(area)
    _log(f"TikToks upload: стираем текущее описание {got0!r}…")
    deadline = time.monotonic() + max(1.0, float(timeout_s))
    while time.monotonic() < deadline:
        try:
            area.click(timeout=4_000)
        except Exception:
            return False
        try:
            page.keyboard.press("ControlOrMeta+A")
            page.wait_for_timeout(30)
            page.keyboard.press("Backspace")
            page.keyboard.press("Delete")
        except Exception:
            pass
        try:
            page.wait_for_timeout(150)
        except Exception:
            time.sleep(0.15)
        if _caption_is_empty_now(page, area):
            _log("TikToks upload: поле описания пустое после очистки.")
            return True
    _log(
        "TikToks upload: поле описания не стало пустым после очистки "
        f"(сейчас={_read_caption_text(area)!r})."
    )
    return False


def _fill_caption(
    page,
    caption: str,
    *,
    video_stem: str = "",
    find_timeout_s: float = 30.0,
) -> bool:
    """Пишет описание только после проверки текущего текста в поле."""
    text = preserve_blank_lines(
        (caption or "").strip(),
        placeholder=BLANK_LINE_BRAILLE,
    )
    if not _caption_compare_norm(text):
        return True
    try:
        area = _pick_caption_area(page, timeout_s=find_timeout_s)
        if area is None:
            _log("TikToks upload: поле описания не найдено — не пишем вслепую.")
            return False

        def _ok(got: str) -> bool:
            return _caption_write_ok(text, got, video_stem=video_stem)

        has_mentions = _caption_has_mentions(text)

        def _ready_empty_to_write() -> bool:
            if not has_mentions:
                got = _read_caption_text(area)
                if _ok(got):
                    return True
            if not _caption_is_empty_now(page, area):
                if not _clear_caption_field(page, area):
                    return False
            return _caption_is_empty_now(page, area)

        got_now = _read_caption_text(area)
        if not has_mentions and _ok(got_now):
            _log("TikToks upload: описание уже нужное — не перезаписываем.")
            return True
        if not _ready_empty_to_write():
            _log(
                "TikToks upload: поле всё ещё не пустое "
                f"({_read_caption_text(area)!r}) — не пишем."
            )
            return False
        if not has_mentions and _ok(_read_caption_text(area)):
            return True
        if has_mentions:
            _log(
                "TikToks upload: поле описания пустое — вводим текст "
                "и выбираем упоминания."
            )
            if not _type_caption_with_mentions(page, area, text):
                return False
            deadline = time.monotonic() + 2.0
            got = ""
            while time.monotonic() < deadline:
                page.wait_for_timeout(200)
                got = _read_caption_text(area)
                if _caption_mention_text_ok(text, got, video_stem=video_stem):
                    return True
            _log(
                "TikToks upload: после выбора упоминаний описание не совпало "
                f"(got={got!r})."
            )
            return False
        _log("TikToks upload: поле описания пустое — вставляем текст целиком.")

        def _try_paste() -> bool:
            if not _ready_empty_to_write():
                return False
            if _ok(_read_caption_text(area)):
                return True
            _paste_caption_text(page, area, text)
            deadline = time.monotonic() + 2.0
            got = ""
            while time.monotonic() < deadline:
                page.wait_for_timeout(200)
                got = _read_caption_text(area)
                if _ok(got):
                    _log(
                        f"TikToks upload: описание вставлено целиком "
                        f"({len(text)} символов)."
                    )
                    return True
            _log(
                "TikToks upload: после вставки описание не совпало "
                f"(got={got!r})."
            )
            return False

        try:
            if _try_paste():
                return True
        except Exception as e:
            _log(f"TikToks upload: вставка описания не удалась: {e!r}")

        return False
    except Exception as e:
        _log(f"TikToks upload: не удалось ввести описание: {e!r}")
        return False


def _verify_or_refill_caption(
    page,
    caption: str,
    *,
    video_stem: str = "",
) -> bool:
    """Если текст не наш — стереть, дождаться пустого поля, затем написать."""
    global _CAPTION_SKIP_NONEMPTY_LOG
    text = (caption or "").strip()
    area = _pick_caption_area(page, timeout_s=2.0)
    if area is None:
        return False
    got = _read_caption_text(area)
    if _caption_has_mentions(text):
        already_ok = _caption_mention_text_ok(text, got, video_stem=video_stem)
    else:
        already_ok = _caption_write_ok(text, got, video_stem=video_stem)
    if already_ok:
        _CAPTION_SKIP_NONEMPTY_LOG = ""
        _log("TikToks upload: описание уже стоит — не переписываем.")
        return True
    if not _caption_is_empty_now(page, area):
        if not _clear_caption_field(page, area):
            key = _caption_compare_norm(_read_caption_text(area))
            if key != _CAPTION_SKIP_NONEMPTY_LOG:
                _CAPTION_SKIP_NONEMPTY_LOG = key
            return False
    if not _caption_is_empty_now(page, area):
        return False
    _CAPTION_SKIP_NONEMPTY_LOG = ""
    if not _caption_compare_norm(text):
        return True
    return _fill_caption(
        page, caption, video_stem=video_stem, find_timeout_s=8.0
    )


def _caption_remains_correct(page, caption: str, *, video_stem: str = "") -> bool:
    for _ in range(3):
        page.wait_for_timeout(500)
        area = _pick_caption_area(page, timeout_s=2.0)
        got = "" if area is None else _read_caption_text(area)
        if area is None:
            return False
        if _caption_has_mentions(caption):
            ok = _caption_mention_text_ok(caption, got, video_stem=video_stem)
        else:
            ok = _caption_write_ok(caption, got, video_stem=video_stem)
        if not ok:
            return False
    return True


def _pick_header_share_button(page):
    """
    Шапка мастера — именно эта кнопка:
    <div style="--x-height: 100%;">
      <div role="button" tabindex="0">Поделиться</div>
    </div>
    Не путать с другими Share на странице / в меню.
    """
    # Сначала самый точный селектор под DOM пользователя.
    header = page.locator(
        '[role="dialog"] div[style*="--x-height"] > [role="button"], '
        'div[style*="--x-height"] > [role="button"]'
    ).filter(has_text=_SHARE_RE)
    try:
        n = int(header.count())
    except Exception:
        n = 0
    for i in range(n):
        cand = header.nth(i)
        try:
            raw = (cand.inner_text(timeout=800) or "").strip()
        except Exception:
            continue
        if not _SHARE_RE.match(raw):
            continue
        return cand

    # Запас: любой [role=button] в диалоге с точным текстом Поделиться/Share.
    in_dlg = page.locator('[role="dialog"] [role="button"]').filter(
        has_text=_SHARE_RE
    )
    try:
        n = int(in_dlg.count())
    except Exception:
        n = 0
    best = None
    for i in range(n):
        cand = in_dlg.nth(i)
        try:
            raw = (cand.inner_text(timeout=500) or "").strip()
        except Exception:
            continue
        if not _SHARE_RE.match(raw):
            continue
        try:
            parent_style = cand.evaluate(
                "el => (el.parentElement && el.parentElement.getAttribute('style')) || ''"
            )
        except Exception:
            parent_style = ""
        if "--x-height" in (parent_style or ""):
            return cand
        best = cand
    if best is not None:
        return best

    # Совсем запасной: точный текст на странице (не aria-label «Поделиться профилем» и т.п.).
    loose = page.locator('[role="button"]').filter(has_text=_SHARE_RE)
    try:
        n = int(loose.count())
    except Exception:
        n = 0
    for i in range(n - 1, -1, -1):
        cand = loose.nth(i)
        try:
            raw = (cand.inner_text(timeout=400) or "").strip()
        except Exception:
            continue
        if _SHARE_RE.match(raw):
            return cand
    return None


def _click_share(page) -> None:
    target = None
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        target = _pick_header_share_button(page)
        if target is not None:
            break
        page.wait_for_timeout(250)
    if target is None:
        raise TikTokReelsUploadError(
            "Кнопка «Поделиться» / Share не найдена после мастера создания."
        )

    try:
        _dom_click(target)
        _log("TikToks upload: нажали «Поделиться» в шапке (JS).")
        return
    except Exception as e1:
        _log(f"TikToks upload: DOM-клик «Поделиться» не удался: {e1!r}")

    try:
        target.click(timeout=60_000, force=True)
        _log("TikToks upload: нажали «Поделиться» в шапке (force).")
    except Exception as e2:
        raise TikTokReelsUploadError(
            f"Не удалось нажать «Поделиться» / Share: {e2!r}"
        ) from e2


def _post_shared_dialog_locator(page):
    loc = None
    for aria in _POST_SHARED_ARIA:
        part = page.locator(f'[role="dialog"][aria-label="{aria}"]')
        loc = part if loc is None else loc.or_(part)
    heading = page.locator('[role="dialog"]').filter(
        has=page.get_by_role("heading", name=_POST_SHARED_HEADING_RE)
    )
    text = page.locator('[role="dialog"]').filter(
        has_text=_POST_SHARED_HEADING_RE
    )
    assert loc is not None
    return loc.or_(heading).or_(text)


def _post_share_failed_visible(page) -> bool:
    """Экран «Не удалось разместить публикацию» / Something went wrong."""
    try:
        h = page.get_by_role("heading", name=_POST_FAILED_HEADING_RE)
        if h.count() and h.first.is_visible(timeout=250):
            return True
    except Exception:
        pass
    try:
        # Текст без role=heading (как в разметке TikTok).
        txt = page.get_by_text(_POST_FAILED_HEADING_RE)
        if txt.count() and txt.first.is_visible(timeout=250):
            return True
    except Exception:
        pass
    try:
        # aria-label на svg: «Произошла ошибка. Повторите попытку.»
        labeled = page.locator("svg[aria-label]")
        n = min(int(labeled.count()), 12)
        for i in range(n):
            el = labeled.nth(i)
            try:
                if not el.is_visible(timeout=150):
                    continue
                aria = (el.get_attribute("aria-label") or "").strip()
                if aria and _POST_FAILED_ARIA_RE.search(aria):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _click_post_failed_retry(page) -> bool:
    """Нажать «Повторить» / Retry на экране ошибки публикации."""
    btn = (
        page.get_by_role("button", name=_RETRY_BTN_RE)
        .or_(page.locator("button").filter(has_text=_RETRY_BTN_RE))
        .or_(page.locator('[role="button"]').filter(has_text=_RETRY_BTN_RE))
    )
    try:
        if not btn.count() or not btn.first.is_visible(timeout=6_000):
            return False
        btn.first.click(timeout=30_000)
        return True
    except Exception as e:
        _log(f"TikToks upload: клик «Повторить» не удался: {e!r}")
        return False


def _click_post_shared_done(
    page, dialog, *, keep_in_background: bool = False
) -> None:
    done = (
        dialog.first.get_by_role("button", name=_DONE_RE)
        .or_(dialog.first.locator('[role="button"]').filter(has_text=_DONE_RE))
        .or_(page.get_by_role("button", name=_DONE_RE))
        .or_(page.locator('[role="button"]').filter(has_text=_DONE_RE))
    )
    try:
        if done.count() and done.first.is_visible(timeout=10_000):
            if keep_in_background:
                # JS-клик без активации вкладки (не срывает YouTube Studio).
                done.first.evaluate("el => el.click()")
            else:
                done.first.click(timeout=30_000)
            _log("TikToks upload: нажали Done.")
            # Дать TikTok время проставить Reel в сетку профиля.
            page.wait_for_timeout(2_500)
            return
    except Exception as e:
        _log(f"TikToks upload: клик Done не удался ({e!r}) — пробуем Escape.")

    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(1_000)
    except Exception:
        pass
    page.wait_for_timeout(2_000)


def _wait_post_shared_and_done(
    page,
    *,
    timeout_s: float = 5_000.0,
    keep_in_background: bool = False,
    wait_before_done: threading.Event | None = None,
    wait_before_done_timeout_s: float = 3_600.0,
) -> None:
    """
    Ждём диалог Post shared / Reel shared (до 5000 с) и жмём Done.

    Если после Share появляется «Не удалось разместить публикацию» —
    один раз жмём «Повторить»; при повторной ошибке — выход с исключением.

    wait_before_done — для Yt+Inst: не жать Done / не уходить на /reels/,
    пока YouTube этого же ролика не закончил (иначе фокус срывает Studio).
    """
    _log(
        "TikToks upload: ждём экран «Reel shared» / Post shared "
        f"(таймаут {timeout_s:.0f} с)…"
    )
    deadline = time.monotonic() + max(30.0, float(timeout_s))
    retries_used = 0
    max_auto_retries = 1

    while time.monotonic() < deadline:
        dialog = _post_shared_dialog_locator(page)
        try:
            if dialog.count() and dialog.first.is_visible(timeout=400):
                _log("TikToks upload: диалог Post shared виден.")
                if wait_before_done is not None:
                    _log(
                        "TikToks upload: ждём завершения YouTube перед Done /reels/…"
                    )
                    if not wait_before_done.wait(
                        timeout=max(30.0, float(wait_before_done_timeout_s))
                    ):
                        _log(
                            "TikToks upload: таймаут ожидания YouTube — "
                            "продолжаем Done /reels/."
                        )
                    else:
                        _log(
                            "TikToks upload: YouTube готов — Done /reels/."
                        )
                _click_post_shared_done(
                    page, dialog, keep_in_background=keep_in_background
                )
                return
        except Exception:
            pass

        if _post_share_failed_visible(page):
            if retries_used >= max_auto_retries:
                raise TikTokReelsUploadError(
                    "Не удалось разместить публикацию: после «Повторить» "
                    "ошибка появилась снова."
                )
            _log(
                "TikToks upload: ошибка публикации "
                "(«Не удалось разместить…») — жмём «Повторить» "
                f"({retries_used + 1}/{max_auto_retries})…"
            )
            if not _click_post_failed_retry(page):
                raise TikTokReelsUploadError(
                    "Не удалось разместить публикацию: "
                    "кнопка «Повторить» не найдена."
                )
            retries_used += 1
            page.wait_for_timeout(1_200)
            continue

        page.wait_for_timeout(500)

    raise TikTokReelsUploadError(
        "Не дождались диалога «Post shared» / «Reel shared» после Share."
    )


def _absolute_tiktok_url(href: str) -> str:
    h = (href or "").strip()
    if not h:
        return ""
    if h.startswith("/"):
        h = "https://www.tiktok.com" + h
    return h.split("?")[0]


def _normalize_reel_url(url: str) -> str:
    """Канонический URL вида https://www.tiktok.com/reel/<id>/."""
    m = _REEL_HREF_RE.search(url or "")
    if not m:
        return (url or "").strip().split("?")[0].rstrip("/")
    return f"https://www.tiktok.com/reel/{m.group(1)}/"


def _video_id_from_reel_url(url: str) -> str:
    m = _REEL_HREF_RE.search(url or "")
    return m.group(1) if m else ""


_PROFILE_URL_RESERVED = frozenset(
    {
        "reels",
        "explore",
        "direct",
        "accounts",
        "stories",
        "p",
        "reel",
        "tv",
        "tags",
        "locations",
        "about",
        "legal",
        "web",
        "api",
        "graphql",
        "popular",
        "challenge",
        "privacy",
        "meta",
        "ads",
        "notifications",
        "nametag",
        "directory",
        "your_activity",
        "professional_dashboard",
        "archive",
    }
)


def _username_from_url(url: str) -> str:
    """Из https://www.tiktok.com/sedaguler7602026[/reels/] → sedaguler7602026."""
    try:
        from urllib.parse import urlparse

        path = urlparse((url or "").strip()).path or ""
    except Exception:
        path = ""
    parts = [p for p in path.split("/") if p]
    if not parts:
        return ""
    name = parts[0].strip().lstrip("@")
    if not name or name.lower() in _PROFILE_URL_RESERVED:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9._]{2,30}", name):
        return ""
    return name


def _username_hint_from_login(session_login: str) -> str:
    login = (session_login or "").strip().lstrip("@")
    if not login or "@" in login:  # email
        return ""
    if not re.fullmatch(r"[A-Za-z0-9._]{2,30}", login):
        return ""
    return login


def _resolve_own_username(page, *, session_login: str = "") -> str:
    """
    Username своего профиля без клика по сайдбару:
    href кнопки Profile → extract → подсказка из session_login → URL.
    """
    from zaliver.tiktok_upload.register import _extract_logged_in_username

    hint = _username_hint_from_login(session_login)
    extracted = (_extract_logged_in_username(page) or "").strip().lstrip("@")
    from_url = ""
    try:
        from_url = _username_from_url((page.url or "").strip())
    except Exception:
        from_url = ""
    username = (extracted or from_url or hint or "").strip().lstrip("@")
    _log(
        "TikToks upload: username без клика по профилю "
        f"(extracted={extracted!r}, url={from_url!r}, hint={hint!r}) → "
        f"{username!r}"
    )
    return username


def _open_own_profile(page, *, session_login: str = "") -> str:
    """
    Резолвит username своего профиля БЕЗ клика по кнопке Profile.
    Переход на страницу профиля не делаем — сразу идём на /reels/
    через ``_open_profile_reels_tab``.
    """
    username = _resolve_own_username(page, session_login=session_login)
    if not username:
        raise TikTokReelsUploadError(
            "Не удалось получить username из ссылки профиля в сайдбаре "
            "(без клика). Проверьте, что сессия TikTok активна."
        )
    return username


def _open_profile_reels_tab(
    page, username: str, *, keep_in_background: bool = False
) -> None:
    """Сразу https://www.tiktok.com/{username}/reels/ (без захода на профиль)."""
    uname = (username or "").strip().lstrip("@")
    if not uname:
        raise TikTokReelsUploadError(
            "Не удалось открыть /reels/ профиля (username пуст)."
        )
    from zaliver.tiktok_upload.register import _navigate_page_to

    reels_url = f"https://www.tiktok.com/{uname}/reels/"
    _log(f"TikToks upload: сразу открываем {reels_url} (href профиля + /reels/)…")
    _navigate_page_to(
        page,
        reels_url,
        label="IG profile reels",
        keep_in_background=keep_in_background,
    )
    page.wait_for_timeout(1_500)

    try:
        page.wait_for_selector('a[href*="/reel/"]', timeout=120_000)
    except Exception as e:
        raise TikTokReelsUploadError(
            f"На {reels_url} нет видео (сетка не прогрузилась)."
        ) from e


def _first_profile_reel_url(page, *, retries: int = 8, wait_ms: int = 4000) -> str:
    """Первый Reel-URL из сетки /username/reels/ (без клика по карточке)."""
    urls = _collect_profile_reel_urls(
        page, limit=1, retries=retries, wait_ms=wait_ms
    )
    return urls[0]


def _collect_profile_reel_urls(
    page,
    *,
    limit: int = 5,
    retries: int = 8,
    wait_ms: int = 4000,
    keep_in_background: bool = False,
) -> list[str]:
    """
    Собрать до ``limit`` уникальных Reel-URL из сетки /username/reels/
    (в порядке DOM: сверху / слева направо).

    Без клика по первому Reel: клик уводит вкладку в viewer /reel/… и ломает
    следующий залив на той же (первой) вкладке.
    """
    want = max(1, int(limit))
    last_err: Exception | None = None
    for attempt in range(1, max(1, retries) + 1):
        try:
            links = page.locator('a[href*="/reel/"]')
            n = int(links.count())
            if n <= 0:
                raise RuntimeError("no reel links")
            seen: set[str] = set()
            out: list[str] = []
            # Запас на дубли href в сетке.
            scan = min(n, max(want * 4, want))
            for i in range(scan):
                if len(out) >= want:
                    break
                href = (links.nth(i).get_attribute("href") or "").strip()
                abs_url = _absolute_tiktok_url(href)
                canon = _normalize_reel_url(abs_url)
                vid = _video_id_from_reel_url(canon)
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                out.append(canon)
            if not out:
                raise RuntimeError(f"no valid reel hrefs (links={n})")

            _log(
                f"TikToks upload: кандидаты в сетке ({len(out)}/{want}) — "
                + ", ".join(repr(u) for u in out)
                + f" (попытка {attempt}/{retries})."
            )
            return out
        except Exception as e:
            last_err = e
            _log(
                f"TikToks upload: сетка Reel ещё не готова "
                f"(попытка {attempt}/{retries}): {e!r}"
            )
            page.wait_for_timeout(wait_ms)
            try:
                # reload тоже может вытащить вкладку на передний план — в Yt+Inst
                # лучше подождать без reload.
                if keep_in_background:
                    page.wait_for_timeout(1_500)
                else:
                    page.reload(wait_until="domcontentloaded", timeout=120_000)
                    page.wait_for_timeout(1_500)
            except Exception:
                pass
    raise TikTokReelsUploadError(
        "Не удалось открыть/прочитать Reel в профиле."
        + (f" last_err={last_err!r}" if last_err else "")
    )


def _is_retryable_create_flow_error(exc: BaseException) -> bool:
    msg = str(exc) or ""
    return any(
        needle in msg
        for needle in (
            _SELECT_CROP_MISSING_ERR,
            _NEW_POST_CLICK_ERR,
            _CREATE_PUBLICATION_ERR,
            _CREATE_DIALOG_ERR,
            "не появился выбор файла",
            "не дождался статуса Uploaded",
        )
    )


def _open_tiktok_home(page, *, keep_in_background: bool = False) -> None:
    """После залива вернуться на https://www.tiktok.com/ — сайдбар Upload."""
    _log("TikToks upload: переходим на главную TikTok…")

    def _accept_leave(dialog) -> None:
        try:
            dialog.accept()
        except Exception:
            pass

    listener_attached = False
    try:
        page.on("dialog", _accept_leave)
        listener_attached = True
    except Exception:
        pass
    try:
        _navigate_page_to(
            page,
            TIKTOK_URL,
            label="Reels upload",
            keep_in_background=keep_in_background,
        )
    except Exception as e:
        _log(f"TikToks upload: переход на главную не удался: {e!r}")
    finally:
        if listener_attached:
            try:
                page.remove_listener("dialog", _accept_leave)
            except Exception:
                pass
    try:
        page.wait_for_timeout(1_000)
    except Exception:
        time.sleep(1.0)


def _reload_tiktok_home_for_retry(
    page, *, keep_in_background: bool = False
) -> None:
    """Сбросить застрявший мастер Create: закрыть диалоги и открыть главную."""
    _log(
        "TikToks upload: шаг Upload не удался — "
        "обновляем страницу и повторяем залив того же видео."
    )
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
    except Exception:
        pass
    _dismiss_discard_create_dialog(page, prefer_keep=False)
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
    except Exception:
        pass

    def _accept_leave(dialog) -> None:
        try:
            dialog.accept()
        except Exception:
            pass

    listener_attached = False
    try:
        page.on("dialog", _accept_leave)
        listener_attached = True
    except Exception:
        pass
    try:
        try:
            _navigate_page_to(
                page,
                TIKTOK_URL,
                label="Reels upload",
                keep_in_background=keep_in_background,
            )
        except Exception as e:
            _log(f"TikToks upload: переход на главную не удался: {e!r} — reload.")
            try:
                page.reload(wait_until="domcontentloaded", timeout=120_000)
            except Exception as e2:
                _log(f"TikToks upload: reload не удался: {e2!r}")
    finally:
        if listener_attached:
            try:
                page.remove_listener("dialog", _accept_leave)
            except Exception:
                pass
    try:
        page.wait_for_timeout(1_500)
    except Exception:
        time.sleep(1.5)
    _dismiss_discard_create_dialog(page, prefer_keep=False)


def _studio_file_picker_ready(page) -> bool:
    """Select video / input[type=file] — появляется не сразу после открытия Studio."""
    sels = (
        'input[type="file"][accept*="video"]',
        'input[type="file"]',
        '[data-e2e="select_video_button"]',
        '[data-e2e="select_video_container"]',
    )
    for sel in sels:
        try:
            loc = page.locator(sel)
            if int(loc.count()) <= 0:
                continue
            if sel.startswith("input"):
                return True
            try:
                if loc.first.is_visible(timeout=120):
                    return True
            except Exception:
                return True
        except Exception:
            continue
    return False


def _studio_upload_page_ready(page) -> bool:
    try:
        url = (page.url or "").lower()
    except Exception:
        url = ""
    if "tiktokstudio" in url and "upload" in url:
        return True
    if _studio_file_picker_ready(page):
        return True
    sels = (
        '[data-e2e="caption_container"]',
        '[data-e2e="post_video_button"]',
        '[data-e2e="upload_status_container"]',
    )
    for sel in sels:
        try:
            if int(page.locator(sel).count()) > 0:
                return True
        except Exception:
            continue
    return False


_STUDIO_UPLOAD_STATUS_JS = """() => {
  const box = document.querySelector('[data-e2e="upload_status_container"]');
  if (!box) return {state: 'none', text: '', pct: ''};
  const success = box.querySelector('.info-status.success');
  const info = box.querySelector('.info-status.info');
  const node = success || info || box;
  const text = String(node.innerText || '').replace(/\\s+/g, ' ').trim();
  const pctEl = box.querySelector('.info-progress-num');
  const pct = String((pctEl && pctEl.innerText) || '').trim();
  if (success || /uploaded|загружено|загрузка завершена/i.test(text)) {
    return {state: 'success', text, pct: pct || '100%'};
  }
  if (info || /\\d+(?:\\.\\d+)?\\s*mb\\s*\\/\\s*\\d/i.test(text)
      || /seconds left|осталось|сек\\.?\\s+осталось/i.test(text)
      || /cloudupload/i.test(box.innerHTML || '')) {
    return {state: 'uploading', text, pct};
  }
  return {state: 'unknown', text, pct};
}"""


def _studio_upload_status(page) -> dict[str, str]:
    try:
        raw = page.evaluate(_STUDIO_UPLOAD_STATUS_JS)
    except Exception:
        return {"state": "none", "text": "", "pct": ""}
    if not isinstance(raw, dict):
        return {"state": "none", "text": "", "pct": ""}
    return {
        "state": str(raw.get("state") or "none"),
        "text": str(raw.get("text") or ""),
        "pct": str(raw.get("pct") or ""),
    }


def _studio_file_uploaded(page) -> bool:
    return _studio_upload_status(page).get("state") == "success"


def _wait_studio_file_picker(page, *, timeout_s: float = 90.0) -> None:
    """Ждём, пока Studio отрисует Select video / hidden file input."""
    if _studio_file_uploaded(page) or _studio_file_picker_ready(page):
        return
    _log("TikToks upload: ждём появления выбора файла на Studio…")
    deadline = time.monotonic() + max(8.0, float(timeout_s))
    last_log = 0.0
    while time.monotonic() < deadline:
        _dismiss_studio_modals(page)
        if _studio_file_uploaded(page) or _studio_file_picker_ready(page):
            _log("TikToks upload: выбор файла на странице появился.")
            return
        now = time.monotonic()
        if now - last_log >= 8.0:
            last_log = now
            _log("TikToks upload: Select video / input[type=file] ещё нет, ждём…")
        try:
            page.wait_for_timeout(250)
        except Exception:
            time.sleep(0.25)
    raise TikTokReelsUploadError(
        "На странице TikTok Studio не появился выбор файла (Select video)."
    )


def _wait_studio_file_uploaded(
    page, *, timeout_s: float = 900.0, on_tick=None
) -> None:
    """Ждём Uploaded / .info-status.success, не Post пока идёт 24MB/37MB."""
    st = _studio_upload_status(page)
    if st.get("state") == "success":
        _log(f"TikToks upload: файл уже загружен ({st.get('text') or 'Uploaded'}).")
        if on_tick is not None:
            try:
                on_tick()
            except Exception:
                pass
        return
    _log("TikToks upload: ждём окончания загрузки файла в Studio…")
    deadline = time.monotonic() + max(30.0, float(timeout_s))
    last_log = 0.0
    last_key = ""
    last_tick = 0.0
    while time.monotonic() < deadline:
        _dismiss_studio_modals(page)
        st = _studio_upload_status(page)
        state = st.get("state") or "none"
        key = f"{state}|{st.get('pct')}|{st.get('text')}"
        now = time.monotonic()
        if on_tick is not None and now - last_tick >= 1.2:
            last_tick = now
            try:
                on_tick()
            except Exception:
                pass
        if state == "success":
            _log(
                "TikToks upload: загрузка файла завершена "
                f"({st.get('text') or 'Uploaded'})."
            )
            return
        if now - last_log >= 5.0 and key != last_key:
            last_log = now
            last_key = key
            extra = st.get("pct") or ""
            txt = st.get("text") or state
            _log(
                "TikToks upload: файл ещё грузится"
                + (f" {extra}" if extra else "")
                + (f" — {txt}" if txt else "")
                + "…"
            )
        try:
            page.wait_for_timeout(400)
        except Exception:
            time.sleep(0.4)
    raise TikTokReelsUploadError(
        "Файл не дождался статуса Uploaded в TikTok Studio."
    )


def _try_click_sidebar_upload_once(page, *, appear_timeout_ms: float = 250) -> bool:
    wait_ms = max(50, int(appear_timeout_ms))
    locators = (
        page.locator('a[data-e2e="nav-upload"]'),
        page.locator('[data-e2e="nav-upload"]'),
        page.get_by_role(
            "button",
            name=re.compile(r"^(upload|загрузить)(\s+видео)?$", re.I),
        ),
        page.get_by_role(
            "link",
            name=re.compile(r"^(upload|загрузить)(\s+видео)?$", re.I),
        ),
        page.locator(
            'a[aria-label="Upload" i], a[aria-label="Загрузить" i], '
            'button[aria-label="Upload" i], button[aria-label="Загрузить" i], '
            'a[aria-label="Загрузить видео" i], '
            'button[aria-label="Загрузить видео" i]'
        ),
    )
    for loc in locators:
        try:
            loc.first.wait_for(state="attached", timeout=wait_ms)
        except Exception:
            continue
        target = loc.first
        try:
            href = target.get_attribute("href") or ""
        except Exception:
            href = ""
        try:
            _dom_click(target)
        except Exception:
            try:
                target.click(timeout=5_000, force=True)
            except Exception:
                continue
        _log(
            "TikToks upload: клик по Upload"
            + (f" href={href!r}" if href else "")
            + "."
        )
        return True
    return False


def _click_sidebar_upload(page, *, max_seconds: float = 90.0) -> None:
    """Сайдбар главной: кнопка Upload → TikTok Studio."""
    if _studio_upload_page_ready(page):
        _log("TikToks upload: страница Studio Upload уже открыта.")
        return
    _log("TikToks upload: ищем кнопку Upload в сайдбаре…")
    deadline = time.monotonic() + max(10.0, float(max_seconds))
    last_url = ""
    while time.monotonic() < deadline:
        select_tiktok_personalized_ads_if_present(page)
        if _studio_upload_page_ready(page):
            return
        try:
            last_url = (page.url or "").strip()
        except Exception:
            last_url = ""
        remaining_ms = max(50.0, (deadline - time.monotonic()) * 1000.0)
        if not _try_click_sidebar_upload_once(
            page, appear_timeout_ms=min(300.0, remaining_ms)
        ):
            continue
        settle_until = time.monotonic() + 4.0
        while time.monotonic() < settle_until:
            if _studio_upload_page_ready(page):
                return
            _dismiss_studio_modals(page)
            try:
                page.wait_for_timeout(150)
            except Exception:
                time.sleep(0.15)
    if _studio_upload_page_ready(page):
        return
    raise TikTokReelsUploadError(
        _NEW_POST_CLICK_ERR + (f" URL={last_url!r}" if last_url else "")
    )


def _wait_studio_upload_page(page, *, timeout_s: float = 90.0):
    deadline = time.monotonic() + max(8.0, float(timeout_s))
    last_url = ""
    while time.monotonic() < deadline:
        try:
            last_url = (page.url or "").strip()
        except Exception:
            last_url = ""
        _dismiss_studio_modals(page)
        if _studio_upload_page_ready(page):
            scope = page.locator(
                '[data-e2e="select_video_container"]'
            ).or_(page.locator("div.upload")).or_(page.locator("body"))
            _log(
                "TikToks upload: страница загрузки Studio открыта "
                f"URL={last_url!r}."
            )
            _wait_studio_file_picker(page)
            return scope.first
        try:
            page.wait_for_timeout(200)
        except Exception:
            time.sleep(0.2)
    raise TikTokReelsUploadError(
        _CREATE_DIALOG_ERR + (f" URL={last_url!r}" if last_url else "")
    )


def _dismiss_content_restriction_modal(page) -> bool:
    """«На контент могут быть наложены ограничения» — закрыть крестиком."""
    try:
        dlg = page.locator('[role="dialog"]').filter(
            has_text=_CONTENT_LIMIT_TITLE_RE
        )
        if int(dlg.count()) <= 0:
            return False
        box = dlg.first
        try:
            if not box.is_visible(timeout=200):
                return False
        except Exception:
            return False
        close = box.locator(".common-modal-close")
        if int(close.count()) <= 0:
            close = box.locator(".common-modal-close-icon")
        if int(close.count()) <= 0:
            return False
        _dom_click(close.first)
        _log("TikToks upload: закрыли окно ограничений контента.")
        page.wait_for_timeout(300)
        return True
    except Exception:
        return False


def _click_button_by_label(root, label_re: re.Pattern[str]) -> bool:
    """Кнопка по доступному имени или видимому тексту. Клик в DOM, не по координатам."""

    def _press(btn) -> bool:
        try:
            if not btn.is_visible(timeout=0):
                return False
        except Exception:
            return False
        try:
            _dom_click(btn)
            return True
        except Exception:
            try:
                btn.click(timeout=3_000, force=True)
                return True
            except Exception:
                return False

    try:
        named = root.get_by_role("button", name=label_re)
        named_n = int(named.count())
    except Exception:
        named_n = 0
        named = None
    if named is not None:
        for i in range(min(named_n, 4)):
            if _press(named.nth(i)):
                return True
    try:
        raw = root.locator("button")
        raw_n = int(raw.count())
    except Exception:
        return False
    for i in range(min(raw_n, 6)):
        btn = raw.nth(i)
        try:
            text = (btn.inner_text(timeout=250) or "").strip()
        except Exception:
            continue
        if label_re.search(text) and _press(btn):
            return True
    return False


def _accept_prompt(
    page,
    title_re: re.Pattern[str],
    button_re: re.Pattern[str],
    *,
    before_click=None,
) -> bool:
    """Согласиться с видимой модалкой, в тексте которой есть title_re."""
    scopes = (
        page.locator('[role="dialog"]'),
        page.locator(".TUXModal.common-modal, .common-modal-confirm-modal"),
    )
    for scope in scopes:
        try:
            n = int(scope.count())
        except Exception:
            n = 0
        for i in range(min(n, 4)):
            box = scope.nth(i)
            try:
                if not box.is_visible(timeout=0):
                    continue
            except Exception:
                continue
            try:
                text = box.inner_text(timeout=400) or ""
            except Exception:
                continue
            if not title_re.search(text):
                continue
            if before_click is not None:
                try:
                    before_click(box)
                except Exception:
                    pass
            if not _click_button_by_label(box, button_re):
                continue
            try:
                page.wait_for_timeout(200)
            except Exception:
                time.sleep(0.2)
            return True
    return False


def _ensure_content_check_boxes_on(box) -> None:
    """В окне automatic content checks галочки уже включены — не снимаем их."""
    try:
        boxes = box.locator('input[type="checkbox"]')
        n = int(boxes.count())
    except Exception:
        return
    for i in range(min(n, 4)):
        cb = boxes.nth(i)
        try:
            if cb.is_checked():
                continue
            cb.evaluate(
                """(el) => {
                    const label = el.closest('label');
                    (label || el).click();
                }"""
            )
        except Exception:
            continue


def _dismiss_editor_tooltips(page) -> bool:
    """Got it: «New editing features added» и «Phone mode»."""
    closed = False
    try:
        tips = page.locator(".tutorial-tooltip, .editor-guide-tooltip")
        n = int(tips.count())
    except Exception:
        n = 0
    for i in range(min(n, 4)):
        box = tips.nth(i)
        try:
            if not box.is_visible(timeout=0):
                continue
        except Exception:
            continue
        if not _click_button_by_label(box, _GOT_IT_BTN_RE):
            continue
        closed = True
        _log("TikToks upload: закрыли подсказку редактора (Got it).")
        try:
            page.wait_for_timeout(200)
        except Exception:
            time.sleep(0.2)
    return closed


def _dismiss_studio_modals(page) -> None:
    """Turn on, Allow (отложка), Got it (обучение Studio и редактор)."""
    _dismiss_content_restriction_modal(page)
    if _accept_prompt(
        page,
        re.compile(
            r"automatic content checks|автоматическ\w*\s+проверк",
            re.I,
        ),
        _TURN_ON_BTN_RE,
        before_click=_ensure_content_check_boxes_on,
    ):
        _log("TikToks upload: включили автоматические проверки контента (Turn on).")
    try:
        dlg = page.locator('[role="dialog"]')
        n = int(dlg.count())
    except Exception:
        n = 0
    for i in range(min(n, 4)):
        try:
            box = dlg.nth(i)
            if not box.is_visible(timeout=0):
                continue
        except Exception:
            continue
        try:
            text = box.inner_text(timeout=300) or ""
        except Exception:
            text = ""
        if re.search(r"content check|проверк", text, re.I):
            _ensure_content_check_boxes_on(box)
        if _click_button_by_label(box, _TURN_ON_BTN_RE):
            _log("TikToks upload: в модалке нажали Turn on.")
            try:
                page.wait_for_timeout(200)
            except Exception:
                time.sleep(0.2)
            continue
        if _click_button_by_label(box, _GOT_IT_BTN_RE):
            _log("TikToks upload: закрыли обучение (Got it).")
            try:
                page.wait_for_timeout(200)
            except Exception:
                time.sleep(0.2)
    if _accept_prompt(
        page,
        re.compile(
            r"saved for scheduled posting|отложенн\w*\s+публикац|scheduled posting",
            re.I,
        ),
        _ALLOW_SCHEDULE_RE,
    ):
        _log("TikToks upload: разрешили сохранение видео для отложки.")
    _dismiss_editor_tooltips(page)
    _dismiss_info_dialogs(page)


def _studio_details_ready(page) -> bool:
    """Форма Details (описание / Post / статус файла) — не путать с готовностью Post."""
    sels = (
        '[data-e2e="caption_container"]',
        '[data-e2e="post_video_button"]',
        '[data-e2e="upload_status_container"]',
    )
    for sel in sels:
        try:
            if int(page.locator(sel).count()) > 0:
                return True
        except Exception:
            continue
    return False


def _wait_studio_details(page, *, timeout_s: float = 300.0) -> None:
    deadline = time.monotonic() + max(15.0, float(timeout_s))
    while time.monotonic() < deadline:
        _dismiss_studio_modals(page)
        if _studio_details_ready(page):
            _log("TikToks upload: форма Details после загрузки файла видна.")
            return
        try:
            page.wait_for_timeout(250)
        except Exception:
            time.sleep(0.25)
    raise TikTokReelsUploadError(
        "После выбора файла не появилась форма описания TikTok Studio."
    )


def _visible_text_match_count(page, pattern: re.Pattern[str], *, limit: int = 8) -> int:
    try:
        loc = page.get_by_text(pattern)
        n = int(loc.count())
    except Exception:
        return 0
    shown_n = 0
    for i in range(min(n, limit)):
        el = loc.nth(i)
        try:
            if el.is_visible(timeout=80):
                shown_n += 1
                continue
        except Exception:
            pass
        try:
            shown = el.evaluate(
                """(node) => {
                    const row = node.closest('[data-show]');
                    if (row && String(row.getAttribute('data-show')) === 'false') {
                        return false;
                    }
                    const st = window.getComputedStyle(node);
                    return st && st.display !== 'none' && st.visibility !== 'hidden';
                }"""
            )
            if shown:
                shown_n += 1
        except Exception:
            continue
    return shown_n


def _copyright_check_in_progress(page) -> bool:
    return _visible_text_match_count(page, _CHECKING_PROGRESS_RE) > 0


def _copyright_checks_passed(page) -> bool:
    """«Проблем не обнаружено» по проверке музыки и/или контента."""
    return _visible_text_match_count(page, _CHECKING_OK_RE) > 0


def _content_check_card(page):
    """Find the active content check without touching other TikTok switches."""
    return page.locator(".card").filter(
        has=page.locator('.status-checking[data-show="true"]')
    ).filter(has=page.locator('.headline-switch .Switch__content'))


def _disable_content_check(page) -> bool:
    try:
        cards = _content_check_card(page)
        for i in range(int(cards.count())):
            card = cards.nth(i)
            if not card.is_visible():
                continue
            switch = card.locator('.headline-switch .Switch__content').first
            if switch.get_attribute('aria-checked') != 'true':
                continue
            switch.click(timeout=2_000)
            page.wait_for_timeout(300)
            if switch.get_attribute('aria-checked') == 'false':
                return True
    except Exception:
        pass
    return False


def _wait_copyright_checks_done(
    page, *, timeout_s: float = 1_200.0, on_tick=None
) -> None:
    """Ждём «Проблем не обнаружено» / конец Checking in progress, затем сразу Post."""
    started = time.monotonic()
    logged = False
    last_tick = 0.0
    content_check_started = None
    last_disable_attempt = 0.0
    deadline = started + max(30.0, float(timeout_s))
    while time.monotonic() < deadline:
        _dismiss_studio_modals(page)
        now = time.monotonic()
        if on_tick is not None and now - last_tick >= 1.2:
            last_tick = now
            try:
                on_tick()
            except Exception:
                pass
        passed = _copyright_checks_passed(page)
        in_progress = _copyright_check_in_progress(page)
        try:
            cards = _content_check_card(page)
            content_checking = any(
                cards.nth(i).is_visible(timeout=80) for i in range(int(cards.count()))
            )
        except Exception:
            content_checking = False
        if content_checking:
            if content_check_started is None:
                content_check_started = now
            elif now - content_check_started >= 180 and now - last_disable_attempt >= 5:
                last_disable_attempt = now
                if _disable_content_check(page):
                    _log("TikToks upload: проверка контента длится не менее трёх минут, отключили Content check lite.")
                    content_check_started = None
                    continue
        else:
            content_check_started = None
        if passed and not in_progress:
            _log(
                "TikToks upload: проверка музыки/контента — "
                "проблем не обнаружено, публикуем."
            )
            return
        if passed and in_progress:
            if not logged:
                logged = True
                _log(
                    "TikToks upload: часть проверок прошла — "
                    "ждём остальные (Checking in progress)…"
                )
        elif not in_progress:
            if logged:
                _log("TikToks upload: проверка музыки/контента завершена.")
            return
        elif not logged:
            logged = True
            _log("TikToks upload: ждём окончание проверки музыки/контента…")
        try:
            page.wait_for_timeout(400)
        except Exception:
            time.sleep(0.4)
    raise TikTokReelsUploadError(
        "Не дождались окончания проверки музыки/контента перед Post."
    )


def _snap_tiktok_schedule_minute(minute: int) -> int:
    """Список минут TikTok — шаг 5."""
    return max(0, min(55, (int(minute) // 5) * 5))


def _tiktok_timezone_offset(text: str) -> timedelta | None:
    match = re.search(r"\b(?:GMT|UTC)\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?", text, re.I)
    if not match:
        return timedelta(0) if re.search(r"\b(?:GMT|UTC)\b", text, re.I) else None
    hours, minutes = int(match.group(2)), int(match.group(3) or 0)
    if hours > 14 or minutes > 59:
        return None
    offset = timedelta(hours=hours, minutes=minutes)
    return -offset if match.group(1) == "-" else offset


def _tiktok_schedule_local_datetime(page, dt: datetime) -> datetime:
    """Выбираем пояс компьютера либо используем текущий пояс профиля TikTok."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        from tzlocal import get_localzone
        local_zone = get_localzone()
        local_dt = dt.astimezone(local_zone)
        zone_name = getattr(local_zone, "key", str(local_zone))
    except Exception:
        local_dt = dt.astimezone()
        zone_name = ""

    raw = ""
    current_zone = None
    field = None
    try:
        controls = page.locator('.timezone-select:visible')
        if not controls.count():
            _log("TikToks upload: выбор часового пояса не найден, используется локальное время компьютера.")
            return local_dt
        control = controls.first
        inputs = control.locator('input')
        if inputs.count():
            field = inputs.first
            raw = (field.input_value(timeout=2_000) or "").strip()

        # На странице могут быть и другие списки (часы и минуты). Ищем
        # именно список, в котором находятся пункты часовых поясов.
        listbox = page.locator('[role="listbox"]:visible').filter(
            has=page.locator('.timezone-option')
        ).first
        if not listbox.count():
            trigger = control.locator('[role="combobox"]').first
            trigger.click(timeout=5_000)
            listbox.wait_for(state="visible", timeout=5_000)

        options = listbox.locator('[role="option"]')
        entries = options.evaluate_all("""items => items.map(el => ({
            zone: (el.getAttribute('data-value') || '').replace(/^"|"$/g, ''),
            label: (el.innerText || '').trim(),
            selected: el.getAttribute('aria-selected') === 'true' || el.getAttribute('data-selected') === 'true'
        }))""")
        candidates = []
        named = None
        for index, entry in enumerate(entries):
            try:
                option_zone = ZoneInfo(entry['zone'])
                option_dt = dt.astimezone(option_zone)
            except (ZoneInfoNotFoundError, ValueError, KeyError):
                continue
            if entry.get('selected'):
                current_zone = option_zone
            item = (index, entry, option_dt)
            if zone_name and entry['zone'].casefold() == zone_name.casefold():
                named = item
            if option_dt.utcoffset() == local_dt.utcoffset():
                candidates.append(item)
        selected = named or (candidates[0] if candidates else None)
        if selected:
            index, entry, selected_dt = selected
            if not entry.get('selected'):
                # После клика прежний выбранный пояс больше нельзя считать актуальным.
                current_zone = None
                options.nth(index).click(timeout=5_000)
                page.wait_for_timeout(300)
                if field is None or (field.input_value(timeout=2_000) or '').strip() != entry['label']:
                    raise ValueError(f"TikTok не подтвердил выбор {entry['zone']}")
            else:
                page.keyboard.press('Escape')
            _log(f"TikToks upload: выбран часовой пояс {entry['zone']} ({entry['label']}).")
            return selected_dt
    except Exception as exc:
        _log(f"TikToks upload: не удалось выбрать часовой пояс компьютера: {exc}.")
    try:
        page.keyboard.press('Escape')
    except Exception:
        pass
    if field is not None:
        try:
            raw = (field.input_value(timeout=2_000) or '').strip()
        except Exception:
            pass
    if current_zone is not None:
        current_dt = dt.astimezone(current_zone)
        _log(f"TikToks upload: оставлен часовой пояс профиля {current_zone}, время {current_dt:%Y-%m-%d %H:%M}.")
        return current_dt
    offset = _tiktok_timezone_offset(raw)
    if offset is not None:
        from datetime import timezone
        current_dt = dt.astimezone(timezone(offset))
        _log(f"TikToks upload: оставлен часовой пояс TikTok ({raw}), время {current_dt:%Y-%m-%d %H:%M}.")
        return current_dt
    _log(f"TikToks upload: часовой пояс не изменён ({raw or 'не определён'}), используется локальное время компьютера {local_dt:%Y-%m-%d %H:%M}.")
    return local_dt


def _tiktok_month_number(title: str) -> int | None:
    raw = (title or "").strip().lower()
    for key, num in _TT_MONTHS.items():
        if raw.startswith(key):
            return num
    return None


def _click_post_schedule_radio(page, *, schedule: bool) -> None:
    value = "schedule" if schedule else "post_now"
    radio = page.locator(
        f'[data-e2e="schedule_container"] input[name="postSchedule"][value="{value}"]'
    )
    radio.first.wait_for(state="attached", timeout=20_000)
    try:
        radio.first.scroll_into_view_if_needed(timeout=5_000)
    except Exception:
        pass
    try:
        if radio.first.is_checked():
            _log(
                "TikToks upload: уже выбрано "
                + ("«Запланировать»." if schedule else "«Сейчас».")
            )
            return
    except Exception:
        pass
    label = radio.locator("xpath=ancestor::label[1]")
    clicked = False
    try:
        if int(label.count()) > 0:
            label.first.click(timeout=8_000)
            clicked = True
    except Exception:
        clicked = False
    page.wait_for_timeout(250)
    # TikTok may show a consent dialog before it commits the radio selection.
    if schedule:
        _allow_tiktok_schedule_storage(page)
    try:
        checked = radio.first.is_checked()
    except Exception:
        checked = False
    if not checked:
        try:
            radio.first.click(timeout=8_000, force=True)
            clicked = True
        except Exception:
            pass
        page.wait_for_timeout(250)
        try:
            checked = radio.first.is_checked()
        except Exception:
            checked = False
    if not checked:
        try:
            radio.first.evaluate(
                """(el) => {
                    el.click();
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                }"""
            )
            clicked = True
        except Exception:
            pass
        page.wait_for_timeout(300)
        try:
            checked = radio.first.is_checked()
        except Exception:
            checked = False
    if not checked:
        raise TikTokReelsUploadError(
            "Не удалось выбрать "
            + ("«Запланировать»." if schedule else "«Сейчас».")
        )
    if not clicked:
        return
    _log(
        "TikToks upload: выбрано "
        + ("«Запланировать»." if schedule else "«Сейчас».")
    )


def _allow_tiktok_schedule_storage(page) -> None:
    """Модалка «Разрешить сохранять видео для отложенной публикации?»."""
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        try:
            dialogs = page.locator('[role="dialog"]')
            n = int(dialogs.count())
        except Exception:
            n = 0
        for i in range(min(n, 4)):
            box = dialogs.nth(i)
            try:
                text = box.inner_text(timeout=600) or ""
            except Exception:
                continue
            if not re.search(r"отложенн|schedul", text, re.I):
                continue
            if not _click_button_by_label(box, _ALLOW_SCHEDULE_RE):
                continue
            _log("TikToks upload: разрешили сохранение видео для отложки.")
            page.wait_for_timeout(400)
            break
        picker = page.locator('[data-e2e="schedule_container"] .scheduled-picker')
        try:
            if int(picker.count()) > 0 and picker.first.is_visible(timeout=200):
                return
        except Exception:
            pass
        page.wait_for_timeout(200)


def _scheduled_picker_input(page, *, kind: str):
    """kind: time (HH:MM) или date (YYYY-MM-DD)."""
    box = page.locator('[data-e2e="schedule_container"] .scheduled-picker')
    box.first.wait_for(state="visible", timeout=15_000)
    inputs = box.locator("input")
    pattern = r"\d{2}:\d{2}" if kind == "time" else r"\d{4}-\d{2}-\d{2}"
    count = int(inputs.count())
    for i in range(count):
        field = inputs.nth(i)
        try:
            val = (field.input_value(timeout=1_000) or "").strip()
        except Exception:
            val = ""
        if re.fullmatch(pattern, val):
            return field
    raise TikTokReelsUploadError(
        "Не найдено поле "
        + ("времени" if kind == "time" else "даты")
        + " отложки TikTok."
    )


def _set_tiktok_schedule_clock(page, dt: datetime) -> None:
    hour = f"{dt.hour:02d}"
    minute = f"{_snap_tiktok_schedule_minute(dt.minute):02d}"
    new_picker = page.locator(
        '[data-e2e="schedule_container"] .scheduled-picker '
        '.Picker__trigger:has([data-icon="Clock"])'
    )
    if new_picker.count():
        field = new_picker.first
        field.click(timeout=8_000)
        panel = page.locator('.TimePicker__panel:visible').first
        panel.wait_for(state="visible", timeout=8_000)
        columns = panel.locator('[role="listbox"]')
        if columns.count() < 2:
            raise TikTokReelsUploadError("Не найдены списки часов и минут TikTok.")
        for index, value in ((0, hour), (1, minute)):
            option = columns.nth(index).locator('[role="option"]').filter(
                has_text=re.compile(rf'^\s*{value}\s*$')
            ).first
            if option.get_attribute("data-disabled") == "true" or option.get_attribute("disabled") is not None:
                raise TikTokReelsUploadError(f"Время {hour}:{minute} недоступно в TikTok.")
            option.click(timeout=8_000)
            page.wait_for_timeout(150)
        page.keyboard.press("Escape")
        page.wait_for_timeout(150)
        _log(f"TikToks upload: время отложки — {hour}:{minute}.")
        return
    field = _scheduled_picker_input(page, kind="time")
    field.click(timeout=8_000)
    page.wait_for_timeout(300)
    picker = page.locator(
        ".tiktok-timepicker-time-picker-container:not(.tiktok-timepicker-invisible)"
    )
    picker.first.wait_for(state="visible", timeout=8_000)
    hour_item = picker.locator(".tiktok-timepicker-left").filter(
        has_text=re.compile(rf"^\s*{hour}\s*$")
    )
    minute_item = picker.locator(".tiktok-timepicker-right").filter(
        has_text=re.compile(rf"^\s*{minute}\s*$")
    )
    hour_item.first.click(timeout=8_000)
    page.wait_for_timeout(150)
    minute_item.first.click(timeout=8_000)
    page.wait_for_timeout(200)
    try:
        page.keyboard.press("Escape")
    except Exception:
        pass
    page.wait_for_timeout(150)
    _log(f"TikToks upload: время отложки — {hour}:{minute}.")


def _set_tiktok_schedule_date(page, dt: datetime) -> None:
    new_picker = page.locator(
        '[data-e2e="schedule_container"] .scheduled-picker '
        '.Picker__trigger:has([data-icon="Calendar"])'
    )
    if new_picker.count():
        new_picker.first.click(timeout=8_000)
        cal = page.locator('.DatePicker__panel:visible').first
        cal.wait_for(state="visible", timeout=8_000)
        for _ in range(24):
            month_text = cal.locator('.DatePicker__titleMonth').inner_text(timeout=2_000)
            year_text = cal.locator('.DatePicker__titleYear').inner_text(timeout=2_000)
            month = _tiktok_month_number(month_text)
            year_match = re.search(r'\d{4}', year_text)
            if not month or not year_match:
                raise TikTokReelsUploadError(f"Не удалось прочитать месяц календаря TikTok: {month_text} {year_text}.")
            current = (int(year_match.group()), month)
            target = (dt.year, dt.month)
            if current == target:
                break
            arrows = cal.locator('.DatePicker__header .DatePicker__nav')
            arrows.nth(1 if current < target else 0).click(timeout=5_000)
            page.wait_for_timeout(200)
        else:
            raise TikTokReelsUploadError(f"Не удалось открыть {dt.month:02d}.{dt.year} в календаре TikTok.")
        day = cal.locator('button.DatePicker__day[data-outside="false"]').filter(
            has_text=re.compile(rf'^\s*{dt.day}\s*$')
        ).first
        if not day.count() or day.get_attribute('data-disabled') == 'true' or not day.is_enabled():
            raise TikTokReelsUploadError(f"Дата {dt:%Y-%m-%d} недоступна в календаре TikTok.")
        day.click(timeout=8_000)
        page.wait_for_timeout(200)
        _log(f"TikToks upload: дата отложки — {dt:%Y-%m-%d}.")
        return
    field = _scheduled_picker_input(page, kind="date")
    field.click(timeout=8_000)
    page.wait_for_timeout(300)
    cal = page.locator(".calendar-wrapper")
    cal.first.wait_for(state="visible", timeout=8_000)
    for _ in range(24):
        month_title = (
            cal.locator(".month-title").first.inner_text(timeout=2_000) or ""
        ).strip()
        year_title = (
            cal.locator(".year-title").first.inner_text(timeout=2_000) or ""
        ).strip()
        month = _tiktok_month_number(month_title)
        try:
            year = int(re.search(r"\d{4}", year_title).group(0))
        except Exception:
            year = 0
        if month == dt.month and year == dt.year:
            break
        forward = (year, month or 0) < (dt.year, dt.month)
        arrows = cal.locator(".month-header-wrapper .arrow")
        arrows.nth(1 if forward else 0).click(timeout=5_000)
        page.wait_for_timeout(200)
    else:
        raise TikTokReelsUploadError(
            f"Не удалось открыть {dt.month:02d}.{dt.year} в календаре TikTok."
        )
    clicked = cal.evaluate(
        """(root, day) => {
            const rows = [...root.querySelectorAll('.days-wrapper')];
            const cells = [];
            for (const row of rows) {
                cells.push(...row.querySelectorAll('span.day'));
            }
            let start = -1;
            for (let i = 0; i < cells.length; i++) {
                const n = parseInt((cells[i].textContent || '').trim(), 10);
                const prev = i > 0
                    ? parseInt((cells[i - 1].textContent || '').trim(), 10)
                    : 0;
                if (n === 1 && (i === 0 || prev > 20)) {
                    start = i;
                    break;
                }
            }
            if (start < 0) return false;
            const cell = cells[start + day - 1];
            if (!cell) return false;
            cell.click();
            return true;
        }""",
        dt.day,
    )
    if not clicked:
        raise TikTokReelsUploadError(
            f"Не найден день {dt.day} в календаре TikTok."
        )
    page.wait_for_timeout(200)
    _log(f"TikToks upload: дата отложки — {dt:%Y-%m-%d}.")


def _apply_tiktok_schedule(page, when: datetime) -> None:
    from zaliver.youtube_upload.schedule_publish import parse_msk_datetime

    dt = parse_msk_datetime(when)
    if dt is None:
        raise TikTokReelsUploadError("Некорректное время отложенной публикации TikTok.")
    _log(
        "TikToks upload: отложка — "
        f"{dt.strftime('%d.%m.%Y %H:%M')} МСК…"
    )
    _click_post_schedule_radio(page, schedule=True)
    _allow_tiktok_schedule_storage(page)
    dt = _tiktok_schedule_local_datetime(page, dt)
    _set_tiktok_schedule_date(page, dt)
    _set_tiktok_schedule_clock(page, dt)
    new_date = page.locator(
        '[data-e2e="schedule_container"] .scheduled-picker '
        '.Picker__trigger:has([data-icon="Calendar"])'
    )
    if new_date.count():
        new_date.first.click(timeout=8_000)
        cal = page.locator('.DatePicker__panel:visible').first
        cal.wait_for(state="visible", timeout=8_000)
        month = _tiktok_month_number(cal.locator('.DatePicker__titleMonth').inner_text(timeout=2_000))
        year_text = cal.locator('.DatePicker__titleYear').inner_text(timeout=2_000)
        selected = cal.locator('button.DatePicker__day[data-outside="false"][aria-selected="true"]')
        try:
            year = int(re.search(r'\d{4}', year_text).group())
            day = int(selected.first.inner_text(timeout=2_000).strip())
            date_value = datetime(year, month or 0, day).strftime('%Y-%m-%d')
        except (ValueError, AttributeError):
            raise TikTokReelsUploadError("Не удалось проверить выбранную дату в календаре TikTok.")
        finally:
            page.keyboard.press("Escape")
    else:
        date_value = _scheduled_picker_input(page, kind="date").input_value().strip()
    new_time = page.locator(
        '[data-e2e="schedule_container"] .scheduled-picker '
        '.Picker__trigger:has([data-icon="Clock"]) .Picker__value'
    )
    time_value = (
        new_time.first.inner_text(timeout=2_000).strip()
        if new_time.count() else
        _scheduled_picker_input(page, kind="time").input_value().strip()
    )
    wanted_time = f"{dt.hour:02d}:{_snap_tiktok_schedule_minute(dt.minute):02d}"
    if date_value != dt.strftime("%Y-%m-%d") or time_value != wanted_time:
        raise TikTokReelsUploadError(
            "TikTok не сохранил выбранные дату и время отложенной публикации: "
            f"ожидалось {dt:%Y-%m-%d} {wanted_time}, получено {date_value} {time_value}."
        )


def _apply_recommended_tiktok_music(page) -> None:
    """Sounds → случайный трек из первых пяти рекомендаций → Save."""
    _dismiss_studio_modals(page)
    _log("TikToks upload: открываем Sounds…")
    sounds = page.locator('button[data-button-name="sounds"]').first
    try:
        sounds.click(timeout=15_000)
    except Exception as exc:
        raise TikTokReelsUploadError(
            f"Не удалось открыть Sounds: {exc}"
        ) from exc
    _dismiss_studio_modals(page)
    items = page.locator(".MusicPanelMusicItem__wrap")
    deadline = time.monotonic() + 20.0
    available = 0
    while time.monotonic() < deadline:
        _dismiss_studio_modals(page)
        try:
            available = int(items.count())
        except Exception:
            available = 0
        if available > 0:
            break
        page.wait_for_timeout(200)
    if available <= 0:
        raise TikTokReelsUploadError(
            "Список рекомендаций музыки не появился."
        )
    pick = random.randint(0, min(5, available) - 1)
    row = items.nth(pick)
    title = ""
    try:
        title = (
            row.locator(".MusicPanelMusicItem__infoBasicTitle").inner_text(
                timeout=2_000
            )
            or ""
        ).strip()
    except Exception:
        title = ""
    _log(f"TikToks upload: музыка из рекомендаций #{pick + 1} {title!r}.")
    _dismiss_studio_modals(page)
    tracks = page.locator('[data-mov-timeline-el-type="track"]')
    try:
        before = int(tracks.count())
    except Exception:
        before = 0
    try:
        row.locator(".MusicPanelMusicItem__operation button").first.click(
            timeout=8_000
        )
    except Exception as exc:
        raise TikTokReelsUploadError(
            f"Не удалось добавить трек #{pick + 1}: {exc}"
        ) from exc
    deadline = time.monotonic() + 15.0
    appeared = False
    while time.monotonic() < deadline:
        _dismiss_studio_modals(page)
        try:
            if int(tracks.count()) > before:
                appeared = True
                break
        except Exception:
            pass
        page.wait_for_timeout(200)
    if not appeared:
        raise TikTokReelsUploadError(
            "Трек не появился на звуковой дорожке."
        )
    _dismiss_studio_modals(page)
    save = page.locator(
        ".clip-forge-editor-header-right button.Button__root--type-primary"
    ).first
    try:
        save.click(timeout=8_000)
    except Exception as exc:
        raise TikTokReelsUploadError(
            f"Не удалось сохранить музыку: {exc}"
        ) from exc
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        _dismiss_studio_modals(page)
        try:
            editor = page.locator(".clip-forge-editor-container")
            editor_open = int(editor.count()) > 0 and editor.first.is_visible()
        except Exception:
            editor_open = False
        try:
            back = sounds.is_visible()
        except Exception:
            back = False
        if back and not editor_open:
            _log("TikToks upload: музыка сохранена, снова страница загрузки.")
            return
        page.wait_for_timeout(200)
    raise TikTokReelsUploadError(
        "После сохранения музыки не вернулись на страницу загрузки."
    )


def _confirm_post_before_checks(page) -> bool:
    """Подтверждаем только окно публикации до окончания проверок."""
    dialog = page.locator('[role="dialog"]:visible').filter(
        has_text=re.compile(r'continue to post|still checking|продолжить публикац|проверка.*не заверш', re.I)
    ).first
    try:
        dialog.wait_for(state="visible", timeout=3_000)
    except Exception:
        return False
    button = dialog.get_by_role(
        'button', name=re.compile(r'^(?:post now|опубликовать сейчас|опубликовать)$', re.I)
    ).first
    try:
        button.click(timeout=5_000)
        dialog.wait_for(state="hidden", timeout=10_000)
    except Exception as exc:
        raise TikTokReelsUploadError(
            f"Не удалось подтвердить публикацию до окончания проверок TikTok: {exc}"
        ) from exc
    _log("TikToks upload: подтверждена публикация до завершения проверок (Post now).")
    return True


def _click_studio_post(page, *, scheduled: bool = False, publish_before_checks: bool = False) -> None:
    name_re = _SCHEDULE_BTN_RE if scheduled else _POST_BTN_RE
    action = "«Запланировать»" if scheduled else "«Опубликовать»"
    deadline = time.monotonic() + 180.0
    clicks = 0
    while time.monotonic() < deadline:
        closed_limit = _dismiss_content_restriction_modal(page)
        _dismiss_studio_modals(page)
        if closed_limit and clicks >= 2:
            _log(
                "TikToks upload: окно ограничений закрыто после "
                + action
                + " — кнопку больше не жмём, проверяем посты."
            )
            return
        if clicks >= 1 and not closed_limit:
            return
        if closed_limit and clicks == 1:
            _log("TikToks upload: после крестика снова жмём " + action + ".")
        try:
            if not _studio_file_uploaded(page):
                page.wait_for_timeout(400)
                continue
            btn = page.locator('[data-e2e="post_video_button"]').or_(
                page.get_by_role("button", name=name_re)
            )
            if int(btn.count()) <= 0:
                page.wait_for_timeout(200)
                continue
            target = btn.first
            disabled = False
            try:
                disabled = bool(
                    target.get_attribute("aria-disabled") == "true"
                    or target.get_attribute("data-disabled") == "true"
                    or target.get_attribute("data-loading") == "true"
                )
            except Exception:
                disabled = False
            if disabled:
                if clicks >= 1:
                    _log(
                        "TikToks upload: "
                        + action
                        + " уже нажата — проверяем посты."
                    )
                    return
                page.wait_for_timeout(300)
                continue
            try:
                _dom_click(target)
            except Exception:
                target.click(timeout=8_000, force=True)
            clicks += 1
            _log("TikToks upload: нажали " + action + ".")
            page.wait_for_timeout(800)
            if publish_before_checks and _confirm_post_before_checks(page):
                return
        except TikTokReelsUploadError:
            raise
        except Exception:
            page.wait_for_timeout(250)
    if clicks >= 1:
        _log(
            "TikToks upload: "
            + action
            + " уже была нажата — переходим к таблице постов."
        )
        return
    raise TikTokReelsUploadError(
        "Не удалось нажать кнопку " + action + "."
    )


def _normalize_tiktok_video_url(url: str) -> str:
    m = _TT_VIDEO_HREF_RE.search(url or "")
    if not m:
        return (url or "").strip().split("?")[0].rstrip("/")
    return f"https://www.tiktok.com/@{m.group(1)}/video/{m.group(2)}"


def _video_id_from_tiktok_url(url: str) -> str:
    m = _TT_VIDEO_HREF_RE.search(url or "")
    if m:
        return m.group(2)
    m = re.search(r"/video/(\d{8,})", url or "", re.I)
    if m:
        return m.group(1)
    return _video_id_from_reel_url(url)


_WARMUP_ONCE_GUARD = threading.Lock()
_WARMUP_ONCE_DONE: set[str] = set()


def reset_tiktok_upload_warmup_session() -> None:
    """Новая сессия залива: прогрев «один раз на профиль» начинается заново."""
    with _WARMUP_ONCE_GUARD:
        _WARMUP_ONCE_DONE.clear()


def _claim_profile_warmup_once(profile_id: str | None, *, job_index: int) -> bool:
    """True только для первого видео профиля в текущей сессии залива."""
    key = (profile_id or "").strip()
    if not key:
        return job_index == 0
    with _WARMUP_ONCE_GUARD:
        if key in _WARMUP_ONCE_DONE:
            return False
        _WARMUP_ONCE_DONE.add(key)
        return True


_RECENT_TIKTOK_POSTS = 10
_STUDIO_CONTENT_URL = "https://www.tiktok.com/tiktokstudio/content"
# Нельзя брать только первый PostPage/PostTable: у Studio часто есть пустая
# копия списка раньше видимой, а новая строка (в т.ч. Content under review)
# лежит во второй. Ссылки ещё и могут быть во фрейме, не в корневом документе.
_RECENT_POST_HREFS_JS = r"""(limit) => {
  const maxN = Math.max(1, Number(limit) || 10);
  const idRe = /\/video\/(\d{6,})/;
  const rowSel = '[data-tt*="PostInfoCell_FlexRow"], [data-tt*="VideoCover_index_VideoCoverContainer"], [data-tt="components_PostInfoCell_a"]';

  const inPosts = (el) => {
    const tt = String((el && el.getAttribute && el.getAttribute('data-tt')) || '');
    if (tt.indexOf('PostInfoCell') !== -1 || tt.indexOf('VideoCover') !== -1) return true;
    try {
      return !!el.closest('[data-tt*="PostTable"], [data-tt*="PostPage"], [data-tt*="PostInfoCell"]');
    } catch (e) {
      return false;
    }
  };
  const boxOf = (el) => (el && el._zaliverBox) || el;
  const inView = (el) => {
    try {
      const node = boxOf(el);
      const r = node.getBoundingClientRect();
      if (!r || r.width < 1 || r.height < 1) return false;
      if (r.bottom <= 0 || r.top >= window.innerHeight) return false;
      if (r.right <= 0 || r.left >= window.innerWidth) return false;
      const st = window.getComputedStyle(node);
      return !!st && st.display !== 'none' && st.visibility !== 'hidden';
    } catch (e) {
      return false;
    }
  };
  const hrefOf = (el) => {
    if (!el) return '';
    if (el._zaliverHref) return String(el._zaliverHref);
    const own = String((el.getAttribute && el.getAttribute('href')) || '');
    if (idRe.test(own)) return own;
    try {
      const abs = String(el.href || '');
      if (idRe.test(abs)) return abs;
    } catch (e) {}
    const nested = el.querySelector ? el.querySelector('a[href*="/video/"]') : null;
    if (nested && nested !== el) return hrefOf(nested);
    return own || '';
  };
  const harvest = (root, out) => {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('a[href*="/video/"], [data-tt="components_PostInfoCell_a"]').forEach((el) => {
      if (inPosts(el)) out.push(el);
    });
    let nodes = [];
    try { nodes = root.querySelectorAll('*'); } catch (e) { nodes = []; }
    for (let i = 0; i < nodes.length; i++) {
      if (nodes[i].shadowRoot) harvest(nodes[i].shadowRoot, out);
    }
  };

  const anchors = [];
  document.querySelectorAll('a[href*="/video/"], [data-tt="components_PostInfoCell_a"]').forEach((el) => {
    if (inPosts(el)) anchors.push(el);
  });
  if (!anchors.length) {
    let nodes = [];
    try { nodes = document.querySelectorAll('*'); } catch (e) { nodes = []; }
    for (let i = 0; i < nodes.length; i++) {
      if (nodes[i].shadowRoot) harvest(nodes[i].shadowRoot, anchors);
    }
  }
  // Пустое описание — не ссылка, а текст «No description». Id ролика лежит
  // в props строки (itemId / awemeId), не в href.
  const bareIdRe = /^\d{15,22}$/;
  const idKeyRe = /^(itemId|item_id|videoId|video_id|awemeId|aweme_id|groupId|group_id|postId|post_id)$/i;
  const reactVideoId = (el) => {
    const seen = new Set();
    const fromVal = (v, depth, viaItem) => {
      if (v == null || depth > 5) return '';
      if (typeof v === 'string') {
        const m = v.match(idRe);
        return m ? m[1] : '';
      }
      if (typeof v !== 'object') return '';
      if (seen.has(v)) return '';
      seen.add(v);
      let keys = [];
      try { keys = Object.keys(v); } catch (e) { return ''; }
      if (Array.isArray(v)) {
        for (let i = 0; i < v.length && i < 12; i++) {
          const got = fromVal(v[i], depth + 1, viaItem);
          if (got) return got;
        }
        return '';
      }
      for (const k of keys) {
        if (k === 'stateNode' || k === 'alternate' || k === 'child' || k === 'sibling' || k === 'return' || k.startsWith('__react')) continue;
        let val;
        try { val = v[k]; } catch (e) { continue; }
        const named = idKeyRe.test(k) || (viaItem && k === 'id');
        if (named && (typeof val === 'string' || typeof val === 'number') && bareIdRe.test(String(val))) {
          return String(val);
        }
        if (typeof val === 'string') {
          const m = val.match(idRe);
          if (m) return m[1];
        }
      }
      const nested = ['memoizedProps', 'pendingProps', 'props', 'item', 'post', 'video', 'aweme', 'data', 'info', 'payload'];
      for (const k of nested) {
        if (v[k] == null) continue;
        const got = fromVal(v[k], depth + 1, viaItem || /item|post|video|aweme/i.test(k));
        if (got) return got;
      }
      return '';
    };
    let fiber = null;
    try {
      for (const k of Object.keys(el)) {
        if (k.startsWith('__reactProps$')) {
          const got = fromVal(el[k], 0, false);
          if (got) return got;
        } else if (k.startsWith('__reactFiber$')) {
          fiber = el[k];
        }
      }
    } catch (e) {}
    for (let i = 0; i < 14 && fiber; i++) {
      const got = fromVal(fiber.memoizedProps, 0, false) || fromVal(fiber.pendingProps, 0, false);
      if (got) return got;
      fiber = fiber.return;
    }
    return '';
  };
  let pageUser = '';
  try {
    const skipUser = new Set(['video', 'tag', 'music', 'live', 'explore', 'search', 'foryou', 'following']);
    document.querySelectorAll('a[href*="/@"]').forEach((a) => {
      if (pageUser) return;
      const m = String(a.getAttribute('href') || '').match(/\/@([^/?#]+)/);
      if (m && !skipUser.has(m[1].toLowerCase())) pageUser = m[1];
    });
  } catch (e) {}
  document.querySelectorAll('[data-tt="components_PostTable_Absolute"]').forEach((row) => {
    if (row.querySelector && row.querySelector('a[href*="/video/"]')) return;
    const vid = reactVideoId(row);
    if (!vid) return;
    const href = pageUser ? ('/@' + pageUser + '/video/' + vid) : ('/video/' + vid);
    anchors.push({
      _zaliverHref: href,
      _zaliverBox: row,
      getAttribute() { return ''; },
      getBoundingClientRect() { return row.getBoundingClientRect(); },
    });
  });
  const take = (keep) => {
    const mapped = [];
    const seen = new Set();
    for (const el of anchors) {
      const href = hrefOf(el);
      const m = href.match(idRe);
      if (!m || seen.has(m[1])) continue;
      if (keep && !keep(el)) continue;
      seen.add(m[1]);
      let top = 0;
      let left = 0;
      try {
        const r = boxOf(el).getBoundingClientRect();
        top = r.top;
        left = r.left;
      } catch (e) {}
      mapped.push({ href, top, left });
    }
    mapped.sort((a, b) => (a.top - b.top) || (a.left - b.left));
    return mapped;
  };

  let mapped = take(inView);
  if (!mapped.length) mapped = take(null);
  let rows = 0;
  try { rows = document.querySelectorAll(rowSel).length; } catch (e) { rows = 0; }

  // Таблица без <a href> (пустое описание — «No description»): id и ник
  // лежат в JSON страницы, в том числе в виде nickname&quot;:&quot;…&quot;
  // и item_id=… / item_id&quot;:&quot;…&quot;.
  const embeddedPostHrefs = () => {
    let html = '';
    try {
      html = document.documentElement ? document.documentElement.innerHTML : '';
    } catch (e) {
      html = '';
    }
    if (!html) return [];
    let nick = '';
    const nickRes = [
      /nickname(?:&quot;|")\s*:\s*(?:&quot;|")([^&"\\]+)/,
      /unique_id(?:&quot;|")\s*:\s*(?:&quot;|")([^&"\\]+)/,
      /uniqueId(?:&quot;|")\s*:\s*(?:&quot;|")([^&"\\]+)/,
    ];
    for (const re of nickRes) {
      const m = html.match(re);
      if (m && m[1]) {
        nick = m[1];
        break;
      }
    }
    if (!nick) nick = pageUser;
    const ids = [];
    const seenId = new Set();
    const idScan = /item_id(?:&quot;|")?\s*[:=]\s*(?:&quot;|")?(\d{8,})/g;
    let found;
    while ((found = idScan.exec(html))) {
      if (seenId.has(found[1])) continue;
      seenId.add(found[1]);
      ids.push(found[1]);
      if (ids.length >= maxN) break;
    }
    return ids.map((id) => (nick ? ('/@' + nick + '/video/' + id) : ('/video/' + id)));
  };

  let hrefs = mapped.slice(0, maxN).map((x) => x.href);
  const embedded = embeddedPostHrefs();
  if (!hrefs.length) {
    hrefs = embedded;
    if (hrefs.length && !rows) rows = hrefs.length;
  } else if (embedded.length) {
    const have = new Set();
    hrefs.forEach((h) => {
      const mm = String(h).match(idRe);
      if (mm) have.add(mm[1]);
    });
    const missing = [];
    for (const h of embedded) {
      const mm = String(h).match(idRe);
      if (!mm || have.has(mm[1])) continue;
      have.add(mm[1]);
      missing.push(h);
    }
    if (missing.length) hrefs = missing.concat(hrefs).slice(0, maxN);
  }
  return { hrefs, rows };
}"""
_POSTS_TABLE_PRESENT_JS = """() => !!document.querySelector(
  '[data-tt="components_PostPage_FlexColumn"], [data-tt="components_PostTable_Container"], [data-tt="components_PostInfoCell_a"]'
)"""


def _iter_eval_targets(page):
    """Главный фрейм, затем остальные. Один и тот же объект не повторяем."""
    out = []
    seen: set[int] = set()

    def _add(tgt) -> None:
        if tgt is None:
            return
        key = id(tgt)
        if key in seen:
            return
        seen.add(key)
        out.append(tgt)

    try:
        main = page.main_frame
        _add(main() if callable(main) else main)
    except Exception:
        pass
    try:
        frames = page.frames
        frames_iter = frames() if callable(frames) else frames
        for fr in frames_iter:
            _add(fr)
    except Exception:
        pass
    if not out:
        _add(page)
    return out


def _snapshot_from_eval(raw) -> tuple[list[str], int]:
    rows = 0
    hrefs: list[str] = []
    raw_hrefs = raw
    if isinstance(raw, dict):
        try:
            rows = int(raw.get("rows") or 0)
        except (TypeError, ValueError):
            rows = 0
        raw_hrefs = raw.get("hrefs") or []
    if isinstance(raw_hrefs, list):
        for href in raw_hrefs:
            key = str(href or "").strip()
            if key:
                hrefs.append(key)
    return hrefs, rows


def _read_recent_post_snapshot(page, limit: int) -> tuple[list[str], int, str]:
    """Ссылки сверху вниз, число строк, первая ошибка чтения."""
    rows = 0
    err = ""
    for tgt in _iter_eval_targets(page):
        try:
            raw = tgt.evaluate(_RECENT_POST_HREFS_JS, limit)
        except Exception as e:
            if not err:
                err = repr(e)
            continue
        hrefs, got_rows = _snapshot_from_eval(raw)
        rows = max(rows, got_rows)
        if hrefs:
            return hrefs, rows, ""
    return [], rows, err


def _posts_table_present(page) -> bool:
    for tgt in _iter_eval_targets(page):
        try:
            if tgt.evaluate(_POSTS_TABLE_PRESENT_JS):
                return True
        except Exception:
            continue
    return False


def _open_studio_posts(page, *, keep_in_background: bool = False) -> None:
    _log("TikToks upload: открываем таблицу постов Studio…")
    _navigate_page_to(
        page,
        _STUDIO_CONTENT_URL,
        label="TikToks upload",
        keep_in_background=keep_in_background,
    )
    try:
        page.wait_for_timeout(800)
    except Exception:
        time.sleep(0.8)


def _scroll_posts_for_more(page) -> None:
    js = """() => {
      const boxes = document.querySelectorAll(
        '[data-tt="components_PostTable_FlexColumn"], [data-tt="components_PostPage_FlexColumn"]'
      );
      for (const box of boxes) {
        let node = box;
        for (let i = 0; i < 6 && node; i++) {
          if (node.scrollHeight > node.clientHeight + 20) {
            const r = node.getBoundingClientRect();
            if (r.width > 0 && r.height > 0) {
              node.scrollTop += Math.max(300, node.clientHeight * 0.8);
              return;
            }
          }
          node = node.parentElement;
        }
      }
      window.scrollBy(0, 500);
    }"""
    for tgt in _iter_eval_targets(page):
        try:
            tgt.evaluate(js)
        except Exception:
            continue


def _collect_recent_tiktok_posts(
    page,
    *,
    limit: int = _RECENT_TIKTOK_POSTS,
    timeout_s: float = 180.0,
    keep_in_background: bool = False,
) -> list[dict[str, str]]:
    """Последние ссылки таблицы постов сверху вниз. Сверка с базой — у вызывающего кода."""
    limit = max(1, int(limit or 1))
    deadline = time.monotonic() + max(20.0, float(timeout_s))
    last_log = 0.0
    opened_posts = False
    logged_read_err = False
    no_href_since: float | None = None
    reloads = 0
    _log(
        "TikToks upload: после публикации берём последние "
        f"{limit} ссылок сверху вниз для сверки с базой."
    )
    while time.monotonic() < deadline:
        _dismiss_studio_modals(page)
        if not _posts_table_present(page):
            if not opened_posts:
                opened_posts = True
                _open_studio_posts(page, keep_in_background=keep_in_background)
            try:
                page.wait_for_timeout(400)
            except Exception:
                time.sleep(0.4)
            continue
        ordered: list[str] = []
        seen_href: set[str] = set()
        rows = 0
        read_err = ""
        for _ in range(8):
            hrefs, got_rows, read_err = _read_recent_post_snapshot(page, limit)
            rows = max(rows, got_rows)
            for href in hrefs:
                key = str(href or "").strip()
                if not key or key in seen_href:
                    continue
                seen_href.add(key)
                ordered.append(key)
            if len(ordered) >= limit:
                break
            _scroll_posts_for_more(page)
            try:
                page.wait_for_timeout(250)
            except Exception:
                time.sleep(0.25)
        found: list[dict[str, str]] = []
        seen: set[str] = set()
        for href in ordered:
            url = _normalize_tiktok_video_url(
                _absolute_tiktok_url(str(href or ""))
            )
            vid = _video_id_from_tiktok_url(url)
            if not vid or url in seen:
                continue
            seen.add(url)
            found.append({"video_id": vid, "url": url})
            if len(found) >= limit:
                break
        if found:
            _log(
                "TikToks upload: ссылки для сверки — "
                + ", ".join(item["video_id"] for item in found)
                + "."
            )
            return found
        now = time.monotonic()
        if no_href_since is None:
            no_href_since = now
        elif reloads < 2 and now - no_href_since >= 25.0:
            reloads += 1
            no_href_since = None
            _log(
                "TikToks upload: ссылок в таблице нет — "
                "обновляем страницу постов…"
            )
            _open_studio_posts(page, keep_in_background=keep_in_background)
            continue
        if read_err and not logged_read_err:
            logged_read_err = True
            _log(
                "TikToks upload: не удалось прочитать таблицу постов: "
                + read_err[:300]
            )
        if now - last_log >= 8.0:
            last_log = now
            if rows:
                _log(
                    "TikToks upload: строки постов есть "
                    f"({rows}), ссылки ещё не прочитались, ждём…"
                )
            else:
                _log("TikToks upload: таблица постов ещё пустая, ждём…")
        try:
            page.wait_for_timeout(500)
        except Exception:
            time.sleep(0.5)
    raise TikTokReelsUploadError(
        "После публикации не открылась таблица постов TikTok "
        "(/@user/video/…)."
    )


@tiktok_entrypoint
def run_tiktok_reels_upload(
    page,
    *,
    video_path: str | Path,
    title: str = "",
    description: str = "",
    session_login: str = "",
    session_password: str = "",
    session_twofa: str = "",
    profile_id: str | None = None,
    top_reels_scan: int = 1,
    on_new_post_clicked=None,
    keep_in_background: bool = False,
    wait_youtube_before_done: threading.Event | None = None,
    crop_aspect: str = DEFAULT_TIKTOK_CROP_ASPECT,
    schedule_publish_at: datetime | None = None,
    scheduled_batch=None,
    on_each_done=None,
    warmup_minutes: int = 0,
    warmup_each_video: bool = True,
    recommend_music: bool = False,
    publish_before_checks: bool = False,
) -> dict[str, Any]:
    """
    Главная → Upload в сайдбаре → Studio → файл → описание → Post →
    URL /@user/video/<id> из таблицы постов.

    Возвращает dict: video_id, url, title, description, candidate_reels.
    ``on_new_post_clicked`` — сразу после клика Upload.
    ``wait_youtube_before_done`` — оставлен для совместимости; Post жмём
    сразу после «Проблем не обнаружено», не ждём YouTube.
    """
    jobs: list[tuple[str, str, str, datetime | None]] = []
    if scheduled_batch:
        for item in scheduled_batch:
            jobs.append(
                (
                    str(getattr(item, "video_path", "") or ""),
                    str(getattr(item, "title", "") or ""),
                    str(getattr(item, "description", "") or ""),
                    getattr(item, "schedule_publish_at", None),
                )
            )
    else:
        jobs.append(
            (
                str(video_path),
                title or "",
                description or "",
                schedule_publish_at,
            )
        )
    jobs = [job for job in jobs if (job[0] or "").strip()]
    if not jobs:
        raise TikTokReelsUploadError("Нет видео для залива в TikTok.")

    _log("TikToks upload: проверка сессии / главной TikTok…")
    verify_tiktok_home_available(
        page,
        session_login=session_login,
        session_password=session_password,
        session_twofa=session_twofa,
        profile_id=profile_id,
    )

    results: list[dict[str, Any]] = []
    for job_i, (job_path, job_title, job_desc, job_at) in enumerate(jobs):
        if job_i > 0:
            _log(
                f"TikToks upload: следующее видео {job_i + 1}/{len(jobs)}…"
            )
        upload_file = _validate_video_file_path(job_path)
        caption = _build_tiktok_caption(job_title, job_desc)
        if not caption and (job_title or "").strip():
            # В окне YouTube+TikTok подпись часто лежит в названии,
            # а поле «Описание» остаётся пустым.
            caption = (job_title or "").strip()
            _log(
                "TikToks upload: отдельное описание пустое — "
                "в подпись берём название."
            )
        elif not caption:
            _log(
                "TikToks upload: подпись пустая — "
                "сотрём имя файла и оставим поле пустым."
            )

        if warmup_minutes > 0:
            do_warmup = warmup_each_video or _claim_profile_warmup_once(
                profile_id, job_index=job_i
            )
            if do_warmup:
                from zaliver.tiktok_upload.reels_warmup import (
                    warmup_recommendations_for_duration,
                )

                _open_tiktok_home(page, keep_in_background=keep_in_background)
                _log(f"TikTok: прогрев перед заливом — {warmup_minutes} мин.")
                warmup_recommendations_for_duration(page, warmup_minutes * 60)
            else:
                _log(
                    "TikTok: прогрев в этой сессии уже был — "
                    "это видео без прогрева."
                )

        for attempt in range(1, _CREATE_FLOW_RETRY_ATTEMPTS + 1):
            try:
                _click_sidebar_upload(page)
                if job_i == 0 and attempt == 1 and callable(on_new_post_clicked):
                    try:
                        on_new_post_clicked()
                    except Exception as e:
                        _log(f"TikToks upload: on_new_post_clicked: {e!r}")
                dialog = _wait_studio_upload_page(page)
                _dismiss_studio_modals(page)
                if not _studio_file_uploaded(page):
                    _attach_video_file(
                        page,
                        dialog,
                        upload_file,
                        keep_in_background=keep_in_background,
                    )
                break
            except TikTokReelsUploadError as e:
                if not _is_retryable_create_flow_error(e):
                    raise
                if attempt >= _CREATE_FLOW_RETRY_ATTEMPTS:
                    _log(
                        "TikToks upload: шаг Upload не удался после "
                        f"{_CREATE_FLOW_RETRY_ATTEMPTS} попыток — "
                        "профиль будет исключён из очереди."
                    )
                    raise
                _log(
                    f"TikToks upload: {e} "
                    f"(попытка {attempt}/{_CREATE_FLOW_RETRY_ATTEMPTS}) — "
                    "обновляем страницу и повторяем залив того же видео."
                )
                _reload_tiktok_home_for_retry(
                    page, keep_in_background=keep_in_background
                )

        _wait_studio_details(page)
        _dismiss_studio_modals(page)
        video_stem = upload_file.stem
        if job_at is not None:
            _log(
                "TikToks upload: файл ещё грузится — "
                "сразу настраиваем отложку."
            )
            _apply_tiktok_schedule(page, job_at)
        else:
            try:
                picked = page.locator(
                    '[data-e2e="schedule_container"] '
                    'input[name="postSchedule"][value="schedule"]'
                )
                if int(picked.count()) > 0 and picked.first.is_checked():
                    _click_post_schedule_radio(page, schedule=False)
            except Exception:
                pass

        if recommend_music:
            _apply_recommended_tiktok_music(page)
        _log("TikToks upload: заполняем описание, не дожидаясь проверки…")
        caption_ok = _verify_or_refill_caption(
            page, caption, video_stem=video_stem
        ) and _caption_remains_correct(page, caption, video_stem=video_stem)
        if not caption_ok:
            _log(
                "TikToks upload: описание или @ не дождались — "
                "публикуем после ожидания."
            )
        _wait_studio_file_uploaded(page)
        if publish_before_checks:
            _log("TikToks upload: публикация до завершения проверок включена.")
        else:
            _wait_copyright_checks_done(page)
        if caption and caption_ok and (
            not _verify_or_refill_caption(page, caption, video_stem=video_stem)
            or not _caption_remains_correct(page, caption, video_stem=video_stem)
        ):
            _log(
                "TikToks upload: описание после проверки не подтвердилось — "
                "публикуем как есть."
            )
        _click_studio_post(
            page, scheduled=job_at is not None,
            publish_before_checks=publish_before_checks,
        )
        candidates = _collect_recent_tiktok_posts(
            page,
            limit=max(_RECENT_TIKTOK_POSTS, int(top_reels_scan or 1)),
            keep_in_background=keep_in_background,
        )
        url = candidates[0]["url"]
        vid = candidates[0]["video_id"]
        _log(
            f"TikToks upload: готово, сверяем {len(candidates)} ссылок с базой. "
            f"первая video_id={vid!r}"
        )
        one_done = {
            "video_id": vid,
            "url": url,
            "title": (job_title or "").strip() or upload_file.stem,
            "description": (job_desc or "").strip(),
            "video_path": str(upload_file),
            "schedule_publish_at": job_at,
            "candidate_reels": candidates,
        }
        if callable(on_each_done):
            on_each_done(one_done)
        _open_tiktok_home(page, keep_in_background=keep_in_background)
        results.append(one_done)

    if len(results) == 1:
        return results[0]
    out = dict(results[-1])
    out["batch_results"] = results
    return out
