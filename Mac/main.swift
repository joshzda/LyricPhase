import AppKit
import ApplicationServices
import SystemConfiguration

private let qqID = "com.tencent.QQMusicMac"

func attribute(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, key as CFString, &value) == .success ? value : nil
}

// 后台播放器也可响应。始终传入本机来源和 QQ 音乐的 bundle ID。
private let mediaRemote = dlopen("/System/Library/PrivateFrameworks/MediaRemote.framework/MediaRemote", RTLD_LAZY)
private func seekQQMusic(to seconds: Double) -> String {
    typealias Completion = @convention(block) (UInt32, NSArray?) -> Void
    typealias Send = @convention(c) (UInt32, NSDictionary, AnyObject, NSString, UInt32, DispatchQueue, @escaping Completion) -> Bool
    typealias LocalOrigin = @convention(c) () -> Unmanaged<AnyObject>?
    guard let framework = mediaRemote,
          let sendSymbol = dlsym(framework, "MRMediaRemoteSendCommandToApp"),
          let originSymbol = dlsym(framework, "MRMediaRemoteGetLocalOrigin"),
          let positionSymbol = dlsym(framework, "kMRMediaRemoteOptionPlaybackPosition"),
          let origin = unsafeBitCast(originSymbol, to: LocalOrigin.self)()?.takeUnretainedValue()
    else { return "当前 macOS 无法定向调整 QQ 音乐进度" }
    let key = positionSymbol.assumingMemoryBound(to: NSString.self).pointee
    let done = DispatchSemaphore(value: 0)
    var accepted = false
    let send = unsafeBitCast(sendSymbol, to: Send.self)
    guard send(24, [key: seconds], origin, qqID as NSString, 0, .global(), { error, statuses in
        accepted = error == 0 && (statuses as? [NSNumber] ?? []).allSatisfy { $0.intValue == 0 }
        done.signal()
    }) else { return "QQ 音乐未接受进度调整" }
    guard done.wait(timeout: .now() + 3) == .success else { return "QQ 音乐未确认进度调整" }
    return accepted ? "ok" : "QQ 音乐未接受进度调整"
}

private func qqVolume() -> Int? {
    CFPreferencesAppSynchronize(qqID as CFString)
    guard let number = CFPreferencesCopyAppValue("volume" as CFString, qqID as CFString) as? NSNumber,
          (0.0...1.0).contains(number.doubleValue) else { return nil }
    return Int((number.doubleValue * 100).rounded())
}

private func setQQVolume(_ target: Int, from start: Int, using item: AXUIElement) -> String {
    var current = start
    // 此版 QQ 音乐的菜单每档 10 个百分点，手动拖过的音量可能从 59% 等中间值起步。
    var step = 10
    let direction = target > start ? 1 : -1
    let deadline = ProcessInfo.processInfo.systemUptime + 3.5
    while direction * (target - current) > 0 && ProcessInfo.processInfo.systemUptime < deadline {
        let distance = abs(target - current)
        let nextDistance = min(step, direction > 0 ? 100 - current : current)
        if distance * 2 < nextDistance { break }
        guard AXUIElementPerformAction(item, "AXPress" as CFString) == .success else { return "QQ 音乐未执行音量调整" }
        // 菜单按档位调节。每次等播放器上报新值，避免重复发指令。
        let waitUntil = min(deadline, ProcessInfo.processInfo.systemUptime + 0.7)
        var next = current
        repeat {
            Thread.sleep(forTimeInterval: 0.025)
            guard let value = qqVolume() else { return "无法读取 QQ 音乐音量" }
            next = value
        } while next == current && ProcessInfo.processInfo.systemUptime < waitUntil
        guard direction * (next - current) > 0 else { return "QQ 音乐未确认音量调整" }
        step = abs(next - current)
        current = next
    }
    if ProcessInfo.processInfo.systemUptime >= deadline && direction * (target - current) > 0 {
        return "QQ 音乐音量调整超时"
    }
    return String(current)
}

private func children(_ element: AXUIElement) -> [AXUIElement] {
    return attribute(element,"AXChildren") as? [AXUIElement] ?? []
}

private func playbackMode(in menu: AXUIElement, advance: Bool) -> String {
    let modes = [("order", ["顺序播放","Sequential Play","Play in Order"]),
                 ("single", ["单曲循环","Repeat One","Repeat Song"]),
                 ("shuffle", ["随机播放","Shuffle","Shuffle Play"])]
    let entries = children(menu).flatMap(children)
    let choices = modes.compactMap { (name, labels) -> (String, AXUIElement)? in
        guard let item = entries.first(where: { labels.contains(attribute($0, "AXTitle") as? String ?? "") })
        else { return nil }
        return (name, item)
    }
    func selected() -> Int? {
        return choices.firstIndex { !(attribute($0.1, "AXMenuItemMarkChar") as? String ?? "").isEmpty }
    }
    guard let index = selected() else { return "无法读取 QQ 音乐当前播放模式" }
    if !advance { return choices[index].0 }
    let next = (index + 1) % choices.count
    guard next != index, AXUIElementPerformAction(choices[next].1, "AXPress" as CFString) == .success
    else { return "QQ 音乐未切换播放模式" }
    return choices[next].0
}

private func playQueueSong(_ id: Int64, in app: NSRunningApplication) -> String {
    guard !app.isTerminated, let bundle = app.bundleURL,
          let url = URL(string: "qqmusicmac://cmd_count==1&&cmd_0==playsong&&id_0==\(id)")
    else { return "QQ 音乐暂时无法接收静默点歌指令" }

    // 只把播放链接交给已运行的 QQ 音乐，后台服务会核对实际播放结果。
    let configuration = NSWorkspace.OpenConfiguration()
    configuration.activates = false
    configuration.addsToRecentItems = false
    configuration.promptsUserIfNeeded = false
    let pid = app.processIdentifier
    let delivered = DispatchSemaphore(value: 0)
    NSWorkspace.shared.open([url], withApplicationAt: bundle, configuration: configuration) { target, error in
        if error == nil && target?.processIdentifier == pid { delivered.signal() }
    }
    return delivered.wait(timeout: .now() + 2) == .success ? "ok" : "QQ 音乐未接收静默点歌指令"
}

func press(_ command: String) -> String {
    if command.hasPrefix("queue-play ") {
        guard let songID = Int64(command.dropFirst(11)), songID > 0 else { return "歌曲编号无效" }
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: qqID).first
        else { return "请先在 Mac 打开 QQ 音乐" }
        return playQueueSong(songID, in: app)
    }
    guard AXIsProcessTrusted() else { return "在 Mac 菜单中点击「授权播放控制」" }
    guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: qqID).first else { return "请先在 Mac 打开 QQ 音乐" }
    var action = command
    var volumeChange: (target: Int, start: Int)?
    if command == "volume" || command.hasPrefix("volume ") {
        guard let level = qqVolume() else { return "无法读取 QQ 音乐音量" }
        if command == "volume" { return String(level) }
        guard let target = Int(command.dropFirst(7)), (0...100).contains(target) else { return "音量无效" }
        if target == level { return String(level) }
        action = target > level ? "louder" : "quieter"
        volumeChange = (target, level)
    }
    if command.hasPrefix("seek "), let seconds = Double(command.dropFirst(5)), seconds.isFinite, seconds >= 0 {
        return seekQQMusic(to: seconds)
    }
    let element = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(element, 2)
    let isMode = command == "mode" || command == "mode-next"
    let labels = ["mode":["播放模式","Play Mode","Playback Mode"],
                  "louder":["音量加","Volume Up","Increase Volume"], "quieter":["音量减","Volume Down","Decrease Volume"],
                  "next":["下一首","Next","Next Track"], "previous":["上一首","Previous","Previous Track"],
                  "play":["播放","继续播放","Play","Resume"], "pause":["暂停","Pause"]]
    guard let wanted = labels[isMode ? "mode" : action], let raw = attribute(element,"AXMenuBar") else { return "无法读取 QQ 音乐菜单" }
    for top in children(raw as! AXUIElement) {
        guard ["播放控制","Playback","Controls"].contains(attribute(top,"AXTitle") as? String ?? "") else { continue }
        let items = children(top).flatMap(children)
        for item in items where wanted.contains(attribute(item,"AXTitle") as? String ?? "") {
            if isMode { return playbackMode(in: item, advance: command == "mode-next") }
            if let change = volumeChange { return setQQVolume(change.target, from: change.start, using: item) }
            return AXUIElementPerformAction(item,"AXPress" as CFString) == .success ? "ok" : "QQ 音乐未执行该操作"
        }
        if let opposite = ["play":"pause", "pause":"play"][command], let names = labels[opposite],
           items.contains(where: { names.contains(attribute($0,"AXTitle") as? String ?? "") }) { return "ok" }
    }
    return "当前版本的 QQ 音乐未提供对应菜单"
}

func addresses() -> [String] {
    var head: UnsafeMutablePointer<ifaddrs>?
    guard getifaddrs(&head) == 0, let head = head else { return [] }
    defer { freeifaddrs(head) }
    var addresses: [String] = []
    for p in sequence(first: head, next: { $0.pointee.ifa_next }) {
        let it = p.pointee
        guard let addr = it.ifa_addr, addr.pointee.sa_family == UInt8(AF_INET),
              String(cString: it.ifa_name).hasPrefix("en") else { continue }
        var buf = [CChar](repeating:0,count:Int(NI_MAXHOST))
        if getnameinfo(addr,socklen_t(addr.pointee.sa_len),&buf,socklen_t(buf.count),nil,0,NI_NUMERICHOST) == 0 {
            addresses.append(String(cString:buf))
        }
    }
    return addresses
}

private func menuBarIcon() -> NSImage {
    let image = NSImage(size: NSSize(width: 18, height: 18), flipped: false) { _ in
        NSColor.black.set()
        // 与歌词页 .signal 的柱宽、间距和高度一致。
        let heights: [CGFloat] = [8, 18, 13, 6]
        for (index, height) in heights.enumerated() {
            let bar = NSRect(x: CGFloat(index * 5), y: (18 - height) / 2, width: 3, height: height)
            NSBezierPath(rect: bar).fill()
        }
        return true
    }
    image.isTemplate = true
    return image
}

final class Assistant: NSObject, NSApplicationDelegate, NSMenuDelegate {
    var item: NSStatusItem!
    var server: Process?
    private var starting: Process?
    private var copyFeedback: DispatchWorkItem?
    private(set) var port: Int = {
        let saved = UserDefaults.standard.integer(forKey: "serverPort")
        return (1...65535).contains(saved) ? saved : 8765
    }()
    var status = "正在启动"
    let pin = String(format:"%06d",Int.random(in:0..<1000000))
    var url: String { "http://" + ((SCDynamicStoreCopyLocalHostName(nil) as String?).map { $0 + ".local" } ?? addresses().first ?? "localhost") + ":\(port)/" }

    func applicationDidFinishLaunching(_ notification: Notification) {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.button?.image = menuBarIcon()
        item.button?.toolTip = "LyricPhase"
        item.button?.setAccessibilityLabel("LyricPhase")
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        start(on: port)
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        func add(_ label: String, _ action: Selector? = nil) {
            menu.addItem(withTitle:label, action:action, keyEquivalent:"").target = self
        }
        add(status)
        if server?.isRunning == true {
            add("配对码  " + pin)
            var listed = Set<String>()
            for address in [url] + addresses().map({ "http://\($0):\(port)/" }) where listed.insert(address).inserted {
                let entry = menu.addItem(withTitle: "复制  " + address, action: #selector(copyAddress(_:)), keyEquivalent: "")
                entry.target = self
                entry.representedObject = address
            }
            add("在本机打开", #selector(openPage))
        }
        menu.addItem(.separator())
        add("设置…", #selector(settings))
        if !AXIsProcessTrusted() {
            add("授权播放控制", #selector(authorize))
        }
        add("退出 LyricPhase", #selector(quit))
    }

    @objc func settings() {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "LyricPhase 设置"
        if let url = Bundle.main.url(forResource: "LyricPhase", withExtension: "svg"),
           let icon = NSImage(contentsOf: url) {
            icon.size = NSSize(width: 64, height: 64)
            alert.icon = icon
        }
        alert.informativeText = "默认端口为 8765。更改后，请在 iPad 上打开菜单中的新地址。"
        let field = NSTextField(string: String(port))
        field.widthAnchor.constraint(equalToConstant: 92).isActive = true
        field.setAccessibilityLabel("局域网服务端口")
        let permission: NSView
        if AXIsProcessTrusted() {
            permission = NSTextField(labelWithString: "已授权")
        } else {
            permission = NSButton(title: "授权播放控制…", target: self, action: #selector(authorize))
        }
        let grid = NSGridView(views: [
            [NSTextField(labelWithString: "局域网端口"), field],
            [NSTextField(labelWithString: "QQ 音乐播放控制"), permission]
        ])
        grid.columnSpacing = 16
        grid.rowSpacing = 12
        grid.xPlacement = .leading
        grid.yPlacement = .center
        grid.setFrameSize(grid.fittingSize)
        alert.accessoryView = grid
        alert.addButton(withTitle: "保存")
        alert.addButton(withTitle: "取消").keyEquivalent = "\u{1b}"
        alert.window.initialFirstResponder = field
        while alert.runModal() == .alertFirstButtonReturn {
            let text = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            if !text.isEmpty, text.utf8.allSatisfy({ (48...57).contains($0) }),
               let requested = Int(text), (1...65535).contains(requested) {
                start(on: requested, notifyFailure: true)
                return
            }
            alert.informativeText = "请输入 1 到 65535 之间的整数。"
            field.selectText(nil)
        }
    }

    @objc func authorize() {
        _ = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt":true] as CFDictionary)
    }
    @objc func copyAddress(_ entry: NSMenuItem) {
        guard let address = entry.representedObject as? String else { return }
        let clipboard = NSPasteboard.general
        clipboard.clearContents()
        guard clipboard.setString(address, forType: .string) else {
            let alert = NSAlert()
            alert.messageText = "地址复制失败，请重试"
            alert.runModal()
            return
        }
        copyFeedback?.cancel()
        let button = item.button
        button?.image = NSImage(systemSymbolName: "checkmark", accessibilityDescription: "地址已复制")
        button?.toolTip = "地址已复制"
        button?.setAccessibilityLabel("LyricPhase，地址已复制")
        let restore = DispatchWorkItem {
            button?.image = menuBarIcon()
            button?.toolTip = "LyricPhase"
            button?.setAccessibilityLabel("LyricPhase")
        }
        copyFeedback = restore
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5, execute: restore)
    }
    @objc func openPage() { if let u = URL(string:url) { NSWorkspace.shared.open(u) } }
    @objc func quit() { NSApp.terminate(nil) }
    func applicationWillTerminate(_ notification: Notification) {
        for process in [starting, server].compactMap({ $0 }) where process.isRunning { process.terminate() }
    }

    func start(on requested: Int, notifyFailure: Bool = false) {
        if let pending = starting, pending.isRunning { pending.terminate() }
        starting = nil
        if server?.isRunning == true && requested == port {
            status = "遥控页已就绪"
            return
        }
        guard let resources = Bundle.main.resourceURL else { return }
        let process = Process(), output = Pipe(), input = Pipe()
        let defaults = UserDefaults.standard
        let token = defaults.string(forKey:"pairToken") ?? (UUID().uuidString + UUID().uuidString)
        defaults.set(token,forKey:"pairToken")
        var env = ProcessInfo.processInfo.environment
        env["GRAIN_DEVICE"] = Host.current().localizedName ?? "Mac"
        env["GRAIN_PIN"] = pin
        env["GRAIN_TOKEN"] = token
        env["GRAIN_PORT"] = String(requested)
        let runtime = resources.appendingPathComponent("Runtime")
        #if arch(arm64)
        let python = runtime.appendingPathComponent("python-arm64/bin/python3.13")
        #else
        let python = runtime.appendingPathComponent("python-x86_64/bin/python3.13")
        #endif
        env["GRAIN_MEDIA_CONTROL"] = runtime.appendingPathComponent("media/bin/media-control").path
        env["SSL_CERT_FILE"] = env["SSL_CERT_FILE"] ?? "/etc/ssl/cert.pem"
        process.environment = env
        process.executableURL = python
        process.arguments = ["-EsBu", resources.appendingPathComponent("Bridge/server.py").path]
        process.standardInput = input
        process.standardOutput = output
        func failed(_ reason: String) {
            guard self.starting === process else { return }
            self.starting = nil
            self.status = self.server?.isRunning == true ? "遥控页已就绪" : reason
            if notifyFailure {
                let alert = NSAlert()
                alert.messageText = reason
                alert.informativeText = self.server?.isRunning == true
                    ? "当前服务继续使用端口 \(self.port)。请在设置中选择其他端口。"
                    : "请在设置中选择其他端口后重试。"
                alert.runModal()
            }
        }
        starting = process
        status = server?.isRunning == true ? "正在切换到端口 \(requested)" : "正在启动端口 \(requested)"
        do { try process.run() } catch { failed("无法启动内置服务"); return }
        DispatchQueue.global().async {
            var buffer = Data()
            while true {
                let chunk = output.fileHandleForReading.availableData
                if chunk.isEmpty {
                    DispatchQueue.main.async {
                        if self.server === process {
                            self.server = nil
                            self.status = "遥控服务已停止，可在设置中重新启动"
                        } else {
                            failed("端口 \(requested) 上的遥控服务未能启动")
                        }
                    }
                    break
                }
                buffer.append(chunk)
                while let end = buffer.firstIndex(of:10) {
                    let line = String(decoding:buffer[..<end],as:UTF8.self)
                    buffer.removeSubrange(...end)
                    let parts = line.split(separator:" ",maxSplits:2).map(String.init)
                    if parts.first == "command", parts.count == 3 {
                        let result = press(parts[2])
                        try? input.fileHandleForWriting.write(contentsOf:Data((parts[1]+" "+result+"\n").utf8))
                    } else if line == "ready" {
                        DispatchQueue.main.async {
                            guard self.starting === process, process.isRunning else { return }
                            let old = self.server
                            self.server = process
                            self.starting = nil
                            self.port = requested
                            defaults.set(requested, forKey: "serverPort")
                            self.status = "遥控页已就绪"
                            if let old = old, old.isRunning { old.terminate() }
                        }
                    } else if line.hasPrefix("error ") {
                        DispatchQueue.main.async { failed(String(line.dropFirst(6))) }
                    }
                }
            }
        }
    }
}
let application = NSApplication.shared
let assistant = Assistant()
application.setActivationPolicy(.accessory)
application.delegate = assistant
application.run()
