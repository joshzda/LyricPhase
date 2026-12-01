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

func press(_ command: String) -> String {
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
        let strokes = NSBezierPath()
        strokes.lineWidth = 2
        strokes.lineCapStyle = .round
        strokes.lineJoinStyle = .round
        strokes.move(to: NSPoint(x: 2, y: 12))
        strokes.line(to: NSPoint(x: 8, y: 12))
        strokes.move(to: NSPoint(x: 2, y: 8))
        strokes.line(to: NSPoint(x: 6, y: 8))
        strokes.move(to: NSPoint(x: 12, y: 5))
        strokes.line(to: NSPoint(x: 12, y: 15))
        strokes.line(to: NSPoint(x: 16, y: 12))
        strokes.stroke()
        NSBezierPath(ovalIn: NSRect(x: 7, y: 2, width: 6, height: 5)).fill()
        return true
    }
    image.isTemplate = true
    return image
}

final class Assistant: NSObject, NSApplicationDelegate, NSMenuDelegate {
    var item: NSStatusItem!
    var server: Process?
    var status = "正在启动"
    let pin = String(format:"%06d",Int.random(in:0..<1000000))
    var url: String { "http://" + ((SCDynamicStoreCopyLocalHostName(nil) as String?).map { $0 + ".local" } ?? addresses().first ?? "localhost") + ":8765/" }

    func applicationDidFinishLaunching(_ notification: Notification) {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.button?.image = menuBarIcon()
        item.button?.toolTip = "LyricPhase"
        item.button?.setAccessibilityLabel("LyricPhase")
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        start()
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        func add(_ label: String, _ action: Selector? = nil) {
            menu.addItem(withTitle:label, action:action, keyEquivalent:"").target = self
        }
        add(status)
        if status == "遥控页已就绪" {
            add("配对码  " + pin)
            add(url, #selector(copyURL))
            for ip in addresses() { add("http://" + ip + ":8765/", #selector(copyAddress(_:))) }
            add("在本机打开", #selector(openPage))
        }
        menu.addItem(.separator())
        if AXIsProcessTrusted() {
            add("播放控制已授权")
        } else {
            add("授权播放控制", #selector(authorize))
        }
        add("退出 LyricPhase", #selector(quit))
    }

    @objc func authorize() {
        _ = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt":true] as CFDictionary)
    }
    func copy(_ text: String) { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(text,forType:.string) }
    @objc func copyURL() { copy(url) }
    @objc func copyAddress(_ item: NSMenuItem) { copy(item.title) }
    @objc func openPage() { if let u = URL(string:url) { NSWorkspace.shared.open(u) } }
    @objc func quit() { NSApp.terminate(nil) }
    func applicationWillTerminate(_ notification: Notification) { if server?.isRunning == true { server?.terminate() } }

    func start() {
        guard let resources = Bundle.main.resourceURL else { return }
        let process = Process(), output = Pipe(), input = Pipe()
        let defaults = UserDefaults.standard
        let token = defaults.string(forKey:"pairToken") ?? (UUID().uuidString + UUID().uuidString)
        defaults.set(token,forKey:"pairToken")
        var env = ProcessInfo.processInfo.environment
        env["GRAIN_DEVICE"] = Host.current().localizedName ?? "Mac"
        env["GRAIN_PIN"] = pin
        env["GRAIN_TOKEN"] = token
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
        process.terminationHandler = { _ in DispatchQueue.main.async {
            if !self.status.hasPrefix("无法") { self.status = "遥控服务已停止，请重新打开 LyricPhase" }
        } }
        do { try process.run() } catch { status = "无法启动内置服务，请重新安装 LyricPhase"; return }
        server = process
        DispatchQueue.global().async {
            var buffer = Data()
            while true {
                let chunk = output.fileHandleForReading.availableData
                if chunk.isEmpty { break }
                buffer.append(chunk)
                while let end = buffer.firstIndex(of:10) {
                    let line = String(decoding:buffer[..<end],as:UTF8.self)
                    buffer.removeSubrange(...end)
                    let parts = line.split(separator:" ",maxSplits:2).map(String.init)
                    if parts.first == "command", parts.count == 3 {
                        let result = press(parts[2])
                        try? input.fileHandleForWriting.write(contentsOf:Data((parts[1]+" "+result+"\n").utf8))
                    } else if line == "ready" || line.hasPrefix("error ") {
                        DispatchQueue.main.async { self.status = line == "ready" ? "遥控页已就绪" : String(line.dropFirst(6)) }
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
