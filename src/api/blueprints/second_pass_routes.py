from flask import Blueprint, request, jsonify
import os
import asyncio
import uuid
import threading
import logging
from werkzeug.utils import secure_filename
from src.core.second_pass.sdlxliff_processor import SDLXLIFFProcessor
from src.core.llm_client import LLMClient
from pathlib import Path

from src.config import OUTPUT_DIR
from src.utils.termbase import find_relevant_terms, format_termbase_section, load_termbase

logger = logging.getLogger(__name__)


def create_second_pass_blueprint(state_manager=None, socketio=None):
    bp = Blueprint('second_pass', __name__)
    job_statuses = {}

    def _run_job(job_id, input_path, filename, instructions,
                 model, provider_type, api_endpoint=None, openai_endpoint=None,
                 termbase_path=''):
        job_statuses[job_id] = {'status': 'processing', 'progress': 0}

        # Load termbase (path must be inside uploads dir)
        termbase_data = []
        if termbase_path:
            try:
                tb_resolved = Path(termbase_path).resolve()
                uploads_dir = (Path(OUTPUT_DIR) / 'uploads').resolve()
                tb_resolved.relative_to(uploads_dir)
                termbase_data = load_termbase(str(tb_resolved))
            except Exception:
                pass  # Security violation or load error — skip

        def on_progress(current, total):
            pct = int((current / total) * 100) if total else 0
            job_statuses[job_id]['progress'] = pct
            if socketio:
                socketio.emit('second_pass_progress',
                              {'job_id': job_id, 'progress': pct})

        # Build one shared LLM client for the whole job
        kw = {}
        if provider_type == 'ollama' and api_endpoint:
            kw['api_endpoint'] = api_endpoint
        elif provider_type == 'openai' and (openai_endpoint or api_endpoint):
            kw['api_endpoint'] = openai_endpoint or api_endpoint

        client = LLMClient(provider_type=provider_type, model=model, **kw)

        async def proofread(src, tgt, inst, src_lang, tgt_lang):
            system = (
                f"You are an expert translation proofreader for "
                f"{src_lang} -> {tgt_lang} translations.\n"
                f"Compare the TRANSLATION to the SOURCE. Fix spelling, grammar, "
                f"accuracy, fluency, and terminology errors.\n"
                f"Return ONLY the corrected translation. "
                f"No explanations, no markdown, no quotation marks.\n"
                f"If the translation is already correct, return it unchanged."
            )
            parts = []
            if src:
                parts.append(f"SOURCE ({src_lang}):\n{src}")
            parts.append(f"TRANSLATION ({tgt_lang}):\n{tgt}")
            if termbase_data:
                relevant = find_relevant_terms(src, termbase_data)
                tb_section = format_termbase_section(relevant)
                if tb_section:
                    parts.append(f"REQUIRED TERMINOLOGY (use these translations exactly):\n{tb_section}")
            if inst:
                parts.append(f"ADDITIONAL INSTRUCTIONS:\n{inst}")
            prompt = "\n\n".join(parts)

            resp = await client.generate(prompt, system_prompt=system)
            if resp and resp.content:
                cleaned = resp.content.strip().strip('"').strip("'").strip()
                return cleaned if cleaned else tgt
            return tgt

        try:
            processor = SDLXLIFFProcessor(input_path, proofread, instructions)
            out_xml = os.path.join(OUTPUT_DIR, f"refined_{filename}")
            out_csv = os.path.join(OUTPUT_DIR, f"audit_{filename}.csv")

            asyncio.run(processor.run(out_xml, out_csv, progress_callback=on_progress))

            job_statuses[job_id] = {
                'status': 'completed',
                'progress': 100,
                'result': {
                    'xml_file': f"refined_{filename}",
                    'csv_file': f"audit_{filename}.csv",
                },
            }
        except Exception as e:
            logger.exception("Second-pass job %s failed", job_id)
            job_statuses[job_id] = {'status': 'error', 'error': str(e)}

    @bp.route('/api/second_pass/start', methods=['POST'])
    def start_second_pass():
        if 'file' not in request.files:
            return jsonify({'error': 'No file provided'}), 400
        f = request.files['file']
        if f.filename == '':
            return jsonify({'error': 'No selected file'}), 400

        filename = secure_filename(f.filename)
        ext = os.path.splitext(filename)[1].lower()
        if ext != '.sdlxliff':
            return jsonify({'error': 'Only .sdlxliff files are supported'}), 400

        input_path = os.path.join(OUTPUT_DIR, f"temp_{filename}")
        f.save(input_path)

        instructions = request.form.get('instructions', '')
        model = request.form.get('model', 'llama3')
        provider_type = request.form.get('provider', 'ollama')
        api_endpoint = request.form.get('api_endpoint')
        openai_endpoint = request.form.get('openai_endpoint')

        termbase_path = request.form.get('termbase_path', '')
        job_id = str(uuid.uuid4())
        t = threading.Thread(
            target=_run_job,
            args=(job_id, input_path, filename, instructions,
                  model, provider_type, api_endpoint, openai_endpoint,
                  termbase_path),
            daemon=True,
        )
        t.start()
        return jsonify({'status': 'started', 'job_id': job_id})

    @bp.route('/api/second_pass/status/<job_id>', methods=['GET'])
    def check_status(job_id):
        status = job_statuses.get(job_id)
        if not status:
            return jsonify({'error': 'Job not found'}), 404
        return jsonify(status)

    return bp
