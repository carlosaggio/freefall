import CoreGraphics
import Foundation
import Testing
@testable import FreefallCore

/// Fork (carlos/read-page): the text of a page, from a made-up accessibility tree.
private final class N {
    let f: PageFacts<N>
    let answers: Bool
    init(_ role: String, _ title: String = "", value: String = "", label: String = "", placeholder: String = "", subrole: String = "",
         at: CGRect? = nil, answers: Bool = true, _ children: [N] = []) {
        f = PageFacts(role: role, subrole: subrole, title: title, label: label, placeholder: placeholder, value: value, frame: at, children: children)
        self.answers = answers
    }
    convenience init(_ role: String, _ children: [N]) { self.init(role, "", children) }
}

private func t(_ s: String) -> N { N("AXStaticText", value: s) }
private func group(_ c: [N]) -> N { N("AXGroup", c) }

@Suite struct PageWalkTests {
    private func read(_ root: N, limits: PageLimits = PageLimits(), hidden: [CGRect] = [], secret: Set<String> = [], tick: Double = 0)
        -> (lines: [String], cut: String?) {
        var clock = 0.0
        let ax = PageAccess<N>(
            read: { $0.answers ? $0.f : nil }, id: { AnyHashable(ObjectIdentifier($0)) },
            secret: { _, f in secret.contains(f.title) },
            hidden: { r in hidden.contains { $0.contains(CGPoint(x: r.midX, y: r.midY)) } },
            now: { clock += tick; return clock }, digest: { _ in "abcd1234" })
        let (lines, cut) = PageWalk(ax, limits: limits).text(of: root)
        return (lines.map { l in
            (l.kind.map { "\($0): " } ?? "") + l.parts.map { p in
                [p.role, p.text.map { "'\($0)'" }, p.value.map { "=\($0)" }].compactMap { $0 }.joined(separator: " ")
            }.joined(separator: " | ")
        }, cut)
    }

    @Test func aShopReadsInOrderWithEachProductOnOneLine() {
        let item = { (name: String, price: String) in
            group([N("AXHeading", [N("AXLink", [t(name)])]), group([t(price)]), N("AXButton", "Add to cart")])
        }
        let page = N("AXWebArea", [
            N("AXHeading", "Mugs", [t("Mugs")]),
            group([t("All prices with"), N("AXLink", "tax", [t("tax")]), t("included")]),
            N("AXList", [item("Tall blue mug", "Rp 89.000"), item("Small blue mug", "Rp 45.000")]),
            group([t("Delivery")]), group([t("2 days")]),
        ])
        let (lines, cut) = read(page)
        #expect(lines == [
            "heading: 'Mugs'", "'All prices with' | link 'tax' | 'included'",
            "item: link 'Tall blue mug' | 'Rp 89.000' | button 'Add to cart'",
            "item: link 'Small blue mug' | 'Rp 45.000' | button 'Add to cart'", "'Delivery'", "'2 days'",
        ])
        #expect(cut == nil)
    }

    @Test func aTableRowIsOneLineAndItsCellsComeOnce() {
        let a = N("AXCell", [t("Red")]), b = N("AXCell", [t("52")])
        let table = N("AXTable", [N("AXRow", [a, b]), N("AXRow", [N("AXCell", [N("AXTextField", value: "Blue")]), N("AXCell", "45")]), N("AXColumn", [a]), N("AXColumn", [b])])
        #expect(read(table).lines == ["row: 'Red' | '52'", "row: field =Blue | '45'"])
    }

    @Test func aListInAnItemHasItsOwnLines() {
        let page = N("AXList", [group([t("Mugs"), N("AXList", [group([t("Blue")]), group([t("Red")])]), t("3 kinds")])])
        #expect(read(page).lines == ["item: 'Mugs'", "item: 'Blue'", "item: 'Red'", "'3 kinds'"])
    }

    @Test func numbersInOneControlNeverRunTogether() {
        let link = N("AXLink", "Blue mug", [group([t("Blue mug")]), group([t("2")]), group([t("45")])])
        #expect(read(link).lines == ["link 'Blue mug \u{B7} 2 \u{B7} 45'"])
        #expect(read(N("AXLink", "Blue mug Rp 45", [t("Blue mug"), t("Rp 45")])).lines == ["link 'Blue mug Rp 45'"])
    }

    @Test func controlsSayWhatTheyAreAndHow() {
        let page = group([
            N("AXCheckBox", "Gift", value: "1"), N("AXCheckBox", "Loud", value: "0", subrole: "AXSwitch"),
            N("AXPopUpButton", "Size", value: "Large"), N("AXImage", label: "4.5 stars"), N("AXTextField", "Search", value: "mug"),
        ])
        #expect(read(page).lines == ["checkbox 'Gift' =on | switch 'Loud' =off | menu 'Size' =Large | image '4.5 stars' | field 'Search' =mug"])
    }

    // MARK: what stays out

    @Test func aPasswordFieldAndWhatIsUnderItStayOut() {
        let page = group([
            N("AXTextField", "Password", value: "hunter2", subrole: "AXSecureTextField", [t("hunter2")]),
            N("AXSecureTextField", value: "hunter2"), N("AXTextField", "PIN", value: "4711"),
            N("AXLink", "Log in", [N("AXTextField", subrole: "AXSecureTextField", [t("hunter2")]), N("AXTextField", value: "4711")]), t("Hello"),
        ])
        #expect(read(page, secret: ["PIN"]).lines == ["field 'PIN' | link 'Log in' | 'Hello'"])
    }

    @Test func whatThePictureHidesStaysOutAndSoDoesWhatDoesNotAnswer() {
        let here = CGRect(x: 10, y: 10, width: 20, height: 10), there = CGRect(x: 10, y: 100, width: 20, height: 10)
        let page = N("AXGroup", at: here, [
            N("AXStaticText", value: "secret", at: here), N("AXButton", "Show secret", at: here), N("AXTextField", "x", value: "secret", at: here),
            N("AXLink", "More", at: there, [N("AXStaticText", value: "secret", at: here)]),
            N("AXGroup", answers: false, [t("secret")]), N("AXStaticText", value: "plain", at: there),
        ])
        #expect(read(page, hidden: [here]).lines == ["link 'More' | 'plain'"])
    }

    @Test func theWindowsOwnFurnitureStaysOut() {
        let window = N("AXWindow", "Notes", [
            N("AXButton", subrole: "AXCloseButton"), N("AXToolbar", [N("AXTextField", value: "https://a.b/?token=1")]),
            N("AXTabGroup", [N("AXRadioButton", "Other tab", subrole: "AXTabButton")]),
            N("AXScrollArea", [N("AXTextArea", value: "First 12\n\n  Second   line\r\nThird"), N("AXScrollBar", value: "0.5")]),
        ])
        #expect(read(window).lines == ["field =First 12", "field =Second line", "field =Third"])
    }

    @Test func theTabsAndBarsOfAWebPageArePartOfIt() {
        let page = N("AXWebArea", [N("AXToolbar", [N("AXButton", "Sort")]), N("AXRadioButton", "Reviews", value: "0", subrole: "AXTabButton")])
        #expect(read(page).lines == ["button 'Sort'", "tab 'Reviews' =off"])
    }

    @Test func addressesCarryNoQueryNoUserAndNoPassword() {
        func said(_ s: String) -> String { read(t(s)).lines.first ?? "" }
        #expect(said("See https://ana:pw@shop.io/a?token=s3cret.") == "'See https://shop.io/a?~abcd1234.'")
        #expect(said("go shop.io/a?token=s3cret now") == "'go shop.io/a?~abcd1234 now'")
        #expect(!said("postgres://ana:pw@db.io/x").contains("pw") && !said("ana:pw@shop.io").contains("pw"))
        #expect(said("Is it 45? ana@shop.io") == "'Is it 45? ana@shop.io'")
        #expect(read(N("AXTextField", value: "https://x.io/?k=1")).lines == ["field =https://x.io/?~abcd1234"])
    }

    // MARK: limits

    @Test func eachLimitEndsTheReadingAndSaysWhich() {
        var few = PageLimits()
        few.characters = 10
        let long = read(group([t("12345678"), t("abcdef"), t("never")]), limits: few)
        #expect(long.lines == ["'12345678' | 'ab'"] && long.cut == "characters")
        var small = PageLimits()
        small.nodes = 3
        let many = read(group([t("a"), t("b"), t("c")]), limits: small)
        #expect(many.lines == ["'a' | 'b'"] && many.cut == "nodes")
        #expect(read(group((0..<50).map { t("\($0)") }), tick: 0.05).cut == "time")
        #expect(read(group([t("12345678")]), limits: few).cut == nil)
    }

    @Test func aVeryDeepOrCircularTreeEnds() {
        var n = t("bottom")
        for _ in 0..<500 { n = group([n]) }
        let deep = read(n)
        #expect(deep.lines.isEmpty && deep.cut == "nodes")
        let shared = t("once")
        #expect(read(group([shared, shared])).lines == ["'once'"])
    }

    @Test func aLongRowGoesOnInTheNextLine() {
        let lines = read(N("AXRow", (0..<30).map { N("AXCell", [t("\($0)")]) })).lines
        #expect(lines.count == 2 && lines[1] == "row: '24' | '25' | '26' | '27' | '28' | '29'")
    }
}
