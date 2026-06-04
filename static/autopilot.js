/*
 * Autopilot plugin — Run-page controls.
 * Self-contained: talks to /autopilot/api/* over REST, no dependency on the
 * RotorHazard socket. Injected into run.html above the pilot table.
 * Flat dark design, matching the Judge plugin aesthetic.
 */
(function () {
  'use strict';

  var API = '/autopilot/api';
  var CONFIG_KEYS = ['between_s', 'start_delay_s', 'post_finish_s'];

  // Countdown interpolation state
  var cd = { kind: null, target: null, remaining: 0, serverNow: 0, fetchPerf: 0 };
  var lastConfigPush = 0;

  function post(path, body) {
    return fetch(API + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : '{}',
    }).then(function (r) { return r.json().catch(function () { return {}; }); });
  }

  function fmtClock(sec) {
    sec = Math.max(0, Math.ceil(sec));
    var m = Math.floor(sec / 60);
    var s = sec % 60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  // ── Build the panel ────────────────────────────────────────────────
  function build(root) {
    root.innerHTML =
      '<div id="autopilot-box">' +
        '<div class="ap-head">' +
          '<span class="ap-logo">&#9672; Autopilot</span>' +
          '<span id="ap-state" class="ap-badge ap-idle">OFF</span>' +
        '</div>' +
        '<div class="ap-heatline"><span id="ap-heat"></span></div>' +
        '<div id="ap-countdown" class="ap-countdown"></div>' +
        '<div class="ap-controls">' +
          '<button type="button" id="ap-start" class="ap-btn ap-primary">Start</button>' +
          '<button type="button" id="ap-startnow" class="ap-btn">Start now</button>' +
          '<button type="button" id="ap-pause" class="ap-btn">Pause</button>' +
          '<button type="button" id="ap-stop" class="ap-btn ap-danger">Stop</button>' +
        '</div>' +
        '<div class="ap-settings">' +
          field('between_s', 'Between, s') +
          field('start_delay_s', 'Start, s') +
          field('post_finish_s', 'Finish, s') +
        '</div>' +
      '</div>';

    document.getElementById('ap-start').addEventListener('click', function () { post('/start').then(apply); });
    document.getElementById('ap-startnow').addEventListener('click', function () { post('/start_now').then(apply); });
    document.getElementById('ap-pause').addEventListener('click', onPause);
    document.getElementById('ap-stop').addEventListener('click', function () { post('/stop').then(apply); });

    CONFIG_KEYS.forEach(function (key) {
      document.getElementById('ap-cfg-' + key).addEventListener('change', pushConfig);
    });
  }

  function field(key, label) {
    return '<div class="ap-field">' +
      '<span class="ap-field-label">' + label + '</span>' +
      '<input type="number" id="ap-cfg-' + key + '" min="0" step="1">' +
      '</div>';
  }

  function onPause() {
    var mode = document.getElementById('ap-pause').getAttribute('data-mode');
    post(mode === 'resume' ? '/resume' : '/pause').then(apply);
  }

  function pushConfig() {
    var body = {};
    CONFIG_KEYS.forEach(function (key) {
      var v = parseFloat(document.getElementById('ap-cfg-' + key).value);
      if (!isNaN(v) && v >= 0) body[key] = v;
    });
    lastConfigPush = Date.now();
    post('/config', body);
  }

  // ── Render from status ─────────────────────────────────────────────
  function apply(s) {
    if (!s || typeof s.state === 'undefined') return;

    // Config inputs (don't clobber a field the user is editing)
    if (s.config && Date.now() - lastConfigPush > 1500) {
      CONFIG_KEYS.forEach(function (key) {
        var el = document.getElementById('ap-cfg-' + key);
        if (el && document.activeElement !== el) el.value = s.config[key];
      });
    }

    var badge = document.getElementById('ap-state');
    var heat  = document.getElementById('ap-heat');
    var pause = document.getElementById('ap-pause');

    var labels = {
      idle:        { txt: 'OFF',        cls: 'ap-idle' },
      counting:    { txt: 'COUNTDOWN',  cls: 'ap-wait' },
      waiting:     { txt: 'STARTING',   cls: 'ap-race' },
      racing:      { txt: 'RACING',     cls: 'ap-race' },
      post_finish: { txt: 'FINISHING',  cls: 'ap-post' },
      paused:      { txt: 'PAUSED',     cls: 'ap-paused' },
    };
    var L = labels[s.state] || labels.idle;
    badge.textContent = (s.paused && s.state !== 'idle' && s.state !== 'paused') ? 'PAUSING' : L.txt;
    badge.className = 'ap-badge ' + L.cls;

    // Heat names
    var heatTxt = '';
    if (s.current_heat_name) heatTxt = s.current_heat_name;
    else if (s.enabled)      heatTxt = 'Practice (no heat)';
    if (s.next_heat_name)    heatTxt += '  →  ' + s.next_heat_name;
    heat.textContent = heatTxt;

    // Buttons
    document.getElementById('ap-start').disabled    = s.enabled || s.race_status !== 0;
    document.getElementById('ap-startnow').disabled = !(s.state === 'counting' || s.state === 'paused');
    document.getElementById('ap-stop').disabled     = !s.enabled;

    if (s.paused) {
      pause.textContent = 'Resume'; pause.setAttribute('data-mode', 'resume');
      pause.disabled = !s.enabled;
    } else {
      pause.textContent = 'Pause'; pause.setAttribute('data-mode', 'pause');
      pause.disabled = !s.enabled;
    }

    // Countdown
    cd.kind      = s.countdown_kind;
    cd.target    = s.countdown_target;     // null while paused
    cd.remaining = s.countdown_remaining;
    cd.serverNow = s.server_now;
    cd.fetchPerf = performance.now();
    renderCountdown();
  }

  function renderCountdown() {
    var el = document.getElementById('ap-countdown');
    if (!el) return;
    if (!cd.kind) { el.textContent = ''; el.classList.remove('show'); return; }

    var rem;
    if (cd.target) {
      var elapsed = (performance.now() - cd.fetchPerf) / 1000;
      rem = cd.target - (cd.serverNow + elapsed);
    } else {
      rem = cd.remaining;   // paused — frozen value
    }
    var prefix = (cd.kind === 'post') ? 'Save in '
               : (cd.kind === 'start') ? 'Start in '
               : 'Next heat in ';
    el.textContent = prefix + fmtClock(rem);
    el.classList.add('show');
    el.classList.toggle('ap-cd-post', cd.kind === 'post');
  }

  function poll() {
    fetch(API + '/status').then(function (r) { return r.json(); }).then(apply).catch(function () {});
  }

  // ── Styles (flat dark, scoped) ─────────────────────────────────────
  function injectStyles() {
    var css =
      '#autopilot-box{max-width:430px;margin:.5rem auto 1.25rem;background:#12151b;color:#e2e8f0;' +
        'border:1px solid rgba(255,255,255,.07);border-radius:12px;padding:.85rem .95rem;' +
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;box-shadow:0 8px 28px rgba(0,0,0,.35)}" +
      '#autopilot-box *{box-sizing:border-box}' +
      '#autopilot-box .ap-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:.55rem}' +
      '#autopilot-box .ap-logo{font-size:.72rem;font-weight:700;letter-spacing:.14em;text-transform:uppercase;color:#00d4ff}' +
      '#autopilot-box .ap-badge{font-weight:700;font-size:.62rem;letter-spacing:.1em;padding:.22rem .6rem;border-radius:999px;text-transform:uppercase;color:#fff}' +
      '#autopilot-box .ap-idle{background:#334155}' +
      '#autopilot-box .ap-wait{background:#d97706}' +
      '#autopilot-box .ap-race{background:#0891b2}' +
      '#autopilot-box .ap-post{background:#7c3aed}' +
      '#autopilot-box .ap-paused{background:#475569}' +
      '#autopilot-box .ap-heatline{font-size:.88rem;font-weight:600;color:#cbd5e1;min-height:1.2em;margin-bottom:.3rem;text-align:center}' +
      '#autopilot-box .ap-countdown{display:none;text-align:center;font-family:"SF Mono","Fira Code",Consolas,monospace;' +
        'font-size:1.55rem;font-weight:700;font-variant-numeric:tabular-nums;color:#00d4ff;line-height:1;margin-bottom:.7rem}' +
      '#autopilot-box .ap-countdown.show{display:block}' +
      '#autopilot-box .ap-countdown.ap-cd-post{color:#a78bfa}' +
      '#autopilot-box .ap-controls{display:flex;gap:.35rem;margin-bottom:.8rem}' +
      '#autopilot-box .ap-btn{flex:1 1 0;min-width:0;padding:.5rem .25rem;border:1px solid rgba(255,255,255,.08);' +
        'border-radius:8px;background:#1a1e27;color:#e2e8f0;font-size:.76rem;font-weight:600;cursor:pointer;white-space:nowrap;' +
        'transition:background .15s,opacity .15s,transform .1s;-webkit-tap-highlight-color:transparent}' +
      '#autopilot-box .ap-btn:hover:not(:disabled){background:#222836}' +
      '#autopilot-box .ap-btn:active:not(:disabled){transform:scale(.96)}' +
      '#autopilot-box .ap-btn:disabled{opacity:.35;cursor:not-allowed}' +
      '#autopilot-box .ap-primary{background:#00d4ff;color:#0a0c10;border-color:transparent}' +
      '#autopilot-box .ap-primary:hover:not(:disabled){background:#36deff}' +
      '#autopilot-box .ap-danger{background:rgba(248,113,113,.12);color:#f87171;border-color:rgba(248,113,113,.3)}' +
      '#autopilot-box .ap-danger:hover:not(:disabled){background:rgba(248,113,113,.2)}' +
      '#autopilot-box .ap-settings{display:flex;gap:.5rem;border-top:1px solid rgba(255,255,255,.07);padding-top:.7rem}' +
      '#autopilot-box .ap-field{flex:1 1 0;min-width:0;display:flex;flex-direction:column;align-items:center;gap:.25rem}' +
      '#autopilot-box .ap-field-label{font-size:.7rem;color:#94a3b8;text-align:center;white-space:nowrap}' +
      '#autopilot-box .ap-field input{width:100%;padding:.35rem .3rem;background:#0a0c10;color:#e2e8f0;' +
        'border:1px solid rgba(255,255,255,.1);border-radius:6px;font-size:.85rem;text-align:center;' +
        'font-family:"SF Mono","Fira Code",monospace;outline:none}' +
      '#autopilot-box .ap-field input:focus{border-color:#00d4ff}';
    var st = document.createElement('style');
    st.textContent = css;
    document.head.appendChild(st);
  }

  function init() {
    var root = document.getElementById('autopilot-panel');
    if (!root) return;
    injectStyles();
    build(root);
    poll();
    setInterval(poll, 1000);            // refresh status
    setInterval(renderCountdown, 100);  // smooth countdown
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
}());
