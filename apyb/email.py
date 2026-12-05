import smtplib
import ssl
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

GMAIL_SMTP_SERVER = "smtp.gmail.com"
GMAIL_SMTP_PORT = 465
EMAIL_NO_REPLY = "noreply@python.org.br"


def build_message(
    from_email: str,
    to_email: str,
    subject: str,
    html_body: str,
    attachments: list[tuple[str, bytes, str]] | None = None,
) -> MIMEMultipart:
    """
    Builds an email message with the specified parameters.

    Args:
        from_email (str): The sender's email address.
        to_email (str): The recipient's email address.
        subject (str): The subject of the email.
        html_body (str): The HTML body of the email.
        attachments (list | None): (file name, content, MIME subtype) tuples, e.g.
            ("doc.pdf", b"...", "pdf").

    Returns:
        message (MIMEMultipart): The constructed email message.
    """
    message = MIMEMultipart()
    message["From"] = from_email
    message["To"] = to_email
    message["Subject"] = subject

    body_text = MIMEText(html_body, "html")
    message.attach(body_text)

    for filename, content, subtype in attachments or []:
        part = MIMEApplication(content, _subtype=subtype)
        part.add_header("Content-Disposition", "attachment", filename=filename)
        message.attach(part)
    return message


def send_email_as_no_reply(
    to_email: str,
    subject: str,
    body: str,
    smtp_password: str,
    attachments: list[tuple[str, bytes, str]] | None = None,
) -> None:
    """
    Sends an email as a no-reply email address.

    Args:
        to_email (str): The recipient's email address.
        subject (str): The subject of the email.
        body (str): The body of the email.
        smtp_password (str): The password for the SMTP server.
        attachments (list | None): See build_message.

    Returns:
        None
    """
    message = build_message(EMAIL_NO_REPLY, to_email, subject, body, attachments)

    context = ssl.create_default_context()

    with smtplib.SMTP_SSL(GMAIL_SMTP_SERVER, GMAIL_SMTP_PORT, context=context, timeout=30) as smtp:
        smtp.login(EMAIL_NO_REPLY, smtp_password)
        smtp.sendmail(EMAIL_NO_REPLY, to_email, message.as_string())
