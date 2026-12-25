"""Embeddings for the semantic cache, topic guard and shadow comparison.

``fastembed`` runs a multilingual MiniLM (384-d, handles Hindi) in-process via ONNX. Calls from concurrent
requests are micro-batched (up to 32 texts or 3 ms) and run on a small thread pool so the event loop never blocks.
The ``hash`` backend is a deterministic character-n-gram embedding used in CI where model downloads are unwanted.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from tomato.common.config import get_settings

log = logging.getLogger(__name__)


def _lower_thread_priority() -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            k32 = ctypes.windll.kernel32
            k32.SetThreadPriority(k32.GetCurrentThread(), -2)  # THREAD_PRIORITY_LOWEST
        else:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)  # Linux: per-thread nice
    except Exception:  # pragma: no cover - best effort
        pass


class _HashModel:
    def __init__(self, dim: int):
        self.dim = dim

    def embed(self, texts: list[str]) -> list[np.ndarray]:
        out = []
        for t in texts:
            v = np.zeros(self.dim, dtype=np.float32)
            s = f"  {t.lower()}  "
            feats = [s[i : i + 3] for i in range(len(s) - 2)] + t.lower().split()
            for f in feats:
                h = int.from_bytes(hashlib.blake2b(f.encode("utf-8"), digest_size=8).digest(), "little")
                v[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
            n = np.linalg.norm(v)
            out.append(v / n if n else v)
        return out


class _FastEmbedModel:
    def __init__(self, model_name: str, cache_dir: str, threads: int | None):
        from fastembed import TextEmbedding

        self.m = TextEmbedding(model_name=model_name, cache_dir=cache_dir, threads=threads)

    def embed(self, texts: list[str]) -> list[np.ndarray]:
        vecs = list(self.m.embed(texts, batch_size=64))
        out = []
        for v in vecs:
            v = np.asarray(v, dtype=np.float32)
            n = np.linalg.norm(v)
            out.append(v / n if n else v)
        return out


class Embedder:
    def __init__(self, backend: str | None = None, max_batch: int = 32, max_wait_ms: float = 3.0, cache_size: int = 8192):
        s = get_settings()
        self.backend = backend or s.embedding_backend
        self.dim = s.embedding_dim
        self._model = None
        # Embedding is CPU-bound background work: run it at lower OS priority so the request event loop always wins.
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="embed", initializer=_lower_thread_priority)
        self._queue: asyncio.Queue | None = None
        self._task: asyncio.Task | None = None
        self._cache: OrderedDict[str, np.ndarray] = OrderedDict()
        self._cache_size = cache_size
        self.max_batch = max_batch
        self.max_wait = max_wait_ms / 1000
        self.last_batch_ms = 0.0
        self.backlog_limit = s.embedding_backlog_limit

    @property
    def overloaded(self) -> bool:
        """Backpressure signal: callers with a fallback (the semantic cache) should skip embedding."""
        return self._queue is not None and self._queue.qsize() >= self.backlog_limit

    def _load(self):
        if self._model is None:
            s = get_settings()
            if self.backend == "fastembed":
                t0 = time.perf_counter()
                self._model = _FastEmbedModel(s.embedding_model, s.fastembed_cache_dir, threads=s.embedding_threads)
                log.info("loaded embedding model %s in %.1fs", s.embedding_model, time.perf_counter() - t0)
            else:
                self._model = _HashModel(self.dim)
        return self._model

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._pool, self._load)
        await loop.run_in_executor(self._pool, lambda: self._model.embed(["warm up"]))
        self._queue = asyncio.Queue()
        self._task = asyncio.create_task(self._batcher(), name="embed-batcher")

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def _batcher(self) -> None:
        assert self._queue is not None
        loop = asyncio.get_running_loop()
        while True:
            first = await self._queue.get()
            batch = [first]
            deadline = loop.time() + self.max_wait
            while len(batch) < self.max_batch:
                timeout = deadline - loop.time()
                if timeout <= 0:
                    break
                try:
                    batch.append(await asyncio.wait_for(self._queue.get(), timeout))
                except TimeoutError:
                    break
            texts = [t for t, _ in batch]
            t0 = time.perf_counter()
            try:
                vecs = await loop.run_in_executor(self._pool, self._model.embed, texts)
                for (_, fut), v in zip(batch, vecs):
                    if not fut.done():
                        fut.set_result(v)
            except Exception as e:  # pragma: no cover
                for _, fut in batch:
                    if not fut.done():
                        fut.set_exception(e)
            self.last_batch_ms = (time.perf_counter() - t0) * 1000

    async def embed(self, text: str) -> np.ndarray:
        key = text[:2000]
        v = self._cache.get(key)
        if v is not None:
            self._cache.move_to_end(key)
            return v
        if self._queue is None:
            self._load()
            v = self._model.embed([key])[0]
        else:
            fut = asyncio.get_running_loop().create_future()
            await self._queue.put((key, fut))
            v = await fut
        self._cache[key] = v
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return v

    async def embed_many(self, texts: list[str]) -> list[np.ndarray]:
        return list(await asyncio.gather(*(self.embed(t) for t in texts)))


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))
