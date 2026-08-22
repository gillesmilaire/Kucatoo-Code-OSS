/* Job announcements: chime + spoken notice when a background job
   (spinner event) finishes, honouring the audio preferences set on the
   main page — the Audio tab (TTS provider/model/voice, personas) and
   the response-column alert toggles — which persist in localStorage
   under 'model-harness-prefs' (shared same-origin by every page).

   Short messages can be clipped at their start when a speech engine
   wakes from idle, so every announcement "clears its throat" first:
   a chime plays, then a silent warm-up utterance opens the engine,
   and only then the real sentence is spoken. */
(function () {
    'use strict';

    const PREFS_KEY = 'model-harness-prefs';

    function prefs() {
        try {
            return JSON.parse(localStorage.getItem(PREFS_KEY) || '{}') || {};
        } catch (e) {
            return {};
        }
    }

    // ── Chime: WebAudio oscillators, no files (mirrors app.js
    //    beepSequence's envelope so the two sound like one family) ──
    let ctx = null;

    function audioCtx() {
        if (!ctx) {
            const AC = window.AudioContext || window.webkitAudioContext;
            if (!AC) return null;
            ctx = new AC();
        }
        if (ctx.state === 'suspended') ctx.resume().catch(() => {});
        return ctx;
    }

    // Browsers gate audio behind a user gesture; the click that started
    // the job usually qualifies, but resume the context on later input
    // too (covers pages opened long before their first announcement).
    ['pointerdown', 'keydown'].forEach(function (ev) {
        window.addEventListener(ev, function () {
            if (ctx) audioCtx();
        }, { passive: true });
    });

    function chime(notes) {
        const c = audioCtx();
        if (!c) return;
        let t = c.currentTime + 0.03;
        notes.forEach(function (pair) {
            const freq = pair[0], dur = pair[1];
            const osc = c.createOscillator();
            const gain = c.createGain();
            osc.type = 'sine';
            osc.frequency.value = freq;
            gain.gain.setValueAtTime(0.0001, t);
            gain.gain.exponentialRampToValueAtTime(0.22, t + 0.02);
            gain.gain.exponentialRampToValueAtTime(0.0001, t + dur);
            osc.connect(gain);
            gain.connect(c.destination);
            osc.start(t);
            osc.stop(t + dur + 0.02);
            t += dur;
        });
    }

    // ── Speech ────────────────────────────────────────────────────
    function speakBrowser(text) {
        if (!('speechSynthesis' in window)) return;
        const synth = window.speechSynthesis;
        let said = false;
        const say = function () {
            if (said) return;
            said = true;
            const u = new SpeechSynthesisUtterance(text);
            // Prefer the active persona's browser voice when one is
            // configured on the Audio tab (personas rows).
            try {
                const p = prefs();
                const list = (p.audio && p.audio.personas) || [];
                const persona = list.filter(function (x) { return x && x.name; })
                    .find(function (x) { return x.name === p.activePersona; })
                    || list[0];
                if (persona && /female|male/i.test(persona.gender || '')) {
                    const want = persona.gender.toLowerCase();
                    const voices = synth.getVoices() || [];
                    const match = voices.find(function (v) {
                        return want === 'female'
                            ? /female/i.test(v.name)
                            : /male/i.test(v.name) && !/female/i.test(v.name);
                    });
                    if (match) u.voice = match;
                }
            } catch (e) { /* defaults are fine */ }
            u.rate = 1.0;
            // speak() in the same tick as other synth calls can be
            // silently dropped on some Chrome builds — defer (same
            // trick as the console's speakAlert).
            setTimeout(function () { synth.speak(u); }, 50);
        };
        // Throat clear: a zero-volume syllable opens the engine so the
        // real sentence is not clipped at its start.
        const warm = new SpeechSynthesisUtterance('mm');
        warm.volume = 0;
        warm.onend = say;
        warm.onerror = say;
        try {
            synth.speak(warm);
        } catch (e) {
            say();
            return;
        }
        // Safety net: engines that never fire warm-up events still get
        // the sentence shortly.
        setTimeout(say, 400);
    }

    async function speakProvider(text) {
        const a = prefs().audio || {};
        let url = '/api/audio/tts';
        const tok = localStorage.getItem('kucatoo_api_token');
        if (tok) url += '?token=' + encodeURIComponent(tok);
        const res = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                text: text,
                provider: a.tts_provider || '',
                model: a.tts_model || '',
                voice: a.tts_voice || '',
            }),
        });
        const data = await res.json().catch(function () { return null; });
        if (!res.ok || !data || !data.ok || !data.url) {
            throw new Error('tts failed');
        }
        await new Promise(function (resolve, reject) {
            const au = new Audio(data.url);
            au.onended = resolve;
            au.onerror = reject;
            au.play().catch(reject);
        });
    }

    async function speak(text) {
        const a = prefs().audio || {};
        if (a.tts_provider) {
            try {
                await speakProvider(text);
                return;
            } catch (e) { /* budget cap, network, codec — fall back */ }
        }
        speakBrowser(text);
    }

    // ── Public API ────────────────────────────────────────────────
    // event(ok, text): ok selects the success/failure chime pair;
    // text is the spoken sentence (plain text, keep it short).
    window.JobAnnounce = {
        event: function (ok, text) {
            const p = prefs();
            const beepOn = p.alertBeep !== false;    // default ON, like
            const speechOn = p.alertSpeech !== false; // console alerts
            if (!beepOn && !speechOn) return;
            if (beepOn) {
                chime(ok ? [[660, 0.12], [880, 0.22]]
                        : [[440, 0.15], [330, 0.30]]);
            }
            if (speechOn) {
                // Let the chime land first — the pause doubles as the
                // pre-roll that stops the first word being clipped.
                setTimeout(function () { speak(text); },
                           beepOn ? 350 : 0);
            }
        },
    };
})();
