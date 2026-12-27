from urllib.parse import parse_qsl, urlencode, urlsplit

from shared.settings import settings


def database_url() -> str:
    """Neon adds channel_binding to its address, but asyncpg does not know that option."""
    parts = urlsplit(settings.database_url)
    options = [(k, v) for k, v in parse_qsl(parts.query) if k != "channel_binding"]
    return parts._replace(query=urlencode(options)).geturl()
