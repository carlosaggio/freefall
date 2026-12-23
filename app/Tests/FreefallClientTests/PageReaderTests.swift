import AppKit
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Fork (carlos/read-page): who may ask for the text of a page, and when it is answered. Never reads the real screen.
@Suite struct PageReaderTests {
    private func session(_ mode: InputMode, _ capture: CaptureMode = .screen, target: String? = nil) -> ClientSession {
        var c = SessionConfig()
        (c.mode, c.captureMode, c.targetApp) = (mode, capture, target)
        c.driveConsent = true
        return ClientSession(config: c)
    }

    @Test func onlyDriveSaysThatItCan() {
        #expect(session(.drive).capabilities.contains("page.read"))
        #expect(session(.drive, .app, target: "TextEdit").capabilities.contains("page.read"))
        for mode in [InputMode.background, .dryRun, .guide] { #expect(!session(mode).capabilities.contains("page.read")) }
    }

    @Test func aModeThatCannotNeverReads() async throws {
        let s = session(.background)
        nonisolated(unsafe) var reads = 0
        s.readPage = { q, _, _ in reads += 1; return PageText(queryID: q.query_id) }
        s.answerPage(PageQuery(query_id: "page_1"))
        PageReader.queue.sync {}
        #expect(reads == 0)
        let d = session(.drive)
        d.readPage = s.readPage
        d.answerPage(PageQuery(query_id: "page_1"))
        PageReader.queue.sync {}
        #expect(reads == 1)
        // Private mode with no process bound yet has nothing it may read.
        let p = session(.drive, .app, target: "TextEdit")
        p.readPage = s.readPage
        p.answerPage(PageQuery(query_id: "page_1"))
        PageReader.queue.sync {}
        #expect(reads == 1)
    }

    @Test func withNoAppToShowNothingIsRead() {
        let t = PageReader.read("page_1", app: { nil }, scope: { .app($0) })
        #expect(t.error == "no_app" && t.lines.isEmpty && t.app == nil)
    }

    @Test func theAnswerHasOnlyWhatItKnows() throws {
        let t = PageText(queryID: "page_1", app: "Safari", lines: [PageLine(kind: "item", parts: [PagePart(role: "link", text: "Mug"), PagePart(text: "45")])])
        let o = try JSONSerialization.jsonObject(with: JSONEncoder().encode(t)) as? [String: Any]
        #expect(Set(o?.keys ?? [:].keys) == ["query_id", "app", "lines"])
        let line = (o?["lines"] as? [[String: Any]])?.first
        #expect(line?["kind"] as? String == "item" && ((line?["parts"] as? [[String: Any]])?.last)?.keys.sorted() == ["text"])
    }

    // MARK: what is read, from a made-up window: 1 is the window, 2 its address bar, 3 the page, 4 a text of the page

    private func source(fronts: [Int?] = [1, 1], urls: [String] = ["a", "a"], hidden: [CGRect]? = []) -> PageReader.Source<Int> {
        nonisolated(unsafe) var (fronts, urls) = (fronts, urls)
        let tree: [Int: PageFacts<Int>] = [
            1: PageFacts(role: "AXWindow", children: [2, 3]), 2: PageFacts(role: "AXTextField", value: "address"),
            3: PageFacts(role: "AXWebArea", children: [4]), 4: PageFacts(role: "AXStaticText", value: "mug"),
        ]
        return PageReader.Source(front: { fronts.removeFirst() }, area: { _ in 3 }, page: { AXPage(url: urls.removeFirst(), title: nil) }, same: ==,
                                 hidden: { hidden }, access: { _ in
            PageAccess(read: { tree[$0] }, id: { AnyHashable($0) }, secret: { _, _ in false }, hidden: { _ in false }, now: { 0 }, digest: { $0 })
        })
    }

    @Test func aBrowserIsReadInItsPageOnly() {
        func texts(_ browser: Bool) -> [String] {
            PageReader.read("p", name: "X", browser: browser, unlessShown: true, source()).lines.flatMap(\.parts).compactMap { $0.text ?? $0.value }
        }
        #expect(texts(true) == ["mug"] && texts(false) == ["address", "mug"])
        var none = source()
        none.area = { _ in nil }
        #expect(PageReader.read("p", name: "X", browser: true, unlessShown: false, none).error == "no_text")
    }

    @Test func nothingIsSentWhenTheWindowOrPageChangedMeanwhile() {
        func why(_ s: PageReader.Source<Int>) -> String? {
            let t = PageReader.read("p", name: "X", browser: true, unlessShown: false, s)
            #expect(t.error == nil || t.lines.isEmpty)
            return t.error
        }
        #expect(why(source()) == nil)
        #expect(why(source(fronts: [1, 9])) == "changed" && why(source(fronts: [1, nil])) == "changed")
        #expect(why(source(urls: ["a", "b"])) == "changed")
        #expect(why(source(hidden: nil)) == "held" && why(source(fronts: [nil])) == "no_window")
    }

    @Test func whatStandsInAFieldNamedAfterACredentialIsSecret() {
        func secret(_ f: PageFacts<Int>, _ names: SecureFieldMask.AXRead<[String]>) -> Bool { PageReader.isSecret(f) { names } }
        #expect(secret(PageFacts(role: "AXTextField", title: "Password", value: "x"), .value([])))
        #expect(secret(PageFacts(role: "AXTextField", value: "x"), .value(["Card number"])))
        #expect(secret(PageFacts(role: "AXTextField", value: "x"), .failed(.cannotComplete)))
        #expect(!secret(PageFacts(role: "AXTextField", title: "Quantity", value: "2"), .value(["Quantity"])))
    }

    @Test func anElementWhoseSubroleIsUnknownStaysOut() throws {
        func failed(_ e: AXError) throws -> AnyObject {
            var e = e
            return try #require(AXValueCreate(.axError, &e))
        }
        func facts(_ subrole: AnyObject) throws -> PageFacts<AXNode>? {
            let none = try failed(.noValue)
            return PageReader.facts(of: ["AXTextField" as NSString, subrole, none, none, none, none, none, none, "hunter2" as NSString])
        }
        #expect(try facts(failed(.cannotComplete)) == nil && facts(failed(.failure)) == nil && facts(NSNumber(value: 1)) == nil)
        #expect(try facts(failed(.noValue))?.value == "hunter2" && facts(failed(.attributeUnsupported)) != nil)
        #expect(try facts("AXSecureTextField" as NSString)?.subrole == "AXSecureTextField")
    }

    @Test @MainActor func nothingLeavesAfterStop() async throws {
        for stopped in [false, true] {
            let s = session(.drive)
            nonisolated(unsafe) var sent = 0
            s.connection.sentTap = { if $0.type == EventType.pageText { sent += 1 } }
            s.readPage = { q, _, _ in PageText(queryID: q.query_id) }
            s.answerPage(PageQuery(query_id: "page_1"))
            if stopped { s.userStop() }
            PageReader.queue.sync {}
            try await Task.sleep(for: .milliseconds(50))
            #expect(sent == (stopped ? 0 : 1))
        }
    }
}
