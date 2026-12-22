"""Adjuntos del asistente: `POST /api/assistant/attachments/` (multipart, campo `file`) devuelve el texto del fichero
para que vaya con el mensaje. No se guarda el fichero: solo el texto, que el frontal manda en el campo `context` del
mensaje y queda en la conversación.

- PDF: el texto de las páginas (pypdf). Un PDF escaneado no tiene texto: hay que mandarlo como imagen.
- Word (.docx): el texto de los párrafos, sin dependencias (es un zip con XML).
- Texto (txt, md, csv, json, xml, html, código…): tal cual, como UTF-8.
- Imágenes: las describe el modelo de visión (LLM_VISION_MODEL o el de visión del admin) y transcribe el texto y las
  cifras que haya (tickets, facturas, capturas…). El frontal las reduce antes de subirlas.
"""

import io
import re
import zipfile
from xml.etree import ElementTree

from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from assistant import usage

from .llm import LLMUnavailable, get_llm

MAX_BYTES = 15 * 1024 * 1024
MAX_CHARS = 20_000  # texto de un adjunto que va al modelo

TEXT_EXTENSIONS = {
    "txt", "md", "markdown", "csv", "tsv", "json", "xml", "html", "htm", "log", "yaml", "yml", "ini", "toml",
    "py", "js", "ts", "tsx", "sql", "sh",
}  # fmt: skip
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}

VISION_PROMPT = (
    "Describe esta imagen para otro asistente que no puede verla. Transcribe literalmente todo el texto, cifras, "
    "fechas, importes y tablas que aparezcan (respeta el orden y las filas). Después, en una o dos frases, qué es "
    "(ticket, factura, captura de pantalla, foto…). Responde en español y no inventes nada que no se vea."
)


class AttachmentError(ValueError):
    pass


def _ext(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def kind_of(name: str, content_type: str) -> str:
    ext = _ext(name)
    if content_type in IMAGE_TYPES or ext in {"png", "jpg", "jpeg", "webp", "gif"}:
        return "image"
    if ext == "pdf" or content_type == "application/pdf":
        return "pdf"
    if ext == "docx":
        return "docx"
    if ext in TEXT_EXTENSIONS or content_type.startswith("text/"):
        return "text"
    raise AttachmentError("Tipo de fichero no admitido: adjunta imágenes, PDF, Word (.docx) o texto.")


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
    except (PdfReadError, ValueError) as exc:
        raise AttachmentError(f"No se puede leer el PDF: {exc}") from exc
    text = "\n\n".join(f"[Página {i}]\n{p}" for i, p in enumerate(pages, 1) if p)
    if not text:
        raise AttachmentError("El PDF no tiene texto (¿escaneado?): adjúntalo como imagen.")
    return text


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            root = ElementTree.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise AttachmentError("No se puede leer el documento de Word.") from exc
    paragraphs = []
    for p in root.iter(f"{W}p"):
        text = "".join(t.text or "" for t in p.iter(f"{W}t"))
        if text.strip():
            paragraphs.append(text)
    return "\n".join(paragraphs)


def plain_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise AttachmentError("No se puede leer el texto del fichero.")


def image_text(data: bytes, llm=None) -> str:
    llm = llm or get_llm()
    with usage.as_source("asistente"):
        text = llm.chat([{"role": "user", "content": VISION_PROMPT, "images": [data]}], temperature=0.1)
    if not text.strip():
        raise AttachmentError("El modelo de visión no ha devuelto nada.")
    return text.strip()


def extract(name: str, content_type: str, data: bytes, llm=None) -> dict:
    """{"name", "kind", "text", "truncated"}. Lanza AttachmentError o LLMUnavailable (imágenes)."""
    if len(data) > MAX_BYTES:
        raise AttachmentError(f"El fichero pasa de {MAX_BYTES // (1024 * 1024)} MB.")
    kind = kind_of(name, content_type or "")
    if kind == "image":
        text = image_text(data, llm)
    elif kind == "pdf":
        text = pdf_text(data)
    elif kind == "docx":
        text = docx_text(data)
    else:
        text = plain_text(data)
    text = re.sub(r"\n{3,}", "\n\n", text.replace("\x00", "")).strip()
    if not text:
        raise AttachmentError("El fichero está vacío.")
    truncated = len(text) > MAX_CHARS
    return {"name": name[:200], "kind": kind, "text": text[:MAX_CHARS], "truncated": truncated}


class AttachmentView(APIView):
    parser_classes = [MultiPartParser]

    def post(self, request):
        upload = request.FILES.get("file")
        if upload is None:
            return Response({"detail": "Falta el fichero."}, status=status.HTTP_400_BAD_REQUEST)
        if upload.size > MAX_BYTES:
            return Response({"detail": "El fichero pasa de 15 MB."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            return Response(extract(upload.name, upload.content_type or "", upload.read()))
        except AttachmentError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except LLMUnavailable as exc:
            return Response(
                {"detail": f"El modelo de visión no está disponible: {exc}"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
