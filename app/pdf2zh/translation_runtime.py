"""Cancellable paragraph execution with bounded retries and a stall watchdog."""
from asyncio import CancelledError
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import logging
import re
from threading import Event
from time import monotonic

HTTP_TIMEOUT = (5, 20)  # connect and read inactivity limits in seconds
STALL_TIMEOUT = 90
MAX_ATTEMPTS = 3
logger = logging.getLogger(__name__)


class TranslationTimeoutError(TimeoutError):
    pass


def translate_paragraphs(translator, texts, workers, cancellation=None,
                         on_progress=None, stall_timeout=STALL_TIMEOUT):
    aborted = Event()
    translator.translation_abort_event = aborted
    translator.cancellation_event = cancellation

    def check_cancelled():
        if aborted.is_set() or (cancellation is not None and cancellation.is_set()):
            raise CancelledError("task cancelled")

    def worker(text):
        check_cancelled()
        if not text.strip() or re.match(r"^\{v\d+\}$", text):
            return text
        for attempt in range(MAX_ATTEMPTS):
            check_cancelled()
            try:
                return translator.translate(text)
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                if status is None:
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                # API translators own their bounded retries. Permanent HTTP errors
                # and rate limiting must not be retried by the outer worker.
                if (getattr(translator, "handles_retries", False)
                        or isinstance(exc, (ValueError, TypeError))
                        or (status is not None and 400 <= status < 500)
                        or attempt == MAX_ATTEMPTS - 1):
                    raise
                logger.warning("Translation request failed (%s); attempt %s/%s",
                               type(exc).__name__, attempt + 1, MAX_ATTEMPTS)
                until = monotonic() + 1
                while monotonic() < until:
                    check_cancelled()
                    aborted.wait(min(0.1, max(0, until - monotonic())))

    executor = ThreadPoolExecutor(max_workers=max(1, workers))
    futures = {}
    try:
        if on_progress:
            on_progress(0, len(texts))
        futures = {executor.submit(worker, text): i for i, text in enumerate(texts)}
        pending = set(futures)
        results = [None] * len(texts)
        last_completion = monotonic()
        completed = 0
        while pending:
            check_cancelled()
            if monotonic() - last_completion >= stall_timeout:
                raise TranslationTimeoutError("No paragraph completed within the stall limit")
            done, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
            for future in done:
                results[futures[future]] = future.result()
                completed += 1
                last_completion = monotonic()
            if done and on_progress:
                on_progress(completed, len(texts))
        return results
    finally:
        # Release the translation handler immediately, even if a third-party SDK
        # has not returned yet. Outstanding bounded requests cannot start retries
        # or write translations after they observe the cancellation flag.
        aborted.set()
        executor.shutdown(wait=False, cancel_futures=True)
