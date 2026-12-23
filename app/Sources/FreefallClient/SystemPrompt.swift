import AppKit
import FreefallCore

/// Fork: macOS's own prompts in Drive ("X would like to access ..."). No line answers one unless the brain said
/// this very prompt belongs to the task (skydive/prompts.py): asked right before input goes out, by the prompt's text.
struct SystemPrompt: Equatable {
    var pid: pid_t
    var text: String  // "": it could not be read
    var secret = false  // it has a password field: it may be cancelled, never answered

    static let code = "system_prompt: ", opened = "prompt_opened: ", covers = "prompt_covers: "
    static let gone = "prompt_gone: ", stays = "prompt_stays: "
    /// The button that refuses, as macOS names it.
    static let cancels: Set<String> = ["cancel", "batal", "batalkan"], denies: Set<String> = ["don't allow", "jangan izinkan"]
    /// noButton: the number of its window.
    enum Refused: Equatable { case closed, gone, stays, noButton(Int) }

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

    /// Its window and its message as accessibility gives it, buttons left out.
    private static func window(_ w: ScopeWindow) -> (node: AXNode, text: String)? {
        let app = AXNode.application(pid: w.pid)
        let windows = app.timed { $0.allWindows }
        let at = windows.first { n in
            n.timed { $0.frame }.map { abs($0.minX - w.x) <= 3 && abs($0.minY - w.y) <= 3 && abs($0.width - w.w) <= 3 && abs($0.height - w.h) <= 3 } ?? false
        }
        guard let node = at ?? (windows.count == 1 ? windows[0] : nil), let parts = Executor.staticText(node) else { return nil }
        // Marks that do not show are left out, as the brain does: the text it sends back has to match.
        let shown = String(String.UnicodeScalarView(parts.joined(separator: " ").unicodeScalars.filter { $0.properties.generalCategory != .format }))
        let text = shown.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return (node, text.prefix(300).trimmingCharacters(in: .whitespaces))
    }

    static func read(_ w: ScopeWindow) -> SystemPrompt {
        guard let (node, text) = window(w) else { return SystemPrompt(pid: w.pid, text: "") }
        return SystemPrompt(pid: w.pid, text: text, secret: node.timed { $0.first(maxNodes: 200) { $0.isSecure } } != nil)
    }

    /// An older brain cuts a prompt's text at 200 characters.
    static func same(_ text: String, _ named: String) -> Bool {
        !named.isEmpty && (text == named || (named.count >= 190 && text.hasPrefix(named)))
    }

    static func refuses(title: String, label: String, secret: Bool) -> Bool {
        [title, label].contains {
            let name = $0.replacingOccurrences(of: "\u{2019}", with: "'").trimmingCharacters(in: .whitespaces).lowercased()
            return cancels.contains(name) || secret && denies.contains(name)
        }
    }

    /// Press the button that refuses this very prompt, wherever the keyboard is, and see its window close. No key is sent,
    /// so nothing can land in the app behind it. Don't Allow only on one with a password field: macOS remembers that
    /// answer to a permission prompt.
    static func refuse(_ named: String, goesOn: () -> Bool) -> Refused {
        let shown = DriveScope.prompts(FrontScope.shared.rows()).prefix(8).map { ($0.number, window($0)) }
        guard let (number, found) = shown.first(where: { $0.1.map { same($0.text, named) } ?? false }), let node = found?.node else {
            // One that cannot be read may be the one that was meant.
            return shown.contains { $0.1 == nil } ? .stays : .gone
        }
        let secret = node.timed { $0.first(maxNodes: 200) { $0.isSecure } } != nil
        guard let button = node.timed({ $0.first(maxNodes: 200) { $0.role == "AXButton" && refuses(title: $0.title, label: $0.label, secret: secret) } }) else {
            return .noButton(number)
        }
        // An error may come from a press that worked: then only the window tells.
        if Executor.neverPressed.contains(button.timed({ $0.performing(kAXPressAction) })) { return .noButton(number) }
        return closes(number, goesOn: goesOn) ? .closed : .stays
    }

    /// Whether the prompt's window goes away, within a second and a half.
    static func closes(_ number: Int, goesOn: () -> Bool) -> Bool {
        for _ in 0..<75 {
            let rows = FrontScope.shared.rows()  // empty: macOS did not say
            if !rows.isEmpty, !DriveScope.prompts(rows).contains(where: { $0.number == number }) { return true }
            if !goesOn() { break }
        }
        return false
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
        // One with a password field takes Escape alone, whatever the brain said.
        if found.secret, node != nil || !planned.allSatisfy({ e in
            switch e.kind {
            case .mouseDown, .unicode: false
            case .keyDown: Keys.normalize(e.key ?? "") == "escape"
            default: true
            }
        }) { return found }
        return !found.text.isEmpty && (allowedPrompt.map { SystemPrompt.same(found.text, $0) } ?? false) ? nil : found
    }
}
