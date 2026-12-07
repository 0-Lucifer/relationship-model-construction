/*
 * Family Hierarchy Explorer — front-end
 *
 * One page, five routed views. The address bar always describes what is on
 * screen, so refresh, back/forward and shared links all work:
 *
 *   #/                             Overview (search + the four tools)
 *   #/explore/<nid>                Profile, family graph, relationship table
 *   #/relationship/<nid1>/<nid2>   Relationship finder
 *   #/inheritors/<nid>             Inheritors
 *   #/audit/<father>/<mother>      Birth registration audit
 *
 * Sections: helpers · API · toasts · recent · router · stats · search
 * dropdown · graph · explorer · relationship table · tools · boot
 */
(function () {
  'use strict';

  // ===================================================================
  // HELPERS
  // ===================================================================
  const $ = (id) => document.getElementById(id);

  // Every value that comes from the database goes through esc() before it is
  // placed in HTML.
  const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const esc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ESC[c]);
  const enc = encodeURIComponent;

  const icon = (name) => '<svg class="ic" aria-hidden="true"><use href="#i-' + name + '"/></svg>';
  const fmtInt = (n) => Number(n).toLocaleString('en-IN');           // 51,30,495
  const fmtMs = (ms) => (ms < 1000 ? Math.max(1, Math.round(ms)) + ' ms' : (ms / 1000).toFixed(2) + ' s');
  const plural = (n, word) => n + ' ' + word + (n === 1 ? '' : 's');
  const gGlyph = (g) => (g === 'M' ? '♂' : '♀');
  const gClass = (g) => (g === 'M' ? 'male' : 'female');
  const isDigits = (s) => /^\d+$/.test(s);
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  const state = {
    stats: null,   // { citizens, relationships } once the database answers
    nid: null,     // citizen open in the explorer
    tree: null     // that citizen's family-tree response
  };
  const recordsText = () => (state.stats ? fmtInt(state.stats.citizens) + ' records' : '50 Lakh+ records');

  // Run fn only if the work is still going after `ms`. Queries here usually
  // return in ~30 ms, and a spinner that flashes for 30 ms reads as a glitch.
  function after(ms, fn) {
    const t = setTimeout(fn, ms);
    return () => clearTimeout(t);
  }

  // Wrap `q` inside `text` with <mark>, escaping everything else.
  function highlight(text, q) {
    const s = String(text == null ? '' : text);
    const i = q ? s.toLowerCase().indexOf(q.toLowerCase()) : -1;
    if (i < 0) return esc(s);
    return esc(s.slice(0, i)) + '<mark>' + esc(s.slice(i, i + q.length)) + '</mark>' + esc(s.slice(i + q.length));
  }

  // Stable 0..1 number from a string, so the same family always lays out the
  // same way instead of reshuffling on every visit.
  function hash01(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
    return ((h >>> 0) % 10007) / 10007;
  }

  function personChip(p, isEnd) {
    const g = p.gender;
    const dot = g ? '<span class="avatar-dot ' + gClass(g) + '">' + gGlyph(g) + '</span>'
      : '<span class="avatar-dot">' + icon('user') + '</span>';
    return '<a class="person-chip' + (isEnd ? ' end' : '') + '" href="#/explore/' + enc(p.nid) + '" title="Open in Family Explorer">'
      + dot + '<span class="person-chip-text"><span class="person-chip-name">' + esc(p.full_name || 'Unknown') + '</span>'
      + '<span class="person-chip-nid">' + esc(p.nid) + '</span></span></a>';
  }

  function messageCard(kind, iconName, heading, text) {
    return '<div class="result-card plain ' + kind + '"><span class="result-icon">' + icon(iconName) + '</span>'
      + '<div><div class="result-heading">' + esc(heading) + '</div>'
      + (text ? '<div class="result-text">' + esc(text) + '</div>' : '') + '</div></div>';
  }

  // ===================================================================
  // API
  // ===================================================================
  class ApiError extends Error {
    constructor(message, status) { super(message); this.name = 'ApiError'; this.status = status; }
  }
  const isAbort = (err) => !!err && err.name === 'AbortError';

  // Requests that share a `key` replace each other: starting a new one aborts
  // the old one, so a slow early answer can never overwrite a newer one.
  const inflight = {};
  function cancel(key) {
    if (inflight[key]) { inflight[key].abort(); delete inflight[key]; }
  }

  async function api(path, key) {
    if (key) cancel(key);
    const ctrl = new AbortController();
    if (key) inflight[key] = ctrl;
    const t0 = performance.now();
    let res, body = null;
    try {
      res = await fetch(path, { signal: ctrl.signal, headers: { Accept: 'application/json' } });
    } catch (err) {
      if (isAbort(err)) throw err;
      throw new ApiError('Cannot reach the server. Check that the Flask app is still running.', 0);
    }
    try { body = await res.json(); } catch (err) { if (isAbort(err)) throw err; }
    if (key && inflight[key] === ctrl) delete inflight[key];
    if (!res.ok) {
      if (res.status === 401) Auth.expired();
      const fallback = res.status >= 500
        ? 'The server hit an error (HTTP ' + res.status + '). Check that Neo4j is running.'
        : 'Request failed (HTTP ' + res.status + ').';
      throw new ApiError((body && body.error) || fallback, res.status);
    }
    return { data: body, ms: performance.now() - t0 };
  }

  // ===================================================================
  // TOASTS
  // ===================================================================
  function toast(message, type) {
    const box = $('toasts');
    const el = document.createElement('div');
    el.className = 'toast ' + (type || 'info');
    el.innerHTML = icon(type === 'error' ? 'alert' : type === 'success' ? 'check' : 'zap') + '<span>' + esc(message) + '</span>';
    box.appendChild(el);
    while (box.children.length > 3) box.firstChild.remove();
    setTimeout(() => {
      el.classList.add('leaving');
      setTimeout(() => el.remove(), 260);
    }, type === 'error' ? 5200 : 2400);
  }

  // ===================================================================
  // RECENTLY OPENED CITIZENS (kept in this browser only)
  // ===================================================================
  const Recent = (() => {
    const KEY = 'fhe.recent.v1', MAX = 6;
    let list = [];
    try {
      const raw = JSON.parse(localStorage.getItem(KEY));
      if (Array.isArray(raw)) list = raw.filter((c) => c && c.nid).slice(0, MAX);
    } catch (e) { /* storage unavailable: recents simply stay empty */ }

    function save() {
      try { localStorage.setItem(KEY, JSON.stringify(list)); } catch (e) { /* ignore */ }
      render();
    }
    function add(c) {
      if (!c || !c.nid) return;
      const nid = String(c.nid);
      list = [{ nid: nid, full_name: c.full_name || 'Unknown', gender: c.gender }]
        .concat(list.filter((x) => x.nid !== nid)).slice(0, MAX);
      save();
    }
    function remove(nid) {
      const next = list.filter((x) => x.nid !== String(nid));
      if (next.length !== list.length) { list = next; save(); }
    }
    function render() {
      ['heroRecent', 'exploreRecent'].forEach((id) => {
        const el = $(id);
        el.hidden = !list.length;
        el.innerHTML = '<span class="recent-label">' + icon('clock') + 'Recent</span>' + list.map((c) =>
          '<a class="chip" href="#/explore/' + enc(c.nid) + '" title="NID ' + esc(c.nid) + '">'
          + '<i class="' + gClass(c.gender) + '">' + gGlyph(c.gender) + '</i><span>' + esc(c.full_name) + '</span></a>').join('');
      });
    }
    function clear() { list = []; save(); }
    return { add: add, remove: remove, clear: clear, render: render, all: () => list };
  })();

  // ===================================================================
  // SIGN-IN
  // The server decides everything: which routes a role may call, which
  // fields it may read, how it may search. The page only mirrors that, so
  // a tab the role cannot use is not offered and a withheld field is drawn
  // as withheld.
  // ===================================================================
  const ROUTE_NEEDS = { inheritors: 'get_inheritors', audit: 'birth_audit' };
  const SERVER_DOWN = 'Cannot reach the server. Check that the Flask app is still running.';

  const Auth = (() => {
    let me = null;
    const view = $('authView'), form = $('authForm'), errBox = $('authError');

    const can = (what) => !!me && me.can.indexOf(what) >= 0;
    const canSearch = (kind) => !!me && me.search.indexOf(kind) >= 0;
    const allows = (routeName) => !ROUTE_NEEDS[routeName] || can(ROUTE_NEEDS[routeName]);

    function apply(info) {
      me = info && info.user ? info : null;
      document.body.dataset.auth = me ? 'in' : 'out';
      view.hidden = !!me;
      $('userChip').hidden = !me;
      if (!me) { document.body.removeAttribute('data-cannot'); return; }
      $('userName').textContent = me.user;
      $('roleBadge').textContent = me.role;
      $('roleBadge').dataset.role = me.role;
      document.body.dataset.cannot = Object.keys(ROUTE_NEEDS).filter((r) => !allows(r)).join(' ');
    }

    function showError(text) { errBox.textContent = text; errBox.hidden = !text; }
    function enter() { loadStats(); route(); }

    // A request came back 401: the session ended on the server.
    function expired() {
      if (!me) return;
      apply(null);
      showError('Your session ended. Sign in again to continue.');
      $('authPass').value = '';
      $('authPass').focus();
    }

    async function start() {
      let info = null;
      try {
        const res = await fetch('/api/session', { headers: { Accept: 'application/json' } });
        info = await res.json();
      } catch (e) { showError(SERVER_DOWN); }
      apply(info);
      if (me) enter(); else $('authUser').focus();
    }

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const btn = $('authSubmit');
      const username = $('authUser').value.trim(), password = $('authPass').value;
      if (!username || !password) { showError('Enter your user name and password.'); return; }
      btn.classList.add('busy'); btn.disabled = true;
      try {
        const res = await fetch('/api/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify({ username: username, password: password })
        });
        const body = await res.json().catch(() => null);
        if (!res.ok) { showError((body && body.error) || 'Sign-in failed (HTTP ' + res.status + ').'); return; }
        $('authPass').value = '';
        showError('');
        apply(body);
        enter();
      } catch (err) {
        showError(SERVER_DOWN);
      } finally {
        btn.classList.remove('busy'); btn.disabled = false;
      }
    });

    $('signOut').addEventListener('click', async () => {
      try {
        await fetch('/api/logout', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      } catch (e) { /* the reload below still clears this page */ }
      Recent.clear();
      location.hash = '#/';
      location.reload();      // drops every record this page still holds in memory
    });

    return { start: start, expired: expired, canSearch: canSearch, allows: allows, signedIn: () => !!me };
  })();

  // ===================================================================
  // ROUTER
  // ===================================================================
  const APP_TITLE = 'Family Hierarchy Explorer';
  function setTitle(part) { document.title = (part ? part + ' · ' : '') + APP_TITLE; }

  const ROUTES = {
    home: () => setTitle(''),
    explore: (a) => Explorer.show(a[0]),
    relationship: (a) => RelFinder.show(a[0], a[1]),
    inheritors: (a) => Inheritors.show(a[0]),
    audit: (a) => Audit.show(a[0], a[1])
  };

  function parseRoute() {
    const parts = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean).map((p) => {
      try { return decodeURIComponent(p); } catch (e) { return p; }
    });
    const name = parts.length && Object.prototype.hasOwnProperty.call(ROUTES, parts[0]) ? parts[0] : 'home';
    return { name: name, args: parts.slice(1) };
  }

  // Go to a route. Setting the same hash again does not fire hashchange, so
  // that case is run by hand (re-submitting a form re-runs its query).
  function go(hash) {
    if (location.hash === hash) route(); else location.hash = hash;
  }

  function route() {
    if (!Auth.signedIn()) return;
    const r = parseRoute();
    if (!Auth.allows(r.name)) {
      toast('Your role cannot open that page.', 'error');
      location.hash = '#/';
      return;
    }
    const changed = document.body.dataset.route !== r.name;
    Table.close();
    document.querySelectorAll('.view').forEach((v) => { v.hidden = v.dataset.view !== r.name; });
    document.body.dataset.route = r.name;
    document.querySelectorAll('.nav a').forEach((a) => {
      if (a.dataset.nav === r.name) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    });
    if (changed) window.scrollTo(0, 0);
    ROUTES[r.name](r.args);
  }

  // ===================================================================
  // LIVE DATABASE STATS
  // ===================================================================
  function countUp(el, to) {
    if (reducedMotion) { el.textContent = fmtInt(to); return; }
    const t0 = performance.now(), dur = 900;
    (function step(now) {
      const t = Math.min(1, (now - t0) / dur);
      el.textContent = fmtInt(Math.round(to * (1 - Math.pow(1 - t, 3))));
      if (t < 1) requestAnimationFrame(step);
    })(t0);
  }

  async function loadStats() {
    const pill = $('dbStatus'), badge = $('heroBadge');
    if (!Auth.signedIn()) return;
    try {
      const r = await api('/api/stats');
      const first = !state.stats;
      state.stats = r.data;
      pill.dataset.state = badge.dataset.state = 'ok';
      pill.title = 'Neo4j connected — ' + fmtInt(r.data.citizens) + ' citizens, ' + fmtInt(r.data.relationships) + ' relationships';
      $('dbStatusText').textContent = fmtInt(r.data.citizens) + ' citizens';
      $('heroBadgeText').textContent = 'PROTOTYPE v2.0 — LIVE DATABASE';
      if (first) { countUp($('statUsers'), r.data.citizens); countUp($('statRels'), r.data.relationships); }
    } catch (err) {
      if (err.status === 401) return;
      pill.dataset.state = badge.dataset.state = 'down';
      pill.title = err.message;
      $('dbStatusText').textContent = 'Database offline';
      $('heroBadgeText').textContent = 'PROTOTYPE v2.0 — DATABASE OFFLINE';
      setTimeout(loadStats, 8000);   // keep checking until it comes back
    }
  }

  // ===================================================================
  // SEARCH DROPDOWN
  // Used by the two search boxes and by every NID field, so a person can be
  // found by name anywhere an NID is asked for.
  // ===================================================================
  let comboCount = 0;

  function createCombo(opts) {
    const root = opts.root, input = opts.input, panel = opts.panel;
    const uid = 'combo' + (++comboCount), key = 'search:' + uid;
    let items = [], active = -1, open = false;
    let timer = null, seq = 0;
    let askedQ = null, loadedQ = null, pickWhenLoaded = false;

    panel.id = panel.id || uid + '-list';
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-expanded', 'false');
    input.setAttribute('aria-controls', panel.id);
    input.setAttribute('autocomplete', 'off');

    function setOpen(v) {
      open = v;
      root.classList.toggle('open', v);
      input.setAttribute('aria-expanded', String(v));
      if (!v) { active = -1; input.removeAttribute('aria-activedescendant'); return; }
      // Never taller than the space left below the box, so the last rows and
      // the timing line are always reachable.
      const room = window.innerHeight - panel.getBoundingClientRect().top - 14;
      panel.style.maxHeight = Math.max(150, Math.min(336, room)) + 'px';
    }
    function setActive(i) {
      active = i;
      panel.querySelectorAll('.combo-opt').forEach((el, j) => {
        const on = j === i;
        el.classList.toggle('active', on);
        el.setAttribute('aria-selected', String(on));
        if (on) { el.scrollIntoView({ block: 'nearest' }); input.setAttribute('aria-activedescendant', el.id); }
      });
    }

    function optionHtml(c, i, q) {
      const place = c.perm_address ? String(c.perm_address).split(',').slice(-2).join(',').trim() : '';
      const sub = [c.dob ? 'Born ' + c.dob : '', place].filter(Boolean).join(' · ');
      return '<div class="combo-opt" role="option" id="' + uid + '-o' + i + '" data-i="' + i + '" aria-selected="false">'
        + '<span class="avatar-dot ' + gClass(c.gender) + '">' + gGlyph(c.gender) + '</span>'
        + '<span class="combo-opt-main"><span class="combo-opt-name">' + highlight(c.full_name || 'Unknown', q) + '</span>'
        + (sub ? '<span class="combo-opt-sub">' + esc(sub) + '</span>' : '') + '</span>'
        + '<span class="combo-opt-nid">' + highlight(c.nid, q) + '</span></div>';
    }
    function showList(list, q, head, foot) {
      items = list;
      panel.innerHTML = (head ? '<div class="combo-head">' + head + '</div>' : '')
        + list.map((c, i) => optionHtml(c, i, q)).join('') + (foot || '');
      panel.scrollTop = 0;
      setOpen(true);
    }
    function showMessage(text, isError, foot) {
      items = [];
      panel.innerHTML = '<div class="combo-msg' + (isError ? ' error' : '') + '">' + text + '</div>' + (foot || '');
      setOpen(true);
    }
    function showRecents() {
      const list = Recent.all();
      if (opts.recents && list.length) showList(list, '', 'Recently opened'); else setOpen(false);
    }

    async function search(q) {
      const kind = isDigits(q) ? (q.length === 13 ? 'nid_exact' : 'nid_prefix') : 'name';
      if (!Auth.canSearch(kind)) {
        seq++; cancel(key); askedQ = loadedQ = null; pickWhenLoaded = false;
        showMessage('Your role can look up a complete 13-digit NID only.');
        return;
      }
      const my = ++seq;
      askedQ = q;
      const stopBusy = after(160, () => { if (my === seq) root.classList.add('busy'); });
      try {
        const r = await api('/api/search?q=' + enc(q), key);
        if (my !== seq) return;
        loadedQ = q;
        const n = r.data.length;
        const foot = '<div class="combo-foot">' + icon('zap') + '<span><strong>'
          + (n >= 20 ? 'Top 20 matches' : plural(n, 'match').replace('matchs', 'matches')) + '</strong> in <strong>'
          + fmtMs(r.ms) + '</strong> · searched ' + recordsText() + '</span></div>';
        if (!n) {
          showMessage('No citizen matches “' + esc(q) + '”.', false, foot);
        } else {
          showList(r.data, q, '', foot);
          // A name always needs a pick, so the first match is ready for Enter.
          // A typed NID is left alone unless this box is a search box.
          if (opts.pickFirstOnEnter || !isDigits(q)) setActive(0);
        }
        if (pickWhenLoaded) { pickWhenLoaded = false; if (n) pick(0); }
      } catch (err) {
        if (isAbort(err) || my !== seq) return;
        pickWhenLoaded = false;
        showMessage(esc(err.message), true);
      } finally {
        stopBusy();
        if (my === seq) root.classList.remove('busy');
      }
    }

    function pick(i) {
      const c = items[i];
      if (!c) return;
      setOpen(false);
      opts.onPick(c);
    }

    // Enter / the search button: open the best match for what is typed.
    function submit() {
      const q = input.value.trim();
      if (q.length < 2) {
        input.focus();
        showMessage('Type at least 2 characters — an NID number or a name.');
        return;
      }
      if (q === loadedQ) {
        if (items.length) pick(active >= 0 ? active : 0); else setOpen(true);
        return;
      }
      pickWhenLoaded = true;
      if (q !== askedQ || !inflight[key]) { clearTimeout(timer); search(q); }
    }

    input.addEventListener('input', () => {
      clearTimeout(timer);
      if (opts.onInput) opts.onInput();
      const q = input.value.trim();
      if (q.length < 2) {
        seq++; cancel(key); askedQ = loadedQ = null; pickWhenLoaded = false;
        root.classList.remove('busy');
        items = [];
        if (!q.length) showRecents(); else setOpen(false);
        return;
      }
      timer = setTimeout(() => search(q), 200);
    });

    input.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        if (!open && !input.value.trim()) showRecents();
        else if (!open && items.length) setOpen(true);
        if (!items.length) return;
        e.preventDefault();
        const step = e.key === 'ArrowDown' ? 1 : -1;
        setActive(active < 0 ? (step > 0 ? 0 : items.length - 1) : (active + step + items.length) % items.length);
      } else if (e.key === 'Enter') {
        if (open && active >= 0) { e.preventDefault(); pick(active); }
        else if (opts.pickFirstOnEnter) { e.preventDefault(); submit(); }
        else setOpen(false);            // let the surrounding form submit
      } else if (e.key === 'Escape' && open) {
        e.preventDefault(); e.stopPropagation();
        setOpen(false);
      }
    });

    input.addEventListener('click', () => {
      if (open) return;
      if (!input.value.trim()) showRecents();
      else if (items.length || loadedQ === input.value.trim()) setOpen(true);
    });

    panel.addEventListener('mousedown', (e) => e.preventDefault());   // keep focus in the input
    panel.addEventListener('click', (e) => {
      const opt = e.target.closest('.combo-opt');
      if (opt) pick(Number(opt.dataset.i));
    });
    document.addEventListener('pointerdown', (e) => { if (open && !root.contains(e.target)) setOpen(false); });
    input.addEventListener('blur', () => setTimeout(() => { if (document.activeElement !== input) setOpen(false); }, 120));

    return { submit: submit, close: () => setOpen(false) };
  }

  // ===================================================================
  // FAMILY GRAPH
  // ===================================================================
  // Extended relatives (uncles/aunts/cousins/nephews/nieces) are fetched for the
  // View Table but kept OFF the graph, so it stays focused on the close family
  // (lineage, siblings, spouse(s)/co-wives, step-parents, descendants).
  const GRAPH_HIDE = /^(Great-Uncle|Great-Aunt|Uncle|Aunt|Cousin|Second Cousin|Nephew|Niece)$/i;
  const LEVEL_GAP = 118;
  const LEGEND_MIN_W = 760;   // canvas width below which the legend starts collapsed
  let BIG_TREE = false;   // set per render; founder trees can run to several hundred nodes

  // Visual encoding per edge type: CSS class + arrowhead marker + curvature.
  function edgeStyle(type) {
    if (type === 'HAS_FATHER') return { cls: 'link link-father', marker: 'arrow-father', curve: 0 };
    if (type === 'HAS_MOTHER') return { cls: 'link link-mother', marker: 'arrow-mother', curve: 0 };
    if (type === 'MARRIED_TO') return { cls: 'link link-spouse', marker: null, curve: 0.5 };
    if (type === 'HAS_PARENT') return { cls: 'link link-cousin', marker: 'arrow-cousin', curve: 0 };
    return { cls: 'link link-parent', marker: null, curve: 0 };
  }

  // Core fill colour of a node.
  function nodeFill(d, rootNid) {
    if (d.nid === rootNid) return '#7c6aef';
    if (/Wife|Husband|Spouse/i.test(d._role || '')) return '#f59e0b';
    return d.gender === 'M' ? '#3b82f6' : '#ec4899';
  }

  // Outer ring colour flags the *type* of relationship so half/step stand out.
  // Co-Wife is checked before the generic spouse test, because "Co-Wife" would
  // otherwise match /Wife/ and a second wife would look exactly like a first one.
  function ringColor(d, rootNid) {
    if (d.nid === rootNid) return '#ffffff';
    const r = d._role || '';
    if (/^Co-/i.test(r)) return '#f43f5e';                  // rose   -> co-wife / co-husband
    if (/Half-/i.test(r)) return '#22d3ee';                 // cyan   -> half sibling
    if (/Step-/i.test(r)) return '#fb923c';                 // orange -> step relation
    if (/Wife|Husband|Spouse/i.test(r)) return '#fbbf24';   // gold   -> spouse
    if (/Brother|Sister/i.test(r)) return '#10b981';        // green  -> full sibling
    if (/Cousin/i.test(r)) return '#34d399';
    return 'rgba(255,255,255,0.28)';
  }
  function ringDash(d) {
    const r = d._role || '';
    if (/^Co-/i.test(r)) return '2 3';
    if (/Half-/i.test(r)) return '3 3';
    if (/Step-/i.test(r)) return '6 3';
    return null;
  }

  // BFS from root -> generation "level" (ancestors negative, self 0, descendants
  // positive) so the layout can stack generations top-to-bottom.
  function computeLevels(nodes, edges, rootNid) {
    const adj = {};
    nodes.forEach((n) => { adj[n.nid] = []; });
    edges.forEach((e) => {
      if (!adj[e.source] || !adj[e.target]) return;
      if (e.type === 'MARRIED_TO') { adj[e.source].push([e.target, 0]); adj[e.target].push([e.source, 0]); }
      else { adj[e.source].push([e.target, -1]); adj[e.target].push([e.source, 1]); }   // child -> parent = up
    });
    const level = {};
    level[rootNid] = 0;
    const q = [rootNid];
    for (let i = 0; i < q.length; i++) {
      const c = q[i];
      (adj[c] || []).forEach((p) => {
        if (level[p[0]] === undefined) { level[p[0]] = level[c] + p[1]; q.push(p[0]); }
      });
    }
    return level;
  }

  const Graph = (() => {
    const canvas = $('mainCanvas'), tip = $('tooltip');
    const MORPH_MS = 620;

    let svg = null, viewport, linkLayer, badgeLayer, nodeLayer, zoom, drag;
    let simulation = null, morph = null;
    let nodes = [], links = [], rootNid = null;
    let nodeSel = null, linkSel = null, badgeSel = null;
    let neighbor = {}, spouseCount = {};
    let size = { w: 0, h: 0 }, needsFit = false, dragging = false, resizeTimer = null;

    // The SVG, its markers and the zoom behaviour are built once and reused;
    // each render only swaps the people and lines inside.
    function setup() {
      if (svg) return true;
      if (typeof d3 === 'undefined') return false;

      svg = d3.select(canvas).insert('svg', ':first-child')
        .attr('class', 'graph-svg').attr('role', 'img').attr('aria-label', 'Family tree graph');

      const defs = svg.append('defs');
      const gf = defs.append('filter').attr('id', 'glow')
        .attr('x', '-60%').attr('y', '-60%').attr('width', '220%').attr('height', '220%');
      gf.append('feGaussianBlur').attr('stdDeviation', '4').attr('result', 'coloredBlur');
      const fm = gf.append('feMerge');
      fm.append('feMergeNode').attr('in', 'coloredBlur');
      fm.append('feMergeNode').attr('in', 'SourceGraphic');

      // one arrowhead marker per edge colour
      [['arrow-father', '#3b82f6'], ['arrow-mother', '#ec4899'], ['arrow-cousin', '#64748b']].forEach((m) => {
        defs.append('marker').attr('id', m[0]).attr('viewBox', '0 -5 10 10')
          .attr('refX', 9).attr('refY', 0).attr('markerWidth', 6).attr('markerHeight', 6).attr('orient', 'auto')
          .append('path').attr('d', 'M0,-4L8,0L0,4').attr('fill', m[1]);
      });

      viewport = svg.append('g');
      linkLayer = viewport.append('g');
      badgeLayer = viewport.append('g');
      nodeLayer = viewport.append('g');

      zoom = d3.zoom().scaleExtent([0.1, 4]).on('zoom', (event) => {
        viewport.attr('transform', event.transform);
        svg.classed('far', event.transform.k < 0.45);
      });
      svg.call(zoom).on('dblclick.zoom', null);

      // The simulation is only reheated once the pointer really moves, so a
      // plain click on a person does not shake the whole tree.
      drag = d3.drag()
        .on('start', (event, d) => { finishMorph(); d._moved = false; })
        .on('drag', (event, d) => {
          if (!d._moved) {
            d._moved = true; dragging = true; hideTip();
            simulation.alphaTarget(BIG_TREE ? 0.1 : 0.3).restart();
          }
          d.fx = event.x; d.fy = event.y;
        })
        .on('end', (event, d) => {
          if (d._moved) simulation.alphaTarget(0);
          dragging = false; d.fx = null; d.fy = null;
        });

      new ResizeObserver(onResize).observe(canvas);
      return true;
    }

    function halt() {
      if (simulation) simulation.stop();
      if (morph) { morph.stop(); morph = null; }
      if (svg) svg.interrupt();
      hideTip();
    }
    function finishMorph() {
      if (!morph) return;
      morph.stop(); morph = null;
      nodes.forEach((n) => { n.x = n.tx; n.y = n.ty; });
      draw();
    }

    // ---- layout + drawing ----
    function render(data) {
      if (!setup()) return -1;

      // Where everyone is right now. People who stay on the canvas glide from
      // here to their new place instead of the whole picture being rebuilt.
      const prev = new Map();
      nodes.forEach((n) => prev.set(n.nid, { x: n.x, y: n.y }));
      halt();

      size = { w: canvas.clientWidth, h: canvas.clientHeight };
      rootNid = data.root_nid;

      const shown = new Set();
      nodes = [];
      Object.values(data.nodes).forEach((n) => {
        if (n.nid !== rootNid && GRAPH_HIDE.test(n._role || '')) return;
        shown.add(n.nid);
        nodes.push(Object.assign({}, n));          // copy: d3 writes x/y/vx/vy onto these
      });
      const gEdges = data.edges.filter((e) => shown.has(e.source) && shown.has(e.target));

      // Parent-child links are DRAWN parent -> child (source/target swapped from the
      // raw edge, which is child -> parent) so the arrowhead points AT the child.
      // Marriage links keep their order (they carry no arrow). Level/neighbour
      // maths below use the raw edges, so this only affects rendering direction.
      links = gEdges.map((e) => {
        const flip = e.type === 'HAS_FATHER' || e.type === 'HAS_MOTHER' || e.type === 'HAS_PARENT';
        return {
          source: flip ? e.target : e.source, target: flip ? e.source : e.target,
          type: e.type, style: edgeStyle(e.type), key: e.source + '>' + e.target + ':' + e.type
        };
      });

      // generation levels + neighbour map + spouse counts
      const levels = computeLevels(nodes, gEdges, rootNid);
      neighbor = {}; spouseCount = {};
      nodes.forEach((n) => {
        n.level = levels[n.nid] || 0;
        neighbor[n.nid] = new Set([n.nid]);
        spouseCount[n.nid] = 0;
        n.x = (hash01(n.nid) - 0.5) * 280;         // seeded, so layouts are repeatable
        n.y = n.level * LEVEL_GAP;
      });
      gEdges.forEach((e) => {
        neighbor[e.source].add(e.target);
        neighbor[e.target].add(e.source);
        if (e.type === 'MARRIED_TO') { spouseCount[e.source]++; spouseCount[e.target]++; }
      });

      // Cap the charge's range and cool faster on big graphs so they settle quickly.
      BIG_TREE = nodes.length > 150;
      simulation = d3.forceSimulation(nodes)
        .force('link', d3.forceLink(links).id((d) => d.nid)
          .distance((d) => (d.type === 'MARRIED_TO' ? 110 : 90))
          .strength((d) => (d.type === 'MARRIED_TO' ? 0.35 : 0.6)))
        .force('charge', d3.forceManyBody()
          .strength(BIG_TREE ? -300 : -520)
          .distanceMax(BIG_TREE ? 420 : 900)       // ignore far-apart repulsion -> big speedup
          .theta(0.9))                             // coarser Barnes-Hut approximation
        .force('collision', d3.forceCollide(BIG_TREE ? 26 : 36))
        .force('center', d3.forceCenter(0, 0))
        .force('y', d3.forceY((d) => (d.level || 0) * LEVEL_GAP).strength(0.5))
        // A gentle pull toward the middle keeps wide generations from sprawling,
        // so a large family fits on screen at a readable size.
        .force('x', d3.forceX(0).strength(0.08))
        .velocityDecay(0.45)
        .alphaDecay(BIG_TREE ? 0.05 : 0.03)
        .stop();

      // Settle the layout before anything is drawn. The tree appears already in
      // place instead of visibly untangling itself for a second or two.
      simulation.tick(Math.min(320, Math.ceil(Math.log(simulation.alphaMin()) / Math.log(1 - simulation.alphaDecay()))));
      simulation.on('tick', draw);                 // from here on it only runs while dragging

      // ---- links: paths so they can curve and carry arrowheads ----
      linkSel = linkLayer.selectAll('path').data(links, (d) => d.key).join(
        (enter) => enter.append('path')
          .attr('class', (d) => d.style.cls + ' entering')
          .attr('marker-end', (d) => (d.style.marker ? 'url(#' + d.style.marker + ')' : null)),
        (update) => update.attr('class', (d) => d.style.cls));

      // ---- marriage heart badge at the midpoint of each MARRIED_TO link ----
      badgeSel = badgeLayer.selectAll('text').data(links.filter((d) => d.type === 'MARRIED_TO'), (d) => d.key).join(
        (enter) => enter.append('text').attr('class', 'marriage-badge entering').attr('text-anchor', 'middle').text('♥'),
        (update) => update.attr('class', 'marriage-badge'));

      // ---- nodes ----
      nodeSel = nodeLayer.selectAll('g.node').data(nodes, (d) => d.nid).join(
        (enter) => enter.append('g').attr('class', 'node entering'),
        (update) => update.attr('class', 'node'));
      nodeSel.each(function (d) { paintNode(d3.select(this), d); });
      nodeSel.call(drag)
        .on('click', onClick)
        .on('mouseenter', onEnter)
        .on('mousemove', moveTip)
        .on('mouseleave', onLeave);

      // ---- place everyone ----
      const origin = prev.get(rootNid);            // the person who was clicked
      const canMorph = !reducedMotion && size.w > 0 && nodes.some((n) => prev.has(n.nid));
      nodes.forEach((n) => {
        n.tx = n.x; n.ty = n.y;
        if (canMorph) {
          const p = prev.get(n.nid) || origin;     // newcomers unfold from the clicked person
          n.sx = p ? p.x : n.tx; n.sy = p ? p.y : n.ty;
          n.x = n.sx; n.y = n.sy;
        }
      });
      draw();

      if (!size.w || !size.h) {
        needsFit = true;                           // canvas hidden right now; fitted when it shows
      } else if (canMorph) {
        svg.transition().duration(MORPH_MS).ease(d3.easeCubicInOut).call(zoom.transform, fitTransform(true));
        morph = d3.timer((elapsed) => {
          const t = Math.min(1, elapsed / MORPH_MS), e = d3.easeCubicInOut(t);
          for (let i = 0; i < nodes.length; i++) {
            const n = nodes[i];
            n.x = n.sx + (n.tx - n.sx) * e;
            n.y = n.sy + (n.ty - n.sy) * e;
          }
          draw();
          if (t >= 1) { morph.stop(); morph = null; }
        });
      } else {
        svg.call(zoom.transform, fitTransform(true));
      }
      return nodes.length;
    }

    function paintNode(g, d) {
      g.selectAll('*').remove();
      const isRoot = d.nid === rootNid, role = d._role || '';

      if (isRoot) {
        g.append('circle').attr('class', 'glow-ring').attr('r', 30).attr('fill', 'none')
          .attr('stroke', '#a78bfa').attr('stroke-width', 2).attr('opacity', 0.6).attr('filter', 'url(#glow)');
      }
      g.append('circle').attr('class', 'node-ring')
        .attr('r', isRoot ? 27 : 19).attr('fill', 'none')
        .attr('stroke', ringColor(d, rootNid))
        .attr('stroke-width', /Half-|Step-|^Co-/i.test(role) ? 2.6 : 2)
        .attr('stroke-dasharray', ringDash(d));
      g.append('circle').attr('class', 'node-core')
        .attr('r', isRoot ? 23 : 15)
        .attr('fill', nodeFill(d, rootNid))
        .attr('stroke', isRoot ? '#fff' : 'rgba(255,255,255,0.35)')
        .attr('stroke-width', isRoot ? 3 : 1.2)
        .attr('filter', isRoot ? 'url(#glow)' : null);
      g.append('text').attr('class', 'gender-glyph').attr('text-anchor', 'middle').attr('dy', 4)
        .text(d.gender === 'M' ? '♂' : '♀');

      const first = d.full_name ? d.full_name.split(' ')[0] : '?';
      g.append('text').attr('class', 'node-name').attr('text-anchor', 'middle')
        .attr('dy', isRoot ? -31 : -23)
        .text(first.length > 11 ? first.slice(0, 9) + '…' : first);
      g.append('text').attr('class', 'role-label').attr('text-anchor', 'middle')
        .attr('dy', isRoot ? 39 : 31)
        .text(role);

      // polygamy indicator: a small badge showing spouse count when > 1
      if (spouseCount[d.nid] > 1) {
        g.append('circle').attr('class', 'poly-badge-bg').attr('cx', 15).attr('cy', -13).attr('r', 8.5);
        g.append('text').attr('class', 'poly-badge-txt').attr('x', 15).attr('y', -9.7).attr('text-anchor', 'middle')
          .text('⚭' + spouseCount[d.nid]);
      }
    }

    function draw() {
      linkSel.attr('d', linkPath);
      badgeSel.attr('x', (d) => d._mid.x).attr('y', (d) => d._mid.y + 4);
      nodeSel.attr('transform', (d) => 'translate(' + d.x + ',' + d.y + ')');
    }

    // Path for a link. Blood lines are straight; marriages curve gently so a man's
    // multiple wives fan out instead of overlapping. Endpoints are pulled back to
    // the circle edge so arrowheads sit just outside the node.
    function linkPath(d) {
      const s = d.source, t = d.target;
      const dx = t.x - s.x, dy = t.y - s.y, dist = Math.sqrt(dx * dx + dy * dy) || 1;
      const ux = dx / dist, uy = dy / dist;
      const sr = (s.nid === rootNid ? 23 : 15) + 4;
      const tr = (t.nid === rootNid ? 23 : 15) + (d.style.marker ? 9 : 4);
      const sx = s.x + ux * sr, sy = s.y + uy * sr;
      const tx = t.x - ux * tr, ty = t.y - uy * tr;
      if (d.style.curve) {
        const off = d.style.curve * Math.min(70, dist * 0.4);
        const cx = (sx + tx) / 2 - uy * off, cy = (sy + ty) / 2 + ux * off;
        d._mid = { x: cx, y: cy };
        return 'M' + sx + ',' + sy + 'Q' + cx + ',' + cy + ' ' + tx + ',' + ty;
      }
      d._mid = { x: (sx + tx) / 2, y: (sy + ty) / 2 };
      return 'M' + sx + ',' + sy + 'L' + tx + ',' + ty;
    }

    // ---- view (zoom / fit / resize) ----
    // The transform that shows the whole tree, centred, never enlarged past 1:1.
    function fitTransform(useTargets) {
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      nodes.forEach((n) => {
        const x = useTargets ? n.tx : n.x, y = useTargets ? n.ty : n.y;
        if (x < x0) x0 = x; if (x > x1) x1 = x;
        if (y < y0) y0 = y; if (y > y1) y1 = y;
      });
      // Leave the open legend's column free so it never sits on top of people.
      const lg = $('legend');
      const inset = (!lg.hidden && !lg.classList.contains('collapsed') && size.w >= LEGEND_MIN_W) ? lg.offsetWidth + 24 : 0;
      const w = size.w - inset;
      const k = Math.max(0.1, Math.min(1, w / (x1 - x0 + 150), size.h / (y1 - y0 + 150)));
      return d3.zoomIdentity.translate(w / 2 - k * (x0 + x1) / 2, size.h / 2 - k * (y0 + y1) / 2).scale(k);
    }
    function fit(animated) {
      if (!svg || !nodes.length || !size.w) return;
      const t = fitTransform(!!morph);
      if (animated && !reducedMotion) svg.transition().duration(420).ease(d3.easeCubicOut).call(zoom.transform, t);
      else svg.call(zoom.transform, t);
    }
    function zoomBy(factor) {
      if (!svg || !nodes.length) return;
      svg.transition().duration(reducedMotion ? 0 : 220).call(zoom.scaleBy, factor);
    }
    function onResize() {
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h || (w === size.w && h === size.h)) return;   // hidden, or nothing changed
      const firstLook = needsFit || !size.w;
      size = { w: w, h: h };
      needsFit = false;
      clearTimeout(resizeTimer);
      if (firstLook) fit(false); else resizeTimer = setTimeout(() => fit(true), 120);
    }

    // ---- interactions: click to re-centre, hover to focus + tooltip ----
    function onClick(event, d) {
      if (event.defaultPrevented) return;          // it was a drag, not a click
      hideTip();
      if (d.nid === rootNid) fit(true); else go('#/explore/' + enc(d.nid));
    }
    function onEnter(event, d) {
      if (dragging) return;
      const nb = neighbor[d.nid];
      const touches = (l) => l.source.nid === d.nid || l.target.nid === d.nid;
      nodeSel.classed('faded', (o) => !nb.has(o.nid));
      linkSel.classed('faded', (l) => !touches(l)).classed('hot', touches);
      badgeSel.classed('faded', (l) => !touches(l));
      tip.innerHTML = '<strong>' + esc(d.full_name || 'Unknown') + '</strong><br>'
        + '<span class="tt-role">' + esc(d._role || '') + '</span>'
        // why this label applies: "same father", "shares husband Karim Ahmed"
        + (d._via ? '<span class="tt-via"> · ' + esc(d._via) + '</span>' : '') + '<br>'
        + '<span class="tt-nid">NID: ' + esc(d.nid) + '</span><br>'
        + '<span class="tt-meta">' + (d.gender === 'M' ? 'Male ♂' : 'Female ♀') + ' · ' + esc(d.dob || '?') + '</span>'
        + (spouseCount[d.nid] > 1 ? '<br><span class="tt-role">⚭ ' + spouseCount[d.nid] + ' marriages</span>' : '');
      tip.classList.add('show');
      moveTip(event);
    }
    // Follows the pointer, and flips to the other side rather than running off
    // the edge of the canvas.
    function moveTip(event) {
      if (!tip.classList.contains('show')) return;
      const r = canvas.getBoundingClientRect();
      const px = event.clientX - r.left, py = event.clientY - r.top;
      const tw = tip.offsetWidth, th = tip.offsetHeight;
      let x = px + 14, y = py + 14;
      if (x + tw > r.width - 8) x = px - tw - 14;
      if (y + th > r.height - 8) y = py - th - 14;
      tip.style.transform = 'translate(' + Math.max(8, x) + 'px,' + Math.max(8, y) + 'px)';
    }
    function onLeave() {
      if (!nodeSel) return;
      nodeSel.classed('faded', false);
      linkSel.classed('faded', false).classed('hot', false);
      badgeSel.classed('faded', false);
      hideTip();
    }
    function hideTip() { tip.classList.remove('show'); }

    function clear() {
      halt();
      nodes = []; links = []; rootNid = null;
      if (svg) { linkLayer.selectAll('*').remove(); badgeLayer.selectAll('*').remove(); nodeLayer.selectAll('*').remove(); }
    }

    return { render: render, clear: clear, fit: fit, zoomBy: zoomBy };
  })();

  // ===================================================================
  // FAMILY EXPLORER (profile + graph)
  // ===================================================================
  const Explorer = (() => {
    const panel = $('profilePanel'), chip = $('canvasChip'), empty = $('emptyState');
    const legend = $('legend'), progress = $('canvasProgress'), loading = $('loading');
    const cache = new Map();   // nid -> promise of the family-tree response
    let seq = 0;

    // One request per person per session. The graph and the relationship table
    // both read from here, so opening the table never refetches the tree.
    function getTree(nid) {
      const hit = cache.get(nid);
      if (hit) return hit.then((r) => ({ data: r.data, ms: r.ms, cached: true }));
      const p = api('/api/family-tree/' + enc(nid));
      cache.set(nid, p);
      if (cache.size > 24) cache.delete(cache.keys().next().value);
      p.catch(() => cache.delete(nid));
      return p;
    }

    function show(nid) {
      if (!nid) {
        if (state.nid) {                           // returning to the tab: keep the person who was open
          history.replaceState(null, '', '#/explore/' + enc(state.nid));
          setTitle(state.tree ? state.tree.nodes[state.nid].full_name : 'Family Explorer');
        } else {
          setTitle('Family Explorer');
        }
        return;
      }
      if (nid === state.nid && state.tree && state.tree.root_nid === nid) {
        setTitle(state.tree.nodes[nid].full_name);
        return;                                    // already on screen
      }
      open(nid);
    }

    async function open(nid) {
      const my = ++seq;
      const known = state.tree && state.tree.nodes[nid];   // clicked on the canvas: details are already here
      const hadGraph = !!state.tree;
      state.nid = nid;
      setTitle(known ? known.full_name : 'NID ' + nid);

      if (known) renderProfile(known);
      const stopSkeleton = known ? () => {} : after(140, () => { if (my === seq) renderSkeleton(); });
      const stopBar = after(140, () => progress.classList.add('active'));
      const stopSpin = hadGraph ? () => {} : after(280, () => { empty.hidden = true; loading.classList.add('active'); });
      const done = () => {
        stopSkeleton(); stopBar(); stopSpin();
        progress.classList.remove('active'); loading.classList.remove('active');
      };

      api('/api/citizen/' + enc(nid), 'profile').then((r) => {
        if (my !== seq) return;
        stopSkeleton();
        renderProfile(r.data);
      }).catch(() => { /* the tree request below reports any failure */ });

      try {
        const r = await getTree(nid);
        if (my !== seq) return;
        done();
        state.tree = r.data;
        const root = r.data.nodes[nid];
        renderProfile(root);                       // no-op when the profile request already drew it
        setTitle(root.full_name);

        empty.hidden = true;
        legend.hidden = false;                     // shown first: the fit leaves room for it
        autoLegend();
        $('toolbar').hidden = false;
        const drawn = Graph.render(r.data);
        if (drawn < 0) throw new ApiError('The graph library (D3) did not load. Reload the page.', 0);
        const total = Object.keys(r.data.nodes).length - 1, onCanvas = drawn - 1;
        chip.hidden = false;
        chip.title = onCanvas < total
          ? 'The other ' + (total - onCanvas) + ' (uncles, aunts, cousins, nephews and nieces) are listed in View Table'
          : 'Everyone in this family is on the canvas';
        chip.innerHTML = '<strong>' + esc(root.full_name) + '</strong><span class="sep"></span>'
          + '<span>' + plural(total, 'relative') + (onCanvas < total ? ' · ' + onCanvas + ' on canvas' : '') + '</span>'
          + '<span class="sep"></span><span class="time">' + icon('zap') + (r.cached ? 'cached' : fmtMs(r.ms)) + '</span>';
      } catch (err) {
        if (my !== seq) return;
        done();
        fail(nid, err);
      }
    }

    function fail(nid, err) {
      const missing = err.status === 404;
      if (missing) Recent.remove(nid);
      state.nid = null; state.tree = null;
      Graph.clear();
      legend.hidden = true; chip.hidden = true; $('toolbar').hidden = true;
      delete panel.dataset.nid;
      panel.innerHTML = '<div class="profile-empty"><div class="profile-empty-icon">' + icon('alert') + '</div>'
        + '<strong>' + (missing ? 'Citizen not found' : 'Could not load') + '</strong>'
        + '<p>' + (missing ? 'No citizen has the NID ' + esc(nid) + '. Check the number and search again.' : esc(err.message)) + '</p></div>';
      empty.hidden = false;
      empty.classList.add('error');
      $('emptyTitle').textContent = missing ? 'No family tree to show' : 'Could not load the family tree';
      $('emptyText').textContent = missing ? 'NID ' + nid + ' is not in the database.' : err.message;
      setTitle('Family Explorer');
    }

    function renderSkeleton() {
      delete panel.dataset.nid;
      const box = (h, w, extra) => '<div class="skeleton" style="height:' + h + 'px;width:' + w + ';' + (extra || '') + '"></div>';
      panel.innerHTML = '<div class="profile-card" aria-busy="true"><div class="profile-top">'
        + box(56, '56px', 'border-radius:50%;flex-shrink:0')
        + '<div style="flex:1">' + box(20, '70%') + box(12, '48%', 'margin-top:8px') + '</div></div>'
        + '<div class="profile-grid">' + box(52, '100%') + box(52, '100%') + box(52, '100%') + box(52, '100%')
        + box(52, '100%', 'grid-column:1/-1') + box(52, '100%', 'grid-column:1/-1') + box(52, '100%', 'grid-column:1/-1')
        + '</div></div>';
    }

    function renderProfile(c) {
      if (!c || panel.dataset.nid === String(c.nid)) return;   // this person is already shown
      panel.dataset.nid = c.nid;
      const name = c.full_name || 'Unknown';
      const initials = name.split(/\s+/).filter(Boolean).map((w) => w[0]).join('').slice(0, 2).toUpperCase() || '?';
      const held = c._withheld || [];
      const field = (label, value, cls, key) => '<div class="profile-field' + (cls ? ' ' + cls : '') + '">'
        + '<span class="k">' + label + '</span><span class="v">'
        + (key && held.indexOf(key) >= 0
          ? '<span class="withheld" title="Your role cannot read this field">' + icon('lock') + 'Restricted</span>'
          : esc(value || '—'))
        + '</span></div>';
      const yearOnly = /^\d{4}$/.test(c.dob || '');

      panel.innerHTML = '<div class="profile-card">'
        + '<div class="profile-top"><div class="profile-avatar ' + gClass(c.gender) + '">' + esc(initials) + '</div>'
        + '<div class="profile-id"><div class="profile-name">' + esc(name) + '</div>'
        + '<button type="button" class="profile-nid" data-action="copy" data-copy="' + esc(c.nid) + '" title="Copy NID">NID: '
        + esc(c.nid) + icon('copy') + '</button></div></div>'
        + '<div class="profile-grid">'
        + field('Gender', c.gender === 'M' ? 'Male' : 'Female')
        + field('Blood Group', c.blood_group, '', 'blood_group')
        + field(yearOnly ? 'Year of Birth' : 'Date of Birth', c.dob, '', 'dob')
        + field('Religion', c.religion, '', 'religion')
        + field('BRN', c.brn, 'full mono', 'brn')
        + field('Permanent Address', c.perm_address, 'full', 'perm_address')
        + field('Present Address', c.pres_address, 'full', 'pres_address')
        + '</div>'
        + '<div class="profile-buttons">'
        + '<button type="button" class="btn-tree" data-action="tree" title="Bring the whole family tree back into view">' + icon('tree') + 'Family Tree</button>'
        + '<button type="button" class="btn-rel-table" data-action="table" title="Every relative, including the ones kept off the graph">' + icon('table') + 'View Table</button>'
        + '</div>'
        + '<div class="profile-links"><div class="profile-links-label">Use this citizen in</div>'
        + '<a class="profile-link" data-tone="green" href="#/relationship/' + enc(c.nid) + '">' + icon('link') + 'Relationship Finder' + icon('arrow') + '</a>'
        + '<a class="profile-link" data-tone="gold" href="#/inheritors/' + enc(c.nid) + '">' + icon('users') + 'Find Inheritors' + icon('arrow') + '</a>'
        + '</div></div>';
      empty.classList.remove('error');
      Recent.add(c);
    }

    panel.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-action]');
      if (!btn) return;
      if (btn.dataset.action === 'tree') {
        Graph.fit(true);
        $('mainCanvas').scrollIntoView({ behavior: reducedMotion ? 'auto' : 'smooth', block: 'nearest' });
      } else if (btn.dataset.action === 'table') {
        if (state.nid) Table.open(state.nid);
      } else if (btn.dataset.action === 'copy') {
        const nid = btn.dataset.copy;
        const ok = () => toast('NID ' + nid + ' copied', 'success');
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(nid).then(ok, () => toast('Copy is blocked here. NID: ' + nid));
        } else {
          toast('NID: ' + nid);
        }
      }
    });

    $('toolbar').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-action]');
      if (!btn) return;
      if (btn.dataset.action === 'zoom-in') Graph.zoomBy(1.3);
      else if (btn.dataset.action === 'zoom-out') Graph.zoomBy(1 / 1.3);
      else Graph.fit(true);
    });

    // The legend opens by itself only where the canvas has a spare column for it.
    // Once the user opens or closes it, their choice is kept.
    let legendPinned = false;
    function autoLegend() {
      if (legendPinned) return;
      const collapsed = $('mainCanvas').clientWidth < LEGEND_MIN_W;
      legend.classList.toggle('collapsed', collapsed);
      $('legendToggle').setAttribute('aria-expanded', String(!collapsed));
    }
    $('legendToggle').addEventListener('click', () => {
      legendPinned = true;
      const collapsed = legend.classList.toggle('collapsed');
      $('legendToggle').setAttribute('aria-expanded', String(!collapsed));
      Graph.fit(true);                             // the tree takes the room the legend gave up
    });

    return { show: show, getTree: getTree };
  })();

  // ===================================================================
  // RELATIONSHIP TABLE (modal)
  // ===================================================================
  const Table = (() => {
    const modal = $('relTableModal'), body = $('modalBody'), filter = $('tableFilter'), counts = $('modalCounts');
    const BADGES = ['direct', 'co-spouse', 'half', 'step', 'in-law', 'extended'];
    let groups = null, lastFocus = null, seq = 0;

    function getBadgeClass(role) {
      const direct = ['Father', 'Mother', 'Son', 'Daughter', 'Husband', 'Wife', 'Brother', 'Sister'];
      const inlaw = ['Father-in-law', 'Mother-in-law', 'Son-in-law', 'Daughter-in-law', 'Brother-in-law', 'Sister-in-law'];
      // The multiple-marriage categories are checked first: "Co-Wife" contains
      // "Wife" and "Step-Son" contains "Son", so the lists below would swallow
      // them and report a second wife as a direct relation.
      if (role.indexOf('Co-') === 0) return 'co-spouse';
      if (role.indexOf('Half-') === 0) return 'half';
      if (role.indexOf('Step-') === 0) return 'step';
      if (direct.includes(role)) return 'direct';
      if (inlaw.some((r) => role.includes(r))) return 'in-law';
      return 'extended';
    }
    function getBadgeLabel(cls) {
      if (cls === 'direct') return 'Direct';
      if (cls === 'co-spouse') return 'Co-Spouse';
      if (cls === 'half') return 'Half Blood';
      if (cls === 'step') return 'Step';
      if (cls === 'in-law') return 'In-Law';
      return 'Extended';
    }

    // Sort every relative onto the father's side, the mother's side, or the
    // person's own (direct) relations.
    function buildGroups(data, rootNid) {
      const father = {}, mother = {}, blood = {};
      data.edges.forEach((e) => {
        if (e.type === 'HAS_FATHER' && !(e.source in father)) father[e.source] = e.target;
        if (e.type === 'HAS_MOTHER' && !(e.source in mother)) mother[e.source] = e.target;
        if (e.type !== 'MARRIED_TO') {
          (blood[e.source] = blood[e.source] || []).push(e.target);
          (blood[e.target] = blood[e.target] || []).push(e.source);
        }
      });
      const ancestorsOf = (start) => {
        const set = new Set(), q = [start];
        for (let i = 0; i < q.length; i++) {
          [father[q[i]], mother[q[i]]].forEach((p) => { if (p && !set.has(p)) { set.add(p); q.push(p); } });
        }
        return set;
      };
      // everyone linked to `start` by blood (parent/child lines only)
      const bloodOf = (start) => {
        const set = new Set([start]), q = [start];
        for (let i = 0; i < q.length; i++) {
          (blood[q[i]] || []).forEach((n) => { if (!set.has(n)) { set.add(n); q.push(n); } });
        }
        return set;
      };

      const fatherNid = father[rootNid] || null, motherNid = mother[rootNid] || null;
      const fatherAnc = fatherNid ? ancestorsOf(fatherNid) : new Set();
      const motherAnc = motherNid ? ancestorsOf(motherNid) : new Set();
      if (fatherNid) fatherAnc.add(fatherNid);
      if (motherNid) motherAnc.add(motherNid);
      const viaFather = fatherNid ? bloodOf(fatherNid) : new Set();
      const viaMother = motherNid ? bloodOf(motherNid) : new Set();

      function categorizeSide(nid, role) {
        // Spouse, children, grandchildren -> self side
        const directSelf = ['Husband', 'Wife', 'Son', 'Daughter', 'Grandson', 'Granddaughter', 'Great-Grandson', 'Great-Granddaughter'];
        if (directSelf.some((r) => role.includes(r))) return 'self';
        if (role === 'Brother' || role === 'Sister') return 'self';

        // Is this person a father-side or mother-side ancestor?
        if (fatherAnc.has(nid)) return 'father';
        if (motherAnc.has(nid)) return 'mother';

        const r = role.toLowerCase();
        if (r.includes('father-in-law') || r.includes('mother-in-law')) return 'self';
        if (r.includes('uncle') || r.includes('aunt') || r.includes('cousin')) {
          // Trace lineage. For an uncle/aunt the parent is a grandparent; for a
          // cousin the parent is the uncle/aunt, so also check the grandparent above.
          const p = father[nid] || mother[nid];
          if (p) {
            if (fatherAnc.has(p)) return 'father';
            if (motherAnc.has(p)) return 'mother';
            const gp = father[p] || mother[p];
            if (gp) {
              if (fatherAnc.has(gp)) return 'father';
              if (motherAnc.has(gp)) return 'mother';
            }
          }
        }

        // Fallback: connected through the father or the mother
        if (viaFather.has(nid)) return 'father';
        if (viaMother.has(nid)) return 'mother';
        return 'self';
      }

      const out = { self: [], father: [], mother: [] };
      Object.keys(data.nodes).forEach((nid) => {
        if (nid === rootNid) return;
        const node = data.nodes[nid], role = node._role || 'Related';
        out[categorizeSide(nid, role)].push({
          name: node.full_name || 'Unknown', nid: nid, gender: node.gender,
          relation: role, via: node._via || '', badge: getBadgeClass(role)
        });
      });
      return out;
    }

    function tableHtml(entries) {
      let html = '<div class="rel-table-wrap"><table class="rel-table"><thead><tr><th>Name</th><th>NID</th><th>Gender</th><th>Relationship</th><th>Type</th></tr></thead><tbody>';
      entries.forEach((e) => {
        html += '<tr tabindex="0" data-nid="' + esc(e.nid) + '" title="Open ' + esc(e.name) + ' in Family Explorer">'
          + '<td><strong>' + esc(e.name) + '</strong></td>'
          + '<td><span class="nid-mono">' + esc(e.nid) + '</span></td>'
          + '<td><span class="gender-tag ' + (e.gender === 'M' ? 'gender-m' : 'gender-f') + '">' + (e.gender === 'M' ? '♂ Male' : '♀ Female') + '</span></td>'
          + '<td>' + esc(e.relation) + (e.via ? '<span class="rel-via">' + esc(e.via) + '</span>' : '') + '</td>'
          + '<td><span class="rel-badge ' + e.badge + '">' + getBadgeLabel(e.badge) + '</span></td></tr>';
      });
      return html + '</tbody></table></div>';
    }

    function renderBody() {
      const q = filter.value.trim().toLowerCase();
      const match = (e) => !q || (e.name + ' ' + e.nid + ' ' + e.relation + ' ' + e.via + ' ' + getBadgeLabel(e.badge)).toLowerCase().includes(q);
      const section = (key, cls, label, emptyText) => {
        const all = groups[key], list = all.filter(match);
        if (key === 'self' && !all.length) return '';
        return '<div class="rel-table-section"><div class="rel-table-section-title"><div class="section-icon ' + cls + '">' + icon('user') + '</div>'
          + label + ' <small>(' + (q ? list.length + ' of ' + all.length : all.length) + ')</small></div>'
          + (list.length ? tableHtml(list) : '<div class="no-relatives-msg">' + (all.length ? 'No matches for this filter' : emptyText) + '</div>')
          + '</div>';
      };
      body.innerHTML = section('self', 'self-side', 'Direct / Own Relations', '')
        + section('father', 'father-side', 'Father’s Side', 'No relatives found on father’s side')
        + section('mother', 'mother-side', 'Mother’s Side', 'No relatives found on mother’s side');
    }

    async function open(nid) {
      const my = ++seq;
      lastFocus = document.activeElement;
      groups = null;
      filter.value = '';
      counts.innerHTML = '';
      $('modalTitle').textContent = 'Family Relationship Table';
      $('modalSubtitle').textContent = 'NID: ' + nid;
      body.innerHTML = '';
      const stopSpin = after(150, () => { body.innerHTML = '<div class="modal-loading"><div class="spinner"></div>Loading relationships…</div>'; });
      modal.classList.add('active');
      document.body.classList.add('modal-open');
      $('modalClose').focus();
      try {
        const r = await Explorer.getTree(nid);
        if (my !== seq) return;
        stopSpin();
        const root = r.data.nodes[nid];
        groups = buildGroups(r.data, nid);
        const all = groups.self.concat(groups.father, groups.mother);
        $('modalTitle').textContent = 'Family of ' + root.full_name;
        $('modalSubtitle').textContent = 'NID: ' + nid + ' — all ' + plural(all.length, 'relative') + ' from father’s and mother’s side';
        counts.innerHTML = BADGES.map((b) => {
          const n = all.filter((e) => e.badge === b).length;
          return n ? '<span class="count-badge ' + b + '">' + getBadgeLabel(b) + ' ' + n + '</span>' : '';
        }).join('');
        renderBody();
      } catch (err) {
        if (my !== seq) return;
        stopSpin();
        body.innerHTML = '<div class="no-relatives-msg">' + esc(err.message) + '</div>';
      }
    }

    function close() {
      if (!modal.classList.contains('active')) return;
      seq++;
      modal.classList.remove('active');
      document.body.classList.remove('modal-open');
      if (lastFocus && document.contains(lastFocus)) lastFocus.focus();
      lastFocus = null;
    }

    function openRow(tr) {
      if (tr) go('#/explore/' + enc(tr.dataset.nid));   // routing closes the table
    }

    filter.addEventListener('input', () => { if (groups) renderBody(); });
    $('modalClose').addEventListener('click', close);
    modal.addEventListener('mousedown', (e) => { if (e.target === modal) close(); });   // click on the backdrop
    body.addEventListener('click', (e) => openRow(e.target.closest('tr[data-nid]')));
    body.addEventListener('keydown', (e) => { if (e.key === 'Enter') openRow(e.target.closest('tr[data-nid]')); });
    // keep Tab inside the dialog while it is open
    modal.addEventListener('keydown', (e) => {
      if (e.key !== 'Tab') return;
      const f = modal.querySelectorAll('button, input, tr[tabindex]');
      if (!f.length) return;
      const first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    });

    return { open: open, close: close, isOpen: () => modal.classList.contains('active') };
  })();

  // ===================================================================
  // TOOL PAGES
  // ===================================================================
  // An NID input that also accepts a name: typing letters searches, and picking
  // a match fills in that person's NID.
  function nidField(inputId, hintId, comboId, onPicked) {
    const input = $(inputId), hint = $(hintId), root = $(comboId);
    const field = {
      input: input,
      value: () => input.value.trim(),
      set(nid, name) {
        input.value = nid || '';
        hint.textContent = name || '';
        root.classList.remove('invalid');
      },
      // show whose NID this is, unless the field has been edited since the query
      name(nid, text) {
        if (field.value() === String(nid) && !root.classList.contains('invalid')) hint.textContent = text || '';
      },
      error(msg) { root.classList.add('invalid'); hint.textContent = msg; },
      // the NID if it is usable, otherwise null (and the field shows why)
      check() {
        const v = field.value();
        if (!v) { field.error('Required'); return null; }
        if (!isDigits(v)) { field.error('Pick a match, or enter the NID'); return null; }
        return v;
      }
    };
    createCombo({
      root: root, input: input, panel: root.querySelector('.combo-panel'), recents: true,
      onInput() { hint.textContent = ''; root.classList.remove('invalid'); },
      onPick(c) { field.set(c.nid, c.full_name + ' ' + gGlyph(c.gender)); if (onPicked) onPicked(); }
    });
    return field;
  }

  // Shared plumbing for a tool page: remembers the last query, shows a busy
  // button only when the query is slow, and ignores answers that arrive late.
  // The button is never disabled: submitting again replaces the running query.
  function toolRunner(button, out, run) {
    let seq = 0, lastKey = null;
    return {
      lastKey: () => lastKey,
      async run(key, force) {
        if (key === lastKey && !force) return;   // this result is already on screen
        const my = ++seq;
        const stopBusy = after(160, () => { button.classList.add('busy'); button.setAttribute('aria-busy', 'true'); });
        try {
          const html = await run();
          if (my !== seq) return;
          lastKey = key;
          out.innerHTML = html;
        } catch (err) {
          if (isAbort(err) || my !== seq) return;
          lastKey = null;
          out.innerHTML = messageCard('error', 'alert', err.status === 404 ? 'Not found' : 'Something went wrong', err.message);
        } finally {
          stopBusy();
          if (my === seq) { button.classList.remove('busy'); button.removeAttribute('aria-busy'); }
        }
      }
    };
  }

  const timePill = (ms) => '<span class="time-pill">' + icon('zap') + fmtMs(ms) + '</span>';

  // ---- Relationship finder ----
  const RelFinder = (() => {
    const out = $('relResult');
    let force = false;
    const f2 = nidField('relNid2', 'relHint2', 'relCombo2', () => $('relSubmit').focus());
    const f1 = nidField('relNid1', 'relHint1', 'relCombo1', () => f2.input.focus());

    // What the next person on the path is to the one before them.
    function hopHtml(prev, next, rel) {
      let label, cls = '';
      if (rel.type === 'MARRIED_TO') { label = next.gender === 'M' ? 'husband' : 'wife'; cls = 'spouse'; }
      else if (rel.start === prev.nid) { label = rel.type === 'HAS_FATHER' ? 'father' : 'mother'; cls = label; }
      else label = next.gender === 'M' ? 'son' : 'daughter';
      return '<span class="path-hop ' + cls + '"><span>' + label + '</span>' + icon('arrow') + '</span>';
    }

    const runner = toolRunner($('relSubmit'), out, async () => {
      const a = f1.value(), b = f2.value();
      const r = await api('/api/relationship/' + enc(a) + '/' + enc(b), 'rel');
      const d = r.data;
      if (!d.found) {
        return messageCard('', 'link', 'No relationship found',
          d.message + ' Searched paths of up to 20 steps in ' + fmtMs(r.ms) + '.');
      }
      const people = d.path_nodes, p1 = people[0], p2 = people[people.length - 1];
      f1.name(a, p1.full_name + ' ' + gGlyph(p1.gender));
      f2.name(b, p2.full_name + ' ' + gGlyph(p2.gender));
      let chain = '';
      people.forEach((p, i) => {
        if (i > 0) chain += hopHtml(people[i - 1], p, d.path_rels[i - 1]);
        chain += personChip(p, i === 0 || i === people.length - 1);
      });
      const generic = /^Related/.test(d.relationship);
      return '<div class="result-card">'
        + '<div class="result-kicker">' + (generic
          ? '<strong>' + esc(p1.full_name) + '</strong> and <strong>' + esc(p2.full_name) + '</strong> are'
          : '<strong>' + esc(p2.full_name) + '</strong> is <strong>' + esc(p1.full_name) + '</strong>’s') + '</div>'
        + '<div class="result-title">' + esc(d.relationship) + (d.detail ? '<small>' + esc(d.detail) + '</small>' : '') + '</div>'
        + '<div class="path-label">Path · ' + plural(d.path_length, 'step') + '</div>'
        + '<div class="path-chain">' + chain + '</div>'
        + '<div class="result-meta"><span class="time">' + icon('zap') + 'Found in <strong>' + fmtMs(r.ms) + '</strong></span>'
        + '<span>across ' + recordsText() + '</span></div></div>';
    });

    $('relForm').addEventListener('submit', (e) => {
      e.preventDefault();
      const a = f1.check(), b = f2.check();
      if (!a || !b) { (a ? f2 : f1).input.focus(); return; }
      if (a === b) { f2.error('Same as Person 1'); f2.input.focus(); return; }
      force = true;
      go('#/relationship/' + enc(a) + '/' + enc(b));
    });
    $('relSwap').addEventListener('click', () => {
      const a = f1.value(), b = f2.value(), ha = $('relHint1').textContent, hb = $('relHint2').textContent;
      f1.set(b, hb); f2.set(a, ha);
      if (a && b && isDigits(a) && isDigits(b) && a !== b) { force = true; go('#/relationship/' + enc(b) + '/' + enc(a)); }
    });

    function show(a, b) {
      setTitle('Relationship Finder');
      if (!a) {
        if (runner.lastKey()) history.replaceState(null, '', '#/relationship/' + runner.lastKey());
        else f1.input.focus({ preventScroll: true });
        return;
      }
      if (a !== f1.value()) f1.set(a);
      if (b === undefined) { f2.input.focus({ preventScroll: true }); return; }
      if (b !== f2.value()) f2.set(b);
      const forced = force; force = false;
      runner.run(enc(a) + '/' + enc(b), forced);
    }
    return { show: show };
  })();

  // ---- Find inheritors ----
  const Inheritors = (() => {
    const out = $('inhResult');
    let force = false;
    const f = nidField('inhNid', 'inhHint', 'inhCombo', () => $('inhSubmit').focus());

    const runner = toolRunner($('inhSubmit'), out, async () => {
      const nid = f.value();
      const r = await api('/api/inheritors/' + enc(nid), 'inh');
      const d = r.data, kids = d.children;
      f.name(nid, d.parent_name);
      const parent = personChip({ nid: nid, full_name: d.parent_name }, true);
      if (!kids.length) {
        return '<div class="result-card"><div class="result-head-row">' + parent + timePill(r.ms) + '</div>'
          + '<div class="no-relatives-msg" style="margin-top:16px">' + esc(d.parent_name) + ' (' + esc(nid) + ') has no children in the database.</div></div>';
      }
      return '<div class="result-card"><div class="result-head-row">' + parent
        + '<span class="count-pill">' + plural(kids.length, 'inheritor') + '</span>' + timePill(r.ms) + '</div>'
        + '<div class="inheritors-list">' + kids.map((c, i) =>
          '<a class="inheritor-card ' + gClass(c.gender) + '" href="#/explore/' + enc(c.nid) + '" title="Open in Family Explorer">'
          + '<span class="inheritor-num">' + (i + 1) + '</span>'
          + '<span class="avatar-dot ' + gClass(c.gender) + '">' + gGlyph(c.gender) + '</span>'
          + '<span class="inheritor-info"><span class="inheritor-name">' + esc(c.full_name) + '</span>'
          + '<span class="inheritor-nid">NID: ' + esc(c.nid) + '</span></span>'
          + (c.dob ? '<span class="inheritor-meta">' + esc(c.dob) + '</span>' : '') + '</a>').join('')
        + '</div></div>';
    });

    $('inhForm').addEventListener('submit', (e) => {
      e.preventDefault();
      const nid = f.check();
      if (!nid) { f.input.focus(); return; }
      force = true;
      go('#/inheritors/' + enc(nid));
    });

    function show(nid) {
      setTitle('Find Inheritors');
      if (!nid) {
        if (runner.lastKey()) history.replaceState(null, '', '#/inheritors/' + runner.lastKey());
        else f.input.focus({ preventScroll: true });
        return;
      }
      if (nid !== f.value()) f.set(nid);
      const forced = force; force = false;
      runner.run(enc(nid), forced);
    }
    return { show: show };
  })();

  // ---- Birth registration audit ----
  const Audit = (() => {
    const out = $('auditResult');
    let force = false;
    const fm = nidField('auditMotherNid', 'auditHint2', 'auditCombo2', () => $('auditSubmit').focus());
    const ff = nidField('auditFatherNid', 'auditHint1', 'auditCombo1', () => fm.input.focus());
    const STATUS = {
      flagged: { icon: 'flag', label: 'FLAGGED' },
      twins: { icon: 'users', label: 'TWINS' },
      ok: { icon: 'check', label: 'OK' }
    };

    const runner = toolRunner($('auditSubmit'), out, async () => {
      const father = ff.value(), mother = fm.value();
      const r = await api('/api/birth-audit/' + enc(father) + '/' + enc(mother), 'audit');
      const d = r.data, kids = d.children;
      ff.name(father, d.father_name + ' ♂');
      fm.name(mother, d.mother_name + ' ♀');

      const parents = '<div class="audit-parents">'
        + personChip({ nid: father, full_name: d.father_name, gender: 'M' }, true)
        + '<span class="plus">' + icon('plus') + '</span>'
        + personChip({ nid: mother, full_name: d.mother_name, gender: 'F' }, true) + '</div>';

      if (!kids.length) {
        return '<div class="result-card"><div class="birth-audit-summary info">' + icon('alert')
          + 'No shared children found for this couple.' + timePill(r.ms) + '</div>' + parents + '</div>';
      }

      const twins = d.twins_found > 0 ? ' · ' + plural(d.twins_found, 'twin pair') : '';
      const summary = d.total_flags > 0
        ? '<div class="birth-audit-summary flagged">' + icon('flag') + plural(d.total_flags, 'suspicious registration') + ' detected'
          + '<span class="extra">' + twins + ' · ' + kids.length + ' total children</span>' + timePill(r.ms) + '</div>'
        : '<div class="birth-audit-summary clean">' + icon('check') + 'All ' + kids.length + ' birth registrations look clean'
          + '<span class="extra">' + twins + '</span>' + timePill(r.ms) + '</div>';

      const timeline = d.flags.map((fl) => {
        const st = STATUS[fl.status] || STATUS.ok, cls = STATUS[fl.status] ? fl.status : 'ok';
        return '<div class="audit-timeline-item status-' + cls + '"><div class="audit-pair">'
          + '<span class="audit-pair-name">' + esc(fl.child_a_name) + '</span>'
          + '<span class="audit-pair-arrow">' + icon('arrow') + '</span>'
          + '<span class="audit-pair-name">' + esc(fl.child_b_name) + '</span></div>'
          + '<span class="audit-status-badge ' + cls + '">' + icon(st.icon) + st.label + '</span>'
          + '<div class="audit-message">' + esc(fl.message) + '</div></div>';
      }).join('');

      const list = kids.map((c, i) =>
        '<a class="audit-child-row" href="#/explore/' + enc(c.nid) + '" title="Open in Family Explorer">'
        + '<span class="audit-child-name"><i class="' + gClass(c.gender) + '" style="color:var(--' + gClass(c.gender) + ')">' + gGlyph(c.gender) + '</i>'
        + (i + 1) + '. ' + esc(c.full_name) + '</span>'
        + '<span class="audit-child-dob">' + esc(c.dob || 'N/A') + '</span></a>').join('');

      return '<div class="result-card">' + summary + parents
        + (timeline ? '<div class="audit-section-label">Gaps between consecutive births (minimum ' + esc(d.min_gap_days) + ' days)</div>'
          + '<div class="birth-audit-timeline">' + timeline + '</div>' : '')
        + '<div class="audit-section-label">All children (' + kids.length + ')</div>'
        + '<div class="audit-children-list">' + list + '</div></div>';
    });

    $('auditForm').addEventListener('submit', (e) => {
      e.preventDefault();
      const father = ff.check(), mother = fm.check();
      if (!father || !mother) { (father ? fm : ff).input.focus(); return; }
      if (father === mother) { fm.error('Same as Father NID'); fm.input.focus(); return; }
      force = true;
      go('#/audit/' + enc(father) + '/' + enc(mother));
    });

    function show(father, mother) {
      setTitle('Birth Registration Audit');
      if (!father) {
        if (runner.lastKey()) history.replaceState(null, '', '#/audit/' + runner.lastKey());
        else ff.input.focus({ preventScroll: true });
        return;
      }
      if (father !== ff.value()) ff.set(father);
      if (mother === undefined) { fm.input.focus({ preventScroll: true }); return; }
      if (mother !== fm.value()) fm.set(mother);
      const forced = force; force = false;
      runner.run(enc(father) + '/' + enc(mother), forced);
    }
    return { show: show };
  })();

  // ===================================================================
  // BOOT
  // ===================================================================
  // hero particles
  (function initParticles() {
    const container = $('heroParticles');
    if (!container || reducedMotion) return;
    for (let i = 0; i < 30; i++) {
      const p = document.createElement('div');
      p.className = 'particle';
      p.style.left = Math.random() * 100 + '%';
      p.style.animationDelay = Math.random() * 8 + 's';
      p.style.animationDuration = (6 + Math.random() * 6) + 's';
      container.appendChild(p);
    }
  })();

  // the two search boxes
  const heroInput = $('heroSearchInput'), sideInput = $('searchInput');
  const heroCombo = createCombo({
    root: $('heroCombo'), input: heroInput, panel: $('heroSearchResults'), pickFirstOnEnter: true,
    onPick(c) { heroInput.value = ''; go('#/explore/' + enc(c.nid)); }
  });
  createCombo({
    root: $('sideCombo'), input: sideInput, panel: $('searchResults'), pickFirstOnEnter: true, recents: true,
    onPick(c) { sideInput.value = ''; sideInput.blur(); go('#/explore/' + enc(c.nid)); }
  });
  $('heroSearchForm').addEventListener('submit', (e) => { e.preventDefault(); heroCombo.submit(); });

  // keyboard: "/" jumps to the search box, Esc closes the table
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && Table.isOpen()) { Table.close(); return; }
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey || Table.isOpen()) return;
    const el = document.activeElement;
    if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)) return;
    const view = document.body.dataset.route;
    const target = view === 'home' ? heroInput : view === 'explore' ? sideInput
      : document.querySelector('.view:not([hidden]) .field input');
    if (target) { e.preventDefault(); target.focus(); }
  });

  window.addEventListener('hashchange', route);

  Recent.render();
  Auth.start();       // asks the server who is signed in, then draws the page
})();
