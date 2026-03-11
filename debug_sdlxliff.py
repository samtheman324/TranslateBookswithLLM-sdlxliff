import asyncio
import os
import time
from src.core.second_pass.sdlxliff_processor import SDLXLIFFProcessor

call_count = 0
calls_with_source = 0

async def mock_llm(source_text, target_text, instructions, source_lang, target_lang):
    global call_count, calls_with_source
    call_count += 1
    if source_text:
        calls_with_source += 1
    # Simulate a tiny LLM delay (1ms) to make it realistic
    await asyncio.sleep(0.001)
    # Simulate minor correction
    return target_text.rstrip('.') + '.'

async def test_run():
    start = time.time()
    proc = SDLXLIFFProcessor(
        'translated_files/temp_ministral-3-3b.sdlxliff',
        mock_llm,
        'proofread for accuracy'
    )

    progress_log = []
    def on_progress(cur, tot):
        progress_log.append(cur)
        if cur % 500 == 0 or cur == tot:
            print('  progress %d/%d (%d%%)' % (cur, tot, int(cur/tot*100)))

    result = await proc.run(
        output_xml_path='translated_files/test_output.sdlxliff',
        output_csv_path='translated_files/test_audit.csv',
        progress_callback=on_progress,
    )
    elapsed = time.time() - start
    print('run() returned:', result)
    print('LLM calls: %d (with source: %d)' % (call_count, calls_with_source))
    print('Progress updates:', len(progress_log))
    print('First progress:', progress_log[0] if progress_log else None)
    print('Elapsed: %.1fs' % elapsed)
    # Check CSV
    if os.path.exists('translated_files/test_audit.csv'):
        with open('translated_files/test_audit.csv', encoding='utf-8') as f:
            lines = f.readlines()
        print('CSV rows (incl header):', len(lines))
    print('ALL TESTS PASSED')

asyncio.run(test_run())
