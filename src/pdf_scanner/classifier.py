"""
Document classification via Qwen2.5-32B running in Ollama.

Extracts: document year, category (from configured list), clean filename,
and a self-reported confidence score. Post-processing applies conservative
rule-based adjustments that can only reduce (never inflate) confidence.
"""

import json
import logging
import re
from dataclasses import dataclass

import requests

log = logging.getLogger(__name__)


class ClassifierError(Exception):
    pass


@dataclass
class ClassificationResult:
    year: str           # e.g. "2024"
    category: str       # e.g. "Medical"
    filename: str       # e.g. "2024-01-15_BlueCross_EOB_Claim"
    confidence: float   # 0.0–1.0
    raw_response: dict  # full parsed JSON from LLM (for debugging)


class Classifier:
    def __init__(self, cfg: dict):
        self.ollama_url = cfg["ollama"]["base_url"]
        self.model = cfg["ollama"]["classify_model"]
        self.timeout = cfg["ollama"]["request_timeout"]
        self.categories = cfg["categories"]["list"]
        self.threshold = cfg["classification"]["confidence_threshold"]

    def classify(self, text: str, original_filename: str) -> ClassificationResult:
        """
        Classify a document based on its extracted text.

        Returns a ClassificationResult with year, category, filename, confidence.
        Raises ClassifierError if the LLM call fails or returns unparseable output.
        """
        prompt = self._build_prompt(text, original_filename)
        raw = self._call_ollama(prompt)
        return self._parse_response(raw)

    def _build_prompt(self, text: str, original_filename: str) -> str:
        categories_str = ", ".join(self.categories)
        # Truncate to avoid context overflow (~6000 chars ≈ 1500 tokens)
        truncated_text = text[:6000] if len(text) > 6000 else text

        return f"""You are a document classifier for a home document management system.

Analyze the document text below and return a JSON object with EXACTLY these fields:

{{
  "year": "YYYY",
  "category": "<one of the allowed categories>",
  "filename": "<clean descriptive filename without extension>",
  "confidence": 0.0
}}

RULES:
- "year": The document year as a 4-digit string. Use this priority order to find it:
  1. Statement period or service period (e.g. "for the period July–December 2025")
  2. Tax year explicitly stated (e.g. "Tax Year 2025", "2025 Annual Summary")
  3. Due date or payment date (e.g. "Due: March 15, 2025" → year is 2025)
  4. Invoice or billing date
  5. Document date or issue date
  6. If multiple years appear, use the one most semantically tied to the document's purpose
  If truly absent, use the current year.
- "category": Must be EXACTLY one of: {categories_str}
- "filename": Use format YYYY-MM-DD_Entity_Description (underscores, no spaces, no special chars).
  Use this priority order to find the date:
  1. Statement period end date or service period end date
  2. Due date (e.g. "Payment Due: 2025-03-15")
  3. Invoice or billing date
  4. Document issue date
  If no specific day/month found, use YYYY-01-01.
  Good examples: "2025-12-31_LoudounCounty_TaxInformation", "2024-03-15_BlueCross_EOB_Claim", "2023-12-01_WellsFargo_Statement"
- "confidence": Float from 0.0 to 1.0 indicating your certainty:
  - 0.90-1.00: All three fields (year, category, entity) are completely unambiguous
  - 0.75-0.89: Mostly clear with minor ambiguity in one field
  - 0.50-0.74: One field is uncertain (e.g. year not found, category is borderline)
  - 0.00-0.49: Multiple fields uncertain, document illegible, or category genuinely unclear

Original filename (for context only): {original_filename}

Document text:
---
{truncated_text}
---

Respond with ONLY the JSON object. No explanation, no markdown, no other text."""

    def _call_ollama(self, prompt: str) -> dict:
        payload = {
            "model": self.model,
            "prompt": prompt,
            "format": "json",   # Ollama structured output: forces valid JSON response
            "stream": False,
            "options": {
                "temperature": 0.1,   # low temp for deterministic classification
                "num_predict": 256,   # classification JSON is short
            },
        }

        try:
            resp = requests.post(
                f"{self.ollama_url}/api/generate",
                json=payload,
                timeout=self.timeout,
            )
            resp.raise_for_status()
        except requests.ConnectionError as e:
            raise ClassifierError(
                f"Cannot connect to Ollama at {self.ollama_url}. "
                "Is Ollama running? Try: ollama serve"
            ) from e
        except requests.Timeout:
            raise ClassifierError(
                f"Ollama request timed out after {self.timeout}s"
            )
        except requests.RequestException as e:
            raise ClassifierError(f"Ollama request failed: {e}") from e

        raw_text = resp.json().get("response", "")
        log.debug("Raw LLM response: %s", raw_text[:500])

        try:
            return json.loads(raw_text)
        except json.JSONDecodeError:
            # Attempt to salvage JSON if the model wrapped it in markdown or prose
            match = re.search(r"\{[^{}]*\}", raw_text, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group())
                except json.JSONDecodeError:
                    pass
            raise ClassifierError(
                f"Model returned non-JSON output: {raw_text[:300]}"
            )

    def _parse_response(self, raw: dict) -> ClassificationResult:
        required_fields = {"year", "category", "filename", "confidence"}
        missing = required_fields - raw.keys()
        if missing:
            raise ClassifierError(f"LLM response missing required fields: {missing}")

        confidence = float(raw.get("confidence", 0.0))

        # --- Validate and normalise category ---
        category = str(raw["category"]).strip()
        if category not in self.categories:
            # Try case-insensitive match first
            matched = next(
                (c for c in self.categories if c.lower() == category.lower()),
                None,
            )
            if matched:
                category = matched
                log.debug("Normalised category '%s' -> '%s'", raw["category"], category)
            else:
                log.warning(
                    "Unknown category '%s' not in allowed list, defaulting to 'Other'",
                    category,
                )
                category = "Other"
                confidence = min(confidence, 0.50)

        # --- Validate year ---
        year = str(raw["year"]).strip()
        if not re.match(r"^(19|20)\d{2}$", year):
            log.warning("Suspicious year value '%s', reducing confidence", year)
            confidence = min(confidence, 0.40)
            # Try to extract a 4-digit year from the string
            year_match = re.search(r"(19|20)\d{2}", year)
            year = year_match.group() if year_match else "2000"

        # --- Sanitise filename ---
        # Allow word chars, hyphens, underscores, dots. Replace everything else.
        filename = str(raw["filename"]).strip()
        filename = re.sub(r"[^\w\-]", "_", filename)
        filename = re.sub(r"_+", "_", filename)   # collapse consecutive underscores
        filename = filename.strip("_.")
        if not filename:
            filename = f"{year}_document"
            confidence = min(confidence, 0.50)

        # --- Check filename contains a plausible date ---
        if not re.search(r"\d{4}[-_]\d{2}[-_]\d{2}", filename):
            log.debug("Filename '%s' has no date pattern, minor confidence reduction", filename)
            confidence = max(0.0, confidence - 0.05)

        confidence = round(max(0.0, min(1.0, confidence)), 4)

        log.info(
            "Classification: year=%s category=%s confidence=%.2f filename=%s",
            year,
            category,
            confidence,
            filename,
        )

        return ClassificationResult(
            year=year,
            category=category,
            filename=filename,
            confidence=confidence,
            raw_response=raw,
        )
