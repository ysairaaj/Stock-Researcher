"""
Personal data, always scoped to one user.

Callers use `user_store()`, which is bound to the current user. Names are
relative, "/"-separated keys such as "reports/<run_id>/report.json".
"""
from storage.base import is_safe_segment
from storage.user_store import UserStore, user_store

__all__ = ["UserStore", "user_store", "is_safe_segment"]
