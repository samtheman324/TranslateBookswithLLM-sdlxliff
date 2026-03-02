"""
XLIFF 1.2 format adapter for the generic translation system.

This adapter handles standard XLIFF 1.2 files (.xliff, .xlf) by:
1. Parsing the XLIFF XML document
2. Treating each <trans-unit> <source> as a translation unit
3. Storing translated text in memory
4. Writing translations into <target> elements
5. Supporting resume from checkpoint via unit_index metadata

Notes:
- This implementation targets standard XLIFF 1.2 documents.
- For SDLXLIFF files (SDL Trados format), use sdlxliff_adapter.py instead.
- The adapter focuses on text content inside <source> elements and writes
  plain translated text into corresponding <target> elements.
"""

from pathlib import Path
from typing import List, Dict, Any, Optional

from lxml import etree

from .format_adapter import FormatAdapter
from .translation_unit import TranslationUnit


class XliffAdapter(FormatAdapter):
    """
    Adapter for standard XLIFF 1.2 (.xliff, .xlf) files.

    Each <trans-unit> element becomes a single TranslationUnit whose content
    is the textual content of its <source> element. Translations are written
    back into <target> elements when reconstructing the output file.

    Note: For SDLXLIFF files, use SdlxliffAdapter instead.
    """

    def __init__(self, input_file_path: str, output_file_path: str, config: Dict[str, Any]):
        super().__init__(input_file_path, output_file_path, config)
        self.tree: Optional[etree._ElementTree] = None
        self.root: Optional[etree._Element] = None
        self.trans_units: List[etree._Element] = []
        # unit_index -> translated text
        self.translations: Dict[int, str] = {}

    async def prepare_for_translation(self) -> bool:
        """
        Parse the XLIFF XML file and collect <trans-unit> elements.

        Returns:
            True if preparation was successful, False otherwise.
        """
        try:
            if not self.input_file_path.exists():
                return False

            self.tree = etree.parse(str(self.input_file_path))
            self.root = self.tree.getroot()

            # Basic sanity check: root element should be <xliff>
            try:
                root_qname = etree.QName(self.root.tag)
            except ValueError:
                return False

            if root_qname.localname.lower() != "xliff":
                # Not an XLIFF document
                return False

            # Collect all <trans-unit> elements in document order
            self.trans_units = [
                elem
                for elem in self.root.iter()
                if etree.QName(elem.tag).localname == "trans-unit"
            ]

            # Filter out units that do not contain a <source>
            self.trans_units = [
                tu for tu in self.trans_units
                if any(etree.QName(child.tag).localname == "source" for child in tu)
            ]

            return len(self.trans_units) > 0

        except Exception:
            return False

    def get_translation_units(self) -> List[TranslationUnit]:
        """
        Create TranslationUnit instances from collected <trans-unit> elements.

        Returns:
            List of TranslationUnit objects.
        """
        units: List[TranslationUnit] = []

        if not self.trans_units:
            return units

        # Precompute plain source texts for simple before/after context
        plain_texts: List[str] = []
        for tu in self.trans_units:
            source_elem = None
            for child in tu:
                if etree.QName(child.tag).localname == "source":
                    source_elem = child
                    break
            if source_elem is not None:
                text = "".join(source_elem.itertext()).strip()
            else:
                text = ""
            plain_texts.append(text)

        total_units = len(self.trans_units)

        for index, (tu, source_text) in enumerate(zip(self.trans_units, plain_texts)):
            if not source_text:
                # Skip empty units to avoid wasting LLM calls
                continue

            # Simple neighbor-based context
            context_before = plain_texts[index - 1] if index > 0 else ""
            context_after = plain_texts[index + 1] if index < total_units - 1 else ""

            unit_id = f"unit_{index}"
            metadata = {
                "unit_index": index,
                "trans_unit_id": tu.get("id"),
                "total_units": total_units,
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
            unit_id: Identifier in the form "unit_{index}"
            translated_content: Translated text for the corresponding <source>

        Returns:
            True if the translation was stored, False otherwise.
        """
        try:
            if not translated_content:
                return False

            parts = unit_id.split("_")
            if len(parts) != 2:
                return False

            unit_index = int(parts[1])

            if unit_index < 0 or unit_index >= len(self.trans_units):
                return False

            self.translations[unit_index] = translated_content
            return True

        except Exception:
            return False

    async def reconstruct_output(self, bilingual: bool = False) -> bytes:
        """
        Reconstruct the XLIFF file with <target> elements filled with translations.

        The bilingual flag is accepted for API compatibility but does not change
        behavior: XLIFF is inherently bilingual (source + target).

        Args:
            bilingual: Ignored for XLIFF; preserved for interface compatibility.

        Returns:
            Complete XLIFF document as UTF-8 encoded bytes.
        """
        if self.tree is None or self.root is None:
            # Nothing to reconstruct
            return b""

        try:
            for index, tu in enumerate(self.trans_units):
                translated = self.translations.get(index)
                if not translated:
                    # Leave existing target (if any) unchanged
                    continue

                source_elem = None
                for child in tu:
                    if etree.QName(child.tag).localname == "source":
                        source_elem = child
                        break

                if source_elem is None:
                    continue

                # Find existing <target> sibling
                target_elem = None
                for child in tu:
                    if etree.QName(child.tag).localname == "target":
                        target_elem = child
                        break

                # Create <target> if missing, preserving namespace of <source>
                if target_elem is None:
                    qname = etree.QName(source_elem.tag)
                    if qname.namespace:
                        target_tag = f"{{{qname.namespace}}}target"
                    else:
                        target_tag = "target"
                    target_elem = etree.SubElement(tu, target_tag)

                # Copy xml:lang attribute from source if present
                source_lang = source_elem.get("{http://www.w3.org/XML/1998/namespace}lang")
                if source_lang and target_elem.get("{http://www.w3.org/XML/1998/namespace}lang") is None:
                    target_elem.set("{http://www.w3.org/XML/1998/namespace}lang", source_lang)

                # Mark as translated (optional but common in XLIFF)
                if target_elem.get("state") is None:
                    target_elem.set("state", "translated")

                # Set translated text
                target_elem.text = translated

            # Serialize XML with declaration
            output_bytes = etree.tostring(
                self.tree,
                encoding="utf-8",
                xml_declaration=True
            )
            return output_bytes

        except Exception:
            # On failure, fall back to original file bytes
            try:
                with open(self.input_file_path, "rb") as f:
                    return f.read()
            except Exception:
                return b""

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
                unit_index = metadata.get("unit_index")

                if translated_text and unit_index is not None:
                    try:
                        idx = int(unit_index)
                    except (TypeError, ValueError):
                        continue

                    if 0 <= idx < len(self.trans_units):
                        self.translations[idx] = translated_text

            return checkpoint_data.get("resume_from_index", 0)

        except Exception:
            return 0

    async def cleanup(self):
        """
        Clean up resources (no-op for XLIFF adapter).
        """
        # Nothing to clean up for XLIFF files
        pass

    @property
    def format_name(self) -> str:
        """
        Get the format identifier.

        Returns:
            "xliff"
        """
        return "xliff"

