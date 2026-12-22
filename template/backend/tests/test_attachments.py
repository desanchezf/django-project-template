"""Adjuntos del asistente (common/attachments.py) y su texto en la conversación (common/assistant.py)."""

import io
import zipfile

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from common.assistant import CONTEXT_MESSAGES, model_messages


def _pdf(text: str) -> bytes:
    """PDF mínimo de una página con `text` (pypdf reconstruye la tabla xref)."""
    stream = f"BT /F1 12 Tf 72 712 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (i, body))
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))
    return out.getvalue()


def _docx(*paragraphs: str) -> bytes:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>')
    return out.getvalue()


def upload(api, name, data, content_type):
    return api.post("/api/assistant/attachments/", {"file": SimpleUploadedFile(name, data, content_type)})


@pytest.mark.django_db
def test_text_pdf_and_docx(api):
    res = upload(api, "notas.md", b"# Lista\n- pan", "text/markdown")
    assert res.status_code == 200, res.content
    assert res.json() == {"name": "notas.md", "kind": "text", "text": "# Lista\n- pan", "truncated": False}
    res = upload(api, "factura.pdf", _pdf("Total 42,50 EUR"), "application/pdf")
    assert res.status_code == 200, res.content
    assert res.json()["kind"] == "pdf" and "Total 42,50 EUR" in res.json()["text"]
    res = upload(api, "carta.docx", _docx("Hola", "Adiós"), "application/octet-stream")
    assert res.json() == {"name": "carta.docx", "kind": "docx", "text": "Hola\nAdiós", "truncated": False}


@pytest.mark.django_db
def test_images_go_to_the_vision_model(api, fake_llm):
    fake_llm.replies = ["Ticket de Mercadona: total 12,30 €."]
    res = upload(api, "ticket.jpg", b"\xff\xd8\xff fake", "image/jpeg")
    assert res.status_code == 200, res.content
    assert res.json()["kind"] == "image" and "12,30" in res.json()["text"]
    assert fake_llm.calls[0]["messages"][0]["images"] == [b"\xff\xd8\xff fake"]


@pytest.mark.django_db
def test_rejected_files(api):
    assert upload(api, "app.exe", b"MZ", "application/octet-stream").status_code == 400
    assert upload(api, "vacio.txt", b"  \n", "text/plain").status_code == 400
    assert upload(api, "roto.pdf", b"no es un pdf", "application/pdf").status_code == 400
    assert api.post("/api/assistant/attachments/", {}).status_code == 400


@pytest.mark.django_db
def test_image_without_vision_model(api):
    res = upload(api, "foto.png", b"\x89PNG fake", "image/png")
    assert res.status_code == 503


def test_only_recent_messages_carry_the_attachment_text():
    old = {"role": "user", "content": "Mira", "context": "TEXTO VIEJO", "attachments": [{"name": "a.pdf"}]}
    filler = [{"role": "assistant", "content": "ok"}] * CONTEXT_MESSAGES
    new = {"role": "user", "content": "¿Y este?", "context": "TEXTO NUEVO", "attachments": [{"name": "b.pdf"}]}
    out = model_messages([old, *filler, new])
    assert "TEXTO VIEJO" not in out[0]["content"] and "«a.pdf»" in out[0]["content"]
    assert out[-1]["content"] == "¿Y este?\n\nTEXTO NUEVO"
    assert all(set(m) == {"role", "content"} for m in out)


@pytest.mark.django_db
def test_chat_sends_the_context_and_accepts_a_message_with_only_attachments(api, fake_llm):
    fake_llm.replies = ["Son 42,50 €."]
    message = {
        "role": "user",
        "content": "",
        "context": "[Adjunto «f.pdf»]\nTotal 42,50",
        "attachments": [{"name": "f.pdf"}],
    }
    res = api.post("/api/assistant/", {"messages": [message]}, format="json")
    assert res.status_code == 200, res.content
    assert fake_llm.calls[0]["messages"][-1]["content"].endswith("Total 42,50")
    empty = api.post("/api/assistant/", {"messages": [{"role": "user", "content": " "}]}, format="json")
    assert empty.status_code == 400
