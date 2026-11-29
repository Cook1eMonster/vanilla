"""The Researcher — Vanilla's third pillar alongside the Librarian and Coordinator.

Invoked when:
  1. The user explicitly asks to research a topic,
  2. An agent is unsure about an answer (instead of guessing), or
  3. Research will better align decisions with the user's goals.

Workflow (plain, bounded Python loop — no graph framework overhead):
  plan_strategy -> up to `max_rounds` of (execute_round -> eyeball_results -> refine if weak)
                -> synthesize_brief

Defaults to Google web search + authoritative domain portals:
  - software:    Google + GitHub Issues/Discussions, Stack Overflow, dev forums, YouTube
  - medical:     Google + PubMed (NIH E-utilities), PMC, Cochrane, ClinicalTrials.gov
  - science:     Google + arXiv, PubMed, bioRxiv/medRxiv, Semantic Scholar
  - engineering: Google + RFC Editor, NIST, IEEE, official standards
  - legal:       Google + EUR-Lex, Cornell LII, official statutes
  - finance:     Google + SEC EDGAR, FRED, IMF/BIS
  - general:     Google + authoritative public portals & YouTube
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from html import unescape
from pathlib import Path
from typing import Any, Protocol, TypedDict

from vanilla.agents.registry import ask_llm
from vanilla.config import DEFAULT_CORE_INSTRUCTION, VanillaConfig, vanilla_home
from vanilla.metrics import metrics_db_path, record_tool_call

USER_AGENT = "vanilla-researcher/0.1 (+https://github.com/Cook1eMonster/vanilla)"


class ResearchDomain(StrEnum):
    AUTO = "auto"
    SOFTWARE = "software"
    MEDICAL = "medical"
    SCIENCE = "science"
    ENGINEERING = "engineering"
    LEGAL = "legal"
    FINANCE = "finance"
    GENERAL = "general"


DOMAIN_PORTALS: dict[ResearchDomain, list[str]] = {
    ResearchDomain.SOFTWARE: [
        "google",
        "github.com",
        "stackoverflow.com",
        "youtube.com",
        "news.ycombinator.com",
    ],
    ResearchDomain.MEDICAL: [
        "google",
        "pubmed.ncbi.nlm.nih.gov",
        "pmc.ncbi.nlm.nih.gov",
        "cochranelibrary.com",
        "clinicaltrials.gov",
    ],
    ResearchDomain.SCIENCE: [
        "google",
        "arxiv.org",
        "pubmed.ncbi.nlm.nih.gov",
        "biorxiv.org",
        "nature.com",
    ],
    ResearchDomain.ENGINEERING: [
        "google",
        "nist.gov",
        "rfc-editor.org",
        "ieee.org",
        "github.com",
    ],
    ResearchDomain.LEGAL: [
        "google",
        "eur-lex.europa.eu",
        "law.cornell.edu",
        "legifrance.gouv.fr",
    ],
    ResearchDomain.FINANCE: [
        "google",
        "sec.gov",
        "fred.stlouisfed.org",
        "imf.org",
        "bis.org",
    ],
    ResearchDomain.GENERAL: [
        "google",
        "wikipedia.org",
        "youtube.com",
    ],
}

DOMAIN_KEYWORDS: dict[ResearchDomain, tuple[str, ...]] = {
    ResearchDomain.MEDICAL: (
        "pubmed", "clinical", "patient", "anesthesia", "anaesthesia", "surgery", "hospital",
        "medical", "drug", "dose", "dosage", "trial", "diagnosis", "disease", "therapy",
        "syndrome", "oncology", "cardiology", "guideline", "mortality", "pharmacology", "cochrane",
    ),
    ResearchDomain.SCIENCE: (
        "arxiv", "paper", "preprint", "physics", "quantum", "biology", "chemistry",
        "neuroscience", "genome", "molecular", "theorem", "meta-analysis", "peer-reviewed",
        "scientific", "dataset", "benchmark", "astrophysics",
    ),
    ResearchDomain.SOFTWARE: (
        "python", "typescript", "javascript", "react", "next.js", "fastapi", "postgres",
        "docker", "kubernetes", "git", "github", "langgraph", "mcp", "claude", "gemini",
        "bug", "error", "exception", "traceback", "api", "sdk", "cli", "linux", "wsl",
        "windows", "powershell", "rust", "golang", "pytest", "npm", "uv", "cuda", "gpu",
    ),
    ResearchDomain.ENGINEERING: (
        "nist", "rfc", "iso", "ieee", "protocol", "circuit", "firmware", "hardware",
        "fpga", "thermodynamics", "structural", "aerospace", "mechanical", "telecommunications",
    ),
    ResearchDomain.LEGAL: (
        "gdpr", "hipaa", "statute", "regulation", "directive", "court", "jurisdiction",
        "contract", "liability", "compliance", "law", "legal", "patent", "copyright", "eu ai act",
    ),
    ResearchDomain.FINANCE: (
        "sec", "edgar", "10-k", "inflation", "interest rate", "gdp", "treasury", "ifrs",
        "gaap", "accounting", "tax", "valuation", "bond", "equity", "central bank",
    ),
}


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str
    source: str
    query: str
    score: float = 0.0
    published: str = ""


@dataclass
class ResearchStrategy:
    topic: str
    domain: ResearchDomain
    rationale: str
    portals: list[str]
    queries: list[dict[str, str]]  # [{"provider": "google"|"pubmed"|"arxiv"|"stackoverflow"|"github", "query": "..."}]
    max_rounds: int
    max_results: int
    goal_context: str = ""


class SearchProvider(Protocol):
    name: str

    def search(self, query: str, limit: int = 5) -> list[SearchHit]: ...


def _http_get(url: str, timeout: int = 12, headers: dict[str, str] | None = None) -> bytes | None:
    req_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    req = urllib.request.Request(url, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (urllib.error.URLError, OSError, TimeoutError):
        return None


def _strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


class GoogleSearchProvider:
    """Google Search by default: Custom Search API -> Serper.dev -> Google RSS / DDG web fallback."""

    name = "google"

    def search(self, query: str, limit: int = 5) -> list[SearchHit]:
        api_key = os.environ.get("GOOGLE_SEARCH_API_KEY")
        cx = os.environ.get("GOOGLE_SEARCH_CX")
        if api_key and cx:
            hits = self._google_cse(query, api_key, cx, limit)
            if hits:
                return hits

        serper_key = os.environ.get("SERPER_API_KEY")
        if serper_key:
            hits = self._serper_google(query, serper_key, limit)
            if hits:
                return hits

        # Zero-key fallback: DuckDuckGo HTML (honors site: operators) + Google News RSS
        hits = self._ddg_html(query, limit)
        if hits:
            return hits
        return self._google_news_rss(query, limit)

    def _google_cse(self, query: str, key: str, cx: str, limit: int) -> list[SearchHit]:
        params = urllib.parse.urlencode({"key": key, "cx": cx, "q": query, "num": min(10, limit)})
        raw = _http_get(f"https://www.googleapis.com/customsearch/v1?{params}")
        if not raw:
            return []
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return []
        return [
            SearchHit(
                title=item.get("title", ""),
                url=item.get("link", ""),
                snippet=item.get("snippet", ""),
                source="google",
                query=query,
            )
            for item in (data.get("items") or [])[:limit]
            if item.get("link")
        ]

    def _serper_google(self, query: str, key: str, limit: int) -> list[SearchHit]:
        req = urllib.request.Request(
            "https://google.serper.dev/search",
            data=json.dumps({"q": query, "num": min(10, limit)}).encode("utf-8"),
            headers={"X-API-KEY": key, "Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception:
            return []
        return [
            SearchHit(
                title=item.get("title", ""),
                url=item.get("link", ""),
                snippet=item.get("snippet", ""),
                source="google",
                query=query,
            )
            for item in (data.get("organic") or [])[:limit]
            if item.get("link")
        ]

    def _ddg_html(self, query: str, limit: int) -> list[SearchHit]:
        params = urllib.parse.urlencode({"q": query})
        raw = _http_get(f"https://html.duckduckgo.com/html/?{params}")
        if not raw:
            return []
        html = raw.decode("utf-8", "replace")
        links = re.findall(
            r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, flags=re.S
        )
        snippets = re.findall(
            r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>|<div[^>]*class="result__snippet"[^>]*>(.*?)</div>',
            html,
            flags=re.S,
        )
        hits: list[SearchHit] = []
        for idx, (href, raw_title) in enumerate(links[:limit]):
            url = unescape(href)
            parsed = urllib.parse.urlparse(url)
            if "duckduckgo.com" in parsed.netloc:
                uddg = urllib.parse.parse_qs(parsed.query).get("uddg")
                if uddg:
                    url = uddg[0]
            snip = ""
            if idx < len(snippets):
                snip = _strip_tags(snippets[idx][0] or snippets[idx][1])
            hits.append(
                SearchHit(
                    title=_strip_tags(raw_title),
                    url=url,
                    snippet=snip,
                    source="google-web",
                    query=query,
                )
            )
        return hits

    def _google_news_rss(self, query: str, limit: int) -> list[SearchHit]:
        params = urllib.parse.urlencode({"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"})
        raw = _http_get(f"https://news.google.com/rss/search?{params}")
        if not raw:
            return []
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            return []
        hits: list[SearchHit] = []
        for item in root.findall(".//item")[:limit]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            desc = _strip_tags(item.findtext("description") or "")
            if link:
                hits.append(
                    SearchHit(
                        title=title,
                        url=link,
                        snippet=desc[:240],
                        source="google-news",
                        query=query,
                        published=pub,
                    )
                )
        return hits


class PubMedProvider:
    """Official NIH/NCBI PubMed E-utilities API (free, no API key required)."""

    name = "pubmed"

    def search(self, query: str, limit: int = 5) -> list[SearchHit]:
        params = urllib.parse.urlencode(
            {"db": "pubmed", "term": query, "retmode": "json", "retmax": limit, "sort": "relevance"}
        )
        raw = _http_get(f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?{params}")
        if not raw:
            return []
        try:
            ids = (json.loads(raw.decode("utf-8", "replace")).get("esearchresult") or {}).get("idlist") or []
        except ValueError:
            return []
        if not ids:
            return []
        sum_params = urllib.parse.urlencode({"db": "pubmed", "id": ",".join(ids), "retmode": "json"})
        sum_raw = _http_get(f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?{sum_params}")
        if not sum_raw:
            return []
        try:
            res = json.loads(sum_raw.decode("utf-8", "replace")).get("result") or {}
        except ValueError:
            return []
        hits: list[SearchHit] = []
        for pmid in ids[:limit]:
            entry = res.get(pmid)
            if not isinstance(entry, dict):
                continue
            title = (entry.get("title") or "").strip()
            journal = (entry.get("fulljournalname") or entry.get("source") or "").strip()
            pubdate = (entry.get("pubdate") or "").strip()
            authors = ", ".join(a.get("name", "") for a in (entry.get("authors") or [])[:3])
            hits.append(
                SearchHit(
                    title=title,
                    url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                    snippet=f"PMID {pmid} — {journal} ({pubdate}). Authors: {authors}".strip(),
                    source="pubmed",
                    query=query,
                    published=pubdate,
                )
            )
        return hits


class ArxivProvider:
    """Official arXiv Atom API (free, no API key required)."""

    name = "arxiv"

    def search(self, query: str, limit: int = 5) -> list[SearchHit]:
        params = urllib.parse.urlencode(
            {"search_query": f"all:{query}", "start": 0, "max_results": limit, "sortBy": "relevance"}
        )
        raw = _http_get(f"https://export.arxiv.org/api/query?{params}")
        if not raw:
            return []
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            return []
        ns = {"a": "http://www.w3.org/2005/Atom"}
        hits: list[SearchHit] = []
        for entry in root.findall("a:entry", ns)[:limit]:
            title = re.sub(r"\s+", " ", (entry.findtext("a:title", "", ns) or "")).strip()
            url = (entry.findtext("a:id", "", ns) or "").strip()
            summary = re.sub(r"\s+", " ", (entry.findtext("a:summary", "", ns) or "")).strip()[:280]
            published = (entry.findtext("a:published", "", ns) or "")[:10]
            if url:
                hits.append(
                    SearchHit(
                        title=title,
                        url=url,
                        snippet=summary,
                        source="arxiv",
                        query=query,
                        published=published,
                    )
                )
        return hits


class StackOverflowProvider:
    """Official StackExchange API (free, no API key required)."""

    name = "stackoverflow"

    def search(self, query: str, limit: int = 5) -> list[SearchHit]:
        params = urllib.parse.urlencode(
            {
                "order": "desc",
                "sort": "relevance",
                "q": query,
                "site": "stackoverflow",
                "pagesize": limit,
            }
        )
        raw = _http_get(f"https://api.stackexchange.com/2.3/search/advanced?{params}")
        if not raw:
            return []
        try:
            items = json.loads(raw.decode("utf-8", "replace")).get("items") or []
        except ValueError:
            return []
        return [
            SearchHit(
                title=unescape(it.get("title", "")),
                url=it.get("link", ""),
                snippet=(
                    f"Score {it.get('score', 0)}, {it.get('answer_count', 0)} answer(s), "
                    f"answered={it.get('is_answered', False)}; tags: {', '.join(it.get('tags', [])[:5])}"
                ),
                source="stackoverflow",
                query=query,
            )
            for it in items[:limit]
            if it.get("link")
        ]


class GitHubIssuesProvider:
    """GitHub Issues & Discussions search API."""

    name = "github"

    def search(self, query: str, limit: int = 5) -> list[SearchHit]:
        params = urllib.parse.urlencode({"q": query, "per_page": limit})
        headers = {"Accept": "application/vnd.github+json"}
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        raw = _http_get(f"https://api.github.com/search/issues?{params}", headers=headers)
        if not raw:
            return []
        try:
            items = json.loads(raw.decode("utf-8", "replace")).get("items") or []
        except ValueError:
            return []
        return [
            SearchHit(
                title=it.get("title", ""),
                url=it.get("html_url", ""),
                snippet=(
                    f"[{it.get('state', '')}] {it.get('comments', 0)} comment(s) — "
                    + re.sub(r"\s+", " ", (it.get("body") or ""))[:200]
                ),
                source="github",
                query=query,
                published=(it.get("created_at") or "")[:10],
            )
            for it in items[:limit]
            if it.get("html_url")
        ]


def default_providers() -> dict[str, SearchProvider]:
    return {
        "google": GoogleSearchProvider(),
        "pubmed": PubMedProvider(),
        "arxiv": ArxivProvider(),
        "stackoverflow": StackOverflowProvider(),
        "github": GitHubIssuesProvider(),
    }


def classify_domain(
    topic: str,
    *,
    requested: ResearchDomain = ResearchDomain.AUTO,
    profession_hint: str = "",
) -> ResearchDomain:
    if requested != ResearchDomain.AUTO:
        return requested
    low = topic.lower()
    scores: dict[ResearchDomain, int] = {}
    for dom, kws in DOMAIN_KEYWORDS.items():
        score = sum(1 for kw in kws if kw in low)
        if score:
            scores[dom] = score
    if scores:
        return max(scores.items(), key=lambda kv: kv[1])[0]
    hint_low = profession_hint.lower()
    for dom in ResearchDomain:
        if dom not in (ResearchDomain.AUTO, ResearchDomain.GENERAL) and dom.value in hint_low:
            return dom
    return ResearchDomain.GENERAL


def build_research_strategy(
    topic: str,
    *,
    domain: ResearchDomain = ResearchDomain.AUTO,
    goal_context: str = "",
    max_rounds: int = 3,
    max_results: int = 8,
    profession_hint: str = "",
    custom_portals: list[str] | None = None,
) -> ResearchStrategy:
    """Create a deliberate, domain-appropriate search strategy BEFORE running any query."""
    clean_topic = re.sub(r"\s+", " ", topic).strip()
    resolved_domain = classify_domain(clean_topic, requested=domain, profession_hint=profession_hint)
    portals = list(DOMAIN_PORTALS[resolved_domain])
    for cp in custom_portals or []:
        if cp and cp not in portals:
            portals.append(cp)

    queries: list[dict[str, str]] = [{"provider": "google", "query": clean_topic}]

    if resolved_domain == ResearchDomain.SOFTWARE:
        rationale = (
            "Software topic: start with Google general web + Stack Overflow + GitHub issues + "
            "YouTube walkthroughs to catch both canonical docs and real-world bug workarounds."
        )
        queries += [
            {"provider": "stackoverflow", "query": clean_topic},
            {"provider": "github", "query": clean_topic},
            {"provider": "google", "query": f"{clean_topic} site:youtube.com OR site:reddit.com"},
        ]
    elif resolved_domain == ResearchDomain.MEDICAL:
        rationale = (
            "Medical/clinical topic: prioritize PubMed peer-reviewed literature plus Google search "
            "scoped to PMC/Cochrane/ClinicalTrials so answers rest on primary evidence."
        )
        queries += [
            {"provider": "pubmed", "query": clean_topic},
            {
                "provider": "google",
                "query": f"{clean_topic} site:pubmed.ncbi.nlm.nih.gov OR site:cochranelibrary.com OR site:pmc.ncbi.nlm.nih.gov",
            },
        ]
    elif resolved_domain == ResearchDomain.SCIENCE:
        rationale = (
            "Scientific research topic: combine Google with arXiv preprints and PubMed to cover "
            "both peer-reviewed publications and recent primary research."
        )
        queries += [
            {"provider": "arxiv", "query": clean_topic},
            {"provider": "pubmed", "query": clean_topic},
        ]
    elif resolved_domain == ResearchDomain.ENGINEERING:
        rationale = (
            "Engineering/standards topic: combine Google with NIST, RFC Editor, and IEEE portals "
            "for authoritative specifications."
        )
        queries += [
            {"provider": "google", "query": f"{clean_topic} site:rfc-editor.org OR site:nist.gov OR site:ieee.org"},
            {"provider": "github", "query": clean_topic},
        ]
    elif resolved_domain == ResearchDomain.LEGAL:
        rationale = (
            "Legal/regulatory topic: combine Google with primary statutory portals (EUR-Lex, Cornell LII) "
            "rather than relying on secondary blog summaries."
        )
        queries += [
            {"provider": "google", "query": f"{clean_topic} site:eur-lex.europa.eu OR site:law.cornell.edu"},
        ]
    elif resolved_domain == ResearchDomain.FINANCE:
        rationale = (
            "Finance/economics topic: combine Google with official public filings and central-bank/macro portals."
        )
        queries += [
            {"provider": "google", "query": f"{clean_topic} site:sec.gov OR site:fred.stlouisfed.org OR site:imf.org"},
        ]
    else:
        rationale = (
            "General topic: start with Google web search plus YouTube and authoritative reference portals."
        )
        queries += [
            {"provider": "google", "query": f"{clean_topic} site:youtube.com OR site:wikipedia.org"},
        ]

    if custom_portals:
        site_clause = " OR ".join(f"site:{p}" for p in custom_portals[:3])
        queries.append({"provider": "google", "query": f"{clean_topic} {site_clause}"})

    return ResearchStrategy(
        topic=clean_topic,
        domain=resolved_domain,
        rationale=rationale,
        portals=portals,
        queries=queries[:4],
        max_rounds=max(1, min(5, max_rounds)),
        max_results=max(3, min(20, max_results)),
        goal_context=goal_context.strip(),
    )


def _score_hit(hit: SearchHit, topic_tokens: set[str], preferred_portals: list[str]) -> float:
    text = f"{hit.title} {hit.snippet}".lower()
    words = set(re.findall(r"[a-z0-9_]+", text))
    overlap = len(topic_tokens & words) / max(1, len(topic_tokens))
    portal_bonus = 0.25 if any(p != "google" and p in hit.url.lower() for p in preferred_portals) else 0.0
    native_bonus = 0.2 if hit.source in ("pubmed", "arxiv", "stackoverflow", "github") else 0.0
    return round(overlap + portal_bonus + native_bonus, 3)


def _refine_queries(topic: str, domain: ResearchDomain, round_num: int, goal_context: str) -> list[dict[str, str]]:
    """Broaden or re-angle queries when Round 1 returns too few relevant hits (never gives up too early)."""
    core_words = [w for w in re.findall(r"[A-Za-z0-9_+-]+", topic) if len(w) >= 3]
    short_topic = " ".join(core_words[:5]) or topic
    if round_num == 2:
        if domain == ResearchDomain.SOFTWARE:
            return [
                {"provider": "google", "query": f"{short_topic} solution workaround"},
                {"provider": "google", "query": f"{short_topic} site:youtube.com"},
            ]
        if domain in (ResearchDomain.MEDICAL, ResearchDomain.SCIENCE):
            return [
                {"provider": "pubmed", "query": f"{short_topic} review OR guideline"},
                {"provider": "arxiv", "query": short_topic},
            ]
        extra = f" {goal_context.split()[0]}" if goal_context else ""
        return [{"provider": "google", "query": f"{short_topic}{extra} guide overview"}]

    # Round 3 (final safety round): cleanest broad Google query
    return [{"provider": "google", "query": short_topic}]


class ResearchState(TypedDict, total=False):
    topic: str
    domain: str
    goal_context: str
    max_rounds: int
    max_results: int
    round: int
    strategy: dict[str, Any]
    pending_queries: list[dict[str, str]]
    queries_run: list[dict[str, str]]
    raw_hits: list[dict[str, Any]]
    kept_hits: list[dict[str, Any]]
    confidence: str
    sufficient: bool
    gaps: list[str]
    brief_markdown: str
    saved_path: str


def run_research(
    topic: str,
    *,
    cfg: VanillaConfig | None = None,
    domain: ResearchDomain = ResearchDomain.AUTO,
    goal_context: str = "",
    max_rounds: int | None = None,
    max_results: int | None = None,
    providers: dict[str, SearchProvider] | None = None,
    use_llm_synthesis: bool = False,
    home: Path | None = None,
) -> ResearchState:
    """Execute the strategy-first, bounded research loop (plain Python, 1..max_rounds)."""
    t0 = time.monotonic()
    config = cfg or VanillaConfig()
    resolved_home = home or vanilla_home()
    active_providers = providers or default_providers()
    rounds_cap = max(1, min(5, max_rounds or config.researcher.max_rounds))
    results_cap = max(3, min(20, max_results or config.researcher.max_results))

    # 1. Always build a deliberate search strategy first
    strat = build_research_strategy(
        topic,
        domain=domain,
        goal_context=goal_context,
        max_rounds=rounds_cap,
        max_results=results_cap,
        profession_hint=config.researcher.profession,
        custom_portals=config.researcher.custom_portals,
    )
    topic_tokens = {w for w in re.findall(r"[a-z0-9_]+", strat.topic.lower()) if len(w) >= 3}

    pending_queries = list(strat.queries)
    queries_run: list[dict[str, str]] = []
    raw_hits: list[dict[str, Any]] = []
    gaps: list[str] = []
    kept: list[SearchHit] = []
    confidence = "low"
    sufficient = False
    rounds_used = 0

    # 2. Bounded search -> eyeball -> refine loop (doesn't give up too early, never spirals)
    for round_num in range(1, rounds_cap + 1):
        rounds_used = round_num
        for item in pending_queries:
            prov_name = item.get("provider", "google")
            q = item.get("query", "")
            queries_run.append({"round": str(round_num), "provider": prov_name, "query": q})
            prov = active_providers.get(prov_name) or active_providers.get("google")
            if not prov:
                gaps.append(f"Provider '{prov_name}' unavailable.")
                continue
            hits = prov.search(q, limit=5)
            if not hits:
                gaps.append(f"No hits from {prov_name} for: {q}")
            for h in hits:
                raw_hits.append(asdict(h))

        # Eyeball & deduplicate hits
        dedup: dict[str, SearchHit] = {}
        for raw in raw_hits:
            hit = SearchHit(**raw)
            key = hit.url.rstrip("/").lower()
            if not key:
                continue
            hit.score = _score_hit(hit, topic_tokens, strat.portals)
            if key not in dedup or hit.score > dedup[key].score:
                dedup[key] = hit

        ranked = sorted(dedup.values(), key=lambda h: h.score, reverse=True)
        relevant = [h for h in ranked if h.score >= 0.25] or ranked
        kept = relevant[:results_cap]
        distinct_sources = {h.source for h in kept}
        strong_hits = [h for h in kept if h.score >= 0.4]

        if len(strong_hits) >= 3 and len(distinct_sources) >= 2:
            confidence, sufficient = "high", True
        elif len(kept) >= 4 or (len(kept) >= 2 and round_num >= 2):
            confidence, sufficient = "medium", True
        else:
            confidence, sufficient = "low", False

        if sufficient or round_num >= rounds_cap:
            break
        pending_queries = _refine_queries(strat.topic, strat.domain, round_num + 1, goal_context)

    # 3. Synthesize a concise, brutally honest brief
    lines = [
        f"# Research Brief: {strat.topic}",
        "",
        f"- **Domain:** `{strat.domain.value}` | **Confidence:** `{confidence}` | "
        f"**Rounds:** {rounds_used}/{rounds_cap} | **Sources kept:** {len(kept)}",
        f"- **Strategy:** {strat.rationale}",
    ]
    if goal_context:
        lines.append(f"- **Goal alignment:** {goal_context}")

    llm_summary = None
    if use_llm_synthesis and kept:
        evidence_block = "\n".join(f"- [{h.source}] {h.title} ({h.url}): {h.snippet}" for h in kept)
        prompt = (
            f"{DEFAULT_CORE_INSTRUCTION}\n"
            f"Synthesize a 4-bullet concise answer to: {strat.topic}\n"
            f"User goal context: {goal_context or 'none'}\n"
            f"Sources:\n{evidence_block}\n"
            "Cite URLs inline. State plainly what could not be verified."
        )
        llm_summary, _src = ask_llm(prompt, preferred_agent=config.user.primary_agent)

    lines += ["", "## Key Findings"]
    if llm_summary:
        lines.append(llm_summary)
        lines += ["", "## Sources"]
    if not kept:
        lines.append(
            "- No verifiable external sources were retrieved. Do not guess — retry with refined terms or verify network access."
        )
    else:
        for idx, h in enumerate(kept, start=1):
            pub = f" ({h.published})" if h.published else ""
            lines.append(f"{idx}. **[{h.source}] [{h.title}]({h.url})**{pub} — {h.snippet[:220]}")

    lines += ["", "## Gaps / Could Not Verify"]
    if not kept:
        lines.append("- All search queries returned zero hits (possibly offline or blocked).")
    elif confidence == "low":
        lines.append(
            "- Few high-overlap sources found within the bounded search budget; verify primary docs before acting."
        )
    elif gaps:
        for g in gaps[:4]:
            lines.append(f"- {g}")
    else:
        lines.append("- Top portals returned relevant results within the search budget.")

    brief = "\n".join(lines) + "\n"
    out_dir = resolved_home / "research"
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", strat.topic.lower()).strip("-")[:50] or "topic"
    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    out_file = out_dir / f"{date_str}-{slug}.md"
    out_file.write_text(brief, encoding="utf-8")

    if config.metrics.enabled:
        record_tool_call(
            "research_topic",
            query=f"[{strat.domain.value}] {strat.topic}",
            hits=len(kept),
            ms=(time.monotonic() - t0) * 1000.0,
            db_path=metrics_db_path(resolved_home),
        )

    return {
        "topic": strat.topic,
        "domain": strat.domain.value,
        "goal_context": goal_context,
        "max_rounds": rounds_cap,
        "max_results": results_cap,
        "round": rounds_used,
        "strategy": asdict(strat),
        "queries_run": queries_run,
        "raw_hits": raw_hits,
        "kept_hits": [asdict(h) for h in kept],
        "confidence": confidence,
        "sufficient": sufficient,
        "gaps": gaps,
        "brief_markdown": brief,
        "saved_path": str(out_file),
    }
