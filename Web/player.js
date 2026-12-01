(function () {
  'use strict';
  function el(id) { return document.getElementById(id); }
  var state = null, anchor = 0, rows = [], lyricId = null, lyricRetry = 0, lyricLoading = false;
  var artKey = '', lastLine = '', pollTimer, inflight = null, epoch = 0;
  var paired = true, online = false, sending = false, busyPair = false;
  var noticeTimer, loadedLyrics = false;

  function request(method, path, body, done) {
    var xhr = new XMLHttpRequest();
    xhr.open(method, path, true);
    xhr.timeout = path.indexOf('/lyrics/') === 0 ? 9500 : 7000;
    if (method === 'POST') { xhr.setRequestHeader('X-Grain-Request', '1'); }
    xhr.onload = function () {
      var data;
      try { data = JSON.parse(xhr.responseText); } catch (ignore) { data = {}; }
      done(xhr.status, data);
    };
    xhr.onerror = xhr.ontimeout = function () { done(0, {}); };
    xhr.send(body);
    return xhr;
  }
  function message(text, lasting) {
    clearTimeout(noticeTimer);
    el('notice').textContent = text;
    el('notice').hidden = !text;
    if (text && !lasting) { noticeTimer = setTimeout(function () { el('notice').hidden = true; }, 4000); }
  }
  function showPair(visible) {
    paired = !visible;
    el('pair').hidden = !visible;
    el('player').hidden = el('transport').hidden = visible;
  }
  function controls() {
    var enabled = online && state && state.key && !sending;
    el('previous').disabled = el('toggle').disabled = el('next').disabled = !enabled;
    var playing = state && state.playing;
    el('toggleShape').setAttribute('d', playing ? 'M8 6h6v20H8zM19 6h6v20h-6z' : 'M10 6l16 10-16 10z');
    el('toggle').setAttribute('aria-label', playing ? '暂停' : '播放');
  }
  function clock(n) {
    n = Math.floor(n || 0);
    return Math.floor(n / 60) + ':' + ('0' + (n % 60)).slice(-2);
  }
  function line(before, current, after) {
    var value = JSON.stringify([before,current,after]);
    if (value === lastLine) { return; }
    lastLine = value;
    el('before').textContent = before;
    el('current').textContent = current;
    el('after').textContent = after;
    el('current').classList.remove('change');
    void el('current').offsetWidth;
    el('current').classList.add('change');
  }
  function position() {
    if (!state) { return 0; }
    return Math.min(state.duration, state.position + (state.playing && online ? Math.max(0, (performance.now() - anchor) / 1000) : 0));
  }
  function render() {
    if (!state || document.hidden || !paired) { return; }
    var pos = position(), i = -1;
    el('elapsed').textContent = clock(pos);
    el('duration').textContent = clock(state.duration);
    el('progress').style.transform = 'scaleX(' + (state.duration ? pos / state.duration : 0) + ')';
    if (!state.key) { line('', '等待 QQ 音乐播放', ''); return; }
    if (!rows.length) { line('', lyricLoading ? '正在读取歌词' : '暂无同步歌词', ''); return; }
    while (i + 1 < rows.length && rows[i+1][0] <= pos) { i++; }
    line(i > 0 ? rows[i-1][1] : '', i >= 0 ? rows[i][1] : '前奏', i + 1 < rows.length ? rows[i+1][1] : '');
  }
  function updateLyrics(id) {
    if (lyricId !== id) {
      lyricId = id; rows = []; lyricRetry = 0; lyricLoading = false; loadedLyrics = false;
    }
    if (!id || loadedLyrics || lyricLoading || Date.now() < lyricRetry) { return; }
    lyricLoading = true;
    request('GET', '/lyrics/' + encodeURIComponent(id), null, function (status, data) {
      if (lyricId !== id) { return; }
      lyricLoading = false;
      if (status === 200 && Array.isArray(data)) { rows = data; loadedLyrics = true; }
      else { lyricRetry = Date.now() + 15000; }
      render();
    });
  }
  function accept(data) {
    var wasOnline = online;
    state = data; online = true; anchor = performance.now();
    if (!wasOnline) { message(''); }
    showPair(false);
    el('title').textContent = data.title || 'QQ 音乐';
    el('artist').textContent = data.artist;
    el('device').textContent = data.device;
    if (artKey !== data.key) {
      artKey = data.key;
      var key = artKey, img = el('cover');
      img.hidden = true;
      img.removeAttribute('src');
      if (key) {
        var preload = new Image();
        preload.onload = function () { if (artKey === key) { img.src = preload.src; img.hidden = false; } };
        preload.src = '/art/' + encodeURIComponent(key);
      }
    }
    updateLyrics(data.mid);
    controls(); render();
  }
  function poll() {
    clearTimeout(pollTimer);
    if (inflight || document.hidden || !paired) { return; }
    var revision = epoch;
    inflight = request('GET','/api/state',null,function (status, data) {
      if (epoch !== revision) { return; }
      inflight = null;
      if (status === 401) {
        online = false; showPair(true); el('device').textContent = data.device || 'Mac';
        return;
      }
      if (status === 200 && typeof data.position === 'number') { accept(data); }
      else {
        if (state) { state.position = position(); }
        online = false; controls();
        message(status === 503 ? 'Mac 暂时无法读取播放状态' : '与 Mac 的连接已断开，正在重连', true);
      }
      pollTimer = setTimeout(poll, online ? 1000 : 2500);
    });
  }
  function refresh() {
    epoch++;
    if (inflight) { inflight.abort(); inflight = null; }
    poll();
  }
  function command(action) {
    if (!online || !state || !state.key || sending) { return; }
    sending = true; controls();
    request('POST','/api/control/' + action,null,function (status, data) {
      sending = false;
      if (status !== 200) { message(data.error || '未收到操作确认'); }
      controls(); refresh();
    });
  }
  el('previous').onclick = function () { command('previous'); };
  el('next').onclick = function () { command('next'); };
  el('toggle').onclick = function () { command(state && state.playing ? 'pause' : 'play'); };
  el('pairForm').onsubmit = function (event) {
    event.preventDefault();
    if (busyPair) { return; }
    busyPair = true; el('pairButton').disabled = true;
    request('POST','/api/pair',el('pin').value,function (status,data) {
      busyPair = false; el('pairButton').disabled = false;
      if (status === 200) { el('pin').value = ''; showPair(false); message(''); refresh(); }
      else { message(data.error || '连接失败，请重试'); }
    });
  };
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) { clearTimeout(pollTimer); return; }
    refresh();
  });
  window.addEventListener('pageshow', refresh);
  window.addEventListener('online', refresh);
  setInterval(render, 200);
  poll();
}());
