html_content = '''
        <!-- Module A: SDLXLIFF Tag Validation & CSV Reporting -->
        <div class="main-card" style="margin-bottom: 20px;">
            <div class="card-body">
                <h3>Module A: SDLXLIFF Polish & Validation</h3>
                <p style="margin-bottom: 15px; color: var(--text-muted);">Upload your original .sdlxliff and the first-pass translation to validate tags and generate a side-by-side CSV report.</p>
                
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 15px; margin-bottom: 15px;">
                    <div>
                        <label>Original (.sdlxliff)</label>
                        <input type="file" id="originalSdlxliff" accept=".sdlxliff" class="form-control" style="padding: 10px;">
                    </div>
                    <div>
                        <label>First-Pass Translation (.sdlxliff)</label>
                        <input type="file" id="translatedSdlxliff" accept=".sdlxliff" class="form-control" style="padding: 10px;">
                    </div>
                </div>

                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 15px; margin-bottom: 15px;">
                    <div>
                        <label>AI Provider</label>
                        <select id="providerA" class="form-control">
                            <option value="ollama">Ollama (Local)</option>
                            <option value="poe">Poe (Multi-Provider)</option>
                            <option value="deepseek">DeepSeek (Cloud API)</option>
                            <option value="mistral">Mistral (Cloud API)</option>
                            <option value="gemini">Gemini (Cloud)</option>
                            <option value="openai">OpenAI-Compatible</option>
                            <option value="openrouter">OpenRouter (200+ models)</option>
                        </select>
                    </div>
                    <div>
                        <label>Model Selection</label>
                        <select id="modelA" class="form-control">
                            <option value="">Select a provider first...</option>
                        </select>
                    </div>
                </div>

                <div style="margin-bottom: 15px;">
                    <label>AI Instructions (Optional)</label>
                    <textarea id="instructionsA" class="form-control" placeholder="e.g. Follow the attached glossary, use formal tone..." style="height: 48px;"></textarea>
                </div>

                <div style="margin-top: 15px;">
                    <button class="btn btn-primary" id="btnModuleA" style="width: 100%;">Run Tag Validation & Generate CSV</button>
                </div>
                <div id="statusModuleA" style="margin-top: 15px; font-weight: bold;"></div>
            </div>
        </div>

        <!-- Module B: Microsoft Word (.docx) Proofreader -->
        <div class="main-card">
            <div class="card-body">
                <h3>Module B: Docx LLM Proofreader (Tracked Changes)</h3>
                <p style="margin-bottom: 15px; color: var(--text-muted);">Upload a translated .docx and let the LLM generate a proofread version with native Word Tracked Changes.</p>
                
                <div style="display: grid; grid-template-columns: 1fr; gap: 15px; margin-bottom: 15px;">
                    <div>
                        <label>Translated Source (.docx)</label>
                        <input type="file" id="targetDocxB" accept=".docx" class="form-control" style="padding: 10px;">
                    </div>
                </div>

                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 15px; margin-bottom: 15px;">
                    <div>
                        <label>AI Provider</label>
                        <select id="providerB" class="form-control">
                            <option value="ollama">Ollama (Local)</option>
                            <option value="poe">Poe (Multi-Provider)</option>
                            <option value="deepseek">DeepSeek (Cloud API)</option>
                            <option value="mistral">Mistral (Cloud API)</option>
                            <option value="gemini">Gemini (Cloud)</option>
                            <option value="openai">OpenAI-Compatible</option>
                            <option value="openrouter">OpenRouter (200+ models)</option>
                        </select>
                    </div>
                    <div>
                        <label>Model Selection</label>
                        <select id="modelB" class="form-control">
                            <option value="">Select a provider first...</option>
                        </select>
                    </div>
                </div>

                <div style="margin-bottom: 15px;">
                    <label>AI Instructions (Optional)</label>
                    <textarea id="instructionsDocxB" class="form-control" placeholder="e.g. Ensure terms are consistent, fix grammatical errors..." style="height: 60px;"></textarea>
                </div>

                <div style="margin-top: 15px;">
                    <button class="btn btn-primary" id="btnModuleB" style="width: 100%;">Run Docx Proofreader</button>
                </div>
                <div id="statusModuleB" style="margin-top: 15px; font-weight: bold;"></div>
            </div>
        </div>
    </div> <!-- close container -->
'''

# Update the HTML file
with open('src/web/templates/second_pass.html', 'r', encoding='utf-8') as f:
    lines = f.readlines()

header_html = ''.join(lines[:43])

tabs_html = '''        <!-- Navigation Tabs -->
        <div style="display: flex; gap: 15px; margin-bottom: 20px;">
            <a href="/" class="btn btn-secondary" style="flex: 1; text-align: center; text-decoration: none; font-weight: bold; padding: 12px; opacity: 0.7;">Translation (Pass 1)</a>
            <a href="/second_pass" class="btn btn-primary" style="flex: 1; text-align: center; text-decoration: none; font-weight: bold; padding: 12px;">Second Pass (Polish)</a>
        </div>
'''

footer_idx = next(i for i, line in enumerate(lines) if '<footer' in line)
footer_html = ''.join(lines[footer_idx:])

with open('src/web/templates/second_pass.html', 'w', encoding='utf-8') as f:
    f.write(header_html + tabs_html + html_content + footer_html)

