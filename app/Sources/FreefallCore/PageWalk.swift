import CoreGraphics
import Foundation

/// Fork (carlos/read-page): what one accessibility element says, for `PageWalk`.
public struct PageFacts<Node> {
    public var role: String
    public var subrole: String
    public var title: String
    public var label: String
    public var placeholder: String
    public var value: String
    public var frame: CGRect?
    public var children: [Node]

    public init(role: String, subrole: String = "", title: String = "", label: String = "", placeholder: String = "",
                value: String = "", frame: CGRect? = nil, children: [Node] = []) {
        self.role = role
        self.subrole = subrole
        self.title = title
        self.label = label
        self.placeholder = placeholder
        self.value = value
        self.frame = frame
        self.children = children
    }
}

/// How `PageWalk` reads the elements: Accessibility in the app, plain values in tests.
public struct PageAccess<Node> {
    /// nil: it did not answer or its role is unknown. It and what is under it are left out.
    public var read: (Node) -> PageFacts<Node>?
    public var id: (Node) -> AnyHashable
    /// This text field is named after a password, a code or a card: what stands in it stays out.
    public var secret: (Node, PageFacts<Node>) -> Bool
    /// The picture hides what is here (SecureFieldMask).
    public var hidden: (CGRect) -> Bool
    public var now: () -> Double
    public var digest: (String) -> String

    public init(read: @escaping (Node) -> PageFacts<Node>?, id: @escaping (Node) -> AnyHashable,
                secret: @escaping (Node, PageFacts<Node>) -> Bool, hidden: @escaping (CGRect) -> Bool,
                now: @escaping () -> Double, digest: @escaping (String) -> String) {
        self.read = read
        self.id = id
        self.secret = secret
        self.hidden = hidden
        self.now = now
        self.digest = digest
    }
}

public struct PageLimits: Sendable {
    public var nodes = 4000
    public var characters = 12_000
    public var seconds = 0.7
    public var lines = 1000
    public var depth = 150
    public var parts = 24  // of one line; a longer one goes on in the next
    public init() {}
}

/// The text of a page or document in reading order: one line per text, a table row or a list item on one line, headings
/// and controls marked. Never a password field or anything under it, never the value of a field named after a
/// credential, nothing the picture hides, no query or user name of an address.
public struct PageWalk<Node> {
    let ax: PageAccess<Node>
    let limits: PageLimits
    private var lines: [PageLine] = []
    private var open: PageLine?
    private var seen = Set<AnyHashable>()
    private var nodes = 0
    private var inPage = 0  // web areas around the element being read
    private var left: Int
    private var end = 0.0
    private var cut: String?

    public init(_ ax: PageAccess<Node>, limits: PageLimits = PageLimits()) {
        self.ax = ax
        self.limits = limits
        left = limits.characters
    }

    /// Blocks its caller, so never on main. The walk goes as deep as the page: a queue's thread has a stack of only
    /// 512 KB, too small for `limits.depth`.
    public func text(of root: Node) -> (lines: [PageLine], cut: String?) {
        let done = DispatchSemaphore(value: 0)
        nonisolated(unsafe) var out: (lines: [PageLine], cut: String?) = ([], nil)
        nonisolated(unsafe) let (from, start) = (root, self)
        let t = Thread {
            var walk = start
            walk.end = walk.ax.now() + walk.limits.seconds
            walk.visit(from, kept: false, depth: 0)
            walk.close()
            out = (walk.lines, walk.cut)
            done.signal()
        }
        t.stackSize = 8 << 20
        t.qualityOfService = .userInitiated
        t.start()
        done.wait()
        return out
    }

    // MARK: - The walk

    private static var fields: Set<String> { ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"] }
    private static var controls: [String: String] {
        ["AXLink": "link", "AXButton": "button", "AXMenuButton": "menu", "AXPopUpButton": "menu", "AXCheckBox": "checkbox",
         "AXRadioButton": "radio", "AXSlider": "slider", "AXIncrementor": "slider", "AXTab": "tab", "AXMenuItem": "menu"]
    }
    /// The window's own furniture. In a web page these are parts of the page.
    private static var furniture: Set<String> { ["AXToolbar", "AXMenuBar", "AXMenu"] }
    /// Controls that say nothing, a table's columns (its rows hold the same cells) and list bullets.
    private static var skipped: Set<String> {
        ["AXScrollBar", "AXSplitter", "AXColumn", "AXGrowArea", "AXRuler", "AXListMarker", "AXBusyIndicator",
         "AXProgressIndicator", "AXValueIndicator"]
    }
    private static var skippedSubroles: Set<String> {
        ["AXCloseButton", "AXMinimizeButton", "AXZoomButton", "AXFullScreenButton", "AXToolbarButton"]
    }

    private mutating func facts(_ n: Node, depth: Int) -> PageFacts<Node>? {
        guard cut == nil else { return nil }
        if nodes >= limits.nodes || depth > limits.depth || lines.count >= limits.lines { cut = "nodes" }
        if ax.now() >= end { cut = "time" }
        guard cut == nil, seen.insert(ax.id(n)).inserted else { return nil }
        nodes += 1
        guard let f = ax.read(n), !f.role.isEmpty, !ElementContext.isSecure(role: f.role, subrole: f.subrole),
              !Self.skipped.contains(f.role), !Self.skippedSubroles.contains(f.subrole) else { return nil }
        if inPage == 0, Self.furniture.contains(f.role) || f.subrole == "AXTabButton" { return nil }  // no other tab's name
        return f
    }

    private func isHidden(_ f: PageFacts<Node>) -> Bool { f.frame.map(ax.hidden) ?? false }

    /// `kept`: in a table row or list item, whose texts stay on one line.
    private mutating func visit(_ n: Node, kept: Bool, depth: Int) {
        guard let f = facts(n, depth: depth) else { return }
        if Self.fields.contains(f.role) {
            if !isHidden(f) { field(n, f, kept: kept) }
            return
        }
        if let role = Self.controls[f.role] {
            if !isHidden(f) { control(role, f, depth: depth) }
            return
        }
        switch f.role {
        case "AXStaticText":
            guard !isHidden(f) else { return }
            let text = [f.value, f.title, f.label].first { !Self.clean($0).isEmpty } ?? ""
            if kept || !text.contains(where: \.isNewline) { return add(PagePart(text: text)) }
            close()
            for t in text.split(whereSeparator: \.isNewline) where cut == nil {
                add(PagePart(text: String(t)))
                close()
            }
        case "AXImage":
            let name = Self.clean(f.label).isEmpty ? f.title : f.label
            if !isHidden(f) { add(PagePart(role: "image", text: name)) }
        case "AXHeading" where !kept:
            line("heading", f, depth: depth)
        case "AXRow":
            line("row", f, depth: depth)
        case "AXList":
            close()
            for c in f.children where cut == nil { item(c, depth: depth + 1) }
        default:
            if f.subrole == "AXDocumentArticle" { return line("item", f, depth: depth) }
            let inline = kept || f.role == "AXCell", web = f.role == "AXWebArea"
            if web { inPage += 1 }
            defer { if web { inPage -= 1 } }
            if !inline { close() }
            let before = (lines.count, open?.parts.count ?? 0)
            for c in f.children where cut == nil { visit(c, kept: kept, depth: depth + 1) }
            // An icon or a rating that only its description tells.
            if before == (lines.count, open?.parts.count ?? 0), f.role != "AXWindow", f.role != "AXWebArea", !isHidden(f) {
                add(PagePart(text: [f.value, f.title, f.label].first { !Self.clean($0).isEmpty } ?? ""))
            }
            if !inline { close() }
        }
    }

    private mutating func line(_ kind: String, _ f: PageFacts<Node>, depth: Int) {
        close()
        open = PageLine(kind: kind, parts: [])
        let before = lines.count
        for c in f.children where cut == nil { visit(c, kept: true, depth: depth + 1) }
        if open?.parts.isEmpty ?? true, lines.count == before, !isHidden(f) {
            add(PagePart(text: [f.value, f.title, f.label].first { !Self.clean($0).isEmpty } ?? ""))
        }
        close()
    }

    /// One child of a list, whatever it is: its texts stay together.
    private mutating func item(_ n: Node, depth: Int) {
        close()
        open = PageLine(kind: "item", parts: [])
        visit(n, kept: true, depth: depth)
        close()
    }

    private mutating func field(_ n: Node, _ f: PageFacts<Node>, kept: Bool) {
        let name = [f.title, f.label, f.placeholder].first { !Self.clean($0).isEmpty } ?? ""
        guard !ax.secret(n, f) else { return add(PagePart(role: "field", text: name)) }
        guard !kept, f.value.contains(where: \.isNewline) else {
            return add(PagePart(role: "field", text: name, value: f.value))
        }
        // A document: a line for each paragraph, each still marked as what stands in a field.
        close()
        if !Self.clean(name).isEmpty { add(PagePart(role: "field", text: name)) }
        close()
        for t in f.value.split(whereSeparator: \.isNewline) where cut == nil {
            add(PagePart(role: "field", value: String(t)))
            close()
        }
    }

    private mutating func control(_ role: String, _ f: PageFacts<Node>, depth: Int) {
        var inner: [String] = []
        for c in f.children where cut == nil { texts(c, depth: depth + 1, into: &inner) }
        let own = Self.clean(f.title).isEmpty ? Self.clean(f.label) : Self.clean(f.title)
        // The name often repeats what is inside. Kept apart by a dot: "2" and "45" must not read as 245.
        let words = Self.words(own)
        inner = inner.filter { !own.isEmpty ? !Self.contains(words, Self.words($0)) : true }
        let text = ([own] + inner).filter { !$0.isEmpty }.joined(separator: " \u{00B7} ")
        var value: String?
        switch role {
        case "checkbox", "radio": value = ["1": "on", "0": "off", "2": "mixed"][f.value]
        case "menu", "slider": value = f.value
        default: break
        }
        let kind = f.subrole == "AXSwitch" || f.subrole == "AXToggle" ? "switch" : f.subrole == "AXTabButton" ? "tab" : role
        if !text.isEmpty || value != nil { add(PagePart(role: kind, text: text, value: value)) }
    }

    private mutating func texts(_ n: Node, depth: Int, into out: inout [String]) {
        guard let f = facts(n, depth: depth), !Self.fields.contains(f.role) else { return }
        let before = out.count
        if f.role != "AXStaticText" { for c in f.children where cut == nil { texts(c, depth: depth + 1, into: &out) } }
        guard out.count == before, !isHidden(f) else { return }
        if let t = [f.value, f.title, f.label].map(Self.clean).first(where: { !$0.isEmpty }), out.count < limits.parts { out.append(t) }
    }

    // MARK: - Lines

    private mutating func add(_ p: PagePart) {
        guard cut == nil else { return }
        func fit(_ s: String?) -> String? {
            guard let s else { return nil }
            // Cleaned before it is counted; a text far over the limit is not scrubbed whole.
            var t = Self.scrubbed(Self.clean(String(s.prefix(limits.characters + 1000))), digest: ax.digest)
            if t.count > left {
                t = String(t.prefix(left))
                cut = "characters"
            }
            left -= t.count
            return t.isEmpty ? nil : t
        }
        let text = fit(p.text), value = fit(p.value)
        guard text != nil || value != nil else { return }
        if open == nil { open = PageLine(parts: []) }
        if open!.parts.count >= limits.parts {
            let kind = open!.kind
            close()
            open = PageLine(kind: kind, parts: [])
        }
        open!.parts.append(PagePart(role: p.role, text: text, value: value))
    }

    private mutating func close() {
        if let o = open, !o.parts.isEmpty { lines.append(o) }
        open = nil
    }

    // MARK: - Text

    static func clean(_ s: String) -> String {
        s.split(whereSeparator: { $0.isWhitespace || $0.isNewline || $0 == "\u{FFFC}" }).joined(separator: " ")
    }

    private static func words(_ s: String) -> [String] {
        s.lowercased().split(whereSeparator: { !$0.isLetter && !$0.isNumber }).map(String.init)
    }

    private static func contains(_ all: [String], _ some: [String]) -> Bool {
        guard !some.isEmpty, some.count <= all.count else { return some.isEmpty }
        return (0...(all.count - some.count)).contains { Array(all[$0..<($0 + some.count)]) == some }
    }

    /// Addresses in the text as in `AXPage`: no user name, no password, and a query only as its digest.
    static func scrubbed(_ s: String, digest: (String) -> String) -> String {
        guard s.contains("://") || s.contains("?") || s.contains("@") else { return s }
        let pattern = #"[A-Za-z][A-Za-z0-9+.-]*://[^\s"'<>]+|(?<![\w@/])(?:[\w.~%+-]+:[^\s/@]+@)?(?:[\w-]+\.)+[A-Za-z]{2,}(?::\d+)?(?:/[^\s"'<>?]*)?\?[^\s"'<>]+|(?<![\w/])[\w.~%+-]+:[^\s/@]+@(?:[\w-]+\.)+[A-Za-z]{2,}[^\s"'<>]*"#
        guard let re = try? NSRegularExpression(pattern: pattern) else { return s }
        var out = s
        for m in re.matches(in: s, range: NSRange(s.startIndex..., in: s)).reversed() {
            guard let r = Range(m.range, in: out) else { continue }
            var raw = String(out[r]), tail = ""
            while let c = raw.last, ".,;:!)]".contains(c) { tail = String(raw.removeLast()) + tail }
            let bare = !raw.contains("://")
            guard let clean = AXPage.address(bare ? "http://" + raw : raw, digest: digest) else {
                // Another scheme, or one that cannot be taken apart: only what kind it is.
                out.replaceSubrange(r, with: (bare ? "" : raw.prefix(while: { $0 != ":" }) + "://") + "\u{2026}" + tail)
                continue
            }
            out.replaceSubrange(r, with: (bare ? String(clean.dropFirst(7)) : clean) + tail)
        }
        return out
    }
}
