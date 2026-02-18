import hashlib
import json
import os
import re
import time
import unicodedata
import difflib
from datetime import datetime, timezone
from pathlib import Path

import requests
import trafilatura

import config
from ai_processor import AIProcessor
from article_state import (
    STATUS_DRAFTED_AUTO,
    STATUS_DRAFTED_MANUAL,
    STATUS_PENDING_REVIEW,
    STATUS_PUBLISHED_AUTO,
    STATUS_PUBLISHED_MANUAL,
    STATUS_PUBLISHING_MANUAL,
    STATUS_REJECTED,
    apply_status_transition,
)
from wechat_publisher import WeChatPublisher


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path: Path, default_value: dict) -> dict:
    if not path.exists():
        return default_value
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_json(path: Path, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def build_review_id(item: dict) -> str:
    raw = (item.get("final_url") or item.get("link") or item.get("title") or "").strip()
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()
    return digest[:8]


def ensure_review_ids(db: dict) -> tuple[dict, bool]:
    changed = False
    for item in db.get("history", []):
        if not item.get("review_id"):
            item["review_id"] = build_review_id(item)
            changed = True
    return db, changed


def load_db() -> dict:
    db = load_json(config.DATABASE_FILE, {"last_fetch_time": "1970-01-01T00:00:00+00:00", "history": []})
    db, changed = ensure_review_ids(db)
    if changed:
        save_json(config.DATABASE_FILE, db)
    return db


def list_pending(limit: int = 10) -> list[dict]:
    db = load_db()
    pending = [x for x in db.get("history", []) if x.get("status") == STATUS_PENDING_REVIEW]
    pending.sort(key=lambda x: x.get("processed_at", ""), reverse=True)
    return pending[:limit]


def format_pending_list(limit: int = 10) -> str:
    pending = list_pending(limit=limit)
    if not pending:
        return "No pending items."
    lines = ["Pending items:"]
    for item in pending:
        rid = item.get("review_id", "-")
        score = item.get("score", "-")
        title = (item.get("title") or "").strip()
        if len(title) > 64:
            title = title[:64] + "..."
        lines.append(f"- {rid} | score={score} | {title}")
    lines.append("Command: publish<ID> or reject<ID>")
    return "\n".join(lines)


def find_item_by_review_id(db: dict, review_id: str) -> dict | None:
    key = (review_id or "").strip().lower()
    for item in db.get("history", []):
        if str(item.get("review_id", "")).lower() == key:
            return item
    return None


def reject_pending(review_id: str) -> tuple[bool, str]:
    db = load_db()
    item = find_item_by_review_id(db, review_id)
    if not item:
        return False, f"Record not found: {review_id}"

    current = str(item.get("status") or "").strip()
    if current == STATUS_PENDING_REVIEW:
        apply_status_transition(item, STATUS_REJECTED, actor="manual_review", note="reject_pending")
        save_json(config.DATABASE_FILE, db)
        return True, f"Rejected: {item.get('title')}"

    if current == STATUS_PUBLISHING_MANUAL:
        apply_status_transition(item, STATUS_REJECTED, actor="manual_review", note="reject_pending:cancel_publishing")
        save_json(config.DATABASE_FILE, db)
        return True, f"Rejected and canceled publishing: {item.get('title')}"

    if current == STATUS_REJECTED:
        return True, f"Already rejected: {review_id}"

    if current in {STATUS_PUBLISHED_MANUAL, STATUS_PUBLISHED_AUTO}:
        return False, f"Already published: {review_id}"

    if current in {STATUS_DRAFTED_MANUAL, STATUS_DRAFTED_AUTO}:
        return False, f"Already drafted: {review_id}"

    return False, f"Cannot reject in status: {current}"


def _publish_lock_dir() -> Path:
    path = config.BASE_DIR / ".run" / "publish_locks"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _publish_lock_path(review_id: str) -> Path:
    safe = re.sub(r"[^0-9a-zA-Z_-]+", "_", (review_id or "").strip())[:80]
    return _publish_lock_dir() / f"{safe}.lock"


def _acquire_publish_lock(review_id: str, ttl_seconds: int = 900) -> tuple[bool, str]:
    path = _publish_lock_path(review_id)
    now = time.time()
    if path.exists():
        age = now - path.stat().st_mtime
        if age > ttl_seconds:
            try:
                path.unlink()
            except OSError:
                return False, "Publish lock exists and cannot be cleaned."
        else:
            return False, "This item is being published. Please retry later."

    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"{utcnow_iso()}|pid={os.getpid()}|review_id={review_id}\n")
        return True, ""
    except FileExistsError:
        return False, "This item is being published. Please retry later."
    except OSError as e:
        return False, f"Create publish lock failed: {e}"


def _release_publish_lock(review_id: str) -> None:
    path = _publish_lock_path(review_id)
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _parse_lock_pid(path: Path) -> int:
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return 0
    m = re.search(r"\bpid=(\d+)\b", raw)
    if not m:
        return 0
    try:
        return int(m.group(1))
    except Exception:
        return 0


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
    except Exception:
        return False


def _recover_stuck_manual_publish(review_id: str, ttl_seconds: int = 900) -> tuple[bool, str]:
    db = load_db()
    item = find_item_by_review_id(db, review_id)
    if not item:
        return False, f"Record not found: {review_id}"

    current_status = str(item.get("status") or "").strip()
    if current_status != STATUS_PUBLISHING_MANUAL:
        return True, ""

    lock_path = _publish_lock_path(review_id)
    if lock_path.exists():
        age = time.time() - lock_path.stat().st_mtime
        lock_pid = _parse_lock_pid(lock_path)
        if age <= ttl_seconds and _pid_alive(lock_pid):
            return False, "Item is publishing, retry later."
        try:
            lock_path.unlink()
        except OSError as e:
            return False, f"Publish lock exists and cannot be cleaned: {e}"

    apply_status_transition(item, STATUS_PENDING_REVIEW, actor="manual_review", note="unlock_stuck_publishing")
    save_json(config.DATABASE_FILE, db)
    return True, "Recovered stuck publishing state."


def _is_rejected_now(review_id: str) -> bool:
    db = load_db()
    item = find_item_by_review_id(db, review_id)
    if not item:
        return False
    return str(item.get("status") or "").strip() == STATUS_REJECTED


def _normalize_title_key(title: str) -> str:
    text = unicodedata.normalize("NFKC", str(title or ""))
    text = re.sub(r"\s+", "", text).strip().lower()
    return text


def _title_similarity(a: str, b: str) -> float:
    left = _normalize_title_key(a)
    right = _normalize_title_key(b)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return difflib.SequenceMatcher(a=left, b=right).ratio()


def _trim_wechat_title(title: str, max_chars: int, max_bytes: int = 64) -> str:
    text = str(title or "").strip()
    if not text:
        text = "市场快讯"
    if len(text) > max_chars:
        text = text[:max_chars]
    while text and len(text.encode("utf-8")) > max_bytes:
        text = text[:-1]
    return text or "市场快讯"


def _collect_used_titles(db: dict, exclude_review_id: str = "") -> list[str]:
    used: list[str] = []
    seen: set[str] = set()
    exclude = str(exclude_review_id or "").strip().lower()
    for item in db.get("history", []):
        rid = str(item.get("review_id", "") or "").strip().lower()
        if exclude and rid == exclude:
            continue
        for key_name in ("wechat_title", "title"):
            value = str(item.get(key_name, "") or "").strip()
            if not value:
                continue
            normalized = _normalize_title_key(value)
            if normalized and normalized not in seen:
                seen.add(normalized)
                used.append(value)
    return used


def _is_title_conflicting(candidate: str, used_titles: list[str], similarity_threshold: float = 0.86) -> bool:
    normalized = _normalize_title_key(candidate)
    if not normalized:
        return True
    for used in used_titles:
        if _title_similarity(candidate, used) >= similarity_threshold:
            return True
    return False


def _content_driven_fallback_title(raw_title: str, summary: str, max_chars: int, review_id: str) -> str:
    seed = unicodedata.normalize("NFKC", f"{raw_title} {summary}")
    tokens = re.findall(r"[\u4e00-\u9fff]{2,8}|[A-Za-z0-9]{2,10}", seed)
    if not tokens:
        return _trim_wechat_title(f"市场异动背后变量重估（{str(review_id)[:4]}）", max_chars=max_chars)
    t1 = tokens[0]
    t2 = tokens[1] if len(tokens) > 1 else "预期"
    return _trim_wechat_title(f"{t1}出现新变量？{t2}或改写后续节奏", max_chars=max_chars)


def ensure_unique_wechat_title(
    ai: AIProcessor,
    db: dict,
    review_id: str,
    candidate_title: str,
    raw_title: str,
    summary: str,
    max_chars: int,
) -> str:
    used = _collect_used_titles(db, exclude_review_id=review_id)
    title = _trim_wechat_title(candidate_title, max_chars=max_chars)
    if not _is_title_conflicting(title, used):
        return title

    banned = title
    recent_titles = used[-12:]
    banned_text = "；".join(recent_titles)[:240]
    for _ in range(3):
        regenerated = ai.generate_chinese_title(
            raw_title,
            f"{summary}\n避免与历史标题重复，禁用：{banned}。\n近期标题参考（禁止相似表达）：{banned_text}",
            max_chars=max_chars,
        )
        regenerated = _trim_wechat_title(regenerated, max_chars=max_chars)
        if not _is_title_conflicting(regenerated, used):
            return regenerated
        banned = regenerated

    base = _content_driven_fallback_title(raw_title, summary, max_chars=max_chars, review_id=review_id)
    for suffix in ("（新）", "（快读）", "（观察）", "（解码）"):
        trimmed_base = _trim_wechat_title(base, max_chars=max(max_chars - len(suffix), 1))
        fallback = _trim_wechat_title(trimmed_base + suffix, max_chars=max_chars)
        if not _is_title_conflicting(fallback, used):
            return fallback

    suffix = f"（{str(review_id or 'new')[:4]}）"
    trimmed_base = _trim_wechat_title(base, max_chars=max(max_chars - len(suffix), 1))
    return _trim_wechat_title(trimmed_base + suffix, max_chars=max_chars)


def _finalize_manual_result(
    review_id: str,
    media_id: str,
    publish_id: str,
    wechat_title: str,
    note: str,
) -> tuple[bool, str]:
    db = load_db()
    item = find_item_by_review_id(db, review_id)
    if not item:
        return False, "Record missing when saving result."

    if str(item.get("status") or "").strip() == STATUS_REJECTED:
        return False, "This item has been rejected. Publish flow stopped."

    if publish_id:
        apply_status_transition(item, STATUS_PUBLISHED_MANUAL, actor="manual_review", note=note)
    else:
        apply_status_transition(item, STATUS_DRAFTED_MANUAL, actor="manual_review", note=note)

    item["draft_media_id"] = media_id
    item["publish_id"] = publish_id
    item["wechat_title"] = str(wechat_title or "").strip()
    save_json(config.DATABASE_FILE, db)
    return True, ""


def publish_pending(review_id: str) -> tuple[bool, str]:
    recovered_ok, recovered_msg = _recover_stuck_manual_publish(review_id)
    if not recovered_ok:
        return False, recovered_msg

    lock_ok, lock_msg = _acquire_publish_lock(review_id)
    if not lock_ok:
        return False, lock_msg

    db = load_db()
    try:
        item = find_item_by_review_id(db, review_id)
        if not item:
            return False, f"Record not found: {review_id}"

        current_status = str(item.get("status") or "").strip()
        already_done = {
            STATUS_PUBLISHED_MANUAL,
            STATUS_DRAFTED_MANUAL,
            STATUS_PUBLISHED_AUTO,
            STATUS_DRAFTED_AUTO,
        }
        if current_status in already_done:
            return True, f"Already processed: {current_status}"
        if current_status == STATUS_PUBLISHING_MANUAL:
            return False, "Item is publishing, retry later."
        if current_status == STATUS_REJECTED:
            return False, "Item is rejected and cannot be published."
        if current_status != STATUS_PENDING_REVIEW:
            return False, f"Cannot publish in status: {current_status}"

        target_url = str(item.get("final_url") or item.get("link") or "").strip()
        route = str(item.get("content_route", "") or "").strip().lower()
        is_cognition = route == "cognition"
        raw_content = str(item.get("raw_content", "") or "").strip()
        if (not target_url) and (not raw_content):
            return False, "Missing URL and raw content."

        apply_status_transition(item, STATUS_PUBLISHING_MANUAL, actor="manual_review", note="publish_pending:start")
        save_json(config.DATABASE_FILE, db)

        if config.HTTP_PROXY:
            os.environ["HTTP_PROXY"] = config.HTTP_PROXY
        if config.HTTPS_PROXY:
            os.environ["HTTPS_PROXY"] = config.HTTPS_PROXY

        content = raw_content
        if (not content) and target_url:
            downloaded = trafilatura.fetch_url(target_url)
            content = trafilatura.extract(downloaded) if downloaded else ""
            content = (content or "").strip()

        if (not content) and target_url:
            proxies = {}
            if getattr(config, "HTTP_PROXY", ""):
                proxies["http"] = config.HTTP_PROXY
            if getattr(config, "HTTPS_PROXY", ""):
                proxies["https"] = config.HTTPS_PROXY
            try:
                resp = requests.get(
                    target_url,
                    headers={"User-Agent": getattr(config, "USER_AGENT", "Mozilla/5.0")},
                    timeout=getattr(config, "REQUEST_TIMEOUT_SECONDS", 60),
                    proxies=proxies or None,
                )
                if resp.status_code == 200 and resp.text:
                    content = (trafilatura.extract(resp.text) or "").strip()
            except Exception:
                pass

        if not content:
            db2 = load_db()
            item2 = find_item_by_review_id(db2, review_id)
            if item2 and str(item2.get("status") or "") != STATUS_REJECTED:
                apply_status_transition(item2, STATUS_PENDING_REVIEW, actor="manual_review", note="publish_pending:content_empty")
                save_json(config.DATABASE_FILE, db2)
            return False, "Cannot extract content."

        if _is_rejected_now(review_id):
            return False, "Rejected while publishing. Stopped."

        ai = AIProcessor()
        pub = WeChatPublisher()

        if route == "manual_direct":
            html = ai.rewrite_dingtalk_submission_article(
                item.get("title", ""),
                item.get("summary", ""),
                target_url,
                content,
            )
        elif is_cognition:
            html = ai.rewrite_cognition_article(
                item.get("title", ""),
                item.get("summary", ""),
                target_url,
                content,
            )
        else:
            html = ai.rewrite_article(
                item.get("title", ""),
                item.get("summary", ""),
                target_url,
                content,
            )

        if _is_rejected_now(review_id):
            return False, "Rejected while publishing. Stopped."

        max_title_chars = int(getattr(config, "WECHAT_TITLE_MAX_CHARS", 20))
        generated_title = ai.extract_title_from_html(html, fallback=item.get("title", ""))
        if (not ai._is_mostly_chinese(generated_title)) or (len(generated_title.encode("utf-8")) > 64):
            generated_title = ai.generate_chinese_title(
                item.get("title", ""),
                item.get("summary", ""),
                max_chars=max_title_chars,
            )
        generated_title = ensure_unique_wechat_title(
            ai=ai,
            db=db,
            review_id=review_id,
            candidate_title=generated_title,
            raw_title=str(item.get("title", "") or ""),
            summary=str(item.get("summary", "") or ""),
            max_chars=max_title_chars,
        )

        cover_subject = ai.extract_cover_subject(item.get("title", ""), item.get("summary", ""), content)
        cover_asset = ai.generate_cover_image(cover_subject)

        media_id = pub.upload_draft(
            generated_title,
            html,
            item.get("summary") or item.get("title") or "",
            target_url,
            cover_image_url=str((cover_asset or {}).get("image_url", "") or ""),
            cover_image_path=str((cover_asset or {}).get("image_path", "") or ""),
        )

        if _is_rejected_now(review_id):
            return False, f"Rejected while publishing. Draft already created: {media_id}"

        publish_id = ""
        force_draft_only = is_cognition
        if (not force_draft_only) and getattr(config, "WECHAT_AUTO_PUBLISH", True):
            try:
                publish_id = pub.publish_draft(media_id)
            except PermissionError:
                publish_id = ""
            except Exception as e:
                db2 = load_db()
                item2 = find_item_by_review_id(db2, review_id)
                if item2 and str(item2.get("status") or "") != STATUS_REJECTED:
                    apply_status_transition(item2, STATUS_PENDING_REVIEW, actor="manual_review", note=f"publish_pending:error:{e}")
                    save_json(config.DATABASE_FILE, db2)
                raise

        note = "publish_pending:published_manual" if publish_id else "publish_pending:drafted"
        ok_save, save_msg = _finalize_manual_result(review_id, media_id, publish_id, generated_title, note)
        if not ok_save:
            return False, save_msg

        def _build_dingtalk_summary(text: str, max_chars: int = 90) -> str:
            plain = unicodedata.normalize("NFKC", text or "")
            plain = re.sub(r"<[^>]+>", " ", plain)
            plain = re.sub(r"\s+", " ", plain).strip()
            if len(plain) > max_chars:
                return plain[:max_chars] + "..."
            return plain

        try:
            from backend_worker import send_dingtalk_alert

            send_dingtalk_alert(
                title=item.get("title", ""),
                summary=item.get("summary", ""),
                score=int(item.get("score", 0) or 0),
                source_name=item.get("source_name", ""),
                final_url=target_url,
                review_id=str(item.get("review_id", review_id)),
                alert_type="manual_published",
                draft_media_id=media_id,
                publish_id=publish_id,
                display_title=generated_title,
                display_summary=_build_dingtalk_summary(html),
            )
        except Exception as e:
            print(f"[WARN] manual publish DingTalk notify failed: {e}")

        if force_draft_only:
            return True, f"Cognition draft created: {generated_title}"
        if publish_id:
            return True, f"Published: {generated_title}"
        if getattr(config, "WECHAT_AUTO_PUBLISH", True):
            return True, f"Drafted (no publish permission): {generated_title}"
        return True, f"Draft created: {generated_title}"
    finally:
        _release_publish_lock(review_id)


def _strip_dingtalk_mentions(text: str) -> str:
    raw = str(text or "")
    # Remove common mention forms that may be injected by clients.
    raw = re.sub(r"@\S+", " ", raw)
    raw = re.sub(r"<at>[\s\S]*?</at>", " ", raw, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", raw).strip()


def _parse_manual_article_payload(command_text: str) -> dict:
    text = str(command_text or "").strip()
    if not text:
        return {"ok": False, "error": "empty command"}

    text = _strip_dingtalk_mentions(text)
    text = re.sub(r"^[\\/]+", "", text).strip()
    text = re.sub(r"^(投稿|改写投稿|发文投稿|生成文章|改写文章)\s*[:：]?\s*", "", text, flags=re.IGNORECASE)
    if not text:
        return {"ok": False, "error": "empty payload"}

    url_match = re.search(r"https?://[^\s]+", text, flags=re.IGNORECASE)
    url = (url_match.group(0).strip() if url_match else "")

    title = ""
    summary = ""
    raw_content = ""

    m_title = re.search(r"(?:^|\n)\s*标题\s*[:：]\s*(.+)", text, flags=re.IGNORECASE)
    if m_title:
        title = m_title.group(1).strip()
    m_summary = re.search(r"(?:^|\n)\s*摘要\s*[:：]\s*(.+)", text, flags=re.IGNORECASE)
    if m_summary:
        summary = m_summary.group(1).strip()
    m_body = re.search(r"(?:^|\n)\s*正文\s*[:：]\s*([\s\S]+)$", text, flags=re.IGNORECASE)
    if m_body:
        raw_content = m_body.group(1).strip()

    body_without_url = text
    if url:
        body_without_url = body_without_url.replace(url, " ").strip()
    body_without_url = re.sub(r"\s+", " ", body_without_url).strip()

    if (not raw_content) and body_without_url:
        if ("标题" in body_without_url) or ("摘要" in body_without_url):
            # Structured payload without explicit "正文".
            lines = [x.strip() for x in text.splitlines() if x.strip()]
            raw_content = "\n".join(
                x for x in lines if (not re.match(r"^\s*(标题|摘要)\s*[:：]", x, flags=re.IGNORECASE))
            ).strip()
        else:
            raw_content = body_without_url

    if (not title) and raw_content:
        first_line = raw_content.splitlines()[0].strip()
        title = (first_line[:72] if first_line else "").strip()
    if (not title) and url:
        title = "钉钉投稿文章"
    if (not summary) and raw_content:
        plain = re.sub(r"\s+", " ", raw_content).strip()
        summary = plain[:140]
    if (not summary) and title:
        summary = title[:80]

    has_input = bool(url or raw_content)
    if not has_input:
        return {"ok": False, "error": "missing url or article content"}

    return {
        "ok": True,
        "title": title or "钉钉投稿文章",
        "summary": summary or "钉钉投稿",
        "url": url,
        "raw_content": raw_content,
    }


def enqueue_dingtalk_manual_article(command_text: str, sender_staff_id: str = "") -> tuple[bool, str, str]:
    parsed = _parse_manual_article_payload(command_text)
    if not parsed.get("ok"):
        return False, "投稿内容无效：请提供文章链接，或使用“标题/摘要/正文”格式。", ""

    db = load_db()
    now_iso = utcnow_iso()
    unique_seed = f"{parsed.get('url', '')}|{parsed.get('title', '')}|{now_iso}|{sender_staff_id}"
    review_id = hashlib.sha1(unique_seed.encode("utf-8")).hexdigest()[:8]

    title = str(parsed.get("title", "") or "").strip()
    summary = str(parsed.get("summary", "") or "").strip()
    final_url = str(parsed.get("url", "") or "").strip()
    raw_content = str(parsed.get("raw_content", "") or "").strip()
    source_name = "DingTalk投稿"
    if sender_staff_id:
        source_name = f"DingTalk投稿({sender_staff_id})"

    item = {
        "review_id": review_id,
        "published_at": now_iso,
        "title": title,
        "summary": summary,
        "link": final_url,
        "final_url": final_url,
        "source_name": source_name,
        "domain": "",
        "dedup_url_key": "",
        "dedup_title_source_key": "",
        "dedup_content_key": "",
        "score": 100,
        "draft_media_id": "",
        "publish_id": "",
        "wechat_title": "",
        "content_route": "manual_direct",
        "raw_content": raw_content,
    }
    apply_status_transition(item, STATUS_PENDING_REVIEW, actor="manual_submit", note="dingtalk_direct_submit")
    history = db.get("history", [])
    history.insert(0, item)
    db["history"] = history[:500]
    save_json(config.DATABASE_FILE, db)
    return True, f"已接收投稿，review_id={review_id}", review_id
