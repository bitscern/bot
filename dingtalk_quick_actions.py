import json
import re
from datetime import datetime, timezone
from pathlib import Path

import requests

import config


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_json_load(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _safe_json_save(path: Path, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def save_conversation_context_from_message(incoming_message) -> None:
    conversation_id = str(getattr(incoming_message, "conversation_id", "") or "").strip()
    conversation_type = str(getattr(incoming_message, "conversation_type", "") or "").strip()
    if not conversation_id or conversation_type != "2":
        return

    path = getattr(config, "DINGTALK_CONTEXT_FILE", config.BASE_DIR / "dingtalk_context.json")
    payload = _safe_json_load(path)
    payload["latest_group_conversation_id"] = conversation_id
    payload["updated_at"] = _utcnow_iso()
    _safe_json_save(path, payload)


def load_latest_group_conversation_id() -> str:
    # Allow explicit override from env first.
    override = str(getattr(config, "DINGTALK_DEFAULT_CONVERSATION_ID", "") or "").strip()
    if override:
        return override

    path = getattr(config, "DINGTALK_CONTEXT_FILE", config.BASE_DIR / "dingtalk_context.json")
    payload = _safe_json_load(path)
    return str(payload.get("latest_group_conversation_id", "") or "").strip()


def save_last_pending_review_id(review_id: str) -> None:
    rid = str(review_id or "").strip()
    if not rid:
        return
    path = getattr(config, "DINGTALK_CONTEXT_FILE", config.BASE_DIR / "dingtalk_context.json")
    payload = _safe_json_load(path)
    payload["latest_pending_review_id"] = rid
    payload["updated_at"] = _utcnow_iso()
    _safe_json_save(path, payload)


def load_last_pending_review_id() -> str:
    path = getattr(config, "DINGTALK_CONTEXT_FILE", config.BASE_DIR / "dingtalk_context.json")
    payload = _safe_json_load(path)
    return str(payload.get("latest_pending_review_id", "") or "").strip()


def save_pending_card_instance(review_id: str, card_instance_id: str) -> None:
    rid = str(review_id or "").strip()
    cid = str(card_instance_id or "").strip()
    if not rid or not cid:
        return
    path = getattr(config, "DINGTALK_CONTEXT_FILE", config.BASE_DIR / "dingtalk_context.json")
    payload = _safe_json_load(path)
    cards = payload.get("pending_cards") if isinstance(payload.get("pending_cards"), dict) else {}
    cards[rid] = {"card_instance_id": cid, "updated_at": _utcnow_iso()}
    payload["pending_cards"] = cards
    payload["updated_at"] = _utcnow_iso()
    _safe_json_save(path, payload)


def _load_pending_card_instance(review_id: str) -> str:
    rid = str(review_id or "").strip()
    if not rid:
        return ""
    path = getattr(config, "DINGTALK_CONTEXT_FILE", config.BASE_DIR / "dingtalk_context.json")
    payload = _safe_json_load(path)
    cards = payload.get("pending_cards") if isinstance(payload.get("pending_cards"), dict) else {}
    item = cards.get(rid) if isinstance(cards.get(rid), dict) else {}
    return str(item.get("card_instance_id", "") or "").strip()


def _load_review_item(review_id: str) -> dict:
    rid = str(review_id or "").strip().lower()
    if not rid:
        return {}
    try:
        path = getattr(config, "DATABASE_FILE", config.BASE_DIR / "database.json")
        payload = _safe_json_load(path)
        history = payload.get("history") if isinstance(payload.get("history"), list) else []
        for item in history:
            if str((item or {}).get("review_id", "")).strip().lower() == rid:
                return item if isinstance(item, dict) else {}
    except Exception:
        return {}
    return {}


def update_pending_card_status(review_id: str, status_title: str, status_body: str) -> tuple[bool, str]:
    card_instance_id = _load_pending_card_instance(review_id)
    if not card_instance_id:
        return False, "no card_instance_id"

    app_key = (getattr(config, "DINGTALK_STREAM_APP_KEY", "") or "").strip()
    app_secret = (getattr(config, "DINGTALK_STREAM_APP_SECRET", "") or "").strip()
    if not app_key or not app_secret:
        return False, "missing stream credentials"

    try:
        import dingtalk_stream

        credential = dingtalk_stream.Credential(app_key, app_secret)
        client = dingtalk_stream.DingTalkStreamClient(credential)
        access_token = client.get_access_token()
        if not access_token:
            return False, "empty access_token"

        title = (status_title or "处理结果").strip()
        body = (status_body or "").strip()
        item = _load_review_item(review_id)
        score = item.get("score", "-")
        review_id_text = str(item.get("review_id", review_id) or review_id).strip()
        source_name = str(item.get("source_name", "") or "(未知)").strip()
        article_title = str(item.get("title", "") or "(无标题)").strip()
        summary = str(item.get("summary", "") or "无").strip()
        final_url = str(item.get("final_url", "") or item.get("link", "") or "").strip()
        status_line = body or "已处理"
        markdown = (
            "### Web3助手待审核文章\n"
            f"- 评分: {score}\n"
            f"- 审核ID: `{review_id_text}`\n"
            f"- 标题: {article_title}\n"
            f"- 来源: {source_name}\n"
            f"- 摘要: {summary}\n"
            f"- 链接: {final_url}\n"
            f"- 处理状态: {title}\n"
            f"- 处理结果: {status_line}"
        )
        status_button = [{"text": title, "id": f"done:{review_id_text}", "color": "gray", "request": True}]
        card_param_map = {
            "msgTitle": title,
            "msgContent": markdown,
            "staticMsgContent": "",
            "flowStatus": "FINISHED",
            "sys_full_json_obj": json.dumps({"order": 1, "msgButtons": status_button}, ensure_ascii=False),
        }
        payload = {"outTrackId": card_instance_id, "cardData": {"cardParamMap": card_param_map}}
        headers = {"Content-Type": "application/json", "x-acs-dingtalk-access-token": access_token}
        resp = requests.put("https://api.dingtalk.com/v1.0/card/instances", headers=headers, json=payload, timeout=8)
        if resp.status_code >= 300:
            return False, f"http {resp.status_code}: {resp.text[:200]}"
        return True, ""
    except Exception as e:
        return False, str(e)


def build_pending_review_markdown(
    *,
    score: int,
    review_id: str,
    title: str,
    source_name: str,
    summary: str,
    final_url: str,
) -> str:
    return (
        "### Web3助手待审核文章\n"
        f"- 评分: {score}\n"
        f"- 审核ID: `{review_id}`\n"
        f"- 标题: {title or '(无标题)'}\n"
        f"- 来源: {source_name or '(未知)'}\n"
        f"- 摘要: {summary or '无'}\n"
        f"- 链接: {final_url}\n"
        "\n请直接点击下方按钮处理。"
    )


def build_action_buttons(review_id: str) -> list[dict]:
    rid = str(review_id or "").strip()
    return [
        {"text": "发布", "id": f"publish:{rid}", "color": "blue", "request": True},
        {"text": "忽略", "id": f"reject:{rid}", "color": "gray", "request": True},
    ]


def _walk_values(payload):
    if isinstance(payload, dict):
        for k, v in payload.items():
            yield str(k), v
            yield from _walk_values(v)
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            yield str(idx), item
            yield from _walk_values(item)
    else:
        yield "", payload


def parse_card_action(payload: dict) -> tuple[str, str]:
    """
    Try to extract action + review_id from card callback payload.
    Supports values like:
    - publish:ab12cd34
    - reject:ab12cd34
    """
    if not isinstance(payload, dict):
        return "", ""

    pattern = re.compile(r"(publish|reject)\s*[:#|]\s*([0-9a-zA-Z_-]{4,64})", flags=re.IGNORECASE)
    for _, value in _walk_values(payload):
        if isinstance(value, str):
            m = pattern.search(value)
            if m:
                return m.group(1).lower(), m.group(2).strip()
    return "", ""
