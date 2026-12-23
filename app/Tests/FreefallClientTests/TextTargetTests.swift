import ApplicationServices
import Foundation
import FreefallCore
import Testing
@testable import FreefallClient

/// Drive never posts text to a password field: the Mac app asks where the focus is right before each piece.
@Suite struct TextTargetTests {
    typealias Mask = SecureFieldMask
    typealias Tree = SecureFieldWebFocusTests.Tree

    func ask(_ t: Tree, scan: Mask.Scan = .init(rects: []), holder: pid_t? = nil, front: pid_t? = 42) -> Mask.TextTarget {
        Mask.textTarget(.screen(front: front), t.ops, scan: { scan }, holder: { holder }, front: front)
    }

    /// The login page of the live run: Email (10), Password (11), a link (12), in page 2 of app 1.
    func login(focus: Int?) -> Tree {
        let t = Tree()
        t.role[2] = .value("AXWebArea")
        t.field(10, secure: false)
        t.field(11, secure: true, at: CGRect(x: 5, y: 40, width: 70, height: 20))
        t.role[12] = .value("AXLink")
        t.search[2] = .value([10, 11])
        t.focused[1] = .value(focus ?? 2)
        return t
    }

    // MARK: where the text would go

    @Test func thePasswordFieldIsSeenHoweverItGotTheFocus() {
        #expect(ask(login(focus: 11)) == .password)
        let t = login(focus: nil)  // the browser names the page, the page its field
        t.focused[2] = .value(11)
        #expect(ask(t) == .password)
        let placeless = login(focus: 11)
        placeless.frame[11] = .absent
        #expect(ask(placeless) == .password)
    }

    @Test func anOrdinaryFieldNextToAPasswordFieldTakesText() {
        #expect(ask(login(focus: 10)) == .ordinary)
        let t = login(focus: nil)
        t.focused[2] = .value(10)
        #expect(ask(t) == .ordinary)
        t.focused[2] = .absent
        t.caret[2] = .value(20)  // the text inside Email
        t.role[20] = .value("AXStaticText")
        t.parent[20] = .value(10)
        #expect(ask(t) == .ordinary)
    }

    @Test func noFocusOnAPageWithAPasswordFieldTakesNoText() {
        let t = login(focus: nil)
        #expect(ask(t) == .unchecked)
        t.caret[2] = .value(12)  // a caret somewhere in the page is no field
        #expect(ask(t) == .unchecked)
        t.search[2] = .value([10])
        #expect(ask(t) == .ordinary)
        t.search[2] = .failed(.cannotComplete)
        #expect(ask(t) == .unchecked)
    }

    @Test func anAppThatNamesNoFocusIsLookedThrough() {
        for focus in [Mask.AXRead<Int>.absent, .value(3)] {
            let t = Tree()
            t.focused[1] = focus
            t.role[3] = .value("AXWindow")
            #expect(ask(t) == .ordinary)
            #expect(ask(t, scan: .init(rects: [CGRect(x: 1, y: 1, width: 9, height: 9)])) == .unchecked)
            #expect(ask(t, scan: .init(rects: [], unplaced: true)) == .unchecked)
        }
    }

    @Test func aFieldNamedAsAPasswordOrCardFieldTakesNoText() {
        for name in ["Verification code", "CVV", "Card number", "Password", "PIN", "Kata sandi", "Recovery key", "Authentication code", "Enter the code",
                     "Credit card no.", "Debit card", "Card no.", "CVV2", "Kode verifikasi", "Nomor kartu", "SMS code", "Two-factor code", "6-digit code", "Passwort",
                     "Mot de passe", "Senha", "API key", "Enter\nPIN"] {
            let t = login(focus: 10)
            t.names[10] = .value(["", name])  // any of title, description, placeholder and label
            #expect(ask(t) == .named, "\(name)")
            let byPage = login(focus: nil)
            byPage.focused[2] = .value(10)
            byPage.names[10] = .value([name])
            #expect(ask(byPage) == .named)
            let byCaret = login(focus: nil)
            byCaret.search[2] = .value([10])
            byCaret.caret[2] = .value(20)
            byCaret.role[20] = .value("AXStaticText")
            byCaret.parent[20] = .value(10)
            byCaret.names[10] = .value([name])
            #expect(ask(byCaret) == .named)
        }
        for name in ["Email", "Message", "Shipping address", "Pinned notes", "Password hint", "Card number of guests", "Postal / PIN code", "Promo code"] {
            let t = login(focus: 10)
            t.names[10] = .value([name])
            #expect(ask(t) == .ordinary, "\(name)")
        }
        let link = login(focus: 12)  // "Forgot password?" has the focus: no field
        link.names[12] = .value(["Forgot password?"])
        #expect(ask(link) == .ordinary)
        let hung = login(focus: 10)
        hung.names[10] = .failed(.cannotComplete)
        #expect(ask(hung) == .unchecked)
        hung.names[10] = .failed(.failure)  // an app that has no answer is not a hung one
        #expect(ask(hung) == .ordinary)
    }

    @Test func aLookCutShortKnowsNothing() {
        let t = Tree()
        t.focused[1] = .absent
        #expect(ask(t, scan: .init(rects: [], capped: true)) == .unchecked)
    }

    @Test func aFocusThatCannotBeReadTakesNoText() {
        let t = Tree()
        t.focused[1] = .failed(.cannotComplete)
        #expect(ask(t) == .unchecked)
        let empty = login(focus: nil)
        empty.children[2] = .value(0)
        #expect(ask(empty) == .unchecked)
    }

    @Test func secureInputStopsTextWhoeverHoldsIt() {
        let t = login(focus: 10)
        t.secureInput = true
        #expect(ask(t, holder: 42) == .secureInput)
        #expect(ask(t, holder: nil) == .secureInput)
        #expect(ask(t, holder: 77) == .otherApp(77))
        #expect(ask({ let p = login(focus: 11); p.secureInput = true; return p }(), holder: 42) == .password)
    }

    // MARK: before every piece

    final class World {
        var target = Mask.TextTarget.ordinary
        var clock = 0.0
        var sleeps = 0
        var afterPosts: [Int: Mask.TextTarget] = [:]
        var asked = 0
    }

    func drive(_ mode: InputMode = .drive) -> (Executor, RecordingPoster, World) {
        let poster = RecordingPoster(), w = World()
        let e = Executor(mode: mode, poster: poster)
        e.offScope = { _, _, _ in false }
        e.webField = { nil }
        e.uptime = { w.clock }
        e.axTypeSleep = { w.clock += Double($0) / 1_000_000; w.sleeps += 1 }
        e.textTarget = { w.asked += 1; return w.afterPosts[poster.log.count] ?? w.target }
        return (e, poster, w)
    }

    static let texts: [Command] = [
        .type(text: "x"), .press(keys: ["h"]), .press(keys: ["shift", "h"]), .press(keys: ["option", "e"]), .press(keys: ["space"]),
        .press(keys: ["cmd", "v"]), .press(keys: ["cmd", "shift", "v"]), .press(keys: ["control", "y"]), .press(keys: ["1"]), .hold(key: "a"),
    ]

    @Test func noTextKeyOrPasteGoesToAPasswordField() {
        for c in Self.texts {
            for (to, error) in [(Mask.TextTarget.password, "password_field"), (.secureInput, "password_field: secure_input"),
                                (.otherApp(-5), "password_field: other_app"), (.named, "password_field: named"), (.unchecked, "password_field: unchecked")] {
                let (e, poster, w) = drive()
                w.target = to
                let out = e.execute(c, mapping: nil)
                #expect(!out.ok && out.error == error && out.via == "none", "\(c) \(to)")
                #expect(poster.log.isEmpty && e.held.isEmpty, "\(c)")
            }
        }
    }

    @Test func keysThatEnterNothingStillRunInAPasswordField() {
        for keys in [["tab"], ["return"], ["escape"], ["cmd", "a"], ["cmd", "l"], ["left"], ["delete"], ["control", "a"]] {
            let (e, poster, w) = drive()
            w.target = .password
            #expect(e.execute(.press(keys: keys), mapping: nil).ok && !poster.log.isEmpty && w.asked == 0, "\(keys)")
        }
    }

    @Test func aLongTextStopsWhereTheFocusMovesToAPasswordField() {
        let (e, poster, w) = drive()
        w.afterPosts = [2: .password]
        let out = e.execute(.type(text: String(repeating: "a", count: 90)), mapping: nil)
        #expect(!out.ok && out.error == "password_field: partly" && poster.log.count == 2)
    }

    @Test func aFieldThatIsSlowToSayItHasTheFocusIsWaitedFor() {
        // Tab, then text: the page still names the field before for 0.2 s.
        let (e, poster, w) = drive()
        #expect(e.execute(.press(keys: ["tab"]), mapping: nil).ok)
        let posted = poster.log.count
        e.textTarget = { w.clock >= 0.2 ? .password : .ordinary }
        #expect(e.execute(.type(text: "secret"), mapping: nil).error == "password_field" && poster.log.count == posted)
        // The other way round: the answer is late, not wrong.
        e.focusMovedAt = w.clock
        e.textTarget = { [t0 = w.clock] in w.clock >= t0 + 0.4 ? .ordinary : .password }
        #expect(e.execute(.type(text: "Ana"), mapping: nil).ok)
    }

    @Test func typingOnDoesNotWait() {
        let (e, _, w) = drive()
        #expect(e.execute(.type(text: "one"), mapping: nil).ok && e.execute(.press(keys: ["cmd", "a"]), mapping: nil).ok)
        #expect(e.execute(.type(text: "two"), mapping: nil).ok && w.sleeps == 0)
        // A line break or a tab in the text can move the focus.
        #expect(e.execute(.type(text: "a\tb"), mapping: nil).ok && e.focusMovedAt == w.clock)
    }

    @Test func clicksCountAsMovingTheFocus() {
        let (e, _, w) = drive()
        w.clock = 5
        let map = Mapping(shotW: 100, shotH: 100, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 100, heightPt: 100, scale: 1))
        #expect(e.execute(.click(x: 5, y: 5, button: .left, count: 1), mapping: map).ok && e.focusMovedAt == 5)
    }

    @Test func stopEndsTheWait() {
        let (e, poster, w) = drive()
        w.target = .password
        e.stopRequested = { w.sleeps > 2 }
        #expect(e.execute(.type(text: "x"), mapping: nil).error == Executor.stoppedLine && poster.log.isEmpty && w.sleeps <= 4)
    }

    @Test func noAccessibilityWriteIntoAPasswordField() {
        let (e, _, _) = drive()
        var sets = 0
        let f = Executor.AXTextField(isSecure: true, readValue: { "" }, isSettable: { _ in true }, set: { _, _ in sets += 1; return true })
        #expect(e.axType("x", field: f, planned: [])?.error == "password_field" && sets == 0)
    }

    @Test func onlyDriveIsCheckedAndSaysSo() {
        let (e, _, w) = drive(.background)
        w.target = .password
        #expect(e.refusesText() == nil)
        #expect(Executor(mode: .drive, poster: CGEventPoster()).textTarget != nil)
        #expect(Executor(mode: .drive).textTarget != nil && Executor(mode: .drive, poster: RecordingPoster()).textTarget == nil)
        for (mode, says) in [(InputMode.drive, true), (.background, false), (.dryRun, false)] {
            var c = SessionConfig()
            c.mode = mode
            #expect(ClientSession(config: c).capabilities.contains("type.checked") == says)
        }
    }

    // MARK: macOS prompts

    @Test func aControlUnderAPromptIsClickedBesideItOrNotAtAll() {
        let (e, _, _) = drive()
        let centre = CGPoint(x: 150, y: 215), frame = [100.0, 200, 100, 30]
        #expect(e.clickPoint(frame, centre: centre) == (centre, nil))
        e.promptWindows = { [ScopeWindow(number: 7, pid: -1, layer: 8, x: 140, y: 0, w: 300, h: 600, owner: "UserNotificationCenter")] }
        #expect(e.clickPoint(frame, centre: centre) == (CGPoint(x: 120, y: 215), nil))
        e.promptWindows = { [ScopeWindow(number: 7, pid: -1, layer: 8, x: 0, y: 0, w: 900, h: 900, owner: "UserNotificationCenter")] }
        #expect(e.clickPoint(frame, centre: centre) == (nil, ""))
        let (b, _, _) = drive(.background)
        b.promptWindows = e.promptWindows
        #expect(b.clickPoint(frame, centre: centre) == (centre, nil))
    }

    /// Live runs on b297607: Chrome's nameless button was reported under the name of the page it is in.
    @Test func aNamelessControlIsNotCalledByWhatIsAroundIt() {
        let around: [(role: String, name: String)] = [("AXGroup", ""), ("AXWebArea", "Shop step 2"), ("AXWindow", "Shop step 2 - Google Chrome")]
        #expect(AXSearch.focusNames(own: "", parents: around) == ("", "Shop step 2"))
        #expect(AXSearch.focusNames(own: "Next", parents: around) == ("Next", ""))
        #expect(AXSearch.focusNames(own: "", parents: [("AXWindow", "Shop")]) == ("", ""))
    }

    /// Live run 20261223-131725: the brain never heard what Tab had moved the focus to, because the one report came
    /// before it counts (1.2 s) and nothing changed after it.
    @MainActor @Test func theFocusIsReportedOnceItHasSettled() async throws {
        var c = SessionConfig()
        (c.mode, c.captureEnabled, c.inputTap) = (.dryRun, false, false)
        let s = ClientSession(config: c)
        var sent: [[String: JSONValue]] = []
        s.connection.sentTap = { e in
            if e.type == EventType.clientState, case .object(let o) = e.data, case .object(let f)? = o["ax_focus"] { sent.append(f) }
        }
        var focus = ("AXButton", "", "", "Shop step 2")
        s.readFocus = { focus }
        s.opened()
        s.handle(Envelope(type: EventType.sessionCreated, ts: 0, data: ["session": "s_1", "brain": "freefall/0.2", "provider": "fake:demo"]))
        s.stateTimer?.invalidate()
        s.publishState()
        try await Task.sleep(nanoseconds: 50_000_000)
        var t0 = Date()
        s.handle(Envelope(type: EventType.commands, ts: 0, data: ["cmds": [["cmd_id": "c_000000000001", "line": "press tab", "mode": "dry-run"]]]))
        for _ in 0..<6 { s.publishState(); try await Task.sleep(nanoseconds: 20_000_000) }
        // Read before the key can have moved the focus: reported, but not as settled.
        #expect(sent.last?["after_cmd"] == .string("c_000000000001") && sent.last?["settled"] == nil)
        for _ in 0..<100 where sent.last?["settled"] == nil { try await Task.sleep(nanoseconds: 20_000_000) }
        #expect(sent.last?["after_cmd"] == .string("c_000000000001") && sent.last?["settled"] == .bool(true))
        #expect(sent.last?["title"] == .string("") && sent.last?["around"] == .string("Shop step 2"))
        // The same control as before the key: perhaps the app has not moved the focus yet.
        #expect(Date().timeIntervalSince(t0) >= 1.2)
        s.handle(Envelope(type: EventType.commands, ts: 0, data: ["cmds": [["cmd_id": "c_000000000002", "line": "press tab", "mode": "dry-run"]]]))
        (t0, focus) = (Date(), ("AXButton", "Next", "", ""))
        for _ in 0..<100 where sent.last?["settled"] == nil || sent.last?["title"] != .string("Next") { try await Task.sleep(nanoseconds: 20_000_000) }
        #expect(sent.last?["after_cmd"] == .string("c_000000000002") && Date().timeIntervalSince(t0) < 1.1)
        #expect(!ClientSession.focusSettled(since: 0.4, opens: true, moved: true) && !ClientSession.focusSettled(since: 0.2, opens: false, moved: true))
    }

    @Test func aSystemPromptIsAnsweredOnlyWhenTheBrainNamesIt() {
        let map = Mapping(shotW: 100, shotH: 100, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 100, heightPt: 100, scale: 1))
        let click = Command.click(x: 5, y: 5, button: .left, count: 1)
        let (e, poster, _) = drive()
        var text = "\u{201c}python3.15\u{201d} would like to access files"
        e.promptAt = { _, _, _ in SystemPrompt(pid: 9, text: text) }
        for cmd in [click, .press(keys: ["return"]), .press(keys: ["escape"]), .press(keys: ["space"]), .type(text: "a")] {
            let out = e.execute(cmd, mapping: map)
            #expect(out.error == "system_prompt: " + text && poster.log.isEmpty)
        }
        e.allowedPrompt = text
        #expect(e.execute(click, mapping: map).ok && !poster.log.isEmpty)
        text = "\u{201c}python3.15\u{201d} would like to access Photos"  // the next one is another prompt
        #expect(e.execute(click, mapping: map).error == "system_prompt: " + text)
        (text, e.allowedPrompt) = ("", "")  // unreadable: never
        #expect(e.execute(click, mapping: map).error == "system_prompt: ")
        e.promptAt = { _, _, _ in nil }
        #expect(e.execute(click, mapping: map).ok)
        let (b, _, _) = drive(.background)
        b.promptAt = e.promptAt
        #expect(b.refusesPrompt([]) == nil)
    }

    @Test func aPasswordBoxTakesEscapeAloneWhateverTheBrainSays() {
        let map = Mapping(shotW: 100, shotH: 100, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 100, heightPt: 100, scale: 1))
        let (e, poster, _) = drive()
        let text = "Enter the password for the user \u{201c}A\u{201d} to continue with X."
        e.promptAt = { _, _, _ in SystemPrompt(pid: 9, text: text, secret: true) }
        e.allowedPrompt = text
        for cmd in [Command.click(x: 5, y: 5, button: .left, count: 1), .press(keys: ["return"]), .press(keys: ["space"]), .press(keys: ["cmd", "."]), .type(text: "a")] {
            #expect(e.execute(cmd, mapping: map).error == "system_prompt: " + text && poster.log.isEmpty)
        }
        #expect(e.refusesPrompt([], node: 9) != nil)
        // Its own Cancel button is pressed: no key goes out, whatever happened.
        var asked: [String] = [], now = SystemPrompt.Refused.closed
        e.refusePrompt = { asked.append($0); return now }
        #expect(e.execute(.press(keys: ["escape"]), mapping: map).ok)
        now = .gone
        #expect(e.execute(.press(keys: ["escape"]), mapping: map).error == "prompt_gone: " + text)
        now = .stays
        #expect(e.execute(.press(keys: ["escape"]), mapping: map).error == "prompt_stays: " + text)
        #expect(asked == [text, text, text] && poster.log.isEmpty)
        now = .noButton(7)  // then the key, but never into the app behind the box
        let box = e.promptAt
        e.promptAt = { _, _, _ in nil }
        #expect(e.execute(.press(keys: ["escape"]), mapping: map).error == "prompt_stays: " + text && poster.log.isEmpty)
        e.promptAt = box
        #expect(e.execute(.press(keys: ["escape"]), mapping: map).ok && !poster.log.isEmpty)
        e.promptCloses = { $0 != 7 }
        #expect(e.execute(.press(keys: ["escape"]), mapping: map).error == "prompt_stays: " + text)
        e.allowedPrompt = nil
        #expect(e.execute(.press(keys: ["escape"]), mapping: map).error == "system_prompt: " + text && asked.count == 6 && e.refusePrompt != nil)
        #expect(SystemPrompt.refuses(title: "", label: "Don\u{2019}t Allow", secret: true) && SystemPrompt.refuses(title: "Cancel", label: "", secret: false))
        #expect(!SystemPrompt.refuses(title: "OK", label: "Allow Access", secret: true) && !SystemPrompt.refuses(title: "Don\u{2019}t Allow", label: "", secret: false) && !SystemPrompt.same("", ""))
        let long = String(repeating: "word ", count: 60)
        #expect(SystemPrompt.same(long, String(long.prefix(200))) && !SystemPrompt.same(long, String(long.prefix(50))))
    }

    @Test func aPromptThatOpensWhileTypingStopsTheRest() {
        let (e, poster, _) = drive()
        var asked = 0
        e.promptAt = { _, _, _ in asked += 1; return asked > 2 ? SystemPrompt(pid: 9, text: "X") : nil }
        let out = e.execute(.type(text: String(repeating: "word ", count: 30)), mapping: nil)
        #expect(out.error == "prompt_opened: X" && poster.log.count == 1)
    }

    @Test func driveSaysItChecksPrompts() {
        #expect(Executor(mode: .drive, poster: CGEventPoster()).promptAt != nil && Executor(mode: .drive, poster: RecordingPoster()).promptAt == nil)
        var c = SessionConfig()
        c.mode = .drive
        #expect(ClientSession(config: c).capabilities.contains("prompts.checked"))
        c.mode = .background
        #expect(!ClientSession(config: c).capabilities.contains("prompts.checked"))
    }

    // MARK: pictures of a page with nothing focused

    func mask(_ t: Tree) -> (Mask, () -> Void) {
        let m = Mask()
        var queued: [() -> Void] = [], kept: [Int] = []
        m.now = { 0 }
        m.trusted = { true }
        m.background = { queued.append($0) }
        m.focused = { Mask.focusedField($0, t.ops) }
        m.scan = { _ in .init(rects: []) }
        m.checkPage = { Mask.checkPage($0, t.ops) { kept = $0 } }
        m.pageFields = { _ in Mask.places(kept, t.ops) }
        return (m, { while !queued.isEmpty { queued.removeFirst()() } })
    }

    @Test func aLoginPageWithNothingFocusedIsSentWithItsPasswordFieldsHidden() {
        let t = login(focus: nil)
        t.field(13, secure: true, at: CGRect(x: 5, y: 70, width: 70, height: 20))
        t.search[2] = .value([10, 11, 13])
        let (m, run) = mask(t)
        #expect(m.verdict(.screen(front: 1)) == .hold(.webFieldUnknown))  // not checked yet
        run()
        #expect(m.verdict(.screen(front: 1)) == .mask([CGRect(x: 5, y: 40, width: 70, height: 20), CGRect(x: 5, y: 70, width: 70, height: 20)]))
        t.frame[11] = .value(CGRect(x: 5, y: 10, width: 70, height: 20))  // the page scrolled since the check
        #expect(m.verdict(.screen(front: 1)) == .mask([CGRect(x: 5, y: 10, width: 70, height: 20), CGRect(x: 5, y: 70, width: 70, height: 20)]))
    }

    @Test func aPageWhosePasswordFieldsAreNotAllKnownIsHeld() {
        let bad: [Mask.AXRead<CGRect>] = [.absent, .failed(.cannotComplete), .value(.zero), .value(CGRect(x: 1, y: 1, width: CGFloat.infinity, height: 5))]
        for frame in bad {
            let t = login(focus: nil)
            t.frame[11] = frame
            t.field(13, secure: true)  // one that is known does not make up for one that is not
            t.search[2] = .value([10, 13, 11])
            let (m, run) = mask(t)
            _ = m.verdict(.screen(front: 1))
            run()
            #expect(m.verdict(.screen(front: 1)) == .hold(.webFieldUnknown), "\(frame)")
        }
        let cases: [(Mask.AXRead<[Int]>, Mask.Hold)] = [
            (.failed(.cannotComplete), .webFieldUnknown), (.value([11] + Array(100..<1100)), .webPageTooLarge), (.value([11, 14]), .webFieldUnknown),
        ]
        for (search, hold) in cases {
            let t = login(focus: nil)
            t.role[14] = .failed(.cannotComplete)
            t.search[2] = search
            let (m, run) = mask(t)
            _ = m.verdict(.screen(front: 1))
            run()
            #expect(m.verdict(.screen(front: 1)) == .hold(hold))
        }
    }

    @Test func aWalkCutShortAfterAPasswordFieldKnowsNothing() {
        let t = login(focus: nil)
        t.search[2] = nil
        t.kids[2] = .value([11] + Array(20..<60))
        #expect(Mask.checkPage(2, t.ops, maxNodes: 10) == .capped)
        var kept: [Int] = []
        #expect(Mask.checkPage(2, t.ops, keep: { kept = $0 }) == .found && kept == [11])
        t.tick = 0.2
        #expect(Mask.places([11, 11, 11], t.ops) == nil)  // too slow to ask them all
    }
}
