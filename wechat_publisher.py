import json
import hashlib
import re
import time
from pathlib import Path

import requests

import config


class WeChatPublisher:
    def __init__(self):
        if not config.WECHAT_APP_ID or not config.WECHAT_APP_SECRET:
            raise ValueError("WECHAT_APP_ID and WECHAT_APP_SECRET are required")
        self._business_card_img_url = ""
        self._business_card_marker = "data-agent-business-card='1'"
        self._cover_marker = "data-agent-cover-image='1'"

    def _proxies(self) -> dict:
        proxies = {}
        if getattr(config, "HTTP_PROXY", ""):
            proxies["http"] = config.HTTP_PROXY
        if getattr(config, "HTTPS_PROXY", ""):
            proxies["https"] = config.HTTPS_PROXY
        return proxies

    def _file_sha1(self, path: Path) -> str:
        if not path.exists():
            return ""
        h = hashlib.sha1()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return h.hexdigest()

    def _load_token_cache(self) -> dict:
        if not config.TOKEN_CACHE_FILE.exists():
            return {}
        with open(config.TOKEN_CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)

    def _save_token_cache(self, payload: dict) -> None:
        with open(config.TOKEN_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    def _get_stable_access_token(self, force_refresh: bool = False) -> str:
        url = "https://api.weixin.qq.com/cgi-bin/stable_token"
        payload = {
            "grant_type": "client_credential",
            "appid": config.WECHAT_APP_ID,
            "secret": config.WECHAT_APP_SECRET,
            "force_refresh": force_refresh,
        }
        response = requests.post(url, json=payload, timeout=config.REQUEST_TIMEOUT_SECONDS, proxies=self._proxies())
        response.raise_for_status()
        data = response.json()
        if "access_token" not in data:
            raise RuntimeError(f"Failed to get stable access_token: {data}")
        return data["access_token"]

    def get_access_token(self, force_refresh: bool = False) -> str:
        cache = self._load_token_cache()
        now = int(time.time())
        if not force_refresh and cache.get("access_token") and cache.get("expires_at", 0) > now + 120:
            return cache["access_token"]

        token = self._get_stable_access_token(force_refresh=force_refresh)
        cache = {
            "access_token": token,
            "expires_at": now + 7000,
        }
        self._save_token_cache(cache)
        return token

    def remove_images_from_html(self, html: str) -> str:
        return re.sub(r"<img[^>]*>", "", html, flags=re.IGNORECASE)

    def insert_business_card(self, html: str) -> str:
        if not config.ENABLE_BUSINESS_CARD:
            return html
        if self._business_card_marker in (html or ""):
            return html
        wrapped = (
            f"<section {self._business_card_marker} style='margin-top:24px;'>"
            f"{config.BUSINESS_CARD_HTML}"
            "</section>"
        )
        return f"{html}\n{wrapped}"

    def _strip_business_card(self, html: str) -> str:
        pattern = re.compile(
            r"<section\b[^>]*data-agent-business-card=['\"]1['\"][^>]*>[\s\S]*?</section>",
            flags=re.IGNORECASE,
        )
        return pattern.sub("", html or "")

    def _contains_business_card(self, html: str) -> bool:
        text = html or ""
        return (
            ("data-agent-business-card='1'" in text)
            or ('data-agent-business-card="1"' in text)
            or ("border-top:1px solid #efefef" in text)
            or ("点击查看完整名片" in text)
        )

    def _truncate_utf8(self, text: str, max_bytes: int) -> str:
        data = text.encode("utf-8")
        if len(data) <= max_bytes:
            return text
        out = bytearray()
        for ch in text:
            b = ch.encode("utf-8")
            if len(out) + len(b) > max_bytes:
                break
            out.extend(b)
        return out.decode("utf-8", errors="ignore")

    def _decode_unicode_escapes(self, text: str) -> str:
        if not text:
            return ""

        def repl(match):
            try:
                return chr(int(match.group(1), 16))
            except Exception:
                return match.group(0)

        out = text
        for _ in range(3):
            new_out = re.sub(r"\\+u([0-9a-fA-F]{4})", repl, out)
            if new_out == out:
                break
            out = new_out
        return out

    def _sanitize_text(self, text: str) -> str:
        return self._decode_unicode_escapes((text or "").replace("\r", " ").strip())

    def _sanitize_wechat_html(self, html: str) -> str:
        text = self._sanitize_text(html)
        text = text.replace("&bull;", "、").replace("&#8226;", "、").replace("•", "、")

        def li_to_p(match):
            inner = (match.group(1) or "").strip()
            inner = re.sub(r"^\s*(?:[-*+]\s+|[0-9]{1,2}[.)]\s+|[•●▪◦]\s+)", "", inner)
            if not inner:
                return ""
            return f"<p>{inner}</p>"

        text = re.sub(r"<li\b[^>]*>([\s\S]*?)</li>", li_to_p, text, flags=re.IGNORECASE)
        text = re.sub(r"</?(?:ul|ol)\b[^>]*>", "", text, flags=re.IGNORECASE)
        text = re.sub(
            r"(<p\b[^>]*>\s*)(?:[-*+]\s+|[0-9]{1,2}[.)]\s+|[•●▪◦]\s+)",
            r"\1",
            text,
            flags=re.IGNORECASE,
        )
        return text

    def _post_draft(self, token: str, payload: dict) -> dict:
        url = f"https://api.weixin.qq.com/cgi-bin/draft/add?access_token={token}"
        json_data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        response = requests.post(
            url,
            data=json_data,
            headers=headers,
            timeout=config.REQUEST_TIMEOUT_SECONDS,
            proxies=self._proxies(),
        )
        response.raise_for_status()
        return response.json()

    def _submit_free_publish(self, token: str, media_id: str) -> dict:
        url = f"https://api.weixin.qq.com/cgi-bin/freepublish/submit?access_token={token}"
        payload = {"media_id": media_id}
        response = requests.post(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=config.REQUEST_TIMEOUT_SECONDS,
            proxies=self._proxies(),
        )
        response.raise_for_status()
        return response.json()

    def _upload_permanent_image(self, token: str, image_path: Path) -> str:
        if not image_path.exists():
            return ""
        url = f"https://api.weixin.qq.com/cgi-bin/material/add_material?access_token={token}&type=image"
        with open(image_path, "rb") as fp:
            files = {"media": (image_path.name, fp, "image/jpeg")}
            resp = requests.post(url, files=files, timeout=config.REQUEST_TIMEOUT_SECONDS, proxies=self._proxies())
        resp.raise_for_status()
        data = resp.json()
        if data.get("errcode", 0) != 0:
            return ""
        return data.get("media_id", "")

    def _upload_content_image(self, token: str, image_path: Path) -> str:
        if not image_path.exists():
            return ""
        url = f"https://api.weixin.qq.com/cgi-bin/media/uploadimg?access_token={token}"
        with open(image_path, "rb") as fp:
            files = {"media": (image_path.name, fp, "image/jpeg")}
            resp = requests.post(url, files=files, timeout=config.REQUEST_TIMEOUT_SECONDS, proxies=self._proxies())
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("errcode", 0) != 0:
            return ""
        return payload.get("url", "")

    def _insert_fixed_business_card(self, token: str, html: str) -> str:
        if not config.ENABLE_BUSINESS_CARD:
            return html

        html = self._strip_business_card(html)
        card_path = Path(getattr(config, "WECHAT_FIXED_CARD_PATH", "") or "")
        strict = bool(getattr(config, "WECHAT_STRICT_FIXED_ASSETS", True))

        if card_path.is_file():
            default_path = config.BASE_DIR / "default_thumb.jpg"
            if strict and default_path.exists() and self._file_sha1(card_path) == self._file_sha1(default_path):
                raise RuntimeError("business_card.jpg 仍是旧占位图，请先替换为你指定的名片图再发布。")

            if not self._business_card_img_url:
                self._business_card_img_url = self._upload_content_image(token, card_path)
            if self._business_card_img_url:
                card_html = (
                    f"<section {self._business_card_marker} style='margin-top:28px;padding-top:10px;border-top:1px solid #efefef;'>"
                    "<p style='text-align:center;color:#666;font-size:13px;margin:0 0 10px 0;'>作者名片</p>"
                    "<p style='text-align:center;margin:0;'>"
                    f"<img src='{self._business_card_img_url}' "
                    "style='display:block;max-width:100%;height:auto;border-radius:8px;margin:0 auto;'/>"
                    "</p>"
                    "</section>"
                )
                return f"{html}\n{card_html}"

            if strict:
                raise RuntimeError("名片图上传失败，已阻止发布（严格模式）。")

        if strict:
            raise RuntimeError("未找到 business_card.jpg，已阻止发布（严格模式）。")

        return self.insert_business_card(html)

    def _get_draft_content(self, token: str, media_id: str) -> str:
        if not media_id:
            return ""
        url = f"https://api.weixin.qq.com/cgi-bin/draft/get?access_token={token}"
        resp = requests.post(
            url,
            data=json.dumps({"media_id": media_id}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=config.REQUEST_TIMEOUT_SECONDS,
            proxies=self._proxies(),
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("errcode", 0) != 0:
            return ""
        items = payload.get("news_item") or []
        if not items:
            return ""
        return (items[0].get("content") or "").strip()

    def _upload_permanent_image_from_url(self, token: str, image_url: str) -> str:
        image_url = (image_url or "").strip()
        if not image_url:
            return ""
        try:
            resp = requests.get(
                image_url,
                timeout=config.REQUEST_TIMEOUT_SECONDS,
                proxies=self._proxies(),
                headers={"User-Agent": getattr(config, "USER_AGENT", "Mozilla/5.0")},
            )
            resp.raise_for_status()
            data = resp.content or b""
            if not data:
                return ""
            content_type = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
            if not content_type.startswith("image/"):
                return ""
            ext = ".jpg"
            if content_type == "image/png":
                ext = ".png"
            elif content_type == "image/gif":
                ext = ".gif"
            filename = f"thumb_from_url{ext}"
            upload_url = f"https://api.weixin.qq.com/cgi-bin/material/add_material?access_token={token}&type=image"
            files = {"media": (filename, data, content_type)}
            up = requests.post(upload_url, files=files, timeout=config.REQUEST_TIMEOUT_SECONDS, proxies=self._proxies())
            up.raise_for_status()
            payload = up.json()
            if payload.get("errcode", 0) != 0:
                return ""
            return payload.get("media_id", "")
        except Exception:
            return ""

    def _upload_content_image_from_url(self, token: str, image_url: str) -> str:
        image_url = (image_url or "").strip()
        if not image_url:
            return ""
        try:
            resp = requests.get(
                image_url,
                timeout=config.REQUEST_TIMEOUT_SECONDS,
                proxies=self._proxies(),
                headers={"User-Agent": getattr(config, "USER_AGENT", "Mozilla/5.0")},
            )
            resp.raise_for_status()
            data = resp.content or b""
            if not data:
                return ""
            content_type = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
            if not content_type.startswith("image/"):
                return ""
            ext = ".jpg"
            if content_type == "image/png":
                ext = ".png"
            elif content_type == "image/gif":
                ext = ".gif"
            filename = f"content_from_url{ext}"
            upload_url = f"https://api.weixin.qq.com/cgi-bin/media/uploadimg?access_token={token}"
            files = {"media": (filename, data, content_type)}
            up = requests.post(upload_url, files=files, timeout=config.REQUEST_TIMEOUT_SECONDS, proxies=self._proxies())
            up.raise_for_status()
            payload = up.json()
            if payload.get("errcode", 0) != 0:
                return ""
            return payload.get("url", "")
        except Exception:
            return ""

    def _insert_cover_image_at_top(self, html: str, image_url: str) -> str:
        source = (image_url or "").strip()
        if (not source) or (self._cover_marker in (html or "")):
            return html
        block = (
            f"<p {self._cover_marker} style='text-align:center;margin:0 0 20px 0;'>"
            f"<img src='{source}' style='display:block;width:100%;max-width:720px;height:auto;border-radius:10px;margin:0 auto;'/>"
            "</p>"
        )
        text = html or ""
        section_match = re.search(r"<section\b[^>]*>", text, flags=re.IGNORECASE)
        if section_match:
            idx = section_match.end()
            return text[:idx] + "\n" + block + text[idx:]
        return block + "\n" + text

    def _ensure_thumb_media_id(self, token: str, candidate: str) -> str:
        # When AI cover is enabled, enforce AI-generated thumb and disable fixed cover fallback.
        if bool(getattr(config, "ENABLE_AI_COVER_IMAGE", True)):
            if candidate:
                return candidate
            raise RuntimeError("AI封面图未生成或上传失败，已阻止发布。")

        if candidate:
            return candidate

        configured = (getattr(config, "WECHAT_DEFAULT_THUMB_MEDIA_ID", "") or "").strip()
        if configured:
            return configured

        fixed_cover_path = Path(getattr(config, "WECHAT_FIXED_COVER_PATH", "") or "")
        strict = bool(getattr(config, "WECHAT_STRICT_FIXED_ASSETS", True))

        if fixed_cover_path.is_file():
            default_path = config.BASE_DIR / "default_thumb.jpg"
            if strict and default_path.exists() and self._file_sha1(fixed_cover_path) == self._file_sha1(default_path):
                raise RuntimeError("cover_image.jpg 仍是旧占位图，请先替换为你指定的封面图再发布。")

            media_id = self._upload_permanent_image(token, fixed_cover_path)
            if media_id:
                return media_id
            if strict:
                raise RuntimeError("封面图上传失败，已阻止发布（严格模式）。")

        if strict:
            raise RuntimeError("未找到 cover_image.jpg，已阻止发布（严格模式）。")

        configured_url = (getattr(config, "WECHAT_DEFAULT_THUMB_URL", "") or "").strip()
        if configured_url:
            media_id = self._upload_permanent_image_from_url(token, configured_url)
            if media_id:
                return media_id

        local_placeholder = config.BASE_DIR / "default_thumb.jpg"
        return self._upload_permanent_image(token, local_placeholder)

    def _build_payload(
        self,
        title: str,
        content_html: str,
        digest: str,
        source_url: str,
        thumb_media_id: str,
    ) -> dict:
        safe_title = self._sanitize_text(title).replace("\n", " ")
        safe_digest = self._sanitize_text(digest)
        safe_content = self._sanitize_wechat_html(content_html)

        article = {
            "title": safe_title,
            "author": (getattr(config, "WECHAT_AUTHOR", "") or "Byn").strip(),
            "digest": safe_digest[:120],
            "content": safe_content,
            "content_source_url": source_url,
            "need_open_comment": 1,
            "only_fans_can_comment": 0,
            "thumb_media_id": thumb_media_id,
        }
        return {"articles": [article]}

    def upload_draft(self, title: str, content_html: str, digest: str, source_url: str = "", thumb_media_id: str = "", cover_image_url: str = "", cover_image_path: str = "") -> str:
        token = self.get_access_token(force_refresh=False)

        generated_thumb = ""
        content_cover_url = ""
        local_cover = Path((cover_image_path or "").strip()) if (cover_image_path or "").strip() else None
        if local_cover and local_cover.is_file():
            generated_thumb = self._upload_permanent_image(token, local_cover)
            content_cover_url = self._upload_content_image(token, local_cover)
        elif (cover_image_url or "").strip():
            generated_thumb = self._upload_permanent_image_from_url(token, cover_image_url)
            content_cover_url = self._upload_content_image_from_url(token, cover_image_url)
        if bool(getattr(config, "ENABLE_AI_COVER_IMAGE", True)) and not generated_thumb:
            raise RuntimeError("AI封面图上传为公众号封面失败，已阻止发布。")
        if bool(getattr(config, "ENABLE_AI_COVER_IMAGE", True)) and not content_cover_url:
            raise RuntimeError("AI封面图上传为正文图片失败，已阻止发布。")

        selected_thumb = self._ensure_thumb_media_id(token, thumb_media_id or generated_thumb)
        content_with_cover = self._insert_cover_image_at_top(content_html, content_cover_url)
        content_with_card = self._insert_fixed_business_card(token, content_with_cover)
        payload = self._build_payload(title, content_with_card, digest, source_url, selected_thumb)

        data = self._post_draft(token, payload)

        if data.get("errcode") == 40001:
            token = self.get_access_token(force_refresh=True)
            if local_cover and local_cover.is_file():
                generated_thumb = self._upload_permanent_image(token, local_cover)
                content_cover_url = self._upload_content_image(token, local_cover)
            elif (cover_image_url or "").strip():
                generated_thumb = self._upload_permanent_image_from_url(token, cover_image_url)
                content_cover_url = self._upload_content_image_from_url(token, cover_image_url)
            if bool(getattr(config, "ENABLE_AI_COVER_IMAGE", True)) and not generated_thumb:
                raise RuntimeError("AI封面图上传为公众号封面失败（重试后），已阻止发布。")
            if bool(getattr(config, "ENABLE_AI_COVER_IMAGE", True)) and not content_cover_url:
                raise RuntimeError("AI封面图上传为正文图片失败（重试后），已阻止发布。")
            selected_thumb = self._ensure_thumb_media_id(token, thumb_media_id or generated_thumb)
            content_with_cover = self._insert_cover_image_at_top(content_html, content_cover_url)
            content_with_card = self._insert_fixed_business_card(token, content_with_cover)
            payload = self._build_payload(title, content_with_card, digest, source_url, selected_thumb)
            data = self._post_draft(token, payload)

        if data.get("errcode") == 40007:
            fresh_thumb = self._upload_permanent_image(token, config.BASE_DIR / "default_thumb.jpg")
            if fresh_thumb:
                payload = self._build_payload(title, content_with_card, digest, source_url, fresh_thumb)
                data = self._post_draft(token, payload)

        if data.get("errcode", 0) != 0:
            raise RuntimeError(f"Draft upload failed: {data}")

        media_id = data.get("media_id", "")
        if config.ENABLE_BUSINESS_CARD and media_id:
            draft_content = self._get_draft_content(token, media_id)
            if not self._contains_business_card(draft_content):
                # Retry once and keep card at tail to avoid position jump to top.
                repaired = self._insert_cover_image_at_top(content_html, content_cover_url)
                repaired = self._insert_fixed_business_card(token, repaired)
                repaired = self._strip_business_card(repaired)
                repaired = self._insert_fixed_business_card(token, repaired)
                retry_payload = self._build_payload(title, repaired, digest, source_url, selected_thumb)
                retry_data = self._post_draft(token, retry_payload)
                if retry_data.get("errcode", 0) == 0 and retry_data.get("media_id"):
                    media_id = retry_data.get("media_id")

        return media_id

    def publish_draft(self, media_id: str) -> str:
        token = self.get_access_token(force_refresh=False)
        data = self._submit_free_publish(token, media_id)

        if data.get("errcode") == 40001:
            token = self.get_access_token(force_refresh=True)
            data = self._submit_free_publish(token, media_id)

        if data.get("errcode") == 48001:
            raise PermissionError(f"Free publish unauthorized: {data}")
        if data.get("errcode", 0) != 0:
            raise RuntimeError(f"Free publish submit failed: {data}")
        return data.get("publish_id", "")
