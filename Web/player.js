(function () {
  'use strict';
  function el(id) { return document.getElementById(id); }
  var lyricLeadSeconds = 0.9;
  var state = null, anchor = 0, rows = [], lyricId = null, lyricRetry = 0, lyricLoading = false;
  var neteaseLyricRequest = 0;
  var artKey = '', shownArt = '', loadingArt = null, artRetry = 0, clearArtTimer;
  var lastLine = '', pollTimer, inflight = null, epoch = 0;
  var clockRetryUntil = 0;
  var paired = true, online = false, busyPair = false;
  var commands = [], busyRow = null;
  var skipTimer, lastSkip = null, skipWindow = 240;
  var noticeTimer, loadedLyrics = false;
  var slider = el('seek'), drag = null;
  var reading = el('reading'), lyricTime = el('lyricTime'), lyricPlay = el('lyricPlay'), lyricList = el('lyricList');
  var lyricPreview = el('lyricPreview'), lyricBrowse = null, lyricBrowseTimer;
  var volumeButton = el('volumeButton'), volumePanel = el('volumePanel'), volumeRange = el('volumeRange');
  var wantedVolume = null, volumeTimer = null, volumeRail = null;
  var wantedMode = null, confirmedMode = '';
  var volumeRevision = 0, volumeTouch = null, confirmedVolume = null, volumeWriting = false;
  var volumeReading = false, volumeMouseDown = false, nextVolumeRead = 0;
  var modeLabels = {order:'顺序播放', cycle:'列表循环', single:'单曲循环', shuffle:'随机播放'};
  var nextMode = {order:'single', single:'shuffle', shuffle:'order'};
  var neteaseNext = {order:'cycle', cycle:'single', single:'shuffle', shuffle:'order'};
  var canAdvanceMode = false;
  var modeRevision = 0, modeWriting = false, modeReading = false, nextModeRead = 0, shownMode = '';
  var queueButton = el('queueButton'), queuePanel = el('queuePanel'), queueTracks = el('queueTracks');
  var queueCanSelect = false, queueButtonsEnabled = null, netRows = null, netRowKey = '';
  var locatingText = '';
  var queueGeneration = 0, queueLoading = false, queueRevision = '', queueCurrent = -1, nextQueueRead = 0;
  // 同一标签页刷新后仍能识别迟到的旧点歌。存储不可用时仅在当前页面排序。
  var queueClient = Date.now().toString(36) + '-' + Math.floor(Math.random() * 0x100000000).toString(36);
  var queueSequence = 0;
  try {
    queueClient = sessionStorage.getItem('lyricphase.queueClient') || queueClient;
    sessionStorage.setItem('lyricphase.queueClient', queueClient);
    queueSequence = Number(sessionStorage.getItem('lyricphase.queueSequence')) || 0;
  } catch (ignore) {}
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

  function request(method, path, body, done, timeout, skipId) {
    var xhr = new XMLHttpRequest();
    xhr.open(method, path, true);
    xhr.timeout = timeout || (path.indexOf('/lyrics/') === 0 ? 9500 : 7000);
    if (method === 'POST') { xhr.setRequestHeader('X-Grain-Request', '1'); }
    if (skipId) { xhr.setRequestHeader('X-LyricPhase-Skip', skipId); }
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
  function available(action) {
    return !!(state && state.controls && state.controls.indexOf(action) >= 0);
  }
  function pending(kind) {
    for (var i = commands.length - 1; i >= 0; i--) {
      if (commands[i].kind === kind) { return commands[i]; }
    }
    return null;
  }
  function changingTrack() {
    return pending('previous') || pending('next') || pending('queue');
  }
  function isQueueJump(item) {
    return Math.abs(item.delta) > 1;
  }
  function isNeteaseLocation(item) {
    return item && neteaseSettings() && (item.row || isQueueJump(item));
  }
  // 收集连点和实际发送时都要确认模式，避免把模式切换前的行号用于新的顺序。
  function canMergeSteps() {
    if (modeWriting || shownMode !== confirmedMode) { return false; }
    if (state.platform === 'qq') { return confirmedMode === 'order'; }
    return neteaseSettings() && state.queue && state.queue.merge === true &&
      (confirmedMode === 'order' || confirmedMode === 'cycle');
  }
  function displayedPlaying() {
    for (var i = commands.length - 1; i >= 0; i--) {
      var item = commands[i];
      if (item.kind === 'toggle') { return item.action === 'play'; }
      if (item.row || (item.seek && item.seek.play) || isNeteaseLocation(item)) { return true; }
    }
    return state && state.playing;
  }
  function controls() {
    var ready = online && paired && state && state.key;
    var selected = online && paired && state && state.player;
    var qq = !!(state && state.platform === 'qq');
    var settings = qq || neteaseSettings();
    el('modeControl').hidden = el('volumeControl').hidden = !settings;
    el('modeControl').parentNode.classList.toggle('qqSettings', settings);
    el('modeButton').disabled = !settings || !selected;
    volumeButton.disabled = !settings || !selected;
    if ((!settings || !selected) && !volumePanel.hidden) { closeVolume(); }
    queueButton.disabled = !selected;
    if (queueButton.disabled && !queuePanel.hidden) { closeQueue(); }
    updateQueueButtons();
    slider.disabled = !(ready && !changingTrack() && state.canSeek && state.duration >= 1 && (!qq || state.playing));
    if (drag && (slider.disabled || drag.key !== state.key)) { clearDrag(); }
    var canBrowse = canBrowseLyrics();
    reading.classList.toggle('seekable', canBrowse);
    if (lyricBrowse && (!canBrowse || lyricBrowse.key !== state.key)) { clearLyricBrowse(); }
    var playing = displayedPlaying();
    ['previous', 'toggle', 'next'].forEach(function (id) {
      var button = el(id), busy = pending(id) ? 'true' : 'false';
      var enabled = !!ready && available(id === 'toggle' ? (playing ? 'pause' : 'play') : id);
      if (button.disabled === enabled) { button.disabled = !enabled; }
      if (button.getAttribute('aria-busy') !== busy) { button.setAttribute('aria-busy', busy); }
    });
    el('playShape').setAttribute('display', playing ? 'none' : 'inline');
    el('pauseShape').setAttribute('display', playing ? 'inline' : 'none');
    el('toggle').setAttribute('aria-label', playing ? '暂停' : '播放');
  }
  function neteaseSettings() {
    return !!(state && state.platform === 'netease' && state.nativeSettings === true);
  }
  function showMode(mode) {
    // 网易云可能在同一组点击中途才回报模式。首击已经发出，不能丢掉它的时间。
    if (mode !== shownMode && (!state || state.platform !== 'netease')) { lastSkip = null; }
    shownMode = mode;
    el('modeOrder').setAttribute('display', !mode || mode === 'order' ? 'inline' : 'none');
    el('modeLoop').setAttribute('display', mode === 'single' || mode === 'cycle' ? 'inline' : 'none');
    el('modeSingle').setAttribute('display', mode === 'single' ? 'inline' : 'none');
    el('modeShuffle').setAttribute('display', mode === 'shuffle' ? 'inline' : 'none');
    var label = mode ? modeLabels[mode] + (neteaseSettings() && !canAdvanceMode ? '，请在网易云音乐中切换' :
      '，轻点切换到' + modeLabels[(neteaseSettings() ? neteaseNext : nextMode)[mode]]) : '读取播放模式';
    el('modeButton').setAttribute('aria-label', label);
    el('modeButton').title = label;
  }
  // 手势先更新预览，同一项只允许一个写请求在途。用户连续调整时只保留最后一个目标。
  function settingsAvailable() {
    return pageActive && online && paired && state && (state.platform === 'qq' || neteaseSettings());
  }
  function resetSettings() {
    closeVolume();
    volumeRevision++; modeRevision++;
    volumeWriting = volumeReading = modeWriting = modeReading = false;
    confirmedVolume = wantedVolume = wantedMode = null;
    el('modeButton').setAttribute('aria-busy', 'false');
    volumeButton.setAttribute('aria-busy', 'false');
    confirmedMode = ''; canAdvanceMode = false; nextModeRead = nextVolumeRead = 0;
    showMode('');
  }
  function syncMode(clicked) {
    if (!settingsAvailable()) { return; }
    if (clicked && neteaseSettings() && shownMode && !canAdvanceMode) {
      message(modeLabels[shownMode] + '，请在网易云音乐中切换模式');
      return;
    }
    if (clicked && shownMode) {
      wantedMode = (neteaseSettings() ? neteaseNext : nextMode)[shownMode];
      showMode(wantedMode);
    }
    if (modeWriting || (modeReading && !wantedMode)) { return; }
    var revision = ++modeRevision, target = state.target, desired = wantedMode;
    // 网易云每次只切换一档。连续点击时预览最终选择，每一步均等待原生回读。
    if (desired && neteaseSettings()) { desired = neteaseNext[confirmedMode]; }
    modeWriting = !!desired;
    modeReading = !desired;
    el('modeButton').setAttribute('aria-busy', modeWriting ? 'true' : 'false');
    request(desired ? 'POST' : 'GET', desired ? '/api/control/mode' : '/api/mode', desired, function (status, data) {
      if (revision !== modeRevision || !state || state.target !== target) { return; }
      modeWriting = modeReading = false;
      if (status !== 200 || !Object.prototype.hasOwnProperty.call(neteaseSettings() ? modeLabels : nextMode, data.mode) || (desired && data.mode !== desired)) {
        wantedMode = null;
        el('modeButton').setAttribute('aria-busy', 'false');
        if (neteaseSettings()) { confirmedMode = ''; canAdvanceMode = false; }
        showMode(confirmedMode);
        nextModeRead = Date.now() + (desired ? 0 : 5000);
        if (clicked || desired) { message(data.error || '无法确认播放模式'); refresh(); }
        return;
      }
      confirmedMode = data.mode;
      if (neteaseSettings()) {
        canAdvanceMode = data.canAdvance === true;
        if (!canAdvanceMode) { wantedMode = null; }
      }
      if (wantedMode && wantedMode !== confirmedMode && settingsAvailable()) { syncMode(false); return; }
      wantedMode = null;
      el('modeButton').setAttribute('aria-busy', 'false');
      nextModeRead = Date.now() + 2000;
      if (neteaseSettings() || shownMode !== confirmedMode) { showMode(confirmedMode); }
      if (clicked || desired) { message(modeLabels[confirmedMode]); }
    }, desired ? 6500 : undefined);
  }
  el('modeButton').onclick = function () { syncMode(true); };
  function showVolume(value) {
    volumeRange.value = value;
    volumeRange.setAttribute('aria-valuetext', value + '%');
    el('volumeFill').style.height = value + '%';
    el('volumeValue').textContent = value + '%';
  }
  function closeVolume() {
    clearTimeout(volumeTimer); volumeTimer = null;
    volumeTouch = volumeRail = null;
    volumeMouseDown = false;
    volumePanel.hidden = true;
    volumeButton.setAttribute('aria-expanded', 'false');
  }
  function syncVolume(value) {
    if (!settingsAvailable()) { return; }
    if (typeof value === 'number') { wantedVolume = value; }
    if (volumeWriting || (volumeReading && wantedVolume === null)) { return; }
    var desired = wantedVolume, writing = desired !== null;
    if (writing && desired === confirmedVolume) {
      wantedVolume = null;
      volumeButton.setAttribute('aria-busy', 'false');
      return;
    }
    var revision = ++volumeRevision, target = state.target;
    volumeWriting = writing; volumeReading = !writing;
    volumeButton.setAttribute('aria-busy', writing ? 'true' : 'false');
    request(writing ? 'POST' : 'GET', writing ? '/api/control/volume' : '/api/volume',
      writing ? String(desired) : null, function (status, data) {
        if (revision !== volumeRevision || !state || state.target !== target) { return; }
        volumeWriting = volumeReading = false;
        volumeButton.setAttribute('aria-busy', 'false');
        nextVolumeRead = Date.now() + 900;
        if (status !== 200 || typeof data.volume !== 'number' || (writing && data.volume !== desired)) {
          wantedVolume = null;
          clearTimeout(volumeTimer); volumeTimer = null;
          if (confirmedVolume !== null) { showVolume(confirmedVolume); }
          if (writing || confirmedVolume === null) {
            message(data.error || '无法确认音量');
            if (writing && !volumePanel.hidden) { syncVolume(); }
            else { closeVolume(); }
          }
          return;
        }
        confirmedVolume = data.volume;
        if (wantedVolume !== null && wantedVolume !== confirmedVolume && settingsAvailable()) { syncVolume(); return; }
        wantedVolume = null;
        if (volumeTouch === null && !volumeMouseDown && !volumeTimer) { showVolume(confirmedVolume); }
        volumeRange.disabled = false;
      }, writing ? 5000 : undefined);
  }
  volumeButton.onclick = function () {
    if (!settingsAvailable()) { return; }
    if (!volumePanel.hidden) { closeVolume(); return; }
    closeQueue();
    volumePanel.hidden = false;
    volumeButton.setAttribute('aria-expanded', 'true');
    volumeRange.disabled = confirmedVolume === null;
    if (confirmedVolume !== null) { showVolume(wantedVolume === null ? confirmedVolume : wantedVolume); }
    else {
      el('volumeValue').textContent = '…';
      el('volumeFill').style.height = '0%';
    }
    syncVolume();
  };
  function previewVolume(value, commit) {
    if (volumePanel.hidden || volumeRange.disabled || !settingsAvailable()) { return; }
    value = Math.round(Math.max(0, Math.min(100, value)));
    showVolume(value);
    if (commit) {
      clearTimeout(volumeTimer); volumeTimer = null;
      syncVolume(value);
    } else if (!volumeTimer && !neteaseSettings()) {
      // 拖动时每 100 毫秒最多提交一次，松手立即提交最终落点。
      volumeTimer = setTimeout(function () {
        volumeTimer = null;
        if (!volumePanel.hidden) { syncVolume(Number(volumeRange.value)); }
      }, 100);
    }
  }
  volumeRange.onmousedown = function () { volumeMouseDown = true; };
  window.addEventListener('mouseup', function () { volumeMouseDown = false; });
  volumeRange.oninput = function () { previewVolume(Number(this.value), false); };
  volumeRange.onchange = function () { previewVolume(Number(this.value), true); };
  volumeRange.onkeydown = function (event) {
    if (event.keyCode < 37 || event.keyCode > 40 || this.disabled) { return; }
    event.preventDefault();
    previewVolume(Number(this.value) + (event.keyCode === 38 || event.keyCode === 39 ? 1 : -1), true);
  };
  function touchVolume(touch, commit) {
    if (volumeRail && volumeRail.height) { previewVolume(100 * (volumeRail.bottom - touch.clientY) / volumeRail.height, commit); }
  }
  // iOS 10 Safari 使用屏幕纵坐标。每次手势只测量一次轨道，移动时不反复触发布局。
  volumeRange.addEventListener('touchstart', function (event) {
    if (volumeRange.disabled || volumeTouch !== null || volumePanel.hidden) { return; }
    var touch = event.changedTouches[0];
    event.preventDefault();
    volumeRail = el('volumeFill').parentNode.getBoundingClientRect();
    volumeTouch = touch.identifier;
    touchVolume(touch, false);
  }, false);
  function volumeGesture(event) {
    var touch = activeTouch(event, volumeTouch);
    if (!touch) { return; }
    event.preventDefault();
    if (event.type === 'touchcancel') {
      clearTimeout(volumeTimer); volumeTimer = null;
      volumeTouch = volumeRail = null;
      showVolume(wantedVolume === null ? confirmedVolume : wantedVolume);
      return;
    }
    var end = event.type === 'touchend';
    touchVolume(touch, end);
    if (end) { volumeTouch = volumeRail = null; }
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
  function showLocation(progress) {
    var text = progress ? '正在定位第 ' + (progress.index + 1) + ' 首 · ' +
      progress.done + '/' + progress.total : '';
    if (text === locatingText) { return; }
    if (text || el('notice').textContent === locatingText) { message(text, !!text); }
    locatingText = text;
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
    var item = queueTracks.children[index];
    return item && (item.querySelector('button') || item);
  }
  function markQueueCurrent(index, reveal) {
    var previous = queueRow(queueCurrent);
    if (previous) { previous.removeAttribute('aria-current'); }
    queueCurrent = index;
    var row = queueRow(index);
    if (row) {
      row.setAttribute('aria-current', 'true');
      if (reveal) { queueTracks.scrollTop = (row.tagName === 'BUTTON' ? row.parentNode : row).offsetTop - (queueTracks.clientHeight - row.offsetHeight) / 2; }
    }
  }
  function updateQueueButtons() {
    var choice = pending('queue');
    var nextRow = choice && choice.row.revision === queueRevision ? queueRow(choice.row.index) : null;
    if (busyRow !== nextRow) {
      if (busyRow) { busyRow.removeAttribute('aria-busy'); }
      busyRow = nextRow;
      if (busyRow) { busyRow.setAttribute('aria-busy', 'true'); }
    }
    var enabled = !!(online && paired && state && (state.platform === 'qq' || neteaseSettings()) && state.key && queueCanSelect);
    if (queueButtonsEnabled === enabled) { return; }
    queueButtonsEnabled = enabled;
    var buttons = queueTracks.getElementsByTagName('button');
    for (var i = 0; i < buttons.length; i++) { buttons[i].disabled = !enabled; }
  }
  function selectQueueRow(index) {
    if (!queueButtonsEnabled || !queueRevision || queuePanel.hidden) { return; }
    var active = commands[0];
    // 点选具体歌曲取代旧的选歌意图。只保留已经在执行的非列表操作。
    clearTimeout(skipTimer);
    lastSkip = null;
    commands = active && active.started !== undefined ? [active] : [];
    if (active && (active.row || isNeteaseLocation(active))) {
      if (active.row && active.row.revision === queueRevision && active.row.index === index) { controls(); return; }
      // 旧回执由 sendCommand 的对象身份检查丢弃，不让它清空新点选。
      commands = [];
    }
    queueSequence = Math.max(Date.now(), queueSequence + 1);
    showLocation(null);
    try { sessionStorage.setItem('lyricphase.queueSequence', String(queueSequence)); } catch (ignore) {}
    command('queue', null, {revision:queueRevision, index:index, client:queueClient, sequence:queueSequence});
  }
  function renderQueueItem(track, index) {
    var item = document.createElement('li');
    var order = document.createElement('span'), text = document.createElement('span');
    var title = document.createElement('strong'), artist = document.createElement('small'), length = document.createElement('span');
    var row = item;
    if (track && track.selectable && (state.platform === 'qq' || (neteaseSettings() && queueCanSelect))) {
      row = document.createElement('button'); row.type = 'button';
      row.onclick = function () { selectQueueRow(index); };
      item.appendChild(row);
    }
    row.className = 'queueTrack';
    order.className = 'queueOrder'; order.textContent = index + 1; order.setAttribute('aria-hidden', 'true');
    text.className = 'queueText'; title.textContent = track ? track.title : '曲目信息不可用';
    artist.textContent = track ? track.artist : '';
    length.className = 'queueLength'; length.textContent = track && track.duration > 0 ? clock(track.duration) : '';
    text.appendChild(title); text.appendChild(artist);
    row.appendChild(order); row.appendChild(text); row.appendChild(length);
    return item;
  }
  function renderQueue(tracks) {
    var list = document.createDocumentFragment();
    tracks.forEach(function (track, index) { list.appendChild(renderQueueItem(track, index)); });
    queueTracks.textContent = '';
    queueTracks.appendChild(list);
    queueButtonsEnabled = null; updateQueueButtons();
    queueCurrent = -1;
    el('queueCount').textContent = tracks.length + ' 首';
  }
  function syncQueue() {
    if (queuePanel.hidden || queueLoading || queueButton.disabled || (changingTrack() && queueRevision)) { return; }
    var generation = queueGeneration, revision = queueRevision;
    queueLoading = true;
    request('GET', '/api/queue?revision=' + encodeURIComponent(revision), null, function (status, data) {
      if (generation !== queueGeneration) { return; }
      queueLoading = false;
      nextQueueRead = Date.now() + 3000;
      if (status !== 200 || typeof data.revision !== 'string' || typeof data.current !== 'number') {
        if (neteaseSettings()) {
          queueCanSelect = false;
          updateQueueButtons();
          el('queueLabel').textContent = '播放列表（只读）';
          if (netRows) { el('queueCount').textContent = netRows.length + ' 首'; }
          if (status === 409) { nextQueueRead = 0; }
        }
        queueStatus(data.error || '无法读取播放列表'); return;
      }
      var nativeRows = neteaseSettings() && Array.isArray(data.selectableRows) ? data.selectableRows : null;
      queueCanSelect = data.canSelect === true && (state.platform === 'qq' || !!(nativeRows && nativeRows.length));
      el('queueLabel').textContent = queueCanSelect ? '播放列表' : '播放列表（只读）';
      queueRevision = data.revision;
      var changed = Array.isArray(data.tracks);
      if (nativeRows) {
        if (changed) { netRows = data.tracks; }
        var rowKey = nativeRows.join(',');
        if (netRows && (changed || netRowKey !== rowKey)) {
          netRowKey = rowKey;
          // 可点范围变化时，只替换发生变化的行，保留其余节点和 iPad 的滚动惯性。
          var selectable = {};
          nativeRows.forEach(function (index) { selectable[index] = true; });
          netRows.forEach(function (song, i) {
            if (!song || song.selectable === !!selectable[i]) { return; }
            song.selectable = !!selectable[i];
            if (!changed) {
              queueTracks.replaceChild(renderQueueItem(song, i), queueTracks.children[i]);
              if (i === queueCurrent) { queueRow(i).setAttribute('aria-current', 'true'); }
            }
          });
          if (changed) { renderQueue(netRows); }
          else { queueButtonsEnabled = null; updateQueueButtons(); }
        } else { updateQueueButtons(); }
        if (netRows) {
          var total = netRows.length + ' 首';
          if (queueCanSelect && nativeRows.length < netRows.length) { total += ' · 可点播 ' + nativeRows.length + ' 首'; }
          if (el('queueCount').textContent !== total) { el('queueCount').textContent = total; }
        }
      } else if (changed) { renderQueue(data.tracks); } else { updateQueueButtons(); }
      // 曲目位置以最新的播放状态为准，队列读取可能比播放状态更早发出。
      var queuePosition = state && state.queue;
      var current = queuePosition && queuePosition.revision === queueRevision ? queuePosition.current : data.current;
      if (changed || queueCurrent !== current) { markQueueCurrent(current, changed); }
      queueStatus(queueTracks.children.length ? '' : '播放列表为空');
    });
  }
  queueButton.onclick = function () {
    if (!queuePanel.hidden) { closeQueue(); return; }
    closeVolume();
    clearLyricBrowse(); render();
    netRows = null; netRowKey = '';
    queueCanSelect = false; el('queueLabel').textContent = '播放列表（只读）';
    queueRevision = ''; queueTracks.textContent = ''; queueCurrent = -1; nextQueueRead = 0;
    el('queueCount').textContent = '';
    queueStatus('正在读取播放列表');
    queuePanel.hidden = false;
    queuePanel.classList.toggle('nativeQueue', neteaseSettings());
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
    // 网易云恢复播放时可能先切到播放态，过一会才开始走时。
    var rate = state.platform === 'netease' && typeof state.playbackRate === 'number' ? state.playbackRate : 1;
    return Math.min(state.duration, state.position + (state.playing && online ? Math.max(0, (performance.now() - anchor) / 1000) * rate : 0));
  }
  function renderProgress(display, unknown) {
    var fraction = state.duration ? Math.min(1, display / state.duration) : 0;
    var elapsed = unknown ? '--:--' : clock(display);
    el('elapsed').textContent = elapsed;
    el('thumb').hidden = !!unknown;
    el('duration').textContent = clock(state.duration);
    el('progress').style.transform = 'scaleX(' + fraction + ')';
    el('thumb').style.left = (fraction * 100) + '%';
    slider.max = Math.floor(state.duration);
    slider.value = Math.floor(display);
    slider.setAttribute('aria-valuetext', (unknown ? '当前进度未知' : elapsed) + ' / ' + clock(state.duration));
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
    var seek = pending('seek'), preview = drag || (seek && seek.seek);
    var previewing = preview && preview.key === state.key;
    renderProgress(previewing ? preview.seconds : pos, state.positionKnown === false && !previewing);
    if (lyricBrowse && lyricBrowse.centers) { return; }
    if (!state.key) { line('', state.player ? '等待' + state.player + '播放' : '等待 Mac 打开播放器', ''); return; }
    if (state.positionKnown === false) { line('', '恢复播放后同步歌词', ''); return; }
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
    var requestId = state.platform === 'netease' ? ++neteaseLyricRequest : 0;
    request('GET', '/lyrics/' + id, null, function (status, data) {
      // A → B → A 时两次 A 的曲目编号和播放器相同，早先的失败也不能覆盖新歌词。
      if (state.target !== target || lyricId !== id || (requestId && requestId !== neteaseLyricRequest)) { return; }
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
      else { lyricRetry = Date.now() + (requestId && status === 404 ? 1000 : 15000); }
      controls();
      render();
    });
  }
  function canBrowseLyrics() {
    var canStartQQ = online && paired && !changingTrack() && state && state.platform === 'qq' && state.key &&
      state.canSeek && available('play') && state.duration >= 1;
    return (!slider.disabled || canStartQQ) && rows.length > 0 && rows[0].start <= state.duration;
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
    var netease = state.platform === 'netease';
    if (shownArt === key) {
      el('cover').hidden = false;
      if (!netease || el('cover').naturalWidth > 300) { return; }
    } else if (netease) {
      el('cover').hidden = true;
    }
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
      if (netease && image.naturalWidth <= 300) { artRetry = Date.now() + 30000; }
    };
    image.onerror = function () {
      if (loadingArt !== image) { return; }
      if (shownArt !== key) { el('cover').hidden = true; }
      loadingArt = null; artRetry = Date.now() + 10000;
    };
    // 旧版本把网易云的媒体缩略图缓存了 24 小时。独立地址让已配对的 Safari 立即换图。
    image.src = '/art/' + encodeURIComponent(key) + (netease ? '?size=1024' : '');
  }
  function resetCommands() {
    clearTimeout(skipTimer);
    showLocation(null);
    lastSkip = null;
    commands = [];
    updateQueueButtons();
  }
  function fastPoll() {
    var active = commands[0];
    return active && performance.now() - (active.started === undefined ? active.tapped : active.started) < 2200;
  }
  function adjacent(item) {
    var queue = item.queue;
    var next = queue.current + (item.delta > 0 ? 1 : -1);
    if (neteaseSettings() && confirmedMode === 'cycle' && queue.size > 0) {
      return (next + queue.size) % queue.size;
    }
    return next;
  }
  function accept(data) {
    var wasOnline = online, changedTrack = state && state.key !== data.key;
    var changedTarget = !state || state.target !== data.target;
    // 等待网易云确认选曲时不把途经的歌曲换到歌词屏上。新目标和新曲序仍立即生效。
    var selection = commands[0], progress = data.queue && data.queue.locating;
    if (!changedTarget && data.platform === 'netease' && selection && progress &&
        ((selection.row && selection.row.revision === data.queue.revision) ||
         (isQueueJump(selection) && selection.queue && selection.queue.revision === data.queue.revision))) {
      showLocation(progress.total > 1 && (!selection.row || selection.row.index === progress.index) ? progress : null);
      return;
    }
    showLocation(null);
    if (!changedTarget && data.platform === 'netease' && changingTrack() && fastPoll() &&
        (!data.key || !data.duration || (state.mid && !data.mid))) { return; }
    // 播放器可能在收到最终点歌前先发布首击的相邻曲目。
    // 连点已确定时不加载这张过渡封面和歌词。完成或失败后立即以实况为准。
    if (!changedTarget && changingTrack() && fastPoll()) {
      if (data.platform === 'qq' && (!data.key || !data.controls || !data.controls.length)) { return; }
      var active = commands[0];
      if (isQueueJump(active) && active.skipId && active.queue && data.queue &&
          active.queue.revision === data.queue.revision &&
          data.queue.current === adjacent(active)) { return; }
    }
    state = data; online = true; anchor = performance.now();
    if (data.platform === 'netease' && data.playing && data.playbackRate === 0) {
      if (!clockRetryUntil || changedTarget || changedTrack) { clockRetryUntil = anchor + 1500; }
    } else { clockRetryUntil = 0; }
    if (changedTarget) {
      closeQueue(); resetSettings(); clearDrag(); clearLyricBrowse();
      netRows = null; netRowKey = '';
      var volumeLabel = (data.player || '播放器') + '音量';
      [volumeButton, volumePanel, volumeRange].forEach(function (control) { control.setAttribute('aria-label', volumeLabel); });
      resetCommands();
      queueRevision = '';
      lyricId = null; rows = []; loadedLyrics = lyricLoading = false;
      clearTimeout(clearArtTimer); el('cover').hidden = true;
      artKey = ''; loadingArt = null;
      document.title = 'LyricPhase' + (data.player ? ' · ' + data.player : '');
    }
    if (!wasOnline) { message(''); }
    showPair(false);
    if (settingsAvailable() && !modeWriting && !modeReading && (!wasOnline || Date.now() >= nextModeRead)) { syncMode(false); }
    if (settingsAvailable() && !volumePanel.hidden && !volumeWriting && !volumeReading && volumeTouch === null &&
        !volumeMouseDown && Date.now() >= nextVolumeRead) { syncVolume(); }
    var queuePosition = data.queue;
    if (!queuePanel.hidden && queuePosition && queuePosition.revision === queueRevision && queuePosition.current !== queueCurrent) {
      markQueueCurrent(queuePosition.current, false);
    }
    var title = data.title || data.player || 'LyricPhase';
    var artist = [data.artist, data.album].filter(Boolean).join(' · ');
    if (el('title').textContent !== title) { el('title').textContent = title; }
    if (el('artist').textContent !== artist) { el('artist').textContent = artist; }
    if (el('device').textContent !== data.device) { el('device').textContent = data.device; }
    updateCover(data.key);
    updateLyrics(data.mid ? data.platform + '/' + encodeURIComponent(data.mid) : null);
    controls(); render();
    if (changedTrack || Date.now() >= nextQueueRead) { syncQueue(); }
  }
  function poll() {
    clearTimeout(pollTimer);
    if (inflight || !pageActive || document.hidden || !paired) { return; }
    var revision = epoch;
    inflight = request('GET',queuePanel.hidden ? '/api/state' : '/api/state?queue=1',null,function (status, data) {
      if (epoch !== revision) { return; }
      inflight = null;
      if (status === 401) {
        online = false; resetCommands(); showPair(true); controls(); el('device').textContent = data.device || 'Mac';
        return;
      }
      if (status === 200 && typeof data.position === 'number') { accept(data); }
      else {
        if (state) { state.position = position(); }
        online = false; resetCommands(); controls();
        message(status === 503 ? 'Mac 暂时无法读取播放状态' : '与 Mac 的连接已断开，正在重连', true);
      }
      pollTimer = setTimeout(poll, fastPoll() || (online && performance.now() < clockRetryUntil) ? 120 : (online ? 1000 : 2500));
    });
  }
  function refresh() {
    epoch++;
    if (inflight) { inflight.abort(); inflight = null; }
    poll();
  }
  // 首击立即发送。第二次点击后才合并，用首击前的行号计算目标。
  // 独立的命令对象让迟到的首击回执无法清除后续点歌或推进队列。
  function command(action, seek, row) {
    if (!online || !paired || !pageActive || !state || (!row && !available(action))) { return; }
    // 暂停可打断长距离定位。已在途的选曲回执会被下方对象身份校验丢弃。
    if (action === 'pause' && isNeteaseLocation(commands[0])) { resetCommands(); }
    var kind = action === 'play' || action === 'pause' ? 'toggle' : action;
    var last = commands[commands.length - 1];
    var stepping = kind === 'next' || kind === 'previous';
    var ordered = stepping && canMergeSteps();
    var neteaseStep = stepping && state.platform === 'netease';
    var nativeRepeat = neteaseSettings() && !modeWriting && (confirmedMode === 'shuffle' || confirmedMode === 'single');
    var now = performance.now();
    var step = kind === 'next' ? 1 : -1;
    // 无法核对顺序时，首击仍立即执行，后续点击不能排成一串逐首跳转。
    if (neteaseStep && !nativeRepeat && lastSkip && (!ordered || !lastSkip.queue) && lastSkip.kind === kind && now < lastSkip.until) {
      lastSkip.until = now + skipWindow;
      message('网易云当前无法直达，只发送了第一次切歌');
      return;
    }
    if (ordered && lastSkip && lastSkip.kind === kind && now < lastSkip.until) {
      // 前两个间隔都允许 240 毫秒。三连点已有节奏后，尽早投递目标。
      var quiet = Math.abs(lastSkip.delta) === 1 ? skipWindow :
        Math.min(skipWindow, Math.max(125, (now - lastSkip.tapped) * 1.3));
      var jump = {kind:kind, action:action, target:lastSkip.target, queue:lastSkip.queue, key:lastSkip.key,
        delta:lastSkip.delta + step, tapped:now, until:now + quiet, skipId:lastSkip.skipId};
      if (last === lastSkip) { commands.pop(); }
      commands.push(jump);
      lastSkip = jump;
      if (commands.length === 1) { sendCommand(); }
      return;
    }
    lastSkip = null;
    if (last && last.until && last.started === undefined) {
      // 方向改变或插入播放、暂停等动作时，结算上一组，保持原先的操作顺序。
      last.until = 0;
      if (commands.length === 1) { sendCommand(); }
    }
    if (last && last.kind === kind && (kind === 'toggle' || seek)) {
      if (commands.length > 1) { commands.pop(); }
      last = commands[commands.length - 1];
      if (kind === 'toggle' && last.action === action) {
        controls(); return;
      }
    }
    if (commands.length >= 5) { message('正在处理之前的操作，请稍候'); return; }
    if (row) { queueGeneration++; queueLoading = false; }
    if (seek) { clearLyricBrowse(); }
    var item = {kind:kind, action:action, target:state.target, seek:seek, row:row};
    if (neteaseStep) { lastSkip = {kind:kind, until:now + skipWindow}; }
    if (ordered) {
      item.tapped = now;
      item.until = now + skipWindow;
      item.delta = step;
      item.queue = state.queue;
      item.key = state.key;
      lastSkip = item;
    }
    commands.push(item);
    if (commands.length === 1) { sendCommand(); }
    else { controls(); render(); }
  }
  function sendCommand() {
    var item = commands[0];
    clearTimeout(skipTimer);
    if (!item || item.started !== undefined) { return; }
    var seek = item.seek, row = item.row;
    if (!online || !paired || !pageActive || state.target !== item.target ||
        (seek && seek.key !== state.key) || (row && queueRevision && queueRevision !== row.revision)) {
      resetCommands(); controls(); render(); refresh(); return;
    }
    var jump = isQueueJump(item);
    var wait = jump ? item.until - performance.now() : 0;
    if (wait > 0) {
      controls();
      skipTimer = setTimeout(sendCommand, Math.ceil(wait));
      return;
    }
    if (jump && (!canMergeSteps() ||
        !item.queue || item.queue.current < 0 || !item.queue.revision || !state.queue ||
        state.queue.revision !== item.queue.revision ||
        !((item.key === state.key && state.queue.current === item.queue.current) ||
          (item.skipId && state.queue.current === adjacent(item))))) {
      resetCommands(); controls(); render(); refresh();
      message('无法确认播放顺序和起始曲目，请重新切歌');
      return;
    }
    item.started = performance.now();
    // 仅关联同一页面的一组操作。配对与播放器校验仍由原来的请求头负责。
    if (Math.abs(item.delta) === 1) {
      item.skipId = Date.now().toString(36) + '-' + Math.floor(Math.random() * 0x100000000).toString(36);
    }
    var key = state.key;
    var locating = isNeteaseLocation(item);
    var body = jump ? JSON.stringify({revision:item.queue.revision, index:item.queue.current, key:item.key, delta:item.delta}) :
      row ? JSON.stringify(row) :
      (seek ? JSON.stringify({key: seek.key, position: seek.seconds, play: seek.play}) : null);
    controls(); render();
    // 确认期间复用 Mac 正在采集的状态，曲名和歌词无需等最终回执或下一秒的轮询。
    if (!inflight) { clearTimeout(pollTimer); pollTimer = setTimeout(poll, 120); }
    request('POST', '/api/control/' + (jump ? 'skip' : item.action), body, function (status, data) {
      if (commands[0] !== item || !state || state.target !== item.target) { return; }
      if (locating) { showLocation(null); }
      commands.shift();
      if ((row || jump) && status === 202 && data.superseded) {
        resetCommands();
      } else if (status !== 200) {
        if (jump) { nextModeRead = 0; }
        resetCommands();
        message(data.error || '未收到操作确认');
      } else if (item.kind === 'toggle' && state.key === key) {
        state.position = position(); anchor = performance.now();
        state.playing = item.action === 'play';
      } else if (seek && state.key === seek.key) {
        state.position = seek.seconds; anchor = performance.now();
        if (seek.play) { state.playing = true; }
      }
      if (row || jump) { nextQueueRead = 0; }
      if (commands.length) { sendCommand(); return; }
      controls(); render(); refresh();
    }, locating ? 70000 : (seek && seek.play ? 24000 : 15000), item.skipId);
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
  el('toggle').onclick = function () {
    command(displayedPlaying() ? 'pause' : 'play');
  };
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
    resetCommands();
    resetSettings();
    closeQueue();
    clearDrag();
    clearLyricBrowse();
    pageActive = false; awakeTried = false;
    updateClock();
    stopAwake(); closeSettings(); clearTimeout(pollTimer);
    epoch++;
    if (inflight) { inflight.abort(); inflight = null; }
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
