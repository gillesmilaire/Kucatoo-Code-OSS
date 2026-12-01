/* Regression tests for preflight agent-mode precedence. */

'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(
    path.join(__dirname, '..', '..', 'static', 'js', 'app.js'),
    'utf8'
);
const functionSource = source.match(
    /function preflightModeSuggestion\(currentMode, suggestedMode\) \{[\s\S]*?\n    \}/
);
assert.ok(functionSource, 'preflightModeSuggestion must remain extractable');
const modeSuggestion = new Function(
    functionSource[0] + '\nreturn preflightModeSuggestion;'
)();

test('Write & Test is never downgraded to a read-only mode', () => {
    assert.equal(modeSuggestion('write_test', 'explore'), null);
    assert.equal(modeSuggestion('write_test', 'plan'), null);
});

test('Write (no test) is never downgraded to a read-only mode', () => {
    assert.equal(modeSuggestion('write_no_test', 'explore'), null);
    assert.equal(modeSuggestion('write_no_test', 'plan'), null);
});

test('Other mode suggestions remain available', () => {
    assert.equal(modeSuggestion('explore', 'write_test'), 'write_test');
    assert.equal(modeSuggestion('plan', 'write_no_test'), 'write_no_test');
    assert.equal(modeSuggestion('write_test', 'write_no_test'), 'write_no_test');
    assert.equal(modeSuggestion('write_test', 'write_test'), 'write_test');
    assert.equal(modeSuggestion('write_test', undefined), null);
});

test('The preflight gate applies the precedence filter', () => {
    assert.ok(source.includes(
        'suggest.mode = preflightModeSuggestion(state.agentMode, suggest.mode);'
    ));
});

// Workspace-scope tests exercise the real gate and banner functions without
// booting the full Studio page.
function extractAppFunction(name, isAsync) {
    const match = source.match(new RegExp(
        (isAsync ? 'async function ' : 'function ') + name +
        '\\([^)]*\\) \\{[\\s\\S]*?\\n    \\}'
    ));
    assert.ok(match, name + ' must remain extractable');
    return match[0];
}

const scope = {
    current: { name: 'Yuping-Art', path: 'F:/Sites/Yuping-Art' },
    requested: {
        name: 'Kucatoo-Code', path: 'F:/Kucatoo/Sites/Kucatoo-Code/dev',
        can_switch: true, activation: 'project',
    },
    requires_switch: true,
};

function makePreflightHarness(options) {
    options = options || {};
    const state = {
        preflightIgnore: !!options.ignore,
        preflightPending: null,
        preflightWorkspaceScope: null,
        preflightReferenceScope: null,
        agentMode: 'explore',
        mode: 'direct',
        activeModel: 'test-model',
        referenceAccess: options.referenceAccess || [],
        referenceAttachments: options.referenceAttachments || [],
    };
    const els = {
        runTarget: { value: options.target || '' },
        promptInput: { value: 'Modify the requested project' },
        preflightBanner: { hidden: true },
        preflightTitle: { textContent: '' },
        preflightLines: { innerHTML: '' },
        preflightSwitchBtn: { textContent: '', title: '', disabled: false },
        preflightAsIsBtn: { textContent: '', title: '', disabled: false },
        preflightDismissBtn: { textContent: '' },
        preflightIgnoreLabel: { hidden: false },
    };
    const calls = { preflight: 0, refresh: 0, run: 0, events: [] };
    const apiFetch = async () => {
        calls.preflight += 1;
        return { json: async () => options.payload || {} };
    };
    const activateProject = async (projectPath, projectName) => {
        calls.events.push('activate:' + projectName + ':' + projectPath);
        return options.activateResult !== false;
    };
    const loadWorkspaces = async () => {
        calls.refresh += 1;
        calls.events.push('refresh');
    };
    const doRunQuery = () => {
        calls.run += 1;
        calls.events.push('run');
    };
    const escapeHtml = (value) => String(value).replace(/[&<>"']/g, (ch) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
    const functions = [
        'hidePreflightBanner', 'showPreflightBanner',
        'preflightModeSuggestion', 'preflightGate', 'handlePreflightSwitch',
        'handlePreflightAsIs', 'handlePreflightDismiss',
    ].map((name) => extractAppFunction(
        name, name === 'preflightGate' || name === 'handlePreflightSwitch'
    )).join('\n');
    const api = new Function(
        'state', 'els', 'apiFetch', 'appendTrace', 'alertNeedsAttention',
        'escapeHtml', 'activateProject', 'loadWorkspaces', 'doRunQuery',
        'applyPreflightSuggestion',
        functions + '\nreturn { preflightGate, handlePreflightSwitch, ' +
        'handlePreflightAsIs, handlePreflightDismiss };'
    )(
        state, els, apiFetch, () => {}, () => {}, escapeHtml,
        activateProject, loadWorkspaces, doRunQuery, () => {}
    );
    return { state, els, calls, ...api };
}

test('Workspace scope blocks split runs even when suggestions are ignored', async () => {
    const harness = makePreflightHarness({
        ignore: true,
        target: 'split:worker-1',
        payload: { workspace_scope: scope, suggest: { use_agent: true } },
    });
    assert.equal(await harness.preflightGate(), false);
    assert.equal(harness.calls.preflight, 1);
    assert.equal(harness.els.preflightBanner.hidden, false);
    assert.match(harness.els.preflightLines.innerHTML, /Yuping-Art/);
    assert.match(harness.els.preflightLines.innerHTML, /F:\/Sites\/Yuping-Art/);
    assert.match(harness.els.preflightLines.innerHTML, /Kucatoo-Code/);
    assert.match(
        harness.els.preflightLines.innerHTML,
        /F:\/Kucatoo\/Sites\/Kucatoo-Code\/dev/
    );
    assert.equal(harness.els.preflightSwitchBtn.textContent,
        'Switch to Kucatoo-Code + run');
    assert.equal(harness.els.preflightAsIsBtn.textContent,
        'Keep Yuping-Art + do not run');
    assert.equal(harness.els.preflightIgnoreLabel.hidden, true);
});

test('Remote slot-only runs still skip local workspace scope', async () => {
    const harness = makePreflightHarness({
        target: 'slot:worker-1',
        payload: { workspace_scope: scope },
    });
    assert.equal(await harness.preflightGate(), true);
    assert.equal(harness.calls.preflight, 0);
    assert.equal(harness.els.preflightBanner.hidden, true);
});

test('Scope banner escapes workspace names and paths', async () => {
    const unsafeScope = {
        ...scope,
        requested: {
            ...scope.requested,
            name: 'Kucatoo <Code>', path: 'F:/Kucatoo/<dev>',
        },
    };
    const harness = makePreflightHarness({
        payload: { workspace_scope: unsafeScope },
    });
    assert.equal(await harness.preflightGate(), false);
    assert.match(harness.els.preflightLines.innerHTML, /Kucatoo &lt;Code&gt;/);
    assert.match(harness.els.preflightLines.innerHTML, /F:\/Kucatoo\/&lt;dev&gt;/);
    assert.doesNotMatch(harness.els.preflightLines.innerHTML, /Kucatoo <Code>/);
});

test('Scope Switch awaits activation and refresh before running', async () => {
    const harness = makePreflightHarness({
        payload: { workspace_scope: scope },
    });
    await harness.preflightGate();
    await harness.handlePreflightSwitch();
    assert.deepEqual(harness.calls.events, [
        'activate:Kucatoo-Code:' + scope.requested.path,
        'refresh',
        'run',
    ]);
    assert.equal(harness.els.preflightBanner.hidden, true);
});

test('Failed scope activation never refreshes or runs', async () => {
    const harness = makePreflightHarness({
        activateResult: false,
        payload: { workspace_scope: scope },
    });
    await harness.preflightGate();
    await harness.handlePreflightSwitch();
    assert.equal(harness.calls.refresh, 0);
    assert.equal(harness.calls.run, 0);
    assert.equal(harness.els.preflightBanner.hidden, false);
    assert.equal(harness.els.preflightSwitchBtn.disabled, false);
});

test('Keep current hides the scope banner without running or querying', async () => {
    const harness = makePreflightHarness({
        payload: { workspace_scope: scope },
    });
    await harness.preflightGate();
    const preflightCalls = harness.calls.preflight;
    harness.handlePreflightAsIs();
    assert.equal(harness.calls.run, 0);
    assert.equal(harness.calls.preflight, preflightCalls);
    assert.equal(harness.els.preflightBanner.hidden, true);
});

test('Dismiss hides the scope banner without running or querying', async () => {
    const harness = makePreflightHarness({
        payload: { workspace_scope: scope },
    });
    await harness.preflightGate();
    const preflightCalls = harness.calls.preflight;
    harness.handlePreflightDismiss();
    assert.equal(harness.calls.run, 0);
    assert.equal(harness.calls.preflight, preflightCalls);
    assert.equal(harness.els.preflightBanner.hidden, true);
});

test('Workspace controls are disabled by run state', () => {
    assert.ok(source.includes('els.workspaceSelect.disabled = running;'));
    assert.ok(source.includes("document.querySelectorAll('.files-ws-btn')"));
});

test('Reference reads offer Run read-only without a workspace switch', async () => {
    const readScope = {
        ...scope,
        operation: 'read',
        requires_switch: false,
        reference_scope: {
            reference_id: 'ref-1', name: 'API <docs>', type: 'web', read_only: true,
        },
    };
    const harness = makePreflightHarness({
        payload: { workspace_scope: readScope },
    });
    assert.equal(await harness.preflightGate(), false);
    assert.equal(harness.els.preflightSwitchBtn.textContent, 'Run read-only');
    assert.equal(harness.els.preflightAsIsBtn.textContent, 'Do not run');
    assert.match(harness.els.preflightLines.innerHTML, /API &lt;docs&gt;/);
    await harness.handlePreflightSwitch();
    assert.deepEqual(harness.calls.events, ['run']);
});

test('Explicit reference chips skip the duplicate read-only preflight gate', async () => {
    const readScope = {
        ...scope,
        operation: 'read',
        requires_switch: false,
        reference_scope: {
            reference_id: 'ref-1', name: 'Kucatoo-Voice Code', type: 'local', read_only: true,
        },
    };
    for (const grant of (
            [{ referenceAccess: [{ reference_id: 'ref-1', path: '' }] },
             { referenceAttachments: [{ reference_id: 'ref-1', path: 'spec.md' }] }])) {
        const harness = makePreflightHarness({
            ...grant, payload: { workspace_scope: readScope },
        });
        assert.equal(await harness.preflightGate(), true);
        assert.equal(harness.els.preflightBanner.hidden, true);
        assert.equal(harness.state.preflightReferenceScope, null);
        assert.equal(harness.calls.preflight, 1);
    }
});

test('Reference read secondary action does not run', async () => {
    const harness = makePreflightHarness({
        payload: {
            reference_scope: { reference_id: 'ref-1', name: 'Docs', read_only: true },
            workspace_scope: { ...scope, requires_switch: false },
        },
    });
    await harness.preflightGate();
    harness.handlePreflightAsIs();
    assert.equal(harness.calls.run, 0);
    assert.equal(harness.els.preflightBanner.hidden, true);
});

test('Reference writes retain switch-only behavior', async () => {
    const writeScope = {
        ...scope,
        operation: 'write',
        reference_scope: {
            reference_id: 'ref-1', name: 'Docs', type: 'web', read_only: true,
        },
    };
    const harness = makePreflightHarness({
        payload: { workspace_scope: writeScope },
    });
    assert.equal(await harness.preflightGate(), false);
    assert.equal(harness.state.preflightReferenceScope, null);
    assert.equal(harness.els.preflightSwitchBtn.textContent,
        'Switch to Kucatoo-Code + run');
    harness.handlePreflightAsIs();
    assert.equal(harness.calls.run, 0);
});
