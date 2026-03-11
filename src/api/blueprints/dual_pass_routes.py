"""
Dual-Pass workflow routes for SDLXLIFF files.

Provides endpoints that:
  1. Start Pass 1 – translates each segment, then pauses
  2. Continue Pass 2 – surgically polishes the draft using context
  3. Writes the polished result back into the <target> tags
  4. Exports an audit CSV
"""

import asyncio
import json
import logging
import os
import threading
import uuid
from pathlib import Path

from flask import Blueprint, request, jsonify
from werkzeug.utils import secure_filename

from src.config import OUTPUT_DIR
from src.core.llm_client import LLMClient
from src.core.second_pass.dual_pass_processor import DualPassProcessor
from src.core.quality_scorer import CometKiwiScorer
from src.utils.termbase import load_termbase, find_relevant_terms, format_termbase_section

logger = logging.getLogger(__name__)


def create_dual_pass_blueprint(socketio=None):
    bp = Blueprint('dual_pass', __name__)
    job_statuses = {}

    # Shared COMET-Kiwi scorer instance (lazy-loaded on first use)
    _scorer = None

    def _get_scorer(threshold=0.80):
        nonlocal _scorer
        if _scorer is None:
            # Set the HF token for gated model access
            os.environ['HF_TOKEN'] = os.environ.get('HF_TOKEN', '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')
            _scorer = CometKiwiScorer(threshold=threshold)
        return _scorer

    def _load_termbase_safe(termbase_path):
        """Load a termbase CSV, enforcing that it lives inside the uploads folder."""
        if not termbase_path:
            return []
        try:
            tb_path = Path(termbase_path).resolve()
            uploads_dir = (Path(OUTPUT_DIR) / 'uploads').resolve()
            tb_path.relative_to(uploads_dir)   # raises ValueError if outside
            return load_termbase(str(tb_path))
        except (ValueError, Exception):
            logger.warning("Dual-pass: termbase path rejected or unreadable: %s", termbase_path)
            return []

    def _build_client(provider_type, model, form):
        """Build an LLMClient from form parameters."""
        kw = {'model': model}
        if provider_type == 'ollama':
            endpoint = form.get('api_endpoint')
            if endpoint:
                kw['api_endpoint'] = endpoint
        elif provider_type == 'openai':
            endpoint = form.get('openai_endpoint') or form.get('api_endpoint')
            if endpoint:
                kw['api_endpoint'] = endpoint
            api_key = form.get('openai_api_key')
            if api_key:
                kw['api_key'] = api_key
        elif provider_type == 'gemini':
            api_key = form.get('gemini_api_key')
            if api_key:
                kw['api_key'] = api_key
        elif provider_type == 'openrouter':
            api_key = form.get('openrouter_api_key')
            if api_key:
                kw['api_key'] = api_key
        elif provider_type == 'mistral':
            api_key = form.get('mistral_api_key')
            if api_key:
                kw['api_key'] = api_key
        elif provider_type == 'deepseek':
            api_key = form.get('deepseek_api_key')
            if api_key:
                kw['api_key'] = api_key
        elif provider_type == 'poe':
            api_key = form.get('poe_api_key')
            if api_key:
                kw['api_key'] = api_key

        client = LLMClient(provider_type=provider_type, **kw)
        return client

    # ── Pass 1 background worker ──────────────────────────────────

    class _JobCancelled(BaseException):
        pass

    def _run_pass1(job_id, input_path, filename, form):
        job_statuses[job_id] = {'status': 'processing', 'progress': 0, 'phase': 'pass1'}

        pass1_provider = form.get('pass1_provider', 'ollama')
        pass1_model = form.get('pass1_model', 'llama3')
        pass1_instructions = form.get('pass1_instructions', '').strip()

        polish_instructions = form.get('polish_instructions', '')

        # Load termbase if a path was saved in the form
        termbase_data = []
        termbase_path = form.get('termbase_path', '')
        if termbase_path:
            try:
                tb_resolved = Path(termbase_path).resolve()
                uploads_dir = (Path(OUTPUT_DIR) / 'uploads').resolve()
                tb_resolved.relative_to(uploads_dir)
                termbase_data = load_termbase(str(tb_resolved))
            except Exception:
                pass  # Security violation or load error — skip

        client1 = _build_client(pass1_provider, pass1_model, form)

        # Override temperature if specified (overrules LM Studio setting)
        _pass1_temp = form.get('pass1_temperature', '').strip()
        if _pass1_temp:
            try:
                client1._get_provider()._temperature = float(_pass1_temp)
            except (ValueError, AttributeError):
                pass

        def on_progress(current, total, src_text=None, translation=None,
                        comet_score=None, segment_state=None, quality_rating=None):
            if job_statuses.get(job_id, {}).get('cancelled'):
                raise _JobCancelled()
            pct = int((current / total) * 100) if total else 0
            job_statuses[job_id]['progress'] = pct
            if socketio:
                socketio.emit('dual_pass_progress',
                              {'job_id': job_id, 'progress': pct,
                               'current': current, 'total': total, 'phase': 'pass1',
                               'src_text': src_text, 'translation': translation,
                               'comet_score': round(comet_score, 4) if comet_score is not None else None,
                               'segment_state': segment_state,
                               'quality_rating': quality_rating})

        # Pass 1: translate
        async def translate_fn(src_text, src_lang, tgt_lang):
            termbase_block = ""
            if termbase_data:
                relevant = find_relevant_terms(src_text, termbase_data)
                tb_section = format_termbase_section(relevant)
                if tb_section:
                    termbase_block = f"\nTERMBASE — USE THESE TRANSLATIONS EXACTLY:\n{tb_section}"
            instruction_block = f"\nADDITIONAL INSTRUCTIONS:\n{pass1_instructions}" if pass1_instructions else ""
            system = (
                f"You are an expert translator from {src_lang} to {tgt_lang}.\n"
                f"Translate the following text accurately and naturally.\n"
                f"Return ONLY the translation. No explanations, no markdown, no quotation marks."
                f"{termbase_block}"
                f"{instruction_block}"
            )
            provider = client1._get_provider()
            resp = await provider.generate(src_text, system_prompt=system)
            if resp and resp.content:
                return resp.content.strip().strip('"').strip("'").strip()
            return src_text

        # Dummy polish_fn (not used in pass 1, but needed for processor init)
        async def polish_fn_stub(src_text, draft, prev_targets, instructions, src_lang, tgt_lang):
            return draft

        try:
            pass1_xml = os.path.join(OUTPUT_DIR, f"pass1_{filename}")

            # Initialize quality scorer (lazy-loads model on first call)
            scorer = _get_scorer(threshold=0.80)

            processor = DualPassProcessor(input_path, translate_fn, polish_fn_stub,
                                          polish_instructions, scorer=scorer)

            pass1_result = asyncio.run(processor.run_pass1(pass1_xml, progress_callback=on_progress))

            if pass1_result is None:
                raise RuntimeError("Pass 1 failed to parse the input file")

            # Save intermediate state for pass 2
            drafts_path = os.path.join(OUTPUT_DIR, f"drafts_{job_id}.json")
            with open(drafts_path, 'w', encoding='utf-8') as f:
                json.dump(pass1_result['drafts'], f, ensure_ascii=False)

            # Store all form data so pass 2 can rebuild a client
            form_path = os.path.join(OUTPUT_DIR, f"form_{job_id}.json")
            with open(form_path, 'w', encoding='utf-8') as f:
                json.dump(form, f, ensure_ascii=False)

            job_statuses[job_id] = {
                'status': 'pass1_complete',
                'progress': 100,
                'phase': 'pass1',
                'filename': filename,
                'pass1_xml': f"pass1_{filename}",
                'drafts_file': f"drafts_{job_id}.json",
                'form_file': f"form_{job_id}.json",
                'total_segments': pass1_result['total'],
                'accepted': pass1_result.get('accepted', 0),
                'needs_review': pass1_result.get('needs_review', 0),
            }

            if socketio:
                socketio.emit('dual_pass_progress',
                              {'job_id': job_id, 'progress': 100,
                               'status': 'pass1_complete', 'phase': 'pass1',
                               'total_segments': pass1_result['total'],
                               'accepted': pass1_result.get('accepted', 0),
                               'needs_review': pass1_result.get('needs_review', 0)})

        except _JobCancelled:
            logger.info("Dual-pass Pass 1 job %s cancelled", job_id)
            job_statuses[job_id] = {'status': 'cancelled'}
            if socketio:
                socketio.emit('dual_pass_progress',
                              {'job_id': job_id, 'status': 'cancelled'})
        except Exception as e:
            logger.exception("Dual-pass Pass 1 job %s failed", job_id)
            job_statuses[job_id] = {'status': 'error', 'error': str(e)}
            if socketio:
                socketio.emit('dual_pass_progress',
                              {'job_id': job_id, 'status': 'error', 'error': str(e)})
        finally:
            # Clean up temp upload file
            try:
                if os.path.exists(input_path):
                    os.remove(input_path)
            except OSError:
                pass

    # ── Pass 2 background worker ──────────────────────────────────

    def _run_pass2(job_id):
        job_info = job_statuses.get(job_id)
        if not job_info or job_info.get('status') != 'pass1_complete':
            return

        job_statuses[job_id]['status'] = 'processing'
        job_statuses[job_id]['phase'] = 'pass2'
        job_statuses[job_id]['progress'] = 0

        filename = job_info['filename']
        pass1_xml_path = os.path.join(OUTPUT_DIR, job_info['pass1_xml'])
        drafts_path = os.path.join(OUTPUT_DIR, job_info['drafts_file'])
        form_path = os.path.join(OUTPUT_DIR, job_info['form_file'])

        # Load saved state
        with open(drafts_path, 'r', encoding='utf-8') as f:
            drafts = json.load(f)
        with open(form_path, 'r', encoding='utf-8') as f:
            form = json.load(f)

        pass2_provider = form.get('pass2_provider', 'ollama')
        pass2_model = form.get('pass2_model', 'llama3')
        polish_instructions = form.get('polish_instructions', '')

        # Load termbase if a path was saved in the form
        termbase_data = []
        termbase_path = form.get('termbase_path', '')
        if termbase_path:
            try:
                tb_resolved = Path(termbase_path).resolve()
                uploads_dir = (Path(OUTPUT_DIR) / 'uploads').resolve()
                tb_resolved.relative_to(uploads_dir)
                termbase_data = load_termbase(str(tb_resolved))
            except Exception:
                pass  # Security violation or load error — skip

        client2 = _build_client(pass2_provider, pass2_model, form)

        # Override temperature if specified (overrules LM Studio setting)
        _pass2_temp = form.get('pass2_temperature', '').strip()
        if _pass2_temp:
            try:
                client2._get_provider()._temperature = float(_pass2_temp)
            except (ValueError, AttributeError):
                pass

        def on_progress(current, total, src_text=None, draft=None, refined=None):
            if job_statuses.get(job_id, {}).get('cancelled'):
                raise _JobCancelled()
            pct = int((current / total) * 100) if total else 0
            job_statuses[job_id]['progress'] = pct
            if socketio:
                socketio.emit('dual_pass_progress',
                              {'job_id': job_id, 'progress': pct,
                               'current': current, 'total': total, 'phase': 'pass2',
                               'src_text': src_text, 'draft': draft, 'refined': refined})

        # Dummy translate_fn (not used in pass 2)
        async def translate_fn_stub(src_text, src_lang, tgt_lang):
            return src_text

        # Pass 2: polish with context
        async def polish_fn(src_text, draft, prev_targets, instructions, src_lang, tgt_lang):
            context_block = ""
            if prev_targets:
                ctx_lines = [f"  [{i+1}] {t}" for i, t in enumerate(prev_targets)]
                context_block = (
                    "PRECEDING TRANSLATED SEGMENTS (for context only):\n"
                    + "\n".join(ctx_lines) + "\n\n"
                )

            termbase_block = ""
            if termbase_data:
                relevant = find_relevant_terms(src_text, termbase_data)
                tb_section = format_termbase_section(relevant)
                if tb_section:
                    termbase_block = f"TERMBASE — USE THESE TRANSLATIONS EXACTLY:\n{tb_section}\n\n"

            instruction_block = ""
            if instructions:
                instruction_block = f"ADDITIONAL INSTRUCTIONS:\n{instructions}\n\n"

            system = (
                f"You are a surgical translation auditor for {src_lang} -> {tgt_lang}.\n"
                f"Your job: compare the DRAFT translation to the SOURCE.\n"
                f"RULE: If the draft is accurate, return it UNCHANGED.\n"
                f"Only fix syntax errors, factual errors, or unnatural phrasing.\n"
                f"Preserve all XML tags exactly (<g>, <x>, etc.).\n"
                f"Return ONLY the corrected translation. No explanations, no markdown."
            )
            prompt = (
                f"{termbase_block}"
                f"{context_block}"
                f"{instruction_block}"
                f"SOURCE ({src_lang}):\n{src_text}\n\n"
                f"DRAFT TRANSLATION ({tgt_lang}):\n{draft}"
            )
            provider = client2._get_provider()
            resp = await provider.generate(prompt, system_prompt=system)
            if resp and resp.content:
                cleaned = resp.content.strip().strip('"').strip("'").strip()
                return cleaned if cleaned else draft
            return draft

        try:
            processor = DualPassProcessor(pass1_xml_path, translate_fn_stub, polish_fn,
                                          polish_instructions, scorer=_get_scorer())

            out_xml = os.path.join(OUTPUT_DIR, f"dualpass_{filename}")
            out_csv = os.path.join(OUTPUT_DIR, f"audit_dualpass_{filename}.csv")

            success = asyncio.run(processor.run_pass2(
                pass1_xml_path, out_xml, out_csv, drafts, progress_callback=on_progress
            ))

            if not success:
                raise RuntimeError("Pass 2 processing failed")

            job_statuses[job_id] = {
                'status': 'completed',
                'progress': 100,
                'phase': 'pass2',
                'result': {
                    'xml_file': f"dualpass_{filename}",
                    'csv_file': f"audit_dualpass_{filename}.csv",
                },
            }

            if socketio:
                socketio.emit('dual_pass_progress',
                              {'job_id': job_id, 'progress': 100,
                               'status': 'completed', 'phase': 'pass2',
                               'xml_file': f"dualpass_{filename}",
                               'csv_file': f"audit_dualpass_{filename}.csv"})

        except _JobCancelled:
            logger.info("Dual-pass Pass 2 job %s cancelled", job_id)
            job_statuses[job_id] = {'status': 'cancelled'}
            if socketio:
                socketio.emit('dual_pass_progress',
                              {'job_id': job_id, 'status': 'cancelled'})
        except Exception as e:
            logger.exception("Dual-pass Pass 2 job %s failed", job_id)
            job_statuses[job_id] = {'status': 'error', 'error': str(e)}
            if socketio:
                socketio.emit('dual_pass_progress',
                              {'job_id': job_id, 'status': 'error', 'error': str(e)})
        finally:
            # Clean up intermediate files
            for tmp in [drafts_path, form_path, pass1_xml_path]:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except OSError:
                    pass

    # ── routes ────────────────────────────────────────────────────

    @bp.route('/api/dual_pass/start', methods=['POST'])
    def start_dual_pass():
        if 'file' not in request.files:
            return jsonify({'error': 'No file provided'}), 400
        f = request.files['file']
        if f.filename == '':
            return jsonify({'error': 'No selected file'}), 400

        filename = secure_filename(f.filename)
        ext = os.path.splitext(filename)[1].lower()
        if ext != '.sdlxliff':
            return jsonify({'error': 'Only .sdlxliff files are supported'}), 400

        input_path = os.path.join(OUTPUT_DIR, f"temp_dp_{filename}")
        f.save(input_path)

        # Collect all form data into a dict
        form = dict(request.form)

        job_id = str(uuid.uuid4())
        t = threading.Thread(
            target=_run_pass1,
            args=(job_id, input_path, filename, form),
            daemon=True,
        )
        t.start()
        return jsonify({'status': 'started', 'job_id': job_id})

    @bp.route('/api/dual_pass/continue_pass2/<job_id>', methods=['POST'])
    def continue_pass2(job_id):
        """Resume the workflow by starting Pass 2 for a paused job."""
        status = job_statuses.get(job_id)
        if not status:
            return jsonify({'error': 'Job not found'}), 404
        if status.get('status') != 'pass1_complete':
            return jsonify({'error': 'Job is not in pass1_complete state'}), 400

        t = threading.Thread(
            target=_run_pass2,
            args=(job_id,),
            daemon=True,
        )
        t.start()
        return jsonify({'status': 'pass2_started', 'job_id': job_id})

    @bp.route('/api/dual_pass/cancel/<job_id>', methods=['POST'])
    def cancel_dual_pass(job_id):
        """Signal a running job to cancel at the next segment boundary."""
        status = job_statuses.get(job_id)
        if not status:
            return jsonify({'error': 'Job not found'}), 404
        job_statuses[job_id]['cancelled'] = True
        return jsonify({'status': 'cancelling'})

    @bp.route('/api/dual_pass/status/<job_id>', methods=['GET'])
    def check_dual_pass_status(job_id):
        status = job_statuses.get(job_id)
        if not status:
            return jsonify({'error': 'Job not found'}), 404
        return jsonify(status)

    return bp
