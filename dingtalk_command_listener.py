import re
import json
import os
import socket
import threading
from pathlib import Path
from datetime import datetime, timezone
import time
import subprocess
from urllib.parse import urlparse

import dingtalk_stream


import config
from dingtalk_quick_actions import (
    load_last_pending_review_id,
    parse_card_action,
    save_conversation_context_from_message,
)
from review_queue import (
    enqueue_dingtalk_manual_article,
    find_item_by_review_id,
    format_pending_list,
    list_pending,
    load_db,
    publish_pending,
    reject_pending,
)

INSTANCE_TAG = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
FEATURE_TAG = "service_control_v2"
_CARD_CALLBACK_SEEN: dict[str, float] = {}


def _normalize_command(text: str) -> str:
    text = (text or "").strip()
    # Keep mention text; command matching is done by keyword search to avoid swallowing
    # cases like "@机器人发布ID" where no separator exists after mention.
    text = text.replace("\u3000", " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^[\\/]+", "", text).strip()
    return text


def _allowed_sender(staff_id: str) -> bool:
    raw = (getattr(config, "DINGTALK_COMMAND_ALLOWLIST", "") or "").strip()
    if not raw:
        return True
    allow = {x.strip() for x in raw.split(",") if x.strip()}
    return staff_id in allow


def _help_text() -> str:
    return (
        "【企业机器人】可用指令：\n"
        "1) 列表 [数量]\n"
        "2) 直接回复：发布（默认处理最近通知那篇）\n"
        "3) 发布<ID> / 发布 <ID> / 发送+<ID>\n"
        "4) 直接回复：忽略（默认处理最近通知那篇）\n"
        "5) 忽略+<ID>\n"
        "6) 一键启动 / 启动服务（启动全部进程）\n"
        "7) 一键停止 / 停止服务（停止全部进程）\n"
        "8) 服务状态\n"
        "9) 开启 / 启动（开启后端主开关）\n"
        "10) 关闭 / 停止（关闭后端主开关）\n"
        "11) 状态（查看后端主开关）\n"
        "12) 会话ID\n"
        "13) 版本\n"
        "14) 投稿：@机器人 投稿 <文章链接>\n"
        "15) 投稿：@机器人 投稿\\n标题：...\\n摘要：...\\n正文：...\n"
        "16) 帮助"
    )


def _extract_id(command: str, action: str) -> str:
    # Support:
    # - "发送+ab12cd34"
    # - "发布 ab12cd34"
    # - "忽略:ab12cd34"
    # - "发布ab12cd34"
    # - "@机器人 发布ab12cd34"
    m = re.search(rf"{action}(?:\s*[\+:：]\s*|\s+)?([0-9a-zA-Z_-]{{4,64}})", command)
    return (m.group(1) if m else "").strip()


def _compact_command(command: str) -> str:
    text = (command or "").lower()
    text = re.sub(r"\s+", "", text)
    # Remove invisible/control/punctuation noise to improve command matching from mobile clients.
    text = re.sub(r"[^\w\u4e00-\u9fff]+", "", text)
    return text


def _resolve_review_id_from_command(command: str, action: str) -> str:
    review_id = _extract_id(command, action)
    if review_id:
        return review_id
    hinted = load_last_pending_review_id()
    if hinted:
        return hinted
    latest = list_pending(limit=1)
    if not latest:
        return ""
    return str(latest[0].get("review_id", "")).strip()


def _is_publish_in_progress_message(message: str) -> bool:
    text = str(message or "").lower()
    return ("item is publishing" in text) or ("being published" in text)


def _is_already_processed_message(message: str) -> bool:
    return str(message or "").strip().lower().startswith("already processed:")


def _remember_card_callback(out_track_id: str, ttl_seconds: int = 120) -> bool:
    key = str(out_track_id or "").strip()
    if not key:
        return False
    now = time.time()
    stale_keys = [k for k, ts in _CARD_CALLBACK_SEEN.items() if now - ts > ttl_seconds]
    for k in stale_keys:
        _CARD_CALLBACK_SEEN.pop(k, None)
    if key in _CARD_CALLBACK_SEEN:
        return True
    _CARD_CALLBACK_SEEN[key] = now
    return False


def _is_dingtalk_submission_command(command: str, compact: str) -> bool:
    text = str(command or "")
    c = str(compact or "")
    if ("投稿" in text) or ("改写投稿" in text) or ("发文投稿" in text) or ("生成文章" in text) or ("改写文章" in text):
        return True
    if c.startswith("投稿") or c.startswith("改写投稿") or c.startswith("发文投稿"):
        return True
    return False


def _process_dingtalk_submission_and_publish(handler: "CommandHandler", incoming, review_id: str) -> None:
    try:
        ok, message = publish_pending(review_id)
    except Exception as e:
        ok = False
        message = f"发布异常: {e}"

    if ok:
        handler.reply_text(f"投稿处理完成，发布成功：{message}\nreview_id={review_id}", incoming)
    else:
        handler.reply_text(f"投稿处理失败：{message}\nreview_id={review_id}", incoming)



def _build_alert_payload_from_item(item: dict, review_id: str) -> dict:
    return {
        "title": str(item.get("title", "") or ""),
        "summary": str(item.get("summary", "") or ""),
        "score": int(item.get("score", 0) or 0),
        "source_name": str(item.get("source_name", "") or ""),
        "final_url": str(item.get("final_url", "") or item.get("link", "") or ""),
        "review_id": review_id,
        "display_title": str(item.get("title", "") or "待处理文章"),
    }


def _process_publish_card_action(review_id: str) -> None:
    base_item = find_item_by_review_id(load_db(), review_id) or {}
    try:
        from backend_worker import send_dingtalk_alert

        send_dingtalk_alert(
            **_build_alert_payload_from_item(base_item, review_id),
            alert_type="system_processing",
            display_summary="已收到发布指令，开始处理。",
        )
    except Exception as e:
        print(f"[WARN] 发送处理中通知失败(review_id={review_id}): {e}", flush=True)

    try:
        ok, message = publish_pending(review_id)
    except Exception as e:
        ok = False
        message = f"publish_pending exception: {e}"
        print(f"[WARN] publish action exception(review_id={review_id}): {message}", flush=True)

    if ok and (not _is_already_processed_message(message)):
        # Fresh successful publish is already notified in review_queue.publish_pending.
        return

    try:
        from backend_worker import send_dingtalk_alert

        item = find_item_by_review_id(load_db(), review_id) or base_item or {}
        payload = _build_alert_payload_from_item(item, review_id)
        if _is_publish_in_progress_message(message):
            send_dingtalk_alert(
                **payload,
                alert_type="system_processing",
                display_summary="正在发布处理中，请勿重复点击。",
            )
            return

        if _is_already_processed_message(message):
            send_dingtalk_alert(
                **payload,
                alert_type="manual_published",
                draft_media_id=str(item.get("draft_media_id", "") or ""),
                publish_id=str(item.get("publish_id", "") or ""),
                display_summary="该文章已处理完成。",
            )
            return

        send_dingtalk_alert(
            **payload,
            alert_type="manual_publish_failed",
            display_summary=str(message or "发布失败"),
        )
    except Exception as e:
        print(f"[WARN] 发送发布结果通知失败(review_id={review_id}): {e}", flush=True)
def _load_status() -> dict:
    default = {"is_running": False, "updated_at": datetime.now(timezone.utc).isoformat()}
    try:
        if not config.STATUS_FILE.exists():
            return default
        with open(config.STATUS_FILE, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def _set_running_flag(is_running: bool) -> dict:
    status = _load_status()
    status["is_running"] = bool(is_running)
    status["updated_at"] = datetime.now(timezone.utc).isoformat()
    with open(config.STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=2)
    return status


def _run_local_script(script_name: str, timeout_seconds: int = 180) -> tuple[bool, str]:
    script_path = config.BASE_DIR / script_name
    if not script_path.exists():
        return False, f"{script_name} 不存在"
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
            ],
            cwd=str(config.BASE_DIR),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            encoding="utf-8",
            errors="replace",
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        lines = [x for x in (out + ("\n" + err if err else "")).splitlines() if x.strip()]
        tail = "\n".join(lines[-8:]) if lines else "(无输出)"
        if proc.returncode == 0:
            return True, tail
        return False, f"exit={proc.returncode}\n{tail}"
    except subprocess.TimeoutExpired:
        return False, f"{script_name} 执行超时（>{timeout_seconds}s）"
    except Exception as e:
        return False, f"{script_name} 执行异常：{e}"


def _tail_text_file(path: Path, max_lines: int = 4, max_chars: int = 280) -> str:
    if not path.exists():
        return "(日志文件不存在)"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = [x for x in text.splitlines() if x.strip()]
        if not lines:
            return "(日志为空)"
        tail = "\n".join(lines[-max_lines:])
        if len(tail) > max_chars:
            tail = tail[-max_chars:]
        return tail
    except Exception as e:
        return f"(读取日志失败: {e})"


def _is_local_proxy_reachable(proxy_url: str) -> bool:
    value = str(proxy_url or "").strip()
    if not value:
        return True
    try:
        parsed = urlparse(value if "://" in value else f"http://{value}")
        host = (parsed.hostname or "").strip().lower()
        port = parsed.port
        if host not in {"127.0.0.1", "localhost", "::1"} or not port:
            return True
        with socket.create_connection((host, int(port)), timeout=0.8):
            return True
    except Exception:
        return False
    return True

def _prepare_dingtalk_network_env() -> None:
    proxy_keys = ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]
    local_proxy_values = [os.environ.get(k, "").strip() for k in proxy_keys if os.environ.get(k, "").strip()]
    has_broken_local_proxy = any(not _is_local_proxy_reachable(v) for v in local_proxy_values)
    if not has_broken_local_proxy:
        return
    for key in proxy_keys:
        os.environ.pop(key, None)
    no_proxy_hosts = "api.dingtalk.com,wss-open-connection-union.dingtalk.com"
    existing_no_proxy = os.environ.get("NO_PROXY", "").strip()
    merged_no_proxy = ",".join(x for x in [existing_no_proxy, no_proxy_hosts] if x)
    os.environ["NO_PROXY"] = merged_no_proxy
    os.environ["no_proxy"] = merged_no_proxy
    print("[WARN] Local proxy is unreachable. Disabled proxy for DingTalk stream connection.", flush=True)

def _worker_runtime_summary() -> str:
    hb_path = config.BASE_DIR / ".run" / "worker_heartbeat.json"
    out_path = config.BASE_DIR / "worker.out.log"
    err_path = config.BASE_DIR / "worker.err.log"

    hb_line = "heartbeat: (missing)"
    if hb_path.exists():
        try:
            hb = json.loads(hb_path.read_text(encoding="utf-8", errors="replace"))
            hb_line = (
                "heartbeat: "
                f"state={hb.get('state', '')}, "
                f"updated_at={hb.get('updated_at', '')}, "
                f"pid={hb.get('pid', '')}"
            )
        except Exception as e:
            hb_line = f"heartbeat: (parse failed: {e})"

    out_tail = _tail_text_file(out_path, max_lines=3, max_chars=220)
    err_tail = _tail_text_file(err_path, max_lines=2, max_chars=180)
    return (
        f"{hb_line}\n"
        f"worker.out.tail:\n{out_tail}\n"
        f"worker.err.tail:\n{err_tail}"
    )


class CommandHandler(dingtalk_stream.ChatbotHandler):
    async def process(self, callback: dingtalk_stream.CallbackMessage):
        raw_preview = str(callback.data or "")
        if len(raw_preview) > 600:
            raw_preview = raw_preview[:600] + "...(truncated)"
        print(f"[CMD_RAW] {raw_preview}", flush=True)
        incoming = dingtalk_stream.ChatbotMessage.from_dict(callback.data or {})
        text = incoming.text.content if incoming and incoming.text else ""
        command = _normalize_command(text)
        compact = _compact_command(command)
        staff_id = incoming.sender_staff_id or ""
        print(
            f"[CMD] staff={staff_id} conv_type={getattr(incoming, 'conversation_type', '')} "
            f"conv_id={getattr(incoming, 'conversation_id', '')} text={text!r} normalized={command!r} compact={compact!r}",
            flush=True,
        )
        print(f"[CMD_COMPACT] {compact!r}", flush=True)
        save_conversation_context_from_message(incoming)

        if not _allowed_sender(staff_id):
            self.reply_text("你没有权限执行该指令。", incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if not command:
            self.reply_text(_help_text(), incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if ("帮助" in compact) or ("help" in compact):
            self.reply_text(_help_text(), incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if ("版本" in compact) or ("version" in compact):
            app_key = (getattr(config, "DINGTALK_STREAM_APP_KEY", "") or "").strip()
            key_tail = app_key[-6:] if len(app_key) >= 6 else app_key
            self.reply_text(f"企业机器人实例: {INSTANCE_TAG}\napp_key尾号: {key_tail}", incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if ("会话id" in compact) or compact == "会话" or ("sessionid" in compact) or compact == "session":
            cid = str(getattr(incoming, "conversation_id", "") or "").strip()
            ctype = str(getattr(incoming, "conversation_type", "") or "").strip()
            if ctype != "2":
                self.reply_text("当前不是群会话，无法用于群按钮通知。", incoming)
                return dingtalk_stream.AckMessage.STATUS_OK, "ok"
            self.reply_text(f"当前群会话ID：{cid}", incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if "列表" in compact:
            m = re.search(r"\d+", command)
            limit = int(m.group(0)) if m else 10
            limit = max(1, min(20, limit))
            self.reply_text(format_pending_list(limit=limit), incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if _is_dingtalk_submission_command(command, compact):
            ok, message, review_id = enqueue_dingtalk_manual_article(command_text=command, sender_staff_id=staff_id)
            if not ok:
                self.reply_text(
                    "投稿指令解析失败。请使用以下任一格式：\n"
                    "1) 投稿 https://文章链接\n"
                    "2) 投稿\\n标题：...\\n摘要：...\\n正文：...\n"
                    f"错误信息：{message}",
                    incoming,
                )
                return dingtalk_stream.AckMessage.STATUS_OK, "ok"

            self.reply_text(f"已收到投稿，正在处理并发布，请稍候。\nreview_id={review_id}", incoming)
            threading.Thread(
                target=_process_dingtalk_submission_and_publish,
                args=(self, incoming, review_id),
                daemon=True,
                name=f"ding_submit_{review_id}",
            ).start()
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if (
            ("一键启动" in compact)
            or ("一键啟動" in compact)
            or ("启动服务" in compact)
            or ("啟動服務" in compact)
            or ("全启动" in compact)
            or ("全啟動" in compact)
            or ("startall" in compact)
            or ("start_all" in compact)
            or (("一键" in compact) and (("启动" in compact) or ("啟動" in compact)))
            or (("一鍵" in compact) and (("启动" in compact) or ("啟動" in compact)))
            or (("启动" in compact) and (("一键" in compact) or ("服务" in compact) or ("全部" in compact)))
            or (("啟動" in compact) and (("一鍵" in compact) or ("服務" in compact) or ("全部" in compact)))
        ):
            print(f"[CMD_MATCH] service_start compact={compact!r}", flush=True)
            self.reply_text("已收到一键启动指令，正在执行...", incoming)
            ok, msg = _run_local_script("start_all.ps1", timeout_seconds=240)
            runtime = _worker_runtime_summary()
            if ok:
                self.reply_text("一键启动执行完成：\n" + msg + "\n\n后端运行信息：\n" + runtime, incoming)
            else:
                self.reply_text("一键启动失败：\n" + msg + "\n\n后端运行信息：\n" + runtime, incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if (
            ("一键停止" in compact)
            or ("一键停止" in compact)
            or ("停止服务" in compact)
            or ("停止服務" in compact)
            or ("全停止" in compact)
            or ("stopall" in compact)
            or ("stop_all" in compact)
            or (("一键" in compact) and ("停止" in compact))
            or (("一鍵" in compact) and ("停止" in compact))
            or (("停止" in compact) and (("一键" in compact) or ("服务" in compact) or ("全部" in compact)))
            or (("停止" in compact) and (("一鍵" in compact) or ("服務" in compact) or ("全部" in compact)))
        ):
            print(f"[CMD_MATCH] service_stop compact={compact!r}", flush=True)
            self.reply_text("已收到一键停止指令，正在执行...", incoming)
            ok, msg = _run_local_script("stop_all.ps1", timeout_seconds=120)
            if ok:
                self.reply_text("一键停止执行完成：\n" + msg, incoming)
            else:
                self.reply_text("一键停止失败：\n" + msg, incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if ("服务状态" in compact) or ("服務狀態" in compact) or ("statusall" in compact) or ("status_all" in compact):
            print(f"[CMD_MATCH] service_status compact={compact!r}", flush=True)
            ok, msg = _run_local_script("status_all.ps1", timeout_seconds=60)
            runtime = _worker_runtime_summary()
            if ok:
                self.reply_text("服务状态：\n" + msg + "\n\n后端运行信息：\n" + runtime, incoming)
            else:
                self.reply_text("服务状态检查失败：\n" + msg + "\n\n后端运行信息：\n" + runtime, incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if ("状态" in compact) or ("status" in compact):
            status = _load_status()
            running = bool(status.get("is_running", False))
            updated_at = str(status.get("updated_at", "") or "")
            self.reply_text(f"后端主开关：{'运行中' if running else '已停止'}\n更新时间(UTC)：{updated_at}", incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if ("开启" in compact) or ("启动" in compact) or compact == "开":
            status = _set_running_flag(True)
            self.reply_text(
                f"已开启后端主开关。\n当前状态：运行中\n更新时间(UTC)：{status.get('updated_at', '')}",
                incoming,
            )
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if ("关闭" in compact) or ("停止" in compact) or compact == "关":
            status = _set_running_flag(False)
            self.reply_text(
                f"已关闭后端主开关。\n当前状态：已停止\n更新时间(UTC)：{status.get('updated_at', '')}",
                incoming,
            )
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if ("发布" in compact) or ("发送" in compact) or (compact == "发"):
            review_id = _resolve_review_id_from_command(command, "发布") or _resolve_review_id_from_command(
                command, "发送"
            )
            if not review_id:
                self.reply_text("当前没有可发布的待审核文章。", incoming)
                return dingtalk_stream.AckMessage.STATUS_OK, "ok"
            self.reply_text(f"已收到发布指令，开始处理：{review_id}", incoming)
            try:
                ok, message = publish_pending(review_id)
                if not ok:
                    if _is_publish_in_progress_message(message):
                        self.reply_text(f"该文章正在发布中，请勿重复点击：{review_id}", incoming)
                    elif _is_already_processed_message(message):
                        self.reply_text(f"该文章已处理完成：{message}", incoming)
                    else:
                        self.reply_text(f"发布失败：{message}", incoming)
            except Exception as e:
                self.reply_text(f"发布失败：{e}", incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if "忽略" in compact:
            review_id = _resolve_review_id_from_command(command, "忽略")
            if not review_id:
                self.reply_text("当前没有可忽略的待审核文章。", incoming)
                return dingtalk_stream.AckMessage.STATUS_OK, "ok"
            ok, message = reject_pending(review_id)
            self.reply_text(message, incoming)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        cid = str(getattr(incoming, "conversation_id", "") or "").strip()
        ctype = str(getattr(incoming, "conversation_type", "") or "").strip()
        extra = ""
        if ctype == "2" and cid:
            extra = f"\n当前群会话ID：{cid}"
        self.reply_text(f"未识别指令（归一化: {compact}）。发送“帮助”查看命令。", incoming)
        return dingtalk_stream.AckMessage.STATUS_OK, "ok"


class CardActionHandler(dingtalk_stream.CallbackHandler):
    async def process(self, callback: dingtalk_stream.CallbackMessage):
        raw_preview = str(callback.data or "")
        if len(raw_preview) > 600:
            raw_preview = raw_preview[:600] + "...(truncated)"
        print(f"[CARD_RAW] {raw_preview}", flush=True)
        out_track_id = str((callback.data or {}).get("outTrackId", "") or "").strip()
        if _remember_card_callback(out_track_id):
            print(f"[CARD_DUPLICATE] ignore outTrackId={out_track_id}", flush=True)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"
        incoming = dingtalk_stream.CardCallbackMessage.from_dict(callback.data or {})
        # Different DingTalk card callback payloads may place action data either
        # in `content` or directly in the raw callback body.
        action, review_id = parse_card_action(getattr(incoming, "content", {}) or {})
        if not action or not review_id:
            action, review_id = parse_card_action(callback.data or {})
        print(f"[CARD_ACTION] action={action!r} review_id={review_id!r}", flush=True)
        if not action or not review_id:
            print(f"[WARN] 未识别卡片动作回调: {callback.data}")
            return dingtalk_stream.AckMessage.STATUS_OK, "未识别按钮动作"

        if action == "publish":
            threading.Thread(
                target=_process_publish_card_action,
                args=(review_id,),
                daemon=True,
                name=f"ding_publish_{review_id}",
            ).start()
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        if action == "reject":
            item = find_item_by_review_id(load_db(), review_id) or {}
            ok, message = reject_pending(review_id)
            try:
                from backend_worker import send_dingtalk_alert

                send_dingtalk_alert(
                    title=str(item.get("title", "") or ""),
                    summary=str(item.get("summary", "") or ""),
                    score=int(item.get("score", 0) or 0),
                    source_name=str(item.get("source_name", "") or ""),
                    final_url=str(item.get("final_url", "") or item.get("link", "") or ""),
                    review_id=review_id,
                    alert_type="manual_rejected" if ok else "manual_reject_failed",
                    display_title=str(item.get("title", "") or "待处理文章"),
                    display_summary=str(message or ""),
                )
            except Exception as e:
                print(f"[WARN] 发送忽略结果通知失败(review_id={review_id}): {e}", flush=True)
            return dingtalk_stream.AckMessage.STATUS_OK, "ok"

        return dingtalk_stream.AckMessage.STATUS_OK, "未识别按钮动作"


def main() -> None:
    app_key = (config.DINGTALK_STREAM_APP_KEY or "").strip()
    app_secret = (config.DINGTALK_STREAM_APP_SECRET or "").strip()
    if not app_key or not app_secret:
        raise RuntimeError("DINGTALK_STREAM_APP_KEY / DINGTALK_STREAM_APP_SECRET 未配置")
    _prepare_dingtalk_network_env()
    retry = 0
    while True:
        try:
            credential = dingtalk_stream.Credential(app_key, app_secret)
            client = dingtalk_stream.DingTalkStreamClient(credential)
            client.register_callback_handler(dingtalk_stream.ChatbotMessage.TOPIC, CommandHandler())
            client.register_callback_handler(dingtalk_stream.Card_Callback_Router_Topic, CardActionHandler())
            print(
                f"[INFO] DingTalk command listener started. instance={INSTANCE_TAG} feature={FEATURE_TAG} app_key_tail={app_key[-6:]}",
                flush=True,
            )
            client.start_forever()
            retry += 1
            sleep_seconds = min(30, 2 + retry * 2)
            print(f"[WARN] listener exited unexpectedly, restart in {sleep_seconds}s", flush=True)
            time.sleep(sleep_seconds)
        except KeyboardInterrupt:
            print("[INFO] listener stopped by keyboard interrupt", flush=True)
            break
        except Exception as e:
            retry += 1
            sleep_seconds = min(30, 2 + retry * 2)
            print(f"[WARN] listener crashed: {e}; restart in {sleep_seconds}s", flush=True)
            time.sleep(sleep_seconds)


if __name__ == "__main__":
    main()



