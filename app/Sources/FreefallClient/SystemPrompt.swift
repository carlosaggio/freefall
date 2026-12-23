import AppKit
import FreefallCore

/// Fork: macOS's own prompts in Drive ("X would like to access ..."). No line answers one unless the brain said
/// this very prompt belongs to the task (skydive/prompts.py): asked right before input goes out, by the prompt's text.
struct SystemPrompt: Equatable {
    var pid: pid_t
    var text: String  // "": it could not be read

    static let code = "system_prompt: ", opened = "prompt_opened: ", covers = "prompt_covers: "

    /// The texts of the prompts on the screen now.
    static func shown() -> [String] {
        DriveScope.prompts(FrontScope.shared.rows()).prefix(8).map { read($0).text }
    }

    /// The prompt these events (or a press on an element of `node`) would answer now.
    static func live(_ planned: [OSEvent], held: [String], node: pid_t?, pointer: (x: Double, y: Double)) -> SystemPrompt? {
        let windows = FrontScope.shared.rows()
        guard !DriveScope.prompts(windows).isEmpty else { return nil }
        let keys = keyboardOwners()
        return DriveScope.answered(by: planned, held: held, node: node, windows: windows, keysTo: keys.pids, sure: keys.sure, pointer: pointer).map(read)
    }

    /// The app in front and the one accessibility says has the keyboard: a prompt can take it without coming to the
    /// front. `sure`: accessibility answered, and both are the same.
    static func keyboardOwners() -> (pids: Set<pid_t>, sure: Bool) {
        let front = Apps.frontmost?.processIdentifier
        var out = Set([front].compactMap { $0 }), focused: pid_t?
        let system = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(system, 0.2)
        if case .value(let app) = SecureFieldMask.element(system, kAXFocusedApplicationAttribute) {
            var pid: pid_t = 0
            if AXUIElementGetPid(app, &pid) == .success { (focused, _) = (pid, out.insert(pid)) }
        }
        return (out, front != nil && focused == front)
    }

    /// Its message as accessibility gives it, buttons left out.
    static func read(_ w: ScopeWindow) -> SystemPrompt {
        let app = AXNode.application(pid: w.pid)
        let windows = app.timed { $0.allWindows }
        let at = windows.first { n in
            n.timed { $0.frame }.map { abs($0.minX - w.x) <= 3 && abs($0.minY - w.y) <= 3 && abs($0.width - w.w) <= 3 && abs($0.height - w.h) <= 3 } ?? false
        }
        guard let node = at ?? (windows.count == 1 ? windows[0] : nil), let parts = Executor.staticText(node) else {
            return SystemPrompt(pid: w.pid, text: "")
        }
        let text = parts.joined(separator: " ").split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return SystemPrompt(pid: w.pid, text: text.prefix(300).trimmingCharacters(in: .whitespaces))
    }
}

extension Executor {
    /// Where to click a control: its centre, or beside the macOS prompt over it. `covered`: the text of the one that
    /// leaves nothing of it free. Drive only.
    func clickPoint(_ f: [Double], centre: CGPoint?) -> (CGPoint?, covered: String?) {
        guard mode == .drive, let centre, f.count == 4, case let prompts = promptWindows(), !prompts.isEmpty else { return (centre, nil) }
        if let p = DriveScope.freePoint((f[0], f[1], f[2], f[3]), prompts: prompts) { return (CGPoint(x: p.x, y: p.y), nil) }
        return (nil, prompts.first { $0.contains(centre.x, centre.y) }.map { SystemPrompt.read($0).text } ?? "")
    }

    /// Why these events must not go out now, or nil. Drive only.
    func refusesPrompt(_ planned: [OSEvent], node: pid_t? = nil) -> SystemPrompt? {
        guard mode == .drive, let found = promptAt?(planned, held.keys, node) else { return nil }
        return !found.text.isEmpty && found.text == allowedPrompt ? nil : found
    }
}
