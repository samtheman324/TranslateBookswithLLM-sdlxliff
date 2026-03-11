"""
Reporting utilities for translation processes.
"""
import csv
import os
from typing import List, Tuple, Optional

def write_refinement_report(
    output_path: str,
    diffs: List[Tuple[str, str, str]],
    log_callback=None
) -> Optional[str]:
    """
    Write refinement changes to a CSV file.

    Args:
        output_path: Path to save the CSV report
        diffs: List of tuples (unit_id, original_text, refined_text)
        log_callback: Optional logging callback

    Returns:
        Path to the saved report, or None if failed
    """
    try:
        # Generate filename based on output path
        # If output_path is 'book.epub', report is 'book_refinement_report.csv'
        base_dir = os.path.dirname(output_path)
        filename = os.path.basename(output_path)
        name, _ = os.path.splitext(filename)
        report_filename = f"{name}_refinement_report.csv"
        report_path = os.path.join(base_dir, report_filename)

        with open(report_path, 'w', newline='', encoding='utf-8-sig') as f:
            writer = csv.writer(f)
            writer.writerow(['Unit ID', 'Original Draft', 'Refined Translation'])
            
            count = 0
            for item in diffs:
                # Handle potential None values safely
                uid = str(item[0]) if item[0] is not None else ""
                orig = str(item[1]) if item[1] is not None else ""
                ref = str(item[2]) if item[2] is not None else ""
                
                writer.writerow([uid, orig, ref])
                count += 1
                
        if log_callback:
            log_callback("report_generated", f"📝 Refinement report saved: {report_filename} ({count} entries)")
            
        return report_path
    
    except Exception as e:
        if log_callback:
            log_callback("report_error", f"Failed to generate refinement report: {str(e)}")
        return None
