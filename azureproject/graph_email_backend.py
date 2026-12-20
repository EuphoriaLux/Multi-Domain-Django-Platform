# azureproject/graph_email_backend.py
"""
Microsoft Graph API email backend for Django.
Sends emails using Microsoft Graph instead of SMTP.
"""

import base64
import functools
import logging
import os
import threading
from email.utils import parseaddr
from urllib.parse import quote
from uuid import UUID

from django.core.mail.backends.base import BaseEmailBackend
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)

# One sendMail request: connect plus read, at most 30 s in all.
GRAPH_CONNECT_TIMEOUT_SECONDS = 10
GRAPH_READ_TIMEOUT_SECONDS = 20

# Token acquisition (#925): MSAL sends at most two requests on a cold app --
# the tenant's OIDC discovery and the token request (login.microsoftonline.com
# needs no instance discovery) -- each bounded by connect plus read, with no
# retry. A warm app answers from its token cache without any request.
GRAPH_TOKEN_CONNECT_TIMEOUT_SECONDS = 5
GRAPH_TOKEN_READ_TIMEOUT_SECONDS = 5
GRAPH_TOKEN_REQUESTS = 2
GRAPH_TOKEN_TIMEOUT_SECONDS = GRAPH_TOKEN_REQUESTS * (
    GRAPH_TOKEN_CONNECT_TIMEOUT_SECONDS + GRAPH_TOKEN_READ_TIMEOUT_SECONDS
)

# One MSAL app per credential set and process, so its token cache survives
# between sends: a fresh app per send always missed the cache and paid both
# requests every time.
_msal_apps = {}
_msal_apps_lock = threading.Lock()


def _token_http_client():
    """A requests session with the (connect, read) token timeouts and none of
    MSAL's default retry, which would double a request's worst case."""
    import requests

    session = requests.Session()
    session.request = functools.partial(
        session.request,
        timeout=(GRAPH_TOKEN_CONNECT_TIMEOUT_SECONDS, GRAPH_TOKEN_READ_TIMEOUT_SECONDS),
    )
    return session


def _graph_mailbox(mailbox):
    """Resolve the MaxLooking shared mailbox without changing the MIME sender."""
    # Unrelated sites must not depend on MaxLooking's sender configuration.
    address = mailbox.casefold()
    if not address.endswith("@maxlooking.lu"):
        return mailbox
    object_id = os.getenv("MAXLOOKING_GRAPH_MAILBOX_ID")
    if not object_id:
        return mailbox
    sender = os.getenv("MAXLOOKING_DEFAULT_FROM_EMAIL", "noreply@maxlooking.lu")
    if address != parseaddr(sender)[1].casefold():
        return mailbox
    try:
        parsed = UUID(object_id)
    except ValueError:
        parsed = None
    if not parsed or not parsed.int or str(parsed) != object_id.lower():
        raise ImproperlyConfigured("MAXLOOKING_GRAPH_MAILBOX_ID must be a nonzero UUID")
    return str(parsed)


class GraphEmailBackend(BaseEmailBackend):
    """
    Email backend that uses Microsoft Graph API to send emails.
    More modern and recommended approach than SMTP for Microsoft 365.
    """

    def __init__(self, fail_silently=False, **kwargs):
        super().__init__(fail_silently=fail_silently, **kwargs)
        self.tenant_id = kwargs.get("tenant_id") or getattr(
            settings, "GRAPH_TENANT_ID", None
        )
        self.client_id = kwargs.get("client_id") or getattr(
            settings, "GRAPH_CLIENT_ID", None
        )
        self.client_secret = kwargs.get("client_secret") or getattr(
            settings, "GRAPH_CLIENT_SECRET", None
        )
        self.from_email = kwargs.get("from_email") or getattr(
            settings, "GRAPH_FROM_EMAIL", "noreply@crush.lu"
        )

        if not all([self.tenant_id, self.client_id, self.client_secret]):
            if not fail_silently:
                raise ValueError(
                    "Microsoft Graph credentials not configured. "
                    "Set GRAPH_TENANT_ID, GRAPH_CLIENT_ID, and GRAPH_CLIENT_SECRET."
                )

    def get_access_token(self):
        """Get access token using client credentials flow (app-only authentication)"""
        try:
            import msal
        except ImportError:
            raise ImportError(
                "msal package is required for Graph API email backend. "
                "Install with: pip install msal"
            )

        authority = f"https://login.microsoftonline.com/{self.tenant_id}"
        scope = ["https://graph.microsoft.com/.default"]

        key = (self.tenant_id, self.client_id, self.client_secret)
        with _msal_apps_lock:
            app = _msal_apps.get(key)
            if app is None:
                # Note: Do NOT use azure_region with client credentials flow.
                # Regional endpoints only work with managed identities, not
                # app-only auth. Using azure_region causes AADSTS100007 error.
                app = msal.ConfidentialClientApplication(
                    self.client_id,
                    authority=authority,
                    client_credential=self.client_secret,
                    http_client=_token_http_client(),
                )
                _msal_apps[key] = app

        # Try to get token from cache first
        result = app.acquire_token_silent(scope, account=None)
        if not result:
            # No cached token, acquire new one
            result = app.acquire_token_for_client(scopes=scope)

        if "access_token" in result:
            return result["access_token"]
        else:
            error = result.get(
                "error_description", result.get("error", "Unknown error")
            )
            logger.error(f"Failed to acquire Graph API access token: {error}")
            raise Exception(f"Failed to acquire access token: {error}")

    def send_messages(self, email_messages):
        """Send one or more EmailMessage objects"""
        if not email_messages:
            return 0

        try:
            token = self.get_access_token()
        except Exception as e:
            logger.error(f"Failed to get access token: {e}")
            if not self.fail_silently:
                raise
            return 0

        sent_count = 0
        for message in email_messages:
            try:
                self._send_message(message, token)
                sent_count += 1
            except Exception as e:
                logger.error(f"Failed to send email to {message.to}: {e}")
                if not self.fail_silently:
                    raise

        return sent_count

    def _send_message(self, message, token):
        """Send a complete RFC 5322 MIME message using Graph API."""
        try:
            import requests
        except ImportError:
            raise ImportError(
                "requests package is required for Graph API email backend. "
                "Install with: pip install requests"
            )

        from_email = message.from_email or self.from_email
        mailbox = _graph_mailbox(parseaddr(from_email)[1] or from_email)

        mime_message = message.message()
        # Django intentionally omits Bcc from generated MIME because SMTP uses
        # separate envelope recipients. Graph's MIME endpoint needs the header.
        if message.bcc and "Bcc" not in mime_message:
            mime_message["Bcc"] = ", ".join(message.bcc)
        # Django serialises with bare LF because smtplib rewrites the line
        # endings itself. Graph's MIME endpoint does no such rewriting, so the
        # message must already be CRLF-terminated: RFC 2045 defines a
        # quoted-printable soft line break as "=" followed by CRLF, and with a
        # bare LF the "=" swallows the next character and splits multi-byte
        # UTF-8 sequences (emoji arrive mangled, words lose a letter).
        mime_content = base64.b64encode(
            mime_message.as_bytes(policy=mime_message.policy.clone(linesep="\r\n"))
        ).decode("ascii")

        endpoint = (
            "https://graph.microsoft.com/v1.0/users/"
            f"{quote(mailbox, safe='')}/sendMail"
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "text/plain",
        }
        # (connect, read): a scalar applies to each phase, so one send could
        # take twice its value. Budgets that count a send as
        # GRAPH_SEND_TIMEOUT_SECONDS (crush_lu.api_admin_sumup) rely on the sum.
        response = requests.post(
            endpoint,
            headers=headers,
            data=mime_content,
            timeout=(GRAPH_CONNECT_TIMEOUT_SECONDS, GRAPH_READ_TIMEOUT_SECONDS),
        )

        if response.status_code not in [200, 202]:
            error_msg = response.text
            logger.error(
                f"Graph API error (status {response.status_code}): {error_msg}"
            )
            raise Exception(
                f"Failed to send email via Graph API: HTTP "
                f"{response.status_code} - {error_msg}"
            )

        logger.info(
            "Email accepted by Graph API for %s from %s; downstream delivery pending",
            message.to,
            from_email,
        )


def create_outlook_draft(subject, html_content, recipient_email, from_email=None):
    """
    Create a draft email in Outlook using Microsoft Graph API.

    Args:
        subject: Email subject
        html_content: HTML body content
        recipient_email: Recipient email address
        from_email: Sender email (defaults to CRUSH_DEFAULT_FROM_EMAIL)

    Returns:
        dict: {'success': True, 'web_link': '...'} or {'success': False, 'error': '...'}
    """
    import os
    import requests

    try:
        import msal
    except ImportError:
        return {"success": False, "error": "msal package not installed"}

    # Get Graph API credentials
    tenant_id = os.getenv("GRAPH_TENANT_ID")
    client_id = os.getenv("GRAPH_CLIENT_ID")
    client_secret = os.getenv("GRAPH_CLIENT_SECRET")
    from_email = from_email or os.getenv("CRUSH_DEFAULT_FROM_EMAIL", "noreply@crush.lu")

    if not all([tenant_id, client_id, client_secret]):
        return {"success": False, "error": "Graph API credentials not configured"}

    # Get access token
    authority = f"https://login.microsoftonline.com/{tenant_id}"
    scope = ["https://graph.microsoft.com/.default"]

    app = msal.ConfidentialClientApplication(
        client_id,
        authority=authority,
        client_credential=client_secret,
    )

    result = app.acquire_token_silent(scope, account=None)
    if not result:
        result = app.acquire_token_for_client(scopes=scope)

    if "access_token" not in result:
        error = result.get("error_description", result.get("error", "Unknown error"))
        return {"success": False, "error": f"Failed to get access token: {error}"}

    token = result["access_token"]

    # Create draft email payload
    draft_payload = {
        "subject": subject,
        "body": {"contentType": "HTML", "content": html_content},
        "toRecipients": [{"emailAddress": {"address": recipient_email}}],
    }

    # Create draft via Graph API
    endpoint = f"https://graph.microsoft.com/v1.0/users/{from_email}/messages"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    response = requests.post(endpoint, headers=headers, json=draft_payload, timeout=30)

    if response.status_code in [200, 201]:
        data = response.json()
        # Get the web link to open in Outlook
        web_link = data.get("webLink", "")
        message_id = data.get("id", "")

        logger.info(
            f"Draft created successfully for {recipient_email} from {from_email}"
        )

        return {"success": True, "web_link": web_link, "message_id": message_id}
    else:
        error_msg = response.text
        logger.error(
            f"Graph API draft creation error (status {response.status_code}): {error_msg}"
        )
        return {"success": False, "error": f"HTTP {response.status_code} - {error_msg}"}
