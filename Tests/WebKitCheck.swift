import AppKit
import WebKit

final class Check: NSObject, NSApplicationDelegate, WKScriptMessageHandler, WKNavigationDelegate {
    let web = WKWebView(frame: CGRect(x:0,y:0,width:768,height:1024))
    var window: NSWindow!
    func applicationDidFinishLaunching(_ notification: Notification) {
        window = NSWindow(contentRect: web.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = web
        let offscreen = CommandLine.arguments.dropFirst(3).contains("--offscreen")
        if !offscreen { window.orderBack(nil) }
        let dir = URL(fileURLWithPath: CommandLine.arguments[1])
        let repo = URL(fileURLWithPath: CommandLine.arguments[2])
        let fixture = try! String(contentsOf: dir.appendingPathComponent("web-fixture.js"), encoding: .utf8)
        let js = try! String(contentsOf: repo.appendingPathComponent("Web/player.js"), encoding: .utf8)
        let css = try! String(contentsOf: repo.appendingPathComponent("Web/style.css"), encoding: .utf8)
        let html = try! String(contentsOf: repo.appendingPathComponent("Web/index.html"), encoding: .utf8)
            .replacingOccurrences(of: "<link rel=\"stylesheet\" href=\"/style.css\">", with: "<style>\(css)</style>")
        let controller = web.configuration.userContentController
        controller.add(self, name: "result")
        if offscreen {
            controller.add(self, name: "fixtureTimer")
            let timing = try! String(contentsOf: dir.appendingPathComponent("offscreen-timers.js"), encoding: .utf8)
            controller.addUserScript(WKUserScript(source: timing, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        controller.addUserScript(WKUserScript(source: fixture, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        controller.addUserScript(WKUserScript(source: js + "\nrunChecks();", injectionTime: .atDocumentEnd, forMainFrameOnly: true))
        web.navigationDelegate = self
        web.loadHTMLString(html.replacingOccurrences(of: "<script src=\"/player.js\"></script>", with: ""), baseURL: repo)
        DispatchQueue.main.asyncAfter(deadline: .now()+55) { print("WebKit 测试超时"); exit(1) }
    }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        if message.name == "fixtureTimer", let parts = message.body as? [NSNumber], parts.count == 2 {
            let key = parts[0].intValue
            DispatchQueue.main.asyncAfter(deadline: .now() + parts[1].doubleValue / 1000) {
                self.web.evaluateJavaScript("window.fireFixtureTimer(\(key))", completionHandler: nil)
            }
            return
        }
        print(message.body)
        exit((message.body as? String)?.hasPrefix("通过") == true ? 0 : 1)
    }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        print(error.localizedDescription); exit(1)
    }
}
let app=NSApplication.shared
let delegate=Check()
app.setActivationPolicy(.accessory)
app.delegate=delegate
app.run()
