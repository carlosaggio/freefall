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
}
