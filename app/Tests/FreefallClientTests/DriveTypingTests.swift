import AppKit
import Foundation
import FreefallCore
import Testing
@testable import FreefallClient

/// Drive: text typed into a page is read back, never typed twice; a click or scroll outside the
/// picture's window posts nothing.
@Suite struct DriveTypingTests {
    func drive() -> (Executor, RecordingPoster) {
        let poster = RecordingPoster()
        let e = Executor(mode: .drive, poster: poster)
        e.axTypeSleep = { _ in }
        e.offScope = { _, _, _ in false }
        e.webField = { nil }
        e.instances = { _ in [] }
        return (e, poster)
    }

    func done() -> ExecOutcome { ExecOutcome(ok: true, via: "hid-events") }

    @Test func aFieldThatShowsTheTextConfirmsIt() {
        let (e, _) = drive()
        var reads = 0
        var out = done()
        e.confirm(.init(text: "Hello", before: "", read: { reads += 1; return reads > 3 ? "Hello" : "" }), &out)
        #expect(out.ok && out.observed["value"] == "Hello" && reads == 4)
    }

    @Test func aFieldThatStaysEmptyIsNotConfirmedAndNotTypedAgain() {
        let (e, poster) = drive()
        var out = done()
        e.confirm(.init(text: "Hello", before: "", read: { "" }), &out)
        #expect(!out.ok && out.error == Executor.typeUnverified && out.observed["readback"] == "unchanged")
        #expect(poster.log.isEmpty)
    }

    @Test func onlyTheTypingIsReadBackNotTheClickThatFocusesTheField() {
        let (e, _) = drive()
        e.pendingRead = .init(text: "Hello", before: "", read: { "" })
        #expect(e.readBack(.click(x: 1, y: 1, button: .left, count: 1)) == nil)
        #expect(e.readBack(.type(text: "Hello")) != nil)
    }

    @Test func aFieldThatSaysNothingIsNoFailure() {
        let (e, _) = drive()
        for r in [Executor.ReadBack(text: "Hello", before: "", read: { nil }), .init(text: "Hello", before: "", read: { "" }, mayHide: true),
                  .init(text: "Hello\n", before: "", read: { "" })] {
            var out = done()
            e.confirm(r, &out)
            #expect(out.ok && out.observed["readback"] == "none")
        }
    }

    @Test func hiddenWindowsTakeNoClickOrScroll() {
        let (e, poster) = drive()
        var asked: [Set<Int>?] = []
        e.offScope = { _, seen, _ in asked.append(seen); return true }
        e.seenWindows = [7]
        let map = Mapping(shotW: 100, shotH: 100, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 100, heightPt: 100, scale: 1))
        for c in [Command.click(x: 5, y: 5, button: .left, count: 1), .scroll(x: 5, y: 5, dx: 0, dy: 300)] {
            let out = e.execute(c, mapping: map)
            #expect(!out.ok && out.error == Executor.hiddenWindow)
        }
        #expect(poster.log.isEmpty && asked == [[7], [7]])
        // A move and keys land on no window by position.
        #expect(e.execute(.move(x: 5, y: 5), mapping: map).ok && e.execute(.press(keys: ["tab"]), mapping: map).ok)
        #expect(asked.count == 2)
    }

    @Test func aPartialAccessibilityWriteStopsInDrive() {
        let (e, poster) = drive()
        var value = "", sets = 0
        let field = Executor.AXTextField(readValue: { value }, isSettable: { _ in true }, set: { _, _ in sets += 1; value = "Hel"; return true })
        let out = e.axType("Hello", field: field, planned: [])
        #expect(out?.ok == false && out?.error == Executor.typeUnverified && sets == 1 && poster.log.isEmpty)
        // A write that did nothing leaves the next way open.
        let still = Executor.AXTextField(readValue: { "" }, isSettable: { _ in true }, set: { _, _ in true })
        #expect(e.axType("Hello", field: still, planned: []) == nil)
    }

    @Test func onlyErrorsThatNeverReachedTheControlAllowAClick() {
        #expect(!Executor.neverPressed.contains(.cannotComplete) && !Executor.neverPressed.contains(.failure))
        #expect(Executor.neverPressed.contains(.actionUnsupported))
    }

    @Test func driveAsksForScopedFramesAndNeverShowsItsOwnDrawings() {
        var c = SessionConfig()
        c.mode = .drive
        #expect(c.scopesToFront)
        let s = ClientSession(config: c)
        #expect(s.configCapture().scopesToFront && s.capabilities.contains("capture.scoped") && !s.capabilities.contains("draw.visible"))
        for (mode, capture) in [(InputMode.background, CaptureMode.screen), (.drive, .app)] {
            c.mode = mode
            c.captureMode = capture
            #expect(!c.scopesToFront)
        }
    }

    // MARK: a message body with a signature

    /// A page's message body: cmd+up moves the caret when `obeys`, typed keys go in at the caret.
    final class Body {
        var text: String, caret: NSRange, obeys = true, says = true
        init(_ text: String, at caret: Int, length: Int = 0) { self.text = text; self.caret = NSRange(location: caret, length: length) }
    }

    func compose(_ b: Body) -> (Executor, RecordingPoster) {
        let (e, poster) = drive()
        e.frontmostPID = { 1 }
        var field = Executor.AXTextField(readValue: { b.text }, isSettable: { _ in true }, set: { _, _ in false })
        field.readRange = {
            let ups = poster.log.filter { $0.0.kind == .keyDown && $0.0.key == "up" }.count
            if ups > 0, b.obeys { b.caret = NSRange(location: 0, length: 0) }
            return b.says ? b.caret : nil
        }
        e.bodyField = { field }
        return (e, poster)
    }

    func keys(_ p: RecordingPoster) -> [String] { p.log.filter { $0.0.kind == .keyDown }.compactMap { $0.0.key } }
    func typed(_ p: RecordingPoster) -> Bool { p.log.contains { $0.0.kind == .unicode } }

    @Test func aBodyWithOnlyASignatureIsWrittenFromTheTop() {
        let (e, p) = compose(Body("\n\n-- \nAna Silva", at: 4))  // the click landed on the "--" line
        #expect(e.execute(.type(text: "Test 4: hello."), mapping: nil).ok)
        #expect(keys(p).contains("up") && !keys(p).contains("return") && typed(p))
        #expect((p.log.firstIndex { $0.0.key == "up" } ?? 99) < (p.log.firstIndex { $0.0.kind == .unicode } ?? 0))
        // No empty line above the signature: one is made with shift+return, which submits nothing.
        let (e2, p2) = compose(Body("--\nAna", at: 2))
        #expect(e2.execute(.type(text: "Hi"), mapping: nil).ok)
        #expect(keys(p2).filter { $0 == "return" }.count == 1 && keys(p2).contains("shift") && typed(p2))
    }

    @Test func aValueWithoutLineBreaksIsReadPieceByPiece() {
        #expect(Executor.bodyText(value: "-- Ana", pieces: ["-- ", "Ana"]).flatMap(ComposeBody.signatureStart) == 0)
        #expect(Executor.bodyText(value: "\n\n-- \nAna", pieces: ["-- ", "Ana"]).flatMap(ComposeBody.signatureStart) == 2)
        #expect(Executor.bodyText(value: "Hi -- Ana", pieces: ["Hi", "-- ", "Ana"]).flatMap(ComposeBody.signatureStart) == nil)
        #expect(Executor.bodyText(value: "", pieces: nil) == "")
    }

    @Test func repliesDraftsAndSelectionsAreLeftAlone() {
        for b in [Body("Dear Bo,\n\n-- \nAna", at: 8), Body("\n-- \nAna\n\nOn Mon, Bo wrote:\n> hi", at: 0), Body("", at: 0), Body("notes", at: 5),
                  Body("\n\n-- \nAna", at: 0, length: 9)] {
            let (e, p) = compose(b)
            #expect(e.execute(.type(text: "Hi"), mapping: nil).ok && typed(p) && !keys(p).contains("up"))
        }
    }

    @Test func aCaretThatStaysInTheSignatureTypesNothing() {
        let b = Body("\n\n-- \nAna", at: 4)
        b.obeys = false
        let (e, p) = compose(b)
        let out = e.execute(.type(text: "Hi"), mapping: nil)
        #expect(!out.ok && out.error == Executor.caretUnplaced && !typed(p))
        b.says = false  // the page does not say where the caret is: typed, and the read-back decides
        #expect(e.execute(.type(text: "Hi"), mapping: nil).ok && typed(p))
    }

    @Test func textStuckToTheSignatureIsReported() {
        let (e, p) = drive()
        var out = done()
        e.confirm(.init(text: "Test 4: hello.", before: "\n--\nAna", read: { "\n--Test 4: hello.\nAna" }, area: true), &out)
        #expect(!out.ok && out.error == Executor.typeJoined && p.log.isEmpty)
        // The value runs lines together, the pieces do not: no join.
        out = done()
        e.confirm(.init(text: "Hello.", before: "--Ana", read: { "Hello.--Ana" }, pieces: { "Hello.\n--\nAna" }, area: true), &out)
        #expect(out.ok)
        // A one-line field may well hold joined text.
        out = done()
        e.confirm(.init(text: "bc", before: "a", read: { "abc" }), &out)
        #expect(out.ok)
    }

    // MARK: Stop

    @Test func stopEndsTheReadBackAtOnce() {
        let (e, _) = drive()
        var reads = 0, sleeps = 0
        e.axTypeSleep = { _ in sleeps += 1 }
        e.stopRequested = { reads >= 2 }
        var out = done()
        e.confirm(.init(text: "Hello", before: "", read: { reads += 1; return "" }), &out)
        #expect(reads == 2 && sleeps <= 2)
    }

    @Test func stopDuringTheCaretStepTypesNothing() {
        let b = Body("\n\n-- \nAna", at: 4)
        b.obeys = false
        let (e, p) = compose(b)
        var sleeps = 0
        e.axTypeSleep = { _ in sleeps += 1 }
        e.stopRequested = { sleeps >= 1 }
        let out = e.execute(.type(text: "Hi"), mapping: nil)
        #expect(!out.ok && !typed(p) && sleeps == 1)
        // Stopped halfway a long text: the rest is not typed.
        let (e3, p3) = drive()
        e3.stopRequested = { p3.log.filter { $0.0.kind == .unicode }.count >= 2 }
        _ = e3.execute(.type(text: String(repeating: "word ", count: 100)), mapping: nil)
        #expect(p3.log.filter { $0.0.kind == .unicode }.count == 2)
        // Stopped while the field was looked up: nothing typed either.
        let (e2, p2) = drive()
        var asked = false
        e2.webField = { asked = true; return nil }
        e2.stopRequested = { asked }
        #expect(e2.execute(.type(text: "Hi"), mapping: nil).error == Executor.stoppedLine && !typed(p2))
    }

    @Test func aReadOfAnElementWaitsOnlyShortly() {
        // The value is what counts: an element of a dead process answers at once, and the read hands it back.
        #expect(AXNode.application(pid: 1).timed { $0.role }.isEmpty)
    }

    // MARK: a web address opens in a browser that comes forward

    @Test func aWebAddressNamesTheDefaultBrowserWhenNoneIsInFront() {
        let (e, _) = drive()
        var opened: [OpenTarget] = []
        let chrome = URL(fileURLWithPath: "/Applications/Google Chrome.app"), safari = URL(fileURLWithPath: "/Applications/Safari.app")
        e.performOpen = { t, _ in opened.append(t); return nil }
        e.defaultHandler = { _ in chrome }
        e.browserInFront = { _ in nil }  // WhatsApp is in front
        #expect(e.execute(.open(target: "https://x.io/a"), mapping: nil).ok)
        e.browserInFront = { _ in safari }
        #expect(e.execute(.open(target: "https://x.io/b"), mapping: nil).ok)
        #expect(opened == [.link(url: URL(string: "https://x.io/a")!, browser: chrome), .link(url: URL(string: "https://x.io/b")!, browser: safari)])
        let mail = OpenTarget.link(url: URL(string: "mailto:a@b.co")!, browser: nil)
        #expect(Executor.opens(mail, handler: { _ in chrome }) == chrome)
    }

    /// The brain counts only an app the client names as the task's own.
    @Test func anOpenedAddressNamesTheAppThatTookIt() {
        let (e, _) = drive()
        let chrome = URL(fileURLWithPath: "/Applications/Google Chrome.app"), mail = URL(fileURLWithPath: "/Applications/Mail.app")
        e.browserInFront = { _ in nil }
        e.defaultHandler = { $0.scheme == "mailto" ? mail : chrome }
        e.appName = { $0.deletingPathExtension().lastPathComponent }
        e.performOpen = { _, _ in nil }
        #expect(e.execute(.open(target: "https://x.io/a"), mapping: nil).observed["opened_app"] == "Google Chrome")
        #expect(e.execute(.open(target: "mailto:a@b.co"), mapping: nil).observed["opened_app"] == "Mail")
        e.performOpen = { _, _ in "open_failed" }
        #expect(e.execute(.open(target: "https://x.io/a"), mapping: nil).observed["opened_app"] == nil)
    }

    /// A line under a used id got no answer, and the brain waited half a minute for it (23 Dec 2026).
    @Test func aLineUnderAUsedIdIsAnsweredAtOnce() throws {
        var c = SessionConfig()
        c.mode = .dryRun
        let s = ClientSession(config: c)
        var sent: [Envelope] = []
        s.connection.sentTap = { sent.append($0) }
        s.brainVerified = true
        let cmd: JSONValue = ["cmd_id": "c_000000000007", "line": "press #1"]
        let commands = Envelope(type: EventType.commands, ts: 0, data: ["cmds": [cmd]])
        let isNew = s.seenCmds.take("c_000000000007")
        #expect(isNew)
        s.inFlight = WireCommand(cmdID: "c_000000000007", line: "press #1", frameSeq: nil, mode: nil)
        s.handle(commands)
        #expect(sent.isEmpty)  // still running: its own answer comes
        s.inFlight = nil
        s.handle(commands)
        let results = sent.filter { $0.type == EventType.commandResults }
        #expect(results.count == 1 && s.queue.isEmpty)
        #expect(results.first?.data["results"]?.array?.first?["error"]?.string == ClientSession.repeated)
    }

    // MARK: two instances of one app

    @Test func openStaysInTheInstanceTheTaskWorksIn() {
        let (e, _) = drive()
        var opened = 0, raised: [pid_t] = [], comes = true
        e.resolveOpen = { _ in .app(path: "/Applications/Google Chrome.app") }
        e.performOpen = { _, _ in opened += 1; return nil }
        e.instances = { _ in [11, 22] }
        e.preferredInstance = { $0.contains(22) ? 22 : nil }
        e.raiseInstance = { raised.append($0); return comes }
        #expect(e.execute(.open(target: "Google Chrome"), mapping: nil).ok && raised == [22] && opened == 0)
        // It does not come: the other instance is not opened instead.
        comes = false
        let out = e.execute(.open(target: "Google Chrome"), mapping: nil)
        #expect(!out.ok && out.error == "open_failed" && opened == 0)
        // Neither was used yet, or only one runs: opened as before.
        e.preferredInstance = { _ in nil }
        #expect(e.execute(.open(target: "Google Chrome"), mapping: nil).ok && opened == 1)
        e.instances = { _ in [11] }
        e.preferredInstance = { $0.first }
        #expect(e.execute(.open(target: "Google Chrome"), mapping: nil).ok && opened == 2 && raised == [22, 22])
    }

    /// Two Chromes with one bundle id, 22 in front with the address bar ready.
    func twoChromes() -> (Executor, RecordingPoster) {
        let (e, poster) = drive()
        let chrome = URL(fileURLWithPath: "/Applications/Google Chrome.app")
        e.browserInFront = { _ in chrome }
        e.appName = { _ in "Google Chrome" }
        e.instances = { _ in [11, 22] }
        e.frontmostPID = { 22 }
        e.addressBar = { _ in .init(focused: true, text: poster.log.compactMap(\.0.text).joined()) }
        return (e, poster)
    }

    /// 23 Dec 2026: a UI test in the second Chrome opened its address in the owner's own.
    @Test func anAddressOpensInTheProcessInFront() {
        let (e, poster) = twoChromes()
        var opened = 0
        e.performOpen = { _, _ in opened += 1; return nil }
        let out = e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil)
        #expect(out.ok && opened == 0 && out.observed["opened_app"] == "Google Chrome")
        let keys = poster.log.filter { $0.0.kind == .keyDown }.compactMap(\.0.key)
        #expect(keys.contains("t") && keys.suffix(2) == ["forwarddelete", "return"])
        #expect(poster.log.compactMap(\.0.text).joined() == "http://127.0.0.1:3978")
        // Only one runs: macOS cannot pick the wrong one.
        e.instances = { _ in [22] }
        #expect(e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil).ok && opened == 1)
    }

    @Test func anAddressThatCannotOpenThereOpensNowhere() {
        var opened = 0
        func refused(_ change: (Executor, RecordingPoster) -> Void) -> [String] {
            let (e, poster) = twoChromes()
            e.performOpen = { _, _ in opened += 1; return nil }
            change(e, poster)
            let out = e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil)
            #expect(!out.ok && out.error?.hasPrefix("open_failed") == true)
            return poster.log.filter { $0.0.kind == .keyDown }.compactMap(\.0.key)
        }
        // The address bar did not take the focus: nothing typed, no Return.
        #expect(!refused { e, _ in e.addressBar = { _ in .init(focused: false, text: nil) } }.contains { ["forwarddelete", "return"].contains($0) })
        // It holds something else (a completion): no Return.
        #expect(!refused { e, _ in e.addressBar = { _ in .init(focused: true, text: "http://127.0.0.1:3978/mail") } }.contains("return"))
        // The other one came to the front meanwhile.
        #expect(!refused { e, p in e.frontmostPID = { p.log.count < 6 ? 22 : 11 } }.contains("return"))
        #expect(opened == 0)
    }

    /// A retest judged the old page: the address was shown already, so nothing was loaded (23 Dec 2026).
    @Test func anAddressIsAlwaysLoadedAgain() {
        let (e, poster) = twoChromes()
        var opened = 0
        e.performOpen = { _, _ in opened += 1; return nil }
        #expect(e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil).ok)
        #expect(poster.log.filter { $0.0.kind == .keyDown }.compactMap(\.0.key).last == "return" && opened == 0)
        e.instances = { _ in [22] }
        #expect(e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil).ok && opened == 1)
    }

    @Test func anAddressBarThatDoesNotSayWhatItHoldsGetsNoReturn() {
        let (e, poster) = twoChromes()
        e.performOpen = { _, _ in Issue.record("opened somewhere"); return nil }
        e.addressBar = { _ in .init(focused: true, text: nil) }
        let out = e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil)
        #expect(!out.ok && out.error?.hasPrefix("open_failed") == true)
        #expect(!poster.log.contains { $0.0.key == "return" })
    }

    @Test func anAddressBarMayLeaveOutHttpOrAddASlash() {
        func opens(_ shown: String, _ address: String = "http://127.0.0.1:3978/menu") -> Bool {
            let (e, _) = twoChromes()
            e.performOpen = { _, _ in Issue.record("opened somewhere"); return nil }
            e.addressBar = { _ in .init(focused: true, text: shown) }
            return e.execute(.open(target: address), mapping: nil).ok
        }
        #expect(opens("127.0.0.1:3978/menu") && opens("http://127.0.0.1:3978/menu/") && opens("127.0.0.1:3978/", "http://127.0.0.1:3978"))
        #expect(!opens("127.0.0.1:3979/menu") && !opens("127.0.0.1/menu") && !opens("127.0.0.1:3978") && !opens("127.0.0.1:3978/menu/x"))
        #expect(!opens("https://127.0.0.1:3978/menu") && !opens("localhost:3978/menu") && !opens("127.0.0.1:3978/menu?a=1"))
    }

    /// Two copies, another program in front, and none of them used by the task: macOS would pick one.
    @Test func anAddressWithNoKnownCopyOpensNowhere() {
        let (e, poster) = twoChromes()
        e.performOpen = { _, _ in Issue.record("macOS picked a copy"); return nil }
        e.raiseInstance = { _ in Issue.record("raised a copy"); return true }
        e.frontmostPID = { 33 }
        let out = e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil)
        #expect(!out.ok && out.error?.hasPrefix("open_failed: several copies") == true && poster.log.isEmpty)
    }

    /// The owner's own copy came to the front and shows that very address.
    @Test func anAddressGoesToTheTasksCopyNotTheOneInFront() {
        let (e, poster) = twoChromes()
        var front: pid_t = 11, raised: [pid_t] = [], comes = true
        e.performOpen = { _, _ in Issue.record("macOS picked a copy"); return nil }
        e.frontmostPID = { front }
        e.preferredInstance = { _ in 22 }
        e.raiseInstance = { raised.append($0); if comes { front = $0 }; return comes }
        #expect(e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil).ok && raised == [22] && front == 22)
        #expect(poster.log.contains { $0.0.key == "return" })
        (front, comes) = (11, false)
        let before = poster.log.count
        #expect(!e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil).ok && poster.log.count == before)
    }

    @Test func stopEndsTheWaitForAnInstance() {
        let (e, poster) = twoChromes()
        var asked = 0
        e.frontmostPID = { 33 }
        e.preferredInstance = { _ in 999_999 }  // no such process: it never comes
        e.performOpen = { _, _ in Issue.record("macOS picked a copy"); return nil }
        e.stopRequested = { asked += 1; return asked > 2 }
        let t = ProcessInfo.processInfo.systemUptime
        let out = e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil)
        #expect(!out.ok && out.error == Executor.stoppedLine && poster.log.isEmpty)
        #expect(ProcessInfo.processInfo.systemUptime - t < 0.6)  // 1 s without Stop
        e.resolveOpen = { _ in .app(path: "/Applications/Google Chrome.app") }
        #expect(e.execute(.open(target: "Google Chrome"), mapping: nil).error == Executor.stoppedLine)
    }

    /// Another program in front: the address goes to the instance the task used.
    @Test func anAddressGoesBackToTheTasksInstance() {
        let (e, _) = twoChromes()
        var front: pid_t = 33, raised: [pid_t] = [], opened = 0
        e.performOpen = { _, _ in opened += 1; return nil }
        e.browserInFront = { _ in nil }
        e.defaultHandler = { _ in URL(fileURLWithPath: "/Applications/Google Chrome.app") }
        e.frontmostPID = { front }
        e.preferredInstance = { _ in 22 }
        e.raiseInstance = { raised.append($0); front = $0; return true }
        #expect(e.execute(.open(target: "http://127.0.0.1:3978"), mapping: nil).ok && raised == [22] && opened == 0)
    }

    @Test func aTaskStaysInItsInstance() {
        let scope = FrontScope()
        var now: pid_t = 22, alive: Set<pid_t> = [11, 22, 33]
        scope.frontmost = { now }
        scope.bundleID = { $0 == 33 ? "com.apple.Notes" : "com.google.Chrome" }
        scope.isAlive = { alive.contains($0) }
        let page = { (n: Int, pid: pid_t) in ScopeWindow(number: n, pid: pid, layer: 0, x: 0, y: 0, w: 800, h: 600, title: "Page") }
        scope.rows = { [page(1, 11), page(2, 22), page(3, 33)] }
        scope.focus = { _ in nil }
        #expect(!scope.strange(11))  // no task yet
        scope.newTask()
        #expect(scope.plan().plan.numbers == [2])
        now = 11  // the owner's own Chrome comes to the front
        #expect(scope.strange(11) && scope.plan().plan.numbers.isEmpty && scope.plan().plan.pid == nil)
        #expect(scope.latest(of: [11, 22]) == 22)
        now = 33
        scope.used()
        #expect(scope.plan().plan.numbers == [3])
        alive = [11, 33]  // the task's Chrome was quit: the next one is the task's
        now = 11
        #expect(!scope.strange(11))
        scope.used()
        #expect(scope.latest(of: [11, 22]) == 11)
        alive = [11, 22, 33]
        #expect(scope.strange(22))
        scope.endTask()
        #expect(!scope.strange(22))
    }

    @Test func keysNeverGoToAnotherInstance() {
        let (e, poster) = drive()
        e.strangeFront = { true }
        for c in [Command.press(keys: ["return"]), .type(text: "Hi")] {
            #expect(e.execute(c, mapping: nil).error == Executor.hiddenWindow)
        }
        #expect(poster.log.isEmpty)
    }

    @Test func theLastInstanceInFrontIsTheTasks() {
        let scope = FrontScope()
        var now: pid_t = 22
        scope.frontmost = { now }
        #expect(scope.latest(of: [11, 22]) == 22)
        now = 33  // another app came forward
        #expect(scope.latest(of: [11, 22]) == 22)
        #expect(scope.latest(of: [11, 44]) == nil)
        now = 40  // a macOS prompt is in front: the app under it is the one worked in, and both are shown
        scope.rows = {
            [ScopeWindow(number: 9, pid: 40, layer: 8, x: 0, y: 0, w: 300, h: 200, owner: "UserNotificationCenter"),
             ScopeWindow(number: 3, pid: 33, layer: 0, x: 0, y: 0, w: 800, h: 600, title: "Page")]
        }
        (scope.focus, scope.isPrompt) = ({ _ in nil }, { $0 == 40 })
        #expect(scope.front() == 33 && scope.plan().plan.numbers == [3, 9] && scope.plan().plan.pid == 33)
        now = 11
        #expect(scope.latest(of: [11, 22]) == 11)
    }

    // MARK: frames

    func capturer(_ plan: @escaping () -> DrivePlan, live: Set<Int>) -> (ScreenCapturer, () -> [CapturedFrame]) {
        var o = CaptureOptions()
        o.scopesToFront = true
        var sent: [CapturedFrame] = []
        let c = ScreenCapturer(options: o, clock: SessionClock()) { sent.append($0) }
        c.secureFields = { _ in .mask([]) }
        c.scopePlan = plan
        c.scopeLive = live
        c.rescope = { _, _ in }  // the switch is still going on
        return (c, { sent })
    }

    func white(_ w: Int, _ h: Int) -> CVPixelBuffer {
        var pb: CVPixelBuffer?
        CVPixelBufferCreate(nil, w, h, kCVPixelFormatType_32BGRA, nil, &pb)
        CVPixelBufferLockBaseAddress(pb!, [])
        memset(CVPixelBufferGetBaseAddress(pb!), 255, CVPixelBufferGetBytesPerRow(pb!) * h)
        CVPixelBufferUnlockBaseAddress(pb!, [])
        return pb!
    }

    func luma(_ jpeg: Data, _ x: Int, _ y: Int) -> Double {
        let rep = NSBitmapImageRep(data: jpeg)!
        return Double(rep.colorAt(x: x, y: y)!.usingColorSpace(.deviceRGB)!.greenComponent)
    }

    @Test func framesAreBlackOutsideTheWindow() {
        var plan = DrivePlan()
        plan.shown = [ScopeWindow(number: 100, pid: 10, layer: 0, x: 100, y: 100, w: 200, h: 100)]
        plan.onScreen = [100, 200]
        let area = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 400, heightPt: 300, scale: 1)
        let (c, sent) = capturer({ plan }, live: [100])
        c.emit(white(400, 300), width: 400, height: 300, changed: [], area: area)
        let f = sent().first
        #expect(sent().count == 1 && f?.width == 400 && f?.windows == 1 && f?.shown == [100])
        #expect(luma(f!.jpeg, 200, 150) > 0.9 && luma(f!.jpeg, 50, 150) < 0.05 && luma(f!.jpeg, 350, 280) < 0.05)
        // No window known: a black picture still goes out, so an app can be opened.
        plan = DrivePlan()
        plan.onScreen = [200]
        c.emit(white(400, 300), width: 400, height: 300, changed: [], area: area)
        #expect(sent().count == 2 && sent()[1].windows == 0 && luma(sent()[1].jpeg, 200, 150) < 0.05)
    }

    /// Password fields of login windows behind the page were black bars over its heading (run 20261223-095722).
    @Test func onlyFieldsInTheShownWindowAreMasked() {
        let front = ScopeWindow(number: 100, pid: 10, layer: 0, x: 0, y: 0, w: 400, h: 300, title: "Bakery")
        let login = ScopeWindow(number: 200, pid: 10, layer: 0, x: 0, y: 0, w: 400, h: 300, title: "Login")
        let plan = DriveScope.plan(windows: [front, login], front: 10, own: 1, focus: ScopeFocus(x: 0, y: 0, w: 400, h: 300, title: "Bakery"),
                                   isBrowser: true, menuWidth: nil)
        let mask = SecureFieldMask()
        mask.trusted = { true }
        mask.focused = { _ in .none }
        mask.background = { $0() }
        mask.scan = { _ in
            .init(rects: [CGRect(x: 20, y: 20, width: 100, height: 20), CGRect(x: 20, y: 200, width: 100, height: 20)],
                  owners: [ScopeFocus(x: 0, y: 0, w: 400, h: 300, title: "Login"), ScopeFocus(x: 0, y: 0, w: 400, h: 300, title: "Bakery")])
        }
        let area = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 400, heightPt: 300, scale: 1)
        let (c, sent) = capturer({ plan }, live: [100])
        c.secureFields = { mask.verdict($0) }
        for _ in 0..<2 { c.emit(white(400, 300), width: 400, height: 300, changed: [], area: area) }  // the first one starts the scan
        #expect(luma(sent().last!.jpeg, 70, 30) > 0.9 && luma(sent().last!.jpeg, 70, 210) < 0.05)
    }

    /// A macOS prompt over a field hides it only once the capture filter holds the prompt.
    @Test func aPromptTheFilterDoesNotHoldYetHidesNoField() {
        let front = ScopeFocus(x: 0, y: 0, w: 400, h: 300, title: "Bakery")
        let plan = DriveScope.plan(windows: [ScopeWindow(number: 9, pid: 30, layer: 8, x: 0, y: 0, w: 400, h: 100, owner: "UserNotificationCenter"),
                                             ScopeWindow(number: 100, pid: 10, layer: 0, x: 0, y: 0, w: 400, h: 300, title: "Bakery")],
                                   front: 10, own: 1, focus: front, isBrowser: true, menuWidth: nil)
        func shows(live: Set<Int>) -> Float {
            let mask = SecureFieldMask()
            mask.trusted = { true }
            mask.focused = { _ in .none }
            mask.background = { $0() }
            mask.scan = { _ in .init(rects: [CGRect(x: 20, y: 20, width: 100, height: 20)], owners: [front]) }
            let (c, sent) = capturer({ plan }, live: live)
            c.secureFields = { mask.verdict($0) }
            let area = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 400, heightPt: 300, scale: 1)
            for _ in 0..<2 { c.emit(white(400, 300), width: 400, height: 300, changed: [], area: area) }
            return Float(luma(sent().last!.jpeg, 70, 30))
        }
        #expect(shows(live: [9, 100]) > 0.9 && shows(live: [100]) < 0.05)
    }

    /// Review of 6592999: with a prompt in front the page under it is shown, and its password fields were not looked for.
    @Test func aPasswordFieldUnderAPromptInFrontIsMasked() {
        let page = ScopeFocus(x: 0, y: 0, w: 400, h: 300, title: "Bakery")
        let windows = [ScopeWindow(number: 9, pid: 30, layer: 8, x: 0, y: 0, w: 400, h: 100, owner: "SecurityAgent"),
                       ScopeWindow(number: 100, pid: 10, layer: 0, x: 0, y: 0, w: 400, h: 300, title: "Bakery")]
        let plan = DriveScope.plan(windows: windows, front: 10, own: 1, focus: page, isBrowser: true, menuWidth: nil)
        let mask = SecureFieldMask()
        var scanned: [pid_t] = [], field = CGRect(x: 20, y: 200, width: 100, height: 20), asked = CGRect(x: 20, y: 20, width: 100, height: 20)
        (mask.trusted, mask.focused, mask.background) = ({ true }, { _ in .none }, { $0() })
        mask.scan = { pid in
            scanned.append(pid)
            return pid == 10 ? .init(rects: [field], owners: [page]) : pid == 30 ? .init(rects: [asked], owners: [nil]) : .init(rects: [])
        }
        let scope = SecureFieldMask.Scope.window(front: 30, plan: plan, live: [9, 100])
        #expect(mask.verdict(scope) == .hold(.focusedUnknown))  // not looked for yet, and the focus is the prompt's
        #expect(mask.verdict(scope) == .mask([field, asked]) && Set(scanned) == [10, 30])
        // Freefall's own window in front: none of its fields is in the picture, those of the page are.
        let own = SecureFieldMask.Scope.window(front: 1, plan: plan, live: [9, 100])
        #expect(mask.verdict(own) == .mask([field]))
        let area = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 400, heightPt: 300, scale: 1)
        let (c, sent) = capturer({ plan }, live: [9, 100])
        c.secureFields = { mask.verdict($0) }
        for _ in 0..<2 { c.emit(white(400, 300), width: 400, height: 300, changed: [], area: area) }
        #expect(luma(sent().last!.jpeg, 70, 210) < 0.05)
    }

    @Test func noFrameWhileASwitchMayAlreadyShowAnotherWindow() {
        var plan = DrivePlan()
        plan.shown = [ScopeWindow(number: 200, pid: 20, layer: 0, x: 0, y: 0, w: 400, h: 300)]
        plan.onScreen = [100, 200]
        let area = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 400, heightPt: 300, scale: 1)
        let (c, sent) = capturer({ plan }, live: [100])
        c.emit(white(400, 300), width: 400, height: 300, changed: [], area: area)  // starts the switch to 200
        plan.shown = [ScopeWindow(number: 100, pid: 10, layer: 0, x: 0, y: 0, w: 400, h: 300)]
        c.emit(white(400, 300), width: 400, height: 300, changed: [], area: area)  // back to 100 before it ended
        #expect(sent().isEmpty)
    }

    @Test func noFrameWhileTheFilterStillHoldsAHiddenWindow() {
        var plan = DrivePlan()
        plan.shown = [ScopeWindow(number: 100, pid: 10, layer: 0, x: 0, y: 0, w: 400, h: 300)]
        plan.onScreen = [100, 200]
        let (c, sent) = capturer({ plan }, live: [200])
        c.emit(white(400, 300), width: 400, height: 300, changed: [], area: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 400, heightPt: 300, scale: 1))
        #expect(sent().isEmpty)
    }

    // MARK: the field after an edit, and cmd+a (WhatsApp, 24 Dec 2026)

    /// A field that applies what was posted only after `lag` reads. `obeys`: cmd+a selects; `takes`: a selection can be set.
    final class Box {
        var text: String, caret: NSRange, lag = 0, obeys = true, takes = true, web = false, sets = 0
        var block: NSRange?, focused = true, pieces = false
        var due: [() -> Void] = []
        init(_ text: String) { (self.text, caret) = (text, NSRange(location: text.utf16.count, length: 0)) }
        func tick() {
            guard !due.isEmpty else { return }
            if lag > 0 { lag -= 1 } else { due.removeFirst()() }
        }
        func delete() {
            let t = text as NSString
            let r = caret.length > 0 ? caret : NSRange(location: max(0, caret.location - 1), length: min(1, caret.location))
            text = t.replacingCharacters(in: r, with: "")
            caret = NSRange(location: r.location, length: 0)
        }
        func insert(_ s: String) {
            text = (text as NSString).replacingCharacters(in: caret, with: s)
            caret = NSRange(location: caret.location + s.utf16.count, length: 0)
        }
    }

    final class BoxPoster: EventPoster {
        let box: Box
        var keys: [String] = []
        init(_ b: Box) { box = b }
        func post(_ e: OSEvent, to target: PostTarget) throws {
            if e.kind == .unicode { let t = e.text ?? ""; box.due.append { [box] in box.insert(t) } }
            guard e.kind == .keyDown, let k = e.key else { return }
            keys.append(k)
            if k == "a", box.obeys { box.due.append { [box] in box.caret = box.block ?? NSRange(location: 0, length: box.text.utf16.count) } }
            if Keys.normalize(k) == "delete" { box.due.append { [box] in box.delete() } }
        }
    }

    func edits(_ b: Box) -> (Executor, BoxPoster) {
        let p = BoxPoster(b), e = Executor(mode: .drive, poster: p)
        e.axTypeSleep = { _ in }
        e.offScope = { _, _, _ in false }
        e.webField = { nil }
        e.editedField = {
            Executor.EditedField(text: { b.tick(); return b.text }, range: { b.tick(); return b.caret },
                                 select: { b.sets += 1; if b.takes { b.caret = $0 }; return b.takes }, inPage: { b.web }, focused: { b.focused }, own: { b.pieces ? nil : b.text })
        }
        return (e, p)
    }

    @Test func whatTheFieldHoldsIsReadAfterTheKeysHaveLanded() {
        let b = Box("")
        b.lag = 5
        let (e, _) = edits(b)
        let typed = e.execute(.type(text: "test"), mapping: nil)
        #expect(typed.loggable["field"] == nil && typed.loggable["field_before"] == nil && typed.loggable["field_chars"] == "4")
        #expect(typed.ok && typed.observed["field"] == "test" && typed.observed["field_before"] == "" && typed.observed["field_chars"] == "4")
        b.lag = 5
        let cut = e.execute(.press(keys: ["backspace"]), mapping: nil)
        #expect(cut.ok && cut.observed["field"] == "tes" && cut.observed["field_before"] == "test")
        // Keys that change no text say nothing, and an empty field is not waited for.
        #expect(e.execute(.press(keys: ["down"]), mapping: nil).observed["field"] == nil)
        (b.text, b.caret) = ("", NSRange(location: 0, length: 0))
        #expect(e.execute(.press(keys: ["backspace"]), mapping: nil).observed["field"] == "")
    }

    @Test func aSelectAllThatWorksIsLeftAlone() {
        let b = Box("test"), (e, _) = edits(b)
        #expect(e.execute(.press(keys: ["cmd", "a"]), mapping: nil).ok && b.sets == 0)
        #expect(e.execute(.press(keys: ["backspace"]), mapping: nil).observed["field"] == "")
    }

    @Test func whereTheShortcutSelectsNothingTheTextIsSelectedInTheField() {
        let b = Box("test"), (e, p) = edits(b)
        b.obeys = false
        #expect(e.execute(.press(keys: ["cmd", "a"]), mapping: nil).ok && b.sets == 1 && b.caret == NSRange(location: 0, length: 4))
        #expect(e.execute(.press(keys: ["backspace"]), mapping: nil).observed["field"] == "")
        (b.text, b.caret) = ("old", NSRange(location: 3, length: 0))
        #expect(e.execute(.press(keys: ["cmd", "a"]), mapping: nil).ok)
        #expect(e.execute(.type(text: "new"), mapping: nil).observed["field"] == "new")
        #expect(!p.keys.contains("return"))
    }

    /// Notion, a table in Notes: the first cmd+a takes one block or cell. All of it would be lost at the backspace.
    @Test func aBlockThatTheAppSelectsIsNotMadeTheWholeText() {
        let text = "Title\nblock two\nkeep this\nand this"
        let b = Box(text), (e, _) = edits(b)
        b.block = NSRange(location: 6, length: 9)
        #expect(e.execute(.press(keys: ["cmd", "a"]), mapping: nil).ok && b.sets == 0 && b.caret == b.block)
        #expect(e.execute(.press(keys: ["backspace"]), mapping: nil).observed["field"] == "Title\n\nkeep this\nand this")
    }

    /// Nothing is selected: an empty block, an empty cell, a caret in the middle of a note. That is no reason to take the rest,
    /// nor to say how much there is to delete.
    @Test func onlyAFieldOfOneLineIsSelectedForTheApp() {
        for (text, caret, pieces, empty) in [
            ("Title\n\nkeep this", 6, false, true), ("a\t\tb\nkeep", 2, false, true), ("Title keep this", 6, true, false),
            ("Title\nkeep this", 8, false, false), ("one\n", 4, false, true), ("a\tb", 1, false, false), ("a\r\n\r\nb", 3, false, true),
        ] {
            let b = Box(text), (e, p) = edits(b)
            (b.pieces, b.block, b.caret) = (pieces, NSRange(location: caret, length: 0), NSRange(location: caret, length: 0))
            let out = e.execute(.press(keys: ["cmd", "a"]), mapping: nil)
            #expect(b.sets == 0 && b.text == text && p.keys == ["cmd", "a"], "\(text)")
            #expect(out.ok == empty && out.error == (empty ? nil : Executor.selectAllNothing) && out.observed["selected"] == (empty ? "nothing" : nil), "\(text)")
            let counts = (out.error ?? "").contains { $0.isNumber }
            #expect(!counts)
        }
    }

    @Test func nothingIsSelectedInAFieldThatLostTheFocusNorAfterStop() {
        let b = Box("test"), (e, _) = edits(b)
        b.obeys = false
        b.focused = false
        _ = e.execute(.press(keys: ["cmd", "a"]), mapping: nil)
        #expect(b.sets == 0)
        b.focused = true
        var sleeps = 0
        e.axTypeSleep = { _ in sleeps += 1 }
        e.stopRequested = { sleeps >= 3 }
        _ = e.execute(.press(keys: ["cmd", "a"]), mapping: nil)
        #expect(b.sets == 0 && sleeps == 3)
    }

    @Test func stackedAccentsDoNotMakeAReportLong() {
        let b = Box(String(repeating: "a" + String(repeating: "\u{301}", count: 200), count: 1000)), (e, _) = edits(b)
        let out = e.execute(.type(text: "x"), mapping: nil)
        #expect((out.observed["field"]?.unicodeScalars.count, out.observed["field_before"]?.unicodeScalars.count) == (2000, 2000))
        var web = done()
        e.confirm(.init(text: "x", before: "", read: { b.text }), &web)
        #expect(web.observed["value"]?.unicodeScalars.count == 200)
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["FREEFALL_NO_INPUT"] != nil))
    func theTestsReachNoRealInputOrField() {
        #expect(throws: PostError.noPostAccess) { try CGEventPoster().post(OSEvent(.sleep), to: .system) }
        let e = Executor(mode: .drive)
        #expect(e.focusedField() == nil && e.editedField?() == nil && e.webField() == nil)
        #expect(Executor(mode: .drive, poster: RecordingPoster()).webField() == nil)
    }

    @Test func aFieldThatCannotBeSelectedSaysSo() {
        let b = Box("test"), (e, _) = edits(b)
        (b.obeys, b.takes) = (false, false)
        let out = e.execute(.press(keys: ["cmd", "a"]), mapping: nil)
        #expect(!out.ok && out.error == Executor.selectedNothing + ", the field holds 4 characters" && b.text == "test")
        // A page may keep its selection to itself; an empty field has nothing to select.
        b.web = true
        #expect(e.execute(.press(keys: ["cmd", "a"]), mapping: nil).ok)
        (b.web, b.text, b.caret) = (false, "", NSRange(location: 0, length: 0))
        #expect(e.execute(.press(keys: ["cmd", "a"]), mapping: nil).ok)
        e.editedField = { nil }  // a list, a picture
        #expect(e.execute(.press(keys: ["cmd", "a"]), mapping: nil).ok)
    }

    @Test func onlyAnExecutorThatReachesTheMacLooksAtItsFocusedField() {
        #expect(Executor(mode: .drive, poster: RecordingPoster()).editedField == nil && Executor(mode: .dryRun).editedField == nil)
        #expect(Executor(mode: .drive).editedField != nil)
    }

    @Test func anEmptyFieldWithoutAValueIsEmpty() {
        typealias F = Executor.EditedField
        #expect(F.text(value: nil, count: 0, placeholder: nil) { nil } == "" && F.text(value: "Message", count: 0, placeholder: "Message") { nil } == "")
        #expect(F.text(value: nil, count: 3, placeholder: nil) { "tes" } == "tes" && F.text(value: nil, count: nil, placeholder: nil) { nil } == nil)
        #expect(F.text(value: "tes", count: 3, placeholder: nil) { nil } == "tes" && F.text(value: "\n", count: 3, placeholder: nil) { "tes" } == "tes")
    }
}
