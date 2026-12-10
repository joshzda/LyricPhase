import AppKit
import ApplicationServices
import SystemConfiguration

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
    private let selection = PlayerSelection()
    private let playerCommands = DispatchQueue(label: "LyricPhase 播放控制")
    private var workspaceObservers: [NSObjectProtocol] = []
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
        let center = NSWorkspace.shared.notificationCenter
        workspaceObservers = [NSWorkspace.didLaunchApplicationNotification, NSWorkspace.didTerminateApplicationNotification]
            .map { name in center.addObserver(forName: name, object: nil, queue: nil) { [weak self] _ in
                self?.selection.refresh()
            }}
        selection.refresh()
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
        let player = NSPopUpButton()
        player.addItems(withTitles: PlayerPreference.allCases.map(\.title))
        player.selectItem(withTitle: selection.configured.title)
        player.setAccessibilityLabel("播放平台")
        let grid = NSGridView(views: [
            [NSTextField(labelWithString: "局域网端口"), field],
            [NSTextField(labelWithString: "播放平台"), player],
            [NSTextField(labelWithString: "播放控制权限"), permission]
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
                selection.configure(PlayerPreference.allCases[player.indexOfSelectedItem])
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
        for observer in workspaceObservers { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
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
                        self.playerCommands.async {
                            let result = self.selection.respond(to: parts[2])
                            try? input.fileHandleForWriting.write(contentsOf: Data((parts[1] + " " + result + "\n").utf8))
                        }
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
