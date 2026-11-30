"""Saneado de texto que llega de Claude Code antes de guardarlo o mostrarlo.

Todo texto se trata como dato no confiable (prompt injection, caracteres invisibles,
secretos). Se eliminan controles y caracteres bidi/invisibles, se enmascaran patrones
de credenciales reconocibles y se trunca.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import PurePosixPath, PureWindowsPath

_INVISIBLE = {
    "​", "‌", "‍", "‎", "‏", "⁠", "﻿",
    "‪", "‫", "‬", "‭", "‮",
    "⁦", "⁧", "⁨", "⁩",
}

_SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"xox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}"),
    re.compile(r"(?i)((?:password|passwd|pwd|secret|token|api[_-]?key)\s*[=:]\s*)\S+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
]


def redact(text: str) -> str:
    for pat in _SECRET_PATTERNS:
        if pat.groups:
            text = pat.sub(lambda m: m.group(1) + "[REDACTED]", text)
        else:
            text = pat.sub("[REDACTED]", text)
    return text


def clean(value: object, max_chars: int) -> str:
    """Convierte a str, quita controles/invisibles, enmascara secretos y trunca."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = text[: max_chars * 4]  # cota previa para no procesar megas
    out = []
    for ch in text:
        if ch in _INVISIBLE:
            continue
        if ch in "\n\t":
            out.append(ch)
            continue
        cat = unicodedata.category(ch)
        if cat.startswith("C"):  # Cc, Cf, Cs, Co, Cn
            continue
        out.append(ch)
    text = redact("".join(out)).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def project_from_cwd(cwd: object) -> str:
    """Solo el nombre de la carpeta del proyecto; nunca la ruta completa (contiene el usuario)."""
    if not isinstance(cwd, str) or not cwd.strip():
        return "desconocido"
    p = PureWindowsPath(cwd) if ("\\" in cwd or ":" in cwd) else PurePosixPath(cwd)
    name = p.name or str(p)
    return clean(name, 80) or "desconocido"


def short_id(value: object, n: int = 8) -> str:
    s = value if isinstance(value, str) else ""
    s = re.sub(r"[^A-Za-z0-9\-]", "", s)
    return s[:n]
