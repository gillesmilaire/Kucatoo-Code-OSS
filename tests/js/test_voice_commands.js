/*
 * Voice command matcher — node test suite (built-in node:test runner).
 *
 * Covers static/js/voice-commands.js: the wake-word grammar, exact
 * phrase matching, payload commands (inject / choose option), the
 * confirm flag, normalization, and the "did you mean …?" suggester.
 *
 * Run with:
 *   node --test tests/js/
 */

'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

const VC = require('../../static/js/voice-commands.js');

// ------------------------------------------------------------ wake grammar

test('wake word extraction accepts filler punctuation and case', () => {
    assert.equal(VC.extractWake('computer approve'), 'approve');
    assert.equal(VC.extractWake('Computer, approve'), 'approve');
    assert.equal(VC.extractWake('COMPUTER: run query'), 'run query');
    assert.equal(VC.extractWake('computer.   show trace'), 'show trace');
});

test('non-wake utterances are not commands', () => {
    assert.equal(VC.extractWake('approve'), null);
    assert.equal(VC.extractWake('hey computer approve'), null);  // prefix only
    assert.equal(VC.extractWake('computers approve'), null);
    assert.equal(VC.extractWake(''), null);
});

test('persona wake names are recognized once injected', () => {
    VC.setWakeNames(['bob', 'dick', 'jane', 'pat']);
    assert.equal(VC.extractWake('bob approve'), 'approve');
    assert.equal(VC.extractWake('Dick, show trace'), 'show trace');
    assert.equal(VC.extractWake('Jane: run query'), 'run query');
    assert.equal(VC.extractWake('pat stop'), 'stop');
});

test('extractWakeName reports which persona was addressed', () => {
    VC.setWakeNames(['bob', 'dick', 'jane', 'pat']);
    assert.equal(VC.extractWakeName('bob approve'), 'bob');
    assert.equal(VC.extractWakeName('DICK, hi'), 'dick');
    assert.equal(VC.extractWakeName('Jane run query'), 'jane');
    assert.equal(VC.extractWakeName('Pat, stop'), 'pat');
    assert.equal(VC.extractWakeName('computer approve'), 'computer');
    assert.equal(VC.extractWakeName('approve'), null);
    // \b guard: longer words starting with a name must not match.
    assert.equal(VC.extractWakeName('patrick approve'), null);
    assert.equal(VC.extractWakeName('bobby approve'), null);
    assert.equal(VC.extractWakeName('jane\'s approve'), 'jane');  // possessive ok
});

test('setWakeNames rebuilds the matcher from user-defined names', () => {
    VC.setWakeNames(['xander', 'lydia']);
    assert.equal(VC.extractWakeName('xander hello'), 'xander');
    assert.equal(VC.extractWake('Lydia, run query'), 'run query');
    assert.equal(VC.extractWakeName('bob approve'), null);  // no longer a wake word
    assert.equal(VC.extractWakeName('computer hi'), 'computer');  // always kept
    VC.setWakeNames([]);  // back to the neutral default only
    assert.equal(VC.extractWakeName('xander hello'), null);
    assert.equal(VC.extractWakeName('computer hi'), 'computer');
});

test('bare wake word yields an empty remainder', () => {
    assert.equal(VC.extractWake('computer'), '');
    assert.equal(VC.matchCommand(''), null);  // empty is not a command
});

// ------------------------------------------------------------ exact phrases

test('run control commands', () => {
    assert.equal(VC.matchCommand('run query').id, 'run_query');
    assert.equal(VC.matchCommand('Run it!').id, 'run_query');
    const stop = VC.matchCommand('stop');
    assert.equal(stop.id, 'stop');
    assert.equal(stop.confirm, true);  // destructive: asks "are you sure?"
    const ns = VC.matchCommand('new session');
    assert.equal(ns.id, 'new_session');
    assert.equal(ns.confirm, true);
});

test('approval commands', () => {
    assert.equal(VC.matchCommand('approve').id, 'approve');
    assert.equal(VC.matchCommand('deny').id, 'deny');
    assert.equal(VC.matchCommand('approve all').id, 'approve_all');
    assert.equal(VC.matchCommand('approve').confirm, false);
});

test('mode and trace commands', () => {
    assert.equal(VC.matchCommand('agent mode').id, 'agent_mode');
    assert.equal(VC.matchCommand('direct mode').id, 'direct_mode');
    assert.equal(VC.matchCommand('show trace').id, 'show_trace');
    assert.equal(VC.matchCommand('hide trace').id, 'hide_trace');
    assert.equal(VC.matchCommand('close trace').id, 'hide_trace');
    assert.equal(VC.matchCommand('analyse trace').id, 'analyze_trace');
});

test('output commands', () => {
    assert.equal(VC.matchCommand('read prompt').id, 'read_prompt');
    assert.equal(VC.matchCommand('read the prompt').id, 'read_prompt');
    assert.equal(VC.matchCommand('read response').id, 'read_response');
    assert.equal(VC.matchCommand('stop reading').id, 'stop_reading');
    assert.equal(VC.matchCommand('stop listening').id, 'stop_listening');
});

test('prompt and help commands', () => {
    // "apply prompt" is the documented word; "use as prompt" was
    // dropped as error-prone and must NOT match.
    assert.equal(VC.matchCommand('apply prompt').id, 'apply_prompt');
    assert.equal(VC.matchCommand('apply the draft').id, 'apply_prompt');
    assert.equal(VC.matchCommand('append prompt').id, 'append_prompt');
    assert.equal(VC.matchCommand('append to prompt').id, 'append_prompt');
    assert.equal(VC.matchCommand('prepend prompt').id, 'prepend_prompt');
    assert.equal(VC.matchCommand('prepend the prompt').id, 'prepend_prompt');
    assert.equal(VC.matchCommand('use as prompt'), null);
    assert.equal(VC.matchCommand('use that'), null);
    const cp = VC.matchCommand('clear prompt');
    assert.equal(cp.id, 'clear_prompt');
    assert.equal(cp.confirm, true);  // destructive: asks "are you sure?"
    assert.equal(VC.matchCommand('empty prompt').id, 'clear_prompt');
    assert.equal(VC.matchCommand('empty the prompt').id, 'clear_prompt');
    assert.equal(VC.matchCommand('clear draft').id, 'clear_draft');
    assert.equal(VC.matchCommand('clear the draft').id, 'clear_draft');
    assert.equal(VC.matchCommand('empty draft').id, 'clear_draft');
    assert.equal(VC.matchCommand('cheat sheet').id, 'cheat_sheet');
    assert.equal(VC.matchCommand('voice commands').id, 'cheat_sheet');
    assert.equal(VC.matchCommand('help').id, 'cheat_sheet');
    assert.equal(VC.matchCommand('show commands').id, 'cheat_sheet');
    assert.equal(VC.matchCommand('show cheat sheet').id, 'cheat_sheet');
    assert.equal(VC.matchCommand('hide commands').id, 'hide_cheat_sheet');
    assert.equal(VC.matchCommand('hide cheat sheet').id, 'hide_cheat_sheet');
    assert.equal(VC.matchCommand('close cheat sheet').id, 'hide_cheat_sheet');
    assert.equal(VC.matchCommand('turn on mic').id, 'mic_on');
    assert.equal(VC.matchCommand('start dictation').id, 'mic_on');
    assert.equal(VC.matchCommand('turn off mic').id, 'mic_off');
    assert.equal(VC.matchCommand('stop dictation').id, 'mic_off');
    assert.equal(VC.matchCommand('reset').id, 'reset_voice_view');
    assert.equal(VC.matchCommand('reset voice view').id, 'reset_voice_view');
    // "reset session" stays a new_session command, not a voice toggle.
    assert.equal(VC.matchCommand('reset session').id, 'new_session');
    assert.equal(VC.matchCommand('clear transcript').id, 'clear_transcript');
    assert.equal(VC.matchCommand('clear raw').id, 'clear_transcript');
    assert.equal(VC.matchCommand('remove duplicate words').id,
        'remove_duplicate_words');
    assert.equal(VC.matchCommand('deduplicate').id, 'remove_duplicate_words');
    assert.equal(VC.matchCommand('hide model').id, 'hide_model');
    assert.equal(VC.matchCommand('show model').id, 'show_model');
    assert.equal(VC.matchCommand('review draft').id, 'review_draft');
    assert.equal(VC.matchCommand('split draft').id, 'review_draft');
    assert.equal(VC.matchCommand('keep all').id, 'keep_all');
    const keep = VC.matchCommand('keep 3 5 and 8');
    assert.equal(keep.id, 'keep_phrases');
    assert.equal(keep.payload, '3 5 and 8');
    const rem = VC.matchCommand('remove 2 and 4');
    assert.equal(rem.id, 'remove_phrases');
    assert.equal(rem.payload, '2 and 4');
    assert.equal(VC.matchCommand('delete 1').id, 'remove_phrases');
    // 'remove duplicate words' must stay an exact-phrase match, not a
    // numberless remove-list.
    assert.equal(VC.matchCommand('remove duplicate words').id,
        'remove_duplicate_words');
    assert.equal(VC.matchCommand('apply review').id, 'apply_review');
    assert.equal(VC.matchCommand('cancel review').id, 'cancel_review');
});

test('parseNumberList handles digits, words and ordinals', () => {
    assert.deepEqual(VC.parseNumberList('3 5 and 8'), [3, 5, 8]);
    assert.deepEqual(VC.parseNumberList('one, two and four'), [1, 2, 4]);
    assert.deepEqual(VC.parseNumberList('2 2 2 7'), [2, 7]);
    assert.deepEqual(VC.parseNumberList('the third and the fifth'),
        [3, 5]);
    assert.deepEqual(VC.parseNumberList('nothing numeric'), []);
    assert.deepEqual(VC.parseNumberList(''), []);
});

test('dedupeWords collapses consecutive repeats only', () => {
    assert.equal(VC.dedupeWords('the the cat'), 'the cat');
    assert.equal(VC.dedupeWords('very very very good'), 'very good');
    assert.equal(VC.dedupeWords('The the cat'), 'The cat');  // keeps first form
    // non-consecutive repeats are legitimate and kept
    assert.equal(VC.dedupeWords('the cat and the dog'), 'the cat and the dog');
    assert.equal(VC.dedupeWords('no duplicates here'), 'no duplicates here');
    assert.equal(VC.dedupeWords(''), '');
});

// ------------------------------------------------------------ payload commands

test('inject captures the rest of the utterance', () => {
    const m = VC.matchCommand('inject use pathlib instead of os.path');
    assert.equal(m.id, 'inject');
    assert.equal(m.payload, 'use pathlib instead of os.path');
});

test('inject without a payload is not a command', () => {
    assert.equal(VC.matchCommand('inject'), null);
});

test('choose option accepts words, digits and ordinals', () => {
    assert.deepEqual(VC.matchCommand('choose option two').payload, 2);
    assert.deepEqual(VC.matchCommand('option 3').payload, 3);
    assert.deepEqual(VC.matchCommand('choose the first one').payload, 1);
    assert.deepEqual(VC.matchCommand('choose option five').payload, 5);
    const m = VC.matchCommand('choose option two');
    assert.equal(m.id, 'choose_option');
});

test('out-of-vocabulary option words do not match', () => {
    assert.equal(VC.matchCommand('choose option bananas'), null);
});

// ------------------------------------------------------------ normalization

test('matching is case- and punctuation-insensitive', () => {
    assert.equal(VC.matchCommand('APPROVE!').id, 'approve');
    assert.equal(VC.matchCommand('approve…'.replace('…', '...')).id, 'approve');
    assert.equal(VC.matchCommand('  approve   ').id, 'approve');
});

test('edit instructions are NOT app commands (fallback preserved)', () => {
    assert.equal(VC.matchCommand('make it shorter'), null);
    assert.equal(VC.matchCommand('rewrite the second paragraph'), null);
    assert.equal(VC.matchCommand('use as prompt'), null);  // dictation-local
});

// ------------------------------------------------------------ suggestions

test('suggest finds the closest command for near-misses', () => {
    assert.equal(VC.suggest('improve'), 'approve');
    assert.equal(VC.suggest('aprove'), 'approve');
    assert.equal(VC.suggest('stop querry'), 'stop query');
});

test('suggest stays quiet on unrelated text', () => {
    assert.equal(VC.suggest('the weather is nice today'), '');
    assert.equal(VC.suggest('xyzzy plugh'), '');
});

// ------------------------------------------------------------ table sanity

test('command table covers the documented v1 vocabulary', () => {
    const ids = new Set(VC.COMMANDS.map((c) => c.id));
    for (const id of [
        'run_query', 'stop', 'new_session', 'approve', 'deny',
        'approve_all', 'inject', 'read_prompt', 'read_response',
        'stop_reading',
        'agent_mode', 'direct_mode', 'show_trace', 'hide_trace',
        'analyze_trace',
        'stop_listening', 'cheat_sheet', 'hide_cheat_sheet',
        'apply_prompt', 'append_prompt', 'prepend_prompt',
        'clear_prompt', 'clear_draft', 'mic_on', 'mic_off',
        'reset_voice_view',
        'clear_transcript', 'remove_duplicate_words', 'hide_model',
        'show_model', 'review_draft', 'keep_all', 'keep_phrases',
        'remove_phrases', 'apply_review', 'cancel_review',
    ]) {
        assert.ok(ids.has(id), 'missing command: ' + id);
    }
});

test('phrases are unique across the table', () => {
    const seen = new Map();
    for (const cmd of VC.COMMANDS) {
        for (const p of (cmd.phrases || [])) {
            assert.ok(!seen.has(p),
                `phrase "${p}" claimed by both ${seen.get(p)} and ${cmd.id}`);
            seen.set(p, cmd.id);
        }
    }
});

// ------------------------------------------------------------ cheat sheet

test('cheat sheet cannot drift from the matcher', () => {
    // Every documented command row (not docOnly gestures) must resolve
    // through matchCommand — otherwise the UI documents dead phrases.
    assert.ok(Array.isArray(VC.CHEAT_SHEET) && VC.CHEAT_SHEET.length > 0);
    const sections = new Set();
    for (const group of VC.CHEAT_SHEET) {
        assert.ok(group.section, 'group missing section');
        sections.add(group.section);
        assert.ok(group.rows.length > 0, group.section + ' has no rows');
        for (const row of group.rows) {
            if (row.docOnly) continue;
            const m = VC.matchCommand(row.cmd);
            assert.ok(m, `cheat sheet row "${row.cmd}" matches no command`);
        }
    }
    // The five documented sections are all present.
    for (const s of ['Run control', 'Approvals & questions',
        'Prompt & dictation', 'Output & navigation', 'Voice itself']) {
        assert.ok(sections.has(s), 'missing section: ' + s);
    }
});
