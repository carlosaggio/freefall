import Foundation

/// Fork (carlos/drive-privacy-typing-uitest): did typed text arrive in a field? Compares what the field said
/// before and after. Web fields reformat what is typed (spaces, quotes, a phone number's dashes, capitals), so
/// letters and digits alone decide when the exact text is not there.
public enum TypedText {
    public enum Result: Equatable, Sendable {
        case landed
        /// The field reads as before: nothing arrived, or not yet.
        case unchanged
        /// Something arrived, not this text.
        case different
    }

    public static func check(_ text: String, before: String, after: String) -> Result {
        let (t, b, a) = (clean(text), clean(before), clean(after))
        guard !t.isEmpty else { return .landed }
        if count(t, in: a) > (count(t, in: b)) { return .landed }
        let (st, sb, sa) = (letters(t), letters(b), letters(a))
        // The field was selected and holds exactly the new text, which it may have held before too.
        if a == t || (!st.isEmpty && sa == st) { return .landed }
        if !st.isEmpty, count(st, in: sa) > count(st, in: sb) { return .landed }
        return a == b ? .unchanged : .different
    }

    public static func clean(_ s: String) -> String {
        let spaces = s.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
            .replacingOccurrences(of: "\u{00A0}", with: " ")
        let shown = spaces.unicodeScalars.filter { !("\u{200B}"..."\u{200F}").contains($0) && $0 != "\u{FEFF}" && $0 != "\u{FFFC}" }
        return String(String.UnicodeScalarView(shown)).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func letters(_ s: String) -> String { String(s.lowercased().filter { $0.isLetter || $0.isNumber }) }

    static func count(_ needle: String, in hay: String) -> Int {
        guard !needle.isEmpty else { return 0 }
        var n = 0
        var from = hay.startIndex
        while let r = hay.range(of: needle, range: from..<hay.endIndex) { n += 1; from = r.upperBound }
        return n
    }
}

public extension TypedText {
    /// Exactly `text` arrived, but only stuck to text that was there before ("--Test 4: ..." in the signature
    /// line). `own`: what Freefall typed just before; going on from that is no accident.
    static func joined(_ text: String, after: String, own: String?) -> Bool {
        let t = clean(text)
        let a = after.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\u{00A0}", with: " ")
        guard let first = t.first, let last = t.last else { return false }
        let edge: (Character) -> Bool = { !$0.isWhitespace }
        var found = false
        var from = a.startIndex
        while let r = a.range(of: t, range: from..<a.endIndex) {
            found = true
            let left = a[..<r.lowerBound], right = a[r.upperBound...]
            // The text may bring its own space or line break along.
            let startsStuck = edge(first) && text.first.map(edge) == true && left.last.map(edge) == true
                && !(own.map { !clean($0).isEmpty && left.hasSuffix(clean($0)) } ?? false)
            let endsStuck = edge(last) && text.last.map(edge) == true && right.first.map(edge) == true
            if !startsStuck && !endsStuck { return false }
            from = r.upperBound
        }
        return found
    }
}

/// Fork: the body of a message being written in a web page.
public enum ComposeBody {
    /// Where the signature's "--" line starts (UTF-16), when the body holds a signature and nothing else:
    /// no text above it and no quoted message below. nil for replies, drafts with text and ordinary fields.
    public static func signatureStart(_ raw: String) -> Int? {
        guard !quotes(raw), let at = delimiter(raw) else { return nil }
        guard raw[..<at].allSatisfy({ $0.isWhitespace || "\u{200B}\u{FEFF}".contains($0) }) else { return nil }
        let lines = raw[at...].split(whereSeparator: \.isNewline).filter { !$0.allSatisfy(\.isWhitespace) }
        guard lines.count <= 12, raw[at...].count <= 800 else { return nil }  // more than a signature
        return raw.utf16.distance(from: raw.startIndex, to: at)
    }

    /// A signature or a quoted message is in it: its end is not where writing goes on.
    public static func hasTail(_ raw: String) -> Bool { quotes(raw) || delimiter(raw) != nil }

    /// The first line that is just "--".
    static func delimiter(_ raw: String) -> String.Index? {
        var found: String.Index?
        raw.enumerateSubstrings(in: raw.startIndex..., options: .byLines) { line, range, _, stop in
            if line?.trimmingCharacters(in: .whitespaces) == "--" {
                found = range.lowerBound
                stop = true
            }
        }
        return found
    }

    static func quotes(_ raw: String) -> Bool {
        raw.range(of: #"(?im)^\s*>|\b(wrote|escreveu|menulis|escribió|a écrit|schrieb)\s*:|^\s*-{5,}|^\s*(from|de|dari|von)\s*:"#,
                  options: .regularExpression) != nil
    }
}
