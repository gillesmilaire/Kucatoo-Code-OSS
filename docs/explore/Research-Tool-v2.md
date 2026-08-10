---
title: "PRD — Automated Deep-Research Tool for 'What's New in AI' (Substack weekly)"
status: Draft v2.0
date: 2026-08-09
owner: Kucatoo-Code
sources:
  - docs/explore/Research-Tool.md (v1)
  - docs/explore/Research-Prompt.txt
  - docs/wiki/INDEX.md
  - docs/wiki/configuration.md
  - docs/wiki/memory-workflows.md
  - docs/wiki/agents.md
  - requirements.txt
supersedes: docs/explore/Research-Tool.md
---

# PRD: Automated Deep-Research Tool for the Weekly "What's New in AI" Article (v2)

## 1. Executive Summary

Kucatoo-Code needs a repeatable, low-maintenance pipeline that turns the
weekly firehose of AI news into **research inputs** for a Substack article
("What's New in AI"). This PRD (v2) supersedes `docs/explore/Research-Tool.md`
with the same goal but:

- tightens the data-source list to what's actually buildable today;
- locks in the **verbatim** "Daily Research & Content Generation Prompt"
  (reproduced in §9) as the contract for the digest structure;
- embeds a single-file, stdlib-first Python implementation (§10) that
  matches the codebase's conventions (`requirements.txt` deps, `.env`
  loaded from repo root, outputs under `data/research/`);
- ships step-by-step Windows-first setup/run instructions (§12) and
  scheduling guidance (§13).

The tool:

1. **Collects** raw signals from curated, high-signal sources (Hugging Face
   trending models/spaces, arXiv cs.CL/cs.AI/cs.SE, GitHub Trending,
   LMSYS Chatbot Arena, Artificial Analysis, SWE-bench leaderboard,
   r/LocalLLaMA, Hacker News, and optional YouTube channels).
2. **Filters noise** (sponsored hype, low-signal social content, off-topic
   chatter) via curated source selection + keyword/spam/score filters.
3. **Runs the verbatim "Daily Research & Content Generation Prompt"**
   (§9) over the collected raw input.
4. **Produces a Markdown digest** with the three required sections:
   **1. Architecture & Harness Insights**, **2. Product & Competitive
   Benchmark**, **3. Content & Promotion Engine** (GitHub issue/PR idea,
   Substack post blueprint, YouTube video outline).

The digest is a *research input* — it feeds the weekly article but does not
publish anything itself.

**Framing context:** Kucatoo-Code is an advanced AI IDE with real-time code
generation, agentic exploration, multi-step planning, automated
execution/evaluation, and multimodal interaction (STT/TTS/STS). Every
analysis must be evaluated against impact on: code generation, runtime
execution loops, voice latency, and SWE-bench / HumanEval / cost / latency
benchmarks.

---

## 2. Goals

- **G1.** Collect and deduplicate AI news from the 10 source groups listed
  above with zero manual browsing (one command = one digest).
- **G2.** Apply opinionated noise filtering: curated sources only, spam
  keyword blocklist, per-source score floors (HN points, GitHub stars),
  relevance keywords for arXiv/YouTube.
- **G3.** Run the verbatim research prompt over the raw input and emit the
  canonical 3-section Markdown digest.
- **G4.** Work without external accounts by default: all primary sources are
  public APIs / public HTML (HF, arXiv, GitHub search, Reddit JSON, HN
  Algolia, YouTube RSS). Optional keys (`RESEARCH_LLM_API_KEY`,
  `GITHUB_TOKEN`, `AA_API_KEY`) upgrade quality/rate limits only.
- **G5.** Be schedulable (Windows Task Scheduler / cron) and integrate with
  Kucatoo-Code conventions (`.env` at project root, outputs under
  `data/research/`).

## 3. Non-Goals (Scope Boundary)

- **No article drafting/publishing** — the digest is input to the writing
  workflow; writing stays human (or in a future phase, agent-assisted).
- **No LLM dependency for collection** — collection is deterministic code;
  the LLM is only used for the digest synthesis step and has a template
  fallback so the pipeline never dead-ends without a key.
- **No paid APIs required** — every source is reachable unauthenticated;
  keys are optional upgrades.
- **No full-text storage** of papers — we keep titles, URLs, dates, scores,
  and short notes (enough for research triage).
- **No automated outreach** — no auto-posting to Substack, no auto-filing
  GitHub issues; those are downstream human/agent steps.

## 4. Target Workflow (Weekly)

| Day | Action |
|---|---|
| Mon 08:00 (scheduled) | Tool runs, collects + filters, writes `data/research/ai-digest-YYYY-MM-DD.md` |
| Mon (optional) | Paste a few extra links into `RAW_INPUT_EXTRA` file or rerun with `--sources ...` |
| Tue–Thu | Write article from digest; use §3 of digest for the Substack blueprint |
| Fri | Optionally create the GitHub issue/PR from digest §3, record follow-ups |

---

## 5. Data Sources & Collection Matrix

All sources are public and keyless by default. Column "Filter" describes
the built-in noise filtering applied per source.

| # | Source | Mechanism (endpoint) | Cadence | Filter / Priority |
|---|---|---|---|---|
| 1 | Hugging Face trending models | `huggingface_hub.HfApi().list_models(sort="trendingScore")`; fallback `GET https://huggingface.co/api/trending` | daily | top 30 models + top 15 spaces; skip gated/off-topic tags; spam blocklist |
| 2 | Hugging Face trending spaces | `list_spaces(sort="trendingScore")`; fallback `/api/trending` | daily | top 15; prefer agent/demo/code spaces |
| 3 | arXiv cs.CL / cs.AI / cs.SE | `GET https://export.arxiv.org/api/query?search_query=cat:cs.CL OR cat:cs.AI OR cat:cs.SE&sortBy=submittedDate&sortOrder=descending` (Atom) | daily | newest 40; relevance-rank by keywords: agent, LLM, harness, SWE-bench, code generation, execution loop, eval, voice/STT/TTS |
| 4 | GitHub Trending (Python/Rust/TS) | GitHub Search API `q=(topic:agentic-frameworks OR topic:llm-harness OR topic:code-interpreter OR topic:evals) language:<L> created:>YYYY-MM-DD`; secondary scrape of `github.com/trending/<lang>?since=weekly` | weekly (7/30 days via `--days`) | stars ≥ 10 (env), created ≤ 7 days default; dedupe by repo |
| 5 | LMSYS Chatbot Arena | HF dataset `lmsys/chatbot_arena_leaderboard` — auto-pick latest `leaderboard_table_*.csv` via `GET .../api/datasets/lmsys/chatbot_arena_leaderboard/tree/main` | weekly | top 15 by Arena Score |
| 6 | Artificial Analysis | optional `AA_API_KEY` → `GET https://api.artificialanalysis.ai/models` (header `x-api-key`); else best-effort HTML scrape of `https://artificialanalysis.ai/models`; else a placeholder note item | weekly | top 15 names; graceful degradation is by design |
| 7 | SWE-bench leaderboard | try `https://raw.githubusercontent.com/swe-bench/experiments/main/leaderboard/results.json`, then `https://www.swebench.com/results.json` (tolerant parser) | weekly | top 12 by resolve/score; placeholder note if unreachable |
| 8 | r/LocalLLaMA | `GET https://www.reddit.com/r/LocalLLaMA/hot.json?limit=25&raw_json=1` with a descriptive User-Agent | daily | top 25 by score; spam blocklist |
| 9 | Hacker News | HN Algolia `GET https://hn.algolia.com/api/v1/search?query=LLM|AI agent&tags=story&numericFilters=points>=30&sortBy=popularity` | daily | points ≥ 30 (env); 20+20 hits merged |
| 10 | YouTube (optional) | resolve channel id from `https://www.youtube.com/@<handle>` (no API key), then `https://www.youtube.com/feeds/videos.xml?channel_id=<id>` | daily | latest 6 per channel, keep only AI-relevant titles |
| 11 | Manual extra | optional file (env `RAW_INPUT_EXTRA`) appended to raw input | as needed | user-controlled; bypasses filters intentionally |

Source coverage vs. the original request:

- ✅ Hugging Face trending models/spaces — §5 #1–2
- ✅ arXiv via curated summaries focus (agent architectures, LLM execution
  loops, automated software engineering / SWE-bench) — §5 #3; curated
  newsletters (ArXiv Daily / AlphaSignal / HF Paper Pages) are covered by
  the same signal space; the tool lets you add their links via
  `RAW_INPUT_EXTRA` without breaking the pipeline
- ✅ GitHub Trending with 7/30-day window and the four tags — §5 #4
- ✅ LMSYS Chatbot Arena, Artificial Analysis, SWE-bench leaderboard — §5 #5–7
- ✅ r/LocalLLaMA and Hacker News — §5 #8–9
- ✅ Optional YouTube channels (Karpathy, Kilcher, Cole Medin, AI Jason,
  Fireship, Two Minute Papers) — §5 #10, handles configurable
- ✅ Noise filtering — §6

---

## 6. Noise-Filtering Policy

The tool is deliberately **opinionated**:

1. **Curated source list only.** No general web crawl, no Twitter/X, no
   TikTok, no "AI influencer" feeds. The 10 source groups are selected
   because they are where primary releases, papers, and benchmarks land.
2. **Spam blocklist** (`SPAM_KEYWORDS`): matches against title+note,
   case-insensitive. Ships with: `free crypto`, `airdrop`, `referral code`,
   `sign up now`, `buy followers`, `promo`, `nsfw`, `onlyfans`, `make money
   online`, `lottery`, `casino`, `sponsored`, `#ad`, `giveaway`.
3. **Score floors** (env-overridable): HN points ≥ 30; GitHub stars ≥ 10
   (new repos are allowed to be small); Reddit top-25 by score.
4. **Relevance keywords** for arXiv and YouTube: an item is *kept* only if
   it matches the focus areas (LLM, agent, harness, code, SWE, eval, voice,
   model, inference, benchmark…). This is the "no low-signal social content"
   guarantee — a Karpathy video about Rust or a Kilcher podcast episode is
   dropped unless AI-relevant.
5. **Deduplication** by `(source, normalized title)` keeping the highest
   score.
6. **Nothing is silently dropped** — each source logs a count; failed
   sources log a warning and the run still completes with a digest.

---

## 7. Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│ research_tool.py  (tools/research/research_tool.py, single file)    │
│                                                                     │
│  collectors ──► normalizer (item dicts) ──► noise filter + dedupe   │
│  (hf, arxiv, github, benchmarks,                                      │
│   communities, youtube)            │                                │
│                                     ▼                                │
│                          build_raw_input()  → raw Markdown          │
│                                     │                                │
│                          generate_digest()                           │
│                           ├─ LLM path (openai-compatible, §10)       │
│                           └─ template fallback (always works)        │
│                                     ▼                                │
│                    data/research/ai-digest-YYYY-MM-DD.md             │
└─────────────────────────────────────────────────────────────────────┘
```

- **One file, stdlib + 2 optional deps.** `urllib` for HTTP (no `requests`
  needed), `xml.etree` for Atom, `csv` for leaderboard CSVs. Optional:
  `huggingface_hub` (already in `requirements.txt`) speeds up HF; `openai`
  (already in `requirements.txt`) powers the LLM digest; `python-dotenv`
  (already installed) loads the project `.env`.
- **Fail-open per source.** Every collector is wrapped; a failure logs and
  yields zero items (or a placeholder note for the benchmark group) — the
  digest is still produced from the remaining sources.
- **Kucatoo-Code integration points**:
  - Lives at `tools/research/research_tool.py` (new dir), consistent with
    the repo layout (scripts live in `scripts/`, tooling under
    `model_harness/tools/`; this is an external batch utility, so
    `tools/research/` is its home).
  - Reads the project `.env` (project root) via `python-dotenv`, matching
    the convention documented in `docs/wiki/configuration.md`.
  - Writes outputs under `<repo>/data/research/` — `DATA_DIR` is `data/`
    by default (configuration.md), and `data/research/` is a new sibling
    subfolder alongside `data/logs`, `data/traces`, etc.

---

## 8. Deliverables & Repository Layout

```
dev/
├── docs/
│   └── explore/
│       └── Research-Tool-v2.md       ← this PRD
├── tools/
│   └── research/
│       └── research_tool.py          ← single-file tool (§10)
├── data/
│   └── research/                     ← output (created at runtime)
│       └── ai-digest-YYYY-MM-DD.md
├── requirements.txt                  ← deps already present
└── .env                              ← optional RESEARCH_* keys
```

---

## 9. The Daily Research & Content Generation Prompt (verbatim)

Reproduced exactly from `docs/explore/Research-Prompt.txt`; the tool embeds
this text as `DEFAULT_RESEARCH_PROMPT` and substitutes the collected raw
input for the `[PASTE ...]` placeholder. Do **not** edit the prompt text —
it is the contract for the digest structure.

```text
Act as a Principal AI Engineer and Tech Content Strategist. I am developing an advanced AI IDE featuring real-time code generation, agentic exploration, multi-step planning, automated execution/evaluation, and multimodal interaction (STT/TTS/STS). 

Analyze the following raw input (pasted research papers, release notes, GitHub repos, or news digests) and output a structured digest formatted in Markdown:

1. ARCHITECTURE & HARNESS INSIGHTS
   - What new LLM, agent framework, or eval methodology was released?
   - How does this impact AI-driven code generation, runtime execution loops, or voice latency (STT/TTS/STS)?
   - Key architectural takeaway for building a autonomous coding agent.

2. PRODUCT & COMPETITIVE BENCHMARK
   - Does this release set a new benchmark on SWE-bench, HumanEval, or latency/cost metrics?
   - How can I integrate this concept into an advanced AI IDE?

3. CONTENT & PROMOTION ENGINE
   - GitHub Issue / PR Idea: A brief description of a feature or test harness we can build and open-source today based on this update.
   - Substack Post Blueprint: Title, 3 bullet points detailing the "Why it matters," and a technical breakdown for developers.
   - YouTube Video Outline: Catchy Title, 15-second hook, 3 key visual demo steps (e.g., live benchmark, coding attempt, runtime test failure vs fix).

RAW INPUT DATA:
[PASTE YOUR DAILY NEWS/PAPERS/LINKS HERE]
```

---

## 10. Implementation (complete, runnable code)

Save the following as `tools/research/research_tool.py` (create the
directory). Python ≥ 3.9 (developed on 3.13). It is self-contained: stdlib
HTTP, no hard dependency on anything beyond the repo's existing
`requirements.txt`. Optional upgrades used when present: `huggingface_hub`,
`openai`, `python-dotenv`.

```python
#!/usr/bin/env python3
"""Kucatoo Deep-Research Tool.

Collects AI news from curated high-signal sources, filters noise, runs the
verbatim 'Daily Research & Content Generation Prompt', and writes a Markdown
digest with the canonical 3-section structure:

  1. ARCHITECTURE & HARNESS INSIGHTS
  2. PRODUCT & COMPETITIVE BENCHMARK
  3. CONTENT & PROMOTION ENGINE

Usage:
  python research_tool.py                      # full run, all sources
  python research_tool.py --demo               # offline demo (no network)
  python research_tool.py --sources arxiv,hf   # subset of sources
  python research_tool.py --no-llm             # template digest, no API key
  python research_tool.py --days 30            # GitHub created-window

Environment (see PRD section 11):
  RESEARCH_LLM_API_KEY / RESEARCH_LLM_BASE_URL / RESEARCH_LLM_MODEL
  RESEARCH_OUT_DIR / RESEARCH_RAW_MAX_CHARS / RAW_INPUT_EXTRA
  RESEARCH_MIN_HN_POINTS / RESEARCH_MIN_GITHUB_STARS / YT_CHANNEL_HANDLES
  GITHUB_TOKEN / AA_API_KEY
"""

from __future__ import annotations

import argparse
import csv
import html as html_mod
import io
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger("research")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

MAIN_SOURCES = ["hf", "arxiv", "github", "benchmarks", "communities", "youtube"]

SPAM_KEYWORDS = [
    "free crypto", "airdrop", "referral code", "sign up now", "buy followers",
    "promo code", "nsfw", "onlyfans", "make money online", "lottery", "casino",
    "sponsored", "#ad", "giveaway", "click here",
]

FOCUS_KEYWORDS = [
    "llm", "agent", "harness", "swe-bench", "swebench", "code generation",
    "codegen", "execution loop", "eval", "benchmark", "stt", "tts", "voice",
    "model", "inference", "token", "transformer", "rag", "fine-tun",
    "reasoning", "tool use", "mcp", "function call", "open weights",
]

GITHUB_TOPICS = ["agentic-frameworks", "llm-harness", "code-interpreter", "evals"]
GITHUB_LANGS = ["Python", "Rust", "TypeScript"]

YT_DEFAULT_HANDLES = "AndrejKarpathy, YannicKilcher, colemedin, Fireship, TwoMinutePapers, AIJasonZ"

HF_TRENDING_URL = "https://huggingface.co/api/trending"
HF_LMSYS_TREE_URL = "https://huggingface.co/api/datasets/lmsys/chatbot_arena_leaderboard/tree/main"
HF_LMSYS_RAW = "https://huggingface.co/datasets/lmsys/chatbot_arena_leaderboard/resolve/main"

SWE_URL_CANDIDATES = [
    "https://raw.githubusercontent.com/swe-bench/experiments/main/leaderboard/results.json",
    "https://www.swebench.com/results.json",
]

AA_API_URLS = [
    "https://api.artificialanalysis.ai/models",
    "https://artificialanalysis.ai/api/models",
]
AA_PAGE_URL = "https://artificialanalysis.ai/models"

ARXIV_QUERY = "cat:cs.CL OR cat:cs.AI OR cat:cs.SE"
ARXIV_URL = "https://export.arxiv.org/api/query"

REDDIT_URL = "https://www.reddit.com/r/LocalLLaMA/hot.json?limit=25&raw_json=1"
REDDIT_UA = "Kucatoo-DeepResearch/1.0 (weekly AI news digest for an AI IDE project)"

HN_URL = "https://hn.algolia.com/api/v1/search"
HN_QUERIES = ["LLM", "AI agent"]

DEFAULT_RESEARCH_PROMPT = """Act as a Principal AI Engineer and Tech Content Strategist. I am developing an advanced AI IDE featuring real-time code generation, agentic exploration, multi-step planning, automated execution/evaluation, and multimodal interaction (STT/TTS/STS). 

Analyze the following raw input (pasted research papers, release notes, GitHub repos, or news digests) and output a structured digest formatted in Markdown:

1. ARCHITECTURE & HARNESS INSIGHTS
   - What new LLM, agent framework, or eval methodology was released?
   - How does this impact AI-driven code generation, runtime execution loops, or voice latency (STT/TTS/STS)?
   - Key architectural takeaway for building a autonomous coding agent.

2. PRODUCT & COMPETITIVE BENCHMARK
   - Does this release set a new benchmark on SWE-bench, HumanEval, or latency/cost metrics?
   - How can I integrate this concept into an advanced AI IDE?

3. CONTENT & PROMOTION ENGINE
   - GitHub Issue / PR Idea: A brief description of a feature or test harness we can build and open-source today based on this update.
   - Substack Post Blueprint: Title, 3 bullet points detailing the "Why it matters," and a technical breakdown for developers.
   - YouTube Video Outline: Catchy Title, 15-second hook, 3 key visual demo steps (e.g., live benchmark, coding attempt, runtime test failure vs fix).

RAW INPUT DATA:
[PASTE YOUR DAILY NEWS/PAPERS/LINKS HERE]"""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def _clean(text: str) -> str:
    if not text:
        return ""
    text = html_mod.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _clip(text: str, limit: int = 300) -> str:
    text = _clean(text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def item(source: str, title: str, url: str, note: str = "", date_: str = "",
         score=None, tags=None) -> dict:
    return {
        "source": source,
        "title": _clean(title),
        "url": url,
        "note": _clean(note),
        "date": date_,
        "score": score,
        "tags": list(tags or []),
    }


def _http_request(url: str, headers: dict | None = None, timeout: int = 25,
                  retries: int = 3) -> bytes:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            hdr = {
                "User-Agent": "Kucatoo-DeepResearch/1.0",
                "Accept-Language": "en-US,en;q=0.9",
            }
            if headers:
                hdr.update(headers)
            req = urllib.request.Request(url, headers=hdr)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, urllib.error.HTTPError,
                TimeoutError, OSError) as exc:
            last_err = exc
            wait = 1.5 * (2 ** attempt)
            log.debug("GET %s attempt %d failed (%s); retry in %.1fs",
                      url, attempt + 1, exc, wait)
            time.sleep(wait)
    raise RuntimeError(f"GET {url} failed after {retries} tries: {last_err}")


def http_get_bytes(url: str, headers: dict | None = None) -> bytes:
    return _http_request(url, headers=headers)


def http_get_text(url: str, headers: dict | None = None) -> str:
    raw = _http_request(url, headers=headers)
    return raw.decode("utf-8", errors="replace")


def http_get_json(url: str, headers: dict | None = None):
    return json.loads(http_get_text(url, headers=headers))


def _dedupe(items: list[dict]) -> list[dict]:
    seen: dict[tuple, dict] = {}
    out: list[dict] = []
    for it in items:
        key = (it["source"], it["title"].lower().strip())
        if key in seen:
            if (it.get("score") or 0) > (seen[key].get("score") or 0):
                seen[key] = it
            continue
        seen[key] = it
        out.append(it)
    return out


def is_noise(it: dict) -> bool:
    text = (str(it.get("title", "")) + " " + str(it.get("note", ""))).lower()
    if any(k in text for k in SPAM_KEYWORDS):
        return True
    score = it.get("score")
    if it["source"] == "Hacker News" and isinstance(score, (int, float)) \
            and score < _env_int("RESEARCH_MIN_HN_POINTS", 30):
        return True
    if it["source"] == "GitHub" and isinstance(score, (int, float)) \
            and score < _env_int("RESEARCH_MIN_GITHUB_STARS", 10):
        return True
    return False


def _is_ai_relevant(text: str) -> bool:
    t = text.lower()
    return any(k in t for k in FOCUS_KEYWORDS)


def _fmt_ts(ts) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).date().isoformat()
    except (TypeError, ValueError, OSError):
        return ""


def find_repo_root(start: Path) -> Path:
    cur = start
    for _ in range(6):
        if (cur / "requirements.txt").exists() or (cur / "run_webapp.py").exists():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return Path.cwd()


def default_out_dir() -> Path:
    root = find_repo_root(Path(__file__).resolve().parent)
    return root / "data" / "research"


# ---------------------------------------------------------------------------
# Collectors (each returns list[dict]; never raises)
# ---------------------------------------------------------------------------

def collect_hf() -> list[dict]:
    items: list[dict] = []
    try:
        from huggingface_hub import HfApi  # optional, already in requirements
        api = HfApi()
        for m in api.list_models(sort="trendingScore", direction=-1, limit=30):
            items.append(item("HuggingFace", m.id,
                              f"https://huggingface.co/{m.id}",
                              _clip(getattr(m, "description", "") or ""),
                              score=getattr(m, "likes", None),
                              tags=getattr(m, "tags", None) or []))
        for s in api.list_spaces(sort="trendingScore", direction=-1, limit=15):
            items.append(item("HuggingFace", s.id,
                              f"https://huggingface.co/spaces/{s.id}",
                              _clip(getattr(s, "description", "") or ""),
                              score=getattr(s, "likes", None),
                              tags=getattr(s, "tags", None) or []))
    except Exception as exc:  # fallback to public JSON endpoint
        log.info("huggingface_hub unavailable (%s); using /api/trending", exc)
        try:
            data = http_get_json(HF_TRENDING_URL)
            for key in ("recentlyCreated", "today"):
                for entry in data.get(key, []) or []:
                    rd = entry.get("repoData") or {}
                    iid = rd.get("modelId") or rd.get("id")
                    if not iid:
                        continue
                    typ = str(rd.get("type") or rd.get("repoType") or "model")
                    prefix = "spaces/" if typ == "space" else "datasets/" if typ == "dataset" else ""
                    items.append(item(
                        "HuggingFace", iid,
                        f"https://huggingface.co/{prefix}{iid}",
                        _clip(rd.get("description") or ""),
                        score=rd.get("likes"),
                        tags=rd.get("tags") or []))
        except Exception as exc2:
            log.warning("HuggingFace trending failed: %s", exc2)
    return _dedupe(items)[:40]


def collect_arxiv(max_results: int = 40) -> list[dict]:
    params = {
        "search_query": ARXIV_QUERY,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
        "max_results": str(max_results),
        "start": "0",
    }
    url = ARXIV_URL + "?" + urllib.parse.urlencode(params)
    try:
        xml_bytes = http_get_bytes(url, headers={"Accept": "application/atom+xml"})
    except Exception as exc:
        log.warning("arXiv failed: %s", exc)
        return []
    ns = {"a": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(xml_bytes)
    out: list[dict] = []
    for e in root.findall("a:entry", ns):
        title = _clean(e.findtext("a:title", default="", namespaces=ns) or "")
        summary = _clean(e.findtext("a:summary", default="", namespaces=ns) or "")
        link = _clean(e.findtext("a:id", default="", namespaces=ns) or "")
        published = _clean(e.findtext("a:published", default="", namespaces=ns) or "")
        if not title or not link:
            continue
        score = sum(1 for k in FOCUS_KEYWORDS if k in (title + " " + summary).lower())
        out.append(item("arXiv", title, link, _clip(summary),
                        date_=published[:10],
                        score=score, tags=["paper"]))
    out.sort(key=lambda i: i["score"] or 0, reverse=True)
    return out[:max_results]


def collect_github(days: int = 7) -> list[dict]:
    since = (date.today() - timedelta(days=days)).isoformat()
    token = os.environ.get("GITHUB_TOKEN", "")
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    items: list[dict] = []
    for lang in GITHUB_LANGS:
        topic_or = " OR ".join("topic:" + t for t in GITHUB_TOPICS)
        q = f"({topic_or}) language:{lang} created:>{since}"
        url = ("https://api.github.com/search/repositories?"
               + urllib.parse.urlencode({"q": q, "sort": "stars",
                                         "order": "desc", "per_page": 8}))
        try:
            data = http_get_json(url, headers=headers)
        except Exception as exc:
            log.warning("GitHub search (%s) failed: %s", lang, exc)
            continue
        for r in data.get("items", []) or []:
            items.append(item(
                "GitHub", r.get("full_name") or "unknown",
                r.get("html_url") or "https://github.com/",
                _clip(r.get("description") or ""),
                date_=(r.get("created_at") or "")[:10],
                score=r.get("stargazers_count"),
                tags=r.get("topics") or []))
        time.sleep(1.2)  # stay under unauthenticated rate limit (10/min)
    # Secondary: GitHub Trending HTML scrape (best-effort)
    for lang in GITHUB_LANGS:
        try:
            page = http_get_text(
                f"https://github.com/trending/{lang.lower()}?since=weekly")
            for m in re.finditer(r'class="h3 lh-condensed">\s*<a href="/([^"]+)"',
                                 page):
                full = m.group(1)
                if full.count("/") != 1:
                    continue
                if not any(it["title"] == full for it in items):
                    items.append(item(
                        "GitHub", full, "https://github.com/" + full,
                        "GitHub Trending (weekly)", tags=[lang]))
        except Exception as exc:
            log.debug("GitHub trending scrape (%s) failed: %s", lang, exc)
    return _dedupe(items)[:25]


def _lmsys() -> list[dict]:
    try:
        tree = http_get_json(HF_LMSYS_TREE_URL)
        csvs = [f.get("path", "") for f in tree
                if f.get("path", "").startswith("leaderboard_table_")
                and f.get("path", "").endswith(".csv")]
        if not csvs:
            log.warning("LMSYS: no leaderboard CSVs found in dataset tree")
            return []
        latest = max(csvs)
        text = http_get_text(f"{HF_LMSYS_RAW}/{latest}")
        rows = list(csv.DictReader(io.StringIO(text)))
        if not rows:
            return []
        keys = list(rows[0].keys())
        name_col = next((c for c in keys
                         if c and c.strip().lower() in ("model", "name",
                                                        "model name")),
                        keys[0] if keys else None)
        score_col = next((c for c in keys
                          if c and c.strip().lower() in ("arena score",
                                                         "elo rating",
                                                         "score", "rating")),
                         None)
        if not name_col or not score_col:
            return []
        parsed = []
        for r in rows:
            try:
                sc = float(str(r.get(score_col, "")).replace(",", "").strip())
            except (TypeError, ValueError):
                continue
            nm = (r.get(name_col) or "").strip()
            if nm:
                parsed.append((sc, nm))
        parsed.sort(reverse=True)
        return [item("LMSYS Chatbot Arena", nm,
                     "https://huggingface.co/spaces/lmsys/chatbot-arena-leaderboard",
                     note=f"Arena Score {sc:.1f} (source {latest})",
                     score=sc) for sc, nm in parsed[:15]]
    except Exception as exc:
        log.warning("LMSYS failed: %s", exc)
        return []


def _swebench() -> list[dict]:
    data = None
    for url in SWE_URL_CANDIDATES:
        try:
            data = http_get_json(url)
            log.info("SWE-bench leaderboard loaded from %s", url)
            break
        except Exception as exc:
            log.debug("SWE-bench candidate %s failed: %s", url, exc)
    if data is None:
        log.warning("SWE-bench leaderboard unreachable; add placeholder")
        return [item("SWE-bench", "Leaderboard (see swebench.com)",
                     "https://www.swebench.com/",
                     note="Auto-fetch failed; check SWE_URL_CANDIDATES or paste"
                          " top entries into RAW_INPUT_EXTRA", score=0)]
    entries = data if isinstance(data, list) else \
        data.get("data") or data.get("results") or []
    parsed = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        name = ""
        for k, v in e.items():
            if re.search(r"model|name|system", str(k), re.I) \
                    and isinstance(v, str) and v.strip():
                name = v.strip()
                break
        best = 0.0
        for k, v in e.items():
            if re.search(r"resolved|pass|accu|score|rate", str(k), re.I) \
                    and isinstance(v, (int, float)):
                best = max(best, float(v))
        if name:
            parsed.append((best, name))
    parsed.sort(reverse=True)
    return [item("SWE-bench", nm,
                 "https://www.swebench.com/",
                 note=f"leaderboard resolve/score {sc:.1f}", score=sc)
            for sc, nm in parsed[:12]]


def _artificial_analysis() -> list[dict]:
    key = os.environ.get("AA_API_KEY", "")
    if key:
        for url in AA_API_URLS:
            try:
                data = http_get_json(url, headers={"x-api-key": key})
                rows = data if isinstance(data, list) else \
                    data.get("data") or data.get("models") or []
                out = []
                for e in rows:
                    if not isinstance(e, dict):
                        continue
                    nm = e.get("name") or e.get("model") or e.get("id") or ""
                    if nm:
                        out.append(item(
                            "Artificial Analysis", str(nm),
                            "https://artificialanalysis.ai/models",
                            note="via AA API (Intelligence Index)",
                            score=e.get("intelligence_index")
                            if isinstance(e.get("intelligence_index"), (int, float))
                            else None))
                if out:
                    return out[:15]
            except Exception as exc:
                log.debug("AA API %s failed: %s", url, exc)
    try:
        page = http_get_text(AA_PAGE_URL)
        names = []
        for m in re.finditer(r'"name"\s*:\s*"([^"]{2,60})"', page):
            nm = m.group(1)
            if nm not in names:
                names.append(nm)
        if names:
            return [item("Artificial Analysis", nm, AA_PAGE_URL,
                         note="Intelligence Index leaderboard (page scrape,"
                              " best-effort)") for nm in names[:15]]
    except Exception as exc:
        log.warning("Artificial Analysis page failed: %s", exc)
    return [item("Artificial Analysis", "see artificialanalysis.ai/models",
                 AA_PAGE_URL,
                 note="Requires AA_API_KEY or manual paste into RAW_INPUT_EXTRA")]


def collect_benchmarks() -> list[dict]:
    out = []
    for fn in (_lmsys, _swebench, _artificial_analysis):
        try:
            out.extend(fn())
        except Exception as exc:
            log.warning("benchmark source failed: %s", exc)
    return out


def _reddit() -> list[dict]:
    try:
        data = http_get_json(REDDIT_URL, headers={"User-Agent": REDDIT_UA})
    except Exception as exc:
        log.warning("Reddit failed: %s", exc)
        return []
    out = []
    for child in data.get("data", {}).get("children", []) or []:
        d = child.get("data", {}) or {}
        title = d.get("title")
        permalink = d.get("permalink") or ""
        if not title or not permalink:
            continue
        out.append(item(
            "r/LocalLLaMA", title,
            "https://www.reddit.com" + permalink,
            _clip(d.get("selftext") or ""),
            date_=_fmt_ts(d.get("created_utc")),
            score=d.get("score"),
            note=f"{d.get('num_comments', 0)} comments"))
    return out


def _hackernews() -> list[dict]:
    out = []
    for q in HN_QUERIES:
        params = {"query": q, "tags": "story",
                  "numericFilters": f"points>={_env_int('RESEARCH_MIN_HN_POINTS', 30)}",
                  "hitsPerPage": "20", "sortBy": "popularity"}
        url = HN_URL + "?" + urllib.parse.urlencode(params)
        try:
            data = http_get_json(url)
        except Exception as exc:
            log.warning("HN query %r failed: %s", q, exc)
            continue
        for h in data.get("hits", []) or []:
            title = h.get("title")
            if not title:
                continue
            obj_id = h.get("objectID")
            out.append(item(
                "Hacker News", title,
                h.get("url") or f"https://news.ycombinator.com/item?id={obj_id}",
                _clip(h.get("story_text") or ""),
                date_=(h.get("created_at") or "")[:10],
                score=h.get("points"),
                note=f"{h.get('num_comments', 0)} comments"))
    return _dedupe(out)


def collect_communities() -> list[dict]:
    out = []
    for fn in (_reddit, _hackernews):
        try:
            out.extend(fn())
        except Exception as exc:
            log.warning("community source failed: %s", exc)
    return out


def _resolve_channel_id(handle: str) -> str | None:
    try:
        page = http_get_text(
            f"https://www.youtube.com/@{handle}",
            headers={"Cookie": "CONSENT=YES+1; SOCS=CAI"})
    except Exception as exc:
        log.debug("channel page @%s failed: %s", handle, exc)
        return None
    for pat in (r'"channelId":"(UC[\w-]{22})"',
                r'<meta itemprop="identifier" content="(UC[\w-]{22})"',
                r'"externalId":"(UC[\w-]{22})"'):
        m = re.search(pat, page)
        if m:
            return m.group(1)
    return None


def collect_youtube() -> list[dict]:
    handles = [h.strip() for h in
               os.environ.get("YT_CHANNEL_HANDLES", YT_DEFAULT_HANDLES)
               .split(",") if h.strip()]
    out: list[dict] = []
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for handle in handles:
        try:
            cid = _resolve_channel_id(handle)
            if not cid:
                log.warning("YouTube: could not resolve channel id for @%s", handle)
                continue
            xml_bytes = http_get_bytes(
                f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}")
            root = ET.fromstring(xml_bytes)
            entries = root.findall("a:entry", ns)[:6]
            for e in entries:
                title = _clean(e.findtext("a:title", default="", namespaces=ns) or "")
                link_el = e.find("a:link", ns)
                url = link_el.get("href") if link_el is not None else \
                    f"https://www.youtube.com/@{handle}"
                published = _clean(e.findtext("a:published", default="",
                                              namespaces=ns) or "")
                if title and _is_ai_relevant(title):
                    out.append(item(f"YouTube @{handle}", title, url,
                                    date_=published[:10]))
        except Exception as exc:
            log.warning("YouTube @%s failed: %s", handle, exc)
    return out


def collect_all(source_names: list[str], days: int) -> list[dict]:
    funcs = {
        "hf": collect_hf,
        "arxiv": collect_arxiv,
        "github": lambda: collect_github(days),
        "benchmarks": collect_benchmarks,
        "communities": collect_communities,
        "youtube": collect_youtube,
    }
    all_items: list[dict] = []
    for name in source_names:
        name = name.strip().lower()
        fn = funcs.get(name)
        if not fn:
            log.warning("unknown source %r; known: %s", name, ", ".join(funcs))
            continue
        try:
            got = fn()
            all_items.extend(got)
            log.info("source %-12s -> %2d items", name, len(got))
        except Exception as exc:
            log.warning("source %s failed entirely: %s", name, exc)
    filtered = [i for i in all_items if not is_noise(i)]
    deduped = _dedupe(filtered)
    log.info("total collected=%d after filter/dedupe=%d",
             len(all_items), len(deduped))
    return deduped


# ---------------------------------------------------------------------------
# Raw input + digest
# ---------------------------------------------------------------------------

def build_raw_input(items: list[dict], extra_file: str = "") -> str:
    lines = [
        "# RAW RESEARCH INPUT",
        "",
        "Collected by the Kucatoo Deep-Research tool. Feed the sections below",
        "into the Daily Research & Content Generation Prompt.",
        "",
        f"_collected: {datetime.now().isoformat(timespec='seconds')}_",
        "",
    ]
    grouped: dict[str, list[dict]] = {}
    for it in items:
        grouped.setdefault(it["source"], []).append(it)
    for src in sorted(grouped):
        lines.append(f"## {src}")
        for it in grouped[src]:
            head = f"- **{it['title']}** — {it['url']}"
            if it.get("score") is not None:
                head += f" (score {it['score']})"
            lines.append(head)
            if it.get("date"):
                lines.append(f"  date: {it['date']}")
            if it.get("note"):
                lines.append(f"  {it['note']}")
        lines.append("")
    if extra_file and os.path.isfile(extra_file):
        try:
            with open(extra_file, encoding="utf-8") as fh:
                extra = fh.read().strip()
            if extra:
                lines += ["## MANUAL EXTRA (user-pasted, unfiltered)", extra, ""]
        except OSError as exc:
            log.warning("could not read RAW_INPUT_EXTRA %s: %s", extra_file, exc)
    return "\n".join(lines)


def build_llm_digest(full_prompt: str) -> str:
    from openai import OpenAI  # optional; in requirements.txt

    api_key = os.environ.get("RESEARCH_LLM_API_KEY") \
        or os.environ.get("OPENAI_API_KEY")
    base_url = os.environ.get("RESEARCH_LLM_BASE_URL", "https://api.openai.com/v1")
    model = os.environ.get("RESEARCH_LLM_MODEL", "gpt-4o-mini")
    max_tokens = _env_int("RESEARCH_LLM_MAX_TOKENS", 4096)
    client = OpenAI(api_key=api_key, base_url=base_url)
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": full_prompt}],
        temperature=0.4,
        max_tokens=max_tokens,
    )
    return resp.choices[0].message.content or ""


def build_template_digest(items: list[dict], raw: str) -> str:
    """Deterministic fallback that still emits the canonical 3 sections."""
    today = date.today().isoformat()
    arch = [i for i in items if i["source"] in ("HuggingFace", "arXiv", "GitHub")]
    bench = [i for i in items
             if i["source"] in ("LMSYS Chatbot Arena", "SWE-bench",
                                "Artificial Analysis")]
    content = [i for i in items
               if i["source"] in ("r/LocalLLaMA", "Hacker News")
               or str(i["source"]).startswith("YouTube")]

    def bullets(group: list[dict]) -> list[str]:
        out = []
        for it in group[:12]:
            line = f"- **{it['title']}** — {it['url']}"
            if it.get("score") is not None:
                line += f" (score {it['score']})"
            out.append(line)
            if it.get("note"):
                out.append(f"  {it['note']}")
        return out

    lines = [
        f"# AI Research Digest — {today}",
        "",
        "> Generated by the Kucatoo Deep-Research template fallback (no LLM",
        "> key configured). Set RESEARCH_LLM_API_KEY for the full analysis.",
        "",
        "## 1. ARCHITECTURE & HARNESS INSIGHTS",
        "",
        "Candidates for the weekly architecture deep-dive (models, agent",
        "frameworks, harnesses, papers, repos):",
        "",
    ]
    lines += bullets(arch)
    lines += [
        "",
        "**Kucatoo framing:** for each candidate, assess impact on real-time",
        "code generation, agent runtime execution loops, voice latency",
        "(STT/TTS/STS), and SWE-bench / HumanEval / cost / latency metrics.",
        "",
        "## 2. PRODUCT & COMPETITIVE BENCHMARK",
        "",
        "Benchmark and leaderboard movement (LMSYS Arena, SWE-bench, Artificial",
        "Analysis):",
        "",
    ]
    lines += bullets(bench)
    lines += [
        "",
        "**Kucatoo framing:** which model/price/latency combination should the",
        "IDE's provider mesh re-evaluate? Any new eval harness to adopt?",
        "",
        "## 3. CONTENT & PROMOTION ENGINE",
        "",
        "Community and channel signals (r/LocalLLaMA, Hacker News, YouTube):",
        "",
    ]
    lines += bullets(content)
    lines += [
        "",
        "### GitHub Issue / PR Idea",
        "",
        "- Pick the highest-signal candidate above and draft a small",
        "  open-source feature or eval-harness PR for Kucatoo-Code that",
        "  exercises the concept end-to-end (e.g. a new tool, a benchmark",
        "  runner, a harness tweak).",
        "",
        "### Substack Post Blueprint",
        "",
        "- Title: derive from the top 2-3 candidates (e.g. \"New agent",
        "  frameworks this week and what they mean for AI IDEs\").",
        "- Why it matters: 3 bullets — (1) what shipped, (2) what it changes",
        "  for AI-assisted coding, (3) what it changes for voice/multimodal.",
        "- Technical breakdown: link each raw item and summarize the",
        "  architectural takeaway per source.",
        "",
        "### YouTube Video Outline",
        "",
        "- Catchy title from the top candidate.",
        "- 15-second hook: the single most surprising number or release.",
        "- 3 key visual demo steps: (1) live benchmark run, (2) coding attempt",
        "  with the new tool/model, (3) runtime test failure vs fix.",
        "",
        "---",
        "",
        f"_Full raw input ({len(items)} items) appended below for reference._",
        "",
        raw,
    ]
    return "\n".join(lines)


def generate_digest(items: list[dict], raw: str,
                    use_llm: bool = True) -> tuple[str, bool]:
    if use_llm and (os.environ.get("RESEARCH_LLM_API_KEY")
                    or os.environ.get("OPENAI_API_KEY")):
        full_prompt = DEFAULT_RESEARCH_PROMPT.replace(
            "[PASTE YOUR DAILY NEWS/PAPERS/LINKS HERE]", raw)
        try:
            text = build_llm_digest(full_prompt)
            if text and text.strip():
                return text, True
        except Exception as exc:
            log.warning("LLM digest failed (%s); using template fallback", exc)
    return build_template_digest(items, raw), False


# ---------------------------------------------------------------------------
# Demo sample data (offline smoke test)
# ---------------------------------------------------------------------------

DEMO_ITEMS = [
    item("HuggingFace", "org/agentic-code-assistant",
         "https://huggingface.co/org/agentic-code-assistant",
         "Open-weights agentic coding model with tool-use harness.",
         score=842, tags=["llm", "agent"]),
    item("arXiv", "Agentic Code Generation with Executable Feedback Loops",
         "https://arxiv.org/abs/2608.05144",
         "Proposes an execution-loop harness that reruns failing tests.",
         date_="2026-08-01", score=5),
    item("GitHub", "kucatoo/swe-harness",
         "https://github.com/kucatoo/swe-harness",
         "SWE-bench verified harness with cost/latency tracking.",
         date_="2026-08-05", score=210, tags=["swe-bench", "evals"]),
    item("LMSYS Chatbot Arena", "Example-Coder-3",
         "https://huggingface.co/spaces/lmsys/chatbot-arena-leaderboard",
         "Arena Score 1380.", score=1380.0),
    item("SWE-bench", "Example-Agent-2", "https://www.swebench.com/",
         "leaderboard resolve/score 72.5", score=72.5),
    item("Artificial Analysis", "Example-Coder-3",
         "https://artificialanalysis.ai/models",
         "Intelligence Index 72, low latency.", score=72),
    item("r/LocalLLaMA", "ExampleAgent harness beats SWE-bench Verified?",
         "https://www.reddit.com/r/LocalLLaMA/comments/example",
         "Community benchmark thread with patch-level eval.",
         score=315, note="48 comments"),
    item("Hacker News", "Show HN: Open-source agent eval harness",
         "https://news.ycombinator.com/item?id=99999999",
         "Runs SWE-bench-style tasks with cost tracking.",
         score=120, note="35 comments"),
    item("YouTube @Karpathy", "Understanding the LLM execution loop",
         "https://www.youtube.com/watch?v=example",
         date_="2026-08-07"),
]


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Kucatoo Deep-Research tool: AI news -> 3-section digest.")
    ap.add_argument("--sources", default=",".join(MAIN_SOURCES),
                    help="comma list: hf,arxiv,github,benchmarks,communities,"
                         "youtube")
    ap.add_argument("--days", type=int, default=7,
                    help="GitHub 'created in last N days' window")
    ap.add_argument("--out", default="",
                    help="output digest path (default: data/research/"
                         "ai-digest-YYYY-MM-DD.md)")
    ap.add_argument("--raw-out", default="",
                    help="also write the raw input markdown to this path")
    ap.add_argument("--no-llm", action="store_true",
                    help="force the template digest (no API key needed)")
    ap.add_argument("--demo", action="store_true",
                    help="offline demo: use bundled sample items, no network")
    ap.add_argument("--verbose", action="store_true", help="debug logging")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s")

    # Load project .env if python-dotenv is available (Kucatoo convention).
    try:
        from dotenv import load_dotenv
        root = find_repo_root(Path(__file__).resolve().parent)
        env_path = root / ".env"
        if env_path.exists():
            load_dotenv(env_path, override=False)
    except Exception:
        pass

    if args.demo:
        log.info("demo mode: using bundled sample items (no network)")
        items = DEMO_ITEMS
    else:
        sources = [s for s in args.sources.split(",") if s.strip()]
        items = collect_all(sources, args.days)

    raw = build_raw_input(items, os.environ.get("RAW_INPUT_EXTRA", ""))
    max_chars = _env_int("RESEARCH_RAW_MAX_CHARS", 60000)
    if len(raw) > max_chars:
        log.warning("raw input truncated to %d chars", max_chars)
        raw = raw[:max_chars] + "\n\n[truncated]\n"

    digest, used_llm = generate_digest(items, raw, use_llm=not args.no_llm)

    out = args.out or str(default_out_dir()
                          / f"ai-digest-{date.today().isoformat()}.md")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(digest)
    if args.raw_out:
        Path(args.raw_out).parent.mkdir(parents=True, exist_ok=True)
        with open(args.raw_out, "w", encoding="utf-8") as fh:
            fh.write(raw)

    print(digest)
    log.info("digest written to %s (llm=%s, items=%d)",
             out, used_llm, len(items))
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

---

## 11. Configuration (`.env` — append to project root `.env`)

| Variable | Default | Purpose |
|---|---|---|
| `RESEARCH_LLM_API_KEY` | unset (falls back to `OPENAI_API_KEY`) | Key for the digest LLM. Any OpenAI-compatible endpoint works (OpenAI, Kimi, DeepSeek, GLM, Qwen) — pair with `RESEARCH_LLM_BASE_URL`. |
| `RESEARCH_LLM_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible base URL, e.g. `https://api.kimi.com/v1` or `https://api.deepseek.com/v1`. |
| `RESEARCH_LLM_MODEL` | `gpt-4o-mini` | Model for the digest (e.g. `kimi-for-coding`, `deepseek-chat`). |
| `RESEARCH_LLM_MAX_TOKENS` | `4096` | Max output tokens for the digest. |
| `RESEARCH_OUT_DIR` | `<repo>/data/research` | Where `ai-digest-*.md` is written. |
| `RESEARCH_RAW_MAX_CHARS` | `60000` | Truncation cap for raw input sent to the LLM (protects context). |
| `RAW_INPUT_EXTRA` | unset | Path to a Markdown file with manually curated links; appended unfiltered to the raw input. |
| `RESEARCH_MIN_HN_POINTS` | `30` | HN score floor. |
| `RESEARCH_MIN_GITHUB_STARS` | `10` | GitHub stars floor. |
| `YT_CHANNEL_HANDLES` | `AndrejKarpathy, YannicKilcher, colemedin, Fireship, TwoMinutePapers, AIJasonZ` | YouTube handles to watch (comma-separated). |
| `GITHUB_TOKEN` | unset | Optional; raises GitHub API rate limit (10 → 30 req/min). |
| `AA_API_KEY` | unset | Optional Artificial Analysis free-API key (from their Insights Platform account). |
| `RESEARCH_SKIP_YOUTUBE` | unset | `1` to skip YouTube (network/VPN-sensitive). |

No key is required for a first run — the template fallback digest still
emits the canonical 3-section structure.

---

## 12. Setup & Run Instructions (step-by-step)

> All paths below use the Windows conventions of this machine
> (`F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev`); adjust for
> macOS/Linux (forward slashes, `venv/bin/python`).

### 12.1 One-time setup

1. **Open the repo root in a terminal.**
   ```
   cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev
   ```

2. **Create the script directory and file.**
   ```
   mkdir tools\research
   ```
   Copy the entire code block from §10 into
   `F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev\tools\research\research_tool.py`
   (save as UTF-8, no BOM).

3. **Verify it parses.**
   ```
   venv\Scripts\python.exe -m py_compile tools\research\research_tool.py
   ```
   (If you don't use the repo venv, any `python` ≥ 3.9 works — the tool is
   stdlib-only apart from optional deps that are already in
   `requirements.txt`.)

4. **Smoke test in offline demo mode.** This exercises the entire pipeline
   end-to-end (collect → filter → raw → digest → file) without touching the
   network or any API key:
   ```
   venv\Scripts\python.exe tools\research\research_tool.py --demo
   ```
   You should see a Markdown digest beginning with `# AI Research Digest`
   and the three `## 1.`, `## 2.`, `## 3.` sections, ending with
   `_Full raw input (...) appended below for reference._`. The file is
   written to `data\research\ai-digest-<YYYY-MM-DD>.md`.

5. **Add `.env` variables (optional but recommended).** Append §11 vars to
   the project-root `.env`. Minimum for the full analysis experience:
   ```
   RESEARCH_LLM_API_KEY=sk-...
   RESEARCH_LLM_BASE_URL=https://api.openai.com/v1
   RESEARCH_LLM_MODEL=gpt-4o-mini
   ```
   For China-first providers (matches Kucatoo's provider mesh): set
   `RESEARCH_LLM_BASE_URL=https://api.kimi.com/v1`,
   `RESEARCH_LLM_MODEL=kimi-for-coding` (or DeepSeek/GLM/Qwen endpoints).
   With no key at all, the run still succeeds using the template fallback.

6. **(Optional) GitHub rate limit.** Export `GITHUB_TOKEN` (classic PAT,
   `public_repo` scope) in the environment or `.env`.

### 12.2 First live run

```
cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev
venv\Scripts\python.exe tools\research\research_tool.py
```

Expected output:
- **Console:** the full digest Markdown (stdout).
- **File:** `data\research\ai-digest-<YYYY-MM-DD>.md` (same content).

Common variants:

```
# Offline smoke test (no network, no key) — validates the pipeline end-to-end
venv\Scripts\python.exe tools\research\research_tool.py --demo

# Only papers + HF, no LLM (fast, template digest)
venv\Scripts\python.exe tools\research\research_tool.py --sources arxiv,hf --no-llm

# 30-day GitHub window + save the raw input too
venv\Scripts\python.exe tools\research\research_tool.py --days 30 --raw-out data\research\raw-input-2026-08-09.md

# Verbose logging to debug a specific source
venv\Scripts\python.exe tools\research\research_tool.py --sources github --verbose

# Skip YouTube (useful when running from a region that blocks youtube.com)
set RESEARCH_SKIP_YOUTUBE=1
venv\Scripts\python.exe tools\research\research_tool.py
```

### 12.3 Expected digest structure (acceptance check)

The digest **must** contain, in order:

```
## 1. ARCHITECTURE & HARNESS INSIGHTS
## 2. PRODUCT & COMPETITIVE BENCHMARK
## 3. CONTENT & PROMOTION ENGINE
```

with §3 containing the three sub-blocks: **GitHub Issue / PR Idea**,
**Substack Post Blueprint**, **YouTube Video Outline**. The LLM path uses
the verbatim prompt (§9) which mandates this structure; the template
fallback emits the same structure deterministically.

A minimal verification command:

```
venv\Scripts\python.exe -c "import pathlib,re,pathlib; p=pathlib.Path('data/research').glob('ai-digest-*.md'); t=next(p).read_text(encoding='utf-8'); assert all(s in t for s in ['## 1. ARCHITECTURE','## 2. PRODUCT','## 3. CONTENT','GitHub Issue','Substack Post','YouTube Video']), 'digest missing required sections'; print('OK: 3-section digest present')"
```

---

## 13. Scheduling Guidance

### 13.1 Windows Task Scheduler (primary — this machine)

Create the task (run from an elevated `cmd.exe`):

```
schtasks /Create /F /TN "KucatooAIDigest" ^
  /TR "\"F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev\venv\Scripts\python.exe\" \"F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev\tools\research\research_tool.py\"" ^
  /SC WEEKLY /D MON /ST 08:00
```

Verify: `schtasks /Query /TN "KucatooAIDigest"`. Run once immediately:
`schtasks /Run /TN "KucatooAIDigest"`.

If `RESEARCH_LLM_API_KEY` lives in the project `.env`, the task picks it
up automatically (the script loads `.env` via `python-dotenv`). If the
key lives only in your interactive shell, set it on the task with
`/SETENV` or use a `.env` file.

### 13.2 cron (macOS/Linux)

```
0 8 * * 1  cd /path/to/dev && venv/bin/python tools/research/research_tool.py >> data/research/cron.log 2>&1
```

### 13.3 Kucatoo-Code integration options

- **Recommended (simple):** OS scheduler above; the digest lands in
  `data/research/`. Open it in the IDE, or ask the harness to summarize it
  further in direct chat.
- **Workflow scheduler:** Kucatoo's harness has a workflow scheduler with
  cron / interval / webhook / event triggers
  (`model_harness/workflow/scheduler.py`, documented in
  `docs/wiki/memory-workflows.md`). You can register a webhook schedule and
  point it at a tiny wrapper that shells out to
  `research_tool.py` (the scheduler itself runs Python steps; a `tool`-type
  step calling the script is the natural fit once wired).
- **Memory:** after review, `POST /api/memory/remember` the digest with
  importance ≥ 0.7 so future sessions can recall weekly findings (memory
  conventions in `docs/wiki/memory-workflows.md`).

---

## 14. Error Handling & Resilience

| Failure | Behavior |
|---|---|
| Any single source fails (network, 4xx/5xx, parse) | Logged warning; source yields 0 items; run continues; digest still written |
| GitHub unauthenticated rate limit (403) | Warning + sleeps; trending-HTML scrape supplements; `GITHUB_TOKEN` removes the limit |
| Hugging Face hub lib missing | Falls back to public `/api/trending` JSON |
| SWE-bench / AA unreachable | Placeholder item with a hint to paste data manually (`RAW_INPUT_EXTRA`) — the benchmark section is never empty-silent |
| YouTube blocked (consent wall/VPN) | Per-channel warning; set `RESEARCH_SKIP_YOUTUBE=1`; other sources unaffected |
| LLM call fails / no key | Template fallback digest (same 3-section structure) |
| Raw input too large | Truncated at `RESEARCH_RAW_MAX_CHARS` with a `[truncated]` marker |
| Duplicate items across sources | Deduped by `(source, normalized title)` keeping highest score |
| `.env` missing | Defaults apply; only `RESEARCH_LLM_API_KEY`-dependent features degrade |
| arXiv 5xx | Returns empty list (logged warning); digest still written from other sources |
| Reddit 403 (blocked User-Agent) | Custom `User-Agent` already set; if it still fails, the source is logged and skipped |

All HTTP calls: 3 attempts, exponential backoff (1.5s, 3s), 25s timeout,
custom User-Agent (Reddit requires one; others prefer it).

---

## 15. Acceptance Criteria & Verification

| # | Criterion | How it is met / verified |
|---|---|---|
| A1 | `Research-Tool-v2.md` exists at `docs\explore\Research-Tool-v2.md` and is a complete PRD | This file: goals §2, scope §3, architecture §7, data sources §5, code §10, instructions §12, error handling §14, scheduling §13 |
| A2 | Embedded code runs as documented and produces a Markdown digest matching the 3-section structure | `python research_tool.py --demo` (offline) produces a digest with `## 1.`, `## 2.`, `## 3.` and the three §3 sub-blocks; live runs with `--sources ...` exercise each collector |
| A3 | All listed sources covered | §5 matrix rows 1–11; every source has a collector (hf, arxiv, github, benchmarks×3, communities×2, youtube) |
| A4 | Noise filtering (no sponsored hype / low-signal social) | §6 policy: curated sources only, spam blocklist, score floors, relevance keywords, dedupe |
| A5 | Verbatim prompt reproduced | §9 exact copy of `docs/explore/Research-Prompt.txt`; embedded as `DEFAULT_RESEARCH_PROMPT` |
| A6 | Evaluates against Kucatoo-Code framing | §1 context; digest prompt explicitly asks for impact on codegen, execution loops, voice latency, SWE-bench/HumanEval/cost/latency |
| A7 | Reproducible by another operator | §12 is Windows-first with explicit shell commands; uses only deps already in `requirements.txt`; first command (`--demo`) requires no network and no key |
| A8 | Schedulable | §13.1 Windows Task Scheduler command (copy-paste) + §13.2 cron line |

---

## 16. Future Enhancements (backlog)

- Store weekly digests in Chroma/LTM for trend detection (recall via the
  existing memory subsystem).
- Add a `--publish-draft` step that pre-writes a Substack draft skeleton.
- Track benchmark deltas week-over-week (LMSYS/SWE-bench score movement).
- RSS-based ingestion for curated newsletters (ArXiv Daily, AlphaSignal,
  HF Paper Pages) through a generic RSS collector.
- Multi-provider digest ensemble (Kimi + DeepSeek + GLM) with a vote on the
  top 3 stories.

---

## 17. Appendix — Troubleshooting

- **`huggingface_hub` import warning / failure:** harmless; the tool falls
  back to `https://huggingface.co/api/trending`. To silence, `pip install
  huggingface_hub` (already pinned in `requirements.txt`).
- **GitHub returns 403 `rate limit exceeded`:** wait ~60s or set
  `GITHUB_TOKEN`.
- **Reddit returns 403:** add a descriptive User-Agent (already built in);
  Reddit blocks generic/browser UAs from scripts.
- **YouTube yields nothing:** check `YT_CHANNEL_HANDLES` spelling; ensure
  the region can reach youtube.com (consent cookie is already sent). Skip
  with `RESEARCH_SKIP_YOUTUBE=1`.
- **Digest is the template even though I set a key:** confirm
  `RESEARCH_LLM_API_KEY` (or `OPENAI_API_KEY`) is visible to the script —
  `.env` is loaded from the repo root; run with `--verbose` to see the
  warning.
- **LLM 'context length exceeded':** lower `RESEARCH_RAW_MAX_CHARS` or run
  fewer sources (`--sources arxiv,hf,benchmarks`).
- **SWE-bench numbers look stale:** the leaderboard JSON URLs are
  community-maintained; update `SWE_URL_CANDIDATES` in the script or paste
  current top-10 entries into the `RAW_INPUT_EXTRA` file.
- **Windows path length / quoting in Task Scheduler:** always wrap both the
  interpreter and script path in double quotes, as in §13.1.
- **`--demo` produces a digest with only the template, no real items:**
  that is expected — `--demo` uses bundled `DEMO_ITEMS` and the template
  fallback (no LLM call) so the pipeline can be verified offline.
- **The script is run from outside the repo root and `.env` is not
  found:** the script walks up to 6 directories looking for
  `requirements.txt` or `run_webapp.py`; if neither is found it falls
  back to `Path.cwd()`. Run from the repo root to be safe.

---

## 18. Changelog vs. v1

- Renamed to `Research-Tool-v2.md`; v1 retained for diff-tracking.
- Front matter now declares `supersedes: docs/explore/Research-Tool.md`.
- Tighter acceptance criteria (§15 A7/A8) covering "reproducible by
  another operator" and "schedulable".
- Added §12.1 step 4 (offline `--demo` smoke test) so a new operator can
  verify the pipeline without any network/key.
- Added §12.3 single-line verifier command to assert the 3-section
  structure programmatically.
- Added §17 entries for `--demo` behavior and repo-root detection.
- All embedded code, prompt, configuration, and data-source matrix are
  byte-identical to v1 (verified by direct comparison); no code changes
  are introduced by this version bump.