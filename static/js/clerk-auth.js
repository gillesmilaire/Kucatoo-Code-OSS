/* =============================================================
   Clerk authentication (optional, full-stack)

   Active only when the server injected window.CLERK_PUBLISHABLE_KEY
   (CLERK_PUBLISHABLE_KEY / VITE_CLERK_PUBLISHABLE_KEY in .env). Loads
   Clerk's browser SDK from the instance's own CDN host, signs the user
   in, and lets app.js attach the session JWT to every API call
   (verified server-side in model_harness/web/auth_clerk.py).

   Plain script, no modules — loaded BEFORE app.js. Exposes:
     window.KucatooClerk = { enabled, isSignedIn(), getToken(), mountUI() }
   When no key is configured the API is an inert stub (feature off).
   ============================================================= */

(function () {
    'use strict';

    var clerk = null;

    // Inert stub, replaced below when a publishable key is present.
    var api = {
        enabled: false,
        isSignedIn: function () { return Promise.resolve(false); },
        getToken: function () { return Promise.resolve(null); },
        mountUI: function () { return Promise.resolve(); },
        renderHeader: function () { return Promise.resolve(); },
        openSignIn: function () { return Promise.resolve(); },
        openSignUp: function () { return Promise.resolve(); },
        reloadIfSignedIn: function () { return Promise.resolve(); },
        signOut: function () { return Promise.resolve(); },
    };
    window.KucatooClerk = api;

    var pk = window.CLERK_PUBLISHABLE_KEY;
    if (!pk) return;  // feature off — default local behavior unchanged

    // Clerk session cookies are Secure + SameSite=None: over plain http
    // they only persist on secure-context hosts (localhost counts,
    // 127.0.0.1 does NOT). Redirect to localhost once so the session can
    // actually survive a page load.
    if (window.location.hostname === '127.0.0.1') {
        window.location.replace(
            'http://localhost:' + window.location.port +
            window.location.pathname + window.location.search);
        return;
    }

    // Derive the Clerk Frontend API domain from the publishable key:
    // atob(pk.split('_')[2]).slice(0, -1) — mirrors auth_clerk.py.
    function deriveDomain(key) {
        try {
            var segment = key.split('_')[2];
            var decoded = atob(segment);
            return decoded.slice(0, -1);  // drop the trailing '$'
        } catch (_) {
            return null;
        }
    }

    function loadScript(src, attrs) {
        return new Promise(function (resolve, reject) {
            var el = document.createElement('script');
            el.src = src;
            el.async = true;
            el.crossOrigin = 'anonymous';
            if (attrs) {
                for (var k in attrs) el.setAttribute(k, attrs[k]);
            }
            el.onload = function () { resolve(); };
            el.onerror = function () { reject(new Error('failed to load ' + src)); };
            document.head.appendChild(el);
        });
    }

    // Load clerk-js then the UI bundle (sequential), then initialize.
    // NOTE: the CDN browser build is NOT a class — it auto-instantiates on
    // load and expects the key in a data-clerk-publishable-key attribute on
    // its own script tag; window.Clerk is then a ready-made instance whose
    // .load() we call (no `new`).
    var ready = (async function () {
        var domain = deriveDomain(pk);
        if (!domain) return;
        try {
            await loadScript(
                'https://' + domain + '/npm/@clerk/clerk-js@5/dist/clerk.browser.js',
                { 'data-clerk-publishable-key': pk });
            await loadScript('https://' + domain + '/npm/@clerk/ui@1/dist/ui.browser.js');
            clerk = window.Clerk;
            if (!clerk || typeof clerk.load !== 'function') {
                throw new Error('clerk.browser.js did not expose a Clerk instance');
            }
            await clerk.load({
                ui: { ClerkUI: window.__internal_ClerkUICtor },
                // After sign-out, land back on the public landing page
                // (logged-out visitors get the marketing page, not the app).
                afterSignOutUrl: '/',
            });
            api.enabled = true;
            // Bridge cookie: Clerk's own __session cookie lives on the
            // frontend domain (clerk.kucatoo.ai), invisible to this app's
            // backend. Mirror the session token into a FIRST-PARTY cookie so
            // server-rendered pages (the "/" landing-vs-app split) can detect
            // auth on a fresh page load.
            var syncSessionCookie = function () {
                if (clerk && clerk.session) {
                    clerk.session.getToken().then(function (token) {
                        if (token) {
                            document.cookie = '__kucatoo_clerk=' +
                                encodeURIComponent(token) +
                                '; path=/; samesite=lax; max-age=43200';
                        }
                    }).catch(function () {});
                } else {
                    document.cookie = '__kucatoo_clerk=; path=/; max-age=0';
                }
            };
            clerk.addListener(syncSessionCookie);
            syncSessionCookie();
            // Universal token attachment: wrap window.fetch so EVERY
            // same-origin /api/* call carries the session JWT when signed
            // in — including the raw fetch() call sites that bypass
            // app.js's apiFetch (audio settings/voices/pricing, etc.).
            var origFetch = window.fetch.bind(window);
            window.fetch = async function (input, init) {
                try {
                    var url = typeof input === 'string' ? input : (input && input.url) || '';
                    var isApi = url.indexOf('/api/') !== -1 && url.indexOf('://') === -1;
                    if (isApi && clerk && clerk.session) {
                        var token = await clerk.session.getToken();
                        if (token) {
                            init = init || {};
                            var headers = new Headers(init.headers || {});
                            if (!headers.has('Authorization')) {
                                headers.set('Authorization', 'Bearer ' + token);
                            }
                            init.headers = headers;
                        }
                    }
                } catch (_) { /* token hiccup — proceed without it */ }
                return origFetch(input, init);
            };
        } catch (err) {
            // Fail-open: without the SDK the app behaves as if Clerk were
            // not configured (existing auth paths still apply).
            console.warn('Clerk initialization failed:', err);
            clerk = null;
        }
    })();

    api.isSignedIn = async function () {
        await ready;
        return !!(api.enabled && clerk && clerk.session);
    };

    // Open Clerk's hosted sign-in/sign-up directly (used by the public
    // landing page CTAs). Redirects back to '/' after auth.
    api.openSignIn = async function () {
        await ready;
        if (!api.enabled || !clerk) return;
        try {
            clerk.openSignIn({
                afterSignInUrl: '/',
                afterSignUpUrl: '/',
            });
        } catch (e) {
            console.warn('Clerk openSignIn failed:', e);
        }
    };

    // Sign-up variant (landing "Get started" for new users).
    api.openSignUp = async function () {
        await ready;
        if (!api.enabled || !clerk) return;
        try {
            clerk.openSignUp({
                afterSignInUrl: '/',
                afterSignUpUrl: '/',
            });
        } catch (e) {
            console.warn('Clerk openSignUp failed:', e);
        }
    };

    // Landing page boot: if the visitor is already signed in, ensure the
    // bridge cookie is set and reload so the server renders the app (not the
    // landing page). Guarded against a reload loop via the __rel=1 flag.
    api.reloadIfSignedIn = async function () {
        await ready;
        if (!api.enabled || !clerk || !clerk.session) return;
        if (/__rel=1/.test(window.location.search)) return;
        try {
            var token = await clerk.session.getToken();
            if (token) {
                document.cookie = '__kucatoo_clerk=' + encodeURIComponent(token) +
                    '; path=/; samesite=lax; max-age=43200';
            }
        } catch (_) {}
        var sep = window.location.search ? '&' : '?';
        window.location.replace(
            window.location.pathname + window.location.search + sep + '__rel=1');
    };

    // Clerk session JWTs live ~60s; getToken() handles refresh, so call
    // it per request — no manual caching.
    api.getToken = async function () {
        await ready;
        if (!api.enabled || !clerk || !clerk.session) return null;
        try {
            return await clerk.session.getToken();
        } catch (_) {
            return null;
        }
    };

    // Sign the current Clerk session out (landing "Sign out" button).
    api.signOut = async function () {
        await ready;
        if (!api.enabled || !clerk) return;
        try {
            await clerk.signOut();
        } catch (e) {
            console.warn('Clerk signOut failed:', e);
        }
        window.location.reload();
    };

    // Header slot: UserButton when signed in; a small "Sign in" button
    // when signed out — even in friction-free local setups, so there is
    // always a visible way to authenticate. One session listener keeps
    // the header in sync (registered once).
    var listenerRegistered = false;

    function renderHeaderAuth() {
        var slot = document.getElementById('clerkUserButton');
        if (!slot || !clerk) return;
        if (clerk.session) {
            if (!slot.hasChildNodes() || slot.querySelector('.clerk-signin-btn')) {
                slot.innerHTML = '';
                try { clerk.mountUserButton(slot); } catch (e) { console.warn('Clerk mountUserButton failed:', e); }
            }
            return;
        }
        if (slot.querySelector('.clerk-signin-btn')) return;
        slot.innerHTML = '';
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-mode clerk-signin-btn';
        btn.textContent = 'Sign in';
        btn.title = 'Sign in (Clerk)';
        btn.addEventListener('click', function () {
            try { clerk.openSignIn({ afterSignInUrl: '/', afterSignUpUrl: '/' }); } catch (e) { console.warn('Clerk openSignIn failed:', e); }
        });
        slot.appendChild(btn);
    }

    // Header-only mount (no full-screen gate) — used by the public landing
    // page so its login/logout matches the app header without trapping a
    // signed-out visitor behind the sign-in gate.
    api.renderHeader = async function () {
        await ready;
        if (!api.enabled || !clerk) return;
        if (!listenerRegistered) {
            listenerRegistered = true;
            clerk.addListener(function () { renderHeaderAuth(); });
        }
        renderHeaderAuth();
    };

    // Signed in -> UserButton in the header. Signed out -> probe whether
    // the server actually requires auth (GET /api/models): only then show
    // the full-screen sign-in gate; friction-free local setups skip it.
    api.mountUI = async function () {
        await ready;
        if (!api.enabled || !clerk) return;
        if (!listenerRegistered) {
            listenerRegistered = true;
            clerk.addListener(function () { renderHeaderAuth(); });
        }
        renderHeaderAuth();
        if (clerk.session) return;
        var requiresAuth = false;
        try {
            var resp = await fetch('/api/models');
            requiresAuth = (resp.status === 401 || resp.status === 403);
        } catch (_) {
            // Server unreachable — don't trap the user behind a gate.
        }
        if (!requiresAuth) return;
        if (document.getElementById('clerkGate')) return;
        var gate = document.createElement('div');
        gate.id = 'clerkGate';
        var brand = document.createElement('div');
        brand.className = 'clerk-gate-brand';
        var logo = document.querySelector('.header-logo');
        if (logo) {
            var img = document.createElement('img');
            img.src = logo.src;
            img.alt = 'Kucatoo-Code';
            brand.appendChild(img);
        }
        var title = document.createElement('span');
        title.textContent = 'Kucatoo-Code';
        brand.appendChild(title);
        var card = document.createElement('div');
        card.id = 'clerkGateCard';
        gate.appendChild(brand);
        gate.appendChild(card);
        document.body.appendChild(gate);
        try {
            clerk.mountSignIn(card, {
                afterSignInUrl: window.location.href,
                afterSignUpUrl: window.location.href,
            });
            console.info('Clerk sign-in gate mounted');
        } catch (e) {
            console.warn('Clerk mountSignIn failed:', e);
        }
        // Once signed in, reload: the app's boot-time data loads already
        // failed (401) behind the gate, and a fresh boot attaches the
        // session JWT to every API call.
        clerk.addListener(function (ev) {
            if (ev.session) {
                window.location.reload();
            }
        });
    };
})();
