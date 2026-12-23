import AppKit
import FreefallCore

/// Fork: a web address opened in one browser process. macOS opens an address in "Google Chrome" and picks any
/// running copy; with a second one (its own --user-data-dir) that was the owner's (23 Dec 2026). No macOS call
/// names a process without the Automation permission, so Drive does what a person does: a new tab, the address,
/// Return, each key only while that process is in front.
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

    /// The process a web address belongs in: the copy of this browser in front, else the one the task works in.
    func instance(of pids: [pid_t]) -> pid_t? {
        frontmostPID().flatMap { pids.contains($0) ? $0 : nil } ?? preferredInstance(pids)
    }

    /// The process in front already shows this address.
    func shows(_ url: URL, _ pid: pid_t) -> Bool {
        func bare(_ s: String?) -> String? { s.flatMap { AXPage.address($0, digest: WebPage.digest) }.map { $0.hasSuffix("/") ? String($0.dropLast()) : $0 } }
        guard frontmostPID() == pid, url.fragment == nil, let now = pageAddress(pid) else { return false }
        // `now` is an address already: its query is a digest, so it is compared as it is.
        return (now.hasSuffix("/") ? String(now.dropLast()) : now) == bare(url.absoluteString)
    }

    /// Opens `url` in `pid` and nowhere else. nil: done; else the outcome's error.
    func openInTab(_ url: URL, pid: pid_t) -> String? {
        func fail(_ why: String) -> String { "open_failed: \(why), so the address was not opened" }
        guard held.isEmpty else { return fail("a key is held down") }
        guard frontmostPID() == pid || raiseInstance(pid) else { return fail("the browser of this task did not come to the front") }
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
        guard bar({ $0.focused && ($0.text == nil || $0.text == text) }) else { return fail("the browser's address bar shows something else") }
        return post(.press(keys: ["return"]))
    }
}
