import hashlib
import json
import os
import re
import time
import unicodedata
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


def _is_rejected_now(review_id: str) -> bool:
    db = load_db()
    item = find_item_by_review_id(db, review_id)
    if not item:
        return False
    return str(item.get("status") or "").strip() == STATUS_REJECTED


def _finalize_manual_result(review_id: str, media_id: str, publish_id: str, note: str) -> tuple[bool, str]:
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
    save_json(config.DATABASE_FILE, db)
    return True, ""


def publish_pending(review_id: str) -> tuple[bool, str]:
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

        if is_cognition:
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

        html = pub.remove_images_from_html(html)
        generated_title = ai.extract_title_from_html(html, fallback=item.get("title", ""))
        if (not ai._is_mostly_chinese(generated_title)) or (len(generated_title.encode("utf-8")) > 64):
            generated_title = ai.generate_chinese_title(
                item.get("title", ""),
                item.get("summary", ""),
                max_chars=int(getattr(config, "WECHAT_TITLE_MAX_CHARS", 20)),
            )

        media_id = pub.upload_draft(
            generated_title,
            html,
            item.get("summary") or item.get("title") or "",
            target_url,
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
        ok_save, save_msg = _finalize_manual_result(review_id, media_id, publish_id, note)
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
