(function () {
  'use strict';
  function el(id) { return document.getElementById(id); }
  var lyricLeadSeconds = 0.9;
  var state = null, anchor = 0, rows = [], lyricId = null, lyricRetry = 0, lyricLoading = false;
  var artKey = '', shownArt = '', loadingArt = null, artRetry = 0, clearArtTimer;
  var lastLine = '', pollTimer, inflight = null, epoch = 0;
  var paired = true, online = false, sending = false, busyPair = false;
  var noticeTimer, loadedLyrics = false;
  var slider = el('seek'), drag = null, pendingSeek = null;
  var reading = el('reading'), lyricTime = el('lyricTime'), lyricPlay = el('lyricPlay'), lyricList = el('lyricList');
  var lyricPreview = el('lyricPreview'), lyricBrowse = null, lyricBrowseTimer;
  var volumeButton = el('volumeButton'), volumePanel = el('volumePanel'), volumeRange = el('volumeRange');
  var volumeRevision = 0, volumeTouch = null, confirmedVolume = null, volumeWriting = false;
  var volumeReading = false, volumeMouseDown = false, nextVolumeRead = 0;
  var queueButton = el('queueButton'), queuePanel = el('queuePanel'), queueTracks = el('queueTracks');
  var queueGeneration = 0, queueLoading = false, queueRevision = '', queueCurrent = -1, nextQueueRead = 0;
  var modeLabels = {order:'顺序播放', repeat:'列表循环', single:'单曲循环', shuffle:'随机播放', heart:'心动模式'};
  var modeRevision = 0, modeWriting = false, modeReading = false, nextModeRead = 0, shownMode = '';
  var awake = null, awakeTried = false, pageActive = true;
  var awakeOption = el('keepAwake');
  var clockOption = el('showClock'), localTime = el('localTime'), clockTimer;
  try { awakeOption.checked = localStorage.getItem('lyricphase.keepAwake') !== 'off'; } catch (ignore) {}
  try { clockOption.checked = localStorage.getItem('lyricphase.showClock') === 'on'; } catch (ignore) {}

  function updateClock() {
    clearTimeout(clockTimer);
    localTime.hidden = !clockOption.checked || el('settingsButton').hidden || !pageActive || document.hidden;
    if (localTime.hidden) { return; }
    var now = new Date();
    localTime.textContent = ('0' + now.getHours()).slice(-2) + ':' + ('0' + now.getMinutes()).slice(-2);
    clockTimer = setTimeout(updateClock, 60000 - now.getSeconds() * 1000 - now.getMilliseconds());
  }
  clockOption.onchange = function () {
    try { localStorage.setItem('lyricphase.showClock', this.checked ? 'on' : 'off'); } catch (ignore) {}
    updateClock();
  };

  function awakeStatus(text) {
    el('awakeStatus').textContent = text || (awakeOption.checked ? '轻点歌词页即可启用常亮。' : '使用 iPad 的自动锁定时间。');
  }
  awakeStatus();

  function stopAwake() {
    var session = awake;
    if (!session) { return; }
    awake = null;
    clearTimeout(session.timer);
    if (session.lock) { session.lock.release().catch(function () {}); }
    if (session.video) {
      var video = session.video;
      video.onplaying = video.onpause = video.onerror = video.ontimeupdate = video.onended = null;
      video.pause();
      video.removeAttribute('src');
      video.load();
      el('awakeLight').removeChild(video);
    }
    awakeStatus();
  }

  function startAwake() {
    if (awake || !awakeOption.checked || document.hidden || !pageActive || el('settingsButton').hidden) { return; }
    awakeTried = true;
    var session = {};
    awake = session;
    awakeStatus('正在开启…');
    function started() {
      if (awake !== session) { return; }
      clearTimeout(session.timer);
      awakeStatus('当前已常亮，离开歌词页后恢复自动锁定。');
    }
    function failed() {
      if (awake !== session) { return; }
      stopAwake();
    }
    session.timer = setTimeout(failed, 12000);
    if (navigator.wakeLock && navigator.wakeLock.request) {
      navigator.wakeLock.request('screen').then(function (lock) {
        if (awake !== session) { lock.release().catch(function () {}); return; }
        session.lock = lock;
        lock.addEventListener('release', function () {
          if (awake === session) { session.lock = null; stopAwake(); }
        });
        started();
      }, failed);
      return;
    }
    // 视频放在始终可见的标志内，关闭设置弹窗时也能继续内联播放。
    var video = session.video = document.createElement('video');
    video.setAttribute('playsinline', '');
    video.setAttribute('webkit-playsinline', '');
    video.muted = true;
    video.src = '/awake.mp4';
    video.onplaying = started;
    video.onerror = video.onpause = video.onended = failed;
    video.ontimeupdate = function () {
      if (video.currentTime >= 6) { video.currentTime = 0; }
    };
    el('awakeLight').appendChild(video);
    try {
      var attempt = video.play();
      if (attempt && attempt.catch) { attempt.catch(failed); }
    } catch (error) { failed(); }
  }

  function closeSettings() {
    if (el('settings').hidden) { return; }
    el('settings').hidden = true;
    el('settingsButton').setAttribute('aria-expanded', 'false');
    if (!el('settingsButton').hidden) { el('settingsButton').focus(); }
  }
  el('settingsButton').onclick = function () {
    el('settings').hidden = false;
    this.setAttribute('aria-expanded', 'true');
    el('closeSettings').focus();
  };
  el('closeSettings').onclick = closeSettings;
  el('settings').onclick = function (event) { if (event.target === this) { closeSettings(); } };
  el('settings').onkeydown = function (event) {
    if (event.keyCode === 27) { closeSettings(); }
    var close = el('closeSettings');
    if (event.keyCode === 9 && ((event.shiftKey && document.activeElement === close) ||
        (!event.shiftKey && document.activeElement === clockOption))) {
      event.preventDefault();
      (event.shiftKey ? clockOption : close).focus();
    }
  };
  awakeOption.onchange = function () {
    try { localStorage.setItem('lyricphase.keepAwake', this.checked ? 'on' : 'off'); } catch (ignore) {}
    if (this.checked) { startAwake(); } else { stopAwake(); awakeStatus(); }
  };
  document.addEventListener('touchend', startAwake, false);
  document.addEventListener('click', startAwake, false);

  function request(method, path, body, done, timeout) {
    var xhr = new XMLHttpRequest();
    xhr.open(method, path, true);
    xhr.timeout = timeout || (path.indexOf('/lyrics/') === 0 ? 9500 : 7000);
    if (method === 'POST') { xhr.setRequestHeader('X-Grain-Request', '1'); }
    if (state && state.target && /^\/api\/(control\/|volume$|mode$|queue[?])/.test(path)) {
      xhr.setRequestHeader('X-LyricPhase-Target', state.target);
    }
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
    if (el('settingsButton').hidden !== visible) {
      el('settingsButton').hidden = visible;
      updateClock();
    }
    if (visible) { stopAwake(); closeSettings(); awakeTried = false; }
    else if (!awakeTried) { startAwake(); }
    el('pair').hidden = !visible;
    el('player').hidden = el('transport').hidden = visible;
  }
  function controls() {
    var enabled = online && state && state.key && !sending;
    var selected = online && paired && state && state.player;
    volumeButton.disabled = !selected || volumeWriting;
    queueButton.disabled = !selected;
    el('modeButton').disabled = !selected || modeWriting;
    if ((!online || !paired) && !volumePanel.hidden) { closeVolume(); }
    if (queueButton.disabled && !queuePanel.hidden) { closeQueue(); }
    slider.disabled = !(enabled && paired && state.canSeek && state.duration >= 1);
    if (drag && (slider.disabled || drag.key !== state.key)) { clearDrag(); }
    var canBrowse = canBrowseLyrics();
    reading.classList.toggle('seekable', canBrowse);
    if (lyricBrowse && (!canBrowse || lyricBrowse.key !== state.key)) { clearLyricBrowse(); }
    el('previous').disabled = el('toggle').disabled = el('next').disabled = !enabled;
    var playing = state && state.playing;
    el('playShape').setAttribute('display', playing ? 'none' : 'inline');
    el('pauseShape').setAttribute('display', playing ? 'inline' : 'none');
    el('toggle').setAttribute('aria-label', playing ? '暂停' : '播放');
  }
  function showMode(mode) {
    shownMode = mode;
    var order = mode === 'order' && state.platform === 'netease';
    el('modeOrder').setAttribute('display', order ? 'inline' : 'none');
    el('modeLoop').setAttribute('display', !order && mode !== 'shuffle' && mode !== 'heart' ? 'inline' : 'none');
    el('modeShuffle').setAttribute('display', mode === 'shuffle' ? 'inline' : 'none');
    el('modeSingle').setAttribute('display', mode === 'single' ? 'inline' : 'none');
    el('modeHeart').setAttribute('display', mode === 'heart' ? 'inline' : 'none');
    var label = mode ? modeLabels[mode] + '，轻点切换播放模式' : '切换播放模式';
    el('modeButton').setAttribute('aria-label', label);
    el('modeButton').title = label;
  }
  function syncMode(advance) {
    var revision = ++modeRevision;
    modeWriting = advance;
    modeReading = !advance;
    controls();
    request(advance ? 'POST' : 'GET', advance ? '/api/control/mode' : '/api/mode', null, function (status, data) {
      if (revision !== modeRevision) { return; }
      modeWriting = false;
      modeReading = false;
      controls();
      if (status !== 200 || !modeLabels[data.mode]) {
        nextModeRead = Date.now() + 5000;
        if (advance) { message(data.error || '无法确认播放模式'); refresh(); }
        return;
      }
      nextModeRead = 0;
      if (advance) { message(modeLabels[data.mode]); }
      if (shownMode !== data.mode) { showMode(data.mode); }
    });
  }
  el('modeButton').onclick = function () { if (!modeWriting) { syncMode(true); } };
  function showVolume(value) {
    volumeRange.value = value;
    volumeRange.setAttribute('aria-valuetext', value + '%');
    el('volumeFill').style.height = value + '%';
    el('volumeValue').textContent = value + '%';
  }
  function closeVolume() {
    volumeRevision++;
    volumeTouch = null;
    volumeMouseDown = false;
    volumeReading = false;
    volumeWriting = false;
    volumePanel.hidden = true;
    volumeButton.setAttribute('aria-expanded', 'false');
  }
  function syncVolume(value) {
    var writing = typeof value === 'number';
    if (writing && value === confirmedVolume) { return; }
    var revision = ++volumeRevision;
    volumeRange.disabled = writing || confirmedVolume === null;
    volumeWriting = writing;
    volumeReading = !writing;
    controls();
    request(writing ? 'POST' : 'GET', writing ? '/api/control/volume' : '/api/volume',
      writing ? String(value) : null, function (status, data) {
        if (revision !== volumeRevision) { return; }
        volumeWriting = volumeReading = false;
        nextVolumeRead = Date.now() + 900;
        controls();
        if (status !== 200 || typeof data.volume !== 'number') {
          if (writing || confirmedVolume === null) {
            closeVolume(); message(data.error || '无法确认播放器音量'); refresh();
          }
          return;
        }
        if (writing || (volumeTouch === null && !volumeMouseDown)) {
          confirmedVolume = data.volume;
          showVolume(confirmedVolume);
        }
        volumeRange.disabled = false;
      }, writing ? 10000 : undefined);
  }
  volumeButton.onclick = function () {
    if (!volumePanel.hidden) { closeVolume(); return; }
    closeQueue();
    volumePanel.hidden = false;
    volumeButton.setAttribute('aria-expanded', 'true');
    confirmedVolume = null;
    el('volumeValue').textContent = '…';
    el('volumeFill').style.height = '0%';
    syncVolume();
  };
  function volumeStop(value) {
    if (state.platform === 'netease') { return Math.round(value); }
    var offset = (value - confirmedVolume) / 10;
    var lower = Math.max(0, confirmedVolume + Math.floor(offset) * 10);
    var upper = Math.min(100, confirmedVolume + Math.ceil(offset) * 10);
    return value - lower < upper - value ? lower : upper;
  }
  volumeRange.onmousedown = function () { volumeMouseDown = true; };
  window.addEventListener('mouseup', function () { volumeMouseDown = false; });
  volumeRange.oninput = function () { showVolume(volumeStop(Number(this.value))); };
  volumeRange.onchange = function () { syncVolume(volumeStop(Number(this.value))); };
  volumeRange.onkeydown = function (event) {
    if (event.keyCode < 37 || event.keyCode > 40 || this.disabled) { return; }
    event.preventDefault();
    var step = state.platform === 'netease' ? 5 : 10;
    var value = Math.max(0, Math.min(100, confirmedVolume + (event.keyCode === 38 || event.keyCode === 39 ? step : -step)));
    showVolume(value); syncVolume(value);
  };
  function touchVolume(touch) {
    var rail = el('volumeFill').parentNode.getBoundingClientRect();
    showVolume(volumeStop(100 * Math.max(0, Math.min(1, (rail.bottom - touch.clientY) / rail.height))));
  }
  // 老 Safari 的 range 横向旋转后，使用屏幕纵坐标处理手指拖动。
  volumeRange.addEventListener('touchstart', function (event) {
    if (volumeRange.disabled || volumeTouch !== null) { return; }
    var touch = event.changedTouches[0];
    event.preventDefault(); volumeTouch = touch.identifier; touchVolume(touch);
  }, false);
  function volumeGesture(event) {
    for (var i = 0; i < event.changedTouches.length; i++) {
      var touch = event.changedTouches[i];
      if (touch.identifier !== volumeTouch) { continue; }
      event.preventDefault();
      if (event.type === 'touchcancel') { volumeTouch = null; showVolume(confirmedVolume); return; }
      touchVolume(touch);
      if (event.type === 'touchend') { volumeTouch = null; syncVolume(Number(volumeRange.value)); }
      return;
    }
  }
  volumeRange.addEventListener('touchmove', volumeGesture, false);
  volumeRange.addEventListener('touchend', volumeGesture, false);
  volumeRange.addEventListener('touchcancel', volumeGesture, false);
  function dismissVolume(event) {
    if (!volumePanel.hidden && !el('volumeControl').contains(event.target)) { closeVolume(); }
  }
  document.addEventListener('touchstart', dismissVolume, false);
  document.addEventListener('click', dismissVolume, false);
  document.addEventListener('keydown', function (event) {
    if (event.keyCode !== 27) { return; }
    if (!queuePanel.hidden) { closeQueue(true); }
    if (!volumePanel.hidden) { closeVolume(); volumeButton.focus(); }
  });
  function queueStatus(text) {
    el('queueStatus').textContent = text;
    el('queueStatus').hidden = !text;
  }
  function closeQueue(focus) {
    if (queuePanel.hidden) { return; }
    queueGeneration++;
    queueLoading = false;
    queuePanel.hidden = true;
    queueButton.setAttribute('aria-expanded', 'false');
    if (focus && !queueButton.disabled) { queueButton.focus(); }
  }
  function queueRow(index) {
    var row = queueTracks.children[index];
    return row && row.firstChild;
  }
  function markQueueCurrent(index, reveal) {
    var previous = queueRow(queueCurrent);
    if (previous) { previous.removeAttribute('aria-current'); }
    queueCurrent = index;
    var row = queueRow(index);
    if (row) {
      row.classList.remove('busy');
      row.setAttribute('aria-current', 'true');
      if (reveal) { queueTracks.scrollTop = row.parentNode.offsetTop - (queueTracks.clientHeight - row.offsetHeight) / 2; }
    }
  }
  function renderQueue(tracks) {
    var list = document.createDocumentFragment();
    tracks.forEach(function (track, index) {
      var item = document.createElement('li'), button = document.createElement('button');
      var order = document.createElement('span'), text = document.createElement('span');
      var title = document.createElement('strong'), artist = document.createElement('small'), length = document.createElement('span');
      button.type = 'button'; button.className = 'queueTrack'; button.disabled = !track;
      button.onclick = function () { playQueueTrack(index, button); };
      order.className = 'queueOrder'; order.textContent = index + 1; order.setAttribute('aria-hidden', 'true');
      text.className = 'queueText'; title.textContent = track ? track.title : '曲目信息不可用';
      artist.textContent = track ? track.artist : '';
      length.className = 'queueLength'; length.textContent = track && track.duration > 0 ? clock(track.duration) : '';
      text.appendChild(title); text.appendChild(artist);
      button.appendChild(order); button.appendChild(text); button.appendChild(length);
      item.appendChild(button); list.appendChild(item);
    });
    queueTracks.textContent = '';
    queueTracks.appendChild(list);
    queueCurrent = -1;
    el('queueCount').textContent = tracks.length + ' 首';
  }
  function syncQueue() {
    if (queuePanel.hidden || queueLoading || sending || queueButton.disabled) { return; }
    var generation = queueGeneration, revision = queueRevision;
    queueLoading = true;
    request('GET', '/api/queue?revision=' + encodeURIComponent(revision), null, function (status, data) {
      if (generation !== queueGeneration) { return; }
      queueLoading = false;
      nextQueueRead = Date.now() + 3000;
      if (status !== 200 || typeof data.revision !== 'string' || typeof data.current !== 'number') {
        queueStatus(data.error || '无法读取播放列表'); return;
      }
      queueRevision = data.revision;
      var changed = Array.isArray(data.tracks);
      if (changed) { renderQueue(data.tracks); }
      // 曲目位置以最新的播放状态为准，队列读取可能比播放状态更早发出。
      var queuePosition = state && state.queue;
      var current = queuePosition && queuePosition.revision === queueRevision ? queuePosition.current : data.current;
      if (changed || queueCurrent !== current) { markQueueCurrent(current, changed); }
      queueStatus(queueTracks.children.length ? '' : '播放列表为空');
    });
  }
  function playQueueTrack(index, button) {
    if (sending || !queueRevision || queueButton.disabled) { return; }
    var generation = ++queueGeneration, target = state.target;
    queueLoading = false;
    sending = true;
    button.classList.add('busy');
    controls();
    request('POST', '/api/control/queue', JSON.stringify({revision: queueRevision, index: index}), function (status, data) {
      button.classList.remove('busy');
      if (state.target !== target) { return; }
      sending = false;
      if (status !== 200) { message(data.error || '播放器未确认点歌'); }
      if (generation === queueGeneration && status === 200 && index !== queueCurrent) { markQueueCurrent(index, true); }
      nextQueueRead = 0;
      controls(); render(); refresh();
    }, 14000);
  }
  queueButton.onclick = function () {
    if (!queuePanel.hidden) { closeQueue(); return; }
    closeVolume();
    clearLyricBrowse(); render();
    queueRevision = ''; queueTracks.textContent = ''; queueCurrent = -1; nextQueueRead = 0;
    el('queueCount').textContent = '';
    queueStatus('正在读取播放列表');
    queuePanel.hidden = false;
    queueButton.setAttribute('aria-expanded', 'true');
    syncQueue();
  };
  el('closeQueue').onclick = function () { closeQueue(true); };
  function dismissQueue(event) {
    if (!queuePanel.hidden && !queuePanel.contains(event.target) && !queueButton.contains(event.target)) { closeQueue(); }
  }
  document.addEventListener('touchstart', dismissQueue, false);
  document.addEventListener('click', dismissQueue, false);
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
  function renderProgress(display) {
    var fraction = state.duration ? Math.min(1, display / state.duration) : 0;
    el('elapsed').textContent = clock(display);
    el('duration').textContent = clock(state.duration);
    el('progress').style.transform = 'scaleX(' + fraction + ')';
    el('thumb').style.left = (fraction * 100) + '%';
    slider.max = Math.floor(state.duration);
    slider.value = Math.floor(display);
    slider.setAttribute('aria-valuetext', clock(display) + ' / ' + clock(state.duration));
    if (drag) { el('preview').textContent = clock(display); }
  }
  function lyricIndex(pos) {
    var i = -1;
    while (i + 1 < rows.length && rows[i + 1].displayAt <= pos) { i++; }
    return i;
  }
  function render() {
    if (!state || document.hidden || !paired) { return; }
    var pos = position();
    var preview = drag || pendingSeek;
    renderProgress(preview && preview.key === state.key ? preview.seconds : pos);
    if (lyricBrowse && lyricBrowse.centers) { return; }
    if (!state.key) { line('', state.player ? '等待' + state.player + '播放' : '等待 Mac 打开播放器', ''); return; }
    if (!rows.length) { line('', lyricLoading ? '正在读取歌词' : '暂无同步歌词', ''); return; }
    var i = lyricIndex(pos);
    line(i > 0 ? rows[i - 1].text : '', i >= 0 ? rows[i].text : '前奏', i + 1 < rows.length ? rows[i + 1].text : '');
  }
  function updateLyrics(id) {
    if (lyricId !== id) {
      lyricId = id; rows = []; lyricRetry = 0; lyricLoading = false; loadedLyrics = false;
    }
    if (!id || loadedLyrics || lyricLoading || Date.now() < lyricRetry) { return; }
    lyricLoading = true;
    var target = state.target;
    request('GET', '/lyrics/' + id, null, function (status, data) {
      if (state.target !== target || lyricId !== id) { return; }
      lyricLoading = false;
      if (status === 200 && Array.isArray(data)) {
        // 只调整歌词的显示时刻。密集短句最多提前半个句间距，同一时间戳一起切换。
        var previousStart = 0, displayAt = 0;
        rows = data.map(function (row) {
          var start = row[0];
          if (start !== previousStart) {
            displayAt = start - Math.min(lyricLeadSeconds, (start - previousStart) / 2);
            previousStart = start;
          }
          return {start: start, displayAt: displayAt, text: row[1]};
        });
        loadedLyrics = true;
      }
      else { lyricRetry = Date.now() + 15000; }
      controls();
      render();
    });
  }
  function canBrowseLyrics() {
    return !slider.disabled && rows.length > 0 && rows[0].start <= state.duration;
  }
  function clearLyricBrowse() {
    if (!lyricBrowse) { return; }
    clearTimeout(lyricBrowseTimer);
    lyricBrowse = null;
    lyricPreview.hidden = true;
    reading.classList.remove('browsing');
  }
  function openLyricPreview() {
    var list = document.createDocumentFragment();
    for (var i = 0; i < rows.length && rows[i].start <= state.duration; i++) {
      var choice = document.createElement('div');
      choice.className = 'line lyricChoice';
      choice.textContent = rows[i].text;
      list.appendChild(choice);
    }
    lyricList.textContent = '';
    lyricList.appendChild(list);
    lyricPreview.hidden = false;
    reading.classList.add('browsing');
    var centers = lyricBrowse.centers = [];
    for (var j = 0; j < lyricList.children.length; j++) {
      var row = lyricList.children[j];
      centers.push(row.offsetTop + row.offsetHeight / 2);
    }
    lyricBrowse.middle = lyricList.parentNode.clientHeight / 2;
    lyricBrowse.offset = centers[Math.max(0, Math.min(centers.length - 1, lyricIndex(position())))];
  }
  function centerLyric(offset) {
    var centers = lyricBrowse.centers;
    offset = Math.max(centers[0], Math.min(centers[centers.length - 1], offset));
    var oldIndex = lyricBrowse.index, i = Math.max(0, oldIndex);
    while (i > 0 && offset < (centers[i - 1] + centers[i]) / 2) { i--; }
    while (i + 1 < centers.length && offset > (centers[i] + centers[i + 1]) / 2) { i++; }
    if (i !== oldIndex) {
      if (oldIndex >= 0) { lyricList.children[oldIndex].classList.remove('selected'); }
      lyricList.children[i].classList.add('selected');
      lyricBrowse.index = i;
      lyricTime.textContent = clock(rows[i].start);
      lyricPlay.setAttribute('aria-label', '从 ' + lyricTime.textContent + ' 播放');
    }
    lyricBrowse.offset = offset;
    lyricList.style.transform = 'translateY(' + (lyricBrowse.middle - offset) + 'px)';
  }
  function beginLyricDrag(event, y, id) {
    if (!canBrowseLyrics() || lyricPlay.contains(event.target) || (lyricBrowse && lyricBrowse.id !== null)) { return; }
    // iOS 10 Safari 通过取消触摸事件来阻止页面跟着手指滚动。
    event.preventDefault();
    clearTimeout(lyricBrowseTimer);
    if (!lyricBrowse) { lyricBrowse = {key: state.key, index: -1}; }
    lyricBrowse.y = y;
    lyricBrowse.id = id;
  }
  function moveLyricDrag(y) {
    var delta = lyricBrowse.y - y;
    if (!lyricBrowse.centers) {
      if (Math.abs(delta) < 8) { return; }
      openLyricPreview();
    }
    lyricBrowse.y = y;
    centerLyric(lyricBrowse.offset + delta);
  }
  function endLyricDrag(y) {
    moveLyricDrag(y);
    if (!lyricBrowse.centers) { clearLyricBrowse(); return; }
    lyricBrowse.id = null;
    lyricBrowseTimer = setTimeout(function () { clearLyricBrowse(); render(); }, 3000);
  }
  function updateCover(key) {
    if (artKey !== key) {
      clearTimeout(clearArtTimer);
      artKey = key; loadingArt = null; artRetry = 0;
      if (!key) {
        // QQ 音乐重新发布播放信息时，短暂的空状态无需清空已显示的图片。
        clearArtTimer = setTimeout(function () { el('cover').hidden = true; }, 1600);
      }
    }
    if (!key) { return; }
    if (shownArt === key) { el('cover').hidden = false; return; }
    if (loadingArt || Date.now() < artRetry) { return; }
    var image = new Image();
    loadingArt = image;
    image.alt = '';
    image.onload = function () {
      if (loadingArt !== image) { return; }
      var old = el('cover');
      image.id = 'cover';
      old.parentNode.replaceChild(image, old);
      shownArt = key; loadingArt = null;
    };
    image.onerror = function () {
      if (loadingArt !== image) { return; }
      el('cover').hidden = true;
      loadingArt = null; artRetry = Date.now() + 10000;
    };
    image.src = '/art/' + encodeURIComponent(key);
  }
  function accept(data) {
    var wasOnline = online, changedTrack = state && state.key !== data.key;
    var changedTarget = !state || state.target !== data.target;
    state = data; online = true; anchor = performance.now();
    if (changedTarget) {
      closeQueue(); closeVolume(); clearDrag(); clearLyricBrowse();
      queueRevision = ''; confirmedVolume = null;
      modeRevision++; modeWriting = modeReading = false; nextModeRead = 0;
      sending = false; pendingSeek = null;
      lyricId = null; rows = []; loadedLyrics = lyricLoading = false;
      clearTimeout(clearArtTimer); el('cover').hidden = true;
      artKey = ''; loadingArt = null;
      showMode('');
      document.title = 'LyricPhase' + (data.player ? ' · ' + data.player : '');
      var volumeLabel = (data.player || '播放器') + '音量';
      volumeButton.setAttribute('aria-label', volumeLabel);
      volumeRange.setAttribute('aria-label', volumeLabel);
      volumePanel.setAttribute('aria-label', volumeLabel);
    }
    if (!wasOnline) { message(''); }
    showPair(false);
    if (data.player && !modeWriting && !modeReading && (!wasOnline || Date.now() >= nextModeRead)) { syncMode(false); }
    var queuePosition = data.queue;
    if (!queuePanel.hidden && queuePosition && queuePosition.revision === queueRevision && queuePosition.current !== queueCurrent) {
      var row = queueRow(queuePosition.current);
      markQueueCurrent(queuePosition.current, row && row.classList.contains('busy'));
    }
    if (!volumePanel.hidden && !volumeWriting && !volumeReading && volumeTouch === null && !volumeMouseDown &&
        Date.now() >= nextVolumeRead) { syncVolume(); }
    el('title').textContent = data.title || data.player || 'LyricPhase';
    el('artist').textContent = [data.artist, data.album].filter(Boolean).join(' · ');
    el('device').textContent = data.device;
    updateCover(data.key);
    updateLyrics(data.mid ? data.platform + '/' + encodeURIComponent(data.mid) : null);
    controls(); render();
    if (changedTrack || Date.now() >= nextQueueRead) { syncQueue(); }
  }
  function poll() {
    clearTimeout(pollTimer);
    if (inflight || document.hidden || !paired) { return; }
    var revision = epoch;
    inflight = request('GET',queuePanel.hidden ? '/api/state' : '/api/state?queue=1',null,function (status, data) {
      if (epoch !== revision) { return; }
      inflight = null;
      if (status === 401) {
        online = false; showPair(true); controls(); el('device').textContent = data.device || 'Mac';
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
  function command(action, seek) {
    if (!online || !state || !state.key || sending) { return; }
    sending = true; controls();
    pendingSeek = seek || null;
    var target = state.target;
    var body = seek ? JSON.stringify({key: seek.key, position: seek.seconds, play: seek.play}) : null;
    request('POST','/api/control/' + action,body,function (status, data) {
      if (!state || state.target !== target) { return; }
      sending = false;
      pendingSeek = null;
      if (status === 200 && seek && state.key === seek.key) {
        state.position = seek.seconds; anchor = performance.now();
        if (seek.play) { state.playing = true; }
      }
      if (status !== 200) { message(data.error || '未收到操作确认'); }
      controls(); render(); refresh();
    }, seek && seek.play ? 18000 : 10000);
  }
  function clearDrag() {
    drag = null;
    el('preview').hidden = true;
    slider.parentNode.classList.remove('active');
  }
  function moveDrag(x) {
    var rail = drag.rail;
    if (!rail.width) { return; }
    var fraction = Math.max(0, Math.min(1, (x - rail.left) / rail.width));
    drag.seconds = Math.round(fraction * Math.floor(state.duration));
    renderProgress(drag.seconds);
  }
  function beginDrag(event, x, id) {
    if (slider.disabled || drag) { return; }
    event.preventDefault();
    drag = {key: state.key, id: id, seconds: 0, rail: el('progress').parentNode.getBoundingClientRect()};
    slider.parentNode.classList.add('active');
    el('preview').hidden = false;
    moveDrag(x);
  }
  function endDrag(x) {
    moveDrag(x);
    var target = drag;
    clearDrag();
    command('seek', target);
  }
  // iOS 10 Safari 使用 Touch Events，按触点编号跟踪，避免第二根手指触发提交。
  function activeTouch(event, id) {
    for (var i = 0; i < event.changedTouches.length; i++) {
      if (event.changedTouches[i].identifier === id) { return event.changedTouches[i]; }
    }
  }
  slider.addEventListener('touchstart', function (event) {
    var touch = event.changedTouches[0];
    beginDrag(event, touch.clientX, touch.identifier);
  }, false);
  slider.addEventListener('touchmove', function (event) {
    var touch = drag && activeTouch(event, drag.id);
    if (touch) { event.preventDefault(); moveDrag(touch.clientX); }
  }, false);
  slider.addEventListener('touchend', function (event) {
    var touch = drag && activeTouch(event, drag.id);
    if (touch) { event.preventDefault(); endDrag(touch.clientX); }
  }, false);
  slider.addEventListener('touchcancel', function (event) {
    if (drag && activeTouch(event, drag.id)) { clearDrag(); render(); }
  }, false);
  reading.addEventListener('touchstart', function (event) {
    if (event.touches.length !== 1) { return; }
    var touch = event.changedTouches[0];
    beginLyricDrag(event, touch.clientY, touch.identifier);
  }, false);
  reading.addEventListener('touchmove', function (event) {
    var touch = lyricBrowse && activeTouch(event, lyricBrowse.id);
    if (touch) { event.preventDefault(); moveLyricDrag(touch.clientY); }
  }, false);
  reading.addEventListener('touchend', function (event) {
    var touch = lyricBrowse && activeTouch(event, lyricBrowse.id);
    if (touch) { endLyricDrag(touch.clientY); }
  }, false);
  reading.addEventListener('touchcancel', function (event) {
    if (lyricBrowse && activeTouch(event, lyricBrowse.id)) { clearLyricBrowse(); render(); }
  }, false);
  reading.onmousedown = function (event) {
    if (!event.button) { beginLyricDrag(event, event.clientY, 'mouse'); }
  };
  slider.onmousedown = function (event) {
    if (!event.button) { beginDrag(event, event.clientX, 'mouse'); }
  };
  window.addEventListener('mousemove', function (event) {
    if (drag && drag.id === 'mouse') { moveDrag(event.clientX); }
    if (lyricBrowse && lyricBrowse.id === 'mouse') { moveLyricDrag(event.clientY); }
  });
  window.addEventListener('mouseup', function (event) {
    if (drag && drag.id === 'mouse') { endDrag(event.clientX); }
    if (lyricBrowse && lyricBrowse.id === 'mouse' && !event.button) { endLyricDrag(event.clientY); }
  });
  window.addEventListener('blur', function () { clearDrag(); clearLyricBrowse(); render(); });
  window.addEventListener('resize', function () {
    if (lyricBrowse) { clearLyricBrowse(); render(); }
  });
  lyricPlay.onclick = function () {
    if (lyricBrowse && lyricBrowse.id === null && canBrowseLyrics()) {
      command('seek', {key: lyricBrowse.key, seconds: rows[lyricBrowse.index].start, play: true});
    }
  };
  slider.onchange = function () {
    if (!slider.disabled && !drag) { command('seek', {key: state.key, seconds: Number(slider.value)}); }
  };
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
  function suspend() {
    closeVolume();
    closeQueue();
    clearDrag();
    clearLyricBrowse();
    pageActive = false; awakeTried = false;
    updateClock();
    stopAwake(); closeSettings(); clearTimeout(pollTimer);
  }
  function resume() {
    nextModeRead = 0;
    pageActive = true;
    updateClock();
    if (!awakeTried) { startAwake(); }
    refresh();
  }
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) { suspend(); } else { resume(); }
  });
  window.addEventListener('pageshow', resume);
  window.addEventListener('pagehide', suspend);
  window.addEventListener('online', refresh);
  setInterval(render, 200);
  poll();
}());
