import AppKit
import CryptoKit
import FreefallCore

/// Fork (carlos/drive-privacy-typing-uitest): the page in the front window of a web browser or web view,
/// from accessibility, for the brain's page checklist. Never the query, a user name or a password (AXPage).
enum WebPage {
    static func current(pid: pid_t, within: Double? = nil) -> AXPage? {
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.3)
        guard let window = app.node(kAXFocusedWindowAttribute) ?? app.node(kAXMainWindowAttribute) else { return nil }
        // The web view around the focused element, else the first one in the window.
        guard let area = webArea(above: app.focused, within: within) ?? window.first(maxNodes: 400, within: within, where: { $0.role == "AXWebArea" }),
              let raw = url(area), let address = AXPage.address(raw, digest: digest) else { return nil }
        let title = area.title.isEmpty ? window.title : area.title
        return AXPage(url: address, title: title.isEmpty ? nil : String(title.prefix(120)))
    }

    /// The outermost web area around `node` (a frame inside a page is not the page).
    /// Fork: `within` as in `AXNode.first`.
    static func webArea(above node: AXNode?, within: Double? = nil) -> AXNode? {
        let end = within.map { ProcessInfo.processInfo.systemUptime + $0 }
        var found: AXNode?
        var p = node
        for _ in 0..<40 {
            guard let n = p else { break }
            if let end {
                guard ProcessInfo.processInfo.systemUptime < end else { return nil }
                AXUIElementSetMessagingTimeout(n.element, AXNode.quick)
            }
            let role = n.role
            if role == "AXWebArea" { found = n }
            if role == "AXWindow" || role == "AXApplication" { break }
            p = n.parent
        }
        return found
    }

    static func url(_ area: AXNode) -> String? {
        if let u = area.attr(kAXURLAttribute) as? URL { return u.absoluteString }
        return area.string(kAXURLAttribute)
    }

    /// Where a link leads, written like a page's address (no query, no user name); nil for anything else.
    static func link(_ n: AXNode) -> String? {
        url(n).flatMap { AXPage.address($0, digest: digest) }.flatMap { $0.count <= 300 ? $0 : nil }
    }

    static func digest(_ s: String) -> String {
        SHA256.hash(data: Data(s.utf8)).prefix(4).map { String(format: "%02x", $0) }.joined()
    }
}
