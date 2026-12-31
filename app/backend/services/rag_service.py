"""
Medical RAG Service - Production Ready Version

This module implements a Retrieval-Augmented Generation (RAG) system
for generating clinical advice based on patient vitals (heart rate).
"""

import asyncio
from datetime import datetime, timezone
from typing import Optional

from langchain_core.documents import Document
from langchain_ollama import OllamaEmbeddings, OllamaLLM
from langchain_postgres import PGVectorStore, PGEngine
from langchain_postgres.v2.indexes import DistanceStrategy

from app.utils.config import (
    DATABASE_URL,
    VECTOR_TABLE_NAME,
    MEDICAL_EMBEDDING_MODEL,
    LLM_MODEL,
)
from app import setup_logging
from app.backend.model_gateway.budget import model_budget
from app.backend.services.attempts import Measurements
from app.backend.services.prompts import ClinicalPrompts
from app.utils.retry import async_retry, RetryConfig

logger = setup_logging()

# Configuration constants
MIN_VALID_HEART_RATE = 30  # BPM
MAX_VALID_HEART_RATE = 200  # BPM
CONTEXT_MAX_LENGTH = 2000  # characters
VECTOR_SEARCH_K = 2  # number of documents to retrieve

# Retry configuration for Ollama calls
OLLAMA_RETRY_CONFIG = RetryConfig(
    max_attempts=3,
    base_delay=1.0,
    exponential_base=2.0,
    max_delay=30.0,
    jitter=True,
    retriable_exceptions=(ConnectionError, TimeoutError, OSError, RuntimeError),
)


class MedicalRAG:
    """
    Medical RAG (Retrieval-Augmented Generation) Service.

    Retrieves clinical context from vector store and generates
    medical advice using Ollama LLM based on patient vitals.

    Attributes:
        embeddings: Async embedding service for similarity search
        llm: Direct OllamaLLM when no gateway factory is supplied
        vector_store (Optional[PGVectorStore]): PostgreSQL vector store
        engine (Optional[PGEngine]): Database engine with connection pooling
        is_initialized (bool): Service initialization status
    """

    gateway = None
    _cleanup = None

    def __init__(self, *, gateway_factory=None, shared_gateway=None) -> None:
        """Initialize MedicalRAG instance with connection pooling."""
        self.db_url: str = DATABASE_URL
        self.vector_store: Optional[PGVectorStore] = None
        self._shared = shared_gateway is not None
        if gateway_factory is None and not self._shared:
            self.embeddings = OllamaEmbeddings(model=MEDICAL_EMBEDDING_MODEL)
            self.llm = OllamaLLM(model=LLM_MODEL)
            self.engine = PGEngine.from_connection_string(self.db_url)
        else:
            from sqlalchemy.ext.asyncio import create_async_engine
            from app.utils.config import OLLAMA_HOST

            if self._shared:
                if gateway_factory is not None:
                    raise ValueError("Expected a single gateway owner")
                shared_gateway.check_generation(LLM_MODEL)
                shared_gateway.check_embedding(OLLAMA_HOST, MEDICAL_EMBEDDING_MODEL)
                self.gateway = shared_gateway
            else:
                self.gateway = gateway_factory(
                    host=OLLAMA_HOST,
                    generation=LLM_MODEL,
                    embedding=MEDICAL_EMBEDDING_MODEL,
                )
            if self.gateway is None:
                raise ValueError("Expected an explicit model gateway")
            self.embeddings = self.gateway
            # from_connection_string runs implicit embeddings on a different loop.
            self.engine = PGEngine.from_engine(create_async_engine(self.db_url))
        self.is_initialized: bool = False

    async def initialize(self) -> None:
        """
        Initialize vector store during startup.

        Raises:
            RuntimeError: If initialization fails
        """
        if self.is_initialized:
            logger.debug("RAG service already initialized")
            return

        try:
            logger.info("Initializing RAG vector store...")
            self.vector_store = await PGVectorStore.create(
                engine=self.engine,
                table_name=VECTOR_TABLE_NAME,
                embedding_service=self.embeddings,
                distance_strategy=DistanceStrategy.COSINE_DISTANCE,
                id_column="langchain_id",
                content_column="content",
            )
            self.is_initialized = True
            logger.info("✅ RAG vector store initialized successfully")
        except Exception as e:
            logger.error("Failed to initialize vector store")
            raise RuntimeError("Vector store initialization failed") from e

    async def _get_store(self) -> PGVectorStore:
        """
        Get the initialized vector store.

        Returns:
            PGVectorStore: The vector store instance

        Raises:
            RuntimeError: If not initialized
        """
        if self.vector_store is None:
            raise RuntimeError("Vector store not initialized. Call initialize() first.")
        return self.vector_store

    async def retrieve_guidelines(
        self, heart_rate: int, *, observations: Measurements | None = None
    ) -> list[Document]:
        """Return matching documents without synthesizing fallback advice."""
        store = await self._get_store()
        query = f"Clinical guidelines for heart rate of {heart_rate} BPM"
        if observations is not None:
            pairs = await store.asimilarity_search_with_score(query, k=VECTOR_SEARCH_K)
            observations.observe_hits(pairs)
            return [doc for doc, _ in pairs]
        return await store.asimilarity_search(query, k=VECTOR_SEARCH_K)

    async def generate_once(
        self, prompt: str, *, observations: Measurements | None = None
    ) -> str:
        """One invocation. Durable callers own retries and error classification."""
        if self.gateway is not None:
            return await self.gateway.generate(prompt)
        if observations is not None:
            # ainvoke unwraps this first generation and discards the final packet.
            result = await self.llm.agenerate([prompt])
            generation = result.generations[0][0]
            observations.observe_generation(generation.generation_info)
            return generation.text
        return await self.llm.ainvoke(prompt)

    @async_retry(OLLAMA_RETRY_CONFIG)
    async def _call_ollama_embeddings(self, query: str) -> list[float]:
        """Call Ollama embeddings with retry logic."""
        if self.gateway is not None:
            return await self.embeddings.aembed_query(query)
        return self.embeddings.embed_query(query)

    @async_retry(OLLAMA_RETRY_CONFIG)
    async def _call_ollama_llm(self, prompt: str) -> str:
        """Call Ollama LLM with retry logic."""
        return await self.generate_once(prompt)

    def _validate_heart_rate(self, heart_rate: int) -> None:
        """
        Validate heart rate input.

        Args:
            heart_rate: Heart rate to validate

        Raises:
            ValueError: If invalid
        """
        if not isinstance(heart_rate, (int, float)):
            raise ValueError(
                f"heart_rate must be numeric, got {type(heart_rate).__name__}"
            )

        if heart_rate <= 0:
            raise ValueError(f"heart_rate must be positive, got {heart_rate}")

        if heart_rate < MIN_VALID_HEART_RATE or heart_rate > MAX_VALID_HEART_RATE:
            logger.warning("Heart rate outside configured range")

    async def get_clinical_advice(self, heart_rate: int) -> str:
        """
        Generate clinical advice based on patient heart rate.

        Args:
            heart_rate: Patient's heart rate in BPM (30-200)

        Returns:
            str: Clinical advice (1-sentence recommendation)

        Raises:
            ValueError: If heart_rate invalid
            RuntimeError: If vector store not initialized
            ConnectionError: If cannot connect to Ollama
            TimeoutError: If Ollama timeout
        """
        try:
            # Validate input
            self._validate_heart_rate(heart_rate)

            docs = await self.retrieve_guidelines(heart_rate)

            if not docs:
                logger.warning("No guideline documents found")
                return "No clinical guidelines found for this heart rate."

            # Prepare context
            context = "\n".join([doc.page_content for doc in docs])

            if len(context) > CONTEXT_MAX_LENGTH:
                context = context[:CONTEXT_MAX_LENGTH] + "..."
                logger.warning(f"Context truncated to {CONTEXT_MAX_LENGTH} characters")

            logger.debug(
                f"Retrieved {len(docs)} documents, "
                f"context length: {len(context)} characters"
            )

            # Get clinical advice
            full_prompt = ClinicalPrompts.get_clinical_advice_prompt(
                context, heart_rate
            )
            response = await self._call_ollama_llm(full_prompt)

            logger.info("Clinical advice retrieved")
            return response

        except ValueError:
            logger.error("Clinical advice validation failed")
            raise
        except Exception:
            logger.error("Clinical advice retrieval failed")
            raise

    async def health_check(self) -> dict:
        """Probe live dependencies once without reinitializing or logging details."""
        results = {"embedding_model": False, "vector_store": None, "llm_model": False}
        try:
            async with model_budget(5):
                vector = await self.embeddings.aembed_query("test")
                results["embedding_model"] = bool(vector)
                if vector:
                    results["vector_store"] = False
                    store = await self._get_store()
                    await store.asimilarity_search_by_vector(vector, k=1)
                    results["vector_store"] = True
        except Exception:
            logger.warning("RAG retrieval probe failed")

        try:
            async with model_budget(10):
                results["llm_model"] = bool(await self.generate_once("Hello"))
        except Exception:
            logger.warning("RAG inference probe failed")

        status = "healthy"
        if not all(results.values()):
            status = "degraded" if any(results.values()) else "unhealthy"
        return {
            "status": status,
            **results,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "errors": [name for name, ok in results.items() if ok is False] or None,
        }

    async def close(self) -> None:
        """Cleanup resources on shutdown."""
        if self.gateway is None or self._shared:
            await self._close_engine()
            return
        if self._cleanup is None:
            self._cleanup = asyncio.create_task(self._close_owned())
            self._cleanup.add_done_callback(self._cleanup_done)
        # Outer API / worker timeouts must report failure promptly even when
        # the client's own close or a running dependency ignores cancellation.
        await asyncio.shield(self._cleanup)

    @staticmethod
    def _cleanup_done(task):
        if task.cancelled() or task.exception() is not None:
            logger.error("Gateway RAG shutdown incomplete")

    async def _close_owned(self):
        try:
            await self.gateway.aclose()
        finally:
            await self._close_engine()

    async def _close_engine(self):
        if self.engine:
            await self.engine.close()
            logger.info("✅ RAG service engine disposed")
