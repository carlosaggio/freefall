import AppKit
import FreefallCore

/// Fork: a web address opened in one browser process. macOS opens an address in "Google Chrome" and picks any
/// running copy; with a second one (its own --user-data-dir) that was the owner's (23 Dec 2026). No macOS call
/// names a process without the Automation permission, so Drive does what a person does: a new tab, the address,
/// Return, each key only while that process is in front. Always a new load: a page that is shown already may be an old
/// one, or the browser's own error page.
extension Executor {
    /// The browser's own address field, as accessibility gives it.
    struct AddressBar: Equatable {
        var focused: Bool
        var text: String?
    }

    static func liveAddressBar(_ pid: pid_t) -> AddressBar {
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.3)
        guard let f = app.focused, SecureFieldMask.fieldRoles.contains(f.role), WebPage.webArea(above: f) == nil else {
            return AddressBar(focused: false, text: nil)
        }
        return AddressBar(focused: true, text: f.value)
    }

    /// The process a web address belongs in: the copy of this browser the task works in, else the one in front.
    /// nil: not known.
    func instance(of pids: [pid_t]) -> pid_t? {
        preferredInstance(pids) ?? frontmostPID().flatMap { pids.contains($0) ? $0 : nil }
    }

    static let noKnownCopy = "open_failed: several copies of this browser run and it is not known which one this task works in, so the "
        + "address was not opened. Bring the right one to the front first"

    /// `raiseInstance`: up to 20 tries, 50 ms apart; Stop ends it.
    func comesForward(_ pid: pid_t, attempt: () -> Bool) -> Bool {
        for _ in 0..<20 {
            guard !stopRequested() else { return false }
            if attempt() { return true }
            Thread.sleep(forTimeInterval: 0.05)
        }
        return false
    }

    /// An address as a bar may show it: without `http://`, or with a slash at its end.
    static func plain(_ address: String) -> String {
        let bare = address.hasPrefix("http://") ? String(address.dropFirst(7)) : address
        return bare.hasSuffix("/") && !bare.contains("?") && !bare.contains("#") ? String(bare.dropLast()) : bare
    }

    /// Opens `url` in `pid` and nowhere else. nil: done; else the outcome's error.
    func openInTab(_ url: URL, pid: pid_t) -> String? {
        func fail(_ why: String) -> String { "open_failed: \(why), so the address was not opened" }
        guard held.isEmpty else { return fail("a key is held down") }
        guard frontmostPID() == pid || raiseInstance(pid) else {
            return stopRequested() ? Self.stoppedLine : fail("the browser of this task did not come to the front")
        }
        func post(_ cmd: Command) -> String? {
            var after = held
            do {
                try postAll(EventPlanner.plan(cmd, mapping: nil, held: &after), to: .system, beforeKey: { [unowned self] in self.frontmostPID() == pid })
            } catch let refused as RefusedPrompt {
                return refused.message
            } catch let refused as RefusedText {
                return refused.message
            } catch {
                return stopRequested() ? Self.stoppedLine : fail("the browser of this task left the front")
            }
            return nil
        }
        func bar(_ ready: (AddressBar) -> Bool) -> Bool {
            for _ in 0..<100 {  // 2 s
                if ready(addressBar(pid)) { return true }
                guard goesOn() else { return false }
            }
            return false
        }
        let text = url.absoluteString
        if let why = post(.press(keys: ["cmd", "t"])) { return why }
        guard bar({ $0.focused }) else { return fail("the browser's address bar did not take the focus") }
        if let why = post(.type(text: text)) { return why }
        // Takes away what the browser completed by itself.
        if let why = post(.press(keys: ["forwarddelete"])) { return why }
        guard bar({ $0.focused && $0.text.map(Self.plain) == Self.plain(text) }) else { return fail("the browser's address bar shows something else") }
        return post(.press(keys: ["return"]))
    }
}
