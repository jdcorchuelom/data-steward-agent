"""Detección y enmascarado de PII con Microsoft Presidio + reconocedores propios (LATAM/ES).

Los reconocedores propios son `EntityRecognizer` basados en regex con contexto opcional y validadores
(Luhn para PAN, letra de control para NIF/NIE). No dependen de lemas de spaCy: si el modelo
es_core_news_sm está instalado se usa; si no, se usa un pipeline spaCy en blanco (sin descargas).
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from presidio_analyzer import (
    AnalyzerEngine,
    EntityRecognizer,
    RecognizerRegistry,
    RecognizerResult,
)
from presidio_analyzer.nlp_engine import NlpEngine, NlpEngineProvider, SpacyNlpEngine

LANGS = ["es", "en"]


def luhn_ok(digits: str) -> bool:
    d = [int(c) for c in digits if c.isdigit()]
    if not 13 <= len(d) <= 19:
        return False
    s, alt = 0, False
    for x in reversed(d):
        if alt:
            x *= 2
            if x > 9:
                x -= 9
        s += x
        alt = not alt
    return s % 10 == 0


def nif_ok(v: str) -> bool:
    letras = "TRWAGMYFPDXBNJZSQVHLCKE"
    v = v.upper()
    if v[0] in "XYZ":
        v = str("XYZ".index(v[0])) + v[1:]
    return v[-1] == letras[int(v[:-1]) % 23]


@dataclass
class _Spec:
    entity: str
    pattern: str
    score: float
    context: tuple[str, ...] = ()       # si se define, exige alguna palabra de contexto cerca
    validator: Callable[[str], bool] | None = None
    flags: int = re.IGNORECASE


SPECS = [
    _Spec("CEDULA_PA", r"(?<![\w-])(?:(?:PE|E|N)-\d{1,4}-\d{3,6}|\d{1,2}-(?:AV|PI)-\d{3,6}|\d{1,2}-\d{3,4}-\d{3,6})(?![\w-])", 0.6, flags=re.IGNORECASE),
    _Spec("CEDULA_CO", r"(?<!\d)\d{6,10}(?!\d)", 0.7, context=("cedula", "cédula", "cc", "c.c", "documento", "identificacion", "identificación")),
    _Spec("DNI_PE", r"(?<!\d)\d{8}(?!\d)", 0.7, context=("dni",)),
    _Spec("RUC", r"(?<!\d)(?:10|15|17|20)\d{9}(?!\d)", 0.6, context=("ruc",)),
    _Spec("CURP", r"(?<![A-Z0-9])[A-Z]{4}\d{6}[HM][A-Z]{2}[B-DF-HJ-NP-TV-Z]{3}[A-Z0-9]\d(?![A-Z0-9])", 0.95, flags=0),
    _Spec("RFC", r"(?<![A-Z0-9ÑÑ&])[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}(?![A-Z0-9])", 0.7, flags=0),
    _Spec("NIE", r"(?<![A-Z0-9])[XYZ]\d{7}[A-Z](?![A-Z0-9])", 0.9, validator=nif_ok, flags=0),
    _Spec("NIF", r"(?<![A-Z0-9])\d{8}[A-Z](?![A-Z0-9])", 0.9, validator=nif_ok, flags=0),
    _Spec("PAN", r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)", 0.95, validator=luhn_ok),
    _Spec("EMAIL", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", 0.95),
    _Spec("TELEFONO", r"(?<!\w)\+\d{1,3}[ -]?\(?\d{1,4}\)?[ -]?\d{3,4}[ -]?\d{3,4}(?!\d)", 0.8),
    _Spec("TELEFONO", r"(?<!\d)\d{7,10}(?!\d)", 0.6, context=("tel", "telefono", "teléfono", "celular", "cel", "whatsapp", "movil", "móvil")),
]

PLACEHOLDER = "<{}>"
BLOCK_ENTITIES = {"PAN", "CEDULA_PA", "CEDULA_CO", "DNI_PE", "CURP", "RFC", "NIF", "NIE", "EMAIL", "TELEFONO", "RUC"}


class RegexContextRecognizer(EntityRecognizer):
    def __init__(self, spec: _Spec, lang: str):
        self.spec = spec
        self._rx = re.compile(spec.pattern, spec.flags)
        super().__init__(supported_entities=[spec.entity], supported_language=lang,
                         name=f"rx_{spec.entity}_{lang}")

    def load(self) -> None:  # pragma: no cover
        pass

    def analyze(self, text, entities, nlp_artifacts=None):
        out = []
        s = self.spec
        for m in self._rx.finditer(text):
            val = m.group(0)
            if s.context:
                win = text[max(0, m.start() - 40): m.end() + 10].lower()
                if not any(re.search(r"(?<![a-z_])" + re.escape(c) + r"(?![a-z_])", win) for c in s.context):
                    continue
            if s.validator:
                try:
                    ok = s.validator(re.sub(r"[ -]", "", val) if s.entity == "PAN" else val)
                except Exception:
                    ok = False
                if not ok:
                    continue
            out.append(RecognizerResult(entity_type=s.entity, start=m.start(), end=m.end(), score=s.score))
        return out


class _BlankSpacyEngine(SpacyNlpEngine):
    """NLP engine con spaCy en blanco: sin descargas de modelos."""

    def __init__(self):
        import spacy

        super().__init__(models=[{"lang_code": lang, "model_name": "blank"} for lang in LANGS])
        self.nlp = {}
        for lang in LANGS:
            n = spacy.blank(lang)
            n.add_pipe("sentencizer")
            self.nlp[lang] = n

    def load(self) -> None:  # pragma: no cover
        pass

    def is_loaded(self) -> bool:
        return True


def _build_nlp() -> NlpEngine:
    try:
        import spacy.util

        if spacy.util.is_package("es_core_news_sm") and spacy.util.is_package("en_core_web_sm"):
            return NlpEngineProvider(nlp_configuration={
                "nlp_engine_name": "spacy",
                "models": [{"lang_code": "es", "model_name": "es_core_news_sm"},
                           {"lang_code": "en", "model_name": "en_core_web_sm"}]}).create_engine()
    except Exception:  # pragma: no cover
        pass
    return _BlankSpacyEngine()


@dataclass
class Finding:
    entity: str
    start: int
    end: int
    score: float


class PIIScanner:
    def __init__(self, mode: str = "mask"):
        self.mode = mode
        reg = RecognizerRegistry(supported_languages=LANGS)
        for sp in SPECS:
            for lang in LANGS:
                reg.add_recognizer(RegexContextRecognizer(sp, lang))
        self.engine = AnalyzerEngine(registry=reg, nlp_engine=_build_nlp(), supported_languages=LANGS)

    def scan(self, text: str) -> list[Finding]:
        if self.mode == "off" or not text:
            return []
        res = self.engine.analyze(text=text, language="es", score_threshold=0.4)
        res = sorted(res, key=lambda r: (-r.score, r.start - r.end))
        kept: list[RecognizerResult] = []
        for r in res:  # resolver solapes: gana mayor score y luego el más largo
            if all(r.end <= k.start or r.start >= k.end for k in kept):
                kept.append(r)
        return [Finding(r.entity_type, r.start, r.end, r.score) for r in sorted(kept, key=lambda r: r.start)]

    def mask(self, text: str, findings: list[Finding] | None = None) -> tuple[str, list[Finding]]:
        fs = self.scan(text) if findings is None else findings
        out = text
        for f in sorted(fs, key=lambda f: -f.start):
            out = out[: f.start] + PLACEHOLDER.format(f.entity) + out[f.end:]
        return out, fs
