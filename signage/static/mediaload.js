/*
 * Three ways to give a <video> its file (plain ES2017 for TV browsers):
 *   src  - the normal way: the browser streams the URL itself
 *   blob - download the whole file with fetch(), play it from memory
 *   mse  - download with fetch() and feed it through Media Source Extensions,
 *          like YouTube does. Needs a fragmented MP4.
 * Samsung Tizen browsers decode no frames for "src", but play through MSE.
 */
(function () {
  'use strict';

  var CHUNK = 2 * 1024 * 1024;

  function hex(n) { return ('0' + n.toString(16)).slice(-2); }

  function indexOf(bytes, text, from) {
    var codes = text.split('').map(function (c) { return c.charCodeAt(0); });
    outer:
    for (var i = from || 0; i < bytes.length - codes.length; i++) {
      for (var j = 0; j < codes.length; j++) {
        if (bytes[i + j] !== codes[j]) continue outer;
      }
      return i;
    }
    return -1;
  }

  // Builds the MIME type with codec string MSE needs, read from the file header.
  function mseMime(buf) {
    var head = new Uint8Array(buf, 0, Math.min(buf.byteLength, 65536));
    var avcc = indexOf(head, 'avcC');
    var codecs = avcc >= 0
      ? 'avc1.' + hex(head[avcc + 5]) + hex(head[avcc + 6]) + hex(head[avcc + 7])
      : 'avc1.640028';
    if (indexOf(head, 'mp4a') >= 0) codecs += ',mp4a.40.2';
    return 'video/mp4; codecs="' + codecs + '"';
  }

  function isFragmented(buf) {
    var head = new Uint8Array(buf, 0, Math.min(buf.byteLength, 65536));
    return indexOf(head, 'mvex') >= 0;
  }

  function release(video) {
    if (video._objectUrl) {
      try { URL.revokeObjectURL(video._objectUrl); } catch (e) { /* ignore */ }
      video._objectUrl = null;
    }
    video._loadToken = {};
  }

  function feedMse(video, buf, token, onProblem) {
    var mime = mseMime(buf);
    if (!window.MediaSource || !MediaSource.isTypeSupported(mime)) {
      throw new Error('Media Source not supported for ' + mime);
    }
    if (!isFragmented(buf)) {
      throw new Error('Not a fragmented MP4: use Convert on the video in the admin page');
    }
    var ms = new MediaSource();
    video._objectUrl = URL.createObjectURL(ms);
    video.src = video._objectUrl;
    ms.addEventListener('sourceopen', function () {
      if (video._loadToken !== token) return;
      var sb = ms.addSourceBuffer(mime);
      var pos = 0;
      function next() {
        if (video._loadToken !== token || ms.readyState !== 'open') return;
        if (pos >= buf.byteLength) {
          try { ms.endOfStream(); } catch (e) { /* ignore */ }
          return;
        }
        try {
          sb.appendBuffer(buf.slice(pos, pos + CHUNK));
          pos += CHUNK;
        } catch (e) {
          if (e.name === 'QuotaExceededError') {
            // Buffer full (long video): drop what has been played, then go on.
            var played = video.currentTime - 10;
            if (played > 5 && !sb.updating) {
              try { sb.remove(0, played); return; } catch (e2) { /* fall through */ }
            }
            setTimeout(next, 1000);
            return;
          }
          if (onProblem) onProblem('Media Source error: ' + e.message);
        }
      }
      sb.addEventListener('updateend', next);
      next();
    });
  }

  /* Loads url into video with the given method. Resolves once the video has a
     source (it may still be buffering). Rejects if the method cannot be used. */
  function loadInto(video, url, method, onProblem) {
    release(video);
    var token = video._loadToken;
    if (method === 'src') {
      video.src = url;
      video.load();
      return Promise.resolve();
    }
    return fetch(url).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.arrayBuffer();
    }).then(function (buf) {
      if (video._loadToken !== token) return;
      if (method === 'blob') {
        video._objectUrl = URL.createObjectURL(new Blob([buf], { type: 'video/mp4' }));
        video.src = video._objectUrl;
        video.load();
      } else {
        feedMse(video, buf, token, onProblem);
      }
    });
  }

  window.SignageMedia = { loadInto: loadInto, release: release, mseMime: mseMime };
})();
