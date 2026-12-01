import AppKit
import ApplicationServices
import SystemConfiguration

private let qqID = "com.tencent.QQMusicMac"

func attribute(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, key as CFString, &value) == .success ? value : nil
}

func press(_ command: String) -> String {
    guard AXIsProcessTrusted() else { return "在 Mac 菜单中点击「授权播放控制」" }
    guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: qqID).first else { return "请先在 Mac 打开 QQ 音乐" }
    let element = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(element, 2)
    let labels = ["next":["下一首","Next","Next Track"], "previous":["上一首","Previous","Previous Track"],
                  "play":["播放","继续播放","Play","Resume"], "pause":["暂停","Pause"]]
    guard let wanted = labels[command], let raw = attribute(element,"AXMenuBar") else { return "无法读取 QQ 音乐菜单" }
    func children(_ e: AXUIElement) -> [AXUIElement] { attribute(e,"AXChildren") as? [AXUIElement] ?? [] }
    for top in children(raw as! AXUIElement) {
        guard ["播放控制","Playback","Controls"].contains(attribute(top,"AXTitle") as? String ?? "") else { continue }
        let items = children(top).flatMap(children)
        for item in items where wanted.contains(attribute(item,"AXTitle") as? String ?? "") {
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

final class Assistant: NSObject, NSApplicationDelegate, NSMenuDelegate {
    var item: NSStatusItem!
    var server: Process?
    var status = "正在启动"
    let pin = String(format:"%06d",Int.random(in:0..<1000000))
    var url: String { "http://" + ((SCDynamicStoreCopyLocalHostName(nil) as String?).map { $0 + ".local" } ?? addresses().first ?? "localhost") + ":8765/" }

    func applicationDidFinishLaunching(_ notification: Notification) {
        item = NSStatusBar.system.statusItem(withLength:NSStatusItem.variableLength)
        item.button?.title = "♫ LyricPhase"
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
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        process.environment = env
        process.executableURL = URL(fileURLWithPath:"/usr/bin/python3")
        process.arguments = ["-u",resources.appendingPathComponent("Bridge/server.py").path]
        process.standardInput = input
        process.standardOutput = output
        process.terminationHandler = { _ in DispatchQueue.main.async {
            if !self.status.hasPrefix("无法") && !self.status.hasPrefix("请先") { self.status = "服务已停止，请检查 Python 3 和端口后重开" }
        } }
        do { try process.run() } catch { status = "无法启动 Python 3"; return }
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
