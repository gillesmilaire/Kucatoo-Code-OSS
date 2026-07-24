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

    // ------------------------------------------------------------- API auth
    // Optional bearer-token auth (server-side API_TOKEN env). When the
    // server has a token configured, every /api/* call must carry it. The
    // token lives in localStorage and is appended as ?token= — the
    // query-param form works for header-less clients too (SSE EventSource
    // can't set headers). When the page was opened with a valid token
    // (/?token=...), the server injects it as window.__API_TOKEN__ and we
    // persist it here. The same token is also sent to the :5001 server
    // manager (set MANAGER_TOKEN to the same value to protect it).
    const AUTH = (function () {
        const LS_KEY = 'kucatoo_api_token';
        let token = '';
        try { token = localStorage.getItem(LS_KEY) || ''; } catch (_) {}
        if (window.__API_TOKEN__) {
            token = window.__API_TOKEN__;
            try { localStorage.setItem(LS_KEY, token); } catch (_) {}
        }
        function apiUrl(url) {
            if (!token) return url;
            const sep = url.indexOf('?') === -1 ? '?' : '&';
            return url + sep + 'token=' + encodeURIComponent(token);
        }
        function setToken(value) {
            token = (value || '').trim();
            try {
                if (token) localStorage.setItem(LS_KEY, token);
                else localStorage.removeItem(LS_KEY);
            } catch (_) {}
        }
        return {
            apiUrl: apiUrl,
            setToken: setToken,
            getToken: function () { return token; },
        };
    })();

    // fetch wrapper: appends the token and surfaces 401s as a toast.
    // Defined as a function declaration so it hoists above first use.
    async function apiFetch(url, opts) {
        const resp = await fetch(AUTH.apiUrl(url), opts);
        if (resp.status === 401) {
            toast('Unauthorized — enter the API token in the header field ' +
                  '(top right), then retry', 'error');
        }
        return resp;
    }

    // ------------------------------------------------------------- State
    const state = {
        models: {},            // model_id -> config
        defaultModel: null,
        activeModel: null,
        theme: 'dark',
        fontSize: 16,          // px
        temperature: 1.0,
        mode: 'direct',        // 'direct' | 'agent'
        agentMode: 'explore',  // 'explore' | 'plan' | 'write_test' | 'write_no_test'
        images: [],            // [{name, dataUrl}] attached to the next query
        isStreaming: false,
        isPaused: false,
        pauseResolver: null,
        // Identifies the conversation to the backend (memory scoping). A new
        // id = a new session with clean context (see startNewSession).
        sessionId: (window.crypto && crypto.randomUUID)
            ? crypto.randomUUID() : String(Date.now()),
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
        thinkingBlock:    $('thinkingBlock'),
        thinkingHeader:   $('thinkingHeader'),
        thinkingIndicator:$('thinkingIndicator'),
        thinkingBody:     $('thinkingBody'),
        runBtn:         $('runQueryBtn'),
        pauseBtn:       $('pauseQueryBtn'),
        newSessionBtn:  $('newSessionBtn'),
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
        agentModeWriteNoTest: $('agentModeWriteNoTest'),
        agentModeBadge: $('agentModeBadge'),
        // Prompt options (capabilities)
        promptOptions: $('promptOptions'),
        attachImageBtn: $('attachImageBtn'),
        imageFileInput: $('imageFileInput'),
        effortSelect:   $('effortSelect'),
        thinkingLabel:  $('thinkingLabel'),
        visionLabel:    $('visionLabel'),
        visionToggle:   $('visionToggle'),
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
        // History
        historyList:    $('historyList'),
        refreshHistoryBtn: $('refreshHistoryBtn'),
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
        cacheStats:     $('cacheStats'),
        // Server controls (supervisor on :5001)
        serverStartBtn:   $('serverStartBtn'),
        serverStopBtn:    $('serverStopBtn'),
        serverRestartBtn: $('serverRestartBtn'),
        serverStatusDot:  $('serverStatusDot'),
        // API token entry (rendered only when the server has API_TOKEN set)
        apiTokenInput:    $('apiTokenInput'),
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
            await apiFetch('/api/theme', {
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
    const AGENT_MODES = ['explore', 'plan', 'write_test', 'write_no_test'];
    const AGENT_MODE_LABELS = { explore: 'explore', plan: 'plan', write_test: 'write & test', write_no_test: 'write (no test)' };

    function setAgentMode(m) {
        if (AGENT_MODES.indexOf(m) === -1) m = 'explore';
        state.agentMode = m;
        [els.agentModeExplore, els.agentModePlan, els.agentModeWrite, els.agentModeWriteNoTest].forEach((btn) => {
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
        [els.agentModeExplore, els.agentModePlan, els.agentModeWrite, els.agentModeWriteNoTest].forEach((btn) => {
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
            !(state.mode === 'agent' &&
              (state.agentMode === 'write_test' || state.agentMode === 'write_no_test'));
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
        // Stale until the next status refresh re-evaluates the new model.
        if (els.cacheStats) els.cacheStats.hidden = true;
        saveLocalPrefs(Object.assign(loadLocalPrefs(), { activeModel: id }));
    }

    // ------------------------------------------------------------- Capability controls
    // Show/hide the prompt-option controls based on the selected model's
    // capability flags. Missing flags degrade gracefully to "hidden".
    function updateCapabilityControls() {
        const cfg = state.models[state.activeModel] || {};

        // Image attach — vision models only, gated by a per-model
        // client-side override (e.g. the API key lacks vision permission).
        // supports_vision in the API stays true; this is purely a UI pref.
        const vision = cfg.supports_vision === true;
        const prefs = loadLocalPrefs();
        const visionOff =
            !!(prefs.visionOff && prefs.visionOff[state.activeModel] === true);
        if (els.visionLabel) {
            els.visionLabel.hidden = !vision;
            if (vision && els.visionToggle) {
                els.visionToggle.checked = !visionOff;
            }
        }
        const visionEnabled = vision && !visionOff;
        if (els.attachImageBtn) els.attachImageBtn.hidden = !visionEnabled;
        if (!visionEnabled && state.images.length) clearImages();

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

        // Hide the whole strip (and its caption) when no control applies.
        if (els.promptOptions) {
            const anyVisible =
                (els.attachImageBtn && !els.attachImageBtn.hidden) ||
                (els.effortSelect && !els.effortSelect.hidden) ||
                (els.thinkingLabel && !els.thinkingLabel.hidden) ||
                (els.visionLabel && !els.visionLabel.hidden);
            els.promptOptions.hidden = !anyVisible;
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
            const resp = await apiFetch('/api/models');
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
            const resp = await apiFetch(endpoint, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || data.ok === false) {
                throw new Error(data.error || ('HTTP ' + resp.status));
            }
            toast(okLabel + ' saved: ' + data.filename +
                  (data.trace_filename ? ' (+ trace: ' + data.trace_filename + ')' : ''), 'ok');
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

    // ------------------------------------------------------------- Pause / resume
    // Client-side backpressure: while paused we simply stop reading the SSE
    // stream; the local server blocks on write until we resume.
    function waitIfPaused() {
        if (!state.isPaused) return Promise.resolve();
        return new Promise((resolve) => { state.pauseResolver = resolve; });
    }

    function setPaused(paused) {
        state.isPaused = paused;
        els.pauseBtn.textContent = paused ? 'Resume' : 'Pause';
        els.pauseBtn.title = paused
            ? 'Resume the streaming response'
            : 'Pause the streaming response';
        if (!paused && state.pauseResolver) {
            state.pauseResolver();
            state.pauseResolver = null;
        }
        if (state.isStreaming) {
            setStatus(paused ? 'paused'
                : (state.mode === 'agent' ? 'agent running…' : 'streaming…'));
        }
    }

    // ------------------------------------------------------------- New session
    function startNewSession() {
        if (state.isStreaming && state.abortController) {
            state.abortController.abort();
        }
        setPaused(false);
        state.sessionId = (window.crypto && crypto.randomUUID)
            ? crypto.randomUUID() : String(Date.now());
        els.responseOutput.value = '';
        resetThinking();
        if (els.interactionArea) els.interactionArea.innerHTML = '';
        clearTrace();
        els.footerTokens.textContent = '—';
        els.footerElapsed.textContent = '—';
        setStatus('idle');
        toast('New session started — context cleared', 'ok');
    }

    // ------------------------------------------------------------- Query history
    async function loadHistory() {
        if (!els.historyList) return;
        try {
            const resp = await apiFetch('/api/history?limit=100');
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            renderHistory(data.entries || []);
        } catch (err) {
            els.historyList.textContent = '';
            const div = document.createElement('div');
            div.className = 'history-empty';
            div.textContent = 'Failed to load history: ' + err.message;
            els.historyList.appendChild(div);
        }
    }

    function renderHistory(entries) {
        els.historyList.textContent = '';
        if (!entries.length) {
            const div = document.createElement('div');
            div.className = 'history-empty';
            div.textContent = 'No history yet — completed runs appear here.';
            els.historyList.appendChild(div);
            return;
        }
        entries.forEach((entry) => {
            const item = document.createElement('div');
            item.className = 'history-item';
            item.title = 'Click to reload this prompt and response';

            const promptDiv = document.createElement('div');
            promptDiv.className = 'history-prompt';
            promptDiv.textContent = entry.prompt || '';

            const meta = document.createElement('div');
            meta.className = 'history-meta';
            const mode = document.createElement('span');
            mode.className = 'history-mode';
            mode.textContent = entry.mode +
                (entry.agent_type ? ':' + entry.agent_type : '');
            meta.appendChild(mode);
            meta.appendChild(document.createTextNode(
                '  ' + (entry.ts || '') + ' · ' + (entry.model || '?') +
                (entry.elapsed != null ? ' · ' + entry.elapsed + 's' : '')));

            item.appendChild(promptDiv);
            item.appendChild(meta);
            item.addEventListener('click', () => {
                els.promptInput.value = entry.prompt || '';
                els.responseOutput.value = entry.response || '';
                toast('History entry loaded', 'ok');
            });
            els.historyList.appendChild(item);
        });
    }

    // Flatten the current trace into "[kind] text" lines for saving.
    function collectTraceText() {
        return Array.from(els.agentTraceBody.children).map((row) => {
            const kind = row.querySelector('.trace-kind');
            const text = row.querySelector('.trace-text');
            return '[' + (kind ? kind.textContent : '') + '] ' +
                   (text ? text.textContent : '');
        }).join('\n');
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
        resetThinking();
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
            session_id: state.sessionId,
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
            // write & test / write (no test) modes may auto-approve gated
            // tool calls when the user opts in via the trace-header checkbox.
            if ((state.agentMode === 'write_test' || state.agentMode === 'write_no_test') &&
                els.autoApproveToggle && els.autoApproveToggle.checked) {
                reqBody.auto_confirm = true;
            }
        }

        try {
            const resp = await apiFetch('/api/query', {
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
                // Pause gate: while paused, hold here without reading — the
                // local server blocks on write (backpressure) until resumed.
                await waitIfPaused();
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
                finalizeThinking();
                appendResponse(payload.data || '');
                break;
            case 'reasoning':
                appendThinking(payload.data || '');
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
                finalizeThinking();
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
                finalizeThinking();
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

    // ------------------------------------------------------------- Thinking block
    // Reasoning deltas (Kimi/DeepSeek reasoning_content, MiniMax
    // reasoning_details) stream as 'reasoning' SSE events, rendered in a
    // collapsible block above the response. The live indicator pulses
    // while reasoning streams and settles once content starts.
    function resetThinking() {
        if (!els.thinkingBlock) return;
        els.thinkingBlock.hidden = true;
        els.thinkingBody.textContent = '';
        els.thinkingIndicator.classList.remove('done');
        setThinkingCollapsed(false);
    }

    function appendThinking(text) {
        if (!els.thinkingBlock || !text) return;
        els.thinkingBlock.hidden = false;
        els.thinkingBody.textContent += text;
        els.thinkingBody.scrollTop = els.thinkingBody.scrollHeight;
    }

    function finalizeThinking() {
        if (!els.thinkingBlock || els.thinkingBlock.hidden) return;
        els.thinkingIndicator.classList.add('done');
    }

    function setThinkingCollapsed(collapsed) {
        if (!els.thinkingBlock) return;
        els.thinkingBody.classList.toggle('collapsed', collapsed);
        els.thinkingHeader.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
        els.thinkingHeader.querySelector('.thinking-chevron').textContent =
            collapsed ? '▸' : '▾';
    }

    if (els.thinkingHeader) {
        els.thinkingHeader.addEventListener('click', function () {
            setThinkingCollapsed(
                els.thinkingHeader.getAttribute('aria-expanded') === 'true'
            );
        });
    }

    function setRunning(running) {
        if (running) {
            els.runBtn.classList.add('running');
            els.runBtn.querySelector('.run-label').textContent = 'Stop';
            els.runBtn.title = 'Stop query';
            setPaused(false);
            els.pauseBtn.disabled = false;
        } else {
            els.runBtn.classList.remove('running');
            els.runBtn.querySelector('.run-label').textContent = 'Run';
            els.runBtn.title = 'Run query (Ctrl/Cmd+Enter)';
            setPaused(false);
            els.pauseBtn.disabled = true;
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
            const resp = await apiFetch('/api/permissions/respond', {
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
            const resp = await apiFetch('/api/tools');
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
            let resp = await apiFetch('/api/tools/execute', {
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
                    resp = await apiFetch('/api/tools/execute', {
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
            const resp = await apiFetch('/api/memory?query=' + encodeURIComponent(query) + '&top_k=5');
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
            const resp = await apiFetch('/api/memory/remember', {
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
            const resp = await apiFetch('/api/skills');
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
            const resp = await apiFetch('/api/skills/execute', {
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
            const resp = await apiFetch('/api/status');
            const data = await resp.json();
            els.statusOutput.textContent = JSON.stringify(data, null, 2);
            updateCacheStats(data);
        } catch (err) {
            els.statusOutput.textContent = 'error: ' + err.message;
        }
    }

    // Prompt-cache summary — only meaningful for models whose provider does
    // automatic server-side caching (supports_prompt_cache in /api/models).
    function updateCacheStats(data) {
        const el = els.cacheStats;
        if (!el) return;
        const cfg = state.models[state.activeModel] || {};
        const cache = (data && data.cost && data.cost.cache) || null;
        if (cfg.supports_prompt_cache === true && cache && cache.prompt_tokens > 0) {
            const pct = (cache.cache_hit_rate * 100).toFixed(1);
            el.textContent = 'Prompt cache: ' + pct + '% hit rate (' +
                cache.cache_hit_tokens + ' of ' + cache.prompt_tokens +
                ' prompt tokens served from cache)';
            el.hidden = false;
        } else {
            el.hidden = true;
        }
    }

    // ------------------------------------------------------------- Server controls
    // The supervisor (server_manager.py) listens on :5001 and can start /
    // stop / restart this Flask server even when :5000 is down — which is
    // why these calls are cross-origin instead of plain /api routes.
    const MANAGER_BASE = 'http://127.0.0.1:5001';
    const SERVER_STATUS_POLL_MS = 10000;

    function setServerDot(kind, tooltip) {
        if (!els.serverStatusDot) return;
        els.serverStatusDot.classList.toggle('running', kind === 'running');
        els.serverStatusDot.classList.toggle('stopped', kind === 'stopped');
        els.serverStatusDot.classList.toggle('unmanaged', kind === 'unmanaged');
        els.serverStatusDot.title = tooltip;
    }

    async function pollServerStatus() {
        try {
            const resp = await apiFetch(MANAGER_BASE + '/server/status');
            const data = await resp.json();
            if (data.running && data.managed) {
                setServerDot('running',
                    `server running (pid ${data.pid}, port ${data.port})`);
            } else if (data.running) {
                setServerDot('unmanaged',
                    `running (unmanaged, pid ${data.pid}) — click Restart to take ownership`);
            } else {
                setServerDot('stopped', 'server stopped');
            }
        } catch (err) {
            setServerDot('offline', 'manager offline');
        }
    }

    async function serverAction(action) {
        if ((action === 'stop' || action === 'restart') &&
                !confirm(`Really ${action} the web server?`)) {
            return;
        }
        try {
            const resp = await apiFetch(`${MANAGER_BASE}/server/${action}`,
                { method: 'POST' });
            const data = await resp.json();
            toast(data.detail || action, data.ok ? 'ok' : 'error');
            if (action === 'stop' && data.ok) {
                toast('Server stopped — this page is now stale; use Start to bring it back.');
            }
        } catch (err) {
            toast('manager offline: ' + err.message, 'error');
        }
        pollServerStatus();
    }

    // ------------------------------------------------------------- Tabs
    function activateTab(name) {
        els.consoleTabs.forEach((t) =>
            t.classList.toggle('active', t.dataset.tab === name));
        els.tabPanels.forEach((p) =>
            p.classList.toggle('active', p.dataset.tab === name));
        if (name === 'history') loadHistory();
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
        [els.agentModeExplore, els.agentModePlan, els.agentModeWrite, els.agentModeWriteNoTest].forEach((btn) => {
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

        // Per-model vision on/off (client-side pref, persisted per model)
        if (els.visionToggle) {
            els.visionToggle.addEventListener('change', () => {
                const prefs = loadLocalPrefs();
                prefs.visionOff = prefs.visionOff || {};
                if (els.visionToggle.checked) {
                    delete prefs.visionOff[state.activeModel];
                } else {
                    prefs.visionOff[state.activeModel] = true;
                }
                saveLocalPrefs(prefs);
                updateCapabilityControls();
            });
        }

        els.runBtn.addEventListener('click', runQuery);
        els.pauseBtn.addEventListener('click', () => setPaused(!state.isPaused));
        els.newSessionBtn.addEventListener('click', startNewSession);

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
            saveToFile('/api/save/response', {
                text: els.responseOutput.value,
                trace: collectTraceText(),
            }, 'Response'));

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

        // History
        els.refreshHistoryBtn.addEventListener('click', loadHistory);

        // Server controls
        if (els.serverStartBtn) {
            els.serverStartBtn.addEventListener('click', () => serverAction('start'));
            els.serverStopBtn.addEventListener('click', () => serverAction('stop'));
            els.serverRestartBtn.addEventListener('click', () => serverAction('restart'));
        }

        // API token entry (only present when the server requires a token)
        if (els.apiTokenInput) {
            els.apiTokenInput.value = AUTH.getToken();
            els.apiTokenInput.addEventListener('change', (e) => {
                AUTH.setToken(e.target.value);
                toast(e.target.value.trim()
                    ? 'API token saved — retry your action'
                    : 'API token cleared', 'ok');
            });
        }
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

        // Server status dot: check once now, then keep polling.
        pollServerStatus();
        setInterval(pollServerStatus, SERVER_STATUS_POLL_MS);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
