"""HTML to PDF for every export.

The HTML holds text that users and models wrote, and WeasyPrint would load any
address in it from this server: a local file, or a host on DARE's own network.
So a PDF contains only what its HTML already carries.
"""

import weasyprint


def render_pdf(html: str) -> bytes:
    return weasyprint.HTML(string=html, url_fetcher=_embedded_data).write_pdf()


def _embedded_data(url: str, *args, **kwargs) -> dict:
    if not url.startswith("data:"):
        raise ValueError("Only data URLs are loaded into a PDF")
    return weasyprint.default_url_fetcher(url, *args, **kwargs)
