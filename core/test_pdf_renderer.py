import base64
import re
import zlib
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.request import OpenerDirector

from django.test import SimpleTestCase, TestCase
from PIL import Image
from rest_framework.test import APIClient

from conversations.constants import SenderType
from conversations.models import Conversation, Message
from core.services.pdf_renderer import render_pdf
from dare_tools.services.artifact_pdf_generator import generate_pptx_pdf_bytes
from users.models import User
from workflows.models import Workflow, WorkflowRun, WorkflowRunStep

MARKER = "server-file-marker"
URLOPEN = "urllib.request.OpenerDirector.open"


def pdf_text(pdf: bytes) -> bytes:
    """The PDF with its compressed streams unpacked, embedded files included."""
    streams = []
    for stream in re.findall(rb"stream\r?\n(.*?)\r?\nendstream", pdf, re.S):
        try:
            streams.append(zlib.decompress(stream))
        except zlib.error:
            streams.append(stream)
    return pdf + b"".join(streams)


class RenderPdfTests(SimpleTestCase):
    """A PDF holds what its HTML carries; the renderer loads nothing itself."""

    def test_no_address_in_the_content_is_loaded(self):
        for html in (
            '<img src="{}">',
            '<a rel="attachment" href="{}">x</a>',
            '<link rel="attachment" href="{}">',
            '<link rel="stylesheet" href="{}">',
            '<style>@import "{}";</style>',
            '<style>@font-face {{ font-family: x; src: url("{}") }}</style>'
            '<p style="font-family: x">x</p>',
            '<div style="background: url({})">x</div>',
            '<object data="{}"></object>',
            '<embed src="{}">',
            '<svg width="9" height="9"><image href="{}" width="9" height="9"/></svg>',
        ):
            for address in ("http://127.0.0.1/x", "file:///etc/hosts", "ftp://h/x"):
                with self.subTest(html=html, address=address), patch(
                    URLOPEN, side_effect=AssertionError("loaded")
                ) as opened:
                    pdf = render_pdf(f"<p>Still here</p>{html.format(address)}")

                    opened.assert_not_called()
                    self.assertTrue(pdf.startswith(b"%PDF"))

    def test_an_image_inside_an_embedded_svg_is_not_loaded(self):
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9">'
            '<image href="http://127.0.0.1/x" width="9" height="9"/></svg>'
        )
        encoded = base64.b64encode(svg.encode()).decode()

        with patch(URLOPEN, autospec=True, side_effect=OpenerDirector.open) as opened:
            render_pdf(f'<img src="data:image/svg+xml;base64,{encoded}">')

        [svg_request] = [call.args[1].full_url for call in opened.call_args_list]
        self.assertTrue(svg_request.startswith("data:image/svg+xml"))

    def test_an_embedded_image_is_shown(self):
        out = BytesIO()
        Image.new("RGB", (37, 5), "red").save(out, "PNG")
        encoded = base64.b64encode(out.getvalue()).decode()

        pdf = render_pdf(f'<img src="data:image/png;base64,{encoded}">')

        self.assertIn(b"/Width 37", pdf_text(pdf))


class ExportTests(TestCase):
    """Every export goes through the renderer, whatever its content asks for."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        secret = Path(folder.name) / "secret.txt"
        secret.write_text(MARKER)
        self.link = f'<a rel="attachment" href="{secret.as_uri()}">x</a>'
        self.user = User.objects.create_user(
            email="export@example.test", password="test-only"
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _assert_safe(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(MARKER.encode(), pdf_text(response.content))

    def test_chat(self):
        chat = Conversation.active_objects.create(user=self.user, title="Chat")
        Message.active_objects.create(
            conversation=chat, sender_type=SenderType.PLAYER, message=self.link
        )

        self._assert_safe(f"/api/conversations/{chat.conversation_id}/export-pdf/")

    def test_workflow_run(self):
        workflow = Workflow.objects.create(user=self.user)
        run = WorkflowRun.active_objects.create(workflow=workflow, user=self.user)
        WorkflowRunStep.objects.create(workflow_run=run, order=1, response=self.link)

        self._assert_safe(f"/api/workflow-runs/{run.pk}/export-pdf/")

    def test_presentation(self):
        theme = {"backgroundColor": f"red }}</style>{self.link}<style>"}

        pdf = generate_pptx_pdf_bytes({"theme": theme, "slides": []})

        self.assertNotIn(MARKER.encode(), pdf_text(pdf))
