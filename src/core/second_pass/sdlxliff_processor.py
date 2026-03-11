import csv
import difflib
import logging

from lxml import etree

logger = logging.getLogger(__name__)


class SDLXLIFFProcessor:
    """Proofread every <mrk mtype="seg"> in a Trados .sdlxliff file."""

    def __init__(self, file_path, llm_function, instructions):
        self.file_path = file_path
        self.llm_function = llm_function
        self.instructions = instructions

    # ── helpers ────────────────────────────────────────────────────

    @staticmethod
    def _local(elem):
        tag = elem.tag
        return tag.split('}', 1)[1] if tag.startswith('{') else tag

    @staticmethod
    def _is_seg_mrk(elem):
        return SDLXLIFFProcessor._local(elem) == 'mrk' and elem.get('mtype') == 'seg'

    @staticmethod
    def _text(elem):
        return ''.join(elem.itertext()).strip()

    @staticmethod
    def _child(parent, local):
        for ch in parent:
            if SDLXLIFFProcessor._local(ch) == local:
                return ch
        return None

    @staticmethod
    def _write_mrk(mrk, text):
        for ch in list(mrk):
            mrk.remove(ch)
        mrk.text = text

    @staticmethod
    def _diff(old, new):
        parts = []
        for tok in difflib.ndiff(old.split(), new.split()):
            if tok.startswith('- '):
                parts.append(f'[-{tok[2:]}-]')
            elif tok.startswith('+ '):
                parts.append(f'[+{tok[2:]}+]')
            elif tok.startswith('  '):
                parts.append(tok[2:])
        return ' '.join(parts)

    # ── segment extraction ────────────────────────────────────────

    def _collect_segments(self, root):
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
            if target is None:
                continue

            src_by_mid = {}
            if seg_src is not None:
                for m in seg_src.iter():
                    if self._is_seg_mrk(m):
                        src_by_mid[m.get('mid', '')] = m

            src_fallback = self._text(source) if source is not None else ''

            for t_mrk in target.iter():
                if not self._is_seg_mrk(t_mrk):
                    continue
                tgt_text = self._text(t_mrk)
                if not tgt_text:
                    continue
                mid = t_mrk.get('mid', '')
                s_mrk = src_by_mid.get(mid)
                src_text = self._text(s_mrk) if s_mrk is not None else src_fallback
                segments.append({
                    'tu_id': tu_id,
                    'mid': mid,
                    'mrk': t_mrk,
                    'src': src_text,
                    'tgt': tgt_text,
                })
        return segments

    @staticmethod
    def _langs(root):
        for el in root.iter():
            if SDLXLIFFProcessor._local(el) == 'file':
                return el.get('source-language', 'source'), el.get('target-language', 'target')
        return 'source', 'target'

    # ── main entry point ──────────────────────────────────────────

    async def run(self, output_xml_path, output_csv_path, progress_callback=None):
        parser = etree.XMLParser(remove_blank_text=False, strip_cdata=False, recover=False)
        try:
            tree = etree.parse(self.file_path, parser)
        except Exception as exc:
            logger.error("Failed to parse SDLXLIFF: %s", exc)
            return False

        root = tree.getroot()
        src_lang, tgt_lang = self._langs(root)
        segments = self._collect_segments(root)
        total = len(segments)
        logger.info("SDLXLIFF proofreader: %d segments (%s -> %s)", total, src_lang, tgt_lang)

        if total == 0:
            tree.write(output_xml_path, encoding='utf-8', xml_declaration=True)
            return True

        audit = []
        changed = 0

        for idx, seg in enumerate(segments):
            src_text = seg['src']
            tgt_text = seg['tgt']

            # Build surrounding context (up to 5 segments before/after)
            ctx_parts_before = []
            for j in range(max(0, idx - 5), idx):
                ctx_parts_before.append(f"  [{j+1}] {segments[j]['tgt']}")
            ctx_parts_after = []
            for j in range(idx + 1, min(total, idx + 6)):
                ctx_parts_after.append(f"  [{j+1}] {segments[j]['tgt']}")

            ctx_before = "Previous segments:\n" + "\n".join(ctx_parts_before) if ctx_parts_before else ""
            ctx_after = "Following segments:\n" + "\n".join(ctx_parts_after) if ctx_parts_after else ""
            context_block = "\n".join(filter(None, [ctx_before, ctx_after]))

            inst_with_context = self.instructions
            if context_block:
                inst_with_context = (
                    f"{self.instructions}\n\n"
                    f"SURROUNDING CONTEXT (for reference only, do NOT translate these):\n"
                    f"{context_block}"
                )

            try:
                refined = await self.llm_function(
                    src_text, tgt_text, inst_with_context, src_lang, tgt_lang,
                )
            except Exception as exc:
                logger.warning("LLM error segment %d/%d (mid=%s): %s",
                               idx + 1, total, seg['mid'], exc)
                refined = None

            if not refined or not str(refined).strip():
                refined = tgt_text
            else:
                refined = str(refined).strip()

            self._write_mrk(seg['mrk'], refined)

            if refined != tgt_text:
                changed += 1

            audit.append({
                'Segment ID': seg['tu_id'],
                'Mid': seg['mid'],
                'Source': src_text,
                'Pass 1 Translation': tgt_text,
                'Pass 2 Refined': refined,
                'Changes': self._diff(tgt_text, refined),
            })

            if progress_callback:
                progress_callback(idx + 1, total)

        logger.info("Proofreading done: %d/%d changed", changed, total)

        tree.write(output_xml_path, encoding='utf-8', xml_declaration=True)

        if audit:
            cols = ['Segment ID', 'Mid', 'Source',
                    'Pass 1 Translation', 'Pass 2 Refined', 'Changes']
            with open(output_csv_path, 'w', newline='', encoding='utf-8') as fh:
                w = csv.DictWriter(fh, fieldnames=cols)
                w.writeheader()
                w.writerows(audit)
            logger.info("Audit CSV: %s", output_csv_path)

        return True
