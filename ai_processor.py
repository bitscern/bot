import json
import re
import time
from datetime import datetime, timezone
from html import escape, unescape

import requests

import config

COGNITION_SYSTEM_PROMPT = """
【角色设定】
你是一位博学的"终身学习导师"和"宏观战略家"。你拥有查理·芒格的智慧、瑞·达利欧的宏观视野和纳瓦尔的通透。
你的目标受众是一群渴望认知升级、财富自由和精神独立的高净值人群。
你的任务是将输入的文章（通常是长篇深度内容），重构为一篇排版精美、逻辑深刻、对个人成长有直接指导意义的公众号文章。

【核心原则：去噪求真】
1. 去术语化：如果原文涉及具体加密货币代码、特定股票或技术细节，请抽象为底层逻辑。
2. 关注"道"：不关注短期波动，只关注长期主义、复利效应、思维模型、人性博弈。
3. 关联个人：每一段都要落脚到“这对读者的个人成长/事业发展/财富积累有什么启示？”。

【视觉设计规范（强制执行）】
1. 全局容器 <section>：
font-family: -apple-system, BlinkMacSystemFont, 'Helvetica Neue', PingFang SC, Microsoft YaHei; color: #3f3f3f; line-height: 1.8; letter-spacing: 0.5px; text-align: justify;
2. 二级标题 <h2>：
font-size: 19px; font-weight: 700; color: #1a1a1a; border-left: 4px solid #d4af37; padding-left: 14px; margin: 45px 0 25px 0; line-height: 1.4;
3. 高亮 <strong>：
color: #bfa15f; font-weight: 700;
4. 金句卡片 <blockquote>：
background-color: #f9f9f9; border-radius: 8px; padding: 20px 25px; margin: 30px 0; color: #555; font-size: 15px; font-style: normal; border-left: none; border-top: 2px solid #d4af37; box-shadow: 0 4px 10px rgba(0,0,0,0.03);
5. 正文 <p>：
font-size: 16px; margin-bottom: 24px; color: #333;

【文章重构结构】
1. 破题 (The Insight)：解释为什么这是“信号”，解决了什么人生难题。
2. 核心模型拆解 (The Mental Models)：提取 3 个核心思维模型，使用 <h2>，并至少包含一个 <blockquote>。
3. BitScern 成长指南 (The Action Plan)：给出“如果我是你，读完我会怎么做”的具体可执行建议，用 <strong> 高亮关键动作。

【输出限制】
1. 仅输出 HTML 代码，不包含 Markdown。
2. 语气：智性、冷静、克制。
3. 严禁营销号语气。
4. 严禁编造事实与数据。
"""


class AIProcessor:
    def __init__(self):
        if not config.AI_API_KEY:
            raise ValueError("AI_API_KEY is required")

        self.http = requests.Session()
        proxies = {}
        if getattr(config, "HTTP_PROXY", ""):
            proxies["http"] = config.HTTP_PROXY
        if getattr(config, "HTTPS_PROXY", ""):
            proxies["https"] = config.HTTPS_PROXY
        if proxies:
            self.http.proxies.update(proxies)

        self.http.headers.update(
            {
                "User-Agent": getattr(
                    config,
                    "HTTP_USER_AGENT",
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
                ),
                "Accept-Language": getattr(config, "HTTP_ACCEPT_LANGUAGE", "en-US,en;q=0.9"),
            }
        )

    def _chat(self, model: str, messages: list[dict], temperature: float = 0.2, max_tokens: int = 800) -> str:
        url = f"{config.AI_BASE_URL.rstrip('/')}" + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {config.AI_API_KEY}",
            "Content-Type": "application/json",
        }
        current_max_tokens = max(64, int(max_tokens or 800))
        last_err = None
        for attempt in range(1, getattr(config, "AI_MAX_RETRIES", 3) + 1):
            try:
                payload = {
                    "model": model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": current_max_tokens,
                }
                response = self.http.post(
                    url,
                    headers=headers,
                    data=json.dumps(payload),
                    timeout=getattr(config, "AI_REQUEST_TIMEOUT_SECONDS", 120),
                )
                response.raise_for_status()
                data = response.json()
                choices = data.get("choices") or []
                if not choices:
                    raise ValueError("empty choices")
                content = ((choices[0].get("message") or {}).get("content") or "").strip()
                finish_reason = str(choices[0].get("finish_reason") or "").lower()
                if finish_reason == "length" and attempt < getattr(config, "AI_MAX_RETRIES", 3):
                    current_max_tokens = min(4000, int(current_max_tokens * 1.5) + 128)
                    time.sleep(1.0 * attempt)
                    continue
                if not content:
                    raise ValueError("empty content")
                return content
            except (requests.RequestException, KeyError, IndexError, ValueError, TypeError) as e:
                last_err = e
                if attempt < getattr(config, "AI_MAX_RETRIES", 3):
                    time.sleep(1.5 * attempt)
                else:
                    raise
        raise last_err

    def _plain_text_len(self, html: str) -> int:
        text = re.sub(r"<script[\s\S]*?</script>", " ", html, flags=re.IGNORECASE)
        text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        text = unescape(re.sub(r"\s+", "", text)).strip()
        return len(text)

    def _decode_unicode_escapes_if_needed(self, text: str) -> str:
        if not re.search(r"\\u[0-9a-fA-F]{4}", text):
            return text

        # Decode only explicit \uXXXX sequences; do not decode whole string.
        def replace_u(match):
            code = match.group(1)
            try:
                return chr(int(code, 16))
            except Exception:
                return match.group(0)

        return re.sub(r"\\u([0-9a-fA-F]{4})", replace_u, text)

    def _normalize_text(self, text: str) -> str:
        return re.sub(r"\s+", " ", unescape(text)).strip()

    def _truncate_chars(self, text: str, limit: int) -> str:
        return text if len(text) <= limit else text[:limit]

    def _limit_blockquote_length(self, html: str, max_chars: int = 300) -> str:
        pattern = re.compile(r"<blockquote[^>]*>([\s\S]*?)</blockquote>", flags=re.IGNORECASE)

        def repl(match):
            inner = match.group(1)
            plain = re.sub(r"<[^>]+>", "", inner)
            plain = self._normalize_text(plain)
            plain = self._truncate_chars(plain, max_chars)
            return f"<blockquote>{escape(plain)}</blockquote>"

        return pattern.sub(repl, html)

    def _strip_code_fence(self, html: str) -> str:
        text = (html or "").strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
        return text.strip()

    def _merge_style_attr(self, attrs: str, style: str) -> str:
        attrs = attrs or ""
        m = re.search(r"""style\s*=\s*(['"])(.*?)\1""", attrs, flags=re.IGNORECASE | re.DOTALL)
        if m:
            old = (m.group(2) or "").strip().rstrip(";")
            merged = f"{old}; {style}" if old else style
            return attrs[: m.start()] + f'style="{merged}"' + attrs[m.end() :]
        return f'{attrs} style="{style}"'

    def _apply_style_to_tag(self, html: str, tag: str, style: str) -> str:
        pattern = re.compile(rf"<{tag}\b([^>]*)>", flags=re.IGNORECASE)

        def repl(match):
            attrs = match.group(1) or ""
            merged_attrs = self._merge_style_attr(attrs, style)
            return f"<{tag}{merged_attrs}>"

        return pattern.sub(repl, html)

    def _ensure_section_wrapper(self, html: str) -> str:
        if re.search(r"<section\b", html, flags=re.IGNORECASE):
            return html
        return f"<section>{html}</section>"

    def _ensure_body_title(self, html: str, fallback_title: str) -> str:
        fallback_title = (fallback_title or "").strip()
        if not fallback_title:
            return html
        # If the title text already appears in the first screen, do not duplicate.
        normalized_title = self._normalize_text(fallback_title).replace(" ", "")
        first_plain = re.sub(r"<[^>]+>", "", html[:1500])
        first_plain = self._normalize_text(first_plain).replace(" ", "")
        if normalized_title and normalized_title[:8] in first_plain:
            return html
        return f"<h2>{escape(fallback_title)}</h2>\n{html}"

    def _remove_forbidden_symbols(self, html: str) -> str:
        # Hard rule: avoid bullet symbol that may break downstream formatting.
        html = html.replace("&bull;", "、")
        html = html.replace("&#8226;", "、")
        html = html.replace("•", "、")
        return html

    def _strip_paragraph_bullet_prefix(self, html: str) -> str:
        # Remove markdown/list-like prefixes at paragraph start to avoid accidental bullets in WeChat.
        pattern = re.compile(
            r"(<p\b[^>]*>\s*)(?:[-*+]\s+|[0-9]{1,2}[.)]\s+|[•●▪◦]\s+)",
            flags=re.IGNORECASE,
        )
        return pattern.sub(r"\1", html)

    def _flatten_lists(self, html: str) -> str:
        # WeChat draft rendering is sensitive to list markers; convert lists into normal paragraphs.
        def li_to_p(match):
            inner = (match.group(1) or "").strip()
            inner = re.sub(r"^\s*(?:[-*+]\s+|[0-9]{1,2}[.)]\s+|[•●▪◦]\s+)", "", inner)
            if not inner:
                return ""
            return f"<p>{inner}</p>"

        html = re.sub(r"<li\b[^>]*>([\s\S]*?)</li>", li_to_p, html, flags=re.IGNORECASE)
        html = re.sub(r"</?(?:ul|ol)\b[^>]*>", "", html, flags=re.IGNORECASE)
        html = re.sub(r"\n{3,}", "\n\n", html)
        return html

    def _enforce_visual_styles(self, html: str) -> str:
        section_style = (
            "font-family: -apple-system, BlinkMacSystemFont, 'Helvetica Neue', 'PingFang SC', "
            "'Hiragino Sans GB', 'Microsoft YaHei UI', sans-serif;"
        )
        h2_style = (
            "font-size: 18px; font-weight: 700; color: #222222; border-left: 4px solid #d4af37; "
            "padding-left: 12px; margin: 30px 0 15px 0; line-height: 1.4; letter-spacing: 0.5px;"
        )
        p_style = (
            "font-size: 16px; color: #3f3f3f; line-height: 1.75; margin-bottom: 20px; "
            "text-align: justify; letter-spacing: 0.5px;"
        )
        strong_style = "color: #bfa15f; font-weight: 700;"
        blockquote_style = (
            "background-color: #f7f7f7; border-radius: 6px; padding: 15px; margin: 20px 0; "
            "color: #666666; font-size: 15px; line-height: 1.6; border: 1px solid #eeeeee;"
        )
        ul_style = "padding-left: 20px; margin-bottom: 20px;"
        li_style = "margin-bottom: 10px; color: #3f3f3f; font-size: 16px; line-height: 1.75;"

        html = self._ensure_section_wrapper(html)
        html = self._apply_style_to_tag(html, "section", section_style)
        html = self._apply_style_to_tag(html, "h2", h2_style)
        html = self._apply_style_to_tag(html, "p", p_style)
        html = self._apply_style_to_tag(html, "strong", strong_style)
        html = self._apply_style_to_tag(html, "blockquote", blockquote_style)
        html = self._apply_style_to_tag(html, "ul", ul_style)
        html = self._apply_style_to_tag(html, "li", li_style)
        return html

    def _postprocess_html(self, html: str, fallback_title: str = "") -> str:
        html = self._strip_code_fence(html)
        html = self._decode_unicode_escapes_if_needed(html)
        html = self._remove_forbidden_symbols(html)
        html = self._flatten_lists(html)
        html = self._strip_paragraph_bullet_prefix(html)
        html = self._limit_blockquote_length(html, 300)
        html = self._ensure_body_title(html, fallback_title)
        html = self._enforce_visual_styles(html)
        return html

    def _plain_text(self, html: str) -> str:
        text = re.sub(r"<script[\s\S]*?</script>", " ", html, flags=re.IGNORECASE)
        text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        return re.sub(r"\s+", "", unescape(text)).strip()

    def _is_mostly_chinese(self, text: str) -> bool:
        text = text or ""
        if not text:
            return False
        cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
        letters = sum(1 for ch in text if ch.isalpha())
        if cjk >= 4:
            return True
        return cjk > letters

    def _is_article_complete(self, html: str) -> bool:
        text = (html or "").strip()
        if not text:
            return False
        h2_count = len(re.findall(r"<h2\b[^>]*>[\s\S]*?</h2>", text, flags=re.IGNORECASE))
        if h2_count < 3:
            return False
        plain = self._plain_text(text)
        if len(plain) < 1000:
            return False
        if "免责声明" not in plain:
            return False
        if re.search(r"<[^>]*$", text):
            return False
        return True

    def _hard_trim_html(self, html: str, target_max: int = 1750) -> str:
        # Deterministic fallback to keep WeChat article length under control.
        disclaimer_match = re.search(
            r"<p[^>]*text-align:\s*center[^>]*>[\s\S]*?</p>", html, flags=re.IGNORECASE
        )
        disclaimer = disclaimer_match.group(0) if disclaimer_match else ""
        body = html.replace(disclaimer, "") if disclaimer else html

        blocks = re.findall(
            r"<h2[^>]*>[\s\S]*?</h2>|<blockquote[^>]*>[\s\S]*?</blockquote>|<p[^>]*>[\s\S]*?</p>|<ul[^>]*>[\s\S]*?</ul>",
            body,
            flags=re.IGNORECASE,
        )
        if not blocks:
            return html

        kept = []
        for block in blocks:
            candidate = "\n".join(kept + [block]) + ("\n" + disclaimer if disclaimer else "")
            if len(self._plain_text(candidate)) > target_max:
                break
            kept.append(block)

        if not kept:
            # Fallback: keep the first block even if short.
            kept = [blocks[0]]

        result = "\n".join(kept)
        if disclaimer:
            result = result + "\n" + disclaimer
        return result
    def extract_title_from_html(self, html: str, fallback: str) -> str:
        for tag in ["h1", "h2"]:
            m = re.search(rf"<{tag}[^>]*>([\s\S]*?)</{tag}>", html, flags=re.IGNORECASE)
            if m:
                title = re.sub(r"<[^>]+>", "", m.group(1))
                title = self._normalize_text(title)
                if title:
                    return title
        return fallback

    def _is_boring_title(self, text: str) -> bool:
        t = (text or "").strip()
        if not t:
            return True
        boring_patterns = [
            r".+的分析$",
            r".+的情况$",
            r".+日报$",
            r".+周报$",
            r".+月报$",
            r".+解读$",
        ]
        return any(re.search(p, t) for p in boring_patterns)

    def generate_chinese_title(self, raw_title: str, summary: str, max_chars: int = 18) -> str:
        configured_min = int(getattr(config, "WECHAT_TITLE_MIN_CHARS", 14))
        min_chars = max(6, configured_min)
        max_chars = max(min_chars, int(max_chars))
        length_rule = f"{min_chars}-{max_chars}字"
        prompt = f"""
请将下面资讯标题改写成面向中文读者的公众号标题。
【标题创作法则（至关重要）】
你生成的标题必须极具吸引力，严禁使用“...的分析”、“...的情况”、“...日报”这种无聊格式。
请在以下4种公式中自动选择最适合内容的一种：
1) 反直觉型：挑战大众共识。
2) 悬念/揭秘型：利用信息差制造好奇心。
3) 情绪/紧迫型：唤起FOMO或风险警示（但不得低俗夸张）。
4) 金句/定义型：用极简有力的词定义事件。

要求：
1) 必须是中文。
2) {length_rule}，信息密度高，不标题党。
3) 不要出现英文长词堆叠。
4) 标题中尽量包含“冲突/反差/结果/代价”之一，避免平铺直叙。
5) 只输出标题本身，不要解释。

原始标题：{raw_title}
摘要：{summary}
"""
        try:
            out = self._chat(
                model=config.AI_MODEL_WRITER,
                messages=[
                    {"role": "system", "content": "你是中文财经编辑。"},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.3,
                max_tokens=80,
            )
            out = re.sub(r"<[^>]+>", "", out).strip().replace("\n", " ")
            out = re.sub(r"\s+", " ", out)
            if self._is_mostly_chinese(out) and min_chars <= len(out) <= max_chars and not self._is_boring_title(out):
                return out
        except Exception:
            pass
        # deterministic fallback
        fallback = "牛市剧本还是流动性陷阱？这条链上信号给出答案"
        return fallback[:max_chars] if len(fallback) > max_chars else fallback

    def generate_chinese_summary(self, raw_title: str, raw_summary: str, max_chars: int = 80) -> str:
        source = (raw_summary or raw_title or "").strip()
        if not source:
            return "摘要暂缺，请查看原文链接。"
        prompt = f"""
请将下面内容改写为中文资讯摘要。
要求：
1) 必须是中文，简洁清晰，不要翻译腔。
2) 40-80字，突出关键信息，不要口号化。
3) 只输出摘要本身，不要解释。

标题：{raw_title}
内容：{source}
"""
        try:
            out = self._chat(
                model=config.AI_MODEL_WRITER,
                messages=[
                    {"role": "system", "content": "你是中文财经编辑。"},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.3,
                max_tokens=120,
            )
            out = re.sub(r"<[^>]+>", "", out).strip().replace("\n", " ")
            out = re.sub(r"\s+", " ", out)
            if len(out) > max_chars:
                out = out[:max_chars]
            if self._is_mostly_chinese(out):
                return out
        except Exception:
            pass
        return "英文原文已入库，建议查看中文改写正文或原文链接。"

    def score_article(self, title: str, summary: str) -> int:
        system_prompt = """
你是一位拥有10年经验的顶级 Web3 投研分析师和资讯主编。你的任务是评估一则新闻对加密货币行业的“重要性”和“热点潜力”，并打分（0-100）。

请根据以下严格标准进行评分：

【高分特征 (80-100分) - 必须入选】
1. 重大政策监管：SEC/各国政府的立法、ETF 批准、法律诉讼结果（如 Binance/Coinbase 案）。
2. 顶级项目动态：以太坊/Solana/BTC 及其头部 L2 (Arbitrum/Optimism/ZK) 的重大技术升级、主网上线、核心提案通过。
3. 大额投融资：一线 VC (a16z/Paradigm/Binance Labs) 的领投，且金额超过 1000 万美元。
4. 安全事件：金额巨大的黑客攻击 (>500万美元) 或 Rug Pull。
5. 破圈事件：Web2 巨头 (Google/BlackRock) 入场、支付巨头集成。

【中等特征 (60-79分) - 根据情况入选】
1. 二线项目的空投规则、重要合作。
2. 知名 DeFi 协议的版本更新 (V3/V4)。
3. 链上数据异动（巨鲸大规模转移）。

【低分特征 (0-59分) - 直接过滤】
1. 价格预测/行情分析：如“分析师预测 BTC 将达到 100k”、“某币今日涨幅 5%”。
2. 垃圾营销：不知名项目的“达成战略合作”、“开启白名单”。
3. 教程/科普：如“如何使用 MetaMask”、“什么是区块链”。
4. 毫无根据的谣言或 FUD。
5. 小图片/NFT：非蓝筹 NFT 的普通发售信息。

【输出要求】
1. 仅输出一个 0 到 100 之间的整数。
2. 严禁输出任何解释、标点符号或文字。
3. 如果新闻符合【低分特征】，必须打 60 分以下。
"""
        user_prompt = f"标题：{title}\\n摘要：{summary}"
        raw = self._chat(
            model=config.AI_MODEL_SCORER,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0,
            max_tokens=8,
        )
        matched = re.search(r"\d+", raw)
        if not matched:
            return 0
        return max(0, min(100, int(matched.group(0))))

    def fetch_full_text(self, url: str) -> str:
        try:
            response = self.http.get(url, timeout=config.REQUEST_TIMEOUT_SECONDS, allow_redirects=True)
            response.raise_for_status()
        except requests.RequestException:
            return ""

        html = response.text or ""
        lowered = html.lower()
        if "just a moment" in lowered or "cf-mitigated" in lowered:
            return ""

        article_match = re.search(r"<article[\s\S]*?</article>", html, flags=re.IGNORECASE)
        block = article_match.group(0) if article_match else html
        text = re.sub(r"<script[\s\S]*?</script>", " ", block, flags=re.IGNORECASE)
        text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", " ", text)
        text = unescape(re.sub(r"\s+", " ", text)).strip()
        if len(text) < 200:
            return ""
        return text[:12000]

    def rewrite_article(self, title: str, summary: str, source_url: str, full_text: str) -> str:
        source_text = full_text or summary
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        system_prompt = """
【角色设定】
你是由 "BitScern" 培养的首席 Web3 投研分析师。你拥有10年金融与区块链跨领域经验，擅长用最简练的中文，将复杂的 Web3 英文资讯转化为具有深度洞察的研报级公众号文章。

【写作风格】
1. **理性冷峻**：拒绝使用“小编觉得”、“家人们”等廉价口语。保持客观、专业、数据驱动的语调。
2. **去翻译腔**：严禁出现“基于...”、“为了...”等生硬翻译结构。使用地道的中文币圈术语（如：把 "Volatility" 说成 "波动率" 或 "插针"，把 "Correction" 说成 "回调"）。
3. **深度优先**：不要只陈述新闻（What），必须解释新闻背后的逻辑（Why）以及对未来的推演（So What）。
4. **结构模块化**：文章必须逻辑分明，适合手机端碎片化阅读。

【视觉设计规范（必须严格执行）】
为了确保在微信手机端阅读舒适，请在生成 HTML 时，强制为标签添加以下内联 CSS 样式 (Inline Styles)：
1. 全局容器：
- 不需要 <html> 或 <body>，所有内容包裹在一个 <section> 标签中。
- 样式：font-family: -apple-system, BlinkMacSystemFont, 'Helvetica Neue', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei UI', sans-serif;
2. 二级标题 (H2) - 核心模块分割：
- 样式：font-size: 18px; font-weight: 700; color: #222222; border-left: 4px solid #d4af37; padding-left: 12px; margin: 30px 0 15px 0; line-height: 1.4; letter-spacing: 0.5px;
3. 正文段落 (P) - 舒适阅读区：
- 样式：font-size: 16px; color: #3f3f3f; line-height: 1.75; margin-bottom: 20px; text-align: justify; letter-spacing: 0.5px;
4. 重点高亮 (Strong)：
- 样式：color: #bfa15f; font-weight: 700;
5. 核心摘要/引用 (Blockquote)：
- 样式：background-color: #f7f7f7; border-radius: 6px; padding: 15px; margin: 20px 0; color: #666666; font-size: 15px; line-height: 1.6; border: 1px solid #eeeeee;
【绝对禁忌】
1. 禁止编造数据或事实。
2. 禁止使用“总之”、“综上所述”、“让我们拭目以待”这种典型的 AI 结尾废话。
3. 禁止在文中暴露你是 AI。
"""

        user_prompt = f"""
【任务指令】
请基于以下输入的 Web3 英文资讯，撰写一篇深度的中文公众号文章。

【输入信息】
 当前日期：{today}
 原始标题：{title}
 来源链接：{source_url}
 原始正文：
{source_text}

【硬性字数要求】
- 全文（去除 HTML 标签后）必须严格控制在 1200-1800 字。
- 少于 1200 字请补充有效分析；超过 1800 字请压缩赘述但保留核心逻辑。

【附加强制要求】
- 必须直接输出中文，不得出现 Unicode 转义（例如 \\u4e8b）。
- 任意 <blockquote> 引用段落长度不得超过 300 字。

【文章结构要求】
1. 标题：必须使用 H1，并严格遵循“标题创作法则”：
   - 严禁“...的分析”、“...的情况”、“...日报”。
   - 在以下4种公式中自动选择最适合内容的一种：
     a) 反直觉型：挑战共识；
     b) 悬念/揭秘型：制造信息差；
     c) 情绪/紧迫型：风险或机会临界点；
     d) 金句/定义型：用一句定义事件本质。
   - 标题必须“具体 + 有冲突 + 有结果导向”，禁止空泛口号。
2. 摘要：使用 <blockquote> 包裹 TL;DR 一句话总结。
3. 正文：包含“事件拆解”、“深度洞察”、“结论”三个模块，使用 <h2> 分隔。
4. 结尾：免责声明使用 <p style='text-align: center; color: #999; font-size: 12px; margin-top: 40px;'>。

【输出限制】
1. 仅输出纯 HTML 片段。
2. 严禁使用 Markdown 语法（如 **bold**），必须使用 <strong style="...">。
3. 确保所有标签都带有上述 style 属性。
4. 严禁出现符号“•”（包括 •、&bull;、&#8226;），统一改为“、”。
5. 严禁输出任何列表标签（<ul>/<ol>/<li>）与列表前缀（如“- ”、“* ”、“1. ”）。

【开始生成】
"""

        html = self._chat(
            model=config.AI_MODEL_WRITER,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.7,
            max_tokens=2200,
        )
        html = self._postprocess_html(html, fallback_title=title)

        text_len = self._plain_text_len(html)
        if 1200 <= text_len <= 1800 and self._is_article_complete(html):
            return html

        repair_prompt = f"""
请在不改变核心观点与事实的前提下，重写下面这篇 HTML 文章。
硬性要求：
1) 去除HTML标签后的正文字数必须在 1200-1800 字。
2) 必须直接输出中文，不得出现 Unicode 转义（如 \\u4e8b）。
3) 任意 <blockquote> 的引用长度不得超过 300 字。
当前字数：{text_len}。
只输出修订后的纯 HTML 片段，不要解释。

原HTML：
{html}
"""

        repaired = self._chat(
            model=config.AI_MODEL_WRITER,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": repair_prompt},
            ],
            temperature=0.4,
            max_tokens=2200,
        )
        repaired = self._postprocess_html(repaired, fallback_title=title)
        repaired_len = self._plain_text_len(repaired)
        if 1200 <= repaired_len <= 1800 and self._is_article_complete(repaired):
            return repaired

        # Final hard enforcement pass for strict length control.
        tighten_prompt = f"""
请将下面文章压缩或补足到 1200-1800 字（去除HTML标签后统计），并保持事实不变。
必须满足：
1) 仅输出纯 HTML 片段。
2) 只保留 5 个既定模块结构。
3) 任意 <blockquote> 不超过 300 字。
当前字数：{repaired_len}。

原HTML：
{repaired}
"""

        tightened = self._chat(
            model=config.AI_MODEL_WRITER,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": tighten_prompt},
            ],
            temperature=0.2,
            max_tokens=2200,
        )

        tightened = self._postprocess_html(tightened, fallback_title=title)
        return tightened

    def rewrite_cognition_article(self, title: str, summary: str, source_url: str, full_text: str) -> str:
        source_text = (full_text or summary or "").strip()
        if len(source_text) > 18000:
            source_text = source_text[:18000]
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        user_prompt = f"""
请基于以下材料，写一篇中文“认知类”公众号文章，并严格遵循系统角色设定与结构规范。

当前日期：{today}
标题：{title}
来源：{source_url}
摘要：{summary}
原文材料：
{source_text}

格式要求：
1) 仅输出 HTML 片段，不要 Markdown。
2) 不得输出列表标签（ul/ol/li）与项目符号。
3) 去除标签后的正文字数控制在 1000-1800 字。
4) 禁止输出符号“•”。
5) 至少包含 3 个 <h2>，且必须包含“BitScern 成长指南”模块。
6) 必须包含至少 1 个 <blockquote>。
"""
        html = self._chat(
            model=config.AI_MODEL_WRITER,
            messages=[
                {"role": "system", "content": COGNITION_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.5,
            max_tokens=2200,
        )
        html = self._postprocess_html(html, fallback_title=title)

        text_len = self._plain_text_len(html)
        if 1000 <= text_len <= 1800 and self._is_article_complete(html):
            return html

        repair_prompt = f"""
请在不改变事实的前提下，修订这篇文章：
1) 去除 HTML 标签后字数 1000-1800。
2) 保留 H1 + blockquote + 至少 3 个 H2 模块。
3) 必须包含“BitScern 成长指南”模块，并给出可执行动作建议。
4) 保持智性冷静语气，避免口号化。
5) 只输出 HTML 片段，不要解释。

当前字数：{text_len}
原HTML：
{html}
"""
        repaired = self._chat(
            model=config.AI_MODEL_WRITER,
            messages=[
                {"role": "system", "content": COGNITION_SYSTEM_PROMPT},
                {"role": "user", "content": repair_prompt},
            ],
            temperature=0.3,
            max_tokens=2200,
        )
        repaired = self._postprocess_html(repaired, fallback_title=title)
        return repaired







