# Upload helpers: text extraction from PDF/DOCX/PPTX/TXT/images, MIME type lookup, and a storage
# layer that saves files to AWS S3, Supabase Storage or local disk (chosen by which settings exist).
import re
import docx
import pptx
import httpx
from pathlib import Path
from app.config import settings

# Image extensions that are always run through OCR.
IMAGE_TYPES = {"jpg", "jpeg", "png"}
# Source-code and plain-text formats read as UTF-8 text (student code submissions, notes, data files).
CODE_TYPES = {"py", "java", "c", "cpp", "h", "hpp", "cs", "js", "ts", "jsx", "tsx", "sql", "sh", "php", "go", "rs",
              "kt", "swift", "r", "m", "css", "json", "xml", "yaml", "yml", "ipynb"}
TEXT_LIKE_TYPES = {"txt", "md", "markdown", "html", "htm", "csv"} | CODE_TYPES


def _collect_slide_text(shapes, out: list) -> None:
    """Text of every shape on a slide, including tables (row by row) and text inside grouped shapes."""
    for shape in shapes:
        if getattr(shape, "has_table", False) and shape.has_table:
            for row in shape.table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    out.append(" | ".join(cells))
        elif hasattr(shape, "shapes"):  # a group: recurse
            _collect_slide_text(shape.shapes, out)
        elif hasattr(shape, "text") and shape.text:
            out.append(shape.text)


def _html_to_text(raw: str) -> str:
    """Visible text of an HTML page (scripts/styles dropped), one block per line."""
    from html.parser import HTMLParser

    class _P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.out, self.skip = [], 0

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style"):
                self.skip += 1

        def handle_endtag(self, tag):
            if tag in ("script", "style") and self.skip:
                self.skip -= 1

        def handle_data(self, data):
            if not self.skip and data.strip():
                self.out.append(data.strip())

    p = _P()
    p.feed(raw)
    return "\n".join(p.out)


def _csv_to_text(raw: str) -> str:
    """A CSV as readable lines: 'header: value; header: value' per row, so the meaning survives chunking."""
    import csv
    import io
    rows = list(csv.reader(io.StringIO(raw)))
    if not rows:
        return ""
    header, body = rows[0], rows[1:]
    if not body:
        return ", ".join(header)
    return "\n".join("; ".join(f"{h}: {v}" for h, v in zip(header, r) if v.strip()) for r in body)


def _xlsx_to_text(filepath) -> str:
    """Every sheet of a workbook in the same 'header: value' form as CSV (values only, not formulas)."""
    import openpyxl
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
    parts = []
    for ws in wb.worksheets:
        rows = [["" if c is None else str(c) for c in r] for r in ws.iter_rows(values_only=True)]
        rows = [r for r in rows if any(x.strip() for x in r)]
        if not rows:
            continue
        header, body = rows[0], rows[1:]
        parts.append(f"Sheet: {ws.title}")
        parts.extend("; ".join(f"{h}: {v}" for h, v in zip(header, r) if v.strip()) for r in body)
    wb.close()
    return "\n".join(parts)


def extract_text_from_file(filepath: Path, file_type: str) -> tuple[str, bool]:
    """
    Extracts raw text content from PDF, DOCX, PPTX, TXT, or an image file.
    Returns (text, used_ocr). For PDFs, any page with no usable text layer (i.e. a
    scanned page) is rasterized and OCR'd automatically - see
    app/content_processing/ocr_service.py (EasyOCR + PyMuPDF, pure pip install, no
    external binary needed). Plain image uploads (jpg/png) are always OCR'd in full.
    """
    file_type = file_type.lower()
    text = ""
    used_ocr = False

    if not filepath.exists():
        raise FileNotFoundError(f"File not found at path: {filepath}")

    # Choose an extraction method per file type.
    if file_type == "pdf":
        from app.content_processing.ocr_service import extract_pdf_text_with_ocr_fallback
        text, used_ocr = extract_pdf_text_with_ocr_fallback(filepath)

    elif file_type in IMAGE_TYPES:
        from app.content_processing.ocr_service import ocr_image_file
        text = ocr_image_file(filepath)
        used_ocr = True

    elif file_type == "docx":
        doc = docx.Document(filepath)
        text_list = []
        for paragraph in doc.paragraphs:
            if paragraph.text:
                text_list.append(paragraph.text)
        for table in doc.tables:  # tables live outside doc.paragraphs and were silently skipped
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    text_list.append(" | ".join(cells))
        text = "\n".join(text_list)

    elif file_type in ("pptx", "ppt"):
        try:
            prs = pptx.Presentation(filepath)
            text_list = []
            for slide in prs.slides:
                _collect_slide_text(slide.shapes, text_list)
                # Speaker notes often hold the real explanation behind terse slide bullets.
                if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
                    notes = (slide.notes_slide.notes_text_frame.text or "").strip()
                    if notes:
                        text_list.append(f"Speaker notes: {notes}")
            text = "\n".join(text_list)
        except Exception as e:
            if file_type == "ppt":
                raise ValueError(
                    f"Unable to parse .ppt file. If it is an old binary .ppt format, "
                    f"please convert it to .pptx before uploading. Error: {str(e)}"
                )
            raise ValueError(f"Failed to parse PowerPoint slides: {str(e)}")

    elif file_type in TEXT_LIKE_TYPES:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
        if file_type in ("html", "htm"):
            text = _html_to_text(text)
        elif file_type == "csv":
            text = _csv_to_text(text)

    elif file_type == "xlsx":
        text = _xlsx_to_text(filepath)

    else:
        raise ValueError(f"Unsupported file type: {file_type}")

    if file_type in CODE_TYPES:
        return text.rstrip() + "\n", used_ocr  # indentation is meaning in code - never collapse it
    return clean_extracted_text(text), used_ocr


def clean_extracted_text(text: str) -> str:
    """Cleans extracted text by removing redundant spacing and formatting. This is
    the lightweight cleanup applied at extraction time; app/rag/cleaning.py's
    clean_for_rag() does a more thorough pass (Unicode normalization, de-hyphenation,
    boilerplate stripping) downstream, for both RAG chunking and AI structuring."""
    # Replace multiple spaces with a single space
    text = re.sub(r"[ \t]+", " ", text)
    # Replace three or more newlines with double newline
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Remove control characters
    text = "".join(ch for ch in text if ch.isprintable() or ch in "\n\r\t")
    return text.strip()


def get_content_type(extension: str) -> str:
    """Returns the MIME content type based on file extension."""
    ext = extension.lower()
    if ext == ".pdf":
        return "application/pdf"
    elif ext == ".docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    elif ext == ".pptx":
        return "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    elif ext == ".ppt":
        return "application/vnd.ms-powerpoint"
    elif ext == ".txt":
        return "text/plain"
    elif ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    elif ext == ".png":
        return "image/png"
    elif ext == ".gif":
        return "image/gif"
    elif ext == ".webp":
        return "image/webp"
    return "application/octet-stream"


# ─────────────────────────────────────────────
#  STORAGE BACKENDS - AWS S3 (optional)
# ─────────────────────────────────────────────

# Builds a boto3 S3 client from the configured AWS credentials.
def _s3_client():
    import boto3
    return boto3.client(
        "s3",
        region_name=settings.AWS_REGION,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
    )


def _parse_s3_ref(s3_ref: str) -> tuple[str, str]:
    """s3://bucket/key/... -> (bucket, key)."""
    without_scheme = s3_ref[len("s3://"):]
    bucket, _, key = without_scheme.partition("/")
    return bucket, key


def upload_file_to_s3(file_content: bytes, filename: str, content_type: str, folder: str) -> str:
    """Uploads to a PRIVATE S3 bucket and returns an internal 's3://bucket/key'
    reference (never a public URL - the bucket has no public access, files are only
    ever read back through authenticated boto3 calls in this backend). Raises
    ValueError if AWS credentials/bucket aren't configured. `folder` is the key
    prefix under which the file is stored (e.g. "course_12" or
    "assignment_submissions/7/deadline")."""
    if not (settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY and settings.AWS_S3_BUCKET):
        raise ValueError("AWS S3 credentials and bucket are not configured.")

    safe_filename = Path(filename).name
    key = f"{folder}/{safe_filename}"
    client = _s3_client()
    client.put_object(Bucket=settings.AWS_S3_BUCKET, Key=key, Body=file_content, ContentType=content_type)
    return f"s3://{settings.AWS_S3_BUCKET}/{key}"


# Reads an object back from S3 given its s3://bucket/key reference.
def download_file_from_s3(s3_ref: str) -> bytes:
    bucket, key = _parse_s3_ref(s3_ref)
    client = _s3_client()
    obj = client.get_object(Bucket=bucket, Key=key)
    return obj["Body"].read()


# Deletes an S3 object; failures are logged, not raised.
def delete_file_from_s3(s3_ref: str) -> None:
    bucket, key = _parse_s3_ref(s3_ref)
    client = _s3_client()
    try:
        client.delete_object(Bucket=bucket, Key=key)
    except Exception as e:
        print(f"Warning: Failed to delete S3 object {s3_ref}: {e}")


# ─────────────────────────────────────────────
#  STORAGE BACKENDS - Supabase Storage (optional)
# ─────────────────────────────────────────────

# Auth headers for Supabase Storage REST calls (optionally with a Content-Type).
def _supabase_headers(content_type: str = None) -> dict:
    headers = {
        "Authorization": f"Bearer {settings.SUPABASE_KEY}",
        "apikey": settings.SUPABASE_KEY,
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _parse_supabase_ref(ref: str) -> tuple[str, str]:
    """supabase://bucket/key/... -> (bucket, key)."""
    without_scheme = ref[len("supabase://"):]
    bucket, _, key = without_scheme.partition("/")
    return bucket, key


def upload_file_to_supabase(file_content: bytes, filename: str, content_type: str, folder: str) -> str:
    """
    Uploads to Supabase Storage and returns an internal 'supabase://bucket/key'
    reference (NOT a public URL) - the bucket is private, so files are only ever
    read back through authenticated calls (see download_file_from_supabase), same
    approach as the S3 backend. If Supabase settings are missing, raises ValueError.
    `folder` is the key prefix under which the file is stored (e.g. "course_12" or
    "assignment_submissions/7/deadline").
    """
    if not settings.SUPABASE_URL or not settings.SUPABASE_KEY:
        raise ValueError("Supabase URL and Key are not configured.")

    bucket = settings.SUPABASE_BUCKET
    safe_filename = Path(filename).name
    file_path = f"{folder}/{safe_filename}"

    url = f"{settings.SUPABASE_URL}/storage/v1/object/{bucket}/{file_path}"
    headers = _supabase_headers(content_type)
    headers["x-upsert"] = "true"  # Overwrite if it already exists

    # 30s was too short for real-world files near MAX_FILE_SIZE (25MB) - a 10MB PDF
    # over a normal connection can genuinely take longer than that to upload. 180s
    # comfortably covers the full allowed size; connect timeout stays short (10s)
    # so a genuinely unreachable Supabase project still fails fast.
    upload_timeout = httpx.Timeout(180.0, connect=10.0)
    with httpx.Client() as client:
        response = client.post(url, content=file_content, headers=headers, timeout=upload_timeout)

    if response.status_code not in (200, 201):
        raise Exception(f"Supabase storage upload failed with status {response.status_code}: {response.text}")

    return f"supabase://{bucket}/{file_path}"


def download_file_from_supabase(ref: str) -> bytes:
    """Authenticated download from a private Supabase bucket."""
    bucket, key = _parse_supabase_ref(ref)
    url = f"{settings.SUPABASE_URL}/storage/v1/object/{bucket}/{key}"
    download_timeout = httpx.Timeout(180.0, connect=10.0)
    with httpx.Client() as client:
        response = client.get(url, headers=_supabase_headers(), timeout=download_timeout)
    if response.status_code != 200:
        raise Exception(f"Supabase storage download failed with status {response.status_code}: {response.text}")
    return response.content


def signed_supabase_url(ref: str, expires_in: int = 300) -> str:
    """A short-lived link the browser can open directly, so the bytes go storage -> browser instead of storage -> server -> browser."""
    bucket, key = _parse_supabase_ref(ref)
    url = f"{settings.SUPABASE_URL}/storage/v1/object/sign/{bucket}/{key}"
    with httpx.Client() as client:
        response = client.post(url, headers=_supabase_headers(), json={"expiresIn": expires_in}, timeout=15.0)
    if response.status_code != 200:
        raise Exception(f"Supabase could not sign the link (status {response.status_code})")
    signed = response.json().get("signedURL") or ""
    return f"{settings.SUPABASE_URL}/storage/v1{signed}"


def delete_file_from_supabase(ref: str) -> None:
    """Deletes a file from Supabase Storage given its 'supabase://bucket/key' reference."""
    if not settings.SUPABASE_URL or not settings.SUPABASE_KEY:
        return
    if not ref.startswith("supabase://"):
        return

    bucket, key = _parse_supabase_ref(ref)
    url = f"{settings.SUPABASE_URL}/storage/v1/object/{bucket}/{key}"

    with httpx.Client() as client:
        response = client.delete(url, headers=_supabase_headers(), timeout=15.0)

    if response.status_code not in (200, 204):
        print(f"Warning: Failed to delete file from Supabase Storage: {response.status_code} - {response.text}")


def store_file(content: bytes, filename: str, extension: str, folder: str) -> str:
    """Shared storage-backend dispatcher used by both course material uploads and
    assignment attachments/submissions. Priority: AWS S3 (if configured) > Supabase
    (if configured) > local disk. Returns a reference string whose scheme identifies
    where it lives ("s3://...", "supabase://..." - private bucket, never a public
    URL - or a plain local filesystem path). `folder` is the storage sub-path, e.g.
    "course_12" or "assignment_submissions/7/3"."""
    content_type = get_content_type(extension)

    if settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY and settings.AWS_S3_BUCKET:
        return upload_file_to_s3(content, filename, content_type, folder)

    if settings.SUPABASE_URL and settings.SUPABASE_KEY:
        return upload_file_to_supabase(content, filename, content_type, folder)

    upload_dir = settings.upload_path / folder
    upload_dir.mkdir(parents=True, exist_ok=True)
    destination = upload_dir / Path(filename).name
    with open(destination, "wb") as buffer:
        buffer.write(content)
    return str(destination.resolve())


def download_stored_file(file_ref: str) -> bytes:
    """Mirror of store_file's backend dispatch, for reading a file back."""
    if file_ref.startswith("s3://"):
        return download_file_from_s3(file_ref)
    if file_ref.startswith("supabase://"):
        return download_file_from_supabase(file_ref)
    with open(file_ref, "rb") as f:
        return f.read()


def delete_stored_file(file_ref: str) -> None:
    """Mirror of store_file's backend dispatch, for deletion. Best-effort on every
    backend, matching the Supabase/local branches below: the caller (upload/routes.py
    delete_file) only removes the UploadedFile row AFTER this returns, so an
    unhandled storage-layer exception here used to leave the database row (and the
    file, as far as the user could tell) fully intact - the delete looked like it
    silently did nothing."""
    if file_ref.startswith("s3://"):
        try:
            delete_file_from_s3(file_ref)
        except Exception as e:
            print(f"Warning: Failed to delete file from S3 storage: {str(e)}")
    elif file_ref.startswith("supabase://"):
        try:
            delete_file_from_supabase(file_ref)
        except Exception as e:
            print(f"Warning: Failed to delete file from Supabase storage: {str(e)}")
    else:
        filepath = Path(file_ref)
        if filepath.exists():
            try:
                filepath.unlink()
            except Exception as e:
                print(f"Warning: Failed to delete physical file {filepath}: {str(e)}")
