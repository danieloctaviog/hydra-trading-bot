"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Sentiment Analysis Engine                                          ║
║  Multi-source sentiment: News, Social Media, LLM Analysis, Insider Data    ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import re
import json
import time
import logging
import hashlib
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from enum import Enum
import math

logger = logging.getLogger("hydra.sentiment")


@dataclass
class SentimentDataPoint:
    """A single piece of sentiment data."""
    source: str              # 'news', 'reddit', 'twitter', 'insider', 'llm'
    provider: str            # e.g., 'reuters', 'wsb', 'finviz'
    text: str                # The content analyzed
    raw_score: float         # -1 to +1
    confidence: float        # 0 to 1
    timestamp: datetime
    url: Optional[str] = None
    keywords: List[str] = field(default_factory=list)
    catalyst_type: Optional[str] = None  # e.g., 'earnings', 'FDA', 'upgrade'
    impact_magnitude: float = 0.5        # 0 to 1, how impactful


@dataclass
class SentimentResult:
    """Aggregated sentiment analysis for a single asset."""
    symbol: str
    timestamp: str
    overall_score: float           # -1 to +1
    overall_confidence: float      # 0 to 1
    news_score: float = 0.0
    social_score: float = 0.0
    llm_score: float = 0.0
    insider_score: float = 0.0
    catalyst_detected: bool = False
    catalysts: List[str] = field(default_factory=list)
    data_points: List[dict] = field(default_factory=list)
    sources_count: int = 0
    dominant_narrative: str = ""
    urgency: float = 0.0          # 0 to 1, how time-sensitive

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "timestamp": self.timestamp,
            "overall_score": round(self.overall_score, 4),
            "overall_confidence": round(self.overall_confidence, 4),
            "news_score": round(self.news_score, 4),
            "social_score": round(self.social_score, 4),
            "llm_score": round(self.llm_score, 4),
            "insider_score": round(self.insider_score, 4),
            "catalyst_detected": self.catalyst_detected,
            "catalysts": self.catalysts,
            "sources_count": self.sources_count,
            "dominant_narrative": self.dominant_narrative,
            "urgency": round(self.urgency, 4),
        }


class SentimentEngine:
    """
    Multi-source sentiment analysis engine.

    Data pipeline:
    1. Fetch news from multiple APIs (NewsAPI, Finnhub, RSS feeds)
    2. Fetch social sentiment (Reddit, Twitter/X)
    3. Run LLM-based deep analysis on key articles
    4. Check insider trading filings (SEC EDGAR)
    5. Aggregate with time-decay weighting
    6. Detect catalysts and assess urgency
    """

    def __init__(self, config):
        self.cfg = config
        self.sentiment_cache: Dict[str, SentimentResult] = {}
        self.cache_ttl_seconds = 300  # 5 min cache
        self._vader_initialized = False
        self._vader = None
        self._llm_backoff_until = None  # timestamp until which LLM calls are paused

    def _init_vader(self):
        """Lazy-load VADER sentiment analyzer."""
        if not self._vader_initialized:
            try:
                from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
                self._vader = SentimentIntensityAnalyzer()
                self._vader_initialized = True
            except ImportError:
                logger.warning("VADER not installed. Using basic sentiment analysis.")
                self._vader_initialized = True

    # ─────────────────────────────────────────────────────────────────────────
    # NEWS SENTIMENT
    # ─────────────────────────────────────────────────────────────────────────

    def fetch_news_sentiment(self, symbol: str, company_name: str = "") -> List[SentimentDataPoint]:
        """
        Fetch and analyze news from multiple sources.
        Uses NewsAPI, Finnhub, and RSS feeds.
        """
        data_points = []

        # ── NewsAPI ──
        try:
            data_points.extend(self._fetch_newsapi(symbol, company_name))
        except Exception as e:
            logger.error(f"NewsAPI error for {symbol}: {e}")

        # ── Finnhub News ──
        try:
            data_points.extend(self._fetch_finnhub_news(symbol))
        except Exception as e:
            logger.error(f"Finnhub error for {symbol}: {e}")

        # ── Yahoo Finance RSS ──
        try:
            data_points.extend(self._fetch_yahoo_rss(symbol))
        except Exception as e:
            logger.error(f"Yahoo RSS error for {symbol}: {e}")

        return data_points

    def _fetch_newsapi(self, symbol: str, company_name: str) -> List[SentimentDataPoint]:
        """Fetch from NewsAPI and score with VADER + keyword analysis."""
        import requests
        data_points = []
        api_key = self.cfg.api_keys.newsapi_key
        if not api_key:
            return data_points

        # Build rich query: company name + sector keywords for better EU coverage
        try:
            from data.company_names import get_company_info as _gcn2
            _cinfo2 = _gcn2(symbol)
            _name = _cinfo2.get("name", "")
            _kw   = _cinfo2.get("keywords", "")
            if _name and _name != symbol.split(".")[0]:
                company_name = company_name or _name
        except Exception:
            pass
        if company_name:
            query = f'"{company_name}" OR {symbol.split(".")[0]}'
        else:
            query = symbol.split(".")[0]
        url = "https://newsapi.org/v2/everything"
        params = {
            "q": query,
            "language": "en",
            "sortBy": "publishedAt",
            "pageSize": 20,
            "apiKey": api_key,
            "from": (datetime.now(timezone.utc) - timedelta(hours=self.cfg.sentiment.news_max_age_hours)).isoformat(),
        }

        try:
            resp = requests.get(url, params=params, timeout=10)
            if resp.status_code == 200:
                articles = resp.json().get("articles", [])
                for article in articles:
                    text = f"{article.get('title', '')} {article.get('description', '')}"
                    score, conf = self._score_text(text, symbol)
                    catalysts = self._detect_catalysts(text)

                    data_points.append(SentimentDataPoint(
                        source="news",
                        provider=article.get("source", {}).get("name", "unknown"),
                        text=text[:500],
                        raw_score=score,
                        confidence=conf,
                        timestamp=datetime.fromisoformat(
                            article.get("publishedAt", "").replace("Z", "+00:00")
                        ) if article.get("publishedAt") else datetime.now(timezone.utc),
                        url=article.get("url"),
                        keywords=catalysts,
                        catalyst_type=catalysts[0] if catalysts else None,
                        impact_magnitude=0.7 if catalysts else 0.4,
                    ))
        except Exception as e:
            logger.error(f"NewsAPI request failed: {e}")

        return data_points

    def _fetch_finnhub_news(self, symbol: str) -> List[SentimentDataPoint]:
        """Fetch company news from Finnhub."""
        import requests
        data_points = []
        api_key = self.cfg.api_keys.finnhub_key
        if not api_key:
            return data_points

        url = "https://finnhub.io/api/v1/company-news"
        today = datetime.now().strftime("%Y-%m-%d")
        week_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")

        # Use proper Finnhub symbol for EU stocks (e.g. SIE.DE → SIEGY)
        try:
            from data.company_names import get_company_info as _gcn
            _cinfo = _gcn(symbol)
            finnhub_sym = _cinfo.get("finnhub_symbol") or symbol.split(".")[0]
        except Exception:
            finnhub_sym = symbol.replace(".MC","").replace(".DE","").replace(".AS","").replace(".L","").replace(".PA","").replace(".CO","")

        params = {
            "symbol": finnhub_sym,
            "from": week_ago,
            "to": today,
            "token": api_key,
        }

        try:
            resp = requests.get(url, params=params, timeout=10)
            if resp.status_code == 200:
                articles = resp.json()
                for article in articles[:15]:
                    text = f"{article.get('headline', '')} {article.get('summary', '')}"
                    score, conf = self._score_text(text, symbol)
                    catalysts = self._detect_catalysts(text)

                    pub_time = datetime.fromtimestamp(
                        article.get("datetime", time.time()), tz=timezone.utc
                    )

                    data_points.append(SentimentDataPoint(
                        source="news",
                        provider="finnhub",
                        text=text[:500],
                        raw_score=score,
                        confidence=conf,
                        timestamp=pub_time,
                        url=article.get("url"),
                        keywords=catalysts,
                        catalyst_type=catalysts[0] if catalysts else None,
                    ))
        except Exception as e:
            logger.error(f"Finnhub request failed: {e}")

        return data_points

    def _fetch_yahoo_rss(self, symbol: str) -> List[SentimentDataPoint]:
        """Fetch from Yahoo Finance RSS feed."""
        import requests
        data_points = []
        clean_symbol = symbol.split(".")[0]
        url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={clean_symbol}&region=US&lang=en-US"

        try:
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200:
                # Simple XML parsing
                import xml.etree.ElementTree as ET
                root = ET.fromstring(resp.text)
                for item in root.findall(".//item")[:10]:
                    title = item.find("title").text if item.find("title") is not None else ""
                    desc = item.find("description").text if item.find("description") is not None else ""
                    text = f"{title} {desc}"
                    score, conf = self._score_text(text, symbol)

                    data_points.append(SentimentDataPoint(
                        source="news",
                        provider="yahoo_finance",
                        text=text[:500],
                        raw_score=score,
                        confidence=conf,
                        timestamp=datetime.now(timezone.utc),
                        url=item.find("link").text if item.find("link") is not None else None,
                    ))
        except Exception as e:
            logger.debug(f"Yahoo RSS not available for {symbol}: {e}")

        return data_points

    # ─────────────────────────────────────────────────────────────────────────
    # SOCIAL MEDIA SENTIMENT
    # ─────────────────────────────────────────────────────────────────────────

    def fetch_social_sentiment(self, symbol: str) -> List[SentimentDataPoint]:
        """Fetch social media sentiment from Reddit and Twitter/X."""
        data_points = []

        # ── Reddit ──
        try:
            data_points.extend(self._fetch_reddit(symbol))
        except Exception as e:
            logger.error(f"Reddit error for {symbol}: {e}")

        return data_points

    def _fetch_reddit(self, symbol: str) -> List[SentimentDataPoint]:
        """Fetch Reddit posts mentioning the symbol."""
        import requests
        data_points = []

        # Use Reddit JSON API (no auth needed for read-only)
        for subreddit in self.cfg.sentiment.reddit_subreddits[:5]:
            url = f"https://www.reddit.com/r/{subreddit}/search.json"
            params = {
                "q": f"${symbol}" if not symbol.endswith("-USD") else symbol.replace("-USD", ""),
                "sort": "new",
                "t": "day",
                "limit": 10,
                "restrict_sr": True,
            }
            headers = {"User-Agent": "Hydra-Bot/1.0"}

            try:
                resp = requests.get(url, params=params, headers=headers, timeout=10)
                if resp.status_code == 200:
                    posts = resp.json().get("data", {}).get("children", [])
                    for post in posts:
                        pdata = post.get("data", {})
                        text = f"{pdata.get('title', '')} {pdata.get('selftext', '')[:300]}"
                        score, conf = self._score_text(text, symbol)

                        # Adjust confidence by engagement
                        ups = pdata.get("ups", 0)
                        comments = pdata.get("num_comments", 0)
                        engagement = min((ups + comments * 3) / 500, 1.0)
                        conf *= (0.5 + 0.5 * engagement)

                        data_points.append(SentimentDataPoint(
                            source="reddit",
                            provider=f"r/{subreddit}",
                            text=text[:500],
                            raw_score=score,
                            confidence=conf * 0.7,  # Social is noisier
                            timestamp=datetime.fromtimestamp(
                                pdata.get("created_utc", time.time()), tz=timezone.utc
                            ),
                            url=f"https://reddit.com{pdata.get('permalink', '')}",
                        ))
                time.sleep(0.5)  # Rate limit
            except Exception as e:
                logger.debug(f"Reddit fetch failed for r/{subreddit}: {e}")

        return data_points

    # ─────────────────────────────────────────────────────────────────────────
    # LLM-BASED DEEP ANALYSIS
    # ─────────────────────────────────────────────────────────────────────────

    def llm_deep_analysis(self, symbol: str, news_texts: List[str],
                          price_context: str = "") -> SentimentDataPoint:
        """
        Use Claude API for deep contextual analysis of combined news.
        Includes automatic backoff on 529 (overloaded) and 429 (rate limit).
        """
        import requests, time as _time
        api_key = self.cfg.api_keys.anthropic_api_key
        if not api_key or not news_texts:
            return SentimentDataPoint(
                source="llm", provider="anthropic", text="No data",
                raw_score=0.0, confidence=0.0, timestamp=datetime.now(timezone.utc)
            )

        # Check backoff — skip LLM call if we're in a cooldown window
        if self._llm_backoff_until and _time.time() < self._llm_backoff_until:
            remaining = int(self._llm_backoff_until - _time.time())
            logger.debug(f"LLM in backoff ({remaining}s remaining) — skipping {symbol}")
            return SentimentDataPoint(
                source="llm", provider="anthropic", text="Backoff",
                raw_score=0.0, confidence=0.0, timestamp=datetime.now(timezone.utc)
            )

        # Compose analysis prompt
        combined_news = "\n---\n".join(news_texts[:10])
        prompt = f"""Analyze the following recent news and social media posts about {symbol}.
Provide a trading-relevant sentiment analysis.

NEWS & SOCIAL DATA:
{combined_news}

{f'PRICE CONTEXT: {price_context}' if price_context else ''}

Respond in JSON format ONLY (no markdown, no backticks):
{{
    "sentiment_score": <float from -1.0 to 1.0>,
    "confidence": <float from 0.0 to 1.0>,
    "dominant_narrative": "<one sentence summarizing the prevailing story>",
    "catalysts": ["<list of specific catalysts identified>"],
    "urgency": <float 0-1, how time-sensitive is this information>,
    "risk_factors": ["<list of risks>"],
    "bull_case": "<brief bull case>",
    "bear_case": "<brief bear case>",
    "recommended_action": "<buy/sell/hold/wait>",
    "time_horizon": "<intraday/swing/position>"
}}"""

        try:
            resp = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.cfg.sentiment.llm_analysis_model,
                    "max_tokens": self.cfg.sentiment.llm_max_tokens,
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=30,
            )

            if resp.status_code == 200:
                content = resp.json()["content"][0]["text"]
                # Clean and parse JSON — LLM sometimes adds text before/after
                content = content.strip()
                if content.startswith("```"):
                    content = re.sub(r"```json?\s*", "", content)
                    content = content.rstrip("`").strip()
                # Extract only the JSON object (first { to matching })
                start = content.find("{")
                if start >= 0:
                    depth = 0
                    end = start
                    for i in range(start, len(content)):
                        if content[i] == "{": depth += 1
                        elif content[i] == "}": depth -= 1
                        if depth == 0:
                            end = i + 1
                            break
                    content = content[start:end]

                analysis = json.loads(content)

                return SentimentDataPoint(
                    source="llm",
                    provider="anthropic_claude",
                    text=analysis.get("dominant_narrative", ""),
                    raw_score=float(analysis.get("sentiment_score", 0)),
                    confidence=float(analysis.get("confidence", 0.5)),
                    timestamp=datetime.now(timezone.utc),
                    keywords=analysis.get("catalysts", []),
                    catalyst_type=analysis.get("recommended_action", "hold"),
                    impact_magnitude=float(analysis.get("urgency", 0.5)),
                )
            elif resp.status_code == 529:
                import time as _time
                self._llm_backoff_until = _time.time() + 300
                logger.warning("LLM API overloaded (529) — pausing LLM calls for 5 minutes")
            elif resp.status_code == 429:
                import time as _time
                self._llm_backoff_until = _time.time() + 60
                logger.warning("LLM API rate limited (429) — pausing for 60 seconds")
            else:
                logger.debug(f"LLM API error: {resp.status_code}")
        except Exception as e:
            logger.debug(f"LLM analysis failed: {e}")

        return SentimentDataPoint(
            source="llm", provider="anthropic_claude", text="Analysis failed",
            raw_score=0.0, confidence=0.0, timestamp=datetime.now(timezone.utc)
        )

    # ─────────────────────────────────────────────────────────────────────────
    # INSIDER TRADING DETECTION
    # ─────────────────────────────────────────────────────────────────────────

    def fetch_insider_sentiment(self, symbol: str) -> List[SentimentDataPoint]:
        """
        Check for recent insider transactions via Finnhub.
        Insider buying is a strong bullish signal.
        """
        import requests
        data_points = []
        api_key = self.cfg.api_keys.finnhub_key
        if not api_key:
            return data_points

        url = "https://finnhub.io/api/v1/stock/insider-transactions"
        params = {"symbol": symbol, "token": api_key}

        try:
            resp = requests.get(url, params=params, timeout=10)
            if resp.status_code == 200:
                transactions = resp.json().get("data", [])
                recent = [
                    t for t in transactions
                    if t.get("transactionDate", "") >= (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
                ]

                buy_value = sum(
                    t.get("share", 0) * t.get("price", 0)
                    for t in recent if t.get("transactionCode") in ("P", "A")
                )
                sell_value = sum(
                    abs(t.get("share", 0)) * t.get("price", 0)
                    for t in recent if t.get("transactionCode") in ("S", "D")
                )

                total = buy_value + sell_value
                if total > 0:
                    insider_ratio = (buy_value - sell_value) / total
                    data_points.append(SentimentDataPoint(
                        source="insider",
                        provider="sec_filings",
                        text=f"Insider net {'buying' if insider_ratio > 0 else 'selling'}: "
                             f"Buy=${buy_value:,.0f}, Sell=${sell_value:,.0f}",
                        raw_score=max(-1, min(1, insider_ratio)),
                        confidence=min(0.8, total / 1_000_000),  # Higher $ = more confidence
                        timestamp=datetime.now(timezone.utc),
                        catalyst_type="insider_buying" if insider_ratio > 0.3 else
                                     "insider_selling" if insider_ratio < -0.3 else None,
                        impact_magnitude=abs(insider_ratio) * 0.8,
                    ))
        except Exception as e:
            logger.error(f"Insider data error for {symbol}: {e}")

        return data_points

    # ─────────────────────────────────────────────────────────────────────────
    # TEXT SCORING
    # ─────────────────────────────────────────────────────────────────────────

    def _score_text(self, text: str, symbol: str = "") -> Tuple[float, float]:
        """
        Score text sentiment using VADER + custom financial lexicon.
        Returns (score, confidence).
        """
        if not text or not text.strip():
            return 0.0, 0.0

        self._init_vader()

        # VADER score
        if self._vader:
            vs = self._vader.polarity_scores(text)
            vader_score = vs["compound"]
        else:
            vader_score = self._basic_sentiment(text)

        # Custom financial lexicon adjustments
        text_lower = text.lower()

        bullish_words = [
            "bullish", "upgrade", "outperform", "beat", "exceeded", "raised",
            "strong", "growth", "record", "breakthrough", "approval", "buyback",
            "momentum", "rally", "surge", "soar", "upside", "opportunity",
            "overweight", "positive", "innovation", "partnership", "expansion",
        ]
        bearish_words = [
            "bearish", "downgrade", "underperform", "miss", "disappointed",
            "weak", "decline", "warning", "investigation", "recall", "lawsuit",
            "sell-off", "crash", "plunge", "risk", "concern", "debt",
            "underweight", "negative", "layoff", "bankruptcy", "default",
        ]

        bull_count = sum(1 for w in bullish_words if w in text_lower)
        bear_count = sum(1 for w in bearish_words if w in text_lower)

        # Combine VADER with lexicon
        lexicon_score = (bull_count - bear_count) / max(bull_count + bear_count, 1)
        final_score = 0.6 * vader_score + 0.4 * lexicon_score
        final_score = max(-1, min(1, final_score))

        # Confidence based on text length and word count
        word_count = len(text.split())
        confidence = min(0.9, 0.3 + word_count / 200 + (bull_count + bear_count) * 0.05)

        return final_score, confidence

    def _basic_sentiment(self, text: str) -> float:
        """Fallback basic sentiment when VADER is not available."""
        positive = ["good", "great", "up", "high", "profit", "gain", "win", "beat", "strong"]
        negative = ["bad", "down", "low", "loss", "fall", "miss", "weak", "crash", "fail"]
        words = text.lower().split()
        pos = sum(1 for w in words if w in positive)
        neg = sum(1 for w in words if w in negative)
        total = pos + neg
        if total == 0:
            return 0.0
        return (pos - neg) / total

    # ─────────────────────────────────────────────────────────────────────────
    # CATALYST DETECTION
    # ─────────────────────────────────────────────────────────────────────────

    def _detect_catalysts(self, text: str) -> List[str]:
        """Detect specific catalysts in text."""
        text_lower = text.lower()
        found = []
        for keyword in self.cfg.sentiment.catalyst_keywords:
            if keyword.lower() in text_lower:
                found.append(keyword)
        return found

    # ─────────────────────────────────────────────────────────────────────────
    # TIME-DECAY WEIGHTING
    # ─────────────────────────────────────────────────────────────────────────

    def _apply_time_decay(self, data_points: List[SentimentDataPoint]) -> List[SentimentDataPoint]:
        """Apply exponential time decay to sentiment scores."""
        now = datetime.now(timezone.utc)
        half_life = self.cfg.sentiment.news_half_life_hours

        for dp in data_points:
            age_hours = (now - dp.timestamp).total_seconds() / 3600
            decay_factor = math.exp(-0.693 * age_hours / half_life)  # ln(2) ≈ 0.693
            dp.raw_score *= decay_factor
            dp.confidence *= decay_factor

        return data_points

    # ─────────────────────────────────────────────────────────────────────────
    # AGGREGATION
    # ─────────────────────────────────────────────────────────────────────────

    def analyze(self, symbol: str, company_name: str = "",
                price_context: str = "") -> SentimentResult:
        """
        Run complete sentiment analysis for a symbol.
        Fetches from all sources, applies time decay, and aggregates.
        """
        # Check cache
        cache_key = f"{symbol}_{datetime.now().strftime('%Y%m%d%H%M')}"
        if cache_key in self.sentiment_cache:
            return self.sentiment_cache[cache_key]

        all_data = []
        now_str = datetime.now(timezone.utc).isoformat()

        # 1. News
        news_data = self.fetch_news_sentiment(symbol, company_name)
        all_data.extend(news_data)

        # 2. Social
        social_data = self.fetch_social_sentiment(symbol)
        all_data.extend(social_data)

        # 3. Insider
        insider_data = self.fetch_insider_sentiment(symbol)
        all_data.extend(insider_data)

        # 4. LLM deep analysis (on the best news texts)
        if news_data:
            news_texts = [dp.text for dp in news_data[:10]]
            llm_result = self.llm_deep_analysis(symbol, news_texts, price_context)
            all_data.append(llm_result)

        # Apply time decay
        all_data = self._apply_time_decay(all_data)

        # Aggregate by source type
        def avg_by_source(source: str) -> Tuple[float, float]:
            pts = [dp for dp in all_data if dp.source == source and dp.confidence > 0.1]
            if not pts:
                return 0.0, 0.0
            total_weight = sum(dp.confidence for dp in pts)
            if total_weight == 0:
                return 0.0, 0.0
            score = sum(dp.raw_score * dp.confidence for dp in pts) / total_weight
            conf = total_weight / len(pts)
            return score, conf

        news_score, news_conf = avg_by_source("news")
        social_score, social_conf = avg_by_source("reddit")
        llm_score, llm_conf = avg_by_source("llm")
        insider_score, insider_conf = avg_by_source("insider")

        # Weighted combination
        w = self.cfg.sentiment
        components = [
            (news_score, news_conf, w.sentiment_weight_news),
            (social_score, social_conf, w.sentiment_weight_social),
            (llm_score, llm_conf, w.sentiment_weight_llm),
            (insider_score, insider_conf, w.sentiment_weight_insider),
        ]

        total_weight = sum(conf * weight for _, conf, weight in components)
        if total_weight > 0:
            overall_score = sum(score * conf * weight for score, conf, weight in components) / total_weight
        else:
            overall_score = 0.0

        overall_confidence = min(1.0, sum(conf * weight for _, conf, weight in components))

        # Detect catalysts
        all_catalysts = []
        for dp in all_data:
            all_catalysts.extend(dp.keywords)
        unique_catalysts = list(set(all_catalysts))

        # Dominant narrative
        narrative = ""
        llm_points = [dp for dp in all_data if dp.source == "llm" and dp.text]
        if llm_points:
            narrative = llm_points[0].text
        elif news_data:
            narrative = news_data[0].text[:200]

        # Urgency
        urgency = max((dp.impact_magnitude for dp in all_data), default=0.0)

        result = SentimentResult(
            symbol=symbol,
            timestamp=now_str,
            overall_score=max(-1, min(1, overall_score)),
            overall_confidence=overall_confidence,
            news_score=news_score,
            social_score=social_score,
            llm_score=llm_score,
            insider_score=insider_score,
            catalyst_detected=len(unique_catalysts) > 0,
            catalysts=unique_catalysts,
            data_points=[{
                "source": dp.source, "provider": dp.provider,
                "score": round(dp.raw_score, 3), "confidence": round(dp.confidence, 3),
            } for dp in all_data[:20]],
            sources_count=len(all_data),
            dominant_narrative=narrative,
            urgency=urgency,
        )

        self.sentiment_cache[cache_key] = result
        return result
