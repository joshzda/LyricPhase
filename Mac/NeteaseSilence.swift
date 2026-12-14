import AppKit
import CoreAudio

// 只对指定网易云进程建立临时静音，不创建音频输入设备，也不读取或保存音频。
// 生命周期由 PlayerSelection 在同一把锁下管理。每个请求有独立标识，旧请求不能解除新请求的静音。
final class NeteaseSilence {
    let identifier: String
    private let process: AudioObjectID
    private var tap = AudioObjectID(kAudioObjectUnknown)
    var deadline = DispatchTime.now() + 10

    private static func processID(_ pid: pid_t) -> AudioObjectID? {
        guard #available(macOS 14.2, *) else { return nil }
        var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyTranslatePIDToProcessObject,
            mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var pid = pid, object = AudioObjectID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout.size(ofValue: object))
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address,
            UInt32(MemoryLayout<pid_t>.size), &pid, &size, &object) == noErr, object != kAudioObjectUnknown else { return nil }
        return object
    }

    init?(_ app: NSRunningApplication, identifier: String) {
        guard #available(macOS 14.2, *), !app.isTerminated,
              app.bundleIdentifier == PlayerPreference.netease.bundleIdentifier,
              let process = Self.processID(app.processIdentifier) else { return nil }
        self.identifier = identifier
        self.process = process
        let description = CATapDescription(stereoMixdownOfProcesses: [process])
        description.name = "LyricPhase 网易云选歌临时静音"
        description.isPrivate = true
        description.muteBehavior = .muted
        guard AudioHardwareCreateProcessTap(description, &tap) == noErr, matches(app) else { return nil }
    }

    func matches(_ app: NSRunningApplication) -> Bool {
        guard #available(macOS 14.2, *), !app.isTerminated, tap != kAudioObjectUnknown,
              process == Self.processID(app.processIdentifier), deadline > .now() else { return false }
        var address = AudioObjectPropertyAddress(mSelector: kAudioTapPropertyDescription,
            mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var value: Unmanaged<CATapDescription>?
        var size = UInt32(MemoryLayout.size(ofValue: value))
        guard AudioObjectGetPropertyData(tap, &address, 0, nil, &size, &value) == noErr,
              let description = value?.takeUnretainedValue() else { return false }
        return description.isPrivate && description.muteBehavior == .muted && description.processes == [process]
    }

    @discardableResult
    func release() -> Bool {
        guard #available(macOS 14.2, *), tap != kAudioObjectUnknown else { return true }
        guard AudioHardwareDestroyProcessTap(tap) == noErr else { return false }
        tap = AudioObjectID(kAudioObjectUnknown)
        return true
    }

    deinit { release() }
}
