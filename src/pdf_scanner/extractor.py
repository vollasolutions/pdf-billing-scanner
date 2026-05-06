"""
Text extraction from PDFs.

Strategy:
1. Try pdfplumber for fast, accurate text extraction from digital PDFs.
2. If extracted text is too short (scanned/image-only PDF), fall back to
   Llama 3.2 Vision via Ollama for OCR.
"""

import base64
import logging
from io import BytesIO
from pathlib import Path

import pdfplumber
import requests

log = logging.getLogger(__name__)


class ExtractorError(Exception):
    pass


class Extractor:
    def __init__(self, cfg: dict):
        self.min_chars = cfg["ollama"]["min_text_chars"]
        self.ollama_url = cfg["ollama"]["base_url"]
        self.vision_model = cfg["ollama"]["vision_model"]
        self.timeout = cfg["ollama"]["request_timeout"]
        # Vision OCR gets its own longer timeout: loading an 8GB model cold
        # takes 2-4 min, well beyond what's reasonable for text classification.
        # Falls back to request_timeout if not set.
        self.vision_timeout = cfg["ollama"].get("vision_timeout", max(self.timeout, 300))

    def extract(self, pdf_path: Path) -> tuple[str, str]:
        """
        Extract text from a PDF file.

        Returns:
            (text, method) where method is 'pdfplumber' or 'vision'

        Raises:
            ExtractorError if all extraction methods fail
        """
        text = self._extract_pdfplumber(pdf_path)
        if len(text.strip()) >= self.min_chars:
            log.debug("pdfplumber extracted %d chars from %s", len(text), pdf_path.name)
            return text, "pdfplumber"

        log.info(
            "pdfplumber yielded %d chars (< %d), switching to vision OCR for %s",
            len(text),
            self.min_chars,
            pdf_path.name,
        )
        text = self._extract_vision(pdf_path)
        return text, "vision"

    def _extract_pdfplumber(self, pdf_path: Path) -> str:
        try:
            with pdfplumber.open(pdf_path) as pdf:
                pages = []
                for page in pdf.pages:
                    t = page.extract_text() or ""
                    pages.append(t)
                return "\n".join(pages)
        except Exception as e:
            log.warning("pdfplumber failed on %s: %s", pdf_path.name, e)
            return ""

    def _extract_vision(self, pdf_path: Path) -> str:
        """
        Render each PDF page to a PNG image and send to Llama 3.2 Vision
        via the Ollama /api/generate endpoint.

        Ollama vision API expects base64-encoded images in the 'images' array.
        """
        pages_text = []

        try:
            with pdfplumber.open(pdf_path) as pdf:
                for page_num, page in enumerate(pdf.pages, start=1):
                    log.debug(
                        "Running vision OCR on page %d of %s", page_num, pdf_path.name
                    )

                    # Render page to PNG via pdfplumber (uses Pillow internally).
                    # 150 DPI is enough for OCR and produces ~3x smaller images
                    # than 200 DPI, meaningfully reducing vision model latency.
                    img = page.to_image(resolution=150)
                    buf = BytesIO()
                    img.save(buf, format="PNG")
                    b64 = base64.standard_b64encode(buf.getvalue()).decode("ascii")

                    payload = {
                        "model": self.vision_model,
                        "prompt": (
                            "Extract all text from this document image. "
                            "Return only the raw extracted text, preserving "
                            "the original layout as closely as possible. "
                            "Do not add any commentary, descriptions, or formatting."
                        ),
                        "images": [b64],
                        "stream": False,
                        "options": {
                            "temperature": 0,
                            "num_predict": 2048,
                        },
                    }

                    try:
                        resp = requests.post(
                            f"{self.ollama_url}/api/generate",
                            json=payload,
                            timeout=self.vision_timeout,
                        )
                        resp.raise_for_status()
                        page_text = resp.json().get("response", "")
                        pages_text.append(page_text)
                        log.debug(
                            "Vision OCR page %d: extracted %d chars",
                            page_num,
                            len(page_text),
                        )
                    except requests.RequestException as e:
                        log.error(
                            "Vision OCR request failed for page %d of %s: %s",
                            page_num,
                            pdf_path.name,
                            e,
                        )
                        # Keep going — partial text from other pages is still useful
                        pages_text.append("")

        except ExtractorError:
            raise
        except Exception as e:
            raise ExtractorError(
                f"Vision extraction failed for {pdf_path.name}: {e}"
            ) from e

        combined = "\n".join(pages_text)
        successful_pages = sum(1 for t in pages_text if t.strip())
        total_pages = len(pages_text)

        if not combined.strip():
            raise ExtractorError(
                f"Vision OCR returned no text for {pdf_path.name} "
                f"(0/{total_pages} pages succeeded)"
            )

        if successful_pages < total_pages:
            log.warning(
                "Vision OCR partial success for %s: %d/%d pages extracted",
                pdf_path.name,
                successful_pages,
                total_pages,
            )

        log.debug(
            "Vision OCR total: %d chars from %d pages of %s",
            len(combined),
            len(pages_text),
            pdf_path.name,
        )
        return combined
