import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

import config
from article_state import STATUS_PENDING_REVIEW
from review_queue import build_review_id, load_db, publish_pending, reject_pending


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path: Path, default_value):
    if not path.exists():
        return default_value
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_json(path: Path, payload) -> None:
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


def run_script(script_name: str, timeout_seconds: int = 180) -> tuple[bool, str]:
    script_path = config.BASE_DIR / script_name
    if not script_path.exists():
        return False, f"Missing script: {script_name}"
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
        merged = (out + ("\n" + err if err else "")).strip()
        if proc.returncode == 0:
            return True, merged or "(no output)"
        return False, f"exit={proc.returncode}\n{merged}"
    except Exception as e:
        return False, str(e)


def short_text(text: str, limit: int = 90) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[:limit] + "..."


ensure_files()

st.set_page_config(page_title="Web3 Agent Console", layout="wide")
st.title("Web3 Agent Console")

status = load_json(config.STATUS_FILE, {"is_running": False, "updated_at": ""})
current_running = bool(status.get("is_running", False))

col_s1, col_s2, col_s3, col_s4 = st.columns([1.3, 1, 1, 1])
with col_s1:
    is_running = st.toggle("Backend Switch", value=current_running)
    if is_running != current_running:
        status["is_running"] = is_running
        status["updated_at"] = utcnow_iso()
        save_json(config.STATUS_FILE, status)
        st.success(f"Updated: {'Running' if is_running else 'Stopped'}")
with col_s2:
    if st.button("Refresh", use_container_width=True):
        st.rerun()
with col_s3:
    if st.button("Start Services", use_container_width=True):
        ok, msg = run_script("start_all.ps1", timeout_seconds=240)
        (st.success if ok else st.error)(msg)
with col_s4:
    if st.button("Stop Services", use_container_width=True):
        ok, msg = run_script("stop_all.ps1", timeout_seconds=120)
        (st.success if ok else st.error)(msg)

db = load_db()
history = db.get("history", [])
pending_items = [x for x in history if x.get("status") == STATUS_PENDING_REVIEW]

m1, m2, m3, m4 = st.columns(4)
m1.metric("Pending", len(pending_items))
m2.metric("Total Records", len(history))
m3.metric("Last Attempt (UTC)", str(db.get("last_fetch_attempt_time") or db.get("last_fetch_time") or "-")[:19])
m4.metric("Watermark (UTC)", str(db.get("last_fetch_time") or "-")[:19])

tab_pending, tab_history, tab_ops = st.tabs(["Pending", "History", "Quick Ops"])

with tab_pending:
    st.subheader("Pending Queue")
    route_opt = st.selectbox("Route", ["All", "News", "Cognition"], index=0)
    keyword = st.text_input("Keyword (title/source/summary)", "").strip().lower()
    source_values = sorted({str(x.get("source_name") or "") for x in pending_items if x.get("source_name")})
    source_selected = st.multiselect("Source Filter", source_values)

    rows = []
    for item in pending_items:
        route = str(item.get("content_route") or "news").lower()
        if route_opt == "News" and route != "news":
            continue
        if route_opt == "Cognition" and route != "cognition":
            continue
        source_name = str(item.get("source_name") or "")
        if source_selected and source_name not in source_selected:
            continue
        blob = " ".join([
            str(item.get("title") or ""),
            str(item.get("summary") or ""),
            source_name,
        ]).lower()
        if keyword and keyword not in blob:
            continue
        rows.append(item)

    rows.sort(key=lambda x: x.get("processed_at", ""), reverse=True)

    if not rows:
        st.info("No pending items under current filters.")
    else:
        ids = []
        for idx, item in enumerate(rows):
            review_id = item.get("review_id") or build_review_id(item)
            item["review_id"] = review_id
            ids.append(review_id)

            title = item.get("title", "(no title)")
            source_name = item.get("source_name") or "unknown"
            score = item.get("score", "-")
            route = item.get("content_route") or "news"

            with st.expander(f"{review_id} | {route} | score={score} | {short_text(title, 80)}"):
                st.write(f"**Source**: {source_name}")
                st.write(f"**Summary**: {item.get('summary') or '-'}")
                if item.get("final_url"):
                    st.write(f"[Original Link]({item.get('final_url')})")
                if route == "cognition":
                    st.caption(f"Raw content length: {len(str(item.get('raw_content') or ''))}")

                c1, c2 = st.columns(2)
                if c1.button("Publish", key=f"pub_{review_id}_{idx}", use_container_width=True):
                    with st.spinner("Publishing..."):
                        ok, message = publish_pending(review_id)
                    (st.success if ok else st.error)(message)
                    st.rerun()

                if c2.button("Reject", key=f"ign_{review_id}_{idx}", use_container_width=True):
                    ok, message = reject_pending(review_id)
                    (st.success if ok else st.error)(message)
                    st.rerun()

        st.markdown("---")
        st.caption("Batch Operations")
        bulk_ids = st.multiselect("Select Review IDs", ids)
        b1, b2 = st.columns(2)
        if b1.button("Batch Reject", disabled=not bulk_ids, use_container_width=True):
            ok_cnt, fail_cnt = 0, 0
            for rid in bulk_ids:
                ok, _ = reject_pending(rid)
                ok_cnt += 1 if ok else 0
                fail_cnt += 0 if ok else 1
            st.success(f"Batch reject done: success={ok_cnt}, fail={fail_cnt}")
            st.rerun()
        if b2.button("Batch Publish", disabled=not bulk_ids, use_container_width=True):
            ok_cnt, fail_cnt = 0, 0
            for rid in bulk_ids:
                ok, _ = publish_pending(rid)
                ok_cnt += 1 if ok else 0
                fail_cnt += 0 if ok else 1
            st.success(f"Batch publish done: success={ok_cnt}, fail={fail_cnt}")
            st.rerun()

with tab_history:
    st.subheader("History")
    status_values = sorted({str(x.get("status") or "") for x in history if x.get("status")})
    route_values = sorted({str(x.get("content_route") or "news") for x in history})
    selected_status = st.multiselect("Status Filter", status_values)
    selected_route = st.multiselect("Route Filter", route_values)
    h_keyword = st.text_input("History Keyword", "").strip().lower()
    limit = st.slider("Rows", min_value=20, max_value=500, value=200, step=20)

    filtered = []
    for x in history:
        if selected_status and str(x.get("status") or "") not in selected_status:
            continue
        if selected_route and str(x.get("content_route") or "news") not in selected_route:
            continue
        blob = " ".join([str(x.get("title") or ""), str(x.get("summary") or ""), str(x.get("source_name") or "")]).lower()
        if h_keyword and h_keyword not in blob:
            continue
        filtered.append(x)

    filtered.sort(key=lambda x: x.get("processed_at", ""), reverse=True)
    st.dataframe(filtered[:limit], use_container_width=True)

with tab_ops:
    st.subheader("Quick Ops")
    rid = st.text_input("Review ID", "").strip()
    c1, c2 = st.columns(2)
    if c1.button("Publish by ID", disabled=not rid, use_container_width=True):
        ok, message = publish_pending(rid)
        (st.success if ok else st.error)(message)
        st.rerun()
    if c2.button("Reject by ID", disabled=not rid, use_container_width=True):
        ok, message = reject_pending(rid)
        (st.success if ok else st.error)(message)
        st.rerun()

    st.markdown("---")
    if st.button("Show status_all.ps1 output", use_container_width=True):
        ok, msg = run_script("status_all.ps1", timeout_seconds=60)
        (st.success if ok else st.error)(msg)

    hb_path = config.BASE_DIR / ".run" / "worker_heartbeat.json"
    hb = load_json(hb_path, {})
    st.caption(f"heartbeat: {hb_path}")
    st.json(hb)
