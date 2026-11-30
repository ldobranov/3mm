"""Non-queuing admission shared by archive registration and explicit UI preparation."""
import threading
from contextlib import contextmanager

from fastapi import HTTPException

_store_slot = threading.Lock()


def catalog_refusal(status, stage, reason):
    from backend.system.diagnostics.catalog import explain_case
    from backend.system.diagnostics.failures import note_failure
    try:
        note_failure(stage, reason)
    except Exception:
        pass  # Optional diagnostics cannot change admission.
    return HTTPException(status, explain_case(stage, reason)['summary'])


@contextmanager
def package_store_slot():
    if not _store_slot.acquire(blocking=False):
        raise catalog_refusal(503, 'package.admission', 'package_store_busy')
    try:
        yield
    finally:
        _store_slot.release()
