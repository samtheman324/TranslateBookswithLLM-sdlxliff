"""
Termbase (translation memory / glossary) utility.

Parses a CSV termbase file with the following column layout:
  Column 1 (index 0): Source term (German)
  Column 2 (index 1): Required target term (English)
  Column 3 (index 2): Notes / context for the translator

Terms found in a given chunk of source text are injected into the
translation prompt so the LLM uses the approved terminology.
"""

import csv
import re
from pathlib import Path
from typing import List, Dict


def load_termbase(csv_path: str) -> List[Dict[str, str]]:
    """
    Load a termbase from a CSV file.

    Expected CSV columns:
        1. source_term  – Term in the source language (German)
        2. target_term  – Required translation (English)
        3. notes        – Optional translator notes / context

    Rows with an empty source or target term are skipped.
    The file is read with UTF-8-sig encoding to handle Excel-exported CSVs
    that carry a BOM.

    Args:
        csv_path: Absolute or relative path to the CSV file.

    Returns:
        List of dicts with keys ``source``, ``target``, and ``notes``.
    """
    terms: List[Dict[str, str]] = []
    path = Path(csv_path)

    # Try UTF-8-sig first (handles BOM from Excel), fall back to latin-1
    for encoding in ('utf-8-sig', 'utf-8', 'latin-1'):
        try:
            with open(path, newline='', encoding=encoding) as fh:
                reader = csv.reader(fh)
                for row in reader:
                    if not row:
                        continue
                    # Require at least source + target columns
                    if len(row) < 2:
                        continue
                    source = row[0].strip()
                    target = row[1].strip()
                    notes = row[2].strip() if len(row) >= 3 else ''
                    if source and target:
                        terms.append({'source': source, 'target': target, 'notes': notes})
            break  # Successfully read
        except (UnicodeDecodeError, LookupError):
            continue

    return terms


def find_relevant_terms(text: str, termbase: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """
    Return only the termbase entries whose source term appears in *text*.

    Matching is case-insensitive.  Both a word-boundary search and a plain
    substring search are attempted so that compound German words (which do
    not have internal spaces) are still matched when the full compound is
    listed in the termbase.

    Args:
        text:      The source text chunk to search within.
        termbase:  Full list of term dicts as returned by :func:`load_termbase`.

    Returns:
        Filtered list of term dicts that are relevant to *text*.
    """
    if not text or not termbase:
        return []

    text_lower = text.lower()
    relevant: List[Dict[str, str]] = []

    for term in termbase:
        source_lower = term['source'].lower()
        # Prefer word-boundary match for accuracy
        try:
            pattern = r'(?<![^\W_])' + re.escape(source_lower) + r'(?![^\W_])'
            if re.search(pattern, text_lower, re.IGNORECASE | re.UNICODE):
                relevant.append(term)
                continue
        except re.error:
            pass
        # Fallback: plain substring match (handles compound words, etc.)
        if source_lower in text_lower:
            relevant.append(term)

    return relevant


def format_termbase_section(relevant_terms: List[Dict[str, str]]) -> str:
    """
    Format a list of relevant termbase entries as a prompt section.

    Returns an empty string when *relevant_terms* is empty so callers can
    safely concatenate the result without adding unwanted whitespace.

    Args:
        relevant_terms: Filtered list of term dicts (from :func:`find_relevant_terms`).

    Returns:
        Formatted Markdown section to be embedded in the system prompt.
    """
    if not relevant_terms:
        return ''

    lines = [
        '# TERMBASE — MANDATORY TERMINOLOGY',
        '',
        'The following terms appear in the text you are translating.',
        '**You MUST use the specified translation for each term — no exceptions.**',
        'Notes (where present) provide context to help you apply the term correctly.',
        '',
        '| Source Term | Required Translation | Notes |',
        '|---|---|---|',
    ]
    for term in relevant_terms:
        source = term['source'].replace('|', '\\|')
        target = term['target'].replace('|', '\\|')
        notes  = term['notes'].replace('|', '\\|') if term['notes'] else '—'
        lines.append(f'| {source} | {target} | {notes} |')

    lines.append('')
    return '\n'.join(lines)
