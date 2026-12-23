import Foundation
import Testing
@testable import FreefallCore

/// What Drive may show of the screen, and what typed text did to a web field.
/// (The same cases ran in a small standalone program where the Testing macros are not installed.)
@Suite struct DriveScopeTests {
    static let me: Int32 = 1, chrome: Int32 = 10, chat: Int32 = 20, notes: Int32 = 30, dock: Int32 = 40, server: Int32 = 50, prompt: Int32 = 60

    func win(_ n: Int, _ pid: Int32, _ title: String = "", layer: Int = 0, _ x: Double = 0, _ y: Double = 30, _ w: Double = 800, _ h: Double = 600,
             owner: String = "", alpha: Double = 1) -> ScopeWindow {
        ScopeWindow(number: n, pid: pid, layer: layer, x: x, y: y, w: w, h: h, alpha: alpha, title: title, owner: owner)
    }

    var bar: ScopeWindow { win(6, Self.server, "Menubar", layer: 24, 0, 0, 1920, 30, owner: "Window Server") }
    var dockWindow: ScopeWindow { win(15, Self.dock, "Dock", layer: 20, 0, 0, 1920, 1080, owner: "Dock") }
    func focus(_ w: ScopeWindow, _ title: String? = nil) -> ScopeFocus { ScopeFocus(x: w.x, y: w.y, w: w.w, h: w.h, title: title ?? w.title) }

    func plan(_ ws: [ScopeWindow], front: Int32? = DriveScopeTests.chrome, focus: ScopeFocus?, browser: Bool = true, menu: Double? = 600) -> DrivePlan {
        DriveScope.plan(windows: ws, front: front, own: Self.me, focus: focus, isBrowser: browser, menuWidth: menu)
    }

    @Test func onlyTheFocusedWindowIsShown() {
        let page = win(100, Self.chrome, "Report", 0, 30, 960, 900), mail = win(101, Self.chrome, "Inbox", 960, 30, 960, 900)
        let ws = [bar, dockWindow, win(900, Self.me, "", layer: 1000, 0, 0, 1920, 1080), page, win(200, Self.chat, "Client chat", 100, 100), mail,
                  win(300, Self.notes, "Secret", 0, 0, 1920, 1080), win(53, Self.notes, "", layer: -2147483603, 0, 0, 1920, 1080, owner: "Finder")]
        let p = plan(ws, focus: focus(page, "Report - Google Chrome"))
        #expect(p.main == 100 && p.pid == Self.chrome && p.numbers == [100])
        #expect(p.menuBar?.w == 600)  // that app's menus, not the status items
        #expect(p.rects(live: [100]).count == 2 && p.rects(live: []).count == 1)
    }

    @Test func twoMaximisedWindowsAreToldApartByTitle() {
        let a = win(100, Self.chrome, "Inbox (3)"), b = win(101, Self.chrome, "Report")
        #expect(plan([a, b], focus: focus(b, "Report - Google Chrome - Work")).main == 101)
        #expect(plan([a, b], focus: focus(b, "Something else")).main == nil)  // cannot tell: nothing
    }

    /// Live run on b297607: two prompts were on the screen when the job started, and it took one of them for its app.
    @Test func aPromptInFrontIsNotTheAppOfTheJob() {
        let ask = win(700, Self.prompt, "", layer: 8, 300, 200, 200, 100, owner: "UserNotificationCenter"), flat = win(701, 61, "", owner: "CoreServicesUIAgent")
        let page = win(100, Self.chrome, "Cover test"), notes = win(300, Self.notes, "Secret"), mine = win(900, Self.me, "Freefall")
        func front(_ pid: Int32?, _ ws: [ScopeWindow]) -> Int32? { DriveScope.worked(front: pid, windows: ws, own: Self.me) }
        #expect(front(Self.prompt, [bar, dockWindow, ask, flat, mine, page, notes]) == Self.chrome)
        #expect(front(61, [flat, notes, page]) == Self.notes && front(nil, [ask, page]) == Self.chrome)
        #expect(front(Self.prompt, [ask]) == nil && front(nil, [page]) == nil)
        #expect(front(Self.notes, [ask, page, notes]) == Self.notes)  // a prompt that did not come to the front
    }

    /// Live run 20261223-131753: a prompt lay over the right part of a button, its centre included.
    @Test func aControlPartlyUnderAPromptIsClickedBesideIt() {
        func at(_ prompts: ScopeWindow...) -> [Double]? {
            DriveScope.freePoint((100, 200, 100, 30), prompts: prompts).map { [$0.x, $0.y] }
        }
        func ask(_ x: Double, _ y: Double, _ w: Double, _ h: Double) -> ScopeWindow { win(700, Self.prompt, "", layer: 8, x, y, w, h, owner: "UserNotificationCenter") }
        #expect(at() == [150, 215] && at(ask(180, 0, 300, 600)) == [150, 215])  // the centre is free
        #expect(at(ask(140, 0, 300, 600)) == [120, 215])
        #expect(at(ask(0, 0, 160, 600)) == [180, 215] && at(ask(0, 212, 600, 200)) == [150, 206])
        #expect(at(ask(140, 0, 300, 600), ask(0, 0, 110, 600)) == [125, 215])
        #expect(at(ask(0, 0, 600, 600)) == nil && at(ask(103, 0, 600, 600)) == nil)  // three points are no place to click
    }

    @Test func aLineThatWouldAnswerASystemPromptIsSeen() {
        let page = win(100, Self.chrome, "Report"), ask = win(700, Self.prompt, "", layer: 8, 300, 200, 200, 100, owner: "UserNotificationCenter")
        func hit(_ ev: [OSEvent], held: [String] = [], node: Int32? = nil, keys: Set<Int32> = [Self.chrome], sure: Bool = false, _ ws: [ScopeWindow]? = nil) -> Int? {
            DriveScope.answered(by: ev, held: held, node: node, windows: ws ?? [ask, page], keysTo: keys, sure: sure, pointer: (400, 250))?.number
        }
        func click(_ x: Double, _ y: Double) -> [OSEvent] { [OSEvent(.mouseMove, x: x, y: y), OSEvent(.mouseDown, x: x, y: y), OSEvent(.mouseUp, x: x, y: y)] }
        #expect(hit(click(350, 280)) == 700 && hit(click(100, 100)) == nil)
        #expect(hit([OSEvent(.mouseDown)]) == 700)  // where the pointer is
        #expect(hit([OSEvent(.mouseUp, x: 350, y: 280)]) == nil)  // letting go is never held back
        for key in ["return", "enter", "escape", "esc", "space"] { #expect(hit([OSEvent(.keyDown, key: key)]) == 700, "\(key)") }
        #expect(hit([OSEvent(.keyDown, key: ".", flags: Keys.modifierFlags["cmd"] ?? 0)]) == 700)
        #expect(hit([OSEvent(.unicode, text: "a\n")]) == 700)
        // The page clearly has the keyboard: they are the page's. The prompt has it: never, whatever else is said.
        for key in ["return", "escape", "space"] {
            #expect(hit([OSEvent(.keyDown, key: key)], sure: true) == nil, "\(key)")
            #expect(hit([OSEvent(.keyDown, key: key)], keys: [Self.chrome, Self.prompt], sure: true) == 700, "\(key)")
        }
        #expect(hit([OSEvent(.unicode, text: "a\n")], sure: true) == nil && hit(click(350, 280), sure: true) == 700)
        for key in ["tab", "a", "down"] { #expect(hit([OSEvent(.keyDown, key: key)]) == nil, "\(key)") }
        #expect(hit([OSEvent(.unicode, text: "two words")]) == nil)  // the page has the keyboard
        #expect(hit([OSEvent(.unicode, text: "two words")], keys: [Self.prompt]) == 700 && hit([OSEvent(.keyDown, key: "tab")], keys: [Self.prompt]) == 700)
        #expect(hit([], node: Self.prompt) == 700 && hit([], node: Self.chrome) == nil)
        #expect(hit([OSEvent(.scroll, x: 350, y: 280)]) == nil)
        #expect(hit([OSEvent(.keyDown, key: "return")], [page]) == nil)
        var hidden = ask
        hidden.alpha = 0
        #expect(hit(click(350, 280), [hidden, page]) == nil)
        var other = ask
        other.owner = "Some App"
        #expect(hit(click(350, 280), [other, page]) == nil)
    }

    @Test func unknownMeansNothing() {
        let ws = [bar, win(100, Self.chrome, "Report")]
        #expect(plan(ws, front: nil, focus: nil).shown.isEmpty && plan(ws, front: nil, focus: nil).menuBar == nil)
        #expect(plan(ws, front: Self.me, focus: nil).shown.isEmpty)
        #expect(plan(ws, front: Self.notes, focus: nil).shown.isEmpty)  // no window (Finder with only the desktop)
        #expect(plan(ws, focus: ScopeFocus(x: 500, y: 500, w: 10, h: 10, title: "Moved")).shown.isEmpty)
        #expect(plan(ws, focus: nil).main == 100)  // no accessibility: the topmost titled window
        #expect(plan([bar, win(100, Self.chrome, "Report", alpha: 0)], focus: nil).shown.isEmpty)
    }

    @Test func sheetsMenusAndPopupsOfTheAppAreShown() {
        let page = win(100, Self.chrome, "Report")
        let popup = win(101, Self.chrome, "", 50, 60, 300, 200), menu = win(102, Self.chrome, "", layer: 101, 0, 30, 200, 300)
        let pip = win(103, Self.chrome, "Picture in Picture", layer: 3, 900, 700, 300, 200), under = win(104, Self.chrome, "")
        let p = plan([menu, pip, popup, page, under], focus: focus(page))
        #expect(p.numbers == [100, 101, 102])
        // Another app's panels in the app itself: a tool palette has a title and is shown.
        #expect(plan([pip, page], focus: focus(page), browser: false).numbers == [100, 103])
        #expect(plan([win(105, Self.chat, "", layer: 101), page], focus: focus(page)).numbers == [100])
    }

    @Test func aSheetWithTheFocusKeepsItsWindow() {
        let doc = win(100, Self.notes, "Budget", 0, 30, 800, 600), sheet = win(101, Self.notes, "", 200, 60, 400, 200)
        let other = win(102, Self.notes, "Private", 0, 30, 800, 600)
        #expect(plan([sheet, doc, other], front: Self.notes, focus: focus(sheet), browser: false).numbers == [100, 101])
    }

    @Test func systemPromptsAreShownEvenAlone() {
        let ask = win(500, Self.prompt, "", layer: 8, 700, 300, 400, 200, owner: "UserNotificationCenter")
        #expect(plan([ask, win(100, Self.chrome, "Report")], focus: nil).numbers == [100, 500])
        #expect(plan([ask], front: nil, focus: nil).numbers == [500])
        #expect(plan([win(501, Self.prompt, "Banner", layer: 21, owner: "Notification Center")], front: nil, focus: nil).numbers.isEmpty)
    }

    @Test func aFilterThatStillHoldsAHiddenWindowStopsTheFrame() {
        let page = win(100, Self.chrome, "Report"), chat = win(200, Self.chat, "Client chat")
        let p = plan([page, chat], focus: focus(page))
        #expect(p.overshows(live: [200]) && p.overshows(live: [100, 200]) && !p.overshows(live: [100]) && !p.overshows(live: []))
        #expect(!p.overshows(live: [100, 999]))  // a closed window has no pixels
    }

    @Test func clicksLandOnlyOnWhatThePictureShowed() {
        let page = win(100, Self.chrome, "Report", 0, 30, 960, 900), chat = win(200, Self.chat, "Chat", 100, 100, 200, 200)
        let ws = [win(2, Self.server, "Cursor", layer: 2_147_483_630, 150, 150, 28, 40, owner: "Window Server"), bar, dockWindow, chat, page]
        let p = plan(ws, focus: focus(page))
        func off(_ x: Double, _ y: Double, seen: Set<Int>? = [100], kind: OSEvent.Kind = .scroll, in list: [ScopeWindow]? = nil, _ q: DrivePlan? = nil) -> Bool {
            let stack = DriveScope.stack(windows: list ?? ws, plan: q ?? p, seen: seen, through: [])
            return CaptureSource.offTarget([OSEvent(kind, x: x, y: y)], stack: stack, pointer: (0, 0)) != nil
        }
        #expect(!off(500, 500) && !off(100, 10))
        #expect(off(150, 150))  // the chat is on top there
        #expect(off(1500, 500) && off(1500, 10))  // the desktop, another app's status item
        // The app in front changed since the picture: the same point is another app's window now.
        let q = plan([chat, page], front: Self.chat, focus: focus(chat))
        #expect(off(150, 150, in: [chat, page], q))
        // A menu the app itself opened since is fine.
        let menu = win(102, Self.chrome, "", layer: 101, 0, 30, 200, 300), r = plan([menu, page], focus: focus(page))
        #expect(!off(50, 100, in: [menu, page], r))
    }

    // MARK: typed text

    @Test func typedTextIsRecognised() {
        #expect(TypedText.check("Hello", before: "", after: "Hello") == .landed)
        #expect(TypedText.check("Hello world", before: "\n", after: "Hello\u{00A0}world\n") == .landed)
        #expect(TypedText.check("5551234", before: "", after: "555-1234") == .landed)
        #expect(TypedText.check("a@b.co", before: "x@y.co, ", after: "x@y.co, a@b.co") == .landed)
        #expect(TypedText.check("Hello", before: "Hello", after: "Hello") == .landed)  // replaced by itself
        #expect(TypedText.check("Hello", before: "", after: "") == .unchanged)
        #expect(TypedText.check("Hello", before: "Hello there", after: "Hello there") == .unchanged)
        #expect(TypedText.check("Hello", before: "", after: "Hel") == .different)
        #expect(TypedText.check("", before: "", after: "") == .landed)
    }

    @Test func textStuckToOtherTextIsNoticed() {
        let t = "Test 4: hello."
        #expect(TypedText.joined(t, after: "--Test 4: hello.\nAna", own: nil))
        #expect(TypedText.joined(t, after: "Test 4: hello.-- \nAna", own: nil))
        #expect(!TypedText.joined(t, after: "Test 4: hello.\n\n-- \nAna", own: nil))
        #expect(!TypedText.joined(t, after: "-- \nTest 4: hello.", own: nil))
        #expect(!TypedText.joined(" and more", after: "Hello and more", own: nil))  // it brings its space
        #expect(!TypedText.joined("world", after: "Hello,world", own: "Hello,"))  // goes on from its own text
        #expect(!TypedText.joined("abc", after: "nothing", own: nil))
    }

    @Test func onlyASignatureMeansTheTop() {
        #expect(ComposeBody.signatureStart("\n\n-- \nAna Silva\nBakery") == 2)
        #expect(ComposeBody.signatureStart("--\nAna") == 0)
        #expect(ComposeBody.signatureStart("\n--\u{00A0}\nAna") == 1)
        for other in ["", "\n\n", "Dear Bo,\n\n-- \nAna", "\n-- \nAna\n\nOn Mon, Bo wrote:\n> hi", "\n-- \nAna\nBo escreveu:\nola",
                      "\n-- \nAna\n---------- Forwarded message", "a -- b", "--flag", "\n-- \n" + String(repeating: "line\n", count: 30)] {
            #expect(ComposeBody.signatureStart(other) == nil)
        }
        #expect(ComposeBody.hasTail("\nOn Mon, Bo wrote:\nhi") && ComposeBody.hasTail("Hi\n--\nAna") && !ComposeBody.hasTail("Hi there"))
    }

    // MARK: what the element table may hold

    @Test func aDialogThePictureHidesIsNotRead() {
        let page = ScopeWindow(number: 1, pid: 10, layer: 0, x: 0, y: 30, w: 800, h: 600, title: "Inbox", owner: "Mail")
        let sheet = ScopeWindow(number: 2, pid: 10, layer: 0, x: 200, y: 60, w: 400, h: 200, owner: "Mail")
        let menu = ScopeWindow(number: 3, pid: 10, layer: 101, x: 50, y: 25, w: 200, h: 300, owner: "Mail")
        func shows(_ x: Double, _ y: Double, _ w: Double, _ h: Double, _ title: String = "", menu m: Bool = false, inFront: Bool = false) -> Bool {
            DriveScope.shows(container: ScopeFocus(x: x, y: y, w: w, h: h, title: title), menu: m, inFront: inFront, shown: [menu, sheet, page])
        }
        #expect(!shows(100, 100, 300, 150, "Payroll 2026"))   // another dialog, over or behind the page
        #expect(!shows(0, 30, 800, 600, "Payroll 2026"))      // the same place as the page, another window
        #expect(!shows(900, 25, 200, 300, menu: true))
        #expect(shows(200, 60, 400, 200) && shows(55, 30, 190, 290, menu: true) && shows(100, 100, 300, 150, "Save", inFront: true))
    }

    @Test func aPictureOfOnlyASystemPromptNamesItsOwner() {
        var p = DrivePlan()
        p.shown = [ScopeWindow(number: 5, pid: 9, layer: 1000, x: 0, y: 0, w: 300, h: 200, owner: "SecurityAgent")]
        #expect(DriveScope.promptOwner(p, seen: [5]) == "SecurityAgent" && DriveScope.promptOwner(p, seen: []) == nil)
        p.shown = [ScopeWindow(number: 6, pid: 10, layer: 0, x: 0, y: 0, w: 300, h: 200, owner: "Mail")]
        #expect(DriveScope.promptOwner(p, seen: [6]) == nil)
    }

    // MARK: page addresses

    @Test func addressesCarryNoSecrets() {
        func a(_ s: String) -> String? { AXPage.address(s, digest: { _ in "1a2b3c4d" }) }
        #expect(a("https://me:pw@x.io:8443/a%20b?token=abc#top") == "https://x.io:8443/a%20b?~1a2b3c4d")
        #expect(a("https://x.io/#/orders?token=abc") == "https://x.io/#/orders")
        #expect(a("https://x.io/shop;jsessionid=s3cret/a;b?x=1") == "https://x.io/shop/a;b?~1a2b3c4d")
        #expect(a("file:///tmp/a.html") == "file:///tmp/a.html")
        #expect(a("chrome://settings") == nil && a("about:blank") == nil)
    }

    /// A password field is masked unless it is certain that the picture does not show it.
    @Test func aFieldIsMaskedUnlessItsWindowIsKnownToBeHidden() {
        func w(_ n: Int, _ title: String, pid: Int32 = 10, x: Double = 0, h: Double = 600, layer: Int = 0, owner: String = "") -> ScopeWindow {
            ScopeWindow(number: n, pid: pid, layer: layer, x: x, y: 0, w: 800, h: h, title: title, owner: owner)
        }
        func at(_ title: String, x: Double = 0, h: Double = 600) -> ScopeFocus { ScopeFocus(x: x, y: 0, w: 800, h: h, title: title) }
        let field = (x: 100.0, y: 100.0, w: 200.0, h: 30.0)
        func plan(_ windows: [ScopeWindow]) -> DrivePlan {
            DriveScope.plan(windows: windows, front: 10, own: 1, focus: at("Bakery"), isBrowser: true, menuWidth: nil)
        }
        /// By default the filter holds what is shown, and no title changed since the scan.
        func hides(_ p: DrivePlan, _ owner: ScopeFocus?, _ field: (x: Double, y: Double, w: Double, h: Double), live: Set<Int>? = nil,
                   then: [Int: String]? = nil) -> Bool {
            p.hides(field, in: owner, live: live ?? p.numbers, then: then ?? p.titles)
        }
        let p = plan([w(1, "Bakery"), w(2, "Login"), w(3, "Mail", x: 40), w(4, "Login", pid: 20, x: 80)])
        #expect(p.numbers == [1] && p.behind.map(\.number) == [2, 3])
        #expect(hides(p, at("Login"), field) && hides(p, at("Mail", x: 40), field))
        #expect(hides(p, at("Login - Google Chrome"), field))  // accessibility adds the app's name
        // The window shown, by its own title or by one that may be its own.
        #expect(!hides(p, at("Bakery"), field) && !hides(p, at("Bakery - Google Chrome"), field) && !hides(p, at(""), field))
        // Nobody knows whose it is: the mask stays.
        #expect(!hides(p, nil, field) && !hides(p, at("Sign in"), field) && !hides(p, at("Login", h: 500), field))
        #expect(!hides(p, at("Login", x: 80), field))  // another process's window says nothing
        // Two windows no one can tell apart.
        #expect(!hides(plan([w(1, "Bakery"), w(2, "Bakery")]), at("Bakery"), field))
        // The shown one was just dragged off another with the same title: the scan still has its old place.
        #expect(!hides(plan([w(1, "Bakery", x: 0), w(2, "Shop", x: 300), w(3, "Bakery", x: 300)]), at("Bakery", x: 300), field))
        // A macOS prompt lies over the whole field; over a part of it the rest still shows.
        let prompt = w(9, "", pid: 30, h: 400, layer: 8, owner: "UserNotificationCenter")
        #expect(hides(plan([prompt, w(1, "Bakery")]), at("Bakery"), field))
        #expect(!hides(plan([prompt, w(1, "Bakery")]), at("Bakery"), (x: 100.0, y: 390.0, w: 200.0, h: 30.0)))
        #expect(!hides(plan([w(1, "Bakery"), prompt]), at("Bakery"), field))  // behind the page
        // Another program's window over the field is not in the picture, and hides nothing.
        #expect(!hides(plan([w(8, "Notes", pid: 40), w(1, "Bakery")]), at("Bakery"), field))
        // The filter does not hold the prompt yet, or still holds the window behind.
        #expect(!hides(plan([prompt, w(1, "Bakery")]), at("Bakery"), field, live: [1]))
        #expect(!hides(p, at("Login"), field, live: [1, 2]))
        // The shown window was called Login when the field was found, or is new since: it may be the field's own.
        #expect(!hides(p, at("Login"), field, then: [1: "Login", 2: "Login", 3: "Mail"]))
        #expect(!hides(p, at("Login"), field, then: [2: "Login", 3: "Mail"]))
    }

    // MARK: an app in front whose window is not (WhatsApp, 24 Dec 2026)

    @Test func anAppInFrontCanHaveItsWindowUnderAllOthers() {
        func w(_ n: Int, _ pid: Int32, _ x: Double, _ y: Double, _ w: Double, _ h: Double, layer: Int = 0, owner: String = "") -> ScopeWindow {
            ScopeWindow(number: n, pid: pid, layer: layer, x: x, y: y, w: w, h: h, owner: owner)
        }
        let marker = w(1, 7, 6, 36, 66, 20), real = w(2, 7, 0, 30, 1920, 980), other = w(3, 8, 213, 77, 639, 405)
        func covered(_ rows: [ScopeWindow]) -> Bool { DriveScope.isCovered(7, windows: rows, own: 99) }
        #expect(covered([other, marker, real]) && covered([marker, other, real]))
        #expect(!covered([marker, real, other]) && !covered([other]) && !covered([]))
        // Its small window on top is enough, its large one may lie further down.
        #expect(!covered([w(5, 7, 10, 40, 300, 200), other, real]))
        // On another display, a panel, a prompt, Freefall itself: nothing to raise over.
        #expect(!covered([w(4, 8, 1920, 0, 500, 500), real]) && !covered([w(4, 8, 0, 0, 1920, 1080, layer: 1000), real]))
        #expect(!covered([w(4, 8, 600, 300, 400, 200, owner: "SecurityAgent"), real]) && !covered([w(4, 99, 0, 0, 1920, 1080), real]))
    }

    @Test func theInputMarkerInFrontDoesNotHideTheRealWindow() {
        let marker = ScopeWindow(number: 1, pid: 7, layer: 0, x: 6, y: 36, w: 66, h: 20)
        let real = ScopeWindow(number: 2, pid: 7, layer: 0, x: 0, y: 30, w: 1920, h: 980, title: "\u{200E}WhatsApp")
        for focus in [ScopeFocus(x: 0, y: 30, w: 1920, h: 980, title: "\u{200E}WhatsApp"), nil] {
            let p = DriveScope.plan(windows: [marker, real], front: 7, own: 99, focus: focus, isBrowser: false, menuWidth: nil)
            #expect(p.main == 2 && p.pid == 7 && p.numbers.contains(2))
        }
    }
}
