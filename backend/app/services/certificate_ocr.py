from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import os
import re
import subprocess
import tempfile
import threading
import time
import unicodedata
from typing import Literal, Protocol


OCR_ENGINE_VERSION = "5.5.3.20260724"
OCR_MODEL_VERSION = "por.traineddata-4.1.0"
OCR_ENGINE_SHA256 = "c66f0f12ed76f6aa455dac97684bbc86756d6a732380bee09122454cfda3f420"
OCR_MODEL_SHA256 = "016c6a371bb1e4c48fe521908cf3ba3d751fade0ab846ad5d4086b563f5c528c"
MAX_OCR_BYTES = 2_000_000
MAX_OCR_PAGES = 2
MAX_PIXELS_PER_PAGE = 2_000_000
OCR_TIMEOUT_SECONDS = 5.0
MAX_OCR_MEMORY_BYTES = 1_073_741_824

OcrField = Literal[
    "activity_title",
    "responsible_institution",
    "declared_hours",
    "realization_month",
    "realization_year",
]
SuggestionState = Literal["FOUND", "AMBIGUOUS", "CONFLICT"]
OcrState = Literal["COMPLETE", "PARTIAL", "NO_TEXT"]


class OcrError(RuntimeError):
    pass


class OcrDisabledError(OcrError):
    pass


class OcrFormatError(OcrError):
    pass


class OcrLimitError(OcrError):
    pass


class OcrTimeoutError(OcrError):
    pass


@dataclass(frozen=True, slots=True)
class OcrSuggestion:
    field: OcrField
    value: str | int | None
    pages: tuple[int, ...]
    state: SuggestionState


@dataclass(frozen=True, slots=True)
class OcrResult:
    engine: str
    model: str
    state: OcrState
    duration_ms: int
    suggestions: tuple[OcrSuggestion, ...]


class CertificateOcr(Protocol):
    def extract(self, content: bytes, *, extension: str) -> OcrResult: ...


class DisabledCertificateOcr:
    def extract(self, content: bytes, *, extension: str) -> OcrResult:
        raise OcrDisabledError("OCR indisponível; continue pelo preenchimento manual.")


_LABELS: dict[OcrField, tuple[re.Pattern[str], ...]] = {
    "activity_title": (re.compile(r"^(?:atividade|t[ií]tulo)\s*:\s*(.+)$", re.I),),
    "responsible_institution": (re.compile(r"^(?:institui[cç][aã]o|entidade)\s*:\s*(.+)$", re.I),),
    "declared_hours": (re.compile(r"^(?:carga(?:\s+hor[aá]ria)?|horas)\s*:\s*(\d{1,4})(?:\s*h(?:oras?)?)?$", re.I),),
    "realization_month": (re.compile(r"^(?:m[eê]s(?:\s+de\s+realiza[cç][aã]o)?)\s*:\s*(\d{1,2})$", re.I),),
    "realization_year": (re.compile(r"^(?:ano(?:\s+de\s+realiza[cç][aã]o)?)\s*:\s*((?:19|20|21)\d{2})$", re.I),),
}
_REALIZATION = re.compile(r"^realiza[cç][aã]o\s*:\s*([a-zà-ÿç]+)\s+de\s+((?:19|20|21)\d{2})$", re.I)
_MONTHS = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4,
    "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
    "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}


def parse_ocr_pages(pages: tuple[str, ...]) -> tuple[OcrSuggestion, ...]:
    found: dict[OcrField, list[tuple[str | int, int]]] = {field: [] for field in _LABELS}
    for page_number, text in enumerate(pages, start=1):
        for raw_line in text.splitlines():
            line = " ".join(raw_line.strip().split())
            if not line:
                continue
            realization = _REALIZATION.fullmatch(line)
            if realization:
                month_name = "".join(
                    character for character in unicodedata.normalize("NFD", realization.group(1).lower())
                    if unicodedata.category(character) != "Mn"
                )
                month = _MONTHS.get(month_name)
                if month is not None:
                    found["realization_month"].append((month, page_number))
                    found["realization_year"].append((int(realization.group(2)), page_number))
            for field, patterns in _LABELS.items():
                for pattern in patterns:
                    match = pattern.fullmatch(line)
                    if match:
                        raw_value = match.group(1).strip()
                        value: str | int = int(raw_value) if field in {"declared_hours", "realization_month", "realization_year"} else raw_value
                        found[field].append((value, page_number))
                        break

    suggestions: list[OcrSuggestion] = []
    for field, occurrences in found.items():
        if not occurrences:
            continue
        values = {value for value, _ in occurrences}
        pages_for_field = tuple(sorted({page for _, page in occurrences}))
        if len(values) > 1:
            suggestions.append(OcrSuggestion(field, None, pages_for_field, "CONFLICT"))
        elif len(occurrences) > 1:
            suggestions.append(OcrSuggestion(field, None, pages_for_field, "AMBIGUOUS"))
        else:
            suggestions.append(OcrSuggestion(field, occurrences[0][0], pages_for_field, "FOUND"))
    return tuple(suggestions)


class LocalTesseractCertificateOcr:
    _global_lock = threading.Lock()

    def __init__(self, *, executable: Path, model: Path, temp_root: Path) -> None:
        self._executable = executable
        self._model = model
        self._temp_root = temp_root

    def extract(self, content: bytes, *, extension: str) -> OcrResult:
        started = time.monotonic()
        self._test_barrier_if_configured()
        if not content or len(content) > MAX_OCR_BYTES:
            raise OcrLimitError("O arquivo excede o limite permitido para OCR.")
        extension = extension.lower().lstrip(".")
        if extension not in {"pdf", "jpg", "jpeg", "png"}:
            raise OcrFormatError("Formato não aceito para OCR.")
        if not self._global_lock.acquire(timeout=OCR_TIMEOUT_SECONDS):
            raise OcrTimeoutError("O OCR excedeu o tempo limite.")
        try:
            deadline = started + OCR_TIMEOUT_SECONDS
            pages = self._extract_pages(content, extension=extension, deadline=deadline)
            suggestions = parse_ocr_pages(pages)
            state: OcrState = "NO_TEXT" if not any(page.strip() for page in pages) else ("COMPLETE" if len({s.field for s in suggestions if s.state == "FOUND"}) == len(_LABELS) else "PARTIAL")
            return OcrResult(
                engine=f"tesseract-{OCR_ENGINE_VERSION}",
                model=OCR_MODEL_VERSION,
                state=state,
                duration_ms=max(0, round((time.monotonic() - started) * 1000)),
                suggestions=suggestions,
            )
        finally:
            self._global_lock.release()

    @staticmethod
    def _test_barrier_if_configured() -> None:
        """Test-only synchronization hook; inactive unless explicitly configured."""
        barrier = os.getenv("SGI_OCR_TEST_BARRIER_FILE")
        if not barrier:
            return
        deadline = time.monotonic() + OCR_TIMEOUT_SECONDS
        marker = Path(barrier)
        while not marker.is_file():
            if time.monotonic() >= deadline:
                raise OcrTimeoutError("O OCR excedeu o tempo limite.")
            time.sleep(0.01)

    def _extract_pages(self, content: bytes, *, extension: str, deadline: float) -> tuple[str, ...]:
        if extension == "pdf":
            native = self._native_pdf_text(content)
            if any(page.strip() for page in native):
                return native
            images = self._render_pdf(content)
        else:
            images = (self._load_image(content),)
        return tuple(self._run_tesseract(image, deadline=deadline) for image in images)

    @staticmethod
    def _native_pdf_text(content: bytes) -> tuple[str, ...]:
        try:
            from pypdf import PdfReader
            reader = PdfReader(BytesIO(content), strict=True)
            if len(reader.pages) > MAX_OCR_PAGES:
                raise OcrLimitError("O PDF deve ter no máximo duas páginas.")
            return tuple(page.extract_text() or "" for page in reader.pages)
        except OcrLimitError:
            raise
        except Exception as exc:
            raise OcrFormatError("PDF inválido ou malformado.") from exc

    @staticmethod
    def _render_pdf(content: bytes) -> tuple[object, ...]:
        try:
            import pypdfium2 as pdfium
            document = pdfium.PdfDocument(content)
            if len(document) > MAX_OCR_PAGES:
                raise OcrLimitError("O PDF deve ter no máximo duas páginas.")
            return tuple(LocalTesseractCertificateOcr._downscale(page.render(scale=2).to_pil()) for page in document)
        except OcrLimitError:
            raise
        except Exception as exc:
            raise OcrFormatError("PDF inválido ou malformado.") from exc

    @staticmethod
    def _load_image(content: bytes) -> object:
        try:
            from PIL import Image
            Image.MAX_IMAGE_PIXELS = 20_000_000
            image = Image.open(BytesIO(content))
            image.load()
            return LocalTesseractCertificateOcr._downscale(image.convert("RGB"))
        except Exception as exc:
            raise OcrFormatError("Imagem inválida ou malformada.") from exc

    @staticmethod
    def _downscale(image: object) -> object:
        from PIL import Image
        width, height = image.size  # type: ignore[attr-defined]
        pixels = width * height
        if pixels <= MAX_PIXELS_PER_PAGE:
            return image
        ratio = (MAX_PIXELS_PER_PAGE / pixels) ** 0.5
        return image.resize((max(1, int(width * ratio)), max(1, int(height * ratio))), Image.Resampling.LANCZOS)  # type: ignore[attr-defined]

    def _run_tesseract(self, image: object, *, deadline: float) -> str:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise OcrTimeoutError("O OCR excedeu o tempo limite.")
        self._temp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="sgi-ocr-", dir=self._temp_root) as directory:
            source = Path(directory) / "page.png"
            output_base = Path(directory) / "result"
            image.save(source, format="PNG")  # type: ignore[attr-defined]
            environment = os.environ.copy()
            environment.update({"OMP_THREAD_LIMIT": "2", "OMP_NUM_THREADS": "2"})
            try:
                process = subprocess.Popen(
                    [str(self._executable), str(source), str(output_base), "-l", "por", "--tessdata-dir", str(self._model.parent)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=environment,
                    creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)),
                )
                self._supervise_process(process, deadline=deadline)
            except (OcrTimeoutError, OcrLimitError):
                raise
            except Exception as exc:
                raise OcrError("O motor OCR não pôde ser iniciado.") from exc
            if process.returncode != 0:
                raise OcrError("O motor OCR não conseguiu processar o arquivo.")
            output = output_base.with_suffix(".txt")
            if not output.is_file():
                raise OcrError("O motor OCR não produziu resultado legível.")
            return output.read_text(encoding="utf-8", errors="replace")

    @staticmethod
    def _supervise_process(process: subprocess.Popen[bytes], *, deadline: float) -> None:
        import psutil
        root = psutil.Process(process.pid)
        while process.poll() is None:
            if time.monotonic() >= deadline:
                LocalTesseractCertificateOcr._kill_process_tree(root)
                raise OcrTimeoutError("O OCR excedeu o tempo limite.")
            try:
                processes = (root, *root.children(recursive=True))
                memory = sum(item.memory_info().rss for item in processes if item.is_running())
            except psutil.Error:
                memory = 0
            if memory > MAX_OCR_MEMORY_BYTES:
                LocalTesseractCertificateOcr._kill_process_tree(root)
                raise OcrLimitError("O OCR excedeu o limite de memória.")
            time.sleep(min(0.02, max(0.001, deadline - time.monotonic())))

    @staticmethod
    def _kill_process_tree(root: object) -> None:
        import psutil
        try:
            processes = (*root.children(recursive=True), root)  # type: ignore[attr-defined]
        except psutil.Error:
            processes = (root,)
        for process in processes:
            try:
                process.kill()  # type: ignore[attr-defined]
            except psutil.Error:
                pass
        psutil.wait_procs(processes, timeout=1)


def build_certificate_ocr(*, enabled: bool, executable: Path | None, model: Path | None, temp_root: Path | None) -> CertificateOcr:
    if not enabled or executable is None or model is None or temp_root is None:
        return DisabledCertificateOcr()
    paths = (executable, model, temp_root)
    if any(not str(path.resolve()).isascii() for path in paths):
        return DisabledCertificateOcr()
    if not executable.is_file() or not model.is_file():
        return DisabledCertificateOcr()
    if sha256(executable.read_bytes()).hexdigest() != OCR_ENGINE_SHA256 or sha256(model.read_bytes()).hexdigest() != OCR_MODEL_SHA256:
        return DisabledCertificateOcr()
    return LocalTesseractCertificateOcr(executable=executable, model=model, temp_root=temp_root)
