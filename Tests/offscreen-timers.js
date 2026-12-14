// 仅供离屏 WebKit 测试。没有可见窗口时 WebKit 会暂停定时器。
// 通过测试宿主按实际时间回调。生产网页不加载此文件。
(function () {
  Object.defineProperty(document, 'hidden', { configurable: true, get: function () { return false; } });
  var callbacks = {}, next = 0;
  function schedule(fn, delay, repeat) {
    var key = ++next;
    function send() { window.webkit.messageHandlers.fixtureTimer.postMessage([key, Number(delay) || 0]); }
    callbacks[key] = function () {
      if (!repeat) { delete callbacks[key]; }
      fn();
      if (repeat && callbacks[key]) { send(); }
    };
    send();
    return key;
  }
  window.fireFixtureTimer = function (key) { if (callbacks[key]) { callbacks[key](); } };
  window.setTimeout = function (fn, ms) { return schedule(fn, ms, false); };
  window.setInterval = function (fn, ms) { return schedule(fn, ms, true); };
  window.clearTimeout = window.clearInterval = function (key) { delete callbacks[key]; };
}());
