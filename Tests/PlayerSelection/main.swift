import AppKit
// 只供独立测试可执行文件使用。模拟进程的可见集合，不启动、退出或操作播放器。
var visible: Set<String> = []
let qq = PlayerPreference.qq.bundleIdentifier!, net = PlayerPreference.netease.bundleIdentifier!
guard let process = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.finder").first else { exit(2) }
var liveNetease = false, pidChecks = 0
let selection = PlayerSelection(runningApps: { visible.contains($0) ? [process] : [] },
    confirmNetease: { pidChecks += 1; return liveNetease && $0 == process })
let original = selection.configured
defer { selection.configure(original) }
func generation(_ expected: String) -> String {
    let fields = selection.respond(to: "target").components(separatedBy: " ")
    guard fields.count == 2 && fields[1] == expected else { fputs("预期平台 " + expected + "，读到 " + (fields.last ?? "空") + "\n", stderr); exit(1) }
    return fields[0]
}
selection.configure(.auto)
_ = generation("waiting")
visible = [net]; let first = generation("netease")
visible.remove(net); liveNetease = true
precondition(generation("netease") == first && pidChecks == 1)
visible.insert(net)
visible.insert(qq); let dual = generation("qq"); precondition(first != dual)
precondition(pidChecks == 1)
liveNetease = false
precondition(selection.respond(to: first + " next").contains("已切换"))
selection.configure(.netease); _ = generation("netease")
for command in ["volume", "volume 45", "mode", "mode single"] {
    precondition(selection.respond(to: dual + " " + command).contains("已切换"))
    precondition(selection.respond(to: generation("netease") + " " + command).contains("已切换"))
}
for invalid in ["mode-next", "mode play", "mode shuffle\n", "volume 101", "volume -1", "volume 05",
                "volume 5.5", "volume 10\nnext", "play", "pause", "next", "previous", "queue-play 1", "seek 5"] {
    precondition(QQSetting(invalid) == nil)
}
for valid in ["mode", "mode order", "mode single", "mode shuffle", "volume", "volume 0", "volume 100"] {
    precondition(QQSetting(valid) != nil)
}
for target in 0...100 {
    guard let plan = QQSetting.volumePlan(target) else { fatalError("合法音量没有对应菜单动作") }
    precondition((0...100).contains(plan.base))
    precondition(plan.base + (plan.up ? 10 : -10) == target)
}
precondition(QQSetting.volumePlan(-1) == nil && QQSetting.volumePlan(101) == nil)
visible.remove(net); _ = generation("waiting")
precondition(pidChecks == 2)
precondition(selection.respond(to: first + " netease-advance-cycle").contains("已切换"))
selection.configure(.qq); _ = generation("qq")
selection.configure(.auto); visible.insert(net); visible.remove(qq)
let back = generation("netease"); precondition(back != first && back != dual)
precondition(selection.respond(to: dual + " queue-play 123").contains("已切换"))
print("通过单开、双开、手动锁定、退出回切及拒绝旧请求")
precondition(Set(NeteaseSetting.allCases.map(\.rawValue)) ==
    ["quieter", "louder", "mute", "unmute", "check-rail", "fine-down", "fine-up", "advance-order", "advance-cycle", "advance-single", "advance-shuffle"])
precondition(NeteaseSetting.fromCycle.barTitle == "loop" && NeteaseSetting.fromSingle.barTitle == "singleloop")
precondition(NeteaseSetting.fromShuffle.barTitle == "shuffle" && NeteaseSetting.fromOrder.barTitle == "order")
precondition(NeteaseSetting.mute.barTitle == "volume" && NeteaseSetting.unmute.barTitle == "mute")
precondition(selection.respond(to: dual + " netease-fine-up").contains("已切换"))
precondition(selection.respond(to: dual + " netease-unmute").contains("已切换"))
precondition(selection.respond(to: dual + " netease-advance-cycle").contains("已切换"))
for name in ["mode", "order", "single", "cycle", "shuffle", "play", "queue", "volume", "quieter\n"] {
    precondition(NeteaseSetting(rawValue: name) == nil)
}
precondition(selection.respond(to: dual + " netease-quieter").contains("已切换"))
for command in ["netease-navigation", "netease-direct " + String(repeating: "a", count: 64) + " 0",
                "netease-silence 0123456789abcdef", "quiet-step 0123456789abcdef next",
                "netease-release 0123456789abcdef"] {
    precondition(selection.respond(to: first + " " + command).contains("已切换"))
    precondition(selection.respond(to: dual + " " + command).contains("已切换"))
}
precondition(selection.respond(to: back + " quiet-step 0123456789abcdef next").contains("静音状态已失效"))
print("通过网易云音量与模式白名单及跨播放器隔离")

let rowIndex = NeteaseRowIndex([
    .init(id: "10", title: "同名", seconds: 210, translations: []),
    .init(id: "11", title: "同名", seconds: 209, translations: []),
    .init(id: "12", title: "歌曲", seconds: 216, translations: ["译名"]),
    .init(id: "13", title: "同名", seconds: 209, translations: []),
    .init(id: "14", title: "同名", seconds: 209, translations: []),
    .init(id: "15", title: "另一首", seconds: 100, translations: []),
    .init(id: "15", title: "另一首", seconds: 101, translations: [])
])
precondition(rowIndex[.init(title: "同名", seconds: 210)] == 0)
precondition(rowIndex[.init(title: "同名", seconds: 209)] == nil)
precondition(rowIndex[.init(title: "歌曲（译名）", seconds: 216)] == 2)
precondition(rowIndex[.init(title: "歌曲（其他译名）", seconds: 216)] == nil)
precondition(rowIndex[.init(title: "另一首", seconds: 100)] == nil)
precondition(rowIndex[.init(title: "另一首", seconds: 101)] == nil)
print("通过网易云同名异长、同名同长、完整译名和重复编号检查")
