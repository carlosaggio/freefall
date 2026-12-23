import AppKit
import ApplicationServices
import Foundation
import FreefallCore

/// Fork: where typed text would go now. Asked by the Executor right before it posts text, never cached: the
/// brain cannot know the focus (Tab, a click by place, a page that moves it), the Mac does.
extension SecureFieldMask {
    public enum TextTarget: Equatable, Sendable {
        case ordinary
        case password  // a password field has the focus
        case named  // a field named as a password, code or card field has it
        case secureInput  // the app in front takes secure input, or nobody says who does
        case otherApp(pid_t)  // another process takes secure input
        case unchecked  // the focus cannot be told and a password field may have it
    }

    static let fieldRoles: Set<String> = ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"]

    /// The brain's word list (skydive/guard.py SECRET_FIELD), word for word; a Python test compares them.
    static let credentialWords = #"pass(?:word|code|phrase)(?! ?hint)|passwort|mot de passe|\bsenha\b|kata ?sandi|contrase|^(?![\s\S]*\b(?:postal|zip)\b)[\s\S]*\bpin\b|one[- ]time"#
        + #"|\b(?:authentication|sms|log ?in|confirmation|access|6[- ]digit|two[- ]factor) code|verification code|security code|enter the code|kode verifikasi"#
        + #"|\b2fa\b|\botp\b|\bcvv2?\b|\bcvc\b|card number(?! of \w+s\b)|\bcard no\b|credit card|debit card|nomor kartu|\bapi key\b"#
        + #"|private key|seed phrase|recovery (?:key|phrase|code)"#

    static func namesCredential(_ names: [String]) -> Bool {
        names.contains { $0.range(of: credentialWords, options: [.regularExpression, .caseInsensitive]) != nil }
    }

    /// What a text field is called: its title, description and placeholder, and the text of its label.
    static func fieldNames(_ el: AXUIElement) -> AXRead<[String]> {
        var out: [String] = []
        func read(_ e: AXUIElement, _ names: [String]) -> Bool {
            for name in names {
                switch string(e, name) {
                case .value(let s): out.append(s)
                case .failed(.cannotComplete): return false
                default: break
                }
            }
            return true
        }
        guard read(el, [kAXTitleAttribute, kAXDescriptionAttribute, kAXPlaceholderValueAttribute]) else { return .failed(.cannotComplete) }
        var labels = elements(el, "AXLabelUIElements")
        if case .value(let label) = element(el, kAXTitleUIElementAttribute) { labels.append(label) }
        for label in labels.prefix(4) {
            AXUIElementSetMessagingTimeout(label, messagingTimeout)
            guard read(label, [kAXTitleAttribute, kAXValueAttribute, kAXDescriptionAttribute]) else { return .failed(.cannotComplete) }
        }
        return .value(out)
    }

    /// `scan`: a look through the app's windows now. `holder`: the process that takes secure input. `front`:
    /// the process in front.
    static func textTarget<E>(_ scope: Scope, _ ax: AXOps<E>, scan: () -> Scan, holder: () -> pid_t?, front: pid_t?) -> TextTarget {
        var focus: E?  // the element the app says has the focus (a window is none)
        var page: E?  // a page whose focus was found by its caret only, or not at all
        var caret: E?
        var ops = ax
        ops.focused = { e in
            let r = ax.focused(e)
            if case .value(let f) = r {
                if case .value(let role) = ax.role(f), ["AXWindow", "AXApplication"].contains(role) {} else { focus = f }
                (page, caret) = (nil, nil)
            }
            return r
        }
        ops.caret = { area in
            let r = ax.caret(area)
            page = area
            if case .value(let c) = r { caret = c }
            return r
        }
        let field = focusedField(scope, ops)
        switch field {
        case .secure, .noBounds: return .password
        default: break
        }
        if ax.secureInput() {
            guard let by = holder(), let front, by != front else { return .secureInput }
            return .otherApp(by)
        }
        switch field {
        case .secure, .noBounds: return .password
        case .unknown, .hiddenPage, .noAccess: return .unchecked
        case .none:
            guard let focus else {  // nothing has the focus, as far as the app says
                let found = scan()
                return found.rects.isEmpty && !found.unplaced && !found.capped ? .ordinary : .unchecked
            }
            // The field itself, or the one the caret (or a part of the field) sits in.
            if let into = Self.field(of: caret ?? focus, ax) {
                switch ax.names(into) {
                case .value(let names): return namesCredential(names) ? .named : .ordinary
                case .failed(.cannotComplete): return .unchecked
                default: return .ordinary
                }
            }
            guard let page, caret != nil else { return .ordinary }
            return checkPage(page, ax) == .clean ? .ordinary : .unchecked
        case .webArea:
            return page.map { checkPage($0, ax) } == .clean ? .ordinary : .unchecked
        }
    }

    /// The text field `e` is, or is a part of.
    private static func field<E>(of e: E, _ ax: AXOps<E>) -> E? {
        var cur = e
        for _ in 0..<4 {
            if case .value(let role) = ax.role(cur), fieldRoles.contains(role) { return cur }
            guard case .value(let up) = ax.parent(cur) else { return nil }
            ax.setTimeout(up)
            cur = up
        }
        return nil
    }

    /// Its own queue: the capture's checks never wait for it, nor it for them.
    private static let typingProber = Prober()

    static func liveTextTarget(_ scope: Scope, front: pid_t?) -> TextTarget {
        let box = TargetBox()
        // The probe's answer is only "it came back"; a hung app leaves the box unchecked.
        _ = typingProber.run(limit: 0.6) {
            let pid: pid_t? = if case .app(let p) = scope { p } else { front }
            box.set(textTarget(scope, liveAX, scan: { pid.map { scanSecure(pid: $0) } ?? Scan(rects: []) },
                               holder: secureInputHolder, front: front))
            return .none
        }
        return box.get()
    }

    /// Who turned secure input on, as the window server says; nil when it does not.
    static func secureInputHolder() -> pid_t? {
        let session = CGSessionCopyCurrentDictionary() as? [String: Any]
        return (session?["kCGSSessionSecureInputPID"] as? NSNumber).map { pid_t($0.int32Value) }.flatMap { $0 > 0 ? $0 : nil }
    }

    final class TargetBox: @unchecked Sendable {
        private let lock = NSLock()
        private var value = TextTarget.unchecked
        func set(_ v: TextTarget) { lock.withLock { value = v } }
        func get() -> TextTarget { lock.withLock { value } }
    }
}

extension Executor {
    static let passwordField = "password_field"
    /// How long after a click, Tab, Return or the like the focus gets to settle before text is posted.
    static let focusSettle = 0.25
    /// Answers other than "ordinary" are asked again this many times, 20 ms apart: a page is slow to say so.
    static let textTargetPolls = 25

    /// Text, a character key or a paste: what must never reach a password field. `flags`: the event's modifiers.
    static func entersText(_ e: OSEvent, held: [String]) -> Bool {
        if e.kind == .unicode { return true }
        guard e.kind == .keyDown, let key = e.key.map({ Keys.normalize($0) ?? $0 }), !Keys.isModifier(key) else { return false }
        let mods = chordKeys(held)
        let control = e.flags & (Keys.modifierFlags["control"] ?? 0) != 0 || mods.contains("control")
        if e.flags & (Keys.modifierFlags["cmd"] ?? 0) != 0 || mods.contains("cmd") { return key == "v" }
        if control { return key == "y" || key == "v" }  // control+y pastes what control+k took
        return key.count == 1 || key == "space"
    }

    /// Events after which another control may have the focus.
    static func movesFocus(_ e: OSEvent, held: [String]) -> Bool {
        switch e.kind {
        case .mouseDown, .mouseUp: return true
        case .unicode: return e.text?.contains { $0.isNewline || $0 == "\t" } ?? false
        case .keyDown:
            guard let key = e.key.map({ Keys.normalize($0) ?? $0 }), !Keys.isModifier(key) else { return false }
            let cmd = e.flags & shortcutFlags != 0 || !chordKeys(held).isDisjoint(with: ["cmd", "control"])
            return cmd ? !["a", "c", "x", "z", "v"].contains(key) : key.count > 1 && !["delete", "forwarddelete"].contains(key)
        default: return false
        }
    }

    /// Drive: why text must not be posted now, or nil. Asked for every key and every piece of a long text.
    func refusesText() -> String? {
        guard mode == .drive, let textTarget else { return nil }
        let wait = Int(((Self.focusSettle - (uptime() - focusMovedAt)) / 0.02).rounded(.up))
        for _ in 0..<max(0, min(wait, 50)) where !goesOn() { return Self.stoppedLine }
        var to = textTarget()
        for _ in 0..<Self.textTargetPolls where to != .ordinary {
            guard goesOn() else { return Self.stoppedLine }
            to = textTarget()
        }
        switch to {
        case .ordinary: return nil
        case .password: return Self.passwordField
        case .named: return Self.passwordField + ": named"
        case .secureInput: return Self.passwordField + ": secure_input"
        case .unchecked: return Self.passwordField + ": unchecked"
        case .otherApp(let pid):
            secureInputNote = NSRunningApplication(processIdentifier: pid)?.localizedName.map { "\($0) has secure keyboard entry on" }
            return Self.passwordField + ": other_app"
        }
    }

    /// The live answer: the app in front, or in Private Drive the shared app.
    func liveTextTarget() -> SecureFieldMask.TextTarget {
        let front = frontmostPID()
        if targetApp != nil, restrictClicksToTarget, let pid = keyTarget()?.pid {
            return SecureFieldMask.liveTextTarget(.app(pid), front: front)
        }
        return SecureFieldMask.liveTextTarget(.screen(front: front), front: front)
    }
}
