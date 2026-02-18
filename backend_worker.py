import base64
import builtins
import hashlib
import hmac
import json
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import partial
from html import escape as html_escape
from pathlib import Path
from urllib.parse import parse_qsl, quote_plus, unquote, urlencode, urlparse, urlunparse

import requests
import trafilatura
import xml.etree.ElementTree as ET

import config
from ai_processor import AIProcessor
from article_state import (
    STATUS_DRAFTED_AUTO,
    STATUS_PENDING_REVIEW,
    STATUS_PUBLISHED_AUTO,
    STATUS_SKIPPED_LOW_SCORE,
    apply_status_transition,
)
from dingtalk_quick_actions import (
    build_action_buttons,
    build_pending_review_markdown,
    load_latest_group_conversation_id,
    save_pending_card_instance,
    save_last_pending_review_id,
)
from review_queue import build_review_id, ensure_unique_wechat_title
from wechat_publisher import WeChatPublisher

print = partial(builtins.print, flush=True)

_LAST_DINGTALK_ALERT_TS = 0.0
WORKER_HEARTBEAT_FILE = config.BASE_DIR / ".run" / "worker_heartbeat.json"


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_date(text: str) -> datetime:
    if not text:
        return datetime.fromtimestamp(0, tz=timezone.utc)
    try:
        return parsedate_to_datetime(text).astimezone(timezone.utc)
    except Exception:
        pass
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return datetime.fromtimestamp(0, tz=timezone.utc)


def load_json(path: Path, default_value: dict) -> dict:
    if not path.exists():
        return default_value
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_json(path: Path, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def ensure_files() -> None:
    if not config.STATUS_FILE.exists():
        save_json(config.STATUS_FILE, {"is_running": False, "updated_at": utcnow_iso()})
    if not config.DATABASE_FILE.exists():
        save_json(
            config.DATABASE_FILE,
            {
                "last_fetch_time": "1970-01-01T00:00:00+00:00",
                "last_fetch_attempt_time": "1970-01-01T00:00:00+00:00",
                "history": [],
            },
        )
    WORKER_HEARTBEAT_FILE.parent.mkdir(parents=True, exist_ok=True)


def write_worker_heartbeat(state: str, **extra: object) -> None:
    payload = {
        "updated_at": utcnow_iso(),
        "state": state,
        "pid": os.getpid(),
    }
    payload.update(extra)
    try:
        save_json(WORKER_HEARTBEAT_FILE, payload)
    except Exception as e:
        print(f"[WARN] write heartbeat failed => {e}")


def build_http_session() -> requests.Session:
    session = requests.Session()
    if config.HTTP_PROXY:
        session.proxies["http"] = config.HTTP_PROXY
    if config.HTTPS_PROXY:
        session.proxies["https"] = config.HTTPS_PROXY
    return session


def build_cognition_http_session() -> requests.Session:
    session = requests.Session()
    if bool(getattr(config, "COGNITION_USE_PROXY", True)):
        http_proxy = (getattr(config, "COGNITION_HTTP_PROXY", "") or "").strip()
        https_proxy = (getattr(config, "COGNITION_HTTPS_PROXY", "") or "").strip()
        if http_proxy:
            session.proxies["http"] = http_proxy
        if https_proxy:
            session.proxies["https"] = https_proxy
    return session


def apply_cognition_proxy_env() -> None:
    if not bool(getattr(config, "COGNITION_USE_PROXY", True)):
        return
    http_proxy = (getattr(config, "COGNITION_HTTP_PROXY", "") or "").strip()
    https_proxy = (getattr(config, "COGNITION_HTTPS_PROXY", "") or "").strip()
    if http_proxy:
        os.environ["HTTP_PROXY"] = http_proxy
    if https_proxy:
        os.environ["HTTPS_PROXY"] = https_proxy


def request_with_retry(session: requests.Session, url: str, headers: dict, allow_redirects: bool = True) -> requests.Response:
    last_error = None
    for attempt in range(1, config.HTTP_MAX_RETRIES + 1):
        try:
            response = session.get(url, headers=headers, timeout=10, allow_redirects=allow_redirects)
            response.raise_for_status()
            return response
        except requests.RequestException as e:
            last_error = e
            if attempt < config.HTTP_MAX_RETRIES:
                time.sleep(config.HTTP_RETRY_BACKOFF_SECONDS * attempt)
            else:
                raise
    raise last_error if last_error else RuntimeError("Unknown request error")


def source_in_whitelist(source_name: str) -> bool:
    source_key = (source_name or "").strip().lower()
    allowed = {name.strip().lower() for name in getattr(config, "SOURCE_NAME_WHITELIST", [])}
    return source_key in allowed


def fetch_news_items(session: requests.Session) -> list[dict]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    }

    try:
        response = request_with_retry(session, config.CRYPTOCOMPARE_API_URL, headers=headers, allow_redirects=True)
    except Exception as e:
        print(f"[WARN] CryptoCompare 请求失败: {config.CRYPTOCOMPARE_API_URL} => {e}")
        return []

    try:
        data = response.json()
    except ValueError:
        snippet = (response.text or "")[:180].replace("\n", " ")
        print(
            f"[WARN] CryptoCompare 非 JSON 响应: status={response.status_code} "
            f"content-type={response.headers.get('Content-Type')} snippet={snippet}"
        )
        return []

    if data.get("Type") != 100:
        print(f"API Error: {data.get('Message')}")
        return []

    articles = data.get("Data", [])
    items = []

    for item in articles:
        try:
            title = item["title"]
            link = item["url"]
            source_name = item["source_info"]["name"]
            published_on = int(item["published_on"])
        except Exception:
            continue

        published_at_dt = datetime.fromtimestamp(published_on, tz=timezone.utc)

        items.append(
            {
                "title": str(title).strip(),
                "summary": str(item.get("body") or item.get("categories") or "").strip(),
                "link": str(link).strip(),
                "source_name": str(source_name).strip(),
                "published_at_dt": published_at_dt,
                "published_at": published_at_dt.isoformat(),
            }
        )

    items.sort(key=lambda x: x["published_at_dt"])
    return items


def resolve_final_url(session: requests.Session, url: str) -> str:
    headers = {"User-Agent": config.USER_AGENT}
    response = request_with_retry(session, url, headers=headers, allow_redirects=True)
    return response.url


def normalize_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def build_dedup_url_key(raw_url: str) -> str:
    if not raw_url:
        return ""
    try:
        parsed = urlparse(raw_url.strip())
    except Exception:
        return raw_url.strip().lower()

    scheme = (parsed.scheme or "https").lower()
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]

    tracking_prefixes = ("utm_",)
    tracking_exact = {
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "spm",
        "igshid",
        "mkt_tok",
        "ref",
        "ref_src",
    }
    kept_params = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.lower().strip()
        if lowered in tracking_exact:
            continue
        if any(lowered.startswith(prefix) for prefix in tracking_prefixes):
            continue
        kept_params.append((lowered, value.strip()))
    kept_params.sort(key=lambda x: (x[0], x[1]))

    cleaned_path = re.sub(r"/+", "/", parsed.path or "/")
    if cleaned_path != "/":
        cleaned_path = cleaned_path.rstrip("/")
    normalized = urlunparse((scheme, host, cleaned_path, "", urlencode(kept_params, doseq=True), ""))
    return normalized.lower()


def build_dedup_title_source_key(title: str, source_name: str) -> str:
    source = unicodedata.normalize("NFKC", source_name or "").strip().lower()
    text = unicodedata.normalize("NFKC", title or "").strip().lower()
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"[^\w ]+", "", text)
    text = text.strip()
    if not text:
        return ""
    raw = f"{source}|{text}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def build_dedup_content_key(content: str) -> str:
    text = unicodedata.normalize("NFKC", content or "").lower()
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"[^\w ]+", "", text).strip()
    if not text:
        return ""
    # Use the early body window to avoid tiny footer diffs affecting hash.
    sample = text[:1200]
    return hashlib.sha1(sample.encode("utf-8")).hexdigest()[:20]


def extract_content(domain: str, title: str, summary: str, final_url: str) -> str | None:
    if domain in {"twitter.com", "x.com"}:
        text = (summary or title).strip()
        return text if text else None

    if config.HTTP_PROXY:
        import os

        os.environ["HTTP_PROXY"] = config.HTTP_PROXY
    if config.HTTPS_PROXY:
        import os

        os.environ["HTTPS_PROXY"] = config.HTTPS_PROXY

    downloaded = trafilatura.fetch_url(final_url)
    if not downloaded:
        return None
    extracted = trafilatura.extract(downloaded)
    if not extracted:
        return None
    extracted = extracted.strip()
    return extracted if extracted else None


def send_dingtalk_alert(
    title: str,
    summary: str,
    score: int,
    source_name: str,
    final_url: str,
    review_id: str,
    alert_type: str = "pending_review",
    draft_media_id: str = "",
    publish_id: str = "",
    display_title: str = "",
    display_summary: str = "",
) -> None:
    global _LAST_DINGTALK_ALERT_TS
    webhook = (getattr(config, "DINGTALK_WEBHOOK", "") or "").strip()
    token = (getattr(config, "DINGTALK_ACCESS_TOKEN", "") or "").strip()
    secret = (getattr(config, "DINGTALK_SECRET", "") or "").strip()
    has_text_channel = bool(webhook or token)
    min_interval = max(0, int(getattr(config, "DINGTALK_MIN_ALERT_INTERVAL_SECONDS", 300) or 0))
    now_ts = time.time()
    bypass_rate_limit_types = {
        "system_processing",
        "manual_published",
        "manual_rejected",
        "manual_reject_failed",
        "manual_publish_failed",
    }
    if (alert_type not in bypass_rate_limit_types) and min_interval > 0 and _LAST_DINGTALK_ALERT_TS > 0:
        elapsed = now_ts - _LAST_DINGTALK_ALERT_TS
        if elapsed < min_interval:
            print(f"[INFO] 钉钉提醒限流跳过：距离上次发送仅 {int(elapsed)} 秒，至少需间隔 {min_interval} 秒")
            return

    if webhook:
        url = webhook
    else:
        url = f"https://oapi.dingtalk.com/robot/send?access_token={token}"

    if secret:
        timestamp = str(round(time.time() * 1000))
        string_to_sign = f"{timestamp}\n{secret}"
        hmac_code = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
        sign = quote_plus(base64.b64encode(hmac_code))
        separator = "&" if "?" in url else "?"
        url = f"{url}{separator}timestamp={timestamp}&sign={sign}"

    def _sanitize_text(raw: str) -> str:
        text = unicodedata.normalize("NFKC", (raw or ""))
        text = text.replace("\r", "\n")
        text = re.sub(r"[^\S\n]+", " ", text)
        text = "".join(ch for ch in text if ch == "\n" or ch >= " ")
        return text.strip()

    def _looks_garbled(text: str) -> bool:
        if not text:
            return True
        q_count = text.count("?")
        return q_count >= 3 and (q_count / max(len(text), 1)) >= 0.2

    def _fallback_title_from_url(raw_url: str) -> str:
        path = (urlparse(raw_url).path or "").strip("/")
        if not path:
            return "标题异常（请查看原文链接）"
        leaf = path.split("/")[-1]
        leaf = unquote(leaf)
        leaf = re.sub(r"[-_]+", " ", leaf)
        leaf = re.sub(r"\s+", " ", leaf).strip()
        return leaf[:120] if leaf else "标题异常（请查看原文链接）"

    clean_title = _sanitize_text(display_title or title)
    clean_source = _sanitize_text(source_name)
    clean_url = _sanitize_text(final_url)
    short_summary = _sanitize_text(display_summary or summary).replace("\n", " ")
    if len(short_summary) > 120:
        short_summary = f"{short_summary[:120]}..."
    if _looks_garbled(clean_title):
        clean_title = _fallback_title_from_url(clean_url)
    if _looks_garbled(short_summary):
        short_summary = "摘要可能存在编码异常，请优先参考标题与原文链接。"

    review_alert_types = {"pending_review", "auto_failed_needs_review"}
    result_alert_types = {"auto_published", "manual_published", "manual_rejected"}

    if alert_type in review_alert_types:
        notice_title = "【待发布确认】Web3助手待处理通知"
        card_title = "待发布确认"
    elif alert_type in result_alert_types:
        notice_title = "【发布结果】Web3助手发布通知"
        card_title = "发布结果"
    elif alert_type == "system_processing":
        notice_title = "【处理中】Web3助手执行通知"
        card_title = "处理中"
    else:
        notice_title = "【系统通知】Web3助手提醒"
        card_title = "系统通知"

    def _send_pending_card() -> tuple[bool, str]:
        if alert_type not in review_alert_types:
            return False, ""
        app_key = (getattr(config, "DINGTALK_STREAM_APP_KEY", "") or "").strip()
        app_secret = (getattr(config, "DINGTALK_STREAM_APP_SECRET", "") or "").strip()
        conversation_id = load_latest_group_conversation_id()
        missing = []
        if not app_key:
            missing.append("DINGTALK_STREAM_APP_KEY")
        if not app_secret:
            missing.append("DINGTALK_STREAM_APP_SECRET")
        if not conversation_id:
            missing.append("DINGTALK_DEFAULT_CONVERSATION_ID(or dingtalk_context.json)")
        if missing:
            reason = f"缺少配置: {', '.join(missing)}"
            print(f"[INFO] 跳过卡片发送，{reason}")
            return False, reason
        try:
            import dingtalk_stream

            credential = dingtalk_stream.Credential(app_key, app_secret)
            client = dingtalk_stream.DingTalkStreamClient(credential)
            incoming = dingtalk_stream.reply_specified_group_chat(conversation_id)
            handler = dingtalk_stream.ChatbotHandler()
            handler.dingtalk_client = client

            markdown = build_pending_review_markdown(
                score=score,
                review_id=review_id,
                title=clean_title,
                source_name=clean_source,
                summary=short_summary,
                final_url=clean_url,
            )
            buttons = build_action_buttons(review_id)
            instance = handler.reply_ai_markdown_button(
                incoming_message=incoming,
                markdown=markdown,
                button_list=buttons,
                tips="点击按钮可直接处理",
                title=card_title,
            )
            if not getattr(instance, "card_instance_id", ""):
                print("[WARN] 卡片创建返回空 card_instance_id，回退文本提醒")
                return False, "卡片创建失败（empty card_instance_id）"
            save_pending_card_instance(review_id, str(getattr(instance, "card_instance_id", "") or "").strip())
            save_last_pending_review_id(review_id)
            _LAST_DINGTALK_ALERT_TS = time.time()
            print(f"[INFO] 钉钉卡片提醒发送成功: type={alert_type}")
            return True, ""
        except Exception as e:
            print(f"[WARN] 钉钉卡片提醒发送失败，回退文本: {e}")
            return False, f"卡片发送异常: {e}"

    def _send_stream_result_notice() -> tuple[bool, str]:
        app_key = (getattr(config, "DINGTALK_STREAM_APP_KEY", "") or "").strip()
        app_secret = (getattr(config, "DINGTALK_STREAM_APP_SECRET", "") or "").strip()
        conversation_id = load_latest_group_conversation_id()
        missing = []
        if not app_key:
            missing.append("DINGTALK_STREAM_APP_KEY")
        if not app_secret:
            missing.append("DINGTALK_STREAM_APP_SECRET")
        if not conversation_id:
            missing.append("DINGTALK_DEFAULT_CONVERSATION_ID(or dingtalk_context.json)")
        if missing:
            return False, f"缺少配置: {', '.join(missing)}"
        try:
            import dingtalk_stream

            credential = dingtalk_stream.Credential(app_key, app_secret)
            client = dingtalk_stream.DingTalkStreamClient(credential)
            incoming = dingtalk_stream.reply_specified_group_chat(conversation_id)
            handler = dingtalk_stream.ChatbotHandler()
            handler.dingtalk_client = client

            markdown = (
                f"### {notice_title}\n"
                f"- 审核ID: `{review_id}`\n"
                f"- 标题: {clean_title or '(无标题)'}\n"
                f"- 来源: {clean_source or '(未知)'}\n"
                f"- 摘要: {short_summary or '无'}\n"
                f"- 链接: {clean_url or '-'}\n"
                f"- {action_line}\n"
            )
            buttons = [{"text": "已收到", "id": f"done:{review_id}", "color": "gray", "request": True}]
            handler.reply_ai_markdown_button(
                incoming_message=incoming,
                markdown=markdown,
                button_list=buttons,
                tips="结果通知",
                title=card_title,
            )
            return True, ""
        except Exception as e:
            return False, str(e)

    if alert_type == "auto_published":
        if publish_id:
            action_line = f"结果: 已自动发表（publish_id: {publish_id}）"
        else:
            action_line = f"结果: 已自动发布草稿（media_id: {draft_media_id or '未知'}）"
    elif alert_type == "auto_failed_needs_review":
        action_line = f"结果: 自动发布失败，已转人工确认（审核ID: {review_id}）"
    elif alert_type == "manual_published":
        if publish_id:
            action_line = f"结果: 已确认并发表（publish_id: {publish_id}）"
        else:
            action_line = f"结果: 已确认并发布草稿（media_id: {draft_media_id or '未知'}）"
    elif alert_type == "manual_rejected":
        action_line = f"结果: 已忽略（审核ID: {review_id}）"
    elif alert_type == "manual_reject_failed":
        action_line = f"结果: 忽略失败（审核ID: {review_id}）"
    elif alert_type == "manual_publish_failed":
        action_line = f"结果: 发布失败（审核ID: {review_id}）"
    elif alert_type == "system_processing":
        action_line = "状态: 已收到操作指令，正在处理，请稍候。"
    else:
        action_line = (
            f"操作: 直接回复“发布”即可发布；回复“忽略”即可忽略（也支持 发布 {review_id} / 忽略 {review_id}）"
        )

    card_ok, card_reason = _send_pending_card()
    if card_ok:
        return
    if alert_type in review_alert_types and getattr(config, "DINGTALK_PENDING_REVIEW_REQUIRE_CARD", True):
        print(f"[WARN] pending_review 未发送文本回退，原因: {card_reason or '未知'}")
        return
    if alert_type in review_alert_types and card_reason:
        action_line = f"{action_line}；按钮不可用原因：{card_reason}"

    if not has_text_channel:
        stream_ok, stream_reason = _send_stream_result_notice()
        if stream_ok:
            _LAST_DINGTALK_ALERT_TS = time.time()
            print(f"[INFO] 钉钉Stream结果通知发送成功: type={alert_type}")
            return
        print(f"[WARN] 钉钉未配置 webhook/access_token，且 Stream 结果通知失败: {stream_reason}")
        return

    data = {
        "msgtype": "text",
        "text": {
            "content": (
                f"{notice_title}\n"
                f"评分: {score}\n"
                f"审核ID: {review_id}\n"
                f"标题: {clean_title or '(无标题)'}\n"
                f"来源: {clean_source or '(未知)'}\n"
                f"摘要: {short_summary or '无'}\n"
                f"链接: {clean_url}\n"
                f"{action_line}"
            )
        },
    }

    try:
        resp = requests.post(url, json=data, timeout=8)
        if resp.status_code != 200:
            print(f"[WARN] 钉钉HTTP异常: status={resp.status_code}, body={resp.text[:300]}")
            return
        try:
            body = resp.json()
        except Exception:
            print(f"[WARN] 钉钉返回非JSON: {resp.text[:300]}")
            return
        if body.get("errcode", -1) != 0:
            print(f"[WARN] 钉钉发送失败: {body}")
            return
        if alert_type in review_alert_types:
            save_last_pending_review_id(review_id)
        _LAST_DINGTALK_ALERT_TS = time.time()
        print("[INFO] 钉钉提醒发送成功")
    except Exception as e:
        print(f"[WARN] 钉钉发送失败: {e}")


def _build_dingtalk_summary(text: str, max_chars: int = 90) -> str:
    plain = unicodedata.normalize("NFKC", text or "")
    plain = re.sub(r"<[^>]+>", " ", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    if len(plain) > max_chars:
        return plain[:max_chars] + "..."
    return plain


def _cognitive_default_state() -> dict:
    return {
        "last_attempt_date": "",
        "last_published_date": "",
        "published_files": [],
        "published_feed_entries": [],
        "history": [],
    }


def _load_cognitive_state() -> dict:
    raw = load_json(config.COGNITIVE_STATE_FILE, _cognitive_default_state())
    state = _cognitive_default_state()
    if isinstance(raw, dict):
        state["last_attempt_date"] = str(raw.get("last_attempt_date", "") or "").strip()
        state["last_published_date"] = str(raw.get("last_published_date", "") or "").strip()
        published_files = raw.get("published_files", [])
        if isinstance(published_files, list):
            state["published_files"] = [str(x).strip() for x in published_files if str(x).strip()]
        published_feed_entries = raw.get("published_feed_entries", [])
        if isinstance(published_feed_entries, list):
            state["published_feed_entries"] = [str(x).strip() for x in published_feed_entries if str(x).strip()]
        history = raw.get("history", [])
        if isinstance(history, list):
            state["history"] = history[-200:]
    return state


def _save_cognitive_state(state: dict) -> None:
    payload = _cognitive_default_state()
    payload["last_attempt_date"] = str(state.get("last_attempt_date", "") or "").strip()
    payload["last_published_date"] = str(state.get("last_published_date", "") or "").strip()
    payload["published_files"] = [str(x).strip() for x in (state.get("published_files") or []) if str(x).strip()][-1000:]
    payload["published_feed_entries"] = [
        str(x).strip() for x in (state.get("published_feed_entries") or []) if str(x).strip()
    ][-3000:]
    payload["history"] = (state.get("history") or [])[-200:]
    save_json(config.COGNITIVE_STATE_FILE, payload)


def _cognitive_relpath(file_path: Path) -> str:
    try:
        return str(file_path.resolve().relative_to(config.BASE_DIR.resolve())).replace("\\", "/")
    except Exception:
        return str(file_path).replace("\\", "/")


def _should_run_cognitive_now(now_local: datetime, state: dict) -> bool:
    if not bool(getattr(config, "COGNITIVE_PUBLISH_ENABLED", False)):
        return False
    if now_local.tzinfo is None:
        now_local = now_local.astimezone()

    target_hour = int(getattr(config, "COGNITIVE_PUBLISH_HOUR_LOCAL", 20))
    target_minute = int(getattr(config, "COGNITIVE_PUBLISH_MINUTE_LOCAL", 0))
    window_minutes = max(1, int(getattr(config, "COGNITIVE_TRIGGER_WINDOW_MINUTES", 15)))
    target_time = now_local.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
    if now_local < target_time:
        return False
    if now_local >= target_time + timedelta(minutes=window_minutes):
        return False

    today = now_local.date().isoformat()
    last_attempt = str((state or {}).get("last_attempt_date", "") or "").strip()
    return last_attempt != today


def _render_cognitive_html(raw_text: str, fallback_title: str) -> str:
    text = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    html_parts: list[str] = []
    for block in blocks:
        if block.startswith("# "):
            html_parts.append(f"<h2>{html_escape(block[2:].strip())}</h2>")
            continue
        if block.startswith("## "):
            html_parts.append(f"<h2>{html_escape(block[3:].strip())}</h2>")
            continue
        lines = [re.sub(r"^\s*[-*+]\s+", "", line.strip()) for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        html_parts.append("<p>" + "<br/>".join(html_escape(line) for line in lines) + "</p>")

    if not html_parts:
        html_parts = [f"<h2>{html_escape(fallback_title)}</h2>", "<p>（正文为空）</p>"]

    content = "\n".join(html_parts)
    return (
        "<section style=\"font-family:-apple-system,BlinkMacSystemFont,'Helvetica Neue','PingFang SC',"
        "'Microsoft YaHei UI',sans-serif;\">"
        f"{content}</section>"
    )


def _load_cognitive_article(file_path: Path) -> dict:
    suffix = file_path.suffix.lower()
    raw = file_path.read_text(encoding="utf-8-sig")
    title = file_path.stem.strip() or "认知文章"
    summary = ""
    if suffix in {".html", ".htm"}:
        html = raw.strip()
        plain = re.sub(r"<[^>]+>", " ", html)
        plain = re.sub(r"\s+", " ", plain).strip()
        summary = plain[:120]
    else:
        lines = [line.strip() for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        for line in lines:
            if not line:
                continue
            if line.startswith("# "):
                title = line[2:].strip() or title
                break
            if line.startswith("## "):
                title = line[3:].strip() or title
                break
            title = line[:50]
            break
        plain = re.sub(r"\s+", " ", raw).strip()
        summary = plain[:120]
        html = _render_cognitive_html(raw, title)

    return {
        "title": title[:64] if title else "认知文章",
        "summary": summary,
        "html": html,
    }


def _safe_int(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _iter_feed_items(root: ET.Element) -> list[ET.Element]:
    tag = (root.tag or "").lower()
    if tag.endswith("rss") or tag.endswith("rdf"):
        channel = root.find("channel")
        if channel is None:
            return []
        return list(channel.findall("item"))
    if tag.endswith("feed"):
        return [x for x in root.findall("{*}entry")]
    return []


def _feed_entry_text(entry: ET.Element, *names: str) -> str:
    for name in names:
        node = entry.find(name)
        if node is not None and node.text:
            text = str(node.text).strip()
            if text:
                return text
    return ""


def _feed_entry_link(entry: ET.Element) -> str:
    # RSS style
    link = _feed_entry_text(entry, "link")
    if link:
        return link
    # Atom style
    for node in entry.findall("{*}link"):
        rel = str(node.attrib.get("rel", "") or "").strip().lower()
        href = str(node.attrib.get("href", "") or "").strip()
        if href and (not rel or rel == "alternate"):
            return href
    return ""


def _strip_cdata_and_tags(text: str) -> str:
    raw = str(text or "")
    raw = re.sub(r"<!\[CDATA\[([\s\S]*?)\]\]>", r"\1", raw, flags=re.IGNORECASE)
    raw = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


def _extract_tag_text_loose(block: str, tag: str) -> str:
    m = re.search(rf"<{tag}\b[^>]*>([\s\S]*?)</{tag}>", block, flags=re.IGNORECASE)
    if not m:
        return ""
    return _strip_cdata_and_tags(m.group(1))


def _parse_feed_items_loose(feed_text: str, max_items: int = 20) -> list[dict]:
    # Some feeds are malformed XML (or contain invalid bytes) but still include usable <item> blocks.
    text = str(feed_text or "")
    out: list[dict] = []
    for block in re.findall(r"<item\b[^>]*>([\s\S]*?)</item>", text, flags=re.IGNORECASE)[:max_items]:
        title = _extract_tag_text_loose(block, "title")
        summary = _extract_tag_text_loose(block, "description") or _extract_tag_text_loose(block, "content:encoded")
        link = _extract_tag_text_loose(block, "link")
        guid = _extract_tag_text_loose(block, "guid")
        published_raw = _extract_tag_text_loose(block, "pubDate")
        if not (title or summary or guid or link):
            continue
        out.append(
            {
                "title": title,
                "summary": summary,
                "link": link,
                "guid": guid,
                "published_raw": published_raw,
            }
        )
    return out


def _fetch_cognition_feed_candidates(
    session: requests.Session, feed_cfg: dict, max_items: int = 20, _allow_direct_fallback: bool = True
) -> list[dict]:
    feed_name = str(feed_cfg.get("name", "") or "").strip() or "Unknown Feed"
    primary_url = str(feed_cfg.get("url", "") or "").strip()
    backup_urls_raw = feed_cfg.get("backup_urls", [])
    backup_urls: list[str] = []
    if isinstance(backup_urls_raw, list):
        backup_urls = [str(x).strip() for x in backup_urls_raw if str(x).strip()]
    candidate_urls = [u for u in [primary_url, *backup_urls] if u]
    if not candidate_urls:
        return []
    weight = _safe_int(feed_cfg.get("weight", 0), default=0)
    last_error = ""

    for feed_url in candidate_urls:
        try:
            resp = request_with_retry(session, feed_url, headers={"User-Agent": config.USER_AGENT}, allow_redirects=True)
        except Exception as e:
            last_error = str(e)
            continue

        out: list[dict] = []
        feed_text = resp.text or ""
        parsed_from_xml = False
        try:
            root = ET.fromstring(feed_text.encode("utf-8", errors="ignore"))
            items = _iter_feed_items(root)
            for entry in items[:max_items]:
                title = _feed_entry_text(entry, "title", "{*}title")
                summary = _feed_entry_text(entry, "description", "{*}summary", "{*}content")
                link = _feed_entry_link(entry)
                published_raw = _feed_entry_text(entry, "pubDate", "{*}published", "{*}updated")
                published_dt = parse_date(published_raw)
                entry_id_raw = _feed_entry_text(entry, "guid", "{*}id")
                if not entry_id_raw:
                    entry_id_raw = link or title
                if not entry_id_raw:
                    continue
                entry_id = hashlib.sha1(f"{feed_url}|{entry_id_raw}".encode("utf-8")).hexdigest()[:20]
                out.append(
                    {
                        "feed_name": feed_name,
                        "feed_url": feed_url,
                        "weight": weight,
                        "entry_id": entry_id,
                        "title": title or feed_name,
                        "summary": summary,
                        "link": link,
                        "published_dt": published_dt,
                    }
                )
            parsed_from_xml = True
        except Exception as e:
            print(f"[WARN] 认知源解析失败(严格XML)，尝试宽松解析: {feed_name} => {e}")

        if (not parsed_from_xml) or (not out):
            for entry in _parse_feed_items_loose(feed_text, max_items=max_items):
                title = str(entry.get("title", "") or "").strip()
                summary = str(entry.get("summary", "") or "").strip()
                link = str(entry.get("link", "") or "").strip()
                guid = str(entry.get("guid", "") or "").strip()
                published_raw = str(entry.get("published_raw", "") or "").strip()
                published_dt = parse_date(published_raw)
                entry_id_raw = guid or link or title or summary[:80]
                if not entry_id_raw:
                    continue
                entry_id = hashlib.sha1(f"{feed_url}|{entry_id_raw}".encode("utf-8")).hexdigest()[:20]
                out.append(
                    {
                        "feed_name": feed_name,
                        "feed_url": feed_url,
                        "weight": weight,
                        "entry_id": entry_id,
                        "title": title or feed_name,
                        "summary": summary,
                        "link": link,
                        "published_dt": published_dt,
                    }
                )
        if out:
            return out

    if _allow_direct_fallback and bool(getattr(config, "COGNITION_USE_PROXY", True)):
        try:
            direct_session = requests.Session()
            direct_items = _fetch_cognition_feed_candidates(
                direct_session,
                feed_cfg,
                max_items=max_items,
                _allow_direct_fallback=False,
            )
            if direct_items:
                print(f"[INFO] 认知源直连回退成功: {feed_name}")
                return direct_items
        except Exception:
            pass
    if last_error:
        print(f"[WARN] 认知源抓取失败: {feed_name} => {last_error}")
    return []


def _pick_next_cognitive_feed_entry(state: dict) -> tuple[dict | None, str]:
    feeds = getattr(config, "COGNITION_FEEDS", []) or []
    if not isinstance(feeds, list) or not feeds:
        return None, "未配置 COGNITION_FEEDS"

    published = {str(x).strip() for x in (state.get("published_feed_entries") or []) if str(x).strip()}
    candidates: list[dict] = []
    for feed in feeds:
        if not isinstance(feed, dict):
            continue
        session = build_cognition_http_session()
        entries = _fetch_cognition_feed_candidates(session, feed, max_items=20)
        for item in entries:
            if item["entry_id"] in published:
                continue
            candidates.append(item)

    if not candidates:
        return None, "认知源无新条目"

    candidates.sort(
        key=lambda x: (
            -_safe_int(x.get("weight", 0), default=0),
            -int(x.get("published_dt", datetime.fromtimestamp(0, tz=timezone.utc)).timestamp()),
        )
    )
    return candidates[0], ""


def _pick_next_cognitive_file(state: dict) -> tuple[Path | None, str]:
    article_dir = Path(getattr(config, "COGNITIVE_ARTICLES_DIR", config.BASE_DIR / "cognitive_articles"))
    if not article_dir.exists():
        return None, f"目录不存在: {article_dir}"
    if not article_dir.is_dir():
        return None, f"路径不是目录: {article_dir}"

    published = {str(x).strip() for x in (state.get("published_files") or []) if str(x).strip()}
    candidates = sorted(
        [
            p
            for p in article_dir.iterdir()
            if p.is_file() and p.suffix.lower() in {".md", ".txt", ".html", ".htm"}
        ],
        key=lambda p: p.name.lower(),
    )
    for path in candidates:
        rel = _cognitive_relpath(path)
        if rel in published:
            continue
        return path, ""
    return None, "无待发布认知文章"


def process_cognitive_schedule(is_running: bool, now_local: datetime | None = None) -> None:
    if not is_running:
        return
    state = _load_cognitive_state()
    local_now = (now_local or datetime.now().astimezone())
    if not _should_run_cognitive_now(local_now, state):
        return

    today = local_now.date().isoformat()
    state["last_attempt_date"] = today
    source_kind = ""
    source_name = str(getattr(config, "COGNITIVE_SOURCE_NAME", "认知文章"))
    rel_path = ""
    feed_entry_id = ""
    article = None

    feed_entry, feed_reason = _pick_next_cognitive_feed_entry(state)
    if feed_entry:
        source_kind = "feed"
        feed_entry_id = str(feed_entry.get("entry_id", "") or "").strip()
        rel_path = f"feed:{feed_entry.get('feed_name', 'unknown')}:{feed_entry_id}"
        source_name = f"{source_name}-{feed_entry.get('feed_name', 'Feed')}"
        title = str(feed_entry.get("title", "") or "").strip() or "认知文章"
        summary = str(feed_entry.get("summary", "") or "").strip()
        source_url = str(feed_entry.get("link", "") or "").strip()
        try:
            full_text = summary
            if source_url:
                try:
                    apply_cognition_proxy_env()
                    domain = normalize_domain(source_url)
                    extracted = extract_content(domain, title, summary, source_url)
                    if extracted:
                        full_text = extracted
                except Exception:
                    pass
            article = {
                "title": title[:64],
                "summary": summary,
                "source_url": source_url,
                "raw_content": full_text or summary or title,
            }
        except Exception as e:
            print(f"[WARN] 认知源正文提取失败，使用摘要入队: {e}")
            article = {
                "title": title[:64],
                "summary": summary,
                "source_url": source_url,
                "raw_content": summary or title,
            }
    else:
        next_file, reason = _pick_next_cognitive_file(state)
        if not next_file:
            merged_reason = f"{feed_reason}; {reason}" if feed_reason else reason
            print(f"[INFO] 认知文章调度: {merged_reason}")
            state["history"].append({"at": utcnow_iso(), "status": "skipped", "reason": merged_reason, "date": today})
            _save_cognitive_state(state)
            return
        source_kind = "file"
        rel_path = _cognitive_relpath(next_file)
        payload = _load_cognitive_article(next_file)
        raw_text = next_file.read_text(encoding="utf-8-sig")
        article = {
            "title": payload.get("title", ""),
            "summary": payload.get("summary", ""),
            "source_url": "",
            "raw_content": raw_text,
        }

    source_url = str(article.get("source_url", "") or "").strip()
    review_key_url = source_url or rel_path
    review_id = build_review_id({"title": article.get("title", ""), "final_url": review_key_url, "link": review_key_url})

    db = load_json(
        config.DATABASE_FILE,
        {
            "last_fetch_time": "1970-01-01T00:00:00+00:00",
            "last_fetch_attempt_time": "1970-01-01T00:00:00+00:00",
            "history": [],
        },
    )
    history = db.get("history", [])
    duplicate = any(str((x or {}).get("review_id", "")).strip().lower() == review_id.lower() for x in history)
    if duplicate:
        print(f"[INFO] 认知文章已在队列中，跳过重复入队: review_id={review_id}")
        state["history"].append(
            {
                "at": utcnow_iso(),
                "date": today,
                "file": rel_path,
                "source_kind": source_kind,
                "feed_entry_id": feed_entry_id,
                "status": "duplicate",
                "review_id": review_id,
                "error": "",
            }
        )
        _save_cognitive_state(state)
        return

    raw_content = str(article.get("raw_content", "") or "").strip()
    if len(raw_content) > 24000:
        raw_content = raw_content[:24000]

    history_item = {
        "review_id": review_id,
        "published_at": utcnow_iso(),
        "title": article.get("title", ""),
        "summary": article.get("summary", ""),
        "link": source_url,
        "final_url": source_url,
        "source_name": source_name,
        "domain": normalize_domain(source_url) if source_url else "",
        "score": 0,
        "content_route": "cognition",
        "cognition_source_kind": source_kind,
        "cognition_feed_entry_id": feed_entry_id,
        "raw_content": raw_content,
    }
    apply_status_transition(
        history_item,
        STATUS_PENDING_REVIEW,
        actor="backend_worker",
        note="cognition_queued_no_score",
    )
    history.append(history_item)
    db["history"] = sorted(history, key=lambda x: x.get("processed_at", ""), reverse=True)[:500]
    save_json(config.DATABASE_FILE, db)

    try:
        send_dingtalk_alert(
            title=history_item["title"],
            summary=history_item["summary"],
            score=0,
            source_name=source_name,
            final_url=source_url,
            review_id=review_id,
            alert_type="pending_review",
            display_title=history_item["title"],
            display_summary=history_item["summary"],
        )
    except Exception as e:
        print(f"[WARN] 认知文章待确认钉钉提醒失败: {e}")

    if source_kind == "feed" and feed_entry_id:
        state["published_feed_entries"] = [*(state.get("published_feed_entries") or []), feed_entry_id]
    else:
        state["published_files"] = [*(state.get("published_files") or []), rel_path]
    state["history"].append(
        {
            "at": utcnow_iso(),
            "date": today,
            "file": rel_path,
            "source_kind": source_kind,
            "feed_entry_id": feed_entry_id,
            "status": "queued_pending_review",
            "review_id": review_id,
            "error": "",
        }
    )
    _save_cognitive_state(state)


def fetch_and_process() -> None:
    status = load_json(config.STATUS_FILE, {"is_running": False})
    if not status.get("is_running", False):
        return

    db = load_json(
        config.DATABASE_FILE,
        {
            "last_fetch_time": "1970-01-01T00:00:00+00:00",
            "last_fetch_attempt_time": "1970-01-01T00:00:00+00:00",
            "history": [],
        },
    )
    db["last_fetch_attempt_time"] = utcnow_iso()
    # Persist every poll attempt so the frontend can display real worker activity.
    save_json(config.DATABASE_FILE, db)
    last_fetch_dt = parse_date(db.get("last_fetch_time", "1970-01-01T00:00:00+00:00"))
    history = db.get("history", [])
    known_url_keys: set[str] = set()
    known_title_source_keys: set[str] = set()
    known_content_keys: set[str] = set()
    for item in history:
        url_key = item.get("dedup_url_key") or build_dedup_url_key(item.get("final_url") or item.get("link") or "")
        if url_key:
            known_url_keys.add(url_key)
        title_source_key = item.get("dedup_title_source_key") or build_dedup_title_source_key(
            item.get("title") or "", item.get("source_name") or ""
        )
        if title_source_key:
            known_title_source_keys.add(title_source_key)
        content_key = item.get("dedup_content_key") or ""
        if content_key:
            known_content_keys.add(content_key)

    session = build_http_session()
    ai = AIProcessor()
    publisher = WeChatPublisher()

    all_items = fetch_news_items(session)
    if not all_items:
        print("[INFO] 本轮未拿到可解析的 CryptoCompare 条目")
        return

    new_items = [item for item in all_items if item["published_at_dt"] > last_fetch_dt]
    if not new_items:
        print("[INFO] 无新文章，跳过本轮")
        return

    max_seen_dt = last_fetch_dt

    for item in new_items:
        published_dt = item["published_at_dt"]
        if published_dt > max_seen_dt:
            max_seen_dt = published_dt

        if not source_in_whitelist(item["source_name"]):
            print(f"[INFO] 来源白名单过滤跳过：{item['title']} - 来源：{item['source_name']}")
            continue

        try:
            final_url = resolve_final_url(session, item["link"])
        except Exception as e:
            print(f"[WARN] 跳转解析失败：{item['title']} => {e}")
            continue

        domain = normalize_domain(final_url)
        dedup_url_key = build_dedup_url_key(final_url or item["link"])
        dedup_title_source_key = build_dedup_title_source_key(item["title"], item["source_name"])
        if dedup_url_key and dedup_url_key in known_url_keys:
            print(f"[INFO] 重复文章跳过：{item['title']} - 来源：{item['source_name']}")
            continue
        if dedup_title_source_key and dedup_title_source_key in known_title_source_keys:
            print(f"[INFO] 标题疑似重复跳过：{item['title']} - 来源：{item['source_name']}")
            continue

        try:
            content = extract_content(domain, item["title"], item["summary"], final_url)
        except Exception as e:
            print(f"[WARN] 正文提取失败：{item['title']} - 来源：{item['source_name']} => {e}")
            continue

        if not content:
            print(f"[INFO] 正文为空跳过：{item['title']} - 来源：{item['source_name']}")
            continue
        dedup_content_key = build_dedup_content_key(content)
        if dedup_content_key and dedup_content_key in known_content_keys:
            print(f"[INFO] 正文指纹重复跳过：{item['title']} - 来源：{item['source_name']}")
            if dedup_url_key:
                known_url_keys.add(dedup_url_key)
            if dedup_title_source_key:
                known_title_source_keys.add(dedup_title_source_key)
            continue

        try:
            score = ai.score_article(item["title"], content)
        except Exception as e:
            print(f"[WARN] AI评分失败：{item['title']} - 来源：{item['source_name']} => {e}")
            continue

        print(f"[INFO] 发现新文章：{item['title']} - 来源：{item['source_name']} - 评分：{score}")

        status_text = STATUS_SKIPPED_LOW_SCORE
        draft_media_id = ""
        publish_id = ""
        generated_title = ""
        review_id = build_review_id({"final_url": final_url, "link": item["link"], "title": item["title"]})
        localized_title = ai.generate_chinese_title(
            item["title"],
            item["summary"],
            max_chars=int(getattr(config, "WECHAT_TITLE_MAX_CHARS", 20)),
        )
        localized_summary = ai.generate_chinese_summary(item["title"], item["summary"], max_chars=80)

        should_auto_publish = score > config.SCORE_THRESHOLD_AUTO
        if getattr(config, "AUTO_PUBLISH_WITHOUT_CONFIRM", False) and score > config.SCORE_THRESHOLD_REVIEW:
            should_auto_publish = True

        if should_auto_publish:
            print("[ACTION] 高分自动发布...")
            try:
                html = ai.rewrite_article(
                    title=item["title"],
                    summary=item["summary"],
                    source_url=final_url,
                    full_text=content,
                )
                generated_title = ai.extract_title_from_html(html, fallback=item["title"])
                if (not ai._is_mostly_chinese(generated_title)) or (len(generated_title.encode("utf-8")) > 64):
                    generated_title = ai.generate_chinese_title(
                        item["title"],
                        item["summary"],
                        max_chars=int(getattr(config, "WECHAT_TITLE_MAX_CHARS", 20)),
                    )
                generated_title = ensure_unique_wechat_title(
                    ai=ai,
                    db={"history": history},
                    review_id=review_id,
                    candidate_title=generated_title,
                    raw_title=str(item.get("title", "") or ""),
                    summary=str(item.get("summary", "") or ""),
                    max_chars=int(getattr(config, "WECHAT_TITLE_MAX_CHARS", 20)),
                )
                cover_subject = ai.extract_cover_subject(item["title"], item["summary"], content)
                cover_asset = ai.generate_cover_image(cover_subject)
                draft_media_id = publisher.upload_draft(
                    title=generated_title,
                    content_html=html,
                    digest=item["summary"] or item["title"],
                    source_url=final_url,
                    cover_image_url=str((cover_asset or {}).get("image_url", "") or ""),
                    cover_image_path=str((cover_asset or {}).get("image_path", "") or ""),
                )
                if getattr(config, "WECHAT_AUTO_PUBLISH", True):
                    try:
                        publish_id = publisher.publish_draft(draft_media_id)
                        status_text = STATUS_PUBLISHED_AUTO
                    except PermissionError:
                        publish_id = ""
                        status_text = STATUS_DRAFTED_AUTO
                else:
                    status_text = STATUS_DRAFTED_AUTO
                if score > config.SCORE_THRESHOLD_REVIEW:
                    send_dingtalk_alert(
                        item["title"],
                        item["summary"],
                        score,
                        item["source_name"],
                        final_url,
                        review_id,
                        alert_type="auto_published",
                        draft_media_id=draft_media_id,
                        publish_id=publish_id,
                        display_title=generated_title,
                        display_summary=_build_dingtalk_summary(html),
                    )
            except Exception as e:
                print(f"[WARN] 高分自动发布失败，转人工审核: {e}")
                status_text = STATUS_PENDING_REVIEW
                send_dingtalk_alert(
                    item["title"],
                    item["summary"],
                    score,
                    item["source_name"],
                    final_url,
                    review_id,
                    alert_type="auto_failed_needs_review",
                    display_title=localized_title,
                    display_summary=localized_summary,
                )
        elif score >= config.SCORE_THRESHOLD_REVIEW:
            print("[ACTION] 中分进入审核队列...")
            send_dingtalk_alert(
                item["title"],
                item["summary"],
                score,
                item["source_name"],
                final_url,
                review_id,
                alert_type="pending_review",
                display_title=localized_title,
                display_summary=localized_summary,
            )
            status_text = STATUS_PENDING_REVIEW
        else:
            print("[ACTION] 低分忽略")

        history_item = {
            "review_id": review_id,
            "published_at": item["published_at"],
            "title": item["title"],
            "summary": item["summary"],
            "link": item["link"],
            "final_url": final_url,
            "source_name": item["source_name"],
            "domain": domain,
            "dedup_url_key": dedup_url_key,
            "dedup_title_source_key": dedup_title_source_key,
            "dedup_content_key": dedup_content_key,
            "score": score,
            "draft_media_id": draft_media_id,
            "publish_id": publish_id,
            "wechat_title": generated_title if generated_title else "",
        }
        apply_status_transition(
            history_item,
            status_text,
            actor="backend_worker",
            note=f"initial_route:score={score}",
        )
        history.append(history_item)
        if dedup_url_key:
            known_url_keys.add(dedup_url_key)
        if dedup_title_source_key:
            known_title_source_keys.add(dedup_title_source_key)
        if dedup_content_key:
            known_content_keys.add(dedup_content_key)

    db["history"] = sorted(history, key=lambda x: x.get("processed_at", ""), reverse=True)[:500]
    db["last_fetch_time"] = max_seen_dt.isoformat()
    save_json(config.DATABASE_FILE, db)


def main() -> None:
    ensure_files()
    previous_running = None
    cycle = 0
    write_worker_heartbeat("starting")

    try:
        fetch_and_process()
    except Exception as e:
        print(f"[WARN] initial fetch failed => {e}")
        write_worker_heartbeat("error", error=str(e))
    try:
        status = load_json(config.STATUS_FILE, {"is_running": False})
        process_cognitive_schedule(bool(status.get("is_running", False)))
    except Exception as e:
        print(f"[WARN] initial cognitive schedule failed => {e}")

    while True:
        cycle += 1
        loop_start = time.time()
        status = load_json(config.STATUS_FILE, {"is_running": False})
        is_running = bool(status.get("is_running", False))

        if previous_running is False and is_running is True:
            print("[INFO] 检测到开关由 False -> True，立即执行回溯")
            try:
                fetch_and_process()
            except Exception as e:
                print(f"[WARN] rewind fetch failed => {e}")
            try:
                process_cognitive_schedule(is_running)
            except Exception as e:
                print(f"[WARN] rewind cognitive schedule failed => {e}")
        elif is_running:
            try:
                fetch_and_process()
            except Exception as e:
                print(f"[WARN] periodic fetch failed => {e}")
            try:
                process_cognitive_schedule(is_running)
            except Exception as e:
                print(f"[WARN] periodic cognitive schedule failed => {e}")

        previous_running = is_running
        write_worker_heartbeat(
            "running" if is_running else "idle",
            cycle=cycle,
            is_running=is_running,
            poll_interval_seconds=config.POLL_INTERVAL_SECONDS,
            loop_elapsed_seconds=round(time.time() - loop_start, 3),
        )
        time.sleep(config.POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
