import AppKit
import ImageIO

// Use the same centre, rotation and overscan as the corrected still.
// NSView here uses the normal (unflipped, y up) Core Graphics coordinates.
final class LeveledView: NSView {
    var frameImage: CGImage? { didSet { needsDisplay = true } }
    var drawn = 0
    let angle = CGFloat(-2) * .pi / 180
    override var isOpaque: Bool { true }
    override var isFlipped: Bool { false }
    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.setFillColor(NSColor.black.cgColor)
        ctx.fill(bounds)
        guard let image = frameImage else { return }
        let aspect = CGFloat(image.width) / CGFloat(image.height)
        let zoom = (abs(cos(angle)) + aspect * abs(sin(angle))) * 1.004
        let w = max(bounds.width, bounds.height * aspect) * zoom
        let h = w / aspect
        ctx.saveGState()
        ctx.clip(to: bounds)
        ctx.interpolationQuality = .high
        ctx.translateBy(x: bounds.midX, y: bounds.midY)
        ctx.rotate(by: angle)
        ctx.draw(image, in: CGRect(x: -w/2, y: -h/2, width: w, height: h))
        ctx.restoreGState()
        drawn += 1
        if drawn == 1 || drawn == 30 || drawn == 90 {
            print("Displayed", drawn, "frames", image.width, image.height,
                  "clockwise 2 degrees", "zoom", zoom, "visible", window?.isVisible == true)
            fflush(stdout)
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let area = NSScreen.main?.visibleFrame.size ?? NSSize(width: 1024, height: 768)
let width = min(1120, area.width * 0.92, (area.height - 104) * 16 / 9)
let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: width, height: width * 9 / 16),
                      styleMask: [.titled, .closable, .miniaturizable, .resizable],
                      backing: .buffered, defer: false)
window.isReleasedWhenClosed = false
window.isRestorable = false
window.contentMinSize = NSSize(width: 480, height: 270)
window.title = "たこぱい  •  カメラに接続中…"
window.backgroundColor = .black
window.contentAspectRatio = NSSize(width: 16, height: 9)
let view = LeveledView(frame: window.contentView!.bounds)
view.autoresizingMask = [.width, .height]
window.contentView!.addSubview(view)
window.center()

// Supply an existing SSH alias and a video device chosen on the Pi.
let env = ProcessInfo.processInfo.environment
guard let host = env["PIDOG_SSH_HOST"],
      host.range(of: #"\A[A-Za-z0-9][A-Za-z0-9_.-]*\z"#, options: .regularExpression) != nil,
      let device = env["PIDOG_VIDEO_DEVICE"],
      device.range(of: #"\A/dev/(video[0-9]+|v4l/by-id/[A-Za-z0-9][A-Za-z0-9_.:-]*)\z"#, options: .regularExpression) != nil else {
    FileHandle.standardError.write(Data("PIDOG_SSH_HOST と PIDOG_VIDEO_DEVICE を指定してください。\n".utf8))
    exit(1)
}
let ssh = Process()
let pipe = Pipe()
ssh.executableURL = URL(fileURLWithPath: "/usr/bin/ssh")
let remote = "timeout -k 3s 180s ffmpeg -nostdin -loglevel error -f v4l2 -input_format mjpeg -framerate 30 -video_size 1280x720 -i \(device) -an -c:v copy -f mjpeg pipe:1"
ssh.arguments = ["-T","-n","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes",
                 "-o","ConnectTimeout=6","-o","ServerAliveInterval=5","-o","ServerAliveCountMax=2",
                 host,remote]
ssh.standardOutput = pipe
let onExit = NotificationCenter.default.addObserver(forName: NSApplication.willTerminateNotification,
    object: app, queue: .main) { _ in
    if ssh.isRunning { ssh.terminate() }
}
let onClose = NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification,
    object: window, queue: .main) { _ in app.terminate(nil) }
let menu = NSMenu()
let root = menu.addItem(withTitle: "たこぱい", action: nil, keyEquivalent: "")
let items = NSMenu()
items.addItem(withTitle: "映像を閉じる", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
root.submenu = items
app.mainMenu = menu
try ssh.run()
let start = Date()
var frames = 0
var lastFrame = start
let clock = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { _ in
    let left = 180 - Int(Date().timeIntervalSince(start))
    if left <= 0 || (frames == 0 && left < 160) { app.terminate(nil) }
    if frames > 0 && Date().timeIntervalSince(lastFrame) > 3 {
        view.frameImage = nil
        window.title = "たこぱい  •  映像の受信が止まっています"
    } else if frames > 0 {
        window.title = "たこぱい  •  ライブ映像    ｜    時計回り 2° 補正    ｜    録画なし    ｜    残り \(left) 秒    ｜    ⌘Q で終了"
    }
}
window.makeKeyAndOrderFront(nil)
app.activate(ignoringOtherApps: true)
DispatchQueue.global(qos: .userInitiated).async {
    var buffer = Data()
    let soi = Data([0xff, 0xd8]), eoi = Data([0xff, 0xd9])
    let ready = DispatchSemaphore(value: 1)
    while true {
        let packet = pipe.fileHandleForReading.availableData
        if packet.isEmpty { break }
        buffer.append(packet)
        while let head = buffer.range(of: soi),
              let tail = buffer.range(of: eoi, in: head.upperBound..<buffer.endIndex) {
            let bytes = buffer.subdata(in: head.lowerBound..<tail.upperBound)
            buffer.removeSubrange(buffer.startIndex..<tail.upperBound)
            if ready.wait(timeout: .now()) != .success { continue }
            guard let source = CGImageSourceCreateWithData(bytes as CFData, nil),
                  let frame = CGImageSourceCreateImageAtIndex(source, 0,
                    [kCGImageSourceShouldCacheImmediately: true] as CFDictionary) else {
                ready.signal()
                continue
            }
            DispatchQueue.main.async {
                defer { ready.signal() }
                view.frameImage = frame
                lastFrame = Date()
                frames += 1
            }
        }
        if buffer.count > 5_000_000 { buffer.removeAll() }
    }
    DispatchQueue.main.async { app.terminate(nil) }
}
app.run()
