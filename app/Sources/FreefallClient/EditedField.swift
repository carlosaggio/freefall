import AppKit
import ApplicationServices
import Foundation
import FreefallCore

/// Fork (carlos/clear-text), Drive: what the text field that has the keyboard holds before and after an edit. Keys are only
/// put in a queue; the app applies them later. So the brain's next line, or its `done`, went ahead of them (24 Dec 2026,
/// WhatsApp). An edit is over when it shows in the field, and the brain hears what the field holds then.
extension Executor {
    enum Edit: Equatable {
        case typed(String)
        case selectAll
        case removes  // backspace, cmd+x
        case changes  // one letter, cmd+v, cmd+z
    }

    static func edit(_ cmd: Command, held: HeldState) -> Edit? {
        switch cmd {
        case .type(let text): return text.isEmpty ? nil : .typed(text)
        case .press(let raw):
            let keys = raw.map { Keys.normalize($0) ?? $0 }
            if isSelectAll(keys, held: held) { return .selectAll }
            let mains = keys.filter { !Keys.isModifier($0) }
            guard held.isEmpty, mains.count == 1, let key = mains.first else { return nil }
            if key == "delete" || key == "forwarddelete" { return .removes }
            let mods = Keys.flags(for: keys.filter(Keys.isModifier))
            if mods == Keys.flags(for: ["cmd"]) { return key == "x" ? .removes : key == "v" || key == "z" ? .changes : nil }
            return mods & ~Keys.flags(for: ["shift"]) == 0 && (key.count == 1 || key == "space") ? .changes : nil
        default: return nil
        }
    }

    struct EditedField {
        var text: () -> String?  // nil: it does not say
        var range: () -> NSRange?
        var select: (NSRange) -> Bool
        /// Part of a web page, which may keep its selection to itself.
        var inPage: () -> Bool
        var focused: () -> Bool
        /// The field's own value; nil when `text` is put together from the texts inside it, which loses line breaks and cells.
        var own: () -> String?

        init(text: @escaping () -> String?, range: @escaping () -> NSRange?, select: @escaping (NSRange) -> Bool,
             inPage: @escaping () -> Bool = { false }, focused: @escaping () -> Bool = { true },
             own: (() -> String?)? = nil) {
            (self.text, self.range, self.select, self.inPage, self.focused, self.own) = (text, range, select, inPage, focused, own ?? text)
        }

        init(_ node: AXNode, pid: pid_t) {
            let f = AXTextField(node)
            self.init(text: {
                node.timed { n in
                    guard !n.role.isEmpty else { return nil }
                    return Self.text(value: n.value, count: n.attr(kAXNumberOfCharactersAttribute) as? Int, placeholder: n.string(kAXPlaceholderValueAttribute)) {
                        Executor.staticText(n)?.joined(separator: " ")
                    }
                }
            }, range: { node.timed { _ in f.readRange() } },
            select: { r in node.timed { _ in f.isSettable(kAXSelectedTextRangeAttribute) && f.setRange(r) } },
            inPage: { Executor.inWebPage(node, pid: pid) }, focused: {
                guard Apps.frontmost?.processIdentifier == pid, let now = AXNode.application(pid: pid).timed({ $0.focused }) else { return false }
                return CFEqual(now.element, node.element)
            }, own: { node.timed { $0.value } })
        }

        /// An empty field may have no value at all (Catalyst) or give its placeholder. `inside`: the texts in a rich editor.
        static func text(value: String?, count: Int?, placeholder: String?, inside: () -> String?) -> String? {
            if count == 0, value.map({ TypedText.clean($0).isEmpty || $0 == placeholder }) ?? true { return "" }
            if let value, !TypedText.clean(value).isEmpty { return value }
            return inside() ?? value
        }
    }

    /// The ordinary text field with the focus: never a password field, nor one named after a credential.
    func liveEditedField() -> EditedField? {
        guard let node = focusedField(), let pid = Apps.frontmost?.processIdentifier else { return nil }
        guard !node.timed({ $0.isSecure }), case .value(let names) = SecureFieldMask.fieldNames(node.element),
              !SecureFieldMask.namesCredential(names) else { return nil }
        return EditedField(node, pid: pid)
    }

    static let selectedNothing = "select_all_unverified: nothing was selected"
    static let selectAllNothing = "select_all_nothing: nothing was selected"
    static let fieldLimit = 2000

    /// After the keys of `edit` went out. `confirmed`: the text was read back already.
    func settle(_ edit: Edit, _ f: EditedField, before: String?, confirmed: Bool, _ out: inout ExecOutcome) {
        func wait(_ seconds: Double, _ until: () -> Bool) -> Bool {
            for _ in 0..<max(1, Int((seconds / 0.02).rounded())) {
                if until() { return true }
                guard goesOn() else { return false }
            }
            return until()
        }
        switch edit {
        case .selectAll:
            // Where cmd+a does nothing (the menu item is greyed out in WhatsApp) a backspace after it takes one letter and
            // new text is added to the old. So what is selected counts, not that the keys went out.
            // One rule: the text is selected for the app only when nothing is, the field itself says the text, and it is one
            // line without a tab: a message box, a search or form field. Blocks and cells may be what the app keeps apart.
            guard let before, !TypedText.clean(before).isEmpty, f.range() != nil else { return }
            let least = TypedText.clean(before).utf16.count
            func all() -> Bool { f.range().map { $0.length >= least } ?? false }
            // Something is selected: the block or the cell the app means (Notion, a table in Notes). Never more than that.
            if wait(0.2, { (f.range()?.length ?? 0) > 0 }) || stopRequested() { return }
            // The keys may have moved the focus. Then nothing is known of what is selected there.
            guard f.focused(), !stopRequested(), let caret = f.range(), caret.length == 0 else { return }
            let own = f.own().flatMap { TypedText.clean($0).isEmpty ? nil : $0 }
            if let own, !own.contains(where: Self.parts) {
                if f.select(NSRange(location: 0, length: own.utf16.count)), wait(0.2, all) {
                    out.observed["selected"] = "ax"
                    return
                }
                guard !stopRequested(), f.range()?.length == 0, !f.inPage() else { return }
                (out.ok, out.error) = (false, Self.selectedNothing + ", the field holds \(own.utf16.count) characters")
            } else if f.inPage() {
                return
            } else if let own, Self.inEmptyPart(own, caret.location) {
                out.observed["selected"] = "nothing"  // typing there replaces nothing; the brain lets nothing else follow
            } else {
                (out.ok, out.error) = (false, Self.selectAllNothing)
            }
            return
        case .typed(let text):
            if !confirmed, let before { _ = wait(driveSettleTimeout) { f.text().map { TypedText.check(text, before: before, after: $0) == .landed } ?? true } }
        case .removes, .changes:
            if let before, edit == .changes || !before.isEmpty { _ = wait(0.4) { f.text() != before } }
        }
        report(f, before: before, &out)
    }

    static func parts(_ c: Character) -> Bool { c.isNewline || c == "\t" }

    /// The caret stands in an empty line, or an empty cell between tabs.
    static func inEmptyPart(_ text: String, _ caret: Int) -> Bool {
        guard caret >= 0, caret <= text.utf16.count else { return false }
        let at = String.Index(utf16Offset: caret, in: text)
        return (text[..<at].last.map(parts) ?? true) && (text[at...].first.map(parts) ?? true)
    }

    /// Counted in Unicode scalars: one visible character can carry hundreds.
    static func short(_ s: String, _ most: Int) -> String { String(String.UnicodeScalarView(s.unicodeScalars.prefix(most))) }

    func report(_ f: EditedField, before: String?, _ out: inout ExecOutcome) {
        guard !stopRequested(), let now = f.text() else { return }
        out.observed["field"] = Self.short(now, Self.fieldLimit)
        out.observed["field_chars"] = String(now.unicodeScalars.count)
        if let before { out.observed["field_before"] = Self.short(before, Self.fieldLimit) }
    }
}

public extension ExecOutcome {
    /// `observed` for a log: what a field holds is for the brain only.
    var loggable: [String: String] { observed.filter { $0.key != "field" && $0.key != "field_before" } }
}
