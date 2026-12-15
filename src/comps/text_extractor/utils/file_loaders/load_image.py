# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import os
import re
import unicodedata

import cairosvg
import pytesseract
from langchain_community.document_loaders import UnstructuredImageLoader
from PIL import Image, ImageOps

from comps.cores.mega.logger import change_erag_logger_level, get_erag_logger
from comps.text_extractor.utils.file_loaders.abstract_loader import AbstractLoader
from comps.text_extractor.utils.nltk_data import ensure_nltk_data

logger = get_erag_logger(f"{__file__.split('comps/')[1].split('/', 1)[0]}_microservice")
change_erag_logger_level(logger, log_level=os.getenv("ERAG_LOGGER_LEVEL", "INFO"))

_VOWELS = set("aeiouyAEIOUYąęóĄĘÓ")
_MEANINGFUL_SYMBOLS = set("%‰+±=≠<>≤≥°~×÷&§©®")
_SINGLE_LOWERCASE_WORDS = set("aiwzooumgsxyz")
_VOWELLESS_ABBR = {
    "km", "kg", "mg", "ml", "mm", "cm", "dm", "ms", "ns", "ps",
    "db", "hz", "khz", "mhz", "ghz", "kw", "mw", "gw", "px", "pt",
    "dpi", "rpm", "fps", "mph", "kph", "kbps", "mbps", "gbps",
    "dr", "nr", "mgr", "vs", "st", "nd", "rd", "th",
}
_PUNCT = ".,;:!?()[]{}\"'_-—–#$€£¥%°§©®"


def _is_meaningful_symbol(ch: str) -> bool:
    return unicodedata.category(ch) == "Sc" or ch in _MEANINGFUL_SYMBOLS


def _is_valid_single_letter(ch: str) -> bool:
    return ch.isupper() or ch in _SINGLE_LOWERCASE_WORDS


class LoadImage(AbstractLoader):
    def __init__(self, file_path):
        super().__init__(file_path)
        ensure_nltk_data()

    def extract_text(self):
        """Run OCR on the image. Try Unstructured first, fall back to pytesseract."""
        if self.file_type == "svg":
            self.convert_to_png(self.file_path)

        # Try Unstructured OCR
        try:
            docs = UnstructuredImageLoader(self.file_path, strategy="ocr_only", language=["eng", "pol"]).load()
            if docs and (text := docs[0].page_content.strip()):
                return self._clean_ocr_text(text)
        except Exception as e:
            logger.debug(f"OCR (unstructured) failed, falling back to pytesseract: {e}")

        # Fallback to pytesseract
        try:
            with Image.open(self.file_path) as img:
                text = pytesseract.image_to_string(ImageOps.autocontrast(img.convert("RGB")), 
                                                    lang="eng+pol", config="--psm 6")
                return self._clean_ocr_text(text)
        except Exception as e:
            logger.error(f"OCR failed for {self.file_path}: {e}")
            return ""

    def convert_to_png(self, image_path):
        """Convert image file to png file."""
        png_path = image_path.split(".")[0] + ".png"
        cairosvg.svg2png(url=image_path, write_to=png_path)
        self.file_path = png_path
        self.file_type = "png"

    def _is_noise_token(self, token: str) -> bool:
        """Detect if an individual token is OCR noise."""
        if not token:
            return True

        if len(token) == 1:
            if token.isdigit():
                return False
            if token.isalpha():
                return not _is_valid_single_letter(token)
            return not _is_meaningful_symbol(token)

        stripped = token.strip(_PUNCT)
        if not stripped:
            return token != "..."

        if re.search(r"[;!|^~*{}\\`]", stripped) or re.search(r"[.,:_-]{2,}", stripped):
            return True

        if "@" in stripped:
            return not bool(re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", stripped))

        if len(stripped) == 1 and _is_meaningful_symbol(stripped):
            return False

        clean_num = re.sub(r"^[≥≤<>±]+|[°%]+$|°[CFcf]$", "", stripped)
        if re.fullmatch(r"[-+]?\d+([.,/-]\d+)*", clean_num):
            return False

        if (
            any(c.isdigit() for c in stripped)
            and any(c.isalpha() for c in stripped)
            and re.fullmatch(r"\w+([-_.=/<>]\w+)*", stripped)
        ):
            return False

        letters_only = re.sub(r"[-_.'’]", "", stripped)
        if letters_only.isalpha():
            if len(letters_only) == 1:
                return not _is_valid_single_letter(letters_only)
            if any(c in _VOWELS for c in letters_only):
                return False
            if letters_only.isupper() and 2 <= len(letters_only) <= 6:
                return False
            return letters_only.lower() not in _VOWELLESS_ABBR

        alnum = sum(c.isalnum() for c in token)
        return alnum / len(token) < 0.5

    def _clean_ocr_text(self, text: str) -> str:
        """Normalize whitespace and strip OCR noise tokens from diagram/image regions."""
        if not text:
            return ""
        text = text.strip().replace("—", "-").replace("_", " ")
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            return ""

        tokens = text.split(" ")
        n = len(tokens)
        is_noise = [self._is_noise_token(t) for t in tokens]

        valid_tokens = []
        for i, token in enumerate(tokens):
            if is_noise[i]:
                continue
            # Tesseract often misreads diagram border ticks as 1-2 digit tokens amid noise
            if token.isdigit() and len(token) <= 2:
                prev_noise = i > 0 and is_noise[i - 1]
                next_noise = i < n - 1 and is_noise[i + 1]
                if (prev_noise and next_noise) or (prev_noise and i == n - 1) or (next_noise and i == 0):
                    continue
            valid_tokens.append(token)

        if not valid_tokens:
            return ""

        has_substantial = any(
            (len(t.strip(_PUNCT)) >= 2 and any(c.isalnum() for c in t))
            or (len(valid_tokens) >= 2 and any(c.isdigit() for c in t))
            for t in valid_tokens
        )
        return " ".join(valid_tokens) if has_substantial else ""

