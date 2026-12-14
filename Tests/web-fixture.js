var sample = {
  platform: 'netease', player: '网易云音乐', target: 'n', key: 'net', mid: '8',
  title: '第一首', artist: '歌手', album: '专辑', duration: 180, position: 12, playing: false,
  canSeek: true, controls: ['play', 'pause', 'previous', 'next', 'seek'], device: 'Mac',
  queue: {revision: 'nr', current: 0}
};
var reads = [], writes = [];
var savedLyricResponse = null, holdMode = false, releaseMode = null;
var qqMode = 'order', qqVolume = 59;
var netModeWritable = false, netRestore = null, netChoices = [0, 2];
var controlDelay = 10, failMode = false, rejectControl = false;
function FakeXHR() { this.headers = {}; }
FakeXHR.prototype.open = function (method, path) { this.method = method; this.path = path; };
FakeXHR.prototype.setRequestHeader = function (k, v) { this.headers[k] = v; };
FakeXHR.prototype.abort = function () { this.aborted = true; };
FakeXHR.prototype.send = function (body) {
  var xhr = this, path = this.path, result = {}, status = 200;
  if (this.method === 'GET') { reads.push(path); }
  if (path.indexOf('/api/state') === 0) {
    result = JSON.parse(JSON.stringify(sample));
    if (sample.platform === 'netease' && !sample.queue.merge && path === '/api/state') { delete result.queue; }
  }
  else if (path === '/lyrics/netease/late') {
    if (!savedLyricResponse) {
      savedLyricResponse = function () {
        xhr.status = 200; xhr.responseText = JSON.stringify([[0, '迟到的旧歌词']]); xhr.onload();
      };
      return;
    }
    result = [[0, '重新回到第一首'], [10, '下一句']];
  }
  else if (path.indexOf('/lyrics/') === 0) { result = [[0, '第一句'], [10, '暂停的这一句']]; }
  else if (this.headers['X-LyricPhase-Target'] !== sample.target) { status = 409; }
  else if (path.indexOf('/api/queue?') === 0) {
    result = {revision: sample.queue.revision, current: sample.queue.current, canSelect: sample.platform === 'qq', tracks: [{title:'第一首', selectable: true}, {title:'第二首'}, {title:'第三首', selectable:true}]};
    if (sample.platform === 'netease' && sample.queue.merge) {
      result.canSelect = true;
      result.selectableRows = netChoices;
      if (path.indexOf('revision=net-direct') >= 0) { delete result.tracks; }
    }
  } else if (path === '/api/mode') {
    result.mode = qqMode;
    if (sample.platform === 'netease') { result.canAdvance = netModeWritable; }
    if (holdMode) {
      releaseMode = function () {
        holdMode = false;
        xhr.status = 200; xhr.responseText = JSON.stringify(result); xhr.onload();
      };
      return;
    }
  }
  else if (path === '/api/volume') {
    result.volume = qqVolume;
    if (sample.platform === 'netease' && qqVolume === 0) { result.restoreVolume = netRestore; }
  }
  else if (this.method === 'POST') {
    var w = [path, this.headers['X-LyricPhase-Target'], body];
    w.skipId = this.headers['X-LyricPhase-Skip'];
    writes.push(w);
    if (path === '/api/control/mode') {
      if (failMode) { status = 409; result.error = '测试拒绝'; }
      else {
        result.mode = qqMode = body;
        if (sample.platform === 'netease') { result.canAdvance = netModeWritable; }
      }
    }
    if (path === '/api/control/volume') {
      if (sample.platform === 'netease' && Number(body) === 0) {
        result.restoreVolume = netRestore = qqVolume;
      }
      result.volume = qqVolume = Number(body);
    }
    if (rejectControl) { status = 409; result.error = '测试拒绝'; }
    else if (path === '/api/control/pause') { sample.playing = false; }
    else if (path === '/api/control/play') { sample.playing = true; }
  }
  setTimeout(function () {
    if (!xhr.aborted) { xhr.status = status; xhr.responseText = JSON.stringify(result); xhr.onload(); }
  }, this.method === 'POST' ? controlDelay : 10);
};
window.XMLHttpRequest = FakeXHR;
function runChecks() {
  var e = function (id) { return document.getElementById(id); };
  var check = function (condition, title) { if (!condition) { throw new Error(title); } };
  var busy = function (id) { return e(id).getAttribute('aria-busy') === 'true'; };
  function noDot(id) {
    var after = window.getComputedStyle(e(id), '::after');
    check(busy(id) && (after.content === 'none' || after.content === 'normal'), id + ' 仍有等待白点');
  }
  function ready() {
    ['previous','toggle','next'].forEach(function (id) { check(!e(id).disabled, id + ' 在等待期间被禁用'); });
  }
  function actions(from) { return writes.slice(from).map(function (w) { return w[0].split('/').pop(); }).join(','); }
  var finish = function (text) { window.webkit.messageHandlers.result.postMessage(text); };
  var adjacentFlashed = false, unchangedRow;
  var artRequests = [], realNow = Date.now;
  function artTrack(key) {
    sample.key = key;
    window.dispatchEvent(new Event('online'));
  }
  function finishImage(index, width) {
    var img = artRequests[index].image;
    Object.defineProperty(img, 'naturalWidth', {value:width});
    img.onload();
  }
  var steps = [
    function () {
      check(e('title').textContent === '第一首' && e('current').textContent === '暂停的这一句', '暂停状态和歌词');
      check(e('modeControl').hidden && e('volumeControl').hidden && e('modeButton').disabled &&
        e('volumeButton').disabled && !reads.some(function (p) { return /\/(volume|mode)/.test(p); }), '网易云意外启用了 QQ 设置');
      e('queueButton').click();
    },
    function () {
      var list = e('queueTracks');
      check(list.children.length === 3 && list.children[0].getAttribute('aria-current') === 'true', '曲序和高亮');
      check(!list.querySelector('button,a,input,[tabindex],[role=button]'), '列表含可操作控件');
      list.children[1].firstChild.click();
    },
    function () {
      check(writes.length === 0, '点击只读行发出了写请求');
      e('closeQueue').click();
      e('next').click();
      e('next').click();
      check(actions(0) === 'next', '没有播放模式接口时仍须立即发送首击');
      ready();
    },
    function () {
      check(writes.length === 1 && writes[0][0] === '/api/control/next' && writes[0][1] === 'n', '下一首未准确发送一次');
      sample.platform = 'qq'; sample.player = 'QQ 音乐'; sample.target = 'q'; sample.key = 'qq';
      sample.canSeek = false; sample.controls = []; sample.queue.revision = 'qr';
      window.dispatchEvent(new Event('pageshow'));
    },
    function () {
      check(e('seek').disabled && e('toggle').disabled && e('previous').disabled && e('next').disabled, '只读平台的按钮可用');
      e('next').click();
      e('queueButton').click();
    },
    function () {
      check(!e('queuePanel').hidden && e('queueTracks').children.length === 3, '只读平台的队列无法查看');
      check(writes.length === 1 && reads.indexOf('/api/mode') >= 0 && reads.indexOf('/api/volume') === -1, 'QQ 只在展开时读取音量');
      sample.controls = ['play','pause','next','previous','seek']; sample.canSeek = true;
      window.dispatchEvent(new Event('pageshow'));
    },
    function () {
      check(!e('previous').disabled && !e('next').disabled && !e('toggle').disabled && e('seek').disabled, 'QQ 暂停时的基本控制');
      sample.playing = true; window.dispatchEvent(new Event('online'));
    },
    function () {
      check(!e('seek').disabled, 'QQ 播放时进度可用');
      if (e('queuePanel').hidden) { e('queueButton').click(); }
    },
    function () {
      var list = e('queueTracks');
      check(!list.children[1].querySelector('button'), '无编号行不应可点');
      list.children[2].querySelector('button').click();
      ready();
      check(!list.children[0].querySelector('button').disabled, '点歌锁住其他队列行');
    },
    function () {
      var w = writes[writes.length - 1];
      check(writes.length === 2 && w[0] === '/api/control/queue' && w[1] === 'q' &&
        JSON.parse(w[2]).index === 2 && JSON.parse(w[2]).revision === 'qr', 'QQ 非相邻行单次定向写入');
      check(!e('modeControl').hidden && !e('volumeControl').hidden && e('modeButton').title.indexOf('顺序播放') === 0, 'QQ 当前模式');
      controlDelay = 120;
      e('modeButton').click();
      noDot('modeButton');
      check(e('modeButton').title.indexOf('单曲循环') === 0 && !e('modeButton').disabled, '慢请求期间模式图标没有立即响应');
    },
    function () {
      check(writes.length === 3 && writes[2].join('/') === '/api/control/mode/q/single' &&
        e('modeButton').title.indexOf('单曲循环') === 0, '只发送一次指定模式且回读一致');
      e('volumeButton').click();
    },
    function () {
      check(e('queuePanel').hidden && !e('volumePanel').hidden && e('volumeValue').textContent === '59%', '显示 QQ 实际音量');
      var range = e('volumeRange');
      range.value = '41'; range.oninput(); range.onchange();
      noDot('volumeButton');
      check(!range.disabled && e('volumeValue').textContent === '41%', '等待回读时滑块被锁定');
      range.value = '42'; range.oninput(); range.onchange();
      range.value = '43'; range.oninput(); range.onchange();
      check(e('volumeValue').textContent === '43%', '连续拖动未跟手');
    },
    function () {
      check(writes.length === 5 && writes[3].join('/') === '/api/control/volume/q/41' &&
        writes[4].join('/') === '/api/control/volume/q/43' && e('volumeValue').textContent === '43%', '连续音量只提交首尾且精确回读');
      e('modeButton').click(); e('modeButton').click();
      check(e('modeButton').title.indexOf('顺序播放') === 0, '连续点模式没有立即预览');
    },
    function () {
      check(qqMode === 'order' && writes.length === 7 && e('modeButton').getAttribute('aria-busy') === 'false', '模式未收敛到最后选择');
      failMode = true; e('modeButton').click();
    },
    function () {
      check(e('modeButton').title.indexOf('顺序播放') === 0 && !e('modeButton').disabled, '模式失败未回退');
      e('toggle').click();
      check(e('toggle').getAttribute('aria-label') === '播放' && !e('toggle').disabled, '暂停时图标锁死');
      ready();
      e('toggle').click();
      check(e('toggle').getAttribute('aria-label') === '暂停', '连续播放意图未更新');
    },
    function () {
      check(sample.playing && writes.length === 10 && e('toggle').getAttribute('aria-busy') === 'false', '连续播放未确认或发出重复请求');
      controlDelay = 640;
      e('next').click();
      ready();
      e('previous').click(); e('toggle').click();
      noDot('previous'); noDot('next'); noDot('toggle');
      check(busy('next') && busy('previous') && busy('toggle') && e('toggle').getAttribute('aria-label') === '播放',
        '连续点按没有立即反馈');
      check(actions(10) === 'next' && e('seek').disabled, '切歌未确认时并发发出指令或允许对旧曲定位');
      sample.controls = []; sample.key = '';
    },
    function () {
      ready();
      check(actions(10) === 'next' && busy('next'), '空帧导致重复请求或提前确认');
      controlDelay = 100;
      sample.controls = ['play','pause','next','previous','seek']; sample.key = 'second'; sample.title = '第二首';
    },
    function () {
      ready();
      check(e('title').textContent === '第二首' && !busy('next'), '慢响应期间曲目信息未更新');
    },
    function () {
      check(actions(10) === 'next,previous,pause' && !sample.playing && !busy('toggle'), '连续切歌和暂停乱序或漏发');
      e('toggle').click(); e('toggle').click(); e('toggle').click();
      ready();
    },
    function () {
      check(actions(13) === 'play' && sample.playing && !busy('toggle'), '播放三连点没有合并为最终选择');
      rejectControl = true;
      e('toggle').click(); e('next').click();
    },
    function () {
      ready();
      check(actions(14) === 'pause' && !busy('next') && !busy('toggle') && e('toggle').getAttribute('aria-label') === '暂停',
        '拒绝后仍继续执行、未回退或按钮未复原');
      rejectControl = false;
      e('queueButton').click();
    },
    function () {
      var list = e('queueTracks').children;
      list[2].querySelector('button').click(); list[2].querySelector('button').click();
      check(list[2].querySelector('button').getAttribute('aria-busy') === 'true', '队列最终点选未标记');
    },
    function () {
      check(actions(15) === 'queue' && JSON.parse(writes[15][2]).index === 2, '连点同一行重复发送');
      e('next').click(); e('previous').click();
      window.dispatchEvent(new Event('pagehide')); window.dispatchEvent(new Event('pageshow'));
    },
    function () {
      check(actions(16) === 'next' && !busy('previous') && !busy('next'), '页面恢复后继续发送旧指令');
      e('next').click(); e('toggle').click();
      sample.platform = 'netease'; sample.target = 'n2'; sample.player = '网易云音乐';
      window.dispatchEvent(new Event('online'));
    },
    function () {
      check(e('modeControl').hidden && e('volumeControl').hidden && e('volumePanel').hidden, '切换平台没有清除 QQ 设置');
      e('modeButton').click(); e('volumeButton').click();
      check(actions(17) === 'next' && writes[17][1] === 'q' && e('volumePanel').hidden && !busy('toggle'),
        'QQ 设置或排队动作误发到网易云');
      sample.platform = 'qq'; sample.target = 'q2'; sample.player = 'QQ 音乐';
      sample.queue = {revision:'batch', current:1}; sample.key = 'start'; qqMode = 'order'; controlDelay = 30;
      window.dispatchEvent(new Event('online'));
    },
    function () {
      check(e('queuePanel').hidden && e('modeButton').title.indexOf('顺序播放') === 0, '关闭列表后未确认顺序播放');
      controlDelay = 560;
      e('next').click();
      check(actions(18) === 'next' && writes[18].skipId, '单点未在点击事件内发出');
      controlDelay = 30;
      e('next').click(); e('next').click();
      check(busy('next') && !e('next').disabled && actions(18) === 'next', '后续连点逐条切歌');
      sample.queue.current = 2; sample.key = 'adjacent'; sample.title = '首击过渡曲目';
      window.dispatchEvent(new Event('online'));
      setTimeout(function () { adjacentFlashed = e('title').textContent === sample.title; }, 70);
    },
    function () {
      var body = JSON.parse(writes[19][2]);
      check(!adjacentFlashed && e('title').textContent === '首击过渡曲目', '连点中闪现过渡曲目或确认后没有恢复实况');
      check(actions(18) === 'next,skip' && writes[19][1] === 'q2' && body.delta === 3 && body.index === 1 &&
        writes[18].skipId === writes[19].skipId && body.revision === 'batch' && body.key === 'start' &&
        !busy('next'), '未在首击完成前按原始行号直达');
      e('previous').click(); e('previous').click();
      check(actions(20) === 'previous' && writes[20].skipId !== writes[18].skipId, '反向首击未独立发送');
    },
    function () {
      check(actions(20) === 'previous,skip' && JSON.parse(writes[21][2]).delta === -2, '向前连点未合并或迟到回执干扰了新操作');
      e('next').click();
      check(actions(22) === 'next', '单击仍然等待连点');
    },
    function () {
      check(actions(22) === 'next', '单击重复投递');
      e('next').click(); e('next').click();
      sample.queue.revision = 'changed'; window.dispatchEvent(new Event('online'));
    },
    function () {
      check(!busy('next') && actions(23) === 'next', '队列过期仍然点歌');
      e('next').click(); e('next').click(); window.dispatchEvent(new Event('pagehide'));
      qqMode = 'shuffle'; window.dispatchEvent(new Event('pageshow'));
    },
    function () {
      check(actions(24) === 'next' && e('modeButton').title.indexOf('随机播放') === 0, '挂起后还在跳转或未读取真实模式');
      e('next').click(); e('next').click(); e('next').click();
    },
    function () {
      check(actions(25) === 'next,next,next' && !writes[25].skipId, '随机播放应完全交给 QQ');
      qqMode = 'single'; window.dispatchEvent(new Event('pageshow'));
    },
    function () {
      e('previous').click(); e('previous').click();
    },
    function () {
      check(actions(28) === 'previous,previous' && !writes[28].skipId, '单曲循环不应按队列计算');
      e('queueButton').click();
    },
    function () {
      var list = e('queueTracks').children;
      controlDelay = 210; rejectControl = true;
      list[2].querySelector('button').click();
      controlDelay = 620; rejectControl = false;
      list[0].querySelector('button').click();
      check(actions(30) === 'queue,queue', '旧点选未返回时新点选没有立即送达');
      var first = JSON.parse(writes[30][2]), last = JSON.parse(writes[31][2]);
      check(first.client && first.client === last.client && first.sequence < last.sequence &&
        first.index === 2 && last.index === 0, '点选顺序标识错误');
    },
    function () {
      var list = e('queueTracks').children;
      check(list[0].querySelector('button').getAttribute('aria-busy') === 'true' &&
        list[2].querySelector('button').getAttribute('aria-busy') !== 'true', '旧失败回执清掉了新点选');
      controlDelay = 30;
      list[2].querySelector('button').click();
      check(actions(30) === 'queue,queue,queue' && JSON.parse(writes[32][2]).index === 2 &&
        JSON.parse(writes[32][2]).sequence > JSON.parse(writes[31][2]).sequence, '改选后点回原行被吞掉');
    },
    function () {
      check(!e('queueTracks').querySelector('[aria-busy=true]') && actions(30) === 'queue,queue,queue',
        '旧成功回执重放了点歌或未恢复按钮');
      sample.platform = 'netease'; sample.player = '网易云音乐'; sample.target = 'n3';
      sample.nativeSettings = true; qqMode = 'cycle'; qqVolume = 63;
      window.dispatchEvent(new Event('online'));
    },
    function () {
      check(!e('volumeControl').hidden && e('modeButton').title.indexOf('列表循环') === 0, '未显示网易云原生模式');
      check(e('modeSingle').getAttribute('display') === 'none' && e('modeLoop').getAttribute('display') === 'inline',
        '列表循环图标错误');
      e('modeButton').click(); e('volumeButton').click();
    },
    function () {
      check(e('volumeValue').textContent === '63%' && actions(33) === '', '网易云模式只读或音量起点错误');
      var range = e('volumeRange');
      range.value = '47'; range.oninput();
      check(e('volumeValue').textContent === '47%', '网易云滑动预览丢失整数精度');
    },
    function () {
      check(actions(33) === '', '网易云拖动中发出了中间音量');
      e('volumeRange').onchange();
    },
    function () {
      check(actions(33) === 'volume' && writes[33][1] === 'n3' && writes[33][2] === '47', '网易云音量提交错误');
      window.Image = function () {
        var img = document.createElement('img');
        Object.defineProperty(img, 'src', {set:function (url) { artRequests.push({image:img, url:url}); }});
        return img;
      };
      artTrack('original');
    },
    function () {
      check(artRequests.length === 1 && artRequests[0].url === '/art/original?size=1024', '网易云仍使用旧封面地址');
      artTrack('new');
    },
    function () {
      check(artRequests.length === 2 && artRequests[1].url === '/art/new?size=1024', '没有请求新曲封面');
      finishImage(1, 100);
      finishImage(0, 1024);
      check(e('cover') === artRequests[1].image, '上一首迟到的高清图覆盖了当前歌曲');
      artTrack('new');
    },
    function () {
      check(artRequests.length === 2 && !e('cover').hidden, '重复请求或隐藏了临时封面');
      Date.now = function () { return realNow() + 31000; };
      artTrack('new');
    },
    function () {
      check(artRequests.length === 3 && artRequests[2].url === artRequests[1].url, '未重试高清图');
      artRequests[2].image.onerror();
      check(e('cover') === artRequests[1].image && !e('cover').hidden, '重试失败丢失了已有封面');
      Date.now = function () { return realNow() + 42000; };
      artTrack('new');
    },
    function () {
      check(artRequests.length === 4, '离线重连后没有再次加载');
      finishImage(3, 1024);
      check(e('cover') === artRequests[3].image && e('cover').naturalWidth === 1024, '高清图未替换小图');
      Date.now = realNow;
      e('next').click();
      check(actions(34) === 'next', '网易云首击未在点击时发送');
      e('next').click(); e('next').click();
      check(!e('notice').hidden && e('notice').textContent.indexOf('只发送了第一次') >= 0, '顺序连点没有说明实际执行范围');
    },
    function () {
      check(actions(34) === 'next', '网易云顺序连点退化为逐首跳转');
      sample.playing = false; sample.position = 2;
      qqMode = 'shuffle';
      window.dispatchEvent(new Event('pagehide')); window.dispatchEvent(new Event('pageshow'));
    },
    function () {
      check(e('current').textContent === '第一句' && e('modeButton').title.indexOf('随机播放') === 0, '唤醒后未同步实际歌词和模式');
      e('previous').click(); e('previous').click();
      artTrack('without-cover');
    },
    function () {
      check(actions(35) === 'previous,previous', '网易云随机播放应由原生接口选择歌曲');
      check(e('cover').hidden, '新曲加载期间仍然显示上一首封面');
      sample.mid = 'late'; artTrack('late');
    },
    function () {
      check(savedLyricResponse, '第一首歌词请求未发出');
      sample.mid = 'other'; artTrack('other');
    },
    function () {
      sample.mid = 'late'; sample.position = 9.05; sample.playing = true; sample.playbackRate = 0;
      artTrack('late');
    },
    function () {
      savedLyricResponse();
      check(e('current').textContent === '重新回到第一首', '旧歌词覆盖新歌词或播放时钟尚未启动就滚到下一句');
      sample.playbackRate = 1; sample.position = 10;
    },
    function () {
      check(e('current').textContent === '下一句', '媒体时钟启动后未及时同步歌词');
      holdMode = true; qqMode = 'cycle';
      window.dispatchEvent(new Event('pagehide')); window.dispatchEvent(new Event('pageshow'));
    },
    function () {
      check(releaseMode && e('modeButton').title === '读取播放模式', '未复现唤醒后等待模式回读');
      e('next').click();
      check(actions(37) === 'next' && !writes[37].skipId, '只读队列下网易云首击延迟或携带了合并标识');
      e('next').click();
      releaseMode();
      e('next').click();
    },
    function () {
      check(actions(37) === 'next', '模式回读前后连点变成了逐首跳转');
      if (e('volumePanel').hidden) { e('volumeButton').click(); }
    },
    function () {
      var range = e('volumeRange');
      check(e('volumeValue').textContent === '47%', '网易云连续调节起点错误');
      controlDelay = 100;
      range.value = '0'; range.onchange();
      range.value = '47'; range.onchange();
      range.value = '39'; range.onchange();
      check(actions(38) === 'volume' && writes[38][2] === '0', '静音请求尚未回读就又发送了音量');
      check(e('volumeValue').textContent === '39%', '连续调节预览丢失最后的整数目标');
    },
    function () {
      check(actions(38) === 'volume,volume' && writes[39][2] === '39' &&
        e('volumeValue').textContent === '39%' && !busy('volumeButton'), '静音后未按新起点提交最终音量');
      netModeWritable = true; failMode = false; qqMode = 'cycle'; controlDelay = 45;
      window.dispatchEvent(new Event('pagehide')); window.dispatchEvent(new Event('pageshow'));
    },
    function () {
      check(e('modeButton').title.indexOf('轻点切换到单曲循环') > 0, '未按网易云的四档顺序预览');
      e('modeButton').click(); e('modeButton').click(); e('modeButton').click();
      check(actions(40) === 'mode' && e('modeButton').title.indexOf('顺序播放') === 0, '模式在途重复投递或预览错误');
    },
    function () {
      check(writes.slice(40).map(function (w) { return w[2]; }).join(',') === 'single,shuffle,order' &&
        !busy('modeButton') && qqMode === 'order', '连续模式切换没有逐次核对原生结果');
      e('modeButton').click();
    },
    function () {
      check(qqMode === 'cycle' && !busy('modeButton') && writes.length === 44, '网易云未回到列表循环');
      qqVolume = 63;
      if (e('volumePanel').hidden) { e('volumeButton').click(); }
    },
    function () {
      var range = e('volumeRange');
      check(e('volumeValue').textContent === '63%', '静音前音量读取有误');
      range.value = '0'; range.onchange();
      range.value = '63'; range.onchange();
      check(e('volumeValue').textContent === '63%' && actions(44) === 'volume', '静音在途时丢失原始音量');
    },
    function () {
      check(writes[44][2] === '0' && writes[45][2] === '63' && qqVolume === 63 && !busy('volumeButton'),
        '未准确恢复静音前的非整档音量');
      e('volumeRange').value = '0'; e('volumeRange').onchange();
    },
    function () {
      check(qqVolume === 0 && !busy('volumeButton'), '原生静音未确认');
      window.dispatchEvent(new Event('pagehide')); window.dispatchEvent(new Event('pageshow'));
    },
    function () { e('volumeButton').click(); },
    function () {
      var range = e('volumeRange');
      range.value = '63'; range.onchange();
      check(writes[47][2] === '63' && e('volumeValue').textContent === '63%', '唤醒后未采用网易云记住的音量');
      sample.queue = {revision:'net-direct', current:0, merge:true};
      sample.key = 'net-song-1'; sample.title = '第一首'; sample.mid = '1';
      qqMode = 'cycle'; controlDelay = 35;
      window.dispatchEvent(new Event('online'));
    },
    function () { e('queueButton').click(); },
    function () {
      var rows = e('queueTracks').children;
      check(rows.length === 3 && rows[0].querySelector('button') && !rows[1].querySelector('button') &&
        rows[2].querySelector('button'), '网易云没有按真实可用行开放点歌');
      check(e('queueCount').textContent === '3 首 · 可点播 2 首' && e('queuePanel').classList.contains('nativeQueue'),
        '网易云没有标出可点播范围');
      unchangedRow = rows[2];
      netChoices = [1, 2];
      rows[2].querySelector('button').click();
      check(writes[48] && JSON.parse(writes[48][2]).index === 2 && actions(48) === 'queue',
        '网易云非相邻点歌未一次直达');
    },
    function () {
      var rows = e('queueTracks').children;
      check(rows[2] === unchangedRow && rows[0].getAttribute('aria-current') === 'true' &&
        !rows[0].querySelector('button') && rows[1].querySelector('button'), '可用行变化重绘了整张列表或丢失高亮');
      e('closeQueue').click();
      e('next').click(); e('next').click(); e('next').click();
      check(actions(49) === 'next', '网易云首击未立即发送或连续逐条请求');
      sample.queue.current = 1; sample.key = 'net-song-2';
    },
    function () {
      check(actions(49) === 'next,skip' && writes[49].skipId && writes[49].skipId === writes[50].skipId &&
        JSON.parse(writes[50][2]).delta === 3 && JSON.parse(writes[50][2]).index === 0, '网易云未合并顺序三连点');
      sample.positionKnown = false; sample.position = 0; sample.playing = false;
      window.dispatchEvent(new Event('online'));
    },
    function () {
      check(e('elapsed').textContent === '--:--' && e('thumb').hidden && !e('toggle').disabled &&
        e('current').textContent === '恢复播放后同步歌词', '进度缺失时误报零秒、误显示歌词或禁用了播放');
      delete sample.positionKnown; sample.position = 12;
      window.dispatchEvent(new Event('online'));
    },
    function () {
      check(e('elapsed').textContent === '0:12' && !e('thumb').hidden, '恢复真实进度后滑块未同步');
      netChoices = [0, 1, 2]; sample.queue.size = 3; sample.queue.current = 2;
      sample.title = '原曲'; sample.key = 'net-song-3'; sample.mid = '3';
      window.dispatchEvent(new Event('online'));
    },
    function () {
      e('next').click(); e('next').click();
      sample.queue.current = 0; sample.title = '第一首'; sample.key = 'net-song-1'; sample.mid = '1';
      window.dispatchEvent(new Event('online'));
    },
    function () {
      check(actions(51) === 'next,skip' && JSON.parse(writes[52][2]).index === 2,
        '网易云列表循环在末尾未合并连点');
      e('queueButton').click();
    },
    function () {
      controlDelay = 780;
      var buttons = e('queueTracks').getElementsByTagName('button');
      check(buttons.length === 3, '完整队列没有开放全部可选行');
      buttons[1].click(); buttons[2].click();
      var first = JSON.parse(writes[53][2]), last = JSON.parse(writes[54][2]);
      check(actions(53) === 'queue,queue' && first.client === last.client && first.sequence < last.sequence,
        '网易云改选顺序丢失');
      sample.queue.locating = {index:2, done:1, total:2};
      sample.title = '途经曲'; sample.key = 'net-song-2'; sample.mid = '2';
      window.dispatchEvent(new Event('online'));
    },
    function () {
      check(e('title').textContent === '第一首' && e('notice').textContent.indexOf('第 3 首') >= 0 &&
        !e('notice').hidden, '定位时未保留原曲或漏掉进度提示');
      controlDelay = 40;
      delete sample.queue.locating;
      e('toggle').click();
      check(actions(53) === 'queue,queue,pause' && e('notice').hidden, '暂停未立即打断选曲');
    },
    function () {
      check(e('toggle').getAttribute('aria-label') === '播放' && !busy('toggle') && e('notice').hidden,
        '被打断的点歌回执又触发了播放');
      e('closeQueue').click();
      controlDelay = 850;
      e('next').click(); e('next').click(); e('next').click();
      check(e('toggle').getAttribute('aria-label') === '暂停', '从暂停开始连点后不能中止定位');
    },
    function () {
      check(actions(56) === 'next,skip', '连点没有进入定位');
      controlDelay = 35;
      e('toggle').click();
      check(actions(56) === 'next,skip,pause', '暂停未立即打断连点定位');
    },
    function () {
      check(!busy('next') && !busy('toggle') && e('toggle').getAttribute('aria-label') === '播放',
        '连点打断后页面状态错误');
      finish('通过 WebKit 点歌、定位打断、只读行、顺序连点、过期回执、平台隔离、整数音量、模式与封面回归');
    }
  ];
  function step() {
    if (!steps.length) { return; }
    setTimeout(function () { try { steps.shift()(); step(); } catch (err) { finish('失败 ' + err.message); } }, 400);
  }
  step();
}
