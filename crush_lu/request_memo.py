"""Ask the same question about a member once per page, not once per caller.

Home and Crush Connect build a page from many small rules (LuxID linked?
attended an event? blocked by whom?), and each rule asks the database itself.
One page asked some of them up to nine times. ``remember`` lets a rule keep its
answer for the rest of the page.

What keeps an answer from going stale:

- it lives for one GET or HEAD request (``RequestMemoMiddleware``). Everywhere
  else (POST, management commands, consumers, tests calling a rule directly)
  ``remember`` just reads;
- any statement on the default database that changes a row empties it. Inside a
  transaction that has written, nothing is kept until it ends, because a
  rollback would undo what was read.

Keep plain values here, or rows the page only reads. Everything the answer
depends on belongs in the key: include a profile field the rule looks at, not
only the member's id.
"""

from contextvars import ContextVar

from django.db import connection

_current = ContextVar("crush_request_memo", default=None)

# Statements that leave every row as it was. Anything else counts as a write.
_READS = ("SELECT", "SAVEPOINT", "RELEASE SAVEPOINT")


class _Memo:
    def __init__(self):
        self.answers = {}
        self.written_in_transaction = False

    def usable(self):
        if self.written_in_transaction and not connection.in_atomic_block:
            self.written_in_transaction = False
            self.answers.clear()
        return not self.written_in_transaction

    def watch(self, execute, sql, params, many, context):
        """``execute_wrapper``: forget everything once a statement writes."""
        statement = str(sql).lstrip(" \n\t(").upper()
        if statement.startswith(_READS):
            return execute(sql, params, many, context)
        try:
            result = execute(sql, params, many, context)
        except Exception:
            self.forget()
            raise
        # An UPDATE that matched nothing (Connect expires old cards on every
        # visit) changed no answer. SQLite only counts the rows of a RETURNING
        # statement once they are fetched, so its zero says nothing yet.
        changed_nothing = (
            statement.startswith(("UPDATE", "DELETE"))
            and " RETURNING " not in statement
            and context["cursor"].rowcount == 0
        )
        if not changed_nothing:
            self.forget()
        return result

    def forget(self):
        self.answers.clear()
        self.written_in_transaction = connection.in_atomic_block


def remember(key, read):
    """``read()``, or the answer this page already has for ``key``."""
    memo = _current.get()
    if memo is None or not memo.usable():
        return read()
    if key not in memo.answers:
        answer = read()
        # ``read`` may have written, or opened a transaction that did.
        if not memo.usable():
            return answer
        memo.answers[key] = answer
    return memo.answers[key]


class RequestMemoMiddleware:
    """Keep ``remember`` answers for one page view. Innermost middleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method not in ("GET", "HEAD"):
            return self.get_response(request)
        memo = _Memo()
        token = _current.set(memo)
        try:
            with connection.execute_wrapper(memo.watch):
                return self.get_response(request)
        finally:
            _current.reset(token)
