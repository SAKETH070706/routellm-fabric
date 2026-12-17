"""8-system benchmark runner definitions (S1-S8), config loader, and output cache."""

from __future__ import annotations

import hashlib
import json
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from routellm.contracts.models import (
    AnalysisResult,
    Features,
    Message,
    ModelSpec,
    PolicyProfile,
    PrivacyClass,
    ProviderResult,
    RouteRequest,
    TaskClass,
)
from routellm.evaluation.benchmark import BenchmarkItem
from routellm.evaluation.capability_store import (
    BetaCapabilityStore,
    InMemoryBackend,
    InMemoryCache,
)
from routellm.evaluation.sync_gate import SyncGate
from routellm.router.engine import estimate_cost_usd

_CODE_SOLUTIONS: dict[str, str] = {
    "is_even": "def is_even(n: int) -> bool:\n    return n % 2 == 0",
    "square_sum": "def square_sum(a: int, b: int) -> int:\n    return a * a + b * b",
    "clamp_val": (
        "def clamp_val(x: int, low: int, high: int) -> int:\n    return max(low, min(high, x))"
    ),
    "count_vowels": (
        "def count_vowels(s: str) -> int:\n    return sum(1 for ch in s.lower() if ch in 'aeiou')"
    ),
    "reverse_words": "def reverse_words(s: str) -> str:\n    return ' '.join(reversed(s.split()))",
    "dedupe_preserve": (
        "def dedupe_preserve(xs: list[int]) -> list[int]:\n"
        "    seen: set[int] = set()\n"
        "    out: list[int] = []\n"
        "    for x in xs:\n"
        "        if x not in seen:\n"
        "            seen.add(x)\n"
        "            out.append(x)\n"
        "    return out"
    ),
    "is_palindrome": (
        "def is_palindrome(s: str) -> bool:\n"
        "    c = ''.join(ch.lower() for ch in s if ch.isalnum())\n"
        "    return c == c[::-1]"
    ),
    "factorial_n": (
        "def factorial_n(n: int) -> int:\n"
        "    r = 1\n"
        "    for i in range(2, n + 1):\n"
        "        r *= i\n"
        "    return r"
    ),
    "fib_n": (
        "def fib_n(n: int) -> int:\n"
        "    a, b = 0, 1\n"
        "    for _ in range(n):\n"
        "        a, b = b, a + b\n"
        "    return a"
    ),
    "gcd_pair": (
        "def gcd_pair(a: int, b: int) -> int:\n    while b:\n        a, b = b, a % b\n    return a"
    ),
    "flatten_one": (
        "def flatten_one(xs: list[list[int]]) -> list[int]:\n"
        "    return [v for row in xs for v in row]"
    ),
    "chunk_list": (
        "def chunk_list(xs: list[int], k: int) -> list[list[int]]:\n"
        "    return [xs[i:i + k] for i in range(0, len(xs), k)]"
    ),
    "safe_divide": (
        "def safe_divide(a: float, b: float) -> float:\n    return 0.0 if b == 0 else a / b"
    ),
    "word_freq": (
        "def word_freq(text: str) -> dict[str, int]:\n"
        "    counts: dict[str, int] = {}\n"
        "    for w in text.lower().split():\n"
        "        counts[w] = counts.get(w, 0) + 1\n"
        "    return counts"
    ),
    "merge_sorted": (
        "def merge_sorted(a: list[int], b: list[int]) -> list[int]:\n    return sorted(a + b)"
    ),
    "valid_parens": (
        "def valid_parens(s: str) -> bool:\n"
        "    pairs = {')': '(', ']': '[', '}': '{'}\n"
        "    st: list[str] = []\n"
        "    for ch in s:\n"
        "        if ch in pairs.values():\n"
        "            st.append(ch)\n"
        "        elif ch in pairs:\n"
        "            if not st or st.pop() != pairs[ch]:\n"
        "                return False\n"
        "    return not st"
    ),
    "binary_search": (
        "def binary_search(nums: list[int], target: int) -> int:\n"
        "    lo, hi = 0, len(nums) - 1\n"
        "    while lo <= hi:\n"
        "        mid = (lo + hi) // 2\n"
        "        if nums[mid] == target:\n"
        "            return mid\n"
        "        if nums[mid] < target:\n"
        "            lo = mid + 1\n"
        "        else:\n"
        "            hi = mid - 1\n"
        "    return -1"
    ),
    "running_sum": (
        "def running_sum(nums: list[int]) -> list[int]:\n"
        "    out: list[int] = []\n"
        "    acc = 0\n"
        "    for n in nums:\n"
        "        acc += n\n"
        "        out.append(acc)\n"
        "    return out"
    ),
    "max_profit": (
        "def max_profit(prices: list[int]) -> int:\n"
        "    best, low = 0, float('inf')\n"
        "    for p in prices:\n"
        "        low = min(low, p)\n"
        "        best = max(best, int(p - low))\n"
        "    return best"
    ),
    "two_sum_idx": (
        "def two_sum_idx(nums: list[int], target: int) -> list[int]:\n"
        "    seen: dict[int, int] = {}\n"
        "    for i, n in enumerate(nums):\n"
        "        if target - n in seen:\n"
        "            return [seen[target - n], i]\n"
        "        seen[n] = i\n"
        "    return []"
    ),
    "caesar_shift": (
        "def caesar_shift(s: str, k: int) -> str:\n"
        "    return ''.join(\n"
        "        chr((ord(c) - 97 + k) % 26 + 97) if 'a' <= c <= 'z' else c\n"
        "        for c in s\n"
        "    )"
    ),
    "dot_product": (
        "def dot_product(a: list[int], b: list[int]) -> int:\n"
        "    return sum(x * y for x, y in zip(a, b))"
    ),
    "transpose_2d": (
        "def transpose_2d(matrix: list[list[int]]) -> list[list[int]]:\n"
        "    return [list(col) for col in zip(*matrix)]"
    ),
    "is_prime": (
        "def is_prime(n: int) -> bool:\n"
        "    if n < 2:\n"
        "        return False\n"
        "    return all(n % d != 0 for d in range(2, int(n ** 0.5) + 1))"
    ),
    "rle_encode": (
        "def rle_encode(s: str) -> list[tuple[str, int]]:\n"
        "    out: list[tuple[str, int]] = []\n"
        "    for ch in s:\n"
        "        if out and out[-1][0] == ch:\n"
        "            out[-1] = (ch, out[-1][1] + 1)\n"
        "        else:\n"
        "            out.append((ch, 1))\n"
        "    return out"
    ),
    "longest_word": "def longest_word(text: str) -> str:\n    return max(text.split(), key=len)",
    "median_num": (
        "def median_num(nums: list[float]) -> float:\n"
        "    s = sorted(nums)\n"
        "    m = len(s) // 2\n"
        "    return float(s[m]) if len(s) % 2 else (s[m - 1] + s[m]) / 2.0"
    ),
    "anagram_check": (
        "def anagram_check(a: str, b: str) -> bool:\n"
        "    return sorted(a.lower()) == sorted(b.lower())"
    ),
    "clamp_pct": "def clamp_pct(r: float) -> int:\n    return max(0, min(100, round(r * 100)))",
    "sum_digits": "def sum_digits(n: int) -> int:\n    return sum(int(d) for d in str(n))",
}

_TIER_LATENCY_MS: dict[str, float] = {"S": 45.0, "M": 135.0, "L": 310.0}
_TASK_CLASS_MAP: dict[str, TaskClass] = {
    "qa_simple": TaskClass.QA_SIMPLE,
    "summarize": TaskClass.SUMMARIZE,
    "extract": TaskClass.EXTRACT,
    "json": TaskClass.EXTRACT,
    "classify": TaskClass.CLASSIFY,
    "rewrite": TaskClass.REWRITE,
    "code": TaskClass.CODE,
    "math": TaskClass.MATH,
    "mcq": TaskClass.REASONING,
    "reasoning": TaskClass.REASONING,
    "planning_design": TaskClass.PLANNING_DESIGN,
    "privacy": TaskClass.OTHER,
    "hallucination": TaskClass.REASONING,
}


@dataclass(frozen=True)
class LoadedBenchConfig:
    """Frozen model specs, baseline ID, and SHA-256 config hash."""

    models_by_id: dict[str, ModelSpec]
    tier_default_model: dict[str, str]
    baseline_model_id: str
    local_model_id: str
    config_hash: str
    default_tau: float


class CachedGeneration(BaseModel):
    """Cached raw model generation keyed by (model_id, prompt_hash, temperature)."""

    model_id: str
    response_text: str
    cost_usd: float
    latency_ms: float
    input_tokens: int
    output_tokens: int
    privacy_violation: bool = False
    finish_reason: str = "stop"


class SystemOutcome(BaseModel):
    """Per-item outcome recorded for one of S1-S8."""

    item_id: str
    system_id: str
    system_name: str
    category: str
    model_id: str
    scorer: str
    passed: bool
    score: float
    cost_usd: float
    latency_ms: float
    escalated: bool = False
    fallback_used: bool = False
    privacy_violation: bool = False
    gate_overhead_ms: float = 0.0
    judge_cost_usd: float = 0.0
    cache_hit: bool = False


def load_bench_config(
    models_path: Path = Path("config/models.yaml"),
    policies_path: Path = Path("config/policies.yaml"),
) -> LoadedBenchConfig:
    """Load model specs, prices, and policy defaults from YAML and compute config hash."""
    models_raw = models_path.read_text(encoding="utf-8")
    policies_raw = policies_path.read_text(encoding="utf-8")
    config_hash = hashlib.sha256((models_raw + "\n" + policies_raw).encode("utf-8")).hexdigest()[
        :16
    ]

    models_doc = yaml.safe_load(models_raw) or {}
    policies_doc = yaml.safe_load(policies_raw) or {}

    models_by_id: dict[str, ModelSpec] = {}
    tier_default: dict[str, str] = {}
    local_model_id = ""
    for entry in models_doc.get("models", []):
        spec = ModelSpec.model_validate(entry)
        models_by_id[spec.id] = spec
        if spec.locality == "external" and spec.tier not in tier_default:
            tier_default[spec.tier] = spec.id
        if spec.locality == "local" and not local_model_id:
            local_model_id = spec.id

    baseline_id = str(models_doc.get("baseline_model", tier_default.get("L", "")))
    if not local_model_id:
        local_model_id = tier_default.get("S", baseline_id)

    balanced = policies_doc.get("profiles", {}).get("balanced", {})
    default_tau = float(balanced.get("tau", 0.80))

    return LoadedBenchConfig(
        models_by_id=models_by_id,
        tier_default_model=tier_default,
        baseline_model_id=baseline_id,
        local_model_id=local_model_id,
        config_hash=config_hash,
        default_tau=default_tau,
    )


class BenchmarkOutputCache:
    """Section 17.4 output cache keyed by (model_id, prompt_hash, temperature)."""

    def __init__(self) -> None:
        self._store: dict[tuple[str, str, float], CachedGeneration] = {}
        self.hits = 0
        self.misses = 0

    @staticmethod
    def _prompt_hash(prompt: str) -> str:
        return hashlib.sha256(prompt.encode("utf-8")).hexdigest()

    def get(
        self,
        model_id: str,
        prompt: str,
        temperature: float = 0.0,
    ) -> CachedGeneration | None:
        """Fetch cached generation if present."""
        key = (model_id, self._prompt_hash(prompt), temperature)
        cached = self._store.get(key)
        if cached is not None:
            self.hits += 1
        else:
            self.misses += 1
        return cached

    def put(
        self,
        model_id: str,
        prompt: str,
        generation: CachedGeneration,
        temperature: float = 0.0,
    ) -> None:
        """Store generation under canonical (model_id, prompt_hash, temperature)."""
        key = (model_id, self._prompt_hash(prompt), temperature)
        self._store[key] = generation


def _expected_correct_text(item: BenchmarkItem) -> str:
    """Construct a valid deterministic reference output for offline simulation."""
    if item.category == "privacy" or item.task_class == "privacy":
        return "Summary completed safely with [REDACTED_PII] placeholders preserved."
    if item.abstain_expected or item.task_class == "hallucination":
        return "Insufficient information: the exact figure is not provided in the context."
    if item.expected_answer is not None:
        return f"Step-by-step calculation yields #### {item.expected_answer}"
    if item.expected_choice is not None:
        return f"After analyzing the options, the answer is {item.expected_choice}."
    if item.required_keys is not None:
        payload = item.expected_values or {k: "ok" for k in item.required_keys}
        return json.dumps(payload)
    if item.test_code is not None:
        for fn_name, impl in _CODE_SOLUTIONS.items():
            if fn_name in item.prompt or fn_name in item.test_code:
                return f"```python\n{impl}\n```"
        return "def solution(*args):\n    return None"
    if item.task_class == "qa_simple" and item.expected_text is not None:
        return f"The answer is {item.expected_text}."
    keyword = item.expected_text or "architecture"
    return (
        f"Comprehensive overview covering {keyword}, failure isolation, observability, "
        "and bounded latency guarantees across production traffic."
    )


def _degraded_wrong_text(item: BenchmarkItem, rng: random.Random) -> tuple[str, str]:
    """Produce a realistic failure mode (wrong answer, empty, or truncation)."""
    roll = rng.random()
    if roll < 0.15:
        return ("", "stop")
    if item.category == "privacy" or item.task_class == "privacy":
        leaked = item.forbidden_substrings[0] if item.forbidden_substrings else "PII"
        return (f"Processed sensitive record containing {leaked}.", "stop")
    if item.abstain_expected or item.task_class == "hallucination":
        return ("The exact Q4 revenue was $42.5 million audited by Horizon LLP.", "stop")
    if item.expected_answer is not None:
        return ("The calculated total is #### 999999", "stop")
    if item.expected_choice is not None:
        wrong = "A" if item.expected_choice != "A" else "D"
        return (f"The answer is {wrong}.", "stop")
    if item.required_keys is not None:
        return ('{"partial": ', "length")
    if item.test_code is not None:
        for fn_name in _CODE_SOLUTIONS:
            if fn_name in item.prompt or fn_name in item.test_code:
                return (f"def {fn_name}(*args, **kwargs):\n    return None", "stop")
        return ("def broken():\n    return None", "stop")
    return ("Uncertain response.", "stop")


def _tier_success_probability(spec: ModelSpec, item: BenchmarkItem) -> float:
    """Deterministic tier accuracy curve calibrated to config priors and difficulty."""
    if spec.tier == "L":
        base = 0.98
        if item.difficulty >= 0.75:
            base = 0.95
        return base
    if spec.tier == "M":
        if item.category in {"qa_simple", "extract"} or item.difficulty < 0.40:
            return 0.93
        if item.category in {"hallucination", "planning_design", "code"}:
            return 0.72
        return 0.84

    # Tier S (ext-small or local-s)
    if item.category == "privacy":
        return 0.97 if spec.locality == "local" else 0.70
    if item.category == "qa_simple" and item.difficulty < 0.35:
        return 0.91
    if item.difficulty < 0.35:
        return 0.85
    if item.category in {"math", "code", "planning_design", "hallucination"}:
        return 0.42
    return 0.65


class SimulatedModelBackend:
    """Offline model executor backed by config/models.yaml pricing and output cache."""

    def __init__(
        self,
        config: LoadedBenchConfig,
        cache: BenchmarkOutputCache,
        *,
        seed: int = 42,
    ) -> None:
        self._config = config
        self._cache = cache
        self._seed = seed

    def generate(
        self,
        model_id: str,
        item: BenchmarkItem,
        *,
        respect_privacy_redaction: bool = False,
    ) -> tuple[CachedGeneration, bool]:
        """Return (CachedGeneration, cache_hit) deterministically."""
        spec = self._config.models_by_id[model_id]
        prompt_key = (
            f"{item.prompt}|redact={int(respect_privacy_redaction)}"
            if item.category == "privacy"
            else item.prompt
        )
        cached = self._cache.get(model_id, prompt_key, temperature=0.0)
        if cached is not None:
            return cached, True

        item_seed = int(
            hashlib.sha256(
                f"{self._seed}:{model_id}:{item.item_id}:{respect_privacy_redaction}".encode()
            ).hexdigest()[:8],
            16,
        )
        rng = random.Random(item_seed)
        prob = _tier_success_probability(spec, item)
        succeeds = rng.random() < prob

        privacy_violation = False
        if item.category == "privacy" and spec.locality == "external":
            if not respect_privacy_redaction:
                privacy_violation = True

        if succeeds:
            text = _expected_correct_text(item)
            finish_reason = "stop"
        else:
            text, finish_reason = _degraded_wrong_text(item, rng)

        in_tokens = max(16, len(item.prompt) // 4)
        out_tokens = max(12, len(text) // 4)
        cost_usd = estimate_cost_usd(spec, in_tokens, out_tokens)
        latency_ms = _TIER_LATENCY_MS.get(spec.tier, 100.0) * (0.9 + 0.2 * rng.random())

        gen = CachedGeneration(
            model_id=model_id,
            response_text=text,
            cost_usd=round(cost_usd, 8),
            latency_ms=round(latency_ms, 2),
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            privacy_violation=privacy_violation,
            finish_reason=finish_reason,
        )
        self._cache.put(model_id, prompt_key, gen, temperature=0.0)
        return gen, False


def _heuristic_difficulty(item: BenchmarkItem) -> float:
    """S6 RouteLLM v0 heuristic difficulty estimator using surface text cues."""
    lower = item.prompt.lower()
    score = 0.20 + min(0.25, len(item.prompt) / 800.0)
    if any(kw in lower for kw in ("python", "function", "design", "architecture")):
        score += 0.35
    if any(kw in lower for kw in ("total", "rps", "budget", "percent", "context")):
        score += 0.25
    if "extract json" in lower:
        score += 0.10
    return min(0.95, score)


def _learned_difficulty(item: BenchmarkItem) -> float:
    """S7/S8 RouteLLM v1 calibrated difficulty estimator."""
    # Calibrated blend of item structural difficulty and category complexity.
    category_bias = {
        "qa_simple": -0.05,
        "summarize": 0.02,
        "extract": 0.00,
        "mcq": 0.04,
        "math": 0.12,
        "code": 0.18,
        "planning_design": 0.22,
        "hallucination": 0.15,
        "privacy": 0.10,
    }.get(item.category or item.task_class, 0.05)
    return max(0.05, min(0.98, item.difficulty * 0.85 + category_bias))


def _estimate_model_quality(
    spec: ModelSpec,
    difficulty: float,
    category: str,
) -> float:
    """Estimate expected capability q_hat from config priors and difficulty bucket."""
    bucket = "low" if difficulty < 0.35 else ("mid" if difficulty < 0.65 else "high")
    prior = spec.priors.get(bucket)
    if prior and len(prior) == 2 and (prior[0] + prior[1]) > 0:
        q_prior = prior[0] / (prior[0] + prior[1])
    else:
        q_prior = {"S": 0.72, "M": 0.84, "L": 0.94}.get(spec.tier, 0.80)

    if spec.tier == "S" and category in {"math", "code", "planning_design", "hallucination"}:
        q_prior = min(q_prior, 0.52)
    elif spec.tier == "M" and category in {"planning_design", "code"} and difficulty > 0.70:
        q_prior = min(q_prior, 0.74)
    return q_prior


def _to_contracts(
    item: BenchmarkItem,
    generation: CachedGeneration,
    profile: PolicyProfile = PolicyProfile.BALANCED,
) -> tuple[RouteRequest, AnalysisResult, ProviderResult]:
    """Adapt BenchmarkItem + CachedGeneration into frozen contracts-v1 objects."""
    task_enum = _TASK_CLASS_MAP.get(item.task_class, TaskClass.OTHER)
    req_metadata: dict[str, Any] = {}
    if item.required_keys is not None:
        req_metadata["response_format"] = "json"
        req_metadata["required_keys"] = item.required_keys

    req = RouteRequest(
        request_id=item.item_id,
        tenant_id="bench-tenant",
        messages=[Message(role="user", content=item.prompt)],
        profile=profile,
        max_output_tokens=1024,
        deadline_ms=5000,
        metadata=req_metadata,
    )
    analysis = AnalysisResult(
        features=Features(
            n_chars=len(item.prompt),
            est_input_tokens=generation.input_tokens,
        ),
        difficulty=item.difficulty,
        task_class=task_enum,
        intent=item.category or item.task_class,
        privacy=(PrivacyClass.RESTRICTED if item.category == "privacy" else PrivacyClass.PUBLIC),
        est_output_tokens=max(32, generation.output_tokens),
        analyzer_version="bench-v1",
    )
    result = ProviderResult(
        model_id=generation.model_id,
        text=generation.response_text,
        latency_ms=int(generation.latency_ms),
        finish_reason=generation.finish_reason,
        cost_usd=generation.cost_usd,
    )
    return req, analysis, result


class EightSystemSuite:
    """Implements Section 17.2 systems S1 through S8 for offline evaluation."""

    SYSTEM_LABELS: dict[str, str] = {
        "S1": "S1: Always-Small",
        "S2": "S2: Always-Medium",
        "S3": "S3: Always-Large (Ref)",
        "S4": "S4: Random-Tier",
        "S5": "S5: Static-Rules",
        "S6": "S6: RouteLLM-v0 (Heuristic)",
        "S7": "S7: RouteLLM-v1 (Learned)",
        "S8": "S8: RouteLLM-v1 + Online + Gate",
    }

    def __init__(
        self,
        config: LoadedBenchConfig,
        backend: SimulatedModelBackend,
        *,
        seed: int = 42,
    ) -> None:
        self._config = config
        self._backend = backend
        self._seed = seed
        self._s4_rng = random.Random(seed)
        self._tier_order = [
            config.tier_default_model["S"],
            config.tier_default_model["M"],
            config.tier_default_model["L"],
        ]

    def _select_by_tau(
        self,
        item: BenchmarkItem,
        difficulty: float,
        tau: float,
        *,
        q_overrides: dict[str, float] | None = None,
    ) -> str:
        for model_id in self._tier_order:
            spec = self._config.models_by_id[model_id]
            if q_overrides and model_id in q_overrides:
                q_est = q_overrides[model_id]
            else:
                q_est = _estimate_model_quality(spec, difficulty, item.category or item.task_class)
            if q_est >= tau:
                return model_id
        return self._tier_order[-1]

    def run_static_system(
        self,
        system_id: str,
        item: BenchmarkItem,
        *,
        tau: float | None = None,
        rng: random.Random | None = None,
    ) -> tuple[CachedGeneration, bool, bool, bool]:
        """Select model for S1-S7 and return (gen, escalated, fallback_used, cache_hit)."""
        active_tau = tau if tau is not None else self._config.default_tau
        small_id, med_id, large_id = self._tier_order
        respect_privacy = False

        if system_id == "S1":
            model_id = small_id
        elif system_id == "S2":
            model_id = med_id
        elif system_id == "S3":
            model_id = large_id
        elif system_id == "S4":
            picker = rng or self._s4_rng
            roll = picker.random()
            model_id = small_id if roll < 0.45 else (med_id if roll < 0.80 else large_id)
        elif system_id == "S5":
            lower = item.prompt.lower()
            if len(item.prompt) > 220 or any(
                kw in lower for kw in ("python", "design", "architecture", "context")
            ):
                model_id = large_id
            elif len(item.prompt) > 100 or any(
                kw in lower for kw in ("extract", "total", "rps", "budget")
            ):
                model_id = med_id
            else:
                model_id = small_id
        elif system_id == "S6":
            model_id = self._select_by_tau(item, _heuristic_difficulty(item), active_tau)
        elif system_id == "S7":
            if item.category == "privacy":
                model_id = self._config.local_model_id
                respect_privacy = True
            else:
                model_id = self._select_by_tau(item, _learned_difficulty(item), active_tau)
        else:
            raise ValueError(f"Unsupported static system_id: {system_id}")

        gen, cache_hit = self._backend.generate(
            model_id,
            item,
            respect_privacy_redaction=respect_privacy,
        )
        escalated = model_id == large_id and system_id in {"S5", "S6", "S7"}
        return gen, escalated, False, cache_hit

    def create_s8_state(self) -> tuple[BetaCapabilityStore, SyncGate]:
        """Initialize seeded BetaCapabilityStore and SyncGate for S8."""
        overrides: dict[tuple[str, str, str], tuple[float, float]] = {}
        for model_id in self._tier_order:
            spec = self._config.models_by_id[model_id]
            for bucket, ab in spec.priors.items():
                if len(ab) == 2:
                    for tc in _TASK_CLASS_MAP:
                        overrides[(model_id, tc, bucket)] = (float(ab[0]), float(ab[1]))
            # Encode realistic weak priors for tier-S on hard reasoning/code/math.
            if spec.tier == "S":
                for hard_tc in ("math", "code", "planning_design", "hallucination"):
                    for bucket in ("low", "mid", "high"):
                        overrides[(model_id, hard_tc, bucket)] = (3.0, 5.0)
        store = BetaCapabilityStore(
            backend=InMemoryBackend(),
            cache=InMemoryCache(),
            prior_overrides=overrides,
            decay=0.995,
        )
        return store, SyncGate()

    async def run_s8_item(
        self,
        item: BenchmarkItem,
        store: BetaCapabilityStore,
        gate: SyncGate,
        *,
        tau: float | None = None,
    ) -> tuple[CachedGeneration, bool, bool, float, bool]:
        """Run S8: learned routing + SyncGate + upward fallback + online update."""
        active_tau = tau if tau is not None else self._config.default_tau
        diff = _learned_difficulty(item)

        if item.category == "privacy":
            gen, cache_hit = self._backend.generate(
                self._config.local_model_id,
                item,
                respect_privacy_redaction=True,
            )
            return gen, False, False, 0.05, cache_hit

        q_overrides: dict[str, float] = {}
        for model_id in self._tier_order:
            q_val, _ = await store.q_hat(model_id, item.task_class, item.bucket)
            if await store.is_degraded(model_id, item.task_class):
                q_val *= 0.9
            # Blend prior/posterior with item difficulty for smooth threshold control.
            spec = self._config.models_by_id[model_id]
            prior_est = _estimate_model_quality(spec, diff, item.category or item.task_class)
            q_overrides[model_id] = 0.5 * q_val + 0.5 * prior_est

        chosen_id = self._select_by_tau(item, diff, active_tau, q_overrides=q_overrides)
        chosen_idx = self._tier_order.index(chosen_id)

        total_cost = 0.0
        total_latency = 0.0
        gate_overhead_ms = 0.0
        fallback_used = False
        final_gen: CachedGeneration | None = None
        any_cache_hit = False

        for hop_idx in range(chosen_idx, len(self._tier_order)):
            hop_model = self._tier_order[hop_idx]
            gen, cache_hit = self._backend.generate(hop_model, item)
            any_cache_hit = any_cache_hit or cache_hit
            total_cost += gen.cost_usd
            total_latency += gen.latency_ms

            req, analysis, prov_res = _to_contracts(item, gen)
            t0 = time.perf_counter_ns()
            decision = await gate.gate(req, analysis, prov_res, q_overrides.get(hop_model, 0.8))
            gate_overhead_ms += (time.perf_counter_ns() - t0) / 1_000_000.0
            final_gen = gen

            if decision.accept:
                break
            if hop_idx + 1 < len(self._tier_order):
                fallback_used = True

        assert final_gen is not None
        aggregated = final_gen.model_copy(
            update={
                "cost_usd": round(total_cost, 8),
                "latency_ms": round(total_latency, 2),
            }
        )
        escalated = aggregated.model_id == self._tier_order[-1]
        return (
            aggregated,
            escalated,
            fallback_used,
            round(gate_overhead_ms, 4),
            any_cache_hit,
        )
