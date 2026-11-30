"""iCloud Photo Cleaner: browse, sort and safely mass delete iCloud Photos."""

__version__ = "0.4.0"


def _use_bundled_certificates() -> None:
    """Packaged apps can't see Python's usual certificate store, so point
    OpenSSL (and requests) at certifi's list of trusted authorities."""
    import os

    try:
        import certifi
    except ImportError:  # pragma: no cover
        return
    path = certifi.where()
    if os.path.exists(path):
        os.environ.setdefault("SSL_CERT_FILE", path)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", path)


_use_bundled_certificates()
