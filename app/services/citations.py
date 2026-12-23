"""Recognize explicit bracketed source labels, without inferring factual support."""
import re

_GROUP = re.compile(r"\[\s*(S[0-9]+(?:\s*[,;]\s*S[0-9]+)*)\s*\]", re.I | re.ASCII)
_LABEL = re.compile(r"S[0-9]+", re.I | re.ASCII)


def citation_labels(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        label.upper() for group in _GROUP.finditer(text)
        for label in _LABEL.findall(group[1])
    ))
