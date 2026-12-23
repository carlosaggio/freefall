import AppKit
import FreefallCore

/// Fork (carlos/read-page): the whole text of the page or document in the front window, off-screen parts included, when the
/// planner asked for it (`read page`). The element table and the picture hold only what is on screen.
///
/// Only the window Drive works in, by the rules of the element table: `FrontScope` says which app (never another
/// running copy of it, never what lies behind), Private mode reads the shared app only. In a browser only the page itself,
/// so no other tab and nothing of the address bar. Runs on its own queue, never on main; every element gets its own
/// messaging timeout, because an app can hang.
enum PageReader {
    static let queue = DispatchQueue(label: "freefall.page", qos: .userInitiated)

    /// `app` nil: Freefall shows no app the task may read. `scope`: what the picture's password mask covers now.
    /// `unlessShown`: a window known to show all it has is not read.
    static func read(_ id: String, unlessShown: Bool = false, app: @escaping () -> NSRunningApplication?,
                     scope: @escaping (pid_t) -> SecureFieldMask.Scope) -> PageText {
        guard let a = app() else { return PageText(queryID: id, error: "no_app") }
        let pid = a.processIdentifier
        return read(id, name: a.localizedName, browser: a.bundleIdentifier.map(DriveScope.browsers.contains) ?? false,
                    unlessShown: unlessShown, Source(
            front: { app()?.processIdentifier == pid ? front(pid) : nil },
            area: { webArea(pid, in: $0) },
            page: { WebPage.current(pid: pid, within: search) },
            same: { CFEqual($0.element, $1.element) },
            hidden: {
                // The same verdict as the picture's. A check under way is waited for a moment; what cannot be hidden is not read.
                for i in 0..<6 {
                    if i > 0 { usleep(70_000) }
                    if case .mask(let rects) = SecureFieldMask.shared.verdict(scope(pid)) { return rects }
                }
                return nil
            },
            access: live))
    }

    /// Where a reading comes from: Accessibility, or plain values in tests.
    struct Source<Node> {
        var front: () -> Node?  // the front window; nil too when the app is no longer in front
        var area: (Node) -> Node?  // the page of the tab in front
        var page: () -> AXPage?
        var same: (Node, Node) -> Bool
        var hidden: () -> [CGRect]?  // nil: a password field that cannot be hidden
        var access: ([CGRect]) -> PageAccess<Node>
    }

    static func read<Node>(_ id: String, name: String?, browser: Bool, unlessShown: Bool, _ from: Source<Node>) -> PageText {
        func none(_ why: String) -> PageText { PageText(queryID: id, app: name, error: why) }
        guard let window = from.front() else { return none("no_window") }
        // A browser does not say reliably how long its page is: always read.
        if unlessShown, !browser, PageWalk(from.access([])).fits(window) { return PageText(queryID: id, app: name, shown: true) }
        guard let hidden = from.hidden() else { return none("held") }
        let page = from.page()
        guard let root = browser ? from.area(window) : window else { return none("no_text") }
        let (lines, cut) = PageWalk(from.access(hidden)).text(of: root)
        // Another app, window or page came forward while this one was read: the text may be of both.
        guard let now = from.front(), from.same(now, window), from.page()?.url == page?.url else { return none("changed") }
        guard !lines.isEmpty else { return none("no_text") }
        return PageText(queryID: id, app: name, page: page, lines: lines, cut: cut)
    }

    /// Seconds for one search for the web page in the window.
    static let search = 0.3

    private static func front(_ pid: pid_t) -> AXNode? {
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.2)
        return app.node(kAXFocusedWindowAttribute) ?? app.node(kAXMainWindowAttribute)
    }

    /// The page of the tab in front.
    private static func webArea(_ pid: pid_t, in window: AXNode) -> AXNode? {
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.2)
        if let area = WebPage.webArea(above: app.focused, within: search), AXSearch.isInside(area, window) { return area }
        return window.first(maxNodes: 400, within: search, where: { $0.role == "AXWebArea" })
    }

    private struct Key: Hashable {
        let element: AXUIElement
        static func == (a: Key, b: Key) -> Bool { CFEqual(a.element, b.element) }
        func hash(into h: inout Hasher) { h.combine(CFHash(element)) }
    }

    static func live(hidden: [CGRect]) -> PageAccess<AXNode> {
        PageAccess(
            read: { facts($0) },
            id: { AnyHashable(Key(element: $0.element)) },
            secret: { n, f in isSecret(f) { SecureFieldMask.fieldNames(n.element) } },
            hidden: { f in hidden.contains { $0.contains(CGPoint(x: f.midX, y: f.midY)) } },
            now: { ProcessInfo.processInfo.systemUptime },
            digest: WebPage.digest)
    }

    static func isSecret<Node>(_ f: PageFacts<Node>, names: () -> SecureFieldMask.AXRead<[String]>) -> Bool {
        guard !f.value.isEmpty else { return false }
        if SecureFieldMask.namesCredential([f.title, f.label, f.placeholder]) { return true }
        // Its label may be an element of its own. No answer: what stands in it is not sent.
        guard case .value(let names) = names() else { return true }
        return SecureFieldMask.namesCredential(names)
    }

    private static let names = [kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute, kAXPlaceholderValueAttribute,
                                kAXPositionAttribute, kAXSizeAttribute, kAXChildrenAttribute]

    /// All of one element in one call: a page has thousands.
    private static func facts(_ n: AXNode) -> PageFacts<AXNode>? {
        AXUIElementSetMessagingTimeout(n.element, AXNode.quick)
        var got = values(n, names + [kAXValueAttribute])
        var long: String?
        if got == nil {
            // A document too long to hand over at once: the start of it.
            got = values(n, names)
            if got != nil { long = start(n, PageLimits().characters + 1) }
        }
        return got.flatMap { facts(of: $0, long: long) }
    }

    /// `v`: the answers for `names`, then the value.
    static func facts(of v: [AnyObject], long: String? = nil) -> PageFacts<AXNode>? {
        guard let role = v[0] as? String else { return nil }
        // The subrole is what tells a password field: no plain "there is none" means it stays out.
        guard v[1] is String || isAbsent(v[1]) else { return nil }
        func text(_ i: Int) -> String {
            guard i < v.count else { return "" }
            if let s = v[i] as? String { return s }
            return (v[i] as? NSNumber)?.stringValue ?? ""
        }
        return PageFacts(role: role, subrole: text(1), title: text(2), label: text(3), placeholder: text(4), value: long ?? text(8),
                         frame: frame(v[5], v[6]), children: (v[7] as? [AXUIElement] ?? []).map(AXNode.init))
    }

    private static func values(_ n: AXNode, _ names: [String]) -> [AnyObject]? {
        var out: CFArray?
        guard AXUIElementCopyMultipleAttributeValues(n.element, names as CFArray, AXCopyMultipleAttributeOptions(), &out) == .success,
              let list = out as? [AnyObject], list.count == names.count else { return nil }
        return list
    }

    /// An attribute this element does not have comes back as an AXValue holding the error.
    private static func isAbsent(_ v: AnyObject) -> Bool {
        if v is NSNull { return true }
        guard CFGetTypeID(v) == AXValueGetTypeID() else { return false }
        let value = v as! AXValue
        var err = AXError.success
        guard AXValueGetType(value) == .axError, AXValueGetValue(value, .axError, &err) else { return false }
        return err == .noValue || err == .attributeUnsupported
    }

    private static func frame(_ position: AnyObject, _ size: AnyObject) -> CGRect? {
        guard CFGetTypeID(position) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
        var p = CGPoint.zero, s = CGSize.zero
        guard AXValueGetValue(position as! AXValue, .cgPoint, &p), AXValueGetValue(size as! AXValue, .cgSize, &s) else { return nil }
        return CGRect(origin: p, size: s)
    }

    private static func start(_ n: AXNode, _ count: Int) -> String? {
        guard let total = n.attr(kAXNumberOfCharactersAttribute) as? Int, total > 0 else { return nil }
        var range = CFRange(location: 0, length: min(total, count))
        guard let arg = AXValueCreate(.cfRange, &range) else { return nil }
        var out: CFTypeRef?
        guard AXUIElementCopyParameterizedAttributeValue(n.element, kAXStringForRangeParameterizedAttribute as CFString, arg, &out) == .success
        else { return nil }
        return out as? String
    }
}
