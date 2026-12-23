"""The speech engines yvsai can install, and what each one hears."""

from __future__ import annotations

from dataclasses import dataclass, field

_HF = "https://huggingface.co"
_PARAKEET_REPO = "istupakov/parakeet-tdt-0.6b-v3-onnx"
_PARAKEET_REV = "8f23f0c03c8761650bdb5b40aaf3e40d2c15f1ce"
# The voice-activity model that cuts a long recording at its pauses, for
# Parakeet: onnx-asr's own choice of VAD, at the commit it resolves.
_SILERO_REPO = "istupakov/silero-vad-onnx"
_SILERO_REV = "b3e3ee3cce4c11ceb63b1a0b229d916069c1ddf6"


@dataclass(frozen=True)
class Pinned:
    """One file an install downloads: where it is kept under the voice models
    folder (`name`, a relative path), where it comes from, its size and its
    sha256."""

    name: str
    url: str
    size: int
    sha256: str


def _hf(repo: str, rev: str, file: str, local: str, size: int, sha: str):
    return Pinned(local, f"{_HF}/{repo}/resolve/{rev}/{file}", size, sha)


@dataclass(frozen=True)
class Engine:
    name: str
    title: str
    # code → language in English words, in the order /voice lists them.
    languages: dict[str, str]
    packages: tuple[str, ...]
    files: tuple[Pinned, ...] = ()
    model_mb: int = 0
    runtime_mb: int = 0
    streams: bool = False
    # One model per language, chosen in /voice (Moonshine). An engine that
    # is not hears every language in its list with one model.
    per_language: bool = False
    # Languages whose model is under a licence that is not free to use
    # commercially. Said on the install card, never refused.
    restricted_languages: frozenset = field(default_factory=frozenset)
    licence: str = ""

    def restricted(self, lang: str) -> bool:
        return lang in self.restricted_languages


PARAKEET_LANGUAGES = {
    "en": "English",
    "bg": "Bulgarian",
    "hr": "Croatian",
    "cs": "Czech",
    "da": "Danish",
    "nl": "Dutch",
    "et": "Estonian",
    "fi": "Finnish",
    "fr": "French",
    "de": "German",
    "el": "Greek",
    "hu": "Hungarian",
    "it": "Italian",
    "lv": "Latvian",
    "lt": "Lithuanian",
    "mt": "Maltese",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "sk": "Slovak",
    "sl": "Slovenian",
    "es": "Spanish",
    "sv": "Swedish",
    "ru": "Russian",
    "uk": "Ukrainian",
}

# Moonshine's own list (`moonshine_voice.download.supported_languages` at
# 0.1.6), English first.
MOONSHINE_LANGUAGES = {
    "en": "English",
    "ar": "Arabic",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "es": "Spanish",
    "de": "German",
    "uk": "Ukrainian",
    "vi": "Vietnamese",
    "tl": "Tagalog",
}

PARAKEET = Engine(
    name="parakeet",
    title="Parakeet v3",
    languages=PARAKEET_LANGUAGES,
    packages=("onnx-asr[cpu]==0.12.0", "onnxruntime==1.32.0"),
    files=(
        _hf(
            _PARAKEET_REPO,
            _PARAKEET_REV,
            "encoder-model.int8.onnx",
            "parakeet/encoder-model.int8.onnx",
            652183999,
            "6139d2fa7e1b086097b277c7149725edbab89cc7c7ae64b23c741be4055aff09",
        ),
        _hf(
            _PARAKEET_REPO,
            _PARAKEET_REV,
            "decoder_joint-model.int8.onnx",
            "parakeet/decoder_joint-model.int8.onnx",
            18202004,
            "eea7483ee3d1a30375daedc8ed83e3960c91b098812127a0d99d1c8977667a70",
        ),
        _hf(
            _PARAKEET_REPO,
            _PARAKEET_REV,
            "vocab.txt",
            "parakeet/vocab.txt",
            93939,
            "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d",
        ),
        _hf(
            _PARAKEET_REPO,
            _PARAKEET_REV,
            "config.json",
            "parakeet/config.json",
            97,
            "666903c76b9798caf2c210afd4f6cd60b08a8dbf9800ec8d7a3bc0d2148ac466",
        ),
        _hf(
            _SILERO_REPO,
            _SILERO_REV,
            "silero_vad.onnx",
            "silero/silero_vad.onnx",
            2327524,
            "1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3",
        ),
        _hf(
            _SILERO_REPO,
            _SILERO_REV,
            "config.json",
            "silero/config.json",
            30,
            "1094039d370c82889582ba739a3d1caac5754c8b3a17a66a534200c9f72086e2",
        ),
    ),
    model_mb=673,
    runtime_mb=170,
    licence="CC-BY-4.0",
)

MOONSHINE = Engine(
    name="moonshine",
    title="Moonshine",
    languages=MOONSHINE_LANGUAGES,
    packages=("moonshine-voice==0.1.6",),
    model_mb=260,
    runtime_mb=110,
    streams=True,
    per_language=True,
    # The non-English models are released under the Moonshine Community
    # License, which is non-commercial; the downloader says so itself.
    restricted_languages=frozenset(MOONSHINE_LANGUAGES) - {"en"},
    licence="MIT (English), Moonshine Community License (others)",
)

# Parakeet first: the default, and the order /voice lists them.
ENGINES: dict[str, Engine] = {e.name: e for e in (PARAKEET, MOONSHINE)}
DEFAULT = "parakeet"


def get(name: str) -> Engine | None:
    return ENGINES.get(str(name or "").strip().lower())


def languages_line(name: str, lang: str = "") -> str:
    """The languages an engine hears, in words, for a sentence the model or the
    user reads."""
    e = get(name)
    if e is None:
        return ""
    if e.per_language:
        code = lang if lang in e.languages else "en"
        return e.languages[code]
    return ", ".join(e.languages.values())
