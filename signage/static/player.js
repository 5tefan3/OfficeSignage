/*
 * Office Signage player.
 * Plain ES2017 without build tools, so it runs in the Samsung Tizen browser.
 *
 * Two stacked layers: the next item loads in the hidden layer while the
 * current one keeps showing, then it fades in on top. The server pushes a
 * "version" message over a WebSocket whenever the playlist changes.
 */
(function () {
  'use strict';

  var POLL_MS = 60000;          // fallback playlist check if the WebSocket is down
  var EMPTY_RETRY_MS = 10000;
  var VIDEO_STALL_MS = 20000;   // skip a video that stops progressing

  var params = new URLSearchParams(location.search);
  var playerName = params.get('name') || '';
  var debug = params.get('debug') === '1';

  var layers = [document.getElementById('layerA'), document.getElementById('layerB')];
  var idleEl = document.getElementById('idle');
  var idleMsg = document.getElementById('idle-msg');
  var clockEl = document.getElementById('clock');
  var hintEl = document.getElementById('hint');
  var offlineEl = document.getElementById('offline');

  var playlist = { version: -1, settings: {}, items: [] };
  var front = 0;          // index of the layer currently showing
  var current = null;     // handle of the item on screen
  var nextIndex = 0;
  var jumpTo = null;
  var timer = null;
  var generation = 0;     // bumps on every advance; stale loads are discarded
  var failures = 0;
  var startedAt = Date.now();
  var ws = null;

  // Presenter mode: items stay up until the remote (or the admin page) says next.
  // On with ?present=1 in the address, or per screen in the admin page.
  var urlPresent = params.get('present') === '1';
  var presenting = false;   // set from the first playlist answer
  var presentInfoEl = document.getElementById('presentInfo');
  var catcherEl = document.getElementById('presentCatcher');
  var presentInfoTimer = null;
  var lastStepAt = 0;
  var pressWentFullscreen = false; // that press only opened full screen
  var fullscreenTried = false;

  // ---- helpers -------------------------------------------------------------

  function setting(name, fallback) {
    var v = playlist.settings[name];
    return v === undefined || v === null ? fallback : v;
  }

  function setOffline(off) {
    offlineEl.classList.toggle('hidden', !off);
  }

  function send(msg) {
    if (ws && ws.readyState === 1) {
      try { ws.send(JSON.stringify(msg)); } catch (e) { /* ignore */ }
    }
  }

  function report(item) {
    send({ type: 'playing', id: item ? item.id : null, title: item ? item.title : '' });
  }

  // Tells the admin page why something did not play (shown under Screens).
  function problem(item, message) {
    console.warn(item ? item.title : '', message);
    debugLog('PROBLEM ' + message);
    send({ type: 'problem', id: item ? item.id : null, title: item ? item.title : '', message: message });
  }

  var MEDIA_ERRORS = { 1: 'loading was aborted', 2: 'network error', 3: 'the video could not be decoded',
    4: 'this browser cannot play this video format' };

  function videoError(video) {
    var code = video.error ? video.error.code : 0;
    return 'Video error: ' + (MEDIA_ERRORS[code] || 'unknown') +
      '. Use Convert on the video in the admin page.';
  }

  function showIdle(on, message) {
    idleEl.classList.toggle('hidden', !on);
    if (message) idleMsg.textContent = message;
  }

  function tickClock() {
    var d = new Date();
    clockEl.textContent = ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2);
  }

  function removeEl(el) {
    if (el && el.parentNode) el.parentNode.removeChild(el);
  }

  // One video element per layer, reused for every video. TV browsers (like iPhones)
  // may only let a video element start by itself after it has been started once
  // from a button press; reusing the same elements keeps that permission.
  function makeVideo() {
    var v = document.createElement('video');
    v.muted = true;
    v.defaultMuted = true;
    v.setAttribute('muted', '');
    v.setAttribute('playsinline', '');
    v.setAttribute('webkit-playsinline', '');
    v.preload = 'auto';
    v.owner = null; // handle currently using this element
    return v;
  }

  var videoPool = layers.map(makeVideo);
  var unlocked = false;
  // ?mute=1 keeps a screen silent whatever the items say (e.g. a meeting room).
  var screenMuted = params.get('mute') === '1';
  var soundBlocked = false; // the browser refused sound until a button press

  function wantsSound(item) {
    return item.kind === 'video' && item.sound === true && !screenMuted;
  }

  function setMuted(v, muted) {
    v.muted = muted;
    v.defaultMuted = muted;
    if (muted) v.setAttribute('muted', '');
    else v.removeAttribute('muted');
  }

  // Browsers only allow sound after someone has pressed a button on the page.
  // Without that, the video plays silently and a hint asks for one press.
  // Shown only while an item that wants sound is on screen.
  function updateSoundHint(item) {
    if (soundBlocked && item && wantsSound(item)) {
      hintEl.textContent = 'Press OK or click to turn on sound';
      hintEl.classList.remove('hidden');
    } else if (hintEl.textContent.indexOf('sound') >= 0) {
      hintEl.classList.add('hidden');
    }
  }

  // TV mode (opt-in with ?tvmode=1): video plays in one always-opaque element
  // above the layers, without crossfade, and falls back to Media Source/blob
  // loading if a plain address shows no frames. For TV browsers that can't play
  // video inside faded elements; the Samsung Q70D plays fine without it.
  var tvMode = params.get('tvmode') === '1';
  var videoStage = null;
  var tvVideo = null;
  if (tvMode) {
    tvVideo = makeVideo();
    videoStage = document.createElement('div');
    videoStage.id = 'videoStage';
    videoStage.appendChild(tvVideo);
    document.body.appendChild(videoStage);
    videoPool = [tvVideo];
  }

  function hideTvVideo() {
    if (videoStage) videoStage.classList.remove('on');
  }

  function unlockVideos() {
    if (unlocked) return;
    unlocked = true;
    debugLog('Button press: unlocking video players');
    videoPool.forEach(function (v) {
      if (v.owner) return;
      try {
        var p = v.play();
        if (p && p.catch) p.catch(function () { /* no source yet; the press still counts */ });
        v.pause();
      } catch (e) { /* ignore */ }
    });
  }

  function releaseVideo(h) {
    var v = h.el;
    if (v.owner !== h) return; // already reused by a newer item
    v.owner = null;
    v.oncanplay = v.onerror = v.onended = v.ontimeupdate = null;
    try { v.pause(); v.removeAttribute('src'); v.load(); } catch (e) { /* ignore */ }
    if (window.SignageMedia) window.SignageMedia.release(v); // frees blob/MSE memory
  }

  function disposeHandle(h) {
    if (!h) return;
    h.disposed = true;
    if (h.watchdog) clearInterval(h.watchdog);
    if (h.el.tagName === 'VIDEO') {
      if (h.el.owner !== h) return; // the element now belongs to a newer item
      releaseVideo(h);
    }
    if (h.el.tagName === 'IFRAME') {
      try { h.el.src = 'about:blank'; } catch (e) { /* ignore */ }
    }
    if (h.el !== tvVideo) removeEl(h.el); // the TV-mode player stays in its stage
  }

  // ---- loading an item -----------------------------------------------------

  function prepare(item, layer) {
    return new Promise(function (resolve, reject) {
      var el;
      var done = false;
      var timeout;
      var handle = { item: item, el: null, layer: layer, disposed: false, watchdog: null };

      function ok() {
        if (done) return;
        done = true;
        clearTimeout(timeout);
        resolve(handle);
      }
      function fail(err) {
        if (done) return;
        done = true;
        clearTimeout(timeout);
        disposeHandle(handle);
        reject(err || new Error('Could not load ' + item.url));
      }

      if (item.kind === 'video' && tvMode) {
        // Loaded only once it is on screen (see showTvVideo).
        handle.el = tvVideo;
        resolve(handle);
        return;
      }

      // Remove whatever an earlier (now unused) load left in this layer.
      while (layer.firstChild) layer.removeChild(layer.firstChild);

      if (item.kind === 'image' || item.mode === 'screenshot') {
        el = new Image();
        el.onload = ok;
        el.onerror = function () { fail(); };
        el.alt = '';
        // Screenshots are replaced on the server under the same name.
        el.src = item.mode === 'screenshot' ? item.url + '?t=' + Date.now() : item.url;
        timeout = setTimeout(function () { fail(new Error('Image timed out')); }, 30000);
      } else if (item.kind === 'video') {
        el = videoPool[layers.indexOf(layer)];
        if (el.owner) releaseVideo(el.owner);
        el.owner = handle;
        el.muted = true;
        el.oncanplay = function () { if (el.owner === handle) ok(); };
        el.onerror = function () {
          if (el.owner !== handle) return;
          if (!done) problem(item, videoError(el));
          fail();
        };
        el.src = item.url;
        timeout = setTimeout(function () {
          problem(item, 'Video did not load within 60 s');
          fail(new Error('Video timed out'));
        }, 60000);
      } else {
        el = document.createElement('iframe');
        el.setAttribute('allow', 'autoplay; fullscreen');
        el.onload = ok;
        el.src = item.url;
        // Some sites never fire "load" in a frame; show what we have after 15 s.
        timeout = setTimeout(ok, 15000);
      }

      handle.el = el;
      layer.appendChild(el);
      if (el.tagName === 'VIDEO') el.load();
    });
  }

  // ---- showing an item -----------------------------------------------------

  // How the TV gets the video file (see mediaload.js). The first method that
  // shows moving frames is remembered for this screen. Force one with ?video=mse.
  var VIDEO_METHODS = ['src', 'mse', 'blob'];
  var METHOD_KEY = 'signage.videoMethod';
  var FROZEN_CHECK_MS = 6000;

  function storedMethod() {
    try { return localStorage.getItem(METHOD_KEY); } catch (e) { return null; }
  }

  function videoMethods() {
    var forced = params.get('video');
    if (forced && VIDEO_METHODS.indexOf(forced) >= 0) return [forced];
    var first = storedMethod();
    return VIDEO_METHODS.indexOf(first) >= 0
      ? [first].concat(VIDEO_METHODS.filter(function (m) { return m !== first; }))
      : VIDEO_METHODS.slice();
  }

  function startTvVideo(h, methods, attempt) {
    var method = methods[attempt];
    debugLog(h.item.title + ': loading with method "' + method + '"');
    clearTimeout(timer);
    if (h.watchdog) clearInterval(h.watchdog);
    window.SignageMedia.loadInto(tvVideo, h.item.url, method, function (msg) { problem(h.item, msg); })
      .then(function () {
        if (current !== h || tvVideo.owner !== h) return;
        schedule(h);
        var saved = false;
        tvVideo.ontimeupdate = function () {
          if (!saved && current === h && tvVideo.currentTime > 0.5) {
            saved = true;
            debugLog('Method "' + method + '" plays: remembered for this screen');
            try { localStorage.setItem(METHOD_KEY, method); } catch (e) { /* ignore */ }
          }
        };
        setTimeout(function () {
          var frozen = current === h && !tvVideo.paused && tvVideo.currentTime < 0.1;
          if (frozen && attempt + 1 < methods.length) {
            problem(h.item, 'No video frames with method "' + method + '"; trying "' +
              methods[attempt + 1] + '"');
            startTvVideo(h, methods, attempt + 1);
          }
        }, FROZEN_CHECK_MS);
      }, function (err) {
        if (current !== h) return;
        problem(h.item, 'Method "' + method + '" failed: ' + (err && err.message ? err.message : err));
        if (attempt + 1 < methods.length) startTvVideo(h, methods, attempt + 1);
        else advance();
      });
  }

  function showTvVideo(h) {
    var old = current;
    current = h;
    showIdle(false);
    report(h.item);
    tvVideo.owner = h;
    tvVideo.oncanplay = null;
    videoStage.classList.add('on');  // visible and opaque before loading
    if (old && old !== h) disposeHandle(old);
    startTvVideo(h, videoMethods(), 0);
  }

  function show(h) {
    if (tvMode && h.el === tvVideo) {
      showTvVideo(h);
      return;
    }

    var old = current;
    var oldLayer = layers[front];
    // The outgoing video fades out silently.
    if (old && old !== h && old.el.tagName === 'VIDEO') setMuted(old.el, true);
    var incoming = h.layer;
    var fade = setting('transition_ms', 800);
    if (tvMode && old && old.el === tvVideo) {
      hideTvVideo();
      disposeHandle(old); // frees the TV's video decoder right away
      old = null;
    }

    oldLayer.classList.remove('incoming');
    incoming.style.transitionDuration = fade + 'ms';
    incoming.classList.add('incoming');
    // Force a style flush so the fade runs from 0 even on the first item.
    void incoming.offsetWidth;
    incoming.classList.add('visible');

    front = layers.indexOf(incoming);
    current = h;
    showIdle(false);
    report(h.item);

    setTimeout(function () {
      if (current !== h) return;
      oldLayer.style.transitionDuration = '0ms';
      oldLayer.classList.remove('visible');
      incoming.classList.remove('incoming');
      if (old && old !== h) disposeHandle(old);
    }, fade + 50);

    schedule(h);
  }

  function schedule(h) {
    var item = h.item;
    var seconds;
    updateSoundHint(item);
    showPosition();

    if (item.kind === 'video') {
      var video = h.el;
      var lastTime = -1;
      var lastMove = Date.now();
      // In presenter mode a finished video stays on its last frame until "next".
      video.onended = function () { if (current === h && !presenting) advance(); };
      video.onerror = function () {
        if (current !== h) return;
        problem(item, videoError(video));
        advance();
      };
      h.watchdog = setInterval(function () {
        if (video.ended) {
          lastMove = Date.now(); // finished, not stuck
        } else if (video.currentTime !== lastTime) {
          lastTime = video.currentTime;
          lastMove = Date.now();
        } else if (Date.now() - lastMove > VIDEO_STALL_MS && current === h) {
          problem(item, video.paused
            ? 'Video did not start (paused at ' + video.currentTime.toFixed(1) + ' s)'
            : 'Video froze at ' + video.currentTime.toFixed(1) + ' s; the format may not be supported. ' +
              'Use Convert on the video in the admin page.');
          advance();
        }
      }, 2000);
      setMuted(video, !wantsSound(item) || soundBlocked);
      var p = video.play();
      if (p && p.catch) {
        p.catch(function (err) {
          if (current !== h) return;
          if (err && err.name === 'NotAllowedError' && !video.muted) {
            // Sound not allowed yet: play silently and ask for a button press.
            debugLog('Sound blocked by the browser; playing muted');
            setMuted(video, true);
            soundBlocked = true;
            updateSoundHint(item);
            var retry = video.play();
            if (retry && retry.catch) retry.catch(function () { /* the watchdog reports it */ });
            return;
          }
          if (err && err.name === 'NotAllowedError') {
            problem(item, 'The browser blocked autoplay. Press OK on the TV remote once while the ' +
              'player is open; after that videos start by themselves until the page reloads.');
          } else {
            problem(item, 'Video could not start: ' + (err && err.message ? err.message : err));
          }
          // Leave it up for an image's duration, then move on.
          if (!presenting) timer = setTimeout(advance, setting('image_seconds', 10) * 1000);
        });
      }
      if (item.duration && !presenting) timer = setTimeout(advance, item.duration * 1000);
      return;
    }

    if (presenting) return; // waits for "next"
    seconds = item.duration ||
      (item.kind === 'web' ? setting('web_seconds', 30) : setting('image_seconds', 10));
    timer = setTimeout(advance, seconds * 1000);
  }

  // ---- presenter mode ------------------------------------------------------

  function currentPos() {
    if (!current) return -1;
    for (var i = 0; i < playlist.items.length; i++) {
      if (itemKey(playlist.items[i]) === itemKey(current.item)) return i;
    }
    return -1;
  }

  // "3 / 12" in the corner for a few seconds after each step.
  function showPosition() {
    var pos = currentPos();
    if (!presenting || pos < 0) return;
    presentInfoEl.textContent = (pos + 1) + ' / ' + playlist.items.length;
    presentInfoEl.classList.remove('hidden', 'fade');
    clearTimeout(presentInfoTimer);
    presentInfoTimer = setTimeout(function () { presentInfoEl.classList.add('fade'); }, 2500);
  }

  // Next (+1) or previous (-1) item.
  function step(n) {
    var now = Date.now();
    if (now - lastStepAt < 300) return; // one press can arrive as both a key and a click
    lastStepAt = now;
    var count = playlist.items.length;
    if (!count) return;
    if (n < 0) {
      var pos = currentPos();
      nextIndex = ((pos < 0 ? nextIndex - 1 : pos) - 1 + count) % count;
    }
    debugLog('Presenter: ' + (n > 0 ? 'next' : 'previous'));
    advance();
  }

  function setPresenting(on) {
    if (on === presenting) return;
    presenting = on;
    catcherEl.classList.toggle('hidden', !on);
    debugLog('Presenter mode ' + (on ? 'on' : 'off'));
    if (on) {
      clearTimeout(timer); // stay on what is showing now
      timer = null;
      showPosition();
    } else {
      presentInfoEl.classList.add('hidden');
      // Back to playing by itself: move on after a normal duration.
      if (current && current.el.tagName === 'VIDEO' && !current.el.ended) return;
      timer = setTimeout(advance, setting('image_seconds', 10) * 1000);
    }
  }

  var NEXT_KEYS = { ArrowRight: 1, ArrowDown: 1, PageDown: 1, ' ': 1, Enter: 1, MediaTrackNext: 1,
    MediaFastForward: 1, ChannelUp: 1 };
  var PREV_KEYS = { ArrowLeft: 1, ArrowUp: 1, PageUp: 1, MediaTrackPrevious: 1, MediaRewind: 1,
    ChannelDown: 1 };
  // Samsung TV remotes send key codes without key names for some buttons.
  var NEXT_CODES = { 39: 1, 40: 1, 34: 1, 32: 1, 13: 1, 10233: 1, 417: 1, 427: 1 };
  var PREV_CODES = { 37: 1, 38: 1, 33: 1, 10232: 1, 412: 1, 428: 1 };

  function firstPressOnly() {
    var only = pressWentFullscreen;
    pressWentFullscreen = false;
    return only;
  }

  function onPresenterKey(e) {
    if (!presenting || firstPressOnly()) return;
    var dir = NEXT_KEYS[e.key] || NEXT_CODES[e.keyCode] ? 1
      : PREV_KEYS[e.key] || PREV_CODES[e.keyCode] ? -1 : 0;
    if (!dir) return;
    e.preventDefault();
    step(dir);
  }

  // OK on a remote in pointer mode is a click: right two thirds = next, left third = back.
  function onPresenterClick(e) {
    if (!presenting || firstPressOnly()) return;
    step(e.clientX < window.innerWidth / 3 ? -1 : 1);
  }

  // ---- the loop ------------------------------------------------------------

  function reloadDue() {
    if (presenting) return false; // a reload would jump back to the start
    var hours = setting('reload_hours', 6);
    return hours > 0 && Date.now() - startedAt > hours * 3600000;
  }

  function safeReload() {
    // Only reload when the server answers, or the TV would be left on an error page.
    fetch(PLAYLIST_URL, { cache: 'no-store' })
      .then(function (r) { if (r.ok) location.reload(); else throw new Error(); })
      .catch(function () { startedAt = Date.now() - 1; advance(); });
  }

  function advance() {
    clearTimeout(timer);
    timer = null;
    var gen = ++generation;
    var items = playlist.items;

    if (reloadDue()) {
      startedAt = Date.now(); // avoid a reload loop if safeReload falls back
      safeReload();
      return;
    }

    if (!items.length) {
      hideTvVideo();
      disposeHandle(current);
      current = null;
      layers.forEach(function (l) { l.classList.remove('visible'); });
      showIdle(true, playlist.version < 0 ? 'Connecting…' : 'No content to show');
      report(null);
      timer = setTimeout(advance, EMPTY_RETRY_MS);
      return;
    }

    if (jumpTo !== null) {
      for (var i = 0; i < items.length; i++) {
        if (items[i].id === jumpTo) { nextIndex = i; break; }
      }
      jumpTo = null;
    }

    var index = nextIndex % items.length;
    var item = items[index];
    nextIndex = index + 1;

    var target = layers[1 - front];
    prepare(item, target).then(function (h) {
      if (gen !== generation) { disposeHandle(h); return; }
      failures = 0;
      show(h);
    }, function (err) {
      if (gen !== generation) return;
      console.warn('Skipping', item.title, err && err.message);
      failures++;
      // If everything fails (e.g. server down), slow down instead of spinning.
      timer = setTimeout(advance, failures >= items.length ? 5000 : 0);
    });
  }

  // ---- playlist updates ----------------------------------------------------

  function applySettings() {
    document.body.classList.toggle('fit-cover', setting('fit', 'contain') === 'cover');
  }

  // The server picks this screen's playlist by its name (or IP when unnamed).
  var PLAYLIST_URL = '/api/playlist?screen=' + encodeURIComponent(playerName);

  function itemKey(item) {
    return item.key || String(item.id);
  }

  function hasItem(id) {
    for (var i = 0; i < playlist.items.length; i++) {
      if (playlist.items[i].id === id) return true;
    }
    return false;
  }

  function refresh() {
    return fetch(PLAYLIST_URL, { cache: 'no-store' })
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (data) {
        setOffline(false);
        if (data.version === playlist.version) return;
        var first = playlist.version < 0;
        playlist = data;
        applySettings();
        setPresenting(urlPresent || data.present === true);

        if (first || !current) {
          advance();
          return;
        }
        // Keep the running order (slide decks keep their slide); if what's on
        // screen was removed, disabled or scheduled off, move on now.
        var pos = -1;
        for (var i = 0; i < data.items.length; i++) {
          if (itemKey(data.items[i]) === itemKey(current.item)) { pos = i; break; }
        }
        if (pos < 0) advance();
        else nextIndex = pos + 1;
      })
      .catch(function () { setOffline(true); });
  }

  function connect() {
    var proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    try {
      ws = new WebSocket(proto + '//' + location.host + '/ws');
    } catch (e) {
      setTimeout(connect, 5000);
      return;
    }
    ws.onopen = function () {
      send({ type: 'hello', name: playerName, ua: navigator.userAgent });
      if (current) report(current.item);
    };
    ws.onmessage = function (ev) {
      var msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.type === 'version' && msg.version !== playlist.version) refresh();
      else if (msg.type === 'reload') safeReload();
      else if (msg.type === 'jump' && hasItem(msg.id)) { jumpTo = msg.id; advance(); }
      else if (msg.type === 'step') { lastStepAt = 0; step(msg.step < 0 ? -1 : 1); }
    };
    ws.onclose = function () {
      ws = null;
      setTimeout(connect, 5000);
    };
  }

  // ---- full screen and keeping the screen awake ----------------------------

  function goFullscreen() {
    // A click/OK press also lets a browser that blocked autoplay start the video.
    unlockVideos();
    soundBlocked = false; // a press allows sound from now on
    updateSoundHint(null);
    if (current && current.el.tagName === 'VIDEO') {
      if (wantsSound(current.item)) setMuted(current.el, false);
      if (current.el.paused) {
        var p = current.el.play();
        if (p && p.catch) p.catch(function () { /* still blocked */ });
      }
    }
    var el = document.documentElement;
    var req = el.requestFullscreen || el.webkitRequestFullscreen;
    pressWentFullscreen = false;
    if (req && !(document.fullscreenElement || document.webkitFullscreenElement)) {
      // Only the very first press is used up by this, even if the browser refuses.
      pressWentFullscreen = !fullscreenTried;
      fullscreenTried = true;
      try {
        var p = req.call(el);
        if (p && p.catch) p.catch(function () { /* ignore */ });
      } catch (e) { /* ignore */ }
    }
    hintEl.classList.add('hidden');
  }

  function keepAwake() {
    if (navigator.wakeLock && document.visibilityState === 'visible') {
      navigator.wakeLock.request('screen').catch(function () { /* ignore */ });
    }
  }

  document.addEventListener('click', goFullscreen);
  document.addEventListener('keydown', goFullscreen);
  document.addEventListener('click', onPresenterClick);
  document.addEventListener('keydown', onPresenterKey);
  document.addEventListener('visibilitychange', keepAwake);

  if (document.documentElement.requestFullscreen || document.documentElement.webkitRequestFullscreen) {
    hintEl.classList.remove('hidden');
    setTimeout(function () { hintEl.classList.add('hidden'); }, 15000);
  }

  // ---- debug overlay (?debug=1): shows on the TV what the video is doing -----

  var debugEl = null;
  var debugEvents = [];

  function debugLog(text) {
    if (!debug) return;
    var d = new Date();
    debugEvents.unshift(('0' + d.getMinutes()).slice(-2) + ':' + ('0' + d.getSeconds()).slice(-2) + ' ' + text);
    debugEvents = debugEvents.slice(0, 8);
  }

  function watchVideoEvents(video, item) {
    if (!debug) return;
    ['loadedmetadata', 'canplay', 'playing', 'pause', 'waiting', 'stalled', 'ended', 'error'].forEach(function (ev) {
      video.addEventListener(ev, function () {
        debugLog(item.title + ': ' + ev + (ev === 'error' && video.error ? ' code ' + video.error.code : ''));
      });
    });
  }

  function renderDebug() {
    var lines = ['DEBUG  ' + navigator.userAgent,
      'TV mode: ' + (tvMode ? 'on' : 'off') + '   remembered video method: ' + (storedMethod() || 'none')];
    var v = current && current.el.tagName === 'VIDEO' ? current.el : null;
    if (current) lines.push('Item: ' + current.item.title + ' (' + current.item.kind + ')');
    if (v) {
      lines.push('Video ' + v.videoWidth + 'x' + v.videoHeight + '  time ' + v.currentTime.toFixed(1) + ' / ' +
        (isFinite(v.duration) ? v.duration.toFixed(1) : '?') + ' s  readyState ' + v.readyState +
        '  networkState ' + v.networkState + (v.paused ? '  PAUSED' : '  playing') +
        (v.error ? '  ERROR ' + v.error.code : '') + '  muted ' + v.muted);
      var q = v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality() : null;
      if (q) lines.push('Frames shown ' + q.totalVideoFrames + '  dropped ' + q.droppedVideoFrames);
    }
    lines.push('H.264 support: "' + document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"') + '"');
    lines = lines.concat(debugEvents);
    debugEl.textContent = lines.join('\n');
  }

  videoPool.forEach(function (v) {
    watchVideoEvents(v, { get title() { return v.owner ? v.owner.item.title : '(none)'; } });
  });

  if (debug) {
    debugEl = document.createElement('pre');
    debugEl.style.cssText = 'position:fixed;left:1vw;top:1vh;z-index:9;margin:0;padding:1vh 1vw;max-width:96vw;' +
      'white-space:pre-wrap;background:rgba(0,0,0,.75);color:#7f7;font:1.3vw/1.35 monospace;';
    document.body.appendChild(debugEl);
    setInterval(renderDebug, 500);
  }

  // ---- start ---------------------------------------------------------------

  tickClock();
  setInterval(tickClock, 1000);
  keepAwake();
  connect();
  refresh();
  setInterval(refresh, POLL_MS);
})();
