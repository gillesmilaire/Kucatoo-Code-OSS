/* =============================================================
   Model Harness — Frontend Logic

   Adapted from Kucatoo Kimi-Code. Preserves the proven SSE-streaming
   client, theme system, loader, toast, copy/save flows. Adds:
     - Mode toggle: Direct (mesh stream) vs Agent (reasoning loop)
     - Agent trace feed (thought / tool_call / observation / step)
     - Capability console: Tools / Memory / Skills / Status panels
     - Temperature now sent with each query (was UI-only before)
   ============================================================= */

(function () {
    'use strict';

    // ------------------------------------------------------------- State
    const state = {
        models: {},            // model_id -> config
        defaultModel: null,
        activeModel: null,
        theme: 'dark',
        fontSize: 16,          // px
        temperature: 1.0,
        mode: 'direct',        // 'direct' | 'agent'
        agentMode: 'explore',  // 'explore' | 'plan' | 'write_test'
        images: [],            // [{name, dataUrl}] attached to the next query
        isStreaming: false,
        loaderTimerId: null,
        loaderStartedAt: 0,
        abortController: null,
        tools: [],             // [{name, description, requires_confirmation, ...}]
        enabledTools: new Set(), // selected tool names for agent runs
        skills: [],            // [{id, name, description, ...}]
    };

    const FONT_MIN = 12;
    const FONT_MAX = 24;
    const FONT_STEP = 1;

    // ------------------------------------------------------------- Element refs
    const $ = (id) => document.getElementById(id);
    const els = {
        body:           document.body,
        html:           document.documentElement,
        themeToggle:    $('themeToggle'),
        themeLabel:     $('themeLabel'),
        fontDecrease:   $('fontDecrease'),
        fontIncrease:   $('fontIncrease'),
        fontSizeValue:  $('fontSizeValue'),
        tempSlider:     $('temperatureSlider'),
        tempValue:      $('temperatureValue'),
        tempHint:       $('temperatureHint'),
        modelList:      $('modelList'),
        modelBadge:     $('modelBadge'),
        modelDesc:      $('modelDescription'),
        promptInput:    $('promptInput'),
        responseOutput: $('responseOutput'),
        runBtn:         $('runQueryBtn'),
        copyPromptBtn:  $('copyPromptBtn'),
        copyRespBtn:    $('copyResponseBtn'),
        savePromptBtn:  $('savePromptBtn'),
        saveRespBtn:    $('saveResponseBtn'),
        loaderOverlay:  $('loaderOverlay'),
        loaderTimer:    $('loaderTimer'),
        footerTokens:   $('footerTokens'),
        footerElapsed:  $('footerElapsed'),
        footerStatus:   $('footerStatus'),
        toastContainer: $('toastContainer'),
        // Mode toggle
        modeDirect:     $('modeDirect'),
        modeAgent:      $('modeAgent'),
        // Agent trace
        agentTrace:     $('agentTrace'),
        agentTraceBody: $('agentTraceBody'),
        agentTypeSelect:$('agentTypeSelect'),
        maxStepsInput:  $('maxStepsInput'),
        clearTraceBtn:  $('clearTraceBtn'),
        // Agent mode selector + badge
        agentModeGroup: $('agentModeGroup'),
        agentModeExplore: $('agentModeExplore'),
        agentModePlan:  $('agentModePlan'),
        agentModeWrite: $('agentModeWrite'),
        agentModeBadge: $('agentModeBadge'),
        // Prompt options (capabilities)
        attachImageBtn: $('attachImageBtn'),
        imageFileInput: $('imageFileInput'),
        effortSelect:   $('effortSelect'),
        thinkingLabel:  $('thinkingLabel'),
        thinkingToggle: $('thinkingToggle'),
        imagePreviewStrip: $('imagePreviewStrip'),
        // Permission / question interaction area
        interactionArea: $('interactionArea'),
        autoApproveLabel: $('autoApproveLabel'),
        autoApproveToggle: $('autoApproveToggle'),
        // Console tabs
        consoleTabs:    document.querySelectorAll('.console-tabs .tab'),
        tabPanels:      document.querySelectorAll('.tab-panel'),
        // Tools
        toolList:       $('toolList'),
        toolDatalist:   $('toolDatalist'),
        toolNameInput:  $('toolNameInput'),
        toolArgsInput:  $('toolArgsInput'),
        runToolBtn:     $('runToolBtn'),
        toolOutput:     $('toolOutput'),
        // Memory
        memoryQueryInput: $('memoryQueryInput'),
        recallBtn:      $('recallBtn'),
        memoryStoreInput:$('memoryStoreInput'),
        rememberBtn:    $('rememberBtn'),
        memoryResults:  $('memoryResults'),
        // Skills
        skillList:      $('skillList'),
        skillDatalist:  $('skillDatalist'),
        skillIdInput:   $('skillIdInput'),
        skillParamsInput:$('skillParamsInput'),
        runSkillBtn:    $('runSkillBtn'),
        skillOutput:    $('skillOutput'),
        // Status
        refreshStatusBtn: $('refreshStatusBtn'),
        statusOutput:   $('statusOutput'),
    };

    // ------------------------------------------------------------- Persistence
    const STORAGE_KEY = 'model-harness-prefs';

    function loadLocalPrefs() {
        try {
            const raw = localStorage.getItem(STORAGE_KEY);
            if (!raw) return {};
            return JSON.parse(raw) || {};
        } catch (_) {
            return {};
        }
    }

    function saveLocalPrefs(prefs) {
        try {
            localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
        } catch (_) { /* ignore */ }
    }

    // ------------------------------------------------------------- Toast
    function toast(message, kind) {
        const div = document.createElement('div');
        div.className = 'toast' + (kind ? ' toast-' + kind : '');
        div.textContent = message;
        els.toastContainer.appendChild(div);
        setTimeout(() => {
            div.style.opacity = '0';
            div.style.transition = 'opacity 250ms ease';
            setTimeout(() => div.remove(), 280);
        }, 2400);
    }

    // ------------------------------------------------------------- Theme
    function applyTheme(theme) {
        state.theme = theme === 'light' ? 'light' : 'dark';
        els.html.setAttribute('data-theme', state.theme);
        els.body.classList.remove('theme-dark', 'theme-light');
        els.body.classList.add('theme-' + state.theme);
        els.themeLabel.textContent = state.theme === 'dark' ? 'Dark' : 'Light';
    }

    async function toggleTheme() {
        const next = state.theme === 'dark' ? 'light' : 'dark';
        applyTheme(next);
        try {
            await fetch('/api/theme', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ theme: next }),
            });
        } catch (_) { /* offline-safe */ }
    }

    // ------------------------------------------------------------- Font size
    function applyFontSize(px) {
        state.fontSize = Math.min(FONT_MAX, Math.max(FONT_MIN, px));
        document.documentElement.style.setProperty('--fs-base', state.fontSize + 'px');
        els.body.style.fontSize = state.fontSize + 'px';
        els.fontSizeValue.textContent = String(state.fontSize);
    }

    function bumpFontSize(delta) {
        applyFontSize(state.fontSize + delta);
        const prefs = loadLocalPrefs();
        prefs.fontSize = state.fontSize;
        saveLocalPrefs(prefs);
    }

    // ------------------------------------------------------------- Temperature
    function applyTemperature(value, opts) {
        const v = Math.round(value * 100) / 100;
        state.temperature = v;
        els.tempSlider.value = String(v);
        els.tempValue.textContent = v.toFixed(2);
        if (opts && opts.silent) return;
        els.tempHint.textContent = 'sent with each query';
    }

    function syncTemperatureToModel(modelId) {
        const cfg = state.models[modelId];
        if (!cfg) return;
        applyTemperature(cfg.temperature ?? 0.2, { silent: false });
    }

    // ------------------------------------------------------------- Mode toggle
    function setMode(mode) {
        state.mode = mode;
        els.modeDirect.classList.toggle('active', mode === 'direct');
        els.modeAgent.classList.toggle('active', mode === 'agent');
        // Agent trace only shown in agent mode
        els.agentTrace.hidden = (mode !== 'agent');
        updateAgentModeAvailability();
        updateAutoApproveVisibility();
        const prefs = loadLocalPrefs();
        prefs.mode = mode;
        saveLocalPrefs(prefs);
    }

    // ------------------------------------------------------------- Agent mode
    const AGENT_MODES = ['explore', 'plan', 'write_test'];
    const AGENT_MODE_LABELS = { explore: 'explore', plan: 'plan', write_test: 'write & test' };

    function setAgentMode(m) {
        if (AGENT_MODES.indexOf(m) === -1) m = 'explore';
        state.agentMode = m;
        [els.agentModeExplore, els.agentModePlan, els.agentModeWrite].forEach((btn) => {
            if (btn) btn.classList.toggle('active', btn.dataset.agentMode === m);
        });
        if (els.agentModeBadge) els.agentModeBadge.textContent = AGENT_MODE_LABELS[m];
        updateAutoApproveVisibility();
        const prefs = loadLocalPrefs();
        prefs.agentMode = m;
        saveLocalPrefs(prefs);
    }

    function updateAgentModeAvailability() {
        // Modes only affect Agent runs; grey the selector out in Direct mode.
        const direct = state.mode !== 'agent';
        [els.agentModeExplore, els.agentModePlan, els.agentModeWrite].forEach((btn) => {
            if (!btn) return;
            btn.disabled = direct;
            btn.title = direct ? 'modes apply to Agent runs' : '';
        });
        if (els.agentModeGroup) {
            els.agentModeGroup.classList.toggle('disabled', direct);
            els.agentModeGroup.title = direct ? 'modes apply to Agent runs' : '';
        }
    }

    function updateAutoApproveVisibility() {
        if (!els.autoApproveLabel) return;
        els.autoApproveLabel.hidden =
            !(state.mode === 'agent' && state.agentMode === 'write_test');
    }

    // ------------------------------------------------------------- Models
    function renderModels() {
        const ids = Object.keys(state.models);
        if (!ids.length) {
            els.modelList.innerHTML =
                '<div class="model-meta">No models available.</div>';
            return;
        }

        const fragment = document.createDocumentFragment();
        ids.forEach((id) => {
            const cfg = state.models[id];
            const item = document.createElement('div');
            item.className = 'model-item';
            item.dataset.modelId = id;
            item.setAttribute('role', 'button');
            item.setAttribute('tabindex', '0');

            const tempLabel = (cfg.temperature ?? 0.2).toFixed(2);
            const keyBadge = cfg.has_api_key
                ? ''
                : '<span class="model-nokey" title="API key not set">no key</span>';

            item.innerHTML =
                '<div class="model-name">' +
                    '<span>' + escapeHtml(cfg.label || id) + '</span>' +
                    '<span class="model-temp">t=' + tempLabel + '</span>' +
                '</div>' +
                '<div class="model-meta">' +
                    escapeHtml(id) +
                    ' &middot; ' + escapeHtml(cfg.provider || '') +
                    ' ' + keyBadge +
                '</div>';

            item.addEventListener('click', () => selectModel(id));
            item.addEventListener('keydown', (ev) => {
                if (ev.key === 'Enter' || ev.key === ' ') {
                    ev.preventDefault();
                    selectModel(id);
                }
            });

            fragment.appendChild(item);
        });
        els.modelList.innerHTML = '';
        els.modelList.appendChild(fragment);
    }

    function selectModel(id) {
        if (!state.models[id]) return;
        state.activeModel = id;
        const items = els.modelList.querySelectorAll('.model-item');
        items.forEach((el) => {
            if (el.dataset.modelId === id) el.classList.add('selected');
            else el.classList.remove('selected');
        });
        const cfg = state.models[id];
        els.modelDesc.textContent = cfg.description || '';
        if (id === state.defaultModel) {
            els.modelBadge.style.display = '';
        } else {
            els.modelBadge.style.display = 'none';
        }
        syncTemperatureToModel(id);
        updateCapabilityControls();
        saveLocalPrefs(Object.assign(loadLocalPrefs(), { activeModel: id }));
    }

    // ------------------------------------------------------------- Capability controls
    // Show/hide the prompt-option controls based on the selected model's
    // capability flags. Missing flags degrade gracefully to "hidden".
    function updateCapabilityControls() {
        const cfg = state.models[state.activeModel] || {};

        // Image attach — vision models only.
        const vision = cfg.supports_vision === true;
        if (els.attachImageBtn) els.attachImageBtn.hidden = !vision;
        if (!vision && state.images.length) clearImages();

        // Reasoning effort — models that expose an effort list.
        const efforts = (cfg.supports_reasoning_effort === true &&
            Array.isArray(cfg.reasoning_efforts)) ? cfg.reasoning_efforts : [];
        if (els.effortSelect) {
            if (efforts.length) {
                const prev = els.effortSelect.value;
                els.effortSelect.innerHTML =
                    '<option value="">effort: default</option>' +
                    efforts.map((e) =>
                        '<option value="' + escapeHtml(e) + '">' + escapeHtml(e) + '</option>'
                    ).join('');
                els.effortSelect.value = efforts.indexOf(prev) !== -1 ? prev : '';
                els.effortSelect.hidden = false;
            } else {
                els.effortSelect.hidden = true;
                els.effortSelect.value = '';
            }
        }

        // Thinking toggle — Kimi K2.7-style models only.
        if (els.thinkingLabel) {
            els.thinkingLabel.hidden = cfg.supports_thinking_toggle !== true;
        }
    }

    // ------------------------------------------------------------- Image attach
    const MAX_IMAGES = 4;
    const MAX_IMAGE_BYTES = 10 * 1024 * 1024;

    function addImageFiles(fileList) {
        const files = Array.from(fileList || []);
        files.forEach((file) => {
            if (state.images.length >= MAX_IMAGES) {
                toast('At most ' + MAX_IMAGES + ' images per query', 'error');
                return;
            }
            if (!file.type || file.type.indexOf('image/') !== 0) {
                toast(file.name + ' is not an image', 'error');
                return;
            }
            if (file.size > MAX_IMAGE_BYTES) {
                toast(file.name + ' exceeds 10 MB', 'error');
                return;
            }
            const reader = new FileReader();
            reader.onload = () => {
                state.images.push({ name: file.name, dataUrl: reader.result });
                renderImagePreviews();
            };
            reader.readAsDataURL(file);
        });
    }

    function renderImagePreviews() {
        const strip = els.imagePreviewStrip;
        if (!strip) return;
        strip.innerHTML = '';
        strip.hidden = state.images.length === 0;
        state.images.forEach((img, idx) => {
            const thumb = document.createElement('div');
            thumb.className = 'image-thumb';
            const pic = document.createElement('img');
            pic.src = img.dataUrl;
            pic.alt = img.name;
            pic.title = img.name;
            const remove = document.createElement('button');
            remove.type = 'button';
            remove.className = 'image-thumb-remove';
            remove.textContent = '×';
            remove.title = 'Remove ' + img.name;
            remove.addEventListener('click', () => {
                state.images.splice(idx, 1);
                renderImagePreviews();
            });
            thumb.appendChild(pic);
            thumb.appendChild(remove);
            strip.appendChild(thumb);
        });
    }

    function clearImages() {
        state.images = [];
        if (els.imageFileInput) els.imageFileInput.value = '';
        renderImagePreviews();
    }

    async function loadModels() {
        try {
            const resp = await fetch('/api/models');
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            const data = await resp.json();
            state.models = {};
            (data.models || []).forEach((m) => { state.models[m.id] = m; });
            state.defaultModel = data.default || (data.models[0] && data.models[0].id);

            renderModels();

            const prefs = loadLocalPrefs();
            const desired = prefs.activeModel && state.models[prefs.activeModel]
                ? prefs.activeModel
                : state.defaultModel;
            selectModel(desired || Object.keys(state.models)[0]);
        } catch (err) {
            console.error('Failed to load models:', err);
            toast('Failed to load models: ' + err.message, 'error');
        }
    }

    // ------------------------------------------------------------- Copy / Save
    async function copyToClipboard(text, label) {
        if (!text) { toast(label + ' is empty', 'error'); return; }
        try {
            await navigator.clipboard.writeText(text);
            toast(label + ' copied to clipboard', 'ok');
        } catch (_) {
            const ta = document.createElement('textarea');
            ta.value = text;
            document.body.appendChild(ta);
            ta.select();
            try { document.execCommand('copy'); toast(label + ' copied', 'ok'); }
            catch (e) { toast('Copy failed', 'error'); }
            document.body.removeChild(ta);
        }
    }

    async function saveToFile(endpoint, payload, okLabel) {
        try {
            const resp = await fetch(endpoint, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || data.ok === false) {
                throw new Error(data.error || ('HTTP ' + resp.status));
            }
            toast(okLabel + ' saved: ' + data.filename, 'ok');
        } catch (err) {
            toast('Save failed: ' + err.message, 'error');
        }
    }

    // ------------------------------------------------------------- Loader (timer)
    function showLoader() {
        els.loaderOverlay.hidden = false;
        els.loaderStartedAt = performance.now();
        els.loaderTimer.textContent = '0.0s';
        if (state.loaderTimerId) clearInterval(state.loaderTimerId);
        state.loaderTimerId = setInterval(() => {
            const sec = (performance.now() - els.loaderStartedAt) / 1000;
            els.loaderTimer.textContent = sec.toFixed(1) + 's';
        }, 100);
    }

    function hideLoader() {
        els.loaderOverlay.hidden = true;
        if (state.loaderTimerId) {
            clearInterval(state.loaderTimerId);
            state.loaderTimerId = null;
        }
    }

    // ------------------------------------------------------------- Agent trace
    function appendTrace(kind, text) {
        const row = document.createElement('div');
        row.className = 'trace-row trace-' + kind;
        const label = document.createElement('span');
        label.className = 'trace-kind';
        label.textContent = kind;
        const body = document.createElement('span');
        body.className = 'trace-text';
        body.textContent = text;
        row.appendChild(label);
        row.appendChild(body);
        els.agentTraceBody.appendChild(row);
        els.agentTraceBody.scrollTop = els.agentTraceBody.scrollHeight;
    }

    function clearTrace() {
        els.agentTraceBody.innerHTML = '';
    }

    // ------------------------------------------------------------- SSE streaming
    async function runQuery() {
        if (state.isStreaming) {
            if (state.abortController) state.abortController.abort();
            return;
        }
        const prompt = els.promptInput.value.trim();
        if (!prompt) { toast('Enter a prompt first', 'error'); return; }
        if (!state.activeModel) { toast('Select a model first', 'error'); return; }
        const cfg = state.models[state.activeModel];
        if (cfg && cfg.has_api_key === false) {
            toast('API key for ' + state.activeModel + ' not set', 'error');
            return;
        }

        els.responseOutput.value = '';
        if (els.interactionArea) els.interactionArea.innerHTML = '';
        if (state.mode === 'agent') clearTrace();
        els.footerTokens.textContent = '—';
        els.footerElapsed.textContent = '—';
        setStatus(state.mode === 'agent' ? 'agent running…' : 'streaming…');
        setRunning(true);
        showLoader();

        state.abortController = new AbortController();
        state.isStreaming = true;

        // Build the request body. Temperature is now sent (was UI-only in
        // Kucatoo). In agent mode, include the agent type + enabled tools.
        const reqBody = {
            model: state.activeModel,
            prompt: prompt,
            temperature: state.temperature,
            use_agent: state.mode === 'agent',
            // Agent operating mode is always sent; the backend ignores it
            // for direct queries.
            mode: state.agentMode,
        };
        if (state.images.length) {
            reqBody.images = state.images.map((img) => img.dataUrl);
        }
        if (els.effortSelect && !els.effortSelect.hidden && els.effortSelect.value) {
            reqBody.reasoning_effort = els.effortSelect.value;
        }
        if (els.thinkingLabel && !els.thinkingLabel.hidden) {
            reqBody.thinking = els.thinkingToggle.checked;
        }
        if (state.mode === 'agent') {
            reqBody.agent_type = els.agentTypeSelect.value;
            // max_steps: how many reasoning steps the agent may take before
            // stopping. Multi-file / multi-part tasks need a higher budget
            // than the default; the user controls it via the steps input.
            const ms = parseInt(els.maxStepsInput.value, 10);
            reqBody.max_steps = isNaN(ms) ? 30 : Math.max(3, Math.min(60, ms));
            if (state.enabledTools.size > 0) {
                reqBody.tools = Array.from(state.enabledTools);
            }
            // write & test mode may auto-approve gated tool calls when the
            // user opts in via the trace-header checkbox.
            if (state.agentMode === 'write_test' &&
                els.autoApproveToggle && els.autoApproveToggle.checked) {
                reqBody.auto_confirm = true;
            }
        }

        try {
            const resp = await fetch('/api/query', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(reqBody),
                signal: state.abortController.signal,
            });

            if (!resp.ok || !resp.body) {
                const errText = await resp.text().catch(() => '');
                throw new Error('HTTP ' + resp.status + ' ' + errText);
            }

            // Images were handed to the server; clear the attachments.
            if (state.images.length) clearImages();

            const reader = resp.body.getReader();
            const decoder = new TextDecoder('utf-8');
            let buffer = '';

            while (true) {
                const { value, done } = await reader.read();
                if (done) break;
                buffer += decoder.decode(value, { stream: true });

                let idx;
                while ((idx = buffer.indexOf('\n\n')) !== -1) {
                    const rawEvent = buffer.slice(0, idx);
                    buffer = buffer.slice(idx + 2);
                    handleSSE(rawEvent);
                }
            }
            if (buffer.trim()) handleSSE(buffer);
        } catch (err) {
            if (err.name === 'AbortError') {
                toast('Query cancelled', 'error');
            } else {
                console.error('Query error:', err);
                toast('Query failed: ' + err.message, 'error');
                appendResponse('\n\n[error] ' + err.message);
            }
            setStatus('error');
        } finally {
            hideLoader();
            setRunning(false);
            state.isStreaming = false;
            state.abortController = null;
        }
    }

    function handleSSE(rawEvent) {
        const lines = rawEvent.split('\n');
        for (const line of lines) {
            const trimmed = line.trim();
            if (!trimmed.startsWith('data:')) continue;
            const jsonStr = trimmed.slice(5).trim();
            if (!jsonStr) continue;
            let payload;
            try { payload = JSON.parse(jsonStr); }
            catch (_) { continue; }
            dispatch(payload);
        }
    }

    function dispatch(payload) {
        switch (payload.event) {
            case 'content':
                appendResponse(payload.data || '');
                break;
            case 'thought':
                appendTrace('thought', payload.data || '');
                break;
            case 'tool_call': {
                const d = payload.data || {};
                appendTrace('tool', d.action + (d.input ? ' ' + JSON.stringify(d.input) : ''));
                break;
            }
            case 'observation':
                appendTrace('obs', payload.data || '');
                break;
            case 'permission_request':
                renderPermissionCard(payload.data || {});
                break;
            case 'question':
                renderQuestionForm(payload.data || {});
                break;
            case 'step': {
                const d = payload.data || {};
                appendTrace(d.status || 'step',
                    '#' + (d.step_number ?? '?') + ': ' + (d.thought || d.action || ''));
                break;
            }
            case 'done': {
                const t = payload.data || {};
                const tokens = t.tokens || {};
                els.footerTokens.textContent =
                    (tokens.total ?? 0) + ' (p=' +
                    (tokens.prompt ?? 0) + ' / c=' +
                    (tokens.completion ?? 0) +
                    (t.estimated ? ' est.' : '') + ')';
                els.footerElapsed.textContent = (t.elapsed ?? 0) + 's';
                setStatus(t.estimated ? 'done (est.)' : 'done');
                break;
            }
            case 'error':
                appendResponse('\n\n[error] ' + (payload.data || 'unknown'));
                setStatus('error');
                toast('Error: ' + (payload.data || 'unknown'), 'error');
                break;
            default:
                break;
        }
    }

    function appendResponse(text) {
        els.responseOutput.value += text;
        els.responseOutput.scrollTop = els.responseOutput.scrollHeight;
    }

    function setRunning(running) {
        if (running) {
            els.runBtn.classList.add('running');
            els.runBtn.querySelector('.run-label').textContent = 'Stop';
            els.runBtn.title = 'Stop query';
        } else {
            els.runBtn.classList.remove('running');
            els.runBtn.querySelector('.run-label').textContent = 'Run';
            els.runBtn.title = 'Run query (Ctrl/Cmd+Enter)';
        }
    }

    function setStatus(s) { els.footerStatus.textContent = s; }

    // ------------------------------------------------------------- Permission / question flow
    // Agent runs can pause mid-stream: a confirmation-gated tool emits a
    // permission_request event, a plan-mode ask_user emits a question event.
    // Both are answered via POST /api/permissions/respond; the stream
    // resumes once the backend gets the response.
    async function respondToRequest(requestId, payload) {
        try {
            const resp = await fetch('/api/permissions/respond', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(Object.assign({ request_id: requestId }, payload)),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) {
                toast('Response rejected: ' + (data.error || ('HTTP ' + resp.status)), 'error');
            }
        } catch (err) {
            toast('Failed to send response: ' + err.message, 'error');
        }
    }

    function renderPermissionCard(data) {
        if (!els.interactionArea || !data.request_id) return;
        const card = document.createElement('div');
        card.className = 'interaction-card permission-card';

        const title = document.createElement('div');
        title.className = 'interaction-title';
        title.textContent = 'Approval required';
        card.appendChild(title);

        const text = document.createElement('div');
        text.className = 'interaction-text';
        text.textContent = 'The agent wants to run: ' + (data.action || 'unknown tool');
        card.appendChild(text);

        if (data.detail != null) {
            const detail = document.createElement('pre');
            detail.className = 'interaction-detail';
            detail.textContent = typeof data.detail === 'string'
                ? data.detail
                : JSON.stringify(data.detail, null, 2);
            card.appendChild(detail);
        }

        const waiting = document.createElement('div');
        waiting.className = 'interaction-waiting';
        waiting.textContent = 'stream paused — waiting for your decision…';
        card.appendChild(waiting);

        const actions = document.createElement('div');
        actions.className = 'interaction-actions';
        const approveBtn = document.createElement('button');
        approveBtn.type = 'button';
        approveBtn.className = 'btn btn-primary';
        approveBtn.textContent = 'Approve';
        const denyBtn = document.createElement('button');
        denyBtn.type = 'button';
        denyBtn.className = 'btn btn-deny';
        denyBtn.textContent = 'Deny';
        actions.appendChild(approveBtn);
        actions.appendChild(denyBtn);
        card.appendChild(actions);

        function answer(approved) {
            approveBtn.disabled = true;
            denyBtn.disabled = true;
            card.classList.add(approved ? 'answered-approved' : 'answered-denied');
            waiting.textContent = approved ? 'approved — resuming…' : 'denied — resuming…';
            respondToRequest(data.request_id, { approved: approved });
        }
        approveBtn.addEventListener('click', () => answer(true));
        denyBtn.addEventListener('click', () => answer(false));

        els.interactionArea.appendChild(card);
        setStatus('waiting for approval…');
    }

    function renderQuestionForm(data) {
        if (!els.interactionArea || !data.request_id) return;
        const card = document.createElement('div');
        card.className = 'interaction-card question-card';

        const title = document.createElement('div');
        title.className = 'interaction-title';
        title.textContent = 'Question from the agent';
        card.appendChild(title);

        const text = document.createElement('div');
        text.className = 'interaction-text';
        text.textContent = data.text || '';
        card.appendChild(text);

        const waiting = document.createElement('div');
        waiting.className = 'interaction-waiting';
        waiting.textContent = 'stream paused — waiting for your answer…';
        card.appendChild(waiting);

        const form = document.createElement('form');
        form.className = 'interaction-form';
        const inputName = 'q_' + data.request_id;
        const choices = Array.isArray(data.choices) ? data.choices : [];
        const multi = data.multi === true;
        let freeInput = null;

        if (choices.length) {
            choices.forEach((choice) => {
                const label = document.createElement('label');
                label.className = 'interaction-choice';
                const input = document.createElement('input');
                input.type = multi ? 'checkbox' : 'radio';
                input.name = inputName;
                input.value = String(choice);
                label.appendChild(input);
                label.appendChild(document.createTextNode(' ' + String(choice)));
                form.appendChild(label);
            });
        } else {
            freeInput = document.createElement('input');
            freeInput.type = 'text';
            freeInput.className = 'interaction-answer-input';
            freeInput.placeholder = 'Type your answer…';
            form.appendChild(freeInput);
        }

        const actions = document.createElement('div');
        actions.className = 'interaction-actions';
        const submitBtn = document.createElement('button');
        submitBtn.type = 'submit';
        submitBtn.className = 'btn btn-primary';
        submitBtn.textContent = 'Answer';
        actions.appendChild(submitBtn);
        form.appendChild(actions);
        card.appendChild(form);

        form.addEventListener('submit', (ev) => {
            ev.preventDefault();
            let answer;
            if (choices.length) {
                const picked = Array.from(
                    form.querySelectorAll('input[name="' + inputName + '"]:checked')
                ).map((el) => el.value);
                if (!picked.length) {
                    toast('Pick an option first', 'error');
                    return;
                }
                answer = multi ? picked : picked[0];
            } else {
                answer = freeInput.value.trim();
                if (!answer) {
                    toast('Enter an answer first', 'error');
                    return;
                }
            }
            submitBtn.disabled = true;
            form.querySelectorAll('input').forEach((el) => { el.disabled = true; });
            card.classList.add('answered-approved');
            waiting.textContent = 'answered — resuming…';
            respondToRequest(data.request_id, { answer: answer });
        });

        els.interactionArea.appendChild(card);
        setStatus('waiting for your answer…');
        if (freeInput) freeInput.focus();
    }

    // ------------------------------------------------------------- Tools panel
    async function loadTools() {
        try {
            const resp = await fetch('/api/tools');
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            const data = await resp.json();
            state.tools = data.tools || [];
            renderTools();
        } catch (err) {
            console.error('Failed to load tools:', err);
            els.toolList.innerHTML = '<div class="model-meta">Failed to load tools.</div>';
        }
    }

    function renderTools() {
        if (!state.tools.length) {
            els.toolList.innerHTML = '<div class="model-meta">No tools registered.</div>';
            return;
        }
        els.toolDatalist.innerHTML = state.tools.map((t) =>
            '<option value="' + escapeHtml(t.name) + '"></option>').join('');

        const fragment = document.createDocumentFragment();
        state.tools.forEach((t) => {
            const item = document.createElement('label');
            item.className = 'tool-item';
            const checked = state.enabledTools.has(t.name) ? 'checked' : '';
            const confirmBadge = t.requires_confirmation
                ? ' <span class="model-nokey" title="requires confirmation">confirm</span>' : '';
            item.innerHTML =
                '<input type="checkbox" data-tool="' + escapeHtml(t.name) + '" ' + checked + '>' +
                '<span class="tool-name">' + escapeHtml(t.name) + confirmBadge + '</span>' +
                '<span class="tool-desc">' + escapeHtml(t.description || '') + '</span>';
            const cb = item.querySelector('input');
            cb.addEventListener('change', () => {
                if (cb.checked) state.enabledTools.add(t.name);
                else state.enabledTools.delete(t.name);
            });
            fragment.appendChild(item);
        });
        els.toolList.innerHTML = '';
        els.toolList.appendChild(fragment);
    }

    async function runTool() {
        const name = els.toolNameInput.value.trim();
        const argsRaw = els.toolArgsInput.value.trim();
        if (!name) { toast('Enter a tool name', 'error'); return; }
        let args = {};
        if (argsRaw) {
            try { args = JSON.parse(argsRaw); }
            catch (e) { toast('Args must be valid JSON: ' + e.message, 'error'); return; }
        }
        els.toolOutput.textContent = 'running…';
        try {
            let resp = await fetch('/api/tools/execute', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: name, args: args }),
            });
            let data = await resp.json();
            // Confirmation-gated tools are rejected with a 409 on this plain
            // JSON endpoint (no SSE channel to ask through) — ask inline and
            // resend confirmed when the user agrees.
            if (resp.status === 409 && data.error === 'confirmation_required') {
                if (window.confirm('Tool "' + name + '" requires confirmation. Run it?')) {
                    resp = await fetch('/api/tools/execute', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ name: name, args: args, confirmed: true }),
                    });
                    data = await resp.json();
                } else {
                    els.toolOutput.textContent = 'cancelled — tool requires confirmation';
                    return;
                }
            }
            els.toolOutput.textContent = JSON.stringify(data, null, 2);
            if (!resp.ok) toast('Tool failed: ' + (data.error?.message || resp.status), 'error');
        } catch (err) {
            els.toolOutput.textContent = 'error: ' + err.message;
            toast('Tool request failed: ' + err.message, 'error');
        }
    }

    // ------------------------------------------------------------- Memory panel
    async function recallMemory() {
        const query = els.memoryQueryInput.value.trim();
        if (!query) { toast('Enter a query', 'error'); return; }
        els.memoryResults.innerHTML = '<div class="model-meta">recalling…</div>';
        try {
            const resp = await fetch('/api/memory?query=' + encodeURIComponent(query) + '&top_k=5');
            const data = await resp.json();
            renderMemory(data.items || []);
        } catch (err) {
            els.memoryResults.innerHTML = '<div class="model-meta">recall failed: ' + escapeHtml(err.message) + '</div>';
        }
    }

    function renderMemory(items) {
        if (!items.length) {
            els.memoryResults.innerHTML = '<div class="model-meta">No memories found.</div>';
            return;
        }
        els.memoryResults.innerHTML = items.map((m) => {
            const content = m.content || (typeof m === 'string' ? m : JSON.stringify(m));
            const imp = m.importance != null ? ' (imp=' + Number(m.importance).toFixed(2) + ')' : '';
            return '<div class="memory-item"><div class="memory-content">' +
                escapeHtml(content) + '</div><div class="memory-meta">' +
                escapeHtml(imp) + '</div></div>';
        }).join('');
    }

    async function rememberFact() {
        const content = els.memoryStoreInput.value.trim();
        if (!content) { toast('Enter a fact to remember', 'error'); return; }
        try {
            const resp = await fetch('/api/memory/remember', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ content: content, importance: 0.7 }),
            });
            const data = await resp.json();
            if (resp.ok && data.ok) {
                toast('Remembered (id: ' + data.id + ')', 'ok');
                els.memoryStoreInput.value = '';
            } else {
                toast('Remember failed: ' + (data.error?.message || resp.status), 'error');
            }
        } catch (err) {
            toast('Remember failed: ' + err.message, 'error');
        }
    }

    // ------------------------------------------------------------- Skills panel
    async function loadSkills() {
        try {
            const resp = await fetch('/api/skills');
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            const data = await resp.json();
            state.skills = data.skills || [];
            renderSkills();
        } catch (err) {
            els.skillList.innerHTML = '<div class="model-meta">Failed to load skills.</div>';
        }
    }

    function renderSkills() {
        if (!state.skills.length) {
            els.skillList.innerHTML = '<div class="model-meta">No skills installed.</div>';
            return;
        }
        els.skillDatalist.innerHTML = state.skills.map((s) =>
            '<option value="' + escapeHtml(s.id) + '"></option>').join('');

        els.skillList.innerHTML = state.skills.map((s) =>
            '<div class="skill-item">' +
                '<div class="skill-name">' + escapeHtml(s.name || s.id) +
                ' <span class="model-temp">' + escapeHtml(s.skill_type || '') + '</span></div>' +
                '<div class="tool-desc">' + escapeHtml(s.description || '') + '</div>' +
            '</div>').join('');
    }

    async function runSkill() {
        const id = els.skillIdInput.value.trim();
        const paramsRaw = els.skillParamsInput.value.trim();
        if (!id) { toast('Enter a skill id', 'error'); return; }
        let params = {};
        if (paramsRaw) {
            try { params = JSON.parse(paramsRaw); }
            catch (e) { toast('Params must be valid JSON: ' + e.message, 'error'); return; }
        }
        els.skillOutput.textContent = 'running…';
        try {
            const resp = await fetch('/api/skills/execute', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ skill_id: id, params: params }),
            });
            const data = await resp.json();
            els.skillOutput.textContent = JSON.stringify(data, null, 2);
            if (!resp.ok) toast('Skill failed: ' + (data.error?.message || resp.status), 'error');
        } catch (err) {
            els.skillOutput.textContent = 'error: ' + err.message;
            toast('Skill request failed: ' + err.message, 'error');
        }
    }

    // ------------------------------------------------------------- Status panel
    async function refreshStatus() {
        els.statusOutput.textContent = 'loading…';
        try {
            const resp = await fetch('/api/status');
            const data = await resp.json();
            els.statusOutput.textContent = JSON.stringify(data, null, 2);
        } catch (err) {
            els.statusOutput.textContent = 'error: ' + err.message;
        }
    }

    // ------------------------------------------------------------- Tabs
    function activateTab(name) {
        els.consoleTabs.forEach((t) =>
            t.classList.toggle('active', t.dataset.tab === name));
        els.tabPanels.forEach((p) =>
            p.classList.toggle('active', p.dataset.tab === name));
    }

    // ------------------------------------------------------------- Helpers
    function escapeHtml(s) {
        if (s == null) return '';
        return String(s)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    // ------------------------------------------------------------- Wire-up
    function bind() {
        els.themeToggle.addEventListener('click', toggleTheme);
        els.fontDecrease.addEventListener('click', () => bumpFontSize(-FONT_STEP));
        els.fontIncrease.addEventListener('click', () => bumpFontSize(+FONT_STEP));
        els.tempSlider.addEventListener('input', (e) => {
            applyTemperature(parseFloat(e.target.value), { silent: true });
        });

        // Mode toggle
        els.modeDirect.addEventListener('click', () => setMode('direct'));
        els.modeAgent.addEventListener('click', () => setMode('agent'));
        els.clearTraceBtn.addEventListener('click', clearTrace);

        // Agent mode selector
        [els.agentModeExplore, els.agentModePlan, els.agentModeWrite].forEach((btn) => {
            if (!btn) return;
            btn.addEventListener('click', () => setAgentMode(btn.dataset.agentMode));
        });

        // Image attach
        if (els.attachImageBtn && els.imageFileInput) {
            els.attachImageBtn.addEventListener('click', () => els.imageFileInput.click());
            els.imageFileInput.addEventListener('change', () => {
                addImageFiles(els.imageFileInput.files);
                els.imageFileInput.value = '';
            });
        }

        els.runBtn.addEventListener('click', runQuery);

        els.promptInput.addEventListener('keydown', (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                e.preventDefault();
                runQuery();
            }
        });

        els.copyPromptBtn.addEventListener('click', () =>
            copyToClipboard(els.promptInput.value, 'Prompt'));
        els.copyRespBtn.addEventListener('click', () =>
            copyToClipboard(els.responseOutput.value, 'Response'));
        els.savePromptBtn.addEventListener('click', () =>
            saveToFile('/api/save/prompt', { text: els.promptInput.value }, 'Prompt'));
        els.saveRespBtn.addEventListener('click', () =>
            saveToFile('/api/save/response', { text: els.responseOutput.value }, 'Response'));

        // Console tabs
        els.consoleTabs.forEach((t) =>
            t.addEventListener('click', () => activateTab(t.dataset.tab)));

        // Tools
        els.runToolBtn.addEventListener('click', runTool);

        // Memory
        els.recallBtn.addEventListener('click', recallMemory);
        els.rememberBtn.addEventListener('click', rememberFact);
        els.memoryQueryInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') recallMemory();
        });

        // Skills
        els.runSkillBtn.addEventListener('click', runSkill);

        // Status
        els.refreshStatusBtn.addEventListener('click', refreshStatus);
    }

    // ------------------------------------------------------------- Boot
    function boot() {
        const prefs = loadLocalPrefs();
        applyFontSize(typeof prefs.fontSize === 'number' ? prefs.fontSize : 16);

        const initialTheme =
            (els.body.classList.contains('theme-light')) ? 'light' : 'dark';
        applyTheme(initialTheme);

        bind();
        setMode(prefs.mode === 'agent' ? 'agent' : 'direct');
        setAgentMode(prefs.agentMode || 'explore');
        loadModels();
        // Load capability panel data lazily but immediately so the console
        // isn't empty when the user first opens it.
        loadTools();
        loadSkills();
        setStatus('idle');
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
