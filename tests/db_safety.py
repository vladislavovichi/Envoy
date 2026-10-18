from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def guard_test_database(test_url: str, application_url: str | None) -> None:
    def identity(url):
        host = (url.host or "localhost").lower()
        if host in {"127.0.0.1", "::1"}:
            host = "localhost"
        return host, url.port or 5432, url.database

    protected = {("postgres", 5432, "envoy_phase0"), ("localhost", 5433, "envoy_phase0")}
    try:
        test = make_url(test_url)
        if application_url:
            protected.add(identity(make_url(application_url)))
    except ArgumentError:
        raise ValueError("Valid PostgreSQL database URLs are required") from None

    if identity(test) in protected:
        raise ValueError("Tests require a separate database or PostgreSQL instance")
