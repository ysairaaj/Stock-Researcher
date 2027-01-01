"""
Who the current request is for.

The user is set by the code that receives a request (the CLI, later the Discord
worker). It is never a tool argument, so the model cannot choose it. With no
user set, reading or writing personal data fails.
"""
from contextlib import contextmanager
from contextvars import ContextVar

LOCAL_USER = "local"

_user = ContextVar("user_id", default=None)


class NoUserError(RuntimeError):
    pass


def current_user():
    user_id = _user.get()
    if user_id is None:
        raise NoUserError("no user set; wrap the request in user_context(user_id)")
    return user_id


@contextmanager
def user_context(user_id):
    if str(user_id).startswith("_"):
        raise ValueError(f"reserved user id: {user_id!r}")
    token = _user.set(str(user_id))
    try:
        yield
    finally:
        _user.reset(token)
