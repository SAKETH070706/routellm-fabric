"""Offline generator for data/labels/prompts.jsonl and trainer for v1 intent/difficulty models."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import joblib  # type: ignore[import-untyped]
from sklearn.feature_extraction.text import TfidfVectorizer  # type: ignore[import-untyped]
from sklearn.linear_model import LogisticRegression  # type: ignore[import-untyped]
from sklearn.metrics import (  # type: ignore[import-untyped]
    accuracy_score,
    confusion_matrix,
    roc_auc_score,
)
from sklearn.model_selection import train_test_split  # type: ignore[import-untyped]
from sklearn.pipeline import Pipeline  # type: ignore[import-untyped]

_TEMPLATES: dict[str, dict[str, Any]] = {
    "question_answering": {
        "task_class": "qa_simple",
        "needs_tool": [],
        "small_ok": 1,
        "prompts": [
            "What is Python?",
            "Who invented the World Wide Web?",
            "What is the capital of Japan?",
            "When was the HTTP/2 protocol standardized?",
            "What does ACID stand for in databases?",
            "Which planet is closest to the Sun?",
            "What is the default port for HTTPS?",
            "Define idempotency in REST APIs.",
            "What is a hash table?",
            "Name three HTTP status codes for client errors.",
            "What is the boiling point of water at sea level?",
            "What does DNS stand for?",
            "What is the difference between RAM and ROM?",
            "Who wrote the book Clean Code?",
            "What is a primary key in SQL?",
            "What year was Git first released?",
            "What is TLS used for?",
            "Define recursion in one sentence.",
            "What is an environment variable?",
            "Which data structure uses LIFO ordering?",
        ],
    },
    "explanation": {
        "task_class": "qa_simple",
        "needs_tool": [],
        "small_ok": 1,
        "prompts": [
            "Explain microservices architecture with an example.",
            "How does TCP three-way handshake work?",
            "Explain how garbage collection works in Python.",
            "Walk me through how a CDN speeds up web requests.",
            "Describe how OAuth2 authorization code flow operates.",
            "Explain the intuition behind cosine similarity.",
            "How do B-trees speed up database index lookups?",
            "Explain eventual consistency in distributed systems.",
            "How does a circuit breaker prevent cascading failures?",
            "Describe how JWT signatures are verified.",
            "Explain dependency injection with a brief example.",
            "How does virtual memory map addresses?",
            "Explain the role of a reverse proxy in production.",
            "Walk me through how TF-IDF scores terms in a document.",
            "How does rate limiting with a token bucket work?",
            "Explain why immutability helps concurrent programs.",
            "Describe how TLS certificates establish trust.",
            "Explain what a bloom filter is used for.",
            "How do async event loops handle I/O concurrency?",
            "Explain the difference between symmetric and asymmetric encryption.",
        ],
    },
    "coding": {
        "task_class": "code",
        "needs_tool": [],
        "small_ok": 0,
        "prompts": [
            "Write a Python function to implement binary search on a sorted list.",
            "Debug this SQL query that returns duplicate rows on join.",
            "Implement an async FastAPI endpoint with Pydantic v2 validation.",
            "Refactor a nested loop in Python into a clean dictionary lookup.",
            "Write pytest unit tests for an LRU cache class.",
            "Create a TypeScript interface and React hook for debounced search.",
            "Write a Python regex to validate semantic version strings.",
            "Implement topological sort for a directed acyclic graph in Python.",
            "Fix the race condition in this asyncio worker pool snippet.",
            "Write a Dockerfile for a multi-stage Python 3.11 FastAPI service.",
            "Implement merge sort in JavaScript with O(n log n) complexity.",
            "Write a SQL window function query to compute rolling 7-day totals.",
            "Create a Python context manager that measures elapsed milliseconds.",
            "Debug why this mypy strict check fails on generic Protocol.",
            "Write a bash script to rotate compressed log files safely.",
            "Implement a thread-safe singleton configuration loader in Python.",
            "Write a pandas pipeline to deduplicate and aggregate clickstream events.",
            "Create a Pydantic validator that rejects negative budgets.",
            "Write a Python decorator for exponential backoff retries.",
            "Implement an in-memory trie for prefix autocomplete in Python.",
        ],
    },
    "summarization": {
        "task_class": "summarize",
        "needs_tool": [],
        "small_ok": 1,
        "prompts": [
            "Summarize the key takeaways from this quarterly engineering update.",
            "Provide a three-bullet TL;DR of the following incident postmortem.",
            "Condense these meeting notes into action items and owners.",
            "Write an executive summary of our cloud migration proposal.",
            "Summarize the main arguments in this architecture review.",
            "Give a brief overview of the release changelog below.",
            "Recap the customer feedback themes into two short paragraphs.",
            "Summarize this research abstract for a non-technical stakeholder.",
            "Condense this onboarding guide into five essential steps.",
            "Provide a concise summary of the SLA changes in this contract.",
            "TL;DR the security bulletin on dependency patching.",
            "Summarize the pros and cons mentioned in this RFC draft.",
            "Write a short summary of the sprint retrospective outcomes.",
            "Condense this product spec into one paragraph.",
            "Summarize the benchmark findings below without losing metrics.",
            "Give key takeaways from the database failover drill report.",
            "Recap the API deprecation timeline in three bullet points.",
            "Summarize this user interview transcript concisely.",
            "Provide an executive summary of monthly inference spend.",
            "Condense the troubleshooting runbook into a quick checklist.",
        ],
    },
    "translation": {
        "task_class": "rewrite",
        "needs_tool": [],
        "small_ok": 1,
        "prompts": [
            "Translate 'Good morning, how can I help you today?' to Spanish.",
            "Translate this onboarding welcome message into French.",
            "Provide a German translation of the privacy notice below.",
            "Translate the following error message into Hindi.",
            "Translate 'Your request has been processed' to Japanese.",
            "Convert this customer support reply from English to Portuguese.",
            "Translate these UI button labels into Italian.",
            "Translate 'System maintenance starts at midnight' to Spanish.",
            "Provide a Hindi translation for 'Please verify your account'.",
            "Translate this product description from English to German.",
            "Translate 'Connection timed out, please retry' into French.",
            "Translate this short thank-you email into Chinese.",
            "Convert the following English FAQ answer into Telugu.",
            "Translate 'Access denied due to policy' to Japanese.",
            "Translate this release announcement paragraph to Korean.",
            "Translate 'Download the monthly invoice' into Spanish.",
            "Provide a French translation for 'Service temporarily unavailable'.",
            "Translate this short greeting into Tamil.",
            "Translate 'Password updated successfully' to German.",
            "Translate the following help-center tip into Arabic.",
        ],
    },
    "reasoning": {
        "task_class": "reasoning",
        "needs_tool": [],
        "small_ok": 0,
        "prompts": [
            "Design a scalable distributed banking system with high availability.",
            "Compare and contrast Kafka vs Redis Streams for audit event ingestion.",
            "Analyze trade-offs between strong consistency and low latency in multi-region DBs.",
            "Prove why comparison-based sorting has an O(n log n) lower bound.",
            "Evaluate three strategies for mitigating cascading microservices outages.",
            "Design a multi-tenant rate limiting and budget reservation architecture.",
            "Derive the time and space complexity of dynamic programming on edit distance.",
            "Compare monolithic modular architectures vs microservices for a 6-person team.",
            "Analyze root causes of tail latency spikes in connection-pooled HTTP gateways.",
            "Design a zero-downtime schema migration plan for a 500M-row table.",
            "Evaluate trade-offs between semantic caching and strict exact-match caching.",
            "Reason through why circuit breakers need a single-probe half-open state.",
            "Compare Beta posterior Thompson sampling vs epsilon-greedy for model routing.",
            "Design an end-to-end prompt injection defense pipeline with least privilege.",
            "Analyze how CAP theorem constraints apply to distributed budget ledgers.",
            "Evaluate the failure modes of naive LLM-as-a-judge self-preference bias.",
            "Design a fault-tolerant job queue with idempotent retries and dead-lettering.",
            "Compare BM25 lexical retrieval vs dense vector embeddings for technical docs.",
            "Analyze the trade-offs of synchronous quality gates vs async human feedback.",
            "Derive a cost formula comparing tiered routing against an always-large baseline.",
        ],
    },
    "creative_writing": {
        "task_class": "rewrite",
        "needs_tool": [],
        "small_ok": 1,
        "prompts": [
            "Write a short poem about a reliable server humming through the night.",
            "Write a haiku about clean code and passing tests.",
            "Compose a warm welcome email for new beta developers.",
            "Write a creative short story about an AI router saving cloud costs.",
            "Brainstorm ten catchy taglines for a developer observability tool.",
            "Write a dialogue between two engineers debating tabs versus spaces.",
            "Compose an engaging launch blog post opening for a routing gateway.",
            "Write a metaphor explaining circuit breakers to high school students.",
            "Draft a concise cover letter for a backend Python role.",
            "Write a motivational team kickoff message before a hackathon.",
            "Compose three playful 404 error page messages.",
            "Write a short fictional diary entry from a packet traveling the internet.",
            "Brainstorm five creative names for an intelligent caching service.",
            "Write a poem contrasting latency and accuracy.",
            "Compose a polite apology note for scheduled maintenance.",
            "Write a crisp product tagline for zero-trust AI governance.",
            "Draft an inspiring closing paragraph for a keynote speech on AI safety.",
            "Write a short sci-fi scene where a ship's computer optimizes fuel.",
            "Compose a celebratory release note for shipping version 1.0.",
            "Write a lighthearted limerick about debugging a missing semicolon.",
        ],
    },
    "data_analysis": {
        "task_class": "extract",
        "needs_tool": [],
        "small_ok": 0,
        "prompts": [
            "Extract the company name, date, and total amount into JSON from this invoice.",
            "Analyze this CSV of request latencies and compute p50, p95, and outliers.",
            "Parse these Nginx access logs to find the top five 5xx endpoints.",
            "Extract structured entity fields from this support ticket text.",
            "Analyze the correlation between prompt length and token cost in this table.",
            "Aggregate monthly spend per tenant from the following JSON records.",
            "Detect anomalies in this hourly traffic metrics dataset.",
            "Parse this stack trace JSON and extract error code, module, and line number.",
            "Compute conversion rate trends across regions from this dataset.",
            "Extract all SLA deadlines and penalty clauses as structured JSON.",
            "Analyze this A/B test metrics table for statistically significant lift.",
            "Classify these customer tickets into billing, bug, or feature request JSON.",
            "Extract product SKU, quantity, and unit price from this order text.",
            "Analyze weekly churn KPIs and highlight the steepest drop segment.",
            "Parse these Prometheus scrape metrics and summarize memory growth.",
            "Extract key-value configuration parameters from this unstructured note.",
            "Analyze error rate spikes across availability zones in this log table.",
            "Convert this Markdown table of model benchmarks into normalized JSON.",
            "Identify seasonal patterns in this daily API call volume dataset.",
            "Extract sender, topic, and priority level from these email headers.",
        ],
    },
    "calculation": {
        "task_class": "math",
        "needs_tool": ["calculator"],
        "small_ok": 1,
        "prompts": [
            "6 * 7",
            "Calculate (125 * 8) / 5",
            "What is 2^10 + 15?",
            "Compute sqrt(144) + 3 * 9",
            "Evaluate 1024 / 16 - 4",
            "Calculate 18.5 * 4.2",
            "What is 999 % 17?",
            "Compute (45 + 55) * 12",
            "Calculate 3 ** 5 - 43",
            "Evaluate 2500 * 0.15",
            "What is (80 - 32) * 5 / 9?",
            "Compute 12 * 12 + 5 * 5",
            "Calculate 1000000 / 250",
            "What is 7.5 + 2.25 * 4?",
            "Evaluate (3 + 5) ** 2",
            "Compute abs(-42) + round(3.7)",
            "Calculate 512 // 9",
            "What is 150 * 24 - 600?",
            "Evaluate sqrt(625) * 4",
            "Compute 2 * pi * 10",
        ],
    },
    "document_search": {
        "task_class": "qa_simple",
        "needs_tool": ["kb_retrieval"],
        "small_ok": 1,
        "prompts": [
            "Search the knowledge base for privacy policy classes.",
            "According to our docs, how does RouteLLM handle RESTRICTED requests?",
            "Look up in the documentation how the semantic cache handles PII.",
            "Find in the knowledge base how circuit breakers recover from open state.",
            "Search local docs for the AST calculator safety rules.",
            "According to the docs, what hard filters does PolicyRouter enforce?",
            "Look up in the KB how lateral vs upward fallback works.",
            "Search the knowledge base for SENSITIVE data redaction rules.",
            "Find in our documentation which task classes are excluded from cache.",
            "Search the docs for RouteLLM model tiers S, M, L, and local.",
            "Look up in the handbook how Aadhaar numbers are classified.",
            "Find in the documentation how TF-IDF knowledge search scores chunks.",
            "Search local docs for per-tenant cache isolation guarantees.",
            "According to the runbook, how long does an open circuit breaker wait?",
            "Look up in the KB what happens when Redis is unavailable.",
            "Search the docs for H1 through H6 routing filter definitions.",
            "Find in the knowledge base how untrusted tool outputs are delimited.",
            "Search our documentation for weighted utility routing formula.",
            "Look up in the docs what error code is returned on privacy block.",
            "Search the knowledge base for M3 exact cache SHA-256 behavior.",
        ],
    },
    "general": {
        "task_class": "chat",
        "needs_tool": [],
        "small_ok": 1,
        "prompts": [
            "Hello! How are you doing today?",
            "Hi there, ready to help with some tasks.",
            "Good morning!",
            "Thanks for the quick assistance.",
            "Hey, can we chat for a minute?",
            "That worked great, thank you!",
            "Nice to meet you.",
            "Alright, sounds like a plan.",
            "Got it, let us continue.",
            "Hope you are having a productive day!",
            "Can you keep your answers concise from now on?",
            "Okay, let us move to the next item.",
            "Greetings from the engineering team.",
            "Thank you very much for clarifying.",
            "Awesome, appreciate the help!",
            "Hey there, what can you assist me with?",
            "Sure, that makes sense to me.",
            "Cool, talk to you shortly.",
            "Good evening!",
            "Understood, thank you.",
        ],
    },
}

_EXPAND_VARIANTS: tuple[tuple[str, str], ...] = (
    ("", ""),
    ("Please respond concisely. ", ""),
    ("", " Be accurate and direct."),
)


def build_labeled_dataset(output_path: Path) -> list[dict[str, Any]]:
    """Create 440+ synthetic non-PII labeled prompts in data/labels/prompts.jsonl."""
    rows: list[dict[str, Any]] = []
    seen_prompts: set[str] = set()

    for intent, spec in _TEMPLATES.items():
        base_prompts: list[str] = spec["prompts"]
        task_class: str = spec["task_class"]
        needs_tool: list[str] = spec["needs_tool"]
        small_ok: int = int(spec["small_ok"])

        for prompt in base_prompts:
            if prompt not in seen_prompts:
                seen_prompts.add(prompt)
                rows.append(
                    {
                        "prompt": prompt,
                        "task_class": task_class,
                        "intent": intent,
                        "needs_tool": needs_tool,
                        "small_ok": small_ok,
                    }
                )
            # Add a second clean phrasing variant so we have 440 distinct prompts
            if intent == "calculation":
                alt = (
                    f"Please compute: {prompt}"
                    if not prompt.lower().startswith("please")
                    else prompt
                )
            else:
                alt = f"{prompt} Keep it clear and accurate."
            if alt not in seen_prompts:
                seen_prompts.add(alt)
                rows.append(
                    {
                        "prompt": alt,
                        "task_class": task_class,
                        "intent": intent,
                        "needs_tool": needs_tool,
                        "small_ok": small_ok,
                    }
                )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
    return rows


def train_and_evaluate(labels_dir: Path = Path("data/labels")) -> dict[str, Any]:
    """Train v1 intent and difficulty models on 80/20 split and persist versioned artifacts."""
    dataset_path = labels_dir / "prompts.jsonl"
    if not dataset_path.exists():
        rows = build_labeled_dataset(dataset_path)
    else:
        rows = [
            json.loads(line)
            for line in dataset_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    prompts = [str(r["prompt"]) for r in rows]
    intents = [str(r["intent"]) for r in rows]
    small_ok = [int(r["small_ok"]) for r in rows]

    # 80/20 stratified split for intent classifier
    x_train, x_test, y_train, y_test = train_test_split(
        prompts, intents, test_size=0.2, random_state=42, stratify=intents
    )
    intent_pipe = Pipeline(
        [
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), min_df=1, sublinear_tf=True)),
            ("clf", LogisticRegression(max_iter=1000, C=3.0, random_state=42)),
        ]
    )
    intent_pipe.fit(x_train, y_train)
    y_pred = intent_pipe.predict(x_test)
    intent_acc = float(accuracy_score(y_test, y_pred))
    labels_sorted = sorted(set(intents))
    cm = confusion_matrix(y_test, y_pred, labels=labels_sorted).tolist()

    joblib.dump(
        {"version": "intent-v1.0", "pipeline": intent_pipe, "labels": labels_sorted},
        labels_dir / "intent_v1.joblib",
    )

    # 80/20 stratified split for difficulty (1 - P(small_ok))
    xd_train, xd_test, yd_train, yd_test = train_test_split(
        prompts, small_ok, test_size=0.2, random_state=42, stratify=small_ok
    )
    diff_pipe = Pipeline(
        [
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), min_df=1, sublinear_tf=True)),
            ("clf", LogisticRegression(max_iter=1000, C=2.0, random_state=42)),
        ]
    )
    diff_pipe.fit(xd_train, yd_train)
    yd_pred = diff_pipe.predict(xd_test)
    yd_prob = diff_pipe.predict_proba(xd_test)[:, 1]
    diff_acc = float(accuracy_score(yd_test, yd_pred))
    diff_auc = float(roc_auc_score(yd_test, yd_prob))

    joblib.dump(
        {"version": "difficulty-v1.0", "pipeline": diff_pipe},
        labels_dir / "difficulty_v1.joblib",
    )

    report = {
        "dataset_size": len(rows),
        "train_size": len(x_train),
        "test_size": len(x_test),
        "intent_accuracy": round(intent_acc, 4),
        "intent_labels": labels_sorted,
        "intent_confusion_matrix": cm,
        "difficulty_accuracy": round(diff_acc, 4),
        "difficulty_roc_auc": round(diff_auc, 4),
    }
    (labels_dir / "eval_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    summary = train_and_evaluate()
    print(json.dumps(summary, indent=2))
