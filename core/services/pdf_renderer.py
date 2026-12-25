"""HTML to PDF for every export.

The HTML holds text that users and models wrote, and WeasyPrint would load any
address in it from this server: a local file, or a host on DARE's own network.
So a PDF contains only what its HTML already carries.
"""

from weasyprint import HTML
from weasyprint.urls import URLFetcher


def render_pdf(html: str) -> bytes:
    embedded_only = URLFetcher(allowed_protocols=["data"])
    return HTML(string=html, url_fetcher=embedded_only).write_pdf()
