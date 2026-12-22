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
