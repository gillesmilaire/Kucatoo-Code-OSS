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
    // When Clerk auth is enabled (static/js/clerk-auth.js) and the user is
    // signed in, the Clerk session JWT rides along as a Bearer header
    // (verified server-side in model_harness/web/auth_clerk.py).
    async function apiFetch(url, opts) {
        opts = opts || {};
        if (window.KucatooClerk && window.KucatooClerk.enabled) {
            try {
                if (await window.KucatooClerk.isSignedIn()) {
                    const clerkToken = await window.KucatooClerk.getToken();
                    if (clerkToken) {
                        opts = Object.assign({}, opts, {
                            headers: Object.assign(
                                {}, opts.headers,
                                { Authorization: 'Bearer ' + clerkToken }),
                        });
                    }
                }
            } catch (_) { /* Clerk hiccup — proceed without the JWT */ }
        }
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
        showTrace: false,      // agent mode: column 2 shows the trace instead of the prompt
        images: [],            // [{name, dataUrl}] attached to the next query
        isStreaming: false,
        speakEnabled: false,   // TTS toggle: speak finished responses aloud
        // Wake-word persona currently addressed ('bob'|'dick'|'jane'|'pat'),
        // null = neutral "computer" default. Persisted in local prefs.
        activePersona: null,
        alertBeep: true,       // beep on approvals/questions (+ finish/error cues)
        alertSpeech: true,     // spoken cue on approvals/questions (+ finish/error)
        voiceWakeArmed: false, // always-listening for "computer …" wake word
        voiceConfirm: null,    // pending spoken "are you sure?" {id, payload, timer}
        modelHidden: false,    // model column (col 1) hidden via voice command
        pendingPermission: null, // topmost unanswered approval card {card, answer}
        pendingQuestion: null,   // topmost unanswered choice question {card, choose}
        isPaused: false,
        pauseResolver: null,
        // Identifies the conversation to the backend (memory scoping). A new
        // id = a new session with clean context (see startNewSession).
        sessionId: (window.crypto && crypto.randomUUID)
            ? crypto.randomUUID() : String(Date.now()),
        loaderTimerId: null,
        sitesLoaderTimerId: null,  // Sites-panel spinner interval
        loaderStartedAt: 0,
        abortController: null,
        tools: [],             // [{name, description, requires_confirmation, ...}]
        enabledTools: new Set(), // selected tool names for agent runs
        toolExamples: {},      // tool name -> {args, note} from Tools-Examples/
        toolExamplesOn: false, // Examples toggle: click a tool name to fill the runner
        skillExamples: {},     // skill id -> {args, note} from examples/skills/
        skillExamplesOn: false, // Examples toggle: click a skill name to fill the runner
        skills: [],            // [{id, name, description, ...}]
        contextFiles: [],      // [workspace-relative paths] attached to the next query
        // Prompt tokens of the last finished query — the "context used"
        // figure shown against the active model's window (null = none yet).
        lastPromptTokens: null,
        workspaces: [],        // [{name, path, active, stats}]
        activeWorkspace: null, // name of the active workspace
        wsMode: 'workspaces',  // 'workspaces' | 'projects'
        projects: [],          // Kucatoo-Sites projects [{name, path, active, ...}]
        instances: [],         // Customer's fly VMs [{name, tier, url, custom_domain, health, status}]
        isOperator: false,     // true when authenticated as owner/API-token (not Clerk customer)
        // Pre-flight suggestion state: the pending suggestion awaiting a
        // user decision ("Switch & run" / "Run as-is" / "Dismiss"), and the
        // session-level opt-out.
        preflightPending: null,
        preflightIgnore: false,
        // Direct-mode mid-run injection (Phase 4, 2026-09-03): instructions
        // queued while a direct completion streams. When the run finishes
        // (or is stopped), they run as an automatic follow-up turn in the
        // same session.
        pendingDirectInject: [],
        // The prompt text of the running query — "Inject & continue" only
        // queues the box content when the user typed something NEW.
        lastSentPrompt: '',
        // Usage tab: show zero-query projects in the projects table.
        showEmptyProjects: false,
        activeConsoleTab: 'tools', // currently selected console tab
        // Files tab browser state
        filesPath: '',         // current directory (workspace-relative)
        filesEntries: [],      // [{name, type, size, mtime}]
        filesSelected: new Set(), // selected entry names in filesPath
        currentFile: null,     // {path, kind} open in the viewer
        // File picker dialog state
        pickerPath: '',
        pickerSelected: new Set(),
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
        speakBtn:       $('speakBtn'),
        alertBeepBtn:   $('alertBeepBtn'),
        alertSpeechBtn: $('alertSpeechBtn'),
        thinkingBlock:    $('thinkingBlock'),
        thinkingHeader:   $('thinkingHeader'),
        thinkingIndicator:$('thinkingIndicator'),
        thinkingBody:     $('thinkingBody'),
        runBtn:         $('runQueryBtn'),
        tightenPromptBtn: $('tightenPromptBtn'),
        tightenReview:  $('tightenReview'),
        tightenText:    $('tightenText'),
        tightenQuestions: $('tightenQuestions'),
        tightenApplyBtn: $('tightenApplyBtn'),
        tightenDismissBtn: $('tightenDismissBtn'),
        preflightBanner: $('preflightBanner'),
        preflightTitle: $('preflightTitle'),
        preflightLines: $('preflightLines'),
        preflightSwitchBtn: $('preflightSwitchBtn'),
        preflightAsIsBtn: $('preflightAsIsBtn'),
        preflightDismissBtn: $('preflightDismissBtn'),
        preflightIgnoreCb: $('preflightIgnoreCb'),
        stopQueryBtn: $('stopQueryBtn'),
        restartQueryBtn: $('restartQueryBtn'),
        pauseBtn:       $('pauseQueryBtn'),
        newSessionBtn:  $('newSessionBtn'),
        copyPromptBtn:  $('copyPromptBtn'),
        copyRespBtn:    $('copyResponseBtn'),
        savePromptBtn:  $('savePromptBtn'),
        saveRespBtn:    $('saveResponseBtn'),
        feedbackUpBtn:   $('feedbackUpBtn'),
        feedbackDownBtn: $('feedbackDownBtn'),
        promptSaveDirLink:   $('promptSaveDirLink'),
        responseSaveDirLink: $('responseSaveDirLink'),
        loaderOverlay:  $('loaderOverlay'),
        loaderTimer:    $('loaderTimer'),
        footerTokens:   $('footerTokens'),
        footerElapsed:  $('footerElapsed'),
        footerStatus:   $('footerStatus'),
        footerContext:  $('footerContext'),
        reviewBadge:    $('reviewBadge'),
        toastContainer: $('toastContainer'),
        // Mode toggle
        modeDirect:     $('modeDirect'),
        modeAgent:      $('modeAgent'),
        // Voice chat (STS) — compact control in the workspace bar header
        voiceStatusDot:   $('voiceStatusDot'),
        voiceConnectBtn:  $('voiceConnectBtn'),
        voiceChatModel:   $('voiceChatModel'),
        voiceChatSrcLang: $('voiceChatSrcLang'),
        voiceChatTgtLang: $('voiceChatTgtLang'),
        voiceLangArrow:   $('voiceLangArrow'),
        voiceChatFilter:  $('voiceChatFilter'),
        voiceChatVoice:   $('voiceChatVoice'),
        voiceChatVerbosity: $('voiceChatVerbosity'),
        voiceTimer:       $('voiceTimer'),
        voiceCost:        $('voiceCost'),
        // Agent trace
        promptCol:      $('promptCol'),
        promptTraceToggleBtn: $('promptTraceToggleBtn'),
        agentTrace:     $('agentTrace'),
        agentTraceBody: $('agentTraceBody'),
        agentTypeSelect:$('agentTypeSelect'),
        maxStepsInput:  $('maxStepsInput'),
        maxTimeInput:   $('maxTimeInput'),
        clearTraceBtn:  $('clearTraceBtn'),
        saveTraceBtn:   $('saveTraceBtn'),
        analyzeTraceBtn:$('analyzeTraceBtn'),
        analyzeResponseBtn: $('analyzeResponseBtn'),
        analyzeSeriesBtn: $('analyzeSeriesBtn'),
        tracePanelTitle: $('tracePanelTitle'),
        includeTraceWrap: $('includeTraceWrap'),
        includeTraceChk: $('includeTraceChk'),        // Trace analysis side panel
        traceAnalysisPanel: $('traceAnalysisPanel'),
        tracePanelBody: $('tracePanelBody'),
        traceQuestionInput: $('traceQuestionInput'),
        traceQuestionSendBtn: $('traceQuestionSendBtn'),
        closeTracePanelBtn: $('closeTracePanelBtn'),
        traceModelSelect: $('traceModelSelect'),
        copyTraceAnalysisBtn: $('copyTraceAnalysisBtn'),
        saveTraceAnalysisBtn: $('saveTraceAnalysisBtn'),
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
        // Dictation (assisted speech-to-text)
        dictateBtn:     $('dictateBtn'),
        dictateRecDot:  $('dictateRecDot'),
        dictationPanel: $('dictationPanel'),
        dictationRaw:   $('dictationRaw'),
        dictationDraft: $('dictationDraft'),
        dictationUseBtn:$('dictationUseBtn'),
        dictationClearBtn: $('dictationClearBtn'),
        dictationHint:  $('dictationHint'),
        // Phrase review (draft split into keep/remove phrases)
        phraseReviewBox: $('phraseReviewBox'),
        phraseReviewList: $('phraseReviewList'),
        phraseApplyBtn: $('phraseApplyBtn'),
        phraseCancelBtn: $('phraseCancelBtn'),
        // Voice commands (wake chip + cheat sheet + status line)
        voiceWakeChip:  $('voiceWakeChip'),
        voiceWakeLabel: $('voiceWakeLabel'),
        voiceHelpBtn:   $('voiceHelpBtn'),
        voiceCheatSheet: $('voiceCheatSheet'),
        voiceStatusLine: $('voiceStatusLine'),
        voiceStatusState: $('voiceStatusState'),
        voiceStatusHeard: $('voiceStatusHeard'),
        // Voice commands column (between model selector and prompt)
        voiceCol:       $('voiceCol'),
        voiceColState:  $('voiceColState'),
        voiceColStatusState: $('voiceColStatusState'),
        voiceColStatusHeard: $('voiceColStatusHeard'),
        voiceColSheet:  $('voiceColSheet'),
        voiceCheatSheetBody: $('voiceCheatSheetBody'),
        // Permission / question interaction area
        interactionArea: $('interactionArea'),
        injectBar:      $('injectBar'),
        injectInput:    $('injectInput'),
        injectBtn:      $('injectBtn'),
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
        toolsPanel:     $('toolsPanel'),
        toolExamplesToggle: $('toolExamplesToggle'),
        resetToolExamplesBtn: $('resetToolExamplesBtn'),
        toolExamplesBar: $('toolExamplesBar'),
        toolRunner:     $('toolRunner'),
        toolRunCol:     $('toolRunCol'),
        toolRunBody:    $('toolRunBody'),
        // Sites
        sitesRefreshBtn: $('sitesRefreshBtn'),
        sitesBackupBtn: $('sitesBackupBtn'),
        sitesList:      $('sitesList'),
        sitesOutput:    $('sitesOutput'),
        // Fly.io client VMs (inside the Sites panel)
        flyRefreshBtn:  $('flyRefreshBtn'),
        flyProvisionBtn: $('flyProvisionBtn'),
        flyAppsList:    $('flyAppsList'),
        flyStatus:      $('flyStatus'),
        // My instances (customer-facing multi-instance console)
        instancesSearch:    $('instancesSearch'),
        instancesTierFilter: $('instancesTierFilter'),
        instancesCreateBtn:  $('instancesCreateBtn'),
        instancesManageBtn:  $('instancesManageBtn'),
        instancesBody:    $('instancesBody'),
        instancesEmpty:   $('instancesEmpty'),
        // Auth / guests
        roleBadge:      $('roleBadge'),
        operatorBadge:  $('operatorBadge'),
        quotaBadge:     $('quotaBadge'),
        guestsCard:     $('guestsCard'),
        guestLabelInput: $('guestLabelInput'),
        guestDaysInput: $('guestDaysInput'),
        guestQueriesInput: $('guestQueriesInput'),
        guestTokensInput: $('guestTokensInput'),
        guestCreateBtn: $('guestCreateBtn'),
        guestsList:     $('guestsList'),
        sitesLoaderOverlay: $('sitesLoaderOverlay'),
        sitesLoaderTimer: $('sitesLoaderTimer'),
        // Memory
        memoryQueryInput: $('memoryQueryInput'),
        recallBtn:      $('recallBtn'),
        memoryStoreInput:$('memoryStoreInput'),
        rememberBtn:    $('rememberBtn'),
        memoryResults:  $('memoryResults'),
        memoryDegraded: $('memoryDegraded'),
        // History
        historyList:    $('historyList'),
        refreshHistoryBtn: $('refreshHistoryBtn'),
        // Usage
        usageSummary:   $('usageSummary'),
        usageBreakdown: $('usageBreakdown'),
        usageProjects:  $('usageProjects'),
        usageList:      $('usageList'),
        refreshUsageBtn: $('refreshUsageBtn'),
        usageExportBtn: $('usageExportBtn'),
        usageLoadMoreBtn: $('usageLoadMoreBtn'),
        // Audio (provider TTS/STT)
        audioTtsProvider: $('audioTtsProvider'),
        audioTtsModel:    $('audioTtsModel'),
        audioTtsVoice:    $('audioTtsVoice'),
        audioTtsTestText: $('audioTtsTestText'),
        audioTtsTestBtn:  $('audioTtsTestBtn'),
        audioTtsEstimate: $('audioTtsEstimate'),
        audioPlayer:      $('audioPlayer'),
        audioPlaybackRow: $('audioPlaybackRow'),
        audioPlayBtn:     $('audioPlayBtn'),
        audioSeek:        $('audioSeek'),
        audioTime:        $('audioTime'),
        audioSpeed:       $('audioSpeed'),
        audioDownloadBtn: $('audioDownloadBtn'),
        audioRecordBtn:   $('audioRecordBtn'),
        audioRecordTime:  $('audioRecordTime'),
        audioRecordReview:$('audioRecordReview'),
        audioSpendRow:    $('audioSpendRow'),
        audioBudgetInput: $('audioBudgetInput'),
        audioSaveSettingsBtn: $('audioSaveSettingsBtn'),
        audioPricelist:   $('audioPricelist'),
        audioCloneProvider: $('audioCloneProvider'),
        audioCloneVoiceId: $('audioCloneVoiceId'),
        audioCloneFile:   $('audioCloneFile'),
        audioCloneBtn:    $('audioCloneBtn'),
        audioCloneStatus: $('audioCloneStatus'),
        audioClonedList:  $('audioClonedList'),
        // Skills
        skillList:      $('skillList'),
        skillDatalist:  $('skillDatalist'),
        skillIdInput:   $('skillIdInput'),
        skillParamsInput:$('skillParamsInput'),
        runSkillBtn:    $('runSkillBtn'),
        skillOutput:    $('skillOutput'),
        skillsPanel:    $('skillsPanel'),
        skillExamplesToggle: $('skillExamplesToggle'),
        resetSkillExamplesBtn: $('resetSkillExamplesBtn'),
        skillExamplesBar: $('skillExamplesBar'),
        skillRunner:    $('skillRunner'),
        skillRunCol:    $('skillRunCol'),
        skillRunBody:   $('skillRunBody'),
        skillLoaderOverlay: $('skillLoaderOverlay'),
        skillLoaderTimer: $('skillLoaderTimer'),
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
        // Workspaces
        workspaceSelect:  $('workspaceSelect'),
        workspaceNewBtn:  $('workspaceNewBtn'),
        workspaceSubdirBtn: $('workspaceSubdirBtn'),
        workspaceStatsBtn:$('workspaceStatsBtn'),
        workspaceTreeWrap: $('workspaceTreeWrap'),
        workspaceTreeBtn: $('workspaceTreeBtn'),
        workspaceTreePanel: $('workspaceTreePanel'),
        workspaceTreeLabel: $('workspaceTreeLabel'),
        workspaceStatsPanel: $('workspaceStatsPanel'),
        wsModeWorkspacesBtn: $('wsModeWorkspacesBtn'),
        wsModeProjectsBtn: $('wsModeProjectsBtn'),
        // Context files (drop zone + chips + picker dialog)
        promptDropZone:   $('promptDropZone'),
        dropHint:         $('dropHint'),
        attachFileBtn:    $('attachFileBtn'),
        contextChips:     $('contextChips'),
        filePickerDialog: $('filePickerDialog'),
        filePickerClose:  $('filePickerClose'),
        fpBreadcrumbs:    $('fpBreadcrumbs'),
        fpList:           $('fpList'),
        fpAttachBtn:      $('fpAttachBtn'),
        fpCancelBtn:      $('fpCancelBtn'),
        // Files tab
        filesUpBtn:       $('filesUpBtn'),
        filesRefreshBtn:  $('filesRefreshBtn'),
        filesNewFolderBtn:$('filesNewFolderBtn'),
        filesNewFileBtn:  $('filesNewFileBtn'),
        filesSelectAll:   $('filesSelectAll'),
        filesAddContextBtn: $('filesAddContextBtn'),
        filesZipBtn:      $('filesZipBtn'),
        filesBackupBtn:   $('filesBackupBtn'),
        filesDriveBackupBtn: $('filesDriveBackupBtn'),
        filesStatusBadge: $('filesStatusBadge'),
        filesRestoreBtn:  $('filesRestoreBtn'),
        filesDeleteBtn:   $('filesDeleteBtn'),
        filesGitignoreAddBtn:   $('filesGitignoreAddBtn'),
        filesGitignoreRemoveBtn:$('filesGitignoreRemoveBtn'),
        filesBreadcrumbs: $('filesBreadcrumbs'),
        filesList:        $('filesList'),
        filesViewerHead:  $('filesViewerHead'),
        fileEditor:       $('fileEditor'),
        fileImageView:    $('fileImageView'),
        fileSaveBtn:      $('fileSaveBtn'),
        // Restore dialog
        restoreDialog:    $('restoreDialog'),
        restoreTitle:     $('restoreTitle'),
        restoreClose:     $('restoreClose'),
        restoreList:      $('restoreList'),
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
        // Set the ROOT font size so every rem-based element scales — the
        // agent trace and the capability console (column 4) use rem and
        // previously ignored the body-level font-size change.
        document.documentElement.style.fontSize = state.fontSize + 'px';
        els.fontSizeValue.textContent = String(state.fontSize);
        // Above 18px, hand 15% of the prompt/response width to the model
        // column (1/3) and the capability console (2/3) so the wider type
        // has room — see .app-main.font-wide in style.css.
        const appMain = document.getElementById('appMain');
        if (appMain) appMain.classList.toggle('font-wide', state.fontSize > 18);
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
        // Agent trace lives in column 2; the Prompt/Trace toggle is
        // agent-mode only, and direct mode always shows the prompt.
        els.promptTraceToggleBtn.hidden = (mode !== 'agent');
        if (mode !== 'agent') setPromptTraceView(false);
        updateAgentModeAvailability();
        updateAutoApproveVisibility();
        const prefs = loadLocalPrefs();
        prefs.mode = mode;
        saveLocalPrefs(prefs);
    }

    // ------------------------------------------------------------- Agent mode
    const AGENT_MODES = ['explore', 'plan', 'write_test', 'write_no_test'];
    const AGENT_MODE_LABELS = { explore: 'explore', plan: 'plan', write_test: 'write & test', write_no_test: 'write (no test)' };

    // Column 2 switches between the prompt editor and the agent trace via
    // the `show-trace` class on the column section. Default during a run:
    // Trace; the user can flip back to the prompt anytime.
    function setPromptTraceView(showTrace) {
        state.showTrace = showTrace;
        els.promptCol.classList.toggle('show-trace', showTrace);
        if (els.promptTraceToggleBtn) {
            els.promptTraceToggleBtn.textContent = showTrace ? 'Prompt' : 'Trace';
            els.promptTraceToggleBtn.title = showTrace
                ? 'Show the prompt editor' : 'Show the agent trace';
        }
    }

    function setAgentMode(m) {
        if (AGENT_MODES.indexOf(m) === -1) m = 'explore';
        // Self-workspace moat (2026-09-03): locked modes are disabled for
        // non-operators when the app's own source is the workspace — say WHY
        // instead of failing silently. The operator is exempt.
        if (state.selfReflection && !state.isOperator && m !== 'explore') {
            toast('This workspace is the application\'s own source code, '
                + 'which is read-protected — agent runs are locked to explore. '
                + 'Ask the operator, or switch the project in the header.', 'error');
            return;
        }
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
        // Self-workspace moat (2026-09-03): non-operators are locked to
        // explore when the app's own source is the active project; the
        // operator is exempt (full self-maintenance).
        const direct = state.mode !== 'agent';
        const selfLock = !!state.selfReflection && !state.isOperator;
        [els.agentModeExplore, els.agentModePlan, els.agentModeWrite, els.agentModeWriteNoTest].forEach((btn) => {
            if (!btn) return;
            const isExplore = btn.dataset.agentMode === 'explore';
            // Self-locked modes use aria-disabled (not the disabled
            // attribute) so the click still fires and the reminder
            // toast in setAgentMode can explain the lock; direct mode
            // keeps the hard disable (the whole group is inactive).
            btn.disabled = direct;
            if (selfLock && !isExplore && !direct) {
                btn.setAttribute('aria-disabled', 'true');
            } else {
                btn.removeAttribute('aria-disabled');
            }
            btn.title = direct ? 'modes apply to Agent runs'
                : (selfLock && !isExplore)
                    ? 'Read-only while the active project is Kucatoo-Code itself'
                    : '';
        });
        if (els.agentModeGroup) {
            els.agentModeGroup.classList.toggle('disabled', direct);
            els.agentModeGroup.title = direct ? 'modes apply to Agent runs'
                : selfLock
                    ? 'Self-reflection: querying the app\'s own codebase is read-only (explore only)'
                    : '';
        }
    }

    function updateAutoApproveVisibility() {
        if (!els.autoApproveLabel) return;
        // Show in every agent mode: write modes have full writes, and
        // EXPLORE/PLAN allow scoped writes to docs/explore & docs/plan.
        // Without the checkbox those scoped writes hit the confirmation
        // gate and block unattended runs.
        els.autoApproveLabel.hidden = !(state.mode === 'agent');
    }

    // ------------------------------------------------------------- Models
    // Hosted trial users (TRIAL_LIMITS_ENABLED on the server, no active
    // subscription) may only run the shared-key trial model; the rest of
    // the list stays visible but disabled with a hint.
    const TRIAL_MODEL_ID = 'deepseek-v4-flash';

    function trialModelLocked(id) {
        return !!state.trial && id !== TRIAL_MODEL_ID;
    }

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

            if (trialModelLocked(id)) {
                item.classList.add('model-disabled');
                item.style.opacity = '0.5';
                item.style.cursor = 'default';
                item.title = 'Add your own provider keys for other models';
            } else {
                item.addEventListener('click', () => selectModel(id));
                item.addEventListener('keydown', (ev) => {
                    if (ev.key === 'Enter' || ev.key === ' ') {
                        ev.preventDefault();
                        selectModel(id);
                    }
                });
            }

            fragment.appendChild(item);
        });
        els.modelList.innerHTML = '';
        els.modelList.appendChild(fragment);
    }

    function selectModel(id) {
        if (!state.models[id]) return;
        if (trialModelLocked(id)) return;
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
        updateFooterContext();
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
            // Preset default: Kimi K2.7 models ship thinking ON (the Kimi
            // Code API then mandates temperature 1.0; unchecking sends 0.6).
            if (cfg.supports_thinking_toggle === true && cfg.thinking_default === true) {
                els.thinkingToggle.checked = true;
            }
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

    // ------------------------------------------------------------- Context files
    // Workspace-relative file paths attached to the next query; the server
    // reads them and injects their contents into the system prompt. Mirrors
    // the image-attach flow: chips next to the image thumbs, cleared after
    // send. Files dropped from the OS are uploaded into the workspace first.
    const MAX_CONTEXT_FILES = 20;

    function addContextFile(path) {
        if (!path) return;
        if (state.contextFiles.indexOf(path) !== -1) return;
        if (state.contextFiles.length >= MAX_CONTEXT_FILES) {
            toast('At most ' + MAX_CONTEXT_FILES + ' context files per query', 'error');
            return;
        }
        state.contextFiles.push(path);
        renderContextChips();
    }

    function renderContextChips() {
        const strip = els.contextChips;
        if (!strip) return;
        strip.innerHTML = '';
        strip.hidden = state.contextFiles.length === 0;
        state.contextFiles.forEach((path, idx) => {
            const chip = document.createElement('span');
            chip.className = 'context-chip';
            chip.title = path;
            const name = document.createElement('span');
            name.className = 'context-chip-name';
            name.textContent = path;
            const remove = document.createElement('button');
            remove.type = 'button';
            remove.className = 'context-chip-remove';
            remove.textContent = '×';
            remove.title = 'Remove ' + path;
            remove.addEventListener('click', () => {
                state.contextFiles.splice(idx, 1);
                renderContextChips();
            });
            chip.appendChild(name);
            chip.appendChild(remove);
            strip.appendChild(chip);
        });
    }

    function clearContextFiles() {
        state.contextFiles = [];
        renderContextChips();
    }

    // OS drag-and-drop onto the prompt area: upload the files into the
    // active workspace, then attach the returned workspace-relative paths.
    async function uploadDroppedFiles(fileList) {
        const files = Array.from(fileList || []);
        if (!files.length) return;
        const form = new FormData();
        files.forEach((f) => form.append('files', f, f.name));
        try {
            const resp = await apiFetch('/api/files/upload', {
                method: 'POST',
                body: form,  // no Content-Type header: browser sets multipart boundary
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            (data.paths || []).forEach(addContextFile);
            if (data.paths && data.paths.length) {
                toast('Attached ' + data.paths.length + ' file(s) as context', 'ok');
            }
        } catch (err) {
            toast('Upload failed: ' + err.message, 'error');
        }
    }

    function bindDropZone() {
        const zone = els.promptDropZone;
        if (!zone) return;
        let dragDepth = 0;
        zone.addEventListener('dragenter', (e) => {
            e.preventDefault();
            dragDepth++;
            zone.classList.add('drag-over');
            if (els.dropHint) els.dropHint.hidden = false;
        });
        zone.addEventListener('dragover', (e) => { e.preventDefault(); });
        zone.addEventListener('dragleave', (e) => {
            e.preventDefault();
            dragDepth = Math.max(0, dragDepth - 1);
            if (dragDepth === 0) {
                zone.classList.remove('drag-over');
                if (els.dropHint) els.dropHint.hidden = true;
            }
        });
        zone.addEventListener('drop', (e) => {
            e.preventDefault();
            dragDepth = 0;
            zone.classList.remove('drag-over');
            if (els.dropHint) els.dropHint.hidden = true;
            if (e.dataTransfer && e.dataTransfer.files &&
                e.dataTransfer.files.length) {
                uploadDroppedFiles(e.dataTransfer.files);
            }
        });
    }

    // ------------------------------------------------------------- File picker dialog
    // Browse the active workspace and multi-select files to attach as context.
    function openFilePicker() {
        state.pickerSelected = new Set();
        els.filePickerDialog.hidden = false;
        loadPickerDir('');
    }

    function closeFilePicker() {
        els.filePickerDialog.hidden = true;
    }

    async function loadPickerDir(path) {
        state.pickerPath = path;
        els.fpList.innerHTML = '<div class="model-meta">loading…</div>';
        renderBreadcrumbs(els.fpBreadcrumbs, path, loadPickerDir);
        try {
            const resp = await apiFetch('/api/files/list?path=' + encodeURIComponent(path));
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            renderPickerList(data.entries || []);
        } catch (err) {
            els.fpList.innerHTML = '<div class="model-meta">error: ' +
                escapeHtml(err.message) + '</div>';
        }
    }

    function renderPickerList(entries) {
        els.fpList.innerHTML = '';
        if (!entries.length) {
            els.fpList.innerHTML = '<div class="model-meta">(empty directory)</div>';
            return;
        }
        const fragment = document.createDocumentFragment();
        entries.forEach((entry) => {
            const rel = state.pickerPath
                ? state.pickerPath + '/' + entry.name
                : entry.name;
            const row = document.createElement('div');
            row.className = 'files-row files-' + entry.type;
            if (entry.type === 'dir') {
                row.innerHTML = '<span class="files-name">&#128193; ' +
                    escapeHtml(entry.name) + '/</span>';
                row.title = 'Open folder';
                row.addEventListener('click', () => loadPickerDir(rel));
            } else {
                const cb = document.createElement('input');
                cb.type = 'checkbox';
                cb.checked = state.pickerSelected.has(rel);
                cb.addEventListener('change', () => {
                    if (cb.checked) state.pickerSelected.add(rel);
                    else state.pickerSelected.delete(rel);
                });
                const name = document.createElement('span');
                name.className = 'files-name';
                name.textContent = entry.name;
                row.appendChild(cb);
                row.appendChild(name);
            }
            fragment.appendChild(row);
        });
        els.fpList.appendChild(fragment);
    }

    function attachPickedFiles() {
        const paths = Array.from(state.pickerSelected);
        paths.forEach(addContextFile);
        if (paths.length) toast('Attached ' + paths.length + ' file(s) as context', 'ok');
        closeFilePicker();
    }

    // ------------------------------------------------------------- Workspaces
    async function loadWorkspaces() {
        try {
            const resp = await apiFetch('/api/workspaces');
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            state.workspaces = data.workspaces || [];
            // The active workspace may be a subdirectory that isn't in the
            // top-level list — append it so the select can display it.
            const activeName = data.active_name || null;
            let active = state.workspaces.find((w) => w.active);
            if (activeName && !active) {
                active = { name: activeName, path: data.active_path, active: true };
                state.workspaces.push(active);
            }
            state.activeWorkspace = active ? active.name : null;
            renderCurrentSelect();
            refreshWorkspaceStats();
        } catch (err) {
            console.error('Failed to load workspaces:', err);
        }
    }

    function renderWorkspaceSelect() {
        const sel = els.workspaceSelect;
        if (!sel) return;
        sel.innerHTML = state.workspaces.map((w) =>
            '<option value="' + escapeHtml(w.name) + '"' +
            (w.active ? ' selected' : '') + '>' +
            escapeHtml(w.name) + '</option>').join('');
        syncWorkspaceTreeLabel();
    }

    function renderCurrentSelect() {
        // Mode-aware: Projects mode renders the merged dropdown (native
        // root folders + registered Kucatoo-Sites entries); Workspaces
        // mode renders the flat workspace list.
        if (state.wsMode === 'projects') renderProjectSelect();
        else renderWorkspaceSelect();
    }

    async function activateWorkspace(path, name) {
        try {
            const resp = await apiFetch('/api/workspaces/activate', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: path }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            // Subdirectory workspaces aren't in the top-level list — add the
            // entry so the select can show it as the current scope.
            if (name && !state.workspaces.some((w) => w.name === name)) {
                state.workspaces.push({ name: name, path: path, active: false });
            }
            state.activeWorkspace = name;
            state.workspaces.forEach((w) => { w.active = (w.name === name); });
            state.projects.forEach((p) => { p.active = false; });
            renderCurrentSelect();
            // Follow the newly active project in the Usage tab.
            usageState.workspace = null;
            // New workspace context: reset the file browser and clear
            // attachments that point into the old workspace.
            state.filesPath = '';
            state.filesSelected = new Set();
            state.currentFile = null;
            clearContextFiles();
            refreshWorkspaceStats();
            if (state.activeConsoleTab === 'usage') refreshUsage();
            refreshFilesPanel();
            toast('Workspace switched to ' + name, 'ok');
        } catch (err) {
            toast('Switch failed: ' + err.message, 'error');
            renderCurrentSelect();  // snap the dropdown back to reality
        }
    }

    // -------------------------------------------------- Project roots (Kucatoo-Sites projects.json)
    // The Projects toggle scopes the whole app (queries + Files tab) to
    // one of the project directories registered by Kucatoo-Sites, instead
    // of a workspace under the workspaces root.
    function setWsMode(mode) {
        state.wsMode = mode === 'projects' ? 'projects' : 'workspaces';
        try { localStorage.setItem('kucatoo_ws_mode', state.wsMode); } catch (e) {}
        const projects = state.wsMode === 'projects';
        els.wsModeWorkspacesBtn.classList.toggle('active', !projects);
        els.wsModeProjectsBtn.classList.toggle('active', projects);
        els.workspaceSelect.hidden = !projects;
        if (els.workspaceTreeWrap) els.workspaceTreeWrap.hidden = projects;
        // The New button stays visible in BOTH modes (2026-09-05), with a
        // mode-appropriate label: projects and workspaces are separate lists.
        els.workspaceSubdirBtn.hidden = projects;
        els.workspaceNewBtn.textContent = projects ? 'New project' : 'New';
        els.workspaceNewBtn.title = projects
            ? 'Create a new project under the projects root'
            : 'Create a new workspace under the workspace root';
        if (projects) loadProjects().then(syncFilesToWsMode);
        else loadWorkspaces().then(syncFilesToWsMode);
    }

    // After a mode toggle, make the app scope (and the Files tab) follow
    // the selected entry. The server has a single active root: if nothing
    // in the chosen mode is active (e.g. a project is active and the user
    // clicks Workspaces), the dropdown would show a stale selection and
    // the Files list would never change — so activate the selected entry.
    function syncFilesToWsMode() {
        if (state.wsMode === 'projects') {
            if (state.projects.some((p) => p.active)) {
                refreshFilesPanel();
                return;
            }
            const p = state.projects.find(
                (x) => x.path === els.workspaceSelect.value) || state.projects[0];
            if (p) activateProject(p.path, p.name);
        } else {
            if (state.workspaces.some((w) => w.active)) {
                refreshFilesPanel();
                return;
            }
            const w = state.workspaces.find(
                (x) => x.name === els.workspaceSelect.value) || state.workspaces[0];
            if (w) activateWorkspace(w.path, w.name);
        }
    }

    async function loadProjects() {
        try {
            const resp = await apiFetch('/api/projects');
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            state.projects = data.projects || [];
            renderProjectSelect();
        } catch (err) {
            console.error('Failed to load projects:', err);
        }
    }

    function renderProjectSelect() {
        const sel = els.workspaceSelect;
        sel.innerHTML = '';
        if (!state.projects.length) {
            const opt = document.createElement('option');
            opt.value = '';
            opt.textContent = '(no projects yet — click New project)';
            sel.appendChild(opt);
            return;
        }
        // Native projects (folders under the projects root) and registered
        // Kucatoo-Sites roots both come from /api/projects; registered ones
        // are tagged so the two kinds are easy to tell apart.
        state.projects.forEach((p) => {
            const opt = document.createElement('option');
            opt.value = p.path;
            opt.textContent = p.name +
                (p.registered
                    ? (p.category ? ' — ' + p.category : '') +
                      (p.exists ? '' : ' (missing)') +
                      (p.self ? (state.isOperator ? ' (this app)' : ' (this app — read-protected)') : '') +
                      ' (registered)'
                    : '');
            opt.selected = !!p.active;
            opt.disabled = !p.exists;
            sel.appendChild(opt);
        });
        // Self-workspace moat (role-gated, 2026-09-03): when the app's own
        // source tree is the active project, only the operator may run in
        // any mode; everyone else is locked to explore client-side AND
        // denied server-side (403) on any run. The operator's own
        // self-maintenance is unchanged.
        state.selfReflection = state.projects.some((p) => p.self && p.active);
        if (state.selfReflection && !state.isOperator && state.agentMode !== 'explore') {
            setAgentMode('explore');
        }
        updateAgentModeAvailability();
        syncWorkspaceTreeLabel();
    }

    async function activateProject(path, name) {
        try {
            const resp = await apiFetch('/api/projects/activate', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: path }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            state.projects.forEach((p) => { p.active = (p.path === path); });
            state.workspaces.forEach((w) => { w.active = false; });
            renderProjectSelect();
            // Same post-switch reset as activateWorkspace: new root, so
            // drop the file browser state and old-workspace attachments.
            usageState.workspace = null;
            state.filesPath = '';
            state.filesSelected = new Set();
            state.currentFile = null;
            clearContextFiles();
            refreshWorkspaceStats();
            if (state.activeConsoleTab === 'usage') refreshUsage();
            refreshFilesPanel();
            toast('Project root set to ' + name +
                  (state.selfReflection
                      ? (state.isOperator ? '' : ' — read-protected (non-operator)')
                      : ''), 'ok');
        } catch (err) {
            toast('Switch failed: ' + err.message, 'error');
            renderProjectSelect();  // snap the dropdown back to reality
        }
    }

    async function createWorkspace() {
        const name = window.prompt('New workspace name:');
        if (!name || !name.trim()) return;
        try {
            const resp = await apiFetch('/api/workspaces/create', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: name.trim() }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            await loadWorkspaces();
            // Activate the freshly created workspace.
            const ws = state.workspaces.find((w) => w.name === name.trim());
            if (ws) await activateWorkspace(ws.path, ws.name);
            toast('Workspace "' + name.trim() + '" created', 'ok');
        } catch (err) {
            toast('Create failed: ' + err.message, 'error');
        }
    }

    async function createProject() {
        // A new project is a folder under the projects root (PROJECTS_ROOT),
        // listed in the Projects dropdown — a separate list from workspaces.
        const name = window.prompt('New project name:');
        if (!name || !name.trim()) return;
        try {
            const resp = await apiFetch('/api/projects/create', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: name.trim() }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            await loadProjects();
            const p = state.projects.find(
                (x) => x.name === name.trim() && !x.registered);
            if (p) await activateProject(p.path, p.name);
            toast('Project "' + name.trim() + '" created', 'ok');
        } catch (err) {
            toast('Create failed: ' + err.message, 'error');
        }
    }

    async function activateSubdir() {
        // Scope the workspace to a subdirectory of the current workspace (or
        // of the workspaces root). All agentic file writes are sandboxed to
        // the active workspace by the server-side resolve_path check, so
        // this narrows where agents may write.
        const baseName = state.activeWorkspace || '.';
        const sub = window.prompt(
            'Subdirectory to scope into (relative to "' + baseName + '").\n' +
            'Start with "/" for a path relative to the workspaces root:');
        if (sub === null) return;
        const raw = sub.trim();
        const clean = raw.replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
        if (!clean || clean === '.') return;
        if (clean.split('/').some((part) => part === '..' || part === '')) {
            toast('Invalid subdirectory path', 'error');
            return;
        }
        // The activate endpoint resolves relative paths against the
        // workspaces root, so the rel name doubles as the path.
        const relName = raw.startsWith('/') || baseName === '.'
            ? clean
            : baseName + '/' + clean;
        await activateWorkspace(relName, relName);
    }

    // ----------------------------------------------------- Workspace tree picker
    // Collapsible directory tree replacing the flat workspace dropdown;
    // the hidden #workspaceSelect is kept as a state mirror for older code.
    const wsTree = { data: null, expanded: new Set(['.']) };

    async function loadWorkspaceTree() {
        try {
            const resp = await apiFetch('/api/workspaces/tree?depth=4');
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            wsTree.data = data.tree || null;
            renderWorkspaceTree();
        } catch (err) {
            if (els.workspaceTreePanel) {
                els.workspaceTreePanel.innerHTML =
                    '<div class="usage-empty">tree unavailable: ' +
                    escapeHtml(err.message) + '</div>';
            }
        }
    }

    function renderWorkspaceTree() {
        const panel = els.workspaceTreePanel;
        if (!panel) return;
        panel.textContent = '';
        if (!wsTree.data) return;
        panel.appendChild(buildTreeNode(wsTree.data, 0));
    }

    function buildTreeNode(node, depth) {
        const frag = document.createDocumentFragment();
        const row = document.createElement('div');
        row.className = 'ws-tree-row' + (node.active ? ' active' : '');
        row.style.paddingLeft = (0.3 + depth * 0.9) + 'rem';

        const hasKids = (node.children || []).length > 0;
        const toggle = document.createElement('span');
        toggle.className = 'ws-tree-toggle';
        toggle.textContent = hasKids ? (wsTree.expanded.has(node.name) ? '▾' : '▸') : '';
        if (hasKids) {
            toggle.addEventListener('click', (e) => {
                e.stopPropagation();
                if (wsTree.expanded.has(node.name)) wsTree.expanded.delete(node.name);
                else wsTree.expanded.add(node.name);
                renderWorkspaceTree();
            });
        }
        row.appendChild(toggle);

        const label = document.createElement('span');
        label.className = 'ws-tree-name';
        label.textContent = (node.name === '.' ? 'root' : node.label) +
            (node.active ? ' ●' : '');
        label.title = node.name;
        row.appendChild(label);

        row.addEventListener('click', () => {
            if (!node.active) activateWorkspace(node.name, node.name);
            closeWorkspaceTree();
        });
        frag.appendChild(row);

        if (hasKids && wsTree.expanded.has(node.name)) {
            node.children.forEach((child) => {
                frag.appendChild(buildTreeNode(child, depth + 1));
            });
        }
        return frag;
    }

    function syncWorkspaceTreeLabel() {
        if (!els.workspaceTreeLabel) return;
        const name = state.activeWorkspace || '.';
        els.workspaceTreeLabel.textContent = name === '.' ? 'root' : name;
    }

    function openWorkspaceTree() {
        if (!els.workspaceTreePanel) return;
        els.workspaceTreePanel.hidden = false;
        loadWorkspaceTree();
    }

    function closeWorkspaceTree() {
        if (els.workspaceTreePanel) els.workspaceTreePanel.hidden = true;
    }

    function formatElapsed(sec) {
        sec = Math.round(sec || 0);
        if (sec < 60) return sec + 's';
        if (sec < 3600) return Math.floor(sec / 60) + 'm ' + (sec % 60) + 's';
        return Math.floor(sec / 3600) + 'h ' + Math.floor((sec % 3600) / 60) + 'm';
    }

    function formatTokens(n) {
        n = n || 0;
        if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
        if (n >= 1e3) return (n / 1e3).toFixed(1) + 'k';
        return String(n);
    }

    async function refreshWorkspaceStats() {
        const panel = els.workspaceStatsPanel;
        if (!panel) return;
        const wsName = state.activeWorkspace ||
            (els.workspaceSelect && els.workspaceSelect.value);
        if (!wsName) { panel.hidden = true; return; }
        try {
            const resp = await apiFetch('/api/workspaces/stats?workspace=' +
                encodeURIComponent(wsName));
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            renderWorkspaceStats(wsName, data);
        } catch (err) {
            panel.innerHTML = '<div class="model-meta">stats unavailable: ' +
                escapeHtml(err.message) + '</div>';
        }
    }

    function renderWorkspaceStats(name, s) {
        const panel = els.workspaceStatsPanel;
        const tok = s.tokens || {};
        let html =
            '<span class="ws-stat"><b>' + escapeHtml(name) + '</b></span>' +
            '<span class="ws-stat">queries: <b>' + (s.queries || 0) + '</b></span>' +
            '<span class="ws-stat">tokens: <b>' + formatTokens(tok.total) + '</b>' +
            ' (p=' + formatTokens(tok.prompt) +
            ' c=' + formatTokens(tok.completion) +
            ((tok.cached) ? ' cached=' + formatTokens(tok.cached) : '') + ')</span>' +
            '<span class="ws-stat">cost: <b>$' + Number(s.cost_usd || 0).toFixed(4) + '</b></span>' +
            '<span class="ws-stat">elapsed: <b>' + formatElapsed(s.elapsed_s) + '</b></span>';
        const byModel = s.by_model || {};
        const models = Object.keys(byModel);
        if (models.length) {
            html += '<span class="ws-stat ws-providers">' +
                models.map((m) => {
                    const d = byModel[m] || {};
                    const dt = d.tokens || {};
                    return escapeHtml(m) + ': ' + (d.queries || 0) + 'q / ' +
                        formatTokens((dt.prompt || 0) + (dt.completion || 0)) +
                        ' tok / $' + Number(d.cost_usd || 0).toFixed(4);
                }).join(' &middot; ') + '</span>';
        }
        panel.innerHTML = html;
    }

    // ------------------------------------------------------------- Usage tab
    // Per-workspace token/cost tracking, fed by /api/workspaces/usage.
    const USAGE_PAGE_SIZE = 50;
    // workspace: explicit project picked in the projects table; null = the
    // server's active workspace.
    const usageState = { offset: 0, total: 0, workspace: null };

    function activeWorkspaceName() {
        return state.activeWorkspace ||
            (els.workspaceSelect && els.workspaceSelect.value) || '';
    }

    function usageWorkspaceName() {
        return usageState.workspace || activeWorkspaceName();
    }

    async function loadUsageProjects() {
        if (!els.usageProjects) return;
        try {
            const resp = await apiFetch('/api/workspaces');
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            renderUsageProjects(data.workspaces || []);
        } catch (err) {
            els.usageProjects.innerHTML =
                '<div class="usage-empty">projects unavailable: ' +
                escapeHtml(err.message) + '</div>';
        }
    }

    function renderUsageProjects(workspaces) {
        // Per-project cost table — each subdirectory of the workspaces root
        // is a project. Sorted by cost desc so real projects float above
        // empty ones; the root (".") is pinned last as a catch-all bucket.
        // Projects with zero recorded queries are hidden by default (the
        // active one and root always stay visible); a toggle reveals them.
        const empties = workspaces.filter((w) =>
            w.name !== '.' && !w.active && !((w.stats || {}).queries));
        const visible = state.showEmptyProjects
            ? workspaces
            : workspaces.filter((w) => !empties.includes(w));
        const toggle = '<div class="usage-projects-toggle">' +
            '<a href="#" id="usageToggleEmpty">' +
            (state.showEmptyProjects ? 'hide' : 'show') +
            ' empty projects (' + empties.length + ')</a></div>';
        const rows = visible.slice().sort((a, b) => {
            if (a.name === '.') return 1;
            if (b.name === '.') return -1;
            return ((b.stats || {}).cost_usd || 0) - ((a.stats || {}).cost_usd || 0);
        }).map((ws) => {
            const s = ws.stats || {};
            const t = s.tokens || {};
            const viewing = usageState.workspace === ws.name ||
                (!usageState.workspace && ws.active);
            const label = ws.name === '.' ? 'root (catch-all)' : ws.name;
            return '<tr class="usage-project-row' + (viewing ? ' viewing' : '') +
                (ws.active ? ' active' : '') + '" data-ws="' + escapeHtml(ws.name) + '">' +
                '<td>' + escapeHtml(label) + (ws.active ? ' ●' : '') + '</td>' +
                '<td class="num">' + (s.queries || 0) + '</td>' +
                '<td class="num">' + formatTokens(t.total) + '</td>' +
                '<td class="num">$' + Number(s.cost_usd || 0).toFixed(4) + '</td>' +
                '<td>' + escapeHtml(s.last_activity || '') + '</td></tr>';
        });
        els.usageProjects.innerHTML = rows.length ?
            toggle +
            '<table class="usage-table"><thead><tr>' +
            '<th>Project</th><th class="num">Queries</th>' +
            '<th class="num">Tokens</th><th class="num">Cost</th>' +
            '<th>Last activity</th></tr></thead><tbody>' +
            rows.join('') + '</tbody></table>' : toggle;
        const toggleLink = document.getElementById('usageToggleEmpty');
        if (toggleLink) {
            toggleLink.addEventListener('click', (e) => {
                e.preventDefault();
                state.showEmptyProjects = !state.showEmptyProjects;
                saveLocalPrefs(Object.assign(loadLocalPrefs(), {
                    showEmptyProjects: state.showEmptyProjects,
                }));
                loadUsageProjects();
            });
        }
        els.usageProjects.querySelectorAll('.usage-project-row').forEach((tr) => {
            tr.addEventListener('click', () => {
                const ws = tr.getAttribute('data-ws');
                // Clicking the already-viewed active project clears the
                // override (back to "follow the active workspace").
                usageState.workspace =
                    (usageState.workspace === ws) ? null : ws;
                loadUsageProjects();
                loadUsage(true);
            });
        });
    }

    async function loadUsage(reset) {
        if (!els.usageList) return;
        const wsName = usageWorkspaceName();
        if (!wsName) {
            els.usageSummary.innerHTML = '';
            els.usageBreakdown.innerHTML = '';
            els.usageList.innerHTML =
                '<div class="usage-empty">No active workspace.</div>';
            if (els.usageLoadMoreBtn) els.usageLoadMoreBtn.hidden = true;
            return;
        }
        if (reset) usageState.offset = 0;
        try {
            const resp = await apiFetch('/api/workspaces/usage?workspace=' +
                encodeURIComponent(wsName) +
                '&limit=' + USAGE_PAGE_SIZE +
                '&offset=' + usageState.offset);
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            usageState.total = data.total || 0;
            usageState.offset += (data.records || []).length;
            renderUsageSummary(data.aggregate || {}, data.workspace);
            renderUsageBreakdown(data.aggregate || {});
            if (reset) els.usageList.textContent = '';
            appendUsageRecords(data.records || []);
            if (els.usageLoadMoreBtn) {
                els.usageLoadMoreBtn.hidden =
                    usageState.offset >= usageState.total;
            }
        } catch (err) {
            if (reset) {
                els.usageList.innerHTML =
                    '<div class="usage-empty">usage unavailable: ' +
                    escapeHtml(err.message) + '</div>';
            }
        }
    }

    function refreshUsage() {
        loadUsageProjects();
        loadUsage(true);
    }

    // Save the viewed workspace's full usage log as a TSV in docs/costs.
    async function exportUsageTsv() {
        const wsName = usageWorkspaceName();
        if (!wsName) {
            toast('No active workspace to export.', 'error');
            return;
        }
        try {
            const resp = await apiFetch('/api/workspaces/usage/export?workspace=' +
                encodeURIComponent(wsName));
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            toast('Saved ' + (data.rows || 0) + ' rows to docs\\costs\\' +
                (data.filename || ''), 'ok');
        } catch (err) {
            toast('Export failed: ' + err.message, 'error');
        }
    }

    function renderUsageSummary(agg, wsName) {
        const tok = agg.tokens || {};
        // The API echoes the workspace it aggregated; "." is the workspaces
        // root itself, not a named workspace — say so instead of showing a
        // bare dot.
        const display = (wsName || activeWorkspaceName() || '?');
        const label = display === '.' ? 'root (workspaces dir)' : display;
        els.usageSummary.innerHTML =
            '<span>workspace: <b>' + escapeHtml(label) + '</b></span>' +
            '<span>queries: <b>' + (agg.queries || 0) + '</b></span>' +
            '<span>tokens: <b>' + formatTokens(tok.total) + '</b>' +
            ' (p=' + formatTokens(tok.prompt) +
            ' c=' + formatTokens(tok.completion) +
            ((tok.cached) ? ' cached=' + formatTokens(tok.cached) : '') + ')</span>' +
            '<span>cost: <b>$' + Number(agg.cost_usd || 0).toFixed(4) + '</b></span>' +
            ((agg.audio && (agg.audio.cost_usd || 0) > 0) ?
                '<span title="Provider TTS/STT/STS spend (MiniMax / Qwen)">audio: <b>$' +
                Number(agg.audio.cost_usd).toFixed(4) + '</b>' +
                ' · ' + (agg.audio.calls || 0) + ' call' + ((agg.audio.calls === 1) ? '' : 's') +
                '</span>' : '') +
            ((agg.skilldag && agg.skilldag.injections) ?
                '<span title="SkillDAG context blocks injected into prompts and their approximate token cost (chars/4)">' +
                'skilldag: <b>' + agg.skilldag.injections + '</b> blocks' +
                ' · ~' + formatTokens(Math.round((agg.skilldag.chars || 0) / 4)) + ' tok</span>' : '');
    }

    function renderUsageBreakdown(agg) {
        const byProvider = agg.by_provider || {};
        const rows = [];
        Object.keys(byProvider).sort().forEach((p) => {
            const d = byProvider[p] || {};
            const t = d.tokens || {};
            rows.push('<tr><td>' + escapeHtml(p) + '</td><td></td>' +
                '<td class="num">' + (d.queries || 0) + '</td>' +
                '<td class="num">' + formatTokens(t.total) + '</td>' +
                '<td class="num">$' + Number(d.cost_usd || 0).toFixed(4) +
                '</td></tr>');
            // Only the models that actually ran on this provider.
            const models = d.by_model || {};
            Object.keys(models).sort().forEach((m) => {
                const md = models[m] || {};
                const mt = md.tokens || {};
                rows.push('<tr><td></td><td>' + escapeHtml(m) + '</td>' +
                    '<td class="num">' + (md.queries || 0) + '</td>' +
                    '<td class="num">' + formatTokens(mt.total) + '</td>' +
                    '<td class="num">$' + Number(md.cost_usd || 0).toFixed(4) +
                    '</td></tr>');
            });
        });
        els.usageBreakdown.innerHTML = rows.length ?
            '<table class="usage-table"><thead><tr>' +
            '<th>Provider</th><th>Model</th>' +
            '<th class="num">Queries</th><th class="num">Tokens</th>' +
            '<th class="num">Cost</th></tr></thead><tbody>' +
            rows.join('') + '</tbody></table>' : '';
    }

    function appendUsageRecords(records) {
        if (!records.length && !els.usageList.children.length) {
            els.usageList.innerHTML =
                '<div class="usage-empty">No queries recorded yet.</div>';
            return;
        }
        records.forEach((rec) => {
            const item = document.createElement('div');
            item.className = 'usage-item';
            const tok = rec.tokens || {};
            const head = document.createElement('div');
            head.className = 'usage-item-head';
            head.innerHTML =
                '<span>' + escapeHtml(rec.ts || '') + '</span>' +
                '<span><b>$' + Number(rec.cost_usd || 0).toFixed(4) + '</b></span>';
            const meta = document.createElement('div');
            meta.className = 'usage-item-meta';
            meta.innerHTML =
                '<span class="usage-mode">' + escapeHtml(rec.mode || '?') + '</span>' +
                ' ' + escapeHtml(rec.model || 'unknown') +
                ' · ' + formatTokens(tok.total) + ' tok' +
                ' · ' + formatElapsed(rec.elapsed_s);
            item.appendChild(head);
            item.appendChild(meta);
            item.addEventListener('click', () => toggleUsageDetail(item, rec));
            els.usageList.appendChild(item);
        });
    }

    function toggleUsageDetail(item, rec) {
        const existing = item.querySelector('.usage-detail');
        if (existing) { existing.remove(); return; }
        const detail = document.createElement('div');
        detail.className = 'usage-detail';
        const settings = [];
        if (rec.provider) settings.push('provider=' + rec.provider);
        if (rec.temperature != null) settings.push('temp=' + rec.temperature);
        if (rec.thinking != null) settings.push('thinking=' + rec.thinking);
        if (rec.reasoning_effort) {
            settings.push('effort=' + rec.reasoning_effort);
        }
        settings.push('elapsed=' + formatElapsed(rec.elapsed_s));
        detail.innerHTML =
            '<div class="usage-settings">' + escapeHtml(settings.join(' · ')) + '</div>' +
            '<div>Prompt:</div><pre>' + escapeHtml(rec.prompt || '(not recorded)') + '</pre>' +
            '<div>Response:</div><pre>' + escapeHtml(rec.response || '(not recorded)') + '</pre>';
        item.appendChild(detail);
    }

    // ------------------------------------------------------------- Files tab
    function joinRel(base, name) {
        return base ? base + '/' + name : name;
    }

    function parentRel(path) {
        if (!path) return '';
        const idx = path.lastIndexOf('/');
        return idx === -1 ? '' : path.slice(0, idx);
    }

    function renderBreadcrumbs(container, path, navigate) {
        container.innerHTML = '';
        const root = document.createElement('button');
        root.type = 'button';
        root.className = 'breadcrumb-btn';
        root.textContent = 'workspace';
        root.addEventListener('click', () => navigate(''));
        container.appendChild(root);
        if (!path) return;
        const parts = path.split('/');
        parts.forEach((part, i) => {
            container.appendChild(document.createTextNode(' / '));
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'breadcrumb-btn';
            btn.textContent = part;
            const rel = parts.slice(0, i + 1).join('/');
            btn.addEventListener('click', () => navigate(rel));
            container.appendChild(btn);
        });
    }

    async function loadFilesDir(path) {
        state.filesPath = path;
        state.filesSelected = new Set();
        clearFilesStatus();
        if (els.filesSelectAll) els.filesSelectAll.checked = false;
        els.filesList.innerHTML = '<div class="model-meta">loading…</div>';
        renderBreadcrumbs(els.filesBreadcrumbs, path, loadFilesDir);
        try {
            const resp = await apiFetch('/api/files/list?path=' + encodeURIComponent(path));
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            state.filesEntries = data.entries || [];
            renderFilesList();
        } catch (err) {
            els.filesList.innerHTML = '<div class="model-meta">error: ' +
                escapeHtml(err.message) + '</div>';
        }
    }

    function formatSize(bytes) {
        if (bytes == null) return '';
        if (bytes < 1024) return bytes + ' B';
        if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
        return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
    }

    function renderFilesList() {
        els.filesList.innerHTML = '';
        if (!state.filesEntries.length) {
            els.filesList.innerHTML = '<div class="model-meta">(empty directory)</div>';
            return;
        }
        const fragment = document.createDocumentFragment();
        state.filesEntries.forEach((entry) => {
            const row = document.createElement('div');
            row.className = 'files-row files-' + entry.type;

            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.checked = state.filesSelected.has(entry.name);
            cb.addEventListener('change', () => {
                if (cb.checked) state.filesSelected.add(entry.name);
                else state.filesSelected.delete(entry.name);
            });
            cb.addEventListener('click', (e) => e.stopPropagation());
            row.appendChild(cb);

            const name = document.createElement('span');
            name.className = 'files-name';
            name.textContent = entry.type === 'dir'
                ? entry.name + '/'
                : entry.name;
            row.appendChild(name);

            const size = document.createElement('span');
            size.className = 'files-meta';
            size.textContent = entry.type === 'dir' ? '' : formatSize(entry.size);
            row.appendChild(size);

            const modified = document.createElement('span');
            modified.className = 'files-meta files-date';
            modified.textContent = entry.modified
                ? entry.modified.slice(0, 16) : '';
            modified.title = entry.modified || '';
            row.appendChild(modified);

            row.addEventListener('click', () => {
                const rel = joinRel(state.filesPath, entry.name);
                if (entry.type === 'dir') loadFilesDir(rel);
                else openFile(rel);
            });
            fragment.appendChild(row);
        });
        els.filesList.appendChild(fragment);
    }

    function selectedFilePaths(filesOnly) {
        return Array.from(state.filesSelected)
            .map((name) => {
                const entry = state.filesEntries.find((e) => e.name === name);
                return { path: joinRel(state.filesPath, name), entry: entry };
            })
            .filter((x) => x.entry && (!filesOnly || x.entry.type === 'file'))
            .map((x) => x.path);
    }

    function resetFileViewer() {
        state.currentFile = null;
        els.filesViewerHead.textContent = 'No file selected';
        els.fileEditor.hidden = true;
        els.fileEditor.value = '';
        els.fileImageView.hidden = true;
        els.fileImageView.removeAttribute('src');
        els.fileSaveBtn.hidden = true;
    }

    async function openFile(rel) {
        els.filesViewerHead.textContent = rel + ' — loading…';
        els.fileEditor.hidden = true;
        els.fileImageView.hidden = true;
        els.fileSaveBtn.hidden = true;
        try {
            const resp = await apiFetch('/api/files/read?path=' + encodeURIComponent(rel));
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            state.currentFile = { path: rel, kind: data.kind };
            if (data.kind === 'image') {
                els.filesViewerHead.textContent = rel;
                els.fileImageView.src = AUTH.apiUrl('/api/files/image?path=' +
                    encodeURIComponent(rel));
                els.fileImageView.hidden = false;
            } else {
                els.filesViewerHead.textContent = rel;
                els.fileEditor.value = data.content || '';
                els.fileEditor.hidden = false;
                els.fileSaveBtn.hidden = false;
            }
        } catch (err) {
            els.filesViewerHead.textContent = rel + ' — error: ' + err.message;
        }
    }

    async function saveCurrentFile() {
        if (!state.currentFile || state.currentFile.kind !== 'text') return;
        try {
            const resp = await apiFetch('/api/files/write', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    path: state.currentFile.path,
                    content: els.fileEditor.value,
                }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            toast('Saved ' + state.currentFile.path, 'ok');
        } catch (err) {
            toast('Save failed: ' + err.message, 'error');
        }
    }

    // Persistent status badge in the Files toolbar — survives the toast,
    // so slow actions (backup/zip) leave a visible result. Cleared on the
    // next action or directory change.
    function filesStatus(message, kind, title) {
        if (!els.filesStatusBadge) return;
        els.filesStatusBadge.textContent = message;
        els.filesStatusBadge.className = 'badge badge-' + (kind || 'ok');
        els.filesStatusBadge.title = title || '';
        els.filesStatusBadge.hidden = false;
    }

    function clearFilesStatus() {
        if (els.filesStatusBadge) els.filesStatusBadge.hidden = true;
    }

    async function downloadSelectedZip() {
        const paths = selectedFilePaths(false);
        if (!paths.length) { toast('Select files or folders first', 'error'); return; }
        clearFilesStatus();
        showLoader();
        try {
            const resp = await apiFetch('/api/files/zip', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ paths: paths }),
            });
            if (!resp.ok) {
                const data = await resp.json().catch(() => ({}));
                throw new Error(data.error || ('HTTP ' + resp.status));
            }
            const blob = await resp.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'workspace-files.zip';
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 5000);
            filesStatus('Zip downloaded · ' + paths.length +
                        (paths.length === 1 ? ' entry' : ' entries'), 'ok');
        } catch (err) {
            toast('Zip failed: ' + err.message, 'error');
            filesStatus('Zip failed: ' + err.message, 'error');
        } finally {
            hideLoader();
        }
    }

    async function backupSelected() {
        const paths = selectedFilePaths(true);
        if (!paths.length) { toast('Select files first', 'error'); return; }
        clearFilesStatus();
        showLoader();
        try {
            const resp = await apiFetch('/api/files/backup', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ paths: paths }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            const n = (data.backed_up || []).length;
            toast('Backup created: ' + data.backup_id, 'ok');
            filesStatus('Backup ' + data.backup_id + ' · ' + n +
                        (n === 1 ? ' file' : ' files') + ' saved', 'ok',
                        'Stored under .kucatoo_backups/' + data.backup_id +
                        ' — use Restore to recover');
        } catch (err) {
            toast('Backup failed: ' + err.message, 'error');
            filesStatus('Backup failed: ' + err.message, 'error');
        } finally {
            hideLoader();
        }
    }

    async function driveBackupSelected() {
        const paths = selectedFilePaths(false);
        if (!paths.length) { toast('Select files or folders first', 'error'); return; }
        clearFilesStatus();
        showLoader();
        try {
            const resp = await apiFetch('/api/drive/backup', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ paths: paths }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) {
                if (data.error === 'not_connected') {
                    filesStatus('Drive not connected — connecting…', 'info');
                    window.location = '/api/drive/connect';
                    return;
                }
                throw new Error(data.error || ('HTTP ' + resp.status));
            }
            filesStatus('Drive backup · ' + data.name + ' (' + data.size + ' bytes)',
                        'ok',
                        'Uploaded to Google Drive folder "' + (data.folder || '') + '"' +
                        (data.web_view_link ? ' — ' + data.web_view_link : ''));
            toast('Drive backup uploaded: ' + data.name, 'ok');
            if (data.web_view_link) {
                try { window.open(data.web_view_link, '_blank', 'noopener'); }
                catch (_) { /* popup blocked — link is in the status hover */ }
            }
        } catch (err) {
            toast('Drive backup failed: ' + err.message, 'error');
            filesStatus('Drive backup failed: ' + err.message, 'error');
        } finally {
            hideLoader();
        }
    }

    async function deleteSelected() {
        const paths = selectedFilePaths(false);
        if (!paths.length) { toast('Select entries first', 'error'); return; }
        if (!window.confirm('Delete ' + paths.length + ' entr(ies)?\n' +
                paths.join('\n'))) return;
        try {
            const resp = await apiFetch('/api/files/delete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ paths: paths }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            toast('Deleted ' + paths.length + ' entr(ies)', 'ok');
            if (state.currentFile &&
                paths.indexOf(state.currentFile.path) !== -1) {
                resetFileViewer();
            }
            loadFilesDir(state.filesPath);
        } catch (err) {
            toast('Delete failed: ' + err.message, 'error');
        }
    }

    async function mkdirHere() {
        const name = window.prompt('New folder name (relative to ' +
            (state.filesPath || 'workspace root') + '):');
        if (!name || !name.trim()) return;
        try {
            const resp = await apiFetch('/api/files/mkdir', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: joinRel(state.filesPath, name.trim()) }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            toast('Folder created', 'ok');
            loadFilesDir(state.filesPath);
        } catch (err) {
            toast('mkdir failed: ' + err.message, 'error');
        }
    }

    async function newFileHere() {
        const name = window.prompt('New file name (relative to ' +
            (state.filesPath || 'workspace root') + '):');
        if (!name || !name.trim()) return;
        const rel = joinRel(state.filesPath, name.trim());
        const existing = state.filesEntries.find((e) => e.name === name.trim());
        if (existing && !window.confirm(
                '"' + name.trim() + '" already exists — overwrite it? ' +
                '(a backup is taken automatically)')) return;
        try {
            const resp = await apiFetch('/api/files/write', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: rel, content: '' }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            toast('File created', 'ok');
            await loadFilesDir(state.filesPath);
            openFile(rel);
        } catch (err) {
            toast('Create file failed: ' + err.message, 'error');
        }
    }

    async function gitignoreSelected(action) {
        const paths = selectedFilePaths(false);
        if (!paths.length) { toast('Select entries first', 'error'); return; }
        try {
            const resp = await apiFetch('/api/files/gitignore', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ paths: paths, action: action }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            toast('.gitignore ' + (action === 'add' ? 'updated' : 'cleaned'), 'ok');
        } catch (err) {
            toast('.gitignore failed: ' + err.message, 'error');
        }
    }

    function addSelectedToContext() {
        const paths = selectedFilePaths(true);
        if (!paths.length) { toast('Select files first', 'error'); return; }
        paths.forEach(addContextFile);
        toast('Attached ' + paths.length + ' file(s) as context', 'ok');
    }

    // ------------------------------------------------------------- Restore dialog
    function closeRestoreDialog() {
        els.restoreDialog.hidden = true;
    }

    async function openRestoreDialog() {
        const paths = selectedFilePaths(true);
        if (paths.length !== 1) {
            toast('Select exactly one file to restore', 'error');
            return;
        }
        const path = paths[0];
        els.restoreTitle.textContent = 'Restore backup — ' + path;
        els.restoreList.innerHTML = '<div class="model-meta">loading…</div>';
        els.restoreDialog.hidden = false;
        try {
            const resp = await apiFetch('/api/files/backups?path=' +
                encodeURIComponent(path));
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            renderRestoreList(path, data.backups || []);
        } catch (err) {
            els.restoreList.innerHTML = '<div class="model-meta">error: ' +
                escapeHtml(err.message) + '</div>';
        }
    }

    function renderRestoreList(path, backups) {
        els.restoreList.innerHTML = '';
        if (!backups.length) {
            els.restoreList.innerHTML =
                '<div class="model-meta">No backups for this file.</div>';
            return;
        }
        backups.forEach((b) => {
            const row = document.createElement('div');
            row.className = 'files-row';
            const name = document.createElement('span');
            name.className = 'files-name';
            name.textContent = (b.created || b.backup_id || '');
            row.appendChild(name);
            const dl = document.createElement('button');
            dl.type = 'button';
            dl.className = 'btn';
            dl.textContent = 'Download';
            dl.addEventListener('click', () => downloadBackup(b.backup_id));
            row.appendChild(dl);
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'btn btn-primary';
            btn.textContent = 'Restore';
            btn.addEventListener('click', () => restoreBackup(b.backup_id, path));
            row.appendChild(btn);
            els.restoreList.appendChild(row);
        });
    }

    async function downloadBackup(backupId) {
        if (!backupId) { toast('Missing backup id', 'error'); return; }
        try {
            const resp = await apiFetch('/api/files/backups/' +
                encodeURIComponent(backupId) + '/download');
            if (!resp.ok) {
                const data = await resp.json().catch(() => ({}));
                throw new Error(data.error || ('HTTP ' + resp.status));
            }
            const blob = await resp.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'kucatoo-backup-' + backupId + '.zip';
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 5000);
            toast('Backup downloaded', 'ok');
        } catch (err) {
            toast('Backup download failed: ' + err.message, 'error');
        }
    }

    async function restoreBackup(backupId, path) {
        if (!window.confirm('Restore "' + path + '" from backup ' + backupId +
                '?\nThe current content is backed up first.')) return;
        try {
            const resp = await apiFetch('/api/files/restore', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ backup_id: backupId, path: path }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            toast('Restored ' + path, 'ok');
            closeRestoreDialog();
            if (state.currentFile && state.currentFile.path === path) openFile(path);
            loadFilesDir(state.filesPath);
        } catch (err) {
            toast('Restore failed: ' + err.message, 'error');
        }
    }

    // Load the Files tab if it is currently visible (e.g. after a workspace
    // switch while the tab is open).
    function refreshFilesPanel() {
        const active = document.querySelector('.tab-panel.active');
        if (active && active.dataset.tab === 'files') {
            resetFileViewer();
            loadFilesDir(state.filesPath);
        }
    }

    function bindFilesPanel() {
        if (!els.filesList) return;
        els.filesUpBtn.addEventListener('click', () =>
            loadFilesDir(parentRel(state.filesPath)));
        els.filesRefreshBtn.addEventListener('click', () =>
            loadFilesDir(state.filesPath));
        els.filesNewFolderBtn.addEventListener('click', mkdirHere);
        els.filesNewFileBtn.addEventListener('click', newFileHere);
        els.filesSelectAll.addEventListener('change', () => {
            if (els.filesSelectAll.checked) {
                state.filesSelected =
                    new Set(state.filesEntries.map((e) => e.name));
            } else {
                state.filesSelected = new Set();
            }
            renderFilesList();
        });
        els.filesAddContextBtn.addEventListener('click', addSelectedToContext);
        els.filesZipBtn.addEventListener('click', downloadSelectedZip);
        els.filesBackupBtn.addEventListener('click', backupSelected);
        els.filesDriveBackupBtn.addEventListener('click', driveBackupSelected);
        els.filesRestoreBtn.addEventListener('click', openRestoreDialog);
        els.filesDeleteBtn.addEventListener('click', deleteSelected);
        els.filesGitignoreAddBtn.addEventListener('click', () =>
            gitignoreSelected('add'));
        els.filesGitignoreRemoveBtn.addEventListener('click', () =>
            gitignoreSelected('remove'));
        els.fileSaveBtn.addEventListener('click', saveCurrentFile);
        els.restoreClose.addEventListener('click', closeRestoreDialog);
        els.restoreDialog.addEventListener('click', (e) => {
            if (e.target === els.restoreDialog) closeRestoreDialog();
        });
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
            let desired = prefs.activeModel && state.models[prefs.activeModel]
                ? prefs.activeModel
                : state.defaultModel;
            // Trial users are pinned to the shared-key trial model.
            if (state.trial && state.models[TRIAL_MODEL_ID]) {
                desired = TRIAL_MODEL_ID;
            }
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

    // -------------------------------------------------- Save-dir header links
    // Show the resolved prompts/responses save dirs under the panel headers;
    // clicking opens the folder in the OS file manager (Explorer/xdg-open).
    async function loadStoragePaths() {
        try {
            const resp = await apiFetch('/api/storage/paths');
            if (!resp.ok) return;
            const data = await resp.json();
            if (els.promptSaveDirLink && data.prompts_dir) {
                els.promptSaveDirLink.title = data.prompts_dir;
                els.promptSaveDirLink.hidden = false;
            }
            if (els.responseSaveDirLink && data.responses_dir) {
                els.responseSaveDirLink.title = data.responses_dir;
                els.responseSaveDirLink.hidden = false;
            }
        } catch (_) { /* non-fatal: header links just stay empty */ }
    }

    async function openSaveDir(kind) {
        try {
            const resp = await apiFetch('/api/storage/open/' + kind, { method: 'POST' });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || data.ok === false) {
                throw new Error(data.error || ('HTTP ' + resp.status));
            }
        } catch (err) {
            toast('Could not open folder: ' + err.message, 'error');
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
                  (data.trace_filename ? ' (+ trace: ' + data.trace_filename + ')' : '') +
                  (data.thinking_filename ? ' (+ thinking: ' + data.thinking_filename + ')' : ''), 'ok');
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

    // Skill-run spinner: same rainbow badge, independent timer so it never
    // clashes with the main query loader.
    function showSkillLoader() {
        if (!els.skillLoaderOverlay) return;  // stale page without the badge markup
        els.skillLoaderOverlay.hidden = false;
        state.skillLoaderStartedAt = performance.now();
        els.skillLoaderTimer.textContent = '0.0s';
        if (state.skillLoaderTimerId) clearInterval(state.skillLoaderTimerId);
        state.skillLoaderTimerId = setInterval(() => {
            const sec = (performance.now() - state.skillLoaderStartedAt) / 1000;
            els.skillLoaderTimer.textContent = sec.toFixed(1) + 's';
        }, 100);
    }

    function hideSkillLoader() {
        if (!els.skillLoaderOverlay) return;
        els.skillLoaderOverlay.hidden = true;
        if (state.skillLoaderTimerId) {
            clearInterval(state.skillLoaderTimerId);
            state.skillLoaderTimerId = null;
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

    // ------------------------------------------------------------- Trace save + analysis

    // Independent conversation state for the trace analysis panel.
    const traceAnalysis = { messages: [], tracePath: '', kind: 'trace', lastPair: null };

    // The side panel covers three subjects: a single trace, a prompt/response
    // pair (optionally with its trace), and the workspace run series.
    function setAnalysisKind(kind, traceIncluded) {
        traceAnalysis.kind = kind;
        if (!els.tracePanelTitle) return;  // stale cached page without the id
        const title = kind === 'series' ? 'Workspace Analysis'
            : kind === 'response'
                ? (traceIncluded ? 'Prompt + Response + Trace' : 'Response Analysis')
                : 'Trace Analysis';
        els.tracePanelTitle.textContent = title;
    }

    function saveTraceToFile() {
        const text = collectTraceText();
        if (!text) { toast('No trace to save.', 'error'); return; }
        apiFetch('/api/trace/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ trace_text: text, name: 'manual_save' }),
        })
        .then((r) => r.json())
        .then((d) => {
            if (d.ok) toast('Trace saved: ' + d.filename, 'ok');
            else toast('Save failed: ' + (d.error || 'unknown'), 'error');
        })
        .catch((e) => toast('Save failed: ' + e.message, 'error'));
    }

    function appendTracePanelMessage(role, text) {
        const div = document.createElement('div');
        div.className = 'trace-msg trace-msg-' + role;
        div.textContent = text;
        els.tracePanelBody.appendChild(div);
        els.tracePanelBody.scrollTop = els.tracePanelBody.scrollHeight;
    }

    function openTraceAnalysis() {
        const text = collectTraceText();
        if (!text) { toast('No trace to analyze.', 'error'); return; }
        setAnalysisKind('trace');
        els.includeTraceWrap.hidden = true;

        // Save the trace first so the backend has a file to read.
        apiFetch('/api/trace/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ trace_text: text, name: 'for_analysis' }),
        })
        .then((r) => r.json())
        .then((d) => {
            if (!d.ok) throw new Error(d.error || 'save failed');
            traceAnalysis.tracePath = d.path;
            traceAnalysis.messages = [];
            els.tracePanelBody.innerHTML = '';
            els.traceAnalysisPanel.hidden = false;
            appendTracePanelMessage('system', 'Analyzing trace…');

            const modelId = els.traceModelSelect.value || undefined;
            return apiFetch('/api/trace/analyze', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    trace_path: d.path,
                    model_id: modelId,
                    session_id: state.sessionId,
                }),
            });
        })
        .then((r) => r.json())
        .then((d) => {
            els.tracePanelBody.innerHTML = '';
            if (d.ok) {
                appendTracePanelMessage('assistant', d.analysis);
                traceAnalysis.messages.push(
                    { role: 'user', content: '(initial analysis request)' },
                    { role: 'assistant', content: d.analysis },
                );
            } else {
                appendTracePanelMessage('system', 'Error: ' + (d.error || 'unknown'));
            }
        })
        .catch((e) => {
            els.tracePanelBody.innerHTML = '';
            appendTracePanelMessage('system', 'Error: ' + e.message);
        });
    }

    // Single prompt/response pair analysis (Response header magnifier).
    // When the run has a trace it is saved and offered via the panel's
    // "Include trace" checkbox so all three can be analyzed together.
    function openResponseAnalysis() {
        const prompt = els.promptInput.value.trim();
        const response = els.responseOutput.value.trim();
        if (!prompt || !response) {
            toast('Need both a prompt and a response to analyze.', 'error');
            return;
        }
        const traceText = collectTraceText();
        const saveTrace = traceText
            ? apiFetch('/api/trace/save', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ trace_text: traceText, name: 'for_response_analysis' }),
            }).then((r) => r.json()).then((d) => {
                if (!d.ok) throw new Error(d.error || 'trace save failed');
                return d.path;
            })
            : Promise.resolve('');
        saveTrace.then((tracePath) => {
            traceAnalysis.lastPair = { prompt: prompt, response: response, tracePath: tracePath };
            els.includeTraceWrap.hidden = !tracePath;
            els.includeTraceChk.checked = !!tracePath;
            runResponseAnalysis();
        }).catch((e) => toast('Analysis failed: ' + e.message, 'error'));
    }

    function runResponseAnalysis() {
        const pair = traceAnalysis.lastPair;
        if (!pair) return;
        const includeTrace = !!pair.tracePath && els.includeTraceChk.checked;
        setAnalysisKind('response', includeTrace);
        traceAnalysis.tracePath = includeTrace ? pair.tracePath : '';
        els.traceAnalysisPanel.hidden = false;
        els.tracePanelBody.innerHTML = '';
        appendTracePanelMessage('system',
            'Analyzing prompt + response' + (includeTrace ? ' + trace' : '') + '…');
        apiFetch('/api/analysis/response', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                prompt: pair.prompt,
                response: pair.response,
                include_trace: includeTrace,
                trace_path: pair.tracePath,
                model_id: els.traceModelSelect.value || undefined,
                session_id: state.sessionId,
            }),
        })
        .then((r) => r.json())
        .then((d) => {
            els.tracePanelBody.innerHTML = '';
            if (d.ok) {
                appendTracePanelMessage('assistant', d.analysis);
                traceAnalysis.messages = [
                    { role: 'user', content: '(initial analysis request)' },
                    { role: 'assistant', content: d.analysis },
                ];
            } else {
                appendTracePanelMessage('system', 'Error: ' + (d.error || 'unknown'));
            }
        })
        .catch((e) => {
            els.tracePanelBody.innerHTML = '';
            appendTracePanelMessage('system', 'Error: ' + e.message);
        });
    }

    // Workspace series analysis (History tab button).
    function openSeriesAnalysis() {
        setAnalysisKind('series');
        traceAnalysis.tracePath = '';
        traceAnalysis.lastPair = null;
        els.includeTraceWrap.hidden = true;
        els.traceAnalysisPanel.hidden = false;
        els.tracePanelBody.innerHTML = '';
        appendTracePanelMessage('system', 'Analyzing this workspace\'s run series…');
        apiFetch('/api/analysis/series', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                model_id: els.traceModelSelect.value || undefined,
                session_id: state.sessionId,
            }),
        })
        .then((r) => r.json())
        .then((d) => {
            els.tracePanelBody.innerHTML = '';
            if (d.ok) {
                appendTracePanelMessage('assistant', d.analysis);
                traceAnalysis.messages = [
                    { role: 'user', content: '(initial series analysis request)' },
                    { role: 'assistant', content: d.analysis },
                ];
            } else {
                appendTracePanelMessage('system', 'Error: ' + (d.error || 'unknown'));
            }
        })
        .catch((e) => {
            els.tracePanelBody.innerHTML = '';
            appendTracePanelMessage('system', 'Error: ' + e.message);
        });
    }

    function sendTraceQuestion() {
        const q = els.traceQuestionInput.value.trim();
        if (!q) return;
        // Trace analyses keep their endpoint; response/series analyses use
        // the general one (context is held server-side either way).
        const isTrace = traceAnalysis.kind === 'trace';
        if (isTrace && !traceAnalysis.tracePath) return;
        els.traceQuestionInput.value = '';
        appendTracePanelMessage('user', q);
        traceAnalysis.messages.push({ role: 'user', content: q });

        const modelId = els.traceModelSelect.value || undefined;
        // Managed session state: the server holds the conversation; we
        // only send the new question. The local array is render-only.
        apiFetch(isTrace ? '/api/trace/ask' : '/api/analysis/ask', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                session_id: state.sessionId,
                trace_path: isTrace ? traceAnalysis.tracePath : undefined,
                question: q,
                model_id: modelId,
            }),
        })
        .then((r) => r.json())
        .then((d) => {
            if (d.ok) {
                appendTracePanelMessage('assistant', d.answer);
                traceAnalysis.messages.push({ role: 'assistant', content: d.answer });
            } else {
                appendTracePanelMessage('system', 'Error: ' + (d.error || 'unknown'));
            }
        })
        .catch((e) => appendTracePanelMessage('system', 'Error: ' + e.message));
    }

    function populateTraceModelSelect() {
        apiFetch('/api/models')
        .then((r) => r.json())
        .then((d) => {
            const models = d.models || [];
            els.traceModelSelect.innerHTML = '';
            models.forEach((m) => {
                const opt = document.createElement('option');
                opt.value = m.model_id;
                opt.textContent = m.model_id;
                els.traceModelSelect.appendChild(opt);
            });
            // Managed session state first: an in-progress analysis
            // restores its model and conversation (survives reloads).
            apiFetch('/api/trace/state?session_id=' + encodeURIComponent(state.sessionId))
            .then((r) => r.json())
            .then((s) => {
                if (s.ok && s.state) {
                    els.traceModelSelect.value = s.state.model_id;
                    traceAnalysis.tracePath = s.state.trace_path;
                    traceAnalysis.messages = s.state.messages || [];
                    setAnalysisKind(s.state.kind || 'trace',
                                  !!(s.state.kind === 'response' && s.state.trace_path));
                    if (els.includeTraceWrap) {
                        els.includeTraceWrap.hidden = !(
                            s.state.kind === 'response' && s.state.trace_path);
                    }
                    els.tracePanelBody.innerHTML = '';
                    traceAnalysis.messages.forEach((m) => {
                        if (m.role === 'user' || m.role === 'assistant') {
                            appendTracePanelMessage(m.role, m.content);
                        }
                    });
                    if (traceAnalysis.messages.length) {
                        els.traceAnalysisPanel.hidden = false;
                    }
                    return;
                }
                // No session state: saved preference, else the server
                // default (DeepSeek V4 Flash) when present in the list.
                apiFetch('/api/trace/settings').then((r) => r.json()).then((p) => {
                    if (p.ok && p.settings.analysis_model) {
                        els.traceModelSelect.value = p.settings.analysis_model;
                    } else if (s.default_model &&
                               els.traceModelSelect.querySelector(
                                   'option[value="' + s.default_model + '"]')) {
                        els.traceModelSelect.value = s.default_model;
                    }
                }).catch(() => {});
            })
            .catch(() => {});
        })
        .catch(() => {});
    }

    // Persist the model selection when it changes.
    function onTraceModelChange() {
        apiFetch('/api/trace/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ analysis_model: els.traceModelSelect.value }),
        }).catch(() => {});
    }

    // Build a readable transcript of the whole analysis conversation.
    function traceAnalysisTranscript() {
        const header = '# ' + els.tracePanelTitle.textContent + '\n\nSubject: ' +
            (traceAnalysis.tracePath || traceAnalysis.kind) + '\n';
        const body = traceAnalysis.messages
            .filter((m) => m.content && m.content !== '(initial analysis request)')
            .map((m) => '## ' + (m.role === 'user' ? 'Question' : 'Analysis') + '\n\n' + m.content)
            .join('\n\n---\n\n');
        return header + '\n' + body + '\n';
    }

    function copyTraceAnalysis() {
        const text = traceAnalysisTranscript();
        if (!traceAnalysis.messages.length) { toast('Nothing to copy yet.', 'error'); return; }
        navigator.clipboard.writeText(text)
            .then(() => toast('Analysis copied to clipboard.', 'ok'))
            .catch((e) => toast('Copy failed: ' + e.message, 'error'));
    }

    function saveTraceAnalysis() {
        // The analysis text must come from what is actually rendered in the
        // panel (the div.trace-msg children of #tracePanelBody), not from
        // traceAnalysis.messages (which excludes 'system' rows).
        const blocks = Array.from(els.tracePanelBody.querySelectorAll(':scope > div'));
        if (!blocks.length) { toast('Nothing to save yet.', 'error'); return; }
        const analysis = blocks
            .map((div) => {
                const role = div.classList.contains('trace-msg-user') ? 'user'
                    : div.classList.contains('trace-msg-assistant') ? 'assistant'
                    : div.classList.contains('trace-msg-system') ? 'system'
                    : '';
                return (role ? '## ' + role + '\n\n' : '') + div.textContent;
            })
            .join('\n\n---\n\n');

        const pair = traceAnalysis.lastPair || {};
        const prompt = (pair.prompt || els.promptInput.value || '').trim();
        const response = (pair.response || els.responseOutput.value || '').trim();
        const trace = collectTraceText();

        apiFetch('/api/analysis/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                prompt: prompt,
                response: response,
                trace: trace,
                analysis: analysis,
                name: traceAnalysis.kind || '',
            }),
        })
        .then((r) => r.json())
        .then((d) => {
            if (d.ok) {
                const n = Object.keys(d.files || {}).length;
                // Surface the destination directory so the user can find the
                // files. The backend returns full paths (d.paths[kind]); the
                // directory is shared across all companion files.
                const onePath = (d.paths && (d.paths.analysis || Object.values(d.paths)[0])) || '';
                const dir = onePath ? onePath.replace(/[\\/][^\\/]+$/, '') : '';
                toast(
                    'Saved ' + n + ' file' + (n === 1 ? '' : 's') + ' to ' + dir +
                    ' (' + d.base + '.*)',
                    'ok'
                );
            } else {
                toast('Save failed: ' + (d.error || 'unknown'), 'error');
            }
        })
        .catch((e) => toast('Save failed: ' + e.message, 'error'));
    }

    // ------------------------------------------------------------- Pause / resume
    // Client-side backpressure: while paused we simply stop reading the SSE
    // stream; the local server blocks on write until we resume.
    function waitIfPaused() {
        if (!state.isPaused) return Promise.resolve();
        return new Promise((resolve) => { state.pauseResolver = resolve; });
    }

    function setPaused(paused) {
        const wasPaused = state.isPaused;
        state.isPaused = paused;
        els.pauseBtn.textContent = paused ? 'Resume' : 'Pause';
        els.pauseBtn.title = paused
            ? 'Resume the streaming response'
            : 'Pause the streaming response';
        if (!paused && state.pauseResolver) {
            state.pauseResolver();
            state.pauseResolver = null;
        }
        // Only touch the footer status on an actual pause/resume transition.
        // setRunning(false) also calls setPaused(false) at stream end —
        // without the wasPaused guard that would clobber the final
        // 'done'/'error' status back to 'agent running…'.
        if (state.isStreaming && (paused || wasPaused)) {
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
        // New session invalidates any pending interaction handlers and any
        // queued direct-mode injections (a fresh session must not auto-run
        // instructions queued against the old one).
        state.pendingPermission = null;
        state.pendingQuestion = null;
        state.pendingDirectInject.splice(0);
        clearVoiceConfirm();
        els.responseOutput.value = '';
        streamSpeaker.cancel();   // drop any speech still queued from the last run
        resetThinking();
        if (els.interactionArea) els.interactionArea.innerHTML = '';
        clearTrace();
        els.footerTokens.textContent = '—';
        els.footerElapsed.textContent = '—';
        state.lastPromptTokens = null;
        updateFooterContext();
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
        // The reflective agent emits each step's thought through two SSE
        // channels (a `thought` event and a `step`/reflecting event), so the
        // same text lands in the trace twice under different kind labels.
        // Collapse consecutive rows with identical text content so saved /
        // analyzed traces aren't inflated ~2x with duplicates.
        const out = [];
        let prevText = null;
        Array.from(els.agentTraceBody.children).forEach((row) => {
            const kind = row.querySelector('.trace-kind');
            const text = row.querySelector('.trace-text');
            const textContent = text ? text.textContent : '';
            if (textContent && textContent === prevText) return;
            prevText = textContent;
            out.push('[' + (kind ? kind.textContent : '') + '] ' + textContent);
        });
        return out.join('\n');
    }

    // ------------------------------------------------------------- SSE streaming
    // Tighten button: deterministic prompt improvement. Sends the draft to
    // /api/prompt/tighten (one non-streaming mesh call) and shows a review
    // card — the user edits/applies or dismisses; nothing is sent yet.
    async function tightenPrompt() {
        const text = els.promptInput.value.trim();
        if (!text) {
            toast('Type a prompt first.', 'error');
            return;
        }
        els.tightenPromptBtn.disabled = true;
        showLoader();
        try {
            const resp = await apiFetch('/api/prompt/tighten', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ text: text }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data.ok)
                throw new Error(data.error || ('HTTP ' + resp.status));
            els.tightenText.value = data.prompt || '';
            if (data.questions && data.questions.length) {
                els.tightenQuestions.hidden = false;
                els.tightenQuestions.innerHTML =
                    '<b>Clarifying questions:</b><ul>' +
                    data.questions.map((q) => '<li>' + escapeHtml(q) + '</li>').join('') +
                    '</ul>';
            } else {
                els.tightenQuestions.hidden = true;
                els.tightenQuestions.innerHTML = '';
            }
            els.tightenReview.hidden = false;
            toast('Prompt tightened' +
                (data.cost_usd ? ' ($' + Number(data.cost_usd).toFixed(4) + ')' : ''),
                'ok');
        } catch (err) {
            toast('Tighten failed: ' + err.message, 'error');
        } finally {
            hideLoader();
            els.tightenPromptBtn.disabled = false;
        }
    }

    // ── Pre-flight suggestion gate (mode/model corrections) ────────────
    // runQuery() first consults POST /api/query/preflight. When the server
    // returns a confident suggestion that differs from the current
    // selection, the run is deferred and the banner asks the user:
    // [Switch & run] applies the suggestion, [Run as-is] ignores it,
    // [Dismiss] hides the banner without running. "Don't suggest again"
    // opts out for the session. The preflight call is non-blocking for the
    // user's next click: a second Run click while it is in flight runs
    // directly.

    function hidePreflightBanner() {
        if (els.preflightBanner) els.preflightBanner.hidden = true;
        state.preflightPending = null;
    }

    function showPreflightBanner(suggest) {
        if (!els.preflightBanner) return;
        const lines = [];
        if (suggest.reason_use_agent) lines.push(suggest.reason_use_agent);
        if (suggest.reason_mode) lines.push(suggest.reason_mode);
        if (suggest.reason_model) lines.push(suggest.reason_model);
        els.preflightLines.innerHTML = lines.length
            ? '<ul>' + lines.map((l) => '<li>' + escapeHtml(l) + '</li>').join('') + '</ul>'
            : '';
        els.preflightBanner.hidden = false;
    }

    function applyPreflightSuggestion(suggest) {
        // Apply suggested mode/agent-mode/model changes to the UI state.
        if (suggest.use_agent === true && state.mode !== 'agent') setMode('agent');
        if (suggest.use_agent === false && state.mode !== 'direct') setMode('direct');
        if (suggest.mode && state.mode === 'agent' && suggest.mode !== state.agentMode) {
            setAgentMode(suggest.mode);
        }
        if (suggest.model_id && state.models[suggest.model_id]) {
            selectModel(suggest.model_id);
        }
    }

    async function preflightGate() {
        // Returns true when the run may proceed; false when the banner is
        // showing and the run is deferred. Fail-open on any error.
        if (state.preflightIgnore) return true;
        if (state.preflightPending) return false;  // already awaiting a choice
        const prompt = els.promptInput.value.trim();
        if (!prompt) return true;
        try {
            const resp = await apiFetch('/api/query/preflight', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ prompt: prompt, model: state.activeModel }),
            });
            const data = await resp.json().catch(() => ({}));
            const suggest = (data && data.suggest) || {};
            const hasSuggestion = suggest.use_agent != null || suggest.mode || suggest.model_id;
            if (!hasSuggestion) return true;
            // Only gate when the suggestion actually differs from the
            // current selection.
            const differs =
                (suggest.use_agent === true && state.mode !== 'agent') ||
                (suggest.use_agent === false && state.mode !== 'direct') ||
                (suggest.mode && state.mode === 'agent' && suggest.mode !== state.agentMode) ||
                (suggest.model_id && suggest.model_id !== state.activeModel);
            if (!differs) return true;
            state.preflightPending = suggest;
            showPreflightBanner(suggest);
            return false;
        } catch (_) {
            return true;  // fail-open: run without suggestion
        }
    }

    async function runQuery() {
        // Phase 4 (2026-09-03): while a run is active, Run means
        // "Inject & continue" — the typed text queues as an instruction and
        // the current run continues (agent: /api/agent/instruct; direct:
        // automatic follow-up turn). Stop and Restart are explicit buttons.
        if (state.isStreaming) {
            injectOrQueue();
            return;
        }
        const gateOk = await preflightGate();
        if (!gateOk) return;
        doRunQuery();
    }

    // Inject & continue: route the prompt text as a mid-run instruction.
    function injectOrQueue() {
        const text = els.promptInput.value.trim();
        if (!text) { toast('Type an instruction first (or press Stop)', 'error'); return; }
        if (text === state.lastSentPrompt) {
            toast('Type a NEW instruction first (or press Stop)', 'error');
            return;
        }
        els.promptInput.value = '';
        state.lastSentPrompt = '';
        if (state.mode === 'agent') {
            postInjectText(text);
        } else {
            queueDirectInject(text);
        }
    }

    // Direct mode: queue an instruction; it becomes a follow-up turn when
    // the current stream finishes (or is stopped).
    function queueDirectInject(text) {
        state.pendingDirectInject.push(text);
        const card = document.createElement('div');
        card.className = 'interaction-card inject-card';
        const note = document.createElement('div');
        note.className = 'interaction-text';
        note.textContent = 'Instruction queued — it will run as a follow-up turn when the current response finishes: ' + text;
        card.appendChild(note);
        if (els.interactionArea) {
            els.interactionArea.appendChild(card);
            els.interactionArea.scrollIntoView({ block: 'nearest' });
        }
    }

    // After a direct run ends: if instructions were queued mid-run, run them
    // as one follow-up turn in the same session (history carries context).
    function runPendingDirectInjectFollowUp() {
        if (state.mode !== 'direct') return;
        const queued = state.pendingDirectInject.splice(0);
        if (!queued.length) return;
        const joined = queued.join(' ');
        const prompt = 'Before continuing, apply this instruction: ' + joined;
        doRunQuery(prompt, { isFollowUp: true });
    }

    async function doRunQuery(promptOverride, opts) {
        const isFollowUp = !!(opts && opts.isFollowUp);
        hidePreflightBanner();
        const prompt = promptOverride !== undefined
            ? promptOverride
            : els.promptInput.value.trim();
        if (!prompt) { toast('Enter a prompt first', 'error'); return; }
        if (!state.activeModel) { toast('Select a model first', 'error'); return; }
        const cfg = state.models[state.activeModel];
        if (cfg && cfg.has_api_key === false) {
            toast('API key for ' + state.activeModel + ' not set', 'error');
            return;
        }

        if (!isFollowUp) {
            els.responseOutput.value = '';
            resetThinking();
            hideReviewBadge();
            resetFeedbackButtons();
            if (els.interactionArea) els.interactionArea.innerHTML = '';
            // Agent runs switch column 2 to the trace view until the user toggles back.
            if (state.mode === 'agent') { clearTrace(); setPromptTraceView(true); }
            els.footerTokens.textContent = '—';
            els.footerElapsed.textContent = '—';
        } else {
            // Follow-up turn: keep the prior response visible and mark the
            // seam so the two answers read as one conversation.
            if (els.responseOutput.value.trim()) {
                els.responseOutput.value += '\n\n───\n\n';
            }
        }
        setStatus(state.mode === 'agent' ? 'agent running…' : 'streaming…');
        setRunning(true);
        showLoader();

        state.abortController = new AbortController();
        state.isStreaming = true;
        const runController = state.abortController;
        state.lastSentPrompt = isFollowUp ? '' : prompt;
        cancelSpeech();  // a new response stops any playback in progress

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
        if (state.contextFiles.length) {
            reqBody.context_files = state.contextFiles.slice();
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
            reqBody.max_steps = isNaN(ms) ? 60 : Math.max(3, Math.min(60, ms));
            // max_time_sec: optional wall-clock budget (0 = unlimited).
            // The user controls it via the time(s) input; when crossed the
            // agent offers a Continue button instead of silently stopping.
            const mt = parseFloat(els.maxTimeInput.value);
            reqBody.max_time_sec = isNaN(mt) ? 0 : Math.max(0, mt);
            if (state.enabledTools.size > 0) {
                reqBody.tools = Array.from(state.enabledTools);
            }
            // Any agent mode may auto-approve gated tool calls when the
            // user opts in via the trace-header checkbox. The server-side
            // mode policy still applies (read-only modes only allow scoped
            // writes) — this only skips the confirmation prompt.
            if (els.autoApproveToggle && els.autoApproveToggle.checked) {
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

            // Images and context files were handed to the server; clear the
            // attachments.
            if (state.images.length) clearImages();
            if (state.contextFiles.length) clearContextFiles();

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
            // Only tear down the run state if THIS run is still the active
            // one — a Restart aborts this run and starts a new one, and the
            // old run's finally must not clobber the new run's controller.
            if (state.abortController === runController) {
                hideLoader();
                setRunning(false);
                state.isStreaming = false;
                state.abortController = null;
                // Guests / trial users: refresh the quota badge after each run.
                if (state.userRole === 'guest' || state.trial) loadAuthMe();
                // Phase 4: instructions queued during a direct run become a
                // follow-up turn now that the stream has ended (or was stopped).
                if (state.pendingDirectInject.length) {
                    setTimeout(() => runPendingDirectInjectFollowUp(), 0);
                }
            } else {
                hideLoader();
            }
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
                if (state.speakEnabled && state.mode === 'direct')
                    streamSpeaker.feed(payload.data || '');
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
            case 'mode_escalation':
                renderModeEscalationCard(payload.data || {});
                break;
            case 'question':
                renderQuestionForm(payload.data || {});
                break;
            case 'memory_proposal':
                renderMemoryProposalCard(payload.data || {});
                break;
            case 'review':
                // Independent post-run review verdict (Argus §3.2): badge
                // in the Response header — green done / amber continue /
                // red blocked; issues + next action in the tooltip.
                showReviewBadge(payload.data || {});
                break;
            case 'step': {
                const d = payload.data || {};
                // Thought text is delivered via separate (deduped) 'thought'
                // events — rendering d.thought here as well duplicated every
                // thought/reflection block in the saved trace.
                appendTrace(d.status || 'step',
                    '#' + (d.step_number ?? '?') + (d.action ? ': ' + d.action : ''));
                // Live Context stat: each step carries the prompt tokens the
                // model saw this turn (the closest proxy to current context
                // size). Update the footer as the run progresses, not just at
                // the end. Compaction drops this number, which the user can
                // then see happen in real time.
                const tu = d.token_usage || {};
                if (tu.prompt_tokens != null) {
                    state.lastPromptTokens = tu.prompt_tokens;
                    updateFooterContext();
                }
                // Surface compaction the moment it happens: the notice lands
                // on the step's notices list ("Context compacted (X → Y
                // tokens, …)") and is also shown as a transient toast.
                for (const n of (d.notices || [])) {
                    if (typeof n === 'string' && n.startsWith('Context compacted')) {
                        appendTrace('obs', '[compaction] ' + n);
                        toast(n, 'ok');
                    }
                }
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
                state.lastPromptTokens = (tokens.prompt == null)
                    ? null : (tokens.context_prompt || tokens.prompt);
                updateFooterContext();
                // Cap-hit: show a clear status naming the cap and a
                // Continue button. No more guessing why it stopped.
                if (t.stop_reason === 'blocked') {
                    // The agent declined to claim completion (stopping
                    // discipline): legitimate outcome, evidence boundary
                    // is in the response.
                    setStatus('blocked');
                    toast('Run blocked — the agent declined to claim completion. See the response for what was and was not verified.', 'error');
                    speakAlert('Run blocked.');
                    alertBeep([[330, 0.18], [330, 0.18]]);
                    // Disciplined-agent case (Phase 2 follow-up): the model
                    // stopped because a read-only mode forbade the work, so
                    // no escalation card ever fired. Offer the re-run path
                    // directly.
                    if (t.mode === 'explore' || t.mode === 'plan') {
                        renderModeRerunCard(t.mode);
                    }
                } else if (t.resumable && t.stop_reason) {
                    const label = ({
                        max_steps: 'step cap',
                        max_tokens: 'token cap',
                        max_time: 'time cap',
                    })[t.stop_reason] || 'cap';
                    setStatus('stopped — ' + label);
                    toast('Stopped at the ' + label + '. Click Continue to resume.', 'error');
                    showContinueButton();
                    speakAlert('Run stopped at the ' + label + '.');
                    alertBeep([[440, 0.18], [440, 0.18]]);
                } else {
                    setStatus(t.estimated ? 'done (est.)' : 'done');
                    alertQueryFinished();
                }
                if (t.plan_file) toast('Plan saved: ' + t.plan_file, 'ok');
                if (state.speakEnabled && state.mode === 'direct')
                    streamSpeaker.finish();
                armFeedbackButtons();  // response complete — allow one vote
                refreshWorkspaceStats();  // per-workspace totals moved
                if (state.activeConsoleTab === 'usage') refreshUsage();
                break;
            }
            case 'cap_warning': {
                // Pre-cap heads-up (80%/90% of the time budget, or the
                // bandwidth allowance). Warn with audio + speech so the user
                // can react BEFORE the hard cap.
                const w = payload.data || {};
                const msg = w.message || 'Time budget warning.';
                const prefix = w.kind === 'bandwidth' ? '[bandwidth] ' : '[time] ';
                appendTrace('obs', prefix + msg);
                toast(msg, 'error');
                speakAlert(msg);
                alertBeep([[660, 0.12], [880, 0.12]]);
                break;
            }
            case 'error':
                finalizeThinking();
                appendResponse('\n\n[error] ' + (payload.data || 'unknown'));
                setStatus('error');
                alertBeep([[330, 0.18]]);
                streamSpeaker.cancel();
                speakAlert('Query failed.');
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

    // ------------------------------------------------------------- Response feedback
    // Thumbs up/down on the current response — one vote per response,
    // appended server-side to <DATA_DIR>/feedback.jsonl (post-training
    // data collection). Disabled while streaming; reset on each new query.
    function resetFeedbackButtons() {
        if (!els.feedbackUpBtn) return;
        els.feedbackUpBtn.disabled = true;
        els.feedbackDownBtn.disabled = true;
        els.feedbackUpBtn.classList.remove('active');
        els.feedbackDownBtn.classList.remove('active');
    }

    function armFeedbackButtons() {
        if (!els.feedbackUpBtn) return;
        const hasResponse = !!els.responseOutput.value.trim();
        els.feedbackUpBtn.disabled = !hasResponse;
        els.feedbackDownBtn.disabled = !hasResponse;
    }

    async function submitFeedback(rating) {
        if (!els.feedbackUpBtn || els.feedbackUpBtn.disabled) return;
        try {
            const resp = await apiFetch('/api/feedback', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    rating: rating,
                    model_id: state.activeModel,
                    session_id: state.sessionId,
                    excerpt: els.responseOutput.value.trim().slice(0, 200),
                }),
            });
            const d = await resp.json().catch(() => ({}));
            if (!resp.ok || d.ok === false) {
                toast(d.error || 'Feedback not recorded', 'error');
                return;
            }
        } catch (err) {
            toast('Feedback not recorded: ' + err.message, 'error');
            return;
        }
        // One vote per response: highlight the choice, lock both buttons.
        (rating === 'up' ? els.feedbackUpBtn : els.feedbackDownBtn)
            .classList.add('active');
        els.feedbackUpBtn.disabled = true;
        els.feedbackDownBtn.disabled = true;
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
            // Phase 4: while running, the primary action is "Inject &
            // continue" (type in the prompt box, then Run/Enter queues it).
            els.runBtn.querySelector('.run-label').textContent = 'Inject & continue';
            els.runBtn.title = 'Queue the prompt text as a mid-run instruction and keep the run going';
            setPaused(false);
            els.pauseBtn.disabled = false;
            if (els.stopQueryBtn) els.stopQueryBtn.hidden = false;
            if (els.restartQueryBtn) els.restartQueryBtn.hidden = false;
        } else {
            els.runBtn.classList.remove('running');
            els.runBtn.querySelector('.run-label').textContent = 'Run';
            els.runBtn.title = 'Run query (Ctrl/Cmd+Enter)';
            setPaused(false);
            els.pauseBtn.disabled = true;
            if (els.stopQueryBtn) els.stopQueryBtn.hidden = true;
            if (els.restartQueryBtn) els.restartQueryBtn.hidden = true;
        }
        // Mid-run instruction injection is only meaningful during a run.
        if (els.injectBar) els.injectBar.hidden = !running;
    }

    // Stop the running query (the explicit stop — Run no longer aborts).
    function stopQuery() {
        if (state.isStreaming && state.abortController) {
            state.abortController.abort();
        }
    }

    // Restart: stop the current run, then run the typed prompt fresh.
    function restartQuery() {
        stopQuery();
        // Queued injections belong to the interrupted run — a fresh run
        // starts clean.
        state.pendingDirectInject.splice(0);
        const text = els.promptInput.value.trim();
        if (!text) { toast('Type a prompt first', 'error'); return; }
        // The old run's finally block races the new run's start: defer by a
        // tick so isStreaming is cleared before the fresh run begins.
        setTimeout(() => { doRunQuery(); }, 0);
    }

    // Queue a user instruction into the live agent (POST /api/agent/instruct).
    // The agent drains the queue at the start of its next step. Shared by
    // the inject bar and the "computer inject …" voice command.
    function postInjectText(text) {
        apiFetch('/api/agent/instruct', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ session_id: state.sessionId, text: text }),
        })
        .then((r) => r.json().then((d) => ({ status: r.status, d: d })))
        .then(({ status, d }) => {
            if (status === 404) {
                toast('No active agent run for this session.', 'error');
                return;
            }
            if (!d.ok) {
                toast('Inject failed: ' + (d.error || 'unknown'), 'error');
                return;
            }
            // Confirm queueing with a small card in the interaction area.
            const card = document.createElement('div');
            card.className = 'interaction-card inject-card';
            const note = document.createElement('div');
            note.className = 'interaction-text';
            note.textContent = 'Instruction queued — the agent sees it at its next step: ' + text;
            card.appendChild(note);
            els.interactionArea.appendChild(card);
            els.interactionArea.scrollIntoView({ block: 'nearest' });
        })
        .catch((e) => toast('Inject failed: ' + e.message, 'error'));
    }

    function sendInject() {
        const text = els.injectInput.value.trim();
        if (!text) return;
        els.injectInput.value = '';
        if (state.mode === 'agent') {
            postInjectText(text);
        } else {
            queueDirectInject(text);
        }
    }

    function setStatus(s) { els.footerStatus.textContent = s; }

    // ── Review pass badge (Argus §3.2) ──────────────────────────
    // Small persistent badge in the Response header showing the
    // independent reviewer's verdict for the last completed run.
    function hideReviewBadge() {
        if (!els.reviewBadge) return;
        els.reviewBadge.hidden = true;
        els.reviewBadge.textContent = '';
        els.reviewBadge.removeAttribute('title');
        els.reviewBadge.className = 'review-badge';
    }

    function showReviewBadge(d) {
        if (!els.reviewBadge || !d.verdict) return;
        const verdict = String(d.verdict);
        const cls = ({ done: 'done', continue: 'continue', blocked: 'blocked' })[verdict] || 'done';
        els.reviewBadge.textContent = 'Review: ' + verdict + (d.review_error ? ' (unparseable)' : '');
        els.reviewBadge.className = 'review-badge ' + cls;
        const lines = [];
        const issues = d.issue_list || [];
        if (issues.length) {
            lines.push('Issues:');
            for (const i of issues) lines.push('  • ' + i);
        }
        if (d.next_action) lines.push('Next: ' + d.next_action);
        if (d.review_model) lines.push('Reviewer: ' + d.review_model);
        els.reviewBadge.title = lines.join('\n') || ('Review verdict: ' + verdict);
        els.reviewBadge.hidden = false;
    }

    // ── Continue after a cap-hit ─────────────────────────────────
    // When a run stops at a cap (steps/tokens/time), the done event
    // carries resumable:true + stop_reason and calls showContinueButton().
    // Clicking Continue POSTs to /api/agent/continue, which resumes the
    // agent seeded with the prior run's message history (no re-typing),
    // and streams the continuation back, APPENDING to responseOutput.

    function showContinueButton() {
        hideContinueButton();  // clear any stale card first
        const card = document.createElement('div');
        card.className = 'interaction-card continue-card';
        card.id = 'continueCard';
        const label = document.createElement('span');
        label.className = 'interaction-text';
        label.textContent = 'The run stopped at a cap.';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-primary';
        btn.textContent = 'Continue';
        btn.title = 'Resume this run from where it stopped (keeps full context)';
        btn.addEventListener('click', () => { continueRun(); });
        card.appendChild(label);
        card.appendChild(btn);
        els.interactionArea.appendChild(card);
        els.interactionArea.scrollIntoView({ block: 'nearest' });
    }

    function hideContinueButton() {
        const old = document.getElementById('continueCard');
        if (old) old.remove();
    }

    function continueRun() {
        if (state.isStreaming) return;  // already running
        hideContinueButton();
        setRunning(true);
        setStatus(state.mode === 'agent' ? 'agent running…' : 'streaming…');
        const sep = '\n\n--- continuing ---\n\n';
        appendResponse(sep);
        const reqBody = {
            session_id: state.sessionId,
            model: state.activeModel,
            mode: state.agentMode,
        };
        if (state.mode === 'agent') {
            reqBody.agent_type = els.agentTypeSelect.value;
            const ms = parseInt(els.maxStepsInput.value, 10);
            reqBody.max_steps = isNaN(ms) ? 60 : Math.max(3, Math.min(60, ms));
            const mt = parseFloat(els.maxTimeInput.value);
            reqBody.max_time_sec = isNaN(mt) ? 0 : Math.max(0, mt);
            // Same auto-approve rule as the initial query: any agent mode,
            // gated by the checkbox only (mode policy stays server-side).
            if (els.autoApproveToggle && els.autoApproveToggle.checked) {
                reqBody.auto_confirm = true;
            }
        }
        state.abortController = new AbortController();
        fetch('/api/agent/continue', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(reqBody),
            signal: state.abortController.signal,
        }).then((resp) => {
            if (resp.status === 404) {
                throw new Error('No resumable history — start a new run instead.');
            }
            if (!resp.ok) throw new Error('Continue failed (HTTP ' + resp.status + ')');
            return readContinueStream(resp);
        }).catch((e) => {
            if (e.name === 'AbortError') { setStatus('aborted'); }
            else {
                appendResponse('\n\n[error] ' + e.message);
                setStatus('error');
                toast('Continue failed: ' + e.message, 'error');
            }
        }).finally(() => {
            setRunning(false);
            state.abortController = null;
        });
    }

    async function readContinueStream(resp) {
        // Same SSE framing as runQuery's reader, but reuses dispatch() so
        // every event (thought/tool/observation/content/done/cap_warning)
        // is handled identically to a normal run.
        const reader = resp.body.getReader();
        const decoder = new TextDecoder('utf-8');
        let buffer = '';
        while (true) {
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
    }


    // Compact token count for the footer: 999 -> "999", 12345 -> "12.3K",
    // 1000000 -> "1M".
    function formatTokenCount(n) {
        if (n >= 1000000) {
            const m = (n / 1000000).toFixed(2).replace(/\.?0+$/, '');
            return m + 'M';
        }
        if (n >= 1000) {
            const k = (n / 1000).toFixed(1).replace(/\.0$/, '');
            return k + 'K';
        }
        return String(n);
    }

    // Context stat: the size of the context the model actually saw on the
    // last model call vs the active model's context window. Direct runs use
    // the call's prompt tokens; agent runs use the LAST step's prompt tokens
    // via tokens.context_prompt (the summed run total is billing, not
    // context — and the last step reflects any mid-run context compaction).
    function updateFooterContext() {
        if (!els.footerContext) return;
        const cfg = state.models[state.activeModel] || {};
        const total = cfg.max_context_window || 0;
        if (!total) { els.footerContext.textContent = '—'; return; }
        const current = state.lastPromptTokens;
        if (current == null) {
            els.footerContext.textContent = '— / ' + formatTokenCount(total);
            return;
        }
        const pct = (100 * current / total).toFixed(1);
        els.footerContext.textContent =
            formatTokenCount(current) + ' / ' + formatTokenCount(total) +
            ' (' + pct + '%)';
    }

    // ------------------------------------------------------------- Permission / question flow
    // Agent runs can pause mid-stream: a confirmation-gated tool emits a
    // permission_request event, a plan-mode ask_user emits a question event.
    // Both are answered via POST /api/permissions/respond; the stream
    // resumes once the backend gets the response.

    // ---- Interaction alerts: auto-scroll + beep + spoken cue ---------
    // New approval/question cards are appended below the streamed
    // response, so they can land under the fold mid-run. Every card is
    // scrolled into view, and blocking cards (approval/question) also
    // trigger a beep + a short spoken cue so the user notices the stream
    // is waiting on them even when the tab isn't being watched.
    function scrollInteractionIntoView(card) {
        try {
            card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        } catch (e) {
            card.scrollIntoView();
        }
        // Keep the streamed response pinned to the bottom as well.
        if (els.responseOutput) {
            els.responseOutput.scrollTop = els.responseOutput.scrollHeight;
        }
    }

    let alertAudioCtx = null;
    function ensureAlertAudio() {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return null;
        if (!alertAudioCtx) {
            try { alertAudioCtx = new AC(); } catch (e) { return null; }
        }
        // Browsers suspend AudioContext until a user gesture; resume() is
        // a no-op once running, so retrying on every alert is fine.
        if (alertAudioCtx.state === 'suspended') {
            alertAudioCtx.resume().catch(() => {});
        }
        return alertAudioCtx;
    }
    // Arm the AudioContext on the first user interaction so alerts fired
    // later (from SSE events, i.e. outside a gesture) are audible.
    document.addEventListener('pointerdown', ensureAlertAudio);
    document.addEventListener('keydown', ensureAlertAudio);

    function beepSequence(notes) {
        const ctx = ensureAlertAudio();
        if (!ctx) return;
        let t = ctx.currentTime + 0.02;
        notes.forEach((note) => {
            const freq = note[0];
            const dur = note[1];
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = 'sine';
            osc.frequency.value = freq;
            gain.gain.setValueAtTime(0.0001, t);
            gain.gain.exponentialRampToValueAtTime(0.22, t + 0.02);
            gain.gain.exponentialRampToValueAtTime(0.0001, t + dur);
            osc.connect(gain);
            gain.connect(ctx.destination);
            osc.start(t);
            osc.stop(t + dur + 0.05);
            t += dur + 0.09;
        });
    }

    function speakAlert(text) {
        if (!state.alertSpeech) return;   // verbal alerts toggled off
        if (!speakSupported()) return;
        cancelSpeech();
        const utterance = new SpeechSynthesisUtterance(text);
        setTimeout(() => window.speechSynthesis.speak(utterance), 50);
    }

    // Beep honoring the alert-beep toggle; used by every alert site
    // (approval/question, query finished, query failed).
    function alertBeep(notes) {
        if (!state.alertBeep) return;
        beepSequence(notes);
    }

    function alertNeedsAttention(kind) {
        // Two short high beeps — distinct from the single finish beep.
        alertBeep([[880, 0.12], [880, 0.12]]);
        speakAlert(kind === 'question'
            ? 'The agent has a question.'
            : 'Approval needed.');
    }

    function alertQueryFinished() {
        alertBeep([[660, 0.14]]);
        // When spoken responses are ON the whole reply is read aloud
        // anyway — a "query finished" cue would just collide with it.
        if (!(state.speakEnabled && state.mode === 'direct')) {
            speakAlert('Query finished.');
        }
    }

    // ---- Alert toggles (Response panel header) ---------------------
    // Separate beep / verbal switches for the approval-needed and
    // question alerts (also covers the finish/error cues, which are the
    // same alert family). Persisted in localStorage prefs; both default
    // ON. Independent of the Speak toggle, which reads whole responses.
    function initAlertToggles() {
        function wire(btn, key, name) {
            if (!btn) return;
            function paint() {
                btn.classList.toggle('active', state[key]);
                btn.setAttribute('aria-pressed', state[key] ? 'true' : 'false');
                btn.title = name + ' alerts ' +
                    (state[key] ? 'ON — click to mute' : 'OFF — click to enable');
            }
            paint();
            btn.addEventListener('click', () => {
                state[key] = !state[key];
                paint();
                saveLocalPrefs(Object.assign(loadLocalPrefs(), {
                    [key]: state[key],
                }));
                if (key === 'alertSpeech' && !state.alertSpeech) cancelSpeech();
                toast(name + ' alerts ' + (state[key] ? 'on' : 'off'), 'ok');
            });
        }
        wire(els.alertBeepBtn, 'alertBeep', 'Beep');
        wire(els.alertSpeechBtn, 'alertSpeech', 'Spoken');
    }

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

        function answer(approved, opts) {
            approveBtn.disabled = true;
            denyBtn.disabled = true;
            card.classList.add(approved ? 'answered-approved' : 'answered-denied');
            const viaVoice = opts && opts.viaVoice;
            waiting.textContent = approved ? 'approved — resuming…' : 'denied — resuming…';
            if (viaVoice) {
                const mark = document.createElement('span');
                mark.className = 'vc-via-voice';
                mark.textContent = ' (via voice)';
                waiting.appendChild(mark);
            }
            if (state.pendingPermission && state.pendingPermission.card === card) {
                state.pendingPermission = null;
            }
            respondToRequest(data.request_id, { approved: approved });
        }
        approveBtn.addEventListener('click', () => answer(true));
        denyBtn.addEventListener('click', () => answer(false));

        // Voice commands act on the topmost pending card.
        state.pendingPermission = { card: card, answer: answer };
        if (voiceSupported()) {
            const hint = document.createElement('div');
            hint.className = 'vc-card-hint';
            hint.textContent = '\u{1F3A4} or say "computer approve" / "computer deny"';
            card.appendChild(hint);
        }

        els.interactionArea.appendChild(card);
        setStatus('waiting for approval…');
        scrollInteractionIntoView(card);
        alertNeedsAttention('approval');
    }

    // ------------------------------------------------------------- Mode escalation
    // Phase 2 (2026-09-03): the agent's mode blocked a tool; the server asks
    // the user to switch modes. Same approve/deny semantics as the
    // permission card; approval also updates the header mode badge so the UI
    // reflects the agent's new mode.
    function renderModeEscalationCard(data) {
        if (!els.interactionArea || !data.request_id) return;
        const card = document.createElement('div');
        card.className = 'interaction-card escalation-card';

        const title = document.createElement('div');
        title.className = 'interaction-title';
        title.textContent = 'Mode upgrade requested';
        card.appendChild(title);

        const text = document.createElement('div');
        text.className = 'interaction-text';
        const fromLabel = AGENT_MODE_LABELS[data.from_mode] || data.from_mode || 'unknown';
        const toLabel = AGENT_MODE_LABELS[data.to_mode] || data.to_mode || 'unknown';
        text.textContent = 'The agent wants to switch from ' + fromLabel +
            ' to ' + toLabel + ' to run: ' + (data.action || 'unknown tool');
        card.appendChild(text);

        if (data.detail) {
            const detail = document.createElement('pre');
            detail.className = 'interaction-detail';
            detail.textContent = data.detail;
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
        approveBtn.textContent = 'Allow';
        const denyBtn = document.createElement('button');
        denyBtn.type = 'button';
        denyBtn.className = 'btn btn-deny';
        denyBtn.textContent = 'Deny';
        actions.appendChild(approveBtn);
        actions.appendChild(denyBtn);
        card.appendChild(actions);

        function answer(approved, opts) {
            approveBtn.disabled = true;
            denyBtn.disabled = true;
            card.classList.add(approved ? 'answered-approved' : 'answered-denied');
            const viaVoice = opts && opts.viaVoice;
            waiting.textContent = approved ? 'approved — resuming…' : 'denied — resuming…';
            if (viaVoice) {
                const mark = document.createElement('span');
                mark.className = 'vc-via-voice';
                mark.textContent = ' (via voice)';
                waiting.appendChild(mark);
            }
            if (state.pendingPermission && state.pendingPermission.card === card) {
                state.pendingPermission = null;
            }
            if (approved && data.to_mode) {
                // Mirror the agent's new mode in the header UI.
                setAgentMode(data.to_mode);
            }
            respondToRequest(data.request_id, { approved: approved });
        }
        approveBtn.addEventListener('click', () => answer(true));
        denyBtn.addEventListener('click', () => answer(false));

        state.pendingPermission = { card: card, answer: answer };
        if (voiceSupported()) {
            const hint = document.createElement('div');
            hint.className = 'vc-card-hint';
            hint.textContent = '\u{1F3A4} or say "computer approve" / "computer deny"';
            card.appendChild(hint);
        }

        els.interactionArea.appendChild(card);
        setStatus('waiting for mode approval…');
        scrollInteractionIntoView(card);
        alertNeedsAttention('approval');
    }

    // ------------------------------------------------------------- Mode rerun card
    // Phase 2 follow-up: a read-only run ended "blocked" without ever
    // attempting a write (the disciplined-agent case). Offer to re-run the
    // same prompt in write & test with one click.
    function renderModeRerunCard(fromMode) {
        if (!els.interactionArea) return;
        const card = document.createElement('div');
        card.className = 'interaction-card escalation-card';

        const title = document.createElement('div');
        title.className = 'interaction-title';
        title.textContent = 'Re-run with write access?';
        card.appendChild(title);

        const text = document.createElement('div');
        text.className = 'interaction-text';
        const fromLabel = AGENT_MODE_LABELS[fromMode] || fromMode || 'unknown';
        text.textContent = 'The agent stopped because ' + fromLabel +
            ' mode forbids writes. Re-run the same prompt in write & test?';
        card.appendChild(text);

        const actions = document.createElement('div');
        actions.className = 'interaction-actions';
        const rerunBtn = document.createElement('button');
        rerunBtn.type = 'button';
        rerunBtn.className = 'btn btn-primary';
        rerunBtn.textContent = 'Re-run in write & test';
        const dismissBtn = document.createElement('button');
        dismissBtn.type = 'button';
        dismissBtn.className = 'btn';
        dismissBtn.textContent = 'Dismiss';
        actions.appendChild(rerunBtn);
        actions.appendChild(dismissBtn);
        card.appendChild(actions);

        rerunBtn.addEventListener('click', () => {
            card.remove();
            setAgentMode('write_test');
            doRunQuery(state.lastSentPrompt || els.promptInput.value.trim());
        });
        dismissBtn.addEventListener('click', () => card.remove());

        els.interactionArea.appendChild(card);
        scrollInteractionIntoView(card);
    }

    // ------------------------------------------------------------- Memory proposals
    // Direct-mode "remember …" intents arrive as memory_proposal events;
    // render a confirm card (Remember / Dismiss) per proposal.
    function renderMemoryProposalCard(data) {
        if (!els.interactionArea || !data.fact) return;
        const card = document.createElement('div');
        card.className = 'interaction-card memory-proposal-card';

        const title = document.createElement('div');
        title.className = 'interaction-title';
        title.textContent = 'Remember this?';
        card.appendChild(title);

        const text = document.createElement('div');
        text.className = 'interaction-text';
        text.textContent = data.fact;
        card.appendChild(text);

        const actions = document.createElement('div');
        actions.className = 'interaction-actions';
        const rememberBtn = document.createElement('button');
        rememberBtn.type = 'button';
        rememberBtn.className = 'btn btn-primary';
        rememberBtn.textContent = 'Remember';
        const dismissBtn = document.createElement('button');
        dismissBtn.type = 'button';
        dismissBtn.className = 'btn';
        dismissBtn.textContent = 'Dismiss';
        actions.appendChild(rememberBtn);
        actions.appendChild(dismissBtn);
        card.appendChild(actions);

        function settle(message) {
            rememberBtn.disabled = true;
            dismissBtn.disabled = true;
            actions.remove();
            const note = document.createElement('div');
            note.className = 'interaction-waiting';
            note.textContent = message;
            card.appendChild(note);
        }

        rememberBtn.addEventListener('click', async () => {
            rememberBtn.disabled = true;
            dismissBtn.disabled = true;
            try {
                const resp = await apiFetch('/api/memory/remember', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ content: data.fact, importance: 0.7 }),
                });
                const res = await resp.json();
                if (resp.ok && res.ok) {
                    settle('Remembered ✓ (id: ' + res.id + ')');
                    toast('Remembered', 'ok');
                } else {
                    settle('Remember failed: ' + (res.error?.message || resp.status));
                    toast('Remember failed: ' + (res.error?.message || resp.status), 'error');
                }
            } catch (err) {
                settle('Remember failed: ' + err.message);
                toast('Remember failed: ' + err.message, 'error');
            }
        });
        dismissBtn.addEventListener('click', () => {
            settle('Not stored — kept in conversation context.');
        });

        els.interactionArea.appendChild(card);
        // Non-blocking card: scroll it into view, but no audible alert.
        scrollInteractionIntoView(card);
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
            if (state.pendingQuestion && state.pendingQuestion.card === card) {
                state.pendingQuestion = null;
            }
            respondToRequest(data.request_id, { answer: answer });
        });

        // Voice commands can pick an option by number ("computer choose
        // option two") on choice-cards. choose() returns false when the
        // index is out of range so the caller can say so.
        if (choices.length && !multi && voiceSupported()) {
            state.pendingQuestion = {
                card: card,
                choose: (n) => {
                    const inputs = form.querySelectorAll(
                        'input[name="' + inputName + '"]');
                    if (n < 1 || n > inputs.length) return false;
                    inputs[n - 1].checked = true;
                    form.requestSubmit();
                    return true;
                },
            };
            const hint = document.createElement('div');
            hint.className = 'vc-card-hint';
            hint.textContent = '\u{1F3A4} or say "computer choose option 1" … "'
                + choices.length + '"';
            card.appendChild(hint);
        }

        els.interactionArea.appendChild(card);
        setStatus('waiting for your answer…');
        scrollInteractionIntoView(card);
        alertNeedsAttention('question');
        if (freeInput) freeInput.focus({ preventScroll: true });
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
            // Examples mode: clicking the tool name fills the runner with the
            // example from Tools-Examples instead of toggling the checkbox.
            const nameSpan = item.querySelector('.tool-name');
            nameSpan.addEventListener('click', (ev) => {
                if (!state.toolExamplesOn) return;
                ev.preventDefault();
                applyToolExample(t.name);
            });
            fragment.appendChild(item);
        });
        els.toolList.innerHTML = '';
        els.toolList.appendChild(fragment);
    }

    // Fetch the example map from the server (seeds <workspace>/Tools-Examples
    // on first call). Best-effort: the panel still works without examples.
    async function loadToolExamples() {
        try {
            const resp = await apiFetch('/api/tools/examples');
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            const data = await resp.json();
            state.toolExamples = data.examples || {};
        } catch (err) {
            console.error('Failed to load tool examples:', err);
            state.toolExamples = {};
        }
    }

    function applyToolExample(name) {
        const example = state.toolExamples[name];
        if (!example) {
            toast('No example for "' + name + '" — add ' + name + '.json to Tools-Examples', 'error');
            return;
        }
        els.toolNameInput.value = name;
        els.toolArgsInput.value = JSON.stringify(example.args, null, 2);
        els.toolOutput.textContent = example.note
            ? 'Example loaded (' + example.note + ') — press Run tool.'
            : 'Example loaded — press Run tool.';
    }

    async function resetToolExamples() {
        if (!window.confirm(
            'Reset Tools-Examples to the bundled defaults?\n' +
            'Your edits in that directory will be lost.')) return;
        try {
            const resp = await apiFetch('/api/tools/examples/reset', { method: 'POST' });
            const data = await resp.json();
            if (!resp.ok) throw new Error((data.error && data.error.message) || ('HTTP ' + resp.status));
            state.toolExamples = data.examples || {};
            toast('Examples reset (' + Object.keys(state.toolExamples).length + ' tools)', 'ok');
        } catch (err) {
            toast('Examples reset failed: ' + err.message, 'error');
        }
    }

    function setToolExamplesOn(on) {
        // Tools and Skills examples share the freed Response-column space —
        // only one runner side panel can be out at a time.
        if (on && state.skillExamplesOn) setSkillExamplesOn(false);
        state.toolExamplesOn = on;
        els.toolExamplesToggle.checked = on;
        els.toolsPanel.classList.toggle('examples-on', on);
        try { localStorage.setItem('kucatoo_tool_examples', on ? '1' : '0'); } catch (e) {}
        moveToolRunner(on);
    }

    // Examples mode layout: the Response column hides (CSS .examples-active)
    // and the examples bar + runner + output move into the #toolRunCol side
    // panel to the right of the console column. A comment marker remembers
    // their original spot inside the tools tab so they can move back.
    let toolRunnerHomeMarker = null;
    function moveToolRunner(out) {
        if (!els.toolRunCol || !els.toolRunBody) return;
        const appMain = document.getElementById('appMain');
        const nodes = [els.toolExamplesBar, els.toolRunner, els.toolOutput];
        if (out) {
            if (!toolRunnerHomeMarker) {
                toolRunnerHomeMarker = document.createComment('tool-runner-home');
                els.toolExamplesBar.parentNode.insertBefore(
                    toolRunnerHomeMarker, els.toolExamplesBar);
            }
            nodes.forEach((n) => els.toolRunBody.appendChild(n));
            els.toolRunCol.hidden = false;
            if (appMain) appMain.classList.add('examples-active');
        } else {
            if (toolRunnerHomeMarker && toolRunnerHomeMarker.parentNode) {
                nodes.forEach((n) => toolRunnerHomeMarker.parentNode.insertBefore(
                    n, toolRunnerHomeMarker));
            }
            els.toolRunCol.hidden = true;
            if (appMain) appMain.classList.remove('examples-active');
        }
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

    // ------------------------------------------------------------- Sites panel
    // Sites-action spinner: same rainbow badge, independent timer so it never
    // clashes with the main query loader or the skill runner's.
    function showSitesLoader() {
        if (!els.sitesLoaderOverlay) return;
        els.sitesLoaderOverlay.hidden = false;
        state.sitesLoaderStartedAt = performance.now();
        els.sitesLoaderTimer.textContent = '0.0s';
        if (state.sitesLoaderTimerId) clearInterval(state.sitesLoaderTimerId);
        state.sitesLoaderTimerId = setInterval(() => {
            const sec = (performance.now() - state.sitesLoaderStartedAt) / 1000;
            els.sitesLoaderTimer.textContent = sec.toFixed(1) + 's';
        }, 100);
    }

    function hideSitesLoader() {
        if (!els.sitesLoaderOverlay) return;
        els.sitesLoaderOverlay.hidden = true;
        if (state.sitesLoaderTimerId) {
            clearInterval(state.sitesLoaderTimerId);
            state.sitesLoaderTimerId = null;
        }
    }

    // Hide the operator's local-sites registry + fly VM list from a signed-in
    // CUSTOMER (Clerk): they see only "My instances", never the operator's
    // projects or the full fly app list. Elements are marked .operator-only.
    function applyOperatorVisibility() {
        const isOp = !!state.isOperator;
        document.querySelectorAll('.operator-only').forEach((el) => {
            el.hidden = !isOp;
        });
        if (els.operatorBadge) {
            els.operatorBadge.hidden = !isOp;
        }
    }

    async function loadSites() {
        showSitesLoader();
        try {
            // The local-sites registry + fly VM list are operator-only; a
            // customer skips them and only loads their own instances.
            if (state.isOperator) {
                const resp = await apiFetch('/api/sites');
                if (!resp.ok) throw new Error('HTTP ' + resp.status);
                const data = await resp.json();
                renderSites(data.sites || []);
                loadFlyApps();
            }
            loadInstances();
        } catch (err) {
            console.error('Failed to load sites:', err);
            if (state.isOperator) {
                els.sitesList.innerHTML = '<div class="model-meta">Failed to load sites.</div>';
            }
        } finally {
            hideSitesLoader();
        }
    }

    function renderSites(sites) {
        if (!sites.length) {
            els.sitesList.innerHTML = '<div class="model-meta">No sites in the registry.</div>';
            return;
        }
        const fragment = document.createDocumentFragment();
        sites.forEach((s) => {
            const row = document.createElement('div');
            row.className = 'site-row';
            const stageBadges = ['dev', 'beta', 'prod'].map((st) =>
                '<span class="site-stage-badge' + (s.stages.includes(st) ? ' present' : '') +
                '">' + st + '</span>').join('');
            row.innerHTML =
                '<span class="site-status' + (s.running ? ' on' : '') + '" title="' +
                    (s.running ? 'port answers' : 'offline') + '"></span>' +
                '<span class="site-name">' + escapeHtml(s.name) + '</span>' +
                '<span class="site-meta" title="' + escapeHtml(s.path) + '">' +
                    escapeHtml(s.group || '') + (s.port ? ' :' + s.port : '') +
                    (s.prod_ref ? ' prod@' + escapeHtml(s.prod_ref) : '') + '</span>' +
                stageBadges;
            if (s.exists) {
                const cb = document.createElement('input');
                cb.type = 'checkbox';
                cb.className = 'site-backup-check';
                cb.dataset.name = s.name;
                cb.title = 'Select for backup';
                row.insertBefore(cb, row.firstChild);
            }
            const mkBtn = (label, title, fn) => {
                const b = document.createElement('button');
                b.className = 'btn';
                b.textContent = label;
                b.title = title;
                b.addEventListener('click', fn);
                row.appendChild(b);
            };
            if (s.exists && s.port) {
                /* Process control stays blocked for Kucatoo-Code itself (the
                   running server must not kill its own port); worktree staging
                   (+beta/+prod/Promote) is safe for self, so it is allowed. */
                if (!s.self) {
                    if (s.running) mkBtn('Stop', 'Stop the process on port ' + s.port, () => stopSite(s));
                    else mkBtn('Start', 'Run ' + s.command + ' in ' + s.path, () => startSite(s));
                    mkBtn('Log', 'Show the launch log', () => showSiteLog(s));
                }
                if (!s.stages.includes('beta'))
                    mkBtn('+beta', 'Create the beta worktree', () => createWorktree(s, 'beta'));
                if (!s.stages.includes('prod'))
                    mkBtn('+prod', 'Create the prod worktree', () => createWorktree(s, 'prod'));
                mkBtn('Promote', 'Tag dev HEAD and point prod at the tag', () => promoteSite(s));
            }
            fragment.appendChild(row);
        });
        els.sitesList.innerHTML = '';
        els.sitesList.appendChild(fragment);
    }

    function showSitesOutput(text) {
        els.sitesOutput.hidden = false;
        els.sitesOutput.textContent = text;
    }

    async function siteAction(s, url, body, confirmMsg) {
        if (confirmMsg && !window.confirm(confirmMsg)) return;
        showSitesOutput((body.action || url.split('/').pop()) + ' ' + s.name + '…');
        showSitesLoader();
        try {
            const resp = await apiFetch(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            const data = await resp.json();
            showSitesOutput(JSON.stringify(data, null, 2));
            if (!resp.ok || !data.ok) toast((data.error || 'Action failed'), 'error');
            else toast(s.name + ': done', 'ok');
        } catch (err) {
            showSitesOutput('error: ' + err.message);
            toast('Request failed: ' + err.message, 'error');
        } finally {
            hideSitesLoader();
        }
        loadSites();
    }

    function startSite(s) {
        siteAction(s, '/api/sites/start', { name: s.name });
    }
    function stopSite(s) {
        siteAction(s, '/api/sites/stop', { name: s.name },
                   'Stop ' + s.name + ' (kills the process on port ' + s.port + ')?');
    }
    function createWorktree(s, stage) {
        siteAction(s, '/api/sites/worktree', { name: s.name, stage: stage });
    }
    function promoteSite(s) {
        const tag = window.prompt('Tag dev HEAD as (e.g. v1.0.0) and point prod at it:', '');
        if (!tag) return;
        siteAction(s, '/api/sites/promote', { name: s.name, tag: tag.trim() },
                   'Tag ' + s.name + ' dev HEAD as ' + tag.trim() + ' and promote to prod?');
    }
    async function showSiteLog(s) {
        showSitesOutput('loading log…');
        showSitesLoader();
        try {
            const resp = await apiFetch('/api/sites/log?name=' + encodeURIComponent(s.name));
            const data = await resp.json();
            showSitesOutput((data.lines || []).join('\n') || '(log is empty)');
        } catch (err) {
            showSitesOutput('error: ' + err.message);
        } finally {
            hideSitesLoader();
        }
    }

    async function runSitesBackup() {
        const names = [...els.sitesList.querySelectorAll('.site-backup-check:checked')]
            .map((cb) => cb.dataset.name);
        if (!names.length) {
            showSitesOutput('Nothing selected — tick the checkbox on each site to back up.');
            toast('No sites selected for backup', 'error');
            return;
        }
        if (!window.confirm(
            'Mirror the selected sites to D:\\Backups\\Kucatoo (robocopy /MIR)?\n\n' +
            names.join('\n'))) return;
        showSitesOutput('running backup for: ' + names.join(', ') + '… (can take a few minutes)');
        showSitesLoader();
        try {
            const resp = await apiFetch('/api/sites/backup', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ names: names }),
            });
            const data = await resp.json();
            const text = (data.jobs || []).map((j) =>
                j.job + ': ' + (j.ok ? 'ok' : 'FAILED') + ' (rc=' + j.rc + ')\n' + j.tail
            ).join('\n\n');
            showSitesOutput(text || JSON.stringify(data, null, 2));
            toast(data.ok ? 'Backup complete' : 'Backup had failures', data.ok ? 'ok' : 'error');
        } catch (err) {
            showSitesOutput('error: ' + err.message);
            toast('Backup request failed: ' + err.message, 'error');
        } finally {
            hideSitesLoader();
        }
    }

    // ------------------------------------------------------ Fly.io client VMs
    function setFlyStatus(text, kind, title) {
        if (!els.flyStatus) return;
        if (!text) { els.flyStatus.hidden = true; return; }
        els.flyStatus.hidden = false;
        els.flyStatus.textContent = text;
        els.flyStatus.className = 'fly-status ' +
            (kind === 'ok' ? 'badge-ok' : kind === 'error' ? 'badge-error' : 'badge-info');
        els.flyStatus.title = title || '';
    }

    async function loadFlyApps() {
        if (!els.flyAppsList) return;
        try {
            const resp = await apiFetch('/api/fly/apps');
            const data = await resp.json();
            if (data.cli === 'missing') {
                els.flyAppsList.innerHTML =
                    '<div class="model-meta">flyctl not found on this machine.</div>';
                return;
            }
            if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            renderFlyApps(data.apps || []);
        } catch (err) {
            console.error('Failed to load fly apps:', err);
            els.flyAppsList.innerHTML =
                '<div class="model-meta">Failed to load fly apps: ' +
                escapeHtml(err.message) + '</div>';
        }
    }

    function renderFlyApps(apps) {
        if (!apps.length) {
            els.flyAppsList.innerHTML = '<div class="model-meta">No fly.io apps.</div>';
            return;
        }
        const fragment = document.createDocumentFragment();
        apps.forEach((a) => {
            const row = document.createElement('div');
            row.className = 'site-row';
            const tierBits = a.tier
                ? ' · <strong>' + escapeHtml(a.tier) + '</strong>' +
                  (a.memory_mb ? ' ' + escapeHtml(String(a.memory_mb)) + ' MB' : '') +
                  (a.volume_gb ? ' / ' + escapeHtml(String(a.volume_gb)) + ' GB' : '')
                : '';
            row.innerHTML =
                '<span class="site-name">' + escapeHtml(a.display_name || a.name) + '</span>' +
                '<span class="site-meta">' +
                    (a.display_name ? escapeHtml(a.name) + ' · ' : '') +
                    escapeHtml(a.status || '') +
                    tierBits +
                    (a.customer ? ' · ' + escapeHtml(a.customer) : '') +
                    (a.client_status === 'pending_deletion'
                        ? ' · ⏳ pending deletion'
                          + (a.deletion_scheduled_at ? ' ' + escapeHtml(String(a.deletion_scheduled_at)) : '')
                        : '') +
                    (a.latest_deploy ? ' · deployed ' + escapeHtml(a.latest_deploy) : '') +
                    (a.created_at ? ' · created ' + escapeHtml(a.created_at) : '') +
                '</span>';
            const b = document.createElement('button');
            b.className = 'btn';
            b.textContent = 'Destroy';
            b.title = 'Destroy ' + a.name + ' (irreversible)';
            b.addEventListener('click', () => destroyFlyApp(a));
            row.appendChild(b);
            if (a.tier) {
                const tb = document.createElement('button');
                tb.className = 'btn';
                tb.textContent = 'Tier';
                tb.title = 'Change tier (memory / disk / image) for ' + a.name;
                tb.addEventListener('click', () => changeFlyTier(a));
                row.appendChild(tb);
            }
            fragment.appendChild(row);
        });
        els.flyAppsList.innerHTML = '';
        els.flyAppsList.appendChild(fragment);
    }

    // -------------------------------------------------- My instances (customer)
    async function loadInstances() {
        if (!els.instancesBody) return;
        try {
            const resp = await apiFetch('/api/instances');
            const data = await resp.json();
            if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            state.instances = data.instances || [];
        } catch (err) {
            state.instances = [];
            els.instancesBody.innerHTML = '';
            els.instancesEmpty.hidden = false;
            els.instancesEmpty.textContent = 'Failed to load instances: ' + err.message;
            return;
        }
        renderInstances();
    }

    function renderInstances() {
        if (!els.instancesBody) return;
        const q = (els.instancesSearch ? els.instancesSearch.value : '').trim().toLowerCase();
        const tier = els.instancesTierFilter ? els.instancesTierFilter.value : '';
        const rows = (state.instances || []).filter((it) => {
            if (tier && it.tier !== tier) return false;
            if (!q) return true;
            return [it.display_name, it.name, it.slug, it.url, it.custom_domain, it.tier, it.status]
                .join(' ').toLowerCase().includes(q);
        });
        els.instancesEmpty.hidden = rows.length > 0;
        const frag = document.createDocumentFragment();
        rows.forEach((it) => {
            const h = it.health || {};
            const dot = '<span class="health-dot" style="background:' +
                (h.ok ? '#22c55e' : '#ef4444') + ';" title="' +
                escapeHtml(h.detail || (h.ok ? 'up' : 'down')) + '"></span>';
            const openUrl = it.custom_domain ? ('https://' + it.custom_domain) : (it.url || '');
            const open = openUrl
                ? '<a class="btn" href="' + escapeHtml(openUrl) + '" target="_blank" rel="noopener">Open</a>'
                : '';
            const urlCell = it.url
                ? '<a href="' + escapeHtml(it.url) + '" target="_blank" rel="noopener">' +
                  escapeHtml(it.url.replace('https://', '')) + '</a>'
                : '—';
            const tr = document.createElement('tr');
            tr.innerHTML =
                '<td>' + dot + '</td>' +
                '<td><strong>' + escapeHtml(it.display_name || it.name || it.slug || '—') + '</strong></td>' +
                '<td>' + escapeHtml(it.tier || '—') +
                (it.region ? ' <span style="color:#94a0b8;">(' + escapeHtml(it.region) + ')</span>' : '') + '</td>' +
                '<td>' + urlCell + '</td>' +
                '<td>' + (it.custom_domain ? escapeHtml(it.custom_domain) : '—') + '</td>' +
                '<td>' + escapeHtml(it.status || '—') + '</td>' +
                '<td class="instance-actions">' + open +
                (it.subscription_id
                    ? ' <button type="button" class="btn" data-rename="' +
                      escapeHtml(it.subscription_id) + '" data-current="' +
                      escapeHtml(it.display_name || '') + '">Rename</button>'
                    : '') + '</td>';
            frag.appendChild(tr);
        });
        els.instancesBody.innerHTML = '';
        els.instancesBody.appendChild(frag);
        els.instancesBody.querySelectorAll('[data-rename]').forEach((b) => {
            b.addEventListener('click', () =>
                renameInstance(b.dataset.rename, b.dataset.current));
        });
    }

    async function renameInstance(subscriptionId, currentName) {
        const name = window.prompt('Rename this instance:', currentName || '');
        if (name === null) return;
        try {
            const resp = await apiFetch('/api/instances/rename', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ subscription_id: subscriptionId, display_name: name }),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            toast('Instance renamed', 'ok');
            loadInstances();
        } catch (err) {
            toast('Rename failed: ' + err.message, 'error');
        }
    }

    async function createInstance(tier, displayName, region) {
        try {
            const token = (window.crypto && crypto.randomUUID)
                ? crypto.randomUUID() : String(Date.now());
            const body = { tier: tier, idempotency_token: token };
            if (displayName && displayName.trim()) body.display_name = displayName.trim();
            if (region && region.trim()) body.region = region.trim();
            const resp = await apiFetch('/api/instances/create', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            window.open(data.checkout_url, '_blank', 'noopener');
            toast('Checkout opened — complete payment to provision the instance.', 'ok');
        } catch (err) {
            toast('Create failed: ' + err.message, 'error');
        }
    }

    async function showInstanceCreateDialog() {
        const regions = await loadFlyRegions();
        const overlay = document.createElement('div');
        overlay.style.cssText =
            'position:fixed;inset:0;z-index:1000;display:grid;place-items:center;' +
            'background:rgba(4,8,18,0.72);backdrop-filter:blur(4px);';
        const panel = document.createElement('div');
        panel.style.cssText =
            'background:#101828;border:1px solid rgba(255,255,255,0.14);border-radius:14px;' +
            'padding:1.25rem;width:min(24rem,92vw);color:#eaf0fb;font-family:inherit;';
        panel.innerHTML =
            '<h3 style="margin:0 0 0.3rem;">Create an instance</h3>' +
            '<p style="margin:0 0 0.9rem;color:#94a0b8;font-size:0.85rem;">Choose a tier. ' +
            'You will be sent to Stripe to start a new subscription.</p>';
        const nameInput = document.createElement('input');
        nameInput.type = 'text';
        nameInput.maxLength = 60;
        nameInput.placeholder = 'Name this instance (optional) — e.g. "Acme storefront"';
        nameInput.style.cssText =
            'width:100%;margin-bottom:0.9rem;padding:0.5rem 0.6rem;box-sizing:border-box;' +
            'background:#0b1222;border:1px solid rgba(255,255,255,0.16);border-radius:8px;' +
            'color:#eaf0fb;font-family:inherit;';
        panel.appendChild(nameInput);

        const regionLabel = document.createElement('label');
        regionLabel.style.cssText =
            'display:block;margin-bottom:0.9rem;color:#94a0b8;font-size:0.85rem;';
        regionLabel.textContent = 'Region ';
        const regionSel = document.createElement('select');
        regionSel.style.cssText =
            'background:#0b1222;color:#eaf0fb;border:1px solid rgba(255,255,255,0.16);' +
            'border-radius:8px;padding:0.35rem 0.5rem;font-family:inherit;';
        (regions.regions || []).forEach((r) => {
            const opt = document.createElement('option');
            opt.value = r.code;
            opt.textContent = r.label + ' (' + r.code + ')';
            if (r.code === (regions.default || 'fra')) opt.selected = true;
            regionSel.appendChild(opt);
        });
        regionLabel.appendChild(regionSel);
        panel.appendChild(regionLabel);

        [
            {tier: 'micro', label: 'Micro', desc: '256 MB · BYOK only'},
            {tier: 'basic', label: 'Basic', desc: '512 MB · Flash included'},
            {tier: 'plus', label: 'Plus', desc: '1 GB · Flash + Pro'},
            {tier: 'pro', label: 'Pro', desc: '2 GB · Flash + Pro'},
        ].forEach((t) => {
            const b = document.createElement('button');
            b.className = 'btn';
            b.style.cssText = 'display:block;width:100%;margin-bottom:0.5rem;text-align:left;';
            b.innerHTML = '<strong>' + escapeHtml(t.label) + '</strong>' +
                ' <span style="color:#94a0b8;">— ' + escapeHtml(t.desc) + '</span>';
            b.addEventListener('click', () => {
                overlay.remove();
                createInstance(t.tier, nameInput.value, regionSel.value);
            });
            panel.appendChild(b);
        });
        const cancel = document.createElement('button');
        cancel.className = 'btn';
        cancel.style.cssText = 'display:block;width:100%;';
        cancel.textContent = 'Cancel';
        cancel.addEventListener('click', () => overlay.remove());
        panel.appendChild(cancel);
        overlay.appendChild(panel);
        document.body.appendChild(overlay);
    }

    async function pollFlyDeploy(name) {
        // Poll the background deploy until done/failed; the badge carries the
        // outcome (plus the memory-resize note) and the log tail on failure.
        for (;;) {
            await new Promise((resolve) => setTimeout(resolve, 3000));
            try {
                const resp = await apiFetch('/api/fly/provision-status/' +
                    encodeURIComponent(name));
                const data = await resp.json();
                if (!resp.ok || !data.ok) return;
                if (data.deploy === 'running') {
                    setFlyStatus(name + ': deploying…', 'info');
                    continue;
                }
                if (data.deploy === 'done') {
                    setFlyStatus(name + ': deployed', 'ok', data.memory_note || undefined);
                } else {
                    setFlyStatus(name + ': deploy failed', 'error',
                                  (data.log_tail || []).join('\n'));
                }
                return;
            } catch (err) {
                setFlyStatus(name + ': status check failed', 'error', err.message);
                return;
            }
        }
    }

    // ---- Tier + volume deploy dialog (§2 of the hosting plan) ---------
    let flyTiersCache = null;
    async function loadFlyTiers() {
        if (flyTiersCache) return flyTiersCache;
        try {
            const resp = await apiFetch('/api/settings/tiers');
            const data = await resp.json();
            flyTiersCache = (resp.ok && data.ok && data.tiers) ? data.tiers : null;
        } catch (err) {
            flyTiersCache = null;
        }
        if (!flyTiersCache) {
            // Fallback catalog so the dialog still renders when the owner
            // endpoint is unavailable — resolve_tier enforces every gate
            // server-side regardless.
            flyTiersCache = [
                {tier: 'micro', label: 'Micro', memory_mb: 256, image_tag: 'kucatoo-code:slim',
                 volumes_gb: [1, 2, 3, 5], volume_gb: 1, price_gated: true, enabled: true},
                {tier: 'basic', label: 'Basic', memory_mb: 512, image_tag: 'kucatoo-code:slim',
                 volumes_gb: [1, 2, 3, 5], volume_gb: 2, price_gated: true, enabled: true},
                {tier: 'plus', label: 'Plus', memory_mb: 1024, image_tag: 'kucatoo-code:full',
                 volumes_gb: [1, 2, 3, 5], volume_gb: 3, price_gated: true, enabled: true},
                {tier: 'pro', label: 'Pro', memory_mb: 2048, image_tag: 'kucatoo-code:full',
                 volumes_gb: [1, 2, 3, 5], volume_gb: 5, price_gated: true, enabled: false},
            ];
        }
        return flyTiersCache;
    }

    let flyRegionsCache = null;
    async function loadFlyRegions() {
        if (flyRegionsCache) return flyRegionsCache;
        try {
            const resp = await apiFetch('/api/fly/regions');
            const data = await resp.json();
            flyRegionsCache = (resp.ok && data.ok && data.regions) ? data : null;
        } catch (err) {
            flyRegionsCache = null;
        }
        if (!flyRegionsCache) {
            // Fallback list so the dropdown still renders if the endpoint is
            // unavailable — resolve_tier/_resolve_region enforce server-side.
            flyRegionsCache = {
                default: 'fra',
                regions: [
                    { code: 'fra', label: 'Frankfurt, Germany' },
                    { code: 'ams', label: 'Amsterdam, Netherlands' },
                    { code: 'lhr', label: 'London, United Kingdom' },
                    { code: 'iad', label: 'Ashburn, Virginia (US)' },
                    { code: 'sin', label: 'Singapore, Singapore' },
                    { code: 'syd', label: 'Sydney, Australia' },
                ],
            };
        }
        return flyRegionsCache;
    }

    function regionSelectHtml(regions, defaultRegion, id) {
        let html = '<select id="' + id + '" style="margin-left:0.4rem;background:#0b1226;' +
            'color:#eaf0fb;border:1px solid rgba(255,255,255,0.2);border-radius:6px;' +
            'padding:0.2rem 0.4rem;">';
        (regions || []).forEach((r) => {
            html += '<option value="' + escapeHtml(r.code) + '"' +
                (r.code === (defaultRegion || 'fra') ? ' selected' : '') + '>' +
                escapeHtml(r.label) + ' (' + escapeHtml(r.code) + ')</option>';
        });
        html += '</select>';
        return html;
    }

    function showFlyDeployDialog(tiers, regions) {
        return new Promise((resolve) => {
            const overlay = document.createElement('div');
            overlay.style.cssText =
                'position:fixed;inset:0;z-index:1000;display:grid;place-items:center;' +
                'background:rgba(4,8,18,0.72);backdrop-filter:blur(4px);';
            const panel = document.createElement('div');
            panel.style.cssText =
                'background:#101828;border:1px solid rgba(255,255,255,0.14);border-radius:14px;' +
                'padding:1.25rem;width:min(26rem,92vw);color:#eaf0fb;' +
                'font-family:inherit;max-height:86vh;overflow:auto;';
            let html = '<h3 style="margin:0 0 0.2rem;">Deploy a client site</h3>' +
                '<p style="margin:0 0 0.9rem;color:#94a0b8;font-size:0.85rem;">' +
                'Tier = image + memory. Disk can grow later, never shrink.</p>';
            html += '<div style="display:grid;gap:0.5rem;margin-bottom:0.9rem;">';
            tiers.forEach((t) => {
                const off = !t.enabled;
                const gated = !off && t.price_gated;
                const disabled = off || gated;
                html += '<label style="display:flex;gap:0.5rem;align-items:flex-start;' +
                    (disabled ? 'opacity:0.5;' : 'cursor:pointer;') + '">' +
                    '<input type="radio" name="flyTier" value="' + escapeHtml(t.tier) + '"' +
                    (disabled ? ' disabled' : '') +
                    (t.tier === 'basic' ? ' checked' : '') +
                    ' style="margin-top:0.2rem;">' +
                    '<span><strong>' + escapeHtml(t.label) + '</strong>' +
                    ' — ' + escapeHtml(String(t.memory_mb)) + ' MB · ' + escapeHtml(t.image_tag) +
                    (off ? ' · <em>toggled off</em>'
                         : (gated ? ' · <em>price not configured</em>' : '')) +
                    '</span></label>';
            });
            html += '</div>';
            html += '<label style="display:block;margin-bottom:0.7rem;color:#94a0b8;font-size:0.85rem;">' +
                'Disk size <select id="flyVolume" style="margin-left:0.4rem;background:#0b1226;' +
                'color:#eaf0fb;border:1px solid rgba(255,255,255,0.2);border-radius:6px;' +
                'padding:0.2rem 0.4rem;"></select></label>';
            html += '<label style="display:block;margin-bottom:0.9rem;color:#94a0b8;font-size:0.85rem;">' +
                'App slug <input id="flySlug" value="kucatoo-client-" style="margin-left:0.4rem;' +
                'width:12rem;background:#0b1226;color:#eaf0fb;border:1px solid rgba(255,255,255,0.2);' +
                'border-radius:6px;padding:0.2rem 0.4rem;"></label>';
            html += '<label style="display:block;margin-bottom:0.9rem;color:#94a0b8;font-size:0.85rem;">' +
                'Client (email/customer id) <input id="flyCustomer" placeholder="optional when billing is off" ' +
                'style="margin-left:0.4rem;width:13rem;background:#0b1226;color:#eaf0fb;border:1px solid ' +
                'rgba(255,255,255,0.2);border-radius:6px;padding:0.2rem 0.4rem;"></label>';
            html += '<label style="display:block;margin-bottom:0.9rem;color:#94a0b8;font-size:0.85rem;">' +
                'Region ' + regionSelectHtml((regions || {}).regions, (regions || {}).default, 'flyRegion') +
                '</label>';
            html += '<div style="display:flex;gap:0.6rem;justify-content:flex-end;">' +
                '<button class="btn" id="flyCancel" type="button">Cancel</button>' +
                '<button class="btn btn-primary" id="flyDeploy" type="button">Deploy</button></div>';
            panel.innerHTML = html;
            overlay.appendChild(panel);
            document.body.appendChild(overlay);

            const radios = Array.from(panel.querySelectorAll('input[name="flyTier"]'));
            const volumeSel = panel.querySelector('#flyVolume');
            const chosenTier = () => {
                const picked = radios.find((r) => r.checked);
                return tiers.find((t) => t.tier === (picked ? picked.value : null)) || null;
            };
            function fillVolumes(t) {
                volumeSel.innerHTML = '';
                (t.volumes_gb || [t.volume_gb || 2]).forEach((v) => {
                    const opt = document.createElement('option');
                    opt.value = String(v);
                    opt.textContent = v + ' GB';
                    if (v === (t.volume_gb || 2)) opt.selected = true;
                    volumeSel.appendChild(opt);
                });
            }
            radios.forEach((r) => r.addEventListener('change', () => {
                const t = tiers.find((x) => x.tier === r.value);
                if (t) fillVolumes(t);
            }));
            // Default: Basic when enabled; otherwise the first deployable tier.
            let current = chosenTier();
            if (!current) {
                current = tiers.find((t) => t.enabled && !t.price_gated);
                if (current) {
                    const radio = radios.find((r) => r.value === current.tier);
                    if (radio) radio.checked = true;
                } else {
                    current = tiers[0];
                }
            }
            fillVolumes(current);

            function close(result) {
                overlay.remove();
                resolve(result);
            }
            panel.querySelector('#flyCancel').addEventListener('click', () => close(null));
            panel.querySelector('#flyDeploy').addEventListener('click', () => {
                const t = chosenTier();
                if (!t) return;
                close({
                    tier: t.tier,
                    volume_gb: volumeSel.value,
                    name: panel.querySelector('#flySlug').value,
                    customer: panel.querySelector('#flyCustomer').value,
                    region: panel.querySelector('#flyRegion').value,
                });
            });
            overlay.addEventListener('click', (e) => { if (e.target === overlay) close(null); });
        });
    }

    async function provisionFlyApp() {
        const tiers = await loadFlyTiers();
        const regions = await loadFlyRegions();
        const choice = await showFlyDeployDialog(tiers || [], regions);
        if (!choice) return;
        const slug = (choice.name || '').trim();
        if (!slug) { toast('App slug is required', 'error'); return; }
        showSitesLoader();
        setFlyStatus(slug + ': creating app + volume…', 'info');
        try {
            const resp = await apiFetch('/api/fly/provision', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    name: slug,
                    tier: choice.tier,
                    volume_gb: choice.volume_gb,
                    customer: (choice.customer || '').trim() || undefined,
                    region: (choice.region || '').trim() || undefined,
                }),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) {
                setFlyStatus('Provision failed', 'error', data.error || '');
                toast(data.error || 'Provision failed', 'error');
                return;
            }
            if (data.deploy === 'done') {
                // REST path provisions synchronously.
                setFlyStatus(data.name + ': deployed (' + data.tier + ')', 'ok');
            } else {
                toast(data.name + ': created, deploying (' + data.tier + ')…', 'ok');
                setFlyStatus(data.name + ': deploying (' + data.tier + ')…', 'info');
                await pollFlyDeploy(data.name);
            }
            loadFlyApps();
        } catch (err) {
            setFlyStatus('Provision failed', 'error', err.message);
            toast('Provision request failed: ' + err.message, 'error');
        } finally {
            hideSitesLoader();
            loadFlyApps();
        }
    }

    // ---- Tier change dialog (§3 upgrade/downgrade) -------------------
    function showFlyTierDialog(tiers, current) {
        return new Promise((resolve) => {
            const overlay = document.createElement('div');
            overlay.style.cssText =
                'position:fixed;inset:0;z-index:1000;display:grid;place-items:center;' +
                'background:rgba(4,8,18,0.72);backdrop-filter:blur(4px);';
            const panel = document.createElement('div');
            panel.style.cssText =
                'background:#101828;border:1px solid rgba(255,255,255,0.14);border-radius:14px;' +
                'padding:1.25rem;width:min(26rem,92vw);color:#eaf0fb;' +
                'font-family:inherit;max-height:86vh;overflow:auto;';
            let html = '<h3 style="margin:0 0 0.2rem;">Change tier — ' +
                escapeHtml(current.name) + '</h3>' +
                '<p style="margin:0 0 0.9rem;color:#94a0b8;font-size:0.85rem;">Current: ' +
                escapeHtml(current.tier || '?') +
                (current.memory_mb ? ' · ' + escapeHtml(String(current.memory_mb)) + ' MB' : '') +
                (current.volume_gb ? ' · ' + escapeHtml(String(current.volume_gb)) + ' GB' : '') +
                '. Disk can grow, never shrink.</p>';
            html += '<div style="display:grid;gap:0.5rem;margin-bottom:0.9rem;">';
            tiers.forEach((t) => {
                const disabled = !t.enabled || t.price_gated;
                html += '<label style="display:flex;gap:0.5rem;align-items:flex-start;' +
                    (disabled ? 'opacity:0.5;' : 'cursor:pointer;') + '">' +
                    '<input type="radio" name="flyTierChange" value="' + escapeHtml(t.tier) + '"' +
                    (disabled ? ' disabled' : '') +
                    (t.tier === current.tier ? ' checked' : '') +
                    ' style="margin-top:0.2rem;">' +
                    '<span><strong>' + escapeHtml(t.label) + '</strong>' +
                    ' — ' + escapeHtml(String(t.memory_mb)) + ' MB · ' + escapeHtml(t.image_tag) +
                    (t.price_gated ? ' · <em>price not configured</em>' : '') +
                    '</span></label>';
            });
            html += '</div>';
            html += '<label style="display:block;margin-bottom:0.9rem;color:#94a0b8;font-size:0.85rem;">' +
                'Disk size <select id="flyTierVolume" style="margin-left:0.4rem;background:#0b1226;' +
                'color:#eaf0fb;border:1px solid rgba(255,255,255,0.2);border-radius:6px;' +
                'padding:0.2rem 0.4rem;"></select></label>';
            html += '<div style="display:flex;gap:0.6rem;justify-content:flex-end;">' +
                '<button class="btn" id="flyTierCancel" type="button">Cancel</button>' +
                '<button class="btn btn-primary" id="flyTierApply" type="button">Change tier</button></div>';
            panel.innerHTML = html;
            overlay.appendChild(panel);
            document.body.appendChild(overlay);

            const radios = Array.from(panel.querySelectorAll('input[name="flyTierChange"]'));
            const volumeSel = panel.querySelector('#flyTierVolume');
            const chosenTier = () => {
                const picked = radios.find((r) => r.checked);
                return tiers.find((t) => t.tier === (picked ? picked.value : null)) || null;
            };
            function fillVolumes(t) {
                volumeSel.innerHTML = '';
                const min = current.volume_gb || 1;
                const offered = (t.volumes_gb || [t.volume_gb || 2]).filter((v) => v >= min);
                const choices = offered.length ? offered : [min];
                choices.forEach((v) => {
                    const opt = document.createElement('option');
                    opt.value = String(v);
                    opt.textContent = v + ' GB';
                    if (v === (current.volume_gb || t.volume_gb || 2)) opt.selected = true;
                    volumeSel.appendChild(opt);
                });
            }
            radios.forEach((r) => r.addEventListener('change', () => {
                const t = tiers.find((x) => x.tier === r.value);
                if (t) fillVolumes(t);
            }));
            let cur = chosenTier();
            if (!cur) {
                cur = tiers.find((t) => t.enabled && !t.price_gated) || tiers[0];
                const rr = radios.find((r) => r.value === cur.tier);
                if (rr) rr.checked = true;
            }
            fillVolumes(cur);
            function close(result) {
                overlay.remove();
                resolve(result);
            }
            panel.querySelector('#flyTierCancel').addEventListener('click', () => close(null));
            panel.querySelector('#flyTierApply').addEventListener('click', () => {
                const t = chosenTier();
                if (!t) return;
                close({ tier: t.tier, volume_gb: volumeSel.value });
            });
            overlay.addEventListener('click', (e) => { if (e.target === overlay) close(null); });
        });
    }

    async function changeFlyTier(a) {
        const tiers = await loadFlyTiers();
        const choice = await showFlyTierDialog(tiers || [], a);
        if (!choice) return;
        showSitesLoader();
        setFlyStatus(a.name + ': changing tier…', 'info');
        try {
            const resp = await apiFetch('/api/fly/change-tier', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: a.name, tier: choice.tier,
                                       volume_gb: choice.volume_gb }),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) {
                setFlyStatus('Tier change failed', 'error', data.error || '');
                toast(data.error || 'Tier change failed', 'error');
                return;
            }
            const health = data.health
                ? (data.health.ok ? 'healthy (' + data.health.detail + ')'
                                  : 'health check: ' + data.health.detail)
                : '';
            setFlyStatus(a.name + ': tier → ' + data.new.tier, 'ok',
                         (data.notes || []).join('\n') +
                         (data.billing_note ? '\n' + data.billing_note : '') +
                         (health ? '\n' + health : ''));
            toast(a.name + ': now ' + data.new.tier + (health ? ' · ' + health : ''), 'ok');
        } catch (err) {
            setFlyStatus('Tier change failed', 'error', err.message);
            toast('Tier change request failed: ' + err.message, 'error');
        } finally {
            hideSitesLoader();
            loadFlyApps();
        }
    }

    async function destroyFlyApp(a) {
        const name = typeof a === 'string' ? a : a.name;
        const isClient = typeof a === 'object' && !!(a.tier || a.customer);
        if (isClient) {
            // Termination safeguards (§4): backup + soft-delete + audit.
            if (!window.confirm('Terminate ' + name + '?\n\nThis backs up the ' +
                'site data to Drive, suspends the VM, and destroys it after ' +
                'the 7-day window. Irreversible.')) return;
            const confirmName = window.prompt('Type the app name to confirm termination:', '');
            if (confirmName === null) return;
            let reason = window.prompt(
                'Reason (required when the subscription is still active — leave blank otherwise):', '');
            if (reason === null) return;
            reason = reason.trim();
            showSitesLoader();
            setFlyStatus(name + ': terminating…', 'info');
            const send = (override) => apiFetch('/api/fly/terminate', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: name, confirm: confirmName,
                                       reason: reason, override: override }),
            });
            try {
                let resp = await send(false);
                let data = await resp.json();
                if (!resp.ok && data.requires_override) {
                    reason = window.prompt('Active subscription — override requires a written reason:', '');
                    if (reason === null || !reason.trim()) {
                        toast('Termination cancelled', 'error');
                        return;
                    }
                    reason = reason.trim();
                    resp = await send(true);
                    data = await resp.json();
                }
                if (!resp.ok || !data.ok) {
                    setFlyStatus('Termination failed', 'error', data.error || '');
                    toast(data.error || 'Termination failed', 'error');
                    return;
                }
                const extra = ((data.backup && data.backup.ok) ? 'backup ✓ · ' : '') +
                    (data.suspended ? 'suspended · ' : '') +
                    'destroy ' + escapeHtml(data.deletion_scheduled_at || '');
                setFlyStatus(name + ': pending deletion', 'ok', extra);
                toast(name + ': pending deletion — destroy at ' +
                      data.deletion_scheduled_at, 'ok');
            } catch (err) {
                setFlyStatus('Termination failed', 'error', err.message);
                toast('Termination request failed: ' + err.message, 'error');
            } finally {
                hideSitesLoader();
                loadFlyApps();
            }
            return;
        }
        // Immediate destroy — only for resources without a client row.
        if (!window.confirm('Destroy fly.io app ' + name + '? This is irreversible.')) return;
        const confirmName = window.prompt('Type the app name to confirm destroy:', '');
        if (confirmName === null) return;
        showSitesLoader();
        setFlyStatus(name + ': destroying…', 'info');
        try {
            const resp = await apiFetch('/api/fly/destroy', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ app: name, confirm: confirmName }),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) {
                setFlyStatus('Destroy failed', 'error', data.error || '');
                toast(data.error || 'Destroy failed', 'error');
            } else {
                setFlyStatus(name + ': destroyed', 'ok');
                toast(name + ': destroyed', 'ok');
            }
        } catch (err) {
            setFlyStatus('Destroy failed', 'error', err.message);
            toast('Destroy request failed: ' + err.message, 'error');
        } finally {
            hideSitesLoader();
            loadFlyApps();
        }
    }

    // ------------------------------------------------------------- Auth / guests
    async function loadAuthMe() {
        try {
            const resp = await apiFetch('/api/auth/me');
            if (!resp.ok) return;
            const data = await resp.json();
            state.userRole = data.role || null;
            state.isOperator = !!data.is_operator;
            applyOperatorVisibility();
            state.trial = data.trial || null;
            state.subscriber = data.subscriber || null;
            updateTrialBadge(state.trial);
            updateSubscriberBadge(state.subscriber);
            if (state.trial) {
                // Re-render now that the trial model lock is known (models
                // may have loaded before /api/auth/me resolved).
                renderModels();
                if (state.activeModel && trialModelLocked(state.activeModel)
                        && state.models[TRIAL_MODEL_ID]) {
                    selectModel(TRIAL_MODEL_ID);
                }
            }
            if (!els.roleBadge) return;
            if (state.userRole) {
                els.roleBadge.hidden = false;
                els.roleBadge.textContent = state.userRole === 'owner'
                    ? (data.email || 'owner') : state.userRole;
                els.roleBadge.classList.toggle('owner', state.userRole === 'owner');
                // Owner/token: badge doubles as a shortcut to the guest-links
                // card on the Status tab.
                if (state.userRole !== 'guest') {
                    els.roleBadge.style.cursor = 'pointer';
                    els.roleBadge.title = 'Your access role — click for guest access links';
                    els.roleBadge.addEventListener('click', () => {
                        activateTab('status');
                        if (els.guestsCard) {
                            els.guestsCard.scrollIntoView({ behavior: 'smooth', block: 'start' });
                        }
                    });
                }
            }
            if (state.userRole === 'guest') {
                ['visionBtn', 'videoBtn'].forEach((id) => {
                    const el = document.getElementById(id);
                    if (el) el.hidden = true;
                });
                updateQuotaBadge(data.guest);
                if (els.guestsCard) els.guestsCard.hidden = true;
            } else if ((state.userRole === 'owner' || state.userRole === 'token') && els.guestsCard) {
                els.guestsCard.hidden = false;
                loadGuests();
            }
        } catch (err) { /* auth display is best-effort */ }
    }

    function updateQuotaBadge(usage) {
        if (!els.quotaBadge) return;
        if (!usage) { els.quotaBadge.hidden = true; return; }
        const qLeft = Math.max(0, usage.max_queries - usage.queries_used);
        const tLeft = Math.max(0, usage.max_tokens - usage.tokens_used);
        els.quotaBadge.hidden = false;
        els.quotaBadge.textContent =
            'guest: ' + qLeft + '/' + usage.max_queries + ' queries, ' +
            Math.round(tLeft / 1000) + 'k/' + Math.round(usage.max_tokens / 1000) + 'k tokens left';
        els.quotaBadge.title = 'Guest link expires ' + usage.expires_at;
    }

    function updateTrialBadge(trial) {
        if (!els.quotaBadge) return;
        if (!trial) { els.quotaBadge.hidden = true; return; }
        const qLeft = Math.max(0, trial.max_queries - trial.queries_used);
        const cLeft = Math.max(0, trial.max_credits - trial.credits_used);
        els.quotaBadge.hidden = false;
        els.quotaBadge.textContent =
            'trial: ' + qLeft + '/' + trial.max_queries + ' queries, ' +
            cLeft + '/' + trial.max_credits + ' credits left';
        els.quotaBadge.title = 'Trial expires ' + trial.expires_at +
            ' — click to upgrade, or add your own provider keys in Settings';
        // Trial user → checkout (buy a plan); subscriber → Customer Portal.
        makeQuotaBadgeClickable(window.PAY_HUB_URL || 'https://pay.kucatoo.ai');
    }

    function fmtGB(bytes) {
        return (bytes / (1024 * 1024 * 1024)).toFixed(1);
    }

    function updateSubscriberBadge(sub) {
        if (!els.quotaBadge) return;
        if (!sub) { els.quotaBadge.hidden = true; return; }
        els.quotaBadge.hidden = false;
        const bw = sub.egress_allowance_bytes
            ? ' · bandwidth ' + fmtGB(sub.egress_bytes) + '/' +
              fmtGB(sub.egress_allowance_bytes) + ' GB'
            : '';
        const bwFlag = sub.over_bandwidth ? ' — BW EXCEEDED'
            : (sub.bandwidth_warn ? ' — BW LOW' : '');
        if (sub.cap_credits <= 0) {
            els.quotaBadge.textContent =
                sub.tier + ': BYOK only — add your own provider keys' + bwFlag;
            els.quotaBadge.title = 'Your plan has no included credits' +
                (bw ? bw : '') + ' — click to manage your plan';
            makeQuotaBadgeClickable('/api/billing/manage');
            return;
        }
        const pct = Math.min(100, Math.round(sub.credits_used / sub.cap_credits * 100));
        els.quotaBadge.textContent =
            sub.tier + ': ' + pct + '% of ' + sub.cap_credits + ' credits' +
            (sub.over_cap ? ' — EXHAUSTED' : ' (' + sub.credits_left + ' left)') +
            bwFlag;
        els.quotaBadge.title = sub.credits_used + ' of ' + sub.cap_credits +
            ' credits this month (1 credit = $0.01 of included model usage)' +
            (bw ? bw : '') +
            ' — click to manage your plan, or add your own provider keys in Settings';
        makeQuotaBadgeClickable('/api/billing/manage');
    }

    function makeQuotaBadgeClickable(url) {
        if (!els.quotaBadge) return;
        els.quotaBadge.style.cursor = 'pointer';
        els.quotaBadge.onclick = () => {
            if (url === '/api/billing/manage') {
                openBillingPortal();
            } else {
                window.open(url || window.PAY_HUB_URL || 'https://pay.kucatoo.ai',
                            '_blank', 'noopener');
            }
        };
    }

    // Open the Stripe Customer Portal by fetching the brokered URL with the
    // Clerk JWT attached (apiFetch), then navigating — a plain window.open /
    // href can't carry the Authorization header and would 401.
    async function openBillingPortal() {
        try {
            const resp = await apiFetch('/api/billing/manage');
            const data = await resp.json();
            if (!resp.ok || !data.ok || !data.portal_url) {
                throw new Error(data.error || ('HTTP ' + resp.status));
            }
            window.open(data.portal_url, '_blank', 'noopener');
        } catch (err) {
            toast('Could not open billing portal: ' + err.message, 'error');
        }
    }

    async function loadGuests() {
        try {
            const resp = await apiFetch('/api/guests');
            if (!resp.ok) return;
            const data = await resp.json();
            renderGuests(data.guests || []);
        } catch (err) { /* owner-only card; fail quiet */ }
    }

    function renderGuests(list) {
        if (!els.guestsList) return;
        if (!list.length) {
            els.guestsList.innerHTML = '<div class="model-meta">No guest links yet.</div>';
            return;
        }
        els.guestsList.innerHTML = '';
        list.forEach((g) => {
            const row = document.createElement('div');
            row.className = 'guest-row';
            const status = g.revoked ? 'revoked' : (g.expired ? 'expired' : 'active');
            row.innerHTML =
                '<span class="guest-label">' + escapeHtml(g.label || '(no label)') + '</span>' +
                '<span class="guest-usage">' + g.queries_used + '/' + g.max_queries + ' queries, ' +
                Math.round(g.tokens_used / 1000) + 'k/' + Math.round(g.max_tokens / 1000) +
                'k tokens · expires ' + escapeHtml(g.expires_at.slice(0, 10)) + '</span>' +
                '<span class="' + (status === 'active' ? 'guest-usage' : 'guest-expired') + '">' +
                status + '</span>';
            const copyBtn = document.createElement('button');
            copyBtn.className = 'btn';
            copyBtn.textContent = 'Copy link';
            copyBtn.addEventListener('click', () => {
                copyToClipboard(location.origin + '/?token=' + g.token, 'Guest link');
            });
            row.appendChild(copyBtn);
            if (status === 'active') {
                const revokeBtn = document.createElement('button');
                revokeBtn.className = 'btn';
                revokeBtn.textContent = 'Revoke';
                revokeBtn.addEventListener('click', async () => {
                    await apiFetch('/api/guests/' + encodeURIComponent(g.token) + '/revoke',
                        { method: 'POST' });
                    loadGuests();
                });
                row.appendChild(revokeBtn);
            }
            els.guestsList.appendChild(row);
        });
    }

    async function createGuest() {
        const body = {
            label: els.guestLabelInput.value.trim(),
            days: parseInt(els.guestDaysInput.value, 10) || undefined,
            max_queries: parseInt(els.guestQueriesInput.value, 10) || undefined,
            max_tokens: parseInt(els.guestTokensInput.value, 10) || undefined,
        };
        try {
            const resp = await apiFetch('/api/guests', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) { toast('Create failed: ' + (data.error || resp.status), 'error'); return; }
            copyToClipboard(data.link, 'Guest link');
            toast('Guest link created and copied', 'ok');
            els.guestLabelInput.value = '';
            loadGuests();
        } catch (err) {
            toast('Create failed: ' + err.message, 'error');
        }
    }

    // ------------------------------------------------------------- Memory panel
    async function loadMemoryStatus() {
        // Surface embedding degradation (keyword-grade fallback) near the
        // query box so semantic results are not silently trusted.
        try {
            const resp = await apiFetch('/api/memory/stats');
            if (!resp.ok) return;
            const data = await resp.json();
            const el = els.memoryDegraded;
            if (!el) return;
            if (data.embedding_degraded) {
                el.textContent = '⚠ Embeddings degraded (provider: ' +
                    (data.embedding_provider || 'none') +
                    ') — recall is keyword-grade, not semantic.';
                el.hidden = false;
            } else {
                el.hidden = true;
            }
        } catch (err) { /* status hint is best-effort */ }
    }

    async function recallMemory() {
        const query = els.memoryQueryInput.value.trim();
        if (!query) { toast('Enter a query', 'error'); return; }
        els.memoryResults.innerHTML = '<div class="model-meta">recalling…</div>';
        loadMemoryStatus();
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
                '<div class="skill-name" data-skill="' + escapeHtml(s.id) + '">' + escapeHtml(s.name || s.id) +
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
        showSkillLoader();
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
        } finally {
            hideSkillLoader();
        }
    }

    // Fetch the skill example map from the server (seeds
    // from the app's examples/ home (no workspace copies)). Best-effort.
    async function loadSkillExamples() {
        try {
            const resp = await apiFetch('/api/skills/examples');
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            const data = await resp.json();
            state.skillExamples = data.examples || {};
        } catch (err) {
            console.error('Failed to load skill examples:', err);
            state.skillExamples = {};
        }
    }

    function applySkillExample(id) {
        const example = state.skillExamples[id];
        if (!example) {
            toast('No example for "' + id + '" — add ' + id + '.json to examples/skills', 'error');
            return;
        }
        els.skillIdInput.value = id;
        els.skillParamsInput.value = JSON.stringify(example.args, null, 2);
        els.skillOutput.textContent = example.note
            ? 'Example loaded (' + example.note + ') — press Run skill.'
            : 'Example loaded — press Run skill.';
    }

    async function resetSkillExamples() {
        if (!window.confirm(
            'Reset examples/skills to the bundled defaults?\n' +
            'Your edits in that directory will be lost.')) return;
        try {
            const resp = await apiFetch('/api/skills/examples/reset', { method: 'POST' });
            const data = await resp.json();
            if (!resp.ok) throw new Error((data.error && data.error.message) || ('HTTP ' + resp.status));
            state.skillExamples = data.examples || {};
            toast('Skill examples reset (' + Object.keys(state.skillExamples).length + ' skills)', 'ok');
        } catch (err) {
            toast('Skill examples reset failed: ' + err.message, 'error');
        }
    }

    function setSkillExamplesOn(on) {
        // Tools and Skills examples share the freed Response-column space —
        // only one runner side panel can be out at a time.
        if (on && state.toolExamplesOn) setToolExamplesOn(false);
        state.skillExamplesOn = on;
        els.skillExamplesToggle.checked = on;
        els.skillsPanel.classList.toggle('examples-on', on);
        try { localStorage.setItem('kucatoo_skill_examples', on ? '1' : '0'); } catch (e) {}
        moveSkillRunner(on);
    }

    // Same Examples-mode layout as the tool runner: the Response column
    // hides (CSS .skill-examples-active) and the examples bar + runner +
    // output move into the #skillRunCol side panel.
    let skillRunnerHomeMarker = null;
    function moveSkillRunner(out) {
        if (!els.skillRunCol || !els.skillRunBody) return;
        const appMain = document.getElementById('appMain');
        const nodes = [els.skillExamplesBar, els.skillRunner, els.skillOutput];
        if (out) {
            if (!skillRunnerHomeMarker) {
                skillRunnerHomeMarker = document.createComment('skill-runner-home');
                els.skillExamplesBar.parentNode.insertBefore(
                    skillRunnerHomeMarker, els.skillExamplesBar);
            }
            nodes.forEach((n) => els.skillRunBody.appendChild(n));
            els.skillRunCol.hidden = false;
            if (appMain) appMain.classList.add('skill-examples-active');
        } else {
            if (skillRunnerHomeMarker && skillRunnerHomeMarker.parentNode) {
                nodes.forEach((n) => skillRunnerHomeMarker.parentNode.insertBefore(
                    n, skillRunnerHomeMarker));
            }
            els.skillRunCol.hidden = true;
            if (appMain) appMain.classList.remove('skill-examples-active');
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
        els.serverStatusDot.classList.toggle('booting', kind === 'booting');
        els.serverStatusDot.title = tooltip;
    }

    async function pollServerStatus() {
        // Remote deployments hide the controls (KUCATOO_REMOTE=1) — never
        // probe 127.0.0.1:5001 there: it would be the visitor's machine.
        if (els.serverControlGroup && els.serverControlGroup.hidden) return;
        try {
            const resp = await apiFetch(MANAGER_BASE + '/server/status');
            const data = await resp.json();
            if (data.running && data.managed) {
                const ageSecs = (Date.now() / 1000) - (data.started_at || 0);
                if (ageSecs < 15) {
                    setServerDot('booting',
                        `server booting (pid ${data.pid}, port ${data.port})`);
                } else {
                    setServerDot('running',
                        `server running (pid ${data.pid}, port ${data.port})`);
                }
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
        // Files/Sites/Usage/Status tabs: widen the console column at the
        // prompt/response columns' expense; restore the default layout on
        // other tabs.
        const appMain = document.getElementById('appMain');
        if (appMain) {
            appMain.classList.toggle('files-active', name === 'files' || name === 'sites' || name === 'status');
            appMain.classList.toggle('usage-active', name === 'usage' || name === 'audio');
        }
        state.activeConsoleTab = name;
        if (name === 'sites') loadSites();
        if (name === 'history') loadHistory();
        if (name === 'memory') loadMemoryStatus();
        if (name === 'usage') refreshUsage();
        if (name === 'audio') loadAudioTab();
        if (name === 'files') {
            resetFileViewer();
            loadFilesDir(state.filesPath);
        }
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
        if (els.voiceConnectBtn) els.voiceConnectBtn.addEventListener('click', toggleVoiceChat);
        if (els.voiceChatVoice) {
            els.voiceChatVoice.addEventListener('change', () => {
                audio.settings.tts_voice = els.voiceChatVoice.value;
                persistAudioSettings();
            });
        }
        if (els.voiceChatVerbosity) {
            els.voiceChatVerbosity.addEventListener('change', () => {
                audio.settings.voice_verbosity = els.voiceChatVerbosity.value;
                persistAudioSettings();
            });
        }
        if (els.voiceChatModel) {
            els.voiceChatModel.addEventListener('change', () => {
                audio.settings.voice_model = els.voiceChatModel.value;
                persistAudioSettings();
                populateVoiceChatVoices();  // re-filter for turbo vs full
                // Show/hide language selectors for LiveTranslate.
                const isTranslate = els.voiceChatModel.value.includes('livetranslate');
                if (els.voiceChatSrcLang) els.voiceChatSrcLang.hidden = !isTranslate;
                if (els.voiceChatTgtLang) els.voiceChatTgtLang.hidden = !isTranslate;
                if (els.voiceLangArrow) els.voiceLangArrow.hidden = !isTranslate;
                // Voice selector stays visible for all models (LiveTranslate
                // also accepts the voice parameter).
            });
        }
        if (els.voiceChatFilter) {
            els.voiceChatFilter.addEventListener('input', populateVoiceChatVoices);
        }
        els.clearTraceBtn.addEventListener('click', clearTrace);
        els.saveTraceBtn.addEventListener('click', saveTraceToFile);
        els.analyzeTraceBtn.addEventListener('click', openTraceAnalysis);
        // Newer markup: guard so a stale cached page (pre-restart) still works.
        if (els.analyzeResponseBtn) {
            els.analyzeResponseBtn.addEventListener('click', openResponseAnalysis);
            els.analyzeSeriesBtn.addEventListener('click', openSeriesAnalysis);
            els.includeTraceChk.addEventListener('change', runResponseAnalysis);
        }
        els.closeTracePanelBtn.addEventListener('click', () => {
            els.traceAnalysisPanel.hidden = true;
        });
        els.traceQuestionSendBtn.addEventListener('click', sendTraceQuestion);
        els.traceQuestionInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') sendTraceQuestion();
        });
        els.traceModelSelect.addEventListener('change', onTraceModelChange);
        els.copyTraceAnalysisBtn.addEventListener('click', copyTraceAnalysis);
        els.saveTraceAnalysisBtn.addEventListener('click', saveTraceAnalysis);
        populateTraceModelSelect();
        els.promptTraceToggleBtn.addEventListener('click', () => {
            const toTrace = !state.showTrace;
            if (toTrace) els.promptInput.value = '';
            setPromptTraceView(toTrace);
        });

        // Mid-run instruction injection: queue text into the live agent.
        if (els.injectBtn && els.injectInput) {
            els.injectBtn.addEventListener('click', sendInject);
            els.injectInput.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') sendInject();
            });
        }

        // Mid-run auto-approve: flip the flag on the live agent so the next
        // gated tool call (write_file / execute_python) picks it up. When
        // idle the checkbox only feeds the next request body, as before.
        if (els.autoApproveToggle) {
            els.autoApproveToggle.addEventListener('change', () => {
                if (!state.isStreaming || state.mode !== 'agent') return;
                apiFetch('/api/agent/auto-approve', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        session_id: state.sessionId,
                        enabled: els.autoApproveToggle.checked,
                    }),
                }).then((resp) => {
                    if (!resp.ok) throw new Error('HTTP ' + resp.status);
                }).catch((err) => {
                    toast('Auto-approve toggle failed: ' + err.message, 'error');
                });
            });
        }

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

        // Phase 4: explicit Stop and Restart actions while running.
        if (els.stopQueryBtn) {
            els.stopQueryBtn.addEventListener('click', stopQuery);
        }
        if (els.restartQueryBtn) {
            els.restartQueryBtn.addEventListener('click', restartQuery);
        }

        // Pre-flight banner actions.
        if (els.preflightSwitchBtn) {
            els.preflightSwitchBtn.addEventListener('click', () => {
                const suggest = state.preflightPending;
                if (suggest) applyPreflightSuggestion(suggest);
                hidePreflightBanner();
                doRunQuery();
            });
        }
        if (els.preflightAsIsBtn) {
            els.preflightAsIsBtn.addEventListener('click', () => {
                hidePreflightBanner();
                doRunQuery();
            });
        }
        if (els.preflightDismissBtn) {
            els.preflightDismissBtn.addEventListener('click', hidePreflightBanner);
        }
        if (els.preflightIgnoreCb) {
            els.preflightIgnoreCb.addEventListener('change', () => {
                state.preflightIgnore = els.preflightIgnoreCb.checked;
                if (state.preflightIgnore) hidePreflightBanner();
            });
        }
        if (els.tightenPromptBtn) {
            els.tightenPromptBtn.addEventListener('click', tightenPrompt);
        }
        if (els.tightenApplyBtn) {
            els.tightenApplyBtn.addEventListener('click', () => {
                els.promptInput.value = els.tightenText.value;
                els.tightenReview.hidden = true;
                els.promptInput.focus();
                toast('Tightened prompt applied.', 'ok');
            });
        }
        if (els.tightenDismissBtn) {
            els.tightenDismissBtn.addEventListener('click', () => {
                els.tightenReview.hidden = true;
            });
        }
        els.pauseBtn.addEventListener('click', () => setPaused(!state.isPaused));
        els.newSessionBtn.addEventListener('click', startNewSession);
        initDictation();
        initVoiceCommands();
        initSpeak();
        initAlertToggles();
        // Load audio settings on page init (not just when the Audio tab is
        // opened) so the 🔊 speak button knows the provider before the tab
        // is visited. Restore from localStorage first (instant), then sync
        // from the server (authoritative).
        loadAudioSettingsEarly();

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
                thinking: els.thinkingBody ? els.thinkingBody.textContent.trim() : '',
            }, 'Response'));
        if (els.feedbackUpBtn) {
            els.feedbackUpBtn.addEventListener('click', () => submitFeedback('up'));
            els.feedbackDownBtn.addEventListener('click', () => submitFeedback('down'));
        }
        if (els.promptSaveDirLink)
            els.promptSaveDirLink.addEventListener('click', () => openSaveDir('prompts'));
        if (els.responseSaveDirLink)
            els.responseSaveDirLink.addEventListener('click', () => openSaveDir('responses'));

        // Console tabs
        els.consoleTabs.forEach((t) =>
            t.addEventListener('click', () => activateTab(t.dataset.tab)));

        // Tools
        els.runToolBtn.addEventListener('click', runTool);
        els.toolExamplesToggle.addEventListener('change', () =>
            setToolExamplesOn(els.toolExamplesToggle.checked));
        els.resetToolExamplesBtn.addEventListener('click', resetToolExamples);
        // Sites
        if (els.sitesRefreshBtn) {
            els.sitesRefreshBtn.addEventListener('click', loadSites);
            els.sitesBackupBtn.addEventListener('click', runSitesBackup);
        }
        if (els.flyRefreshBtn) {
            els.flyRefreshBtn.addEventListener('click', loadFlyApps);
            els.flyProvisionBtn.addEventListener('click', provisionFlyApp);
        }
        if (els.instancesSearch) {
            els.instancesSearch.addEventListener('input', renderInstances);
            els.instancesTierFilter.addEventListener('change', renderInstances);
            els.instancesCreateBtn.addEventListener('click', showInstanceCreateDialog);
            els.instancesManageBtn.addEventListener('click', openBillingPortal);
        }
        if (els.guestCreateBtn) {
            els.guestCreateBtn.addEventListener('click', createGuest);
        }

        // Memory
        els.recallBtn.addEventListener('click', recallMemory);
        els.rememberBtn.addEventListener('click', rememberFact);
        els.memoryQueryInput.addEventListener('keydown', (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                e.preventDefault();
                recallMemory();
            }
        });
        els.memoryStoreInput.addEventListener('keydown', (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                e.preventDefault();
                rememberFact();
            }
        });

        // Skills
        els.runSkillBtn.addEventListener('click', runSkill);
        els.skillExamplesToggle.addEventListener('change', () =>
            setSkillExamplesOn(els.skillExamplesToggle.checked));
        els.resetSkillExamplesBtn.addEventListener('click', resetSkillExamples);
        // Examples mode: clicking a skill name fills the runner (delegated —
        // the list re-renders from innerHTML on every loadSkills()).
        els.skillList.addEventListener('click', (ev) => {
            if (!state.skillExamplesOn) return;
            const nameEl = ev.target.closest('.skill-name');
            if (!nameEl || !els.skillList.contains(nameEl)) return;
            applySkillExample(nameEl.dataset.skill);
        });

        // Status
        els.refreshStatusBtn.addEventListener('click', refreshStatus);

        // History
        els.refreshHistoryBtn.addEventListener('click', loadHistory);

        // Usage
        if (els.refreshUsageBtn) {
            els.refreshUsageBtn.addEventListener('click', refreshUsage);
        }
        if (els.usageExportBtn) {
            els.usageExportBtn.addEventListener('click', exportUsageTsv);
        }
        if (els.usageLoadMoreBtn) {
            els.usageLoadMoreBtn.addEventListener('click', () => loadUsage(false));
        }

        // Server controls
        if (els.serverStartBtn) {
            els.serverStartBtn.addEventListener('click', () => serverAction('start'));
            els.serverStopBtn.addEventListener('click', () => serverAction('stop'));
            els.serverRestartBtn.addEventListener('click', () => serverAction('restart'));
        }

        // Context files: drop zone + workspace file picker
        bindDropZone();
        if (els.attachFileBtn) {
            els.attachFileBtn.addEventListener('click', openFilePicker);
        }
        if (els.filePickerDialog) {
            els.filePickerClose.addEventListener('click', closeFilePicker);
            els.fpCancelBtn.addEventListener('click', closeFilePicker);
            els.fpAttachBtn.addEventListener('click', attachPickedFiles);
            els.filePickerDialog.addEventListener('click', (e) => {
                if (e.target === els.filePickerDialog) closeFilePicker();
            });
        }

        // Workspaces
        if (els.workspaceSelect) {
            els.workspaceSelect.addEventListener('change', () => {
                if (state.wsMode === 'projects') {
                    const p = state.projects.find(
                        (x) => x.path === els.workspaceSelect.value);
                    if (p && !p.active) activateProject(p.path, p.name);
                    return;
                }
                const ws = state.workspaces.find(
                    (w) => w.name === els.workspaceSelect.value);
                if (ws && !ws.active) activateWorkspace(ws.path, ws.name);
            });
            els.wsModeWorkspacesBtn.addEventListener('click', () =>
                setWsMode('workspaces'));
            els.wsModeProjectsBtn.addEventListener('click', () =>
                setWsMode('projects'));
            els.workspaceNewBtn.addEventListener('click', () => {
                if (state.wsMode === 'projects') createProject();
                else createWorkspace();
            });
            els.workspaceSubdirBtn.addEventListener('click', activateSubdir);
            if (els.workspaceTreeBtn) {
                els.workspaceTreeBtn.addEventListener('click', (e) => {
                    e.stopPropagation();
                    if (els.workspaceTreePanel.hidden) openWorkspaceTree();
                    else closeWorkspaceTree();
                });
                document.addEventListener('click', (e) => {
                    if (!els.workspaceTreePanel.hidden &&
                        els.workspaceTreeWrap &&
                        !els.workspaceTreeWrap.contains(e.target)) {
                        closeWorkspaceTree();
                    }
                });
            }
            els.workspaceStatsBtn.addEventListener('click', () => {
                const panel = els.workspaceStatsPanel;
                panel.hidden = !panel.hidden;
                if (!panel.hidden) refreshWorkspaceStats();
            });
        }

        // Files tab
        bindFilesPanel();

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

    // ------------------------------------------------------------- Dictation
    // Assisted dictation: Web Speech API (Chrome/Edge) streams raw STT into
    // the raw pane; each FINALIZED utterance is cleaned via /api/stt/assist
    // and appended to the interpreted draft. "computer …" utterances (or
    // anything said while Space is held) are edit commands applied to the
    // draft. Never auto-sends — "Use as prompt" commits the draft.
    const dictation = {
        recognition: null,
        active: false,
        commandMode: false,   // Space currently held
        latchUntil: 0,        // grace window (ms ts) after Space is released
        committed: '',        // finalized raw text shown in the raw pane
    };

    function dictationSupported() {
        return !!(window.SpeechRecognition || window.webkitSpeechRecognition);
    }

    function initDictation() {
        if (!els.dictateBtn) return;
        if (!dictationSupported()) {
            // Graceful degradation (e.g. Firefox): keep the button hidden.
            els.dictateBtn.hidden = true;
            return;
        }
        els.dictateBtn.hidden = false;
        els.dictateBtn.addEventListener('click', toggleDictation);
        els.dictationUseBtn.addEventListener('click', useDictationAsPrompt);
        els.dictationClearBtn.addEventListener('click', clearDictation);
        if (els.phraseApplyBtn && els.phraseCancelBtn) {
            els.phraseApplyBtn.addEventListener('click', applyPhraseReview);
            els.phraseCancelBtn.addEventListener('click', exitPhraseReview);
        }
        // Push-to-talk command mode: hold Space OUTSIDE text inputs.
        document.addEventListener('keydown', (e) => {
            if (e.key !== ' ' || e.repeat || !dictation.active) return;
            const t = e.target;
            if (t && (t.tagName === 'TEXTAREA' || t.tagName === 'INPUT' || t.isContentEditable)) return;
            e.preventDefault();
            setCommandMode(true);
        });
        document.addEventListener('keyup', (e) => {
            if (e.key !== ' ') return;
            // Chrome usually delivers the final chunk AFTER Space is
            // released — latch command mode briefly so that utterance is
            // still treated as a command.
            if (dictation.commandMode)
                dictation.latchUntil = Date.now() + 2500;
            setCommandMode(false);
        });
    }

    function setCommandMode(on) {
        dictation.commandMode = on && dictation.active;
        if (els.dictationPanel)
            els.dictationPanel.classList.toggle('command-mode', dictation.commandMode);
        if (els.dictationHint && dictation.active)
            els.dictationHint.textContent = dictation.commandMode
                ? 'Command mode — speak an edit instruction…'
                : 'Say "computer …" for edit commands, or hold Space while speaking.';
    }

    function toggleDictation() {
        if (dictation.active) stopDictation();
        else startDictation();
    }

    function startDictation() {
        // Show the panel FIRST so the UI is live even if recognition
        // startup fails below.
        els.dictationPanel.hidden = false;
        console.log('[dictation] panel shown');

        const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
        const rec = new SR();
        dictation.recognition = rec;
        rec.continuous = true;
        rec.interimResults = true;

        rec.onstart = () => {
            console.log('[dictation] recognition started');
        };
        rec.onresult = (event) => {
            let interim = '';
            for (let i = event.resultIndex; i < event.results.length; i++) {
                const res = event.results[i];
                if (res.isFinal) {
                    console.log('[dictation] final:', res[0].transcript.trim());
                    handleFinalUtterance(res[0].transcript.trim());
                } else {
                    interim += res[0].transcript;
                }
            }
            // Interim results show live in the raw pane, uncommitted.
            els.dictationRaw.value = dictation.committed + interim;
            els.dictationRaw.scrollTop = els.dictationRaw.scrollHeight;
        };
        rec.onerror = (e) => {
            console.log('[dictation] error:', e.error);
            if (e.error === 'no-speech' || e.error === 'aborted') return;
            if (e.error === 'network') {
                toast('Speech service unreachable — Chrome dictation needs '
                    + "access to Google's speech servers (check VPN/firewall)",
                    'error');
            } else {
                toast('Dictation error: ' + e.error, 'error');
            }
            // Fatal errors: stop fully so onend doesn't auto-restart into
            // an infinite error loop.
            const fatal = ['not-allowed', 'network', 'audio-capture',
                'service-not-allowed', 'language-not-supported'];
            if (fatal.includes(e.error)) stopDictation();
        };
        rec.onend = () => {
            console.log('[dictation] ended (active=' + dictation.active + ')');
            // Chrome ends recognition on silence in continuous mode less
            // often than expected, but be safe: restart while active.
            if (dictation.active) {
                try { rec.start(); } catch (_) { /* already started */ }
            }
        };

        try {
            rec.start();
        } catch (err) {
            toast('Could not start dictation: ' + err.message, 'error');
            dictation.recognition = null;
            return;
        }
        dictation.active = true;
        els.dictateRecDot.hidden = false;
        setCommandMode(false);
        // Dictation owns the mic now — suspend the always-listening
        // recognizer (wake commands route through dictation instead).
        syncWakeRecognizer();
        paintVoiceUI('armed', dictation.active && state.voiceWakeArmed
            ? 'listening for "computer"…' : null);
        syncVoiceColumn();
    }

    function stopDictation() {
        dictation.active = false;
        setCommandMode(false);
        if (dictation.recognition) {
            try { dictation.recognition.stop(); } catch (_) { /* ignore */ }
            dictation.recognition = null;
        }
        els.dictateRecDot.hidden = true;
        // Panel stays visible so the user can still edit / Use as prompt.
        // Resume always-listening if it was armed before dictation.
        syncWakeRecognizer();
        paintVoiceUI(state.voiceWakeArmed ? 'armed' : 'off');
        syncVoiceColumn();
    }

    function handleFinalUtterance(text) {
        if (!text) return;
        // Raw pane stays truthful: everything said appears here.
        dictation.committed += text + ' ';
        els.dictationRaw.value = dictation.committed;

        // Persona wake names ("mom …", "dad …"): switch the active voice
        // persona, then continue with the remainder as ordinary dictation
        // content. Persona prefixes carry no command semantics in
        // dictation — "computer …" below keeps those.
        if (window.VC && VC.extractWakeName) {
            const personaName = VC.extractWakeName(text);
            if (personaName && personaName !== 'computer') {
                if (personaName !== state.activePersona) setPersona(personaName);
                text = (VC.extractWake(text) || '').trim();
                if (!text) return;   // bare name: just the switch
            }
        }

        // Edit-command routing (BEFORE anything can reach the draft):
        // Space-hold command mode (latched through the final result) or
        // the "computer" wake word. Commands never enter the draft.
        const commandHeld =
            dictation.commandMode || Date.now() < dictation.latchUntil;
        const wake = /^computer\b[\s,.:;-]*(.*)$/i.exec(text);
        let instruction = null;
        if (commandHeld) {
            instruction = text;
            dictation.latchUntil = 0;  // consume the latch
        } else if (wake) {
            instruction = wake[1].trim();
        }

        if (instruction !== null) {
            // App-wide voice commands get first claim on wake-word
            // utterances ("computer approve", "computer run query"…).
            // Space-held command mode stays reserved for edit
            // instructions, and unmatched wake text falls through to
            // the edit-command flow below — unchanged from before.
            if (!commandHeld && wake && window.VoiceCommands
                    && instruction
                    && routeVoiceCommand(instruction, { unmatchedFeedback: false })) {
                return;  // consumed as an app command
            }
            if (instruction) {
                console.log('[dictation] command:', instruction);
                // Local action commands (no model call): commit the draft
                // to the prompt box, identical to the "Use as prompt"
                // button. The documented command word is "apply prompt"
                // ("use as prompt" proved error-prone for STT).
                const LOCAL_COMMANDS = new Set([
                    'apply prompt', 'apply the prompt',
                    'send it', 'send prompt', 'done',
                ]);
                const normalized = instruction
                    .toLowerCase().replace(/[.!?,;:]+$/, '').trim();
                if (LOCAL_COMMANDS.has(normalized)) {
                    console.log('[dictation] command: apply prompt');
                    useDictationAsPrompt();
                    return;
                }
                // Granular clear commands — unlike the Clear button they
                // keep the panel open and dictation running.
                if (normalized === 'clear draft') {
                    console.log('[dictation] command: clear draft');
                    els.dictationDraft.value = '';
                    toast('Draft cleared', 'ok');
                    return;
                }
                if (normalized === 'clear raw'
                    || normalized === 'clear raw transcript'
                    || normalized === 'clear transcript') {
                    console.log('[dictation] command: clear raw');
                    dictation.committed = '';
                    els.dictationRaw.value = '';
                    toast('Transcript cleared', 'ok');
                    return;
                }
                if (normalized === 'clear prompt') {
                    console.log('[dictation] command: clear prompt');
                    els.promptInput.value = '';
                    toast('Prompt cleared', 'ok');
                    return;
                }
                if (normalized === 'clear all'
                    || normalized === 'clear everything') {
                    console.log('[dictation] command: clear all');
                    els.dictationDraft.value = '';
                    dictation.committed = '';
                    els.dictationRaw.value = '';
                    els.promptInput.value = '';
                    toast('All cleared', 'ok');
                    return;
                }
                toast('Command: ' + instruction, 'ok');
                applyEditInstruction(instruction);
            }
            return;  // commands are not dictation content
        }
        cleanupUtterance(text);
    }

    let sttAssist404Warned = false;

    // POST to the assist endpoint, tolerating old servers (404 with a
    // Flask HTML error page) and non-JSON bodies: both yield null, which
    // callers treat as "fall back to raw text".
    async function sttAssistPost(payload) {
        const resp = await apiFetch('/api/stt/assist', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        if (resp.status === 404) {
            if (!sttAssist404Warned) {
                sttAssist404Warned = true;
                console.warn('[dictation] /api/stt/assist returned 404 — the '
                    + 'running server predates this feature; restart it to '
                    + 'enable AI cleanup (falling back to raw transcript).');
            }
            return null;
        }
        try {
            return await resp.json();
        } catch (err) {
            console.warn('[dictation] non-JSON assist response (' + err
                + ') — falling back to raw transcript.');
            return null;
        }
    }

    async function cleanupUtterance(rawChunk) {
        try {
            const data = await sttAssistPost({ transcript: rawChunk });
            // Cleanup of a new utterance APPENDS to the draft so hand
            // edits are preserved; on fallback the raw chunk is appended.
            const cleaned = (((data && data.text) || rawChunk) + '').trim();
            if (!cleaned) return;
            const cur = els.dictationDraft.value;
            els.dictationDraft.value = cur ? cur.replace(/\s+$/, '') + ' ' + cleaned : cleaned;
        } catch (err) {
            console.warn('[dictation] cleanup request failed:', err);
            const cur = els.dictationDraft.value;
            els.dictationDraft.value = cur ? cur.replace(/\s+$/, '') + ' ' + rawChunk : rawChunk;
        }
    }

    async function applyEditInstruction(instruction) {
        const draft = els.dictationDraft.value;
        try {
            const data = await sttAssistPost({
                instruction: instruction,
                current_draft: draft,
            });
            // Edit instructions REPLACE the draft; on fallback keep it.
            if (data && data.ok && data.text) els.dictationDraft.value = data.text;
            else toast('Edit assist unavailable — draft unchanged', 'error');
        } catch (err) {
            toast('Edit assist failed: ' + err.message, 'error');
        }
    }

    function useDictationAsPrompt() {
        const draft = els.dictationDraft.value.trim();
        if (!draft) { toast('Nothing to use — dictate something first', 'error'); return; }
        els.promptInput.value = draft;
        els.promptInput.focus();
        toast('Draft copied to prompt — review and Run when ready', 'ok');
    }

    // "append prompt" / "prepend prompt": merge the draft into the
    // existing prompt text instead of replacing it (space-joined;
    // an empty prompt box behaves like apply).
    function mergeDraftIntoPrompt(where) {
        const draft = els.dictationDraft.value.trim();
        if (!draft) {
            toast('Nothing to add — dictate something first', 'error');
            return false;
        }
        const cur = els.promptInput.value.trim();
        els.promptInput.value = !cur ? draft
            : where === 'prepend' ? draft + ' ' + cur
            : cur + ' ' + draft;
        els.promptInput.focus();
        return true;
    }

    function clearDictation() {
        exitPhraseReview();
        dictation.committed = '';
        els.dictationRaw.value = '';
        els.dictationDraft.value = '';
        els.dictationPanel.hidden = true;
    }

    // ------------------------------------------------------------- Phrase review
    // "computer review draft" splits the interpreted draft into numbered
    // phrases. The local sentence split always works; the assist model
    // then re-segments and flags likely-stray phrases (pre-unchecked).
    // Selection works by voice ("keep 3 5 8", "remove 2 4", "keep all",
    // "apply review", "cancel review") or by clicking the checkboxes.
    let phraseReview = null;  // { phrases: [{text, stray, keep}] } | null

    function segmentLocally(text) {
        return (String(text).match(/[^.!?\n]+[.!?]*/g) || [])
            .map((s) => s.trim())
            .filter((s) => s.length > 0);
    }

    function renderPhraseReview() {
        if (!phraseReview || !els.phraseReviewList) return;
        els.phraseReviewList.innerHTML = '';
        phraseReview.phrases.forEach((p, i) => {
            const row = document.createElement('label');
            row.className = 'phrase-row'
                + (p.stray ? ' stray' : '') + (p.keep ? ' kept' : '');
            const num = document.createElement('span');
            num.className = 'phrase-num';
            num.textContent = String(i + 1);
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.checked = p.keep;
            cb.addEventListener('change', () => {
                p.keep = cb.checked;
                row.classList.toggle('kept', p.keep);
            });
            const txt = document.createElement('span');
            txt.className = 'phrase-text';
            txt.textContent = p.text;
            row.appendChild(num);
            row.appendChild(cb);
            row.appendChild(txt);
            els.phraseReviewList.appendChild(row);
        });
    }

    async function startPhraseReview() {
        const draft = els.dictationDraft.value.trim();
        if (!draft) {
            voiceError('The draft is empty — dictate something first.');
            return;
        }
        if (els.dictationPanel.hidden) els.dictationPanel.hidden = false;
        // Local split first so the UI is instant; the assist model then
        // re-segments and flags strays (fail-open: local split stays).
        phraseReview = {
            phrases: segmentLocally(draft)
                .map((t) => ({ text: t, stray: false, keep: true })),
        };
        els.dictationDraft.hidden = true;
        els.phraseReviewBox.hidden = false;
        renderPhraseReview();
        paintVoiceUI('armed', 'phrase review — local split, asking the model…');

        try {
            const data = await sttAssistPost({ segment: draft });
            if (phraseReview && data && data.ok
                    && Array.isArray(data.phrases) && data.phrases.length) {
                phraseReview.phrases = data.phrases.map((p) => ({
                    text: String(p.text || '').trim(),
                    stray: !!p.stray,
                    keep: !p.stray,
                })).filter((p) => p.text);
                renderPhraseReview();
                const strays = phraseReview.phrases
                    .filter((p) => p.stray).length;
                paintVoiceUI('armed', strays
                    ? `phrase review — ${strays} possible stray(s) pre-unchecked`
                    : 'phrase review — no strays found');
            } else if (phraseReview) {
                paintVoiceUI('armed',
                    'phrase review — model unavailable, local split');
            }
        } catch (err) {
            console.warn('[phrase-review] segment failed:', err);
        }
    }

    function exitPhraseReview() {
        phraseReview = null;
        if (els.phraseReviewBox) els.phraseReviewBox.hidden = true;
        if (els.dictationDraft) els.dictationDraft.hidden = false;
    }

    function applyPhraseReview() {
        if (!phraseReview) return false;
        const kept = phraseReview.phrases
            .filter((p) => p.keep).map((p) => p.text);
        if (!kept.length) {
            voiceError('Nothing selected — keep at least one phrase.');
            return false;
        }
        els.dictationDraft.value = kept.join(' ');
        exitPhraseReview();
        toast(`Draft updated — kept ${kept.length} phrase(s)`, 'ok');
        return true;
    }

    function requirePhraseReview() {
        if (phraseReview) return true;
        voiceError('Not in phrase review — say "computer review draft" first.');
        return false;
    }

    // ------------------------------------------------------------- Voice commands
    // App-wide voice control on top of the dictation infrastructure.
    // Wake word is "computer" (voice-commands.js does the matching; this
    // section owns the recognizer lifecycle and all side effects).
    //
    // Two listening modes:
    //   - dictation-scoped: while dictating, "computer …" utterances are
    //     routed here first (unmatched ones stay edit instructions).
    //   - always-listening: a separate recognizer armed via the wake
    //     chip, suspended while dictation owns the mic.
    const wake = { recognition: null };
    const VC = window.VoiceCommands || null;

    function voiceSupported() {
        return !!(VC && dictationSupported());
    }

    // ---- UI state painting ----------------------------------------
    // Renders the command sheet from VoiceCommands.CHEAT_SHEET into both
    // the "?" popover and the voice column (single source of truth).
    function renderVoiceCheatSheets() {
        if (!VC || !VC.CHEAT_SHEET) return;
        let html = '<table>';
        for (const group of VC.CHEAT_SHEET) {
            html += '<tr><td colspan="2" class="vc-section">'
                + escapeHtml(group.section) + '</td></tr>';
            for (const row of group.rows) {
                html += '<tr><td>' + escapeHtml(row.cmd) + '</td><td>'
                    + escapeHtml(row.desc) + '</td></tr>';
            }
        }
        html += '</table>';
        if (els.voiceCheatSheetBody) els.voiceCheatSheetBody.innerHTML = html;
        if (els.voiceColSheet) els.voiceColSheet.innerHTML = html;
    }

    // Show/hide the voice column: visible while voice is in use
    // (wake-armed or dictating); the console column hides via the
    // .voice-active grid class.
    function syncVoiceColumn() {
        if (!els.voiceCol) return;
        const on = state.voiceWakeArmed || dictation.active;
        els.voiceCol.hidden = !on;
        const appMain = document.getElementById('appMain');
        if (appMain) appMain.classList.toggle('voice-active', on);
        paintVoiceHelpBtn();
    }

    // The "?" button doubles as the voice cockpit preset/reset toggle —
    // paint whether the voice GUI is currently active.
    function paintVoiceHelpBtn() {
        if (!els.voiceHelpBtn) return;
        const on = state.voiceWakeArmed || dictation.active;
        els.voiceHelpBtn.classList.toggle('active', on);
        els.voiceHelpBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
        els.voiceHelpBtn.title = on
            ? 'Reset voice view (hide dictation GUI, restore model column)'
            : 'Voice commands view: mic + wake-armed + wide command column';
    }

    // Voice cockpit preset/reset (shared by the "?" button and the
    // "reset voice view" voice command). Returns the new active state.
    function toggleVoiceCockpit() {
        if (state.voiceWakeArmed || dictation.active) {
            setVoiceWakeArmed(false);
            if (dictation.active) stopDictation();
            els.dictationPanel.hidden = true;
            setModelHidden(false);
            toast('Voice view reset', 'ok');
        } else {
            setVoiceWakeArmed(true);
            setModelHidden(true);
            startDictation();
            toast('Voice commands on — say "computer …"', 'ok');
        }
        syncVoiceColumn();
        paintVoiceHelpBtn();
        return state.voiceWakeArmed || dictation.active;
    }

    // Hide/show the model column (column 1). When it's hidden the voice
    // column widens into the freed space (see .model-hidden rules).
    function setModelHidden(hidden, opts) {
        state.modelHidden = !!hidden;
        if (!opts || opts.persist !== false) {
            saveLocalPrefs(Object.assign(loadLocalPrefs(), {
                modelHidden: state.modelHidden,
            }));
        }
        const appMain = document.getElementById('appMain');
        if (appMain) appMain.classList.toggle('model-hidden', state.modelHidden);
    }

    function paintVoiceUI(mode, heard, heardIsError) {
        // mode: 'off' | 'armed' | 'captured' | 'executed' | 'rejected'
        if (els.voiceWakeChip) {
            els.voiceWakeChip.className = 'vc-wake-chip'
                + (mode === 'armed' || mode === 'executed' || mode === 'rejected'
                    ? ' armed' : '')
                + (mode === 'captured' ? ' captured' : '');
            els.voiceWakeChip.setAttribute('aria-pressed',
                state.voiceWakeArmed ? 'true' : 'false');
        }
        if (els.voiceWakeLabel) {
            const _p = typeof activePersona === 'function' ? activePersona() : null;
            els.voiceWakeLabel.textContent =
                mode === 'off' ? 'Voice: off'
                : mode === 'captured' ? 'Voice: command…'
                : 'Voice: wake-armed' + (_p ? ' · ' + _p.label : '');
        }
        const showLine = els.voiceStatusLine && !els.dictationPanel.hidden
            && (dictation.active || state.voiceWakeArmed);
        if (els.voiceStatusLine) els.voiceStatusLine.hidden = !showLine;
        if (showLine && els.voiceStatusState) {
            const label =
                mode === 'off' ? 'Off'
                : mode === 'captured' ? 'Command heard'
                : mode === 'executed' ? 'Executed ✓'
                : mode === 'rejected' ? 'Rejected ✗'
                : 'Wake-armed';
            els.voiceStatusState.textContent = label;
            els.voiceStatusState.className = 'vc-state'
                + (mode === 'executed' || mode === 'armed' ? ' ok'
                    : mode === 'rejected' ? ' err' : '');
        }
        if (heard != null && els.voiceStatusHeard) {
            els.voiceStatusHeard.textContent = heard;
            els.voiceStatusHeard.classList.toggle('err', !!heardIsError);
        }
        // Mirror state into the voice column (when it is visible).
        if (els.voiceColState) {
            els.voiceColState.textContent =
                mode === 'off' ? 'Off'
                : mode === 'captured' ? 'Command heard…'
                : 'Wake-armed';
        }
        if (els.voiceColStatusState && els.voiceStatusState) {
            els.voiceColStatusState.textContent = els.voiceStatusState.textContent;
            els.voiceColStatusState.className = els.voiceStatusState.className;
        }
        if (heard != null && els.voiceColStatusHeard) {
            els.voiceColStatusHeard.textContent = heard;
            els.voiceColStatusHeard.classList.toggle('err', !!heardIsError);
        }
    }

    // Transient "captured" flash on the chip, then back to steady state.
    let voiceFlashTimer = null;
    function flashVoiceCaptured() {
        paintVoiceUI('captured');
        clearTimeout(voiceFlashTimer);
        voiceFlashTimer = setTimeout(() => {
            paintVoiceUI(state.voiceWakeArmed || dictation.active ? 'armed' : 'off');
        }, 1500);
    }

    // ---- Feedback ---------------------------------------------------
    function voiceAck(spoken) {
        alertBeep([[990, 0.08]]);        // short ack, respects 🔔
        if (spoken) speakAlert(spoken);  // respects 🗣
    }

    function voiceError(message, heard) {
        alertBeep([[220, 0.2]]);
        toast(message, 'error');
        paintVoiceUI('rejected', heard || message, true);
    }

    // ---- Wake recognizer (always-listening) -------------------------
    // Runs only while armed AND dictation is not owning the mic.
    function syncWakeRecognizer() {
        const want = state.voiceWakeArmed && !dictation.active;
        if (!want && wake.recognition) {
            try { wake.recognition.stop(); } catch (_) { /* ignore */ }
            wake.recognition = null;
            return;
        }
        if (!want || wake.recognition) return;

        const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
        const rec = new SR();
        wake.recognition = rec;
        rec.continuous = true;
        rec.interimResults = false;  // commands only need final results
        rec.onresult = (event) => {
            for (let i = event.resultIndex; i < event.results.length; i++) {
                const res = event.results[i];
                if (res.isFinal) handleWakeUtterance(res[0].transcript.trim());
            }
        };
        rec.onerror = (e) => {
            if (e.error === 'no-speech' || e.error === 'aborted') return;
            if (e.error === 'network') {
                toast('Speech service unreachable — voice commands need '
                    + "access to Google's speech servers (check VPN/firewall)",
                    'error');
            } else if (e.error === 'not-allowed') {
                toast('Microphone blocked — click the lock/tune icon in the '
                    + 'address bar and allow the microphone, then re-arm '
                    + 'voice commands.', 'error');
            } else {
                toast('Voice command error: ' + e.error, 'error');
            }
            // Fatal errors: disarm so onend doesn't restart into a loop.
            const fatal = ['not-allowed', 'network', 'audio-capture',
                'service-not-allowed', 'language-not-supported'];
            if (fatal.includes(e.error)) setVoiceWakeArmed(false);
        };
        rec.onend = () => {
            // Restart while still wanted (same pattern as dictation).
            if (state.voiceWakeArmed && !dictation.active
                    && wake.recognition === rec) {
                try { rec.start(); } catch (_) { /* already started */ }
            }
        };
        try {
            rec.start();
        } catch (err) {
            toast('Could not start voice commands: ' + err.message, 'error');
            wake.recognition = null;
            setVoiceWakeArmed(false);
        }
    }

    function setVoiceWakeArmed(armed, opts) {
        state.voiceWakeArmed = !!armed;
        if (!opts || opts.persist !== false) {
            saveLocalPrefs(Object.assign(loadLocalPrefs(), {
                voiceWakeArmed: state.voiceWakeArmed,
            }));
        }
        syncWakeRecognizer();
        paintVoiceUI(armed || dictation.active ? 'armed' : 'off',
            armed ? 'listening for "computer"…' : null);
        syncVoiceColumn();
    }

    // ---- Utterance routing ------------------------------------------
    // Always-listening path: only wake-prefixed utterances are commands;
    // everything else is ignored (the mic hears the room, not just you).
    function handleWakeUtterance(text) {
        if (!text) return;
        const rest = VC.extractWake(text);
        if (rest === null) return;  // not addressed to the app
        // Addressing a persona name switches the active voice persona.
        const wakeName = VC.extractWakeName ? VC.extractWakeName(text) : 'computer';
        setPersona(wakeName === 'computer' ? null : wakeName);
        flashVoiceCaptured();
        routeVoiceCommand(rest, { unmatchedFeedback: true });
    }

    // Returns true when the utterance was consumed as a voice command
    // (matched, or unmatched-but-reported). With unmatchedFeedback off,
    // an unmatched utterance returns false so the caller can fall back
    // to treating it as a dictation edit instruction.
    function routeVoiceCommand(text, opts) {
        const unmatchedFeedback = !opts || opts.unmatchedFeedback !== false;

        // A pending "are you sure?" gets first crack at the utterance.
        if (state.voiceConfirm) {
            const norm = VC.normalize(text);
            const pending = state.voiceConfirm;
            if (['yes', 'yeah', 'yep', 'confirm', 'sure', 'do it'].includes(norm)) {
                clearVoiceConfirm();
                executeVoiceCommand(pending.id, pending.payload);
                return true;
            }
            clearVoiceConfirm();
            if (['no', 'nope', 'cancel', 'never mind', 'nevermind'].includes(norm)) {
                voiceAck(null);
                paintVoiceUI('armed', 'cancelled');
                return true;
            }
            // Anything else cancels the confirmation and falls through
            // to be matched as a fresh command.
        }

        const match = VC.matchCommand(text);
        if (!match) {
            if (!unmatchedFeedback) return false;
            const guess = VC.suggest(text);
            voiceError(guess
                ? 'Heard "' + text + '" — did you mean "' + guess + '"?'
                : 'Command not recognized: "' + text + '"',
                '"' + text + '" — not a command' + (guess ? ' (did you mean "' + guess + '"?)' : ''));
            return true;
        }

        if (match.confirm) {
            const timer = setTimeout(() => {
                state.voiceConfirm = null;
                paintVoiceUI('armed', 'confirmation expired');
            }, 10000);
            state.voiceConfirm = { id: match.id, payload: match.payload, timer: timer };
            speakAlert((match.ack || 'That') + ' — are you sure? Say yes or no.');
            paintVoiceUI('captured', '"' + text + '" — awaiting "yes"');
            return true;
        }

        executeVoiceCommand(match.id, match.payload, match.ack);
        return true;
    }

    function clearVoiceConfirm() {
        if (state.voiceConfirm && state.voiceConfirm.timer) {
            clearTimeout(state.voiceConfirm.timer);
        }
        state.voiceConfirm = null;
    }

    // ---- Dispatcher: command id -> existing app action --------------
    function executeVoiceCommand(id, payload, ack) {
        console.log('[voice] command:', id, payload || '');
        switch (id) {
            case 'run_query':
                if (state.isStreaming) {
                    voiceError('A query is already running — say "computer stop" first.');
                    return;
                }
                voiceAck(ack || 'Running query.');
                runQuery();
                break;
            case 'stop':
                if (state.isStreaming && state.abortController) {
                    voiceAck(ack || 'Stopped.');
                    state.abortController.abort();
                } else {
                    voiceAck('Nothing is running.');
                }
                break;
            case 'new_session':
                voiceAck(ack || 'New session.');
                startNewSession();
                break;
            case 'approve':
            case 'deny': {
                const pending = state.pendingPermission;
                if (!pending) {
                    voiceError('No approval is waiting right now.');
                    return;
                }
                const approved = id === 'approve';
                voiceAck(ack);
                pending.answer(approved, { viaVoice: true });
                break;
            }
            case 'approve_all':
                if (els.autoApproveToggle) {
                    if (!els.autoApproveToggle.checked) {
                        els.autoApproveToggle.checked = true;
                        els.autoApproveToggle.dispatchEvent(new Event('change'));
                    }
                    voiceAck(ack || 'Auto-approve on.');
                }
                break;
            case 'choose_option': {
                const pendingQ = state.pendingQuestion;
                if (!pendingQ) {
                    voiceError('No question with options is waiting right now.');
                    return;
                }
                if (!pendingQ.choose(payload)) {
                    voiceError('Option ' + payload + ' is not available.');
                    return;
                }
                voiceAck('Option ' + payload + ' chosen.');
                break;
            }
            case 'inject':
                voiceAck(ack || 'Instruction queued.');
                if (state.mode === 'agent') {
                    postInjectText(payload);
                } else {
                    queueDirectInject(payload);
                }
                break;
            case 'read_response': {
                const text = els.responseOutput.value;
                if (!text.trim()) {
                    voiceError('Nothing to read yet.');
                    return;
                }
                voiceAck(null);
                speakResponse(text);
                break;
            }
            case 'read_prompt': {
                const text = els.promptInput.value;
                if (!text.trim()) {
                    voiceError('The prompt is empty.');
                    return;
                }
                voiceAck(null);
                speakResponse(text);
                break;
            }
            case 'stop_reading':
                cancelSpeech();
                voiceAck(null);
                paintVoiceUI('armed', 'speech stopped');
                break;
            case 'agent_mode':
                voiceAck(ack || 'Agent mode.');
                setMode('agent');
                break;
            case 'direct_mode':
                voiceAck(ack || 'Direct mode.');
                setMode('direct');
                break;
            case 'show_trace':
                if (state.mode !== 'agent') {
                    voiceError('The trace is only available in agent mode.');
                    return;
                }
                voiceAck(ack || 'Showing trace.');
                setPromptTraceView(true);
                break;
            case 'hide_trace':
                setPromptTraceView(false);
                voiceAck(ack || 'Trace hidden.');
                break;
            case 'analyze_trace':
                voiceAck(ack || 'Analyzing trace.');
                openTraceAnalysis();
                break;
            case 'stop_listening':
                voiceAck(ack || 'Voice commands off.');
                setVoiceWakeArmed(false);
                break;
            case 'cheat_sheet':
                voiceAck(ack);
                els.voiceCheatSheet.hidden = false;
                break;
            case 'hide_cheat_sheet':
                els.voiceCheatSheet.hidden = true;
                voiceAck(ack);
                break;
            case 'apply_prompt':
                voiceAck(null);
                useDictationAsPrompt();
                break;
            case 'append_prompt':
            case 'prepend_prompt':
                if (mergeDraftIntoPrompt(id === 'prepend_prompt'
                        ? 'prepend' : 'append')) {
                    voiceAck(ack);
                }
                break;
            case 'clear_prompt':
                els.promptInput.value = '';
                voiceAck(ack || 'Prompt cleared.');
                break;
            case 'clear_draft':
                els.dictationDraft.value = '';
                voiceAck(ack || 'Draft cleared.');
                break;
            case 'mic_on':
                if (dictation.active) {
                    voiceAck('Dictation is already on.');
                } else {
                    voiceAck(ack || 'Dictation on.');
                    startDictation();
                }
                break;
            case 'mic_off':
                if (dictation.active) {
                    voiceAck(ack || 'Dictation off.');
                    stopDictation();
                } else {
                    voiceAck('Dictation is already off.');
                }
                break;
            case 'reset_voice_view': {
                const nowOn = toggleVoiceCockpit();
                voiceAck(nowOn ? 'Voice commands on.' : 'Voice view reset.');
                break;
            }
            case 'clear_transcript':
                dictation.committed = '';
                els.dictationRaw.value = '';
                voiceAck(ack || 'Transcript cleared.');
                break;
            case 'remove_duplicate_words': {
                const draft = els.dictationDraft.value;
                if (!draft.trim()) {
                    voiceError('The draft is empty — dictate something first.');
                    return;
                }
                const cleaned = VC.dedupeWords(draft);
                if (cleaned === draft) {
                    voiceAck('No duplicates found.');
                } else {
                    els.dictationDraft.value = cleaned;
                    voiceAck(ack || 'Duplicates removed.');
                }
                break;
            }
            case 'hide_model':
                setModelHidden(true);
                voiceAck(ack || 'Model column hidden.');
                break;
            case 'show_model':
                setModelHidden(false);
                voiceAck(ack || 'Model column shown.');
                break;
            case 'review_draft':
                voiceAck(ack);
                startPhraseReview();
                break;
            case 'keep_all':
                if (!requirePhraseReview()) return;
                phraseReview.phrases.forEach((p) => { p.keep = true; });
                renderPhraseReview();
                voiceAck(ack || 'Keeping everything.');
                break;
            case 'keep_phrases':
            case 'remove_phrases': {
                if (!requirePhraseReview()) return;
                const nums = VC.parseNumberList(payload);
                if (!nums.length) {
                    voiceError('Which phrases? Say e.g. "keep 3 5 and 8".');
                    return;
                }
                const total = phraseReview.phrases.length;
                const valid = nums.filter((n) => n >= 1 && n <= total);
                if (!valid.length) {
                    voiceError(`Only ${total} phrases — those numbers don't apply.`);
                    return;
                }
                if (id === 'keep_phrases') {
                    phraseReview.phrases.forEach(
                        (p, i) => { p.keep = valid.includes(i + 1); });
                    voiceAck(`Keeping ${valid.length} of ${total} phrases.`);
                } else {
                    phraseReview.phrases.forEach((p, i) => {
                        if (valid.includes(i + 1)) p.keep = false;
                    });
                    voiceAck(`Removed ${valid.length} phrase(s).`);
                }
                renderPhraseReview();
                break;
            }
            case 'apply_review':
                if (!requirePhraseReview()) return;
                if (applyPhraseReview()) voiceAck(ack || 'Draft updated.');
                break;
            case 'cancel_review':
                if (!requirePhraseReview()) return;
                exitPhraseReview();
                voiceAck(ack || 'Review cancelled.');
                break;
            default:
                voiceError('Unknown command: ' + id);
                return;
        }
        paintVoiceUI('executed', ack || id);
    }

    // ---- Wiring -----------------------------------------------------
    function initVoiceCommands() {
        if (!els.voiceWakeChip || !els.voiceHelpBtn) return;
        if (!voiceSupported()) {
            // Same graceful degradation as dictation (e.g. Firefox).
            els.voiceWakeChip.hidden = true;
            els.voiceHelpBtn.hidden = true;
            return;
        }
        els.voiceWakeChip.hidden = false;
        els.voiceHelpBtn.hidden = false;
        els.voiceWakeChip.addEventListener('click', () => {
            setVoiceWakeArmed(!state.voiceWakeArmed);
            toast(state.voiceWakeArmed
                ? 'Voice commands armed — say "computer …"'
                : 'Voice commands off', 'ok');
        });
        // "?" = voice cockpit preset / reset. One click turns the full
        // voice GUI on (voice column + dictation mic + wake armed +
        // model column hidden so the voice column goes wide); clicking
        // again resets to the plain layout (no dictation GUI at all).
        // Shared with the "reset voice view" voice command.
        els.voiceHelpBtn.addEventListener('click', toggleVoiceCockpit);
        // Click anywhere else closes the cheat sheet.
        document.addEventListener('click', (e) => {
            if (!els.voiceCheatSheet.hidden
                    && !els.voiceCheatSheet.contains(e.target)
                    && e.target !== els.voiceHelpBtn) {
                els.voiceCheatSheet.hidden = true;
            }
        });
        // Restore the armed state saved in prefs (best effort: Chrome
        // may still ask for mic permission on this first start()).
        renderVoiceCheatSheets();
        if (state.voiceWakeArmed) setVoiceWakeArmed(true, { persist: false });
        else paintVoiceUI('off');
        setModelHidden(state.modelHidden, { persist: false });
        syncVoiceColumn();
    }

    // ------------------------------------------------------------- Provider audio (MiniMax / Qwen)
    // TTS via the provider chosen in the Audio tab; the 🔊 speak button
    // routes here when a provider is selected, falling back to the
    // browser's speechSynthesis otherwise. Every call is priced and
    // logged to the workspace Usage stream.

    const audio = {
        settings: { tts_provider: '', tts_model: '', tts_voice: '', budget_usd: 0, voice_verbosity: 'concise', voice_model: 'qwen3-omni-flash-realtime' },
        pricing: null,        // {tts:[...], stt:[...], sts:[...]}
        voices: null,         // {system:{minimax:[...],qwen:[...]}, cloned:[...]}
        spendUsd: 0,
        tabLoaded: false,
        recordedFile: null,   // a File from the in-browser recorder, if any
    };

    // Load audio settings early (page init) so the 🔊 speak button knows
    // the provider before the Audio tab is opened. Restore from localStorage
    // first (instant, synchronous), then sync from the server.
    function loadAudioSettingsEarly() {
        const prefs = loadLocalPrefs();
        if (prefs.audio) {
            audio.settings = Object.assign(audio.settings, prefs.audio);
        }
        syncWakeNames();   // persona wake words from local prefs
        // Sync from server (authoritative) in the background — also fetch
        // the voice catalog so the header voice-chat dropdown populates
        // immediately, without needing to open the Audio tab first.
        Promise.all([
            fetch('/api/audio/settings').then((r) => r.json()),
            fetch('/api/audio/voices').then((r) => r.json()),
        ]).then(([s, v]) => {
            if (s && s.ok && s.settings) {
                // Don't let the server's empty default personas map wipe a
                // locally saved one (server only has personas after an
                // explicit "Save settings").
                const serverPersonas = s.settings.personas;
                audio.settings = Object.assign(audio.settings, s.settings);
                if (!serverPersonas || !Object.keys(serverPersonas).length) {
                    audio.settings.personas =
                        (prefs.audio && prefs.audio.personas) || {};
                }
                syncWakeNames();   // server persona list is authoritative
            }
            if (v && v.ok) {
                audio.voices = v;
                populateVoiceChatVoices();
            }
            // Restore persisted voice-chat selections.
            if (els.voiceChatModel && audio.settings.voice_model) {
                els.voiceChatModel.value = audio.settings.voice_model;
                // Set initial visibility of language selectors for LiveTranslate.
                const isTranslate = audio.settings.voice_model.includes('livetranslate');
                if (els.voiceChatSrcLang) els.voiceChatSrcLang.hidden = !isTranslate;
                if (els.voiceChatTgtLang) els.voiceChatTgtLang.hidden = !isTranslate;
                if (els.voiceLangArrow) els.voiceLangArrow.hidden = !isTranslate;
            }
            if (els.voiceChatVerbosity && audio.settings.voice_verbosity) {
                els.voiceChatVerbosity.value = audio.settings.voice_verbosity;
            }
            populateVoiceChatVoices();
        }).catch(() => {});
    }

    // Persist the current audio selections to localStorage (instant session
    // state) + the server (durable). Called on every control change.
    function persistAudioSettings() {
        const snap = {
            tts_provider: audio.settings.tts_provider || '',
            tts_model: audio.settings.tts_model || '',
            tts_voice: audio.settings.tts_voice || '',
            budget_usd: audio.settings.budget_usd || 0,
            voice_verbosity: audio.settings.voice_verbosity || 'concise',
            voice_model: audio.settings.voice_model || 'qwen3-omni-flash-realtime',
            personas: audio.settings.personas || {},
        };
        const prefs = loadLocalPrefs();
        prefs.audio = snap;
        saveLocalPrefs(prefs);
    }

    function loadAudioTab() {
        // Lazy: populate the tab once, then just refresh spend after.
        if (!audio.tabLoaded) {
            audio.tabLoaded = true;
            initAudioTab();
        }
        refreshAudioSpend();
    }

    function initAudioTab() {
        // Fetch pricing + settings + voices in parallel, then wire controls.
        Promise.all([
            fetch('/api/audio/pricing').then((r) => r.json()),
            fetch('/api/audio/settings').then((r) => r.json()),
            fetch('/api/audio/voices').then((r) => r.json()),
        ]).then(([p, s, v]) => {
            if (p && p.ok) {
                audio.pricing = p.pricing;
                audio.spendUsd = p.spend_usd || 0;
                renderAudioPricelist();
            }
            if (v && v.ok) {
                audio.voices = v;
            }
            if (s && s.ok) {
                audio.settings = Object.assign(audio.settings, s.settings);
                populateAudioControls();
            }
            renderClonedVoiceList();
            populateVoiceChatVoices();
            renderPersonaRows();
            renderAudioSpend();
            updateTtsEstimate();
        }).catch(() => { /* fail-open: tab just shows defaults */ });

        // Wire controls — each change auto-persists to localStorage (instant
        // session state) so selections survive a page reload without needing
        // "Save settings". The explicit Save button still writes to the server.
        if (els.audioTtsProvider) {
            els.audioTtsProvider.addEventListener('change', () => {
                audio.settings.tts_provider = els.audioTtsProvider.value;
                populateTtsModels();
                populateTtsVoices();
                updateTtsEstimate();
                persistAudioSettings();
            });
        }
        if (els.audioTtsModel) {
            els.audioTtsModel.addEventListener('change', () => {
                audio.settings.tts_model = els.audioTtsModel.value;
                updateTtsEstimate();
                persistAudioSettings();
            });
        }
        if (els.audioTtsVoice) {
            els.audioTtsVoice.addEventListener('change', () => {
                audio.settings.tts_voice = els.audioTtsVoice.value;
                persistAudioSettings();
            });
        }
        if (els.audioBudgetInput) {
            els.audioBudgetInput.addEventListener('change', () => {
                audio.settings.budget_usd = parseFloat(els.audioBudgetInput.value) || 0;
                persistAudioSettings();
            });
        }
        if (els.audioTtsTestBtn) {
            els.audioTtsTestBtn.addEventListener('click', testTtsVoice);
        }
        if (els.audioTtsTestText) {
            els.audioTtsTestText.addEventListener('input', updateTtsEstimate);
        }
        if (els.audioSaveSettingsBtn) {
            els.audioSaveSettingsBtn.addEventListener('click', saveAudioSettings);
        }
        if (els.audioCloneBtn) {
            els.audioCloneBtn.addEventListener('click', cloneVoice);
        }
        wireAudioPlayback();
        wireAudioRecording();
    }

    // ── Custom playback row (play/pause, seek, time, speed, download) ──
    // Replaces the bare <audio controls> with a compact single-line player
    // so Test → play → adjust speed → download all sit on one row.
    function wireAudioPlayback() {
        if (!els.audioPlayer) return;
        const p = els.audioPlayer;
        // Play/pause toggle.
        if (els.audioPlayBtn) {
            els.audioPlayBtn.addEventListener('click', () => {
                if (p.paused) p.play(); else p.pause();
            });
        }
        p.addEventListener('play', () => {
            if (els.audioPlayBtn) els.audioPlayBtn.innerHTML = '&#10074;&#10074;';
        });
        p.addEventListener('pause', () => {
            if (els.audioPlayBtn) els.audioPlayBtn.innerHTML = '&#9654;';
        });
        // Streaming-speech queue: when one provider-TTS chunk finishes,
        // start the next (also covers manual ▶ after an autoplay block).
        p.addEventListener('ended', () => streamSpeaker.onEnded());
        // Seek.
        if (els.audioSeek) {
            els.audioSeek.addEventListener('input', () => {
                if (p.duration) p.currentTime = (els.audioSeek.value / 100) * p.duration;
            });
        }
        // Time updates.
        const fmt = (s) => {
            if (!s || !isFinite(s)) return '0:00';
            const m = Math.floor(s / 60), sec = Math.floor(s % 60);
            return m + ':' + String(sec).padStart(2, '0');
        };
        p.addEventListener('timeupdate', () => {
            if (els.audioSeek && p.duration) {
                els.audioSeek.value = (p.currentTime / p.duration) * 100;
            }
            if (els.audioTime) els.audioTime.textContent = fmt(p.currentTime) + ' / ' + fmt(p.duration);
        });
        // Speed.
        if (els.audioSpeed) {
            els.audioSpeed.addEventListener('change', () => {
                p.playbackRate = parseFloat(els.audioSpeed.value) || 1;
            });
        }
    }

    function showAudioPlayback(url, costText) {
        if (!els.audioPlayer) return;
        els.audioPlayer.src = url;
        if (els.audioPlaybackRow) els.audioPlaybackRow.hidden = false;
        if (els.audioDownloadBtn) {
            els.audioDownloadBtn.href = url;
            els.audioDownloadBtn.hidden = false;
        }
        if (costText && els.audioTtsEstimate) els.audioTtsEstimate.textContent = costText;
        els.audioPlayer.play().catch(() => {
            // Autoplay-with-sound blocked (no recent user gesture). The
            // playback row is already visible — say where the play button is
            // instead of failing silently.
            toast('Audio ready — autoplay blocked by the browser, press ▶ in the Audio tab.', 'error');
        });
    }

    // ── In-browser sample recording (MediaRecorder) ────────────────────
    // Record a clone sample from the mic, review it, then use it for the
    // clone (no separate recording app needed). Falls back gracefully
    // when the browser lacks getUserMedia.
    let _recorder = null, _recChunks = [], _recStream = null, _recTimer = null, _recStart = 0;
    function wireAudioRecording() {
        if (!els.audioRecordBtn) return;
        els.audioRecordBtn.addEventListener('click', toggleRecordSample);
    }

    async function toggleRecordSample() {
        if (_recorder && _recorder.state === 'recording') {
            _recorder.stop();
            return;
        }
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            toast('Mic recording not supported in this browser. Upload a file instead.', 'error');
            return;
        }
        try {
            _recStream = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch (e) {
            toast('Mic access denied: ' + e.message, 'error');
            return;
        }
        _recChunks = [];
        // webm/opus is the widest-supported MediaRecorder format; the
        // clone endpoint accepts any audio/* upload.
        _recorder = new MediaRecorder(_recStream);
        _recorder.ondataavailable = (e) => { if (e.data.size) _recChunks.push(e.data); };
        _recorder.onstop = () => {
            clearInterval(_recTimer);
            _recStream.getTracks().forEach((t) => t.stop());
            if (els.audioRecordBtn) { els.audioRecordBtn.innerHTML = '&#127908; Record'; els.audioRecordBtn.classList.remove('recording'); }
            if (els.audioRecordTime) els.audioRecordTime.textContent = '';
            const blob = new Blob(_recChunks, { type: _recorder.mimeType || 'audio/webm' });
            // Review player + a File the clone flow can use.
            const url = URL.createObjectURL(blob);
            if (els.audioRecordReview) { els.audioRecordReview.src = url; els.audioRecordReview.hidden = false; }
            audio.recordedFile = new File([blob], 'recorded_sample.webm', { type: blob.type });
            toast('Recorded ' + (blob.size / 1024).toFixed(0) + 'KB. Review, then Clone voice.', 'ok');
        };
        _recorder.start();
        if (els.audioRecordBtn) { els.audioRecordBtn.innerHTML = '&#9609; Stop'; els.audioRecordBtn.classList.add('recording'); }
        _recStart = Date.now();
        if (els.audioRecordTime) els.audioRecordTime.textContent = '0:00';
        _recTimer = setInterval(() => {
            const s = Math.floor((Date.now() - _recStart) / 1000);
            if (els.audioRecordTime) {
                els.audioRecordTime.textContent = Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
            }
        }, 500);
    }

    function populateAudioControls() {
        if (els.audioTtsProvider) els.audioTtsProvider.value = audio.settings.tts_provider || '';
        if (els.audioBudgetInput) els.audioBudgetInput.value = audio.settings.budget_usd || 0;
        populateTtsModels();
        populateTtsVoices();
    }

    function populateTtsVoices() {
        if (!els.audioTtsVoice) return;
        const provider = els.audioTtsProvider && els.audioTtsProvider.value;
        const sys = (audio.voices && audio.voices.system &&
                     audio.voices.system[provider]) || [];
        const cloned = (audio.voices && audio.voices.cloned || [])
            .filter((c) => c.provider === provider);
        let html = '<option value="">— default —</option>';
        if (sys.length) {
            html += '<optgroup label="System">';
            sys.forEach((v) => {
                html += '<option value="' + v.id + '">' + escapeHtml(v.label) + '</option>';
            });
            html += '</optgroup>';
        }
        if (cloned.length) {
            html += '<optgroup label="Cloned">';
            cloned.forEach((c) => {
                html += '<option value="' + escapeHtml(c.voice_id) + '">' +
                        escapeHtml(c.voice_id) + ' (cloned)</option>';
            });
            html += '</optgroup>';
        }
        els.audioTtsVoice.innerHTML = html;
        if (audio.settings.tts_voice) els.audioTtsVoice.value = audio.settings.tts_voice;
    }

    function cloneVoice() {
        const provider = els.audioCloneProvider && els.audioCloneProvider.value;
        const voiceId = els.audioCloneVoiceId && els.audioCloneVoiceId.value.trim();
        // Prefer a just-recorded sample; fall back to the file input.
        const file = audio.recordedFile || (els.audioCloneFile && els.audioCloneFile.files[0]);
        if (!provider) { toast('Choose a clone provider.', 'error'); return; }
        if (!voiceId) { toast('Enter a voice id.', 'error'); return; }
        if (!/^[A-Za-z][A-Za-z0-9_-]*$/.test(voiceId)) {
            toast('Voice id must start with a letter (letters/numbers/_- only).', 'error');
            return;
        }
        if (!file) { toast('Record a sample or choose an audio file.', 'error'); return; }
        if (els.audioCloneStatus) els.audioCloneStatus.textContent = 'Cloning…';
        if (els.audioCloneBtn) els.audioCloneBtn.disabled = true;
        const fd = new FormData();
        fd.append('provider', provider);
        fd.append('voice_id', voiceId);
        fd.append('file', file);
        fetch('/api/audio/clone-voice', { method: 'POST', body: fd })
            .then((r) => r.json())
            .then((d) => {
                if (d.ok) {
                    toast('Voice cloned: ' + d.voice_id + '. Select it in the picker.', 'ok');
                    if (els.audioCloneStatus) els.audioCloneStatus.textContent = 'Done.';
                    // Clear the used recording + reset the review player.
                    audio.recordedFile = null;
                    if (els.audioRecordReview) { els.audioRecordReview.src = ''; els.audioRecordReview.hidden = true; }
                    if (els.audioCloneFile) els.audioCloneFile.value = '';
                    // Refresh the voice catalog so the new voice appears.
                    return fetch('/api/audio/voices').then((r) => r.json()).then((vv) => {
                        if (vv && vv.ok) {
                            audio.voices = vv;
                            populateTtsVoices();
                            renderClonedVoiceList();
                            if (els.audioTtsVoice) els.audioTtsVoice.value = d.voice_id;
                        }
                    });
                } else {
                    toast('Clone failed: ' + (d.error || 'unknown'), 'error');
                    if (els.audioCloneStatus) els.audioCloneStatus.textContent = 'Failed.';
                }
            })
            .catch((e) => {
                toast('Clone failed: ' + e.message, 'error');
                if (els.audioCloneStatus) els.audioCloneStatus.textContent = 'Failed.';
            })
            .finally(() => {
                if (els.audioCloneBtn) els.audioCloneBtn.disabled = false;
            });
    }

    function renderClonedVoiceList() {
        if (!els.audioClonedList) return;
        const cloned = (audio.voices && audio.voices.cloned) || [];
        if (!cloned.length) {
            els.audioClonedList.innerHTML = '<div class="audio-cloned-empty">No cloned voices yet.</div>';
            return;
        }
        els.audioClonedList.innerHTML = cloned.map((c) => {
            const label = escapeHtml(c.label || c.voice_id);
            const vid = escapeHtml(c.voice_id);
            const prov = escapeHtml(c.provider || '');
            return '<div class="audio-cloned-item" data-vid="' + vid + '">' +
                '<span class="audio-cloned-name">' + label +
                ' <span class="audio-cloned-meta">(' + prov + ' · ' + vid + ')</span></span>' +
                '<span class="audio-cloned-actions">' +
                '<button type="button" class="btn btn-icon audio-cloned-test" title="Test this cloned voice" ' +
                'data-vid="' + vid + '" data-prov="' + prov + '">&#9654;</button>' +
                '<button type="button" class="btn btn-icon audio-cloned-del" title="Remove this cloned voice from the picker" ' +
                'data-vid="' + vid + '">&#128465;</button>' +
                '</span>' +
                '</div>';
        }).join('');
        // Wire each test + delete button.
        els.audioClonedList.querySelectorAll('.audio-cloned-test').forEach((btn) => {
            btn.addEventListener('click', () => testClonedVoice(btn.dataset.vid, btn.dataset.prov));
        });
        els.audioClonedList.querySelectorAll('.audio-cloned-del').forEach((btn) => {
            btn.addEventListener('click', () => deleteClonedVoice(btn.dataset.vid));
        });
    }

    function testClonedVoice(voiceId, provider) {
        const text = (els.audioTtsTestText && els.audioTtsTestText.value.trim()) ||
            'This is a test of ' + voiceId + '.';
        toast('Testing ' + voiceId + '…', 'ok');
        apiFetch('/api/audio/tts', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                text: text, provider: provider || 'minimax', voice: voiceId,
                budget_usd: els.audioBudgetInput && els.audioBudgetInput.value,
            }),
        }).then((r) => r.json()).then((d) => {
            if (d.ok) {
                showAudioPlayback(d.url + '?t=' + Date.now(),
                    voiceId + ': $' + Number(d.cost_usd).toFixed(6));
                refreshAudioSpend();
            } else {
                toast('Test failed: ' + (d.error || 'unknown'), 'error');
            }
        }).catch((e) => toast('Test failed: ' + e.message, 'error'));
    }

    function deleteClonedVoice(voiceId) {
        if (!voiceId) return;
        if (!confirm('Remove cloned voice "' + voiceId + '" from the picker?\n' +
                     '(This only hides it locally; the clone may still exist on the provider side.)')) return;
        apiFetch('/api/audio/voices/' + encodeURIComponent(voiceId), { method: 'DELETE' })
            .then((r) => r.json())
            .then((d) => {
                if (d.ok) {
                    toast('Removed ' + voiceId + '.', 'ok');
                    audio.voices.cloned = d.cloned || [];
                    renderClonedVoiceList();
                    populateTtsVoices();
                } else {
                    toast('Remove failed: ' + (d.error || 'unknown'), 'error');
                }
            })
            .catch((e) => toast('Remove failed: ' + e.message, 'error'));
    }

    function populateTtsModels() {
        if (!els.audioTtsModel || !audio.pricing) return;
        const provider = els.audioTtsProvider.value;
        const models = audio.pricing.tts.filter((m) =>
            !provider || m.provider === provider);
        els.audioTtsModel.innerHTML = '<option value="">— default —</option>' +
            models.map((m) =>
                '<option value="' + m.model_id + '">' + m.label +
                ' ($' + m.rate_per_1m.toFixed(2) + '/M ' + m.unit + ')</option>'
            ).join('');
        // Restore the saved model ONLY if it belongs to the current provider;
        // otherwise a stale cross-provider model (e.g. a MiniMax model id
        // left over after switching to Qwen) would be sent to the wrong
        // provider and fail. Fall back to the provider's default (empty = the
        // backend picks the right one per provider).
        const saved = audio.settings.tts_model;
        if (saved && models.some((m) => m.model_id === saved)) {
            els.audioTtsModel.value = saved;
        } else {
            els.audioTtsModel.value = '';
        }
    }

    function renderAudioPricelist() {
        if (!els.audioPricelist || !audio.pricing) return;
        const sections = [
            {title: 'Text-to-Speech (TTS)', models: audio.pricing.tts},
            {title: 'Voice Chat (STS)', models: audio.pricing.sts},
        ];
        let html = '';
        for (const sec of sections) {
            if (!sec.models || !sec.models.length) continue;
            html += '<div class="price-section-title">' + sec.title + '</div>';
            html += sec.models.map((m) =>
                '<div class="price-row"><span>' + m.label + '</span>' +
                '<span class="price-amt">$' + m.rate_per_1m.toFixed(2) + '/M ' + m.unit + '</span></div>'
            ).join('');
        }
        els.audioPricelist.innerHTML = html || 'No pricing data.';
    }

    function renderAudioSpend() {
        if (!els.audioSpendRow) return;
        els.audioSpendRow.innerHTML =
            'Total audio spend: <b>$' + Number(audio.spendUsd || 0).toFixed(4) + '</b>';
    }

    function refreshAudioSpend() {
        fetch('/api/audio/pricing').then((r) => r.json()).then((d) => {
            if (d && d.ok) {
                audio.spendUsd = d.spend_usd || 0;
                renderAudioSpend();
            }
        }).catch(() => {});
    }

    function updateTtsEstimate() {
        if (!els.audioTtsEstimate || !audio.pricing) return;
        const text = (els.audioTtsTestText && els.audioTtsTestText.value) || '';
        const model = els.audioTtsModel && els.audioTtsModel.value;
        const entry = audio.pricing.tts.find((m) => m.model_id === model);
        if (!text || !entry) { els.audioTtsEstimate.textContent = ''; return; }
        const cost = text.length * entry.rate_per_1m / 1e6;
        els.audioTtsEstimate.innerHTML =
            'est. <b>$' + cost.toFixed(6) + '</b> (' + text.length + ' chars)';
    }

    function testTtsVoice() {
        const text = (els.audioTtsTestText && els.audioTtsTestText.value.trim()) ||
            'This is a test of the selected voice.';
        const provider = els.audioTtsProvider && els.audioTtsProvider.value;
        if (!provider) {
            // Browser fallback for the "Test voice" button too.
            if (speakSupported()) {
                const u = new SpeechSynthesisUtterance(text);
                window.speechSynthesis.speak(u);
            } else {
                toast('Select a provider first.', 'error');
            }
            return;
        }
        toast('Synthesizing…', 'ok');
        apiFetch('/api/audio/tts', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                text: text,
                provider: provider,
                model: els.audioTtsModel && els.audioTtsModel.value,
                voice: els.audioTtsVoice && els.audioTtsVoice.value,
                budget_usd: els.audioBudgetInput && els.audioBudgetInput.value,
            }),
        }).then((r) => r.json()).then((d) => {
            if (d.ok) {
                showAudioPlayback(d.url + '?t=' + Date.now(),
                    'cost $' + Number(d.cost_usd).toFixed(6));
                toast('Spoke ' + d.chars + ' chars ($' + Number(d.cost_usd).toFixed(6) + ').', 'ok');
                refreshAudioSpend();
            } else {
                toast('TTS failed: ' + (d.error || 'unknown'), 'error');
            }
        }).catch((e) => toast('TTS failed: ' + e.message, 'error'));
    }

    function saveAudioSettings() {
        const body = {
            tts_provider: els.audioTtsProvider && els.audioTtsProvider.value,
            tts_model: els.audioTtsModel && els.audioTtsModel.value,
            tts_voice: els.audioTtsVoice && els.audioTtsVoice.value,
            budget_usd: parseFloat(els.audioBudgetInput && els.audioBudgetInput.value) || 0,
            personas: audio.settings.personas || {},
        };
        apiFetch('/api/audio/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        }).then((r) => r.json()).then((d) => {
            if (d.ok) {
                audio.settings = Object.assign(audio.settings, d.settings);
                toast('Audio settings saved.', 'ok');
            } else {
                toast('Save failed: ' + (d.error || 'unknown'), 'error');
            }
        }).catch((e) => toast('Save failed: ' + e.message, 'error'));
    }

    // Speak a finished response via the chosen provider, falling back to
    // the browser. Returns true if handled by a provider (so the caller
    // skips the browser path).
    function speakViaProvider(text) {
        if (!audio.settings.tts_provider) return false;
        apiFetch('/api/audio/tts', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                text: speakableText(text),
                provider: audio.settings.tts_provider,
                model: audio.settings.tts_model,
                voice: personaTtsVoice(),
                budget_usd: audio.settings.budget_usd,
            }),
        }).then((r) => r.json()).then((d) => {
            if (d.ok) {
                showAudioPlayback(d.url + '?t=' + Date.now());
                refreshAudioSpend();
            } else if (d.budget_exceeded) {
                toast(d.error, 'error');
            } else if (speakSupported()) {
                // Provider failed → fall back to browser rather than stay silent.
                toast('Provider TTS failed' + (d.error ? ': ' + d.error : '') +
                    ' — using browser voice.', 'error');
                const u = new SpeechSynthesisUtterance(speakableText(text));
                window.speechSynthesis.speak(u);
            }
        }).catch((e) => {
            // Network-level failure: same deal — say so, then fall back.
            toast('TTS request failed: ' + e.message + ' — using browser voice.', 'error');
            if (speakSupported()) {
                const u = new SpeechSynthesisUtterance(speakableText(text));
                window.speechSynthesis.speak(u);
            }
        });
        return true;
    }

    // ------------------------------------------------------------- Spoken responses (TTS)
    // Browser-native text-to-speech: when the Speak toggle is ON, each
    // finished direct-mode response is read aloud via speechSynthesis.
    function speakSupported() {
        return 'speechSynthesis' in window;
    }

    function initSpeak() {
        if (!els.speakBtn) return;
        if (!speakSupported()) {
            els.speakBtn.hidden = true;
            return;
        }
        els.speakBtn.hidden = false;
        // Reflect the persisted pref (restored in boot()) on the button.
        function paintSpeak() {
            els.speakBtn.classList.toggle('active', state.speakEnabled);
            els.speakBtn.setAttribute('aria-pressed', state.speakEnabled ? 'true' : 'false');
            els.speakBtn.title = state.speakEnabled
                ? 'Spoken responses ON — click to mute'
                : 'Speak responses aloud when they finish';
        }
        paintSpeak();
        // Warm up the voice list: on some Chrome builds speak() before the
        // voices are loaded is silently swallowed.
        window.speechSynthesis.getVoices();
        window.speechSynthesis.addEventListener('voiceschanged', () => {
            window.speechSynthesis.getVoices();
        }, { once: true });
        els.speakBtn.addEventListener('click', () => {
            state.speakEnabled = !state.speakEnabled;
            saveLocalPrefs(Object.assign(loadLocalPrefs(), {
                speakEnabled: state.speakEnabled,
            }));
            paintSpeak();
            if (!state.speakEnabled) streamSpeaker.cancel();
            else {
                toast('Spoken responses on', 'ok');
                // Read the current response immediately: the toggle doubles
                // as a "read this" action and an instant check that speech
                // actually works in this browser.
                const current = els.responseOutput && els.responseOutput.value;
                if (current && current.trim()) speakResponse(current);
            }
        });
    }

    function cancelSpeech() {
        if (speakSupported()) window.speechSynthesis.cancel();
    }

    function speakableText(text) {
        // Minimal markdown-noise cleanup: drop code fences (kept as a
        // spoken marker), inline-code backticks, and heading/emphasis marks.
        return (text || '')
            .replace(/```[\s\S]*?```/g, ' code block ')
            .replace(/`([^`]*)`/g, '$1')
            .replace(/^#{1,6}\s*/gm, '')
            .replace(/\*\*([^*]*)\*\*/g, '$1')
            .replace(/\*([^*]*)\*/g, '$1')
            .trim();
    }

    function speakResponse(text) {
        const clean = speakableText(text);
        if (!clean) return;
        // Provider TTS (MiniMax/Qwen) when one is selected in the Audio
        // tab; otherwise the browser's speechSynthesis (original path).
        if (speakViaProvider(text)) return;
        cancelSpeech();
        const utterance = new SpeechSynthesisUtterance(clean);
        const _persona = activePersona();
        const _pv = _persona && browserVoiceFor(_persona.browser);
        if (_pv) utterance.voice = _pv;
        // Chrome stops long utterances after ~15s of continuous speech;
        // a pause/resume pulse keeps playback alive.
        const keepalive = setInterval(() => {
            if (window.speechSynthesis.speaking) {
                window.speechSynthesis.pause();
                window.speechSynthesis.resume();
            }
        }, 10000);
        const stopKeepalive = () => clearInterval(keepalive);
        utterance.onend = stopKeepalive;
        utterance.onerror = (e) => {
            stopKeepalive();
            if (e.error !== 'canceled' && e.error !== 'interrupted')
                toast('Speech error: ' + e.error, 'error');
        };
        // Defer the speak: calling speak() in the same tick as cancel()
        // can silently drop the utterance in Chrome.
        setTimeout(() => window.speechSynthesis.speak(utterance), 50);
    }

    // ---- Streaming speech: speak sentence chunks as they stream in ----
    // Rather than waiting for the whole response, 'content' deltas are fed
    // here and complete sentences are spoken as soon as they arrive. The
    // browser voice queues utterances natively; provider TTS (MiniMax/Qwen)
    // runs a one-at-a-time synthesis pipeline feeding an ordered playback
    // queue on the shared audio player.
    const streamSpeaker = (() => {
        const MIN_CHUNK = 40;   // don't speak tiny fragments ("Mr." etc.)
        const MAX_CHUNK = 500;  // force-flush point for punctuation-free runs
        let buf = '';
        let synthQueue = [];    // chunk texts waiting for provider synthesis
        let playQueue = [];     // provider audio URLs ready for playback
        let synthBusy = false;
        let playing = false;
        let providerWarned = false;  // warn once per session, not per chunk

        // Take the next speakable chunk off the buffer; null when the
        // buffer holds less than one full sentence (and isn't huge).
        function nextChunk() {
            if (buf.length < MIN_CHUNK) return null;
            const re = /[.!?…]["')\]]?\s+|\n+/g;
            re.lastIndex = MIN_CHUNK;
            const m = re.exec(buf);
            let end;
            if (m) {
                end = m.index + m[0].length;
            } else if (buf.length >= MAX_CHUNK) {
                const sp = buf.lastIndexOf(' ', MAX_CHUNK);
                end = sp >= MIN_CHUNK ? sp + 1 : MAX_CHUNK;
            } else {
                return null;
            }
            const text = buf.slice(0, end);
            buf = buf.slice(end);
            return text;
        }

        function browserSpeak(text) {
            if (!speakSupported()) return;
            const u = new SpeechSynthesisUtterance(text);
            const p = activePersona();
            const v = p && browserVoiceFor(p.browser);
            if (v) u.voice = v;
            window.speechSynthesis.speak(u);
        }

        function pumpPlay() {
            if (playing || !playQueue.length || !els.audioPlayer) return;
            playing = true;
            showAudioPlayback(playQueue.shift());
            // If autoplay is blocked, showAudioPlayback toasts and the user
            // presses ▶ manually; the 'ended' hook resumes the queue after.
        }

        function providerFailed(message) {
            if (!providerWarned) {
                providerWarned = true;
                toast(message + ' — using browser voice for the rest.', 'error');
            }
        }

        function pumpSynth() {
            if (synthBusy || !synthQueue.length) return;
            synthBusy = true;
            const text = synthQueue.shift();
            apiFetch('/api/audio/tts', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    text: text,
                    provider: audio.settings.tts_provider,
                    model: audio.settings.tts_model,
                    voice: personaTtsVoice(),
                    budget_usd: audio.settings.budget_usd,
                }),
            }).then((r) => r.json()).then((d) => {
                synthBusy = false;
                if (d.ok) {
                    playQueue.push(d.url + '?t=' + Date.now());
                    refreshAudioSpend();
                    pumpPlay();
                } else {
                    providerFailed('Provider TTS failed' +
                        (d.error ? ': ' + d.error : ''));
                    browserSpeak(text);
                }
                pumpSynth();
            }).catch((e) => {
                synthBusy = false;
                providerFailed('TTS request failed: ' + e.message);
                browserSpeak(text);
                pumpSynth();
            });
        }

        function speakChunk(raw) {
            const clean = speakableText(raw);
            if (!clean) return;
            if (audio.settings.tts_provider) {
                synthQueue.push(clean);
                pumpSynth();
            } else {
                browserSpeak(clean);
            }
        }

        return {
            // Streaming entry point: accumulate a delta, speak every
            // complete sentence it completes.
            feed(text) {
                buf += text || '';
                let c;
                while ((c = nextChunk()) !== null) speakChunk(c);
            },
            // Query finished: speak whatever partial sentence remains.
            finish() {
                if (buf.trim()) speakChunk(buf);
                buf = '';
            },
            // Toggle off / new query / failure: drop everything pending.
            cancel() {
                buf = '';
                synthQueue = [];
                playQueue = [];
                providerWarned = false;
                cancelSpeech();
                if (els.audioPlayer) els.audioPlayer.pause();
                playing = false;
            },
            // audioPlayer 'ended' hook (wired in wireAudioPlayback).
            onEnded() {
                if (playing) {
                    playing = false;
                    pumpPlay();
                }
            },
        };
    })();

    // ---- Wake-word personas -------------------------------------------
    // Addressing the app by a persona name selects that persona: spoken
    // replies (browser voice, provider TTS) and STS voice chat then use the
    // persona's voice until another name is spoken. "Computer" resets to
    // the neutral default. The Audio tab can override any voice; overrides
    // live in audio.settings.personas and merge over these defaults.
    const PERSONA_DEFAULTS = {
        bob:  { label: 'Bob',  minimax: 'English_Persuasive_Man',
                omni: 'Andre',  browser: 'male' },
        dick: { label: 'Dick', minimax: 'English_Insightful_Speaker',
                omni: 'Harvey', browser: 'male' },
        jane: { label: 'Jane', minimax: 'English_Graceful_Lady',
                omni: 'Cherry', browser: 'female' },
        pat:  { label: 'Pat',  minimax: 'English_radiant_girl',
                omni: 'Serena', browser: 'female' },
    };

    // The effective persona map: saved settings once the user has edited
    // anything, otherwise the built-in defaults.
    function personaMap() {
        const saved = audio.settings.personas || {};
        return Object.keys(saved).length ? saved : PERSONA_DEFAULTS;
    }

    function personaConfig(name) {
        const p = personaMap()[name];
        if (!p) return null;
        return Object.assign(
            { label: name.charAt(0).toUpperCase() + name.slice(1) }, p);
    }

    function activePersona() {
        return state.activePersona ? personaConfig(state.activePersona) : null;
    }

    function setPersona(name) {
        state.activePersona = personaMap()[name] ? name : null;
        saveLocalPrefs(Object.assign(loadLocalPrefs(), {
            activePersona: state.activePersona,
        }));
        const p = activePersona();
        if (p) toast('Persona: ' + p.label, 'ok');
        // Repaint the wake chip label ("Voice: wake-armed · Jane").
        paintVoiceUI(state.voiceWakeArmed || dictation.active ? 'armed' : 'off');
        // Live STS session: switch the voice mid-conversation so greeting
        // another persona by name is answered in that persona's voice.
        if (voice.active && voice.ws && voice.ws.readyState === WebSocket.OPEN) {
            const model = (els.voiceChatModel && els.voiceChatModel.value) || '';
            const v = resolveOmniVoice(model) ||
                (els.voiceChatVoice && els.voiceChatVoice.value);
            if (v) {
                voice.ws.send(JSON.stringify({
                    type: 'session.update', session: { voice: v },
                }));
            }
        }
    }

    // Provider-TTS voice for the active persona, matched to the selected
    // provider (MiniMax voice ids and Qwen/Omni voice ids differ).
    function personaTtsVoice() {
        const p = activePersona();
        if (!p) return audio.settings.tts_voice;
        const prov = audio.settings.tts_provider;
        if (prov === 'minimax') return p.minimax || audio.settings.tts_voice;
        if (prov === 'qwen') return p.omni || audio.settings.tts_voice;
        return audio.settings.tts_voice;
    }

    // Omni STS voice for the active persona, validated against the
    // voice-chat model: Omni-Turbo only supports Chelsie/Serena/Cherry/
    // Ethan, so personas map onto those (male personas share Ethan — the
    // only male Turbo voice; use Omni-Flash for distinct male voices).
    const TURBO_VOICES = ['Chelsie', 'Serena', 'Cherry', 'Ethan'];
    function resolveOmniVoice(model) {
        const p = activePersona();
        if (!p) return null;
        if (!(model || '').includes('turbo')) return p.omni || null;
        if (TURBO_VOICES.indexOf(p.omni) !== -1) return p.omni;
        return p.browser === 'male' ? 'Ethan' : 'Cherry';
    }

    // Browser system voice for a persona's gender — best effort, since
    // installed voice names vary by OS/browser. null = browser default.
    const _browserVoiceCache = {};
    function browserVoiceFor(gender) {
        if (!speakSupported() || !gender) return null;
        if (gender in _browserVoiceCache) return _browserVoiceCache[gender];
        const en = window.speechSynthesis.getVoices()
            .filter((v) => v.lang && v.lang.toLowerCase().indexOf('en') === 0);
        const re = gender === 'male'
            ? /david|mark|guy|george|james|daniel|fred|alex|ryan|brian|male/i
            : /zira|aria|jenny|susan|samantha|victoria|karen|moira|tessa|emma|female/i;
        const found = en.find((v) => re.test(v.name)) || null;
        _browserVoiceCache[gender] = found;
        return found;
    }

    // ---- Persona settings UI (Audio tab > Voice personas) --------------
    // Rows are user-defined: rename, remove, or add personas at will. The
    // wake matcher is rebuilt from the name list on every change, so a new
    // name works immediately. Changes persist locally at once and ride to
    // the server with the Audio tab's "Save settings" button.
    function syncWakeNames() {
        if (window.VC && VC.setWakeNames)
            VC.setWakeNames(Object.keys(personaMap()));
    }

    function savePersonaMap(map) {
        audio.settings.personas = map;
        persistAudioSettings();
        syncWakeNames();
    }

    function updatePersonaVoice(name, kind, value) {
        const m = Object.assign({}, personaMap());
        m[name] = Object.assign({}, m[name], { [kind]: value });
        savePersonaMap(m);
    }

    // Single lowercase word, 3+ letters — short/common words false-trigger
    // the recognizer and multi-word names match unreliably.
    const PERSONA_NAME_RE = /^[a-z]{3,}$/;

    function renamePersona(oldName, rawNew) {
        const clean = String(rawNew || '').toLowerCase().trim();
        if (clean === oldName) return true;
        if (!PERSONA_NAME_RE.test(clean)) {
            toast('Persona names: one lowercase word, 3+ letters ' +
                '(distinctive names recognize best).', 'error');
            return false;
        }
        const m = Object.assign({}, personaMap());
        if (m[clean]) {
            toast('A persona named "' + clean + '" already exists.', 'error');
            return false;
        }
        m[clean] = m[oldName] || {};
        delete m[oldName];
        if (state.activePersona === oldName) state.activePersona = clean;
        savePersonaMap(m);
        renderPersonaRows();
        return true;
    }

    function removePersona(name) {
        const m = Object.assign({}, personaMap());
        delete m[name];
        if (state.activePersona === name) setPersona(null);
        savePersonaMap(m);
        renderPersonaRows();
    }

    function addPersona() {
        const m = Object.assign({}, personaMap());
        let i = 1;
        while (m['persona' + i]) i++;
        m['persona' + i] = { minimax: '', omni: '', browser: '' };
        savePersonaMap(m);
        renderPersonaRows();
    }

    function renderPersonaRows() {
        const host = document.getElementById('personaRows');
        if (!host) return;
        host.innerHTML = '';
        const addBtn = document.getElementById('personaAddBtn');
        if (addBtn && !addBtn.dataset.wired) {
            addBtn.dataset.wired = '1';
            addBtn.addEventListener('click', addPersona);
        }
        const mini = (audio.voices && audio.voices.system &&
                      audio.voices.system.minimax) || [];
        Object.keys(personaMap()).forEach((name) => {
            const p = personaConfig(name);
            const row = document.createElement('div');
            row.className = 'audio-field persona-row';

            const nameInput = document.createElement('input');
            nameInput.className = 'persona-name';
            nameInput.value = name;
            nameInput.title = 'Wake name — one word, 3+ letters';
            nameInput.addEventListener('change', () => {
                if (!renamePersona(name, nameInput.value))
                    nameInput.value = name;   // revert invalid edit
            });
            row.appendChild(nameInput);

            const gs = document.createElement('select');
            gs.title = 'Browser fallback voice for ' + p.label;
            gs.innerHTML = '<option value="">default voice</option>' +
                '<option value="male">male</option>' +
                '<option value="female">female</option>';
            gs.value = p.browser || '';
            gs.addEventListener('change',
                () => updatePersonaVoice(name, 'browser', gs.value));
            row.appendChild(gs);

            const ms = document.createElement('select');
            ms.title = 'MiniMax TTS voice for ' + p.label + ' (spoken replies)';
            ms.innerHTML = '<option value="">— default —</option>' +
                mini.map((v) =>
                    '<option value="' + escapeHtml(v.id) + '">' +
                    escapeHtml(v.label) + '</option>').join('');
            ms.value = p.minimax || '';
            ms.addEventListener('change',
                () => updatePersonaVoice(name, 'minimax', ms.value));
            row.appendChild(ms);

            const os = document.createElement('select');
            os.title = 'Omni STS voice for ' + p.label + ' (voice chat)';
            loadOmniVoiceCatalog().then((voices) => {
                if (!voices) return;
                os.innerHTML = '<option value="">— default —</option>' +
                    voices.map((v) =>
                        '<option value="' + escapeHtml(v.id) + '">' +
                        escapeHtml(v.id + (v.g ? ' (' + v.g + ')' : '')) +
                        '</option>').join('');
                os.value = p.omni || '';
            });
            os.addEventListener('change',
                () => updatePersonaVoice(name, 'omni', os.value));
            row.appendChild(os);

            const del = document.createElement('button');
            del.type = 'button';
            del.className = 'btn btn-icon';
            del.title = 'Remove persona ' + p.label;
            del.textContent = '×';
            del.addEventListener('click', () => removePersona(name));
            row.appendChild(del);

            host.appendChild(row);
        });
    }

    // ------------------------------------------------------------- Voice Chat (STS)
    // Live speech-to-speech with Qwen Omni Turbo Realtime. The browser opens
    // a WebSocket directly to DashScope (for low-latency bidirectional audio),
    // streams mic audio (16kHz PCM via AudioWorklet), and plays back response
    // audio (24kHz PCM via AudioContext buffer queue). Server-side VAD drives
    // turn detection; barge-in flushes playback on speech_started.

    const voice = {
        ws: null,               // the WebSocket
        ctx: null,              // AudioContext for output playback
        micCtx: null,           // AudioContext for mic capture
        micNode: null,          // AudioWorkletNode
        micStream: null,        // MediaStream from getUserMedia
        active: false,          // session in progress
        startTime: 0,           // for the timer
        timerInt: null,         // timer interval
        inputTokens: 0,         // accumulated usage
        outputTokens: 0,
        cost: 0,
        playbackQueue: [],      // scheduled AudioBufferSourceNodes
        nextPlayTime: 0,        // when the next chunk should start
        agentTranscript: '',    // current agent response text
        userTranscript: '',     // current user speech text
    };

    function toggleVoiceChat() {
        if (voice.active) stopVoiceChat();
        else startVoiceChat();
    }

    async function startVoiceChat() {
        setVoiceStatus('connecting', 'Connecting…');
        if (els.voiceConnectBtn) els.voiceConnectBtn.textContent = '\u23F9 Disconnect';
        voice.active = true;
        voice.startTime = Date.now();
        voice._micFlowing = false;
        voice.inputTokens = 0;
        voice.outputTokens = 0;
        voice.cost = 0;

        // 1. Open the WebSocket to the local voice proxy on :5002 — a
        //    dedicated asyncio server (model_harness/web/voice_ws_server.py)
        //    that adds the DashScope key and relays to Qwen Omni realtime.
        //    (The old in-Flask /ws/voice route used Werkzeug's WS layer,
        //    which intermittently sent frames Chrome rejects as "Invalid
        //    frame header".)
        const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
        const model = (els.voiceChatModel && els.voiceChatModel.value) || 'qwen3-omni-flash-realtime';
        let url = proto + '//' + location.hostname + ':5002/voice?model=' + encodeURIComponent(model);
        // The proxy requires a credential when server auth is configured
        // (WS clients can't set headers, so it rides as ?token=). Prefer
        // the Clerk session JWT when signed in, else the API token — same
        // precedence as apiFetch. With no auth configured the server
        // ignores the param entirely.
        let wsToken = '';
        if (window.KucatooClerk && window.KucatooClerk.enabled) {
            try {
                if (await window.KucatooClerk.isSignedIn()) {
                    wsToken = await window.KucatooClerk.getToken() || '';
                }
            } catch (_) { /* Clerk hiccup — fall back to the API token */ }
        }
        if (!wsToken) wsToken = AUTH.getToken();
        if (wsToken) url += '&token=' + encodeURIComponent(wsToken);
        try {
            voice.ws = new WebSocket(url);
        } catch (e) {
            toast('Voice chat: WebSocket not supported.', 'error');
            stopVoiceChat();
            return;
        }
        voice.ws.onopen = () => onVoiceWsOpen();
        voice.ws.onmessage = (ev) => onVoiceWsMessage(ev);
        voice.ws.onerror = (ev) => { toast('Voice connection error.', 'error'); };
        voice.ws.onclose = () => { if (voice.active) stopVoiceChat(); };
    }

    // Full Omni voice catalog (fetched once from the server). Filtered
    // by the text input and by the selected model (turbo = 4 voices).
    let _omniVoiceCatalog = null;

    async function loadOmniVoiceCatalog() {
        if (_omniVoiceCatalog) return _omniVoiceCatalog;
        try {
            const r = await fetch('/api/audio/omni-voices');
            const d = await r.json();
            if (d && d.ok) { _omniVoiceCatalog = d.voices; return d.voices; }
        } catch (_) {}
        return null;
    }

    function populateVoiceChatVoices() {
        if (!els.voiceChatVoice) return;
        loadOmniVoiceCatalog().then((voices) => {
            if (!voices) return;
            const model = (els.voiceChatModel && els.voiceChatModel.value) || 'qwen3-omni-flash-realtime';
            const isTurbo = model.includes('turbo');
            const turboIds = new Set(['Chelsie', 'Serena', 'Cherry', 'Ethan']);
            let filtered = isTurbo ? voices.filter((v) => turboIds.has(v.id)) : voices;
            // Apply the text filter.
            const q = ((els.voiceChatFilter && els.voiceChatFilter.value) || '').toLowerCase().trim();
            if (q) {
                filtered = filtered.filter((v) => {
                    const hay = (v.id + ' ' + (v.g||'') + ' ' + (v.lang||'') + ' ' + (v.desc||'')).toLowerCase();
                    return hay.includes(q);
                });
            }
            els.voiceChatVoice.innerHTML = filtered.map((v) =>
                '<option value="' + escapeHtml(v.id) + '">' + escapeHtml(v.label || v.id) + '</option>'
            ).join('');
            const saved = audio.settings.tts_voice;
            if (saved && filtered.some((v) => v.id === saved)) {
                els.voiceChatVoice.value = saved;
            } else if (filtered.length) {
                els.voiceChatVoice.value = filtered[0].id;
            }
        });
    }

    function onVoiceWsOpen() {
        const model = (els.voiceChatModel && els.voiceChatModel.value) || 'qwen3-omni-flash-realtime';
        const v = resolveOmniVoice(model) ||
            (els.voiceChatVoice && els.voiceChatVoice.value) || 'Chelsie';
        const isTranslate = model.includes('livetranslate');

        if (isTranslate) {
            // LiveTranslate: needs translation.language (target) and
            // optionally input_audio_transcription.language (source).
            const tgtLang = (els.voiceChatTgtLang && els.voiceChatTgtLang.value) || 'en';
            const srcLang = (els.voiceChatSrcLang && els.voiceChatSrcLang.value) || 'auto';
            const session = {
                modalities: ['text', 'audio'],
                voice: v,
                input_audio_format: 'pcm',
                output_audio_format: 'pcm',
                turn_detection: {
                    type: 'server_vad',
                    threshold: 0.5,
                    silence_duration_ms: 800,
                },
                translation: { language: tgtLang },
            };
            if (srcLang && srcLang !== 'auto') {
                session.input_audio_transcription = {
                    model: 'qwen3-asr-flash-realtime',
                    language: srcLang,
                };
            }
            voice.ws.send(JSON.stringify({ type: 'session.update', session }));
        } else {
            // Omni Flash / Turbo: standard voice chat with verbosity.
            const level = (els.voiceChatVerbosity && els.voiceChatVerbosity.value) || 'concise';
            const instructions = {
                concise: 'You are a helpful voice assistant. Be extremely brief. Answer in as few words as possible. Never repeat the question. Never explain your reasoning. One short sentence maximum unless the user explicitly asks for more detail.',
                balanced: 'You are a helpful voice assistant. Give a direct, complete answer in 1-3 sentences. Do not over-explain or add unnecessary context.',
                detailed: 'You are a helpful voice assistant. Give thorough, detailed answers with explanations and context.',
            }[level];
            voice.ws.send(JSON.stringify({
                type: 'session.update',
                session: {
                    modalities: ['text', 'audio'],
                    voice: v,
                    input_audio_format: 'pcm',
                    output_audio_format: 'pcm',
                    instructions: instructions,
                    // Transcribe the user's own speech: persona wake names
                    // ("mom, …") are detected from the transcript so the
                    // voice can switch mid-session without the separate
                    // wake recognizer.
                    input_audio_transcription: { model: 'qwen3-asr-flash-realtime' },
                    turn_detection: {
                        type: 'server_vad',
                        threshold: 0.5,
                        silence_duration_ms: 800,
                    },
                },
            }));
        }
        // Start the timer.
        voice.timerInt = setInterval(updateVoiceTimer, 1000);
    }

    async function onVoiceWsMessage(ev) {
        // Output audio comes as binary frames (PCM); everything else is JSON text.
        if (ev.data instanceof Blob) {
            // Binary audio frame — feed to playback queue.
            const buf = await ev.data.arrayBuffer();
            playPcmChunk(buf);
            return;
        }
        let evt;
        try { evt = JSON.parse(ev.data); } catch (_) { return; }
        const t = evt.type || '';

        switch (t) {
            case 'session.created':
            case 'session.updated':
                // Session confirmed — start mic streaming.
                setVoiceStatus('listening', 'Listening…');
                startMicStreaming();
                break;
            case 'input_audio_buffer.speech_started':
                // Barge-in: user started talking → flush playback.
                flushPlayback();
                setVoiceStatus('listening', 'Listening…');
                voice.userTranscript = '';
                break;
            case 'input_audio_buffer.speech_stopped':
                setVoiceStatus('thinking', 'Thinking…');
                break;
            case 'input_audio_buffer.committed':
                break;
            case 'input_audio_transcript.delta':
            case 'conversation.item.input_audio_transcription.delta':
                voice.userTranscript += evt.delta || '';
                // Persona wake in STS: an utterance addressed to a persona
                // name ("mom, …") switches the session voice live. The
                // transcript accumulates per utterance (reset on
                // speech_started), so the name is caught as soon as the
                // word completes.
                if (window.VC && VC.extractWakeName) {
                    const w = VC.extractWakeName(voice.userTranscript.trim());
                    if (w && w !== (state.activePersona || 'computer'))
                        setPersona(w === 'computer' ? null : w);
                }
                break;
            case 'response.audio.delta':
                // base64 PCM chunk — decode and play.
                if (evt.delta) {
                    const pcm = base64ToBytes(evt.delta);
                    playPcmChunk(pcm.buffer);
                }
                setVoiceStatus('speaking', 'Speaking…');
                break;
            case 'response.audio_transcript.delta':
            case 'response.audio_transcript.text':
                // LiveTranslate uses .text (full interim replacement);
                // Omni uses .delta (incremental append).
                if (t === 'response.audio_transcript.text') {
                    voice.agentTranscript = evt.text || evt.delta || '';
                } else {
                    voice.agentTranscript += evt.delta || '';
                }
                // Route into the response area with the voice name prefix.
                // Only ONE line per agent turn: create it on the first delta,
                // then update that same line as the transcript grows.
                if (els.responseOutput) {
                    const vn = (activePersona() && activePersona().label) ||
                        (els.voiceChatVoice && els.voiceChatVoice.value) || 'Agent';
                    const text = voice.agentTranscript.trim();
                    if (!text) break;  // skip empty deltas (no spam)
                    if (!voice._captionLineStarted) {
                        // First non-empty chunk of this turn → new line.
                        els.responseOutput.value += '\n\n' + vn + ': ' + text;
                        voice._captionLineStarted = true;
                    } else {
                        // Update the last line in place.
                        const lines = els.responseOutput.value.split('\n');
                        lines[lines.length - 1] = vn + ': ' + text;
                        els.responseOutput.value = lines.join('\n');
                    }
                    els.responseOutput.scrollTop = els.responseOutput.scrollHeight;
                }
                break;
            case 'response.audio.done':
            case 'response.audio_transcript.done':
                // One response turn's audio/transcript complete.
                break;
            case 'response.done':
                // Accumulate usage tokens for cost tracking.
                const u = (evt.response && evt.response.usage) || {};
                voice.inputTokens += u.input_tokens || 0;
                voice.outputTokens += u.output_tokens || 0;
                voice.cost = computeOmniCost(voice.inputTokens, voice.outputTokens);
                updateVoiceCost();
                voice.agentTranscript = '';
                voice._captionLineStarted = false;  // reset for next turn
                setVoiceStatus('listening', 'Listening…');
                break;
            case 'error':
                toast('Voice error: ' + ((evt.error && evt.error.message) || 'unknown'), 'error');
                break;
        }
    }

    async function startMicStreaming() {
        try {
            voice.micStream = await navigator.mediaDevices.getUserMedia({
                audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
            });
        } catch (e) {
            toast('Mic access denied: ' + e.message, 'error');
            stopVoiceChat();
            return;
        }
        // Set up an AudioContext for the mic at its native rate (the worklet
        // downsamples to 16kHz internally). The cache-buster forces a fresh
        // module every load: a stale cached worklet that never registers the
        // processor leaves the node constructor throwing and NO mic audio
        // flowing — a silent one-way voice chat.
        voice.micCtx = new (window.AudioContext || window.webkitAudioContext)();
        try {
            await voice.micCtx.audioWorklet.addModule(
                '/static/js/voice-pcm-processor.js?t=' + Date.now());
            const source = voice.micCtx.createMediaStreamSource(voice.micStream);
            voice.micNode = new AudioWorkletNode(voice.micCtx, 'voice-pcm-processor');
            voice.micNode.port.onmessage = (e) => {
                // Each message is an ArrayBuffer of Int16 PCM at 16kHz (~100ms).
                if (!voice._micFlowing) {
                    voice._micFlowing = true;
                    console.log('[voice] mic audio flowing to upstream');
                }
                if (voice.ws && voice.ws.readyState === WebSocket.OPEN) {
                    const b64 = bytesToBase64(new Uint8Array(e.data));
                    voice.ws.send(JSON.stringify({
                        type: 'input_audio_buffer.append',
                        audio: b64,
                    }));
                }
            };
            source.connect(voice.micNode);
            // Don't connect micNode to destination — we don't want to hear ourselves.
        } catch (e) {
            toast('Mic capture failed: ' + e.message, 'error');
            stopVoiceChat();
            return;
        }
    }

    // ── Output audio playback (24kHz PCM) ──────────────────────────────
    function playPcmChunk(arrayBuf) {
        if (!voice.ctx) {
            voice.ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 24000 });
        }
        // Convert raw Int16 PCM bytes to Float32 AudioBuffer.
        const bytes = new Uint8Array(arrayBuf);
        const samples = new Int16Array(arrayBuf);
        const float = new Float32Array(samples.length);
        for (let i = 0; i < samples.length; i++) float[i] = samples[i] / 32768;
        const audioBuf = voice.ctx.createBuffer(1, float.length, 24000);
        audioBuf.copyToChannel(float, 0);
        // Schedule gapless playback.
        const src = voice.ctx.createBufferSource();
        src.buffer = audioBuf;
        src.connect(voice.ctx.destination);
        const now = voice.ctx.currentTime;
        const start = Math.max(now, voice.nextPlayTime);
        src.start(start);
        voice.nextPlayTime = start + audioBuf.duration;
        voice.playbackQueue.push(src);
        // Clean up finished nodes.
        src.onended = () => {
            voice.playbackQueue = voice.playbackQueue.filter((s) => s !== src);
            if (voice.playbackQueue.length === 0) voice.nextPlayTime = 0;
        };
    }

    function flushPlayback() {
        voice.playbackQueue.forEach((s) => { try { s.stop(); } catch (_) {} });
        voice.playbackQueue = [];
        voice.nextPlayTime = 0;
    }

    function stopVoiceChat() {
        voice.active = false;
        if (voice.timerInt) { clearInterval(voice.timerInt); voice.timerInt = null; }
        // Close the WebSocket.
        if (voice.ws) { try { voice.ws.close(); } catch (_) {} voice.ws = null; }
        // Stop mic.
        if (voice.micNode) { try { voice.micNode.disconnect(); } catch (_) {} voice.micNode = null; }
        if (voice.micCtx) { try { voice.micCtx.close(); } catch (_) {} voice.micCtx = null; }
        if (voice.micStream) { voice.micStream.getTracks().forEach((t) => t.stop()); voice.micStream = null; }
        // Flush playback.
        flushPlayback();
        if (voice.ctx) { try { voice.ctx.close(); } catch (_) {} voice.ctx = null; }
        // Record session cost.
        const dur = voice.startTime ? (Date.now() - voice.startTime) / 1000 : 0;
        if (dur > 0 && (voice.inputTokens > 0 || voice.outputTokens > 0)) {
            apiFetch('/api/audio/voice-session-end', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    duration_s: dur,
                    input_tokens: voice.inputTokens,
                    output_tokens: voice.outputTokens,
                    voice: audio.settings.tts_voice || '',
                }),
            }).catch(() => {});
        }
        voice.startTime = 0;
        setVoiceStatus('idle', 'Disconnected');
        if (els.voiceConnectBtn) els.voiceConnectBtn.textContent = '\uD83C\uDFA4 Voice';
        refreshAudioSpend();
    }

    function setVoiceStatus(state, text) {
        // The compact header control has a status dot + the connect button
        // (whose title/tooltip carries the status text). No separate text
        // label — the dot color + pulse communicates state at a glance.
        if (els.voiceStatusDot) {
            els.voiceStatusDot.className = 'voice-status-indicator state-' + state;
        }
        if (els.voiceConnectBtn) {
            els.voiceConnectBtn.title = text + ' — click to ' + (voice.active ? 'disconnect' : 'connect');
        }
    }

    function updateVoiceTimer() {
        if (!voice.startTime || !els.voiceTimer) return;
        const s = Math.floor((Date.now() - voice.startTime) / 1000);
        const m = Math.floor(s / 60);
        els.voiceTimer.textContent = m + ':' + String(s % 60).padStart(2, '0');
    }

    function updateVoiceCost() {
        if (els.voiceCost) els.voiceCost.textContent = '$' + voice.cost.toFixed(4);
    }

    function computeOmniCost(inputTok, outputTok) {
        return inputTok / 1e6 * 4.44 + outputTok / 1e6 * 8.89;
    }

    // ── base64 helpers (for PCM over the WS) ───────────────────────────
    function bytesToBase64(bytes) {
        let binary = '';
        const chunk = 0x8000;
        for (let i = 0; i < bytes.length; i += chunk) {
            binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
        }
        return btoa(binary);
    }

    function base64ToBytes(b64) {
        const binary = atob(b64);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
        return bytes;
    }

    // ------------------------------------------------------------- Boot
    async function boot() {
        // When Clerk auth is enabled, wait for the SDK + session state
        // before firing any API call. Signed out + server requires auth:
        // mount the sign-in gate and STOP — the post-sign-in reload runs
        // the full boot with the session token, so no 401 burst happens.
        if (window.KucatooClerk) {
            try {
                const clerkSignedIn = await window.KucatooClerk.isSignedIn();
                if (window.KucatooClerk.enabled && !clerkSignedIn) {
                    await window.KucatooClerk.mountUI();
                    if (document.getElementById('clerkGate')) return;
                }
            } catch (_) {}
        }
        const prefs = loadLocalPrefs();
        applyFontSize(typeof prefs.fontSize === 'number' ? prefs.fontSize : 16);
        state.showEmptyProjects = prefs.showEmptyProjects === true;
        // Alert toggles default ON; only an explicit false turns them off.
        state.alertBeep = prefs.alertBeep !== false;
        state.alertSpeech = prefs.alertSpeech !== false;
        // Speak-responses toggle: persisted so a page reload doesn't
        // silently mute it (defaults OFF on first use).
        state.speakEnabled = prefs.speakEnabled === true;
        // Last addressed wake persona survives reloads too (validated
        // against the persona map at use time, not here — persona
        // settings load async).
        state.activePersona = typeof prefs.activePersona === 'string' &&
            prefs.activePersona ? prefs.activePersona : null;
        // Always-listening voice commands default OFF (explicit opt-in).
        state.voiceWakeArmed = prefs.voiceWakeArmed === true;
        // Model column visibility (hide model / show model commands).
        state.modelHidden = prefs.modelHidden === true;

        const initialTheme =
            (els.body.classList.contains('theme-light')) ? 'light' : 'dark';
        applyTheme(initialTheme);

        bind();
        setMode(prefs.mode === 'agent' ? 'agent' : 'direct');
        setAgentMode(prefs.agentMode || 'explore');
        loadModels();
        loadStoragePaths();
        // Load capability panel data lazily but immediately so the console
        // isn't empty when the user first opens it.
        loadTools();
        loadToolExamples();
        // Restore the Examples toggle (click tool name → fill runner).
        let savedExamplesOn = false;
        try { savedExamplesOn = localStorage.getItem('kucatoo_tool_examples') === '1'; } catch (e) {}
        setToolExamplesOn(savedExamplesOn);
        loadSkills();
        loadSkillExamples();
        let savedSkillExamplesOn = false;
        try { savedSkillExamplesOn = localStorage.getItem('kucatoo_skill_examples') === '1'; } catch (e) {}
        setSkillExamplesOn(savedSkillExamplesOn);
        loadAuthMe();
        // Optional Clerk auth: mounts the UserButton when signed in, or
        // the sign-in gate when the server requires auth (no-op when no
        // Clerk key is configured).
        if (window.KucatooClerk) window.KucatooClerk.mountUI();
        // Workspace source toggle (Workspaces vs Kucatoo-Sites Projects)
        // — restores the last-used source and loads its list.
        let savedWsMode = 'workspaces';
        try {
            savedWsMode = localStorage.getItem('kucatoo_ws_mode') || 'workspaces';
        } catch (e) {}
        setWsMode(savedWsMode);
        setStatus('idle');

        // Drive OAuth callback lands back here with ?drive=connected.
        try {
            const url = new URL(window.location.href);
            if (url.searchParams.get('drive') === 'connected') {
                toast('Google Drive connected', 'ok');
                url.searchParams.delete('drive');
                history.replaceState(null, '', url.pathname + url.search + url.hash);
            }
        } catch (e) {}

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
