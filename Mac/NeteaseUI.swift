import AppKit
import ApplicationServices

// 队列和原生设置只使用同一个已核对的播放栏。
enum NeteaseUI {
    typealias Element = AXUIElement

    static func attribute(_ item: AXUIElement, _ key: String) -> CFTypeRef? {
        var value: CFTypeRef?
        return AXUIElementCopyAttributeValue(item, key as CFString, &value) == .success ? value : nil
    }
    static func children(_ item: AXUIElement) -> [AXUIElement] {
        attribute(item, "AXChildren") as? [AXUIElement] ?? []
    }
    static func find(_ items: [AXUIElement], _ role: String, _ title: String) -> AXUIElement? {
        let matches = items.filter {
            attribute($0, "AXTitle") as? String == title && attribute($0, "AXRole") as? String == role
        }
        return matches.count == 1 ? matches[0] : nil
    }
    static func bounds(_ node: AXUIElement) -> CGRect? {
        var p: CFTypeRef?, s: CFTypeRef?
        guard AXUIElementCopyAttributeValue(node, kAXPositionAttribute as CFString, &p) == .success,
              AXUIElementCopyAttributeValue(node, kAXSizeAttribute as CFString, &s) == .success,
              let pos = p, let size = s, CFGetTypeID(pos) == AXValueGetTypeID(),
              CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
        var origin = CGPoint.zero, dimensions = CGSize.zero
        guard AXValueGetValue(pos as! AXValue, .cgPoint, &origin),
              AXValueGetValue(size as! AXValue, .cgSize, &dimensions) else { return nil }
        return CGRect(origin: origin, size: dimensions)
    }

    static func bar(in root: Element) -> (area: Element, group: Element)? {
        // 普通页和黑胶页的外层样式不同。只从同一播放栏的播放键标识向上定位，
        // 不按屏幕坐标、控件顺序或全窗口中第一个同名按钮猜测。
        let windows = attribute(root, "AXWindows") as? [AXUIElement] ?? []
        var level = windows
        var areas = [AXUIElement]()
        for _ in 0..<8 {
            if level.isEmpty || level.count > 64 { break }
            areas = level.filter { attribute($0, "AXRole") as? String == "AXWebArea" }
            if !areas.isEmpty { break }
            level = level.flatMap(children)
        }
        var bars = [(Element, Element)]()
        let query: [String: Any] = ["AXDirection": "AXDirectionNext", "AXSearchKey": "AXButtonSearchKey",
                                    "AXResultsLimit": 512, "AXVisibleOnly": false]
        for area in areas {
            var value: CFTypeRef?
            guard AXUIElementCopyParameterizedAttributeValue(area, "AXUIElementsForSearchPredicate" as CFString,
                query as CFDictionary, &value) == .success, let buttons = value as? [AXUIElement],
                  buttons.count < 512 else { continue }
            for play in buttons where attribute(play, "AXDOMIdentifier") as? String == "btn_pc_minibar_play" {
                guard let parent = attribute(play, "AXParent"), CFGetTypeID(parent) == AXUIElementGetTypeID() else { continue }
                let group = parent as! AXUIElement
                let siblings = children(group)
                if find(siblings, "AXButton", "next") != nil && find(siblings, "AXPopUpButton", "playlist") != nil {
                    bars.append((area, group))
                }
            }
        }
        return bars.count == 1 ? bars[0] : nil
    }
}

// 选歌和音量滚动都绑定同一个进程与窗口，发送前重新核实窗口没有移动或更换。
struct NeteaseWindow {
    let frame: CGRect
    private let pid: pid_t
    private let number: Int64

    init?(frame: CGRect, pid: pid_t) {
        guard let number = Self.windowNumber(frame, pid) else { return nil }
        self.frame = frame
        self.pid = pid
        self.number = number
    }

    func matches(_ window: AXUIElement) -> Bool {
        NeteaseUI.bounds(window) == frame && Self.windowNumber(frame, pid) == number
    }

    private static func windowNumber(_ frame: CGRect, _ pid: pid_t) -> Int64? {
        let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements],
                                                 kCGNullWindowID) as? [[String: Any]] ?? []
        let ids = windows.compactMap { info -> Int64? in
            guard info[kCGWindowOwnerPID as String] as? pid_t == pid,
                  info[kCGWindowLayer as String] as? Int == 0,
                  let rect = info[kCGWindowBounds as String] as? NSDictionary,
                  CGRect(dictionaryRepresentation: rect) == frame else { return nil }
            return info[kCGWindowNumber as String] as? Int64
        }
        return ids.count == 1 && ids[0] > 0 ? ids[0] : nil
    }

    // 所有事件都带进程、窗口和窗口内位置。任何一个坐标来源失效就停止。
    func event(_ point: CGPoint, scroll: Int32? = nil, kind: CGEventType = .leftMouseDown) -> CGEvent? {
        typealias WindowPoint = @convention(c) (CGEvent, Double, Double) -> Void
        guard frame.contains(point), let lib = dlopen(nil, RTLD_LAZY) else { return nil }
        defer { dlclose(lib) }
        guard let symbol = dlsym(lib, "CGEventSetWindowLocation"),
              let target = CGEventField(rawValue: 51), let source = CGEventSource(stateID: .privateState) else { return nil }
        let event: CGEvent
        if let scroll = scroll {
            guard let wheel = CGEvent(scrollWheelEvent2Source: source, units: .pixel, wheelCount: 1,
                                      wheel1: scroll, wheel2: 0, wheel3: 0) else { return nil }
            wheel.location = point
            wheel.setIntegerValueField(.scrollWheelEventIsContinuous, value: 1)
            event = wheel
        } else {
            guard let mouse = CGEvent(mouseEventSource: source, mouseType: kind,
                                      mouseCursorPosition: point, mouseButton: .left) else { return nil }
            event = mouse
        }
        event.flags = []
        event.setIntegerValueField(target, value: number)
        unsafeBitCast(symbol, to: WindowPoint.self)(event, point.x - frame.minX, point.y - frame.minY)
        event.setIntegerValueField(.eventTargetUnixProcessID, value: Int64(pid))
        event.setIntegerValueField(.mouseEventWindowUnderMousePointer, value: number)
        event.setIntegerValueField(.mouseEventWindowUnderMousePointerThatCanHandleThisEvent, value: number)
        event.setIntegerValueField(.mouseEventSubtype, value: 3)
        return event
    }
}
