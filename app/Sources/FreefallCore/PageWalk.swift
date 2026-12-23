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
    private var levels: [String] = []  // of each line that is a heading, "" where the app does not say
    private var level = ""
    private var open: PageLine?
    private var seen = Set<AnyHashable>()
    private var nodes = 0
    private var inPage = 0  // web areas around the element being read
    private var left: Int
    private var end = 0.0
    private var cut: String?
    private var trimmed = false  // a text was longer than a whole reading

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
            out = (walk.lines, walk.cut ?? (walk.trimmed ? "characters" : nil))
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
        guard let whole = ax.read(n) else { return nil }
        let f = bounded(whole)
        guard !f.role.isEmpty, !ElementContext.isSecure(role: f.role, subrole: f.subrole),
              !Self.skipped.contains(f.role), !Self.skippedSubroles.contains(f.subrole) else { return nil }
        if inPage == 0, Self.furniture.contains(f.role) || f.subrole == "AXTabButton" { return nil }  // no other tab's name
        return f
    }

    /// No text is looked at beyond what fits; an app may hand over megabytes in one. Counted in Unicode scalars: one letter can
    /// carry millions of marks.
    private mutating func bounded(_ f: PageFacts<Node>) -> PageFacts<Node> {
        let most = limits.characters + 1000
        func short(_ s: String) -> String? {
            let u = s.unicodeScalars
            return u.index(u.startIndex, offsetBy: most, limitedBy: u.endIndex).flatMap { $0 == u.endIndex ? nil : String(u[..<$0]) }
        }
        var f = f
        for k in [\PageFacts<Node>.title, \.label, \.placeholder, \.value] {
            if let s = short(f[keyPath: k]) { (f[keyPath: k], trimmed) = (s, true) }
        }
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
            level = f.value
            line("heading", f, depth: depth)
            level = ""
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
            var from = [lines.count]  // where each child's lines begin
            for c in f.children where cut == nil {
                visit(c, kept: kept, depth: depth + 1)
                from.append(lines.count)
            }
            // An icon or a rating that only its description tells.
            if before == (lines.count, open?.parts.count ?? 0), f.role != "AXWindow", f.role != "AXWebArea", !isHidden(f) {
                add(PagePart(text: [f.value, f.title, f.label].first { !Self.clean($0).isEmpty } ?? ""))
            }
            if !inline {
                close()
                from[from.count - 1] = lines.count
                join(from)
            }
        }
    }

    // MARK: - Cards

    /// A shop of plain <div><h2>name</h2><p>price</p></div>: two or more such groups side by side are one item each. A
    /// browser may leave the divs out; then a name and what follows it, up to the next name. Its heading stays marked.
    private mutating func join(_ from: [Int]) {
        let cards = zip(from, from.dropFirst()).map { $0..<$1 }.filter(isCard)
        if cards.count > 1 {
            // A number right before the first may be the price of the first: then each group holds the next one's.
            if let first = cards.first?.lowerBound, first > 0, lines[first - 1].kind == nil, hasNumber(lines[first - 1]) { return }
            return cards.reversed().forEach { merge($0) }
        }
        // Without the groups only an even list tells what belongs to which name: headings of one level, each with as many
        // lines after it, but for the last, behind which the page may go on. Whatever stands before the first may be the
        // first one's own, above its name. So only the start of the page or its title may; else all stay as they are.
        guard cut == nil, let start = from.first else { return }
        let heads = (start..<lines.count).filter { lines[$0].kind == "heading" }
        let after = heads.map { h in lines[(h + 1)...].prefix { $0.kind == nil }.count }
        guard heads.count > 1, let last = heads.last, !levels[last].isEmpty else { return }
        let n = after[heads.count - 2]
        guard n > 0, after[heads.count - 1] >= n else { return }
        var run = [last]
        for i in heads.indices.dropLast().reversed() {
            guard after[i] == n, heads[i] + n + 1 == run[0], levels[heads[i]] == levels[last] else { break }
            run.insert(heads[i], at: 0)
        }
        guard run.count > 1, isTitle(before: run[0]) else { return }
        let items = run.map { $0..<$0 + n + 1 }
        if items.allSatisfy(isCard) { items.reversed().forEach { merge($0) } }
    }

    private func hasNumber(_ l: PageLine) -> Bool {
        l.parts.contains { [$0.text, $0.value].contains { $0?.contains(where: \.isNumber) ?? false } }
    }

    /// Nothing at all, or a heading of a higher level than the one at `i`, without a number in it.
    private func isTitle(before i: Int) -> Bool {
        guard i > 0 else { return true }
        guard lines[i - 1].kind == "heading", !hasNumber(lines[i - 1]), let up = Int(levels[i - 1]), let own = Int(levels[i]) else { return false }
        return up < own
    }

    private func isCard(_ r: Range<Int>) -> Bool {
        guard (2...8).contains(r.count), lines[r].filter({ $0.kind == "heading" }).count == 1,
              lines[r].allSatisfy({ $0.kind == nil || $0.kind == "heading" }) else { return false }
        let parts = lines[r].flatMap(\.parts)
        return parts.count <= limits.parts && parts.reduce(0) { $0 + ($1.text?.count ?? 0) + ($1.value?.count ?? 0) } <= 400
    }

    private mutating func merge(_ r: Range<Int>) {
        let parts = lines[r].flatMap { l in l.kind == nil ? l.parts : l.parts.map { PagePart(role: "heading", text: $0.text, value: $0.value) } }
        lines.replaceSubrange(r, with: [PageLine(kind: "item", parts: parts)])
        levels.replaceSubrange(r, with: [""])
    }

    // MARK: - Does it go on out of view?

    /// The window is known to show all it has: no web page, no scroll bar, and nothing in a scroll area reaches out of it.
    /// Whatever cannot be told is a no. Blocks its caller for at most `seconds`.
    public func fits(_ root: Node, nodes: Int = 400, seconds: Double = 0.15) -> Bool {
        let end = ax.now() + seconds
        var next = [root], count = 0
        while let n = next.popLast() {
            count += 1
            guard count <= nodes, ax.now() < end, let f = ax.read(n), f.role != "AXWebArea", f.role != "AXScrollBar" else { return false }
            if f.role == "AXScrollArea" {
                guard let area = f.frame else { return false }
                for c in f.children {
                    guard let r = ax.read(c)?.frame, r.minY >= area.minY - 1, r.maxY <= area.maxY + 1 else { return false }
                }
            }
            next += f.children
        }
        return true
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
            // Cleaned before it is counted.
            var t = Self.scrubbed(Self.clean(s), digest: ax.digest)
            if t.unicodeScalars.count > left {
                t = String(t.unicodeScalars.prefix(left))
                cut = "characters"
            }
            left -= t.unicodeScalars.count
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
        if let o = open, !o.parts.isEmpty {
            lines.append(o)
            levels.append(o.kind == "heading" ? level : "")
        }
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

    /// Addresses in the text as in `AXPage`: no user name, no password, and a query only as its digest; also those without a
    /// scheme (localhost:3000/a?token=, /a?token=, x.io/a#access_token=).
    static func scrubbed(_ s: String, digest: (String) -> String) -> String {
        guard s.contains(where: { "?@#:;".contains($0) }) else { return s }
        // Word by word, so the patterns below, which look anew from every letter, never meet a long one.
        return s.split(separator: " ", omittingEmptySubsequences: false).map { word in
            guard word.contains(where: { "?@#:;".contains($0) }) else { return String(word) }
            guard word.unicodeScalars.count > longWord else { return scrub(String(word), digest) }
            // Chinese and Japanese have no spaces; an address is plain ASCII. What is longer still is left out.
            var out = "", run = ""
            func flush() {
                out += run.utf8.count > longWord ? "\u{2026}" : scrub(run, digest)
                run = ""
            }
            for c in word {
                if c.isASCII { run.append(c) } else { flush(); out.append(c) }
            }
            flush()
            return out
        }.joined(separator: " ")
    }

    private static var longWord: Int { 600 }

    private static func scrub(_ s: String, _ digest: (String) -> String) -> String {
        var out = s
        for m in PageAddress.address.matches(in: s, range: NSRange(s.startIndex..., in: s)).reversed() {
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
        for m in PageAddress.query.matches(in: out, range: NSRange(out.startIndex..., in: out)).reversed() {
            guard let r = Range(m.range, in: out) else { continue }
            var raw = String(out[r].dropFirst()), tail = ""
            while let c = raw.last, ".,;:!)]".contains(c) { tail = String(raw.removeLast()) + tail }
            if !raw.isEmpty { out.replaceSubrange(r, with: "?~" + digest(raw) + tail) }
        }
        out = PageAddress.parameter.stringByReplacingMatches(in: out, range: NSRange(out.startIndex..., in: out), withTemplate: "")
        return out
    }
}

private enum PageAddress {
    static let address = try! NSRegularExpression(pattern:
        #"[A-Za-z][A-Za-z0-9+.-]*://[^\s"'<>]+"#  // with a scheme
        + #"|(?<![\w@/])(?:[\w.~%+-]+:[^\s/@]+@)?(?:[\w-]+\.)+[A-Za-z]{2,}(?::\d+)?(?:/[^\s"'<>?]*)?\?[^\s"'<>]+"#  // x.io/a?b
        + #"|(?<![\w/])[\w.~%+-]+:[^\s/@]+@[\w-][^\s"'<>]*"#)  // ana:pw@x.io, root:pw@localhost
    /// What Java servers and others put into the path: /a;jsessionid=...
    static let parameter = try! NSRegularExpression(pattern: #"(?<=[^\s;]);[\w.~%-]+=[^\s"'<>/?#;,]*"#)
    /// Whatever stands before it: a query of an address without a scheme or a host name, or one that sets something.
    static let query = try! NSRegularExpression(pattern:
        #"(?:(?<=/)|(?<=/[^\s"'<>?#]{1,200})|(?<=localhost)|(?<=:\d{2,5})|(?<=\.\d{1,3}))\?(?!~[0-9a-f]{8}(?![0-9a-f]))[^\s"'<>]+|[?#](?!~[0-9a-f]{8}(?![0-9a-f]))[^\s"'<>=]*=[^\s"'<>]*"#)
}
