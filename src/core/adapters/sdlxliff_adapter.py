"""
SDL XLIFF format adapter for the generic translation system.

This adapter handles SDL Trados SDLXLIFF files (.sdlxliff) by:
1. Parsing the SDLXLIFF XML document preserving SDL-specific namespaces
2. Treating each <mrk mtype="seg"> inside <seg-source> as a translation unit
3. Skipping locked/confirmed segments (conf="ApprovedSignOff" or locked="true")
4. Writing translations back into matching <mrk> elements in <target>
5. Updating SDL segment confidence to "Translated" for translated segments
6. Supporting resume from checkpoint

Notes:
- SDLXLIFF is based on XLIFF 1.2 but with substantial SDL-specific extensions.
- The SDL namespace is http://sdl.com/FileTypes/SdlXliff/1.0
- Translatable text lives inside <seg-source><mrk mtype="seg" mid="N">…</mrk></seg-source>
  not directly under <source>.
- For standard XLIFF 1.2 files (.xliff, .xlf), use XliffAdapter instead.
"""

from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

from lxml import etree

from .format_adapter import FormatAdapter
from .translation_unit import TranslationUnit

SDL_NAMESPACE = "http://sdl.com/FileTypes/SdlXliff/1.0"


class SdlxliffAdapter(FormatAdapter):
    """
    Adapter for SDL Trados SDLXLIFF (.sdlxliff) files.

    Each <mrk mtype="seg"> element inside a <seg-source> becomes one independent
    TranslationUnit. Translations are written back into matching <mrk> elements
    in the corresponding <target> element.
    """

    def __init__(self, input_file_path: str, output_file_path: str, config: Dict[str, Any]):
        super().__init__(input_file_path, output_file_path, config)
        self.tree: Optional[etree._ElementTree] = None
        self.root: Optional[etree._Element] = None
        # List of (trans_unit_element, mrk_element, mrk_mid_str) tuples
        self.segments: List[Tuple[etree._Element, etree._Element, str]] = []
        # unit_id -> translated text
        self.translations: Dict[str, str] = {}

    async def prepare_for_translation(self) -> bool:
        """
        Parse the SDLXLIFF XML file and collect translatable <mrk> segments.

        Returns:
            True if preparation was successful and segments were found, False otherwise.
        """
        try:
            if not self.input_file_path.exists():
                return False

            self.tree = etree.parse(str(self.input_file_path))
            self.root = self.tree.getroot()

            # Verify root element is <xliff>
            try:
                root_qname = etree.QName(self.root.tag)
            except ValueError:
                return False

            if root_qname.localname.lower() != "xliff":
                return False

            # Verify this is an SDLXLIFF by checking for the SDL namespace
            doc_str = etree.tostring(self.root, encoding="unicode")
            if "sdl.com/FileTypes/SdlXliff" not in doc_str:
                return False

            self.segments = []

            # Collect all <trans-unit> elements
            for tu_index, tu in enumerate(self.root.iter()):
                if etree.QName(tu.tag).localname != "trans-unit":
                    continue

                # Build a map of mrk mid -> sdl:seg conf for locked-segment detection
                locked_mids = self._get_skipped_mids(tu)

                # Find <seg-source> child
                for child in tu:
                    if etree.QName(child.tag).localname != "seg-source":
                        continue
                    # Find <mrk mtype="seg"> grandchildren
                    for mrk in child:
                        if etree.QName(mrk.tag).localname != "mrk":
                            continue
                        if mrk.get("mtype") != "seg":
                            continue
                        mid = mrk.get("mid", "")

                        # Skip locked/confirmed segments
                        if mid in locked_mids:
                            continue

                        self.segments.append((tu, mrk, mid))

            return len(self.segments) > 0

        except Exception:
            return False

    def _get_skipped_mids(self, trans_unit: etree._Element) -> set:
        """
        Return a set of mrk mid values that correspond to locked or ApprovedSignOff segments.

        Args:
            trans_unit: A <trans-unit> element

        Returns:
            Set of mid strings that should be skipped.
        """
        locked = set()

        for child in trans_unit:
            if etree.QName(child.tag).localname != "seg-defs":
                continue
            for seg in child:
                if etree.QName(seg.tag).localname != "seg":
                    continue
                mid = seg.get("id", "")
                conf = seg.get("conf", "")
                is_locked = seg.get("locked", "false").lower() == "true"
                if conf == "ApprovedSignOff" or is_locked:
                    locked.add(mid)

        return locked

    def get_translation_units(self) -> List[TranslationUnit]:
        """
        Create TranslationUnit instances from collected <mrk> segments.

        Returns:
            List of TranslationUnit objects.
        """
        units: List[TranslationUnit] = []

        if not self.segments:
            return units

        # Pre-compute plain text for all segments for context
        plain_texts: List[str] = []
        for _, mrk, _ in self.segments:
            plain_texts.append("".join(mrk.itertext()).strip())

        total = len(self.segments)

        # Build a lookup for trans_unit_index by trans_unit element identity
        tu_index_map: Dict[int, int] = {}
        current_tu_index = 0
        prev_tu_id = None
        for seg_index, (tu, mrk, mid) in enumerate(self.segments):
            tu_id_attr = id(tu)
            if tu_id_attr != prev_tu_id:
                if prev_tu_id is not None:
                    current_tu_index += 1
                prev_tu_id = tu_id_attr
            tu_index_map[seg_index] = current_tu_index

        for seg_index, (tu, mrk, mid) in enumerate(self.segments):
            source_text = plain_texts[seg_index]
            if not source_text:
                continue

            context_before = plain_texts[seg_index - 1] if seg_index > 0 else ""
            context_after = plain_texts[seg_index + 1] if seg_index < total - 1 else ""

            tu_index = tu_index_map[seg_index]
            unit_id = f"seg_{tu_index}_{mid}"
            metadata = {
                "trans_unit_index": tu_index,
                "trans_unit_id": tu.get("id"),
                "seg_mrk_mid": mid,
                "total_units": total,
            }

            units.append(
                TranslationUnit(
                    unit_id=unit_id,
                    content=source_text,
                    context_before=context_before,
                    context_after=context_after,
                    metadata=metadata,
                )
            )

        return units

    async def save_unit_translation(
        self,
        unit_id: str,
        translated_content: str
    ) -> bool:
        """
        Save a translated unit to in-memory storage.

        Args:
            unit_id: Identifier in the form "seg_{trans_unit_index}_{mrk_mid}"
            translated_content: Translated text

        Returns:
            True if the translation was stored, False otherwise.
        """
        try:
            if not translated_content:
                return False
            self.translations[unit_id] = translated_content
            return True
        except Exception:
            return False

    async def reconstruct_output(self, bilingual: bool = False) -> bytes:
        """
        Reconstruct the SDLXLIFF file with <target> elements filled with translations.

        For each translated segment, this:
        - Finds or creates the corresponding <target><mrk> element
        - Clears inline child elements and sets translated text
        - Updates the <sdl:seg conf="Translated"> attribute

        Args:
            bilingual: Ignored; SDLXLIFF is inherently bilingual.

        Returns:
            Complete SDLXLIFF document as UTF-8 encoded bytes.
        """
        if self.tree is None or self.root is None:
            return b""

        try:
            # Build a lookup for trans_unit_index (same logic as get_translation_units)
            tu_index_map: Dict[int, int] = {}
            current_tu_index = 0
            prev_tu_id = None
            for seg_index, (tu, mrk, mid) in enumerate(self.segments):
                tu_id_attr = id(tu)
                if tu_id_attr != prev_tu_id:
                    if prev_tu_id is not None:
                        current_tu_index += 1
                    prev_tu_id = tu_id_attr
                tu_index_map[seg_index] = current_tu_index

            for seg_index, (tu, mrk, mid) in enumerate(self.segments):
                tu_index = tu_index_map[seg_index]
                unit_id = f"seg_{tu_index}_{mid}"
                translated = self.translations.get(unit_id)
                if not translated:
                    continue

                # Find or create <target> element in <trans-unit>
                target_elem = None
                seg_source_elem = None
                for child in tu:
                    local = etree.QName(child.tag).localname
                    if local == "target":
                        target_elem = child
                    elif local == "seg-source":
                        seg_source_elem = child

                if target_elem is None:
                    # Create <target> using the same namespace as <seg-source>
                    if seg_source_elem is not None:
                        qname = etree.QName(seg_source_elem.tag)
                        target_tag = (
                            f"{{{qname.namespace}}}target"
                            if qname.namespace
                            else "target"
                        )
                    else:
                        target_tag = "target"
                    target_elem = etree.SubElement(tu, target_tag)

                # Find or create the matching <mrk mid="{mid}"> in <target>
                target_mrk = None
                for child in target_elem:
                    if (
                        etree.QName(child.tag).localname == "mrk"
                        and child.get("mtype") == "seg"
                        and child.get("mid") == mid
                    ):
                        target_mrk = child
                        break

                if target_mrk is None:
                    mrk_qname = etree.QName(mrk.tag)
                    new_mrk_tag = (
                        f"{{{mrk_qname.namespace}}}mrk"
                        if mrk_qname.namespace
                        else "mrk"
                    )
                    target_mrk = etree.SubElement(
                        target_elem,
                        new_mrk_tag,
                        attrib={"mtype": "seg", "mid": mid},
                    )

                # Clear inline children and set translated text
                for child in list(target_mrk):
                    target_mrk.remove(child)
                target_mrk.text = translated

                # Update <sdl:seg conf="Translated"> in <sdl:seg-defs>
                self._update_seg_conf(tu, mid, "Translated")

            output_bytes = etree.tostring(
                self.tree,
                encoding="utf-8",
                xml_declaration=True,
            )
            return output_bytes

        except Exception:
            try:
                with open(self.input_file_path, "rb") as f:
                    return f.read()
            except Exception:
                return b""

    def _update_seg_conf(
        self,
        trans_unit: etree._Element,
        mid: str,
        new_conf: str,
    ) -> None:
        """
        Update the conf attribute of the matching <sdl:seg> element.

        Args:
            trans_unit: The <trans-unit> element
            mid: The mrk mid value identifying the segment
            new_conf: The new conf value (e.g. "Translated")
        """
        for child in trans_unit:
            if etree.QName(child.tag).localname != "seg-defs":
                continue
            for seg in child:
                if etree.QName(seg.tag).localname == "seg" and seg.get("id") == mid:
                    seg.set("conf", new_conf)
                    return

    async def resume_from_checkpoint(
        self,
        checkpoint_data: Dict[str, Any]
    ) -> int:
        """
        Restore translations from checkpoint data.

        Args:
            checkpoint_data: Data returned by CheckpointManager.load_checkpoint()

        Returns:
            Index of the first unit that still needs translation.
        """
        try:
            for chunk_data in checkpoint_data.get("chunks", []):
                if chunk_data.get("status") != "completed":
                    continue

                metadata = chunk_data.get("chunk_data", {}) or {}
                translated_text = chunk_data.get("translated_text")
                trans_unit_index = metadata.get("trans_unit_index")
                seg_mrk_mid = metadata.get("seg_mrk_mid")

                if translated_text and trans_unit_index is not None and seg_mrk_mid is not None:
                    unit_id = f"seg_{trans_unit_index}_{seg_mrk_mid}"
                    self.translations[unit_id] = translated_text

            return checkpoint_data.get("resume_from_index", 0)

        except Exception:
            return 0

    async def cleanup(self):
        """
        Clean up resources (no-op for SDLXLIFF adapter).
        """
        pass

    @property
    def format_name(self) -> str:
        """
        Get the format identifier.

        Returns:
            "sdlxliff"
        """
        return "sdlxliff"
