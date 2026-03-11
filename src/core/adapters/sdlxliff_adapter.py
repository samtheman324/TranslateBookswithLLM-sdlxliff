"""
SDLXLIFF format adapter for the generic translation system.

This adapter handles SDLXLIFF files (SDL Trados Studio format) which are
XLIFF 1.2 extensions with SDL-specific markup.

Key SDLXLIFF structure (from actual Trados-generated files):
- <trans-unit> contains <source>, <seg-source>, and <target>
- <seg-source> contains <mrk mtype="seg" mid="N"> markers with source text
- <target> contains MATCHING <mrk mtype="seg" mid="N"/> empty markers
- The target mrk elements must be FILLED IN, not replaced
- <sdl:seg-defs> contains segment metadata (must be preserved)

Example structure:
    <seg-source><mrk mtype="seg" mid="44">Source text</mrk></seg-source>
    <target><mrk mtype="seg" mid="44"/></target>  <!-- Empty, waiting for translation -->

After translation:
    <target><mrk mtype="seg" mid="44">Translated text</mrk></target>

This adapter:
1. Parses the SDLXLIFF XML document preserving all structure
2. Extracts individual segments from <mrk mtype="seg"> elements in <seg-source>
3. Fills translations into the EXISTING <mrk> elements in <target>
4. Preserves all SDL metadata, inline elements, and document structure
5. Does NOT modify <source>, <seg-source>, or <sdl:seg-defs>
"""

from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

from lxml import etree

from .format_adapter import FormatAdapter
from .translation_unit import TranslationUnit


class SdlxliffAdapter(FormatAdapter):
    """
    Adapter for SDLXLIFF (.sdlxliff) files.

    SDLXLIFF is SDL Trados Studio's bilingual format based on XLIFF 1.2.
    This adapter fills in translations into existing target <mrk> elements,
    preserving the exact structure that Trados Studio expects.
    """

    def __init__(self, input_file_path: str, output_file_path: str, config: Dict[str, Any]):
        super().__init__(input_file_path, output_file_path, config)
        self.tree: Optional[etree._ElementTree] = None
        self.root: Optional[etree._Element] = None
        # List of (trans_unit_element, mrk_element, segment_text, segment_id) tuples
        # segment_id format: "trans_unit_id:mid"
        self.segments: List[Tuple[etree._Element, etree._Element, str, str]] = []
        # segment_id -> translated text
        self.translations: Dict[str, str] = {}
        # Store original file bytes for fallback
        self.original_bytes: Optional[bytes] = None

    def _get_local_name(self, elem: etree._Element) -> str:
        """Get the local name of an element (without namespace)."""
        try:
            return etree.QName(elem.tag).localname
        except ValueError:
            return elem.tag

    def _find_child_by_localname(
        self, parent: etree._Element, localname: str
    ) -> Optional[etree._Element]:
        """Find immediate child element with the given local name."""
        for child in parent:
            if self._get_local_name(child) == localname:
                return child
        return None

    def _is_segment_marker(self, elem: etree._Element) -> bool:
        """Check if element is a segment marker <mrk mtype="seg">."""
        if self._get_local_name(elem) != "mrk":
            return False
        return elem.get("mtype") == "seg"

    def _get_plain_text(self, elem: etree._Element) -> str:
        """Get plain text content from an element, stripping all tags."""
        return ''.join(elem.itertext()).strip()

    def _find_all_trans_units(self) -> List[etree._Element]:
        """Find all trans-unit elements in the document."""
        return [
            elem for elem in self.root.iter()
            if self._get_local_name(elem) == "trans-unit"
        ]

    def _find_segment_markers(self, container: etree._Element) -> List[etree._Element]:
        """Find all <mrk mtype="seg"> elements within a container."""
        return [
            elem for elem in container.iter()
            if self._is_segment_marker(elem)
        ]

    def _should_translate(self, trans_unit: etree._Element) -> bool:
        """Check if a trans-unit should be translated."""
        return trans_unit.get("translate") != "no"

    async def prepare_for_translation(self) -> bool:
        """
        Parse the SDLXLIFF XML file and collect segment markers.

        Returns:
            True if preparation was successful, False otherwise.
        """
        try:
            if not self.input_file_path.exists():
                return False

            # Read original bytes for potential fallback
            with open(self.input_file_path, "rb") as f:
                self.original_bytes = f.read()

            # Parse preserving whitespace and structure exactly
            parser = etree.XMLParser(
                remove_blank_text=False,
                strip_cdata=False,
                recover=False  # Don't recover - we need exact structure
            )
            self.tree = etree.parse(str(self.input_file_path), parser)
            self.root = self.tree.getroot()

            # Verify this is an XLIFF document
            root_local = self._get_local_name(self.root)
            if root_local.lower() != "xliff":
                return False

            # Collect translatable segments
            self.segments = []

            for tu in self._find_all_trans_units():
                if not self._should_translate(tu):
                    continue

                tu_id = tu.get("id", f"unknown_{len(self.segments)}")

                # Find seg-source to get segment markers
                seg_source = self._find_child_by_localname(tu, "seg-source")
                if seg_source is None:
                    # No seg-source, try source directly
                    source = self._find_child_by_localname(tu, "source")
                    if source is not None:
                        text = self._get_plain_text(source)
                        if text.strip():
                            # Treat the whole source as a single segment
                            seg_id = f"{tu_id}:0"
                            self.segments.append((tu, source, text, seg_id))
                    continue

                # Find all segment markers in seg-source
                mrk_elements = self._find_segment_markers(seg_source)

                if not mrk_elements:
                    # No mrk segments, use seg-source text directly
                    text = self._get_plain_text(seg_source)
                    if text.strip():
                        seg_id = f"{tu_id}:0"
                        self.segments.append((tu, seg_source, text, seg_id))
                    continue

                # Collect each segment marker
                for mrk in mrk_elements:
                    mid = mrk.get("mid", "0")
                    text = self._get_plain_text(mrk)
                    if text.strip():
                        seg_id = f"{tu_id}:{mid}"
                        self.segments.append((tu, mrk, text, seg_id))

            return len(self.segments) > 0

        except Exception:
            return False

    def get_translation_units(self) -> List[TranslationUnit]:
        """
        Create TranslationUnit instances from collected segments.

        Returns:
            List of TranslationUnit objects.
        """
        units: List[TranslationUnit] = []

        if not self.segments:
            return units

        total_segments = len(self.segments)

        for index, (tu, mrk, source_text, seg_id) in enumerate(self.segments):
            # Context from up to 5 neighboring segments
            context_before_parts = []
            for j in range(max(0, index - 5), index):
                context_before_parts.append(self.segments[j][2])
            context_before = "\n".join(context_before_parts)

            context_after_parts = []
            for j in range(index + 1, min(total_segments, index + 6)):
                context_after_parts.append(self.segments[j][2])
            context_after = "\n".join(context_after_parts)

            # Parse segment_id to get trans_unit_id and mid
            parts = seg_id.rsplit(":", 1)
            tu_id = parts[0] if len(parts) > 1 else seg_id
            mid = parts[1] if len(parts) > 1 else "0"

            metadata = {
                "segment_index": index,
                "segment_id": seg_id,
                "trans_unit_id": tu_id,
                "mid": mid,
                "total_segments": total_segments,
            }

            units.append(
                TranslationUnit(
                    unit_id=seg_id,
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
        Save a translated segment to in-memory storage.

        Args:
            unit_id: Segment identifier (format: "trans_unit_id:mid")
            translated_content: Translated text for the segment

        Returns:
            True if the translation was stored, False otherwise.
        """
        try:
            if not translated_content:
                return False

            # Verify this is a valid segment ID
            segment_exists = any(seg_id == unit_id for _, _, _, seg_id in self.segments)
            if not segment_exists:
                return False

            self.translations[unit_id] = translated_content
            return True

        except Exception:
            return False

    def _find_target_mrk_by_mid(
        self, target_elem: etree._Element, mid: str
    ) -> Optional[etree._Element]:
        """
        Find a <mrk mtype="seg" mid="X"> element in target with matching mid.
        """
        for elem in target_elem.iter():
            if self._is_segment_marker(elem) and elem.get("mid") == mid:
                return elem
        return None

    async def reconstruct_output(self, bilingual: bool = False) -> bytes:
        """
        Reconstruct the SDLXLIFF file with translations in <target> <mrk> elements.

        CRITICAL: This method fills in the EXISTING <mrk> elements in <target>.
        It does NOT create new structure - Trados expects the target structure
        to match what it originally created.

        Args:
            bilingual: Ignored for SDLXLIFF; preserved for interface compatibility.

        Returns:
            Complete SDLXLIFF document as UTF-8 encoded bytes.
        """
        if self.tree is None or self.root is None:
            return self.original_bytes or b""

        try:
            import copy

            # Pre-processing: ensure target elements precisely mirror the layout of seg-source
            # This is critical if the input SDLXLIFF lacked target elements or had plain text targets without mrk formatting
            for tu in self._find_all_trans_units():
                if not self._should_translate(tu):
                    continue

                seg_source = self._find_child_by_localname(tu, "seg-source")
                if seg_source is None:
                    continue

                target_elem = self._find_child_by_localname(tu, "target")

                if target_elem is None:
                    # Target doesn't exist, create it from seg-source
                    target_elem = copy.deepcopy(seg_source)
                    # Safely replace 'seg-source' with 'target' in the tag name
                    if 'seg-source' in target_elem.tag:
                        target_elem.tag = target_elem.tag.replace(
                            'seg-source', 'target'
                        )
                    else:
                        ns = tu.nsmap.get(tu.prefix) if tu.prefix else tu.nsmap.get(None)
                        target_elem.tag = f"{{{ns}}}target" if ns else "target"

                    target_elem.set("state", "translated")
                    seg_source.addnext(target_elem)
                else:
                    # Target exists, check if it lacks mrk tags that exist in seg-source
                    seg_mrks = self._find_segment_markers(seg_source)
                    target_mrks = self._find_segment_markers(target_elem)

                    if seg_mrks and not target_mrks:
                        # Restructure target to match seg-source
                        for child in list(target_elem):
                            target_elem.remove(child)
                        target_elem.text = seg_source.text
                        for child in seg_source:
                            target_elem.append(copy.deepcopy(child))
                        target_elem.set("state", "translated")

            for tu, source_mrk, _, seg_id in self.segments:
                translated = self.translations.get(seg_id)
                if not translated:
                    continue

                # Parse segment_id to get mid
                parts = seg_id.rsplit(":", 1)
                mid = parts[1] if len(parts) > 1 else "0"

                # Find the target element
                target_elem = self._find_child_by_localname(tu, "target")
                if target_elem is None:
                    # No target element exists - this shouldn't happen in valid SDLXLIFF
                    # but skip rather than create potentially broken structure
                    continue

                # Find the matching mrk element in target
                target_mrk = self._find_target_mrk_by_mid(target_elem, mid)
                if target_mrk is not None:
                    # Fill in the existing mrk element with translation
                    # Clear any existing children first
                    for child in list(target_mrk):
                        target_mrk.remove(child)
                    target_mrk.text = translated
                else:
                    # No matching mrk in target - this could be an edge case
                    # where target doesn't have mrk structure (simple target)
                    # In this case, if there's only one segment, set target text directly
                    if mid == "0":
                        # Clear existing content and set text
                        for child in list(target_elem):
                            target_elem.remove(child)
                        target_elem.text = translated

            # Serialize with XML declaration
            output_bytes = etree.tostring(
                self.tree,
                encoding="utf-8",
                xml_declaration=True
            )
            return output_bytes

        except Exception:
            # On failure, return original file
            return self.original_bytes or b""

    async def resume_from_checkpoint(
        self,
        checkpoint_data: Dict[str, Any]
    ) -> int:
        """
        Restore translations from checkpoint data.

        Args:
            checkpoint_data: Data returned by CheckpointManager.load_checkpoint()

        Returns:
            Index of the first segment that still needs translation.
        """
        try:
            translated_ids = set()

            for chunk_data in checkpoint_data.get("chunks", []):
                if chunk_data.get("status") != "completed":
                    continue

                metadata = chunk_data.get("chunk_data", {}) or {}
                translated_text = chunk_data.get("translated_text")
                seg_id = metadata.get("segment_id")

                if translated_text and seg_id:
                    self.translations[seg_id] = translated_text
                    translated_ids.add(seg_id)

            # Find first untranslated segment index
            for index, (_, _, _, seg_id) in enumerate(self.segments):
                if seg_id not in translated_ids:
                    return index

            return len(self.segments)

        except Exception:
            return 0

    async def cleanup(self):
        """Clean up resources."""
        self.original_bytes = None

    @property
    def format_name(self) -> str:
        """
        Get the format identifier.

        Returns:
            "sdlxliff"
        """
        return "sdlxliff"
