"""
Pipeline orchestrator.

Processes a single PDF file through the full pipeline:
  extract → classify → (confidence check) → upload → move to processed/
                                          ↘ move to holding/ (on failure or low confidence)

A document is ALWAYS moved out of inbox/ — it either ends up in processed/
or holding/, never left behind on a partial failure.
"""

import logging
import shutil
from datetime import datetime
from pathlib import Path

from pdf_scanner.classifier import Classifier, ClassifierError
from pdf_scanner.extractor import Extractor, ExtractorError
from pdf_scanner.uploader import Uploader, UploaderError

log = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.processed_dir = Path(cfg["paths"]["processed"])
        self.holding_dir = Path(cfg["paths"]["holding"])
        self.threshold = cfg["classification"]["confidence_threshold"]

        # Shared service objects (Uploader maintains the GDrive session)
        self.extractor = Extractor(cfg)
        self.classifier = Classifier(cfg)
        self.uploader = Uploader(cfg)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def process(self, pdf_path: Path) -> None:
        """
        Process a single PDF. This method never raises — all errors are
        caught and routed to holding/ with diagnostic information.
        """
        log.info("--- Processing: %s ---", pdf_path.name)

        try:
            self._process_inner(pdf_path)
        except Exception as e:
            log.error(
                "Unhandled error processing %s: %s",
                pdf_path.name,
                e,
                exc_info=True,
            )
            self._move_to_holding(pdf_path, reason=f"unhandled_{type(e).__name__}")

    # ------------------------------------------------------------------
    # Internal pipeline steps
    # ------------------------------------------------------------------

    def _process_inner(self, pdf_path: Path) -> None:
        # --- Step 1: Extract text ---
        try:
            text, method = self.extractor.extract(pdf_path)
        except ExtractorError as e:
            log.error("Extraction failed for %s: %s", pdf_path.name, e)
            self._move_to_holding(pdf_path, reason="extraction_failed")
            return

        if not text.strip():
            log.warning("No text extracted from %s via any method", pdf_path.name)
            self._move_to_holding(pdf_path, reason="no_text_extracted")
            return

        log.info(
            "Extracted %d chars via %s from %s",
            len(text),
            method,
            pdf_path.name,
        )

        # --- Step 2: Classify ---
        try:
            result = self.classifier.classify(text, pdf_path.name)
        except ClassifierError as e:
            log.error("Classification failed for %s: %s", pdf_path.name, e)
            self._move_to_holding(pdf_path, reason="classification_failed")
            return

        # --- Step 3: Confidence gate ---
        if result.confidence < self.threshold:
            log.warning(
                "Confidence %.2f < threshold %.2f for %s — routing to holding",
                result.confidence,
                self.threshold,
                pdf_path.name,
            )
            hint = f"{result.year}_{result.category}_{result.filename}"
            self._move_to_holding(
                pdf_path,
                reason=f"low_confidence_{result.confidence:.2f}",
                hint=hint,
            )
            return

        # --- Step 4: Upload to Google Drive ---
        try:
            upload_result = self.uploader.upload(
                pdf_path,
                year=result.year,
                category=result.category,
                filename=result.filename,
            )
        except UploaderError as e:
            log.error("GDrive upload failed for %s: %s", pdf_path.name, e)
            self._move_to_holding(pdf_path, reason="upload_failed")
            return

        # --- Step 5: Move original to processed/ ---
        self._move_to_processed(pdf_path)
        log.info(
            "Done: %s -> Drive/%s/%s/%s.pdf (id=%s)",
            pdf_path.name,
            result.year,
            result.category,
            result.filename,
            upload_result["file_id"],
        )

    # ------------------------------------------------------------------
    # File routing helpers
    # ------------------------------------------------------------------

    def _move_to_holding(
        self,
        pdf_path: Path,
        reason: str = "unknown",
        hint: str = "",
    ) -> None:
        """
        Move pdf_path to holding/ with a diagnostic prefix in the filename.

        Resulting filename format:
            HOLD_{timestamp}_{reason}[_{hint}]_{original_name}.pdf

        This allows manual reviewers to understand why a document was held
        without reading log files.
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        hint_part = f"_{hint}" if hint else ""
        dest_name = f"HOLD_{timestamp}_{reason}{hint_part}_{pdf_path.name}"
        dest = self.holding_dir / dest_name

        # Avoid collisions (extremely unlikely with timestamp precision)
        if dest.exists():
            dest = dest.with_stem(dest.stem + "_dup")

        try:
            shutil.move(str(pdf_path), str(dest))
            log.info("Held: %s -> holding/%s", pdf_path.name, dest.name)
        except Exception as e:
            # This is a critical failure: the file will remain in inbox
            # and may be re-processed on the next file event.
            log.critical(
                "CRITICAL: Failed to move %s to holding/: %s. "
                "File may remain in inbox and be re-processed.",
                pdf_path.name,
                e,
            )

    def _move_to_processed(self, pdf_path: Path) -> None:
        """
        Move pdf_path to processed/ with a timestamp prefix.
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest_name = f"{timestamp}_{pdf_path.name}"
        dest = self.processed_dir / dest_name

        if dest.exists():
            dest = dest.with_stem(dest.stem + "_dup")

        try:
            shutil.move(str(pdf_path), str(dest))
            log.debug("Archived: %s -> processed/%s", pdf_path.name, dest.name)
        except Exception as e:
            log.error(
                "Failed to move %s to processed/: %s. "
                "File uploaded to Drive but remains in inbox.",
                pdf_path.name,
                e,
            )
