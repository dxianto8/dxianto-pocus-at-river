"""Django email backend for SendGrid's v3 API (also used by password resets)."""

import json
from email.utils import getaddresses, parseaddr
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.core.mail.backends.base import BaseEmailBackend


class SendGridBackend(BaseEmailBackend):
    def __init__(self, api_key="", fail_silently=False, **kwargs):
        super().__init__(**kwargs)
        self.api_key = api_key
        self.fail_silently = fail_silently

    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages:
            if not message.recipients():
                continue
            name, address = parseaddr(message.from_email)
            personalization = {}
            for kind in ("to", "cc", "bcc"):
                recipients = [
                    {"email": email, **({"name": label} if label else {})}
                    for label, email in getaddresses(getattr(message, kind))
                    if email
                ]
                if recipients:
                    personalization[kind] = recipients
            content = [{"type": "text/plain", "value": message.body or " "}]
            for alternative in getattr(message, "alternatives", []):
                if alternative[1] == "text/html":
                    content.append({"type": "text/html", "value": alternative[0]})
            payload = {
                "personalizations": [personalization],
                "from": {"email": address, **({"name": name} if name else {})},
                "subject": message.subject,
                "content": content,
            }
            request = Request(
                "https://api.sendgrid.com/v3/mail/send",
                data=json.dumps(payload).encode(),
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urlopen(request, timeout=10) as response:
                    if response.status != 202:
                        raise RuntimeError("SendGrid did not accept the email.")
            except (HTTPError, URLError, RuntimeError):
                if not self.fail_silently:
                    raise
            else:
                sent += 1
        return sent


class SiteBackend(BaseEmailBackend):
    """
    Picks the mail service each time mail is sent, so a SendGrid key saved in the admin works
    without a redeploy: SendGrid when a key is set, otherwise SMTP (or the console in
    development). The "send from" address in Integrations replaces the default sender.
    """

    SMTP_OPTIONS = ("host", "port", "username", "password", "use_tls", "use_ssl", "timeout")

    def __init__(self, *, alias=None, **options):
        self.smtp_options = {k: options.pop(k) for k in self.SMTP_OPTIONS if k in options}
        super().__init__(alias=alias, **options)

    def _delegate(self):
        from django.conf import settings
        from django.core.mail.backends.console import EmailBackend as ConsoleBackend
        from django.core.mail.backends.smtp import EmailBackend as SmtpBackend

        from . import integrations

        key = integrations.get("SENDGRID_API_KEY")
        if key:
            return SendGridBackend(api_key=key)
        if settings.DEBUG:
            return ConsoleBackend(alias=self.alias)
        return SmtpBackend(alias=self.alias, **self.smtp_options)

    def send_messages(self, email_messages):
        from django.conf import settings

        from . import integrations

        sender = integrations.get("DEFAULT_FROM_EMAIL")
        for message in email_messages:
            if message.from_email == settings.DEFAULT_FROM_EMAIL and sender:
                message.from_email = sender
        return self._delegate().send_messages(email_messages)
