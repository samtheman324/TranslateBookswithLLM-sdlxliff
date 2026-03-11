"""
Dual-Pass Processor for SDLXLIFF files.

Implements an automated two-pass workflow:
  Pass 1 (Translation): Translate German <source> to English.
  Pass 2 (Surgical Polish): Refine the English draft using surrounding context.

Features:
  - Tag Guard: Validates XML inline tags after Pass 2; reverts to Pass 1 if corrupted.
  - CSV Audit: Exports Segment ID | Source | Pass 1 Draft | Pass 2 Refined | Status.
  - UTF-8 encoding throughout.
"""

import csv
import difflib
import logging
import re

from lxml import etree

logger = logging.getLogger(__name__)


class DualPassProcessor:
    """Parse, translate, polish, and reconstruct an SDLXLIFF file."""

    def __init__(self, file_path, translate_fn, polish_fn, polish_instructions):
        """
        Args:
            file_path: Path to the input .sdlxliff file.
            translate_fn: async (source_text, src_lang, tgt_lang) -> str
            polish_fn: async (source_text, draft, prev_targets, instructions, src_lang, tgt_lang) -> str
            polish_instructions: Free-text polish instructions from the user.
        """
        self.file_path = file_path
        self.translate_fn = translate_fn
        self.polish_fn = polish_fn
        self.polish_instructions = polish_instructions

    # ── XML helpers ───────────────────────────────────────────────

    @staticmethod
    def _local(elem):
        tag = elem.tag
        return tag.split('}', 1)[1] if tag.startswith('{') else tag

    @staticmethod
    def _is_seg_mrk(elem):
        return DualPassProcessor._local(elem) == 'mrk' and elem.get('mtype') == 'seg'

    @staticmethod
    def _text(elem):
        return ''.join(elem.itertext()).strip()

    @staticmethod
    def _child(parent, local):
        for ch in parent:
            if DualPassProcessor._local(ch) == local:
                return ch
        return None

    @staticmethod
    def _write_mrk(mrk, text):
        for ch in list(mrk):
            mrk.remove(ch)
        mrk.text = text

    # ── Tag Guard ─────────────────────────────────────────────────

    @staticmethod
    def _diff(old, new):
        """Inline word-level diff: [-removed-] [+added+]."""
        parts = []
        for tok in difflib.ndiff(old.split(), new.split()):
            if tok.startswith('- '):
                parts.append(f'[-{tok[2:]}-]')
            elif tok.startswith('+ '):
                parts.append(f'[+{tok[2:]}+]')
            elif tok.startswith('  '):
                parts.append(tok[2:])
        return ' '.join(parts)

    _TAG_RE = re.compile(r'<(?:g|x)\b[^>]*/?>|</g>')

    @classmethod
    def _extract_tags(cls, text):
        """Return sorted list of inline XML tags (<g>, <x>, </g>)."""
        return sorted(cls._TAG_RE.findall(text))

    @classmethod
    def tags_match(cls, reference, candidate):
        """True when candidate contains the same inline tags as reference."""
        return cls._extract_tags(reference) == cls._extract_tags(candidate)

    # ── Segment collection ────────────────────────────────────────

    def _collect_segments(self, root):
        import copy
        segments = []
        for tu in root.iter():
            if self._local(tu) != 'trans-unit':
                continue
            if tu.get('translate') == 'no':
                continue

            tu_id = tu.get('id', '')
            seg_src = self._child(tu, 'seg-source')
            target = self._child(tu, 'target')
            source = self._child(tu, 'source')

            # Ensure target element exists (create from seg-source if missing)
            if target is None:
                if seg_src is not None:
                    target = copy.deepcopy(seg_src)
                    if 'seg-source' in target.tag:
                        target.tag = target.tag.replace('seg-source', 'target')
                    else:
                        ns = tu.nsmap.get(tu.prefix) if tu.prefix else tu.nsmap.get(None)
                        target.tag = f"{{{ns}}}target" if ns else "target"
                    target.set("state", "translated")
                    if seg_src is not None:
                        seg_src.addnext(target)
                    elif source is not None:
                        source.addnext(target)
                    else:
                        tu.append(target)
                elif source is not None:
                    ns = tu.nsmap.get(tu.prefix) if tu.prefix else tu.nsmap.get(None)
                    target = etree.SubElement(tu, f"{{{ns}}}target" if ns else "target")
                    target.set("state", "translated")
                else:
                    continue

            # Build mid -> source-mrk map from seg-source
            src_by_mid = {}
            if seg_src is not None:
                for m in seg_src.iter():
                    if self._is_seg_mrk(m):
                        src_by_mid[m.get('mid', '')] = m

            src_fallback = self._text(source) if source is not None else ''

            # Get all mrk elements in target (will be filled in)
            target_mrks = [m for m in target.iter() if self._is_seg_mrk(m)]

            if not target_mrks and seg_src is not None:
                # Target has no mrk structure - recreate from seg-source
                for child in list(target):
                    target.remove(child)
                target.text = seg_src.text
                for child in seg_src:
                    target.append(copy.deepcopy(child))
                target_mrks = [m for m in target.iter() if self._is_seg_mrk(m)]

            if target_mrks:
                for t_mrk in target_mrks:
                    mid = t_mrk.get('mid', '')
                    s_mrk = src_by_mid.get(mid)
                    src_text = self._text(s_mrk) if s_mrk is not None else src_fallback
                    if not src_text.strip():
                        continue
                    segments.append({
                        'tu_id': tu_id,
                        'mid': mid,
                        'mrk': t_mrk,
                        'target': target,
                        'src': src_text,
                    })
            elif src_fallback.strip():
                # Single-segment fallback (no mrk structure)
                segments.append({
                    'tu_id': tu_id,
                    'mid': '0',
                    'mrk': target,  # write text directly to target element
                    'target': target,
                    'src': src_fallback,
                })

        return segments

    @staticmethod
    def _langs(root):
        for el in root.iter():
            if DualPassProcessor._local(el) == 'file':
                return el.get('source-language', 'source'), el.get('target-language', 'target')
        return 'source', 'target'

    # ── Main entry points ─────────────────────────────────────────

    def _parse(self):
        """Parse the SDLXLIFF and return (tree, root, src_lang, tgt_lang, segments)."""
        parser = etree.XMLParser(remove_blank_text=False, strip_cdata=False, recover=False)
        tree = etree.parse(self.file_path, parser)
        root = tree.getroot()
        src_lang, tgt_lang = self._langs(root)
        segments = self._collect_segments(root)
        return tree, root, src_lang, tgt_lang, segments

    async def run_pass1(self, output_xml_path, progress_callback=None):
        """
        Execute Pass 1 (translation only).

        Writes the pass-1 draft into each target element and saves the XML.

        Returns a dict with intermediate state needed by run_pass2, or None on failure.
        """
        try:
            tree, root, src_lang, tgt_lang, segments = self._parse()
        except Exception as exc:
            logger.error("Failed to parse SDLXLIFF: %s", exc)
            return None

        total = len(segments)
        logger.info("Pass 1: %d segments (%s -> %s)", total, src_lang, tgt_lang)

        if total == 0:
            tree.write(output_xml_path, encoding='utf-8', xml_declaration=True)
            return {'drafts': [], 'output_xml_path': output_xml_path, 'total': 0}

        drafts = []

        for idx, seg in enumerate(segments):
            src_text = seg['src']

            try:
                draft = await self.translate_fn(src_text, src_lang, tgt_lang)
            except Exception as exc:
                logger.warning("Pass 1 error segment %d/%d (mid=%s): %s",
                               idx + 1, total, seg['mid'], exc)
                draft = None

            if not draft or not str(draft).strip():
                draft = src_text  # Fallback: keep source
            else:
                draft = str(draft).strip()

            # Write draft into target element
            self._write_mrk(seg['mrk'], draft)

            # Set the SDLXLIFF target element state
            target_elem = seg.get('target')
            if target_elem is not None:
                target_elem.set('state', 'translated')

            drafts.append({
                'tu_id': seg['tu_id'],
                'mid': seg['mid'],
                'src': src_text,
                'draft': draft,
            })

            if progress_callback:
                progress_callback(idx + 1, total, src_text, draft)

        logger.info("Pass 1 done: %d segments translated", total)
        tree.write(output_xml_path, encoding='utf-8', xml_declaration=True)

        return {
            'drafts': drafts,
            'output_xml_path': output_xml_path,
            'total': total,
        }

    async def run_pass2(self, pass1_xml_path, output_xml_path, output_csv_path,
                        drafts, progress_callback=None):
        """
        Execute Pass 2 (surgical polish) on the Pass 1 output.

        Args:
            pass1_xml_path: Path to the XML written by run_pass1.
            output_xml_path: Final output XML path.
            output_csv_path: Audit CSV path.
            drafts: The list of draft dicts returned by run_pass1.
            progress_callback: Optional (current, total, ...) callback.

        Returns True on success.
        """
        try:
            parser = etree.XMLParser(remove_blank_text=False, strip_cdata=False, recover=False)
            tree = etree.parse(pass1_xml_path, parser)
        except Exception as exc:
            logger.error("Failed to parse pass-1 XML: %s", exc)
            return False

        root = tree.getroot()
        src_lang, tgt_lang = self._langs(root)
        segments = self._collect_segments(root)
        total_all = len(segments)

        if total_all == 0:
            tree.write(output_xml_path, encoding='utf-8', xml_declaration=True)
            return True

        # Build a lookup from (tu_id, mid) -> draft info
        draft_lookup = {}
        for d in drafts:
            draft_lookup[(d['tu_id'], d['mid'])] = d

        total = total_all
        audit = []
        completed_targets = []
        review_counter = 0

        for idx, seg in enumerate(segments):
            src_text = seg['src']
            key = (seg['tu_id'], seg['mid'])
            draft_info = draft_lookup.get(key)
            draft = draft_info['draft'] if draft_info else self._text(seg['mrk'])

            review_counter += 1

            # Build context: up to 2 preceding English targets
            prev_targets = completed_targets[-2:] if len(completed_targets) >= 2 else list(completed_targets)

            try:
                refined = await self.polish_fn(
                    src_text, draft, prev_targets,
                    self.polish_instructions, src_lang, tgt_lang,
                )
            except Exception as exc:
                logger.warning("Pass 2 error segment %d/%d (mid=%s): %s",
                               review_counter, total, seg['mid'], exc)
                refined = None

            if not refined or not str(refined).strip():
                refined = draft
            else:
                refined = str(refined).strip()

            # Tag Guard
            status = 'ok'
            if not self.tags_match(draft, refined):
                logger.warning("Tag guard: Pass 2 corrupted tags for segment %s, reverting to Pass 1",
                               seg['mid'])
                refined = draft
                status = 'tag-guard-reverted'

            self._write_mrk(seg['mrk'], refined)
            completed_targets.append(refined)

            # Update SDLXLIFF target state to 'translated' after Pass 2
            target_elem = seg.get('target')
            if target_elem is not None:
                target_elem.set('state', 'translated')

            audit.append({
                'Segment ID': seg['tu_id'],
                'Mid': seg['mid'],
                'Source': src_text,
                'Pass 1 Draft': draft,
                'Pass 2 Refined': refined,
                'Changes': self._diff(draft, refined) if draft != refined else '',
                'Status': status,
            })

            if progress_callback:
                progress_callback(review_counter, total, src_text, draft, refined)

        logger.info("Pass 2 done: %d segments polished (of %d total)", review_counter, total_all)

        tree.write(output_xml_path, encoding='utf-8', xml_declaration=True)

        if audit:
            cols = ['Segment ID', 'Mid', 'Source', 'Pass 1 Draft', 'Pass 2 Refined',
                    'Changes', 'Status']
            with open(output_csv_path, 'w', newline='', encoding='utf-8-sig') as fh:
                w = csv.DictWriter(fh, fieldnames=cols)
                w.writeheader()
                w.writerows(audit)
            logger.info("Audit CSV: %s", output_csv_path)

        return True

    async def run(self, output_xml_path, output_csv_path, progress_callback=None):
        """
        Execute the full dual-pass workflow (pass 1 + pass 2 back-to-back).

        Kept for backwards compatibility.
        """
        pass1_result = await self.run_pass1(output_xml_path, progress_callback=progress_callback)
        if pass1_result is None:
            return False
        if pass1_result['total'] == 0:
            return True
        return await self.run_pass2(
            output_xml_path, output_xml_path, output_csv_path,
            pass1_result['drafts'], progress_callback=progress_callback,
        )
