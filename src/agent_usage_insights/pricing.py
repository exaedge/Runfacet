"""Local, versioned pricing profiles. No profile data leaves this process."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
import hashlib
import math
import os
from pathlib import Path
import re
import tempfile
from types import MappingProxyType
from typing import Mapping


@dataclass(frozen=True)
class ModelPrice:
    input: float
    cached_input: float
    cache_write: float
    output: float


@dataclass(frozen=True)
class PricingProfile:
    """Validated pricing data used only for local estimates."""
    source: str
    provenance: str
    schema_version: int
    profile_version: str
    currency: str
    effective_from: str
    rates: Mapping[str, ModelPrice]

    def api_view(self) -> dict[str, object]:
        return {"source": self.source, "provenance": self.provenance,
                "schema_version": self.schema_version, "profile_version": self.profile_version,
                "currency": self.currency, "effective_from": self.effective_from,
                "priced_models": len(self.rates)}


PROFILE_SCHEMA_VERSION = 1
# These caps keep aggregate estimates finite even with the adapter's maximum
# accepted token counters. They are intentionally far above published rates.
MAX_MODEL_RATES = 128
MAX_RATE_PER_MILLION_TOKENS = 1_000_000_000_000
MAX_PROFILE_BYTES = 1_048_576
MODEL_ALIASES = MappingProxyType({"gpt-5.6": "gpt-5.6-sol"})

_MODEL_NAME = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_PROFILE_KEYS = {"schema_version", "profile_version", "currency", "effective_from", "model_rates"}
_RATE_KEYS = {"input", "cached_input", "cache_write", "output"}


class PricingProfileError(ValueError):
    """A supplied local profile is invalid and was not activated."""


@dataclass(frozen=True)
class PricingProfileCheckpoint:
    """The prior in-memory and on-disk profile state for mutation rollback."""
    active: PricingProfile
    contents: bytes | None


def _error(message: str) -> PricingProfileError:
    return PricingProfileError(f"invalid pricing profile: {message}")


def _finite_nonnegative(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _error(f"{field} must be a JSON number")
    number = float(value)
    if not math.isfinite(number) or number < 0 or number > MAX_RATE_PER_MILLION_TOKENS:
        raise _error(f"{field} must be finite, non-negative, and at most {MAX_RATE_PER_MILLION_TOKENS}")
    return number


def validate_profile(payload: object) -> PricingProfile:
    """Strictly parse a user-managed profile; unknown fields are rejected."""
    if not isinstance(payload, dict) or set(payload) != _PROFILE_KEYS:
        raise _error("must contain exactly schema_version, profile_version, currency, effective_from, model_rates")
    if payload["schema_version"] != PROFILE_SCHEMA_VERSION:
        raise _error(f"schema_version must be {PROFILE_SCHEMA_VERSION}")
    version = payload["profile_version"]
    if (not isinstance(version, str) or not version.strip() or len(version) > 128
            or any(ord(character) < 32 or ord(character) == 127 for character in version)):
        raise _error("profile_version must be a non-empty printable string up to 128 characters")
    currency = payload["currency"]
    if not isinstance(currency, str) or re.fullmatch(r"[A-Z]{3}", currency) is None:
        raise _error("currency must be a three-letter uppercase code")
    effective_from = payload["effective_from"]
    if not isinstance(effective_from, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", effective_from) is None:
        raise _error("effective_from must use YYYY-MM-DD")
    try:
        date.fromisoformat(effective_from)
    except ValueError as exc:
        raise _error("effective_from must be a valid date") from exc
    raw_rates = payload["model_rates"]
    if not isinstance(raw_rates, dict) or not raw_rates or len(raw_rates) > MAX_MODEL_RATES:
        raise _error(f"model_rates must be a non-empty object with at most {MAX_MODEL_RATES} models")
    rates: dict[str, ModelPrice] = {}
    for model, raw_rate in raw_rates.items():
        if not isinstance(model, str) or _MODEL_NAME.fullmatch(model) is None:
            raise _error("model_rates keys must be safe model identifiers")
        if not isinstance(raw_rate, dict) or set(raw_rate) != _RATE_KEYS:
            raise _error(f"model_rates.{model} must contain exactly input, cached_input, cache_write, output")
        rates[model] = ModelPrice(**{field: _finite_nonnegative(raw_rate[field], f"model_rates.{model}.{field}") for field in _RATE_KEYS})
    return PricingProfile("local-profile", "local-user-managed", PROFILE_SCHEMA_VERSION,
                          version, currency, effective_from, MappingProxyType(rates))


def profile_document(profile: PricingProfile) -> dict[str, object]:
    """Return the complete editable JSON document, without provenance or paths."""
    return {"schema_version": profile.schema_version, "profile_version": profile.profile_version,
            "currency": profile.currency, "effective_from": profile.effective_from,
            "model_rates": {model: {"input": price.input, "cached_input": price.cached_input,
                                      "cache_write": price.cache_write, "output": price.output}
                            for model, price in sorted(profile.rates.items())}}


def profile_digest(profile: PricingProfile) -> str:
    return hashlib.sha256(json.dumps(profile_document(profile), sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


class PricingProfileConflict(PricingProfileError):
    """The active profile changed after the operator prepared an update."""


class PricingProfileStore:
    """Atomic local profile persistence with a safe active-profile fallback."""
    def __init__(self, path: Path) -> None:
        self.path = path
        self.active = BUNDLED_PRICING_PROFILE
        self.load()

    def load(self) -> PricingProfile:
        """Malformed disk content leaves the active profile unchanged."""
        try:
            if self.path.is_symlink() or not self.path.is_file():
                return self.active
            if self.path.stat().st_size > MAX_PROFILE_BYTES:
                return self.active
            os.chmod(self.path, 0o600)
            candidate = validate_profile(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, PricingProfileError):
            return self.active
        self.active = candidate
        return self.active

    def checkpoint(self) -> PricingProfileCheckpoint:
        """Capture regular-file bytes before a mutation; paths are never exposed."""
        try:
            if self.path.is_symlink():
                raise _error("profile path must not be a symbolic link")
            if self.path.is_file() and self.path.stat().st_size > MAX_PROFILE_BYTES:
                raise _error("profile checkpoint exceeds maximum size")
            contents = self.path.read_bytes() if self.path.is_file() else None
        except OSError as exc:
            raise _error("profile checkpoint could not be read") from exc
        return PricingProfileCheckpoint(self.active, contents)

    def _write_bytes_atomic(self, contents: bytes) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=".pricing-profile-", suffix=".json", dir=self.path.parent)
        except OSError as exc:
            raise _error("profile cannot be written") from exc
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(contents)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        except OSError as exc:
            raise _error("profile cannot be persisted") from exc
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def restore(self, checkpoint: PricingProfileCheckpoint) -> PricingProfile:
        """Restore profile file and active value after a failed DB rebuild."""
        if self.path.is_symlink():
            raise _error("profile path must not be a symbolic link")
        if checkpoint.contents is None:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise _error("profile rollback could not remove the invalid target") from exc
        else:
            self._write_bytes_atomic(checkpoint.contents)
        self.active = checkpoint.active
        return self.active

    def activate(self, payload: object) -> PricingProfile:
        """Validate before writing, then atomically replace the local profile file."""
        candidate = validate_profile(payload)
        if self.path.is_symlink():
            raise _error("profile path must not be a symbolic link")
        encoded = (json.dumps(profile_document(candidate), separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
        self._write_bytes_atomic(encoded)
        self.active = candidate
        return self.active

    def reset(self) -> PricingProfile:
        if self.path.is_symlink():
            raise _error("profile path must not be a symbolic link")
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise _error("profile cannot be removed") from exc
        self.active = BUNDLED_PRICING_PROFILE
        return self.active


def validate_catalog(payload: object) -> PricingProfile:
    """Validate an operator-reviewed catalog; URLs are provenance, never fetched."""
    from urllib.parse import urlsplit

    if not isinstance(payload, dict) or set(payload) != {"profile", "checked_at", "pricing_class", "sources"}:
        raise _error("catalog requires profile, checked_at, pricing_class, sources")
    profile = validate_profile(payload["profile"])
    if profile.currency != "USD" or payload["pricing_class"] != "standard-short-context":
        raise _error("catalog must use USD standard-short-context rates")
    if not isinstance(payload["checked_at"], str):
        raise _error("checked_at must be an ISO date")
    date.fromisoformat(payload["checked_at"])
    sources = payload["sources"]
    if not isinstance(sources, dict) or set(sources) != set(profile.rates):
        raise _error("sources must cover exactly the catalog models")
    for model, urls in sources.items():
        claude = model.startswith("claude-")
        hosts = {"platform.claude.com", "docs.anthropic.com"} if claude else {"developers.openai.com", "platform.openai.com"}
        if not isinstance(urls, list) or not 1 <= len(urls) <= 8:
            raise _error("each model needs bounded official source URLs")
        for url in urls:
            if not isinstance(url, str) or len(url) > 2048:
                raise _error("invalid source URL")
            parsed = urlsplit(url)
            if (parsed.scheme != "https" or parsed.hostname not in hosts
                    or parsed.username or parsed.password or parsed.port not in {None, 443}):
                raise _error("source URL must be official Anthropic HTTPS" if claude else "source URL must be official OpenAI HTTPS")
    return profile


CATALOG_PATH = Path(__file__).with_name("pricing-catalog.json")
_catalog_profile = validate_catalog(json.loads(CATALOG_PATH.read_text(encoding="utf-8")))
PRICE_TABLE_VERSION = _catalog_profile.profile_version
PRICE_TABLE: Mapping[str, ModelPrice] = _catalog_profile.rates
BUNDLED_PRICING_PROFILE = PricingProfile("bundled", "bundled-defaults", PROFILE_SCHEMA_VERSION,
                                        PRICE_TABLE_VERSION, "USD", _catalog_profile.effective_from, PRICE_TABLE)


def estimate_cost(model: str, *, input_tokens: int, cached_input_tokens: int,
                  cache_write_tokens: int, output_tokens: int,
                  profile: PricingProfile = BUNDLED_PRICING_PROFILE) -> float | None:
    """Return an estimate in the active profile currency, or None if unpriced."""
    # A user profile can deliberately distinguish an observed legacy model name
    # from its bundled alias. Only use the alias when no exact override exists.
    price = profile.rates.get(model)
    if price is None:
        price = profile.rates.get(MODEL_ALIASES.get(model, model))
    if price is None:
        return None
    uncached = max(input_tokens - cached_input_tokens - cache_write_tokens, 0)
    return round((uncached * price.input + cached_input_tokens * price.cached_input
                  + cache_write_tokens * price.cache_write + output_tokens * price.output)
                 / 1_000_000, 8)
