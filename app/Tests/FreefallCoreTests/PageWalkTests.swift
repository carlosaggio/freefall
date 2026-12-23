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

    /// Live, 23 Dec 2026: <div><h2>name</h2><p>price</p></div>, seven times, 330 px each.
    private static let shop = [("Blue mug, large", "$14.50"), ("Red mug", "$6.00"), ("Blue mug, enamel", "$11.90"), ("Blue bowl", "$5.20"),
                               ("Green mug", "$7.10"), ("Blue mug, small", "$9.75"), ("Blue mug, travel", "$19.00")]
    private static let shopLines = shop.map { "item: heading '\($0)' | '\($1)'" }

    @Test func aPlainDivOfNameAndPriceIsOneItem() {
        let cards = Self.shop.map { group([N("AXHeading", value: "2", [t($0)]), group([t($1)])]) }
        #expect(read(N("AXWebArea", cards)).lines == Self.shopLines)
        let titled = [N("AXHeading", "Test shop", value: "1", [t("Test shop")]), group([t("Free delivery")]), group(cards), group([t("Contact")])]
        #expect(read(N("AXWebArea", titled)).lines == ["heading: 'Test shop'", "'Free delivery'"] + Self.shopLines + ["'Contact'"])
    }

    /// A browser may leave plain divs out: all names and prices are then children of the page.
    @Test func nameAndPriceStayTogetherWithoutTheirDiv() {
        let flat = Self.shop.flatMap { [N("AXHeading", value: "2", [t($0)]), group([t($1)])] }
        #expect(read(N("AXWebArea", flat)).lines == Self.shopLines)
        #expect(read(N("AXWebArea", [N("AXHeading", value: "1", [t("Test shop")])] + flat + [group([t("Contact")])])).lines
            == ["heading: 'Test shop'"] + Self.shopLines + ["'Contact'"])
    }

    /// A price above its name must not go to the product before it: as separate lines, in the page's order.
    @Test func whatStandsBeforeANameIsNeverGivenToTheOneBefore() {
        let flat = [("$5", "Red"), ("$6", "Blue"), ("$7", "Green")].flatMap { [group([t($0)]), N("AXHeading", value: "2", [t($1)]), group([t("new")])] }
        let lines = ["'$5'", "heading: 'Red'", "'new'", "'$6'", "heading: 'Blue'", "'new'", "'$7'", "heading: 'Green'", "'new'"]
        #expect(read(N("AXWebArea", flat)).lines == lines)
        #expect(read(N("AXWebArea", flat + [group([t("Contact")])])).lines == lines + ["'Contact'"])
        let bare = [N("AXHeading", value: "1", [t("Shop")])] + flat.filter { $0.f.children.first?.f.value != "new" } + [group([t("Contact")])]
        #expect(read(N("AXWebArea", bare)).lines == ["heading: 'Shop'", "'$5'", "heading: 'Red'", "'$6'", "heading: 'Blue'", "'$7'", "heading: 'Green'", "'Contact'"])
        let cards = [("$5", "Red"), ("$6", "Blue")].map { group([group([t($0)]), N("AXHeading", [N("AXLink", $1)])]) }
        #expect(read(N("AXWebArea", cards)).lines == ["item: '$5' | heading 'Red'", "item: '$6' | heading 'Blue'"])
    }

    /// Reviewed 24 Dec 2026: Red got $6 instead of $5. The first name's own price stood above it, out of the group.
    @Test func withoutACertainStartNothingIsPutTogether() {
        let names = [("Red", "$6"), ("Blue", "$7"), ("Green", "$8")]
        let flat = names.flatMap { [N("AXHeading", value: "2", [t($0)]), group([t($1)])] } + [group([t("Contact")])]
        func items(_ c: [N]) -> Int { read(N("AXWebArea", c)).lines.filter { $0.hasPrefix("item") && $0.contains("Red") }.count }
        for before in [group([t("$5")]), N("AXList", [group([t("$5")])]), N("AXRow", [t("$5")]), N("AXHeading", value: "1", [t("$5")]),
                       N("AXHeading", value: "2", [t("Grey")]), N("AXImage", label: "$5")] {
            #expect(items([before] + flat) == 0 && items([before, group(flat)]) == 0)
        }
        #expect(items([N("AXHeading", value: "1", [t("Shop")]), group(flat)]) == 1 && items(flat) == 1)
        let cards = names.map { group([N("AXHeading", value: "2", [t($0)]), group([t($1)])]) }
        #expect(items([group([t("$5")])] + cards) == 0 && items([group([t("$5")]), group(cards)]) == 0 && items([group([t("Mugs")])] + cards) == 1)
    }

    @Test func anArticleKeepsItsHeadings() {
        let long = String(repeating: "word ", count: 60).trimmingCharacters(in: .whitespaces)
        let page = N("AXWebArea", ["One", "Two"].map { group([N("AXHeading", [t($0)]), group([t(long)]), group([t(long)])]) })
        #expect(read(page).lines == ["heading: 'One'", "'\(long)'", "'\(long)'", "heading: 'Two'", "'\(long)'", "'\(long)'"])
        #expect(read(N("AXWebArea", [group([N("AXHeading", [t("Order review")]), group([t("1 mug")])])])).lines == ["heading: 'Order review'", "'1 mug'"])
    }

    // MARK: does the window show everything?

    private func fits(_ root: N, nodes: Int = 400, tick: Double = 0) -> Bool {
        var clock = 0.0
        return PageWalk(PageAccess<N>(read: { $0.answers ? $0.f : nil }, id: { AnyHashable(ObjectIdentifier($0)) }, secret: { _, _ in false },
                                      hidden: { _ in false }, now: { clock += tick; return clock }, digest: { $0 })).fits(root, nodes: nodes, seconds: 0.15)
    }

    @Test func onlyAWindowKnownToShowEverythingFits() {
        let area = CGRect(x: 0, y: 0, width: 100, height: 100)
        func scroll(_ height: CGFloat?, _ more: [N] = []) -> N {
            N("AXWindow", [N("AXScrollArea", at: area, [N("AXTextArea", value: "x", at: height.map { CGRect(x: 0, y: 0, width: 100, height: $0) })] + more)])
        }
        #expect(fits(N("AXWindow", [N("AXButton", "7"), group([t("84")])])))
        #expect(fits(scroll(100)) && !fits(scroll(300)) && !fits(scroll(nil)))
        #expect(!fits(scroll(100, [N("AXScrollBar", value: "0")])))
        #expect(!fits(N("AXWindow", [N("AXWebArea", at: area, [t("x")])])) && !fits(N("AXWebArea", [t("x")])))
        #expect(!fits(N("AXWindow", [N("AXGroup", answers: false, [])])))
        #expect(!fits(group((0..<50).map { t("\($0)") }), nodes: 20) && !fits(group((0..<50).map { t("\($0)") }), tick: 0.05))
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
        for host in ["localhost", "db", "10.0.0.4:5432/x", "shop.io/a"] { #expect(!said("root:s3cret@\(host)").contains("s3cret")) }
        #expect(said("https://x.io/a;jsessionid=s3cret?b=1") == "'https://x.io/a?~abcd1234'" && said("https://x.io/a;jsessionid=s3cret") == "'https://x.io/a'")
        for raw in ["x.io/a;jsessionid=s3cret", "/a;jsessionid=s3cret?b=1", "/a;JSESSIONID=s3cret/b", "localhost:8080/a;jsessionid=s3cret"] { #expect(!said(raw).contains("s3cret")) }
        #expect(said("Mug; size = 3; red") == "'Mug; size = 3; red'")
        #expect(said("Is it 45? ana@shop.io") == "'Is it 45? ana@shop.io'")
        #expect(read(N("AXTextField", value: "https://x.io/?k=1")).lines == ["field =https://x.io/?~abcd1234"])
    }

    @Test func addressesWithoutASchemeCarryNoSecretEither() {
        func said(_ s: String) -> String { String((read(t(s)).lines.first ?? "").dropFirst().dropLast()) }
        for (raw, clean) in [
            ("localhost:3000/reset?token=s3cret", "localhost:3000/reset?~abcd1234"), ("192.168.1.4/a?token=s3cret", "192.168.1.4/a?~abcd1234"),
            ("/reset?token=s3cret", "/reset?~abcd1234"), ("/reset?s3cret", "/reset?~abcd1234"), ("(see /a/b?k=s3cret).", "(see /a/b?~abcd1234)."),
            ("localhost?s3cret", "localhost?~abcd1234"), ("10.0.0.1:80?s3cret", "10.0.0.1:80?~abcd1234"),
            ("x.io/a#access_token=s3cret", "x.io/a?~abcd1234"), ("https://x.io/a#access_token=s3cret", "https://x.io/a"),
        ] { #expect(said("go \(raw) now") == "go \(clean) now") }
        for plain in ["Is it 45? Yes", "Why?", "C# and #1", "a/b", "What is 3:4?", "#mugs", "Ready?\u{2014}yes"] { #expect(said(plain) == plain) }
    }

    @Test func aHugeTextIsCutBeforeItIsLookedAt() {
        let start = ProcessInfo.processInfo.systemUptime
        let word = read(t(String(repeating: "a", count: 12_990) + "?x")), marks = read(t("e" + String(repeating: "\u{301}", count: 3_000_000)))
        let at = read(t(String(repeating: "a:", count: 6000) + "@")), named = read(N("AXButton", String(repeating: "\u{301}", count: 3_000_000)))
        let cjk = read(t(String(repeating: "\u{676F}", count: 5000) + "https://x.io/?token=s3cret"))
        #expect(ProcessInfo.processInfo.systemUptime - start < 1.5)
        #expect(marks.cut == "characters" && marks.lines.joined().utf8.count < 30_000 && named.lines.joined().utf8.count < 30_000)
        #expect(word.lines.joined().utf8.count < 13_100 && at.lines.joined().utf8.count < 13_100)
        #expect(cjk.lines.joined().hasSuffix("https://x.io/?~abcd1234'"))
        #expect(read(t(String(repeating: " ", count: 20_000) + "end")).cut == "characters")  // never silently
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
