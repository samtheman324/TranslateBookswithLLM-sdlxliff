import os
import difflib
import docx
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
import asyncio
import logging

logger = logging.getLogger('docx_processor')

class DOCXProcessor:
    def __init__(self, file_path, llm_function, instructions):
        """
        file_path: Path to the .docx file
        llm_function: Async function that takes (text, instructions) and returns refined text
        instructions: The refinement system prompt
        """
        self.file_path = file_path
        self.llm_function = llm_function
        self.instructions = instructions

    def _mark_as_tracked_change(self, paragraph, original_text, new_text):
        """
        Clears paragraph and rebuilds it with wdRevisionInsert and wdRevisionDelete 
        using difflib to compare. 
        """
        # Clear existing paragraph runs
        p = paragraph._p
        for child in list(p):
            p.remove(child)

        # Basic difflib word-level comparison
        matcher = difflib.SequenceMatcher(None, original_text.split(), new_text.split())
        
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == 'equal':
                self._add_run(p, ' '.join(original_text.split()[i1:i2]) + ' ')
            elif tag == 'delete':
                self._add_deletion(p, ' '.join(original_text.split()[i1:i2]) + ' ')
            elif tag == 'insert':
                self._add_insertion(p, ' '.join(new_text.split()[j1:j2]) + ' ')
            elif tag == 'replace':
                self._add_deletion(p, ' '.join(original_text.split()[i1:i2]) + ' ')
                self._add_insertion(p, ' '.join(new_text.split()[j1:j2]) + ' ')

    def _add_run(self, parent, text):
        if not text.strip(): return
        r = OxmlElement('w:r')
        t = OxmlElement('w:t')
        t.set(qn('xml:space'), 'preserve')
        t.text = text
        r.append(t)
        parent.append(r)

    def _add_deletion(self, parent, text):
        if not text.strip(): return
        del_node = OxmlElement('w:del')
        del_node.set(qn('w:id'), '0')
        del_node.set(qn('w:author'), 'LLM Refiner')
        
        r = OxmlElement('w:r')
        delText = OxmlElement('w:delText')
        delText.set(qn('xml:space'), 'preserve')
        delText.text = text
        r.append(delText)
        del_node.append(r)
        parent.append(del_node)

    def _add_insertion(self, parent, text):
        if not text.strip(): return
        ins_node = OxmlElement('w:ins')
        ins_node.set(qn('w:id'), '1')
        ins_node.set(qn('w:author'), 'LLM Refiner')

        r = OxmlElement('w:r')
        t = OxmlElement('w:t')
        t.set(qn('xml:space'), 'preserve')
        t.text = text
        r.append(t)
        ins_node.append(r)
        parent.append(ins_node)

    async def run(self, output_docx_path, batch_size=5, progress_callback=None):
        try:
            document = docx.Document(self.file_path)
            paragraphs = [p for p in document.paragraphs if p.text.strip()]
            total_paragraphs = len(paragraphs)
            
            for i in range(0, total_paragraphs, batch_size):
                batch = paragraphs[i:i+batch_size]
                
                # Create concurrent formatting requests
                tasks = []
                for p in batch:
                    tasks.append(self.llm_function(p.text, self.instructions))
                
                refined_texts = await asyncio.gather(*tasks)

                for p, original_text, refined_text in zip(batch, [p.text for p in batch], refined_texts):
                    # Only apply tracked changes if the text actually changed
                    if original_text != refined_text:
                        self._mark_as_tracked_change(p, original_text, refined_text)

                if progress_callback:
                    progress_callback(min(i + batch_size, total_paragraphs), total_paragraphs)

            document.save(output_docx_path)
            return True
        except Exception as e:
            logger.error(f"Error processing DOCX: {e}")
            return False
