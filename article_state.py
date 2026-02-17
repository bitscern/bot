from datetime import datetime, timezone

STATUS_PENDING_REVIEW = "pending_review"
STATUS_REJECTED = "rejected"
STATUS_SKIPPED_LOW_SCORE = "skipped_low_score"
STATUS_PUBLISHED_AUTO = "published_auto"
STATUS_DRAFTED_AUTO = "drafted_auto"
STATUS_PUBLISHING_MANUAL = "publishing_manual"
STATUS_PUBLISHED_MANUAL = "published_manual"
STATUS_DRAFTED_MANUAL = "drafted_manual"

_ENTRY_STATE = "__new__"

ALLOWED_TRANSITIONS = {
    _ENTRY_STATE: {
        STATUS_PENDING_REVIEW,
        STATUS_SKIPPED_LOW_SCORE,
        STATUS_PUBLISHED_AUTO,
        STATUS_DRAFTED_AUTO,
    },
    STATUS_PENDING_REVIEW: {
        STATUS_REJECTED,
        STATUS_PUBLISHING_MANUAL,
        STATUS_PUBLISHED_MANUAL,
        STATUS_DRAFTED_MANUAL,
    },
    STATUS_PUBLISHING_MANUAL: {
        STATUS_PENDING_REVIEW,
        STATUS_PUBLISHED_MANUAL,
        STATUS_DRAFTED_MANUAL,
        STATUS_REJECTED,
    },
    STATUS_REJECTED: set(),
    STATUS_SKIPPED_LOW_SCORE: set(),
    STATUS_PUBLISHED_AUTO: set(),
    STATUS_DRAFTED_AUTO: set(),
    STATUS_PUBLISHED_MANUAL: set(),
    STATUS_DRAFTED_MANUAL: set(),
}


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_current_status(item: dict) -> str:
    status = str(item.get("status", "") or "").strip()
    if not status:
        return _ENTRY_STATE
    return status


def can_transition(current_status: str, target_status: str) -> bool:
    if target_status == current_status:
        return True
    allowed = ALLOWED_TRANSITIONS.get(current_status)
    if allowed is None:
        return False
    return target_status in allowed


def apply_status_transition(
    item: dict,
    target_status: str,
    *,
    actor: str,
    note: str = "",
    at_iso: str | None = None,
) -> None:
    current_status = normalize_current_status(item)
    target = str(target_status or "").strip()
    if not target:
        raise ValueError("target_status is empty")
    if not can_transition(current_status, target):
        raise ValueError(f"invalid transition: {current_status} -> {target}")

    now_iso = at_iso or utcnow_iso()
    if target != current_status:
        history = item.get("status_history")
        if not isinstance(history, list):
            history = []
        history.append(
            {
                "from": "" if current_status == _ENTRY_STATE else current_status,
                "to": target,
                "at": now_iso,
                "actor": actor,
                "note": (note or "").strip()[:200],
            }
        )
        item["status_history"] = history

    item["status"] = target
    item["status_updated_at"] = now_iso
    item["processed_at"] = now_iso
