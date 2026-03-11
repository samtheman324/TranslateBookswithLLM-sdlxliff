document.addEventListener('DOMContentLoaded', () => {
    const modelEl         = document.getElementById('model');
    const epInput         = document.getElementById('apiEndpoint');
    const fileInput       = document.getElementById('sdlxliffFile');
    const btnRun          = document.getElementById('btnRun');
    const btnRefresh      = document.getElementById('btnRefreshModels');
    const statusArea      = document.getElementById('statusArea');
    const instrEl         = document.getElementById('instructions');

    // ── Persist instructions ──────────────────────────────────────
    const LS_INSTR_KEY = 'tbl_sp2_instructions';
    const _savedInstr  = localStorage.getItem(LS_INSTR_KEY);
    if (_savedInstr !== null) instrEl.value = _savedInstr;
    instrEl.addEventListener('input', () => localStorage.setItem(LS_INSTR_KEY, instrEl.value));

    // ── Termbase state ────────────────────────────────────────────
    let sp2TermbasePath = '';
    const sp2UploadBtn  = document.getElementById('sp2TermbaseUploadBtn');
    const sp2FileInput  = document.getElementById('sp2TermbaseFileInput');
    const sp2ClearBtn   = document.getElementById('sp2TermbaseClearBtn');
    const sp2Filename   = document.getElementById('sp2TermbaseFilename');
    const sp2Status     = document.getElementById('sp2TermbaseStatus');

    if (sp2UploadBtn) sp2UploadBtn.addEventListener('click', () => sp2FileInput && sp2FileInput.click());
    if (sp2FileInput) sp2FileInput.addEventListener('change', () => {
        const f = sp2FileInput.files && sp2FileInput.files[0];
        if (f) _uploadSp2Termbase(f);
    });
    if (sp2ClearBtn) sp2ClearBtn.addEventListener('click', () => {
        sp2TermbasePath = '';
        if (sp2Filename) { sp2Filename.value = ''; sp2Filename.placeholder = 'No termbase loaded'; }
        if (sp2Status)   sp2Status.textContent = '';
        if (sp2ClearBtn) sp2ClearBtn.style.display = 'none';
        if (sp2FileInput) sp2FileInput.value = '';
    });

    function _uploadSp2Termbase(file) {
        if (sp2Status) sp2Status.textContent = 'Uploading…';
        const upFd = new FormData();
        upFd.append('file', file);
        fetch('/api/upload-termbase', { method: 'POST', body: upFd })
            .then(r => r.json())
            .then(data => {
                if (data.error) throw new Error(data.error);
                sp2TermbasePath = data.file_path;
                if (sp2Filename) sp2Filename.value = file.name;
                if (sp2Status)   sp2Status.textContent = `✅ ${data.term_count} term(s) loaded`;
                if (sp2ClearBtn) sp2ClearBtn.style.display = '';
            })
            .catch(err => {
                sp2TermbasePath = '';
                if (sp2Status) sp2Status.textContent = `❌ Upload failed: ${err.message}`;
                if (sp2ClearBtn) sp2ClearBtn.style.display = 'none';
            })
            .finally(() => { if (sp2FileInput) sp2FileInput.value = ''; });
    }

    // ── Model fetcher ────────────────────────────────────────────
    function fetchModels() {
        modelEl.innerHTML = '<option value="">Loading...</option>';
        if (btnRefresh) {
            btnRefresh.disabled = true;
            btnRefresh.querySelector('.material-symbols-outlined').style.animation = 'spin 1s linear infinite';
        }

        fetch('/api/models', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ provider: 'openai', api_endpoint: epInput.value })
        })
        .then(r => r.json())
        .then(data => {
            modelEl.innerHTML = '';
            if (data.models && data.models.length) {
                data.models.forEach(m => {
                    const opt = document.createElement('option');
                    opt.value = m.id;
                    opt.textContent = m.name;
                    modelEl.appendChild(opt);
                });
            } else {
                modelEl.innerHTML = '<option value="">No models found</option>';
            }
        })
        .catch(() => {
            modelEl.innerHTML = '<option value="">Error — is LM Studio running?</option>';
        })
        .finally(() => {
            if (btnRefresh) {
                btnRefresh.disabled = false;
                btnRefresh.querySelector('.material-symbols-outlined').style.animation = '';
            }
        });
    }

    btnRefresh.addEventListener('click', fetchModels);
    fetchModels();

    // ── File selection ───────────────────────────────────────────
    fileInput.addEventListener('change', () => {
        if (fileInput.files.length) {
            statusArea.innerText = 'Selected: ' + fileInput.files[0].name;
            btnRun.disabled = false;
        } else {
            statusArea.innerText = '';
            btnRun.disabled = true;
        }
    });

    // ── Run proofreader ──────────────────────────────────────────
    btnRun.addEventListener('click', () => {
        const file = fileInput.files[0];
        if (!file) return;

        const fd = new FormData();
        fd.append('file', file);
        fd.append('instructions', instrEl.value);
        fd.append('provider', 'openai');
        fd.append('model', modelEl.value);

        if (epInput.value) {
            fd.append('openai_endpoint', epInput.value);
        }
        if (sp2TermbasePath) {
            fd.append('termbase_path', sp2TermbasePath);
        }

        btnRun.disabled = true;
        statusArea.innerText = 'Uploading file...';

        fetch('/api/second_pass/start', { method: 'POST', body: fd })
        .then(r => r.json())
        .then(data => {
            if (data.error) {
                statusArea.innerText = 'Error: ' + data.error;
                btnRun.disabled = false;
                return;
            }
            const jobId = data.job_id;
            statusArea.innerText = 'Processing...';

            const poll = setInterval(() => {
                fetch('/api/second_pass/status/' + jobId)
                .then(r => r.json())
                .then(s => {
                    if (s.error) {
                        clearInterval(poll);
                        statusArea.innerText = 'Error: ' + s.error;
                        btnRun.disabled = false;
                    } else if (s.status === 'completed') {
                        clearInterval(poll);
                        let html = '<strong>Complete!</strong>';
                        if (s.result.xml_file) {
                            html += '<br><a href="/api/files/' + s.result.xml_file
                                  + '" download class="btn btn-primary" style="margin-top:10px;">'
                                  + 'Download Refined SDLXLIFF</a>';
                        }
                        if (s.result.csv_file) {
                            html += '<br><a href="/api/files/' + s.result.csv_file
                                  + '" download class="btn btn-secondary" style="margin-top:10px;">'
                                  + 'Download Audit CSV</a>';
                        }
                        statusArea.innerHTML = html;
                        btnRun.disabled = false;
                    } else if (s.progress !== undefined) {
                        statusArea.innerText = 'Processing: ' + s.progress + '%';
                    }
                });
            }, 2000);
        })
        .catch(err => {
            statusArea.innerText = 'Error: ' + err;
            btnRun.disabled = false;
        });
    });
});
