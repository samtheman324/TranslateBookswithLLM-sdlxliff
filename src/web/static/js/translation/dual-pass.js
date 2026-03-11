/**
 * Dual-Pass Manager — handles the SDLXLIFF dual-pass UI on the main page.
 *
 * Responsibilities:
 *  - File selection & validation
 *  - Populating model selectors (mirrors main model list)
 *  - Starting the dual-pass job via /api/dual_pass/start
 *  - Tracking progress via WebSocket (dual_pass_progress)
 *  - Displaying results and download links
 */

import { DomHelpers } from '../ui/dom-helpers.js';
import { MessageLogger } from '../ui/message-logger.js';
import { ApiKeyUtils } from '../utils/api-key-utils.js';

let _selectedFile = null;
let _currentJobId = null;
let _socket = null;
let _termbasePath = '';

/**
 * Populate both dual-pass model selects by cloning from the main model selector.
 */
function syncModelSelectors() {
    const mainSelect = document.getElementById('model');
    if (!mainSelect) return;

    for (const id of ['dualPass1Model', 'dualPass2Model']) {
        const sel = document.getElementById(id);
        if (!sel) continue;

        const prevValue = sel.value;
        sel.innerHTML = '';

        for (const opt of mainSelect.options) {
            const clone = opt.cloneNode(true);
            sel.appendChild(clone);
        }

        // Restore previous selection if still available
        if (prevValue) {
            for (const opt of sel.options) {
                if (opt.value === prevValue) {
                    sel.value = prevValue;
                    break;
                }
            }
        }
    }
}

/**
 * Toggle the Dual-Pass section visibility
 */
function toggleSection() {
    const section = document.getElementById('dualPassSection');
    const icon = document.getElementById('dualPassCollapseIcon');
    if (!section) return;

    const isHidden = section.classList.contains('hidden');
    if (isHidden) {
        section.classList.remove('hidden');
        if (icon) icon.textContent = 'expand_less';
        // Sync model lists when section opens
        syncModelSelectors();
    } else {
        section.classList.add('hidden');
        if (icon) icon.textContent = 'expand_more';
    }
}

/**
 * Handle file selection for dual-pass
 */
function handleFileSelect(event) {
    const input = event.target;
    if (!input.files || input.files.length === 0) return;

    const file = input.files[0];
    const ext = file.name.split('.').pop().toLowerCase();

    if (ext !== 'sdlxliff') {
        MessageLogger.showMessage('Only .sdlxliff files are supported for dual-pass.', 'error');
        input.value = '';
        return;
    }

    _selectedFile = file;

    const nameEl = document.getElementById('dualPassFileName');
    if (nameEl) {
        nameEl.textContent = `Selected: ${file.name}`;
        nameEl.style.display = 'block';
    }

    const btn = document.getElementById('dualPassStartBtn');
    if (btn) btn.disabled = false;
}

/**
 * Gather current provider / API key settings from the main form.
 */
function getProviderFields() {
    // Prefer dual-pass-specific settings panel if it has a provider selected
    const dpProviderEl = document.getElementById('dpLlmProvider');
    const useDp = dpProviderEl && dpProviderEl.value;
    const provider = useDp ? dpProviderEl.value : (DomHelpers.getValue('llmProvider') || 'ollama');
    const fields = { provider };

    const _v = (dpId, spId) => {
        if (useDp) { const el = document.getElementById(dpId); if (el && el.value) return el.value; }
        return DomHelpers.getValue(spId) || '';
    };
    const _key = (dpId, spId) => {
        if (useDp) { const el = document.getElementById(dpId); if (el && el.value) return el.value; }
        return ApiKeyUtils.getValue(spId) || '';
    };

    if (provider === 'ollama') {
        fields.api_endpoint = _v('dpApiEndpoint', 'apiEndpoint');
    } else if (provider === 'openai') {
        fields.openai_endpoint = _v('dpOpenaiEndpoint', 'openaiEndpoint');
        fields.openai_api_key = _key('dpOpenaiApiKey', 'openaiApiKey');
    } else if (provider === 'gemini') {
        fields.gemini_api_key = _key('dpGeminiApiKey', 'geminiApiKey');
    } else if (provider === 'openrouter') {
        fields.openrouter_api_key = _key('dpOpenrouterApiKey', 'openrouterApiKey');
    } else if (provider === 'mistral') {
        fields.mistral_api_key = _key('dpMistralApiKey', 'mistralApiKey');
    } else if (provider === 'deepseek') {
        fields.deepseek_api_key = _key('dpDeepseekApiKey', 'deepseekApiKey');
    } else if (provider === 'poe') {
        fields.poe_api_key = _key('dpPoeApiKey', 'poeApiKey');
    }

    return fields;
}

/**
 * Start the dual-pass job (Pass 1 only — pauses after completion)
 */
async function startDualPass() {
    if (!_selectedFile) {
        MessageLogger.showMessage('Please select an .sdlxliff file first.', 'error');
        return;
    }

    const pass1Model = DomHelpers.getValue('dualPass1Model');
    const pass2Model = DomHelpers.getValue('dualPass2Model');

    if (!pass1Model || !pass2Model) {
        MessageLogger.showMessage('Please select models for both passes.', 'error');
        return;
    }

    // Reset UI
    const resultSection = document.getElementById('dualPassResultSection');
    const errorSection = document.getElementById('dualPassErrorSection');
    const progressSection = document.getElementById('dualPassProgressSection');
    const progressBar = document.getElementById('dualPassProgressBar');
    const progressLabel = document.getElementById('dualPassProgressLabel');
    const pauseSection = document.getElementById('dualPassPauseSection');

    if (resultSection) resultSection.style.display = 'none';
    if (errorSection) errorSection.style.display = 'none';
    if (pauseSection) pauseSection.style.display = 'none';
    if (progressSection) progressSection.style.display = 'block';
    if (progressBar) { progressBar.style.width = '0%'; progressBar.textContent = '0%'; }
    if (progressLabel) progressLabel.textContent = 'Pass 1 — Translating...';
    _hideLiveSegment();
    _resetScoringStats();

    const btn = document.getElementById('dualPassStartBtn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="material-symbols-outlined">hourglass_top</span> Pass 1 Running...'; }

    // Build form data
    const fd = new FormData();
    fd.append('file', _selectedFile);
    fd.append('pass1_model', pass1Model);
    fd.append('pass2_model', pass2Model);
    fd.append('pass1_instructions', DomHelpers.getValue('dualPassPass1Instructions') || '');
    fd.append('polish_instructions', DomHelpers.getValue('dualPassPolishInstructions') || '');
    fd.append('pass1_temperature', document.getElementById('dualPassPass1Temp')?.value || '');
    fd.append('pass2_temperature', document.getElementById('dualPassPass2Temp')?.value || '');
    fd.append('termbase_path', _termbasePath || '');

    // Provider info — both passes use the same provider from the main settings
    const pf = getProviderFields();
    fd.append('pass1_provider', pf.provider);
    fd.append('pass2_provider', pf.provider);

    // Copy relevant keys
    for (const [k, v] of Object.entries(pf)) {
        if (k !== 'provider' && v) fd.append(k, v);
    }

    try {
        const resp = await fetch('/api/dual_pass/start', { method: 'POST', body: fd });
        const data = await resp.json();

        if (!resp.ok) {
            throw new Error(data.error || 'Server error');
        }

        _currentJobId = data.job_id;
        _showCancelButton();
        MessageLogger.addLog(`Dual-pass started (job ${_currentJobId})`);

        // If no WebSocket, fall back to polling
        if (!_socket) {
            _pollStatus(_currentJobId);
        }
    } catch (err) {
        _showError(err.message);
        _resetButton();
    }
}

/**
 * Handle WebSocket progress events
 */
function handleProgress(data) {
    if (data.job_id !== _currentJobId) return;

    const progressBar = document.getElementById('dualPassProgressBar');
    const progressLabel = document.getElementById('dualPassProgressLabel');

    if (data.status === 'pass1_complete') {
        // Pass 1 done — show pause screen with continue button
        if (progressBar) { progressBar.style.width = '100%'; progressBar.textContent = '100%'; }
        if (progressLabel) progressLabel.textContent = 'Pass 1 Complete — Paused';
        _hideLiveSegment();
        _showPauseScreen(data.total_segments, data.accepted, data.needs_review);
        MessageLogger.addLog(`Pass 1 complete. ${data.accepted || 0} accepted (≥0.80), ${data.needs_review || 0} need Pass 2 review.`);
        return;
    }

    if (data.status === 'completed') {
        if (progressBar) { progressBar.style.width = '100%'; progressBar.textContent = '100%'; }
        if (progressLabel) progressLabel.textContent = 'Pass 2 Complete!';
        const pauseSection = document.getElementById('dualPassPauseSection');
        if (pauseSection) pauseSection.style.display = 'none';
        _hideLiveSegment();
        _showResult(data.xml_file, data.csv_file);
        _resetButton();
        MessageLogger.addLog('Dual-pass completed successfully.');
        return;
    }

    if (data.status === 'cancelled') {
        // Server confirmed cancellation — UI was already reset by cancelDualPass()
        return;
    }

    if (data.status === 'error') {
        const pauseSection = document.getElementById('dualPassPauseSection');
        if (pauseSection) pauseSection.style.display = 'none';
        _hideLiveSegment();
        _showError(data.error || 'Unknown error');
        _resetButton();
        return;
    }

    // Progress update
    const pct = data.progress || 0;
    const phase = data.phase || 'pass1';
    if (progressBar) { progressBar.style.width = `${pct}%`; progressBar.textContent = `${pct}%`; }
    if (progressLabel && data.current && data.total) {
        const phaseLabel = phase === 'pass2' ? 'Pass 2 — Polishing' : 'Pass 1 — Translating';
        progressLabel.textContent = `${phaseLabel}: Segment ${data.current} / ${data.total}`;
    }

    // Update scoring stats bar during Pass 1
    if (phase === 'pass1') {
        _updateScoringStats(data);
    }

    // Live segment text
    if (data.src_text) {
        _showLiveSegment(phase, data.src_text, data.translation, data.draft, data.refined,
                         data.comet_score, data.segment_state, data.quality_rating);
    }
}

/**
 * Running counts for scoring stats
 */
let _scoringStats = { accepted: 0, needsReview: 0, total: 0, scoreSum: 0 };

function _resetScoringStats() {
    _scoringStats = { accepted: 0, needsReview: 0, total: 0, scoreSum: 0 };
    const el = document.getElementById('dualPassScoringStats');
    if (el) el.style.display = 'none';
}

function _updateScoringStats(data) {
    if (data.comet_score == null) return;
    const el = document.getElementById('dualPassScoringStats');
    if (!el) return;
    el.style.display = 'flex';

    _scoringStats.total = data.current || (_scoringStats.total + 1);
    _scoringStats.scoreSum += data.comet_score;
    if (data.segment_state === 'translated') {
        _scoringStats.accepted = (_scoringStats.accepted || 0);
        // Recount from server progress
    }
    if (data.segment_state === 'needs-review-translation') {
        _scoringStats.needsReview = (_scoringStats.needsReview || 0);
    }

    // Use cumulative counts from progress data
    const accepted = document.getElementById('dualPassAcceptedCount');
    const needsReview = document.getElementById('dualPassNeedsReviewCount');
    const avgScore = document.getElementById('dualPassAvgScore');

    const acc = data.segment_state === 'translated' ? 1 : 0;
    const nr = data.segment_state === 'needs-review-translation' ? 1 : 0;

    // Increment from stored state
    if (accepted) {
        const prev = parseInt(accepted.textContent) || 0;
        accepted.textContent = prev + acc;
    }
    if (needsReview) {
        const prev = parseInt(needsReview.textContent) || 0;
        needsReview.textContent = prev + nr;
    }
    if (avgScore) {
        const avg = _scoringStats.scoreSum / _scoringStats.total;
        avgScore.textContent = avg.toFixed(4);
    }
}

/**
 * Show the live segment preview panel with scoring data
 */
function _showLiveSegment(phase, srcText, translation, draft, refined,
                          cometScore, segmentState, qualityRating) {
    const panel = document.getElementById('dualPassLiveSegment');
    const srcEl = document.getElementById('dualPassLiveSrc');
    const tgtEl = document.getElementById('dualPassLiveTgt');
    const tgtLabel = document.getElementById('dualPassLiveTgtLabel');
    const pass2Row = document.getElementById('dualPassLivePass2Row');
    const draftEl = document.getElementById('dualPassLiveDraft');
    const refinedEl = document.getElementById('dualPassLiveRefined');
    const scoreRow = document.getElementById('dualPassLiveScoreRow');

    if (!panel) return;
    panel.style.display = 'block';

    if (srcEl) srcEl.textContent = srcText || '';

    if (phase === 'pass2') {
        if (tgtLabel) tgtLabel.textContent = 'Source';
        if (tgtEl) tgtEl.textContent = srcText || '';
        if (pass2Row) pass2Row.style.display = 'block';
        if (draftEl) draftEl.textContent = draft || '';
        if (refinedEl) refinedEl.textContent = refined || '';
        // Override first column to show source; second to show refined
        if (tgtLabel) tgtLabel.textContent = 'Draft (Pass 1)';
        if (tgtEl) tgtEl.style.color = 'var(--text-muted)';
        if (tgtEl) tgtEl.textContent = draft || '';
        if (scoreRow) scoreRow.style.display = 'none';
    } else {
        if (tgtLabel) tgtLabel.textContent = 'Translation';
        if (tgtEl) { tgtEl.style.color = 'var(--primary)'; tgtEl.textContent = translation || ''; }
        if (pass2Row) pass2Row.style.display = 'none';

        // Show COMET score row during Pass 1
        if (scoreRow && cometScore != null) {
            scoreRow.style.display = 'block';
            const scoreValEl = document.getElementById('dualPassLiveScoreVal');
            const stateEl = document.getElementById('dualPassLiveState');
            const ratingEl = document.getElementById('dualPassLiveRating');

            if (scoreValEl) scoreValEl.textContent = cometScore.toFixed(4);
            if (stateEl) {
                if (segmentState === 'translated') {
                    stateEl.textContent = '✅ Accepted';
                    stateEl.style.color = 'var(--success-light, #22c55e)';
                } else {
                    stateEl.textContent = '🔄 Needs Review → Pass 2';
                    stateEl.style.color = 'var(--warning, #f59e0b)';
                }
            }
            if (ratingEl) {
                ratingEl.textContent = qualityRating || '';
                // Color by quality
                if (cometScore >= 0.90) ratingEl.style.color = '#16a34a';
                else if (cometScore >= 0.80) ratingEl.style.color = '#22c55e';
                else if (cometScore >= 0.70) ratingEl.style.color = '#f59e0b';
                else ratingEl.style.color = '#ef4444';
            }
        } else if (scoreRow) {
            scoreRow.style.display = 'none';
        }
    }
}

function _hideLiveSegment() {
    const panel = document.getElementById('dualPassLiveSegment');
    if (panel) panel.style.display = 'none';
}

/**
 * Polling fallback when WebSocket isn't connected
 */
async function _pollStatus(jobId) {
    const POLL_MS = 2000;
    const poll = async () => {
        try {
            const resp = await fetch(`/api/dual_pass/status/${jobId}`);
            const data = await resp.json();

            if (data.status === 'pass1_complete') {
                handleProgress({ job_id: jobId, status: 'pass1_complete', progress: 100,
                                 total_segments: data.total_segments });
                return; // Stop polling — user will click continue
            }
            if (data.status === 'completed') {
                handleProgress({ job_id: jobId, status: 'completed', progress: 100,
                                 xml_file: data.result?.xml_file, csv_file: data.result?.csv_file });
                return;
            }
            if (data.status === 'error') {
                handleProgress({ job_id: jobId, status: 'error', error: data.error });
                return;
            }

            // Still processing
            handleProgress({ job_id: jobId, progress: data.progress || 0,
                             phase: data.phase || 'pass1' });
            setTimeout(poll, POLL_MS);
        } catch {
            setTimeout(poll, POLL_MS);
        }
    };
    setTimeout(poll, POLL_MS);
}

function _showPauseScreen(totalSegments, accepted, needsReview) {
    const section = document.getElementById('dualPassPauseSection');
    if (section) {
        section.style.display = 'block';
        const info = section.querySelector('.pause-info');
        if (info) {
            if (accepted != null && needsReview != null) {
                info.innerHTML = `<strong>${totalSegments}</strong> segments translated. ` +
                    `<span style="color: var(--success-light, #22c55e); font-weight: 700;">✅ ${accepted} accepted</span> (score ≥ 0.80) &mdash; ` +
                    `<span style="color: var(--warning, #f59e0b); font-weight: 700;">🔄 ${needsReview} need Pass 2 review</span>.` +
                    `<br>You can now unload Pass 1 model and load your Pass 2 model.`;
            } else {
                info.textContent = `${totalSegments} segments translated. You can now unload Pass 1 model and load your Pass 2 model.`;
            }
        }
    }
    // Hide the start button while paused, keep cancel visible
    const startBtn = document.getElementById('dualPassStartBtn');
    if (startBtn) startBtn.style.display = 'none';
}

function _showCancelButton() {
    const btn = document.getElementById('dualPassCancelBtn');
    if (btn) { btn.style.display = ''; btn.disabled = false; btn.innerHTML = '<span class="material-symbols-outlined">cancel</span> Cancel'; }
}

/**
 * Cancel the currently running job
 */
async function cancelDualPass() {
    if (!_currentJobId) return;

    const cancelBtn = document.getElementById('dualPassCancelBtn');
    if (cancelBtn) { cancelBtn.disabled = true; cancelBtn.innerHTML = '<span class="material-symbols-outlined">hourglass_top</span> Cancelling...'; }

    const jobId = _currentJobId;
    _currentJobId = null;

    try {
        await fetch(`/api/dual_pass/cancel/${jobId}`, { method: 'POST' });
    } catch { /* ignore */ }

    MessageLogger.addLog('Dual-pass job cancelled.');
    _hideLiveSegment();
    const progressSection = document.getElementById('dualPassProgressSection');
    const pauseSection = document.getElementById('dualPassPauseSection');
    if (progressSection) progressSection.style.display = 'none';
    if (pauseSection) pauseSection.style.display = 'none';
    _resetButton();
}

/**
 * Refresh model selectors by fetching from the dual-pass provider/endpoint settings.
 */
async function refreshDualPassModels() {
    const providerEl = document.getElementById('dpLlmProvider');
    const provider = providerEl ? providerEl.value : 'openai';

    // Determine endpoint/key based on provider
    let body = { provider };
    if (provider === 'openai') {
        const ep = document.getElementById('dpOpenaiEndpoint');
        const key = document.getElementById('dpOpenaiApiKey');
        if (ep && ep.value) body.api_endpoint = ep.value;
        if (key && key.value) body.api_key = key.value;
    } else if (provider === 'ollama') {
        const ep = document.getElementById('dpApiEndpoint');
        body.provider = 'ollama';
        // ollama uses GET — handled by ApiClient
    } else if (provider === 'gemini') {
        const key = document.getElementById('dpGeminiApiKey');
        if (key && key.value) body.api_key = key.value;
    } else if (provider === 'openrouter') {
        const key = document.getElementById('dpOpenrouterApiKey');
        if (key && key.value) body.api_key = key.value;
    } else if (provider === 'mistral') {
        const key = document.getElementById('dpMistralApiKey');
        if (key && key.value) body.api_key = key.value;
    } else if (provider === 'deepseek') {
        const key = document.getElementById('dpDeepseekApiKey');
        if (key && key.value) body.api_key = key.value;
    } else if (provider === 'poe') {
        const key = document.getElementById('dpPoeApiKey');
        if (key && key.value) body.api_key = key.value;
    }

    // Set loading state
    for (const id of ['dualPass1Model', 'dualPass2Model']) {
        const sel = document.getElementById(id);
        if (sel) sel.innerHTML = '<option value="">Loading...</option>';
    }

    try {
        let data;
        if (provider === 'ollama') {
            const ep = document.getElementById('dpApiEndpoint');
            const params = new URLSearchParams({ provider: 'ollama' });
            if (ep && ep.value) params.append('api_endpoint', ep.value);
            const resp = await fetch(`/api/models?${params.toString()}`);
            data = await resp.json();
        } else {
            const resp = await fetch('/api/models', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body)
            });
            data = await resp.json();
        }

        const models = data.models || [];
        for (const id of ['dualPass1Model', 'dualPass2Model']) {
            const sel = document.getElementById(id);
            if (!sel) continue;
            const prevValue = sel.value;
            sel.innerHTML = '';
            if (models.length) {
                models.forEach(m => {
                    const opt = document.createElement('option');
                    opt.value = m.id;
                    opt.textContent = m.name || m.id;
                    sel.appendChild(opt);
                });
                // Restore previous selection if still available
                if (prevValue && [...sel.options].some(o => o.value === prevValue)) {
                    sel.value = prevValue;
                }
            } else {
                sel.innerHTML = '<option value="">No models found</option>';
            }
        }
        MessageLogger.addLog(`Dual-pass models refreshed (${models.length} loaded).`);
    } catch (err) {
        for (const id of ['dualPass1Model', 'dualPass2Model']) {
            const sel = document.getElementById(id);
            if (sel) sel.innerHTML = '<option value="">Error loading models</option>';
        }
        MessageLogger.addLog(`Error refreshing dual-pass models: ${err.message}`);
    }
}

/**
 * Continue to Pass 2 after the pause
 */
async function continuePass2() {
    if (!_currentJobId) {
        MessageLogger.showMessage('No active job to continue.', 'error');
        return;
    }

    const pauseSection = document.getElementById('dualPassPauseSection');
    if (pauseSection) pauseSection.style.display = 'none';

    const progressBar = document.getElementById('dualPassProgressBar');
    const progressLabel = document.getElementById('dualPassProgressLabel');
    if (progressBar) { progressBar.style.width = '0%'; progressBar.textContent = '0%'; }
    if (progressLabel) progressLabel.textContent = 'Pass 2 — Polishing...';
    _hideLiveSegment();

    const continueBtn = document.getElementById('dualPassContinueBtn');
    if (continueBtn) { continueBtn.disabled = true; continueBtn.innerHTML = '<span class="material-symbols-outlined">hourglass_top</span> Pass 2 Running...'; }

    try {
        const resp = await fetch(`/api/dual_pass/continue_pass2/${_currentJobId}`, { method: 'POST' });
        const data = await resp.json();

        if (!resp.ok) {
            throw new Error(data.error || 'Server error');
        }

        _showCancelButton();
        MessageLogger.addLog(`Pass 2 started (job ${_currentJobId})`);

        // If no WebSocket, fall back to polling
        if (!_socket) {
            _pollStatus(_currentJobId);
        }
    } catch (err) {
        _showError(err.message);
        _resetButton();
    }
}

function _showResult(xmlFile, csvFile) {
    const section = document.getElementById('dualPassResultSection');
    if (section) section.style.display = 'block';

    const xmlLink = document.getElementById('dualPassDownloadXml');
    const csvLink = document.getElementById('dualPassDownloadCsv');

    if (xmlLink && xmlFile) {
        xmlLink.href = `/api/files/${encodeURIComponent(xmlFile)}`;
        xmlLink.download = xmlFile;
    }
    if (csvLink && csvFile) {
        csvLink.href = `/api/files/${encodeURIComponent(csvFile)}`;
        csvLink.download = csvFile;
    }
}

function _showError(message) {
    const section = document.getElementById('dualPassErrorSection');
    const text = document.getElementById('dualPassErrorText');
    if (section) section.style.display = 'block';
    if (text) text.textContent = message;
}

function _resetButton() {
    const btn = document.getElementById('dualPassStartBtn');
    if (btn) {
        btn.disabled = !_selectedFile;
        btn.style.display = '';
        btn.innerHTML = '<span class="material-symbols-outlined">play_circle</span> Start Dual-Pass';
    }
    const cancelBtn = document.getElementById('dualPassCancelBtn');
    if (cancelBtn) { cancelBtn.style.display = 'none'; cancelBtn.disabled = false; cancelBtn.innerHTML = '<span class="material-symbols-outlined">cancel</span> Cancel'; }
    const continueBtn = document.getElementById('dualPassContinueBtn');
    if (continueBtn) {
        continueBtn.disabled = false;
        continueBtn.innerHTML = '<span class="material-symbols-outlined">play_circle</span> Continue to Pass 2';
    }
}

// ── Dual-pass termbase ─────────────────────────────────────────

async function _uploadDpTermbase(file) {
    const statusEl = document.getElementById('dpTermbaseStatus');
    const filenameEl = document.getElementById('dpTermbaseFilename');
    const clearBtn = document.getElementById('dpTermbaseClearBtn');

    if (statusEl) statusEl.textContent = 'Uploading…';
    const formData = new FormData();
    formData.append('file', file);
    try {
        const res = await fetch('/api/upload-termbase', { method: 'POST', body: formData });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Termbase upload failed');
        _termbasePath = data.file_path;
        if (filenameEl) { filenameEl.value = file.name; filenameEl.style.color = 'var(--text-dark)'; }
        if (statusEl) statusEl.textContent = `✅ ${data.term_count} term(s) loaded`;
        if (clearBtn) clearBtn.style.display = '';
    } catch (err) {
        _termbasePath = '';
        if (filenameEl) { filenameEl.value = ''; filenameEl.style.color = 'var(--text-muted-light)'; }
        if (statusEl) statusEl.textContent = `❌ Upload failed: ${err.message}`;
        if (clearBtn) clearBtn.style.display = 'none';
    }
    const fileInput = document.getElementById('dpTermbaseFileInput');
    if (fileInput) fileInput.value = '';
}

function _clearDpTermbase() {
    _termbasePath = '';
    const filenameEl = document.getElementById('dpTermbaseFilename');
    const statusEl = document.getElementById('dpTermbaseStatus');
    const clearBtn = document.getElementById('dpTermbaseClearBtn');
    if (filenameEl) { filenameEl.value = ''; filenameEl.style.color = 'var(--text-muted-light)'; filenameEl.placeholder = 'No termbase loaded'; }
    if (statusEl) statusEl.textContent = '';
    if (clearBtn) clearBtn.style.display = 'none';
    const fileInput = document.getElementById('dpTermbaseFileInput');
    if (fileInput) fileInput.value = '';
}

// ── Public API ───────────────────────────────────────────────

export const DualPassManager = {
    initialize(socketManager) {
        // Restore saved instructions
        const LS_P1 = 'tbl_dp_pass1_instructions';
        const LS_P2 = 'tbl_dp_polish_instructions';
        const p1El  = document.getElementById('dualPassPass1Instructions');
        const p2El  = document.getElementById('dualPassPolishInstructions');
        if (p1El) {
            const saved = localStorage.getItem(LS_P1);
            if (saved !== null) p1El.value = saved;
            p1El.addEventListener('input', () => localStorage.setItem(LS_P1, p1El.value));
        }
        if (p2El) {
            const saved = localStorage.getItem(LS_P2);
            if (saved !== null) p2El.value = saved;
            p2El.addEventListener('input', () => localStorage.setItem(LS_P2, p2El.value));
        }

        // Wire up termbase buttons
        const dpUploadBtn = document.getElementById('dpTermbaseUploadBtn');
        const dpFileInput = document.getElementById('dpTermbaseFileInput');
        const dpClearBtn  = document.getElementById('dpTermbaseClearBtn');
        if (dpUploadBtn && dpFileInput) {
            dpUploadBtn.addEventListener('click', () => dpFileInput.click());
            dpFileInput.addEventListener('change', () => {
                const f = dpFileInput.files && dpFileInput.files[0];
                if (f) _uploadDpTermbase(f);
            });
        }
        if (dpClearBtn) dpClearBtn.addEventListener('click', _clearDpTermbase);

        // Listen for model list changes so we can sync
        const mainModelSelect = document.getElementById('model');
        if (mainModelSelect) {
            const observer = new MutationObserver(() => syncModelSelectors());
            observer.observe(mainModelSelect, { childList: true });
        }

        // Wire up drag-and-drop on the upload area
        const dropZone = document.getElementById('dualPassFileUpload');
        if (dropZone) {
            dropZone.addEventListener('dragover', e => { e.preventDefault(); dropZone.classList.add('drag-over'); });
            dropZone.addEventListener('dragleave', () => dropZone.classList.remove('drag-over'));
            dropZone.addEventListener('drop', e => {
                e.preventDefault();
                dropZone.classList.remove('drag-over');
                if (e.dataTransfer.files.length > 0) {
                    const fakeEvent = { target: { files: e.dataTransfer.files } };
                    handleFileSelect(fakeEvent);
                }
            });
        }

        // Store socketManager for WS events
        if (socketManager) {
            _socket = socketManager;
            socketManager.on('dual_pass_progress', handleProgress);
        }
    },

    syncModelSelectors,
    startDualPass,
    continuePass2,
    cancelDualPass,
    refreshDualPassModels,
    handleFileSelect,
    toggleSection,
    handleProgress,
};
