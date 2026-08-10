/*
 * Voice command matching — pure, DOM-free, node-testable.
 *
 * Loaded by the app as a plain script (exposes window.VoiceCommands)
 * and by the node test suite via require() (module.exports).
 *
 * The matcher only decides WHAT a post-wake-word utterance means; all
 * side effects (runQuery, approve, speak, …) live in app.js, which
 * calls matchCommand() and dispatches on the returned command id.
 *
 * Grammar:  computer [filler punctuation] <command> [payload]
 *   "computer approve"           -> { id: 'approve' }
 *   "computer, inject use pathlib" -> { id: 'inject', payload: 'use pathlib' }
 *   "computer choose option two" -> { id: 'choose_option', payload: 2 }
 */
(function (root, factory) {
    const api = factory();
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;
    }
    root.VoiceCommands = api;
}(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    // Wake words: "computer" is always available (the neutral default);
    // persona names are injected at runtime via setWakeNames() from the
    // user's persona settings (Audio tab). \b keeps "computers …" /
    // "Patrick …" from matching.
    function escapeRe(s) {
        return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }

    function buildWakeRe(names) {
        return new RegExp(
            '^(' + names.map(escapeRe).join('|') + ')\\b[\\s,.:;-]*(.*)$', 'i');
    }

    let wakeNames = ['computer'];
    let WAKE_RE = buildWakeRe(wakeNames);

    // Replace the persona wake words ('computer' is always kept, first).
    function setWakeNames(names) {
        const seen = {};
        wakeNames = ['computer'].concat(names || [])
            .map((n) => String(n || '').toLowerCase().trim())
            .filter((n) => n && !seen[n] && (seen[n] = true));
        WAKE_RE = buildWakeRe(wakeNames);
    }

    const OPTION_WORDS = {
        one: 1, two: 2, three: 3, four: 4, five: 5,
        '1': 1, '2': 2, '3': 3, '4': 4, '5': 5,
        first: 1, second: 2, third: 3, fourth: 4, fifth: 5,
    };

    /*
     * Command table. `phrases` are matched against the normalized
     * utterance (lowercase, trailing punctuation stripped). `confirm`
     * commands ask for a spoken "yes" before executing (voice has no
     * undo). `ack` is the spoken confirmation text.
     */
    const COMMANDS = [
        {
            id: 'run_query',
            phrases: ['run query', 'run the query', 'run it', 'send query',
                'start query', 'run prompt'],
            ack: 'Running query.',
        },
        {
            id: 'stop',
            phrases: ['stop', 'stop query', 'stop the query', 'cancel',
                'abort', 'stop running'],
            confirm: true,
            ack: 'Stopped.',
        },
        {
            id: 'new_session',
            phrases: ['new session', 'start new session', 'reset session',
                'clear session'],
            confirm: true,
            ack: 'New session.',
        },
        {
            id: 'approve',
            phrases: ['approve', 'approve it', 'yes approve', 'approved'],
            ack: 'Approved.',
        },
        {
            id: 'deny',
            phrases: ['deny', 'deny it', 'reject', 'rejected', 'no deny'],
            ack: 'Denied.',
        },
        {
            id: 'approve_all',
            phrases: ['approve all', 'approve everything', 'auto approve',
                'auto-approve'],
            ack: 'Auto-approve on.',
        },
        {
            id: 'inject',
            prefixes: ['inject', 'instruct', 'tell the agent'],
            payload: 'rest',
            ack: 'Instruction queued.',
        },
        {
            id: 'read_response',
            phrases: ['read response', 'read the response', 'read it',
                'read aloud', 'read that', 'read it aloud'],
            ack: null,  // the response itself is the audio
        },
        {
            id: 'read_prompt',
            phrases: ['read prompt', 'read the prompt', 'read my prompt',
                'read prompt aloud', 'read the prompt aloud'],
            ack: null,  // the prompt itself is the audio
        },
        {
            id: 'stop_reading',
            phrases: ['stop reading', 'stop speaking', 'silence',
                'be quiet', 'quiet'],
            ack: null,
        },
        {
            id: 'agent_mode',
            phrases: ['agent mode', 'switch to agent', 'agent'],
            ack: 'Agent mode.',
        },
        {
            id: 'direct_mode',
            phrases: ['direct mode', 'switch to direct', 'direct'],
            ack: 'Direct mode.',
        },
        {
            id: 'show_trace',
            phrases: ['show trace', 'show the trace', 'trace'],
            ack: 'Showing trace.',
        },
        {
            id: 'hide_trace',
            phrases: ['hide trace', 'hide the trace', 'close trace',
                'hide traces'],
            ack: 'Trace hidden.',
        },
        {
            id: 'analyze_trace',
            phrases: ['analyze trace', 'analyse trace', 'analyze the trace',
                'analyse the trace'],
            ack: 'Analyzing trace.',
        },
        {
            id: 'cheat_sheet',
            phrases: ['cheat sheet', 'voice commands', 'voice help',
                'show commands', 'command list', 'show cheat sheet',
                'show the commands', 'help'],
            ack: 'Here are the commands.',
        },
        {
            id: 'hide_cheat_sheet',
            phrases: ['hide commands', 'hide cheat sheet',
                'close cheat sheet', 'close commands',
                'hide the commands', 'close help'],
            ack: 'Cheat sheet closed.',
        },
        {
            id: 'apply_prompt',
            // "use as prompt" was error-prone for STT; "apply prompt"
            // is the single documented phrase (dictation-local aliases
            // were updated to match).
            phrases: ['apply prompt', 'apply the prompt', 'apply draft',
                'apply the draft'],
            ack: null,  // useDictationAsPrompt reports the outcome itself
        },
        {
            id: 'append_prompt',
            phrases: ['append prompt', 'append the prompt',
                'append draft', 'append to prompt', 'append to the prompt'],
            ack: 'Draft appended.',
        },
        {
            id: 'prepend_prompt',
            phrases: ['prepend prompt', 'prepend the prompt',
                'prepend draft', 'prepend to prompt',
                'prepend to the prompt'],
            ack: 'Draft prepended.',
        },
        {
            id: 'clear_prompt',
            phrases: ['clear prompt', 'clear the prompt',
                'empty prompt', 'empty the prompt'],
            confirm: true,
            ack: 'Prompt cleared.',
        },
        {
            id: 'clear_draft',
            // App-level so it also works via always-listening (the
            // dictation-local branch only fires while dictating).
            phrases: ['clear draft', 'clear the draft',
                'empty draft', 'empty the draft'],
            ack: 'Draft cleared.',
        },
        {
            id: 'mic_on',
            // Starts full dictation hands-free (the wake recognizer
            // then hands the mic over to the dictation pipeline).
            phrases: ['turn on mic', 'turn on the mic', 'mic on',
                'start dictation', 'open dictation'],
            ack: 'Dictation on.',
        },
        {
            id: 'mic_off',
            phrases: ['turn off mic', 'turn off the mic', 'mic off',
                'stop dictation', 'close dictation'],
            ack: 'Dictation off.',
        },
        {
            id: 'reset_voice_view',
            // Toggles the voice cockpit exactly like the "?" button:
            // full voice GUI on, or back to the plain layout.
            phrases: ['reset', 'reset voice view', 'reset voice',
                'voice reset', 'toggle voice view', 'toggle voice'],
            ack: null,  // dispatcher acks the resulting state
        },
        {
            id: 'clear_transcript',
            phrases: ['clear transcript', 'clear the transcript',
                'clear raw', 'clear raw transcript', 'empty transcript'],
            ack: 'Transcript cleared.',
        },
        {
            id: 'remove_duplicate_words',
            phrases: ['remove duplicate words', 'remove duplicates',
                'remove repeated words', 'deduplicate', 'dedupe'],
            ack: 'Duplicates removed.',
        },
        {
            id: 'hide_model',
            phrases: ['hide model', 'hide models', 'hide the model',
                'hide model column'],
            ack: 'Model column hidden.',
        },
        {
            id: 'show_model',
            phrases: ['show model', 'show models', 'show the model',
                'show model column'],
            ack: 'Model column shown.',
        },
        {
            id: 'review_draft',
            // Splits the draft into numbered phrases for keep/remove
            // selection (the phrase-review mode).
            phrases: ['review draft', 'review the draft', 'split draft',
                'split the draft', 'phrase mode', 'phrases mode'],
            ack: 'Reviewing the draft.',
        },
        {
            id: 'keep_all',
            // Exact phrases must precede the 'keep' prefix command so
            // "keep all" isn't parsed as a (numberless) keep-list.
            phrases: ['keep all', 'keep everything'],
            ack: 'Keeping everything.',
        },
        {
            id: 'keep_phrases',
            prefixes: ['keep'],
            payload: 'rest',
            ack: null,  // dispatcher reports what was kept
        },
        {
            id: 'remove_phrases',
            // Placed after remove_duplicate_words so that exact phrase
            // wins over the 'remove' prefix.
            prefixes: ['remove', 'delete'],
            payload: 'rest',
            ack: null,
        },
        {
            id: 'apply_review',
            phrases: ['apply review', 'apply phrases', 'confirm review'],
            ack: 'Draft updated.',
        },
        {
            id: 'cancel_review',
            phrases: ['cancel review', 'cancel phrases', 'exit review',
                'close review'],
            ack: 'Review cancelled.',
        },
        {
            id: 'stop_listening',
            phrases: ['stop listening', 'voice off', 'go to sleep',
                'stop voice'],
            ack: 'Voice commands off.',
        },
    ];

    function normalize(text) {
        return String(text || '')
            .toLowerCase()
            .replace(/[.!?,;:]+$/, '')
            .replace(/\s+/g, ' ')
            .trim();
    }

    /*
     * Cheat-sheet content — single source for BOTH the "?" popover and
     * the voice column. Rows with docOnly are documented gestures, not
     * matchable commands (the node tests assert every other row's cmd
     * actually resolves through matchCommand, so the sheet can't drift
     * from the matcher).
     */
    const CHEAT_SHEET = [
        { section: 'Run control', rows: [
            { cmd: 'run query', desc: 'send the prompt' },
            { cmd: 'stop', desc: 'stop the run (confirms)' },
            { cmd: 'new session', desc: 'clean context (confirms)' },
        ]},
        { section: 'Approvals & questions', rows: [
            { cmd: 'approve / deny', desc: 'answer the approval card', docOnly: true },
            { cmd: 'approve all', desc: 'auto-approve this run' },
            { cmd: 'choose option 1–5', desc: 'answer a question card', docOnly: true },
            { cmd: 'yes / no', desc: 'answer a confirmation', docOnly: true },
        ]},
        { section: 'Prompt & dictation', rows: [
            { cmd: 'apply prompt', desc: 'commit the dictation draft' },
            { cmd: 'append / prepend prompt', desc: 'add the draft to the prompt', docOnly: true },
            { cmd: 'clear draft', desc: 'empty the draft pane' },
            { cmd: 'clear / empty prompt', desc: 'empty the prompt (confirms)', docOnly: true },
            { cmd: 'computer <edit>', desc: 'edit the draft by voice', docOnly: true },
            { cmd: 'review draft', desc: 'split the draft into phrases' },
            { cmd: 'keep 3 5 8 / remove 2 4', desc: 'choose phrases in review', docOnly: true },
            { cmd: 'apply / cancel review', desc: 'finish or exit phrase review', docOnly: true },
            { cmd: 'remove duplicate words', desc: 'dedupe the draft' },
            { cmd: 'clear transcript', desc: 'empty the raw transcript' },
            { cmd: 'hold Space', desc: 'push-to-talk edit mode', docOnly: true },
            { cmd: 'inject …', desc: 'queue a mid-run instruction', docOnly: true },
        ]},
        { section: 'Output & navigation', rows: [
            { cmd: 'read prompt', desc: 'speak the prompt aloud' },
            { cmd: 'read response', desc: 'speak the response aloud' },
            { cmd: 'stop reading', desc: 'silence speech' },
            { cmd: 'agent / direct mode', desc: 'switch mode', docOnly: true },
            { cmd: 'hide / show model', desc: 'toggle the model column', docOnly: true },
            { cmd: 'show / hide trace', desc: 'toggle the trace column', docOnly: true },
            { cmd: 'analyze trace', desc: 'AI analysis of the trace' },
        ]},
        { section: 'Voice itself', rows: [
            { cmd: 'turn mic on / off', desc: 'start/stop dictation', docOnly: true },
            { cmd: 'reset voice view', desc: 'toggle the whole voice GUI (? button)' },
            { cmd: 'show commands', desc: 'open the cheat sheet' },
            { cmd: 'hide commands', desc: 'close the cheat sheet' },
            { cmd: 'stop listening', desc: 'disarm always-listening' },
        ]},
    ];

    // "choose option two" / "option 3" / "choose the first one" → 2/3/1
    function matchOptionChoice(norm) {
        const m = /^(?:choose\s+)?(?:the\s+)?option\s+(?:number\s+)?(\w+)$/.exec(norm)
            || /^choose\s+(?:the\s+)?(\w+)(?:\s+one)?$/.exec(norm);
        if (!m) return null;
        const n = OPTION_WORDS[m[1]];
        return n ? { id: 'choose_option', payload: n } : null;
    }

    /**
     * Match a post-wake-word utterance against the command table.
     * Returns { id, payload?, ack?, confirm? } or null when nothing
     * matches (caller then falls back to edit instructions / "did you
     * mean …?").
     */
    function matchCommand(text) {
        const norm = normalize(text);
        if (!norm) return null;

        const option = matchOptionChoice(norm);
        if (option) return option;

        for (const cmd of COMMANDS) {
            if (cmd.phrases && cmd.phrases.includes(norm)) {
                return { id: cmd.id, ack: cmd.ack, confirm: !!cmd.confirm };
            }
            if (cmd.prefixes && cmd.payload === 'rest') {
                for (const p of cmd.prefixes) {
                    if (norm === p) return null;  // prefix without payload
                    if (norm.startsWith(p + ' ')) {
                        return {
                            id: cmd.id,
                            payload: norm.slice(p.length + 1).trim(),
                            ack: cmd.ack,
                            confirm: !!cmd.confirm,
                        };
                    }
                }
            }
        }
        return null;
    }

    // Dice coefficient on character bigrams — tiny, good enough for
    // "did you mean …?" suggestions on a ~60-phrase table.
    function bigrams(s) {
        const out = new Set();
        for (let i = 0; i < s.length - 1; i++) out.add(s.slice(i, i + 2));
        return out;
    }

    function similarity(a, b) {
        if (!a || !b) return 0;
        const A = bigrams(a);
        const B = bigrams(b);
        if (!A.size || !B.size) return 0;
        let hit = 0;
        for (const g of A) if (B.has(g)) hit++;
        return (2 * hit) / (A.size + B.size);
    }

    /** Best-guess phrase for an unmatched utterance ('' when hopeless). */
    function suggest(text) {
        const norm = normalize(text);
        if (!norm) return '';
        let best = '';
        let bestScore = 0.45;  // below this, suggestions are noise
                               // (0.3 lets "the weather…" match "stop
                               // the query" on shared 'th'/'he' bigrams)
        for (const cmd of COMMANDS) {
            for (const p of (cmd.phrases || cmd.prefixes || [])) {
                const score = similarity(norm, p);
                if (score > bestScore) {
                    bestScore = score;
                    best = p;
                }
            }
        }
        return best;
    }

    function extractWake(text) {
        const m = WAKE_RE.exec(String(text || ''));
        return m ? m[2].trim() : null;
    }

    // Which wake word opened the utterance ('computer', 'bob', …) or null.
    // app.js uses this to select the addressed persona's voice.
    function extractWakeName(text) {
        const m = WAKE_RE.exec(String(text || ''));
        return m ? m[1].toLowerCase() : null;
    }

    /**
     * Collapse consecutive duplicate words ("the the" -> "the",
     * "very very very" -> "very"). Consecutive runs only — repeated
     * words in different positions are legitimate and kept.
     */
    function dedupeWords(text) {
        return String(text || '')
            .replace(/\b(\w+)(\s+\1\b)+/gi, '$1')
            .replace(/[ \t]{2,}/g, ' ');
    }

    /**
     * Parse a spoken number list into 1-based phrase indexes:
     * "3 5 and 8" -> [3, 5, 8]; "one, two and four" -> [1, 2, 4].
     * Duplicates removed, order preserved.
     */
    const LIST_WORDS = {
        one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7,
        eight: 8, nine: 9, ten: 10, eleven: 11, twelve: 12,
        thirteen: 13, fourteen: 14, fifteen: 15, sixteen: 16,
        seventeen: 17, eighteen: 18, nineteen: 19, twenty: 20,
        first: 1, second: 2, third: 3, fourth: 4, fifth: 5, sixth: 6,
        seventh: 7, eighth: 8, ninth: 9, tenth: 10,
    };

    function parseNumberList(text) {
        const out = [];
        const seen = new Set();
        const tokens = normalize(text).split(' ');
        for (const raw of tokens) {
            // normalize() only strips trailing punctuation from the whole
            // string; list items carry their own ("one, two and four").
            const tok = raw.replace(/[.!?,;:]+$/, '');
            let n = null;
            if (/^\d+$/.test(tok)) n = parseInt(tok, 10);
            else if (LIST_WORDS[tok] != null) n = LIST_WORDS[tok];
            if (n && !seen.has(n)) {
                seen.add(n);
                out.push(n);
            }
        }
        return out;
    }

    return {
        get WAKE_RE() { return WAKE_RE; },
        get WAKE_NAMES() { return wakeNames.slice(); },
        COMMANDS: COMMANDS,
        CHEAT_SHEET: CHEAT_SHEET,
        normalize: normalize,
        matchCommand: matchCommand,
        suggest: suggest,
        extractWake: extractWake,
        extractWakeName: extractWakeName,
        setWakeNames: setWakeNames,
        dedupeWords: dedupeWords,
        parseNumberList: parseNumberList,
    };
}));
