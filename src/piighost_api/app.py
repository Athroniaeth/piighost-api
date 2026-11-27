"""Litestar application with PII anonymization API routes.

The routes serve the contract the piighost ``PIIGhostClient`` calls, so a remote
``ThreadAnonymizationPipeline`` drives this server exactly like a local pipeline:

* ``POST /v1/anonymize`` -> ``{anonymized_text, entities}``
* ``POST /v1/anonymize/corrected`` -> ``{anonymized_text}``
* ``POST /v1/deanonymize`` -> ``{text}``
* ``DELETE /v1/threads/{id}`` -> ``{messages, detections}``

plus a detection preview and health/labels endpoints for human consumers.
"""

import logging
import os
import re
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from importlib.metadata import version as _pkg_version
from pathlib import Path

from typing import cast

import msgspec
from keyshield import ApiKeyService
from keyshield.hasher.argon2 import Argon2ApiKeyHasher
from keyshield.repositories.in_memory import InMemoryApiKeyRepository
from litestar import Litestar, delete, get, post
from litestar.exceptions import HTTPException
from litestar.openapi import OpenAPIConfig

from piighost.catalog import pull as pull_catalog
from piighost.config import PipelineConfig, load_config
from piighost.config.models.memory import InMemoryConfig
from piighost.conversation_memory import MessageRole
from piighost.exceptions import StaleCorrectionError
from piighost.models import Detection, Entity, Span
from piighost.pipeline.thread import ThreadAnonymizationPipeline

from piighost_api.auth import AuthState, create_auth_guard
from piighost_api.observation import configure_observation
from piighost_api.reversible import require_reversible
from piighost_api.routes._anthropic_shape import DEFAULT_PLACEHOLDER_NOTE
from piighost_api.routes.anthropic import build_anthropic_router
from piighost_api.routes.openai import build_openai_router

logger = logging.getLogger(__name__)

API_VERSION = _pkg_version("piighost-api")


# ------------------------------------------------------------------
# msgspec request/response structs
# ------------------------------------------------------------------


class DetectionSchema(msgspec.Struct):
    text: str
    label: str
    start_pos: int
    end_pos: int
    confidence: float


class EntitySchema(msgspec.Struct):
    label: str
    placeholder: str
    detections: list[DetectionSchema]


class CorrectedDetectionSchema(msgspec.Struct):
    """A detection as produced by ``piighost.models.Detection.to_dict()``."""

    text: str
    label: str
    start: int
    end: int
    confidence: float


class DetectRequest(msgspec.Struct):
    text: str
    thread_id: str = "default"


class AnonymizeRequest(msgspec.Struct):
    text: str
    thread_id: str
    role: str = "user"


class AnonymizeCorrectedRequest(msgspec.Struct):
    text: str
    detections: list[CorrectedDetectionSchema]
    thread_id: str


class DeanonymizeRequest(msgspec.Struct):
    text: str
    thread_id: str


class AnonymizeResponse(msgspec.Struct):
    anonymized_text: str
    entities: list[EntitySchema]


class AnonymizeCorrectedResponse(msgspec.Struct):
    anonymized_text: str


class DeanonymizeResponse(msgspec.Struct):
    text: str


class DetectResponse(msgspec.Struct):
    entities: list[EntitySchema]


class ForgetResponse(msgspec.Struct):
    messages: int
    detections: int


class ThreadTokensResponse(msgspec.Struct):
    tokens: dict[str, str]


class IndexResponse(msgspec.Struct):
    name: str
    version: str
    docs: str


class HealthResponse(msgspec.Struct):
    status: str
    detector: str


class LabelsResponse(msgspec.Struct):
    name: str | None
    detector: str
    labels: list[str]


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _detector_labels(config: object) -> set[str]:
    """Collect the label vocabulary a detector config can emit.

    Walks the detector config tree so the /v1/labels route can offer the full
    set of labels a human corrector may reassign. Regex labels are the pattern
    keys, inline ones plus those of each catalog group, read through the
    catalog's disk cache; NER and LLM labels are the
    declared labels, or the external keys when a raw-to-canonical mapping is
    given; a composite or chunked detector contributes its children's labels. An
    unknown detector type contributes nothing.
    """
    detector_type = getattr(config, "type", None)

    if detector_type == "regex":
        labels = set(getattr(config, "patterns", {}))
        for catalog in getattr(config, "catalogs", []):
            labels |= set(pull_catalog(catalog))
        return labels

    if detector_type == "composite":
        labels = set()
        for child in getattr(config, "detectors", []):
            labels |= _detector_labels(child)
        return labels

    if detector_type == "chunked":
        return _detector_labels(getattr(config, "detector", None))

    if detector_type == "exact":
        return set(getattr(config, "values", {}).values())

    if detector_type in ("gliner2", "spacy", "transformers", "llm"):
        labels = getattr(config, "labels", None)
        if labels is None:
            return set()
        if isinstance(labels, dict):
            return set(labels.keys())
        return set(labels)

    return set()


def _env_flag(name: str) -> bool:
    """Whether an environment variable is set to 1, true, yes or on."""
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


_EXTRA = re.compile(r"piighost\[([A-Za-z0-9_,-]+)\]")
"""The extra named by piighost's missing-package messages, pip install piighost[x]."""


class MissingExtraError(RuntimeError):
    """Raised when the configuration needs a piighost extra the server lacks."""


def _missing_extra(exc: ImportError) -> MissingExtraError | None:
    """Turn piighost's pip hint into one that works for this server, or None.

    piighost names the extra to install with pip. A server started from the
    Docker image installs it through EXTRA_PACKAGES or PIIGHOST_EXTRAS instead,
    so the hint names those.
    """
    match = _EXTRA.search(str(exc))
    if match is None:
        return None
    extra = match.group(1)
    return MissingExtraError(
        f"The configuration needs the piighost[{extra}] extra, which this server "
        f"does not have. In the Docker image, start the container with -e "
        f'EXTRA_PACKAGES="piighost[{extra}]", or build the image with '
        f"--build-arg PIIGHOST_EXTRAS={extra}. Outside Docker, install "
        f"piighost[{extra}] in the server's environment. ({exc})"
    )


def _thread_pipeline(config: PipelineConfig) -> ThreadAnonymizationPipeline:
    """Build the thread pipeline every route runs on.

    A catalog configuration declares no memory, and every route is thread-scoped,
    so a configuration without one is served with the in-process memory. That
    keeps the threads in one process: several workers need a shared memory,
    redis or sqlalchemy, declared in the configuration.
    """
    if config.memory is None:
        memory = InMemoryConfig(type="in_memory")
        config = config.model_copy(update={"memory": memory})
    try:
        return cast(ThreadAnonymizationPipeline, config.build())
    except ImportError as exc:
        hint = _missing_extra(exc)
        if hint is None:
            raise
        raise hint from exc


def _detection_schema(detection: Detection) -> DetectionSchema:
    """Serialize a piighost Detection to the API wire shape."""
    return DetectionSchema(
        text=detection.text,
        label=detection.label,
        start_pos=detection.span.start,
        end_pos=detection.span.end,
        confidence=detection.confidence,
    )


def _serialize_tokens(tokens: Mapping[Entity, str]) -> list[EntitySchema]:
    """Serialize an anonymization's entity-to-token mapping."""
    return [
        EntitySchema(
            label=entity.label,
            placeholder=str(token),
            detections=[_detection_schema(d) for d in entity.detections],
        )
        for entity, token in tokens.items()
    ]


def _serialize_entities_plain(entities: list[Entity]) -> list[EntitySchema]:
    """Serialize entities without placeholder tokens (for detection preview)."""
    return [
        EntitySchema(
            label=entity.label,
            placeholder="",
            detections=[_detection_schema(d) for d in entity.detections],
        )
        for entity in entities
    ]


# ------------------------------------------------------------------
# Application factory
# ------------------------------------------------------------------


def create_app(config_path: Path) -> Litestar:
    """Create and configure the Litestar application.

    Args:
        config_path: Path to a piighost TOML or JSON configuration file, or a
            catalog reference such as catalog:piighost/support-en:286909f6.

    Returns:
        A fully configured ``Litestar`` instance.
    """
    config = load_config(config_path)
    pipeline = _thread_pipeline(config)
    detector_type = config.detector.type
    # The proxies and the restoring routes need a factory whose tokens map back
    # to one value each. PIIGHOST_ONE_WAY drops those routes, which lets a
    # one-way factory such as redact serve detect and anonymize alone.
    one_way = _env_flag("PIIGHOST_ONE_WAY")
    if not one_way:
        require_reversible(pipeline)
    openai_upstream = os.getenv("PIIGHOST_OPENAI_UPSTREAM", "https://api.openai.com/v1")
    anthropic_upstream = os.getenv(
        "PIIGHOST_ANTHROPIC_UPSTREAM", "https://api.anthropic.com/v1"
    )
    # The developer writes the system prompt, so it reaches the provider in clear
    # unless these opt in to de-identifying it.
    openai_anonymize_system = _env_flag("PIIGHOST_OPENAI_ANONYMIZE_SYSTEM")
    anthropic_anonymize_system = _env_flag("PIIGHOST_ANTHROPIC_ANONYMIZE_SYSTEM")
    # Off by default: any system-prompt change breaks the client-fingerprint
    # validation some accounts enforce, so the upstream rejects the request. Set
    # the env to "default" for the built-in note, or to custom text, only on
    # accounts that tolerate a modified system prompt.
    raw_note = os.getenv("PIIGHOST_ANTHROPIC_PLACEHOLDER_NOTE", "")
    if raw_note == "default":
        placeholder_note = DEFAULT_PLACEHOLDER_NOTE
    else:
        placeholder_note = raw_note or None
    # "user" injects the note into the first user message instead of the system
    # prompt, for accounts that reject a modified system prompt.
    note_placement = os.getenv("PIIGHOST_ANTHROPIC_NOTE_PLACEMENT", "system")

    if configure_observation():
        logger.info("Observation export enabled")

    pepper = os.getenv("SECRET_PEPPER")
    hasher = Argon2ApiKeyHasher(pepper=pepper)
    repo = InMemoryApiKeyRepository()
    svc_api_keys = ApiKeyService(repo=repo, hasher=hasher)

    # The guard is registered once at construction time (see the Litestar(...)
    # call below) and reads this mutable dict. The lifespan flips
    # ``enabled`` to True after keys load successfully; because the guard
    # captured the dict by reference, that flip is visible. Appending a guard
    # to the ``guards`` list inside the lifespan would NOT work: Litestar
    # copies and freezes per-handler guards during registration.
    auth_state: AuthState = {"enabled": False, "svc": svc_api_keys}

    @asynccontextmanager
    async def lifespan(app: Litestar) -> AsyncGenerator[None]:
        try:
            await svc_api_keys.load_dotenv()
            auth_state["enabled"] = True
            logger.info("API keys loaded, auth enabled")
        except Exception as exc:
            if not _env_flag("PIIGHOST_ALLOW_ANONYMOUS"):
                raise RuntimeError(
                    "No valid API keys found and PIIGHOST_ALLOW_ANONYMOUS is not "
                    "set. Refusing to serve PII endpoints unauthenticated; define "
                    "API_KEY_<name> entries or explicitly opt in to anonymous "
                    "mode with PIIGHOST_ALLOW_ANONYMOUS=true."
                ) from exc
            logger.warning("Anonymous mode enabled (%s), auth disabled", exc)
        logger.info(
            "Pipeline ready: %s (detector: %s)",
            config.name or "<unnamed>",
            detector_type,
        )
        yield

    # ------------------------------------------------------------------
    # Route handlers (closures over pipeline)
    # ------------------------------------------------------------------

    @get("/", exclude_from_auth=True)
    async def index() -> IndexResponse:
        return IndexResponse(
            name="piighost-api",
            version=API_VERSION,
            docs="/schema/swagger",
        )

    @get("/health", exclude_from_auth=True)
    async def health() -> HealthResponse:
        return HealthResponse(status="ok", detector=detector_type)

    @get("/v1/labels", exclude_from_auth=True)
    async def labels() -> LabelsResponse:
        vocabulary = sorted(_detector_labels(config.detector))
        return LabelsResponse(
            name=config.name,
            detector=detector_type,
            labels=vocabulary,
        )

    @post("/v1/detect")
    async def detect(data: DetectRequest) -> DetectResponse:
        detections = await pipeline.detector.detect(data.text)
        entities = pipeline.linker.link(detections)
        return DetectResponse(entities=_serialize_entities_plain(entities))

    @post("/v1/anonymize")
    async def anonymize(data: AnonymizeRequest) -> AnonymizeResponse:
        result = await pipeline.anonymize(
            data.text,
            data.thread_id,
            role=MessageRole(data.role),
        )
        return AnonymizeResponse(
            anonymized_text=result.text,
            entities=_serialize_tokens(result.tokens),
        )

    @post("/v1/anonymize/corrected")
    async def anonymize_corrected(
        data: AnonymizeCorrectedRequest,
    ) -> AnonymizeCorrectedResponse:
        detections = [
            Detection(
                span=Span(d.start, d.end),
                text=d.text,
                label=d.label,
                confidence=d.confidence,
            )
            for d in data.detections
        ]
        try:
            result = await pipeline.anonymize_corrected(
                data.text,
                data.thread_id,
                detections,
            )
        except StaleCorrectionError as exc:
            # A later message was anonymized after this one: correcting it now
            # would renumber tokens the client already gave the model. The
            # client serializes its corrections per thread, or retries.
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return AnonymizeCorrectedResponse(anonymized_text=result.text)

    @post("/v1/deanonymize")
    async def deanonymize(data: DeanonymizeRequest) -> DeanonymizeResponse:
        text = await pipeline.deanonymize(data.text, data.thread_id)
        return DeanonymizeResponse(text=text)

    @delete("/v1/threads/{thread_id:str}", status_code=200)
    async def forget_thread(thread_id: str) -> ForgetResponse:
        """Erase every trace of a conversation (right to be forgotten).

        Backed by ``ThreadAnonymizationPipeline.forget_thread``. Idempotent, and
        reports how many messages and detections were dropped.
        """
        forgotten = await pipeline.forget_thread(thread_id)
        return ForgetResponse(
            messages=forgotten.messages,
            detections=forgotten.detections,
        )

    @get("/v1/threads/{thread_id:str}/tokens")
    async def thread_tokens(thread_id: str) -> ThreadTokensResponse:
        """Return the thread's placeholder-to-value map for streaming restoration.

        Backed by ThreadAnonymizationPipeline.thread_token_map: it reads the cache
        and exposes each token with the value it restores to, so a client resolves
        a whole stream once instead of deanonymizing token by token. Auth-gated
        like the other thread routes, since it discloses the thread's real values.
        """
        token_map = await pipeline.thread_token_map(thread_id)
        return ThreadTokensResponse(tokens=token_map)

    max_body = int(os.getenv("PIIGHOST_MAX_BODY_BYTES", "1000000"))

    middleware = []
    rate_limit_env = os.getenv("PIIGHOST_RATE_LIMIT", "")
    if rate_limit_env:
        # Format: "<unit>:<count>", e.g. "minute:300".
        from litestar.middleware.rate_limit import RateLimitConfig

        valid_units = ("second", "minute", "hour", "day")
        unit, sep, count_str = rate_limit_env.partition(":")
        if not sep or unit not in valid_units:
            raise ValueError(
                "Invalid PIIGHOST_RATE_LIMIT "
                f"{rate_limit_env!r}. Expected format '<unit>:<count>' "
                f"where <unit> is one of {valid_units} and <count> is a "
                "positive integer, e.g. 'minute:300'."
            )
        try:
            count = int(count_str)
        except ValueError as exc:
            raise ValueError(
                "Invalid PIIGHOST_RATE_LIMIT "
                f"{rate_limit_env!r}. The <count> must be a positive integer, "
                f"got {count_str!r}. Expected format '<unit>:<count>', "
                "e.g. 'minute:300'."
            ) from exc
        if count <= 0:
            raise ValueError(
                "Invalid PIIGHOST_RATE_LIMIT "
                f"{rate_limit_env!r}. The <count> must be a positive integer, "
                f"got {count}. Expected format '<unit>:<count>', "
                "e.g. 'minute:300'."
            )
        middleware.append(
            RateLimitConfig(
                rate_limit=(unit, count),  # pyrefly: ignore[bad-argument-type]
                # exclude takes regex patterns; anchor them so "/" does not
                # match every path.
                exclude=["^/health$", "^/$"],
            ).middleware
        )

    route_handlers = [
        index,
        health,
        labels,
        detect,
        anonymize,
        anonymize_corrected,
        forget_thread,
    ]
    if not one_way:
        route_handlers += [
            deanonymize,
            thread_tokens,
            build_openai_router(
                pipeline, openai_upstream, anonymize_system=openai_anonymize_system
            ),
            build_anthropic_router(
                pipeline,
                anthropic_upstream,
                anonymize_system=anthropic_anonymize_system,
                placeholder_note=placeholder_note,
                note_placement=note_placement,
            ),
        ]

    return Litestar(
        route_handlers=route_handlers,
        guards=[create_auth_guard(auth_state)],
        lifespan=[lifespan],
        request_max_body_size=max_body,
        middleware=middleware,
        openapi_config=OpenAPIConfig(
            title="piighost-api",
            version=API_VERSION,
            description="REST API for piighost PII anonymization inference.",
        ),
    )
