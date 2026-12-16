"""Relevance filter for Telegram posts that match Ada's client requests."""

from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re

LOG = logging.getLogger(__name__)
URL = re.compile(r"\b(?:https?://|www\.|t\.me/)\S+", re.I)
DEFAULT_FILTERS = Path(__file__).with_name("filters.json")


def _load_defaults() -> dict:
    data = json.loads(DEFAULT_FILTERS.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("filters.json must contain a JSON object")
    return data


DEFAULTS = _load_defaults()
DEFAULT_SERVICES = tuple(DEFAULTS["services"])
DEFAULT_INTENT = tuple(DEFAULTS["intent"])
DEFAULT_EXCLUDE = tuple(DEFAULTS["exclude"])
DEFAULT_PROVIDERS = tuple(DEFAULTS["providers"])
DEFAULT_MIN_SCORE = int(DEFAULTS["min_score"])
DEFAULT_REQUIRE_INTENT = bool(DEFAULTS["require_intent"])
DEFAULT_REQUIRE_SERVICE = bool(DEFAULTS.get("require_service", True))
DEFAULT_MAX_LENGTH = int(DEFAULTS.get("max_length", 0))
DEFAULT_BUDGET = tuple(DEFAULTS.get("budget", ()))
DEFAULT_SPEC = tuple(DEFAULTS.get("spec", ()))
DEFAULT_REQUIRE_BUDGET = bool(DEFAULTS.get("require_budget", False))


def normalize(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def _compile(term: str) -> re.Pattern[str]:
    normalized = normalize(term)
    if not normalized:
        raise ValueError("Filter terms must not be empty")
    left = r"(?<![a-zа-я0-9])"
    # Short Latin terms such as "ai", "crm" and "job" must be whole words,
    # otherwise "ai" would match "said" and "job" would match "jobless".
    right = r"(?![a-zа-я0-9])" if normalized == "ии" or normalized.endswith(" ли") or re.fullmatch(r"[a-z]{1,3}", normalized) else ""
    return re.compile(left + re.escape(normalized) + right)


def _read_terms(config: dict, name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    value = config.get(name, list(default))
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ValueError(f"filters.{name} must be a JSON array of non-empty strings")
    return tuple(item.strip() for item in value)


@dataclass(frozen=True)
class FilterResult:
    matched: bool
    score: int
    services: tuple[str, ...]
    intents: tuple[str, ...]
    excluded: tuple[str, ...]
    providers: tuple[str, ...]
    messages: tuple[str, ...] = ()
    budgets: tuple[str, ...] = ()
    specs: tuple[str, ...] = ()

    def with_messages(self, messages) -> "FilterResult":
        return FilterResult(
            matched=self.matched, score=self.score, services=self.services,
            intents=self.intents, excluded=self.excluded, providers=self.providers,
            messages=tuple(messages), budgets=self.budgets, specs=self.specs,
        )


@dataclass(frozen=True)
class LeadFilter:
    services: tuple[str, ...] = DEFAULT_SERVICES
    intent: tuple[str, ...] = DEFAULT_INTENT
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE
    providers: tuple[str, ...] = DEFAULT_PROVIDERS
    min_score: int = DEFAULT_MIN_SCORE
    require_intent: bool = DEFAULT_REQUIRE_INTENT
    require_service: bool = DEFAULT_REQUIRE_SERVICE
    max_length: int = DEFAULT_MAX_LENGTH
    budget: tuple[str, ...] = DEFAULT_BUDGET
    spec: tuple[str, ...] = DEFAULT_SPEC
    require_budget: bool = DEFAULT_REQUIRE_BUDGET

    def __post_init__(self) -> None:
        if self.min_score < 1:
            raise ValueError("filters.min_score must be a positive integer")
        if self.max_length < 0:
            raise ValueError("filters.max_length must be a non-negative integer")
        object.__setattr__(self, "_service_patterns", tuple(_compile(term) for term in self.services))
        object.__setattr__(self, "_intent_patterns", tuple(_compile(term) for term in self.intent))
        object.__setattr__(self, "_exclude_patterns", tuple(_compile(term) for term in self.exclude))
        object.__setattr__(self, "_provider_patterns", tuple(_compile(term) for term in self.providers))
        object.__setattr__(self, "_budget_patterns", tuple(_compile(term) for term in self.budget))
        object.__setattr__(self, "_spec_patterns", tuple(_compile(term) for term in self.spec))

    @classmethod
    def from_config(cls, config: dict | None) -> "LeadFilter":
        if config is None:
            return cls()
        if not isinstance(config, dict):
            raise ValueError("filters must be a JSON object")
        merged = {**DEFAULTS, **config}
        min_score = merged["min_score"]
        if isinstance(min_score, bool) or not isinstance(min_score, int) or min_score < 1:
            raise ValueError("filters.min_score must be a positive integer")
        require_intent = merged["require_intent"]
        if not isinstance(require_intent, bool):
            raise ValueError("filters.require_intent must be a boolean")
        require_service = merged.get("require_service", DEFAULT_REQUIRE_SERVICE)
        if not isinstance(require_service, bool):
            raise ValueError("filters.require_service must be a boolean")
        max_length = merged.get("max_length", DEFAULT_MAX_LENGTH)
        if isinstance(max_length, bool) or not isinstance(max_length, int) or max_length < 0:
            raise ValueError("filters.max_length must be a non-negative integer")
        require_budget = merged.get("require_budget", DEFAULT_REQUIRE_BUDGET)
        if not isinstance(require_budget, bool):
            raise ValueError("filters.require_budget must be a boolean")
        return cls(
            services=_read_terms(merged, "services", DEFAULT_SERVICES),
            intent=_read_terms(merged, "intent", DEFAULT_INTENT),
            exclude=_read_terms(merged, "exclude", DEFAULT_EXCLUDE),
            providers=_read_terms(merged, "providers", DEFAULT_PROVIDERS),
            min_score=min_score,
            require_intent=require_intent,
            require_service=require_service,
            max_length=max_length,
            budget=_read_terms(merged, "budget", DEFAULT_BUDGET),
            spec=_read_terms(merged, "spec", DEFAULT_SPEC),
            require_budget=require_budget,
        )

    @staticmethod
    def _matched(terms: tuple[str, ...], patterns: tuple[re.Pattern[str], ...], text: str) -> tuple[str, ...]:
        return tuple(term for term, pattern in zip(terms, patterns) if pattern.search(text))

    def evaluate(self, text: str) -> FilterResult:
        normalized = normalize(URL.sub(" ", text))
        services = self._matched(self.services, self._service_patterns, normalized)
        intents = self._matched(self.intent, self._intent_patterns, normalized)
        excluded = self._matched(self.exclude, self._exclude_patterns, normalized)
        providers = self._matched(self.providers, self._provider_patterns, normalized)
        budgets = self._matched(self.budget, self._budget_patterns, normalized)
        specs = self._matched(self.spec, self._spec_patterns, normalized)
        score = len(services) + len(intents)
        messages: list[str] = []
        too_long = bool(self.max_length and len(text) > self.max_length)
        if too_long:
            messages.append(f"task too long ({len(text)} > {self.max_length})")
        if self.require_service and not bool(services):
            messages.append("no service term")
        if self.require_intent and not bool(intents):
            messages.append("no intent term")
        # Budget/spec are concreteness signals (clients often name a price or
        # attach a spec), but they are NOT required by default: many clients
        # do not know the price yet and specs are subjective. The strict
        # gate is opt-in via require_budget; guides are rejected by the
        # exclude list, the length cap and the missing demand signal.
        clear = bool(budgets or specs)
        if self.require_budget and not clear:
            messages.append("no budget or spec term")
        if score < self.min_score:
            messages.append(f"score {score} < {self.min_score}")
        if excluded:
            messages.append(f"excluded: {', '.join(excluded)}")
        if providers:
            messages.append(f"providers: {', '.join(providers)}")
        matched = (
            not excluded
            and not providers
            and (bool(services) or not self.require_service)
            and (bool(intents) or not self.require_intent)
            and (clear or not self.require_budget)
            and score >= self.min_score
            and not too_long
        )
        LOG.debug("Lead matched=%s services=%s intent=%s reasons=%s", matched, services, intents, messages)
        return FilterResult(
            matched=matched, score=score, services=services, intents=intents,
            excluded=excluded, providers=providers, messages=messages,
            budgets=budgets, specs=specs,
        )

    def match(self, text: str) -> bool:
        return self.evaluate(text).matched
