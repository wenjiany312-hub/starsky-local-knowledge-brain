import Cocoa

// Keep the Finder process alive while the service runs, including Dock reopen events.
final class Launcher: NSObject, NSApplicationDelegate {
    let resources = Bundle.main.resourceURL!
    let files = FileManager.default
    var service: Process?
    var setup: NSPanel?
    var runtime: URL {
        let base = files.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        let key = Bundle.main.infoDictionary!["StarskyRuntime"] as! String
        return base.appendingPathComponent("StarskyBrainRuntime/").appendingPathComponent(key)
    }
    var ready: Bool {
        files.isExecutableFile(atPath: runtime.appendingPathComponent("venv/bin/python").path)
            && files.fileExists(atPath: runtime.appendingPathComponent("ready").path)
    }
    func applicationDidFinishLaunching(_ notification: Notification) {
        if !ready {
            let alert = NSAlert()
            alert.messageText = "首次使用星空知识大脑"
            alert.informativeText = "需要联网下载 uv、Python 3.12 和程序依赖，仅安装到当前用户目录。不会上传文档或下载可选模型。"
            alert.addButton(withTitle: "下载并启动")
            alert.addButton(withTitle: "取消")
            NSApp.activate(ignoringOtherApps: true)
            guard alert.runModal() == .alertFirstButtonReturn else { NSApp.terminate(nil); return }
            let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 390, height: 76),
                                styleMask: [.titled], backing: .buffered, defer: false)
            panel.title = "星空知识大脑"
            let label = NSTextField(labelWithString: "正在准备运行环境，请保持网络连接…")
            label.frame = NSRect(x: 24, y: 26, width: 345, height: 24)
            panel.contentView?.addSubview(label)
            panel.center()
            panel.makeKeyAndOrderFront(nil)
            setup = panel
            Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { timer in
                if self.ready { self.setup?.orderOut(nil); timer.invalidate() }
            }
        }
        start()
    }
    func start() {
        let child = Process()
        child.executableURL = URL(fileURLWithPath: "/bin/bash")
        child.arguments = [resources.appendingPathComponent("bootstrap.sh").path, runtime.path]
        let primary = service == nil
        if primary {
            service = child
            child.terminationHandler = { process in
                DispatchQueue.main.async {
                    if process.terminationStatus != 0 && !self.ready { self.failure() }
                    NSApp.terminate(nil)
                }
            }
        }
        do { try child.run() } catch { failure(); if primary { NSApp.terminate(nil) } }
    }
    func failure() {
        setup?.orderOut(nil)
        let alert = NSAlert()
        alert.messageText = "运行环境未就绪"
        alert.informativeText = "请检查网络、磁盘空间和应用完整性后重试。已有资料会保留。"
        alert.runModal()
    }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if ready && service?.isRunning == true { start() }
        return false
    }
    func applicationWillTerminate(_ notification: Notification) {
        if let child = service, child.isRunning { child.terminate() }
    }
}
let application = NSApplication.shared
let launcher = Launcher()
application.delegate = launcher
application.run()
